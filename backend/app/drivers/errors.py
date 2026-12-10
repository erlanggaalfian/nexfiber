"""Failure-string detection (PRD 4.3): OLT CLI has no exit code, so success must be proven
from output content, never assumed from "no exception".
"""

import re

from app.core.exceptions import CommandRejectedError, DriverError


def result_error(result, fallback: str = "OLT rejected the command") -> DriverError:
    """Galat untuk DriverResult gagal: penolakan device bersifat
    deterministik (CommandRejectedError, worker tidak retry), sedangkan
    kegagalan sesaat (result.transient, mis. `write` timeout sesudah
    perintah teraplikasi) adalah DriverError biasa supaya worker
    mengulang job yang idempoten dengan backoff, bukan menutupnya
    permanen padahal percobaan berikutnya bisa berhasil."""
    message = result.message or fallback
    if getattr(result, "transient", False):
        err = DriverError(message)
        err.session_poisoned = bool(
            getattr(result, "session_poisoned", False))
        # Finalisasi zombie hasil (putaran 245): hasil lama/driver
        # lain tanpa atribut ini belum terbukti disconnect-nya
        # tuntas, jadi konservatif True.
        err.disconnect_incomplete = bool(
            getattr(result, "disconnect_incomplete", True))
        return err
    return CommandRejectedError(message)


