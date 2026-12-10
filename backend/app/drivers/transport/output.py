"""Normalisasi keluaran CLI bersama untuk transport SSH dan Telnet."""

from app.core.exceptions import DriverError

# Batas ukuran keluaran satu perintah (D14): perangkat rusak yang
# meneteskan keluaran tanpa henti tidak boleh menumpuk memori dan
# baris log tak terbatas. Keluaran sah terbesar (running-config OLT
# penuh) berorde beberapa MB; 8 juta karakter margin besar di atasnya.
# Pemotongan ditandai eksplisit supaya parser dan operator tahu
# keluarannya tidak utuh, bukan mengira perangkat menjawab segitu.
MAX_OUTPUT_CHARS = 8_000_000
TRUNCATION_MARKER = "[keluaran dipotong: melebihi batas ukuran]"


# Batas atas timeout satu perintah CLI: bacaan sah terpanjang
# adalah running-config penuh (read_timeout 300 detik); 1800
# detik adalah batas keras job worker, jadi timeout perintah di
# atasnya tidak pernah berguna dan hanya menunda kegagalan.
MAX_COMMAND_TIMEOUT_S = 1800.0


def require_timeout(value: object, label: str = "timeout") -> float:
    """Timeout perintah yang sah, atau DriverError sebelum thread jalan.

    asyncio.wait_for menerima None sebagai "tanpa batas":
    timeout_s=None dari pemanggil yang rusak membuat pembacaan
    netmiko menggantung tanpa batas transport (heartbeat job
    menahan stale-release, jadi hanya batas keras 30 menit yang
    menyelamatkannya), dan NaN/inf meledak OverflowError/
    ValueError di penjadwalan wait_for sesudah task thread
    dibuat, meninggalkan thread berjalan di sesi yang tidak
    diracuni (perintah berikutnya konkuren di koneksi yang
    sama). Timeout negatif/bool/teks bentuk yang sama.
    Validasi di sini, sebelum to_thread: sesi tidak disentuh,
    tidak diracuni, dan kegagalannya DriverError yang terisolasi
    fase pemanggil (putaran 143 D3)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DriverError(f"{label} CLI value is invalid")
    result = float(value)
    if not (0 < result <= MAX_COMMAND_TIMEOUT_S) or result != result:
        raise DriverError(f"{label} CLI value is invalid")
    return result


# Batas atas delay_factor netmiko: pengali jeda baca timing
# (pemanggil sah memakai 1.0). Di atas ini jeda per putaran baca
# tidak lagi bermakna sebagai penantian prompt dan hanya menunda
# kegagalan sampai batas wait_for luar.
MAX_PROMPT_DELAY = 60.0


def require_prompt_delay(value: object) -> float:
    """delay_factor perintah timing yang sah, atau DriverError.

    Pasangan require_timeout (putaran 152 D2): delay_factor
    NaN/negatif/teks/raksasa sebelumnya diteruskan apa adanya ke
    thread netmiko, meledak di sana sebagai galat mentah yang
    lolos wrap_command_error dan isolasi fase DriverError
    pemanggil, atau membuat pembacaan timing menunggu tanpa
    makna. Validasi sebelum thread jalan: sesi tidak disentuh
    dan tidak diracuni."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DriverError("CLI prompt delay is invalid")
    result = float(value)
    if not (0 < result <= MAX_PROMPT_DELAY) or result != result:
        raise DriverError("CLI prompt delay is invalid")
    return result


def cap_output(output: str | bytes | bytearray | None) -> str:
    """Normalisasi keluaran transport menjadi teks yang aman diparse.

    CRLF dan CR tunggal dinormalisasi ke LF: parser stanza berbasis
    \\n gagal total pada keluaran CRLF (R6), dan baris progres
    device yang memakai CR tunggal ("Collecting...\\rWriting...")
    menyembunyikan baris keduanya dari parser berbasis baris.
    None (transport tidak mengembalikan teks) menjadi string
    kosong: parser menerima str selalu, bukan meledak TypeError
    pada keluaran device yang aneh (R6-2). Bytes didekode UTF-8
    dengan penggantian karakter rusak, bentuk yang dikembalikan
    channel mentah bila transport berubah; tipe lain adalah
    kegagalan transport dan menjadi DriverError, bukan TypeError
    yang menembus isolasi fase pemanggil."""
    if output is None:
        return ""
    if isinstance(output, (bytes, bytearray)):
        output = bytes(output).decode("utf-8", errors="replace")
    if not isinstance(output, str):
        raise DriverError("CLI output is not text")
    output = output.replace("\r\n", "\n").replace("\r", "\n")
    if len(output) <= MAX_OUTPUT_CHARS:
        return output
    return output[:MAX_OUTPUT_CHARS] + "\n" + TRUNCATION_MARKER
