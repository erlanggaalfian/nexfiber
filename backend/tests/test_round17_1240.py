"""Putaran 17 (jalan 12:40): area C (job/worker) dan D (integrasi perangkat).

Cacat yang ditutup:
- move_onu eksekusi ulang sesudah commit pemilihan index menjawab
  ConflictError permanen padahal tujuannya tercapai sebagian, lalu
  barisnya di-auto-hapus sinkron inventaris.
- replace/move yang langkah hapusnya gagal di tengah transport atau
  worker-nya mati kehabisan percobaan meninggalkan config_state
  success + last_sync_at lama, sehingga auto-hapus bisa membuang
  baris pelanggan.
- Username PPPoE perangkat >100 karakter: jalur update inventaris
  meledakkan flush job metrik, jalur insert menyimpan password tanpa
  username, jalur running-config memotong username diam-diam.
- Histori sinyal optik menyimpan nilai mentah sampel melewati
  validasi yang sama yang menjaga baris ONU.
- Laporan diagnostik membaca CLI lewat cli.show langsung sehingga
  keluaran terpotong cap transport dirender sebagai laporan utuh.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.drivers.transport.output import TRUNCATION_MARKER
from app.drivers.types import DriverResult, OltInventory, OnuSnapshot, OpticalSample
from app.repositories import job_repo
from app.services import onu_service, sync_service

NOW = datetime(2026, 12, 4, 5, 40, tzinfo=UTC)
LONG_USER = "x" * 101


# --- fake sesi bersama -------------------------------------------------------



def _insert_rows(stmt):
    """Baris INSERT massal dari parameter terkompilasi (berindeks _m0.._mN)."""
    params = stmt.compile().params
    if "serial_number_m0" not in params:
        return [params]
    rows, idx = [], 0
    while f"serial_number_m{idx}" in params:
        suffix = f"_m{idx}"
        rows.append({k[: -len(suffix)]: v for k, v in params.items()
                     if k.endswith(suffix)})
        idx += 1
    return rows


class _Result:
    def __init__(self, rows=(), rowcount=1):
        self._rows = list(rows)
        self.rowcount = rowcount

    def scalars(self):
        return iter(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _FakeDb:
    """Sesi minimal: get per (nama model, id), scalar selalu None."""

    def __init__(self, objects=None):
        self.objects = objects or {}
        self.added: list = []
        self.commits = 0
        self.statements: list[str] = []
        self.update_params: list[dict] = []

    async def get(self, model, ident, **_kw):
        return self.objects.get((model.__name__, ident))

    async def scalar(self, _stmt):
        return None

    async def execute(self, stmt):
        self.statements.append(str(stmt))
        if str(stmt).strip().lower().startswith("update"):
            self.update_params.append(stmt.compile().params)
        return _Result()

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        pass


def _onu_ns(**over):
    base = dict(
        id=5, olt_id=7, pon_port_id=11, onu_index=3,
        serial_number="ZTEGC1234567", deleted_at=None,
        config_state="success", status="online", auth_type="sn",
        onu_type="ALL-ONT", onu_type_id=None, name="Pelanggan",
        customer_name="Pelanggan", device_name=None, description=None,
        device_description=None, loid=None, vlan_id=None,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        line_profile_id=None, srv_profile_id=None, admin_state="enabled",
        mac_address=None, software_version=None, hardware_version=None,
        registered_at=NOW - timedelta(days=30), registered_by=1,
        last_sync_at=NOW - timedelta(hours=1), last_seen_at=NOW,
        last_down_at=None, last_down_reason=None,
        rx_power_dbm=-20.0, tx_power_dbm=None, olt_rx_power_dbm=None,
        temperature_c=None, voltage_v=None, bias_current_ma=None,
        pppoe_username="lama@isp", pppoe_password_enc=b"enc-lama",
        wan_mode="pppoe", onu_mode="routing", wan_vlan=100,
        wan_ip_address=None, mgmt_ip_mode=None, ip_address=None,
        service_vlan_ids=None, service_port_indices=None, port_configs=None,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _pon_ns(**over):
    base = dict(id=11, olt_id=7, slot=1, port=1, max_onus=None)
    base.update(over)
    return SimpleNamespace(**base)


def _job_ns(**over):
    base = dict(id=99, job_type="move_onu", onu_id=5, olt_id=7,
                payload={}, created_by=1)
    base.update(over)
    return SimpleNamespace(**base)


# --- C1: move_onu eksekusi ulang melanjutkan, bukan konflik ------------------


class _MoveDriver:
    def __init__(self):
        self.delete_calls = 0
        self.authorize_reqs = []

    async def delete(self, *_a):
        self.delete_calls += 1
        raise AssertionError("delete tidak boleh jalan pada lanjut move")

    async def list_onu_ids(self, _slot, _port):
        return [5]

    async def authorize(self, req):
        self.authorize_reqs.append(req)
        return DriverResult(success=True, raw_command="onu 5 type ALL-ONT",
                            raw_output="ok")


async def test_move_lanjut_sesudah_commit_pemilihan_index():
    """Baris sudah di PON tujuan (percobaan sebelumnya mati sesudah
    commit pemilihan index): move harus melanjutkan otorisasi pada
    index yang sama, bukan gagal ConflictError permanen."""
    target = _pon_ns(id=22, slot=1, port=2)
    onu = _onu_ns(pon_port_id=22, onu_index=5, config_state="configuring")
    olt = SimpleNamespace(id=7, max_onu_per_port=128)
    db = _FakeDb({("Onu", 5): onu, ("PonPort", 22): target, ("Olt", 7): olt})
    driver = _MoveDriver()
    job = _job_ns(payload={"pon_port_id": 22})

    result = await onu_service.move_onu(db, job, driver)

    assert driver.delete_calls == 0
    assert [r.onu_id for r in driver.authorize_reqs] == [5]
    assert onu.config_state == "success"
    assert onu.pon_port_id == 22 and onu.onu_index == 5
    assert "onu 5" in result["raw_command"]


# --- C2: langkah hapus replace gagal di tengah transport ---------------------


class _DeleteBoomDriver:
    async def delete(self, *_a):
        raise DriverError("Timeout membaca keluaran OLT")

    async def list_onu_ids(self, _slot, _port):
        return [3]


async def test_replace_hapus_timeout_menandai_failed_dan_menahan_auto_hapus():
    """driver.delete melempar galat transport: entry perangkat tidak
    pasti, jadi baris wajib failed + last_sync_at kosong (penjaga
    auto-hapus), bukan tetap success ber-last_sync lama."""
    pon = _pon_ns()
    onu = _onu_ns()
    olt = SimpleNamespace(id=7, max_onu_per_port=128)
    db = _FakeDb({("Onu", 5): onu, ("PonPort", 11): pon, ("Olt", 7): olt})
    job = _job_ns(job_type="replace_onu",
                  payload={"serial_number": "ZTEGC7654321"})

    with pytest.raises(DriverError):
        await onu_service.replace_onu(db, job, _DeleteBoomDriver())

    assert onu.config_state == "failed"
    assert onu.last_sync_at is None
    assert onu.serial_number == "ZTEGC1234567"
    assert db.commits >= 1


# --- C3: stale-release menandai replace/move yang kehabisan percobaan --------


async def test_stale_release_replace_move_menandai_onu_failed():
    class _StaleDb(_FakeDb):
        def __init__(self):
            super().__init__()
            self.selects = 0

        async def execute(self, stmt):
            text = str(stmt)
            self.statements.append(text)
            low = text.strip().lower()
            if low.startswith("select"):
                self.selects += 1
                # Select pertama = authorize (kosong), kedua =
                # replace/move (satu ONU kehabisan percobaan).
                return _Result(rows=[5] if self.selects == 2 else [])
            if low.startswith("update"):
                self.update_params.append(stmt.compile().params)
                return _Result(rowcount=1)
            return _Result(rows=[])

    db = _StaleDb()
    released = await job_repo.release_stale_locks(db, timedelta(minutes=5))

    assert released >= 1
    onu_updates = [p for p in db.update_params
                   if p.get("config_state") == "failed"
                   and "last_sync_at" in p and p["last_sync_at"] is None]
    assert onu_updates, "update penanda failed+last_sync kosong tidak ditemukan"


# --- D1: username PPPoE kepanjangan ------------------------------------------


class _AdoptDb:
    """Fake adopsi inventaris: PON 6/1 id 9 ada, baris existing opsional."""

    def __init__(self, existing=None):
        self.existing = existing
        self.added: list = []
        self.insert_params: list[dict] = []

    async def execute(self, stmt):
        text = str(stmt)
        low = text.strip().lower()
        if "pon_ports" in text and low.startswith("select"):
            return _Result(rows=[(6, 1, 9)])
        if "INSERT INTO onus" in text:
            rows = _insert_rows(stmt)
            self.insert_params.extend(rows)
            return _Result(rowcount=len(rows))
        if low.startswith("select") and "onus" in text and self.existing is not None:
            return _Result(rows=[self.existing])
        return _Result(rows=[])

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, _stmt):
        return None

    async def flush(self):
        pass

    def begin_nested(self):
        @asynccontextmanager
        async def _savepoint():
            yield

        return _savepoint()


class _InvDriver:
    def __init__(self, inv):
        self.inv = inv

    async def fetch_inventory(self):
        return self.inv


def _snap(**over):
    base = dict(slot=6, port=1, onu_id=1, serial_number="ZTEGC1234567",
                status="online", onu_type=None, admin_state="enabled",
                pppoe_username=LONG_USER, pppoe_password="rahasia",
                mng_read=True, management_ips=[])
    base.update(over)
    return OnuSnapshot(**base)


async def test_pppoe_username_kepanjangan_update_ditahan_bukan_meledak():
    existing = _onu_ns(pon_port_id=9, onu_index=1)
    inv = OltInventory(onus=[_snap()], vlan_ids=[],
                       state_total=1, state_unresolved=0)
    db = _AdoptDb(existing=existing)
    olt = SimpleNamespace(id=31, status=None, last_sync_at=None, last_error=None)

    out = await sync_service._adopt_inventory(db, olt, _InvDriver(inv), NOW)

    assert out["onus_updated"] == 1
    # Pasangan lama utuh: tidak ditimpa username 101 karakter dan
    # tidak dikosongkan seolah PPPoE dicabut.
    assert existing.pppoe_username == "lama@isp"
    assert existing.pppoe_password_enc == b"enc-lama"
    assert existing.wan_mode == "pppoe"


async def test_pppoe_username_kepanjangan_insert_tidak_menyimpan_password_yatim():
    inv = OltInventory(onus=[_snap(serial_number="ZTEGC9999999")], vlan_ids=[],
                       state_total=1, state_unresolved=0)
    db = _AdoptDb()
    olt = SimpleNamespace(id=31, status=None, last_sync_at=None, last_error=None)

    out = await sync_service._adopt_inventory(db, olt, _InvDriver(inv), NOW)

    assert out["onus_added"] == 1
    assert len(db.insert_params) == 1
    params = db.insert_params[0]
    assert params["pppoe_username"] is None
    assert params["pppoe_password_enc"] is None
    assert params["wan_mode"] is None


def test_sync_wan_running_username_kepanjangan_ditahan():
    onu = _onu_ns()
    output = f"pppoe 1 nat enable user {LONG_USER} password rahasia\n"
    onu_service._sync_wan_from_running(onu, output, set())
    assert onu.pppoe_username == "lama@isp"
    assert onu.pppoe_password_enc == b"enc-lama"

    onu_service._sync_wan_from_running(
        onu, "pppoe 1 nat enable user baru@isp password rahasia2\n", set())
    assert onu.pppoe_username == "baru@isp"


# --- D2: histori optik memakai nilai tervalidasi ------------------------------


class _OpticalDb(_FakeDb):
    def __init__(self, onu):
        super().__init__()
        self._onu = onu

    async def execute(self, stmt):
        self.statements.append(str(stmt))
        return _Result(rows=[(6, 1, self._onu)])


class _OpticalDriver:
    async def fetch_optical(self, _slot, _port):
        return [OpticalSample(slot=6, port=1, onu_id=1,
                              rx_power_dbm=12345.67, tx_power_dbm=999.0,
                              olt_rx_power_dbm=-23.5)]


async def test_histori_optik_tidak_menyimpan_nilai_mentah_di_luar_rentang():
    onu = _onu_ns(pon_port_id=9, onu_index=1)
    db = _OpticalDb(onu)
    olt = SimpleNamespace(id=31, settings=None, status=None,
                          last_sync_at=None, last_error=None)

    out = await sync_service.sync_onu_optical(db, olt, _OpticalDriver())

    assert out["updated"] == 1
    history = [o for o in db.added if o.__class__.__name__ == "OnuSignalHistory"]
    assert len(history) == 1
    # Rx/Tx mentah di luar rentang tidak masuk histori (dan tidak
    # meledakkan Numeric(6,2) saat flush); OLT Rx sah tetap tercatat.
    assert history[0].rx_power_dbm is None
    assert history[0].tx_power_dbm is None
    assert float(history[0].olt_rx_power_dbm) == -23.5
    assert onu.rx_power_dbm == -20.0


# --- D3: laporan diagnostik menolak keluaran terpotong ------------------------


class _TruncatedCli:
    async def show(self, _command, read_timeout=60):
        return "show gpon onu detail-info\nbaris parsial\n" + TRUNCATION_MARKER

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return None


def _driver_with_truncated_cli():
    from app.drivers.zte_c320 import ZteC320Driver

    driver = ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="c", snmp_port=161)
    driver._open_cli = lambda: _TruncatedCli()
    return driver


async def test_laporan_status_menolak_keluaran_terpotong():
    with pytest.raises(DriverError):
        await _driver_with_truncated_cli().fetch_onu_status_report(1, 1, 1)


async def test_laporan_running_config_menolak_keluaran_terpotong():
    with pytest.raises(DriverError):
        await _driver_with_truncated_cli().fetch_onu_running_config(1, 1, 1)
