"""Demand controller of the SmartCloudAge controller (firmware command 35), without Home Assistant imports.

The controller keeps the average demand of each window under the limit by switching loads on and off by itself.
This module only decodes what the firmware reports and builds the commands; @ref demand.DemandController talks MQTT.

The command 35 READ answer carries the state as an unescaped string, so the message is not valid JSON::

    {..."response":{"type":3,"command":35,"status":"{{"enabled":1,"power_w":37140,...}}"},"signature":"..."}

The firmware also publishes the state by itself after every action, as valid JSON::

    {"message":"DEMAND_STATUS","event":"shed","out":4,"status":{...},"ms":123}

All measurement comes from pulse meters (S0 outputs) on the controller inputs.
"""

from __future__ import annotations

import json
import re

COMMAND_DEMAND = 35
WRITE = 1
READ = 2

_RESPONSE_35 = re.compile(r'"response"\s*:\s*\{\s*"type"\s*:\s*\d+\s*,\s*"command"\s*:\s*35\b')
_STATUS_INT = re.compile(r'"status"\s*:\s*"?(-?\d+)')

## Values of the "period" field (tariff period in use).
## "intermediate": Hora Certa tariff (firmware 2.0.19i), before and after the peak.
PERIODS = ("peak", "intermediate", "offpeak", "safe", "legacy")

## Load states, in the order they are decided (@ref load_state).
LOAD_EXCESS = "excess"        # off the line for using more than declared (firmware 2.0.17b+, "over" mask)
LOAD_SHED = "shed"            # switched off by the controller
LOAD_OVERRIDE = "override"    # switched back on by hand: kept on until the window ends
LOAD_STARTING = "starting"    # waiting in the staggered start
LOAD_OFF = "off"
LOAD_PROTECTED = "protected"  # priority 0: measured, never shed
LOAD_ON = "on"
LOAD_UNKNOWN = "unknown"      # output state not reported yet
LOAD_STATES = (LOAD_EXCESS, LOAD_SHED, LOAD_OVERRIDE, LOAD_STARTING, LOAD_OFF, LOAD_PROTECTED, LOAD_ON, LOAD_UNKNOWN)


def is_demand_response(raw: str) -> bool:
    """Whether an MQTT message is a command-35 response (not valid JSON on READ)."""
    return bool(_RESPONSE_35.search(raw))


def parse_demand_response(raw: str) -> dict | None:
    """State object of a command-35 READ response, or None (WRITE answers and broken messages)."""
    match = _RESPONSE_35.search(raw)
    if match is None:
        return None
    key = raw.find('"status"', match.end())
    if key < 0:
        return None
    opening = raw.find('"{', key)
    closing = raw.rfind('}"}')
    if opening < 0 or closing <= opening:
        return None
    # "status":"{ + state + }"  ->  the state is between the wrapper braces
    inner = raw[opening + 2:closing]
    try:
        state = json.loads(inner)
    except ValueError:
        return None
    return state if isinstance(state, dict) else None


def parse_write_response(raw: str) -> bool | None:
    """Result of a command-35 WRITE (True = saved), or None when it is not one."""
    match = _RESPONSE_35.search(raw)
    if match is None:
        return None
    status = _STATUS_INT.search(raw, match.end())
    return bool(status and int(status.group(1))) if status else None


def parse_demand_event(raw: str) -> tuple[dict | None, str | None, int | None]:
    """(state, event, output) of a spontaneous DEMAND_STATUS message, or (None, None, None)."""
    if "DEMAND_STATUS" not in raw:
        return None, None, None
    try:
        data = json.loads(raw)
    except ValueError:
        return None, None, None
    if not isinstance(data, dict):
        return None, None, None
    # The controller sends it inside the spontaneous envelope ("message" is the
    # event object, firmware 2.0.15k+: before, the 1 kB envelope dropped it);
    # the flat form is accepted too.
    inner = data.get("message")
    if isinstance(inner, dict) and inner.get("message") == "DEMAND_STATUS":
        data = inner
    elif inner != "DEMAND_STATUS":
        return None, None, None
    state = data.get("status")
    out = data.get("out")
    return (state if isinstance(state, dict) else None, data.get("event"),
            int(out) if isinstance(out, (int, float)) else None)


def build_command(device_id: str, command_type: int, payload: dict, signature: str | None = None) -> dict:
    """Command-35 message for one controller (topic CloudAge/<device_id>)."""
    return {"command": COMMAND_DEMAND, "type": command_type, "signature": signature or device_id, "payload": payload}


