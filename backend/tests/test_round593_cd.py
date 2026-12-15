"""Putaran 593 C/D: keluarga db.get(User) pembuat/aktor job sempit.

Sisa audit putaran 592: tujuh db.get(User) produksi memuat entitas
penuh (password_hash ikut) padahal yang dibaca hanya sedikit kolom:

- onu_action_service.run_onu_mode_job / run_mgmt_ip_job: aktor
  diteruskan ke run_action kind tetap onu-mode/mgmt-ip; hilir hanya
  membaca id (log/created_by), role (MANAGER_KINDS/require_manager),
  dan admin_id+role+id lewat scope_olt_ids. Tidak ada mutasi,
  db.refresh(user) hanya di cabang external-id yang tidak terjangkau
  kedua kind job itu.
- onu_service.authorize_onu rantai WAN: aktor ke
  enqueue_onu_job_by_id (scope + created_by=user.id).
- vpn_service.update_settings: deleted_at + role
  (require_superadmin).
- onu_service.read_onu_running_config: role saja.
- olt_service._transfer_masters: role pemilik lama saja.
- user_service.create_user: username induk saja untuk UserOut.

Perbaikan: helper bersama rbac.load_actor (lima kolom aktor yang
sama dengan recheck worker putaran 590: id/role/admin_id/
deleted_at/is_active, namespace polos) untuk situs aktor, dan
select satu kolom untuk tiga situs satu-kolom. Worker
_load_job_creator mendelegasikan ke helper yang sama (DRY).

Yang SENGAJA tetap entitas penuh, dikunci tes penjaga di bawah:
auth login (password_hash diverifikasi, last_login_at dimutasi),
change_password (kunci FOR UPDATE + mutasi password_hash),
user_and_revocation_state (klaim ph dari password_hash di deps/
SSE), user_repo.lock_user/lock_users (kunci tulis populate_existing
untuk jalur mutasi user). user_repo._rows dan
job_service._stream_viewer sudah load_only tanpa password_hash.
"""

import inspect
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError, ForbiddenError
from app.models.user import User

_SECRET_COLS = ("password_hash", "username", "email", "full_name",
                "must_change_password", "last_login_at")


def _sql(stmt) -> str:
    return str(stmt.compile(
        compile_kwargs={"literal_binds": True})).lower()


def _assert_no_secret(sql: str) -> None:
    for col in _SECRET_COLS:
        assert col not in sql, f"kolom {col} ikut terbaca: {sql}"


class _ActorDb:
    """Fake dua bentuk: get entitas (lama) dan execute baris (baru)."""

    def __init__(self, row=(5, "admin", None, None, True)):
        self.row = row
        self.get_calls = []
        self.statements = []

    async def get(self, model, pk, **_kw):
        self.get_calls.append((model, pk))
        if model is User:
            if self.row is None:
                return None
            return SimpleNamespace(
                id=self.row[0], role=self.row[1], admin_id=self.row[2],
                deleted_at=self.row[3], is_active=self.row[4])
        return None

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        row = self.row
        return SimpleNamespace(first=lambda: row)

    async def rollback(self):
        pass

    async def commit(self):
        pass


def _assert_actor_column_only(db):
    assert [m for m, _pk in db.get_calls if m is User] == [], \
        "aktor tidak boleh db.get entitas User penuh"
    # Statement aktor saja: jalur galat run_onu_mode_job juga
    # membaca keadaan rantai ONU tiga kolom (putaran 594).
    user_stmts = [s for s in db.statements if "users." in _sql(s)]
    assert len(user_stmts) == 1
    sql = _sql(user_stmts[0])
    for col in ("users.id", "users.role", "users.admin_id",
                "users.deleted_at", "users.is_active"):
        assert col in sql, f"kolom {col} hilang dari bacaan: {sql}"
    _assert_no_secret(sql)


# --- helper bersama -------------------------------------------------------


