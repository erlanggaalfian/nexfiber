"""Putaran 636: allow_write_commands di config.ini tidak boleh diabaikan.

Flag keselamatan staging (PRD X.4): ALLOW_WRITE_COMMANDS=false
menolak semua perintah tulis ke OLT. Jalur env/.env sudah ketat:
pydantic menolak nilai tak dikenal (salah ketik gagal boot, bukan
diam-diam True). Tetapi jalur produksi config.ini tidak membaca
kunci itu sama sekali, jadi operator yang menulis
allow_write_commands = false di [app] config.ini (tempat alami di
samping secret, satu-satunya berkas config yang ditulis install.sh
dan ditunjuk systemd lewat NEXFIBER_CONFIG) tetap mendapat True:
flag keselamatan gagal terbuka diam-diam di staging yang menunjuk
OLT asli. Kunci yang ditulis harus dihormati, nilai tak dikenal
harus gagal boot menyebut field-nya, dan kunci yang tidak ditulis
tidak mengubah perilaku env/default yang sudah ada.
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
    monkeypatch.delenv("ALLOW_WRITE_COMMANDS", raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize("nilai", ["false", "False", "FALSE", "0",
                                   "no", "off"])
def test_ini_false_menutup_tulis(tmp_path, nilai):
    values = _from_ini(_ini(tmp_path,
                             f"allow_write_commands = {nilai}\n"))
    assert Settings(**values).allow_write_commands is False


@pytest.mark.parametrize("nilai", ["true", "True", "1", "yes", "on"])
def test_ini_true_membuka_tulis(tmp_path, nilai):
    values = _from_ini(_ini(tmp_path,
                             f"allow_write_commands = {nilai}\n"))
    assert Settings(**values).allow_write_commands is True


@pytest.mark.parametrize("nilai", ["flase", "disabled", "2", ""])
def test_ini_nilai_tak_dikenal_gagal_boot(tmp_path, nilai):
    values = _from_ini(_ini(tmp_path,
                             f"allow_write_commands = {nilai}\n"))
    with pytest.raises(ValidationError) as exc:
        Settings(**values)
    assert "allow_write_commands" in str(exc.value)


def test_ini_tanpa_kunci_perilaku_lama(tmp_path, monkeypatch):
    values = _from_ini(_ini(tmp_path))
    assert "allow_write_commands" not in values
    assert Settings(**values).allow_write_commands is True
    # Env tetap bekerja bila kunci tidak ditulis di config.ini.
    monkeypatch.setenv("ALLOW_WRITE_COMMANDS", "false")
    assert Settings(**values).allow_write_commands is False


def test_ini_menang_atas_env(tmp_path, monkeypatch):
    # config.ini adalah sumber kebenaran produksi: kunci yang
    # ditulis di sana tidak boleh dibuka lagi oleh env yang basi.
    monkeypatch.setenv("ALLOW_WRITE_COMMANDS", "true")
    values = _from_ini(_ini(tmp_path,
                             "allow_write_commands = false\n"))
    assert Settings(**values).allow_write_commands is False
