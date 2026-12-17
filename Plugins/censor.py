import re
from typing import Tuple

# ==========================================
# ◆ ANTI-BAN KEYWORD CENSOR (TELEGRAM / iOS SAFE)
# ==========================================
# Matches explicit keywords with word boundaries so normal words
# (e.g., "classic", "Sussex") are never accidentally altered.
_EXPLICIT_PATTERNS = [
    r"\buncensored\b",
    r"\bhentai\b",
    r"\bporn(?:o|ography|ographic)?\b",
    r"\bsex(?:ual|ually|y|ed|ing|es)?\b",
    r"\bnude(?:s|ity)?\b",
    r"\bnaked\b",
    r"\bexplicit\b",
    r"\berotic(?:a|ism)?\b",
    r"\bnsfw\b",
    r"\badult\b",
    r"\bincest\b",
    r"\brap(?:e|ed|ing|ist)\b",
    r"\bfuck(?:ed|ing|er|s)?\b",
    r"\bcock(?:s)?\b",
    r"\bdick(?:s)?\b",
    r"\bpussy\b",
    r"\bcum(?:ming|shot|s)?\b",
    r"\bboob(?:s|ies)?\b",
    r"\bbreast(?:s)?\b",
    r"\bnipple(?:s)?\b",
    r"\borgy\b",
    r"\borgasm(?:s|ic)?\b",
    r"\bbdsm\b",
    r"\bfetish(?:es)?\b",
    r"\bstripper(?:s)?\b",
    r"\bprostitut(?:e|es|ion)\b",
    r"\bwhore(?:s)?\b",
    r"\bslut(?:s|ty)?\b",
    r"\bmilf(?:s)?\b",
    r"\bthreesome(?:s)?\b",
    r"\bhandjob(?:s)?\b",
    r"\bblowjob(?:s)?\b",
    r"\banal\b",
    r"\bvagina(?:l|s)?\b",
    r"\bpenis(?:es)?\b",
    r"\b18\+",
]

_COMPILED_REGEX = re.compile("|".join(_EXPLICIT_PATTERNS), re.IGNORECASE)
_VOWELS = set("aeiouAEIOU")


def _mask_word(match: re.Match) -> str:
    """Replaces vowels (or middle characters if no vowels) with '*' to stay Telegram/iOS safe."""
    word = match.group(0)
    if word == "18+":
        return "18*"

    chars = list(word)
    masked_any = False

    # Mask all vowels except the very first character (keeps title readable)
    for idx in range(1, len(chars)):
        if chars[idx] in _VOWELS:
            chars[idx] = "*"
            masked_any = True

    # Fallback for consonant-only words (e.g., NSFW, BDSM)
    if not masked_any and len(chars) > 1:
        for idx in range(1, len(chars) - 1 if len(chars) > 2 else len(chars)):
            chars[idx] = "*"

    return "".join(chars)


def censor_text(text: str) -> str:
    """Censors explicit keywords in any string while preserving readability and formatting."""
    if not text:
        return ""
    return _COMPILED_REGEX.sub(_mask_word, str(text))


def censor_caption_fields(title: str, synopsis: str) -> Tuple[str, str]:
    """Convenience helper to sanitize both title and synopsis before posting."""
    return censor_text(title), censor_text(synopsis)
