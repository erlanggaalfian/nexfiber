"""Perakitan teks output diagnostik satu ONU (tombol Status / Running config / Info SW).

Semua fungsi di sini PURE (teks masuk, teks keluar) supaya bisa diuji dengan fixture
tanpa menyentuh OLT (AGENTS.md: parser CLI wajib punya unit test fixture).

Aturan anti-fabrikasi (ONU-DETAIL-OUTPUT-PARITY-PROPOSAL §3.3): bila device tidak
menjawab sebuah blok, blok itu ditulis `NOT_REPORTED` atau pesan error device apa
adanya. TIDAK ADA nilai contoh/demo yang diisikan — aplikasi referensi melakukan itu
(MAC `ec6c.b532.be20`, `eth_0/1 auto unlock 1632 0`, `pots_0/1 none`) dan itu bug, bukan
fitur.

Format blok Status (perintah pemilik 2026-12-02): tiap blok di-parse dari keluaran
device lalu dirender sebagai tabel/daftar terformat seperti contoh pemilik
(Optical status dua baris gelombang, ONU details daftar field, History tabel
authpass/offline, WAN per host + PPPoE, LAN tabel port, VLAN tabel, MAC tabel).
Nilai selalu dari device: field yang tidak dilaporkan device tidak ditulis,
dan blok yang gagal di-parse jatuh ke teks device apa adanya (`block_text`).
Satu-satunya pemetaan label: sebab histori `LOSi` -> "Optical Interference" dan
`DyingGasp` -> "Power Fail" (istilah contoh pemilik); sebab lain diteruskan apa
adanya. Durasi sesi PPPoE tidak ditulis karena tidak ada perintah terverifikasi
yang melaporkannya.
"""

import math
import re
from dataclasses import dataclass
from ipaddress import ip_network

from app.core.ipv4 import (
    StaticIpv4Error,
    normalize_static_ipv4,
    parse_host_ipv4,
    parse_netmask,
)
from app.core.serial import is_valid_serial, normalize_serial
from app.drivers.errors import ZTE_ERROR_PATTERNS, is_error_output

NOT_REPORTED = "not reported by device"


def _small_int(token: str | None, lo: int, hi: int) -> int | None:
    """int() yang tidak pernah meledak pada token device aneh:
    token non-ASCII, bukan digit, atau di luar rentang sah menjadi
    None dan barisnya dilewati (R6-1)."""
    if token is None or not token.isascii() or not token.isdigit() or len(token) > 10:
        return None
    value = int(token)
    return value if lo <= value <= hi else None

# Judul + urutan blok = kontrak output tombol (dipaku di test).
STATUS_BLOCKS = (
    "Optical status",
    "ONU details",
    "History",
    "ONU WAN Interfaces",
    "ONU LAN Interfaces status",
    "Realtime VLAN info",
    "MACs on OLT from this ONU",
)
RUNNING_BLOCKS = ("interface gpon-olt", "interface gpon-onu", "pon-onu-mng")
SOFTWARE_BLOCKS = ("ONU Details", "Features reported by ONU", "Software Region")

# Baris sisa sesi CLI yang bukan isi jawaban: echo command, prompt, paging.
_NOISE_RE = re.compile(
    r"^\s*(?:[\w.\-]+(?:\([\w\-/:]+\))?[#>]\s*.*|show\s+.*|Building configuration\.\.\."
    r"|--More--|\x1b\[[0-9;]*[A-Za-z])\s*$",
    re.I,
)
# Awalan prompt untuk menyelamatkan galat tergabung prompt dari
# pembuangan _NOISE_RE (putaran 323 D4), bentuk yang sama
# dengan _PROMPT_PREFIX_RE errors.py.
_PROMPT_MERGED_RE = re.compile(r"^[\w.\-]+(?:\([^)]*\))?#\s*")


def clean_output(raw: str) -> str:
    """Buang echo command/prompt/paging, rapikan baris kosong berulang.

    Isi jawaban device TIDAK diubah: tidak ada field yang ditambah, dihapus, atau
    dinormalisasi nilainya.
    """
    lines = [ln.rstrip() for ln in (raw or "").replace("\r", "").split("\n")]
    kept: list[str] = []
    for line in lines:
        if _NOISE_RE.match(line):
            # Galat device yang tergabung satu baris dengan
            # prompt (putaran 323 D4): baris prompt dibuang
            # utuh membuat "%Error ..." sesudah prompt hilang
            # dan blok laporan menjawab "not reported"
            # padahal device menolak. Sisa sesudah prompt yang
            # berbentuk galat dipertahankan sebagai baris;
            # echo perintah biasa tetap dibuang.
            prompt = _PROMPT_MERGED_RE.match(line.lstrip())
            if prompt:
                rest = line.lstrip()[prompt.end():]
                if rest and is_error_output(rest, ZTE_ERROR_PATTERNS):
                    kept.append(rest)
            continue
        if not line.strip() and (not kept or not kept[-1].strip()):
            continue
        kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept)


def block_text(raw: str) -> str:
    """Isi satu blok: teks device apa adanya, atau penanda tidak dilaporkan.

    Pesan error device (`%Error …`) DITAMPILKAN apa adanya — itu jawaban nyata dan
    lebih berguna daripada menyembunyikannya.
    """
    cleaned = clean_output(raw)
    if not cleaned.strip():
        return NOT_REPORTED
    if is_error_output(cleaned, ZTE_ERROR_PATTERNS):
        return cleaned.strip()
    return cleaned


def render(blocks: list[tuple[str, str]]) -> str:
    """Judul blok + isi, dipisah satu baris kosong (format sama dengan contoh user)."""
    return "\n\n".join(f"{title}\n{body}" for title, body in blocks).strip()


# --- Status (7 blok terformat) ------------------------------------------------------

def _kv_map(text: str) -> dict[str, str]:
    """Peta label -> nilai dari baris `Label: nilai` (label boleh berindentasi,
    spasi sebelum titik dua ditoleransi seperti keluaran equip). Baris tanpa
    titik dua dilewati.

    Label duplikat bernilai sama adalah satu nilai sah; label yang
    sama dengan dua nilai BERBEDA adalah konflik dan label itu
    dikeluarkan dari peta (tidak terbaca), pola _unique_map yang
    sama dengan parser lain (putaran 68): baris pertama menang
    diam-diam bisa membuat fase state basi menandai ONU online
    padahal baris keduanya menyatakan offline, dan serial ganda
    yang bertentangan tidak boleh dipilihkan salah satu."""
    pairs = []
    for line in clean_output(text).split("\n"):
        m = re.match(r"^\s*([A-Za-z][^:]{1,40}?)\s*:\s*(.*)$", line)
        if m:
            pairs.append((m.group(1).strip().lower(), m.group(2).strip()))
    out, _conflicted = _unique_map(pairs)
    return out


# --- Atenuasi optik: satu parser bersama laporan Status + refresh detail ---
# Batas daya satu sumber untuk semua jalur teks CLI (D14-8/9): Rx GPON
# nyata selalu negatif (0.00 dari CLI = belum terukur), Tx laser berorde
# 0..+5 dBm dengan batas longgar penolak sentinel. Atenuasi serat GPON
# berorde puluhan dB; di luar 0..60 bukan pengukuran.
RX_DBM_MIN, RX_DBM_MAX = -40.0, -0.01
TX_DBM_MIN, TX_DBM_MAX = -10.0, 15.0
ATTENUATION_DB_MIN, ATTENUATION_DB_MAX = 0.0, 60.0

# Token angka daya harus utuh: sesudah angka hanya satuan dBm
# (dengan/tanpa kurung) atau akhir token. Awalan numerik tanpa
# batas menerima token rusak "-2.2e1" sebagai -2.2 dan
# "-22.11.99" sebagai -22.11 (putaran 179 D6); perangkat
# merender desimal polos, bentuk lain adalah keluaran rusak.
# Digit ASCII saja, bukan \d (putaran 307 D1): \d pada str
# menerima digit desimal Unicode (mis. Arab-Indic) dan float()
# menerimanya sebagai pengukuran, jadi token rusak
# "-٢٢.11" tersimpan sebagai Rx -22.11 dBm alih-alih tidak
# terbaca — disiplin yang sama dengan _as_float (305 D5) dan
# _snmp_int/_small_int di jalur numerik lain.
_DBM_NUMBER_RE = re.compile(
    r"^\s*([-+]?[0-9]+(?:\.[0-9]+)?)\s*(?:dbm|\(dbm\))?\s*$", re.I)


def dbm_float(raw: str | None, kind: str) -> float | None:
    """Token daya CLI ("-22.11dBm", "-22.106(dbm)", "-22.11") -> dBm sah.

    kind "rx" memakai batas Rx, "tx" batas Tx. Nilai non-finite, di luar
    batas, atau tanpa angka di awal = None (tidak terbaca), sama seperti
    decoder refresh detail yang mendelegasikan ke sini.
    """
    if not raw:
        return None
    m = _DBM_NUMBER_RE.match(raw)
    if not m:
        return None
    try:
        value = float(m.group(1))
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    value = round(value, 2)
    lo, hi = (RX_DBM_MIN, RX_DBM_MAX) if kind == "rx" else (TX_DBM_MIN, TX_DBM_MAX)
    return value if lo <= value <= hi else None


def _attenuation_float(raw: str | None) -> float | None:
    if not raw:
        return None
    m = _DBM_NUMBER_RE.match(raw)
    if not m:
        return None
    try:
        value = float(m.group(1))
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    value = round(value, 2)
    return value if ATTENUATION_DB_MIN <= value <= ATTENUATION_DB_MAX else None


@dataclass(frozen=True)
class AttenuationReading:
    """Hasil parse `show pon power attenuation` untuk kedua konsumen.

    rx/tx/olt_rx/olt_tx adalah nilai tervalidasi; raw_* token device
    pemenangnya untuk render tabel apa adanya. parsed = keempat sel daya
    punya token (tabel bisa dirender, sel tak sah tampil N/A).
    """

    rx: float | None
    tx: float | None
    olt_rx: float | None
    olt_tx: float | None
    att_up: float | None
    att_down: float | None
    raw_rx: str | None
    raw_tx: str | None
    raw_olt_rx: str | None
    raw_olt_tx: str | None
    raw_att_up: str | None
    raw_att_down: str | None
    parsed: bool


# Batas token sesudah angka: "Rx: -2.2e1" dan "-22.11.99"
# adalah token rusak, bukan -2.2 dan -22.11 (putaran 179 D6).
# Koma desimal dan akhiran huruf bukan satuan juga token rusak
# (putaran 333 D1): "-22,11" sebelumnya terbaca -22 dan
# "-20.11abc" terbaca -20.11, mengarang pengukuran dari
# keluaran yang tidak utuh. Akhir token yang sah hanya akhir
# baris, spasi, pemisah ,/; yang tidak diikuti digit, kurung
# tutup, atau satuan dbm/db (berkurung atau polos).
_ATT_TOKEN_END = r"(?=$|[\s;\)\]]|,(?![0-9])|\(dbm?\)|dbm?(?![A-Za-z]))"
_ATT_RX_TOKEN_RE = re.compile(
    r"\bRx\s*:\s*([-+]?[0-9]+(?:\.[0-9]+)?)" + _ATT_TOKEN_END, re.I)
_ATT_TX_TOKEN_RE = re.compile(
    r"\bTx\s*:\s*([-+]?[0-9]+(?:\.[0-9]+)?)" + _ATT_TOKEN_END, re.I)
# Token atenuasi wajib utuh seperti token Rx/Tx di atas
# (putaran 236 D1): tanpa batas, token rusak "1e2(dB)" terbaca
# atenuasi 2.0 dan "-22.11.99(dB)" terbaca 11.99 — awalan/ekoran
# numerik token rusak mengarang nilai atenuasi pada tabel laporan.
# Perangkat merender desimal polos sebelum "(dB)".
_ATT_DB_TOKEN_RE = re.compile(
    # Koma di lookbehind (333 D1): "25,00(dB)" koma desimal
    # sebelumnya terbaca dari fragmen "00" menjadi atenuasi 0.0.
    r"(?<![0-9.,eE])([-+]?[0-9]+(?:\.[0-9]+)?)"
    r"(?![0-9.])(?!,[0-9])(?![eE][+-]?[0-9])\s*\(dB\)",
    re.I)


def _resolve_dbm(candidates: list[str], kind: str) -> tuple[float | None, str | None]:
    """Kandidat token satu sel -> (nilai, token pemenang).

    Token tak sah (0.00, sentinel) dilewati supaya format cadangan bisa
    mengisi; dua nilai sah yang berbeda = konflik, sel tidak ter-resolve
    (None), bukan first/last-wins diam-diam (pola D14-4).
    """
    valids = [(v, t) for t in candidates if (v := dbm_float(t, kind)) is not None]
    if not valids:
        return None, None
    first_value, first_token = valids[0]
    if any(v != first_value for v, _ in valids[1:]):
        return None, None
    return first_value, first_token


