"""Putaran 80 (rotasi C job/worker + D integrasi device).

C1: aksi tulis langsung API (kind non-job: attached-vlans, eth-port,
wifi-port, wifi-clear, onu-type, voip-*) memegang kunci sesi tulis CLI
tetapi is not kunci tulis per ONU putaran 77, jadi ia bisa menyisip di
tengah job ACS pengubah device ONU yang sama (set-params/reboot/
reset) yang only memegang kunci ONU. Aksi langsung kini mengambil
kunci ONU yang sama (urutan ONU lalu CLI seperti worker).

C2: penundaan sinkron berkala di belakang operator write job hanya
melihat job tulis yang running; aksi tulis langsung API memegang
kunci tulis CLI tanpa baris job, sehingga sinkron berkala bisa mulai
di tengah aksi operator itu dan memperlambat prompt-nya (keputusan
2026-12-05). Probe kunci tulis ikut menunda.

D1: parse_onu_running_state menyelesaikan duplikat bertentangan di
dalam satu stanza dengan first/last-wins (tcont, service-port,
ip-host, security-mgmt, pppoe, name/description), padahal parser
inventaris memperlakukan konflik yang sama sebagai unreadable.
Builder upsert lalu bisa melewati perintah yang sebenarnya perlu
("sudah sama" menurut klaim yang salah). Konflik kini membuat
keadaan stanza itu unreadable (None) sehingga pemanggil jatuh ke
urutan penuh, pola stanza ganda putaran 68.

D2: _parse_onu_wan_remote mengambil baris security-mgmt 1 pertama;
dua baris bertentangan (forward vs discard) adalah ambigu dan
posisi itu kini unreadable, not baris pertama menang.

D3: _decode_onu_rx_dbm mengurangkan 65536 sekali for raw >= 32768,
sehingga raw di luar rentang 16-bit (65536, 70000) terlipat menjadi
bacaan masuk akal (-30,0 / -21,07 dBm) dari agen rusak. Raw di luar
gabungan rentang bertanda/tak-bertanda 16-bit kini unreadable.

D4: decode_service_port_vlan meng-AND raw negatif dengan mask
sehingga -100 menjadi VLAN 3996 karangan; bool/float pecahan juga
terpotong menjadi VLAN sah. Value semacam itu kini unreadable.

D6: _parse_pon_oper_states menyelesaikan pemetaan ifindex/PON yang
bertentangan dengan last-wins; konflik kini membuang pemetaan itu
(oper_state tetap is not diketahui jujur).
"""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import ConflictError, DriverError
from app.drivers.types import DriverResult
from app.drivers.zte_c320 import (
    _decode_onu_rx_dbm,
    _parse_onu_wan_remote,
    _parse_pon_oper_states,
    decode_service_port_vlan,
    parse_onu_running_state,
)
from app.services import onu_action_service as oas
from app.worker import main as worker

# ------------------------------------------------------------------ C1

class _OnuLockFake:
    """Kunci tulis ONU palsu: satu pemegang, try-acquire."""

    def __init__(self):
        self._lock = asyncio.Lock()
        self.entered: list[int] = []
        self.exited: list[int] = []

    @asynccontextmanager
    async def __call__(self, onu_id):
        self.entered.append(onu_id)
        got = not self._lock.locked()
        if got:
            await self._lock.acquire()
        try:
            yield got
        finally:
            self.exited.append(onu_id)
            if got:
                self._lock.release()


class _ActionDb:
    def __init__(self, onu, olt):
        self._onu = onu
        self._olt = olt
        self.commits = 0

    async def get(self, model, ident, **_kw):
        return self._olt if model.__name__ == "Olt" else None

    async def scalar(self, *_a, **_kw):
        # Probe jendela zombie (182 C3) memilih jobs: tidak ada
        # job timeout pada fake ini; scalar lain adalah bacaan
        # ulang identitas ONU sesudah CLI.
        if _a and "jobs" in str(_a[0]):
            return None
        return self._onu

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        return None


def _action_onu():
    return SimpleNamespace(
        id=3, olt_id=8, pon_port_id=2, onu_index=46,
        serial_number="ZTEGC0000046", config_state="success",
        config_method="omci", wan_vlan=15, deleted_at=None,
        tr069_profile_id=None, genieacs_device_id=None,
        port_configs={})