class CommandValidationError(ValueError):
    """Input pemanggil tidak sah untuk dijadikan perintah device.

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
# perintah/keluaran ZTE (key, password, community). "psk" hanya jadi
# kata kunci berpemisah titik dua/sama-dengan (putaran 149 D1): pada
# "wpa2-psk encrypt aes key <nilai>" kata sesudah psk adalah "encrypt",
# bukan rahasia, dan nilai rahasianya mengikuti "key"; tetapi bentuk
# "PSK: <nilai>"/"psk=<nilai>" adalah nilai rahasia langsung.
# Nilai terkuotasi ("password \"frasa rahasia\"") diredaksi utuh, bukan
# hanya kata pertamanya; awalan tipe ("secret 5 <hash>") ikut dilewati
# supaya hash sesudahnya yang diredaksi, bukan angkanya saja. Awalan
# boleh berulang (putaran 149 D1): "community encrypt 7 <hash>" dan
# "key encrypt aes <nilai>" menaruh dua token awalan sebelum nilai;
# awalan satu token mengonsumsi "encrypt" lalu meredaksi token
# berikutnya ("7"/"aes") dan membocorkan nilai aslinya.
# "token" ikut kata kunci (putaran 134 D2): item generik TR-069 bisa
# menyasar path ber-Token dan teks log perangkat bisa memuat
# token=<nilai>; sensor payload terstruktur dan petunjuk scrub
# housekeeping memakai kata yang sama.
# "pin" ikut kata kunci (putaran 137 D3): sensor terstruktur sudah
# mengenal segmen PIN sejak putaran 110, tetapi teks perangkat
# ber-PIN (DevicePIN: <nilai>) lolos redaksi teks; batas kata dan
# batas segmen yang sama menjaga "ping" tidak ikut tersensor.
# Bentuk JSON ("\"password\": \"x\"") ikut tertangkap: kutip penutup kata
# kunci sebelum titik dua adalah pemisah yang sah. Bentuk repr Python
# berkutip tunggal ("'password': 'x'") dan JSON ter-escape
# ("\"password\": \"x\"") ikut tertangkap dengan pemisah yang sama
# (putaran 149 D1).
# "authkey"/"privkey"/"bearer" ikut kata kunci (putaran 149 D1):
# "authkey md5 <nilai>" dan "privkey aes 128 <nilai>" tidak punya
# batas kata sesudah auth/priv sehingga pola beralgoritme tidak
# pernah cocok, dan token sesudah skema Bearer adalah rahasia walau
# nilainya tidak memuat kata "token".
# Nilai terkuotasi tanpa kutip penutup ikut diredaksi sampai akhir
# barisnya (putaran 152 D1): keluaran perangkat bisa terpotong cap
# transport di tengah frasa terkuotasi, dan pola tertutup saja
# jatuh ke \S+ yang hanya meredaksi kata pertama ('"frasa') lalu
# membocorkan kata berikutnya. Alternatif tertutup dicoba lebih
# dulu, jadi frasa tertutup tetap berhenti di kutip penutupnya dan
# teks sesudahnya tidak ikut terhapus; alternatif tak tertutup
# berhenti di akhir baris supaya baris konfigurasi berikutnya
# tidak ikut teredaksi (frasa yang terbungkus wrap terminal tetap
# tertangkap pola tertutup yang melintasi baris baru).
_SECRET_SEP = r"(?:\\?['\"]?\s*[:=]\s*|\s+)"
# Pengisi label "name" ("community name: <nilai>") adalah
# awalan label, bukan nilai: tanpa melewatinya kata "name"
# yang teredaksi dan nilai aslinya lolos (putaran 236 D6).
# Token tipe nilai perangkat (putaran 272 D1): bentuk Huawei
# "password cipher/simple/irreversible-cipher <nilai>", label
# "password hash <nilai>", dan Cisco "secret level 15 5 <hash>"
# serta "password type 7 <nilai>" menaruh token tipe di antara
# kata kunci dan nilainya; tanpa token itu di awalan, token
# tipenya yang teredaksi dan nilai aslinya lolos utuh, kelas
# yang sama dengan awalan berulang putaran 149 D1. "encrypt"
# menjadi encrypt\w* supaya bentuk "encrypted" ikut tertangkap.
_SECRET_PREFIX_ONE = (r"(?:(?:\d+|encrypt\w*|cipher|simple"
                      r"|irreversible-cipher|hash|level|type|aes\d*|tkip"
                      r"|md5|sha\d*|des|3des|basic|bearer|digest"
                      r"|negotiate)\s+|name\s*[:=]\s*)")
_SECRET_PREFIX = _SECRET_PREFIX_ONE + "*"
_SECRET_VALUE = (r"(?:\\\"[^\"]*\\\"|\"[^\"]*\"|'[^']*'"
                 r"|\\\"[^\"\n]*|\"[^\"\n]*|'[^'\n]*|\S+)")
# Pengecualian nilai persis "default" hanya untuk kata kunci
# `key` (bentuk kata kunci perangkat "key default", bukan nilai
# rahasia): kata kunci lain (password/pass/secret/token/...)
# dengan nilai "default" adalah slot rahasia sungguhan — kata
# sandi PPPoE pelanggan bisa persis "default" — jadi redaksinya
# gagal-tertutup (putaran 233 D5).
_SECRET_TAIL = _SECRET_SEP + _SECRET_PREFIX + _SECRET_VALUE
_SECRET_TAIL_KEY = (_SECRET_SEP + r"(?!default[ \t]*(?:\r?\n|$))"
                    + _SECRET_PREFIX + _SECRET_VALUE)
# Bentuk menempel huruf kecil (putaran 188 D3): "apikey=",
# "secretkey:", "privatekey=" tidak punya batas kata maupun
# batas CamelCase di depan kata kuncinya, jadi pola kata kunci
# polos dan pola menempel CamelCase sama-sama melewatkannya
# walau bentuk JSON/log semacam itu lazim pada teks bebas
# perangkat dan fault ACS. Nama panjangnya eksplisit supaya
# kata sah berakhiran "key" tanpa batas ("monkey") tetap
# tidak ikut tersensor.
# Akhiran kata kunci (putaran 236 D6): bentuk berlabel
# "password-hash:", "password2:", "token-id=" menempelkan
# akhiran sesudah kata kunci sehingga pemisah [:=]/spasi
# tidak pernah cocok dan nilainya lolos. Akhiran dibatasi
# segmen [-_]kata, digit, atau id/hash menempel; pemisah
# sesudahnya tetap wajib, jadi prosa tanpa nilai tidak
# berubah perilakunya dari pola lama.
_SECRET_SUFFIX = r"(?:[-_][a-z0-9]+|\d+|id|hash)?"
_SECRET_RE = re.compile(
    r"\b(keypassphrase|presharedkey|passphrase|apikey|accesskey|privatekey|encryptionkey|signingkey|masterkey|sessionkey|secretkey|clientsecret|passcode|pin-code|pincode|authkey|privkey|bearer|token|password|passwd|pass|secret|community|pin|authorization)"
    + _SECRET_SUFFIX + _SECRET_TAIL,
    re.I)
_SECRET_KEY_RE = re.compile(r"\b(key)" + _SECRET_TAIL_KEY, re.I)
# credential/pwd/otp hanya berpemisah [:=] atau spasi sebelum
# digit (putaran 188 D3): ketiganya kata pendek/umum yang
# bentuk spasi polosnya ("pwd" perintah shell, "credentials
# expired" prosa) bukan penanda nilai rahasia, sedangkan
# "pwd=<nilai>"/"otp: <nilai>"/"otp 123456" adalah.
_SECRET_CRED_RE = re.compile(
    r"\b(credentials?|pwd|otp)(?:\\?['\"]?\s*[:=]\s*|\s+(?=\d))"
    + _SECRET_VALUE, re.I)
# PSK bentuk spasi ("wpa psk <nilai>") dan token sesi bentuk
# "session=<nilai>" (putaran 179 D9): pemisah spasi untuk psk
# karena bentuk generik perangkat/ACS tidak memakai titik dua;
# session dibatasi pemisah [:=] supaya frasa biasa "session
# timeout" tidak ikut tersensor.
# PSK berawalan tipe dan berlabel akhiran (putaran 272 D3):
# bentuk lama hanya menolak token awalan lewat lookahead
# (encrypt/aes/tkip/wpa) dan tidak mengenal akhiran segmen,
# sehingga "psk cipher <nilai>" meredaksi kata "cipher" dan
# membocorkan nilainya, dan "psk_value=<nilai>" lolos utuh.
# Awalan kini dikonsumsi seperti pola utama, ditambah token
# "key" supaya "wpa2-psk encrypt aes key <nilai>" tetap
# meredaksi nilainya, bukan kata "key"-nya; akhiran segmen
# yang sama dengan pola utama menutup bentuk berlabel.
# Pemisah dan awalan ditangkap sebagai grup 2 dan dipertahankan
# pada hasil: bentuk lama membiarkan "encrypt aes key" tampil
# (nilai diredaksi pola key), dan perintah teredaksi yang
# kehilangan token tipenya lebih sulit dibaca operator.
_SECRET_PSK_RE = re.compile(
    r"\b(psk)" + _SECRET_SUFFIX
    + r"((?:\\?['\"]?\s*[:=]\s*|\s+)"
    + r"(?:key\s+|" + _SECRET_PREFIX_ONE + r")*)"
    + _SECRET_VALUE, re.I)
_SECRET_SESSION_RE = re.compile(
    r"\b(session)(?:[-_ ]?id)?(?:\\?['\"]?\s*[:=]\s*)" + _SECRET_VALUE, re.I)
# Header Cookie/Set-Cookie: seluruh nilai sesudah titik dua
# adalah rahasia (pasangan nama=nilai berurutan dipisah titik
# koma), jadi diredaksi sampai akhir baris, bukan token pertama.
_SECRET_COOKIE_RE = re.compile(
    r"\b(cookie|set-cookie)(\s*[:=]\s*)[^\n]*", re.I)
# Header Authorization bentuk tak terkuotasi (putaran 260 D1):
# skema Digest menaruh kredensial setara kata sandi sesudah
# token pertama (`Digest username="u", response="..."`), jadi
# pola kata kunci polos yang hanya mengganti satu token
# membocorkan response/nonce-nya. Seluruh nilai header sampai
# akhir baris adalah rahasia, sama seperti Cookie. Nilai
# terkuotasi (bentuk JSON `"authorization": "Bearer x"`)
# dikecualikan dari pola ini supaya pola kata kunci tetap
# meredaksi nilai terkuotasinya secara tepat tanpa menghapus
# sisa baris JSON sesudahnya.
_SECRET_AUTH_HEADER_RE = re.compile(
    r"\b(authorization)(\s*[:=]\s*)(?![\"'])[^\n]*", re.I)

# Baris trap `snmp-server host <host> [opsi] <community>` menaruh
# community sebagai token terakhir tanpa kata kunci apa pun:
# pola kata kunci di atas tidak pernah menangkapnya. Token
# terakhir sesudah host dan opsi yang dikenal adalah community
# (putaran 122). Opsi `inform` tunggal dan `vrf <nama>` ikut
# dikenal (putaran 254 D2): tanpa keduanya kata opsi itu sendiri
# yang teredaksi sebagai community dan community aslinya lolos.
_SNMP_HOST_RE = re.compile(
    r"(?im)^(snmp-server[ \t]+host[ \t]+\S+"
    r"(?:[ \t]+(?:version|port|udp-port|timeout|retries|retry|vrf)[ \t]+\S+"
    r"|[ \t]+(?:trap|traps|inform|informs|trapcomm|auth|noauth|priv))*[ \t]+)(\S+)")

# Segmen kata kunci pendek sesudah underscore atau pada batas
# run huruf besar (wifi_key, WEPKey, app_secret): \b gagal di
# sana karena _ dan huruf besar adalah karakter kata. Batas
# huruf kecil sengaja tidak dipakai untuk kata pendek supaya
# "monkey"/"bypass" tidak ikut tersensor (putaran 122).
_SECRET_SEGMENT_RE = re.compile(
    r"(?:(?<=_)|(?-i:(?<=[A-Z])(?=[A-Z][a-z])))"
    r"(key|secret|community|pass|token|pin)"
    + _SECRET_TAIL,
    re.I)

# Nama parameter TR-069 menempelkan kata kunci rahasia sesudah kata
# lain tanpa batas kata (ConnectionRequestPassword,
# WPAKeyPassphrase): \b di atas tidak pernah cocok di sana,
# sehingga teks bebas yang memuat nama parameter beserta nilainya
# (detail fault ACS, teks log aktivitas) lolos dari redaksi teks
# walau sensor payload struktural menangkap kuncinya. Alternatif
# menempel ini dibatasi kata kunci panjang pada batas CamelCase
# (huruf kecil ke besar, atau run huruf besar ke kata berawalan
# besar) supaya kata sah seperti "bypass" tidak ikut tersensor
# (putaran 122).
_SECRET_GLUED_RE = re.compile(
    r"(?:(?-i:(?<=[a-z])|(?<=[A-Z])(?=[A-Z][a-z]))|(?<=_))"
    r"(keypassphrase|presharedkey|passphrase|password|passwd|token|pin)"
    + _SECRET_TAIL,
    re.I)

# Bentuk rahasia beralgoritme (putaran 124): nilai rahasia tidak
# langsung mengikuti kata kuncinya, melainkan sesudah token
# algoritme — `snmp-server user <n> <g> v3 auth sha <nilai> priv
# aes <nilai>`, `ntp authentication-key 1 md5 <nilai>`, dan
# `key-string 7 <nilai>` pada key-chain. Pola kata kunci di atas
# tidak menangkap ketiganya: "auth"/"priv" bukan kata kunci,
# "authentication-key" berakhir token "1"/"md5" yang teredaksi
# alih-alih nilainya, dan "key-string" tidak punya pemisah sah
# sesudah "key". Bentuk-bentuk ini muncul pada teks konfigurasi
# perangkat yang mengalir ke raw_command/raw_output/log aktivitas
# (konfigurasi di luar Nexfiber ikut terbaca), jadi redaksi teks
# wajib menutupnya sama seperti bentuk kata kunci polos.
# Ukuran kunci sesudah algoritme ("priv aes 128 <nilai>") adalah
# awalan, bukan nilai: tanpa melewatinya "128" teredaksi sebagai
# nilai dan kunci aslinya lolos (putaran 149 D1).
_SECRET_ALGO_RE = re.compile(
    r"\b(auth|priv)(\s+(?:md5|sha\d*|des|3des|aes\d*)(?:\s+\d+)?\s+)"
    + _SECRET_VALUE, re.I)
_SECRET_AUTHKEY_RE = re.compile(
    r"\b(authentication-key)((?:\s+\d+)?(?:\s+(?:md5|sha\d*))?\s+)"
    + _SECRET_VALUE, re.I)
_SECRET_KEYSTRING_RE = re.compile(
    r"\b(key-string)((?:\s+\d+)?\s+)" + _SECRET_VALUE, re.I)
# Bentuk SNMPv3 Huawei (putaran 272 D4): nilai privasi mengikuti
# token mode, bukan kata kunci rahasia — "snmp-agent usm-user v3
# <u> <g> privacy-mode aes256 cipher <nilai>" tidak memuat kata
# kunci mana pun sehingga nilai privasinya lolos utuh, kelas
# yang sama dengan bentuk beralgoritme di atas. Pasangannya
# "auth-password cipher <nilai>"/"privacy-password cipher
# <nilai>" sudah tertutup kata kunci password berawalan cipher.
_SECRET_PRIVACYMODE_RE = re.compile(
    r"\b(privacy-mode)(\s+(?:aes\d*|des|3des)(?:\s+cipher)?\s+)"
    + _SECRET_VALUE, re.I)

# Kredensial tertanam di URL (http://pengguna:sandi@host) tidak
# memuat kata kunci apa pun, jadi pola kata kunci di atas tidak
# pernah menangkapnya. Profil TR-069 Nexfiber menolak URL
# berkredensial saat disimpan, tetapi baris warisan/impor dan
# keluaran perangkat yang menggemakan URL semacam itu tetap
# mengalir ke raw_command/raw_output/log aktivitas: redaksi ini
# adalah pertahanan terakhirnya, sama seperti redaksi jalur baca
# redact_job untuk hasil lama. Nama pengguna dipertahankan
# (bukan rahasia), hanya sandinya yang diganti. URL tanpa sandi
# (http://host:7547/, http://pengguna@host) tidak tersentuh:
# pola menuntut titik dua sandi sebelum @.
# Sandi ber-@ (putaran 272 D2): userinfo URL berakhir pada @
# TERAKHIR sebelum "/" atau spasi, jadi bagian sandi dibuat
# greedy sampai @ terakhir; bentuk lama berhenti di @ pertama
# dan membocorkan ekor sandi sesudahnya ("p@ss" menjadi
# "<REDACTED>@ss"). Bagian sandi tetap tidak boleh melintasi
# "/" atau spasi, jadi port dan path tidak ikut tertelan.
_URL_USERINFO_RE = re.compile(r"(://[^/\s:@]+):[^/\s]+@")


def _redact_wrap_fragments(text: str) -> str:
    """Redaksi fragmen wrap terminal sesudah nilai teredaksi.

    Nilai rahasia tanpa kutip yang terbungkus lebar terminal
    terpotong di akhir baris: pola kata kunci meredaksi token
    pertamanya, fragmen lanjutannya tampil sebagai baris token
    tunggal berikutnya (putaran 179 D9; kelas wrap yang sama
    dengan _stanza_body_wrap_suspect). Baris token tunggal
    tepat sesudah baris berakhir <REDACTED> adalah fragmen
    nilai itu; meredaksinya paling buruk mengorbankan satu
    token kosmetik (mis. "exit") pada teks yang sudah memuat
    rahasia teredaksi. Fragmen 1-2 karakter ikut diredaksi
    (putaran 254 D3): ekor nilai rahasia yang terbungkus bisa
    sesingkat itu, dan batas 3 karakter lama membocorkannya."""
    lines = text.split("\n")
    for i in range(len(lines) - 1):
        if lines[i].rstrip().endswith("<REDACTED>")\
                and re.fullmatch(r"[ \t]*\S+[ \t]*", lines[i + 1]):
            indent = lines[i + 1][:len(lines[i + 1]) - len(lines[i + 1].lstrip())]
            lines[i + 1] = f"{indent}<REDACTED>"
    return "\n".join(lines)


def redact_secrets(text: str) -> str:
    """Ganti nilai rahasia pada teks perintah/keluaran CLI dengan <REDACTED>."""
    # Pola beralgoritme jalan lebih dulu: pola generik menangkap
    # "key 1 md5" pada authentication-key dan meredaksi token
    # algoritmenya, menyisakan nilai rahasia sesudahnya.
    out = _SECRET_ALGO_RE.sub(r"\1\2<REDACTED>", text or "")
    out = _SECRET_AUTHKEY_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_KEYSTRING_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_PRIVACYMODE_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_COOKIE_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_AUTH_HEADER_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_PSK_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_SESSION_RE.sub(r"\1=<REDACTED>", out)
    out = _SECRET_CRED_RE.sub(r"\1 <REDACTED>", out)
    out = _SECRET_RE.sub(r"\1 <REDACTED>", out)
    out = _SECRET_KEY_RE.sub(r"\1 <REDACTED>", out)
    out = _SECRET_GLUED_RE.sub(r"\1 <REDACTED>", out)
    out = _SECRET_SEGMENT_RE.sub(r"\1 <REDACTED>", out)
    out = _SNMP_HOST_RE.sub(r"\1<REDACTED>", out)
    out = _URL_USERINFO_RE.sub(r"\1:<REDACTED>@", out)
    return _redact_wrap_fragments(out)


def redacted_error_text(value, limit: int = 300) -> str:
    """Teks galat untuk disimpan di hasil job/last_error: redaksi
    dulu, baru potong (putaran 155 D2).

    Field *_error hasil job (inventory_error dan kawan-kawannya)
    keluar lewat JobOut tanpa melewati redaksi jalur baca
    redact_job, jadi pesan galat yang membawa nilai rahasia dari
    keluaran device harus teredaksi di titik simpan. Urutan
    potong-sebelum-redaksi dilarang: potongan bisa memutus frasa
    terkuotasi sebelum pola redaksi sempat mengenalinya
    (pola _bounded_raw, putaran 140 D4)."""
    return redact_secrets(str(value))[:limit]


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
# Terminator pembacaan prompt netmiko dicari pada buffer yang
# DIAWALI echo perintah (command_echo_read): pola polos
# "[\w.\-]+#\s*$" cocok dengan echo perintah sah yang berakhir "#"
# atau "(y/n)" (nama/SSID pelanggan) sebelum perangkat menjawab,
# sehingga pembacaan kembali pada echo-nya sendiri dan keluaran
# perintah berikutnya bergeser satu. Prompt sah selalu mengawali
# barisnya (awal buffer atau sesudah baris baru) dan prompt
# konfirmasi perangkat selalu datang sesudah echo, jadi alternatif
# konfirmasi wajib didahului baris baru (putaran 86 D2).
PROMPT_OR_CONFIRM_RE = (
    r"(?i)(?:^|\n)[\w.\-]+(?:\([^)]*\))?#\s*$"
    r"|\n[^\n]*\(y/n\)\s*$|\n[^\n]*\[y/n\]\s*$|\n[^\n]*continue\?\s*$")

# Penanda selesai `write`: tanda [OK] perangkat muncul sebelum prompt
# kembali; menunggu prompt saja membuat pembacaan bergantung siklus
# deteksi prompt netmiko yang di bawah beban OLT bisa lama. Flag (?i)
# harus di awal pola, jadi badannya ditulis ulang tanpa flag.
WRITE_DONE_RE = (
    r"(?i)\[OK\]|(?:^|\n)[\w.\-]+(?:\([^)]*\))?#\s*$"
    r"|\n[^\n]*\(y/n\)\s*$|\n[^\n]*\[y/n\]\s*$|\n[^\n]*continue\?\s*$")


def _phrase_on_error_line(lines: list[str], phrase: str) -> bool:
    """Frasa galat hanya dihitung pada baris berbentuk galat device:
    baris diawali % (bentuk %Error/%Code/% Invalid...) yang memuat
    frasa, atau baris yang diawali frasa itu sendiri (baris mandiri
    "Unknown command"). Frasa di tengah teks bebas (deskripsi
    pelanggan "operation failed kemarin", echo perintah "description
    already exist cafe") bukan penolakan device: substring polos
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
    pelanggan, deskripsi) bukan penolakan device (D18). Pola frasa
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
    """Keluaran device menyatakan target perintah tidak ada.
    Penanda dijangkarkan ke baris galat seperti frasa galat: teks
    bebas yang memuat "not found" bukan pernyataan ketiadaan."""
    lines = (output or "").lower().splitlines()
    return any(_phrase_on_error_line(lines, p) for p in ABSENCE_MARKERS)


