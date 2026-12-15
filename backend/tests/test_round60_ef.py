"""Putaran 60 (E Kinerja + F Tes): jalur 2.304 ONU dan kode baru 58/59.

Perbaikan yang dipaku di sini:
- Probe penundaan/penolakan sesi worker sadar host device:
  job tulis baris OLT saudara seperangkat (host dan port sama;
  WNG/TGR berbagi IP lewat NAT dengan port berbeda not saudara) ikut menunda sinkron berkala dan ikut membuktikan
  penolakan sesi disebabkan sesi lain. Sebelumnya probe hanya
  melihat olt_id sendiri padahal kunci sesi sudah berbasis host.
- Adopsi inventaris: indeks posisi O(1) menggantikan pemindaian
  existing x snapshot per serial baru, dan potret pra-fetch hanya
  contains empat kolom yang disalin.
- Cooldown probe community menyapu entri kedaluwarsa saat peta
  membesar (entri mati is not menumpuk selamanya).

Celah tes kode baru yang ditutup:
- device_key menerima host IPv4Address dari kolom INET (e190f7e
  tanpa tes), saudara sehost berbagi kunci, host kosong jatuh ke
  kunci id.
- reset_module_caches mengosongkan kunci SNMP per device,
  hitungan sesi CLI worker, dan cache nama uplink driver.
"""

import time
from datetime import UTC, datetime
from ipaddress import IPv4Address
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.db import _advisory_key, device_key
from app.drivers.types import OltInventory, OnuSnapshot
from app.repositories import job_repo
from app.services import olt_service, sync_service
from app.worker import main as worker

NOW = datetime(2026, 12, 5, 15, 0, tzinfo=UTC)


# --- device_key / kunci advisory (b89e114 + e190f7e) -------------------------

def test_device_key_menerima_ipv4address_dari_kolom_inet():
    # Kolom INET terbaca sebagai IPv4Address, bukan str: kunci
    # harus sama dengan bentuk string host dan port yang sama.
    assert device_key(IPv4Address("10.75.76.70"), 8) == "10.75.76.70:/"
    assert device_key(IPv4Address("10.75.76.70"), 8, 22, 161) == device_key("10.75.76.70", 99, 22, 161)


def test_device_key_saudara_seperangkat_berbagi_kunci():
    # Dua baris OLT satu device fisik (host dan port sama):
    # kunci sesi sama walau id barisnya berbeda. Device berbeda
    # yang berbagi satu IP lewat NAT (port berbeda, kasus WNG/TGR)
    # tidak berbagi kunci.
    assert device_key("10.0.0.1", 1, 22, 161) == device_key("10.0.0.1", 2, 22, 161)
    assert device_key("10.0.0.1", 1, 22, 161) != device_key("10.0.0.1", 1, 2222, 1161)
    assert device_key("10.0.0.1", 1) != device_key("10.0.0.2", 1)


def test_device_key_host_kosong_jatuh_ke_id():
    assert device_key(None, 7) == "id:7"
    assert device_key("  ", 7) == "id:7"
    assert device_key(" 10.0.0.9 ", 7) == "10.0.0.9:/"


def test_advisory_key_stabil_dan_int_diteruskan():
    assert _advisory_key("10.0.0.1") == _advisory_key("10.0.0.1")
    assert _advisory_key("10.0.0.1") != _advisory_key("10.0.0.2")
    assert _advisory_key(42) == 42
    assert 0 <= _advisory_key("10.0.0.1") < 2**31


# --- probe sadar host (job_repo) ---------------------------------------------

class _ScalarDb:
    """Fake sesi yang mencatat statement scalar terakhir."""

    def __init__(self, value=None):
        self.value = value
        self.statements: list = []

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return self.value


def _sql(stmt) -> str:
    return str(stmt.compile())


async def test_active_write_job_id_sadar_host():
    db = _ScalarDb(value=555)
    out = await job_repo.active_write_job_id(
        db, 8, ("tr069_push",), exclude_id=42, host=IPv4Address("10.0.0.1"),
        cli_port=22, snmp_port=161)
    assert out == 555
    sql = _sql(db.statements[0])
    # Cakupan device: subquery baris OLT sehost dan seport,
    # bukan olt_id saja dan bukan host saja (NAT berbagi IP).
    assert "olts.host" in sql
    assert "olts.cli_port" in sql
    assert "olts.snmp_port" in sql
    assert "jobs.olt_id IN" in sql
    params = db.statements[0].compile().params
    assert IPv4Address("10.0.0.1") in params.values()
    assert 22 in params.values()
    assert 161 in params.values()


async def test_active_write_job_id_tanpa_host_tetap_per_olt():
    db = _ScalarDb(value=None)
    out = await job_repo.active_write_job_id(db, 8, ("tr069_push",), exclude_id=42)
    assert out is None
    sql = _sql(db.statements[0])
    assert "olts.host" not in sql
    assert "jobs.olt_id =" in sql


