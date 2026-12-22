"""Gestures of the dimmer and scene inputs (firmware 2.0.22a+).

A dimmer input (push button, two buttons, wall switch with steps) or a scene button
sends every gesture as the spontaneous message ``INPUT_EVENT``: input (1-16), gesture,
scenario type, PWM channel and the dimmer state after it. Home Assistant gets it as the
event ``smartcloudage_input``, for automations (a scene button drives nothing by itself).

The light itself needs nothing here: after a change the controller also publishes the
state of command 38, which ``pwm.py`` already applies.

Pure functions: no Home Assistant import, tested on their own.
"""

from __future__ import annotations

from typing import Any

## @brief Home Assistant event fired for every gesture of an input.
EVENT_INPUT = "smartcloudage_input"

## @brief Gestures sent by the firmware (dimmer_rules.h).
GESTURES = ("single", "double", "long_start", "long_end", "toggle")

## @brief Input scenario types that send gestures.
TYPES = {10: "dimmer", 11: "dimmer_pair", 12: "dimmer_step", 13: "button_events"}

_PT = {"single": "toque", "double": "toque duplo", "long_start": "segurou", "long_end": "soltou",
       "toggle": "interruptor"}
_EN = {"single": "press", "double": "double press", "long_start": "hold", "long_end": "release",
       "toggle": "switch"}


## @brief Gesture carried by a controller message.
#  @param data Decoded MQTT payload.
#  @return input, gesture, mode, pwm (list of channels), on, level (%) and age_ms; or None.
def from_message(data: Any) -> dict[str, Any] | None:
    """The gesture, or None when the message is something else."""
    if not isinstance(data, dict):
        return None
    message = data.get("message")
    if not isinstance(message, dict) or message.get("message") != "INPUT_EVENT":
        return None
    try:
        gesture = str(message["event"])
        if gesture not in GESTURES:
            return None
        pwm = int(message.get("pwm", 0))
        return {
            "input": int(message["input"]),
            "gesture": gesture,
            "mode": TYPES.get(int(message.get("type", 0)), "unknown"),
            "pwm": [ch for ch in (1, 2) if pwm >> (ch - 1) & 1],
            "on": bool(int(message.get("on", 0))),
            "level": max(0, min(100, int(message.get("level", 0)))),
            "age_ms": max(int(message.get("age_ms", 0)), 0),
        }
    except (KeyError, TypeError, ValueError):
        return None


## @brief One-line description, for the logbook.
#  @param item Output of from_message() (or the data of EVENT_INPUT).
#  @param language Home Assistant language; Portuguese or, for any other, English.
def describe(item: dict[str, Any], language: str | None = None) -> str:
    """What happened on the input, in one line."""
    portuguese = str(language or "").lower().startswith("pt")
    names = _PT if portuguese else _EN
    gesture = names.get(item["gesture"], item["gesture"])
    text = f"{'Entrada' if portuguese else 'Input'} {item['input']}: {gesture}"
    if item.get("pwm"):
        channels = " + ".join(f"PWM{ch}" for ch in item["pwm"])
        if item["on"]:
            state = f"{item['level']} %"
        else:
            state = "desligado" if portuguese else "off"
        text += f" ({channels} {state})"
    return text
