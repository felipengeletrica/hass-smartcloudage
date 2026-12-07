"""CBIT payload decoding (pure functions)."""

from custom_components.smartcloudage import cbit


def test_names_follow_firmware_bit_order():
    assert cbit.names_of(0) == []
    assert cbit.names_of(1) == ["cfg"]
    assert cbit.names_of((1 << 3) | (1 << 8)) == ["in_scan", "reset"]


def test_state_of_clamps():
    assert [cbit.state_of(s) for s in (0, 1, 2, 7, -1)] == ["ok", "warning", "failure", "failure", "ok"]


def test_envelope_absent_or_malformed():
    assert cbit.from_envelope({"message": "KeepAlive"}) is None
    assert cbit.from_envelope({"cbit": {"st": 1}}) is None
    assert cbit.from_envelope({"cbit": {"st": "x", "f": 0}}) is None
    assert cbit.from_envelope({"cbit": {"st": 0, "f": 0}}) == (0, 0)


def test_message_only_for_cbit():
    assert cbit.from_message({"message": "KeepAlive"}) is None
    assert cbit.from_message({"message": {"message": "PULSE_SENSOR"}}) is None


def test_message_without_names_uses_mask_and_old_firmware_fields():
    detail = cbit.from_message({"message": {"message": "CBIT", "st": 2, "f": 2}})
    assert detail["faults"] == ["fs"]
    assert detail["reset_reason"] is None
    assert detail["status"] == 2


def test_pbit_message():
    assert cbit.from_pbit({"message": {"message": "CBIT"}}) is None
    detail = cbit.from_pbit({"message": {"message": "PBIT", "st": 2, "f": 1 << 6, "ms": 41,
                                         "app": "app1", "flash": 4194304, "enc": 1, "rst": "SW"}})
    assert detail == {"pbit_state": "failure", "pbit_faults": ["fs"], "pbit_ms": 41,
                      "app_partition": "app1", "flash_encrypted": True}
    assert cbit.names_of(1 << 9) == ["pbit"]
