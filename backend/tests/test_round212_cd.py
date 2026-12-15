"""Putaran 212 backend (rotasi C job/worker + D integrasi device).

C212-1: GET Detail ONU (by-id/serial) menulis cache derive WAN
        TR-069 dengan commit tanpa penjaga: commit yang menjadi
        korban deadlock/serialisasi penulis lain baris ONU yang
        sama (sinkron inventaris, penyelesaian derive latar
        belakang) mengubah GET baca menjadi 409 sesaat
        (terbukti produksi 2026-12-09 04:44 WIB, satu 409 di
        antara 27 jawaban 200). Penyimpanan cache adalah
        best-effort: konflik kunci diulang sekali di bawah
        kunci baris, kegagalan kedua menyerah diam-diam dan
        respons tetap Value device.
C212-2: stale-release only meValue cap kunci dari sisi bawah:
        locked_at jauh di masa depan (jam mundur sesudah
        heartbeat terakhir, suntingan manual) is not pernah
        memenuhi `locked_at < cutoff`, sehingga job yang
        worker-nya mati tertinggal running tanpa batas dan
        cabang running gerbang tulis ikut memblokir klaim
        tulis device itu. Cap masa depan diValue dua sisi
        pola jendela zombie 203 C3.
C212-3: probe aktivitas CLI yang gagal dijawab "tidak ada sesi
        lain": penolakan sesi yang sebenarnya disebabkan sesi
        lain mengonsumsi percobaan dan menandai OLT
        unreachable. Probe gagal adalah is not diketahui;
        penundaannya tetap berujung jujur lewat _defer_expired.
C212-4: bukti kredensial dihitung se-device fisik: sukses
        baris OLT saudara membuktikan queue sesi bergerak,
        not kredensial baris ini diterima. Sesudah rotasi
        satu baris, penolakan login baris berkredensial salah
        tertunda sampai batas absolut. Bukti kini per baris.
D212-1: baris flow/gemport/vlan-filter berbentuk sah tetapi
        is not terparse pola persisnya dilewati diam-diam:
        kandidat Management IP terbaca parsial lalu sinkron
        mengosongkan Management IP dan VLAN WAN yang tidak
        berubah di device. Akuntansi baris berbentuk yang
        is not ter-resolve pola 107 D6/206 D2/209 D1, plus
        penanda wan_vlan_unreadable pola pppoe_unreadable.
D212-2: baris walk optik SNMP yang suffix-nya rusak tetapi
        teratribusi posisinya dilewati, lalu sampel sentinel
        dari walk pasangannya mengosongkan Rx ONU online.
        Posisi teratribusi dikeluarkan dari sampel siklus ini
        (tidak diketahui), pola 209 D1 on walk optik.
D212-3: paginasi faults() GenieACS tanpa penjaga kemajuan:
        NBI/proxy yang mengabaikan skip mengembalikan halaman
        penuh yang sama selamanya. Halaman penuh tanpa _id
        baru adalah AcsError transien.
D212-4: daftar fault TR-069 meneruskan message/detail ACS
        mentah ke respons; fault 9007 bisa menggemakan nilai
        rahasia yang ditolak. Redaksi yang sama dengan jalur
        task (152 D1) kini menutup daftar fault.
"""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import DBAPIError

from app.repositories import job_repo
from app.services import onu_service


