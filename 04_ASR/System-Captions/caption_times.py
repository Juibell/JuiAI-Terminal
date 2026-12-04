"""Conservative checks for explicit English hours in Mandarin translation candidates."""

import re

_HOURS = [
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
]
_NUMBER = r"(?:1[0-2]|[1-9]|" + "|".join(_HOURS) + ")"
_EN = re.compile(
    r"\b(?:at|before|after|until|by|around)\s+(" + _NUMBER + r")\b", re.IGNORECASE
)
_ZH = re.compile(
    r"(?<![\d一二三四五六七八九十])([01]?\d|十一|十二|[一二两三四五六七八九十])\s*(?:点|點|时|時|:[0-5]\d)"
)
_HAN = dict(zip("一二三四五六七八九十", range(1, 11), strict=True)) | {
    "两": 2,
    "十一": 11,
    "十二": 12,
}


def spoken_hours(text):
    result = set()
    for m in _EN.finditer(text):
        # "At nine stations" is a count, not a time of day. Do not rerank it.
        tail = text[m.end() :].lstrip()
        if tail and not re.match(
            r"^(?:[.,!?;]|:00\b|o['’]clock\b|[ap]\.?m\b|in\b|and\b|this\b|tomorrow\b|today\b|tonight\b)",
            tail,
            re.IGNORECASE,
        ):
            continue
        token = m[1].lower()
        result.add(int(token) if token.isdigit() else 1 + _HOURS.index(token))
    return result if len(result) == 1 else set()


def has_clock(text):
    # Do not rewrite an existing time, including 24-hour or fractional formats.
    return bool(
        re.search(r"[\d〇零一二两三四五六七八九十]\s*(?:点|點|时|時|:\d)", text)
    )


def agrees(text, hours, transcript=""):
    values = {int(t) if t.isdigit() else _HAN[t] for t in _ZH.findall(text)}
    if re.search(
        r"\b(?:not|never|no|\w+n['’]?t)\b", transcript, re.IGNORECASE
    ) and not re.search("[不别沒没勿禁]", text):
        return False
    if re.search(r"\bbefore\b", transcript, re.IGNORECASE) and "前" not in text:
        return False
    if re.search(r"\bafter\b", transcript, re.IGNORECASE) and not re.search(
        "[后後]", text
    ):
        return False
    # Do not rank a candidate with additional, unsupported times higher.
    return bool(hours) and values == hours
