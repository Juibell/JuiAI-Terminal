"""Deterministic routing hints. Only inspect the current user turn."""

import re

from .config import ROOT
from .control_local_models import MUSE_ID, QWEN_ID, managed_model, muse_ready

# A shortcut may skip delegation, but never grant a tool permission. Ambiguous
# operations go through the existing structured planner and approval broker.
_MENTION = re.compile(r"^@(openclaw|opencode|hermes)(?=[\s:：])", re.IGNORECASE)
_OFFLINE = re.compile(
    r"(?:不要|不用|无需|禁止|别|不允许|不必|不)(?:再|去|进行)?(?:联网|上网|搜索|查网)|仅本地|离线|"
    r"\b(?:offline|local only|(?:do not|don't|never|without|no) (?:use |using )?(?:the )?"
    r"(?:web|network|internet|search\w*|brows\w*|look(?:ing)? up))\b", re.IGNORECASE,
)
_LOCAL_CONTEXT = re.compile(
    r"工作区|项目|文件|仓库|本地|本机|电脑|磁盘|桌面|提交记录|聊天记录|代码库|[a-z]:[\\/]|"
    r"\b(?:workspace|repo(?:sitory)?|project|files?|folder|desktop|local|commits?|history)\b", re.IGNORECASE,
)
_WEB = re.compile(
    r"联网|上网|网上查|查网|搜一下|搜索|网页|公网|资料来源|引用来源|查新闻|最新|今天的|实时行情|"
    r"\b(?:search (?:the )?(?:web|internet|online|for)|web (?:search|lookup)|browse the web|look up|"
    r"latest|today(?:'s)?|current news|find sources|cite sources)\b", re.IGNORECASE,
)
_ACTION = re.compile(
    r"项目|仓库|工作区|文件|磁盘|电脑|桌面|浏览器|本机|终端|执行|运行|读写|写入|保存到|"
    r"打开|下载|安装|部署|提交|推送|删除|重命名|修改|修复|检查更新|联网|搜索|检索|查找|"
    r"https?://|[a-z]:[\\/]|(?:^|\s)@(?:openclaw|opencode|hermes|sakana)\b|"
    r"\b(?:repo(?:sitory)?|project|workspace|file[s]?|folder|desktop|browser|terminal|execute|run|"
    r"open|install|download|deploy|commit|push|delete|rename|edit|patch|fix|save|search|"
    r"research|browse|look up)\b", re.IGNORECASE,
)
_SIMPLE = re.compile(
    r"(?:你好呀?|嗨|哈[啰喽]|在吗|早上好|晚上好|晚安|谢谢你?|多谢|不客气|"
    r"hi|hello|hey|good (?:morning|evening|night)|thanks|thank you)"
    r"(?:[，, ]*(?:jui|jui ai))?[。！!,.，?？~～ ]*", re.IGNORECASE,
)
_MATH = re.compile(r"(?:请问|计算|算一下|what is )?[\d. ()+\-*/×÷%]+(?:等于多少|是多少|是多少呢|=)?[？?。 ]*", re.IGNORECASE)
_CODE = re.compile(
    r"^(?:请|请你|帮我|请帮我|给我|能否|可以)?(?:用.{1,18})?(?:写|生成|设计|实现|给出|提供|编写)"
    r".{0,80}(?:函数|代码|算法|正则|脚本|示例程序|类的示例|单元测试)|"
    r"^(?:please )?(?:write|implement|generate|show|create|give me)\b.{0,100}"
    r"\b(?:function|code|algorithm|regex|script|snippet|unit test)\b", re.IGNORECASE,
)
_REASONING = re.compile(
    r"^(?:请|帮我|请帮我)?(?:深入分析|深度分析|详细推导|逐步推导|严谨证明|证明以下|审查这段|分析这段)|"
    r"^(?:please )?(?:derive|prove|analy[sz]e in depth|review this (?:code|snippet))\b", re.IGNORECASE,
)
_DIRECT = re.compile(
    r"^(?:请|帮我|请帮我)?(?:解释一下|解释下|翻译|润色|改写|概括以下|总结这段|什么是)|"
    r"^(?:please )?(?:translate|rephrase|paraphrase|explain|summarize this)\b", re.IGNORECASE,
)


_LANGUAGES = {
    "eng": ("英文", "英语", "english"), "cmn": ("中文", "汉语", "简体中文", "chinese", "simplified chinese"),
    "jpn": ("日文", "日语", "japanese"), "kor": ("韩文", "韩语", "korean"),
    "fra": ("法文", "法语", "french"), "deu": ("德文", "德语", "german"),
    "spa": ("西班牙文", "西班牙语", "西语", "spanish"),
}
_CODES = {name: code for code, names in _LANGUAGES.items() for name in names}
_LANG = "|".join(_CODES)
_TRANSLATE = re.compile(
    r"^(?:(?:请你?|请帮我|帮我|please)\s*)?(?:(?P<quality>高质量|快速|quickly|high quality)\s*)?"
    rf"(?:(?:把|将)?(?:下面|以下)?的?(?:这|下)?(?:句子|文字|文本|句话|段话|段文字)?\s*(?P<zh>{_LANG})?"
    rf"(?:翻译|译)(?:成|为|到|至)\s*|translate\s+(?:this\s+)?(?:from\s+(?P<en>{_LANG})\s+)?(?:into|to)\s+)"
    rf"(?P<target>{_LANG})[ \t]*(?:[:：]|\n)\s*(?P<body>.+)$", re.IGNORECASE | re.DOTALL,
)
_QUOTED_TRANSLATE = re.compile(
    r'^(?:请|请帮我|帮我|please\s+)?(?:把|将|translate\s+)["“「](?P<body>[^"”」]+)["”」]\s*'
    rf'(?:(?:翻译|译)(?:成|为|到)|into\s+|to\s+)(?P<target>{_LANG})[。.]?$', re.IGNORECASE | re.DOTALL,
)
_COMPLEX = re.compile(
    r"比较|对比|评估|权衡|优缺点|利弊|分步骤|先.{2,100}(?:再|然后)|"
    r"\b(?:compare|evaluate|trade-?offs?|pros and cons|step.by.step|and then|first\b.{2,100}\bthen)\b",
    re.IGNORECASE | re.DOTALL,
)


