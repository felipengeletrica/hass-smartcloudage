"""Brightness of the PWM outputs (firmware 2.0.19j, command 38) as lights.

One light per output in dimmer mode, for 24 V LED strips: brightness and transition (the controller
fades). The IR x dimmer conflict of the output shows in the attributes and in its problem sensor.
"""

from __future__ import annotations

from homeassistant.components.light import ATTR_BRIGHTNESS, ATTR_TRANSITION, ColorMode, LightEntity, LightEntityFeature

from . import pwm_protocol as pp
from .pwm import DOMAIN, PwmEntity


async def async_setup_entry(hass, entry, async_add_entities):
    pwm = hass.data.get(DOMAIN, {}).get(entry.entry_id, {}).get("pwm", {})
    async_add_entities(
        SmartCloudAgePwmLight(controller, number)
        for controller in pwm.values()
        for number in pp.dimmer_channels(controller.state)
    )


class SmartCloudAgePwmLight(PwmEntity, LightEntity):
    """LED strip on PWM1/PWM2: on/off, brightness 0..100 % and transition."""

    _attr_translation_key = "pwm_light"
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}
    _attr_supported_features = LightEntityFeature.TRANSITION

    def __init__(self, controller, number: int) -> None:
        self._init_pwm(controller, number, "light")

    @property
    def available(self) -> bool:
        # An output the IR took since the boot waits for a reboot: it cannot be dimmed meanwhile.
        return self.controller.available and pp.controllable(self.ch)

    @property
    def is_on(self) -> bool | None:
        ch = self.ch
        return None if ch is None else bool(ch.get("on"))

    @property
    def brightness(self) -> int | None:
        ch = self.ch
        return None if ch is None else pp.level_to_brightness(ch.get("level"))

    @property
    def extra_state_attributes(self) -> dict:
        ch = self.ch or {}
        state = self.controller.state or {}
        return {
            "gpio": ch.get("gpio"),
            "level_pct": ch.get("level"),
            "now_pct": ch.get("now"),
            "duty": ch.get("duty"),
            "duty_max": state.get("duty_max"),
            "frequency_hz": state.get("freq_hz"),
            "curve": state.get("curve"),
            "restore": bool(ch.get("restore")),
            "owner": ch.get("owner"),
            "conflict": pp.conflict(ch) or None,
            "ir_frames": ch.get("ir_frames") or [],
            "ir_refused": ch.get("ir_refused", 0),
            "last_error": self.controller.last_error or None,
        }

    async def async_turn_on(self, **kwargs) -> None:
        await self.controller.async_write(
            pp.turn_on_payload(self.number, kwargs.get(ATTR_BRIGHTNESS), kwargs.get(ATTR_TRANSITION))
        )

    async def async_turn_off(self, **kwargs) -> None:
        await self.controller.async_write(pp.turn_off_payload(self.number, kwargs.get(ATTR_TRANSITION)))
