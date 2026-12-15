from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from agent_framework import tool
from pydantic import Field

from app.bridges.store import BridgeStore
from app.core.config import Settings
from app.security.access_policy import Principal
from app.tools.notes_files import truncate_tool_output


def build_connected_device_tools(
    user: Principal,
    settings: Settings,
    bridge_store: BridgeStore | None = None,
) -> list[Any]:
    resolved_store = bridge_store or BridgeStore(settings.data_dir / "ai_agent.db")

    @tool(
        description=(
            "Liệt kê danh mục hoặc đọc trạng thái hiện tại của các Connected Device "
            "(cảm biến, đèn, công tắc, điều hòa, khóa...) mà người dùng được cấp quyền qua Device Bridge."
        )
    )
    async def list_connected_devices(
        area: Annotated[
            str,
            Field(description="Lọc theo tên khu vực/phòng tùy chọn (để trống để xem tất cả)"),
        ] = "",
        device_id: Annotated[
            str,
            Field(description="Mã device_id cụ thể cần kiểm tra trạng thái (tùy chọn)"),
        ] = "",
    ) -> str:
        clean_did = device_id.strip()
        if clean_did:
            dev = await resolved_store.get_authorized_device_for_user(user, clean_did)
            return json.dumps(dev.model_dump(), ensure_ascii=False)

        devices = await resolved_store.list_connected_devices_for_user(user)
        clean_area = area.strip().casefold()
        if clean_area:
            devices = [d for d in devices if clean_area in d.area.casefold()]
        if not devices:
            return "Không có Connected Device nào trong phạm vi Access Policy được cấp."
        lines = [
            f"- {d.device_id} | {d.name} ({d.area or 'Chung'}) | type={d.control_type} "
            f"| state={d.state} | attrs={json.dumps(d.attributes, ensure_ascii=False)} | risk={d.risk_tier}"
            for d in devices
        ]
        return truncate_tool_output(
            "\n".join(lines),
            limit=settings.max_tool_output_chars,
        )

    @tool(
        description=(
            "Điều khiển một Connected Device thông qua Device Bridge "
            "('turn_on', 'turn_off', 'set_value', hoặc 'trigger')."
        )
    )
    async def control_connected_device(
        device_id: Annotated[
            str,
            Field(description="Mã device_id chuẩn của thiết bị (ví dụ: 'office_bridge:desk_lamp')"),
        ],
        action: Annotated[
            Literal["turn_on", "turn_off", "set_value", "trigger"],
            Field(description="Lệnh điều khiển: 'turn_on', 'turn_off', 'set_value', hoặc 'trigger'"),
        ],
        value: Annotated[
            str | float | int | bool | None,
            Field(description="Giá trị mục tiêu (bắt buộc khi action='set_value')"),
        ] = None,
    ) -> str:
        updated = await resolved_store.execute_device_action(
            user,
            device_id=device_id,
            action=action,
            value=value,
            transport=settings._bridge_transport,
        )
        return (
            f"Đã thực thi '{action}' trên '{updated.name}' ({updated.device_id}): "
            f"state={updated.state}, attributes={json.dumps(updated.attributes, ensure_ascii=False)}"
        )

    return [list_connected_devices, control_connected_device]