def _resolve_attenuation(candidates: list[str]) -> tuple[float | None, str | None]:
    valids = [(v, t) for t in candidates if (v := _attenuation_float(t)) is not None]
    if not valids:
        return None, None
    first_value, first_token = valids[0]
    if any(v != first_value for v, _ in valids[1:]):
        return None, None
    return first_value, first_token


def parse_attenuation(output: str) -> AttenuationReading:
    """Parse keluaran `show pon power attenuation` sekali untuk semua jalur.

    Bentuk yang diterima: baris arah `up`/`down` dan `1310nm`/`1490nm`
    dengan pasangan Rx/Tx urutan bebas (up Rx = Rx OLT, up Tx = Tx ONU;
    down Tx = Tx OLT, down Rx = Rx ONU; Tx OLT tidak pernah menjadi Tx
    ONU), plus label key:value `OltRxOnuTx`/`OnuRxOltTx` sebagai pengisi
    sel yang belum terbaca. Atenuasi (dB) per arah ikut terbaca.
    """
    cells: dict[str, list[str]] = {"rx": [], "tx": [], "olt_rx": [], "olt_tx": []}
    atts: dict[str, list[str]] = {"up": [], "down": []}
    for line in clean_output(output).splitlines():
        low = line.strip().lower()
        direction = None
        if re.match(r"up\b", low) or low.startswith("1310nm"):
            direction = "up"
        elif re.match(r"down\b", low) or low.startswith("1490nm"):
            direction = "down"
        if direction is not None:
            # Semua token baris ini dikumpulkan, bukan hanya yang
            # pertama (putaran 218 D3): baris arah yang memuat dua
            # token Rx/Tx/atenuasi berbeda (baris gema tergabung)
            # sebelumnya first-wins diam-diam, melewati deteksi
            # konflik _resolve_dbm/_resolve_attenuation yang memang
            # ada untuk itu. Token ganda bernilai sama tetap
            # ter-resolve seperti sebelumnya.
            rx_tokens = [m.group(1) for m in _ATT_RX_TOKEN_RE.finditer(line)]
            tx_tokens = [m.group(1) for m in _ATT_TX_TOKEN_RE.finditer(line)]
            att_tokens = [m.group(1) for m in _ATT_DB_TOKEN_RE.finditer(line)]
            if direction == "up":
                cells["olt_rx"].extend(rx_tokens)
                cells["tx"].extend(tx_tokens)
            else:
                cells["olt_tx"].extend(tx_tokens)
                cells["rx"].extend(rx_tokens)
            atts[direction].extend(att_tokens)
            continue
        if ":" not in line:
            continue
        label, _, value = line.partition(":")
        norm = re.sub(r"[\s\-_]", "", label.strip().lower())
        # Token pertama nilai dinilai utuh: nilai bisa memuat
        # teks lanjutan ("-18.24(dbm)   Up   Rx : ..."), tetapi
        # token rusak ("-2.2e1") tidak boleh terbaca awalan
        # numeriknya (putaran 179 D6).
        _parts = value.strip().split()
        token_m = _DBM_NUMBER_RE.match(_parts[0]) if _parts else None
        if not token_m:
            continue
        token = token_m.group(1)
        # Urutan cek penting: "OltRxOnuTx" memuat oltrx dan onutx,
        # nilainya Rx OLT; "OnuRxOltTx" nilainya Rx ONU.
        if "oltrx" in norm:
            cells["olt_rx"].append(token)
        elif "onurx" in norm:
            cells["rx"].append(token)
        elif "onutx" in norm:
            cells["tx"].append(token)
        elif "olttx" in norm:
            cells["olt_tx"].append(token)
    rx, raw_rx = _resolve_dbm(cells["rx"], "rx")
    tx, raw_tx = _resolve_dbm(cells["tx"], "tx")
    olt_rx, raw_olt_rx = _resolve_dbm(cells["olt_rx"], "rx")
    olt_tx, raw_olt_tx = _resolve_dbm(cells["olt_tx"], "tx")
    att_up, raw_att_up = _resolve_attenuation(atts["up"])
    att_down, raw_att_down = _resolve_attenuation(atts["down"])
    return AttenuationReading(
        rx=rx, tx=tx, olt_rx=olt_rx, olt_tx=olt_tx,
        att_up=att_up, att_down=att_down,
        raw_rx=raw_rx, raw_tx=raw_tx, raw_olt_rx=raw_olt_rx, raw_olt_tx=raw_olt_tx,
        raw_att_up=raw_att_up, raw_att_down=raw_att_down,
        parsed=all(cells[cell] for cell in ("rx", "tx", "olt_rx", "olt_tx")),
    )


def optical_block(attenuation: str, olt_rx_dbm: float | None) -> str:
    """Blok 1: tabel gelombang 1310/1490 dari `show pon power attenuation`.

    Nilai dari parser bersama parse_attenuation, diteruskan apa adanya
    (token device); sel tak sah/konflik tampil N/A. Bila tabel tidak
    ter-parse, jatuh ke teks device + baris Rx OLT SNMP bila ada.
    """
    reading = parse_attenuation(attenuation)
    if reading.parsed:
        def _cell(value: float | None, raw: str | None) -> str:
            return f"{raw}(dbm)" if value is not None and raw else "N/A"

        def _att_cell(value: float | None, raw: str | None) -> str:
            return f"{raw}(dB)" if value is not None and raw else "N/A"

        up_rx = "Rx :" + _cell(reading.olt_rx, reading.raw_olt_rx)
        up_tx = "Tx:" + _cell(reading.tx, reading.raw_tx)
        down_tx = "Tx :" + _cell(reading.olt_tx, reading.raw_olt_tx)
        down_rx = "Rx:" + _cell(reading.rx, reading.raw_rx)
        rows = [
            f"{'Wavelength':<12}{'OLT':<22}{'ONU':<21}Attenuation",
            f"{'1310nm':<12}{up_rx:<22}{up_tx:<21}{_att_cell(reading.att_up, reading.raw_att_up)}",
            f"{'1490nm':<12}{down_tx:<22}{down_rx:<21}{_att_cell(reading.att_down, reading.raw_att_down)}",
        ]
        return "\n".join(rows)
    body = block_text(attenuation)
    if olt_rx_dbm is None:
        return body
    line = f"1310nm OLT Rx for this ONU: {olt_rx_dbm:.2f} (dBm) [SNMP]"
    return line if body == NOT_REPORTED else f"{body}\n{line}"


def details_block(detail_info: str, equip: str = "") -> str:
    """Blok 2: daftar field ONU details (urutan contoh pemilik).

    Vendor ID / HW Version / SW Version / Detected ONU type dari `remote-onu equip`
    (Vendor ID fallback 4 huruf pertama serial, turunan baku SN GPON);
    sisanya dari `detail-info`. Field kosong tidak ditulis. Tanpa serial
    ter-parse = jatuh ke teks device apa adanya.
    """
    detail = _kv_map(detail_info)
    # Serial dinilai parse_detail_serial (validasi bentuk +
    # konflik): serial rusak tidak boleh menghasilkan Vendor
    # ID turunan dan blok terformat seolah identitas sah
    # (putaran 179 D17). Tidak ter-parse = teks perangkat apa
    # adanya, sama seperti serial absen.
    serial = parse_detail_serial(detail_info) or ""
    if not serial:
        return block_text(detail_info)
    eq = _kv_map(equip)
    fields = [
        ("Vendor ID", eq.get("vendor id") or serial[:4]),
        # Label "Version" equip adalah firmware aktif ONU
        # (software), bukan revisi hardware (semantik
        # _parse_equip, transkrip SBI 2026-10-24): menampilkannya
        # sebagai HW Version menyesatkan operator (putaran 260).
        # HW hanya dari label hardware eksplisit; Model tetap
        # tampil sebagai Detected ONU type di bawah.
        ("HW Version", eq.get("hardware version")
         or eq.get("hw version", "")),
        ("SW Version", eq.get("software version")
         or eq.get("sw version") or eq.get("version", "")),
        ("Detected ONU type", eq.get("model", "")),
        ("Name", detail.get("name", "")),
        ("Type", detail.get("type", "")),
        ("State", detail.get("state", "")),
        ("Current channel", detail.get("current channel", "")),
        ("Admin state", detail.get("admin state", "")),
        ("Phase state", detail.get("phase state", "")),
        ("Serial number", serial),
        ("Description", detail.get("description", "")),
        ("ONU Status", detail.get("onu status", "")),
        ("ONU Distance", _distance_cell(detail.get("onu distance", ""))),
        ("Online Duration", _duration_cell(detail.get("online duration", ""))),
    ]
    return "\n".join(f"{label + ':':<21}{value}" for label, value in fields if value)


_HISTORY_ROW_RE = re.compile(
    r"^\s*(\d+)\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(.*)$", re.M)
_HISTORY_OFFLINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s*(.*)$")
_HISTORY_CAUSES = {"LOSi": "Optical Interference", "DyingGasp": "Power Fail"}


def _history_dt(text: str):
    """Cap waktu histori sebagai datetime kalender sah, atau None.

    Sentinel 0000-00-00 00:00:00 adalah penanda "sedang online"
    pada kolom offline dan bukan waktu authpass yang sah
    (303 D5); datetime menolaknya bersama tanggal mustahil
    lain (bulan 99, jam 99)."""
    from datetime import datetime

    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def history_block(detail_info: str) -> str:
    """Blok 3: tabel histori authpass/offline dari `detail-info` yang sama.

    Baris offline `0000-00-00 00:00:00` berarti ONU sedang online. Sebab
    `LOSi`/`DyingGasp` dipetakan ke istilah contoh pemilik; sebab lain apa
    adanya. Tanpa baris histori ter-parse = NOT_REPORTED.
    """
    # Nomor histori yang sama dua kali: baris identik adalah
    # satu riwayat sah; nomor sama dengan isi berbeda adalah
    # konflik dan nomor itu dikeluarkan (tidak terbaca),
    # bukan dua sebab bertentangan tampil bersamaan
    # (putaran 224 D2, pola parser port-status/kartu).
    by_num: dict[int, str] = {}
    conflicted: set[int] = set()
    for num, authpass, rest in _HISTORY_ROW_RE.findall(clean_output(detail_info)):
        n = _small_int(num, 1, 9999)
        if n is None or n in conflicted:
            continue
        # Cap waktu wajib tanggal kalender sungguhan (303 D5):
        # regex hanya menuntut bentuk, jadi "2026-99-99
        # 99:99:99" dan authpass sentinel 0000-00-00 tampil
        # sebagai riwayat perangkat. Baris ber-cap mustahil
        # tidak terbaca, sama seperti baris rusak lain.
        auth_dt = _history_dt(authpass)
        if auth_dt is None:
            continue
        rest = rest.strip()
        off = _HISTORY_OFFLINE_RE.match(rest)
        if off and off.group(1) != "0000-00-00 00:00:00":
            off_dt = _history_dt(off.group(1))
            if off_dt is None or off_dt < auth_dt:
                continue
            cause_raw = off.group(2).strip()
            # Sebab kosong dari perangkat = ONU berhenti merespons tanpa
            # sebab optik/dying-gasp yang dilaporkan (prototipe putaran 17).
            cause = _HISTORY_CAUSES.get(cause_raw, cause_raw or "Not responding")
            row = f"{n:>2}   {authpass}    {off.group(1):<24}{cause}".rstrip()
        elif off or rest.startswith("ONU is currently online"):
            row = f"{n:>2}   {authpass}    ONU is currently online"
        else:
            continue
        existing = by_num.get(n)
        if existing is not None and existing != row:
            conflicted.add(n)
            by_num.pop(n, None)
        else:
            by_num[n] = row
    rows = list(by_num.values())
    if not rows:
        return NOT_REPORTED
    header = "     Authpass Time          OfflineTime             Cause"
    return "\n".join([header, *rows])


def _host_field(block: str, label: str) -> str:
    # Baris label yang sama dua kali dengan nilai berbeda adalah
    # klaim bertentangan: field tidak terbaca (kosong), bukan
    # baris pertama menang diam-diam (pola _kv_map putaran 71).
    values = re.findall(rf"{re.escape(label)}:\s*(\S+)", block, re.I)
    distinct = set(values)
    return values[0] if len(distinct) == 1 else ""


_PPPOE_NAT_RE = re.compile(r"^\s*pppoe\s+(\d+)\s+nat\s+(\w+)", re.I | re.M)
_PPPOE_INDEX_RE = re.compile(r"^\s*pppoe\s+(\d+)\b", re.I | re.M)


