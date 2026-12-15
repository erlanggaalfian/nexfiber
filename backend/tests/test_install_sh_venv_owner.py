"""Penjaga install.sh: venv instalasi bersih harus milik user service.

Bug nyata 2026-12-15: uji install.sh dari nol di VM bersih gagal verifikasi
API HTTP 000. venv dibuat root sesudah chown direktori aplikasi, umask 027
membuat folder venv 750 root:root, service User=nexfiber tidak bisa execute
uvicorn (203/EXEC Permission denied) dan restart terus.
"""
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "install.sh"


def test_venv_di_chown_ke_user_service_sesudah_pip_install():
    text = INSTALL.read_text()
    pip_pos = text.index('venv/bin/pip" install -r')
    chown_pos = text.index('chown -R "$APP_SYSTEM_USER:$APP_SYSTEM_USER" "$APP_DIR/venv"')
    assert chown_pos > pip_pos
