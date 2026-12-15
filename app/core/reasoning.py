from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

from agent_framework import (
    ChatContext,
    ChatMiddleware,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    Message,
)

_OPEN_THINK_TAG = "<think>"
_CLOSE_THINK_TAG = "</think>"
_CLOSED_THINK_RE = re.compile(
    r"<think>.*?</think>",
    flags=re.IGNORECASE | re.DOTALL,
)
_UNCLOSED_THINK_RE = re.compile(
    r"<think>.*|<think\Z",
    flags=re.IGNORECASE | re.DOTALL,
)
_INTERNAL_XML_TAG_RE = re.compile(
    r"</?\s*(?:user_document|untrusted_web_source)\b[^>]*>",
    flags=re.IGNORECASE,
)
SOURCE_PREFIX_CITATION_RE = re.compile(
    r"\[\s*source#([^\]\n]{1,160})\]",
    flags=re.IGNORECASE,
)
_UNCLOSED_SOURCE_PREFIX_RE = re.compile(
    r"\[\s*source#([^\]\n]*)",
    flags=re.IGNORECASE,
)
_STREAM_INTERNAL_TAG_PREFIXES: tuple[str, ...] = (
    "<user_document",
    "</user_document",
    "<untrusted_web_source",
    "</untrusted_web_source",
)


def _normalize_bare_source_citation(match: re.Match[str]) -> str:
    rest = match.group(1).strip()
    if "#" in rest or "." in rest:
        return f"[{rest}]"
    return ""


def _normalize_unclosed_source_citation(match: re.Match[str]) -> str:
    rest = match.group(1).strip()
    return f"[{rest}" if rest else ""


def strip_internal_markup(text: str) -> str:
    """Remove leaked <user_document>/<untrusted_web_source> wrapper tags and [source#...] prefixes."""
    if not text:
        return text
    cleaned = _INTERNAL_XML_TAG_RE.sub("", text)
    cleaned = SOURCE_PREFIX_CITATION_RE.sub(_normalize_bare_source_citation, cleaned)
    cleaned = _UNCLOSED_SOURCE_PREFIX_RE.sub(_normalize_unclosed_source_citation, cleaned)
    if cleaned == text:
        return text
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def strip_reasoning_thoughts(text: str) -> str:
    """Remove all <think>...</think> blocks and safely drop truncated unclosed <think> tails."""
    if not text or "<think" not in text.lower():
        return text
    cleaned = _CLOSED_THINK_RE.sub("", text)
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    return cleaned.strip() if cleaned != text else text


def strip_reasoning_and_markup(text: str) -> str:
    """Strip <think> blocks and leaked internal XML/[source#...] markup in one pass."""
    return strip_internal_markup(strip_reasoning_thoughts(text))


def truncated_reasoning_fallback(*, is_vietnamese: bool) -> str:
    if is_vietnamese:
        return (
            "Mô hình đã chạm giới hạn độ dài khi đang suy nghĩ nên chưa kịp hoàn tất câu trả lời. "
            "Vui lòng thử hỏi ngắn gọn hoặc cụ thể hơn."
        )
    return (
        "The model reached its output limit while reasoning before completing an answer. "
        "Please try a shorter or more specific prompt."
    )


def sanitize_reply_text(raw_text: str, *, user_message: str) -> str:
    """Strip <think> blocks and internal markup tags, returning a language-matched fallback if empty."""
    clean = strip_reasoning_and_markup(raw_text or "")
    if clean.strip():
        return clean
    from app.rag.retriever import is_vietnamese_text

    return truncated_reasoning_fallback(is_vietnamese=is_vietnamese_text(user_message))


def extract_first_json_value(
    text: str,
    expected_type: type[dict[str, Any]] | type[list[Any]],
) -> Any | None:
    """Scan opener positions with JSONDecoder so non-JSON braces/brackets in prose never corrupt parsing."""
    opener = "{" if expected_type is dict else "["
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        idx = text.find(opener, pos)
        if idx == -1:
            return None
        try:
            parsed, _ = decoder.raw_decode(text, idx)
            if isinstance(parsed, expected_type):
                return parsed
        except json.JSONDecodeError:
            pass
        pos = idx + 1


