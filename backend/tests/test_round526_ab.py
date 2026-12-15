"""Putaran 526 (rotasi A kebenaran endpoint + B lapisan data).

Identitas username tidak peka huruf: indeks unik parsial
uq_users_username_active memakai lipatan ASCII username sehingga "Budi"
dan "budi" tidak bisa hidup berdampingan, dan skema/service
menormalisasi masukan login menjadi huruf kecil. Tetapi lookup
login membandingkan User.username == username persis, jadi baris
warisan berhuruf besar (setup lama menyimpan apa adanya, dicatat
di auth_service.setup) tidak pernah ditemukan: pemiliknya
terkunci di luar selamanya walau password benar, dan tidak ada
jalan pemulihan lewat API karena username yang sama ditolak
indeks unik saat dibuat ulang.

Tes menjalankan statement lookup asli di SQLite (translate()
Postgres didaftarkan sebagai fungsi SQLite setara) supaya
perilaku, bukan ejaan SQL, yang dinilai.
"""

import sqlite3
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import sqlite as sqlite_dialect

from app.core.exceptions import UnauthorizedError
from app.models.user import User
from app.services import auth_service


class _Db:
    """Sesi palsu: scalar() mengeksekusi statement asli di SQLite."""

    def __init__(self, conn):
        self._conn = conn

    async def scalar(self, stmt):
        compiled = stmt.compile(
            dialect=sqlite_dialect.dialect(paramstyle="named"))
        cur = self._conn.execute(str(compiled), compiled.params)
        row = cur.fetchone()
        if row is None:
            return None
        values = dict(zip([d[0] for d in cur.description], row))
        return SimpleNamespace(**values)

    async def commit(self):
        return None


def _db_with_user(username, *, deleted=False):
    conn = sqlite3.connect(":memory:")
    conn.create_function(
        "translate", 3,
        lambda value, src, dst: value.translate(str.maketrans(src, dst))
        if isinstance(value, str) else value)
    columns = [c.name for c in User.__table__.columns]
    conn.execute(
        "CREATE TABLE users (%s)" % ", ".join(f'"{c}"' for c in columns))
    values = {c: None for c in columns}
    values.update(
        id=7, username=username, full_name="Budi", role="admin",
        is_active=1, password_hash="hash", must_change_password=0,
        deleted_at="2026-01-01" if deleted else None,
    )
    conn.execute(
        "INSERT INTO users (%s) VALUES (%s)" % (
            ", ".join(f'"{c}"' for c in columns),
            ", ".join("?" for _ in columns)),
        [values[c] for c in columns])
    return _Db(conn)


@pytest.fixture(autouse=True)
def _fakes(monkeypatch):
    auth_service._fails.clear()

    async def fake_log(_db, **_kwargs):
        return None

    async def fake_verify(_password, _hash):
        return True

    monkeypatch.setattr(auth_service, "log_activity", fake_log)
    monkeypatch.setattr(auth_service, "verify_password_async", fake_verify)
    monkeypatch.setattr(
        auth_service, "create_access_token",
        lambda user_id, role, _hash: f"token-{user_id}-{role}")


@pytest.mark.asyncio
async def test_legacy_mixed_case_username_can_login():
    token = await auth_service.login(
        _db_with_user("Budi"), "budi", "secret", "10.0.0.1")
    assert token == "token-7-admin"


@pytest.mark.asyncio
async def test_soft_deleted_mixed_case_username_still_rejected():
    with pytest.raises(UnauthorizedError):
        await auth_service.login(
            _db_with_user("Budi", deleted=True), "budi", "secret",
            "10.0.0.2")
