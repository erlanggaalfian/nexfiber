"""Sensor token pada log akses uvicorn (putaran 253 A).

Tiga jalur membawa token di URL karena kliennya tidak bisa
mengirim header Authorization:

- SSE ``GET /api/stream/jobs?token=...`` (EventSource),
- skrip MikroTik ``GET /api/settings/vpn-tunnels/{id}/mikrotik-script?token=...``
  (``/tool fetch`` tanpa sesi),
- sertifikat ``GET /api/vpn-cert/{filename}/{token}`` (token di
  segmen path terakhir).

Uvicorn mencatat path+query utuh di log akses
(``'%s - "%s %s HTTP/%s" %d'`` dengan argumen ketiga
``get_path_with_query_string(scope)``), sehingga token utuh
masuk journal. Token SSE memang sekali pakai dan berumur 120
detik, tetapi token unduh VPN berumur panjang selama
``api_token`` tidak dirotasi — keduanya tidak boleh tercatat.

Filter ini dipasang pada logger ``uvicorn.access`` (dan
``uvicorn.error`` sebagai jaga-jaga) dan menyensor nilai token
sebelum record diformat handler mana pun. Kontrak API dan
frontend tidak berubah: token tetap lewat URL, hanya log yang
tidak lagi memuatnya.
"""

import logging
import re
from urllib.parse import unquote

REDACTED = "[REDACTED]"

# Nama parameter query yang nilainya rahasia. "token" adalah satu
# satunya yang dipakai rute Nexfiber; akhiran "_token" dijaga
# untuk jalur token masa depan dengan pola yang sama. "details"
# dan "reason" adalah teks bebas operator pada DELETE ONU
# satuan (putaran 262): catatan penghapusan bisa memuat data
# pelanggan dan tidak boleh tersimpan permanen di log akses;
# jalur bulk mengirim rincian yang sama lewat body JSON yang
# memang tidak tercatat.
#
# Starlette mengurai percent-encoding pada kunci query, jadi
# "?%74oken=..." mencapai handler sebagai token yang sama
# persis dengan "?token=...": ejaan kunci sensitif menerima
# bentuk percent-encoded per huruf supaya sensor tidak bisa
# dilewati hanya dengan meng-encode satu huruf kunci
# (putaran 268). Pemisah "=" yang ikut ter-encode
# ("token%3D<nilai>", putaran 652) memang tidak mencapai
# handler sebagai parameter token, tetapi nilai rahasianya
# tetap tercatat utuh di log akses, jadi pemisah ter-encode
# itu disensor sama seperti "=" harfiah. Jangkar [?&] dan
# larangan "=" pada awalan kunci menjaga nilai parameter
# lain yang kebetulan memuat teks "token%3D..." tidak ikut
# tersensor.
def _encoded_word(word: str) -> str:
    return "".join(
        f"(?:{re.escape(ch)}|%{ord(ch):02x})" for ch in word)


_TOKEN_PARAM = re.compile(
    r"([?&](?:[^=&#]*?(?:"
    + _encoded_word("_") + r")?" + _encoded_word("token")
    + r"|" + _encoded_word("details")
    + r"|" + _encoded_word("reason")
    + r")(?:=|%3d))[^&#]*", re.IGNORECASE)
_VPN_CERT_SEGMENT = "vpn-cert"


