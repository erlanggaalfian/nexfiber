"""Putaran 637: jwt_algorithm, jwt_access_token_minutes, dan
cors_origins di config.ini tidak boleh diabaikan.

Pola senyap yang sama seperti allow_write_commands (putaran 636):
ketiga field ini punya validator boot yang ketat di Settings
(putaran 633/635), tetapi jalur produksi config.ini tidak membaca
kuncinya sama sekali. Operator yang menulis jwt_algorithm = HS512,
jwt_access_token_minutes = 30, atau cors_origins di [app] tetap
mendapat default diam-diam, dan nilai tak sah (none, 0, "*") yang
seharusnya gagal boot menyebut field-nya ikut lolos karena tidak
pernah sampai ke validator. Kunci yang ditulis harus diteruskan,
nilai tak sah gagal boot, kunci yang tidak ditulis tidak mengubah
perilaku env/default, dan kunci tertulis menang atas env basi.

Format cors_origins di ini: daftar dipisah koma, spasi di sekitar
koma adalah pemisah format. Nilai kosong berarti daftar kosong
(tanpa CORS, frontend seasal), keadaan sah yang memang diizinkan
validator; entri kosong di tengah daftar (koma berlebih) tetap
ditolak validator, tidak dibuang diam-diam.
"""

import pytest
from pydantic import ValidationError

from app.core.config import Settings, _from_ini


def _ini(tmp_path, app_extra=""):
    path = tmp_path / "config.ini"
    path.write_text(
        "[database]\n"
        "url = postgresql+asyncpg://u:p@localhost:5432/db\n"
        "[app]\n"
        "app_secret_key = aaa\n"
        "jwt_secret_key = bbb\n"
        f"{app_extra}")
    return str(path)


@pytest.fixture(autouse=True)
def _bersih_env(monkeypatch, tmp_path):
    # Jauhkan .env repo dan env proses: yang dinilai murni config.ini.
    for nama in ("JWT_ALGORITHM", "JWT_ACCESS_TOKEN_MINUTES",
                 "CORS_ORIGINS"):
        monkeypatch.delenv(nama, raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize("nilai", ["HS256", "HS384", "HS512"])
def test_ini_jwt_algorithm_dihormati(tmp_path, nilai):
    values = _from_ini(_ini(tmp_path, f"jwt_algorithm = {nilai}\n"))
    assert Settings(**values).jwt_algorithm == nilai


@pytest.mark.parametrize("nilai", ["none", "RS256", "hs256", ""])
def test_ini_jwt_algorithm_tak_sah_gagal_boot(tmp_path, nilai):
    values = _from_ini(_ini(tmp_path, f"jwt_algorithm = {nilai}\n"))
    with pytest.raises(ValidationError) as exc:
        Settings(**values)
    assert "jwt_algorithm" in str(exc.value)


@pytest.mark.parametrize("nilai,menit", [("30", 30), ("1", 1),
                                         ("5256000", 5256000)])
def test_ini_token_minutes_dihormati(tmp_path, nilai, menit):
    values = _from_ini(
        _ini(tmp_path, f"jwt_access_token_minutes = {nilai}\n"))
    assert Settings(**values).jwt_access_token_minutes == menit


# "60.0" tidak di sini: pydantic membaca string itu menjadi 60 di
# jalur env maupun ini, nilai yang tidak ambigu.
@pytest.mark.parametrize("nilai", ["0", "-5", "5256001", "abc", ""])
def test_ini_token_minutes_tak_sah_gagal_boot(tmp_path, nilai):
    values = _from_ini(
        _ini(tmp_path, f"jwt_access_token_minutes = {nilai}\n"))
    with pytest.raises(ValidationError) as exc:
        Settings(**values)
    assert "jwt_access_token_minutes" in str(exc.value)


@pytest.mark.parametrize("nilai,origins", [
    ("https://contoh.id", ["https://contoh.id"]),
    ("https://contoh.id,http://localhost:3000",
     ["https://contoh.id", "http://localhost:3000"]),
    # Spasi di sekitar koma adalah pemisah format ini.
    ("https://contoh.id, http://localhost:3000",
     ["https://contoh.id", "http://localhost:3000"]),
    # Kosong berarti tanpa CORS, bukan default localhost.
    ("", []),
    ("   ", []),
])
def test_ini_cors_origins_dihormati(tmp_path, nilai, origins):
    values = _from_ini(_ini(tmp_path, f"cors_origins = {nilai}\n"))
    assert Settings(**values).cors_origins == origins


@pytest.mark.parametrize("nilai", [
    "*",
    "http://localhost:5173/",
    "https://contoh.id, *",
    # Koma berlebih menyisakan entri kosong: ditolak, tidak dibuang.
    "https://contoh.id,",
    ",https://contoh.id",
    "https://contoh.id,,http://localhost:3000",
])
def test_ini_cors_origins_tak_sah_gagal_boot(tmp_path, nilai):
    values = _from_ini(_ini(tmp_path, f"cors_origins = {nilai}\n"))
    with pytest.raises(ValidationError) as exc:
        Settings(**values)
    assert "cors_origins" in str(exc.value)


def test_ini_tanpa_kunci_perilaku_lama(tmp_path, monkeypatch):
    values = _from_ini(_ini(tmp_path))
    for kunci in ("jwt_algorithm", "jwt_access_token_minutes",
                  "cors_origins"):
        assert kunci not in values
    settings = Settings(**values)
    assert settings.jwt_algorithm == "HS256"
    assert settings.jwt_access_token_minutes == 60 * 8
    assert settings.cors_origins == ["http://localhost:5173"]
    # Env tetap bekerja bila kunci tidak ditulis di config.ini.
    monkeypatch.setenv("JWT_ALGORITHM", "HS384")
    monkeypatch.setenv("JWT_ACCESS_TOKEN_MINUTES", "45")
    monkeypatch.setenv("CORS_ORIGINS", '["https://env.contoh.id"]')
    settings = Settings(**values)
    assert settings.jwt_algorithm == "HS384"
    assert settings.jwt_access_token_minutes == 45
    assert settings.cors_origins == ["https://env.contoh.id"]


def test_ini_menang_atas_env(tmp_path, monkeypatch):
    # config.ini adalah sumber kebenaran produksi: kunci yang
    # ditulis di sana tidak boleh ditimpa env yang basi.
    monkeypatch.setenv("JWT_ALGORITHM", "HS384")
    monkeypatch.setenv("JWT_ACCESS_TOKEN_MINUTES", "45")
    monkeypatch.setenv("CORS_ORIGINS", '["https://env.contoh.id"]')
    values = _from_ini(_ini(
        tmp_path,
        "jwt_algorithm = HS512\n"
        "jwt_access_token_minutes = 30\n"
        "cors_origins = https://contoh.id\n"))
    settings = Settings(**values)
    assert settings.jwt_algorithm == "HS512"
    assert settings.jwt_access_token_minutes == 30
    assert settings.cors_origins == ["https://contoh.id"]