def _wire_action(monkeypatch, onu_lock, driver_calls):
    onu = _action_onu()
    pon = SimpleNamespace(slot=2, port=3)
    olt = SimpleNamespace(id=8, deleted_at=None, is_active=True,
                          vendor="zte", host="192.0.2.1",
                          cli_port=22, snmp_port=161)

    async def fake_onu_pon(_db, _id, _user):
        return onu, pon

    async def fake_lock(_db, _id, attempts):
        return onu

    async def fake_identity(_db, _kind, _onu, _body, _target, _olt):
        return None

    async def fake_log(*_a, **_kw):
        return None

    class FakeDriver:
        async def run_onu_commands(self, commands):
            driver_calls.append(list(commands))
            return DriverResult(
                success=True,
                raw_command=" ; ".join(commands), raw_output="ok")

    @asynccontextmanager
    async def fake_cli_lock(_dkey):
        yield True

    monkeypatch.setattr(oas, "_onu_and_pon", fake_onu_pon)
    monkeypatch.setattr(oas, "_lock_onu_row", fake_lock)
    monkeypatch.setattr(oas, "_identity_conflict", fake_identity)
    monkeypatch.setattr(oas, "log_activity", fake_log)
    monkeypatch.setattr(oas, "_build_commands",
                        lambda *_a, **_kw: ["pon-onu-mng gpon-onu_1/2/3:46",
                                            "no ssid ctrl wifi_0/1", "exit"])
    monkeypatch.setattr(oas.onu_service, "ensure_writes_allowed",
                        lambda: None)
    monkeypatch.setattr(oas, "olt_cli_lock", fake_cli_lock)
    monkeypatch.setattr(oas, "onu_write_lock", onu_lock,
                        raising=False)
    monkeypatch.setattr("app.drivers.factory.build_driver",
                        lambda _olt: FakeDriver())
    user = SimpleNamespace(id=1, role="admin")
    return _ActionDb(onu, olt), onu, user


async def test_direct_action_conflicts_when_onu_write_busy(monkeypatch):
    """Job ACS sedang mengubah ONU ini (kunci ONU terpegang): aksi
    tulis langsung is not menyisip, menjawab 409 dan is not mengirim
    perintah apa pun ke device."""
    lock = _OnuLockFake()
    await lock._lock.acquire()  # job ACS pengubah device berjalan
    calls: list = []
    db, onu, user = _wire_action(monkeypatch, lock, calls)
    with pytest.raises(ConflictError):
        await oas.run_action(
            db, onu.id, "wifi-clear", {"confirm": True, "port": 1}, user)
    assert calls == []
    assert lock.entered == [onu.id]
    assert lock.exited == [onu.id]


async def test_direct_action_runs_and_releases_onu_lock(monkeypatch):
    lock = _OnuLockFake()
    calls: list = []
    db, onu, user = _wire_action(monkeypatch, lock, calls)
    out = await oas.run_action(
        db, onu.id, "wifi-clear", {"confirm": True, "port": 1}, user)
    assert out["ok"] is True
    assert len(calls) == 1
    assert lock.entered == [onu.id]
    assert lock.exited == [onu.id]
    assert not lock._lock.locked()


async def test_direct_action_via_job_does_not_retake_onu_lock(monkeypatch):
    """Jalur via_job: worker sudah memegang kunci ONU selama handler
    berjalan; mengambil try-lock lagi pasti gagal, jadi kunci tidak
    disentuh (pola kunci CLI yang sama)."""
    lock = _OnuLockFake()
    await lock._lock.acquire()  # dipegang worker pemanggil
    calls: list = []
    db, onu, user = _wire_action(monkeypatch, lock, calls)
    out = await oas.run_action(
        db, onu.id, "wifi-clear", {"confirm": True, "port": 1}, user,
        via_job=True)
    assert out["ok"] is True
    assert len(calls) == 1
    assert lock.entered == []


# ------------------------------------------------------------------ C2

class _DeferDb:
    async def scalar(self, *_a, **_kw):
        return None


def _defer_job():
    return SimpleNamespace(id=801, job_type="sync_onu_status",
                           status="running", attempts=1, max_attempts=3,
                           olt_id=31, created_at=None)


async def _defer(monkeypatch, *, write_id, lock_held):
    requeued = []

    async def fake_requeue(_db, job, delay, reason, started_at=None):
        requeued.append((job.id, reason))
        return True

    monkeypatch.setattr(worker.job_repo, "active_write_job_id",
                        AsyncMock(return_value=write_id))
    monkeypatch.setattr(worker, "olt_write_lock_held",
                        AsyncMock(return_value=lock_held))
    monkeypatch.setattr(worker, "_defer_expired",
                        AsyncMock(return_value=False))
    monkeypatch.setattr(worker.job_repo, "requeue_unpenalized",
                        fake_requeue)
    out = await worker._defer_periodic_behind_write(
        _DeferDb(), _defer_job(), 31, 801, None,
        host="192.0.2.1", cli_port=22, snmp_port=161)
    return out, requeued