def is_write_busy_output(output: str) -> bool:
    """Device menolak `write` karena penulisan konfigurasi lain
    masih berjalan: "%Code 30: Writing is on, please wait for a
    moment" (terbukti produksi TGR 2026-12-07, job 145411).

    Ini keadaan sibuk sesaat, bukan penolakan deterministik:
    penulisan yang sedang berjalan selesai sesudahnya dan `write`
    berikutnya diterima. Mengklasifikasikannya "ditolak" membuat
    job gagal permanen (CommandRejectedError) padahal percobaan
    berikutnya bisa sukses — write percobaan sebelumnya yang
    kehabisan batas baca di sisi klien tetap berjalan di device
    dan memicu jawaban sibuk ini pada percobaan berikutnya.
    Penanda dijangkarkan ke baris galat seperti frasa lain: frasa
    yang sama di teks bebas bukan pernyataan sibuk device."""
    lines = (output or "").lower().splitlines()
    return _phrase_on_error_line(lines, "writing is on")


def has_confirmation_prompt(output: str) -> bool:
    """Prompt konfirmasi device menutup barisnya ("... (y/n)"):
    teks "(y/n)" di tengah echo perintah bukan prompt (D18)."""
    for line in (output or "").lower().splitlines():
        stripped = line.rstrip()
        if any(stripped.endswith(p) for p in CONFIRMATION_PROMPTS):
            return True
    return False