def _pppoe_wan_claim(running: str) -> tuple[int | None, str | None]:
    """(WAN ID, NAT) PPPoE dari baris pppoe running-config.

    Klaim dinilai utuh (putaran 224 D1): indeks pppoe adalah
    WAN ID-nya (baris tanpa token nat tetap menunjuk indeks
    itu, bukan WAN 1 karangan), indeks tunggal sah 1..64, dan
    klaim NAT konsisten (satu pasangan indeks/nilai, nilai
    enable/disable). Indeks ganda berbeda, NAT bertentangan,
    nilai NAT mustahil, atau indeks di luar domain adalah
    tidak terbaca (None, None) — bukan klaim pertama menang
    yang lalu menyatakan connected dari host yang salah."""
    indices: set[int] = set()
    unreadable = False
    for raw in _PPPOE_INDEX_RE.findall(running or ""):
        idx = _small_int(raw, 1, 64)
        if idx is None:
            unreadable = True
        else:
            indices.add(idx)
    nat_claims: set[tuple[int, str]] = set()
    for raw_idx, raw_nat in _PPPOE_NAT_RE.findall(running or ""):
        idx = _small_int(raw_idx, 1, 64)
        nat = raw_nat.lower()
        if idx is None or nat not in ("enable", "disable"):
            unreadable = True
        else:
            nat_claims.add((idx, nat))
    if unreadable or len(indices) != 1:
        return None, None
    wan_id = indices.pop()
    if not nat_claims:
        return wan_id, None
    if len(nat_claims) != 1:
        return None, None
    (nat_idx, nat), = nat_claims
    if nat_idx != wan_id:
        return None, None
    return wan_id, nat


def _pppoe_lines(running: str,
                 active: dict[int, bool | None] | None) -> list[str]:
    """Baris blok PPPoE laporan WAN (satu definisi wan_block dan
    wan_block_offline). `active` None berarti ONU offline:
    status disconnected apa adanya. Klaim WAN/NAT tidak
    terbaca tampil tidak terbaca, bukan connected karangan.
    Nilai host None atau host absen dari peta adalah tidak
    terbaca (putaran 291 D16): bentuk lama menyamakannya
    dengan disconnected, jadi host berkonflik/ber-IP tidak
    sah/absen dilaporkan putus padahal keadaannya tidak
    diketahui."""
    pppoe = parse_pppoe(running)
    if not pppoe:
        return []
    wan_id, nat = _pppoe_wan_claim(running)
    lines = ["", f"{'PPPoE WAN:':<18}"
             f"{wan_id if wan_id is not None else 'unreadable'}"]
    if nat:
        lines.append(f"{'NAT:':<18}{nat}")
    lines.append(f"{'Username:':<18}{pppoe[0] or 'unreadable'}")
    if active is None:
        status = "disconnected"
    elif wan_id is None or active.get(wan_id) is None:
        status = "unreadable"
    else:
        status = "connected" if active[wan_id] else "disconnected"
    lines.append(f"{'Status:':<18}{status}")
    return lines


def wan_block(ip_host: str, running: str = "") -> str:
    """Blok 4: WAN per host dari `remote-onu ip-host` + blok PPPoE.

    Host aktif (Current IP bukan 0.0.0.0) ditulis lengkap (MAC, IPv4, mask,
    gateway, DNS 1); host kosong hanya baris WAN ID. Blok PPPoE dari baris
    `pppoe N nat ... user ...` running-config: status connected bila host
    N punya IP aktif. Tanpa blok host ter-parse = teks device apa adanya.
    """
    blocks = list(_HOST_BLOCK_RE.finditer(clean_output(ip_host)))
    if not blocks:
        return block_text(ip_host)
    claims = _host_ip_claims(ip_host)
    if not claims:
        # Blok host ada tetapi tidak satu pun Host ID-nya sah
        # (0 atau di luar 1..64, putaran 303 D4): tanpa cabang
        # ini lines tetap kosong dan seksi WAN laporan tampil
        # kosong tanpa penjelasan. Teks device apa adanya,
        # sama seperti jalur tanpa blok host.
        return block_text(ip_host)
    lines: list[str] = []
    active: dict[int, bool | None] = {}
    for host_id, info in claims.items():
        body = info["body"]
        ip = info["ip"] or ""
        # Host berkonflik (dua klaim IP berbeda untuk Host ID yang
        # sama): tidak terbaca, tampil hanya WAN ID seperti host
        # kosong dan status PPPoE tidak diklaim connected dari
        # klaim yang bertentangan. Tiga keadaan dibedakan untuk
        # status PPPoE (putaran 291 D16): konflik atau IP tidak
        # sah = tidak terbaca (None); host terbaca ber-IP
        # 0.0.0.0/kosong = disconnected sah (False); IP sah =
        # connected (True).
        if info["conflicted"]:
            active[host_id] = None
        elif _valid_host_ip(ip) is not None:
            active[host_id] = True
        elif ip.strip() in ("", "0.0.0.0", "255.255.255.255"):
            active[host_id] = False
        else:
            active[host_id] = None
        is_active = active[host_id] is True
        lines.append(f"{'WAN ID:':<18}{host_id}")
        if not is_active:
            continue
        # Field host divalidasi seperti IP-nya: mask/gateway/DNS
        # mustahil dari keluaran rusak tidak tampil sebagai
        # fakta laporan (putaran 179 D15); field tidak sah
        # kosong dan tidak ditulis, sama seperti field absen.
        # parse_netmask bersama (putaran 497 D1): token
        # prefix polos "24" bukan mask titik render
        # perangkat, tidak dikarang menjadi 255.255.255.0.
        mask = parse_netmask(_host_field(body, "Current mask")) or ""
        for label, value in (
            ("MAC address", _valid_mac(_host_field(body, "MAC address"))),
            ("IPv4 address", ip),
            ("Subnet mask", mask),
            ("Default gateway",
             _valid_host_ip(_host_field(body, "Current gateway")) or ""),
            ("DNS server 1",
             _valid_host_ip(_host_field(body, "Current primary DNS")) or ""),
        ):
            if value:
                lines.append(f"{label + ':':<18}{value}")
    lines.extend(_pppoe_lines(running, active))
    return "\n".join(lines)


_ETH_BLOCK_RE = re.compile(r"Interface\s*:\s*(eth_\S+)(.*?)(?=Interface\s*:|$)", re.I | re.S)
# re.I (599): baris tabel ETH_0/1 adalah klaim port yang sama;
# pola peka huruf membuangnya diam-diam dan klaim alias lain
# tampil sebagai satu-satunya kebenaran.
_ETH_ROW_RE = re.compile(r"^(eth_\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$",
                         re.M | re.I)
_ETH_PORT_RE = re.compile(r"eth_0/([0-9]{1,2})", re.I)


def _canonical_eth_port(token: str) -> str | None:
    """Token port eth laporan -> nama kanonis eth_0/1..24, atau None.

    Bentuk UNI perangkat eth_0/1..24 (batas eth_uni builder):
    "eth_abc" dan "eth_0/999" adalah token rusak keluaran
    perangkat, bukan port LAN terparse (putaran 317 D5,
    disiplin sel yang sama dengan Speed/Admin/Max-frame di
    baris yang sama). Alias "eth_0/01" dan "ETH_0/1" menunjuk
    UNI yang sama dengan "eth_0/1" (putaran 599): kunci
    duplikat laporan wajib bentuk kanonis ini, bukan token
    mentah, supaya klaim bertentangan untuk port yang sama
    terkonflik dan alias identik menyatu satu baris."""
    match = _ETH_PORT_RE.fullmatch(token or "")
    if match is None:
        return None
    number = _small_int(match.group(1), 1, 24)
    return f"eth_0/{number}" if number is not None else None


def _valid_eth_port(token: str) -> bool:
    return _canonical_eth_port(token) is not None


def _eth_ports(eth: str) -> list[tuple[str, str, str, str, str]]:
    """(port, speed, admin, max-frame, changes) dari keluaran interface eth,
    bentuk blok per interface maupun bentuk tabel."""
    text = clean_output(eth)
    ports: list[tuple[str, str, str, str, str]] = []
    for raw_port, body in _ETH_BLOCK_RE.findall(text):
        port = _canonical_eth_port(raw_port)
        if port is None:
            continue
        kv = _kv_map(body)
        ports.append((
            port,
            kv.get("speed config") or kv.get("speed status", ""),
            kv.get("admin status", ""),
            kv.get("max frame", ""),
            kv.get("status changes", ""),
        ))
    if not ports:
        ports = [(port, *row[1:]) for row in _ETH_ROW_RE.findall(text)
                 if (port := _canonical_eth_port(row[0])) is not None]
    # Port yang sama dua kali (putaran 224 D2): baris identik
    # adalah satu port sah; dua baris berbeda untuk port yang
    # sama adalah konflik dan port itu dikeluarkan (tidak
    # terbaca), bukan dua baris bertentangan tampil bersamaan
    # atau dipilihkan salah satu diam-diam.
    by_port: dict[str, tuple[str, str, str, str, str]] = {}
    conflicted: set[str] = set()
    for row in ports:
        port = row[0]
        if port in conflicted:
            continue
        existing = by_port.get(port)
        if existing is not None and existing != row:
            conflicted.add(port)
            by_port.pop(port, None)
        else:
            by_port[port] = row
    return list(by_port.values())


def _max_frame_cell(token: str) -> str:
    """Max-frame laporan: hanya digit dalam rentang frame sah.

    Dinilai _small_int (putaran 303 D3): isdigit()+int() polos
    meledakkan ValueError pada digit Unicode ('²') dan token
    5000 digit, menjatuhkan seluruh laporan Status ONU."""
    return token if _small_int(token, 64, 65535) is not None\
        else ("--" if token else token)


def _changes_cell(token: str) -> str:
    """Status changes laporan: hanya hitungan digit non-negatif.

    Batas atas longgar lewat _small_int (303 D3): hitungan
    perubahan status sah berorde kecil; token digit raksasa
    atau non-ASCII adalah token rusak, bukan hitungan."""
    return token if _small_int(token, 0, 999_999_999) is not None\
        else ("--" if token else token)


_SPEED_CELL_RE = re.compile(r"(?i)([0-9]{1,6})(m|g)?")
_SPEED_MBPS = frozenset(
    {10, 100, 1000, 2500, 5000, 10000, 25000, 40000, 100000})
_ADMIN_CELLS = frozenset(
    {"lock", "unlock", "enable", "disable", "enabled", "disabled"})
_VLAN_MODE_CELLS = frozenset(
    {"tag", "untag", "hybrid", "trunk", "transparent"})
_MAC_TYPE_CELLS = frozenset({"dynamic", "static"})
_MAC_PORT_RE = re.compile(r"(?:gpon-onu|eth)_\S{1,24}")
_DISTANCE_RE = re.compile(r"\d{1,7}m")
_DURATION_PART_RE = re.compile(r"\d+[dhms]")


def _speed_cell(token: str) -> str:
    """Speed laporan: kosakata kecepatan perangkat saja.

    Bentuk sah dari transkrip repo: "auto" dan angka Mbps
    ("100"); sufiks M/G diterima sebagai bentuk angka yang
    sama, dengan nilai dalam himpunan kecepatan Ethernet
    wajar ("99999" bukan kecepatan port). Token lain
    ("abc", "1e2", "-5") adalah token rusak perangkat,
    bukan kecepatan: meneruskannya menyajikan karangan
    sebagai fakta terparse di kolom Speed, pola yang sama
    dengan sel numerik (putaran 301 D2)."""
    if token.lower() == "auto":
        return token
    match = _SPEED_CELL_RE.fullmatch(token)
    if match:
        value = int(match.group(1))
        suffix = (match.group(2) or "").lower()
        mbps = value * 1000 if suffix == "g" else value
        if mbps in _SPEED_MBPS:
            return token
    return "--" if token else token


def _mac_port_cell(token: str) -> str:
    """Port laporan MAC: bentuk interface perangkat saja
    (gpon-onu_.../eth_0/<1..24>), token lain tampil "--".
    Sisi eth dinilai _canonical_eth_port yang sama dengan blok
    LAN/VLAN (317 D5): "eth_abc" cocok pola eth_\\S+ lama
    dan tampil sebagai port terparse. Alias eth tampil
    kanonis (599), sama seperti baris LAN/VLAN-nya."""
    if token and _MAC_PORT_RE.fullmatch(token):
        if not token.lower().startswith("eth_"):
            return token
        canonical = _canonical_eth_port(token)
        if canonical is not None:
            return canonical
    return "--" if token else token


def _distance_cell(token: str) -> str:
    """ONU Distance laporan: jarak meter bentuk "1832m"
    dari transkrip; bentuk lain tampil "--".

    Nilai dibatasi 1..100000 m (303 D3, batas yang sama dengan
    MAX_DISTANCE_M driver): "9999999m" dan "0m" bukan jarak
    GPON yang terukur, melainkan token rusak/sentinel."""
    if token and _DISTANCE_RE.fullmatch(token)\
            and _small_int(token[:-1], 1, 100_000) is not None:
        return token
    return "--" if token else token


