"""Failure-string detection (PRD 4.3): OLT CLI has no exit code, so success must be proven
from output content, never assumed from "no exception".
"""

import re
from functools import lru_cache

from app.core.exceptions import CommandRejectedError, DriverError, db_safe_text


def result_error(result, fallback: str = "OLT rejected the command") -> DriverError:
    """Galat untuk DriverResult gagal: penolakan device bersifat
    deterministik (CommandRejectedError, worker tidak retry), sedangkan
    kegagalan sesaat (result.transient, mis. `write` timeout sesudah
    perintah teraplikasi) adalah DriverError biasa supaya worker
    mengulang job yang idempoten dengan backoff, bukan menutupnya
    permanen padahal percobaan berikutnya bisa berhasil."""
    message = result.message or fallback
    err = (DriverError(message) if getattr(result, "transient", False)
           else CommandRejectedError(message))
    # Sinyal sesi teracuni diteruskan pada kedua cabang (putaran
    # 461): penolakan deterministik bisa tetap ber-sesi teracuni
    # bila exit penutup _leave_config sesudahnya timeout, dan
    # worker menilai cap zombie dari sinyal galat ini. Cabang
    # penolakan yang membuangnya membiarkan job tulis berikutnya
    # membuka sesi config kedua selagi thread zombie masih hidup.
    err.session_poisoned = bool(
        getattr(result, "session_poisoned", False))
    # Finalisasi zombie hasil (putaran 245): hasil lama/driver
    # lain tanpa atribut ini belum terbukti disconnect-nya
    # tuntas, jadi konservatif True.
    err.disconnect_incomplete = bool(
        getattr(result, "disconnect_incomplete", True))
    return err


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
# Kopula prosa di antara kata kunci dan nilai ("password is
# <nilai>", "password adalah <nilai>", putaran 330 D1;
# was/ialah/menjadi dan frasa set to menyusul putaran 336
# D336-2, sisa tercatat 333): teks bebas perangkat/deskripsi/
# log berbentuk kalimat sebelumnya meredaksi kopulanya dan
# membocorkan nilainya utuh. Kopula wajib diikuti spasi (atau
# [:=] lalu spasi) supaya kata berawalan sama ("island",
# "wasteland") tetap nilai, bukan awalan. Satu definisi untuk
# awalan pola utama dan pola label/session/credential di
# bawah, yang tidak memakai awalan itu. Frasa majemuk
# has/have been set/changed to, changed to, dan is/was now
# menyusul putaran 339 D339-1 (sisa tercatat 336): bentuk
# itu sebelumnya teredaksi sebagian ("password <REDACTED>
# been set to <nilai>") dan nilai aslinya lolos utuh.
# Alternatif terpanjang didahulukan supaya awalan pendek
# (is/was) tidak memakan sebagian frasa majemuk.
_SECRET_COPULA = (
    r"(?:(?:has|have|had)\s+been\s+(?:set|changed|updated)"
    r"\s+to(?:\s*[:=])?\s+"
    r"|(?:changed|updated|reset|set)\s+to(?:\s*[:=])?\s+"
    r"|(?:is|was)\s+now(?:\s*[:=])?\s+"
    r"|(?:is|was|ialah|adalah|menjadi)(?:\s*[:=])?\s+)")
# Label pengisi "value"/"string" di antara kata kunci dan
# nilainya ("token value: <nilai>", "password value is
# <nilai>", putaran 342 D342-1): tanpa melewatinya kata
# "value" yang teredaksi dan nilai aslinya lolos utuh, kelas
# yang sama dengan pengisi label "name" putaran 236 D6.
# Pengisi wajib diikuti pemisah [:=] atau kopula supaya prosa
# "password value must be changed" dan "duplicate key value
# violates" tidak kehilangan kata sesudah "value". Satu
# definisi untuk awalan pola utama dan pola
# credential/session di bawah. Kutip penutup label majemuk
# sebelum [:=] adalah pemisah yang sama sahnya dengan bentuk
# satu kata _SECRET_SEP (putaran 440 D1): label JSON ber-spasi
# ("secret key": "<nilai>", "community string": "<nilai>")
# sebelumnya membuat token kedua labelnya yang teredaksi dan
# nilai aslinya lolos utuh, padahal bentuk tanpa kutipnya
# teredaksi. Satu definisi pemisah pengisi untuk value/string
# dan code/number di bawah.
_SECRET_FILLER_SEP = (
    r"(?:\\?['\"]?\s*[:=]\s*|\s+(?=" + _SECRET_COPULA + r"))")
# Pengisi "text" pasangan value/string (putaran 515 D1):
# "password text: <nilai>" sebelumnya meredaksi kata "text"
# dan membocorkan nilainya, kelas yang sama persis.
_SECRET_VALUE_FILLER = r"(?:value|string|text)" + _SECRET_FILLER_SEP
# Label pengisi "code"/"number" di antara kata kunci dan
# nilainya ("password code: <nilai>", "pin number is
# <nilai>", putaran 396 D1): tanpa melewatinya kata
# "code"/"number" yang teredaksi dan nilai aslinya lolos
# utuh, kelas yang sama dengan pengisi value/string di atas.
# Pengisi wajib diikuti pemisah [:=] atau kopula dengan alasan
# yang sama; bentuk majemuk ber-spasi polosnya (pin code,
# pass code) adalah kata kunci majemuk di _SECRET_RE.
_SECRET_CODE_FILLER = r"(?:code|number)" + _SECRET_FILLER_SEP
# Label pengisi "confirmation"/"confirm"/"answer" di antara
# kata kunci dan nilainya ("password confirmation: <nilai>",
# "secret answer is <nilai>", putaran 449 D1): tanpa
# melewatinya kata pengisinya yang teredaksi dan nilai
# aslinya lolos utuh, kelas yang sama dengan pengisi
# value/string dan code/number di atas. Pengisi wajib
# diikuti pemisah [:=] atau kopula dengan alasan yang sama,
# jadi prosa "password confirmation must match" tidak
# kehilangan kata sesudah pengisinya.
_SECRET_CONFIRM_FILLER = (
    r"(?:confirmation|confirm|answer)" + _SECRET_FILLER_SEP)
# Frasa pemilik di antara kata kunci dan nilainya
# ("password for admin is <nilai>", "password of the admin:
# <nilai>", putaran 449 D1): tanpa melewatinya kata "for"
# yang teredaksi dan nilai aslinya lolos utuh, kelas yang
# sama dengan kopula prosa di atas. Nama pemilik satu token
# dan wajib ditutup pemisah [:=] atau kopula "is", jadi
# prosa "password for admin must be changed" tidak
# kehilangan kata sesudah nama pemiliknya.
_SECRET_OWNER_PHRASE = (
    r"(?:for|of)\s+(?:the\s+|user\s+)?[a-z0-9_.\-]+"
    r"(?:\s*[:=]\s*|\s+is\s+)")
# Label pemilik polos di antara kata kunci dan nilainya
# ("password pelanggan: <nilai>", "kata sandi pelanggan wifi:
# <nilai>", putaran 580 D1, sisa tercatat 577): token awalan
# lama hanya mengenal wifi/wlan, jadi label pemilik lain yang
# teredaksi dan nilai aslinya lolos utuh. Daftarnya pemilik
# yang lazim pada teks perangkat/operator Indonesia dan
# Inggris, satu atau dua token (wifi/wlan ikut supaya bentuk
# dua tokennya tertutup dua arah). Label hanya dikonsumsi
# bila ditutup pemisah [:=] atau kopula (pemisah pengisi
# value/string di atas), jadi prosa "password pelanggan harus
# diganti" tidak kehilangan kata sesudah label pemiliknya
# melebihi perilaku lama. Satu definisi untuk awalan pola
# utama/key/psk dan pola credential/session di bawah.
_SECRET_OWNER_LABEL = (
    r"(?:pelanggan|customer|user|admin|onu|pppoe|acs|modem"
    r"|router|device|olt|account|login|baru|lama|wifi|wlan)"
    r"(?:\s+(?:pelanggan|customer|user|admin|onu|pppoe|acs"
    r"|modem|router|device|olt|account|login|baru|lama|wifi"
    r"|wlan))?" + _SECRET_FILLER_SEP)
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
# Label rahasia majemuk sebagai awalan (putaran 281 D1): bentuk
# "password-auth auth-password <nilai>" menaruh label nilai
# majemuk di antara kata kunci dan nilainya; tanpa label itu di
# awalan, labelnya yang teredaksi dan nilai aslinya lolos utuh,
# kelas yang sama dengan token tipe nilai di atas. Token label
# wajib memuat pemisah [-_] dan segmen kata kunci rahasia,
# supaya kata nilai biasa tidak ikut teronsumsi.
_SECRET_LABEL_TOKEN = (
    r"(?:(?:[a-z0-9]+[-_])+(?:password|passwd|secret|token"
    r"|community|key|passphrase|psk|checkcode|authcode)"
    r"(?:[-_][a-z0-9]+)*"
    r"|(?:password|passwd|secret|token|community|key|passphrase"
    r"|psk|checkcode|authcode)(?:[-_][a-z0-9]+)+)\s+")
