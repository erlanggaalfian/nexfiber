"""Putaran 551 (rotasi A/B): identitas pengguna warisan di respons.

Jalur tulis kanonis: username strip+lowercase pola
[a-z0-9_.-]{3,64} (user_service._validate_user_fields, setup),
full_name clean_name (strip, tolak kosong/kontrol, maks 255).
Setup lama menyimpan username apa adanya ("Budi", dicatat
auth_service.setup dan putaran 526) dan baris lama bisa membawa
full_name ber-spasi tepi. UserOut dan MeResponse meneruskan
keduanya mentah: identitas tampil bukan bentuk yang dipakai
login, dan form edit yang menyimpan kembali full_name apa
adanya memicu perubahan palsu (atau 422 bila berkontrol).
Nilai di luar domain tulis tampil apa adanya (teks wajib tidak
dikarang/dihilangkan, pola required_text_out putaran 541).
"""

from datetime import UTC, datetime
from types import SimpleNamespace

from app.schemas.auth import MeResponse
from app.schemas.user import UserOut

_NOW = datetime(2026, 12, 14, tzinfo=UTC)


def _user_out(**over):
    base = dict(
        id=7, username="budi", full_name="Budi Santoso", role="user",
        admin_id=2, admin_username="admin", olt_count=0,
        is_active=True, must_change_password=False,
        last_login_at=None, created_at=_NOW)
    base.update(over)
    return UserOut(**base)


def test_user_out_legacy_identity_canonical():
    out = _user_out(username=" Budi.Santoso ",
                    full_name="  Budi Santoso ",
                    admin_username=" Admin ")
    assert out.username == "budi.santoso"
    assert out.full_name == "Budi Santoso"
    assert out.admin_username == "admin"


def test_me_response_legacy_identity_canonical():
    row = SimpleNamespace(
        id=7, username="Budi", full_name="  Budi Santoso ",
        role="admin", admin_id=None, must_change_password=False)
    out = MeResponse.model_validate(row)
    assert out.username == "budi"
    assert out.full_name == "Budi Santoso"


def test_out_of_domain_identity_shown_as_is():
    # Di luar domain tulis (username ber-spasi tengah/kontrol,
    # full_name spasi-saja/berkontrol): baris tidak hilang dan
    # nilai wajib tidak dikarang menjadi bentuk lain.
    out = _user_out(username="bu di", full_name="   ",
                    admin_username="ad\x01min")
    assert out.username == "bu di"
    assert out.full_name == "   "
    assert out.admin_username == "ad\x01min"
    out = _user_out(username="ab", full_name="Budi\x01Santoso",
                    admin_username=None)
    assert out.username == "ab"
    assert out.full_name == "Budi\x01Santoso"
    assert out.admin_username is None


def test_canonical_identity_unchanged():
    out = _user_out()
    assert (out.username, out.full_name, out.admin_username) == (
        "budi", "Budi Santoso", "admin")
