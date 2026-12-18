from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

_LEADING_GREETINGS: frozenset[str] = frozenset(
    {"hey", "hay", "ok", "okay", "hi", "hello", "nay", "oi", "e", "a", "chao", "ban", "em", "anh", "chi", "bac"}
)
_TRAILING_VOCATIVES: frozenset[str] = frozenset({"oi", "a", "nha", "nhe"})
_CONVERSATION_END_PHRASES: frozenset[str] = frozenset(
    {
        "cam on",
        "cam on a",
        "cam on nhe",
        "cam on nha",
        "cam on nhieu",
        "cam on ban",
        "cam on ban nhe",
        "cam on ban nha",
        "thoi",
        "thoi a",
        "thoi nhe",
        "thoi nha",
        "dung lai",
        "tam biet",
        "tam biet nhe",
        "tam biet nha",
        "khong can nua",
        "thank you",
        "thanks",
        "stop",
        "bye",
        "goodbye",
    }
)
_TOKEN_RE = re.compile(r"\S+")


@dataclass(frozen=True, slots=True)
class WakeMatch:
    matched: bool
    matched_phrase: str = ""
    command: str = ""


def normalize_token(text: str) -> str:
    """Lowercase, map Vietnamese đ->d, strip diacritics and edge punctuation."""
    replaced = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFD", replaced)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    cleaned = re.sub(r"[^0-9a-zA-Z]+", "", stripped).lower()
    return cleaned


def normalize_text(text: str) -> str:
    tokens = [normalize_token(m.group(0)) for m in _TOKEN_RE.finditer(text or "")]
    return " ".join(t for t in tokens if t)


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _tokens_fuzzy_equal(spoken: str, target: str) -> bool:
    if not spoken or not target:
        return False
    if spoken == target:
        return True
    max_len = max(len(spoken), len(target))
    if max_len <= 3:
        return False
    if abs(len(spoken) - len(target)) > 2:
        return False
    dist = _levenshtein(spoken, target)
    if max_len <= 6:
        return dist <= 1
    return dist <= 2


def _strip_edge_punctuation(text: str) -> str:
    return text.strip(" \t\r\n,.;:!?-–—\"'()[]{}")


def match_wake_name(
    transcript: str,
    wake_name: str,
    wake_aliases: Sequence[str] = (),
) -> WakeMatch:
    """Match Vietnamese/English wake name or alias at the start of an utterance.

    Supports diacritic-insensitive matching, punctuation stripping, optional greeting
    prefixes ("hey", "ok", "này"), optional Vietnamese vocative ("ơi"), and light
    edit-distance tolerance for STT variations.
    """
    raw_text = str(transcript or "").strip()
    if not raw_text:
        return WakeMatch(matched=False)

    # Extract spans of non-whitespace tokens preserving original character indices
    spans: list[tuple[str, int, int]] = []
    for m in _TOKEN_RE.finditer(raw_text):
        norm = normalize_token(m.group(0))
        if norm:
            spans.append((norm, m.start(), m.end()))
    if not spans:
        return WakeMatch(matched=False)

    candidates: list[tuple[str, list[str]]] = []
    seen_norm: set[tuple[str, ...]] = set()
    for phrase in (wake_name, *wake_aliases):
        clean_phrase = str(phrase or "").strip()
        if not clean_phrase:
            continue
        ptoks = [normalize_token(m.group(0)) for m in _TOKEN_RE.finditer(clean_phrase)]
        ptoks = [t for t in ptoks if t]
        if not ptoks:
            continue
        key = tuple(ptoks)
        if key not in seen_norm:
            seen_norm.add(key)
            candidates.append((clean_phrase, ptoks))

    # Longest phrases first so "Aegis ơi" takes precedence over "Aegis"
    candidates.sort(key=lambda item: (-len(item[1]), -sum(len(t) for t in item[1])))

    # Allow skipping up to 1 optional greeting prefix (e.g. "Hey Jarvis", "Này Aegis")
    # unless the candidate itself begins with that word (e.g. "Bác quản gia").
    start_offsets = [0]
    if len(spans) > 1 and spans[0][0] in _LEADING_GREETINGS:
        start_offsets.append(1)

    for offset in start_offsets:
        for orig_phrase, target_tokens in candidates:
            n = len(target_tokens)
            if offset + n > len(spans):
                continue
            # Require every token in the target phrase to fuzzy-match in order
            if all(
                _tokens_fuzzy_equal(spans[offset + i][0], target_tokens[i])
                for i in range(n)
            ):
                end_idx = offset + n
                # Also allow a joined-word variant like "aegisoi" isn't needed here,
                # strip an optional trailing Vietnamese vocative ("ơi") if it wasn't
                # already the final token of the wake phrase.
                if (
                    end_idx < len(spans)
                    and target_tokens[-1] not in _TRAILING_VOCATIVES
                    and spans[end_idx][0] in _TRAILING_VOCATIVES
                ):
                    end_idx += 1

                if end_idx < len(spans):
                    remainder = _strip_edge_punctuation(raw_text[spans[end_idx][1] :])
                else:
                    remainder = ""
                return WakeMatch(
                    matched=True,
                    matched_phrase=orig_phrase,
                    command=remainder,
                )

    # Also allow concatenated single-token STT output for 2-word wake phrases (e.g. "aegisoi")
    for offset in start_offsets:
        spoken_tok = spans[offset][0]
        for orig_phrase, target_tokens in candidates:
            if len(target_tokens) >= 2:
                joined = "".join(target_tokens)
                if _tokens_fuzzy_equal(spoken_tok, joined):
                    end_idx = offset + 1
                    remainder = (
                        _strip_edge_punctuation(raw_text[spans[end_idx][1] :])
                        if end_idx < len(spans)
                        else ""
                    )
                    return WakeMatch(
                        matched=True,
                        matched_phrase=orig_phrase,
                        command=remainder,
                    )

    return WakeMatch(matched=False)


def is_probable_self_echo(spoken_transcript: str, currently_speaking_text: str) -> bool:
    """Detect when a mic transcript during playback is merely our own TTS output."""
    norm_heard = normalize_text(spoken_transcript)
    norm_playing = normalize_text(currently_speaking_text)
    if not norm_heard or not norm_playing:
        return False
    if norm_heard in norm_playing:
        return True
    heard_words = norm_heard.split()
    playing_words = set(norm_playing.split())
    if not heard_words:
        return False
    overlap = sum(1 for w in heard_words if w in playing_words)
    return (overlap / len(heard_words)) >= 0.8


def is_conversation_end_phrase(transcript: str) -> bool:
    """Return True when the entire utterance is a standalone polite end-of-conversation phrase."""
    norm = normalize_text(transcript)
    return bool(norm and norm in _CONVERSATION_END_PHRASES)