# Token salt ikut awalan (436 D1): "password salt <nilai>"
# sebelumnya meredaksi kata "salt" dan membocorkan nilainya,
# kelas yang sama dengan hash/digest di daftar token ini.
# Pemisah sesudah token tipe/mode/algoritme (putaran 436 D1):
# token itu hanya dikonsumsi bila diikuti spasi, jadi bentuk
# label "password hash: <nilai>" meredaksi kata "hash:" dan
# membocorkan nilainya, padahal bentuk ber-spasi dan menempel
# "password_hash:" sama-sama teredaksi. Cabang [:=] didahulukan
# supaya "hash : <nilai>" tidak berhenti pada nilai ":".
# Kutip penutup label majemuk ikut pemisah token tipe
# (440 D1, pasangan _SECRET_FILLER_SEP): "password hash":
# "<nilai>" adalah label yang sama dengan password hash:.
_SECRET_LABEL_SEP = r"(?:\\?['\"]?\s*[:=]\s*|\s+)"
# Label kata kunci rahasia polos kedua (putaran 524 D1):
# "secret password <nilai>", "token password <nilai>",
# "community secret <nilai>" menaruh kata kunci rahasia lain
# sebagai label nilai di antara kata kunci pertama dan
# nilainya. Awalan lama hanya mengenal label key/token/
# passphrase, label majemuk ber-[-_] (_SECRET_LABEL_TOKEN),
# dan pengulangan kata kunci yang sama persis (putaran
# 281/342/521), jadi kata kunci kedua dikonsumsi sebagai
# nilai pola pertama dan nilai aslinya lolos utuh. Daftarnya
# cermin kata kunci _SECRET_RE di luar yang sudah jadi
# awalan (key/token/passphrase/bearer); pemisah sesudahnya
# wajib dan nilai sesudah pemisah itu wajib ada, jadi kata
# kunci kedua sebagai nilai terakhir ("password secret" di
# akhir baris fixture running-config) tetap teredaksi lewat
# pola mundur, sama seperti token tipe di bawah. Satu
# definisi untuk awalan pola utama/psk dan pola
# credential/session yang tidak memakai awalan itu
# ("otp: password <nilai>" kelas yang sama).
# Bentuk berstrip/underscore pass-phrase/pass_phrase ikut
# label majemuknya (putaran 549 D1): sintaks WLAN Huawei
# "security wpa2 psk pass-phrase <nilai> aes" menaruh label
# itu di antara psk dan kunci WiFi, dan bentuk ber-spasi
# saja membuat token labelnya dikonsumsi sebagai nilai psk
# sehingga kunci aslinya lolos utuh.
_SECRET_KEYWORD_LABEL = (
    r"(?:kata(?:\s+|[-_])sandi|katasandi|sandi"
    r"|security\s+answer|check\s+code|auth\s+code"
    r"|pin\s+code|pass\s+code|pass(?:[-_]|\s+)phrase|keypassphrase"
    r"|presharedkey|preshared|wepkey|apikey|accesskey"
    r"|privatekey|encryptionkey|signingkey|masterkey"
    r"|sessionkey|secretkey|clientsecret|passcode|pincode"
    r"|authkey|privkey|password|passwd|secret|community"
    r"|authorization|checkcode|authcode|credentials?"
    r"|psk|pin|pass)" + _SECRET_LABEL_SEP)
# Token tipe/enkoding ascii/hex/plaintext/cleartext/
# clear-text/plain-text/unencrypted/base64 dan label
# passphrase menyusul putaran 521 D1: bentuk Cisco
# "wpa-psk ascii 0 <kunci>", Huawei "pre-shared-key ascii
# cipher <kunci>", dan "psk passphrase <nilai>" sebelumnya
# meredaksi token tipenya dan membocorkan nilai aslinya,
# kelas yang sama dengan cipher/simple putaran 272 D1.
# Token tipe sebagai nilai terakhir tetap teredaksi:
# awalan wajib diikuti pemisah dan nilai sesudahnya, jadi
# pola mundur memperlakukannya sebagai nilai.
_SECRET_PREFIX_ONE = (r"(?:(?:\d+|encrypt\w*|cipher|simple"
                      r"|irreversible-cipher|hash|salt|level|type|aes\d*|tkip"
                      r"|md5|sha\d*|des|3des|basic|bearer|digest"
                      r"|ascii|hex|plaintext|cleartext|clear-text"
                      r"|plain-text|unencrypted|base64|pass[-_]?phrase"
                      # Label pemilik wifi/wlan di antara kata
                      # kunci dan nilai ("kata sandi wifi:
                      # <nilai>", "password wifi <nilai>",
                      # putaran 577 D1): tanpa token ini kata
                      # "wifi" yang teredaksi dan kunci aslinya
                      # lolos, kelas token tipe di atas.
                      r"|wifi|wlan"
                      # Mode baca/tulis Huawei di antara kata
                      # kunci dan nilai (`snmp-agent community
                      # read <nilai>`, putaran 311 D1): tanpa
                      # token ini kata modenya yang teredaksi
                      # dan community aslinya lolos.
                      r"|negotiate|read|write)" + _SECRET_LABEL_SEP
                      + r"|name\\?['\"]?\s*[:=]\s*|"
                      # Label pengisi key/token (342 D342-1):
                      # "secret key: <nilai>" dan "Bearer token
                      # <nilai>" menaruh label nilai kedua di
                      # antara kata kunci dan nilainya; tanpa
                      # token ini labelnya yang teredaksi dan
                      # nilai aslinya lolos utuh.
                      r"(?:key|token)(?:\\?['\"]?\s*[:=]\s*|\s+)|"
                      + _SECRET_KEYWORD_LABEL + r"|"
                      + _SECRET_VALUE_FILLER + r"|"
                      + _SECRET_CODE_FILLER + r"|"
                      + _SECRET_CONFIRM_FILLER + r"|"
                      + _SECRET_OWNER_LABEL + r"|"
                      + _SECRET_OWNER_PHRASE + r"|"
                      + _SECRET_COPULA + r"|"
                      + _SECRET_LABEL_TOKEN + r")")
_SECRET_PREFIX = _SECRET_PREFIX_ONE + "*"
_SECRET_VALUE = (r"(?:\\\"[^\"]*\\\"|\"[^\"]*\"|'[^']*'"
                 r"|\\\"[^\"\n]*|\"[^\"\n]*|'[^'\n]*|\S+)")
# Pengecualian nilai persis "default" hanya untuk kata kunci
# `key` (bentuk kata kunci perangkat "key default", bukan nilai
# rahasia): kata kunci lain (password/pass/secret/token/...)
# dengan nilai "default" adalah slot rahasia sungguhan — kata
# sandi PPPoE pelanggan bisa persis "default" — jadi redaksinya
# gagal-tertutup (putaran 233 D5).
# Pengulangan kata kunci yang sama persis ikut awalan (putaran
# 281 D1): "password password <nilai>" adalah label berantai,
# bukan nilai "password" diikuti token lain. Backreference \1
# adalah kata kunci grup 1 pola pemakai tail ini. Nilai yang
# persis kata kuncinya di akhir baris tetap teredaksi: pola
# mundur (backtrack) dari awalan pengulangan bila tidak ada
# token nilai sesudahnya.
_SECRET_TAIL = (_SECRET_SEP + r"(?:\1\s+|" + _SECRET_PREFIX_ONE
                + r")*" + _SECRET_VALUE)
_SECRET_TAIL_KEY = (_SECRET_SEP + r"(?!default[ \t]*(?:\r?\n|$))"
                    + r"(?:\1\s+|" + _SECRET_PREFIX_ONE + r")*"
                    + _SECRET_VALUE)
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
# Label pengisi menempel ikut akhiran (putaran 515 D1):
# bentuk ber-spasinya dikenal pengisi di atas ("password
# value:", "community string:", "pin number:", "secret
# answer:", "community name:/read/write") dan sensor
# terstruktur mengakui nama kuncinya, tetapi bentuk
# menempel CamelCase/huruf kecilnya ("passwordValue=",
# "communityString <nilai>", "pinNumber:") lolos utuh
# karena akhiran lama tidak mengenal kata pengisinya.
# Pengisi boleh mengikuti akhiran lama ("passwordHashValue",
# "password_hash_value", "tokenIdValue") dan berindeks
# digit; kata sah berawalan kata kunci tanpa pengisi
# (passwordless, secretary, tokenizer, communitycenter,
# passwordChangedAt) tetap tidak ikut karena daftar
# pengisinya eksplisit dan pemisah nilai tetap wajib.
_SECRET_SUFFIX = (
    r"(?:(?:[-_][a-z0-9]+|\d+|id|hash)?"
    r"(?:[-_]?(?:confirmation|confirm|answer|value|string|text"
    r"|code|number|name|read|write)\d*)?)?")
# checkcode/authcode ikut kata kunci (putaran 281 D1):
# kredensial pendaftaran ONT (mode checkcode-auth Huawei,
# pasangan password-auth) adalah rahasia setara kata sandi
# pada teks konfigurasi perangkat; kata "code" polos tidak
# ikut supaya "code 9007" pada pesan fault tetap terbaca.
# wepkey/preshared ikut kata kunci teks (putaran 360 D1):
# keduanya diakui sensor terstruktur _SECRET_KEY_PARTS, tetapi
# bentuk teks huruf kecil menempelnya ("wepkey: <nilai>",
# "preshared <nilai>") dan bentuk berindeks TR-069
# ("WEPKey1: <nilai>", akhiran digit _SECRET_SUFFIX) lolos
# utuh; hanya bentuk CamelCase "WEPKey <nilai>" yang tertangkap
# pola segmen. presharedkey didahulukan dari preshared.
# Bentuk majemuk ber-spasi (putaran 396 D1): check code,
# auth code, pin code, dan pass code adalah label yang sama
# dengan bentuk menempel/berstripnya, tetapi bentuk ber-spasi
# lolos utuh (check/auth code) atau hanya meredaksi kata
# "code" dan membocorkan nilainya (pin/pass code). Kata
# majemuknya didahulukan dari pin/pass polos.
# pass phrase ber-spasi (putaran 418 D1) kelas yang sama:
# passphrase menempel dikenal, tetapi bentuk ber-spasinya hanya
# meredaksi kata "phrase" lewat kata kunci pass dan
# membocorkan nilainya utuh.
# "security answer" adalah jawaban pertanyaan keamanan,
# materi rahasia setara kata sandi (putaran 449 D1): kata
# "security" polos bukan kata kunci (prosa keamanan biasa),
# bentuk majemuknya yang wajib teredaksi, sama seperti
# check/auth/pin/pass code ber-spasi di bawah.
# pass-phrase/pass_phrase berdiri sendiri ikut kata kunci
# majemuknya (putaran 549 D1, pasangan label pengisi di
# atas): bentuk lama hanya meredaksi lewat kata kunci pass
# sehingga labelnya terpotong menjadi "pass <REDACTED>".
# Label Indonesia kata sandi/katasandi/kata-sandi/kata_sandi
# ikut kata kunci majemuk (putaran 577 D1): kopula Indonesia
# sudah dikenal awalan sejak 330, tetapi labelnya sendiri
# lolos utuh dari deskripsi/echo perangkat berbahasa
# Indonesia. Bentuk polos sandi ada di _SECRET_CRED_RE
# berpemisah terbatas karena Sandi juga nama orang.
_SECRET_RE = re.compile(
    r"\b(kata(?:\s+|[-_])sandi|katasandi|security\s+answer|check\s+code|auth\s+code|pin\s+code|pass\s+code|pass(?:[-_]|\s+)phrase|keypassphrase|presharedkey|preshared|wepkey|passphrase|apikey|accesskey|privatekey|encryptionkey|signingkey|masterkey|sessionkey|secretkey|clientsecret|passcode|pin-code|pincode|authkey|privkey|bearer|token|password|passwd|pass|secret|community|pin|authorization|checkcode|check-code|check_code|authcode|auth-code|auth_code)"
    + _SECRET_SUFFIX + _SECRET_TAIL,
    re.I)
