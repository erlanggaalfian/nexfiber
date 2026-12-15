"""Putaran 517: update.sh harus memulihkan service saat sinyal HUP/INT/TERM.

Insiden 2026-12-14 03:22-03:33 WIB: deploy terputus koneksi SSH di langkah
[0/5] sesudah service dihentikan; update.sh hanya memasang `trap on_error
ERR`, sinyal HUP dari SSH putus tidak menjalankan pemulihan, service tetap
mati sampai deploy diulang manual.

Tes ini mengekstrak blok trap dari update.sh (antara penanda BEGIN/END),
menjalankannya di subshell bash dengan stub systemctl/rsync/chown di PATH,
lalu mengirim sinyal hanya ke PID bash selagi ia menunggu child panjang
(`sleep 30` lewat run_step). Bukti yang dituntut: pemulihan terpanggil
(restore bila BACKUP_DONE=1, lalu systemctl start), child ikut dibunuh
(proses selesai jauh sebelum 30 detik), dan kode keluar 128+nomor sinyal.
Pada update.sh lama blok itu tidak ada, jadi tes ini gagal.
"""

import os
import re
import signal
import subprocess
import time
from pathlib import Path

import pytest

UPDATE_SH = Path(__file__).resolve().parents[2] / "update.sh"
BEGIN = "# --- BEGIN trap pemulihan update"
END = "# --- END trap pemulihan update"


def _extract_trap_block() -> str:
    text = UPDATE_SH.read_text(encoding="utf-8")
    start = text.find(BEGIN)
    end = text.find(END)
    if start == -1 or end == -1 or end <= start:
        return ""
    return text[start:end]