def _compiled(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


# --- C212-1: commit derive GET tidak boleh menjadi 409 -------------


class _DeadlockOrig(Exception):
    sqlstate = "40P01"


def _deadlock() -> DBAPIError:
    return DBAPIError("UPDATE onus", {}, _DeadlockOrig("deadlock detected"))


def _onu():
    return SimpleNamespace(
        id=764, serial_number="HWTC23097EB1", genieacs_device_id="dev-1",
        config_method="tr069", deleted_at=None,
        onu_mode=None, wan_mode=None, pppoe_username=None,
        pppoe_password_enc="cipher-lama", wan_ip_address=None,
        wan_vlan=None, ip_address=None, mgmt_ip_mode=None)


DERIVED = {"onu_mode": "routing", "wan_mode": "pppoe",
           "pppoe_username": "user@isp", "pppoe_password": "rahasia-baru",
           "wan_ip_address": "172.29.1.2", "wan_vlan": 15,
           "ip_address": None, "mgmt_ip_mode": None}


class _DeriveDb:
    """Sesi palsu: commit gagal deadlock sebanyak `deadlocks` kali."""

    def __init__(self, onu, deadlocks: int):
        self.onu = onu
        self.deadlocks_left = deadlocks
        self.commits = 0
        self.rollbacks = 0
        self.refreshes = 0
        self.scalar_calls = 0
        # Potret nilai DB: rollback/refresh refresh nilai ini,
        # meniru kedaluwarsa atribut sesudah rollback sesi nyata.
        self._db_snapshot = dict(vars(onu))

    async def commit(self):
        self.commits += 1
        if self.deadlocks_left > 0:
            self.deadlocks_left -= 1
            raise _deadlock()
        self._db_snapshot = dict(vars(self.onu))

    async def rollback(self):
        self.rollbacks += 1
        vars(self.onu).update(self._db_snapshot)

    async def scalar(self, _stmt):
        self.scalar_calls += 1
        return self.onu

    async def refresh(self, _obj, *_a, **_kw):
        self.refreshes += 1
        vars(self.onu).update(self._db_snapshot)


@pytest.mark.asyncio
async def test_commit_derive_deadlock_diulang_di_bawah_kunci(monkeypatch):
    onu = _onu()
    db = _DeriveDb(onu, deadlocks=1)
    enc = await onu_service._persist_derived_wan(db, onu, DERIVED)
    # Tidak meledak ke handler 409: percobaan kedua di bawah kunci
    # baris menyimpan hasil derive.
    assert db.commits == 2
    assert db.scalar_calls == 1
    assert onu.wan_mode == "pppoe"
    # Enkripsi tampil adalah pasangan device sesudah apply,
    # bukan cipher lama.
    assert enc is not None and enc != "cipher-lama"


@pytest.mark.asyncio
async def test_commit_derive_deadlock_dua_kali_menyerah_diam_diam():
    onu = _onu()
    db = _DeriveDb(onu, deadlocks=2)
    enc = await onu_service._persist_derived_wan(db, onu, DERIVED)
    # GET tetap menjawab nilai device: tidak ada exception,
    # baris di-refresh sesudah rollback terakhir.
    assert db.commits == 2
    assert db.refreshes >= 1
    assert enc is not None and enc != "cipher-lama"


@pytest.mark.asyncio
async def test_commit_derive_galat_db_lain_tetap_diteruskan():
    class _Orig(Exception):
        sqlstate = "23502"

    class _Db(_DeriveDb):
        async def commit(self):
            raise DBAPIError("UPDATE onus", {}, _Orig("not null"))

    onu = _onu()
    with pytest.raises(DBAPIError):
        await onu_service._persist_derived_wan(_Db(onu, 0), onu, DERIVED)


@pytest.mark.asyncio
async def test_persist_derive_tanpa_perubahan_tidak_commit():
    onu = _onu()
    onu.wan_mode = "dhcp"
    onu.onu_mode = "routing"
    onu.wan_ip_address = "172.29.1.2"
    onu.wan_vlan = 15
    onu.pppoe_password_enc = None
    db = _DeriveDb(onu, deadlocks=0)
    enc = await onu_service._persist_derived_wan(db, onu, {
        "onu_mode": "routing", "wan_mode": "dhcp",
        "pppoe_username": None, "pppoe_password": None,
        "wan_ip_address": "172.29.1.2", "wan_vlan": 15,
        "ip_address": None, "mgmt_ip_mode": None})
    assert db.commits == 0
    assert enc is None


# --- C212-2: stale-release menilai cap masa depan dua sisi ---------


class _StaleDb:
    """Sesi palsu yang merekam statement release_stale_locks."""

    def __init__(self):
        self.statements = []

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        return SimpleNamespace(rowcount=0, all=lambda: [])

    async def commit(self):
        return None


@pytest.mark.asyncio
async def test_stale_release_menilai_cap_kunci_masa_depan():
    db = _StaleDb()
    await job_repo.release_stale_locks(db, timedelta(minutes=5))
    sqls = [_compiled(s) for s in db.statements]
    updates = [s for s in sqls if s.startswith("UPDATE jobs")]
    assert len(updates) >= 3
    for sql in updates:
        # Batas bawah lama tetap ada...
        assert "coalesce(jobs.locked_at, jobs.started_at) <" in sql
        # ...dan batas atas masa depan menutup cap yang tidak
        # masuk akal: cap melewati sekarang + satu jendela basi
        # adalah basi, bukan bukti klaim hidup.
        assert "coalesce(jobs.locked_at, jobs.started_at) >" in sql


# --- C212-3: probe aktivitas CLI failed = tidak diketahui -----------


@pytest.mark.asyncio
async def test_probe_aktivitas_cli_gagal_menunda_bukan_menggagalkan(monkeypatch):
    from app.worker import main as worker_main

    async def boom(*_a, **_kw):
        raise RuntimeError("koneksi pool putus")

    monkeypatch.setattr(job_repo, "exists_other_running_job", boom)
    assert await worker_main._other_cli_activity(
        object(), 7, 99) is True


@pytest.mark.asyncio
async def test_probe_aktivitas_cli_sehat_tetap_menjawab_bukti(monkeypatch):
    from app.worker import main as worker_main

    async def no_other(*_a, **_kw):
        return False

    async def lock_free(*_a, **_kw):
        return False

    monkeypatch.setattr(job_repo, "exists_other_running_job", no_other)
    monkeypatch.setattr(job_repo, "exists_cli_job_finished_since", no_other)
    monkeypatch.setattr(job_repo, "zombie_cli_session_active", no_other)
    monkeypatch.setattr(worker_main, "olt_write_lock_held", lock_free)
    monkeypatch.setattr(worker_main, "cli_read_lock_held", lock_free)
    assert await worker_main._other_cli_activity(
        object(), 7, 99) is False


# --- C212-4: bukti kredensial hanya baris OLT yang sama ------------


@pytest.mark.asyncio
async def test_bukti_kredensial_tidak_memakai_baris_saudara():
    from app.worker import main as worker_main

    class _Db:
        def __init__(self):
            self.stmt = None

        async def scalar(self, stmt):
            self.stmt = stmt
            return None

    db = _Db()
    proven = await worker_main._credentials_recently_proven(
        db, 7, 99, host="192.0.2.7", cli_port=22, snmp_port=161)
    assert proven is False
    sql = _compiled(db.stmt)
    # Predikat baris ini saja: tanpa subquery saudara sehost.
    assert "jobs.olt_id = 7" in sql
    assert "olts.host" not in sql


# --- D212-1: baris flow/gemport berbentuk tidak ter-resolve ---------

_STANZA_MGMT_RUSAK = (
    "  flow 1 pri 0 vlan 15\n"
    "  flow 2 pri 0 vlan 100 token-ekstra\n"
    "  gemport 1 flow 1\n"
    "  gemport 2 flow 2\n"
    "  ip-host 1 dhcp-enable enable\n"
    "  ip-host 2 dhcp-enable enable\n")

_STANZA_SEHAT = (
    "  flow 1 pri 0 vlan 15\n"
    "  flow 2 pri 0 vlan 100\n"
    "  gemport 1 flow 1\n"
    "  gemport 2 flow 2\n"
    "  ip-host 1 dhcp-enable enable\n"
    "  ip-host 2 dhcp-enable enable\n")


def test_flow_berbentuk_rusak_membuat_kandidat_tidak_terbaca():
    from app.drivers.onu_report import parse_management_ip

    # Kode lama: [(15, "dhcp", None)] parsial -> sinkron
    # mengosongkan IP manajemen. Baris flow 2 rusak berarti
    # daftar tidak terbaca utuh.
    assert parse_management_ip(_STANZA_MGMT_RUSAK) is None
    assert parse_management_ip(_STANZA_SEHAT) == [
        (15, "dhcp", None, None, None, None), (100, "dhcp", None, None, None, None)]


def test_gemport_berbentuk_rusak_membuat_kandidat_tidak_terbaca():
    from app.drivers.onu_report import parse_management_ip

    stanza = _STANZA_SEHAT.replace(
        "gemport 2 flow 2\n", "gemport 2 flow 2 token-ekstra\n")
    assert parse_management_ip(stanza) is None


def test_flow1_berbentuk_rusak_terbaca_unreadable_bukan_hilang():
    from app.drivers.onu_report import flow1_unreadable, parse_wan_vlan

    rusak = _STANZA_SEHAT.replace(
        "flow 1 pri 0 vlan 15\n", "flow 1 pri 0 vlan 15 token-ekstra\n")
    assert parse_wan_vlan(rusak) is None
    assert flow1_unreadable(rusak) is True
    # Stanza sehat tanpa flow 1: hilang sungguhan, bukan unreadable.
    tanpa_flow1 = _STANZA_SEHAT.replace("  flow 1 pri 0 vlan 15\n", "")
    assert flow1_unreadable(tanpa_flow1) is False
    assert flow1_unreadable(_STANZA_SEHAT) is False


def test_vlan_filter_berbentuk_rusak_tidak_dipasangkan_fallback():
    from app.drivers.onu_report import _host_vlan_map

    text = (
        "  vlan-filter iphost 2 pri 0 vlan 100 token-ekstra\n"
        "  flow 2 pri 0 vlan 15\n"
        "  gemport 2 flow 2\n"
        "  ip-host 2 dhcp-enable enable\n")
    # Host 2 berkonflik di jalur vlan-filter: fallback gemport
    # tidak boleh memasangkannya ke VLAN 15 diam-diam.
    assert _host_vlan_map(text) == {}


def test_snapshot_wan_vlan_unreadable_menahan_pengosongan():
    from app.drivers.zte_c320 import _wan_vlan_unreadable_positions

    cfg = (
        "pon-onu-mng gpon-onu_1/6/1:41\n"
        "  flow 1 pri 0 vlan 15 token-ekstra\n"
        "  gemport 1 flow 1\n"
        "!\n"
        "pon-onu-mng gpon-onu_1/6/1:42\n"
        "  flow 1 pri 0 vlan 15\n"
        "  gemport 1 flow 1\n")
    assert _wan_vlan_unreadable_positions(cfg) == {(6, 1, 41)}


# --- D212-2: suffix walk optik rusak teratribusi -------------------


def _optical_driver():
    from app.drivers.zte_c320 import ZteC320Driver

    return ZteC320Driver(
        host="192.0.2.212", cli_username="x", cli_password="y",
        cli_protocol="ssh", cli_port=22, snmp_community="z",
        snmp_port=161)


@pytest.mark.asyncio
async def test_walk_optik_rx_onu_rusak_teratribusi_tanpa_sentinel(monkeypatch):
    from app.drivers.zte_c320 import (
        OID_OLT_RX_POWER,
        OID_ONU_RX_POWER,
        OID_ONU_SERIAL,
        encode_pon_ifindex,
    )

    driver = _optical_driver()
    ifx = 285279745  # PON 6/1 skema optik 1082.500
    pon_ifx = encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{pon_ifx}.41", "ZTEGC0000041"),
                    (f"{OID_ONU_SERIAL}.{pon_ifx}.42", "ZTEGC0000042")]
        if base_oid == OID_OLT_RX_POWER:
            return [(f"{OID_OLT_RX_POWER}.{ifx}.41", -23768),
                    (f"{OID_OLT_RX_POWER}.{ifx}.42", -25000)]
        assert base_oid == OID_ONU_RX_POWER
        return [
            # Suffix empat komponen: posisi 41 dilaporkan
            # device, bentuk barisnya rusak.
            (f"{OID_ONU_RX_POWER}.{ifx}.41.1.9", 5470),
            (f"{OID_ONU_RX_POWER}.{ifx}.42.1", 5600),
        ]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_optical(None, None)
    by_pos = {(s.slot, s.port, s.onu_id): s for s in samples}
    # Posisi 41 tidak diketahui siklus ini: tanpa sampel
    # sentinel (rx=None) yang mengosongkan Rx tersimpan.
    assert (6, 1, 41) not in by_pos
    assert by_pos[(6, 1, 42)].rx_power_dbm is not None


