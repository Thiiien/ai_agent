from __future__ import annotations

from typing import Literal

ExecutionMode = Literal["fast", "workflow_plan"]
RequestedMode = Literal["auto", "fast", "plan"]

MIN_AUTO_PLAN_CHARS = 120

_MULTI_STEP_SIGNALS = (
    "đối chiếu",
    "tổng hợp",
    "lập kế hoạch chi tiết",
    "phân tích toàn bộ",
    "so sánh và",
    "kết hợp từ",
    "synthesize",
    "compare and plan",
)

_CAPABILITY_DOMAINS: tuple[tuple[str, ...], ...] = (
    ("ghi chú", "sandbox", "tệp", "file", ".md", ".txt"),
    ("task", "công việc", "việc cần làm", "todo", "tồn đọng", "tuần tới", "ngày mai"),
    ("tài liệu", "kho tri thức", "knowledge", "pdf", "báo cáo", "trích dẫn"),
    ("ký ức", "hồ sơ", "sở thích", "memory"),
)


def select_execution_mode(
    message: str,
    mode: RequestedMode = "auto",
) -> ExecutionMode:
    """Route chat turns with a CPU-first bias toward single-agent execution."""
    if mode == "fast":
        return "fast"
    if mode == "plan":
        return "workflow_plan"

    clean = " ".join(message.split())
    if len(clean) < MIN_AUTO_PLAN_CHARS:
        return "fast"

    lower = clean.lower()
    if not any(sig in lower for sig in _MULTI_STEP_SIGNALS):
        return "fast"

    matched_domains = sum(
        1 for keywords in _CAPABILITY_DOMAINS if any(kw in lower for kw in keywords)
    )
    return "workflow_plan" if matched_domains >= 2 else "fast"