async def test_active_write_job_id_host_tidak_sah_jatuh_ke_olt():
    db = _ScalarDb(value=None)
    await job_repo.active_write_job_id(
        db, 8, ("tr069_push",), exclude_id=42, host="bukan-ip")
    assert "olts.host" not in _sql(db.statements[0])


async def test_exists_other_running_job_sadar_host():
    db = _ScalarDb(value=77)
    out = await job_repo.exists_other_running_job(
        db, 8, exclude_job_id=42, exclude_types=("sync_onu_status",),
        host="10.0.0.1", cli_port=2222, snmp_port=1161)
    assert out is True
    sql = _sql(db.statements[0])
    assert "olts.host" in sql
    assert "olts.cli_port" in sql
    assert "jobs.olt_id IN" in sql
    params = db.statements[0].compile().params
    assert 2222 in params.values()


async def test_defer_periodic_meneruskan_host(monkeypatch: pytest.MonkeyPatch) -> None:
    probe = AsyncMock(return_value=999)
    monkeypatch.setattr(worker.job_repo, "active_write_job_id", probe)
    monkeypatch.setattr(worker, "_defer_expired", AsyncMock(return_value=False))
    monkeypatch.setattr(worker.job_repo, "requeue_unpenalized", AsyncMock())
    handled = await worker._defer_periodic_behind_write(
        MagicMock(), MagicMock(), olt_id=158, job_id=42, claim_token="tok",
        host=IPv4Address("10.0.0.1"))
    assert handled is True
    assert probe.await_args.kwargs["host"] == IPv4Address("10.0.0.1")


async def test_other_cli_activity_meneruskan_host(monkeypatch: pytest.MonkeyPatch) -> None:
    probe = AsyncMock(return_value=True)
    monkeypatch.setattr(worker.job_repo, "exists_other_running_job", probe)
    out = await worker._other_cli_activity(
        MagicMock(), 158, 42, "10.0.0.1", host=IPv4Address("10.0.0.1"),
        cli_port=22, snmp_port=161)
    assert out is True
    assert probe.await_args.kwargs["host"] == IPv4Address("10.0.0.1")
    assert probe.await_args.kwargs["cli_port"] == 22
    assert probe.await_args.kwargs["snmp_port"] == 161


# --- adopsi inventaris: indeks posisi + potret ramping ------------------------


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
    rowcount = 1

    def __init__(self, rows=()):
        self._rows = list(rows)

    def scalars(self):
        return iter(())

    def all(self):
        return list(self._rows)

    def __iter__(self):
        return iter(())


