"""Putaran 262 rotasi A (API) + B (lapisan data).

B262-1: koersi ambang Rx Python vs SQL. _coerce_dbm memakai
float() yang menerima teks non-kanonis (" -25 ", "-2.5e1",
"-25.", "-.5", "-2_5", digit Unicode), sedangkan _olt_warn_expr
SQL hanya menerima regex ^-?[0-9]+(\\.[0-9]+)?$. Untuk settings
string hasil edit manual yang sama, ambang jalur Python dan
jalur SQL cadangan menyimpang. Teks kini hanya diterima dalam
bentuk kanonis yang sama di kedua sisi.

B262-2: penjaga cast epoch zombie SQL. Regex bentuk saja
meloloskan teks numerik di luar rentang float8 ("1e400",
ratusan digit) yang cast-nya meledakkan query klaim; epoch
berbentuk string juga dinilai aktif oleh SQL padahal Python
menilainya cap korup. Penjaga kini jsonb_typeof number +
batas panjang, sejajar cli_write_zombie_epoch_active.

B262-3: kunci baris PonPort pada jalur index eksplisit
authorize_onu ditahan sampai commit sesudah CLI. Kunci kini
hanya selama penilaian kapasitas (savepoint + rollback),
tanpa commit transaksi yang ikut memersist mutasi replace
atau melepas kunci PON tujuan move.

B262-4: revalidasi worker authorize membaca VLAN tanpa kunci
FOR SHARE, membuka celah ubah tipe menjadi management
mendarat di antara cek dan CLI. Kini lewat lock_vlan_share
seperti jalur pengikat lain.

B262-5: sesi request Detail ONU idle-in-transaction selama
menunggu derive ACS (sampai 2 detik per buka). Transaksi baca
kini di-commit sebelum derive dimulai.

A262-1: port_configs dict bebas terbaca role user tanpa scrub
kunci rahasia; jalur baca kini memakai scrub_payload_secrets.
A262-2: rincian hapus ONU satuan lewat query string tercatat
utuh di log akses; sensor log kini menutup details/reason.
A262-3: ringkasan galat 422 tanpa plafon jumlah/panjang;
kini maks 20 bagian dengan penanda sisa.
A262-4: field port/lease/MRU TR-069 menerima int sampai
2^64-1 sehingga presisi hilang di klien; kini domain u16/u32
dan batas aman JSON 2^53-1.
A262-5: GET /api/system/status satu-satunya endpoint JSON
tanpa response_model; kini SystemStatusOut.
A262-6: Admin tidak bisa membaca/mengubah akunnya sendiri
lewat /api/users (404); target satuan kini menyertakan diri
sendiri dengan penjaga akun sendiri yang sudah ada.
A262-7: pesan 413 berbahasa Indonesia di tengah API Inggris;
kini "Request body too large" (diuji test_round4_1820a).
"""

import contextlib
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.core import signal
from app.core.exceptions import CommandRejectedError


# ---------------------------------------------------------------- B262-1

@pytest.mark.parametrize("text", [
    " -25 ", "-2.5e1", "-25.", "-.5", "-2_5", "-25\n", "−25",
    "-٢٥", "+-25", "--25", "-25dBm", "",
])
def test_b262_teks_ambang_non_kanonis_jatuh_ke_default(text):
    assert signal.signal_warn_dbm_value(text) == \
        signal.SIGNAL_WARN_DEFAULT_DBM
    assert signal.olt_signal_warn_dbm({"signal_warn_dbm": text}) == \
        signal.SIGNAL_WARN_DEFAULT_DBM


@pytest.mark.parametrize("text,expected", [
    ("-27.5", -27.5), ("-30", -30.0), ("-0.5", -0.5),
    ("-40", -40.0), ("-39.99", -39.99),
])
def test_b262_teks_ambang_kanonis_tetap_diterima(text, expected):
    assert signal.signal_warn_dbm_value(text) == expected


