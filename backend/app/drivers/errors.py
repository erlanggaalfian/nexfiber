"""Failure-string detection (PRD 4.3): OLT CLI has no exit code, so success must be proven
from output content, never assumed from "no exception".
"""

import re

from app.core.exceptions import CommandRejectedError, DriverError


def result_error(result, fallback: str = "OLT menolak perintah") -> DriverError:
    """Galat untuk DriverResult gagal: penolakan perangkat bersifat
    deterministik (CommandRejectedError, worker tidak retry), sedangkan
    kegagalan sesaat (result.transient, mis. `write` timeout sesudah
    perintah teraplikasi) adalah DriverError biasa supaya worker
    mengulang job yang idempoten dengan backoff, bukan menutupnya
    permanen padahal percobaan berikutnya bisa berhasil."""
    message = result.message or fallback
    if getattr(result, "transient", False):
        return DriverError(message)
    return CommandRejectedError(message)


class CommandValidationError(ValueError):
    """Input pemanggil tidak sah untuk dijadikan perintah perangkat.

    Subclass ValueError supaya pemanggil lama yang menangkap ValueError dari
    pembangun perintah tetap bekerja, tetapi handler HTTP global hanya
    memetakan subclass ini (dan ValidationError Pydantic) ke 422. ValueError
    polos dari tempat lain adalah bug pemrograman: dijawab 500 dan tercatat,
    bukan disamarkan sebagai galat validasi klien.
    """


# Nilai sesudah kata kunci rahasia pada perintah/keluaran CLI (kunci WiFi,
# password PPPoE, dsb.) tidak boleh masuk log, audit, respons, atau pesan
# galat (AGENTS.md: kredensial tidak pernah masuk log). Satu definisi untuk
# driver (redaksi di titik DriverResult dibuat) dan service (redaksi daftar
# perintah sebelum keluar) — jangan buat regex kedua. Pemisah boleh spasi,
# titik dua, atau sama-dengan ("password: x", "community=x" pada keluaran
# perangkat), kata kuncinya mencakup bentuk yang benar-benar muncul pada
# perintah/keluaran ZTE (key, password, community). "psk" sengaja
# TIDAK jadi kata kunci: pada "wpa2-psk encrypt aes key <nilai>" kata
# sesudah psk adalah "encrypt", bukan rahasia; nilai rahasianya
# mengikuti "key" dan sudah tertangkap di sana.
# Nilai terkuotasi ("password \"frasa rahasia\"") diredaksi utuh, bukan
# hanya kata pertamanya; awalan tipe satu digit ("secret 5 <hash>") ikut
# dilewati supaya hash sesudahnya yang diredaksi, bukan angkanya saja.
# Bentuk JSON ("\"password\": \"x\"") ikut tertangkap: kutip penutup kata
# kunci sebelum titik dua adalah pemisah yang sah.
_SECRET_RE = re.compile(
    r"\b(keypassphrase|presharedkey|passphrase|key|password|passwd|pass|secret|community)"
    r"(?:\"?\s*[:=]\s*|\s+)(?!default\b)(?:\d+\s+)?(?:\"[^\"]*\"|'[^']*'|\S+)",
    re.I)


def redact_secrets(text: str) -> str:
    """Ganti nilai rahasia pada teks perintah/keluaran CLI dengan <REDACTED>."""
    return _SECRET_RE.sub(r"\1 <REDACTED>", text or "")


# ZTE ZXA10 CLI error fragments (case-insensitive substring match). Confirmed against
# the running-config transcripts provided for this project; extended with the vendor's
# publicly documented CLI error wording where no real transcript was available.
# "%error" / "%code" are the generic forms of the outputs actually seen in this repo:
# "%Error 20202: Invalid input detected" (fixture zte_show_interface_port_status.txt),
# "%Error 20203: Incomplete command" (zte_c320 docstring), "%Error 20206: Unrecognized
# command" and "%Code 63953-GPONRM : Flow does not exist." (zte_onu_actions docstrings),
# "%Code 62310-GPONSRV : No related information to show" (list_unconfigured parser).
# They catch error codes not listed individually below, without inventing new wording.
ZTE_ERROR_PATTERNS = [
    "invalid input",
    "unknown command",
    "incomplete command",
    "ambiguous command",
    "operation failed",
    "% there is no",
    "command rejected",
    "already exist",
    "%error",
    "%code",
]