def _duration_cell(token: str) -> str:
    """Online Duration laporan: gugus durasi "3h 04m 31s"
    dari transkrip; bentuk lain tampil "--".

    Tiap komponen dibatasi lewat _small_int (303 D3): komponen
    digit raksasa ("999999999999999999h") bukan durasi online
    yang terukur. Batas per komponen longgar (hari bisa
    berorde ribuan pada ONU lama), yang ditolak hanya bentuk
    mustahil/token rusak."""
    if token and all(
            _DURATION_PART_RE.fullmatch(part)
            and _small_int(part[:-1], 0, 999_999) is not None
            for part in token.split()):
        return token
    return "--" if token else token


def _vocab_cell(token: str, vocab: frozenset) -> str:
    """Sel kosakata laporan: hanya kata kosakata perangkat
    yang dikenal (Admin lock/unlock, Mode VLAN
    tag/hybrid/trunk/transparent dari sintaks vlan port
    driver, Type MAC Dynamic) diteruskan; token di luar
    kosakata adalah token rusak dan tampil "--", bukan
    fakta terparse (putaran 301 D2). Kosong tetap kosong
    (perangkat tidak melaporkan)."""
    if token and token.lower() in vocab:
        return token
    return "--" if token else token


def lan_block(eth: str) -> str:
    """Blok 5: tabel port LAN dari `remote-onu interface eth`.

    Sel numerik (Max-frame, Status changes) tervalidasi digit:
    token rusak perangkat ("-99", "1e9") tampil "--", bukan
    fakta terparse (putaran 299 D4). Sel kosakata Speed/Admin
    tervalidasi bentuk/kosakatanya dengan aturan yang sama
    (putaran 301 D2)."""
    ports = _eth_ports(eth)
    if not ports:
        return block_text(eth)
    rows = [f"{'Port':<14}{'Speed':<13}{'Admin':<10}{'Max-frame':<11}Status changes"]
    rows += [f"{p:<14}{_speed_cell(s):<13}{_vocab_cell(a, _ADMIN_CELLS):<10}"
             f"{_max_frame_cell(m):<11}{_changes_cell(c)}".rstrip()
             for p, s, a, m, c in ports]
    return "\n".join(rows)


_VLAN_ROW_RE = re.compile(r"^(eth_\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$",
                          re.M | re.I)


def _vlan_id_cell(token: str) -> str:
    """Token VLAN-ID laporan: hanya angka 1..4094 adalah VLAN.

    Bentuk non-digit ("abc", "12a", "-5", "1e2") adalah token
    rusak perangkat, bukan VLAN-ID: meneruskannya apa adanya
    menyajikan karangan sebagai fakta terparse dalam kolom
    VLAN-ID (putaran 299 D4). "--" perangkat sendiri tetap
    "--" lewat cabang yang sama."""
    if token.isdigit() and _valid_vlan(token) is not None:
        return token
    return "--"


def _vlan_list_cell(token: str) -> str:
    """Daftar VLAN laporan: tiap id/rentang divalidasi 1..4094;
    bagian non-digit/rentang rusak menjadi "--" (299 D4)."""
    out: list[str] = []
    for part in token.split(","):
        if part.isdigit():
            out.append(part if _valid_vlan(part) is not None else "--")
        elif re.fullmatch(r"\d+-\d+", part):
            lo, _, hi = part.partition("-")
            lo_v, hi_v = _valid_vlan(lo), _valid_vlan(hi)
            out.append(part if lo_v is not None and hi_v is not None and lo_v <= hi_v else "--")
        else:
            out.append("--")
    return ",".join(out)


def _def_prio_cell(token: str) -> str:
    """Def-Prio laporan: prioritas 802.1p hanya digit 0..7.

    _small_int, bukan isdigit()+int() (303 D3): digit Unicode
    dan token raksasa meledakkan int() polos."""
    return token if _small_int(token, 0, 7) is not None else "--"


def vlan_block(vlan: str, eth: str = "") -> str:
    """Blok 6: tabel VLAN realtime per port eth.

    Firmware ini menolak `remote-onu vlan` (%Error 20202): port eth dikenal
    dari keluaran interface eth, dan mode/VLAN per port memang tidak
    dilaporkan device, jadi barisnya N/A / -- (bukan VLAN karangan).
    Bila perintah suatu saat menjawab tabel, barisnya dirender dengan
    VLAN-ID dan Vlan-list tervalidasi 1..4094 (D14-14).
    """
    text = clean_output(vlan)
    # Interface yang sama dua kali (putaran 224 D2): baris
    # identik satu baris sah; baris berbeda untuk interface
    # yang sama adalah konflik dan interface itu dikeluarkan,
    # pola _eth_ports.
    by_iface: dict[str, tuple] = {}
    conflicted_iface: set[str] = set()
    for raw_row in _VLAN_ROW_RE.findall(text):
        # Interface berbentuk port eth sah saja (317 D5):
        # token eth rusak bukan baris VLAN terparse. Kunci
        # dan tampilannya kanonis (599): alias eth_0/01 dan
        # ETH_0/1 adalah interface yang sama dengan eth_0/1.
        iface = _canonical_eth_port(raw_row[0])
        if iface is None:
            continue
        row = (iface, *raw_row[1:])
        if iface in conflicted_iface:
            continue
        existing = by_iface.get(iface)
        if existing is not None and existing != row:
            conflicted_iface.add(iface)
            by_iface.pop(iface, None)
        else:
            by_iface[iface] = row
    parsed = list(by_iface.values())
    if parsed:
        rows = [f"{'Interface':<14}{'Mode':<12}{'VLAN-ID':<11}{'Def-Prio':<12}Vlan-list"]
        rows += [
            f"{i:<14}{_vocab_cell(m, _VLAN_MODE_CELLS):<12}{_vlan_id_cell(v):<11}"
            f"{_def_prio_cell(d):<12}{_vlan_list_cell(lst)}".rstrip()
            for i, m, v, d, lst in parsed
        ]
        return "\n".join(rows)
    ports = [p for p, *_ in _eth_ports(eth)]
    if not ports:
        return block_text(vlan)
    rows = [f"{'Interface':<14}{'Mode':<12}{'VLAN-ID':<11}{'Def-Prio':<12}Vlan-list"]
    rows += [f"{p:<14}{'N/A':<12}{'--':<11}{'--':<12}--" for p in ports]
    return "\n".join(rows)


_MAC_TOKEN_RE = re.compile(
    r"(?:[0-9a-fA-F]{4}\.){2}[0-9a-fA-F]{4}|(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}")
_MAC_ROW_RE = re.compile(
    r"^([0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}"
    r"|(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2})"
    r"\s+(\d+)\s+(\S+)\s+(\S+)\s+vport\s+(\d+)", re.M)


def _mac_colon(mac: str) -> str:
    if ":" in mac:
        return mac.lower()
    digits = mac.replace(".", "").lower()
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


def _valid_mac(text: str) -> str:
    """MAC laporan apa adanya bila bentuknya sah; bentuk lain = kosong.

    Alternatif kolon lama menerima 17 karakter hex/titik-dua apa pun
    (mis. ":::::::::::::::::"); hanya pasangan hex ber-titik-dua atau
    bentuk titik ZTE yang sah (D14-14). Format device dipertahankan
    (wan_block meneruskan nilai device; mac_block yang mengonversi
    ke kolon sesuai kontrak bloknya). MAC broadcast/multicast
    (bit I/G oktet pertama) dan MAC nol bukan MAC host sumber
    yang sah (putaran 179 D15, kelas unicast yang sama dengan
    IP putaran 176).
    """
    token = (text or "").strip()
    if not _MAC_TOKEN_RE.fullmatch(token):
        return ""
    digits = re.sub(r"[^0-9a-fA-F]", "", token)
    if int(digits[:2], 16) & 1 or digits.lower() == "0" * 12:
        return ""
    return token


def mac_block(macs: str) -> str:
    """Blok 7: tabel MAC dari `show mac gpon onu`, MAC ditulis format kolon.

    VLAN baris divalidasi 1..4094; di luar itu tampil "--", bukan angka
    mustahil yang diklaim ter-parse (D14-14).
    """
    parsed = _MAC_ROW_RE.findall(clean_output(macs))
    # Baris ber-MAC bukan unicast (broadcast/multicast/nol)
    # bukan baris tabel MAC host: dikeluarkan, bukan ditampilkan
    # sebagai fakta (putaran 179 D15). Indeks vport di luar
    # domain 1..512 tampil "--" seperti VLAN mustahil.
    parsed = [row for row in parsed if _valid_mac(row[0])]
    # Port eth alias dikanoniskan sebelum perbandingan baris
    # (599): baris yang hanya berbeda ejaan alias port yang
    # sama adalah klaim identik, bukan konflik.
    parsed = [
        (mac, vlan, typ,
         _canonical_eth_port(port) or port, vc)
        for mac, vlan, typ, port, vc in parsed
    ]
    # MAC yang sama dua kali (putaran 224 D2): baris identik
    # satu baris sah; MAC sama dengan VLAN/port/vport berbeda
    # adalah konflik dan MAC itu dikeluarkan, pola _eth_ports.
    # Kunci memakai bentuk kolon kanonis supaya bentuk titik
    # dan kolon MAC yang sama dinilai satu MAC, dan klaimnya
    # dibandingkan dalam bentuk kanonis yang sama (putaran
    # 608): notasi titik/kolon dan huruf MAC, VLAN/vport
    # berawalan nol, serta huruf tipe adalah alias klaim yang
    # sama, bukan konflik yang mengeluarkan MAC dari tabel.
    # Nilai di luar domain sah tetap dibandingkan mentah,
    # supaya dua token rusak berbeda tidak menyatu diam-diam.
    def claim(row):
        mac, vlan, typ, port, vc = row
        vlan_n = _valid_vlan(vlan)
        vc_n = _small_int(vc, 1, 512)
        return (_mac_colon(mac),
                str(vlan_n) if vlan_n is not None else vlan,
                typ.lower(), port.lower(),
                str(vc_n) if vc_n is not None else vc)

    by_mac: dict[str, tuple] = {}
    conflicted_mac: set[str] = set()
    for row in parsed:
        key = _mac_colon(row[0])
        if key in conflicted_mac:
            continue
        existing = by_mac.get(key)
        if existing is not None and claim(existing) != claim(row):
            conflicted_mac.add(key)
            by_mac.pop(key, None)
        else:
            by_mac[key] = row
    parsed = list(by_mac.values())
    if not parsed:
        return block_text(macs)
    rows = [f"{'Mac address':<20}{'Vlan':<6}{'Type':<10}{'Port':<25}Vc"]
    rows += [
        f"{_mac_colon(mac):<20}{_vlan_id_cell(vlan):<6}"
        f"{_vocab_cell(typ, _MAC_TYPE_CELLS):<10}{_mac_port_cell(port):<25}"
        f"vport {vc if _small_int(vc, 1, 512) is not None else '--'}"
        for mac, vlan, typ, port, vc in parsed
    ]
    return "\n".join(rows)


_HOST_BLOCK_RE = re.compile(r"host\s+id\s*:\s*(\d+)(.*?)(?=host\s+id\s*:|$)", re.I | re.S)
# Pola persis bentuk perangkat, sejajar _FLOW_PRI_RE (putaran
# 323 D2): pola longgar lama menelan klausa vlan pertama pada
# baris ambigu dua VLAN dan mengarang pri 0 pada token pri
# rusak, lalu peta host->VLAN mengklasifikasi IP ke kelas
# yang salah. Baris berbentuk vlan-filter yang gagal pola
# persis menjadi konflik tidak terbaca lewat
# _shaped_unresolved_keys.
_VLANFILTER_PRI_RE = re.compile(
    r"^\s*vlan-filter\s+iphost\s+([0-9]+)"
    r"(?:\s+pri(?:ority)?\s+([0-9]+))?\s+vlan\s+([0-9]+)\s*$",
    re.I | re.M)


def _valid_vlan(text: str) -> int | None:
    """Nomor VLAN 1..4094 dari teks device; di luar itu bukan VLAN."""
    return _small_int(text, 1, 4094)


def _unique_map(pairs) -> tuple[dict, set]:
    """Peta kunci -> nilai dari pasangan berurutan; kunci dengan dua
    nilai BERBEDA adalah konflik dan dikeluarkan dari peta (pola
    D14-12/D20: konflik tidak diselesaikan diam-diam first/last-wins).
    Duplikat bernilai sama tetap satu nilai sah."""
    out: dict = {}
    conflicted: set = set()
    for key, value in pairs:
        if key in conflicted:
            continue
        if key in out and out[key] != value:
            conflicted.add(key)
            del out[key]
        else:
            out[key] = value
    return out, conflicted


