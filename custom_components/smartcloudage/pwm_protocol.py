"""PWM dimmer of the SmartCloudAge controllers (firmware 2.0.19j, command 38): pure helpers.

PWM1 (GPIO26) and PWM2 (GPIO23) dim 24 V LED strips. Each output is "off" (free for the IR
transmitter) or "dimmer". The answer to every command 38 (READ and WRITE) is valid JSON with the
whole state in ``response.status``; a WRITE adds ``ok``, ``error`` and ``reboot``.
"""

from __future__ import annotations

import json

COMMAND_PWM = 38
WRITE = 1
READ = 2
RESPONSE = 3

## Conflict codes of an output, worst first (firmware 2.0.19j).
CONFLICT_IR_OWNED = "ir_owned"
CONFLICT_IR_FRAMES = "ir_frames"
CONFLICT_IR_REFUSED = "ir_refused"


def build_command(device_id: str, command_type: int, payload: dict, signature: str | None = None) -> dict:
    """Command-38 message for one controller (topic CloudAge/<device_id>)."""
    return {"command": COMMAND_PWM, "type": command_type, "signature": signature or device_id, "payload": payload}


def parse_response(raw: str) -> dict | None:
    """State carried by a command-38 answer, or None when the message is not one."""
    if '"command":38' not in raw.replace(" ", ""):
        return None
    try:
        message = json.loads(raw)
    except ValueError:
        return None
    response = message.get("response") if isinstance(message, dict) else None
    if not isinstance(response, dict) or response.get("command") != COMMAND_PWM:
        return None
    if response.get("type") not in (RESPONSE, None):
        return None
    status = response.get("status")
    if isinstance(status, str):
        try:
            status = json.loads(status)
        except ValueError:
            return None
    if not isinstance(status, dict) or not isinstance(status.get("ch"), list):
        return None
    return status


def channels(state: dict | None) -> list[dict]:
    """Every output of the state (dimmer or not)."""
    return [c for c in (state or {}).get("ch") or [] if isinstance(c, dict) and isinstance(c.get("ch"), int)]


def channel(state: dict | None, number: int) -> dict | None:
    return next((c for c in channels(state) if c["ch"] == number), None)


def dimmer_channels(state: dict | None) -> list[int]:
    """Outputs configured as dimmer: each one becomes a light."""
    return [c["ch"] for c in channels(state) if c.get("mode") == "dimmer"]


def is_supported(state: dict | None) -> bool:
    """Whether the controller answered with the dimmer state."""
    return len(channels(state)) > 0


def level_to_brightness(level) -> int:
    """Firmware level 0..100 % to Home Assistant brightness 0..255."""
    try:
        level = int(level)
    except (TypeError, ValueError):
        return 0
    return round(max(0, min(100, level)) * 255 / 100)


def brightness_to_level(brightness) -> int:
    """Home Assistant brightness 0..255 to a level 0..100 %; anything above 0 is at least 1 %."""
    brightness = max(0, min(255, int(brightness)))
    if brightness == 0:
        return 0
    return max(1, round(brightness * 100 / 255))


def fade_ms(transition) -> int:
    """Transition in seconds to the firmware fade (0..60000 ms)."""
    if transition is None:
        return 0
    return int(max(0.0, min(60.0, float(transition))) * 1000)


def turn_on_payload(number: int, brightness=None, transition=None) -> dict:
    payload: dict = {"channel": number, "fade_ms": fade_ms(transition)}
    if brightness is None:
        payload["on"] = 1
    else:
        payload["level"] = brightness_to_level(brightness)
    return payload


def turn_off_payload(number: int, transition=None) -> dict:
    return {"channel": number, "on": 0, "fade_ms": fade_ms(transition)}


def controllable(ch: dict | None) -> bool:
    """The dimmer drives the pin (not waiting for a reboot because the IR took it)."""
    return bool(ch) and ch.get("mode") == "dimmer" and ch.get("owner") == "dimmer"


def conflict(ch: dict | None) -> str:
    return str((ch or {}).get("conflict") or "")


_GPIO = {1: 26, 2: 23}


def status_text(state: dict | None, lights: dict[int, str | None], creating: list[int], pt: bool = True) -> str:
    """Text of the "LED strip" step: state of PWM1/PWM2 and what to do.

    @param state Answer of command 38 READ, or None when the controller did not answer.
    @param lights Light entity of each dimmer output (None when not registered yet).
    @param creating Dimmer outputs whose light is being created now.
    @param pt Portuguese (True) or English.
    """
    if state is None:
        return (
            "A controladora não respondeu ao comando de brilho (38). Confira se ela está online e com "
            "firmware 2.0.20 ou superior, e abra este item de novo."
            if pt
            else "The controller did not answer the brightness command (38). Check that it is online and "
            "runs firmware 2.0.20 or later, then open this item again."
        )
    lines = []
    for number in (1, 2):
        ch = channel(state, number) or {}
        gpio = ch.get("gpio", _GPIO[number])
        head = f"PWM{number} (GPIO {gpio}): "
        if ch.get("mode") == "dimmer":
            if number in creating:
                tail = "criando a luz agora" if pt else "creating the light now"
            else:
                tail = f"luz {lights.get(number)}" if pt else f"light {lights.get(number)}"
            level = ch.get("level", 0)
            body = (f"modo Brilho, {level} %, {tail}" if pt else f"brightness mode, {level} %, {tail}")
            code = conflict(ch)
            if code:
                body += f" (conflito com o infravermelho: {code})" if pt else f" (infrared conflict: {code})"
        else:
            body = "livre (o infravermelho pode usar)" if pt else "free (the infrared may use it)"
        lines.append(f"- {head}{body}")
    text = "\n".join(lines)
    if not dimmer_channels(state):
        text += (
            "\n\n**Nenhuma saída está em modo Brilho.** Antes, configure no SCA Command: aba **Brilho PWM**, "
            "botão **Usar como brilho** na saída da fita. Use a saída que não tem o emissor infravermelho. "
            "Depois abra este item de novo: a luz é criada na hora."
            if pt
            else "\n\n**No output is in brightness mode.** First set it up in the SCA Command: **Brilho PWM** "
            "tab, **Usar como brilho** button on the strip's output. Use the output without the infrared "
            "transmitter. Then open this item again: the light is created at once."
        )
    elif creating:
        text += (
            "\n\nA integração está recarregando: a luz aparece no dispositivo em alguns segundos."
            if pt
            else "\n\nThe integration is reloading: the light shows on the device in a few seconds."
        )
    text += (
        "\n\n**No máximo 24 V e 500 mA por saída PWM.** Acima de 500 mA, use o amplificador de PWM da SmartCloudAge."
        if pt
        else "\n\n**At most 24 V and 500 mA per PWM output.** Above 500 mA, use the SmartCloudAge PWM amplifier."
    )
    return text
