"""Putaran 645 backend: migrasi Alembic dengan URL database ber-%.

install.sh meng-encode password database pilihan operator ke URL
config.ini (quote safe=""), jadi password berkarakter khusus seperti
``sandi@kuat!`` tersimpan sebagai ``sandi%40kuat%21``. Bentuk itu sah
dan diterima Settings (putaran 634), dan _from_ini membacanya dengan
interpolation=None (putaran 607). Tetapi alembic/env.py meneruskan
URL mentah ke config.set_main_option, yang di belakangnya
configparser berinterpolasi: setiap ``%`` bukan ``%%`` meledak
ValueError "invalid interpolation syntax" yang pesannya memuat URL
utuh termasuk password ter-encode. Akibatnya ``alembic upgrade
head`` di install.sh dan update.sh selalu gagal untuk instalasi
yang password databasenya berkarakter khusus, dan traceback-nya
menulis password itu ke log instalasi/terminal update.

Mode offline (--sql) menjalankan env.py yang sama tanpa menyambung
ke database, jadi jalur itu bisa dibuktikan di tes tanpa Postgres:
satu langkah migrasi historis yang DDL murni dipakai sebagai beban.
"""

import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
# Pasangan revisi historis tetap: DDL murni, aman mode offline, dan
# tidak ikut berubah saat head migrasi maju di putaran berikutnya.
STEP = "e2130a000076:e2130a000077"
ENCODED_PASSWORD = "sandi%40kuat%21"
PERCENT_URL = (
    f"postgresql+asyncpg://nexfiber:{ENCODED_PASSWORD}"
    "@localhost:5432/nexfiber_db")


def _alembic_offline(env_extra: dict) -> subprocess.CompletedProcess:
    # Skrip konsol alembic di samping interpreter (pola conftest):
    # import alembic dari cwd backend tertutup direktori migrasi.
    alembic_bin = os.path.join(os.path.dirname(sys.executable), "alembic")
    cmd = [alembic_bin, "upgrade", STEP, "--sql"] \
        if os.path.exists(alembic_bin) else [
            sys.executable, "-c",
            "from alembic.config import main; main()",
            "upgrade", STEP, "--sql"]
    env = dict(os.environ)
    env.pop("NEXFIBER_CONFIG", None)
    env.update(env_extra)
    return subprocess.run(cmd, cwd=BACKEND, env=env,
                          capture_output=True, text=True, timeout=120)


def test_alembic_env_accepts_percent_encoded_database_url():
    """URL sah ber-password percent-encoded tidak meledak di env.py
    dan passwordnya tidak ikut tercetak ke keluaran migrasi."""
    proc = _alembic_offline({
        "DATABASE_URL": PERCENT_URL,
        "APP_SECRET_KEY": "test-only-secret-645",
        "JWT_SECRET_KEY": "test-only-secret-645",
    })
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output[-2000:]
    # SQL langkah migrasi benar-benar terbit (env terbaca utuh).
    assert "activity_logs" in proc.stdout
    # Password tidak bocor dalam bentuk ter-encode maupun aslinya.
    assert ENCODED_PASSWORD not in output
    assert "sandi@kuat!" not in output


def test_alembic_env_accepts_percent_url_from_config_ini(tmp_path):
    """Bentuk persis install.sh: URL percent-encoded di config.ini
    yang ditunjuk NEXFIBER_CONFIG, jalur alembic upgrade produksi."""
    ini = tmp_path / "config.ini"
    ini.write_text(
        "[database]\n"
        f"url = {PERCENT_URL}\n"
        "[app]\n"
        "app_secret_key = test-only-secret-645\n"
        "jwt_secret_key = test-only-secret-645\n")
    proc = _alembic_offline({"NEXFIBER_CONFIG": str(ini)})
    output = proc.stdout + proc.stderr
    assert proc.returncode == 0, output[-2000:]
    assert "activity_logs" in proc.stdout
    assert ENCODED_PASSWORD not in output
    assert "sandi@kuat!" not in output


def test_alembic_env_plain_database_url_still_works():
    """Pin perilaku lama: URL tanpa % tetap jalan apa adanya."""
    proc = _alembic_offline({
        "DATABASE_URL":
            "postgresql+asyncpg://nexfiber:sandi@localhost:5432/nexfiber_db",
        "APP_SECRET_KEY": "test-only-secret-645",
        "JWT_SECRET_KEY": "test-only-secret-645",
    })
    assert proc.returncode == 0, (proc.stdout + proc.stderr)[-2000:]
    assert "activity_logs" in proc.stdout