@pytest.mark.parametrize("value,expected", [
    (-27.5, -27.5), (-30, -30.0), (-40, -40.0),
    (Decimal("-27.5"), -27.5),
    (0, signal.SIGNAL_WARN_DEFAULT_DBM),
    (5, signal.SIGNAL_WARN_DEFAULT_DBM),
    (-50, signal.SIGNAL_WARN_DEFAULT_DBM),
    (None, signal.SIGNAL_WARN_DEFAULT_DBM),
    (True, signal.SIGNAL_WARN_DEFAULT_DBM),
])
def test_b262_angka_ambang_tidak_berubah(value, expected):
    assert signal.signal_warn_dbm_value(value) == expected


def test_b262_reject_below_dan_critical_ikut_kanonis():
    assert signal.olt_reject_below_dbm({"reject_below_dbm": "-2.5e1"}) is None
    assert signal.olt_reject_below_dbm({"reject_below_dbm": "-27.5"}) == -27.5
    assert signal.olt_signal_critical_dbm(
        {"signal_critical_dbm": " -31 "}) == signal.SIGNAL_CRITICAL_DEFAULT_DBM
    assert signal.olt_signal_critical_dbm(
        {"signal_critical_dbm": "-31"}) == -31.0


def test_b262_regex_python_sama_dengan_regex_sql():
    # Paritas dinyatakan eksplisit: pola yang dipakai _coerce_dbm
    # harus identik dengan regex di _olt_warn_expr SQL, supaya
    # kedua sisi menerima himpunan teks yang sama persis.
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.orm import aliased

    from app.models.olt import Olt
    from app.repositories.onu_repo import _olt_warn_expr

    sql = str(_olt_warn_expr(aliased(Olt)).compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    # Literal SQL menggandakan backslash; samakan dulu.
    assert signal._CANONICAL_DBM_TEXT.pattern in sql.replace("\\\\", "\\")


# ---------------------------------------------------------------- B262-2

def test_b262_epoch_zombie_sql_berpenjaga_tipe_dan_panjang():
    from sqlalchemy.dialects import postgresql

    from app.repositories.job_repo import _cli_write_zombie_exists

    sql = str(_cli_write_zombie_exists(datetime.now(UTC)).compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    # Hanya angka JSON yang dinilai (paritas Python), dan cast
    # float8 hanya di cabang yang panjangnya terbatas.
    assert "jsonb_typeof" in sql
    assert "'number'" in sql
    assert "length(" in sql


def test_b262_epoch_zombie_python_menolak_bentuk_korup():
    from app.core.db import cli_write_zombie_epoch_active

    now = 1796861614.0
    assert cli_write_zombie_epoch_active(now - 10, now) is True
    assert cli_write_zombie_epoch_active(now + 10, now) is True
    # String epoch dan nilai tak-hingga adalah cap korup, bukan
    # bukti zombie; SQL kini menilai sama.
    assert cli_write_zombie_epoch_active("1796861614", now) is False
    assert cli_write_zombie_epoch_active(True, now) is False
    assert cli_write_zombie_epoch_active(float("inf"), now) is False
    assert cli_write_zombie_epoch_active(now - 10_000, now) is False


# ------------------------------------------------------- B262-3 dan B262-4

class _Nested:
    def __init__(self, events):
        self._events = events

    async def rollback(self):
        self._events.append("nested_rollback")


class _Result:
    def __init__(self, row):
        self._row = row

    def first(self):
        return self._row

    def __iter__(self):
        # Query VLAN manajemen templat authorize (2026-12-11)
        # mengiterasi baris hasil: OLT fake ini tanpa VLAN
        # manajemen, jadi templat tidak dikirim.
        return iter(())


class _AuthorizeDb:
    """Fake sesi authorize: mencatat urutan flush/savepoint/commit.

    scalar/execute membedakan pernyataan dari teks SQL-nya
    supaya bentuk lama (scalar entitas terkunci) dan bentuk
    baru (execute skalar di savepoint) sama-sama berjalan;
    yang membedakan keduanya adalah catatan peristiwanya.
    """

    def __init__(self, events, pon_max_onus=None):
        self.events = events
        self.pon_max_onus = pon_max_onus
        self.onu = SimpleNamespace(
            id=11, olt_id=3, pon_port_id=9, onu_index=5,
            serial_number="ZTEG26200001", auth_type="sn",
            onu_type="ALL-ONT", name="pelanggan", description=None,
            loid=None, vlan_id=9, download_speed_profile_id=None,
            upload_speed_profile_id=None, config_state="configuring",
            registered_at=None, registered_by=None,
            line_profile_id=None, srv_profile_id=None,
            wan_mode=None, onu_mode=None, wan_vlan=None,
            pppoe_username=None, pppoe_password_enc=None,
            wan_ip_address=None, wan_subnet_mask=None,
            wan_gateway=None, wan_dns=None, mgmt_ip_mode=None,
            mgmt_subnet_mask=None, mgmt_gateway=None,
            tr069_profile_id=None, config_method="omci")
        self.pon = SimpleNamespace(
            id=9, slot=1, port=2, max_onus=None)
        self.olt = SimpleNamespace(id=3, max_onu_per_port=64)
        self.vlan = SimpleNamespace(
            id=9, vlan_id=100, type="internet", is_active=True,
            olt_id=None)

    @property
    def no_autoflush(self):
        return contextlib.nullcontext()

    async def get(self, model, _id):
        name = getattr(model, "__name__", "")
        if name == "Olt":
            return self.olt
        if name == "Vlan":
            return self.vlan
        return None

    async def flush(self):
        self.events.append("flush")

    async def commit(self):
        self.events.append("commit")

    async def begin_nested(self):
        self.events.append("nested_begin")
        return _Nested(self.events)

    async def scalar(self, stmt):
        sql = str(stmt)
        if "pon_ports" in sql:
            return self.pon
        if "olts" in sql:
            return self.olt
        return None

    async def execute(self, stmt):
        sql = str(stmt)
        if "pon_ports" in sql:
            return _Result((self.pon.id, self.pon_max_onus))
        if "olts" in sql:
            return _Result((self.olt.id, self.olt.max_onu_per_port))
        return _Result(None)


def _patch_authorize(monkeypatch, db, events):
    from app.drivers.types import DriverResult
    from app.repositories import onu_repo
    from app.services import onu_service

    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)

    async def fake_load(_db, _job):
        return db.onu, db.pon

    async def fake_serial_taken(*_a, **_k):
        return False

    async def fake_exists_index(*_a, **_k):
        return False

    async def fake_egress(*_a, **_k):
        events.append("egress")

    async def fake_record(*_a, **_k):
        events.append("record")
        return {}

    async def fake_lock_vlan_share(_db, vlan_id):
        events.append(f"lock_vlan_share:{vlan_id}")
        return db.vlan

    monkeypatch.setattr(onu_service, "_load", fake_load)
    monkeypatch.setattr(onu_service, "_serial_taken", fake_serial_taken)
    monkeypatch.setattr(onu_repo, "exists_index", fake_exists_index)
    monkeypatch.setattr(onu_service, "require_vlan_egress", fake_egress)
    monkeypatch.setattr(onu_service, "_record", fake_record)
    monkeypatch.setattr(onu_repo, "lock_vlan_share", fake_lock_vlan_share)

    class _Driver:
        async def authorize(self, req):
            events.append("driver_authorize")
            assert req.onu_id == 5
            assert req.vlan_id == 100
            return DriverResult(
                success=True, raw_command="onu 5", raw_output="ok")

    return onu_service, _Driver()


async def test_b262_kunci_pon_dilepas_sebelum_cli_dan_vlan_for_share(
        monkeypatch):
    events: list[str] = []
    db = _AuthorizeDb(events)
    onu_service, driver = _patch_authorize(monkeypatch, db, events)
    job = SimpleNamespace(
        id=262, job_type="authorize_onu", onu_id=11, created_by=1)

    result = await onu_service.authorize_onu(db, job, driver)

    assert result == {"raw_command": "onu 5"}
    # Kunci PON hanya selama penilaian kapasitas: savepoint
    # dibuka dan di-rollback sebelum CLI, tanpa commit transaksi
    # yang ikut memersist mutasi pemanggil.
    assert events.index("nested_begin") < events.index("nested_rollback")
    assert events.index("nested_rollback") < events.index("driver_authorize")
    assert "commit" not in events[:events.index("driver_authorize")]
    # VLAN dibaca di bawah FOR SHARE sebelum CLI.
    assert events.index("lock_vlan_share:9") < \
        events.index("driver_authorize")
    assert db.onu.config_state == "success"


async def test_b262_kapasitas_terlampaui_tetap_menolak_sebelum_cli(
        monkeypatch):
    events: list[str] = []
    db = _AuthorizeDb(events, pon_max_onus=4)
    onu_service, driver = _patch_authorize(monkeypatch, db, events)
    job = SimpleNamespace(
        id=263, job_type="authorize_onu", onu_id=11, created_by=1)

    with pytest.raises(CommandRejectedError, match="exceeds the capacity"):
        await onu_service.authorize_onu(db, job, driver)

    assert "driver_authorize" not in events
    # Savepoint penilaian tetap di-rollback pada jalur gagal.
    assert "nested_rollback" in events
    assert db.onu.config_state == "failed"


# ---------------------------------------------------------------- B262-5

async def test_b262_detail_commit_sebelum_derive(monkeypatch):
    from app.models.onu import Onu
    from app.services import onu_service, tr069_service

    events: list[str] = []

    class _DetailDb:
        async def execute(self, stmt):
            events.append("execute")
            return iter([(100, "Internet", "internet")])

        async def commit(self):
            events.append("commit")

    async def fake_derive(_db, _onu):
        events.append("derive")
        return None, False

    monkeypatch.setattr(
        tr069_service, "derive_wan_modes_bounded", fake_derive)

    onu = Onu()
    onu.id = 262
    onu.serial_number = "TEST00000262"
    onu.olt_id = 3
    onu.pon_port_id = 9
    onu.auth_type = "sn"
    onu.status = "online"
    onu.config_state = "success"
    onu.service_vlan_ids = [100]
    onu.description = None
    onu.pppoe_password_enc = None
    onu.onu_mode = None
    onu.wan_mode = None
    onu.config_method = "tr069"
    onu.wan_remote_access = False
    row = (onu, "WNG", 1, 2, None, None, 100, None, None, None, None,
           None, None, "online", None)

    detail = await onu_service._detail_from_row(
        _DetailDb(), row, SimpleNamespace(role="user"))

    assert detail is not None
    # Transaksi baca (execute _service_vlans) diakhiri sebelum
    # derive dimulai, bukan ditahan idle selama tunggu ACS.
    assert events.index("execute") < events.index("commit")
    assert events.index("commit") < events.index("derive")


# ---------------------------------------------------------------- A262-1

def test_a262_port_configs_rahasia_tersensor_saat_baca():
    from app.models.onu import Onu
    from app.services import onu_service

    onu = Onu(id=1, olt_id=8, pon_port_id=3, serial_number="ZTEGC1234567",
              onu_index=11, status="online", config_state="success",
              admin_state="enabled", auth_type="sn", wan_remote_access=False)
    # Baris warisan/suntingan manual: kunci sandi WiFi ikut
    # tersimpan, padahal penulis sah tidak pernah menyimpannya.
    onu.port_configs = {
        "wifi": {"1": {"enabled": True, "ssid": "Rumah",
                       "auth_mode": "wpa2", "password": "sandi-wifi",
                       "wpa_key": "kunci-wpa"}},
        "eth": {"1": {"enabled": True, "mode": "access", "vlan_id": 100}},
    }
    row = onu_service._row(onu, "OLT", 4, 1, None)
    wifi = row["port_configs"]["wifi"]["1"]
    # Putaran 471 E: kunci di luar bentuk sah penulis dibuang
    # utuh, bukan dipertahankan sebagai None.
    assert "password" not in wifi
    assert "wpa_key" not in wifi
    # Kunci sah tidak tersentuh sensor.
    assert wifi["ssid"] == "Rumah"
    assert wifi["auth_mode"] == "wpa2"
    assert row["port_configs"]["eth"]["1"]["vlan_id"] == 100


# ---------------------------------------------------------------- A262-2

def test_a262_log_akses_menyensor_details_dan_reason():
    from app.core.log_redaction import redact_path_with_query

    path = ("/api/onus/ZTEGC1234567?reason=customer_request"
            "&details=catatan%20pelanggan%20pindah&token=abc123")
    redacted = redact_path_with_query(path)
    assert "catatan" not in redacted
    assert "customer_request" not in redacted
    assert "abc123" not in redacted
    assert redacted.count("[REDACTED]") == 3
    # Parameter lain tidak ikut tersensor.
    assert redact_path_with_query("/api/onus?limit=50") == "/api/onus?limit=50"


# ---------------------------------------------------------------- A262-3

def test_a262_ringkasan_422_berplafon():
    from app.core.exceptions import format_validation_errors

    errors = [{"loc": ("body", f"field_{i}"), "msg": "Field required",
               "type": "missing"} for i in range(100)]
    summary = format_validation_errors(errors)
    assert summary.count(";") == 20  # 20 bagian + penanda sisa
    assert summary.endswith("and 80 more errors")
    # Nama kunci asing raksasa dipotong per bagian.
    long_errors = [{"loc": ("body", "x" * 5000), "msg": "Field required",
                    "type": "missing"}]
    long_summary = format_validation_errors(long_errors)
    assert len(long_summary) <= 160
    # Bentuk normal tidak berubah.
    one = [{"loc": ("body", "name"), "msg": "Field required",
            "type": "missing"}]
    assert format_validation_errors(one) == "name: is required"


# ---------------------------------------------------------------- A262-4

def test_a262_domain_int_tr069():
    from app.schemas.tr069 import (
        Tr069LanOut,
        Tr069PortMappingOut,
        Tr069PppOut,
        Tr069VoiceOut,
        _acs_int,
    )

    # Di luar domain: tidak terbaca, bukan angka bergeser.
    assert Tr069PortMappingOut(
        external_port=2 ** 64 - 1).external_port is None
    assert Tr069PortMappingOut(external_port=8080).external_port == 8080
    assert Tr069PortMappingOut(external_port=0).external_port == 0
    assert Tr069PortMappingOut(
        lease_duration=2 ** 32).lease_duration is None
    assert Tr069PortMappingOut(
        lease_duration=3600).lease_duration == 3600
    assert Tr069PppOut(mru=70000).mru is None
    assert Tr069PppOut(mru=1492).mru == 1492
    assert Tr069VoiceOut(sip_port=5060).sip_port == 5060
    assert Tr069LanOut(lease_time=-1).lease_time is None
    # Batas aman JSON untuk int generik.
    assert _acs_int(2 ** 53 - 1) == 2 ** 53 - 1
    assert _acs_int(2 ** 53) is None


# ---------------------------------------------------------------- A262-5

def test_a262_system_status_ber_response_model():
    from app.main import app
    from app.schemas.dashboard import SystemStatusOut

    route = next(r for r in app.routes
                 if getattr(r, "path", None) == "/api/system/status")
    assert route.response_model is SystemStatusOut
    out = SystemStatusOut(
        worker_alive=True, worker_heartbeat_at=None, jobs_pending=3,
        jobs_stalled=1, last_poll_at=None, field_asing="tidak lolos")
    assert out.model_dump() == {
        "worker_alive": True, "worker_heartbeat_at": None,
        "jobs_pending": 3, "jobs_stalled": 1, "last_poll_at": None}


# ---------------------------------------------------------------- A262-6

def test_a262_admin_melihat_diri_sendiri_pada_target_satuan():
    from sqlalchemy.dialects import postgresql

    from app.models.user import User
    from app.repositories import user_repo

    viewer = User(id=7, username="admin7", role="admin")
    single_sql = str(user_repo._visible(
        user_repo._rows().where(User.id == 7), viewer,
        include_self=True).compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True}))
    # Target satuan: anak Admin itu ATAU dirinya sendiri.
    assert "users.admin_id = 7 OR users.id = 7" in single_sql
    list_sql = str(user_repo._visible(
        user_repo._rows(), viewer).compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True}))
    # Daftar tetap hanya anak Admin itu (tabel PRD 3.7).
    assert "users.id = 7" not in list_sql
