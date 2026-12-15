"""Satu definisi bentuk kredensial PPPoE yang bisa diterapkan.

Dipakai gerbang authorize (penyimpanan kredensial), penerapan
Mode ONU OMCI, dan validasi wan_mode TR-069. Bentuk lama tiap
pintu memakai aturannya sendiri: authorize menyimpan username
100 karakter atau password ber-spasi, lalu penerapan Mode ONU
menolaknya 422 sehingga kredensial tersimpan tidak pernah bisa
dipakai. Aturan di sini adalah aturan penerapan OMCI yang
paling ketat (token CLI tunggal): username 1-64 karakter
[A-Za-z0-9@._-], password 1-64 tanpa spasi, ';', '?', '"',
atau karakter kontrol ('?' membuka bantuan interaktif CLI
ZTE dan memotong perintah di tengah jalan; '"' membuka
string terkuotasi di parser device sehingga token terpasang
berbeda dari yang tercatat — builder OMCI menolaknya,
jadi lapisan simpan wajib menolaknya juga, putaran 299 D2)."""

import re

# Dinilai fullmatch di semua pemanggil (putaran 353 A353-1):
# match + `$` menerima newline penutup ("user\n") karena `$`
# cocok sebelum newline akhir string.
PPPOE_USER_RE = re.compile(r"^[A-Za-z0-9@._\-]{1,64}$")
PPPOE_PASS_RE = re.compile(r"^[^\s;?\"\x00-\x1f\x7f]{1,64}$")


def _has_control(value: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in value)


def _has_unencodable(value: str) -> bool:
    # Surogat tunggal lolos pola password (bukan spasi/kontrol)
    # tetapi tidak bisa dikodekan UTF-8: tanpa penolakan di sini
    # ia meledak UnicodeEncodeError di encrypt_secret saat simpan
    # atau di transport saat perintah CLI dikirim, bukan 422
    # berlabel (paritas validator SSID/WPA/teks CLI putaran 288,
    # tertinggal di keluarga token tunggal, putaran 613).
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


#: Batas field teks ACS pada validator set-params (tr069_service).
PPPOE_KEPT_MAX_LEN = 1024


def validate_pppoe_username(username) -> None:
    """Username PPPoE sah, atau ValueError berlabel."""
    if not isinstance(username, str) or not PPPOE_USER_RE.fullmatch(username):
        if isinstance(username, str) and _has_control(username):
            raise ValueError(
                "PPPoE Username must not contain control characters")
        raise ValueError("PPPoE Username is invalid")


def validate_pppoe_password(password) -> None:
    """Password PPPoE bentuk token CLI sah, atau ValueError berlabel."""
    if not isinstance(password, str) or not PPPOE_PASS_RE.fullmatch(password) \
            or _has_unencodable(password):
        if isinstance(password, str) and _has_control(password):
            raise ValueError(
                "PPPoE Password must not contain control characters")
        raise ValueError("PPPoE Password is invalid")


def validate_pppoe_credentials(username, password) -> None:
    """Pasangan kredensial PPPoE sah, atau ValueError berlabel."""
    validate_pppoe_username(username)
    validate_pppoe_password(password)


def resolve_pppoe_credentials(username, password, stored_username,
                              stored_password, *,
                              enforce_password_pattern: bool) -> tuple[str, str, bool]:
    """Pasangan efektif Mode ONU dengan pertahankan-kredensial.

    Mengembalikan (username, password, kept). kept True persis
    bila password masukan None dan password tersimpan dipakai
    (putaran 282: role User tidak melihat password tersimpan,
    jadi mengubah WAN VLAN saja tidak boleh menuntutnya
    mengetik password yang tidak ia ketahui). Username None
    memakai username tersimpan; username terisi selalu dinilai
    pola username. String kosong bukan pertahankan: itu isian
    eksplisit yang tidak sah. Password eksplisit selalu dinilai
    pola token CLI. Password dipertahankan dinilai pola yang
    sama bila enforce_password_pattern (jalur OMCI: token CLI
    tunggal memang tidak bisa mengirim bentuk lain), selain itu
    cukup terbukti bisa dikirim ACS (bukan kosong, tanpa
    karakter kontrol, dalam batas field): password warisan di
    luar pola yang sudah hidup di perangkat lewat ACS tidak
    dikunci dari perubahan VLAN saja. Tanpa password tersimpan
    yang bisa dipakai, pertahankan ditolak dan operator harus
    mengetik passwordnya.
    """
    kept = password is None
    user = stored_username if username is None else username
    validate_pppoe_username(user)
    if not kept:
        validate_pppoe_password(password)
        return user, password, False
    if not isinstance(stored_password, str) or not stored_password:
        raise ValueError(
            "PPPoE Password is required: no stored password to "
            "keep; type the password")
    if enforce_password_pattern:
        validate_pppoe_password(stored_password)
    else:
        if _has_control(stored_password):
            raise ValueError(
                "PPPoE Password must not contain control characters")
        if _has_unencodable(stored_password):
            raise ValueError("PPPoE Password is invalid")
        if len(stored_password) > PPPOE_KEPT_MAX_LEN:
            raise ValueError("PPPoE Password is invalid")
    return user, stored_password, True
