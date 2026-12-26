"""Small, explicit transactions against the existing Jui object store. No vault access."""

import json
import sqlite3
import uuid
from contextlib import contextmanager

from .catalog import STATE
from .downloads import Problem

DATABASE = STATE / "control.sqlite"
API_MODELS = {
    "gpt-6.3-astra": "GPT-6.3 Astra",
    "gpt-6.2-sol": "GPT-6.2 Sol",
    "gpt-6-luna": "GPT-6 Luna",
}
PRESETS = {
    "speech": {"asr": "cohere2"},
    "muse": {"code": "muse15", "reasoning": "muse15", "vision": "muse15"},
}


@contextmanager
def database(path, write=False):
    db = sqlite3.connect(
        path.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=4
    )
    try:
        with db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    finally:
        db.close()


def add_profiles(path=DATABASE):
    from jui.control_api import ModelInput

    with database(path, True) as db:
        providers = db.execute("""SELECT id FROM objects WHERE kind='provider'
            AND json_extract(data,'$.protocol')='openai' AND json_extract(data,'$.local')=0
            AND json_extract(data,'$.enabled')=1
            AND rtrim(json_extract(data,'$.base_url'), '/')='https://api.openai.com/v1'""").fetchall()
        if len(providers) != 1:
            raise Problem("provider")
        provider = providers[0][0]
        added = []
        for model, label in API_MODELS.items():
            if db.execute(
                """SELECT 1 FROM objects WHERE kind='model'
                    AND json_extract(data,'$.provider_id')=? AND json_extract(data,'$.model_id')=?""",
                (provider, model),
            ).fetchone():
                continue
            row = ModelInput(
                name="OpenAI · " + label,
                provider_id=provider,
                model_id=model,
                context=65536,
                max_tokens=4096,
                temperature=1.0,
                stream=True,
                capabilities=["text"],
            ).model_dump()
            row["id"] = uuid.uuid4().hex
            db.execute(
                "INSERT INTO objects(kind,id,data) VALUES('model',?,?)",
                (row["id"], json.dumps(row, ensure_ascii=False)),
            )
            added.append(model)
    return added


def roles(db):
    result = db.execute(
        "SELECT data FROM objects WHERE kind='roles' AND id='global'"
    ).fetchone()
    if not result:
        raise Problem("store")
    return json.loads(result[0])


def read_preset(db, key):
    row = db.execute(
        "SELECT data FROM objects WHERE kind='model_center_undo' AND id=?", (key,)
    ).fetchone()
    return json.loads(row[0]) if row else None


def switch(key, undo, path=DATABASE):
    if key not in PRESETS:
        raise Problem("unknown")
    with database(path, True) as db:
        current = roles(db)
        bindings = current["bindings"]
        target = PRESETS[key]
        saved = read_preset(db, key)
        if undo:
            if saved is None or any(bindings.get(k) != v for k, v in target.items()):
                raise Problem("changed")
            target = saved
        elif all(bindings.get(k) == v for k, v in target.items()):
            return
        for role, ref in target.items():
            if not ref:
                continue
            row = db.execute(
                """SELECT m.data,json_extract(p.data,'$.local'),json_extract(p.data,'$.enabled')
                    FROM objects m JOIN objects p ON p.kind='provider' AND p.id=json_extract(m.data,'$.provider_id')
                    WHERE m.kind='model' AND m.id=?""",
                (ref,),
            ).fetchone()
            if not row or not row[1] or not row[2]:
                raise Problem("profile")
            model = json.loads(row[0])
            needed = "text" if role in ("code", "reasoning") else role
            if not model.get("enabled") or needed not in model["capabilities"]:
                raise Problem("profile")
        previous = {k: bindings[k] for k in target if k in bindings}
        if undo:
            for k in PRESETS[key]:
                bindings.pop(k, None)
            db.execute(
                "DELETE FROM objects WHERE kind='model_center_undo' AND id=?", (key,)
            )
        else:
            db.execute(
                "INSERT OR REPLACE INTO objects VALUES('model_center_undo',?,?)",
                (key, json.dumps(previous)),
            )
        bindings.update(target)
        db.execute(
            "UPDATE objects SET data=? WHERE kind='roles' AND id='global'",
            (json.dumps(current),),
        )


def summary(path=DATABASE):
    with database(path) as db:
        current = roles(db)
        bindings = current["bindings"]
        names = dict(
            db.execute(
                "SELECT id,json_extract(data,'$.name') FROM objects WHERE kind='model'"
            )
        )
        cloud = dict(
            db.execute("""SELECT json_extract(m.data,'$.model_id'),json_extract(m.data,'$.enabled')
             FROM objects m JOIN objects p ON p.id=json_extract(m.data,'$.provider_id')
             WHERE p.kind='provider' AND m.kind='model' AND json_extract(p.data,'$.protocol')='openai'
             AND rtrim(json_extract(p.data,'$.base_url'), '/')='https://api.openai.com/v1'""")
        )
        presets = {}
        for key, target in PRESETS.items():
            active = all(bindings.get(k) == v for k, v in target.items())
            presets[key] = (
                "undo"
                if active and read_preset(db, key) is not None
                else "active"
                if active
                else "set"
            )
        return {
            "presets": presets,
            "bindings": {k: names.get(ref, "") for k, ref in bindings.items()},
            "agents": {
                k: names.get(ref, "") for k, ref in current.get("agents", {}).items()
            },
            "cloud": [
                {
                    "id": mid,
                    "name": label,
                    "present": mid in cloud,
                    "enabled": bool(cloud.get(mid)),
                }
                for mid, label in API_MODELS.items()
            ],
            "qwen_bound": any(
                "qwen38"
                in list(value.get("bindings", {}).values())
                + list(value.get("agents", {}).values())
                for value in (
                    json.loads(row[0])
                    for row in db.execute(
                        "SELECT data FROM objects WHERE kind IN ('workspace_roles','roles')"
                    )
                )
            ),
        }


if __name__ == "__main__":
    print("Added:", add_profiles())
