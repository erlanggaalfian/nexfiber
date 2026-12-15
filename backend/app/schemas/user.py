import re
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.core.serial import ascii_lower
from app.schemas.base import IdInt, PatchModel, RequestModel, StrictBoolOpt
from app.schemas.master_data import clean_name, required_text_out

_USERNAME_CANONICAL = re.compile(r"[a-z0-9_.-]{3,64}")


def username_out(value):
    """Username tersimpan -> bentuk kanonis jalur tulis/login
    (strip + lowercase, pola user_service._validate_user_fields)
    untuk nilai yang sah; di luar domain tampil apa adanya:
    identitas wajib tidak dikarang dan barisnya tidak hilang
    dari daftar (pola required_text_out putaran 541). Setup lama
    menyimpan username apa adanya ("Budi", putaran 526) sehingga
    respons sebelumnya menampilkan identitas bukan bentuk yang
    dipakai login. None (admin_username tanpa induk) tetap None.
    """
    if not isinstance(value, str):
        return value
    # ascii_lower, bukan str.lower() (putaran 669): baris
    # warisan "Kadmin" di luar domain kanonis dan tampil apa
    # adanya, bukan dikarang menjadi kadmin.
    cleaned = ascii_lower(value.strip())
    return cleaned if _USERNAME_CANONICAL.fullmatch(cleaned) else value


class UserCreate(RequestModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=128)
    # PRD 3.7 rule 5 only fixes how the *first* Superadmin is made (/setup). Later on a
    # Superadmin may create peers; who may set which role is enforced in user_service.
    role: str = Field(pattern="^(superadmin|admin|user)$")
    admin_id: IdInt | None = None  # required for role=user; an Admin always gets itself

    # min_length=1 meloloskan nama spasi-saja; clean_name men-strip dan
    # menolak hasil kosong (pola sama dengan nama master).
    _v_full_name = field_validator("full_name")(clean_name)


class UserUpdate(PatchModel):
    """Omitted fields stay unchanged. role/admin_id are Superadmin-only (PRD 3.4.9)."""

    # admin_id null tetap divalidasi service (peran user wajib punya
    # induk Admin aktif); password null ditolak — ganti password harus
    # membawa password baru, bukan null yang dulu lolos diam-diam.
    CLEARABLE = frozenset({"admin_id"})

    full_name: str | None = Field(None, min_length=1, max_length=255)
    password: str | None = Field(None, min_length=1, max_length=128)
    role: str | None = Field(None, pattern="^(superadmin|admin|user)$")
    admin_id: IdInt | None = None
    is_active: StrictBoolOpt = None

    _v_full_name = field_validator("full_name")(clean_name)


class UserOut(BaseModel):
    """Never exposes password_hash."""

    id: int
    username: str
    full_name: str
    role: str
    admin_id: int | None
    admin_username: str | None
    olt_count: int
    is_active: bool
    must_change_password: bool
    last_login_at: datetime | None
    created_at: datetime

    # Identitas warisan kanonis domain tulisnya (putaran 551):
    # username strip+lowercase, full_name strip clean_name;
    # di luar domain tampil apa adanya.
    _v_username_out = field_validator(
        "username", "admin_username", mode="before")(username_out)
    _v_full_name_out = field_validator("full_name", mode="before")(
        required_text_out(255))


class OltAccessIds(RequestModel):
    """Checklist OLT per user di User Management (tabel olt_access, arah balik
    `OltUpdate.access_user_ids`): daftar dikirim utuh = ganti seluruh daftar."""

    # Batas jumlah (S20) dan rentang bigint per item (T7): daftar raksasa
    # menghasilkan klausa IN sia-sia, id di atas bigint meledak DataError.
    # Field wajib hadir (putaran 290): PUT penggantian penuh
    # dengan body {} sebelumnya mencabut semua akses diam-diam;
    # [] eksplisit tetap berarti cabut semua.
    olt_ids: list[IdInt] = Field(max_length=200)


class TempPassword(BaseModel):
    """Shown once, right after reset; never stored or logged in plain text."""

    password: str