@pytest.mark.asyncio
async def test_load_actor_lima_kolom_tanpa_hash():
    from app.core.rbac import load_actor, scope_olt_ids

    db = _ActorDb(row=(9, "user", 5, None, True))
    actor = await load_actor(db, 9)
    _assert_actor_column_only(db)
    assert (actor.id, actor.role, actor.admin_id) == (9, "user", 5)
    assert actor.deleted_at is None and actor.is_active is True
    # Namespace cukup untuk scope: owner Admin induknya.
    assert "owner_id = 5" in str(scope_olt_ids(actor).compile(
        compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_load_actor_hilang_tetap_none():
    from app.core.rbac import load_actor

    db = _ActorDb(row=None)
    assert await load_actor(db, 5) is None
    _assert_actor_column_only(db)


# --- onu_action_service: dua handler job ----------------------------------


@pytest.mark.asyncio
async def test_run_onu_mode_job_aktor_sempit(monkeypatch):
    from app.services import onu_action_service as oas

    seen = {}

    async def fake_run_action(_db, _onu_id, kind, _body, user,
                              via_job=False, job=None):
        seen.update(kind=kind, user=user, via_job=via_job)
        return {"ok": True, "executed": False, "job_id": 7,
                "detail": "delegated"}

    monkeypatch.setattr(oas, "run_action", fake_run_action)
    db = _ActorDb()
    job = SimpleNamespace(id=9, onu_id=7, created_by=5, payload={},
                          started_at=None, attempts=1, max_attempts=3)
    out = await oas.run_onu_mode_job(db, job, None)
    _assert_actor_column_only(db)
    assert out["delegated"] is True
    assert seen["kind"] == "onu-mode" and seen["via_job"] is True
    assert (seen["user"].id, seen["user"].role) == (5, "admin")


@pytest.mark.asyncio
async def test_run_onu_mode_job_aktor_hilang_tetap_galat(monkeypatch):
    from app.services import onu_action_service as oas

    async def fake_mark(*_a, **_kw):
        pass

    monkeypatch.setattr(
        oas.onu_service, "mark_wan_chain_failed_if_terminal", fake_mark)
    db = _ActorDb(row=None)
    job = SimpleNamespace(id=9, onu_id=7, created_by=5, payload={},
                          started_at=None, attempts=1, max_attempts=3)
    with pytest.raises(DriverError, match="ONU Mode job actor not found"):
        await oas.run_onu_mode_job(db, job, None)
    _assert_actor_column_only(db)


@pytest.mark.asyncio
async def test_run_mgmt_ip_job_aktor_sempit(monkeypatch):
    from app.services import onu_action_service as oas

    seen = {}

    async def fake_run_action(_db, _onu_id, kind, _body, user,
                              via_job=False, job=None):
        seen.update(kind=kind, user=user)
        return {"ok": True, "executed": False, "job_id": 7,
                "detail": "delegated"}

    monkeypatch.setattr(oas, "run_action", fake_run_action)
    db = _ActorDb()
    job = SimpleNamespace(onu_id=7, created_by=5, payload={})
    out = await oas.run_mgmt_ip_job(db, job, None)
    _assert_actor_column_only(db)
    assert out["delegated"] is True
    assert seen["kind"] == "mgmt-ip"
    assert (seen["user"].id, seen["user"].role) == (5, "admin")


@pytest.mark.asyncio
async def test_run_mgmt_ip_job_aktor_hilang_tetap_galat():
    from app.services import onu_action_service as oas

    db = _ActorDb(row=None)
    job = SimpleNamespace(onu_id=7, created_by=5, payload={})
    with pytest.raises(
            DriverError, match="Management IP job actor not found"):
        await oas.run_mgmt_ip_job(db, job, None)
    _assert_actor_column_only(db)


# --- vpn_service.update_settings ------------------------------------------


def _wire_vpn(monkeypatch):
    from app.services import vpn_service

    async def _noop(*_a, **_kw):
        pass

    async def _raw(_db):
        return {}

    monkeypatch.setattr(vpn_service.setting_repo, "lock_setting", _noop)
    monkeypatch.setattr(vpn_service, "_lock_vpn_routes", _noop)
    monkeypatch.setattr(vpn_service, "_raw_settings", _raw)
    monkeypatch.setattr(
        vpn_service, "validate_settings",
        lambda cfg: {"subnet": "10.0.0.0/24", **cfg})
    monkeypatch.setattr(
        vpn_service, "check_subnet_against_routes", _noop)
    monkeypatch.setattr(vpn_service, "save_settings", _noop)
    return vpn_service


@pytest.mark.asyncio
async def test_vpn_update_settings_aktor_sempit(monkeypatch):
    vpn_service = _wire_vpn(monkeypatch)
    db = _ActorDb(row=(1, "superadmin", None, None, True))
    cfg = await vpn_service.update_settings(db, {"enabled": True}, 1)
    _assert_actor_column_only(db)
    assert cfg["enabled"] is True


@pytest.mark.asyncio
async def test_vpn_update_settings_bukan_superadmin_ditolak(monkeypatch):
    vpn_service = _wire_vpn(monkeypatch)
    db = _ActorDb(row=(5, "admin", None, None, True))
    with pytest.raises(ForbiddenError):
        await vpn_service.update_settings(db, {"enabled": True}, 5)
    _assert_actor_column_only(db)


@pytest.mark.asyncio
async def test_vpn_update_settings_superadmin_terhapus_ditolak(monkeypatch):
    vpn_service = _wire_vpn(monkeypatch)
    db = _ActorDb(row=(1, "superadmin", None,
                       datetime.now(UTC), False))
    with pytest.raises(ForbiddenError,
                       match="Only a Superadmin can do this"):
        await vpn_service.update_settings(db, {"enabled": True}, 1)
    _assert_actor_column_only(db)


# --- onu_service: role saja + rantai authorize ----------------------------


class _ScalarDb:
    def __init__(self, value):
        self.value = value
        self.get_calls = []
        self.statements = []

    async def get(self, model, pk, **_kw):
        self.get_calls.append((model, pk))
        if model is User:
            return (None if self.value is None else
                    SimpleNamespace(id=pk, role=self.value))
        return None

    async def scalar(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        return self.value


@pytest.mark.asyncio
async def test_read_running_config_hanya_role(monkeypatch):
    from app.services import onu_service

    async def fake_diag(_db, _job, _driver, view):
        return {"view": view}

    monkeypatch.setattr(onu_service, "_run_diagnostic", fake_diag)
    job = SimpleNamespace(created_by=5)
    db = _ScalarDb("admin")
    out = await onu_service.read_onu_running_config(db, job, None)
    assert out == {"view": "running"}
    assert [m for m, _ in db.get_calls if m is User] == []
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert "users.role" in sql
    _assert_no_secret(sql)
    assert "users.admin_id" not in sql and "users.is_active" not in sql


@pytest.mark.asyncio
async def test_read_running_config_bukan_manager_ditolak():
    from app.services import onu_service

    job = SimpleNamespace(created_by=9)
    for role in ("user", None):
        db = _ScalarDb(role)
        with pytest.raises(ForbiddenError, match="running-config"):
            await onu_service.read_onu_running_config(db, job, None)
        assert [m for m, _ in db.get_calls if m is User] == []


def test_authorize_rantai_wan_memakai_load_actor():
    from app.services import onu_service

    source = inspect.getsource(onu_service.authorize_onu)
    assert "load_actor(db, job.created_by)" in source
    assert "db.get(User" not in source


# --- olt_service._transfer_masters + user_service.create_user -------------


def test_transfer_masters_hanya_role_pemilik_lama():
    from app.services import olt_service

    source = inspect.getsource(olt_service._transfer_masters)
    assert "select(User.role)" in source
    assert "db.get(User" not in source


@pytest.mark.asyncio
async def test_create_user_induk_hanya_username(monkeypatch):
    from app.schemas.user import UserCreate
    from app.services import user_service

    async def fake_hash(_pw):
        return "hash"

    async def fake_parent(*_a, **_kw):
        return 5

    async def fake_noop(*_a, **_kw):
        pass

    monkeypatch.setattr(user_service, "hash_password_async", fake_hash)
    monkeypatch.setattr(user_service, "_parent_id", fake_parent)
    monkeypatch.setattr(user_service, "_save", fake_noop)
    monkeypatch.setattr(user_service, "log_activity", fake_noop)

    class _Db:
        def __init__(self):
            self.get_calls = []
            self.statements = []
            self.added = None

        def add(self, obj):
            self.added = obj

        async def commit(self):
            pass

        async def refresh(self, obj):
            obj.id = 9
            obj.is_active = True
            obj.must_change_password = False
            obj.last_login_at = None
            obj.created_at = datetime.now(UTC)

        async def get(self, model, pk, **_kw):
            self.get_calls.append((model, pk))
            return SimpleNamespace(username="induk")

        async def scalar(self, stmt, *_a, **_kw):
            self.statements.append(stmt)
            return "induk"

    db = _Db()
    actor = SimpleNamespace(id=1, role="superadmin")
    body = UserCreate(username="baru", full_name="Baru",
                      password="rahasia-123", role="user", admin_id=5)
    out = await user_service.create_user(db, body, actor)
    assert out.admin_username == "induk"
    assert [m for m, _ in db.get_calls if m is User] == [], \
        "induk tidak boleh db.get entitas User penuh"
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert "users.username" in sql
    _assert_no_secret(sql.replace("users.username", ""))


# --- menyeluruh + penjaga entitas penuh yang sah --------------------------


def test_tidak_ada_db_get_user_produksi_tersisa():
    import pathlib

    app_dir = pathlib.Path(inspect.getfile(User)).parents[1]
    offenders = []
    for path in sorted(app_dir.rglob("*.py")):
        for line in path.read_text().splitlines():
            if "await db.get(User" in line:
                offenders.append(f"{path.name}: {line.strip()}")
    assert offenders == []


def test_auth_tetap_entitas_penuh_karena_hash_dipakai():
    from app.services import auth_service

    # Login memverifikasi password_hash dan memutasi last_login_at;
    # change_password mengunci baris dan memutasi password_hash;
    # user_and_revocation_state membawa hash untuk klaim ph.
    assert "select(User)" in inspect.getsource(auth_service.login)
    assert "select(User)" in inspect.getsource(
        auth_service.change_password)
    assert "select(User," in inspect.getsource(
        auth_service.user_and_revocation_state)


def test_lock_user_tetap_entitas_penuh_untuk_jalur_tulis():
    from app.repositories import user_repo

    for fn in (user_repo.lock_user, user_repo.lock_users):
        source = inspect.getsource(fn)
        assert "select(User)" in source
        assert "populate_existing=True" in source


def test_baris_user_dan_stream_sudah_load_only_tanpa_hash():
    from app.repositories import user_repo
    from app.services import job_service

    rows_source = inspect.getsource(user_repo._rows)
    assert "load_only(" in rows_source
    assert "User.password_hash" not in rows_source
    stream_source = inspect.getsource(job_service._stream_viewer)
    assert "load_only(" in stream_source
    assert "password_hash" not in stream_source.split("load_only(")[1]
