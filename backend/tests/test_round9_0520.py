"""Putaran 9 (2026-12-04 05:20 WIB): rotasi E kinerja + F tes.

Perbaikan yang dijaga tes ini:
- P5: derivasi PBKDF2 600 ribu iterasi is not diulang per decrypt_secret
  di jalur panas (build_driver, LIVE, Detail ONU); kunci turunan di-cache
  per (salt, secret) dengan batas, tanpa mengubah format ciphertext.
- P2: _live_prev jalur LIVE dibatasi seperti cache koalesensi lain;
  dict is not tumbuh tanpa batas mengikuti ONU yang pernah dipolling.
- P1: walk SNMP fetch_onu_metadata, fetch_optical, dan fetch_provisioning
  berjalan sejajar (engine per walk) dengan hasil identik, termasuk
  penanganan baris konflik dan kegagalan jujur.
- R9: Detail ONU dan ekspor CSV menjawab Cache-Control no-store.
"""

import asyncio
import time

import pytest
from cryptography.fernet import InvalidToken
from fastapi import Response

from app.core import security
from app.core.exceptions import DriverError
from app.core.security import decrypt_secret, encrypt_secret
from app.drivers.zte_c320 import (
    OID_OLT_RX_POWER,
    OID_ONU_DESCRIPTION,
    OID_ONU_DISTANCE,
    OID_ONU_GEMPORT_DOWN_PROFILE_REF,
    OID_ONU_NAME,
    OID_ONU_RX_POWER,
    OID_ONU_SERIAL,
    OID_ONU_SERVICE_PORT_VLAN,
    OID_ONU_TCONT_PROFILE_REF,
    OID_ONU_TYPE,
    OID_TCONT_PROFILE_MAX_KBPS,
    OID_TCONT_PROFILE_NAME,
    OID_TRAFFIC_PROFILE_NAME,
    OID_TRAFFIC_PROFILE_PIR_KBPS,
    ZteC320Driver,
    encode_pon_ifindex,
)
from app.services import onu_traffic_service as svc


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p", cli_protocol="ssh",
        cli_port=22, snmp_community="c", snmp_port=161,
    )


# --- P5: cache kunci turunan PBKDF2 -----------------------------------------

def test_decrypt_v2_roundtrip_and_derivation_cached():
    security._fernet_v2_for.cache_clear()
    ct = encrypt_secret("komunitas-rahasia")
    assert ct.startswith(b"v2:")
    assert decrypt_secret(ct) == "komunitas-rahasia"
    info_after_first = security._fernet_v2_for.cache_info()
    assert decrypt_secret(ct) == "komunitas-rahasia"
    info_after_second = security._fernet_v2_for.cache_info()
    # Decrypt kedua ciphertext yang sama tidak menurunkan PBKDF2 lagi.
    assert info_after_second.hits == info_after_first.hits + 1
    assert info_after_second.misses == info_after_first.misses


def test_decrypt_v2_wrong_secret_still_fails():
    ct = encrypt_secret("sandi-cli")
    _, salt_b64, token = ct.split(b":", 2)
    import base64

    salt = base64.urlsafe_b64decode(salt_b64)
    with pytest.raises(InvalidToken):
        security._fernet_v2_for(salt, "secret-yang-salah").decrypt(token)


def test_decrypt_legacy_still_readable():
    legacy_token = security._fernet_legacy().encrypt(b"lama")
    assert decrypt_secret(legacy_token) == "lama"
    # Cache legacy tidak mengubah hasil untuk secret yang sama.
    assert security._fernet_legacy() is security._fernet_legacy()


def test_fernet_v2_cache_is_bounded():
    assert security._fernet_v2_for.cache_parameters()["maxsize"] == 256


# --- P2: _live_prev terbatas -------------------------------------------------

class _Counter64(int):
    """Counter pysnmp sungguhan mendukung int()/==; fake
    ber-__str__ saja tertinggal disiplin _snmp_int (301 D7)."""


class _FakeOnu:
    id = 42
    serial_number = "TEST0001"
    onu_index = 7
    olt_id = 8


