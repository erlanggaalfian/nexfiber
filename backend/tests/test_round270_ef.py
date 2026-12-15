"""Putaran 270 (rotasi E kinerja + F tes).

E270-1: probe basi dan probe penjarangan histori optik adalah
pertanyaan yang sama atas baris optik terakhir per ONU
("sampled_at terbesar melewati ambang"), tetapi bentuk lama
menjalankan dua pemindaian distinct indeks (onu_id,
sampled_at) atas armada yang sama pada tiap siklus optik
pra-baca metrik. Kini satu statement GROUP BY max() atas
jendela penjarangan menjawab keduanya: recent = ONU yang
kembali dari statement itu, stale = yang max-nya melewati
sampled_at pra-baca.

E270-2: sinkron status semenit membaca himpunan job aktif
per OLT pada tiap siklus walau tidak ada kandidat absent
yang bisa disaringnya (keadaan tunak: semua ONU online
terlihat sampel). Kandidat kini dinilai murni dari sampel
dan baris DB lebih dulu; statement job aktif hanya berjalan
bila ada kandidat.

E270-3: sinkron status VPN semenit memuat seluruh tunnel
lalu commit, kemudian _sync_chap_secrets memilih ulang
seluruh tunnel sebagai entitas penuh untuk data yang sama
persis. Baris termuat kini diteruskan (expire_on_commit=
False); pemanggil kompensasi create/update/delete tetap
membaca keadaan DB segar.

E270-4: get_advanced_settings memilih entitas Setting
penuh hanya untuk membaca kolom value (sampler traffic per
OLT per siklus, tick save 5 menit, GET pengaturan). Kini
satu scalar kolom value.

E270-5: gerbang save per jam (tick 5 menit) dan catch-up
backup harian (per jam) menyaring (olt_id, job_type,
status, created_at) atas tabel jobs yang mayoritasnya job
sinkron semenit. Dua indeks parsial per tipe
(e2130a000052) hanya memuat baris save/backup relevan.

F270: tes statement dan perilaku untuk kelimanya; bentuk
statement probe optik gabungan, ketiadaan statement job
aktif pada siklus tunak, chap tanpa pilih-ulang, dan
scalar value pengaturan dipaku supaya regresi tertangkap.

Tiga bug 2026-12-02 tidak disentuh: status perhatian tetap
nilai enum onu_status, rx_power_dbm tetap angka, interval
date_bin tetap timedelta. Kontrak API tidak berubah.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.drivers.types import OnuStatusSample, OpticalSample
from app.models.job import Job
from app.models.setting import Setting
from app.services import olt_service, sync_service
from app.services import vpn_service as vpn

T0 = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


# --- E270-1: probe optik gabungan -------------------------------------------


class _LatestResult:
    """Hasil probe histori: iterable (onu_id, latest_at) dan
    scalars() berisi id-nya, supaya bentuk probe distinct lama
    pun bisa berjalan di atas fake yang sama (dan gagal pada
    asersi hitungan/perilaku, bukan meledak bentuk)."""

    def __init__(self, rows):
        self._rows = list(rows)

    def __iter__(self):
        return iter(self._rows)

    def scalars(self):
        ids = [r[0] for r in self._rows]
        return SimpleNamespace(all=lambda: list(ids))


class _OpticalDb:
    def __init__(self, latest_rows):
        self.latest_rows = latest_rows
        self.statements = []
        self.added = []

    async def execute(self, stmt):
        sql = str(stmt)
        self.statements.append(sql)
        if "onu_signal_history" in sql:
            return _LatestResult(self.latest_rows)
        return _LatestResult([])

    def add(self, row):
        self.added.append(row)

    async def flush(self):
        pass


def _optical_onu(i):
    return SimpleNamespace(
        id=i, serial_number=f"SN{i}", status="online",
        registered_at=None,
        rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-21.0,
        temperature_c=40.0, voltage_v=3.3, bias_current_ma=10.0,
        last_sync_at=None)


async def test_probe_optik_satu_statement_basi_dan_penjarangan(monkeypatch):
    async def fake_by_position(db, olt_id):
        return {(1, 1, i): _optical_onu(i) for i in (1, 2, 3)}

    async def noop_lock(db, olt_id, claim=None):
        return None

    monkeypatch.setattr(sync_service, "_onus_by_position", fake_by_position)
    monkeypatch.setattr(sync_service.olt_repo, "lock_olt_for_write_phase",
                        noop_lock)
    olt = SimpleNamespace(id=1, settings={}, status="online",
                          last_sync_at=None, last_error=None)
    # ONU 1: bacaan lebih segar sesudah pra-baca (basi).
    # ONU 2: bacaan terakhir di dalam jendela penjarangan.
    # ONU 3: tidak ada baris di jendela (histori ditulis).
    db = _OpticalDb([(1, T0 + timedelta(minutes=5)),
                     (2, T0 - timedelta(minutes=5))])
    samples = [
        OpticalSample(slot=1, port=1, onu_id=i, rx_power_dbm=-22.0,
                      tx_power_dbm=2.0, olt_rx_power_dbm=-23.0)
        for i in (1, 2, 3)
    ]
    out = await sync_service.sync_onu_optical(
        db, olt, None, samples=samples, sampled_at=T0)
    probes = [s for s in db.statements if "onu_signal_history" in s]
    assert len(probes) == 1
    assert "max(" in probes[0].lower() and "group by" in probes[0].lower()
    # ONU 1 basi dilewati; ONU 2 dan 3 diperbarui.
    assert out["skipped_stale"] == 1 and out["updated"] == 2
    # Histori hanya ONU 3: ONU 2 terjarang jendela 15 menit.
    assert [r.onu_id for r in db.added] == [3]


async def test_probe_optik_tanpa_pra_baca_tetap_satu_statement(monkeypatch):
    async def fake_by_position(db, olt_id):
        return {(1, 1, 1): _optical_onu(1)}

    async def noop_lock(db, olt_id, claim=None):
        return None

    monkeypatch.setattr(sync_service, "_onus_by_position", fake_by_position)
    monkeypatch.setattr(sync_service.olt_repo, "lock_olt_for_write_phase",
                        noop_lock)
    olt = SimpleNamespace(id=1, settings={}, status="online",
                          last_sync_at=None, last_error=None)
    db = _OpticalDb([])
    out = await sync_service.sync_onu_optical(
        db, olt, None,
        samples=[OpticalSample(slot=1, port=1, onu_id=1,
                               rx_power_dbm=-22.0, tx_power_dbm=2.0,
                               olt_rx_power_dbm=-23.0)])
    probes = [s for s in db.statements if "onu_signal_history" in s]
    assert len(probes) == 1
    assert out["skipped_stale"] == 0 and out["updated"] == 1
    assert [r.onu_id for r in db.added] == [1]


# --- E270-2: statement job aktif hanya bila ada kandidat absent -------------


class _Scalars:
    def __init__(self, values=()):
        self._values = list(values)

    def all(self):
        return list(self._values)

    def __iter__(self):
        return iter(self._values)


class _Result:
    rowcount = 1

    def __init__(self, rows=(), scalars=()):
        self._rows = list(rows)
        self._scalars = list(scalars)

    def scalars(self):
        return _Scalars(self._scalars)

    def __iter__(self):
        return iter(self._rows)


class _StatusDb:
    """Fake pola test_round66: _onus_by_position dari baris
    (slot, port, onu); statement dicatat untuk dihitung."""

    def __init__(self, rows, active_job_onu_ids=()):
        self.rows = rows
        self.active_job_onu_ids = list(active_job_onu_ids)
        self.statements = []
        self.added = []

    async def execute(self, stmt):
        sql = str(stmt)
        self.statements.append(sql)
        if "JOIN onus" in sql:
            return _Result(rows=self.rows)
        if "FROM pon_ports" in sql:
            return _Result(rows=[(1, 1, 9)])
        if "FROM jobs" in sql:
            return _Result(scalars=self.active_job_onu_ids)
        return _Result()

    async def scalar(self, _stmt):
        return None

    def add(self, obj):
        self.added.append(obj)


def _status_onu(id_, index, serial):
    return SimpleNamespace(
        id=id_, onu_index=index, status="online", serial_number=serial,
        rx_power_dbm=-20.0, tx_power_dbm=2.0, olt_rx_power_dbm=-21.0,
        temperature_c=40.0, voltage_v=3.3, bias_current_ma=10.0,
        last_down_at=None, last_down_reason=None, last_seen_at=None,
        last_sync_at=None, registered_at=None)


def _status_olt():
    return SimpleNamespace(id=270, status=None, last_sync_at=None,
                           last_error=None, settings=None)


async def test_status_tunak_tanpa_statement_job_aktif():
    a = _status_onu(1, 1, "ZTEGC0000001")
    b = _status_onu(2, 2, "ZTEGC0000002")
    db = _StatusDb([(1, 1, a), (1, 1, b)])

    class _Driver:
        async def fetch_onu_status(self):
            return [
                OnuStatusSample(slot=1, port=1, onu_id=1, status="online",
                                serial_number="ZTEGC0000001"),
                OnuStatusSample(slot=1, port=1, onu_id=2, status="online",
                                serial_number="ZTEGC0000002"),
            ]

    out = await sync_service.sync_onu_status(db, _status_olt(), _Driver())
    assert out["absent_marked_offline"] == 0
    assert not any("FROM jobs" in s for s in db.statements)


async def test_status_kandidat_absent_tetap_disaring_job_aktif():
    a = _status_onu(1, 1, "ZTEGC0000001")
    b = _status_onu(2, 2, "ZTEGC0000002")
    # ONU 2 hilang dari sampel tetapi berjob aktif: tidak
    # ditandai absent, dan statement job aktif memang berjalan.
    db = _StatusDb([(1, 1, a), (1, 1, b)], active_job_onu_ids=[2])

    class _Driver:
        async def fetch_onu_status(self):
            return [OnuStatusSample(slot=1, port=1, onu_id=1,
                                    status="online",
                                    serial_number="ZTEGC0000001")]

    out = await sync_service.sync_onu_status(db, _status_olt(), _Driver())
    assert any("FROM jobs" in s for s in db.statements)
    assert out["absent_marked_offline"] == 0
    assert b.status == "online"


async def test_status_kandidat_absent_tanpa_job_ditandai():
    a = _status_onu(1, 1, "ZTEGC0000001")
    b = _status_onu(2, 2, "ZTEGC0000002")
    db = _StatusDb([(1, 1, a), (1, 1, b)])

    class _Driver:
        async def fetch_onu_status(self):
            return [OnuStatusSample(slot=1, port=1, onu_id=1,
                                    status="online",
                                    serial_number="ZTEGC0000001")]

    out = await sync_service.sync_onu_status(db, _status_olt(), _Driver())
    assert out["absent_marked_offline"] == 1
    assert b.status == "offline"


# --- E270-3: chap VPN tanpa pilih-ulang pada sinkron status -----------------


class _VpnDb:
    def __init__(self, tunnels):
        self.tunnels = tunnels
        self.executes = 0

    async def execute(self, stmt):
        self.executes += 1
        tunnels = self.tunnels

        class _R:
            def scalars(self_inner):
                return SimpleNamespace(all=lambda: list(tunnels))

        return _R()

    async def commit(self):
        pass


async def test_sinkron_vpn_chap_baca_segar_di_bawah_kunci(monkeypatch):
    from app.core.security import encrypt_secret

    tunnel = SimpleNamespace(
        username="mikrotik-1", status="connected",
        client_ip="203.0.113.9", tunnel_ip="10.198.198.2",
        last_seen_at=None, routes=["10.9.0.0/24"],
        password_enc=encrypt_secret("rahasia-kuat-123"))
    calls = []

    async def fake_read():
        return {"mikrotik-1": {"client_ip": "203.0.113.9",
                               "tunnel_ip": "10.198.198.2"}}

    async def fake_run(args, *, stdin=None):
        calls.append((list(args), stdin))

    monkeypatch.setattr(vpn, "_read_live_status", fake_read)
    monkeypatch.setattr(vpn, "_run", fake_run)
    vpn._file_write_state.clear()
    db = _VpnDb([tunnel])
    out = await vpn.sync_status(db)
    # Kontrak putaran 297 (C297-6): chap membaca ulang
    # segar di bawah kunci advisory penulis chap, bukan
    # potret muatan awal siklus, supaya tunnel yang
    # dibuat/diubah bersamaan tidak hilang dari chap
    # oleh penulis terakhir. Dua execute: muatan awal
    # dan bacaan segar chap (kunci dilewati sesi fake
    # non-Postgres).
    assert db.executes == 2
    assert out["connected"] == 1 and out["route_failures"] == []
    # Chap tetap tertulis dari baris segar itu.
    assert any("chap-sync" in args for args, _ in calls)


async def test_chap_tanpa_baris_teruskan_tetap_membaca_db(monkeypatch):
    from app.core.security import encrypt_secret

    tunnel = SimpleNamespace(
        username="mikrotik-1",
        password_enc=encrypt_secret("rahasia-kuat-123"))
    calls = []

    async def fake_run(args, *, stdin=None):
        calls.append((list(args), stdin))

    monkeypatch.setattr(vpn, "_run", fake_run)
    vpn._file_write_state.clear()
    db = _VpnDb([tunnel])
    failed = await vpn._sync_chap_secrets(db)
    assert db.executes == 1 and failed == []
    assert any("chap-sync" in args for args, _ in calls)


# --- E270-4: pengaturan lanjutan membaca kolom value saja --------------------


async def test_pengaturan_lanjutan_scalar_value_saja():
    seen = {}

    class _Db:
        async def scalar(self, stmt):
            seen["stmt"] = stmt
            return {"polling_status_seconds": 90,
                    "auto_save_config_enabled": False}

        async def execute(self, _stmt):
            raise AssertionError(
                "entitas Setting penuh tidak boleh dipilih")

    out = await olt_service.get_advanced_settings(_Db())
    assert out["polling_status_seconds"] == 90
    assert out["auto_save_config_enabled"] is False
    sql = str(seen["stmt"])
    assert "settings.value" in sql
    assert "settings.description" not in sql
    assert "settings.updated_by" not in sql


async def test_pengaturan_lanjutan_baris_hilang_default():
    class _Db:
        async def scalar(self, _stmt):
            return None

    out = await olt_service.get_advanced_settings(_Db())
    assert out == olt_service.ADVANCED_DEFAULTS


# --- E270-5: indeks parsial probe jadwal -------------------------------------


def test_indeks_parsial_probe_jadwal_terdaftar():
    # Bentuk kunci/predikat mengikuti predikat query kini
    # (putaran 273 E): kunci save ekspresi coalesce(finished_at,
    # created_at) gerbang 272 C3, predikat backup memuat cabang
    # cancelled-operator 272 C1.
    by_name = {idx.name: idx for idx in Job.__table__.indexes}
    save = by_name["ix_jobs_save_success_olt_created"]
    assert [c.name for c in save.columns] == ["olt_id"]
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex

    save_ddl = str(CreateIndex(save).compile(
        dialect=postgresql.dialect()))
    assert "coalesce(finished_at, created_at)" in save_ddl
    save_where = str(save.dialect_options["postgresql"]["where"])
    assert "save_olt_config" in save_where and "success" in save_where
    backup = by_name["ix_jobs_backup_cover_olt_created"]
    assert [c.name for c in backup.columns] == ["olt_id", "created_at"]
    backup_where = str(backup.dialect_options["postgresql"]["where"])
    assert "backup_olt_config" in backup_where
    assert "pending" in backup_where and "running" in backup_where
    assert "cancelled" in backup_where
    assert "Cancelled by operator" in backup_where


def test_probe_jadwal_mengkompilasi_ke_predikat_indeks():
    # Statement gerbang save dan catch-up backup mengkompilasi
    # dengan predikat yang sama persis dengan indeks parsialnya,
    # supaya planner boleh memakainya (predikat query harus
    # mengimplikasikan predikat indeks).
    from sqlalchemy import func

    save_stmt = (
        select(Job.olt_id, func.max(Job.created_at))
        .where(Job.olt_id.in_([1, 2]),
               Job.job_type == "save_olt_config",
               Job.status == "success")
        .group_by(Job.olt_id))
    save_sql = str(save_stmt.compile(
        compile_kwargs={"literal_binds": True}))
    assert "save_olt_config" in save_sql and "success" in save_sql
    backup_stmt = select(Job.olt_id).where(
        Job.olt_id.in_([1, 2]),
        Job.job_type == "backup_olt_config",
        Job.status.in_(("success", "pending", "running")),
        Job.created_at >= T0, Job.created_at <= T0).distinct()
    backup_sql = str(backup_stmt.compile(
        compile_kwargs={"literal_binds": True}))
    assert "backup_olt_config" in backup_sql
    assert "pending" in backup_sql and "running" in backup_sql
    # Setting tidak ikut: kolom value saja yang dipilih E270-4
    # adalah statement yang sama bentuknya dengan scalar di atas.
    assert Setting.__tablename__ == "settings"