def _resolve_pri_vlan(pairs: list[tuple[int, int]]) -> int | None:
    """VLAN pembawa ip-host/WAN dari entri (pri, vlan) satu flow/host.

    Satu flow bisa memuat beberapa entri pri (layanan berprioritas
    yang dipasang CLI operator, mis. voice pri 5 di flow 1): entri
    pri 0 adalah entri bawaan pembawa ip-host/WAN, entri pri lain
    bukan VLAN WAN/manajemen host itu. Aturan: VLAN berbeda tunggal
    menang; selain itu VLAN pri-0 berbeda tunggal menang; selain
    itu (konflik se-pri, atau multi-VLAN tanpa pri 0) ambigu dan
    tidak ter-resolve — bukan first/last-wins."""
    values = {vlan for _pri, vlan in pairs}
    if len(values) == 1:
        return values.pop()
    pri0 = {vlan for pri, vlan in pairs if pri == 0}
    if len(pri0) == 1:
        return pri0.pop()
    return None


def _pri_vlan_map(entries) -> tuple[dict[int, int], set[int]]:
    """Peta kunci -> VLAN dari entri (kunci, pri, vlan) mentah regex.

    Kunci yang tidak ter-resolve (konflik se-pri, multi-VLAN tanpa
    pri 0 tunggal, pri di luar 0..7) masuk himpunan konflik dan
    tidak ada di peta. Pri kosong berarti entri bawaan (pri 0)."""
    grouped: dict[int, list[tuple[int, int]]] = {}
    conflicted: set[int] = set()
    for key_raw, pri_raw, vlan_raw in entries:
        key = _small_int(key_raw, 1, 64)
        if key is None:
            continue
        vlan = _valid_vlan(vlan_raw)
        if vlan is None:
            # Entri VLAN rusak pada flow ini (mis. vlan 4095)
            # mengkonflikkan flow-nya: melewatinya diam-diam
            # mengklasifikasikan flow dari entri sah pertama
            # padahal baris kedua untuk flow yang sama korup
            # (putaran 179 D8, cermin flow_unreadable parser
            # running-state putaran 158).
            conflicted.add(key)
            continue
        pri = 0 if pri_raw in (None, "") else _small_int(pri_raw, 0, 7)
        if pri is None:
            conflicted.add(key)
            continue
        grouped.setdefault(key, []).append((pri, vlan))
    out: dict[int, int] = {}
    for key, pairs in grouped.items():
        if key in conflicted:
            continue
        resolved = _resolve_pri_vlan(pairs)
        if resolved is None:
            conflicted.add(key)
        else:
            out[key] = resolved
    return out, conflicted


# Baris berbentuk flow/gemport-flow/vlan-filter yang tidak terparse
# pola persisnya (token ekstra sesudah vlan, bentuk terpotong)
# adalah baris perangkat yang tidak ter-resolve, bukan baris yang
# tidak ada (putaran 212 D1, pola akuntansi 107 D6/206 D2/209 D1):
# tanpa akuntansi ini kandidat IP manajemen terbaca parsial dan
# sinkron mengosongkan IP manajemen/VLAN WAN yang sebenarnya tidak
# berubah di perangkat. Kunci di luar 1..64 tidak bisa menjadi
# flow/host yang dipasangkan gemport/ip-host (keduanya berbatas
# sama), jadi baris sampah tak teratribusi tetap dilewati.
#
# Bentuk flow dibatasi entri pri/vlan dan baris flow telanjang
# (putaran 233 D1): bentuk lama `flow\s+(\d+)` ikut menangkap
# baris `flow 1 switch switch_0/1` yang ada di setiap stanza
# sehat, sehingga flow 1 selalu berkonflik, flow1_unreadable
# selalu True, sinkron tidak pernah mengosongkan wan_vlan yang
# flow 1-nya benar-benar dicabut perangkat, dan pasangan
# fallback gemport->flow tidak pernah ter-resolve. Baris switch
# adalah subperintah flow lain yang sah, bukan entri pri rusak.
_FLOW_SHAPED_RE = re.compile(
    r"^\s*flow\s+(\d+)(?:\s+(?:pri|vlan)\b|\s*$)", re.I)
_GEM_FLOW_SHAPED_RE = re.compile(r"^\s*gemport\s+(\d+)\s+flow\b", re.I)
_VLANFILTER_SHAPED_RE = re.compile(r"^\s*vlan-filter\s+iphost\s+(\d+)\b", re.I)


def _shaped_unresolved_keys(text: str, shaped_re, strict_re) -> set[int]:
    """Kunci baris berbentuk `shaped_re` yang gagal pola persisnya.

    Pola persis memakai digit ASCII ([0-9]) sedangkan pola
    shaped tetap \\d (putaran 307 D6): baris berdigit Unicode
    ("flow ١ pri 1 vlan 200") gagal pola persis dan masuk
    akuntansi konflik, bukan terbaca "flow 1 tidak ada"
    yang membuat sinkron mengosongkan wan_vlan karangan.
    Kunci berdigit Unicode diatribusikan ke nilai desimalnya
    untuk penanda konflik saja (tidak pernah menjadi nilai
    ter-resolve), pola akuntansi state/uncfg."""
    keys: set[int] = set()
    for line in (text or "").splitlines():
        m = shaped_re.match(line)
        if m and not strict_re.match(line):
            token = m.group(1)
            key = _small_int(token, 1, 64)
            if key is None and token.isdecimal() and len(token) <= 6:
                value = int(token)
                if 1 <= value <= 64:
                    key = value
            if key is not None:
                keys.add(key)
    return keys


def has_shaped_unresolved_line(text: str, shaped_re, strict_re) -> bool:
    """Ada baris berbentuk `shaped_re` yang gagal pola persisnya?

    Varian boolean _shaped_unresolved_keys untuk pemanggil yang
    hanya butuh "keadaan tidak terbaca" tanpa kunci (parser
    running-state upsert): baris berbentuk subperintah tetapi
    terpotong/rusak tidak boleh terbaca sebagai ketiadaan entri,
    karena builder upsert menghitung pencabutan dari entri yang
    terbaca (putaran 233 D2)."""
    return any(
        shaped_re.match(line) and not strict_re.match(line)
        for line in (text or "").splitlines())


def _flow_vlan_map(text: str) -> tuple[dict[int, int], set[int]]:
    """VLAN ter-resolve per flow dari entri `flow F pri P vlan V`."""
    out, conflicted = _pri_vlan_map(_FLOW_PRI_RE.findall(text))
    for key in _shaped_unresolved_keys(text, _FLOW_SHAPED_RE, _FLOW_PRI_RE):
        conflicted.add(key)
        out.pop(key, None)
    return out, conflicted


def _vlanfilter_vlan_map(text: str) -> tuple[dict[int, int], set[int]]:
    """VLAN ter-resolve per host dari entri `vlan-filter iphost N`."""
    out, conflicted = _pri_vlan_map(_VLANFILTER_PRI_RE.findall(text))
    for key in _shaped_unresolved_keys(
            text, _VLANFILTER_SHAPED_RE, _VLANFILTER_PRI_RE):
        conflicted.add(key)
        out.pop(key, None)
    return out, conflicted


def flow1_unreadable(running: str) -> bool:
    """Baris `flow 1` ada tetapi VLAN-nya tidak ter-resolve?

    Membedakan "stanza terbaca dan memang tidak ada flow 1"
    (VLAN WAN boleh dikosongkan sinkron) dari "flow 1 berbentuk
    flow tetapi rusak/berkonflik" (tidak terbaca: kolom lama
    dipertahankan)."""
    _flows, conflicted = _flow_vlan_map(running or "")
    return 1 in conflicted


def _host_vlan_map(running: str) -> dict[int, int]:
    """VLAN tiap host `N` dari running-config: pasangan `vlan-filter iphost N
    ... vlan V` (jalur nyata — host bisa punya IP walau tanpa baris `ip-host N`, lihat
    laporan produksi), fallback pasangan lama `ip-host N` ↔ `gemport N flow F`
    ↔ `flow F ... vlan V` (aturan DECISIONS.md). Host tanpa pasangan dilewati.

    Duplikat bertentangan (host yang sama dipasangkan ke dua VLAN
    berbeda, atau flow/gemport fallback yang sama menunjuk dua
    tujuan): host tidak ter-resolve dan dilewati, bukan dipilihkan
    salah satu diam-diam — klasifikasi management vs WAN dari
    pasangan karangan bisa menempelkan IP ke kelas yang salah.
    Host berkonflik pada jalur vlan-filter tidak diselamatkan
    fallback: dua sumber yang bertentangan berarti tidak terbaca."""
    text = running or ""
    out, conflicted_hosts = _vlanfilter_vlan_map(text)
    flows, _flow_conflicts = _flow_vlan_map(text)
    gems, _gem_conflicts = _unique_map(
        (g_int, f_int) for g, f in _GEM_FLOW_RE.findall(text)
        if (g_int := _small_int(g, 1, 64)) is not None
        and (f_int := _small_int(f, 1, 64)) is not None)
    # Baris `gemport N flow ...` berbentuk pasangan tetapi tidak
    # terparse pola persisnya: pasangan host N tidak terbaca,
    # bukan diselamatkan baris gemport lain yang kebetulan sah
    # (putaran 212 D1).
    for key in _shaped_unresolved_keys(
            text, _GEM_FLOW_SHAPED_RE, _GEM_FLOW_RE):
        gems.pop(key, None)
    for n, _ in _IPHOST_RE.findall(text):
        # BUG lama: `n` dari regex adalah str, sedangkan kunci `out` int — `n not in
        # out` selalu True, jadi fallback bisa MENIMPA pasangan vlan-filter yang sudah
        # benar dengan pasangan flow lama. Bandingkan dalam bentuk int.
        n_int = _small_int(n, 1, 64)
        if n_int is not None and n_int not in out and n_int not in conflicted_hosts\
                and n_int in gems and gems[n_int] in flows:
            out[n_int] = flows[gems[n_int]]
    return out


def parse_current_ip(report: str, running: str, management_vlans: set[int]) -> str | None:
    """IP terbaca dari laporan `show gpon remote-onu ip-host` (blok `Host ID`, baris
    `Current IP address`) yang BISA dipasangkan ke VLAN management.

    Laporan TIDAK memuat baris VLAN — pemetaan `Host ID` -> VLAN lewat pasangan
    running-config (`Host ID` = `ip-host N`, lihat `_host_vlan_map`). Aturan keras:
    hanya IP di VLAN bertanda management yang boleh disimpan/ditampilkan; blok yang
    tidak bisa dipasangkan dilewati (lebih baik tidak ada IP daripada IP non-management).
    Laporan kosong / tanpa IP valid = None — tidak pernah menebak.
    """
    return _parse_host_ip(report, running, management_vlans, want_management=True)


def parse_wan_ip(report: str, running: str, management_vlans: set[int],
                 wan_vlan: int | None = None) -> str | None:
    """Kebalikan `parse_current_ip`: IP blok Host yang terpasang ke VLAN NON-management
    (urutan Host ID, pertama yang bukan 0.0.0.0) — sumber kolom `onus.wan_ip_address`
    dan chip "Setup WAN". Tanpa pasangan running-config / semua host management /
    laporan kosong = None.

    Bukti positif kelas WAN ada dua: host terpasang ke `wan_vlan`
    ONU sendiri (VLAN layanan primer tersimpan), atau himpunan
    management master tidak kosong dan host tidak termasuk di
    dalamnya. Bukti pertama menolong OLT yang master VLAN-nya
    belum menandai VLAN management (GBB/TGR 2026-12-09: himpunan
    kosong membuat IP WAN PPPoE 172.29.97.182 pada ONU 7000
    tidak pernah tampil walau pasangan host ke VLAN 15 terbaca).
    Tanpa kedua bukti itu hasilnya None (tidak menebak)."""
    if not management_vlans and wan_vlan is None:
        return None
    return _parse_host_ip(report, running, management_vlans,
                          want_management=False, wan_vlan=wan_vlan)


def _valid_host_ip(text: str) -> str | None:
    """IP host yang sah untuk disimpan/ditampilkan sebagai tautan.

    Regex empat kelompok angka saja menerima 999.999.999.999; nilai
    semacam itu sebelumnya tersimpan ke onus.ip_address/wan_ip_address
    dan tampil sebagai tautan http://999... yang mustahil. 0.0.0.0 dan
    255.255.255.255 adalah penanda "belum terpasang" device
    (DECISIONS.md), bukan IP host. Multicast/reserved/loopback juga
    bukan IP host terpasang (putaran 176 D1): satu definisi
    core.ipv4.parse_host_ipv4 dengan jalur TR-069.
    """
    return parse_host_ipv4(text)