class _AdoptDb:
    """Session at least adopsi: PON 6/1 (id 9) ada, baris existing
    diberikan pemanggil, INSERT onus dicatat parameternya."""

    def __init__(self, existing=()):
        self.existing = list(existing)
        self.statements: list[str] = []
        self.inserts: list[dict] = []
        self.added: list = []

    async def execute(self, stmt):
        text = str(stmt)
        self.statements.append(text)
        if text.strip().lower().startswith("update onus") \
                and "deleted_at" in text:
            # UPDATE auto-hapus massal RETURNING id (putaran 240).
            ids = []
            for value in stmt.compile().params.values():
                if isinstance(value, (list, tuple)):
                    ids.extend(v for v in value if isinstance(v, int))

            class _Rd(_Result):
                def scalars(self_inner):
                    return iter(ids)
            return _Rd()
        if "pon_ports" in text and text.strip().lower().startswith("select"):
            return iter([(6, 1, 9)])
        if "FROM onus" in text:
            existing = self.existing

            class _Ro(_Result):
                def scalars(self_inner):
                    return iter(existing)
            return _Ro()
        if "FROM jobs" in text:
            return _Result()
        if "INSERT INTO onus" in text:
            rows = _insert_rows(stmt)
            self.inserts.extend(rows)
            result = _Result([(900 + i, row.get("serial_number"))
                               for i, row in enumerate(rows)])
            result.rowcount = len(rows)
            return result
        return _Result()

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, stmt):
        return None

    async def flush(self):
        pass

    async def commit(self):
        pass

    def begin_nested(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _savepoint():
            yield

        return _savepoint()


def _existing_onu(**kw):
    base = dict(
        id=11, serial_number="TEST00000011", pon_port_id=9, onu_index=5,
        status="online", config_state="success", last_sync_at=NOW,
        last_seen_at=NOW, last_down_at=None, last_down_reason=None,
        name=None, customer_name=None, description=None,
        device_name=None, device_description=None,
        onu_type=None, onu_type_id=None, admin_state="enabled",
        wan_vlan=None, pppoe_username=None, pppoe_password_enc=None,
        wan_mode=None, onu_mode=None, mgmt_ip_mode=None, ip_address=None,
        wan_ip_address=None, wan_remote_access=False,
        service_port_indices=None, config_method="omci", deleted_at=None,
        rx_power_dbm=None, tx_power_dbm=None, olt_rx_power_dbm=None,
        temperature_c=None, voltage_v=None, bias_current_ma=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


class _Driver:
    def __init__(self, inv):
        self.inv = inv

    async def fetch_inventory(self):
        return self.inv


def _snap(serial, onu_id, status="online"):
    return OnuSnapshot(slot=6, port=1, onu_id=onu_id,
                       serial_number=serial, status=status)


async def test_adopsi_serial_baru_mengeviksi_pemilik_posisi_hilang():
    owner = _existing_onu()
    inv = OltInventory(onus=[_snap("TEST00000099", 5)],
                       vlan_ids=[], state_total=1, state_unresolved=0)
    db = _AdoptDb([owner])
    out = await sync_service._adopt_inventory(
        db, SimpleNamespace(id=31), _Driver(inv), NOW)
    # Pemilik lama tidak ada di device: posisinya dilepas dan
    # serial baru teradopsi, bukan dilewati diam-diam.
    assert owner.onu_index is None
    assert owner.status == "offline"
    assert owner.last_down_reason == "position_reused_by_new_serial"
    assert [p["serial_number"] for p in db.inserts] == ["TEST00000099"]
    assert out["onus_added"] == 1
    # Snapshot utuh: pemilik lama yang hilang ikut auto-hapus.
    assert owner.deleted_at == NOW
    assert out["onus_auto_deleted"] == 1


async def test_adopsi_serial_baru_dilewati_bila_pemilik_masih_di_perangkat():
    owner = _existing_onu()
    # Snapshot memuat pemilik di posisi yang sama DAN serial baru
    # di posisi yang sama (konflik nyata): serial baru dilewati,
    # pemilik tidak dieviksi.
    inv = OltInventory(
        onus=[_snap("TEST00000011", 5), _snap("TEST00000099", 5)],
        vlan_ids=[], state_total=2, state_unresolved=0)
    db = _AdoptDb([owner])
    out = await sync_service._adopt_inventory(
        db, SimpleNamespace(id=31), _Driver(inv), NOW)
    assert owner.onu_index == 5
    assert owner.deleted_at is None
    assert db.inserts == []
    assert out["onus_skipped_unknown_port"] == 1
    assert out["onus_updated"] == 1


async def test_adopsi_banyak_serial_baru_tidak_kuadratik(monkeypatch):
    # 120 pemilik lama hilang, 120 serial baru menempati posisinya.
    # Pemindaian lama memanggil normalize_serial O(pemilik x
    # snapshot); indeks posisi membuatnya linear. Ambang longgar
    # supaya tes tidak rapuh terhadap panggilan linear lain.
    n = 120
    existing = [_existing_onu(id=1000 + i, serial_number=f"TESTSNE{i:06d}",
                              onu_index=i + 1) for i in range(n)]
    inv = OltInventory(
        onus=[_snap(f"TESTSNN{i:06d}", i + 1) for i in range(n)],
        vlan_ids=[], state_total=n, state_unresolved=0)
    calls = {"n": 0}
    real = sync_service.normalize_serial

    def counting(value):
        calls["n"] += 1
        return real(value)

    monkeypatch.setattr(sync_service, "normalize_serial", counting)
    db = _AdoptDb(existing)
    out = await sync_service._adopt_inventory(
        db, SimpleNamespace(id=31), _Driver(inv), NOW)
    assert out["onus_added"] == n
    assert all(o.onu_index is None for o in existing)
    assert calls["n"] < 20 * n, calls


async def test_potret_pra_fetch_hanya_empat_kolom():
    inv = OltInventory(onus=[_snap("TEST00000011", 5)],
                       vlan_ids=[], state_total=1, state_unresolved=0)
    db = _AdoptDb([_existing_onu()])
    await sync_service._adopt_inventory(
        db, SimpleNamespace(id=31), _Driver(inv), NOW)
    onus_selects = [s for s in db.statements if "FROM onus" in s]
    assert onus_selects, db.statements
    pre_fetch_sql = onus_selects[0]
    # Potret hanya menyalin serial/status/baseline nama-deskripsi:
    # kolom berat dan kredensial tidak ikut dimuat.
    assert "onus.device_name" in pre_fetch_sql
    assert "onus.device_description" in pre_fetch_sql
    assert "pppoe_password_enc" not in pre_fetch_sql
    assert "port_configs" not in pre_fetch_sql


# --- cooldown probe community: sapuan entri kedaluwarsa -----------------------

async def test_probe_failure_sapu_entri_kedaluwarsa(monkeypatch):
    # Peta gagal yang membesar disapu entri lewat-cooldown-nya
    # pada kegagalan berikutnya; entri segar bertahan.
    from app.schemas.olt import SnmpCommunityProbeRequest

    now = time.monotonic()
    stale = {(i, f"10.0.1.{i % 250}", 22, "ssh"): now - 3600
             for i in range(300)}
    fresh_key = (999, "10.0.0.50", 22, "ssh")
    olt_service._probe_failure_at.update(stale)
    olt_service._probe_failure_at[fresh_key] = now

    class _BoomDriver:
        def __init__(self, **kw):
            pass

        async def ensure_snmp_communities(self, snmp_port=161, snmp_version="2c"):
            raise RuntimeError("cli putus")

    monkeypatch.setattr(
        "app.drivers.registry.get_driver_class", lambda v, m: _BoomDriver)
    from contextlib import asynccontextmanager as _acm

    @_acm
    async def _free_cli_lock(_dkey):
        yield True

    monkeypatch.setattr(olt_service, "olt_cli_lock", _free_cli_lock)


    class _Db:
        async def scalar(self, *_a, **_kw):
            # Probe jendela zombie (182 C3): tidak ada job timeout.
            return None

        async def execute(self, stmt):
            return _Result()

        def add(self, obj):
            pass

        async def commit(self):
            pass

        async def flush(self):
            pass

    body = SnmpCommunityProbeRequest(
        host="10.0.0.60", cli_username="admin", cli_password="x")
    with pytest.raises(Exception):
        await olt_service.probe_snmp_community(
            _Db(), body, SimpleNamespace(id=5, role="admin"))
    assert fresh_key in olt_service._probe_failure_at
    assert not any(k in olt_service._probe_failure_at for k in stale)
    assert (5, "10.0.0.60", 22, "ssh") in olt_service._probe_failure_at


# --- reset cache lintas tes ---------------------------------------------------

def test_reset_module_caches_mengosongkan_keadaan_baru():
    from conftest import reset_module_caches

    from app.core import db as core_db
    from app.drivers import zte_c320

    core_db._snmp_locks["10.0.0.1"] = object()  # type: ignore[assignment]
    worker._cli_sessions["10.0.0.1"] = 3
    zte_c320._UPLINK_NAMES_CACHE["10.0.0.1:22"] = (0.0, ["gei_1/1"], [])
    reset_module_caches()
    assert core_db._snmp_locks == {}
    assert worker._cli_sessions == {}
    assert zte_c320._UPLINK_NAMES_CACHE == {}


# --- model TGR: pilihan C300 tidak berubah diam-diam ---------------------------

async def test_create_olt_menyimpan_model_kanonis_pilihan_operator(monkeypatch):
    # Jalur buat: isian C300 (termasuk ejaan "ZXA10 C300") tersimpan
    # C300, bukan C320. Satu-satunya jalan menuju C320 adalah
    # model tidak dikirim sama sekali (default skema), dan
    # formulir kini mengirim pilihan eksplisit C320/C300.
    from app.schemas.olt import OltCreate, OltUpdate

    async def fake_owner_id(db, owner_id, user):
        return 1

    async def fake_flush(db):
        for obj in db.added:
            if getattr(obj, "id", None) is None:
                obj.id = 77

    async def fake_commit(db, olt):
        return olt

    monkeypatch.setattr(olt_service, "_owner_id", fake_owner_id)
    monkeypatch.setattr(olt_service, "_flush", fake_flush)
    monkeypatch.setattr(olt_service, "_commit", fake_commit)
    monkeypatch.setattr(olt_service, "log_activity", AsyncMock())
    monkeypatch.setattr(olt_service.olt_onboarding, "start_chain", AsyncMock())

    class _Db:
        def __init__(self):
            self.added = []

        def add(self, obj):
            self.added.append(obj)

    user = SimpleNamespace(id=1, role="superadmin")
    for raw, expected in (("C300", "C300"), ("ZXA10 C300", "C300"),
                          ("c320", "C320")):
        body = OltCreate(name="TGR", host="192.0.2.10", model=raw,
                         cli_username="u", cli_password="p",
                         snmp_community="public")
        olt = await olt_service.create_olt(_Db(), body, user)
        assert olt.model == expected
    # Model tidak dikirim: default skema C320 (bukan hasil kanonisasi
    # yang menimpa pilihan C300).
    body = OltCreate(name="TGR", host="192.0.2.11",
                     cli_username="u", cli_password="p",
                     snmp_community="public")
    assert body.model == "C320"
    # Putaran 64 membalikkan kunci lama: model menentukan driver
    # per model, jadi OLT salah pilih model harus bisa dikoreksi
    # lewat PATCH (validasi pasangan seperti create di service).
    assert "model" in OltUpdate.model_fields
    assert "vendor" in OltUpdate.model_fields
