"""CBIT (Continuous Built-In Test) of the controller, firmware 2.0.18b+.

The controller checks its own health every 10 s and reports it in two ways:

- ``"cbit":{"st":n,"f":mask}`` in the envelope of every spontaneous message
  (KeepAlive included): ``st`` 0 OK, 1 warning, 2 failure; ``f`` the fault mask;
- the spontaneous message ``CBIT`` with the detail (``faults`` by name,
  ``cfg_in``, ``cfg_srv``, ``heap``...), when the state changes and right after
  the controller connects to the broker.

Pure functions: no Home Assistant import, tested on their own.
"""

from __future__ import annotations

from typing import Any

## @brief Fault short names in bit order (fixed by the firmware, cbit_rules.h).
NAMES = ("cfg", "fs", "rtc", "in_scan", "in_slow", "heap", "demand", "ota", "reset", "pbit")

## @brief PBIT fault short names in bit order (firmware pbit_rules.h).
PBIT_NAMES = ("in_exp_a", "in_exp_b", "out_exp_a", "out_exp_b", "rtc", "oled",
              "fs", "nvs", "part", "cfg", "enc")

## @brief Sensor states, by CBIT status 0, 1 and 2.
STATES = ("ok", "warning", "failure")

## @brief Home Assistant event fired on every CBIT message.
EVENT_CBIT = "smartcloudage_cbit"


## @brief Fault names of a bitmask.
#  @param mask Fault bitmask ("f").
#  @return Names in bit order.
def names_of(mask: int) -> list[str]:
    """Fault names of a bitmask, in bit order."""
    return [name for bit, name in enumerate(NAMES) if mask & (1 << bit)]


## @brief Sensor state of a CBIT status.
#  @param status 0, 1 or 2 (anything above 2 counts as failure).
#  @return "ok", "warning" or "failure".
def state_of(status: int) -> str:
    """Sensor state for a CBIT status."""
    return STATES[min(max(int(status), 0), 2)]


## @brief Summary from the envelope of any spontaneous message.
#  @param data Decoded MQTT payload.
#  @return (status, mask), or None when the firmware does not send it.
def from_envelope(data: dict[str, Any]) -> tuple[int, int] | None:
    """(status, mask) from the "cbit" envelope field, or None."""
    cbit = data.get("cbit") if isinstance(data, dict) else None
    if not isinstance(cbit, dict):
        return None
    try:
        return int(cbit["st"]), int(cbit["f"])
    except (KeyError, TypeError, ValueError):
        return None


## @brief Detail of a CBIT message.
#  @param data Decoded MQTT payload.
#  @return The detail (status, mask, names, boot recovery, counters), or None.
def from_message(data: dict[str, Any]) -> dict[str, Any] | None:
    """The CBIT message detail, or None when the payload is something else."""
    msg = data.get("message") if isinstance(data, dict) else None
    if not isinstance(msg, dict) or msg.get("message") != "CBIT":
        return None
    try:
        mask = int(msg.get("f", 0))
        faults = msg.get("faults")
        return {
            "status": int(msg.get("st", 0)),
            "mask": mask,
            "faults": [str(n) for n in faults] if isinstance(faults, list) else names_of(mask),
            "cfg_inputs": int(msg.get("cfg_in", 0)),
            "cfg_servers": int(msg.get("cfg_srv", 0)),
            "heap": int(msg.get("heap", 0)),
            "input_scan_failures": int(msg.get("in_scan", 0)),
            "input_slow": int(msg.get("in_slow", 0)),
            "ota_result": int(msg.get("ota", 0)),
            "changes": int(msg.get("changes", 0)),
            "reset_reason": str(msg["rst"]) if "rst" in msg else None,
            "boots": int(msg.get("boots", 0)),
            "panics": int(msg.get("panics", 0)),
            "watchdogs": int(msg.get("wdts", 0)),
            "brownouts": int(msg.get("brownouts", 0)),
        }
    except (TypeError, ValueError):
        return None


## @brief Detail of a PBIT message (power-on self-test, once per boot and connection).
#  @param data Decoded MQTT payload.
#  @return The result (state, faults, duration, partition, encryption), or None.
def from_pbit(data: dict[str, Any]) -> dict[str, Any] | None:
    """The PBIT message detail, or None when the payload is something else."""
    msg = data.get("message") if isinstance(data, dict) else None
    if not isinstance(msg, dict) or msg.get("message") != "PBIT":
        return None
    try:
        mask = int(msg.get("f", 0))
        faults = msg.get("faults")
        return {
            "pbit_state": state_of(int(msg.get("st", 0))),
            "pbit_faults": [str(n) for n in faults] if isinstance(faults, list)
            else [name for bit, name in enumerate(PBIT_NAMES) if mask & (1 << bit)],
            "pbit_ms": int(msg.get("ms", 0)),
            "app_partition": str(msg.get("app", "")),
            "flash_encrypted": bool(int(msg.get("enc", 0))),
        }
    except (TypeError, ValueError):
        return None
