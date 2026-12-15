"""Item 9 antrean test ONU (2026-12-12 kasus 12).

Tukar VLAN internet 68 ke 69 pada ONU service-port nyata
1=68, 2=100 (management) mengirim no service-port 1 lalu
service-port 3 vport 3 yang ditolak OLT (gemport 3 tidak ada
pada templat authorize): internet hilang, DB tetap klaim
[68,100] success. Resync-config sesudahnya 500 MissingGreenlet
tanpa job: _wan_vlan_missing membaca onu.wan_mode yang tidak
dimuat _ACTION_ONU_COLUMNS (load_only) pada sesi async.
"""
import pytest

from app.drivers.zte_onu_actions import attached_vlans_plan


def test_swap_memakai_ulang_indeks_lama_bukan_vport_baru():
    cmds, final = attached_vlans_plan(
        2, 6, 106, [69, 100], current_map={1: 68, 2: 100},
        management_vlans={100})
    assert cmds == [
        "interface gpon-onu_1/2/6:106",
        "no service-port 1",
        "service-port 1 vport 1 user-vlan 69 vlan 69",
        "exit",
    ]
    assert final == {1: 69, 2: 100}


def test_pemulihan_indeks_hilang_memakai_lubang_indeks_1():
    # Keadaan sesudah kegagalan item 9: hanya management tersisa.
    # Pasang kembali 68 wajib di indeks/vport 1, bukan 3.
    cmds, final = attached_vlans_plan(
        2, 6, 106, [68, 100], current_map={2: 100},
        management_vlans={100})
    assert "service-port 1 vport 1 user-vlan 68 vlan 68" in cmds
    assert not any("service-port 3" in c for c in cmds)
    assert final == {1: 68, 2: 100}


def test_tambahan_baru_dibuat_sebelum_penghapusan_lama():
    # Tambahan di indeks segar (70) harus terbukti bisa dibuat
    # sebelum service-port lama (68) dihapus.
    cmds, final = attached_vlans_plan(
        2, 6, 106, [69, 70, 100], current_map={1: 68, 2: 100},
        management_vlans={100})
    assert cmds.index("service-port 3 vport 3 user-vlan 70 vlan 70") \
        < cmds.index("no service-port 1")
    assert final == {1: 69, 2: 100, 3: 70}


_RUNNING = """interface gpon-onu_1/2/6:106
  name test
  tcont 1 profile 50M
  service-port 1 vport 1 user-vlan 68 vlan 68
  service-port 2 vport 2 user-vlan 100 vlan 100
!
pon-onu-mng gpon-onu_1/2/6:106
  ip-host 2 dhcp-enable enable
!
"""
_RUNNING_LOST = _RUNNING.replace(
    "  service-port 1 vport 1 user-vlan 68 vlan 68\n", "")


def _driver(monkeypatch, reads, sends):
    from app.drivers.types import DriverResult
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="x",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)
    read_q, send_q, sent = list(reads), list(sends), []

    class _Cli:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    async def _read(cli, iface):
        return read_q.pop(0)

    async def _send(cli, commands, *, persist=True, absent_ok=frozenset()):
        sent.append(list(commands))
        ok = send_q.pop(0)
        return DriverResult(
            success=ok, raw_command=";".join(commands), raw_output="",
            message="" if ok else "OLT rejected command")

    monkeypatch.setattr(driver, "_open_cli", lambda: _Cli())
    monkeypatch.setattr(driver, "_read_onu_state", _read)
    monkeypatch.setattr(driver, "_send_config", _send)
    return driver, sent


@pytest.mark.asyncio
async def test_kegagalan_sebagian_memulihkan_service_port_lama(monkeypatch):
    # Kiriman pertama gagal sesudah no service-port 1 terlanjur
    # terkirim (keadaan terbaca hanya management): driver wajib
    # memasang kembali 68 di indeks 1 dan melapor gagal jujur
    # dengan peta asal, bukan membiarkan DB mengklaim [68,100]
    # padahal perangkat kehilangan internet.
    driver, sent = _driver(
        monkeypatch, [_RUNNING, _RUNNING_LOST, _RUNNING],
        sends=[False, True])
    result = await driver.set_attached_vlans(
        2, 6, 106, vlans=[69, 100], management_vlans={100})
    assert result.success is False
    assert len(sent) == 2
    assert "service-port 1 vport 1 user-vlan 68 vlan 68" in sent[1]
    assert result.attached_service_ports == {1: 68, 2: 100}
    assert result.attached_partial is False


@pytest.mark.asyncio
async def test_pemulihan_gagal_melapor_peta_aktual_sebagian(monkeypatch):
    driver, sent = _driver(
        monkeypatch, [_RUNNING, _RUNNING_LOST, _RUNNING_LOST],
        sends=[False, False])
    result = await driver.set_attached_vlans(
        2, 6, 106, vlans=[69, 100], management_vlans={100})
    assert result.success is False
    assert result.attached_service_ports == {2: 100}
    assert result.attached_partial is True


@pytest.mark.asyncio
async def test_resync_enqueue_memuat_wan_mode():
    # Kolom yang dibaca _wan_vlan_missing pada jalur enqueue
    # per-id wajib dimuat query get_scoped_onu_with_pon, kalau
    # tidak aksesnya lazy-load sinkron (MissingGreenlet 500).
    from sqlalchemy.dialects import postgresql

    from app.repositories import onu_repo

    captured = {}

    class _Result:
        def first(self):
            return None

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return _Result()

    assert await onu_repo.get_scoped_onu_with_pon(_Db(), 7372, None) is None
    sql = str(captured["stmt"].compile(dialect=postgresql.dialect()))
    assert "onus.wan_mode" in sql
    assert "onus.wan_vlan" in sql
    assert "onus.vlan_id" in sql