# Akhiran digit/segmen/id/hash ikut pola key (putaran 366 D1):
# key1/key_id sebelumnya lolos walau password1/token1 tertutup
# akhiran pola utama sejak putaran 236. Pengecualian nilai
# persis "default" tetap hanya untuk key polos lewat tail-nya.
_SECRET_KEY_RE = re.compile(
    r"\b(key)" + _SECRET_SUFFIX + _SECRET_TAIL_KEY, re.I)
# credential/pwd/otp hanya berpemisah [:=] atau spasi sebelum
# digit (putaran 188 D3): ketiganya kata pendek/umum yang
# bentuk spasi polosnya ("pwd" perintah shell, "credentials
# expired" prosa) bukan penanda nilai rahasia, sedangkan
# "pwd=<nilai>"/"otp: <nilai>"/"otp 123456" adalah.
_SECRET_CRED_RE = re.compile(
    # Kopula sesudah kata kunci ikut pemisah sah (336 D336-2):
    # "otp was 123456"/"credential was <nilai>" sebelumnya
    # lolos utuh karena pemisah spasi hanya sah sebelum digit.
    # Prosa tanpa kopula ("credentials expired") tetap utuh.
    # Akhiran pengisi menempel yang sama (515 D1):
    # credentialValue=/otpValue=/pwdValue= sebelumnya lolos
    # walau bentuk ber-spasi/berpemisahnya teredaksi; pemisah
    # sesudah akhiran tetap dibatasi seperti kata polosnya,
    # jadi prosa "credentialValue expired" tetap utuh.
    r"\b(credentials?|pwd|otp|sandi)" + _SECRET_SUFFIX
    + r"(?:\\?['\"]?\s*[:=]\s*|\s+(?=\d)|\s+(?=" + _SECRET_COPULA
    + r")|\s+(?=" + _SECRET_VALUE_FILLER + r")"
    # Label pemilik ber-[-:=]/kopula sesudah kata kunci
    # berpemisah terbatas ("sandi pelanggan: <nilai>",
    # putaran 580 D1): tanpa cabang ini bentuknya lolos
    # utuh sama sekali, bukan hanya nilainya.
    + r"|\s+(?=" + _SECRET_OWNER_LABEL + r"))"
    + r"(?:" + _SECRET_COPULA + r"|" + _SECRET_VALUE_FILLER
    + r"|" + _SECRET_OWNER_LABEL
    + r"|" + _SECRET_KEYWORD_LABEL + r")*"
    + _SECRET_VALUE, re.I)
# Bentuk berlabel yang diakui sensor terstruktur (putaran 333
# D4): otp_code/otp-code/otpCode dan user_pwd sebelumnya lolos
# utuh walau is_secret_key_name mengenal otp_*/*_pwd sebagai
# rahasia. Label majemuk ini bukan kata prosa, jadi pemisah
# spasi bernilai apa pun sah (tidak dibatasi digit seperti
# pwd/otp polos di atas). Label majemuknya umum, bukan dua
# bentuk persis itu saja (putaran 363 D1): sensor terstruktur
# mengenal otp_*/pwd_* dan *_otp/*_pwd apa pun, jadi
# user_otp/otp_user/admin_pwd/pwd_admin bentuk teksnya wajib
# teredaksi juga. Segmen pemisah [-_] di salah satu sisi
# wajib ada supaya pwd/otp polos tetap pengecualian 188 D3.
_SECRET_CRED_LABEL_RE = re.compile(
    r"\b(otp[-_ ]?code"
    r"|(?:[a-z0-9]+[-_])+(?:otp|pwd|sandi)(?:[-_][a-z0-9]+)*"
    r"|(?:otp|pwd|sandi)(?:[-_][a-z0-9]+)+)"
    r"(?:\\?['\"]?\s*[:=]\s*|\s+)"
    + r"(?:" + _SECRET_COPULA + r"|" + _SECRET_VALUE_FILLER
    + r"|" + _SECRET_OWNER_LABEL
    + r"|" + _SECRET_KEYWORD_LABEL + r")*"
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
    # session_id/session id berpemisah spasi ikut (333 D4):
    # sensor terstruktur mengakui session_id sebagai kredensial
    # sesi, tetapi pola teks lama hanya berpemisah [:=] sehingga
    # "session_id abc123" lolos. Spasi hanya sah sesudah label
    # ber-id (lookbehind), jadi frasa "session timeout" utuh.
    # Label sesi majemuk *_session/*-session/*Session dan
    # my_session_id ikut (putaran 363 D1): sensor terstruktur
    # mengenal *_session dan session_id di segmen mana pun,
    # tetapi pola teks lama hanya session polos/session_id di
    # awal kata, jadi "user_session: <nilai>" lolos utuh.
    # Spasi sesudah label majemuk dibedakan dari frasa
    # "session timeout" lewat lookbehind pemisah/CamelCase
    # sebelum kata session penutup labelnya.
    # Label pengisi menempel sessionValue/sessionString/
    # sessionText ikut (515 D1, pasangan akhiran bersama):
    # pemisahnya tetap [:=] seperti session polos, jadi
    # frasa "session timeout" tetap utuh.
    r"\b((?:[a-z0-9]+[-_])*session[-_ ]id|sessionid"
    r"|session(?:value|string|text)"
    r"|(?:[a-z0-9]+[-_])+session|(?-i:[a-z0-9]+Session)|session)"
    r"(?:\\?['\"]?\s*[:=]\s*|(?<=[-_ ]id)\s+|(?<=sessionid)\s+"
    r"|(?<=[-_]session)\s+|(?-i:(?<=[a-z0-9]Session))\s+)"
    + r"(?:" + _SECRET_COPULA + r"|" + _SECRET_VALUE_FILLER
    + r"|" + _SECRET_OWNER_LABEL
    + r"|" + _SECRET_KEYWORD_LABEL + r")*"
    + _SECRET_VALUE, re.I)