@pytest.mark.asyncio
async def test_walk_optik_rx_olt_rusak_teratribusi_mengeluarkan_posisi(monkeypatch):
    from app.drivers.zte_c320 import (
        OID_OLT_RX_POWER,
        OID_ONU_RX_POWER,
        OID_ONU_SERIAL,
        encode_pon_ifindex,
    )

    driver = _optical_driver()
    ifx = 285279745  # PON 6/1 skema optik 1082.500
    pon_ifx = encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{pon_ifx}.41", "ZTEGC0000041")]
        if base_oid == OID_OLT_RX_POWER:
            # Suffix tiga komponen untuk posisi 41.
            return [(f"{OID_OLT_RX_POWER}.{ifx}.41.7", -23768)]
        assert base_oid == OID_ONU_RX_POWER
        return [(f"{OID_ONU_RX_POWER}.{ifx}.41.1", 5470)]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_optical(None, None)
    # Rx ONU sah tetapi Rx OLT posisi itu tidak terbaca:
    # sampel ber-olt_rx=None akan mengosongkan Rx OLT
    # tersimpan; posisi dikeluarkan siklus ini.
    assert samples == []


@pytest.mark.asyncio
async def test_walk_optik_sampah_tak_teratribusi_tetap_dilewati(monkeypatch):
    from app.drivers.zte_c320 import (
        OID_OLT_RX_POWER,
        OID_ONU_RX_POWER,
        OID_ONU_SERIAL,
        encode_pon_ifindex,
    )

    driver = _optical_driver()
    ifx = 285279745  # PON 6/1 skema optik 1082.500
    pon_ifx = encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{pon_ifx}.41", "ZTEGC0000041")]
        if base_oid == OID_OLT_RX_POWER:
            return [(f"{OID_OLT_RX_POWER}.{ifx}.41", -23768)]
        assert base_oid == OID_ONU_RX_POWER
        return [
            (f"{OID_ONU_RX_POWER}.bukan-angka.41.1.9", 5470),
            (f"{OID_ONU_RX_POWER}.{ifx}.41.1", 5470),
        ]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_optical(None, None)
    assert [(s.slot, s.port, s.onu_id) for s in samples] == [(6, 1, 41)]


