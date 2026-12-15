"""Tes putaran 459 area E (kinerja jalur panas) dan F (tes).

Yang dijaga:
- E1 auth: keadaan revokasi token dibaca sebagai dua skalar JSONB
  yang diekstrak di SQL (`value -> 'jti'`, `value -> 'user_id'`),
  bukan seluruh dict JSONB kedua baris settings. Jalur ini berjalan
  pada tiap request terautentikasi (dashboard, Configured, polling
  badge), dan dict jti tercabut tumbuh mengikuti jumlah logout
  dalam umur token 8 jam (prune hanya saat penulisan): bentuk lama
  mentransfer dan mem-parse seluruh dict itu untuk membaca dua
  kunci, sehingga logout berulang satu pengguna membebani
  autentikasi semua pengguna.
- E2 auth: pemanggil tanpa jti (gerbang/revalidasi SSE) tidak
  membayar subquery baris jti tercabut sama sekali; epoch tetap
  dibaca.
- F: semantik parse tidak berubah: exp lewat/bukan angka berarti
  tidak tercabut, epoch bukan angka/int raksasa berarti None.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy.dialects import postgresql

from app.models.user import User
from app.services import auth_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


def _user():
    return User(id=7, username="u", full_name="U", password_hash="hash",
                role="user", admin_id=None, is_active=True,
                deleted_at=None, must_change_password=False)


class _CaptureDb:
    """Sesi fake: mencatat statement, menjawab satu baris skalar."""

    def __init__(self, row):
        self._row = row
        self.statements = []

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        row = self._row

        class _Result:
            def one_or_none(self):
                return row

            def one(self):
                return row

            def all(self):
                return []

        return _Result()


async def test_revokasi_dibaca_sebagai_skalar_bukan_dict_utuh():
    future = (datetime.now(UTC) + timedelta(hours=1)).timestamp()
    db = _CaptureDb((_user(), future, 99.0))
    found, revoked, epoch = await auth_service.user_and_revocation_state(
        db, 7, "jti-1")
    assert found.id == 7
    assert (revoked, epoch) == (True, 99.0)
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    # Hanya dua kunci yang diekstrak di SQL; kolom value utuh
    # tidak pernah dipilih.
    assert "settings.value -> 'jti-1'" in sql
    assert "settings.value -> '7'" in sql
    assert "settings.value AS" not in sql
    assert "settings.value," not in sql
    assert sql.count("FROM settings") == 2


async def test_tanpa_jti_tanpa_subquery_jti_tercabut():
    db = _CaptureDb((_user(), None, 99.0))
    found, revoked, epoch = await auth_service.user_and_revocation_state(
        db, 7, None)
    assert found.id == 7
    assert (revoked, epoch) == (False, 99.0)
    sql = _sql(db.statements[0])
    assert "auth_revoked_tokens" not in sql
    assert "auth_revoked_before" in sql
    assert sql.count("FROM settings") == 1


async def test_semantik_skalar_revokasi_tetap():
    past = (datetime.now(UTC) - timedelta(hours=1)).timestamp()
    # Exp lewat: tidak lagi tercabut.
    db = _CaptureDb((_user(), past, 99.0))
    assert (await auth_service.user_and_revocation_state(
        db, 7, "jti-1"))[1:] == (False, 99.0)
    # Exp/epoch bukan angka (termasuk string angka hasil suntingan
    # manual): sama seperti parse dict lama, bukan revokasi/epoch.
    db = _CaptureDb((_user(), "9999999999", "99.0"))
    assert (await auth_service.user_and_revocation_state(
        db, 7, "jti-1"))[1:] == (False, None)
    # Epoch int raksasa: None, bukan OverflowError 500 (putaran 148).
    db = _CaptureDb((_user(), None, 10 ** 400))
    assert (await auth_service.user_and_revocation_state(
        db, 7, "jti-1"))[1:] == (False, None)
    # Pengguna hilang: tetap (None, False, None) satu statement.
    db = _CaptureDb(None)
    assert await auth_service.user_and_revocation_state(
        db, 7, "jti-1") == (None, False, None)
    assert len(db.statements) == 1


async def test_token_revocation_state_skalar_satu_statement():
    future = (datetime.now(UTC) + timedelta(hours=1)).timestamp()
    db = _CaptureDb((future, 99.0))
    assert await auth_service.token_revocation_state(
        db, 7, "jti-1") == (True, 99.0)
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert "settings.value -> 'jti-1'" in sql
    assert "settings.value -> '7'" in sql
    assert "settings.value AS" not in sql
    assert "settings.value," not in sql