# Header Cookie/Set-Cookie: seluruh nilai sesudah titik dua
# adalah rahasia (pasangan nama=nilai berurutan dipisah titik
# koma), jadi diredaksi sampai akhir baris, bukan token pertama.
# Label pengisi menempel cookieValue=/cookieString: ikut
# (515 D1); pemisah [:=] tetap wajib seperti header-nya.
# Label majemuk dan bentuk berkutip ikut (putaran 552 D1):
# sensor terstruktur mengenal cookie sebagai substring nama
# kunci di mana pun, tetapi pola lama hanya label persis
# set-cookie/cookie, jadi sessionCookie/setCookie/authCookie/
# CookieHeader (menempel CamelCase), http_cookie/cookie_header
# (berunderscore), cookie2 (berindeks), dan bentuk JSON/repr
# ("cookie": "...", 'setCookie': '...', termasuk ter-escape)
# lolos utuh sebagai teks bebas. Awalan segmen berpemisah atau
# menempel dan akhiran pengisi/header/session/id/digit adalah
# label yang sama; kata sah berawalan cookie tanpa akhiran itu
# (cookies, cookiepolicy) tidak ikut karena pemisah [:=]
# sesudah label tetap wajib. Nilai terkuotasi berhenti di kutip
# penutupnya supaya field JSON sesudahnya tetap terbaca (pola
# nilai _SECRET_VALUE); nilai tak terkuotasi tetap sampai akhir
# baris, dan nilai terkuotasi tak tertutup sampai akhir baris.
_SECRET_COOKIE_RE = re.compile(
    # Awalan segmen dibatasi tiga: pengulangan tak terbatas
    # membuat teks segmen pendek berurutan ("a-a-a-...") dinilai
    # kuadratik oleh backtracking regex pada keluaran besar.
    r"\b((?:[a-z0-9]+[-_]){0,3}[a-z0-9]*cookie"
    r"(?:[-_]?(?:header|value|string|text|session|id)|\d+)?)"
    r"(\\?['\"]?\s*[:=]\s*)"
    r"(?:\\\"[^\"]*\\\"|\"[^\"]*\"|'[^']*'"
    r"|\\\"[^\"\n]*|\"[^\"\n]*|'[^'\n]*|[^\n]*)", re.I)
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
# Batas CamelCase huruf-kecil-ke-besar ikut dipakai (putaran
# 323 D5): "wifiKey"/"appSecret"/"sharedSecret" sebelumnya
# lolos utuh karena batasnya hanya underscore dan run huruf
# besar. Syarat huruf besar pada awal segmen menjaga
# "monkey"/"bypass" (awal segmennya huruf kecil) tetap aman.
# Akhiran digit/segmen/id/hash ikut (putaran 366 D1): akhiran
# itu hanya ada di pola kata kunci polos sejak putaran 236,
# jadi wifi_key1/app_secret1/appSecret_hash lolos utuh walau
# sensor terstruktur mengakuinya.
_SECRET_SEGMENT_RE = re.compile(
    r"(?:(?<=_)|(?-i:(?<=[A-Z])(?=[A-Z][a-z]))|(?-i:(?<=[a-z])(?=[A-Z])))"
    r"(key|secret|community|pass|token|pin|checkcode|authcode|sandi)"
    + _SECRET_SUFFIX + _SECRET_TAIL,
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
# Kata kunci panjang lain dan awalan apa pun ikut (putaran 366
# D1): pola lama hanya mengenal password/passphrase/token/pin
# pada batas huruf kecil/CamelCase/underscore, jadi
# appsecret/snmpcommunity/wifipreshared/wifipsk (kata kunci
# panjang di luar daftar), WIFIPASSWORD/ACCESSTOKEN/
# SNMPCOMMUNITY (awalan huruf besar semua), WIFIpassword, dan
# level2password (awalan digit) lolos utuh walau sensor
# terstruktur mengakuinya lewat substring kata kuncinya.
# Kata kunci panjang sesudah karakter kata apa pun adalah
# label rahasia; ekor sesudah kata kunci tetap wajib pemisah
# atau akhiran digit/segmen/id/hash (wifiPassword1,
# wifiPassword_hash), jadi kata sah berawalan kata kunci
# (secretary, communitycenter, tokenizer, passwordless)
# tidak ikut tersensor. pin pendek tetap pada batas lama.
_SECRET_GLUED_LONG = (
    r"keypassphrase|presharedkey|passphrase|password|passwd"
    r"|token|secret|community|checkcode|authcode|preshared|psk")
_SECRET_GLUED_RE = re.compile(
    r"(?:(?<=[A-Za-z0-9_])(?=(?:" + _SECRET_GLUED_LONG + r"))"
    r"|(?-i:(?<=[a-z])|(?<=[A-Z])(?=[A-Z][a-z]))|(?<=_))"
    r"(" + _SECRET_GLUED_LONG + r"|pin)"
    + _SECRET_SUFFIX + _SECRET_TAIL,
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
# Label nilai sesudah token algoritme/mode (putaran 555 D1):
# bentuk `bfd authentication-mode simple password <nilai>`,
# `privacy-mode aes256 cipher password <nilai>`, `auth sha key
# <nilai>`, `key-string 7 password <nilai>` menaruh label nilai
# di antara algoritme/mode dan nilainya. Pola beralgoritme di
# bawah berjalan sebelum pola kata kunci generik, jadi label itu
# dikonsumsi sebagai nilai dan nilai aslinya lolos utuh. Satu
# definisi label opsional untuk semua pola beralgoritme;
# backtrack pola membuat label sebagai token terakhir tetap
# teredaksi sebagai nilai.
_SECRET_VALUE_LABEL = (
    r"(?:\s+(?:password|passwd|pass(?:[-_]|\s+)phrase|passphrase"
    r"|key|secret|community|token|psk))?")
_SECRET_ALGO_RE = re.compile(
    r"\b(auth|priv)(\s+(?:md5|sha\d*|des|3des|aes\d*)(?:\s+\d+)?"
    + _SECRET_VALUE_LABEL + _SECRET_LABEL_SEP + r")"
    + _SECRET_VALUE, re.I)
_SECRET_AUTHKEY_RE = re.compile(
    r"\b(authentication-key)((?:\s+\d+)?(?:\s+(?:md5|sha\d*))?"
    + _SECRET_VALUE_LABEL + _SECRET_LABEL_SEP + r")"
    + _SECRET_VALUE, re.I)
# Pemisah label key-string bebas (putaran 402 D1): bentuk
# ber-spasi/underscore/menempel ("key string 7 <nilai>") kelas
# yang sama dengan key-string, bentuk lama hanya meredaksi kata
# "string" lewat pola key dan membocorkan nilainya.
_SECRET_KEYSTRING_RE = re.compile(
    r"\b(key(?:[-_]|\s+)?string)((?:\s+\d+)?"
    + _SECRET_VALUE_LABEL + _SECRET_LABEL_SEP + r")"
    + _SECRET_VALUE, re.I)
# Bentuk SNMPv3 Huawei (putaran 272 D4): nilai privasi mengikuti
# token mode, bukan kata kunci rahasia — "snmp-agent usm-user v3
# <u> <g> privacy-mode aes256 cipher <nilai>" tidak memuat kata
# kunci mana pun sehingga nilai privasinya lolos utuh, kelas
# yang sama dengan bentuk beralgoritme di atas. Pasangannya
# "auth-password cipher <nilai>"/"privacy-password cipher
# <nilai>" sudah tertutup kata kunci password berawalan cipher.
_SECRET_PRIVACYMODE_RE = re.compile(
    r"\b(privacy-mode)(\s+(?:aes\d*|des|3des)(?:\s+cipher)?"
    + _SECRET_VALUE_LABEL + _SECRET_LABEL_SEP + r")"
    + _SECRET_VALUE, re.I)
# Bentuk Huawei `snmp-agent community read/write [cipher]
# <nilai>` (311 D1) ditutup token read/write di
# _SECRET_PREFIX_ONE: mode baca/tulis dikonsumsi sebagai
# awalan sehingga pola kata kunci meredaksi nilainya, bukan
# kata modenya (bentuk Cisco/ZTE menaruh ro/rw sesudah
# nilai dan tidak berubah perilakunya).
# `params securityname <community>` pada snmp-agent
# target-host Huawei: community menjadi nilai securityname
# tanpa kata kunci rahasia mana pun (311 D1). Bentuk
# berpemisah [:=] dan berlabel security_name/security-name/
# "security name" ikut (putaran 360 D1): sensor terstruktur
# mengakui ketiganya (317 C1) tetapi pola teks lama hanya
# bentuk spasi securityname/security-name, jadi
# "securityname: <nilai>" lolos utuh. Kopula/pengisi label
# sesudah pemisah dikonsumsi seperti pola utama supaya
# "security name is <nilai>" meredaksi nilainya, bukan
# kopulanya. Spasi berulang/tab di dalam label ikut (putaran
# 402 D1, pola \s+ label majemuk _SECRET_RE): bentuk lama hanya
# satu spasi persis sehingga "security  name <nilai>" lolos utuh.
# Label nilai sesudahnya ikut pengisi (555 D1, kelas label nilai
# beralgoritme di atas): "securityname password <nilai>"
# sebelumnya meredaksi labelnya dan membocorkan nilainya.
_SECRET_SECURITYNAME_RE = re.compile(
    r"\b(security(?:[-_]|\s+)?name)"
    r"((?:\\?['\"]?\s*[:=]\s*|\s+)"
    r"(?:cipher" + _SECRET_LABEL_SEP + r"|" + _SECRET_COPULA + r"|"
    + _SECRET_VALUE_FILLER + r"|" + _SECRET_KEYWORD_LABEL + r")*)"
    + _SECRET_VALUE, re.I)
# `authentication-mode md5/sha [cipher] <nilai>` (ntp-service
# dan snmp-agent usm-user Huawei): pasangan privacy-mode di
# atas untuk sisi autentikasi (311 D1). Token algoritme
# wajib, jadi `authentication-mode radius` (bukan nilai
# rahasia) tidak ikut tersensor.
# Bentuk routing Huawei ikut (putaran 542 D1): OSPF/IS-IS/RIP
# memakai `authentication-mode simple [plain|cipher] <nilai>`,
# OSPF `md5/hmac-md5 <key-id> [plain|cipher] <nilai>`, dan RIP
# `md5 usual|rfc2082 [plain|cipher] <nilai>`. Pola lama tidak
# mengenal simple sehingga nilainya lolos utuh, dan pada
# bentuk ber-key-id/usual token tengahnya yang teredaksi
# sementara nilai sesudah plain/cipher lolos. Token tengah
# dan plain/cipher opsional dengan backtrack pola: nilai yang
# persis token itu di akhir baris tetap teredaksi sebagai
# nilai. Mode radius/aaa/password/keychain tidak memuat nilai
# rahasia dan tetap utuh.
_SECRET_AUTHMODE_RE = re.compile(
    r"\b(authentication-mode)"
    r"(\s+(?:simple|(?:hmac-)?(?:md5|sha\d*))"
    r"(?:\s+(?:\d+|usual|rfc2082))?"
    r"(?:\s+(?:plain|cipher))?"
    + _SECRET_VALUE_LABEL + _SECRET_LABEL_SEP + r")"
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
# Pengguna kosong (redis://:sandi@host, bentuk lazim Redis/
# AMQP) ikut (333 D4): syarat + lama membocorkan sandinya utuh.
_URL_USERINFO_RE = re.compile(r"(://[^/\s:@]*):[^/\s]+@")

# Blok PEM kunci privat/static key (putaran 518 D1): badan base64
# di antara penanda BEGIN/END tidak memuat kata kunci apa pun dan
# sesudah kata "KEY" pada penandanya ada "-----", bukan pemisah
# nilai yang sah, jadi pola kata kunci di atas tidak pernah
# menangkapnya. Konfigurasi perangkat yang terbaca job
# baca/backup (kunci SSH/SSL di running-config, ekspor XML/JSON,
# gema fault ACS) membawa badan kunci itu utuh ke
# raw_command/raw_output, log aktivitas, result job, dan JobOut.
# Penanda dipertahankan supaya operator tahu blok apa yang
# disensor; sertifikat dan kunci publik bukan rahasia dan tidak
# disentuh. Blok terpotong cap transport tanpa penanda END
# diredaksi sampai akhir teks (gagal-tertutup, sama seperti nilai
# terkuotasi tak tertutup): sisa sesudah BEGIN adalah materi
# kunci, bukan bukti aman. Pemicu gerbang "key" sudah menutup
# penandanya, jadi _REDACT_TRIGGERS tidak perlu entri baru.
_PEM_SECRET_BLOCK_RE = re.compile(
    r"(-----BEGIN [A-Z0-9 ]*?(?:PRIVATE KEY|STATIC KEY)"
    r"[A-Z0-9 ]*?-----)"
    r".*?"
    r"(-----END [A-Z0-9 ]*?(?:PRIVATE KEY|STATIC KEY)"
    r"[A-Z0-9 ]*?-----|\Z)",
    re.S | re.I)


def _redact_pem_secret_blocks(text: str) -> str:
    def _replace(match: re.Match) -> str:
        end = match.group(2)
        if end:
            return f"{match.group(1)}\n<REDACTED>\n{end}"
        return f"{match.group(1)}\n<REDACTED>"

    return _PEM_SECRET_BLOCK_RE.sub(_replace, text)


# Nilai rahasia bentuk elemen XML (putaran 424 D1):
# "<password><nilai></password>", "<cwmp:Password>...",
# "<wifiKey>..." tidak punya pemisah spasi/[:=] yang dituntut
# pola kata kunci di atas (">" sesudah nama tag bukan pemisah
# sah), sehingga nilainya lolos utuh ke raw_command/raw_output,
# log aktivitas, dan pesan galat ACS. Bentuk ini muncul pada
# ekspor konfigurasi XML perangkat dan teks SOAP TR-069 yang
# digemakan fault ACS. Nama tag lokal dinilai sensor
# terstruktur yang sama (is_secret_key_name di bawah), jadi
# tag sah berujung key tanpa batas kata (monkey) dan tag biasa
# (SSID, ping) tidak ikut tersensor. Nilai adalah teks sampai
# tag berikutnya (tag penutup tidak dikonsumsi, tetap tampil),
# bentuk CDATA dikonsumsi utuh, dan elemen terpotong cap
# transport tanpa tag penutup tetap teredaksi sampai akhir
# teksnya. Atribut dipertahankan; nilai rahasia di dalam
# atribut tetap ditangkap pola kata kunci sesudahnya.
# Nama tag pada pola dibatasi memuat potongan kata kunci
# rahasia supaya teks padat tag non-rahasia (ekspor XML besar)
# tidak membayar callback per elemen; penilaian akhir tetap
# is_secret_key_name, yang menolak monkey/ping dan kawanannya.
_SECRET_XML_RE = re.compile(
    r"<((?:[A-Za-z_][\w.\-]*:)?((?=[A-Za-z_])[\w.\-]*?"
    r"(?:password|passwd|passphrase|passcode|preshared|secret"
    r"|token|community|check[-_]?code|auth[-_]?code|credential"
    r"|authorization|bearer|cookie|session|security[-_]?(?:name|answer)"
    r"|psk|otp|pwd|pin|key|pass|sandi)[\w.\-]*))"
    r"((?:\s[^<>]*)?)>(?:<!\[CDATA\[.*?\]\]>|[^<]*)", re.S | re.I)


def _redact_xml_elements(text: str) -> str:
    def _replace(match: re.Match) -> str:
        attrs = match.group(3)
        # Elemen self-closing tidak punya nilai teks; teks
        # sesudahnya bukan nilainya.
        if attrs.rstrip().endswith("/"):
            return match.group(0)
        value = match.group(0)[len(match.group(1)) + len(attrs) + 2:]
        if not value.strip() or not is_secret_key_name(match.group(2)):
            return match.group(0)
        return f"<{match.group(1)}{attrs}><REDACTED>"

    return _SECRET_XML_RE.sub(_replace, text)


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


# Substring pemicu semua pola redaksi di bawah (putaran 355 E):
# tiap pola menuntut salah satu substring ini (kata kuncinya
# sendiri, "snmp-server" untuk community tanpa kata kunci,
# "://" untuk userinfo URL, "<redacted>" untuk fragmen wrap
# sesudah nilai teredaksi literal), jadi teks tanpa satu pun
# pemicu tidak mungkin berubah oleh pola mana pun. redact_job
# dan redaksi raw log memanggil fungsi ini per string
# payload/result/kepala raw, dan mayoritas string itu polos
# (nama, serial, perintah show): bentuk lama membayar 18
# pemindaian regex + split/join wrap per string polos
# (terukur lokal sekitar 68-92 us string pendek, 4,7 ms teks
# polos 2,4 KB). Gerbang lower+any menolaknya dalam sekitar
# 6 us; teks berpemicu melewati seluruh pola persis seperti
# sebelumnya. Pola redaksi baru WAJIB menambah pemicunya di
# sini bila kata kuncinya belum tercakup substring ini.
_REDACT_TRIGGERS = (
    "pass", "key", "token", "secret", "community", "pin",
    "bearer", "auth", "checkcode", "check_code", "check-code",
    "credential", "pwd", "otp",
    "psk", "session", "cookie", "snmp-server", "priv",
    # preshared tidak memuat pemicu lain (360 D1): tanpa ini
    # gerbang mengembalikan teksnya sebelum pola dinilai.
    # check_code/check-code sama (363 D1): pemicu "checkcode"
    # tidak menutup bentuk berpemisahnya walau _SECRET_RE dan
    # petunjuk scrub housekeeping (293 C1) mengenalnya.
    # "check" polos menutup bentuk ber-spasi check code dengan
    # spasi/tab berapa pun (396 D1).
    "security", "preshared", "check", "://", "<redacted>",
    # sandi tidak memuat pemicu lain (577 D1): tanpa ini
    # gerbang mengembalikan teks kata sandi sebelum pola
    # dinilai, sama seperti preshared di atas.
    "sandi",
)


def redact_secrets(text: str) -> str:
    """Ganti nilai rahasia pada teks perintah/keluaran CLI dengan <REDACTED>."""
    if not text:
        return text or ""
    lowered = text.lower()
    if not any(trigger in lowered for trigger in _REDACT_TRIGGERS):
        return text
    # Pola beralgoritme jalan lebih dulu: pola generik menangkap
    # "key 1 md5" pada authentication-key dan meredaksi token
    # algoritmenya, menyisakan nilai rahasia sesudahnya.
    # Elemen XML lebih dulu (424 D1): nilainya diganti utuh
    # sebelum pola kata kunci menilai teks di dalamnya.
    # Blok PEM lebih dulu (518 D1): badan kuncinya diganti utuh
    # sebelum pola kata kunci/XML menilai teks di dalamnya.
    out = _redact_pem_secret_blocks(text)
    out = _redact_xml_elements(out) if "<" in out else out
    out = _SECRET_ALGO_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_AUTHKEY_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_KEYSTRING_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_PRIVACYMODE_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_SECURITYNAME_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_AUTHMODE_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_COOKIE_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_AUTH_HEADER_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_PSK_RE.sub(r"\1\2<REDACTED>", out)
    out = _SECRET_SESSION_RE.sub(r"\1=<REDACTED>", out)
    out = _SECRET_CRED_LABEL_RE.sub(r"\1 <REDACTED>", out)
    out = _SECRET_CRED_RE.sub(r"\1 <REDACTED>", out)
    out = _SECRET_RE.sub(r"\1 <REDACTED>", out)
    out = _SECRET_KEY_RE.sub(r"\1 <REDACTED>", out)
    out = _SECRET_GLUED_RE.sub(r"\1 <REDACTED>", out)
    out = _SECRET_SEGMENT_RE.sub(r"\1 <REDACTED>", out)
    out = _SNMP_HOST_RE.sub(r"\1<REDACTED>", out)
    out = _URL_USERINFO_RE.sub(r"\1:<REDACTED>@", out)
    return _redact_wrap_fragments(out)


# Nama kunci terstruktur yang nilainya materi rahasia (payload
# TR-069, result job): satu definisi untuk sensor payload jalur
# baca (job_service._is_secret_name mendelegasikan ke sini) dan
# redaksi result jalur tulis (job_repo.mark_success, putaran
# 275 D2). Daftar substring + segmen Key/PIN/Pass ber-batas kata
# yang sama dengan redaksi teks di atas: bentuk menempel huruf
# kecil eksplisit, bentuk header authorization/bearer/cookie
# ikut, dan nama sah berujung "key" tanpa batas kata ("monkey",
# "ping", "hotspot") tidak ikut tersensor.
_SECRET_KEY_PARTS = ("password", "passwd", "keypassphrase",
                     "presharedkey", "preshared", "passphrase", "psk",
                     "secret", "wepkey", "authkey", "auth_key",
                     "wpa_key", "community", "token",
                     "apikey", "accesskey", "privatekey",
                     "encryptionkey", "signingkey", "masterkey",
                     "sessionkey", "passcode", "pincode", "pin_code",
                     "pin-code", "credential",
                     "authorization", "bearer", "cookie",
                     "checkcode", "authcode", "check_code",
                     "check-code", "auth_code", "auth-code",
                     # Bentuk majemuk ber-spasi (396 D1):
                     # cermin kata kunci teks _SECRET_RE.
                     "check code", "auth code", "pin code",
                     "pass code",
                     # Varian pemisah pass phrase/pass code
                     # (418 D1): bentuk menempel passphrase/
                     # passcode dan ber-spasi pass code dikenal,
                     # tetapi pass_phrase/pass-phrase/pass phrase
                     # dan pass_code/pass-code lolos sensor
                     # terstruktur walau teksnya teredaksi.
                     "pass phrase", "pass_phrase", "pass-phrase",
                     "pass_code", "pass-code",
                     # Kunci securityname Huawei (putaran 317
                     # C1): nilainya community pada bentuk
                     # target-host params, jadi kunci
                     # terstruktur securityname/security-name/
                     # security_name adalah materi rahasia
                     # seperti pola teks _SECRET_SECURITYNAME_RE.
                     # Bentuk ber-spasi "security name" ikut
                     # (putaran 402 D1): pola teks mengenalnya
                     # sejak 360 D1 tetapi sensor terstruktur
                     # melewatkannya, jadi payload/result
                     # berkunci itu lolos scrub jalur baca/tulis.
                     "securityname", "security-name",
                     "security_name", "security name",
                     # Label key-string (putaran 402 D1): pola
                     # teks _SECRET_KEYSTRING_RE mengenalnya
                     # sejak 124, sensor terstruktur tidak,
                     # jadi kunci key-string/key_string/
                     # keystring/key string lolos scrub yang sama.
                     "keystring", "key-string", "key_string",
                     "key string",
                     # Jawaban pertanyaan keamanan (449 D1):
                     # cermin kata kunci teks security answer
                     # di _SECRET_RE, semua varian pemisahnya.
                     "securityanswer", "security-answer",
                     "security_answer", "security answer",
                     # privkey (putaran 503 D1): pasangan
                     # authkey/privatekey di atas dan kata
                     # kunci teks _SECRET_RE sejak 149 D1,
                     # tetapi bentuk menempel huruf kecilnya
                     # tidak punya batas kata sebelum segmen
                     # key sehingga penilaian segmen
                     # melewatkannya: payload/result berkunci
                     # privkey dan elemen XML <privkey> lolos
                     # scrub walau bentuk teksnya teredaksi.
                     "privkey",
                     # katasandi menempel (577 D1): komponen
                     # sandi di bawah menutup bentuk berpemisah
                     # dan CamelCase, tetapi bentuk menempel
                     # huruf kecilnya satu komponen utuh.
                     "katasandi")


# Pemisah label/path yang adalah batas kata yang sama dengan
# hubung/underscore/spasi (putaran 609): kunci payload warisan
# "wifi/key", "user:pwd", "session/id" sebelumnya lolos sensor
# terstruktur walau bentuk titiknya ("wifi.key") tersensor dan
# bentuk teksnya ("wifi/key: <nilai>") teredaksi redact_secrets.
# Satu definisi untuk penilaian akhiran dan komponen di bawah.
_LABEL_SEPARATORS = "-_ /\\:|"


def _segment_secret_suffix(segment: str) -> bool:
    """Segmen berakhiran Key/PIN/Pass pada batas kata sungguhan:
    pemisah label atau batas CamelCase tak peka huruf. Akhiran
    huruf kecil menempel tanpa batas bukan batas kata."""
    lower = segment.lower()
    for suffix in ("key", "pin", "pass"):
        if not lower.endswith(suffix) or len(segment) <= len(suffix):
            continue
        boundary = len(segment) - len(suffix)
        before = segment[boundary - 1]
        first = segment[boundary]
        # Spasi adalah batas kata yang sama (396 D1): nama
        # kunci "api key"/"private key" sebelumnya lolos
        # sensor terstruktur walau teksnya teredaksi pola key.
        if before in _LABEL_SEPARATORS:
            return True
        if first.isupper() and (before.islower() or before.isdigit()):
            return True
        if first.isupper() and before.isupper()\
                and len(segment) > boundary + 1\
                and segment[boundary + 1].islower():
            return True
    return False


def _name_components(segment: str) -> list[str]:
    """Komponen kata satu segmen nama kunci, huruf kecil semua.

    Pemisah label/tab dan batas CamelCase adalah batas kata
    yang sama (putaran 455 D1): otp-code, otp code, otpCode,
    dan OTPCode sama-sama berkomponen otp+code, persis label
    majemuk yang redaksi teks kenal sejak putaran 333/363.
    Pemisah path/label lain ikut batas yang sama (609):
    user/pwd, user:otp, session/id berkomponen seperti bentuk
    hubungnya. Run huruf besar dipecah sebelum kata berawalan
    besar berikutnya (OTPCode -> otp, code; OTPUser -> otp,
    user) supaya kata sah yang hanya memuat potongan komponen
    (adopt, hotspot, pwdless) tidak ikut tersensor.
    """
    components: list[str] = []
    for part in re.split(r"[-_\s/\\:|]+", segment):
        if not part:
            continue
        start = 0
        for i in range(1, len(part)):
            prev, cur = part[i - 1], part[i]
            if cur.isupper() and (
                    prev.islower() or prev.isdigit()
                    or (prev.isupper() and i + 1 < len(part)
                        and part[i + 1].islower())):
                components.append(part[start:i].lower())
                start = i
        components.append(part[start:].lower())
    return components


@lru_cache(maxsize=1024)
def _is_secret_key_name_cached(name: str) -> bool:
    """Penilaian is_secret_key_name untuk nama teks, di-memo
    (putaran 358 E): kunci yang sama dinilai per scrub payload/
    result job pada daftar job dan tiap frame SSE, padahal
    hasilnya fungsi murni dari nama. Batas 1024 entri; nama
    panjang tidak masuk memo (lihat pembungkus di bawah)."""
    # Run spasi/tab di dalam label majemuk dinormalkan ke satu
    # spasi (putaran 402 D1): pola teks label majemuk memakai
    # \s+ ("check  code", "security\tname" teredaksi), tetapi
    # penilaian substring satu spasi persis melewatkan bentuk
    # terstrukturnya. Batas CamelCase segmen tidak berubah oleh
    # normalisasi spasi ini.
    normalized = " ".join(name.split())
    text = normalized.lower()
    if any(part in text for part in _SECRET_KEY_PARTS):
        return True
    for segment in normalized.split("."):
        # Akhiran digit indeks sesudah kata kunci pendek ikut
        # dinilai (putaran 366 D1): key1/pin1/pass1/wifi_key1
        # adalah slot rahasia berindeks yang sama dengan
        # password1/token1 (diakui lewat substring), tetapi
        # penilaian segmen persis/akhiran lama melewatkannya
        # sehingga payload/result berkunci itu lolos scrub.
        # Batas kata _segment_secret_suffix tetap menjaga
        # monkey1/shopping1 tidak ikut tersensor.
        bare = segment.rstrip("0123456789")
        variants = (segment, bare) if bare != segment and bare\
            else (segment,)
        if any(v.lower() in ("key", "pin", "pass")
               or _segment_secret_suffix(v) for v in variants):
            return True
        seg_lower = segment.lower()
        # Komponen otp/pwd utuh pada batas kata mana pun
        # (putaran 455 D1): bentuk lama hanya berpemisah
        # underscore (otp_code/user_pwd), sehingga otp-code,
        # otp code, otpCode, user-otp, dan userPwd lolos scrub
        # payload/result dan penilaian tag XML walau redaksi
        # teks mengenalnya sejak putaran 333/363.
        components = _name_components(segment)
        if any(comp in ("pwd", "otp", "sandi") for comp in components):
            return True
        # Segmen session ber-id sebagai nama kunci terstruktur
        # (putaran 281 D1, cermin pola teks session=):
        # session_id/sessionId adalah kredensial sesi, tetapi
        # "session" polos dan "sessions" (hitungan/keadaan)
        # bukan (pin putaran 254). Komponen session majemuk
        # pada posisi mana pun ikut (455 D1): my_session_id,
        # session id, dan userSessionId sebelumnya lolos walau
        # pola teks meredaksinya; session polos tetap bukan.
        if seg_lower == "sessionid"\
                or ("session" in components and len(components) > 1):
            return True
    return False


def is_secret_key_name(name: object) -> bool:
    """Nama kunci/segmen path ini menandai nilai rahasia?

    Nama teks pendek lewat memo _is_secret_key_name_cached;
    bukan teks dinilai seperti lama lewat str(name or "")
    (kunci korup tidak hashable tidak boleh meledak di memo),
    dan nama > 256 karakter dinilai langsung supaya kunci
    raksasa dari JSONB korup tidak menahan memori memo."""
    if isinstance(name, str):
        if len(name) <= 256:
            return _is_secret_key_name_cached(name)
        return _is_secret_key_name_cached.__wrapped__(name)
    return _is_secret_key_name_cached.__wrapped__(str(name or ""))


# Kunci nama pada pasangan nama-nilai terstruktur: bentuk
# {path, value} TR-069/GenieACS adalah yang diproduksi
# handler, tetapi baris warisan/impor dan result handler masa
# depan bisa memakai kunci nama lain untuk pasangan yang
# sama (putaran 342 C342-1).
_SECRET_PAIR_NAME_KEYS = ("path", "name", "parameter", "field",
                          "label", "key")


def pair_name_is_secret(mapping: object) -> bool:
    """Pasangan nama-nilai ini menamai nilai rahasia?

    Satu definisi untuk sensor payload jalur baca
    (job_service._scrub_value) dan redaksi result jalur tulis
    (job_repo._redact_result_value): keduanya sebelumnya hanya
    menilai kunci "path", jadi {"name": "password", "value":
    <nilai>} lolos utuh ke JobOut dan bertahan di DB walau
    bentuk {path, value} yang sama disensor. Nilai nama wajib
    teks; nama bukan rahasia ("SSID") tidak menyensor
    pasangannya."""
    if not isinstance(mapping, dict):
        return False
    return any(isinstance(mapping.get(key), str)
               and is_secret_key_name(mapping[key])
               for key in _SECRET_PAIR_NAME_KEYS)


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
    # db_safe_text sesudah redaksi, sebelum potong: teks
    # perangkat ber-NUL/surogat tunggal ditolak kolom text
    # (last_error) dan JSONB (field *_error result), jadi
    # pencatatan galatnya sendiri gagal (putaran 287 D1).
    return db_safe_text(redact_secrets(str(value)))[:limit]


# ZTE ZXA10 CLI error fragments (case-insensitive substring match). Confirmed against
# the running-config transcripts provided for this project; extended with the vendor's
# publicly documented CLI error wording where no real transcript was available.
# "%error" / "%code" are the generic forms of the outputs actually seen in this repo:
# "%Error 20202: Invalid input detected" (fixture zte_show_interface_port_status.txt),
# "%Error 20203: Incomplete command" (zte_c320 docstring), "%Error 20206: Unrecognized
# command" and "%Code 63953-GPONRM : Flow does not exist." (zte_onu_actions docstrings),
# "%Code 62310-GPONSRV : No related information to show" (list_unconfigured parser).
# "invalid command" / "unrecognized command" are the same repo-evidenced wordings
# ("%Error: invalid command", test_onu_detail_c2) listed as phrases so their bare
# forms without "%" or an "Error" prefix are still rejections (putaran 301 D1).
# They catch error codes not listed individually below, without inventing new wording.
ZTE_ERROR_PATTERNS = [
    "invalid input",
    "invalid command",
    "invalid parameter",
    "unknown command",
    "unrecognized command",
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
# and reported as a failure — never as a silent success. Bentuk yes/no dan
# akhiran titik dua ikut dikenali (putaran 384): prompt reboot yang bentuknya
# tidak dikenali membuat pembacaan prompt timeout, perintah tidak pernah
# dieksekusi, dan job gagal tanpa sebab yang terbaca. Satu-satunya
# pengecualian jawaban afirmatif adalah perintah yang operator sudah
# konfirmasi di aplikasi (preconfirmed di _send_config, mis. reboot).
CONFIRMATION_PROMPTS = ["(y/n)", "[y/n]", "(yes/no)", "[yes/no]", "continue?"]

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
# Bentuk penutup prompt konfirmasi satu definisi dengan
# _confirmation_prompt_line di bawah (putaran 558 D1): token,
# spasi opsional, satu titik dua opsional, spasi opsional.
# "Continue?:" sebelumnya dinilai prompt menunggu oleh driver
# tetapi tidak pernah menghentikan pembacaan transport, jadi
# perintahnya timeout dan sesi diracuni alih-alih dibatalkan
# jujur; sebaliknya "(y/n)::" dinilai prompt oleh driver tetapi
# tidak menghentikan pembacaan. Keduanya kini sepakat.
PROMPT_OR_CONFIRM_RE = (
    r"(?i)(?:^|\n)[\w.\-]+(?:\([^)]*\))?#\s*$"
    r"|\n[^\n]*(?:\(y/n\)|\[y/n\]|\(yes/no\)|\[yes/no\])\s*:?\s*$"
    r"|\n[^\n]*continue\?\s*:?\s*$")

# Penanda selesai `write`: prompt exec kembali (atau prompt
# konfirmasi menutup baris). Alternatif "\[OK\]" polos yang lama
# menghentikan pembacaan begitu token [OK] terlihat, sebelum
# prompt perangkat tiba (putaran 317 D1): prompt yang mendarat
# sesudahnya tertinggal di buffer kanal, dan perintah berikutnya
# pada sesi yang sama bisa kembali hanya dengan prompt sisa itu
# (PROMPT_OR_CONFIRM_RE cocok di awal buffer) sehingga urutan
# perintah bergeser satu. Prompt tiba tepat sesudah [OK] pada
# keluaran perangkat yang sama, jadi menunggu prompt tidak
# menambah latensi berarti; write yang promptnya tidak pernah
# kembali menjadi tidak_selesai transient yang diulang
# idempoten. Terminatornya persis terminator prompt umum di
# atas, jadi memakai definisi yang sama (putaran 558 D1):
# salinan terpisah adalah akar dua definisi prompt menyimpang.
WRITE_DONE_RE = PROMPT_OR_CONFIRM_RE

# Bukti `write` benar-benar tersimpan (putaran 317 D1): frasa selesai
# perangkat utuh "Writing configuration into flash....[OK]" (terbukti
# produksi 2026-12-01, jumlah titik bervariasi per firmware), bukan
# substring "[OK]" di mana pun. WRITE_DONE_RE di atas hanya penanda
# BERHENTI MEMBACA dan cocok dengan [OK] pertama yang terlihat;
# menilainya sebagai bukti simpan membuat [OK] telanjang — baris
# status lain, [OK] perintah sebelumnya yang mendarat telat, atau
# gema teks — melaporkan konfigurasi tersimpan padahal tanda selesai
# write tidak pernah terbaca, persis sukses palsu yang dilarang
# keputusan auto-save (sukses hanya bila tanda selesai itu dijawab).
WRITE_OK_RE = re.compile(
    r"writing configuration into flash\.+\[OK\]", re.IGNORECASE)


_PROMPT_PREFIX_RE = re.compile(r"^[\w.\-]+(?:\([^)]*\))?#\s*")
# Kata error/code hanya membuka baris galat bila diikuti kode
# numerik atau titik dua tepat sesudah kata: label data sah
# firmware ("Error packets: 0", "error_count: 3",
# "Error code: 0", "Code version: 2.1") bukan penolakan
# perintah, dan bentuk longgar lama menjaringnya sebagai
# galat deterministik tiap siklus baca (putaran 301 D3).
_ERROR_WORD_RE = re.compile(r"^(?:error|code)(?:\s+\d|:|\d+\s*[:\-])")
# Bentuk polos %Error/%Code tanpa %: kata + kode numerik
# ("Error 20202: ...", "Code 63953-GPONRM ..."), atau kata +
# titik dua + kode numerik yang ditutup titik dua/strip
# ("Error: 20202: ..."). "Code: 200 OK" dan "Error: 0"
# adalah label data, bukan kode galat perangkat. Bentuk
# menempel "Error20202:"/"Code63953-GPONRM" (putaran 307
# D7) adalah kode yang sama tanpa spasi: digit tepat
# sesudah kata yang ditutup titik dua/strip; akhiran huruf
# ("Error20202x") tetap bukan kode.
_BARE_CODE_RE = re.compile(
    r"^(?:error|code)(?:\s+\d+\b|:\s*\d+\s*[:\-]|\d+\s*[:\-])")
_SUBJECT_ABSENCE_RE = re.compile(
    r"^(?:[\w.\-/:]+ ){1,6}(?:does not exist|not exist|not found)\.?$")
# Bentuk bersubjek penolakan "sudah ada" (putaran 303 D1): keluarga
# pernyataan yang sama dengan ketiadaan bersubjek di atas dan
# bentuk %Code-nya terbukti live ("%Code 66661 The service is
# already existed", zte_onu_actions; "%Code 62391 The entry is
# existed"). Bentuk polosnya ("Vlan 100 already exists") tanpa
# pola ini terbaca sukses palsu: perintah create yang ditolak
# perangkat dianggap berhasil dan urutan config lanjut di atas
# keadaan yang tidak dibuat perintah itu.
_SUBJECT_EXISTS_RE = re.compile(
    r"^(?:[\w.\-/:]+ ){1,6}(?:is )?"
    r"(?:already exist(?:s|ed)?|is existed)\.?$")


def _error_line_body(line: str) -> str:
    """Badan baris untuk penilaian bentuk galat (putaran 299 D1).

    Prompt yang tergabung satu baris dengan galatnya
    ("ZXAN# %Error 20202: ...") dikupas hanya bila sisanya
    berbentuk galat (% atau kata error/code): kupasan tanpa
    syarat akan mengubah teks bebas berawalan token ber-#
    ("cafe# operation failed kemarin") menjadi baris galat.
    Artikel "the " di awal dikupas supaya baris mandiri
    "The operation failed" dinilai frasanya.
    """
    body = line.lstrip()
    match = _PROMPT_PREFIX_RE.match(body)
    if match:
        rest = body[match.end():]
        if rest.startswith("%") or _ERROR_WORD_RE.match(rest):
            body = rest
    if body.startswith("the "):
        body = body[4:]
    return body


def _subject_statement_match(body: str, regex: re.Pattern) -> bool:
    """Baris adalah pernyataan bersubjek device (ketiadaan/sudah ada)?

    Prompt yang tergabung satu baris dengan pernyataannya
    ("ZXAN# Flow does not exist.") dikupas hanya bila sisanya
    cocok penuh dengan bentuk subjeknya (putaran 303 D2):
    _error_line_body hanya mengupas prompt untuk sisa berawalan
    % atau kata error/code, jadi pernyataan bersubjek
    prompt-tergabung tidak pernah dinilai dan perintah hapus
    absent_ok gagal permanen pada target yang sudah terhapus.
    Syarat cocok-penuh menjaga kupasan ini dari teks bebas
    berawalan token ber-# ("cafe# operation failed kemarin"
    tidak menutup baris dengan frasa subjek mana pun). Baris
    berawalan kata kunci konfigurasi (description/name) adalah
    echo perintah, bukan pernyataan device."""
    if body.split(" ", 1)[0] in ("description", "name"):
        return False
    if regex.match(body):
        return True
    match = _PROMPT_PREFIX_RE.match(body)
    if not match:
        return False
    rest = body[match.end():]
    if rest.split(" ", 1)[0] in ("description", "name"):
        return False
    return bool(regex.match(rest))


def _phrase_on_error_line(lines: list[str], phrase: str) -> bool:
    """Frasa galat hanya dihitung pada baris berbentuk galat device:
    baris diawali % (bentuk %Error/%Code/% Invalid...) yang memuat
    frasa, baris yang diawali frasa itu sendiri (baris mandiri
    "Unknown command"), atau baris mandiri berawalan kata
    error/code tanpa % ("Error 20202: Invalid input detected",
    "Error: command rejected") yang memuat frasa. Frasa di tengah
    teks bebas (deskripsi pelanggan "operation failed kemarin",
    echo perintah "description already exist cafe") bukan
    penolakan device: substring polos menggagalkan inventaris
    setiap siklus sampai deskripsi diganti."""
    for line in lines:
        body = _error_line_body(line)
        if body.startswith(phrase):
            return True
        if body.startswith("%") and phrase in body:
            return True
        if _ERROR_WORD_RE.match(body) and phrase in body:
            return True
        # Frasa polos tergabung prompt (putaran 323 D4):
        # "ZXAN# Unknown command" tidak pernah dinilai karena
        # kupasan prompt _error_line_body hanya untuk sisa
        # berawalan % atau kata error/code. Sisa yang diawali
        # frasa itu sendiri adalah jawaban device yang
        # tergabung prompt; echo perintah berawalan kata kunci
        # konfigurasi (description/name) dikecualikan seperti
        # _subject_statement_match.
        match = _PROMPT_PREFIX_RE.match(body)
        if match:
            rest = body[match.end():]
            if rest.split(" ", 1)[0] not in ("description", "name") \
                    and rest.startswith(phrase):
                # Sisa sesudah frasa wajib bentuk jawaban
                # device: frasa utuh, kelanjutan kata frasa
                # itu sendiri ("already exists"), tanda
                # baca penutup, atau pelengkap device
                # "detected". Frasa + kata bebas lain
                # ("cafe# operation failed kemarin") adalah
                # teks bebas berawalan token ber-#, bukan
                # penolakan device (pin putaran 299/301).
                tail = rest[len(phrase):]
                if tail == "" or tail[0].isalnum() \
                        or tail.startswith(".") \
                        or tail.strip().startswith("detected"):
                    return True
    return False


def is_error_output(output: str, patterns: list[str]) -> bool:
    """Pola berawalan % (%Error/%Code) hanya dihitung di awal baris:
    echo perintah yang memuat teks "%error" di tengah baris (nama
    pelanggan, deskripsi) bukan penolakan device (D18). Bentuk
    tanpa % dari pola yang sama ("Error 20202...", "Code 63953...")
    dan spasi sesudah % yang hilang ("%There is no...") adalah
    baris galat yang sama (putaran 299 D1); kata sesudah pola
    wajib bukan alfanumerik supaya "errors happened" bukan
    %Error. Pola frasa dijangkarkan ke baris galat dengan aturan
    yang sama."""
    lowered = (output or "").lower()
    lines = lowered.splitlines()
    for pattern in patterns:
        if pattern.startswith("%"):
            bare = pattern[1:].lstrip()
            for line in lines:
                body = _error_line_body(line)
                if body.startswith("%"):
                    squashed = "%" + body[1:].lstrip()
                    prefix = "%" + bare
                    if squashed.startswith(prefix) and (
                            len(squashed) == len(prefix)
                            or not squashed[len(prefix)].isalnum()
                            or re.match(r"\d+\s*[:\-]",
                                        squashed[len(prefix):])):
                        # Batas kata sesudah pola (putaran 305 D1):
                        # startswith polos menjaring "%Errors
                        # happened..." dan "%Codex..." sebagai
                        # penolakan %Error/%Code, bertentangan
                        # dengan kontrak docstring di atas.
                        # Pengecualian bentuk menempel (putaran
                        # 307 D7): "%Error20202:"/"%Code63953-"
                        # adalah kode galat yang sama tanpa
                        # spasi; digit yang ditutup titik
                        # dua/strip membedakannya dari akhiran
                        # huruf label data.
                        return True
                elif bare and " " in bare and body.startswith(bare) and (
                        len(body) == len(bare)
                        or not body[len(bare)].isalnum()):
                    # Bare frasa ("% there is no"): frasa utuh di
                    # awal baris adalah pernyataan perangkat,
                    # bukan label data.
                    return True
                elif bare and " " not in bare and _BARE_CODE_RE.match(body):
                    return True
        elif _phrase_on_error_line(lines, pattern):
            return True
        elif pattern == "already exist" and any(
                _subject_statement_match(_error_line_body(line),
                                         _SUBJECT_EXISTS_RE)
                for line in lines):
            # Bentuk bersubjek "sudah ada" (303 D1): frasa
            # tidak mengawali baris dan barisnya bukan baris
            # galat %/error-word, jadi _phrase_on_error_line
            # tidak pernah menjaringnya.
            return True
    if "% there is no" in patterns and any(
            _subject_statement_match(_error_line_body(line),
                                     _SUBJECT_ABSENCE_RE)
            for line in lines):
        # Pasangan ketiadaan bentuk di atas (putaran 470):
        # pernyataan bersubjek tanpa % ("Flow does not
        # exist.", "Vlan 100 not found") dinilai
        # is_absence_output sejak 299 D1 tetapi tidak pernah
        # galat di sini. Perintah non-absent_ok yang ditolak
        # begitu terbaca sukses palsu, dan probe yang
        # mensyaratkan is_error AND is_absence menilai
        # target absen sebagai tidak terbaca. Cabang
        # absent_ok _send_config tetap menoleransinya
        # karena ia menilai is_absence sesudah is_error.
        # Penjaga echo description/name sama lewat
        # _subject_statement_match.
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
    "no such",
    "no related information",
    "does not exist",
    "not exist",
    "not found",
)


def is_absence_output(output: str) -> bool:
    """Keluaran device menyatakan target perintah tidak ada.
    Penanda dijangkarkan ke baris galat seperti frasa galat: teks
    bebas yang memuat "not found" bukan pernyataan ketiadaan.
    Bentuk bersubjek di akhir baris ("Flow does not exist.",
    "Vlan 100 not found") juga pernyataan ketiadaan device
    (putaran 299 D1); subjeknya dibatasi enam token berbentuk
    nama/interface ("gpon-onu_1/2/3:4 does not exist.",
    "Flow 1 of gemport 1 does not exist", putaran 301 D5)
    dan baris berawalan kata kunci konfigurasi
    (description/name) adalah echo perintah, bukan
    pernyataan device."""
    lines = (output or "").lower().splitlines()
    if any(_phrase_on_error_line(lines, p) for p in ABSENCE_MARKERS):
        return True
    # Bentuk subjek dinilai lewat _subject_statement_match
    # supaya pernyataan prompt-tergabung ikut tertangkap
    # (303 D2), dengan penjaga echo description/name yang sama.
    return any(
        _subject_statement_match(_error_line_body(line),
                                 _SUBJECT_ABSENCE_RE)
        for line in lines)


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


def _confirmation_prompt_line(output: str) -> str:
    """Baris prompt konfirmasi yang sedang menunggu jawaban, atau "".

    Hanya baris isi TERAKHIR keluaran yang bisa menunggu jawaban
    (putaran 430, konsisten dengan jangkar akhir-buffer
    PROMPT_OR_CONFIRM_RE putaran 86): baris berakhir "(y/n)" di
    tengah keluaran yang diikuti prompt shell adalah echo
    ter-wrap atau keluaran telat, bukan perangkat yang menunggu,
    dan menilainya prompt membuat driver mengirim "n" sebagai
    perintah config lalu menggagalkan urutan yang teraplikasi.

    Penutupnya satu definisi dengan terminator transport
    (putaran 558 D1): spasi opsional, satu titik dua opsional,
    spasi opsional. rstrip(":") lama mengupas semua titik dua,
    jadi "(y/n)::" dinilai prompt di sini tetapi tidak pernah
    menghentikan pembacaan transport.
    """
    for line in reversed((output or "").lower().splitlines()):
        stripped = re.sub(r"\s*:\s*$", "", line.rstrip(), count=1)
        if not stripped:
            continue
        if any(stripped.endswith(p) for p in CONFIRMATION_PROMPTS):
            return stripped
        return ""
    return ""


def has_confirmation_prompt(output: str) -> bool:
    """Prompt konfirmasi device menutup keluaran ("... (y/n)",
    "... [yes/no]:"): teks "(y/n)" di tengah echo perintah bukan
    prompt (D18), dan bentuk prompt yang diikuti prompt shell
    juga bukan prompt yang menunggu (putaran 430)."""
    return bool(_confirmation_prompt_line(output))


# Prompt config penutup keluaran ("OLT(config)#",
# "OLT(config-if)#", "ZXAN(config-pon-onu-mng)#"): segmen
# parenthesized berawalan config menempel pada nama host dan
# menutup baris isi terakhir. Substring "(config" di mana pun
# bukan bukti mode config (putaran 473): keluaran telat
# perintah sebelumnya bisa memuat teks itu (echo description
# pelanggan) selagi prompt penutupnya sudah prompt exec, dan
# menilai substring membuat _leave_config mengirim exit
# tambahan di prompt exec (sesi turun ke mode user/logout)
# serta cabang configure-terminal meneruskan urutan config
# di prompt exec seolah sudah masuk config. Jangkar baris
# penutup yang sama dengan prompt konfirmasi putaran 430;
# prompt yang tergabung sesudah teks galat satu baris
# ("%Error ... OLT(config)#") tetap tertangkap karena token
# promptnya menutup baris.
_CONFIG_PROMPT_RE = re.compile(
    r"(?:^|\s)[\w.\-]+\(config(?:[-_][\w.\-/]+)?\)#\s*$",
    re.IGNORECASE)


def has_config_prompt(output: str) -> bool:
    """Keluaran ditutup prompt mode config device?

    Hanya baris isi terakhir yang dinilai: prompt config di
    tengah keluaran yang diikuti prompt exec adalah prompt
    lama, bukan mode sesi sekarang."""
    for line in reversed((output or "").splitlines()):
        if not line.strip():
            continue
        return bool(_CONFIG_PROMPT_RE.search(line))
    return False


def confirmation_answer(output: str, *, affirmative: bool) -> str:
    """Jawaban prompt konfirmasi sesuai bentuknya: prompt yes/no
    dijawab yes/no, prompt y/n (dan continue?) dijawab y/n. Menjawab
    "n" pada prompt [yes/no] bisa tidak membatalkan apa pun dan
    perangkat menunggu terus sampai sesi ditutup (putaran 384).
    Bentuknya dinilai dari baris prompt penutup saja (putaran
    430): "yes/no" pada baris lama keluaran tidak boleh memilih
    bentuk jawaban untuk prompt "(y/n)" yang sungguhan."""
    if "yes/no" in _confirmation_prompt_line(output):
        return "yes" if affirmative else "no"
    return "y" if affirmative else "n"