async def test_periodic_defers_behind_api_direct_write(monkeypatch):
    """Tidak ada job tulis running, tetapi kunci tulis CLI dipegang
    aksi langsung API: sinkron berkala tetap ditunda."""
    out, requeued = await _defer(monkeypatch, write_id=None,
                                 lock_held=True)
    assert out is True
    assert len(requeued) == 1


async def test_periodic_runs_without_write_job_or_lock(monkeypatch):
    out, requeued = await _defer(monkeypatch, write_id=None,
                                 lock_held=False)
    assert out is False
    assert requeued == []


async def test_periodic_probe_failure_does_not_defer(monkeypatch):
    """Probe kunci yang gagal not bukti kunci terpegang: perilaku
    lama (jalan) dipertahankan, sama seperti probe aktivitas CLI."""
    requeued = []

    async def boom(_db, _dkey):
        raise RuntimeError("db putus")

    async def fake_requeue(_db, job, delay, reason, started_at=None):
        requeued.append(job.id)
        return True

    monkeypatch.setattr(worker.job_repo, "active_write_job_id",
                        AsyncMock(return_value=None))
    monkeypatch.setattr(worker, "olt_write_lock_held", boom)
    monkeypatch.setattr(worker.job_repo, "requeue_unpenalized",
                        fake_requeue)
    out = await worker._defer_periodic_behind_write(
        _DeferDb(), _defer_job(), 31, 801, None,
        host="192.0.2.1", cli_port=22, snmp_port=161)
    assert out is False
    assert requeued == []


# ------------------------------------------------------------------ D1

_IFACE = """interface gpon-onu_1/2/3:46
  name Pelanggan_A
  description zone_Uji_odb_A
  tcont 1 profile PROF-A
  gemport 1 tcont 1
  service-port 1 vport 1 user-vlan 15 vlan 15
!
"""

_MNG = """pon-onu-mng gpon-onu_1/2/3:46
  flow 1 switch switch_0/1
  flow 1 pri 0 vlan 15
  gemport 1 flow 1
  ip-host 1 dhcp-enable enable
  security-mgmt 1 state enable mode forward ingress-type wan protocol web
  pppoe 1 nat enable user usera password passa
!
"""


def test_running_state_sehat_tetap_terbaca():
    iface, mng = parse_onu_running_state(_IFACE + _MNG)
    assert iface["tcont"] == {1: "PROF-A"}
    assert iface["name"] == "Pelanggan_A"
    assert mng["ip_host"][1] == {"mode": "dhcp"}
    assert mng["security_mgmt"] == {1: "forward"}


def test_running_state_tcont_bertentangan_tidak_terbaca():
    bad = _IFACE.replace(
        "  gemport 1 tcont 1\n",
        "  tcont 1 profile PROF-B\n  gemport 1 tcont 1\n")
    iface, _mng = parse_onu_running_state(bad + _MNG)
    assert iface is None


def test_running_state_tcont_identik_tetap_terbaca():
    same = _IFACE.replace(
        "  gemport 1 tcont 1\n",
        "  tcont 1 profile PROF-A\n  gemport 1 tcont 1\n")
    iface, _mng = parse_onu_running_state(same + _MNG)
    assert iface["tcont"] == {1: "PROF-A"}


def test_running_state_service_port_bertentangan_tidak_terbaca():
    bad = _IFACE.replace(
        "!\n",
        "  service-port 1 vport 1 user-vlan 100 vlan 100\n!\n", 1)
    iface, _mng = parse_onu_running_state(bad + _MNG)
    assert iface is None


def test_running_state_nama_bertentangan_tidak_terbaca():
    bad = _IFACE.replace("  description", "  name Pelanggan_B\n  description")
    iface, _mng = parse_onu_running_state(bad + _MNG)
    assert iface is None


def test_running_state_ip_host_bertentangan_tidak_terbaca():
    bad = _MNG.replace(
        "  security-mgmt",
        "  ip-host 1 ip 10.10.0.5 mask 255.255.255.0 gateway 10.10.0.1\n"
        "  security-mgmt")
    _iface, mng = parse_onu_running_state(_IFACE + bad)
    assert mng is None


def test_running_state_security_bertentangan_tidak_terbaca():
    bad = _MNG.replace(
        "  pppoe",
        "  security-mgmt 1 state enable mode discard ingress-type wan "
        "protocol web\n  pppoe")
    _iface, mng = parse_onu_running_state(_IFACE + bad)
    assert mng is None


def test_running_state_pppoe_bertentangan_tidak_terbaca():
    bad = _MNG.replace(
        "!\n",
        "  pppoe 1 nat enable user userb password passb\n!\n", 1)
    _iface, mng = parse_onu_running_state(_IFACE + bad)
    assert mng is None