def _host_ip_claims(report: str) -> dict[int, dict]:
    """Klaim IP per Host ID dari laporan ip-host, urut kemunculan pertama.

    Blok Host ID yang sama bisa muncul dua kali pada keluaran
    device yang aneh (blok ganda/echo), dan satu blok bisa
    memuat dua baris Current IP address. Klaim identik adalah satu
    nilai sah; dua klaim IP BERBEDA untuk host yang sama adalah
    konflik: host itu tidak terbaca, bukan blok/baris pertama
    menang diam-diam — IP yang salah kelasnya (management vs WAN)
    atau salah alamatnya tidak boleh tersimpan hanya karena
    urutan kemunculan. IP tidak sah (999.999.999.999) tetap
    dihitung klaim supaya blok sah dan blok rusak yang
    bertentangan tidak diam-diam memilih yang sah.
    """
    out: dict[int, dict] = {}
    for block in _HOST_BLOCK_RE.finditer(report or ""):
        host_id = _small_int(block.group(1), 1, 64)
        if host_id is None:
            continue
        if host_id in out:
            # Blok Host ID ganda: badan digabung supaya field
            # tampilan (mask/gateway/DNS) dinilai dari semua klaim
            # blok itu, bukan hanya blok pertama (putaran 74).
            out[host_id]["body"] += "\n" + block.group(2)
        info = out.setdefault(
            host_id, {"ip": None, "conflicted": False, "body": block.group(2)})
        # Token utuh sesudah label: bentuk empat-oktet saja
        # memotong token rusak "10.0.0.5.6" menjadi klaim sah
        # 10.0.0.5 (putaran 179 D4), dan bentuk digit-titik
        # memotong sufiks huruf "10.0.0.5abc" dengan cara yang
        # sama (putaran 263 D8). Token utuh ditangkap supaya
        # validasi unicast menilai token sebenarnya dan token
        # rusak tetap menjadi klaim tidak sah, bukan IP
        # terpotong.
        for raw in re.findall(
                r"Current IP address:\s*(\S+)",
                block.group(2), re.I):
            claim = _valid_host_ip(raw) or raw
            if info["ip"] is None:
                info["ip"] = claim
            elif info["ip"] != claim:
                info["conflicted"] = True
    return out


def _parse_host_ip(report: str, running: str, management_vlans: set[int],
                   *, want_management: bool,
                   wan_vlan: int | None = None) -> str | None:
    vlans = _host_vlan_map(running)
    claims = _host_ip_claims(report)
    # Urutan Host ID, bukan urutan kemunculan blok (aturan
    # DECISIONS.md untuk IP WAN: "urutan Host ID, pertama yang
    # bukan 0.0.0.0"): laporan yang bloknya tidak urut (keluaran
    # perangkat aneh/echo) sebelumnya memilih IP Host 2 padahal
    # Host 1 juga sah sekelas, sehingga chip Setup WAN/Mgmt IP
    # menunjuk alamat host yang salah (putaran 143 D1).
    for host_id in sorted(claims):
        info = claims[host_id]
        if info["conflicted"]:
            continue
        vlan = vlans.get(host_id)
        valid = _valid_host_ip(info["ip"]) if info["ip"] else None
        if not (valid and vlan is not None):
            continue
        if want_management:
            if vlan not in management_vlans:
                continue
        elif vlan in management_vlans:
            continue
        elif wan_vlan is not None and vlan != wan_vlan\
                and not management_vlans:
            # Himpunan management kosong: hanya host di VLAN WAN
            # ONU sendiri yang terbukti WAN; host VLAN lain bisa
            # saja management yang belum ditandai master.
            continue
        return valid
    return None


def _onu_online(detail_info: str) -> bool | None:
    """ONU online menurut device: `Phase state: working` di detail-info.

    Tanpa baris Phase state keadaannya tidak terbaca (None), bukan
    online: menganggapnya online menampilkan bacaan optik 0.00 dBm
    sebagai pengukuran sah (D17)."""
    phase = _kv_map(detail_info).get("phase state", "")
    if phase == "":
        return None
    return phase.lower() == "working"


def optical_block_offline(
        note: str = "ONU is not online, optical levels cannot be measured.") -> str:
    """Blok optik ONU tidak online: Tx/Rx tidak terukur, tampil N/A
    (bukan nilai lama yang seolah bacaan kini)."""
    rows = [
        f"{'Wavelength':<12}{'OLT':<22}{'ONU':<21}Attenuation",
        f"{'1310nm':<12}{'Rx :N/A':<22}{'Tx:N/A':<21}N/A",
        f"{'1490nm':<12}{'Tx :N/A':<22}{'Rx:N/A':<21}N/A",
        note,
    ]
    return "\n".join(rows)


def wan_block_offline(ip_host: str, running: str = "",
                      phase_unknown: bool = False) -> str:
    """Blok WAN ONU tidak online: host tetap didaftar, IP host N/A dan
    PPPoE disconnected, karena IP lama bukan IP yang sedang terpasang.
    Fase tidak terbaca (phase_unknown): status PPPoE tidak terbaca,
    bukan disconnected karangan (putaran 323 D6)."""
    blocks = list(_HOST_BLOCK_RE.finditer(clean_output(ip_host)))
    if not blocks:
        return block_text(ip_host)
    claims = _host_ip_claims(ip_host)
    if not claims:
        # Blok host ada tetapi tidak satu pun Host ID-nya sah
        # (putaran 323 D8, cermin wan_block putaran 303 D4):
        # tanpa cabang ini blok WAN offline tampil kosong
        # tanpa penjelasan. Teks device apa adanya.
        return block_text(ip_host)
    lines: list[str] = []
    # Host ID ganda adalah satu host (pola wan_block): baris WAN
    # ID yang sama tidak diduplikat hanya karena bloknya muncul
    # dua kali pada keluaran perangkat yang aneh.
    for host_id in claims:
        lines.append(f"{'WAN ID:':<18}{host_id}")
        lines.append(f"{'IPv4 address:':<18}N/A")
    lines.extend(_pppoe_lines(running, {} if phase_unknown else None))
    return "\n".join(lines)


def status_report(*, attenuation: str, detail_info: str, ip_host: str,
                  eth: str, vlan: str, macs: str, equip: str = "",
                  running: str = "", olt_rx_dbm: float | None = None) -> str:
    online = _onu_online(detail_info)
    # Fase tidak terbaca (None) bukan online (putaran 323
    # D6): bentuk lama hanya memakai blok offline bila False,
    # jadi detail tanpa Phase state atau berfase konflik
    # menampilkan optik dan IP WAN lama sebagai bacaan kini.
    # Keadaan tidak terbaca memakai blok N/A yang sama dengan
    # redaksi sebabnya sendiri, dibedakan dari tidak online.
    if online is True:
        optical = optical_block(attenuation, olt_rx_dbm)
        wan = wan_block(ip_host, running)
    elif online is False:
        optical = optical_block_offline()
        wan = wan_block_offline(ip_host, running)
    else:
        # Keluaran atenuasi kosong berarti device tidak
        # menjawab blok optik sama sekali: NOT_REPORTED
        # jalur optical_block, bukan tabel N/A yang mengklaim
        # pengukuran tidak terkonfirmasi atas jawaban kosong.
        optical = optical_block(attenuation, olt_rx_dbm) \
            if not clean_output(attenuation) else optical_block_offline(
                "ONU phase state not reported; optical levels "
                "cannot be confirmed as current readings.")
        wan = wan_block_offline(ip_host, running, phase_unknown=True)
    bodies = (
        optical,
        details_block(detail_info, equip),
        history_block(detail_info),
        wan,
        lan_block(eth),
        vlan_block(vlan, eth),
        mac_block(macs),
    )
    return render(list(zip(STATUS_BLOCKS, bodies, strict=True)))


# --- Running config (3 blok) -------------------------------------------------------

def parse_detail_serial(detail_info: str) -> str | None:
    """Serial kanonis dari blok `show gpon onu detail-info`.

    Satu definisi untuk blok registrasi laporan Running config,
    parser detail live, dan verifikasi identitas posisi di
    layanan (putaran 104 D1). None: label Serial number absen —
    driver/firmware tidak menyediakannya, jalur legacy berbasis
    posisi. "": label ada tetapi nilai tidak terbaca sah (bentuk
    tidak valid atau dua nilai berbeda) — identitas posisi tidak
    terverifikasi, bukan serial karangan. Selain itu serial
    kanonis tunggal yang sah.
    """
    txt = clean_output(detail_info)
    # Label dinormalisasi seperti _kv_map (huruf kecil, spasi
    # dirapikan) dan prefiks label ditoleransi (putaran 233 D3):
    # pola lama menuntut ejaan persis "Serial number", sehingga
    # varian firmware "Serial Number:"/"ONU Serial number:"
    # menjawab None (jalur legacy berbasis posisi) padahal
    # labelnya ADA — gerbang identitas posisi terbuka (fail-open)
    # persis jendela pertukaran ONU yang gerbang serial putaran
    # 107 dibangun untuk menutup. Label serial yang ada tetapi
    # nilainya kosong/rusak/berkonflik menjawab "" (tidak
    # terverifikasi), bukan None.
    raw: list[str] = []
    for line in txt.split("\n"):
        m = re.match(r"^\s*([A-Za-z][^:]{1,40}?)\s*:\s*(.*)$", line)
        if not m:
            continue
        label = " ".join(m.group(1).strip().lower().split())
        if label in ("serial number", "serial no", "serial", "sn")\
                or label.endswith(" serial number"):
            value = m.group(2).strip()
            raw.append(value.split()[0] if value else "")
    if not raw:
        return None
    normalized = {normalize_serial(value) for value in raw}
    if len(normalized) == 1:
        only = next(iter(normalized))
        if is_valid_serial(only):
            return only
    return ""


def registration_block(detail_info: str, pon: str, onu_id: int) -> str:
    """Blok 1: `onu <id> type <T> sn <SN>` dari `show gpon onu detail-info` ONU itu saja.

    Nilainya dibaca dari device (Type & Serial number), bukan dump config satu PON.
    """
    txt = clean_output(detail_info)
    # Baris Type ganda yang bertentangan tidak dipilihkan
    # diam-diam: blok registrasi yang salah serialnya lebih
    # berbahaya daripada tidak terbaca (pola _kv_map). Serial
    # memakai definisi bersama parse_detail_serial.
    types = set(re.findall(r"^\s*Type:\s*(\S+)", txt, re.M))
    serial = parse_detail_serial(txt)
    if len(types) != 1 or not serial:
        return NOT_REPORTED
    return (f"interface gpon-olt_{pon}\n onu {onu_id} "
            f"type {next(iter(types))} sn {serial}")


def _strip_config_tail(raw: str) -> str:
    """Buang baris `end` dan `!` penutup supaya tidak dobel dengan separator `!`."""
    lines = [ln for ln in clean_output(raw).split("\n") if ln.strip().lower() != "end"]
    text = "\n".join(lines).strip()
    while text.endswith("!"):
        text = text[:-1].rstrip()
    return text


def running_config_report(*, detail_info: str, onu_iface_config: str,
                          onu_mng_config: str, pon: str, onu_id: int) -> str:
    """Tiga blok dipisah `!`, urutan: registrasi → interface ONU → pon-onu-mng.

    Output ditampilkan UTUH tanpa penyamaran (keputusan eksplisit user). Pemanggil wajib
    memastikan role berwenang; isi blok ini tidak boleh masuk log/fixture/dokumen.
    """
    blocks = []
    for text in (registration_block(detail_info, pon, onu_id),
                 _strip_config_tail(onu_iface_config) or NOT_REPORTED,
                 _strip_config_tail(onu_mng_config) or NOT_REPORTED):
        blocks.append(text if text.strip() else NOT_REPORTED)
    return "\n!\n".join(blocks) + "\n!"


# [ \t] bukan \s di sekitar user/password: \s menyeberang baris, jadi
# baris terpotong "... password" di ujung baris akan menangkap token
# pertama baris berikutnya sebagai password karangan.
# Indeks ditangkap [0-9]+ (bukan \d+ yang menerima digit Unicode)
# dan divalidasi di parse_pppoe (putaran 323 D1): indeks mustahil
# atau selain 1 bukan kredensial utama yang boleh diadopsi.
_PPPOE_RE = re.compile(r"^\s*pppoe\s+([0-9]+)\b.*?\buser[ \t]+(\S+)(?:.*?\bpassword[ \t]+(\S+))?", re.I | re.M)
_PPPOE_LINE_RE = re.compile(r"^\s*pppoe\s+[0-9]+\b.*$", re.I | re.M)
# Baris berbentuk pppoe yang gagal pola ketat (indeks digit
# Unicode, indeks hilang): entri PPPoE tidak terbaca, bukan
# ketiadaan PPPoE.
_PPPOE_SHAPED_RE = re.compile(r"^\s*pppoe\b.*$", re.I | re.M)

# Pasangan PPPoE ada tetapi tidak terbaca utuh (baris terpotong sesudah
# kata password, atau username melebihi kolom): pemanggil menahan
# adopsi DAN pengosongan, bukan mencampur username baru dengan password
# lama atau mengklaim PPPoE dicabut.
PPPOE_UNREADABLE: tuple[str, None] = ("", None)


