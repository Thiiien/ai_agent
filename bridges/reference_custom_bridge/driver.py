from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from bridges.sdk import AegisDeviceBridge, BridgeActionError, DeviceState


@dataclass
class WorkbenchHardwareBoard:
    """In-memory model of a custom ESP32 / RS-485 lab workbench controller."""

    co2_ppm: int = 415
    lamp_on: bool = False
    fan_pwm_percent: int = 0
    vault_locked: bool = True
    vault_tampered: bool = False
    co2_warning_ppm: int = 1200
    co2_critical_ppm: int = 2000


class ReferenceCustomBridge(AegisDeviceBridge):
    """Reference standalone Device Bridge for custom hardware not in Home Assistant."""

    def __init__(
        self,
        *,
        bridge_id: str = "custom_workbench",
        display_name: str = "Cầu nối Thiết bị Bàn Kỹ thuật Tự phát triển",
        bridge_token: str,
        webhook_secret: str = "",
        base_url: str = "http://127.0.0.1:9110",
        core_url: str = "",
        owner_token: str = "",
        heartbeat_interval_seconds: float = 30.0,
        core_transport: httpx.AsyncBaseTransport | None = None,
        board: WorkbenchHardwareBoard | None = None,
    ) -> None:
        super().__init__(
            bridge_id=bridge_id,
            display_name=display_name,
            bridge_token=bridge_token,
            webhook_secret=webhook_secret,
            base_url=base_url,
            core_url=core_url,
            owner_token=owner_token,
            heartbeat_interval_seconds=heartbeat_interval_seconds,
            core_transport=core_transport,
        )
        self.board = board if board is not None else WorkbenchHardwareBoard()
        self._register_hardware_devices()

    def _register_hardware_devices(self) -> None:
        board = self.board

        @self.device(
            external_id="co2_air_sensor",
            name="Cảm biến CO2 bàn kỹ thuật",
            area="Phòng kỹ thuật",
            control_type="sensor",
            risk_tier="low",
            state=str(board.co2_ppm),
            attributes={"value": board.co2_ppm, "unit": "ppm"},
        )
        def _read_co2() -> DeviceState:
            return DeviceState(
                state=str(board.co2_ppm),
                attributes={"value": board.co2_ppm, "unit": "ppm"},
            )

        @self.device(
            external_id="workbench_lamp",
            name="Đèn bàn kỹ thuật",
            area="Phòng kỹ thuật",
            control_type="toggle",
            risk_tier="low",
            state="on" if board.lamp_on else "off",
            attributes={"value": board.lamp_on},
            read_state=lambda: DeviceState(
                state="on" if board.lamp_on else "off",
                attributes={"value": board.lamp_on},
            ),
        )
        def _control_lamp(action: str, _value: Any) -> DeviceState:
            board.lamp_on = action == "turn_on"
            return DeviceState(
                state="on" if board.lamp_on else "off",
                attributes={"value": board.lamp_on},
            )

        @self.device(
            external_id="exhaust_fan_pwm",
            name="Quạt hút khí PWM",
            area="Phòng kỹ thuật",
            control_type="slider",
            risk_tier="low",
            state=str(board.fan_pwm_percent),
            min_value=0,
            max_value=100,
            step=1,
            unit="%",
            read_state=lambda: DeviceState(
                state=str(board.fan_pwm_percent),
                attributes={
                    "value": board.fan_pwm_percent,
                    "min": 0,
                    "max": 100,
                    "step": 1,
                    "unit": "%",
                },
            ),
        )
        def _control_fan(action: str, value: Any) -> DeviceState:
            if action == "turn_off":
                board.fan_pwm_percent = 0
            elif action == "turn_on":
                board.fan_pwm_percent = board.fan_pwm_percent or 50
            elif action == "set_value":
                pct = int(round(float(value)))
                if not (0 <= pct <= 100):
                    raise BridgeActionError("PWM duty cycle must be between 0 and 100")
                board.fan_pwm_percent = pct
            return DeviceState(
                state=str(board.fan_pwm_percent),
                attributes={"value": board.fan_pwm_percent},
            )

        @self.device(
            external_id="document_vault_lock",
            name="Chốt khóa tủ tài liệu mật",
            area="Khu lưu trữ mật",
            control_type="toggle",
            risk_tier="high",
            state="locked" if board.vault_locked else "unlocked",
            attributes={
                "value": board.vault_locked,
                "locked": board.vault_locked,
                "tamper": board.vault_tampered,
            },
            read_state=lambda: DeviceState(
                state=(
                    "tamper"
                    if board.vault_tampered
                    else ("locked" if board.vault_locked else "unlocked")
                ),
                attributes={
                    "value": board.vault_locked,
                    "locked": board.vault_locked,
                    "tamper": board.vault_tampered,
                },
            ),
        )
        def _control_vault(action: str, _value: Any) -> DeviceState:
            board.vault_tampered = False
            board.vault_locked = action == "turn_on"
            return DeviceState(
                state="locked" if board.vault_locked else "unlocked",
                attributes={
                    "value": board.vault_locked,
                    "locked": board.vault_locked,
                    "tamper": False,
                },
            )

    async def update_co2_ppm(
        self,
        ppm: int,
        *,
        core_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any] | None:
        if isinstance(ppm, bool) or int(ppm) < 0:
            raise ValueError("CO2 ppm reading must be a non-negative integer")
        self.board.co2_ppm = int(ppm)
        target_core = (core_url if core_url is not None else self.core_url).strip()
        if self.board.co2_ppm < self.board.co2_warning_ppm or not target_core:
            return None
        severity = (
            "critical" if self.board.co2_ppm >= self.board.co2_critical_ppm else "warning"
        )
        return await self.emit_alert(
            device_id="co2_air_sensor",
            severity=severity,
            title="Cảnh báo nồng độ CO2 cao tại bàn kỹ thuật",
            message=f"Cảm biến CO2 ghi nhận {self.board.co2_ppm} ppm vượt ngưỡng an toàn.",
            state=str(self.board.co2_ppm),
            attributes={"value": self.board.co2_ppm, "unit": "ppm"},
            core_url=target_core,
            transport=transport,
        )

    async def emit_vault_tamper_alert(
        self,
        *,
        message: str = "Phát hiện rung chấn cạy mở trái phép trên chốt khóa tủ tài liệu mật.",
        core_url: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        self.board.vault_tampered = True
        return await self.emit_alert(
            device_id="document_vault_lock",
            severity="critical",
            title="Cảnh báo xâm nhập tủ tài liệu mật",
            message=message,
            state="tamper",
            attributes={
                "value": self.board.vault_locked,
                "locked": self.board.vault_locked,
                "tamper": True,
            },
            core_url=core_url,
            transport=transport,
        )