def test_running_state_gemport_flow_bertentangan_tidak_terbaca():
    bad = _MNG.replace(
        "  ip-host",
        "  gemport 1 flow 2\n  ip-host")
    _iface, mng = parse_onu_running_state(_IFACE + bad)
    assert mng is None


# ------------------------------------------------------------------ D2

def _wan_remote_out(*security_lines: str) -> str:
    body = "\n".join(f"  {line}" for line in security_lines)
    return f"pon-onu-mng gpon-onu_1/1/1:5\n{body}\n!\n"


def test_wan_remote_security_bertentangan_tidak_terbaca():
    out = _wan_remote_out(
        "security-mgmt 1 state enable mode forward ingress-type wan protocol web",
        "security-mgmt 1 state enable mode discard ingress-type wan protocol web",
    )
    assert (1, 1, 5) not in _parse_onu_wan_remote(out)


def test_wan_remote_security_identik_tetap_terbaca():
    line = ("security-mgmt 1 state enable mode forward "
            "ingress-type wan protocol web")
    assert _parse_onu_wan_remote(_wan_remote_out(line, line))[(1, 1, 5)] is True


# ------------------------------------------------------------------ D3

def test_decode_onu_rx_di_luar_rentang_16bit_tidak_terbaca():
    # 65536 terlipat menjadi -30,0 dan 70000 menjadi -21,07 pada
    # pengurangan sekali lama: bacaan karangan dari agen rusak.
    assert _decode_onu_rx_dbm(65536) is None
    assert _decode_onu_rx_dbm(70000) is None
    assert _decode_onu_rx_dbm(131071) is None
    assert _decode_onu_rx_dbm(-40000) is None


def test_decode_onu_rx_rentang_sah_tetap_terbaca():
    assert _decode_onu_rx_dbm(5470) == pytest.approx(-19.06)
    assert _decode_onu_rx_dbm(65535) is None  # sentinel
    assert _decode_onu_rx_dbm(-1) is None     # sentinel bertanda
    assert _decode_onu_rx_dbm(-1000) == pytest.approx(-32.0)
    assert _decode_onu_rx_dbm(0) is None


# ------------------------------------------------------------------ D4

def test_decode_service_port_vlan_negatif_tidak_mengarang():
    assert decode_service_port_vlan(-100) is None
    assert decode_service_port_vlan(-1) is None
    assert decode_service_port_vlan(True) is None
    assert decode_service_port_vlan(100.9) is None


def test_decode_service_port_vlan_sah_tetap_terbaca():
    assert decode_service_port_vlan(16484) == 100  # flag 0x4000 + 100
    assert decode_service_port_vlan(100) == 100
    assert decode_service_port_vlan(0) is None
    assert decode_service_port_vlan(4095) is None


# ------------------------------------------------------------------ D6

_NAME_OID = "1.3.6.1.2.1.31.1.1.1.1"
_OPER_OID = "1.3.6.1.2.1.2.2.1.8"


def test_pon_oper_dua_ifindex_bertentangan_dibuang():
    names = [(f"{_NAME_OID}.5", "gpon_1/2/1"),
             (f"{_NAME_OID}.6", "gpon_1/2/1")]
    oper = [(f"{_OPER_OID}.5", 1), (f"{_OPER_OID}.6", 2)]
    # Konflik = tidak terbaca (303 D6): penanda None, bukan
    # keadaan salah satu baris dan bukan absen diam-diam.
    assert _parse_pon_oper_states(names, oper) == {(2, 1): None}


def test_pon_oper_dua_ifindex_sepakat_tetap_terbaca():
    names = [(f"{_NAME_OID}.5", "gpon_1/2/1"),
             (f"{_NAME_OID}.6", "gpon_1/2/1")]
    oper = [(f"{_OPER_OID}.5", 1), (f"{_OPER_OID}.6", 1)]
    assert _parse_pon_oper_states(names, oper) == {(2, 1): "up"}


def test_pon_oper_ifindex_dua_nama_bertentangan_dibuang():
    names = [(f"{_NAME_OID}.5", "gpon_1/2/1"),
             (f"{_NAME_OID}.5", "gpon_1/2/2")]
    oper = [(f"{_OPER_OID}.5", 1)]
    assert _parse_pon_oper_states(names, oper) == {}


def test_pon_oper_sehat_tetap_terbaca():
    names = [(f"{_NAME_OID}.5", "gpon_1/2/1")]
    oper = [(f"{_OPER_OID}.5", "up(1)")]
    assert _parse_pon_oper_states(names, oper) == {(2, 1): "up"}
