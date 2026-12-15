"""Putaran 276 E/F: gerbang OLT ramping, kolom driver tab
Uplink hanya saat bacaan live, validasi stream SSE satu
statement, jalur TR-069 tanpa query berlebih, daftar user
tanpa password_hash.

- E276-1: pemanggil gerbang OLT yang hanya menilai
  keberadaan/is_active lalu membaca id/max_onu_per_port
  memuat entitas Olt utuh (JSONB cards/settings/capabilities
  + kredensial terenkripsi) lewat get_olt/get_olt_for_action,
  termasuk gerbang kedua dalam permintaan yang sama
  (_get_pon sesudah gerbang aksi, slot_reboot sesudah
  _reboot_onus). get_olt_gate/get_active_action membatasi
  SELECT-nya ke kolom gerbang.
- E276-2: buka tab Uplink yang dilayani potret ikut
  men-detoast kolom kredensial driver karena gerbangnya
  memuat entitas penuh; kolom driver kini baru dimuat
  _load_olt_driver_columns sesaat sebelum bacaan live, dan
  penyegaran latar memuat kolom driver+potret saja.
- E276-3: gerbang stream SSE dan validasi ulangnya membayar
  db.get(User) lalu db.get(Setting) berurutan per (re)koneksi
  dan per 60 detik per stream; keduanya kini satu statement
  user_and_revocation_state. _stream_viewer fallback memuat
  kolom validasi saja, bukan password_hash/email.
- E276-4: TR-069 get_settings memuat entitas Setting penuh
  untuk satu kolom value, dan _onu_mgmt_ip membaca ulang DB
  untuk mengonfirmasi ip_address kosong yang sudah termuat.
- E276-5: daftar/detail user memuat password_hash + email
  tiap baris padahal UserOut tidak pernah merendernya;
  _rows membatasi SELECT ke kolom UserOut + cek pra-kunci.
- F276: pin tiga bug 2026-12-02 di jalur yang disentuh.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import ConflictError, NotFoundError
from app.core.signal import valid_rx_dbm
from app.models.onu import Onu, OnuStatus
from app.models.user import User
from app.repositories import olt_repo, onu_repo, user_repo
from app.services import job_service, olt_service, tr069_service


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


class _CaptureDb:
    """Db penangkap statement: scalar/execute mengembalikan
    nilai yang disiapkan tes."""

    def __init__(self, scalar_value=None, execute_value=None):
        self.statements = []
        self._scalar_value = scalar_value
        self._execute_value = execute_value
        self.get_calls = 0

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return self._scalar_value

    async def execute(self, stmt):
        self.statements.append(stmt)
        value = self._execute_value

        class _R:
            def scalar_one_or_none(self):
                return value

            def first(self):
                return value

        return _R()

    async def get(self, *_a, **_k):
        self.get_calls += 1
        return self._scalar_value

    async def commit(self):
        pass

    async def rollback(self):
        pass


_MANAGER = SimpleNamespace(id=1, role="admin", admin_id=None)


# --- E276-1: gerbang OLT ramping --------------------------------------------


@pytest.mark.asyncio
async def test_gerbang_aksi_tanpa_kredensial_dan_jsonb_berat():
    olt = SimpleNamespace(id=5, is_active=True)
    db = _CaptureDb(scalar_value=olt)
    found = await olt_repo.get_active_action(db, 5, None)
    assert found is olt
    sql = _sql(db.statements[0])
    for kolom in ("olts.is_active", "olts.created_at",
                  "olts.max_onu_per_port", "olts.uplink_ports",
                  "olts.uplink_snapshot", "olts.uplink_snapshot_at"):
        assert kolom in sql
    for kolom in ("cli_password_enc", "snmp_community_enc",
                  "olts.cards", "olts.settings", "olts.capabilities"):
        assert kolom not in sql


@pytest.mark.asyncio
async def test_gerbang_baca_tanpa_kredensial_dan_jsonb_berat():
    olt = SimpleNamespace(id=5, is_active=True, max_onu_per_port=128)
    db = _CaptureDb(scalar_value=olt)
    found = await olt_repo.get_active_gate(db, 5, None)
    assert found is olt
    sql = _sql(db.statements[0])
    assert "olts.max_onu_per_port" in sql
    for kolom in ("cli_password_enc", "snmp_community_enc",
                  "olts.cards", "olts.settings", "olts.uplink_snapshot"):
        assert kolom not in sql


@pytest.mark.asyncio
async def test_get_olt_gate_404_dan_bentuk_sama():
    db = _CaptureDb(scalar_value=None)
    with pytest.raises(NotFoundError):
        await olt_service.get_olt_gate(db, 99, _MANAGER)
    olt = SimpleNamespace(id=5, is_active=True, max_onu_per_port=128)
    db = _CaptureDb(scalar_value=olt)
    assert await olt_service.get_olt_gate(db, 5, _MANAGER) is olt


@pytest.mark.asyncio
async def test_get_olt_for_action_409_nonaktif_dan_404():
    olt = SimpleNamespace(id=5, is_active=False)
    db = _CaptureDb(scalar_value=olt)
    with pytest.raises(ConflictError):
        await olt_service.get_olt_for_action(db, 5, _MANAGER)
    db = _CaptureDb(scalar_value=None)
    with pytest.raises(NotFoundError):
        await olt_service.get_olt_for_action(db, 5, _MANAGER)
    # Gerbang aksi tidak lagi lewat get_active entitas penuh.
    sql = _sql(db.statements[0])
    assert "cli_password_enc" not in sql


@pytest.mark.asyncio
async def test_get_pon_memakai_gerbang_ramping(monkeypatch):
    seen = {}

    async def fake_gate(db, olt_id, user):
        seen["gate"] = olt_id
        return SimpleNamespace(id=olt_id)

    async def fake_full(db, olt_id, user):
        raise AssertionError("get_olt penuh tidak boleh dipakai _get_pon")

    async def fake_pon(db, olt_id, slot, port):
        return SimpleNamespace(id=9, olt_id=olt_id, slot=slot, port=port)

    monkeypatch.setattr(olt_service, "get_olt_gate", fake_gate)
    monkeypatch.setattr(olt_service, "get_olt", fake_full)
    monkeypatch.setattr(olt_service.olt_repo, "get_pon_port", fake_pon)
    pon = await olt_service._get_pon(None, 5, 1, 2, _MANAGER)
    assert pon.id == 9 and seen["gate"] == 5


# --- E276-2: kolom driver hanya saat bacaan live -----------------------------


@pytest.mark.asyncio
async def test_kolom_driver_tanpa_jsonb_berat():
    olt = SimpleNamespace(id=5, is_active=True)
    db = _CaptureDb(execute_value=olt)
    found = await olt_repo.get_driver_columns(db, 5)
    assert found is olt
    sql = _sql(db.statements[0])
    for kolom in ("cli_password_enc", "snmp_community_enc",
                  "olts.uplink_snapshot"):
        assert kolom in sql
    for kolom in ("olts.cards", "olts.settings", "olts.capabilities",
                  "snmp_community_rw_enc"):
        assert kolom not in sql


@pytest.mark.asyncio
async def test_buka_tab_potret_tanpa_muat_kolom_driver(monkeypatch):
    from app.schemas.olt import InterfaceOut

    gate_olt = SimpleNamespace(id=8, is_active=True)
    driver_loads = []

    async def fake_action(_db, olt_id, _user):
        return gate_olt

    async def fake_driver_load(_db, olt):
        driver_loads.append(olt.id)
        return olt

    async def fake_live(_db, _olt, force=False, **_kw):
        raise AssertionError("potret segar tidak boleh membaca live")

    olt_service._interfaces_cache.clear()
    olt_service._interfaces_locks.clear()
    at = datetime.now(UTC)
    olt_service._store_interfaces(8, [InterfaceOut(name="gei_1/1")], at)
    monkeypatch.setattr(olt_service, "get_olt_for_action", fake_action)
    monkeypatch.setattr(olt_service, "_load_olt_driver_columns",
                        fake_driver_load)
    monkeypatch.setattr(olt_service, "_list_interfaces_live", fake_live)
    out = await olt_service.list_interfaces(
        _CaptureDb(), 8, User(id=1, role="admin"))
    assert [row.name for row in out.items] == ["gei_1/1"]
    assert driver_loads == []


@pytest.mark.asyncio
async def test_bacaan_live_memuat_kolom_driver_dulu(monkeypatch):
    from app.drivers.types import InterfaceStatus

    events = []
    gate_olt = SimpleNamespace(id=8, is_active=True)
    driver_olt = SimpleNamespace(id=8, is_active=True)

    async def fake_driver_load(_db, olt):
        events.append("driver_load")
        return driver_olt

    class _Driver:
        async def fetch_interfaces(self, force=False):
            events.append("fetch")
            return [InterfaceStatus(name="gei_1/1", link="up")]

    def fake_build(olt):
        assert olt is driver_olt
        events.append("build")
        return _Driver()

    monkeypatch.setattr(olt_service, "_load_olt_driver_columns",
                        fake_driver_load)
    monkeypatch.setattr(olt_service, "build_driver", fake_build)
    # scalar_value=8: probe OLT hidup sesudah CLI jalur latar
    # (putaran 320 A2) menjawab OLT masih ada.
    out = await olt_service._list_interfaces_live(
        _CaptureDb(scalar_value=8), gate_olt, force=False)
    assert [row.name for row in out.items] == ["gei_1/1"]
    assert events == ["driver_load", "build", "fetch"]
    assert driver_olt.uplink_snapshot_at is not None


@pytest.mark.asyncio
async def test_muat_kolom_driver_dilewati_bila_sudah_termua():
    # Instans ORM berkolom driver termuat (penyegaran latar):
    # tidak ada statement kedua.
    from app.models.olt import Olt

    olt = Olt(id=5, cli_password_enc=b"x")
    db = _CaptureDb(execute_value=None)
    assert await olt_service._load_olt_driver_columns(db, olt) is olt
    assert db.statements == []


# --- E276-3: validasi stream SSE satu statement ------------------------------


@pytest.mark.asyncio
async def test_validasi_ulang_stream_satu_statement(monkeypatch):
    from app.core.security import create_sse_token, hash_password

    user = User(id=7, username="t", full_name="t",
                password_hash=hash_password("password-uji-123"),
                role="admin", is_active=True)
    token = create_sse_token(7, "admin", user.password_hash)

    class _Db:
        def __init__(self):
            self.statements = []
            self.get_calls = 0

        async def execute(self, stmt):
            self.statements.append(stmt)
            row = (user, None, None)

            class _R:
                def one_or_none(self):
                    return row

            return _R()

        async def get(self, *_a, **_k):
            self.get_calls += 1
            return user

    db = _Db()

    class _Session:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *_a):
            return False

    monkeypatch.setattr(job_service, "SessionLocal", lambda: _Session())
    fresh, scope = await job_service._revalidate_stream_token(token)
    assert fresh is user and scope is not None
    # Satu statement User+revokasi, tanpa db.get berurutan.
    assert len(db.statements) == 1
    assert db.get_calls == 0
    sql = _sql(db.statements[0])
    # Tanpa jti hanya epoch yang dibaca: satu subquery settings
    # (putaran 459), bukan lagi dua.
    assert "FROM users" in sql and sql.count("FROM settings") == 1


@pytest.mark.asyncio
async def test_stream_viewer_tanpa_password_hash(monkeypatch):
    user = SimpleNamespace(id=7, role="admin", admin_id=None,
                           is_active=True, deleted_at=None)
    db = _CaptureDb(scalar_value=user)

    class _Session:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *_a):
            return False

    monkeypatch.setattr(job_service, "SessionLocal", lambda: _Session())
    assert await job_service._stream_viewer(7) is user
    sql = _sql(db.statements[0])
    assert "users.role" in sql and "users.admin_id" in sql
    assert "password_hash" not in sql and "users.email" not in sql


# --- E276-4: jalur TR-069 -----------------------------------------------------


@pytest.mark.asyncio
async def test_tr069_get_settings_hanya_kolom_value():
    db = _CaptureDb(scalar_value={"enabled": "false", "nbi_url": 123})
    out = await tr069_service.get_settings(db)
    assert out["enabled"] is True
    assert isinstance(out["nbi_url"], str)
    sql = _sql(db.statements[0])
    assert "settings.value" in sql
    assert "settings.description" not in sql
    assert "settings.updated_by" not in sql
    assert db.get_calls == 0


@pytest.mark.asyncio
async def test_mgmt_ip_kosong_termua_tanpa_query_ulang():
    onu = Onu(id=3, ip_address=None)
    db = _CaptureDb(scalar_value="10.0.0.9")
    assert await tr069_service._onu_mgmt_ip(db, onu) is None
    assert db.statements == []


@pytest.mark.asyncio
async def test_mgmt_ip_belum_termua_tetap_dibaca_dari_db():
    # Objek bukan instans ORM (jalur serial/load_only lama):
    # bacaan ulang eksplisit dipertahankan.
    onu = SimpleNamespace(id=3, ip_address=None)
    db = _CaptureDb(scalar_value="10.0.0.9")
    assert await tr069_service._onu_mgmt_ip(db, onu) == "10.0.0.9"
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_mgmt_ip_terisi_tanpa_query():
    onu = Onu(id=3, ip_address="10.0.0.7")
    db = _CaptureDb(scalar_value="10.0.0.9")
    assert await tr069_service._onu_mgmt_ip(db, onu) == "10.0.0.7"
    assert db.statements == []


# --- E276-5: daftar user tanpa password_hash ----------------------------------


def test_baris_user_tanpa_password_hash_dan_email():
    sql = _sql(user_repo._rows())
    for kolom in ("users.username", "users.role", "users.admin_id",
                  "users.is_active", "users.must_change_password",
                  "users.last_login_at", "users.created_at"):
        assert kolom in sql
    assert "password_hash" not in sql
    assert "users.email" not in sql
    assert "users.updated_at" not in sql


def test_out_user_dari_baris_ramping():
    from app.services import user_service

    user = SimpleNamespace(
        id=7, username="budi", full_name="Budi", role="admin",
        admin_id=None, is_active=True, must_change_password=False,
        last_login_at=None, created_at=datetime(2026, 12, 1, tzinfo=UTC))
    out = user_service._out((user, None, 2))
    assert out.username == "budi" and out.olt_count == 2


# --- F276: pin tiga bug 2026-12-02 --------------------------------------------


def test_status_perhatian_nilai_enum_sah():
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(OnuStatus.enums)


def test_rx_power_dbm_angka_bukan_string_decimal():
    from app.schemas.onu import OnuRow

    assert valid_rx_dbm(Decimal("-20.50")) == Decimal("-20.50")
    row = OnuRow(
        id=1, serial_number="ABC123", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=Decimal("-20.50"), olt_rx_power_dbm=None,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    assert '"rx_power_dbm":-20.5' in row.model_dump_json()


@pytest.mark.asyncio
async def test_date_bin_interval_timedelta():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return iter([])

    await onu_repo.signal_history_bucketed(
        _Db(), 1, datetime(2026, 12, 9, tzinfo=UTC),
        timedelta(minutes=30),
        until=datetime(2026, 12, 10, tzinfo=UTC))
    sql = _sql(captured["stmt"])
    assert "date_bin" in sql
    assert "INTERVAL" in sql.upper()