def enabled_payload(enabled: bool) -> dict:
    """WRITE payload that turns the controller on or off, keeping the stored configuration."""
    return {"demand": {"enabled": 1 if enabled else 0}}


def config_payload(config: dict) -> dict:
    """WRITE payload with a whole configuration (as read in the state's "config")."""
    return {"demand": {"config": config}}


def with_start(config: dict, start_on: bool) -> dict:
    """Copy of a configuration with the staggered start on or off."""
    new = json.loads(json.dumps(config))
    new["start_on"] = 1 if start_on else 0
    new.setdefault("start_step_s", 7)
    return new


def with_limit(config: dict, limit_w: int) -> dict:
    """Copy of a fixed-limit configuration with a new limit (W)."""
    new = json.loads(json.dumps(config))
    new["limit_w"] = int(limit_w)
    return new


def is_fixed_limit(config: dict | None) -> bool:
    """Whether the configuration uses one fixed limit (no Blue/Green tariff)."""
    return isinstance(config, dict) and not isinstance(config.get("tariff"), dict) and int(config.get("limit_w") or 0) > 0


def start_on(config: dict | None) -> bool:
    """Staggered start of a configuration (on when absent, firmware 2.0.15e)."""
    return bool(int((config or {}).get("start_on", 1)))


def loads(state: dict | None) -> list[dict]:
    """Loads of the stored configuration, in the controller order."""
    config = (state or {}).get("config")
    found = config.get("loads") if isinstance(config, dict) else None
    return [load for load in found or [] if isinstance(load, dict) and 1 <= int(load.get("out", 0)) <= 16]


def is_configured(state: dict | None) -> bool:
    """Whether the controller has at least one load (a never-configured controller has none)."""
    return bool(loads(state))


def load_label(load: dict) -> str:
    """Load name, or OUT n when it has none."""
    name = str(load.get("name") or "").strip()
    return name or f"OUT {int(load.get('out', 0))}"


def measured_w(state: dict | None, index: int) -> float | None:
    """Measured power of the index-th load (W), or None when it has no meter of its own."""
    values = (state or {}).get("loads_w")
    if not isinstance(values, list) or index >= len(values):
        return None
    try:
        value = float(values[index])
    except (TypeError, ValueError):
        return None
    return None if value < 0 else value


def _bit(mask, out: int) -> bool:
    try:
        return bool(int(mask) >> (out - 1) & 1)
    except (TypeError, ValueError):
        return False


def load_state(state: dict | None, load: dict, outputs: int | None) -> str:
    """State of one load: the controller masks first, then the output reported by the controller."""
    out = int(load.get("out", 0))
    state = state or {}
    if _bit(state.get("over", 0), out):  # also in "shed": checked first
        return LOAD_EXCESS
    if _bit(state.get("shed", 0), out):
        return LOAD_SHED
    if _bit(state.get("override", 0), out):
        return LOAD_OVERRIDE
    if _bit(state.get("start", 0), out):
        return LOAD_STARTING
    if outputs is not None and not _bit(outputs, out):
        return LOAD_OFF
    if int(load.get("priority", 1)) == 0:
        return LOAD_PROTECTED
    return LOAD_ON if outputs is not None else LOAD_UNKNOWN


def managed_mask(state: dict | None) -> int:
    """Outputs driven by the controller while it is enabled (0 when it is off)."""
    if not state or not int(state.get("enabled", 0)):
        return 0
    mask = 0
    for load in loads(state):
        mask |= 1 << (int(load["out"]) - 1)
    return mask


def shed_count(state: dict | None) -> int:
    """How many outputs the controller has switched off."""
    try:
        return bin(int((state or {}).get("shed", 0)) & 0xFFFF).count("1")
    except (TypeError, ValueError):
        return 0


def projected_with(state: dict | None, out: int) -> tuple[float, float, bool] | None:
    """(projected demand with the load on, limit, over the limit) — the rule the SCA Command uses.

    The load adds its last measured power (or the registered one) weighted by what is left of the window.
    None when there is no reading or the output is not a load.
    """
    if not state:
        return None
    for index, load in enumerate(loads(state)):
        if int(load["out"]) != out:
            continue
        add = measured_w(state, index)
        if not add:
            add = float(load.get("power_w") or 0)
        window = float(state.get("window_s") or 0)
        elapsed = float(state.get("elapsed_s") or 0)
        left = min(max((window - elapsed) / window, 0.0), 1.0) if window > 0 else 1.0
        projected = float(state.get("proj_w") or 0) + add * left
        limit = float(state.get("limit_w") or 0)
        return projected, limit, limit > 0 and projected > limit
    return None