def _make_stubs(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("systemctl", "rsync", "chown"):
        stub = bin_dir / name
        stub.write_text(
            "#!/bin/bash\n"
            f'echo "{name} $*" >> "$LOG"\n'
            # Uji anti-rekursi: sinyal kedua di tengah pemulihan, sekali saja.
            'if [ -n "$STUB_SIGNAL" ] && [ ! -e "$LOG.signalled" ]; then\n'
            '    : > "$LOG.signalled"\n'
            '    kill -"$STUB_SIGNAL" "$PPID" 2>/dev/null || true\n'
            "fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        stub.chmod(0o755)
    return bin_dir


def _run_harness(tmp_path: Path, *, backup_done: str, mode: str,
                 sig: int | None = None, stub_signal: str = ""):
    """Jalankan blok trap di bash; kirim `sig` ke PID bash saja bila diminta.

    mode "sleep": bash menunggu child panjang lewat run_step.
    mode "err":   child gagal rc 7, jalur ERR yang harus memulihkan.
    """
    bin_dir = _make_stubs(tmp_path)
    block = tmp_path / "trap-block.sh"
    block.write_text(_extract_trap_block(), encoding="utf-8")
    app_dir = tmp_path / "app"
    backup_dir = tmp_path / "app-backup"
    app_dir.mkdir()
    backup_dir.mkdir()
    log = tmp_path / "stub.log"
    ready = tmp_path / "ready"
    body = "run_step sleep 30\necho should-not-reach\n" if mode == "sleep" \
        else "run_step bash -c 'exit 7'\necho should-not-reach\n"
    harness = tmp_path / "harness.sh"
    harness.write_text(
        "#!/bin/bash\n"
        "set -e\n"
        "RED=''; NC=''\n"
        f'APP_DIR="{app_dir}"\n'
        f'APP_BACKUP="{backup_dir}"\n'
        'APP_SYSTEM_USER="nexfiber"\n'
        f'BACKUP_DONE="{backup_done}"\n'
        f'export LOG="{log}" STUB_SIGNAL="{stub_signal}"\n'
        f'export PATH="{bin_dir}:$PATH"\n'
        f'source "{block}"\n'
        "if ! type run_step >/dev/null 2>&1; then echo no-run-step; exit 42; fi\n"
        f': > "{ready}"\n'
        + body,
        encoding="utf-8",
    )
    started = time.monotonic()
    proc = subprocess.Popen(
        ["bash", str(harness)],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        start_new_session=True,
    )
    try:
        if sig is not None:
            deadline = started + 10
            while not ready.exists():
                if proc.poll() is not None or time.monotonic() > deadline:
                    break
                time.sleep(0.02)
            if ready.exists() and proc.poll() is None:
                time.sleep(0.2)  # pastikan bash sudah masuk wait child
                os.kill(proc.pid, sig)
        out, _ = proc.communicate(timeout=15)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        pytest.fail(f"harness tidak selesai dalam 15 detik; keluaran: {out}")
    elapsed = time.monotonic() - started
    log_text = log.read_text(encoding="utf-8") if log.exists() else ""
    return proc.returncode, out, log_text, elapsed, str(app_dir), str(backup_dir)


@pytest.mark.parametrize(
    "sig,expected_rc",
    [(signal.SIGHUP, 129), (signal.SIGINT, 130), (signal.SIGTERM, 143)],
)
def test_signal_during_long_child_restores_and_starts(tmp_path, sig, expected_rc):
    rc, out, log, elapsed, app_dir, backup_dir = _run_harness(
        tmp_path, backup_done="1", mode="sleep", sig=sig)
    assert rc == expected_rc, out
    assert elapsed < 10, f"child panjang tidak dibunuh (elapsed {elapsed:.1f}s)"
    assert "should-not-reach" not in out
    # Restore kode lama dari backup, lalu start kedua service.
    assert f"rsync -a --delete" in log and f"{backup_dir}/" in log \
        and f"{app_dir}/" in log, log
    assert "systemctl start nexfiber-api nexfiber-worker" in log, log
    # Restore mendahului start.
    assert log.index("rsync") < log.index("systemctl start"), log


def test_signal_before_backup_done_starts_without_restore(tmp_path):
    rc, out, log, elapsed, _app, _backup = _run_harness(
        tmp_path, backup_done="0", mode="sleep", sig=signal.SIGTERM)
    assert rc == 143, out
    assert elapsed < 10
    assert "rsync" not in log, log  # backup belum lengkap: jangan restore
    assert "systemctl start nexfiber-api nexfiber-worker" in log, log


def test_second_signal_during_recovery_does_not_recurse(tmp_path):
    # systemctl stub mengirim TERM ke bash di tengah pemulihan HUP.
    rc, out, log, elapsed, _app, _backup = _run_harness(
        tmp_path, backup_done="1", mode="sleep", sig=signal.SIGHUP,
        stub_signal="TERM")
    assert rc == 129, out  # kode sinyal pertama yang menang
    assert elapsed < 10
    assert log.count("systemctl start") == 1, log
    assert log.count("rsync") == 1, log


def test_err_path_still_restores_and_keeps_exit_code(tmp_path):
    rc, out, log, elapsed, _app, _backup = _run_harness(
        tmp_path, backup_done="1", mode="err")
    assert rc == 7, out
    assert elapsed < 10
    assert "rsync" in log and \
        "systemctl start nexfiber-api nexfiber-worker" in log, log


def test_update_sh_wires_signals_and_long_steps():
    text = UPDATE_SH.read_text(encoding="utf-8")
    for sig in ("HUP", "INT", "TERM"):
        assert re.search(rf"trap .* {sig}\b", text), f"trap {sig} tidak ada"
    # Langkah panjang harus lewat run_step agar trap efektif selagi menunggu
    # child (bash menunda trap sampai child foreground selesai).
    for needle in ("pg_dump", "pip", "alembic", "npm"):
        assert re.search(rf"run_step[^\n]*{needle}", text), \
            f"{needle} tidak dijalankan lewat run_step"


def test_update_sh_syntax_ok():
    result = subprocess.run(["bash", "-n", str(UPDATE_SH)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
