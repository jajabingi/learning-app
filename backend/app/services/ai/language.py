"""Target language for generated content. One rule for every language: no per-language branches.

A language is a BCP-47 code (``en``, ``he``, ``es``, ``pt-BR``, ``zh-Hant``...). Known codes get a readable name for the
prompt; any other valid code is passed to the model as the code itself, which models understand.
"""
import re
from typing import Annotated

from pydantic import StringConstraints

BCP47 = r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,3}$"
LanguageCode = Annotated[str, StringConstraints(pattern=BCP47, max_length=35)]

LANGUAGE_NAMES = {
    "ar": "Arabic", "bg": "Bulgarian", "bn": "Bengali", "ca": "Catalan", "cs": "Czech", "da": "Danish", "de": "German",
    "el": "Greek", "en": "English", "es": "Spanish", "et": "Estonian", "fa": "Persian", "fi": "Finnish", "fr": "French",
    "he": "Hebrew", "hi": "Hindi", "hr": "Croatian", "hu": "Hungarian", "id": "Indonesian", "it": "Italian",
    "ja": "Japanese", "ko": "Korean", "lt": "Lithuanian", "lv": "Latvian", "ms": "Malay", "nl": "Dutch",
    "no": "Norwegian", "pl": "Polish", "pt": "Portuguese", "pt-BR": "Brazilian Portuguese", "ro": "Romanian",
    "ru": "Russian", "sk": "Slovak", "sl": "Slovenian", "sr": "Serbian", "sv": "Swedish", "sw": "Swahili", "ta": "Tamil",
    "th": "Thai", "tr": "Turkish", "uk": "Ukrainian", "ur": "Urdu", "vi": "Vietnamese", "zh": "Chinese",
    "zh-Hans": "Simplified Chinese", "zh-Hant": "Traditional Chinese",
}
_BY_LOWER = {k.lower(): v for k, v in LANGUAGE_NAMES.items()}


def language_name(code: str) -> str:
    """Readable name for a BCP-47 code: the full tag if known, else its primary language, else the code itself."""
    code = (code or "").strip()
    if not re.match(BCP47, code):
        raise ValueError(f"Not a language code: {code!r}")
    low = code.lower()
    return _BY_LOWER.get(low) or _BY_LOWER.get(low.split("-")[0]) or f"the language with BCP-47 code {code}"


def language_rule(code: str | None) -> str:
    """The prompt sentence that sets the output language. ``None`` means: follow the language of the material."""
    keep = ("Keep mathematical formulas (LaTeX), code, symbols, units and standard acronyms (e.g. NPV, DNA, HTTP) "
            "as they are. ")
    if not code:
        return "Write all learner-facing text in the same language as the material. " + keep
    return f"Write ALL learner-facing text in {language_name(code)}. " + keep