def translation_request(prompt):
    """Only explicit translation of inline text, never a file or previous-turn reference."""
    text = prompt.strip()
    match = _TRANSLATE.fullmatch(text) or _QUOTED_TRANSLATE.fullmatch(text)
    if not match:
        return None
    parts = match.groupdict()
    body = parts["body"].strip()
    source = _CODES.get((parts.get("zh") or parts.get("en") or "").lower())
    if not source:
        if re.search(r"[ぁ-ヿ]", body):
            source = "jpn"
        elif re.search(r"[가-힣]", body):
            source = "kor"
        elif re.search(r"[一-鿿]", body):
            source = "cmn"
        elif re.search("[a-zA-Z]", body) and not re.search(r"[^\x00-\x7f\s.,!?‘’“”]", body):
            source = "eng"
    return {"text": body, "source": source, "target": _CODES[parts["target"].lower()],
            "quality": (parts.get("quality") or "").lower()}


_NO_TOOLS = re.compile(
    r"(?:不用|无需|不要|禁止|不准|不需要)(?:调用|使用|执行)?(?:任何)?工具|"
    r"\b(?:no tools?|without (?:using )?(?:any )?tools?|(?:do not|don't) (?:use|call) (?:any )?tools?)\b",
    re.IGNORECASE,
)


def text_only_request(prompt):
    return bool(_NO_TOOLS.search(prompt)) and not prompt.lstrip().startswith("@")


def complex_request(prompt):
    text = prompt.strip()
    return (not text.startswith("@") and not _DIRECT.match(text)
            and (len(text) >= 360 or bool(_COMPLEX.search(text))))


def simple_exchange(text):
    return bool(_SIMPLE.fullmatch(text) or (
        len(text) < 160 and any(c.isdigit() for c in text) and _MATH.fullmatch(text)
    ))


def skip_auto_search(prompt):
    text = prompt.strip()
    return simple_exchange(text) or bool(_OFFLINE.search(text))


def needs_web(prompt):
    text = prompt.strip()
    if _OFFLINE.search(text) or _LOCAL_CONTEXT.search(text) or _CODE.match(text) or _DIRECT.match(text):
        return False
    return bool(_WEB.search(text))


def classify(prompt, has_image):
    text = prompt.strip()
    if re.match(r"^@sakana(?:[- ]code)?(?=[\s:：]|$)", text, re.IGNORECASE):
        raise ValueError("Use Sakana Code in Agents to confirm cloud submission.")
    mention = _MENTION.match(text)
    if mention and text[mention.end():].lstrip(" \t\n:："):
        return mention[1].lower()
    if _ACTION.search(text):
        return "plan"
    if not has_image and _DIRECT.match(text):
        return "direct"
    if not has_image and _CODE.match(text):
        return "code"
    if _WEB.search(text):
        return "plan"
    if has_image:
        return "vision"
    if simple_exchange(text):
        return "direct"
    if _REASONING.match(text):
        return "reasoning"
    return "plan"


def _installed(identity):
    if identity == MUSE_ID:
        return muse_ready()
    directory = ROOT / "02_Models"
    weights = directory / "Qwen4-35B-A3B-Uncensored/Qwen4-35B-A3B-Uncensored-Q8_0.gguf"
    try:
        return (
            weights.stat().st_size == 59993231712
            and (directory / "Runtimes/llama-b12977-cuda13.5/llama-server.exe").is_file()
            and (ROOT / "Start-Qwen4.ps1").is_file()
            and (ROOT / "Start-LocalGGUF.ps1").is_file()
        )
    except OSError:
        return False


def local_candidate(store, identity, role):
    """Only opt into a verified built-in profile, never an imported or cloud endpoint."""
    try:
        profile = store.resolve(role, override=identity)
    except (ValueError, KeyError):
        return None
    if (profile["provider"].get("local") and managed_model(profile) == identity
            and _installed(identity)):
        return profile
    return None


def preferred_reply(store, roles, main, intent, manual):
    if manual or intent not in {"code", "reasoning"} or not main["provider"].get("local"):
        return None
    if roles["bindings"].get(intent):
        bound = store.resolve(intent, roles)
        return bound if bound["provider"].get("local") else None
    if main["id"] != "bonsai":
        return None
    return local_candidate(store, QWEN_ID if intent == "code" else MUSE_ID, intent)


def vision_profile(store, roles, main):
    if roles["bindings"].get("vision"):
        return store.resolve("vision", roles)
    if "vision" in main["capabilities"] and main["provider"].get("local"):
        return main
    vision = local_candidate(store, MUSE_ID, "vision")
    if not vision:
        raise ValueError("Model role is not configured: vision")
    return vision
