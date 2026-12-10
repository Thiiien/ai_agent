from app.agents.router import select_execution_mode


def test_router_explicit_modes_override_heuristics() -> None:
    assert select_execution_mode("Xin chào", mode="plan") == "workflow_plan"
    assert (
        select_execution_mode(
            "Hãy đọc toàn bộ ghi chú dự án, đối chiếu với danh sách task tồn đọng và tổng hợp báo cáo chi tiết tuần tới.",
            mode="fast",
        )
        == "fast"
    )


def test_router_auto_keeps_simple_queries_fast_and_escalates_true_multi_domain() -> None:
    # Contains "lập kế hoạch" + "task", but short 1-step command -> must stay 'fast' on CPU!
    assert (
        select_execution_mode("Tạo task lập kế hoạch họp sáng mai lúc 9h", mode="auto")
        == "fast"
    )

    # Long single-domain text without multi-domain orchestration -> stays 'fast'
    long_single = "Giải thích chi tiết cho tôi nguyên lý hoạt động của bộ chỉ mục FTS5 trong SQLite " * 3
    assert select_execution_mode(long_single, mode="auto") == "fast"

    # Long multi-domain synthesis (notes + tasks + detailed plan) -> escalates to 'workflow_plan'
    compound = (
        "Hãy đọc toàn bộ ghi chú kiến trúc trong sandbox của tôi, đối chiếu với danh sách "
        "các task đang tồn đọng cùng tài liệu báo cáo PDF để lập kế hoạch chi tiết cho tuần tới."
    )
    assert select_execution_mode(compound, mode="auto") == "workflow_plan"
