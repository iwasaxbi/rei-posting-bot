# Powered by @PROAXBI
# Don't Remove Credit
# Telegram Channel @PROAXBI

import re
from typing import Iterable

# Explicit / adult keywords that trigger Telegram & iOS channel restrictions
_EXPLICIT_WORDS = (
    "sex",
    "sexual",
    "sexually",
    "sexy",
    "hentai",
    "nude",
    "nudes",
    "nudity",
    "naked",
    "explicit",
    "porn",
    "pornhwa",
    "pornography",
    "pornographic",
    "nsfw",
    "smut",
    "erotic",
    "erotica",
    "ecchi",
    "incest",
    "rape",
    "raped",
    "raping",
    "milf",
    "orgasm",
    "orgy",
    "bdsm",
    "fetish",
    "fuck",
    "fucking",
    "fucked",
    "pussy",
    "dick",
    "cock",
    "boobs",
    "tits",
    "nipples",
    "vagina",
    "penis",
    "blowjob",
    "handjob",
    "cum",
    "cumming",
    "whore",
    "slut",
    "prostitute",
    "prostitution",
    "stripper",
    "threesome",
    "foursome",
    "uncensored",
)

# Exact special tokens (non-word-boundary symbols like 18+ / R-18)
_SPECIAL_PATTERNS = (
    (re.compile(r"\b18\s*\+", re.IGNORECASE), "18*"),
    (re.compile(r"\bR-?18\b", re.IGNORECASE), "R-1*"),
    (re.compile(r"\bNC-?17\b", re.IGNORECASE), "NC-1*"),
)

# Single compiled regex sorted longest-first to avoid partial matches
_WORD_REGEX = re.compile(
    r"\b(" + "|".join(re.escape(w) for w in sorted(_EXPLICIT_WORDS, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


def _mask_word(match: re.Match) -> str:
    """Replaces interior vowel(s) or middle char with '*' while preserving original case."""
    word = match.group(0)
    if len(word) <= 2:
        return word[0] + "*"
    if len(word) == 3:
        return f"{word[0]}*{word[2]}"

    # Mask vowels inside the word (excluding first and last char) for clean readability
    chars = list(word)
    masked = False
    for i in range(1, len(chars) - 1):
        if chars[i].lower() in "aeiou":
            chars[i] = "*"
            masked = True

    if not masked:
        mid = len(chars) // 2
        chars[mid] = "*"

    return "".join(chars)


def censor_text(text: str) -> str:
    """
    Censors explicit/adult keywords in titles, captions, and synopses
    to prevent Telegram/iOS channel restrictions.
    """
    if not text:
        return ""

    cleaned = _WORD_REGEX.sub(_mask_word, str(text))
    for pattern, replacement in _SPECIAL_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def censor_genres(genres: Iterable[str]) -> list[str]:
    """Censors explicit genre tags while preserving order."""
    if not genres:
        return []
    return [censor_text(str(g).strip()) for g in genres if str(g).strip()]