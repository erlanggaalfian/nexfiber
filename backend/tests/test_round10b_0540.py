"""Tes temuan auditor backend putaran 10 (jalan 2026-12-04 05:40 WIB).

Fixture berlabel sintetis: bentuknya mengikuti format kolom yang
terverifikasi di NEXFIBER-CLI-REFERENCE.md dan transkrip nyata repo,
tetapi baris tepi (RealType kosong, ambang alarm, service-port tidak
kontigu) adalah konstruksi sintetis for mengunci perilaku parser.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.drivers import zte_c320 as zc
from app.drivers import zte_onu_actions as za
from app.drivers.onu_report import PPPOE_UNREADABLE, parse_pppoe
from app.services.onu_device_metadata import parse_service_ports
from app.services.sync_service import _clip_marked

FIX = Path(__file__).parent / "fixtures" / "cli"


def _fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


# --- temuan 2 dan 19: indeks service-port nyata -------------------------------

def test_service_port_trailing_params_and_noncontiguous():
    ports = parse_service_ports(_fixture("zte_show_running_config_service_ports_sintetis.txt"))
    assert [(p.service_port, p.vlan) for p in ports] == [(1, 15), (3, 100)]


def test_attached_vlans_removes_real_index_3():
    cmds = za.build_attached_vlans(2, 1, 1, [15], previous_indices=[1, 3])
    assert "no service-port 3" in cmds
    assert "no service-port 2" not in cmds
    assert cmds.count("service-port 1 vport 1 user-vlan 15 vlan 15") == 1


def test_attached_vlans_rejects_bad_indices():
    with pytest.raises(za.CommandValidationError):
        za.build_attached_vlans(2, 1, 1, [15], previous_indices=[1, 9999])
    with pytest.raises(za.CommandValidationError):
        za.build_attached_vlans(2, 1, 1, [15], previous_count=65)


def test_inventory_sp_indices_parser():
    out = _fixture("zte_show_running_config_service_ports_sintetis.txt") + "!\n"
    rows = zc._parse_onu_service_port_indices(out)
    # Fixture memuat baris "service-port rusak": sejak putaran 107
    # D7 baris service-port yang tidak cocok pola lengkap membuat
    # daftar indeks posisi itu tidak terbaca (parsial tidak boleh
    # mengaku lengkap), bukan dilewati diam-diam menjadi [1, 3].
    assert (2, 1, 1) not in rows
    bersih = out.replace(" service-port rusak vport 9 user-vlan 7 vlan 7\n", "")
    assert zc._parse_onu_service_port_indices(bersih).get((2, 1, 1)) == [1, 3]


# --- temuan 7, 8, 9: uplink ----------------------------------------------------

def test_uplink_config_pvid_and_accumulated_tags():
    parsed = zc.parse_uplink_config(_fixture("zte_show_uplink_config_sintetis.txt"))
    gei = parsed["gei_1/5/1"]
    assert gei["pvid"] == 100
    assert gei["tagged_vlans"] == "15,300,301,302,400"
    assert gei["untagged_vlans"] == "100,200"
    assert parsed["xgei_1/19/1"]["tagged_vlans"] == "15,39"
    assert parsed["xgei_1/19/1"]["pvid"] is None


def test_validate_uplink_name_one_definition():
    assert zc.validate_uplink_name("GEI_1/1/1") == "gei_1/1/1"
    assert zc.validate_uplink_name("xgei-1/19/1") == "xgei_1/19/1"
    for bad in ("gei-foo", "gpon-olt_1/2/1", "gei uplink utama", ""):
        with pytest.raises(zc.CommandValidationError):
            zc.validate_uplink_name(bad)


class _FakeCli:
    def __init__(self, state_out: str):
        self.state_out = state_out
        self.sent: list[list[str]] = []

    async def show(self, command: str, read_timeout: int = 60) -> str:
        if command == "write":
            return "Writing configuration into flash....[OK]"
        return self.state_out


class _FakeCtx:
    def __init__(self, cli):
        self.cli = cli

    async def __aenter__(self):
        return self.cli

    async def __aexit__(self, *exc):
        return False


def _driver_with_state(state_out: str):
    driver = object.__new__(zc.ZteC320Driver)
    cli = _FakeCli(state_out)
    driver._open_cli = lambda: _FakeCtx(cli)

    async def fake_send(_cli, commands, persist=False, absent_ok=frozenset()):
        cli.sent.append(list(commands))
        from app.drivers.types import DriverResult
        return DriverResult(success=True, raw_command=" ; ".join(commands),
                            raw_output="[OK]")

    driver._send_config = fake_send
    return driver, cli


@pytest.mark.asyncio
async def test_set_vlan_ports_untagged_sets_pvid():
    state = ("interface gei_1/5/1\n switchport mode trunk\n"
             " switchport default vlan 1\n exit\n")
    driver, cli = _driver_with_state(state)
    result = await driver.set_vlan_ports(100, {"gei_1/5/1": "untagged"})
    assert result.success
    flat = [c for batch in cli.sent for c in batch]
    assert "switchport default vlan 100" in flat
    assert "switchport vlan 100 untag" in flat


@pytest.mark.asyncio
async def test_set_vlan_ports_tagged_on_hybrid_skips_trunk_mode():
    state = ("interface gei_1/5/1\n switchport mode hybrid\n"
             " switchport default vlan 100\n exit\n")
    driver, cli = _driver_with_state(state)
    result = await driver.set_vlan_ports(15, {"gei_1/5/1": "tagged"})
    assert result.success
    flat = [c for batch in cli.sent for c in batch]
    assert "switchport mode trunk" not in flat
    assert "switchport vlan 15 tag" in flat


@pytest.mark.asyncio
async def test_set_vlan_ports_tagged_unknown_mode_fails_honest():
    driver, cli = _driver_with_state("interface gei_1/5/1\n exit\n")
    result = await driver.set_vlan_ports(15, {"gei_1/5/1": "tagged"})
    assert not result.success
    assert cli.sent == []


# --- temuan 10: clip terpotong --------------------------------------------------

def test_clip_marked_flags_truncation():
    value, truncated = _clip_marked("x" * 600, 512)
    assert truncated and len(value) == 512
    value, truncated = _clip_marked("pendek", 512)
    assert not truncated and value == "pendek"


# --- temuan 11: real_type kartu --------------------------------------------------

def test_cards_real_type_not_invented_and_single_version_unlabeled():
    cards = zc._parse_cards(_fixture("zte_show_card_sintetis.txt"))
    by_slot = {c.slot: c for c in cards}
    assert by_slot[0].real_type == "SCXN"
    assert by_slot[0].hardware_version == "V1.0"
    assert by_slot[0].software_version == "V5.10.50"
    assert by_slot[1].real_type is None
    assert by_slot[1].hardware_version is None
    assert by_slot[1].software_version is None
    assert by_slot[2].real_type == "GFBT"


# --- temuan 12: PPPoE --------------------------------------------------------------

def test_pppoe_truncated_after_password_unreadable():
    assert parse_pppoe("pppoe 1 user pelanggan@isp password") == PPPOE_UNREADABLE


def test_pppoe_long_username_unreadable():
    assert parse_pppoe(f"pppoe 1 user {'u' * 101} password rahasia") == PPPOE_UNREADABLE


def test_pppoe_normal_pair_still_read():
    assert parse_pppoe("pppoe 1 user pelanggan@isp password rahasia") == (
        "pelanggan@isp", "rahasia")


# --- temuan 13: detail-info dan attenuation -----------------------------------------

def test_detail_info_threshold_lines_do_not_overwrite_measurements():
    detail = zc._parse_onu_detail_info(_fixture("zte_show_onu_detail_info_sintetis.txt"))
    assert detail.rx_power_dbm == pytest.approx(-22.5)
    assert detail.tx_power_dbm == pytest.approx(2.1)
    assert detail.olt_rx_power_dbm == pytest.approx(-25.3)
    assert detail.temperature_c == pytest.approx(41.0)
    assert detail.distance_m == 1832


def test_attenuation_reversed_order():
    rx, tx, olt_rx = zc._parse_attenuation(
        _fixture("zte_show_pon_power_attenuation_sintetis.txt"), None, None, None)
    assert rx == pytest.approx(-22.5)
    assert tx == pytest.approx(2.1)
    assert olt_rx == pytest.approx(-25.3)


# --- temuan 14: kbps profil ------------------------------------------------------------

def test_traffic_profile_below_64_kbps_unmapped():
    profiles = zc._parse_traffic_profiles(_fixture("zte_show_traffic_profiles_sintetis.txt"))
    by_name = {p.name: p.kbps for p in profiles}
    assert by_name["UP-5M"] == 5000
    assert by_name["UP-0"] is None
    assert by_name["DN-20M"] == 20000
    assert by_name["DN-32"] is None


# --- temuan 16: otorisasi peran 403 ------------------------------------------------------

def test_role_authorization_is_forbidden_not_validation():
    from app.core.exceptions import ForbiddenError
    from app.services.user_service import _may_set_role

    admin = SimpleNamespace(role="admin")
    with pytest.raises(ForbiddenError):
        _may_set_role("superadmin", admin)


# --- temuan 15: bentuk galat actions ------------------------------------------------------

@pytest.mark.asyncio
async def test_actions_router_wraps_app_errors_as_action_result(monkeypatch):
    from app.core.exceptions import ForbiddenError
    from app.routers import onu_actions

    async def boom(*args, **kwargs):
        raise ForbiddenError("khusus manager")

    monkeypatch.setattr(onu_actions.onu_action_service, "run_action", boom)
    response = SimpleNamespace(headers={}, status_code=200)
    result = await onu_actions.run_action(
        1, "reboot", {}, response, db=None, user=SimpleNamespace(id=1))
    assert response.status_code == 403
    assert result.ok is False
    assert result.detail == "khusus manager"
