from __future__ import annotations

import re
from collections.abc import Awaitable, Callable

from agent_framework import (
    ChatContext,
    ChatMiddleware,
    ChatResponse,
    ChatResponseUpdate,
    Content,
    Message,
)

_CLOSED_THINK_RE = re.compile(
    r"<think(?:\s[^>]*)?>.*?</think\s*>",
    flags=re.IGNORECASE | re.DOTALL,
)
_UNCLOSED_THINK_RE = re.compile(
    r"<think(?:(?:\s[^>]*)?>.*|\s*\Z)",
    flags=re.IGNORECASE | re.DOTALL,
)


def strip_reasoning_thoughts(text: str) -> str:
    """Remove all <think>...</think> blocks and safely drop truncated unclosed <think> tails."""
    if not text or "<think" not in text.lower():
        return text
    cleaned = _CLOSED_THINK_RE.sub("", text)
    cleaned = _UNCLOSED_THINK_RE.sub("", cleaned)
    return cleaned.strip() if cleaned != text else text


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
                if "</think".startswith(sub_low):
                    break
                if sub_low.startswith("</think"):
                    rest = self._buf[7:]
                    stripped_rest = rest.lstrip()
                    if not stripped_rest:
                        if len(rest) <= 16:
                            break
                        self._buf = self._buf[1:]
                        continue
                    if stripped_rest.startswith(">"):
                        ws_len = len(rest) - len(stripped_rest)
                        self._buf = self._buf[7 + ws_len + 1 :]
                        self._in_think = False
                        continue
                self._buf = self._buf[1:]
                continue

            if not self._emitted_any:
                self._buf = self._buf.lstrip()
                if not self._buf:
                    break

            lt = self._buf.find("<")
            if lt == -1:
                out.append(self._buf)
                self._emitted_any = True
                self._buf = ""
                break
            if lt > 0:
                out.append(self._buf[:lt])
                self._emitted_any = True
                self._buf = self._buf[lt:]

            sub_low = self._buf.lower()
            if "<think".startswith(sub_low):
                break
            if sub_low.startswith("<think"):
                rest = self._buf[6:]
                stripped_rest = rest.lstrip()
                if not stripped_rest:
                    if len(rest) <= 16:
                        break
                    out.append("<")
                    self._emitted_any = True
                    self._buf = self._buf[1:]
                    continue
                if stripped_rest.startswith(">"):
                    ws_len = len(rest) - len(stripped_rest)
                    self._buf = self._buf[6 + ws_len + 1 :]
                    self._in_think = True
                    continue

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
        if len(tail) >= 2 and "<think".startswith(tail.lower()):
            return ""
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
        clean_txt = strip_reasoning_thoughts(raw_txt)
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
            clean_txt = strip_reasoning_thoughts(raw_txt)
            if clean_txt != raw_txt:
                context.result = ChatResponse(
                    messages=[Message(role="assistant", contents=[Content.from_text(clean_txt)])]
                )