# Confirmation prompts ZTE CLI issues for destructive commands (e.g. "no onu <id>").
# These are NOT auto-answered: send_command_timing only waits, it never sends "y"
# (the old ssh.py comment claiming otherwise was wrong). A command whose output ends
# on one of these prompts is treated as pending-confirmation, answered "n" to abort,
# and reported as a failure — never as a silent success.
CONFIRMATION_PROMPTS = ["(y/n)", "[y/n]", "continue?"]

# Penanda selesai satu perintah config untuk jalur prompt-based:
# prompt ZTE di akhir keluaran (exec "OLT#" maupun config
# "OLT(gpon-onu-mng 1/2/3:46)#") atau prompt konfirmasi yang menutup
# baris. Dipakai transport send_command_prompt supaya perintah kembali
# begitu perangkat selesai menjawab, bukan menunggu jeda sunyi tetap.
PROMPT_OR_CONFIRM_RE = (
    r"(?i)[\w.\-]+(?:\([^)]*\))?#\s*$"
    r"|\(y/n\)\s*$|\[y/n\]\s*$|continue\?\s*$")

# Penanda selesai `write`: tanda [OK] perangkat muncul sebelum prompt
# kembali; menunggu prompt saja membuat pembacaan bergantung siklus
# deteksi prompt netmiko yang di bawah beban OLT bisa lama. Flag (?i)
# harus di awal pola, jadi badannya ditulis ulang tanpa flag.
WRITE_DONE_RE = (
    r"(?i)\[OK\]|[\w.\-]+(?:\([^)]*\))?#\s*$"
    r"|\(y/n\)\s*$|\[y/n\]\s*$|continue\?\s*$")


def _phrase_on_error_line(lines: list[str], phrase: str) -> bool:
    """Frasa galat hanya dihitung pada baris berbentuk galat perangkat:
    baris diawali % (bentuk %Error/%Code/% Invalid...) yang memuat
    frasa, atau baris yang diawali frasa itu sendiri (baris mandiri
    "Unknown command"). Frasa di tengah teks bebas (deskripsi
    pelanggan "operation failed kemarin", echo perintah "description
    already exist cafe") bukan penolakan perangkat: substring polos
    menggagalkan inventaris setiap siklus sampai deskripsi diganti."""
    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith(phrase):
            return True
        if stripped.startswith("%") and phrase in stripped:
            return True
    return False


def is_error_output(output: str, patterns: list[str]) -> bool:
    """Pola berawalan % (%Error/%Code) hanya dihitung di awal baris:
    echo perintah yang memuat teks "%error" di tengah baris (nama
    pelanggan, deskripsi) bukan penolakan perangkat (D18). Pola frasa
    dijangkarkan ke baris galat dengan aturan yang sama."""
    lowered = (output or "").lower()
    lines = lowered.splitlines()
    for pattern in patterns:
        if pattern.startswith("%"):
            if any(line.lstrip().startswith(pattern) for line in lines):
                return True
        elif _phrase_on_error_line(lines, pattern):
            return True
    return False


# Penanda "target memang tidak ada di perangkat" pada keluaran error.
# Satu definisi untuk semua jalur idempotensi (driver _send_config untuk
# perintah `no ...`, service delete/replace): menghapus yang sudah tidak
# ada adalah keadaan tujuan yang tercapai, bukan kegagalan — tanpa ini
# retry sesudah kegagalan parsial berhenti selamanya pada perintah
# penghapusan pertama. Penanda diambil dari teks yang benar-benar ada
# di repo ("%Code 63953-GPONRM : Flow does not exist.",
# "%Code 62310-GPONSRV : No related information to show", pola
# "% there is no"), bukan karangan.
ABSENCE_MARKERS = (
    "there is no",
    "no related information",
    "does not exist",
    "not exist",
    "not found",
)


def is_absence_output(output: str) -> bool:
    """Keluaran perangkat menyatakan target perintah tidak ada.
    Penanda dijangkarkan ke baris galat seperti frasa galat: teks
    bebas yang memuat "not found" bukan pernyataan ketiadaan."""
    lines = (output or "").lower().splitlines()
    return any(_phrase_on_error_line(lines, p) for p in ABSENCE_MARKERS)


def has_confirmation_prompt(output: str) -> bool:
    """Prompt konfirmasi perangkat menutup barisnya ("... (y/n)"):
    teks "(y/n)" di tengah echo perintah bukan prompt (D18)."""
    for line in (output or "").lower().splitlines():
        stripped = line.rstrip()
        if any(stripped.endswith(p) for p in CONFIRMATION_PROMPTS):
            return True
    return False
