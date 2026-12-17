"""Schedules that fired on the controller: outputs and infrared.

The controller runs the schedules by itself, even offline, and tells when one fires:

- outputs (command 17), firmware 2.0.21c+: the spontaneous message ``TIMER_EXECUTE``
  with slot, name, action, output mask and how long ago it fired;
- infrared (command 37), firmware 2.0.19e+: the event ``ir_schedule_execute`` with
  slot, stored frame and whether the frame was accepted for sending.

Pure functions: no Home Assistant import, tested on their own.
"""

from __future__ import annotations

from typing import Any

## @brief Home Assistant event fired for every schedule that fires.
EVENT_SCHEDULE = "smartcloudage_schedule"

## @brief Schedule types.
TYPE_OUTPUT = "output"
TYPE_IR = "infrared"

## @brief Value of the @c activated_by attribute of an output.
ACTIVATED_BY_SCHEDULE = "schedule"

_COMMAND_IR_FRAME = 36
_COMMAND_IR_SCHEDULE = 37
_READ = 2


## @brief Board time of the schedule as HH:MM:SS.
def _clock(item: dict[str, Any]) -> str:
    return f"{int(item['hour']):02d}:{int(item['minute']):02d}:{int(item['second']):02d}"


## @brief Schedule carried by a controller message.
#  @param data Decoded MQTT payload.
#  @return The schedule (type, number as shown in the SCA Command, what it did), or None.
def from_message(data: Any) -> dict[str, Any] | None:
    """The schedule that fired, or None when the message is something else."""
    if not isinstance(data, dict):
        return None
    try:
        message = data.get("message")
        if isinstance(message, dict) and message.get("message") == "TIMER_EXECUTE":
            mask = int(message["outputs"])
            return {
                "type": TYPE_OUTPUT,
                "schedule": int(message["index"]) + 1,  # slot 0-24 on the wire
                "name": str(message.get("name") or "") or None,
                "action": "on" if message["action"] == "on" else "off",
                "outputs": [bit + 1 for bit in range(16) if mask >> bit & 1],
                "schedule_time": _clock(message),
                "ok": True,
                "age_ms": max(int(message.get("age_ms", 0)), 0),
            }
        response = data.get("response")
        if not isinstance(response, dict) or response.get("command") != _COMMAND_IR_SCHEDULE:
            return None
        status = response.get("status")
        if not isinstance(status, dict) or status.get("event") != "ir_schedule_execute":
            return None
        return {
            "type": TYPE_IR,
            "schedule": int(status["index"]),  # already 1-25
            "frame": int(status["frame"]),
            "name": None,  # the event brings only the number: see frame_request()
            "schedule_time": _clock(status),
            "ok": bool(status["ok"]),
            "age_ms": 0,  # sent at once, only while connected
        }
    except (KeyError, TypeError, ValueError):
        return None


## @brief Command that asks the controller for a stored IR frame, to know its name.
#  @param signature Signature of the command.
#  @param frame Frame number (1-32).
def frame_request(signature: str, frame: int) -> dict[str, Any]:
    """Command 36 READ of one frame."""
    return {"command": _COMMAND_IR_FRAME, "type": _READ, "signature": signature,
            "payload": {"action": "get", "index": frame}}


## @brief Answer to frame_request(), also when someone else asked (SCA Command).
#  @return (frame, name); (None, None) when the controller has no such frame; None for other messages.
def frame_answer(data: Any) -> tuple[int | None, str | None] | None:
    """Number and name of the IR frame carried by a message."""
    response = data.get("response") if isinstance(data, dict) else None
    if not isinstance(response, dict) or response.get("command") != _COMMAND_IR_FRAME:
        return None
    status = response.get("status")
    if not isinstance(status, dict):
        return None
    if status.get("error") == "not_found":
        return None, None
    index, name = status.get("index"), status.get("name")
    if not isinstance(index, int) or not isinstance(name, str):
        return None
    return index, name.strip() or None


## @brief One-line description, for the logbook and notifications.
#  @param item Output of from_message() (or the data of EVENT_SCHEDULE).
#  @param language Home Assistant language; Portuguese or, for any other, English.
def describe(item: dict[str, Any], language: str | None = None) -> str:
    """What the schedule did, in one line."""
    portuguese = str(language or "").lower().startswith("pt")
    number = item["schedule"]
    if item["type"] == TYPE_IR:
        label = item.get("name")
        if portuguese:
            what = "enviado" if item["ok"] else "não enviado"
            frame = f"Comando IR {label}" if label else f"Quadro IR {item['frame']}"
            return f"{frame} {what} pelo agendamento IR {number}"
        what = "sent" if item["ok"] else "not sent"
        frame = f"IR command {label}" if label else f"IR frame {item['frame']}"
        return f"{frame} {what} by IR schedule {number}"
    outputs = ", ".join(str(out) for out in item["outputs"]) or "-"
    many = len(item["outputs"]) > 1
    name = f" ({item['name']})" if item.get("name") else ""
    if portuguese:
        what = ("ligada" if item["action"] == "on" else "desligada") + ("s" if many else "")
        return f"Saída{'s' if many else ''} {outputs} {what} pelo agendamento {number}{name}"
    return f"Output{'s' if many else ''} {outputs} turned {item['action']} by schedule {number}{name}"