# --- D212-3: paginasi faults tanpa kemajuan ------------------------


@pytest.mark.asyncio
async def test_paginasi_faults_skip_diabaikan_gagal_transien(monkeypatch):
    import asyncio

    from app.services import genieacs_service
    from app.services.genieacs_service import AcsError, GenieAcsClient

    monkeypatch.setattr(genieacs_service, "FAULTS_PAGE_SIZE", 3)
    genieacs_service._faults_cache.clear()
    client = GenieAcsClient("http://127.0.0.1:7559")
    page = [{"_id": f"f{i}", "device": "d1", "code": "9007"}
            for i in range(3)]

    async def fake_request(method, path, body=None, timeout=10.0):
        # Yield supaya wait_for bisa membatalkan loop kode lama;
        # tanpa yield loop tak berujungnya tidak pernah memberi
        # kesempatan timeout berjalan.
        await asyncio.sleep(0)
        return page

    monkeypatch.setattr(client, "_request", fake_request)
    with pytest.raises(AcsError) as exc_info:
        await asyncio.wait_for(client.faults(None), timeout=5)
    assert exc_info.value.transient is True


@pytest.mark.asyncio
async def test_paginasi_faults_maju_selesai_normal(monkeypatch):
    from app.services import genieacs_service
    from app.services.genieacs_service import GenieAcsClient

    monkeypatch.setattr(genieacs_service, "FAULTS_PAGE_SIZE", 3)
    genieacs_service._faults_cache.clear()
    client = GenieAcsClient("http://127.0.0.1:7559")
    pages = {
        0: [{"_id": f"f{i}", "device": "d1"} for i in range(3)],
        3: [{"_id": "f3", "device": "d1"}],
    }

    async def fake_request(method, path, body=None, timeout=10.0):
        skip = int(path.rsplit("skip=", 1)[1])
        return pages.get(skip, [])

    monkeypatch.setattr(client, "_request", fake_request)
    faults = await client.faults(None)
    assert [f["_id"] for f in faults] == ["f0", "f1", "f2", "f3"]


# --- D212-4: redaksi daftar fault ----------------------------------


@pytest.mark.asyncio
async def test_daftar_fault_meredaksi_pesan_dan_detail(monkeypatch):
    from app.services import tr069_service

    secret = "s3cret-wifi-212"
    fault = {
        "_id": "f1", "device": "dev-1", "code": "9007",
        "message": f"KeyPassphrase '{secret}' tidak sah",
        "detail": {"faultString": f"password: {secret}",
                   "parameter": "WLANConfiguration.1.KeyPassphrase"},
        "timestamp": "2026-12-09T00:00:00Z", "retries": 1,
    }

    class _Client:
        async def faults(self, limit, device_ids=None):
            return [fault]

    async def fake_client(_db):
        return _Client()

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    user = SimpleNamespace(role="superadmin")

    class _Db:
        async def commit(self):
            return None

    rows = (await tr069_service.list_faults_page(_Db(), user, limit=10))[0]
    assert len(rows) == 1
    assert secret not in str(rows[0]["message"])
    assert secret not in str(rows[0]["detail"])
    # Bentuk respons tidak berubah: detail tetap objek.
    assert rows[0]["detail"]["parameter"].endswith("KeyPassphrase")