class _FakeOlt:
    host = "192.0.2.8"
    snmp_port = 161
    snmp_community_enc = b"x"
    is_active = True
    deleted_at = None


class _FakeDb:
    async def get(self, _model, _pk):
        return _FakeOlt()

    async def commit(self):
        # Putaran 38 (E-02): service mengakhiri transaksi sebelum SNMP.
        pass


class _FakeUser:
    id = 1
    role = "superadmin"
    admin_id = None


def _rows(up, down):
    ifindex = svc.encode_perf_ifindex(1, 6)
    # Baris serial posisi (putaran 103): LIVE memverifikasi
    # serial device pada posisi sebelum menjawab counter.
    serial_prefix = f"{svc.OID_ONU_SERIAL}.{svc.encode_pon_ifindex(1, 6)}"
    return {
        svc.OID_OLT_RX_OCTETS: [(f"{svc.OID_OLT_RX_OCTETS}.{ifindex}.7", up)],
        svc.OID_OLT_TX_OCTETS: [(f"{svc.OID_OLT_TX_OCTETS}.{ifindex}.7", down)],
        svc.OID_ONU_SERIAL: [(f"{serial_prefix}.7", "TEST0001")],
    }


async def test_live_prev_evicted_at_cap(monkeypatch):
    async def get_traffic_target(_db, _serial, _scope):
        onu, olt = _FakeOnu(), _FakeOlt()
        return (onu.id, onu.serial_number, onu.onu_index, onu.olt_id,
                1, 6, olt.host, olt.snmp_port, olt.snmp_community_enc,
                True, None)

    monkeypatch.setattr("app.repositories.onu_repo.get_traffic_target",
                        get_traffic_target)
    monkeypatch.setattr(svc, "decrypt_credential", lambda _b, _label=None: "public")
    monkeypatch.setattr(svc, "LIVE_COLD_READ_GAP_S", 0.01)
    monkeypatch.setattr(svc, "_MAX_TRACKED", 3)

    rows = _rows(_Counter64(2_000), _Counter64(8_000_000))

    async def fake_walk(_self, base_oid, stop_oid=None):
        # _walk_octets berjalan pada prefix "<base>.<ifindex>".
        for base, walk_rows in rows.items():
            if base_oid.startswith(base):
                return walk_rows
        return []

    monkeypatch.setattr(
        "app.drivers.transport.snmp.SnmpTransport.bulkwalk", fake_walk)
    async def _get_none(_self, _oid):
        return None

    monkeypatch.setattr("app.drivers.transport.snmp.SnmpTransport.get", _get_none)
    svc._live_cache.clear()
    svc._live_locks.clear()
    svc._live_prev.clear()
    svc._leaf_unsupported.clear()
    now = time.monotonic()
    # Tiga entri lama memenuhi cap; entri tertua (id 1) harus terbuang.
    svc._live_prev[1] = (now - 300, 1, 1, 64, 64)
    svc._live_prev[2] = (now - 200, 1, 1, 64, 64)
    svc._live_prev[3] = (now - 100, 1, 1, 64, 64)

    sample = await svc.read_live(_FakeDb(), "TEST0001", user=_FakeUser())
    assert sample.in_octets == "8000000"
    assert len(svc._live_prev) == 3
    assert 1 not in svc._live_prev
    # Kunci baseline kini identitas serial-posisi (putaran 90),
    # bukan id baris 42.
    live_key = next(k for k in svc._live_prev if isinstance(k, tuple))
    assert live_key[:4] == (8, "TEST0001", 1, 6)
    # Bentuk tuple datar dipertahankan: (cap waktu, download, upload, bit, bit).
    prev = svc._live_prev[live_key]
    assert len(prev) == 5 and prev[1] == 8_000_000 and prev[2] == 2_000
    svc._live_prev.clear()


# --- P1: walk SNMP sejajar ----------------------------------------------------

class _Concurrency:
    def __init__(self):
        self.active = 0
        self.peak = 0

    async def run(self, delay=0.05):
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(delay)
        finally:
            self.active -= 1