# Kata kunci awal baris stanza pon-onu-mng yang dikenal (builder
# zte_onu_actions, fixture transkrip, NEXFIBER-CLI-REFERENCE). Baris
# berindentasi sesudah baris pppoe yang token pertamanya bukan kata
# kunci ini adalah lanjutan wrap baris pppoe itu (D14-7).
MNG_STANZA_STARTERS = frozenset({
    "flow", "gemport", "ip-host", "pppoe", "switchport-bind",
    "vlan-filter", "vlan-filter-mode", "ssid", "wifi-ssid", "dhcp-ip",
    "dhcp", "voip", "security-mgmt", "tr069-mgmt", "veip", "switchport",
    "eth", "eth-port", "igmp", "multicast", "pots", "sip", "traffic",
    "qos", "arp",
})

_STANZA_END_STARTERS = frozenset({"pon-onu-mng", "interface", "end", "exit"})


def _pppoe_wrap_suspect(running: str) -> bool:
    """Baris pppoe terbelah wrap terminal (D14-7).

    Wrap sebelum kata user, di tengah username, atau di tengah
    password membuat pasangan terbaca sebagian: username terpotong
    diadopsi dan password dikosongkan, atau password salah tersimpan.
    Lanjutan wrap dikenali dari baris berikutnya yang token pertamanya
    bukan kata kunci stanza mng dan bukan penutup stanza, atau baris
    yang diawali token user/password.
    """
    lines = (running or "").splitlines()
    pppoe_idxs = [i for i, line in enumerate(lines)
                  if _PPPOE_LINE_RE.match(line)]
    if not pppoe_idxs:
        return False
    for line in lines[pppoe_idxs[0] + 1:]:
        if re.match(r"\s*(user|password)\b", line, re.I):
            return True
    # Setiap baris pppoe dinilai, bukan hanya yang pertama
    # (269 D15): bentuk lama berhenti pada baris non-kosong
    # pertama sesudah pppoe pertama, jadi wrap pada baris
    # pppoe berikutnya tidak pernah dinilai. Fragmen satu
    # token sesudah baris pppoe adalah lanjutan wrap juga
    # bila tokennya kebetulan kata kunci stanza: baris stanza
    # sah berawalan kata kunci itu selalu membawa argumen.
    for idx in pppoe_idxs:
        for line in lines[idx + 1:]:
            stripped = line.strip()
            if not stripped:
                continue
            tokens = stripped.split()
            first = tokens[0].lower()
            if stripped.startswith("!") or first in _STANZA_END_STARTERS:
                break
            if len(tokens) == 1:
                return True
            if first not in MNG_STANZA_STARTERS:
                return True
            break
    return False


def parse_pppoe(running: str) -> tuple[str, str | None] | None:
    """(username, password) dari baris `pppoe N ... user U password P` di pon-onu-mng.

    None bila running-config tidak memuat PPPoE. PPPOE_UNREADABLE bila
    baris PPPoE ada tetapi pasangan tidak terbaca utuh. Hanya fakta dari
    device; mode lain (DHCP/static/bridging) sengaja tidak ditebak
    dari teks ini.
    """
    if _pppoe_wrap_suspect(running):
        return PPPOE_UNREADABLE
    text = running or ""
    # Baris berbentuk pppoe yang gagal pola ketat indeks
    # (digit Unicode/hilang) adalah entri tidak terbaca,
    # bukan ketiadaan PPPoE (putaran 323 D1).
    if len(_PPPOE_SHAPED_RE.findall(text)) > len(_PPPOE_LINE_RE.findall(text)):
        return PPPOE_UNREADABLE
    # Indeks dan klausa per baris dinilai utuh (putaran 323
    # D1): indeks selain 1 bukan kredensial utama builder,
    # indeks di luar 1..64 mustahil, klausa user/password
    # ganda ambigu, dan klausa password absen adalah baris
    # terpotong — builder tidak pernah membuat PPPoE tanpa
    # password, dan membacanya passwordless mengosongkan
    # kata sandi pelanggan di DB lewat adopsi.
    for line_match in _PPPOE_LINE_RE.finditer(text):
        line = line_match.group(0)
        pair = _PPPOE_RE.match(line)
        if pair is None:
            return PPPOE_UNREADABLE
        if _small_int(pair.group(1), 1, 64) != 1:
            return PPPOE_UNREADABLE
        if len(re.findall(r"\buser\b", line, re.I)) != 1 \
                or len(re.findall(r"\bpassword\b", line, re.I)) != 1 \
                or pair.group(3) is None:
            return PPPOE_UNREADABLE
    found_pairs = [(user, password)
                   for _idx, user, password in _PPPOE_RE.findall(text)]
    pairs = {(user, password or None) for user, password in found_pairs}
    if len(pairs) > 1:
        # Dua baris pppoe dengan pasangan berbeda: tidak bisa
        # diputuskan kredensial mana yang terpasang, tidak terbaca
        # (pola parse_wan_vlan), bukan baris pertama menang.
        return PPPOE_UNREADABLE
    # Baris berbentuk pppoe yang tidak menghasilkan pasangan
    # adalah entri PPPoE yang tidak terbaca, bukan ketiadaan
    # PPPoE (putaran 230 D1): baris terpotong tanpa kata
    # user/password (mis. `pppoe 1 nat enable` di akhir
    # stanza) sebelumnya kembali None, dan adopsi inventaris
    # membaca ketiadaan itu sebagai PPPoE dicabut lalu
    # mengosongkan kredensial pelanggan. Entri kedua yang
    # rusak di samping entri sah juga tidak terbaca: pasangan
    # sahnya belum tentu kredensial yang aktif.
    if len(_PPPOE_LINE_RE.findall(running or "")) > len(found_pairs):
        return PPPOE_UNREADABLE
    m = _PPPOE_RE.search(running or "")
    if m:
        # Username tertangkap "password" berarti token sesudah
        # user adalah kata kunci password itu sendiri (baris
        # `user password secret`): username sebenarnya hilang
        # dan token berikutnya bukan pasangan yang sah. Bentuk
        # ambigu ini tidak terbaca; mengembalikan "password"
        # sebagai username menimpa kredensial pelanggan di DB
        # lewat adopsi inventaris (putaran 260).
        if m.group(2).lower() == "password":
            return PPPOE_UNREADABLE
        if len(m.group(2)) > 100:
            return PPPOE_UNREADABLE
        if m.group(3) is not None and len(m.group(3)) > 128:
            # Token raksasa dari baris rusak/tergabung bukan kredensial
            # sah; asimetris dengan username yang sudah dibatasi.
            return PPPOE_UNREADABLE
        return (m.group(2), m.group(3))
    return None


def parse_wan_vlan(running: str) -> int | None:
    """VLAN WAN ONU = `flow 1 pri <p> vlan <N>` di stanza `pon-onu-mng`.

    `flow 1` adalah flow yang dipakai gemport 1 (layanan WAN) pada semua stanza nyata OLT
    ini; flow 2 dst. milik layanan lain (mgmt/VoIP) dan sengaja TIDAK dianggap VLAN WAN.
    None bila device tidak melaporkan baris itu — tidak ada tebakan dari VLAN lain.
    Flow 1 berentri multi-pri (layanan berprioritas CLI operator)
    ter-resolve ke VLAN pri 0-nya; konflik se-pri tetap tidak
    ter-resolve (None), bukan baris pertama menang diam-diam.
    """
    flows, _conflicts = _flow_vlan_map(running or "")
    return flows.get(1)


_FLOW_PRI_RE = re.compile(r"^\s*flow\s+([0-9]+)\s+pri\s+([0-9]+)\s+vlan\s+([0-9]+)\s*$", re.I | re.M)
_GEM_FLOW_RE = re.compile(r"^\s*gemport\s+([0-9]+)\s+flow\s+([0-9]+)\s*$", re.I | re.M)
_IPHOST_RE = re.compile(r"^\s*ip-host\s+(\d+)\s+(.+)$", re.I | re.M)
# Bentuk ip-host tanpa \b sesudah nomor: `ip-host 2x ...` adalah
# baris ip-host yang rusak, bukan baris asing; baris telanjang
# `ip-host 2` juga cocok bentuk ini tetapi gagal pola persisnya.
_IPHOST_SHAPED_RE = re.compile(r"^\s*ip-host\s+(\d+)", re.I)


