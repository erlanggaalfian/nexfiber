"""Putaran 638: kunci config.ini tak dikenal tidak boleh diabaikan.

Putaran 636/637 membuat semua field Settings dibaca dari
config.ini, tetapi kunci yang salah ketik atau salah section tetap
diabaikan diam-diam: allow_write_command = false (kurang s) di
[app] membuat operator mengira perintah tulis OLT mati padahal
flag keselamatan itu tetap True (gagal terbuka), cors_origin /
jwt_algoritm membuat nilai operator tidak pernah dipakai, dan
kunci sah di section yang salah ([database]
allow_write_commands, [app] url) sama senyapnya. Section tak
dikenal seperti [server] port juga diabaikan, padahal operator
menulisnya karena mengira berpengaruh.

config.ini hanya ditulis install.sh dengan kunci yang dikenal
([database] url; [app] secret_key/app_secret_key/jwt_secret_key
dan kunci opsional putaran 636/637), jadi kunci/section di luar
daftar itu adalah kesalahan ketik/tempat dan harus gagal boot
menyebut section.kuncinya, tidak pernah nilainya (kunci secret
yang salah ketik membawa nilai secret sungguhan).
"""

import pytest

from app.core.config import Settings, _from_ini

_DASAR = (
    "[database]\n"
    "url = postgresql+asyncpg://u:p@localhost:5432/db\n"
    "[app]\n"
    "app_secret_key = aaa\n"
    "jwt_secret_key = bbb\n"
)


def _ini(tmp_path, teks):
    path = tmp_path / "config.ini"
    path.write_text(teks)
    return str(path)


@pytest.mark.parametrize("kunci", [
    # Salah ketik flag keselamatan: bentuk gagal terbuka terburuk.
    "allow_write_command = false\n",
    "cors_origin = https://contoh.id\n",
    "jwt_algoritm = HS512\n",
    "jwt_access_token_minute = 30\n",
])
def test_ini_kunci_salah_ketik_gagal_boot(tmp_path, kunci):
    with pytest.raises(RuntimeError) as exc:
        _from_ini(_ini(tmp_path, _DASAR + kunci))
    assert kunci.split(" =")[0] in str(exc.value)


def test_ini_kunci_secret_salah_ketik_tidak_membocorkan_nilai(tmp_path):
    with pytest.raises(RuntimeError) as exc:
        _from_ini(_ini(
            tmp_path, _DASAR + "app_secret_ke = nilai-rahasia-sungguhan\n"))
    assert "app_secret_ke" in str(exc.value)
    assert "nilai-rahasia-sungguhan" not in str(exc.value)


@pytest.mark.parametrize("teks", [
    # Kunci sah, section salah: sama senyapnya dengan salah ketik.
    _DASAR.replace("[app]\n", "allow_write_commands = false\n[app]\n"),
    _DASAR + "url = postgresql+asyncpg://u:p@localhost:5432/lain\n",
    # Section tak dikenal: operator mengira port/host berpengaruh.
    _DASAR + "[server]\nport = 9999\n",
    _DASAR + "[worker]\nconcurrency = 2\n",
    # [DEFAULT] diwariskan configparser ke semua section; tidak
    # pernah ditulis install.sh dan tidak boleh menyelundupkan nilai.
    "[DEFAULT]\nallow_write_commands = false\n" + _DASAR,
])
def test_ini_kunci_salah_tempat_gagal_boot(tmp_path, teks):
    with pytest.raises(RuntimeError):
        _from_ini(_ini(tmp_path, teks))


def test_ini_semua_kunci_dikenal_tetap_diterima(tmp_path, monkeypatch):
    for nama in ("ALLOW_WRITE_COMMANDS", "JWT_ALGORITHM",
                 "JWT_ACCESS_TOKEN_MINUTES", "CORS_ORIGINS"):
        monkeypatch.delenv(nama, raising=False)
    monkeypatch.chdir(tmp_path)
    values = _from_ini(_ini(tmp_path, _DASAR + (
        "secret_key = lama\n"
        "allow_write_commands = false\n"
        "jwt_algorithm = HS512\n"
        "jwt_access_token_minutes = 30\n"
        "cors_origins = https://contoh.id\n")))
    settings = Settings(**values)
    assert settings.allow_write_commands is False
    assert settings.jwt_algorithm == "HS512"
    assert settings.jwt_access_token_minutes == 30
    assert settings.cors_origins == ["https://contoh.id"]


def test_ini_bentuk_install_sh_tetap_diterima(tmp_path):
    # Persis yang ditulis install.sh: hanya url + dua secret.
    values = _from_ini(_ini(tmp_path, _DASAR))
    assert values["app_secret_key"] == "aaa"
    assert values["jwt_secret_key"] == "bbb"
