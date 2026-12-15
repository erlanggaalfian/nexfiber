"""Putaran 267 (rotasi E kinerja + F tes).

E267-1: turunan deskripsi sinkron metadata (_metadata_from_description,
berjalan tiap menit per OLT) membayar get_or_create_zone per nama zone
berbeda, get_or_create_splitter (kunci advisory + query _find) per token
ODP berbeda, scalar pemilik zone per zone kandidat berbeda, dan scalar
zone splitter per splitter terpasang berbeda. Master yang sudah ada kini
diresolusi dalam tiga statement massal (find_zones_bulk,
find_splitters_bulk, zone_owners_bulk); token yang master-nya belum ada
atau butuh sentuhan tulis jalur lama (ganti nama label terpanjang, isi
kolom code) jatuh ke get_or_create_* per token berbeda seperti
sebelumnya. Semantik pencocokan satu definisi bersama jalur lama
(zone_display_and_key, splitter_name_parts, _coded_splitter_matches,
_pick_coded_splitter).

E267-2: peringatan Rx pertama di bawah ambang tolak pada loop optik
memanggil log_activity dengan flush bawaan, memaksa INSERT + flush
seluruh perubahan tertunda loop per ONU peringatan. Kini flush=False
(pola sapuan putaran 121/154); pemanggil commit di akhir siklus.

Tiga bug 2026-12-02 tidak disentuh: status perhatian tetap nilai enum
onu_status, rx_power_dbm tetap angka, interval date_bin tetap timedelta.
Kontrak API tidak berubah; tidak ada migrasi.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

from app.drivers.types import OpticalSample
from app.services import master_data_service, onboarding_sync, sync_service

OLT = SimpleNamespace(id=1, owner_id=9)


def _onu(onu_id, description, **kw):
    base = dict(
        id=onu_id, pon_port_id=2, description=description,
        zone_id=None, splitter_id=None, splitter_port=None,
        address=None, contact=None, external_id=None,
        registered_at=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _desc(zone, odp, n=1):
    return f"zone_{zone}_descr_Alamat {n}_odb_{odp}_authd_20260101"


class _BulkDb:
    """db.execute menjawab baris preset per tabel pada statement;
    db.scalar meledak — jalur massal tidak boleh membayar scalar."""

    def __init__(self, *, zones=(), splitters=(), owners=()):
        self._rows = {"zones": list(zones), "splitters": list(splitters),
                      "owners": list(owners)}
        self.statements = []

    async def execute(self, stmt):
        sql = str(stmt)
        self.statements.append(sql)
        if "FROM splitters" in sql:
            return list(self._rows["splitters"])
        if "SELECT zones.id, zones.owner_id" in sql:
            return list(self._rows["owners"])
        if "FROM zones" in sql:
            return list(self._rows["zones"])
        raise AssertionError(f"statement tak dikenal: {sql[:200]}")

    async def scalar(self, _stmt):
        raise AssertionError("scalar per item tidak boleh terpanggil")


def _explode_get_or_create(monkeypatch):
    async def boom_zone(*a, **kw):
        raise AssertionError("get_or_create_zone tidak boleh terpanggil")

    async def boom_splitter(*a, **kw):
        raise AssertionError("get_or_create_splitter tidak boleh terpanggil")

    monkeypatch.setattr(master_data_service, "get_or_create_zone", boom_zone)
    monkeypatch.setattr(master_data_service, "get_or_create_splitter",
                        boom_splitter)


# --- E267-1: keadaan tunak tiga statement -----------------------------------


async def test_metadata_tunak_tiga_statement_tanpa_get_or_create(monkeypatch):
    _explode_get_or_create(monkeypatch)
    zones = [(11, "Wonogiri"), (12, "Selogiri")]
    # 8 ODP berbeda; nama master sama panjang dengan token (tanpa
    # ganti nama) dan kolom code terisi.
    splitters = [
        (100 + i, f"WNG-01B07{i:02d}", f"WNG-01B07{i:02d}", 11, 2, 1)
        for i in range(8)
    ]
    db = _BulkDb(zones=zones, splitters=splitters, owners=[(11, 9)])
    onus = [
        _onu(i + 1, _desc("Wonogiri" if i % 2 == 0 else "Selogiri",
                          f"WNG-01B07{i % 8:02d}", i))
        for i in range(24)
    ]
    stats = await onboarding_sync._metadata_from_description(
        db, OLT, onus, create_master=True)
    # zones + splitters + owners: tepat tiga statement untuk 24 ONU.
    assert len(db.statements) == 3
    assert all(o.splitter_id == 100 + (o.id - 1) % 8 for o in onus)
    # Zone mengikuti splitter (zone 11) walau token zone Selogiri.
    assert all(o.zone_id == 11 for o in onus)
    assert stats["filled_splitter"] == 24
    assert stats["splitter_owner_skipped"] == 0


async def test_pemilik_asing_lewat_bulk_tanpa_scalar(monkeypatch):
    _explode_get_or_create(monkeypatch)
    db = _BulkDb(
        zones=[(11, "Wonogiri")],
        splitters=[(22, "WNG-01B0708", "WNG-01B0708", 12, 2, None)],
        owners=[(12, 99)])  # zone kandidat milik pemilik lain
    onu = _onu(7, _desc("Wonogiri", "WNG-01B0708"))
    stats = await onboarding_sync._metadata_from_description(
        db, OLT, [onu], create_master=True)
    assert onu.splitter_id is None
    assert onu.zone_id == 11
    assert stats["splitter_owner_skipped"] == 1


async def test_zone_splitter_terpasang_sembuh_satu_statement(monkeypatch):
    _explode_get_or_create(monkeypatch)
    # Deskripsi tanpa token zone; splitter sudah terpasang, zone
    # ONU menyimpang dari zone splitter (kasus 9 baris live WNG).
    db = _BulkDb(splitters=[(22, "WNG-01B0708", "WNG-01B0708", 12, 2, 1)])
    onu = _onu(7, "descr_Alamat_odb_WNG-01B0708_authd_20260101",
               zone_id=11, splitter_id=22, splitter_port=3)
    stats = await onboarding_sync._metadata_from_description(
        db, OLT, [onu], create_master=True)
    assert onu.zone_id == 12
    assert onu.splitter_port == 3
    assert stats["filled_zone"] == 1
    # Hanya statement splitter massal (zone splitter terpasang
    # ikut terbaca di sana); tanpa token zone tidak ada statement
    # zone, tanpa kandidat baru tidak ada statement pemilik.
    assert len(db.statements) == 1


async def test_token_baru_jatuh_ke_get_or_create_sekali_per_token(monkeypatch):
    calls = {"zone": 0, "splitter": 0}

    async def fake_zone(db, owner_id, name, *, create=True):
        calls["zone"] += 1
        return SimpleNamespace(id=31)

    async def fake_splitter(db, name, *, zone_id, olt_id, create=True):
        calls["splitter"] += 1
        return SimpleNamespace(id=41, pon_port_id=2, zone_id=zone_id)

    monkeypatch.setattr(master_data_service, "get_or_create_zone", fake_zone)
    monkeypatch.setattr(master_data_service, "get_or_create_splitter",
                        fake_splitter)
    db = _BulkDb()  # belum ada master sama sekali
    onus = [_onu(i + 1, _desc("Baru", "WNG-01B0999", i)) for i in range(5)]
    stats = await onboarding_sync._metadata_from_description(
        db, OLT, onus, create_master=True)
    assert calls == {"zone": 1, "splitter": 1}
    assert all(o.zone_id == 31 and o.splitter_id == 41 for o in onus)
    assert stats["filled_splitter"] == 5


async def test_label_lebih_panjang_jatuh_ke_jalur_lama(monkeypatch):
    calls = []

    async def fake_splitter(db, name, *, zone_id, olt_id, create=True):
        calls.append(name)
        return SimpleNamespace(id=22, pon_port_id=2, zone_id=11)

    monkeypatch.setattr(master_data_service, "get_or_create_splitter",
                        fake_splitter)
    # Master berlabel pendek; token membawa label lebih panjang:
    # ganti nama ke label terpanjang adalah sentuhan tulis jalur
    # lama, jadi resolusi massal tidak boleh menautkan diam-diam.
    db = _BulkDb(
        zones=[(11, "Wonogiri")],
        splitters=[(22, "WNG-01B0708", "WNG-01B0708", 11, 2, 1)],
        owners=[(11, 9)])
    onu = _onu(7, _desc("Wonogiri", "WNG-01B0708-Barat PDAM"))
    await onboarding_sync._metadata_from_description(
        db, OLT, [onu], create_master=True)
    assert calls == ["WNG-01B0708-Barat PDAM"]
    assert onu.splitter_id == 22


# --- F267-1: semantik pencocokan massal = jalur lama -------------------------


async def test_find_zones_bulk_semantik_dan_kolom_ramping():
    long_name = "Kecamatan " + "X" * 120
    db = _BulkDb(zones=[
        (5, "Kecamatan Selogiri"),
        (3, "Kecamatan_Selogiri"),  # id lebih kecil menang
        (8, long_name[:100].strip()),
    ])
    found = await master_data_service.find_zones_bulk(
        db, 9, ["Kecamatan_Selogiri", long_name, "Tidak Ada", "___"])
    assert found == {
        master_data_service.normalize_master_name("Kecamatan_Selogiri"): 3,
        master_data_service.normalize_master_name(long_name): 8,
    }
    sql = db.statements[0]
    assert "zones.id" in sql and "zones.name" in sql
    assert "latitude" not in sql and "longitude" not in sql


async def test_find_splitters_bulk_semantik_dan_kolom_ramping():
    rows = [
        # Global vs khusus OLT berkode+label sama: khusus OLT menang.
        (50, "WNG-01B0708", "WNG-01B0708", None, 2, None),
        (51, "WNG-01B0708", "WNG-01B0708", 11, 2, 1),
        # Pasangan label awalan vs eksak pada OLT yang sama.
        (60, "WNG-01B0709-Barat", "WNG-01B0709", 11, 2, 1),
        (61, "WNG-01B0709-Barat PDAM", "WNG-01B0709", 11, 2, 1),
        # Nama tanpa awalan kode: identitas di kolom code. Nama
        # manualnya lebih panjang dari bentuk full token, jadi
        # tidak ada ganti nama jalur lama yang terpicu.
        (70, "Barat PDAM Timur Raya", "WNG-01B0710", 11, 2, 1),
        # Tanpa kode: (zone, nama ternormalisasi), OLT ini dulu.
        (80, "ODC Utara", None, 11, 2, None),
        (81, "ODC-Utara", None, 11, 2, 1),
        # Butuh jalur lama: nama lebih pendek dari token / code kosong.
        (90, "WNG-01B0711", "WNG-01B0711", 11, 2, 1),
        (91, "WNG-01B0712", None, 11, 2, 1),
    ]
    db = _BulkDb(splitters=rows)
    reqs = []
    for name, zid in [
            ("WNG-01B0708", 11), ("WNG-01B0709-Barat PDAM", 11),
            ("WNG-01B0710-Barat", 11), ("ODC Utara", 11),
            ("WNG-01B0711-Timur", 11), ("WNG-01B0712", 11),
            ("WNG-01B0799", 11)]:
        reqs.append((master_data_service.splitter_key(name, zid), name, zid))
    found, legacy, splitter_zones, cand_zones = \
        await master_data_service.find_splitters_bulk(
            db, olt_id=1, requests=reqs, existing_ids={80})
    by_name = {name: found.get(key) for key, name, _z in reqs}
    assert by_name["WNG-01B0708"][0] == 51
    assert by_name["WNG-01B0709-Barat PDAM"][0] == 61
    assert by_name["WNG-01B0710-Barat"][0] == 70
    assert by_name["ODC Utara"][0] == 81
    assert by_name["WNG-01B0799"] is None
    legacy_names = {name for key, name, _z in reqs if key in legacy}
    assert legacy_names == {"WNG-01B0711-Timur", "WNG-01B0712"}
    assert splitter_zones[80] == 11
    assert cand_zones == {11}
    assert len(db.statements) == 1
    sql = db.statements[0]
    assert "splitters.pon_port_id" in sql
    assert "capacity" not in sql and "parent_id" not in sql


async def test_zone_owners_bulk_baris_hilang_none_eksplisit():
    db = _BulkDb(owners=[(11, 9)])
    owners = await master_data_service.zone_owners_bulk(db, {11, 12})
    assert owners == {11: 9, 12: None}
    assert len(db.statements) == 1


# --- E267-2: log peringatan optik tanpa flush per baris ----------------------


class _OpticalDb:
    def __init__(self):
        self.added = []
        self.flushes = 0

    async def execute(self, _stmt):
        # Probe histori optik gabungan (putaran 270 E) mengiterasi
        # baris (onu_id, latest_at); fake kosong menjawab iterable
        # kosong sekaligus scalars kosong untuk probe lain.
        class _Empty:
            def scalars(self_inner):
                return SimpleNamespace(all=lambda: [])

            def __iter__(self_inner):
                return iter(())

        return _Empty()

    def add(self, row):
        self.added.append(row)

    async def flush(self):
        self.flushes += 1


async def test_peringatan_optik_tanpa_flush_per_baris(monkeypatch):
    log_calls = []

    async def spy_log(db, **kw):
        log_calls.append(kw)

    async def fake_by_position(db, olt_id):
        return {(1, 1, i): _optical_onu(i) for i in (1, 2)}

    async def noop_lock(db, olt_id, claim=None):
        return None

    monkeypatch.setattr(sync_service, "log_activity", spy_log)
    monkeypatch.setattr(sync_service, "_onus_by_position", fake_by_position)
    monkeypatch.setattr(sync_service.olt_repo, "lock_olt_for_write_phase",
                        noop_lock)
    olt = SimpleNamespace(
        id=1, settings={"reject_below_dbm": -28.0},
        status="online", last_sync_at=None)
    samples = [
        OpticalSample(slot=1, port=1, onu_id=i, rx_power_dbm=-30.0,
                      tx_power_dbm=2.0, olt_rx_power_dbm=-25.0)
        for i in (1, 2)
    ]
    db = _OpticalDb()
    out = await sync_service.sync_onu_optical(db, olt, None, samples=samples)
    assert out["reject_below_warnings"] == ["SN1", "SN2"]
    assert len(log_calls) == 2
    assert all(kw.get("flush") is False for kw in log_calls)
    assert all(kw["action"] == "onu.signal_below_reject_threshold"
               for kw in log_calls)
    # Baris histori tetap ditambahkan untuk di-flush pemanggil.
    assert len(db.added) == 2


def _optical_onu(i):
    return SimpleNamespace(
        id=i, serial_number=f"SN{i}", status="online",
        registered_at=datetime(2026, 1, 1, tzinfo=UTC),
        rx_power_dbm=None, tx_power_dbm=None, olt_rx_power_dbm=None,
        temperature_c=None, voltage_v=None, bias_current_ma=None,
        last_sync_at=None)