async def test_fetch_onu_metadata_walks_in_parallel(monkeypatch):
    driver = _driver()
    good_ifx = encode_pon_ifindex(6, 1)
    conc = _Concurrency()
    serial_bytes = bytes.fromhex("48575443" + "00" * 4)  # HWTC + nol

    async def fake_bulkwalk(base_oid):
        await conc.run()
        if base_oid == OID_ONU_NAME:
            return [
                (f"{OID_ONU_NAME}.{good_ifx}.40", "Pelanggan Uji"),
                # Baris konflik untuk posisi yang sama: dibuang (D20).
                (f"{OID_ONU_NAME}.{good_ifx}.41", "Nama A"),
                (f"{OID_ONU_NAME}.{good_ifx}.41", "Nama B"),
            ]
        if base_oid == OID_ONU_DESCRIPTION:
            return [(f"{OID_ONU_DESCRIPTION}.{good_ifx}.40", "zone_WNG odb_WNG-01B0102")]
        if base_oid == OID_ONU_TYPE:
            return [(f"{OID_ONU_TYPE}.{good_ifx}.40", "ONU-type-eth-4-pots-2-catv-0")]
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{good_ifx}.40", serial_bytes),
                    (f"{OID_ONU_SERIAL}.{good_ifx}.41", serial_bytes)]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_onu_metadata()
    assert conc.peak >= 2  # walk benar-benar tumpang tindih
    by_id = {s.onu_id: s for s in samples}
    assert by_id[40].name == "Pelanggan Uji"
    assert by_id[40].description == "zone_WNG odb_WNG-01B0102"
    assert by_id[41].name is None  # konflik nama: tidak terbaca, bukan tebakan


