"""Unit test pengaturan OLT dan lanjutan: kredensial is not pernah keluar,
default ambang signal, dan penanda perlu restart worker."""

from types import SimpleNamespace

from app.services import olt_service as svc


def _olt(settings=None):
    return SimpleNamespace(
        id=3, name="WNG", host="10.0.0.3", vendor="zte", model="C320",
        cli_protocol="ssh", cli_port=22, cli_username="admin",
        cli_password_enc=b"enc", cli_enable_password_enc=None,
        snmp_version="2c", snmp_port=161, snmp_community_enc=b"enc",
        snmp_community_rw_enc=None, max_onu_per_port=128,
        software_version="2.1.0", firmware_version="1.0", settings=settings or {})


def test_settings_out_masks_credentials():
    out = svc._settings_out(_olt())
    assert out.cli_username_masked == "********"
    assert out.has_cli_password is True
    assert out.has_snmp_community_rw is False
    dumped = out.model_dump()
    assert "cli_password" not in dumped and "snmp_community" not in dumped
    assert "admin" not in str(dumped)


def test_settings_defaults_and_override():
    out = svc._settings_out(_olt())
    assert out.signal_warn_dbm == -30.0 and out.signal_critical_dbm == -32.0
    assert out.reject_below_dbm is None
    out2 = svc._settings_out(_olt({"signal_warn_dbm": -28.5, "ntp_servers": ["pool.ntp.org"]}))
    assert out2.signal_warn_dbm == -28.5
    assert out2.ntp_servers == ["pool.ntp.org"]
    assert out2.iptv_enabled is True  # default lain tetap
