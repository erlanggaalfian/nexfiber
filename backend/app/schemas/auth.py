from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.serial import ascii_lower
from app.schemas.base import RequestModel
from app.schemas.master_data import clean_name, required_text_out
from app.schemas.user import username_out


def _lower_username(value):
    """Username tidak peka huruf besar/kecil: dinormalisasi lowercase
    saat login dan setup, sama seperti saat user dibuat."""
    # ascii_lower, bukan str.lower() (putaran 669): lower penuh
    # memetakan K menjadi k sehingga "Kadmin" login sebagai
    # akun kadmin; username kanonis selalu ASCII.
    return ascii_lower(value.strip()) if isinstance(value, str) else value


class LoginRequest(RequestModel):
    # Batas panjang supaya string raksasa tidak sampai ke argon2/DB:
    # username di DB String(64), password login dibatasi 128 seperti skema lain.
    username: str = Field(max_length=64)

    _v_username = field_validator("username")(_lower_username)
    password: str = Field(max_length=128)

class SetupRequest(RequestModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_.-]+$")
    full_name: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=128)
    password_confirm: str = Field(max_length=128)

    _v_username = field_validator("username")(_lower_username)
    _v_full_name = field_validator("full_name")(clean_name)

    @model_validator(mode="after")
    def _same_password(self) -> "SetupRequest":
        if self.password != self.password_confirm:
            raise ValueError("Passwords do not match")
        return self

class SetupStatus(BaseModel):
    needed: bool

class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"

class MeResponse(BaseModel):
    id: int
    username: str
    full_name: str
    role: str
    admin_id: int | None
    must_change_password: bool

    # Identitas warisan kanonis sama seperti UserOut (putaran
    # 551, satu definisi username_out/required_text_out).
    _v_username_out = field_validator("username", mode="before")(
        username_out)
    _v_full_name_out = field_validator("full_name", mode="before")(
        required_text_out(255))

    model_config = {"from_attributes": True}