async def test_fetch_onu_metadata_walk_failure_is_honest(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        await asyncio.sleep(0.01)
        if base_oid == OID_ONU_SERIAL:
            raise DriverError("SNMP walk gagal")
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    with pytest.raises(DriverError):
        await driver.fetch_onu_metadata()


async def test_fetch_optical_walks_in_parallel(monkeypatch):
    driver = _driver()
    conc = _Concurrency()

    async def fake_bulkwalk(base_oid):
        await conc.run()
        if base_oid == OID_ONU_RX_POWER:
            return [(f"{OID_ONU_RX_POWER}.285279745.1.1", 5470)]
        if base_oid == OID_OLT_RX_POWER:
            # Tabel melaporkan dBm x 1000 negatif: -23768 = -23,768 dBm.
            return [(f"{OID_OLT_RX_POWER}.285279745.1", -23768)]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_optical(None, None)
    assert conc.peak == 3  # RX ONU, RX OLT, dan serial sejajar (putaran 66)
    assert [(s.slot, s.port, s.onu_id) for s in samples] == [(6, 1, 1)]
    assert samples[0].rx_power_dbm is not None
    assert samples[0].olt_rx_power_dbm is not None


async def test_fetch_provisioning_walks_in_parallel(monkeypatch):
    driver = _driver()
    good_ifx = encode_pon_ifindex(6, 1)
    conc = _Concurrency()

    async def fake_bulkwalk(base_oid):
        await conc.run(0.03)
        if base_oid == OID_TCONT_PROFILE_NAME:
            return [(f"{OID_TCONT_PROFILE_NAME}.5", "UP-20M")]
        if base_oid == OID_TCONT_PROFILE_MAX_KBPS:
            return [(f"{OID_TCONT_PROFILE_MAX_KBPS}.5", 20480)]
        if base_oid == OID_TRAFFIC_PROFILE_NAME:
            return [(f"{OID_TRAFFIC_PROFILE_NAME}.9", "DN-50M")]
        if base_oid == OID_TRAFFIC_PROFILE_PIR_KBPS:
            return [(f"{OID_TRAFFIC_PROFILE_PIR_KBPS}.9", 51200)]
        if base_oid == OID_ONU_TCONT_PROFILE_REF:
            return [(f"{OID_ONU_TCONT_PROFILE_REF}.{good_ifx}.40.1", 5)]
        if base_oid == OID_ONU_GEMPORT_DOWN_PROFILE_REF:
            return [(f"{OID_ONU_GEMPORT_DOWN_PROFILE_REF}.{good_ifx}.40.1", 9)]
        if base_oid == OID_ONU_SERVICE_PORT_VLAN:
            # decode_service_port_vlan: nilai terenkode device; pakai
            # bentuk yang sama seperti fixture provisioning lama bila ada,
            # di sini nilai mentah tidak terdekode pun tidak menggagalkan.
            return []
        if base_oid == OID_ONU_DISTANCE:
            # 285279745 = ifindex optik PON 6/1 (skema 1082.500).
            return [(f"{OID_ONU_DISTANCE}.285279745.40", 1234)]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    prov = await driver.fetch_provisioning()
    assert conc.peak >= 2
    assert {(p.name, p.direction, p.kbps) for p in prov.profiles} == {
        ("UP-20M", "upload", 20480), ("DN-50M", "download", 51200)}
    assert len(prov.onus) == 1
    entry = prov.onus[0]
    assert (entry.slot, entry.port, entry.onu_id) == (6, 1, 40)
    assert entry.upload_profile == "UP-20M"
    assert entry.download_profile == "DN-50M"
    assert entry.distance_m == 1234
    assert prov.profile_ref_rows == {"upload": 1, "download": 1}


# --- Insiden klaim worker 2026-12-04: FOR UPDATE pada outer join --------------

async def test_claim_next_sql_locks_jobs_only():
    """PostgreSQL menolak FOR UPDATE polos on sisi nullable outer join.

    Tes DB lokal ter-skip tanpa Postgres, jadi SQL klaim dikompilasi ke
    dialek PostgreSQL di sini: klausa kunci must be FOR UPDATE OF jobs.
    Tanpa itu worker gagal mengklaim job apa pun (insiden 05:07 WIB:
    6 job pending, nol berjalan, heartbeat tetap hidup)."""
    from sqlalchemy.dialects import postgresql

    from app.repositories import job_repo

    captured = {}

    class _Result:
        def scalar_one_or_none(self):
            return None

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return _Result()

    assert await job_repo.claim_next(_Db(), "worker-uji") is None
    sql = str(captured["stmt"].compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE OF jobs SKIP LOCKED" in sql
    assert "LEFT OUTER JOIN olts" in sql


def test_system_status_stalled_uses_run_after():
    """Job backoff (run_after masa depan) not job macet.

    Definisi macet must be memakai run_after, not created_at, supaya
    penanda Sistem tertunda is not menyala palsu selama retry terjadwal."""
    import inspect

    from app import main as main_mod

    source = inspect.getsource(main_mod.system_status)
    # Bentuk agregat FILTER putaran 30: ambang macet tetap run_after
    # terhadap satu cap `now` yang sama dengan cek heartbeat.
    assert "Job.run_after <= now - JOB_STALLED_AFTER" in source
    assert "Job.created_at" not in source


# --- R9: no-store Detail ONU dan ekspor CSV -----------------------------------

async def test_get_onu_detail_sends_no_store(monkeypatch):
    from app.routers import onus as onus_router

    async def fake_get_onu(_db, _serial, _user):
        return {"serial_number": "TEST0001"}

    monkeypatch.setattr(onus_router.onu_service, "get_onu", fake_get_onu)
    response = Response()
    result = await onus_router.get_onu(
        "TEST0001", response, db=None, user=_FakeUser())
    assert result == {"serial_number": "TEST0001"}
    assert response.headers["Cache-Control"] == "no-store"


async def test_export_csv_sends_no_store(monkeypatch):
    from app.routers import onus as onus_router
    from app.services.onu_service import CsvExport

    async def fake_open(_db, _user, **_kwargs):
        async def _chunks():
            yield b"a,b\n"

        return CsvExport(total=0, chunks=_chunks())

    monkeypatch.setattr(onus_router.onu_service, "open_csv_export", fake_open)
    response = await onus_router.export_csv(db=None, user=_FakeUser())
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Total-Count"] == "0"
    assert response.headers["X-Truncated"] == "false"
    # Putaran 39 (E-05): ekspor di-stream, bukan satu Response utuh.
    from fastapi.responses import StreamingResponse

    assert isinstance(response, StreamingResponse)
    body = b"".join([chunk async for chunk in response.body_iterator])
    assert body == b"a,b\n"