def parse_ip_host_value(value: str) -> dict:
    """Nilai sesudah `ip-host N` -> {mode, ip, mask, gateway, dns}.

    Satu parser untuk kedua bentuk render device (temuan
    putaran 56: dua parser lama tidak sepakat bentuknya sehingga
    satu jalur selalu membaca static sebagai tidak dikenal):
    bentuk running-config produksi `ip X mask Y gateway Z` dan
    bentuk `ip-address X[/prefix]`. Mode tidak dikenal menjawab
    {"mode": "unknown"}; pemanggil memutuskan jujur dari sana.
    IP sentinel 0.0.0.0/255.255.255.255 menjadi ip None dengan
    mode static tetap terbaca (penanda belum terpasang)."""
    text = (value or "").strip()
    # Klaim ganda dinilai di bawah sesudah pola static dikumpulkan:
    # baris yang sekaligus mengaku dhcp dan static (atau dua pola
    # static berbeda) adalah ambigu, bukan dhcp/static yang
    # dipilih diam-diam (putaran 221 D3).
    # Klaim dhcp-enable yang bertentangan (enable dan disable
    # bersamaan) atau token dhcp-enable tanpa nilai sah juga
    # ambigu (putaran 336 D336-1, sisa 333): bentuk lama
    # membaca "dhcp-enable enable dhcp-enable disable" sebagai
    # DHCP murni dan mengabaikan token rusak di samping klaim
    # static yang sah, lalu sinkron menyimpan mode dari baris
    # yang sebenarnya tidak terbaca. Klaim berulang searah
    # tetap sah.
    dhcp_claims = [claim.lower() for claim in re.findall(
        r"(?<![\w-])dhcp-enable\s+(enable|disable)(?![\w-])",
        text, re.I)]
    dhcp_shaped = len(re.findall(
        r"(?<![\w-])dhcp-enable(?![\w-])", text, re.I))
    if dhcp_shaped != len(dhcp_claims)\
            or len(set(dhcp_claims)) > 1:
        return {"mode": "unknown"}
    dhcp = "enable" in dhcp_claims

    def _static_ip(token: str) -> tuple[bool, str | None]:
        # (terbaca, ip): sentinel 0.0.0.0/255.255.255.255 adalah
        # static yang belum terpasang (ip None sah), sedangkan
        # token yang bukan IPv4 unicast sah (999.999.999.999,
        # token terpotong, multicast/reserved/loopback/IPv6)
        # adalah baris rusak — menjawab static ber-IP None
        # menyamakannya dengan sentinel dan membuat sinkron
        # mengosongkan IP tersimpan seolah perangkat memang tidak
        # punya IP (putaran 173 D1, diperluas 176 D1). Token
        # rusak = tidak terbaca. Sentinel dinilai sebelum
        # parse_host_ipv4 karena 255.255.255.255 adalah reserved
        # bagi penilai unicast tetapi penanda sah di sini.
        if token.strip() in ("0.0.0.0", "255.255.255.255"):
            return True, None
        parsed = parse_host_ipv4(token)
        if parsed is None:
            return False, None
        return True, parsed

    def _valid_mask(token: str | None) -> str | None:
        # Mask kanonis atau None bila token bukan mask antarmuka
        # sah (tidak kontigu, 0.0.0.0, bukan mask titik).
        # parse_netmask bersama (putaran 497 D1): token prefix
        # polos "24" sesudah kata mask adalah baris bergeser,
        # bukan mask /24 karangan; prefix sah hanya bentuk
        # eksplisit ip-address X/24 di _eval_form2.
        return parse_netmask(token)

    def _valid_gateway(token: str | None) -> tuple[bool, str | None]:
        # (terbaca, gateway): sentinel 0.0.0.0 dipertahankan apa
        # adanya (render perangkat untuk tanpa gateway), token
        # bukan IPv4 unicast sah adalah baris rusak.
        if token is None:
            return True, None
        if token.strip() == "0.0.0.0":
            return True, "0.0.0.0"
        parsed = parse_host_ipv4(token)
        return (parsed is not None), parsed

    def _trio_readable(ip: str | None, mask: str | None,
                       gateway: str | None) -> bool:
        # Trio utuh dinilai sebagai kesatuan bila IP terpasang:
        # mask/gateway/DNS rusak tidak boleh terbaca static
        # (putaran 179 D7). IP sentinel (belum terpasang) cukup
        # menuntut mask dan gateway berbentuk sah.
        if ip is None:
            # Sentinel belum terpasang: mask yang hadir sudah
            # divalidasi bentuknya di pemanggil; tanpa mask pun
            # sentinel tetap static ber-IP None (keputusan lama).
            return True
        if mask is None:
            return False
        if gateway in (None, "0.0.0.0"):
            return True
        try:
            normalize_static_ipv4(ip, mask, gateway)
        except StaticIpv4Error:
            return False
        return True

    # Bentuk statis bisa diawali `dhcp-enable disable` (render
    # perangkat untuk ip-host statis): cari pola IP-nya di dalam
    # nilai, bukan hanya di awal. Semua kemunculan dinilai:
    # kemunculan rusak atau hasil berbeda antar-kemunculan
    # membuat baris ambigu (putaran 221 D3), bukan memilih
    # kemunculan pertama.
    def _eval_form1(m: re.Match) -> dict | None:
        readable, ip = _static_ip(m.group(1))
        mask = _valid_mask(m.group(2))
        # Token mask bentuk ini wajib hadir (regex menuntutnya):
        # mask yang tidak sah adalah baris rusak, bukan static
        # bermask kosong (putaran 283, paritas _eval_form2).
        # Tanpa penolakan ini IP sentinel 0.0.0.0 ber-mask rusak
        # ("999.999.999.999", terpotong, 0.0.0.0) terbaca static
        # belum-terpasang lewat _trio_readable, lalu sinkron
        # mengosongkan IP manajemen/WAN tersimpan seolah
        # perangkat memang tidak punya IP.
        if mask is None:
            return None
        gw_ok, gateway = _valid_gateway(m.group(3))
        dns = m.group(4)
        dns_ok = dns is None or dns.strip() == "0.0.0.0"\
            or parse_host_ipv4(dns) is not None
        if not readable or not gw_ok or not dns_ok\
                or not _trio_readable(ip, mask, gateway):
            return None
        return {"mode": "static", "ip": ip,
                "mask": mask, "gateway": gateway,
                "dns": parse_host_ipv4(dns) if dns else None}

    def _eval_form2(m: re.Match) -> dict | None:
        readable, ip = _static_ip(m.group(1))
        if not readable:
            return None
        mask = _valid_mask(m.group(3)) if m.group(3) is not None else None
        if m.group(3) is not None and mask is None:
            return None
        if mask is not None and m.group(2) is not None:
            # Prefix /N dan mask eksplisit yang keduanya hadir
            # wajib setuju (269 D14): bentuk lama membiarkan
            # mask menang diam-diam atas prefix yang
            # bertentangan, padahal klaim bertentangan adalah
            # ambigu (semangat putaran 221 D3).
            prefix = _small_int(m.group(2), 1, 32)
            if prefix is None or str(
                    ip_network(f"0.0.0.0/{prefix}").netmask) != mask:
                return None
        if mask is None and m.group(2) is not None:
            # _small_int: prefix digit raksasa dari keluaran rusak
            # tidak boleh meledakkan int() dan menggagalkan parse.
            # Prefix di luar 1..32 adalah baris rusak, bukan
            # static bermask kosong (putaran 179 D7).
            prefix = _small_int(m.group(2), 1, 32)
            if prefix is None:
                return None
            mask = str(ip_network(f"0.0.0.0/{prefix}").netmask)
        gw_ok, gateway = _valid_gateway(m.group(4))
        # primary-dns bentuk ip-address dinilai sama seperti
        # bentuk ip (putaran 321 D321-2): bentuk lama tidak
        # menangkapnya sama sekali sehingga DNS terbaca
        # hilang dan sinkron mengosongkan DNS tersimpan.
        dns = m.group(5)
        dns_ok = dns is None or dns.strip() == "0.0.0.0"\
            or parse_host_ipv4(dns) is not None
        if not gw_ok or not dns_ok or not _trio_readable(ip, mask, gateway):
            return None
        return {"mode": "static", "ip": ip,
                "mask": mask, "gateway": gateway,
                "dns": parse_host_ipv4(dns) if dns else None}

    results: list[dict | None] = []
    spans: list[tuple[int, int]] = []
    for m in re.finditer(
            r"(?:^|\s)ip\s+(\S+)\s+mask\s+(\S+)\s+gateway\s+(\S+)"
            r"(?:\s+primary-dns\s+(\S+))?", text, re.I):
        results.append(_eval_form1(m))
        spans.append(m.span())
    # Batas token wajib: "10.0.0.5.6" dan "10.0.0.5/24abc"
    # bukan IP terpotong yang sah (putaran 179 D4).
    for m in re.finditer(
            r"(?:^|\s)ip-address\s+(\d+\.\d+\.\d+\.\d+)(?:/(\d+))?(?=\s|$)"
            r"(?:\s+mask\s+(\S+))?(?:\s+gateway\s+(\S+))?"
            r"(?:\s+primary-dns\s+(\S+))?", text, re.I):
        results.append(_eval_form2(m))
        spans.append(m.span())
    # Kata kunci berbentuk ip-host yang tidak tertangkap pola
    # persis mana pun adalah baris rusak, bukan ketiadaan
    # klaim (putaran 321 D321-1): "dhcp-enable enable
    # ip-address abc" dan "dhcp-enable enable ip 10.0.0.5
    # mask" sebelumnya terbaca dhcp murni, lalu sinkron
    # menyimpan mode dhcp dan mengosongkan IP statis
    # tersimpan dari baris yang sebenarnya tidak terbaca.
    # Kata kunci di dalam rentang pola yang cocok sudah
    # dinilai bentuknya; sisanya mengkonflikkan baris.
    shaped_unresolved = any(
        not any(start <= m.start() < end for start, end in spans)
        for m in re.finditer(
            r"(?<![\w-])(?:ip-address|ip|mask|gateway|primary-dns)"
            r"(?![\w-])", text, re.I))
    if shaped_unresolved:
        return {"mode": "unknown"}
    if dhcp:
        # Dhcp yang disertai pola static apa pun adalah klaim
        # bertentangan; dhcp murni tetap terbaca dhcp.
        return {"mode": "dhcp"} if not results else {"mode": "unknown"}
    if not results or any(r is None for r in results):
        return {"mode": "unknown"}
    distinct = {tuple(sorted(r.items())) for r in results if r is not None}
    if len(distinct) != 1:
        return {"mode": "unknown"}
    return results[0]


def parse_management_ip(running: str) -> list[tuple[int, str, str | None, str | None, str | None, str | None]] | None:
    """Kandidat `(VLAN, mode, IP, mask, gateway, DNS)` per flow, dari pasangan `ip-host N` ↔ `gemport N`
    ↔ `flow F`; pemilih VLAN management ada di layer service.

    Aturan pasangan dari konfigurasi nyata: `ip-host 2` membawa `flow 2` lewat
    `gemport 2 flow 2` — nilai diambil dari baris `ip-host` dan flow-nya, bukan
    menyebar ke semua flow. Tanpa baris `ip-host N` untuk gemport N = inactive.
    Bentuk ambigu/tidak dikenal pada host yang BERPASANGAN = None. Sebaliknya,
    satu `ip-host` yang tidak punya `gemport N` bernomor sama hanya DILEWATI —
    sebelumnya satu host tak berpasangan membatalkan SELURUH daftar (semua kandidat
    hilang, kolom IP management kosong walau host lain valid).
    """
    text = running or ""
    flows, flow_conflicts = _flow_vlan_map(text)
    gems, gem_conflicts = _unique_map(
        (g_int, f_int) for gem, flow in _GEM_FLOW_RE.findall(text)
        if (g_int := _small_int(gem, 1, 64)) is not None
        and (f_int := _small_int(flow, 1, 64)) is not None)
    # Baris `gemport N flow ...` berbentuk pasangan tetapi tidak
    # terparse pola persisnya mengkonflikkan gemport-nya: daftar
    # kandidat parsial tanpa host itu terbaca sinkron sebagai
    # bukti utuh dan mengosongkan IP manajemen (putaran 212 D1).
    gem_conflicts |= _shaped_unresolved_keys(
        text, _GEM_FLOW_SHAPED_RE, _GEM_FLOW_RE)
    hosts, host_conflicts = _unique_map(
        (n_int, value.strip()) for n, value in _IPHOST_RE.findall(text)
        if (n_int := _small_int(n, 1, 64)) is not None)
    # Baris `ip-host N` telanjang/berbentuk rusak (wrap tepat
    # sesudah nomor, token menyatu `2x`) mengkonflikkan host-nya:
    # tanpa akuntansi ini host berpasangan terbaca "inactive"
    # dan sinkron mengosongkan IP manajemen tersimpan seolah
    # perangkat memang tidak punya ip-host (putaran 263 D4,
    # pola shaped gemport/flow 212 D1). Kunci di luar 1..64
    # tidak bisa berpasangan gemport, tetap dilewati seperti
    # akuntansi shaped lain.
    host_conflicts |= _shaped_unresolved_keys(
        text, _IPHOST_SHAPED_RE, _IPHOST_RE)
    # Duplikat bertentangan pada rantai yang BERPASANGAN (gemport
    # menunjuk dua flow, flow ber-VLAN ganda, ip-host ganda berbeda)
    # adalah bentuk ambigu: seluruh daftar tidak ter-resolve (None),
    # bukan salah satu nilai dipilihkan diam-diam. Konflik pada host
    # tak berpasangan tetap dilewati seperti host tak berpasangan lain.
    if gem_conflicts or flow_conflicts & set(gems.values())\
            or host_conflicts & set(gems):
        return None
    out: list[tuple[int, str, str | None, str | None, str | None, str | None]] = []
    for gem, flow in sorted(gems.items()):
        if flow not in flows:
            continue
        value = hosts.get(gem)
        # Trio statis (mask, gateway, DNS) ikut terbawa sejak
        # putaran 282: parse_ip_host_value sudah memvalidasi
        # trio sebagai kesatuan, dan sinkron menyimpannya
        # supaya modal Mode ONU/Mgmt IP bisa prefill. Gateway
        # sentinel 0.0.0.0 (render perangkat untuk tanpa
        # gateway) menjadi None: bukan alamat gateway.
        mask = gateway = dns = None
        if value is None:
            mode, ip = "inactive", None
        else:
            parsed = parse_ip_host_value(value)
            if parsed["mode"] == "dhcp":
                mode, ip = "dhcp", None
            elif parsed["mode"] == "static":
                # Sentinel 0.0.0.0/255.255.255.255 = belum terpasang
                # (DECISIONS), bukan IP host (D13): mode static tetap
                # terbaca, IP kosong jujur.
                mode, ip = "static", parsed["ip"]
                mask = parsed.get("mask")
                gateway = parsed.get("gateway")
                if gateway == "0.0.0.0":
                    gateway = None
                dns = parsed.get("dns")
            else:
                return None  # bentuk tidak dikenal
        out.append((flows[flow], mode, ip, mask, gateway, dns))
    return out or None


def wan_vlan_not_management(
    wan: int | None,
    candidates: list[tuple[int, str, str | None]] | None,
    management: set[int],
) -> int | None:
    """Aturan: WAN = VLAN yang BUKAN ditandai management; mgmt = yang ditandai.

    `wan` (biasanya `flow 1`) dipakai bila memang bukan management. Bila kena VLAN
    management, ganti dengan kandidat non-management pertama (urutan flow); tidak
    ada kandidat = None — VLAN management tidak boleh jadi VLAN WAN.

    Catatan Area 2: fallback ini dipertahankan karena tes yang ada memberkatinya
    untuk jalur refresh, dan kandidatnya HANYA flow ber-ip-host (bukan VLAN layanan
    sembarang seperti VoIP yang tidak punya ip-host). Sisa ambiguitas: pada ONU
    multi-ip-host, kandidat non-management pertama belum tentu flow WAN — itu
    batasan yang tidak bisa ditutup dari teks running-config saja.
    """
    if wan is None or wan not in management:
        return wan
    for row in candidates or []:
        # Indeks, bukan unpack: kandidat kini 6-tuple ber-trio
        # (putaran 282) dan bentuk lama 3-tuple tetap sah.
        if row[0] not in management:
            return row[0]
    return None


# --- Info SW ----------------------------------------------------------------------

_REGION_RE = re.compile(
    r"^\s*(?:Software\s+)?Region\s*(\d+)\s*(?:version)?\s*:.*$", re.I | re.M
)


def software_regions(equip: str) -> str:
    """Region 1/2 hanya ditampilkan bila device benar-benar melaporkannya.

    Pada C300/C320 field per-region itu OMCI-only dan tidak keluar di CLI (dicatat juga
    oleh driver referensi). Tidak ada tebakan di sini.
    """
    lines = [m.group(0).strip() for m in _REGION_RE.finditer(equip or "")]
    return "\n".join(lines) if lines else f"{NOT_REPORTED} (CLI does not expose Region 1/2)"


def software_report(*, equip: str, capability: str) -> str:
    return render([
        (SOFTWARE_BLOCKS[0], block_text(equip)),
        (SOFTWARE_BLOCKS[1], block_text(capability)),
        (SOFTWARE_BLOCKS[2], software_regions(equip)),
    ])