def redact_path_with_query(path: str) -> str:
    """Sensor token pada path+query seperti yang dicatat uvicorn."""
    if not isinstance(path, str) or not path:
        return path
    redacted = _TOKEN_PARAM.sub(r"\g<1>" + REDACTED, path)
    # Token sertifikat adalah segmen path sesudah nama berkas;
    # nama berkas dipertahankan supaya log tetap berguna untuk
    # operasi (berkas apa yang diunduh), tokennya tidak. Semua
    # segmen sesudah nama berkas disensor (putaran 300):
    # bentuk menyimpang ber-garis-miring-akhir atau segmen
    # ekstra menjawab 404 routing tetapi tetap tercatat di log
    # akses, dan menyensor hanya segmen terakhir membocorkan
    # token pada bentuk itu. Bentuk satu segmen yang bukan
    # nama berkas sertifikat (.crt/.key) dinilai token.
    # Segmen vpn-cert dinilai di mana pun dan tanpa peka huruf
    # (putaran 570): awalan persis "/api/vpn-cert/" melewatkan
    # bentuk menyimpang yang sama-sama tercatat utuh, mis.
    # "/API/VPN-CERT/...", garis miring ganda, segmen titik,
    # dan awalan ekstra, sehingga token berumur panjang yang
    # sama bocor ke journal hanya karena bentuk URL-nya.
    # Penyensoran berlebih pada path lain ber-segmen vpn-cert
    # hanya mengorbankan keterbacaan log, bukan fungsi.
    # Segmen dinilai sesudah percent-decoding satu lapis
    # (putaran 640): uvicorn mencatat raw_path sedangkan
    # routing menilai path ter-decode, jadi "vpn%2Dcert",
    # "%76pn-cert", dan "vpn-cert%2F<file>%2F<token>" mencapai
    # handler unduh yang sama (200) tetapi segmen mentahnya
    # tidak pernah sama dengan "vpn-cert" dan tokennya
    # tercatat utuh. Pemisah ter-encode (%2F) ikut menjadi
    # pemisah segmen sesudah decode, sama seperti routing;
    # path tanpa segmen vpn-cert ter-decode tidak disentuh.
    base, sep, _query = redacted.partition("?")
    segments = [part for segment in base.split("/")
                for part in unquote(segment).split("/")]
    for index, segment in enumerate(segments):
        if segment.lower() != _VPN_CERT_SEGMENT:
            continue
        rest = segments[index + 1:]
        nonempty = [part for part in rest if part]
        if not nonempty:
            break
        prefix = "/".join(segments[:index + 1])
        if nonempty[0].lower().endswith((".crt", ".key")):
            kept = nonempty[0]
            if len(nonempty) > 1:
                kept = kept + "/" + REDACTED
        else:
            kept = REDACTED
        redacted = prefix + "/" + kept + (sep + _query if sep else "")
        break
    return redacted


class AccessLogRedactionFilter(logging.Filter):
    """Sensor argumen path+query record log akses uvicorn.

    Record uvicorn berbentuk msg ``'%s - "%s %s HTTP/%s" %d'``
    dengan args (klien, metode, path+query, versi, status).
    Argumen ketiga disensor; bentuk lain (msg yang sudah memuat
    URL utuh) disensor lewat pola yang sama supaya tidak ada
    jalur format yang melewatkan token.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 \
                and isinstance(args[2], str):
            redacted = redact_path_with_query(args[2])
            if redacted != args[2]:
                record.args = (args[0], args[1], redacted) + args[3:]
        elif isinstance(record.msg, str) and any(
                marker in unquote(record.msg).lower()
                for marker in ("token=", "details=", "reason=")):
            # Penanda dinilai sesudah percent-decoding supaya
            # kunci ter-encode ("%74oken=") tetap memicu sensor;
            # teks yang disensor adalah msg aslinya.
            record.msg = redact_path_with_query(record.msg)
        return True


def install_access_log_redaction() -> None:
    """Pasang filter sensor pada logger uvicorn (idempoten).

    Dipanggil saat modul aplikasi dimuat dan sekali lagi di
    lifespan startup: uvicorn mengonfigurasi logging sebelum
    mengimpor aplikasi, tetapi konfigurasi log kustom atau
    reload bisa mengganti handler sesudahnya — filter yang
    menempel pada objek logger bertahan di kedua urutan itu.
    """
    for name in ("uvicorn.access", "uvicorn.error"):
        logger = logging.getLogger(name)
        if not any(isinstance(f, AccessLogRedactionFilter)
                   for f in logger.filters):
            logger.addFilter(AccessLogRedactionFilter())