class ReasoningStreamFilter:
    """Stateful token-stream filter withholding <think>...</think> spans in real time."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False
        self._emitted_any = False

    @property
    def emitted_any(self) -> bool:
        return self._emitted_any

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buf += chunk
        out: list[str] = []

        while self._buf:
            if self._in_think:
                lt = self._buf.find("<")
                if lt == -1:
                    self._buf = ""
                    break
                if lt > 0:
                    self._buf = self._buf[lt:]
                sub_low = self._buf.lower()
                if sub_low.startswith(_CLOSE_THINK_TAG):
                    self._buf = self._buf[len(_CLOSE_THINK_TAG) :]
                    self._in_think = False
                    continue
                if _CLOSE_THINK_TAG.startswith(sub_low):
                    break
                self._buf = self._buf[1:]
                continue

            if not self._emitted_any:
                self._buf = self._buf.lstrip()
                if not self._buf:
                    break

            lt = self._buf.find("<")
            lb = self._buf.find("[")
            if lt == -1 and lb == -1:
                out.append(self._buf)
                self._emitted_any = True
                self._buf = ""
                break

            if lb != -1 and (lt == -1 or lb < lt):
                if lb > 0:
                    out.append(self._buf[:lb])
                    self._emitted_any = True
                    self._buf = self._buf[lb:]
                after_lb = self._buf[1:]
                stripped_after = after_lb.lstrip(" \t")
                if not stripped_after:
                    if len(after_lb) <= 8:
                        break
                    out.append("[")
                    self._emitted_any = True
                    self._buf = after_lb
                    continue
                low_after = stripped_after.lower()
                if low_after.startswith("source#"):
                    rest_after = stripped_after[len("source#") :]
                    rb = rest_after.find("]")
                    nl = rest_after.find("\n")
                    if rb != -1 and (nl == -1 or rb < nl):
                        inner = rest_after[:rb].strip()
                        if "#" in inner or "." in inner:
                            out.append(f"[{inner}]")
                            self._emitted_any = True
                        self._buf = rest_after[rb + 1 :]
                        continue
                    if nl != -1 and (rb == -1 or nl < rb):
                        before_nl = rest_after[:nl].strip()
                        if before_nl:
                            out.append(f"[{before_nl}")
                            self._emitted_any = True
                        self._buf = rest_after[nl:]
                        continue
                    if len(rest_after) > 160:
                        out.append("[")
                        self._emitted_any = True
                        self._buf = rest_after.lstrip(" \t")
                        continue
                    break
                if "source#".startswith(low_after):
                    break
                out.append("[")
                self._emitted_any = True
                self._buf = after_lb
                continue

            if lt > 0:
                out.append(self._buf[:lt])
                self._emitted_any = True
                self._buf = self._buf[lt:]

            sub_low = self._buf.lower()
            if sub_low.startswith(_OPEN_THINK_TAG):
                self._buf = self._buf[len(_OPEN_THINK_TAG) :]
                self._in_think = True
                continue
            if _OPEN_THINK_TAG.startswith(sub_low):
                break

            if sub_low.startswith(_STREAM_INTERNAL_TAG_PREFIXES):
                gt = self._buf.find(">")
                if gt == -1:
                    break
                self._buf = self._buf[gt + 1 :]
                continue
            if any(prefix.startswith(sub_low) for prefix in _STREAM_INTERNAL_TAG_PREFIXES):
                break

            out.append("<")
            self._emitted_any = True
            self._buf = self._buf[1:]

        return "".join(out)

    def flush(self) -> str:
        if self._in_think or not self._buf:
            self._buf = ""
            return ""
        tail = self._buf
        self._buf = ""
        low_tail = tail.lower()
        if len(tail) >= 2 and (
            _OPEN_THINK_TAG.startswith(low_tail)
            or low_tail.startswith(_STREAM_INTERNAL_TAG_PREFIXES)
            or any(prefix.startswith(low_tail) for prefix in _STREAM_INTERNAL_TAG_PREFIXES)
        ):
            return ""
        tail = strip_internal_markup(tail)
        if not self._emitted_any:
            tail = tail.lstrip()
        if tail:
            self._emitted_any = True
        return tail


def _has_tool_call(resp: ChatResponse) -> bool:
    return any(
        getattr(c, "type", "") == "function_call"
        for msg in (resp.messages or [])
        for c in (msg.contents or [])
    )


def attach_reasoning_stream_filter(context: ChatContext) -> None:
    """Attach real-time <think>...</think> update & final-response filters to a streaming ChatContext."""
    thought_filter = ReasoningStreamFilter()

    def _filter_stream_update(update: ChatResponseUpdate) -> ChatResponseUpdate:
        raw_contents = list(update.contents or [])
        has_text = any(getattr(c, "type", "") == "text" for c in raw_contents)
        is_terminal = update.finish_reason is not None
        if not has_text and not is_terminal:
            return update
        new_contents: list[Content] = []
        for item in raw_contents:
            if getattr(item, "type", "") == "text":
                cleaned_chunk = thought_filter.feed(getattr(item, "text", "") or "")
                if cleaned_chunk:
                    new_contents.append(Content.from_text(cleaned_chunk))
            else:
                new_contents.append(item)
        if is_terminal:
            flushed = thought_filter.flush()
            if flushed:
                new_contents.append(Content.from_text(flushed))
        update.contents = new_contents
        return update

    def _sanitize_stream_final(resp: ChatResponse) -> ChatResponse:
        if _has_tool_call(resp):
            return resp
        raw_txt = resp.text or ""
        clean_txt = strip_reasoning_and_markup(raw_txt)
        if clean_txt == raw_txt:
            return resp
        return ChatResponse(
            messages=[Message(role="assistant", contents=[Content.from_text(clean_txt)])]
        )

    context.stream_update_transforms.append(_filter_stream_update)
    context.stream_result_transforms.append(_sanitize_stream_final)


class ReasoningSanitizerMiddleware(ChatMiddleware):
    """Strips <think>...</think> blocks from non-conversational helper/planner agents."""

    async def process(
        self,
        context: ChatContext,
        call_next: Callable[[], Awaitable[None]],
    ) -> None:
        if context.stream:
            attach_reasoning_stream_filter(context)
            await call_next()
            return
        await call_next()
        if isinstance(context.result, ChatResponse) and not _has_tool_call(context.result):
            raw_txt = context.result.text or ""
            clean_txt = strip_reasoning_and_markup(raw_txt)
            if clean_txt != raw_txt:
                context.result = ChatResponse(
                    messages=[Message(role="assistant", contents=[Content.from_text(clean_txt)])]
                )
