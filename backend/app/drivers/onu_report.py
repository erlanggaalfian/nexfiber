"""Perakitan teks output diagnostik satu ONU (tombol Status / Running config / Info SW).

Semua fungsi di sini PURE (teks masuk, teks keluar) supaya bisa diuji dengan fixture
tanpa menyentuh OLT (AGENTS.md: parser CLI wajib punya unit test fixture).

Aturan anti-fabrikasi (ONU-DETAIL-OUTPUT-PARITY-PROPOSAL §3.3): bila perangkat tidak
menjawab sebuah blok, blok itu ditulis `NOT_REPORTED` atau pesan error perangkat apa
adanya. TIDAK ADA nilai contoh/demo yang diisikan — aplikasi referensi melakukan itu
(MAC `ec6c.b532.be20`, `eth_0/1 auto unlock 1632 0`, `pots_0/1 none`) dan itu bug, bukan
fitur.

Format blok Status (perintah pemilik 2026-12-02): tiap blok di-parse dari keluaran
perangkat lalu dirender sebagai tabel/daftar terformat seperti contoh pemilik
(Optical status dua baris gelombang, ONU details daftar field, History tabel
authpass/offline, WAN per host + PPPoE, LAN tabel port, VLAN tabel, MAC tabel).
Nilai selalu dari perangkat: field yang tidak dilaporkan perangkat tidak ditulis,
dan blok yang gagal di-parse jatuh ke teks perangkat apa adanya (`block_text`).
Satu-satunya pemetaan label: sebab histori `LOSi` -> "Optical Interference" dan
`DyingGasp` -> "Power Fail" (istilah contoh pemilik); sebab lain diteruskan apa
adanya. Durasi sesi PPPoE tidak ditulis karena tidak ada perintah terverifikasi
yang melaporkannya.
"""

import math
import re
from dataclasses import dataclass
from ipaddress import ip_address, ip_network

from app.drivers.errors import ZTE_ERROR_PATTERNS, is_error_output

NOT_REPORTED = "tidak dilaporkan perangkat"


def _small_int(token: str | None, lo: int, hi: int) -> int | None:
    """int() yang tidak pernah meledak pada token perangkat aneh:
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


def clean_output(raw: str) -> str:
    """Buang echo command/prompt/paging, rapikan baris kosong berulang.

    Isi jawaban perangkat TIDAK diubah: tidak ada field yang ditambah, dihapus, atau
    dinormalisasi nilainya.
    """
    lines = [ln.rstrip() for ln in (raw or "").replace("\r", "").split("\n")]
    kept: list[str] = []
    for line in lines:
        if _NOISE_RE.match(line):
            continue
        if not line.strip() and (not kept or not kept[-1].strip()):
            continue
        kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept)


def block_text(raw: str) -> str:
    """Isi satu blok: teks perangkat apa adanya, atau penanda tidak dilaporkan.

    Pesan error perangkat (`%Error …`) DITAMPILKAN apa adanya — itu jawaban nyata dan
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

_DBM_NUMBER_RE = re.compile(r"^\s*([-+]?\d+(?:\.\d+)?)")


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

    rx/tx/olt_rx/olt_tx adalah nilai tervalidasi; raw_* token perangkat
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


_ATT_RX_TOKEN_RE = re.compile(r"\bRx\s*:\s*([-+]?\d+(?:\.\d+)?)", re.I)
_ATT_TX_TOKEN_RE = re.compile(r"\bTx\s*:\s*([-+]?\d+(?:\.\d+)?)", re.I)
_ATT_DB_TOKEN_RE = re.compile(r"([-+]?\d+(?:\.\d+)?)\s*\(dB\)", re.I)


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
            rx_m = _ATT_RX_TOKEN_RE.search(line)
            tx_m = _ATT_TX_TOKEN_RE.search(line)
            att_m = _ATT_DB_TOKEN_RE.search(line)
            if direction == "up":
                if rx_m:
                    cells["olt_rx"].append(rx_m.group(1))
                if tx_m:
                    cells["tx"].append(tx_m.group(1))
            else:
                if tx_m:
                    cells["olt_tx"].append(tx_m.group(1))
                if rx_m:
                    cells["rx"].append(rx_m.group(1))
            if att_m:
                atts[direction].append(att_m.group(1))
            continue
        if ":" not in line:
            continue
        label, _, value = line.partition(":")
        norm = re.sub(r"[\s\-_]", "", label.strip().lower())
        token_m = _DBM_NUMBER_RE.match(value.strip())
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
    (token perangkat); sel tak sah/konflik tampil N/A. Bila tabel tidak
    ter-parse, jatuh ke teks perangkat + baris Rx OLT SNMP bila ada.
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

    Vendor ID / HW Version / Detected ONU type dari `remote-onu equip`
    (Vendor ID fallback 4 huruf pertama serial, turunan baku SN GPON);
    sisanya dari `detail-info`. Field kosong tidak ditulis. Tanpa serial
    ter-parse = jatuh ke teks perangkat apa adanya.
    """
    detail = _kv_map(detail_info)
    serial = detail.get("serial number", "")
    if not serial:
        return block_text(detail_info)
    eq = _kv_map(equip)
    fields = [
        ("Vendor ID", eq.get("vendor id") or serial[:4]),
        ("HW Version", eq.get("version", "")),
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
        ("ONU Distance", detail.get("onu distance", "")),
        ("Online Duration", detail.get("online duration", "")),
    ]
    return "\n".join(f"{label + ':':<21}{value}" for label, value in fields if value)


_HISTORY_ROW_RE = re.compile(
    r"^\s*(\d+)\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s+(.*)$", re.M)
_HISTORY_OFFLINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s*(.*)$")
_HISTORY_CAUSES = {"LOSi": "Optical Interference", "DyingGasp": "Power Fail"}


def history_block(detail_info: str) -> str:
    """Blok 3: tabel histori authpass/offline dari `detail-info` yang sama.

    Baris offline `0000-00-00 00:00:00` berarti ONU sedang online. Sebab
    `LOSi`/`DyingGasp` dipetakan ke istilah contoh pemilik; sebab lain apa
    adanya. Tanpa baris histori ter-parse = NOT_REPORTED.
    """
    rows: list[str] = []
    for num, authpass, rest in _HISTORY_ROW_RE.findall(clean_output(detail_info)):
        n = _small_int(num, 1, 9999)
        if n is None:
            continue
        rest = rest.strip()
        off = _HISTORY_OFFLINE_RE.match(rest)
        if off and off.group(1) != "0000-00-00 00:00:00":
            cause_raw = off.group(2).strip()
            # Sebab kosong dari perangkat = ONU berhenti merespons tanpa
            # sebab optik/dying-gasp yang dilaporkan (prototipe putaran 17).
            cause = _HISTORY_CAUSES.get(cause_raw, cause_raw or "Tidak merespons")
            rows.append(f"{n:>2}   {authpass}    {off.group(1):<24}{cause}".rstrip())
        elif off or rest.startswith("ONU is currently online"):
            rows.append(f"{n:>2}   {authpass}    ONU is currently online")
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


def wan_block(ip_host: str, running: str = "") -> str:
    """Blok 4: WAN per host dari `remote-onu ip-host` + blok PPPoE.

    Host aktif (Current IP bukan 0.0.0.0) ditulis lengkap (MAC, IPv4, mask,
    gateway, DNS 1); host kosong hanya baris WAN ID. Blok PPPoE dari baris
    `pppoe N nat ... user ...` running-config: status connected bila host
    N punya IP aktif. Tanpa blok host ter-parse = teks perangkat apa adanya.
    """
    blocks = list(_HOST_BLOCK_RE.finditer(clean_output(ip_host)))
    if not blocks:
        return block_text(ip_host)
    claims = _host_ip_claims(ip_host)
    lines: list[str] = []
    active: dict[int, bool] = {}
    for host_id, info in claims.items():
        body = info["body"]
        ip = info["ip"] or ""
        # Host berkonflik (dua klaim IP berbeda untuk Host ID yang
        # sama): tidak terbaca, tampil hanya WAN ID seperti host
        # kosong dan status PPPoE tidak diklaim connected dari
        # klaim yang bertentangan.
        is_active = not info["conflicted"] and _valid_host_ip(ip) is not None
        active[host_id] = is_active
        lines.append(f"{'WAN ID:':<18}{host_id}")
        if not is_active:
            continue
        for label, value in (
            ("MAC address", _valid_mac(_host_field(body, "MAC address"))),
            ("IPv4 address", ip),
            ("Subnet mask", _host_field(body, "Current mask")),
            ("Default gateway", _host_field(body, "Current gateway")),
            ("DNS server 1", _host_field(body, "Current primary DNS")),
        ):
            if value:
                lines.append(f"{label + ':':<18}{value}")
    pppoe = parse_pppoe(running)
    if pppoe:
        nat = _PPPOE_NAT_RE.search(running or "")
        wan_id = _small_int(nat.group(1), 1, 64) if nat else 1
        lines.append("")
        lines.append(f"{'PPPoE WAN:':<18}{wan_id if wan_id is not None else nat.group(1)}")
        if nat:
            lines.append(f"{'NAT:':<18}{nat.group(2)}")
        lines.append(f"{'Username:':<18}{pppoe[0] or 'tidak terbaca'}")
        lines.append(f"{'Status:':<18}{'connected' if wan_id is not None and active.get(wan_id) else 'disconnected'}")
    return "\n".join(lines)


_ETH_BLOCK_RE = re.compile(r"Interface\s*:\s*(eth_\S+)(.*?)(?=Interface\s*:|$)", re.I | re.S)
_ETH_ROW_RE = re.compile(r"^(eth_\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$", re.M)


def _eth_ports(eth: str) -> list[tuple[str, str, str, str, str]]:
    """(port, speed, admin, max-frame, changes) dari keluaran interface eth,
    bentuk blok per interface maupun bentuk tabel."""
    text = clean_output(eth)
    ports: list[tuple[str, str, str, str, str]] = []
    for port, body in _ETH_BLOCK_RE.findall(text):
        kv = _kv_map(body)
        ports.append((
            port,
            kv.get("speed config") or kv.get("speed status", ""),
            kv.get("admin status", ""),
            kv.get("max frame", ""),
            kv.get("status changes", ""),
        ))
    if not ports:
        ports = [tuple(row) for row in _ETH_ROW_RE.findall(text)]
    return ports


def lan_block(eth: str) -> str:
    """Blok 5: tabel port LAN dari `remote-onu interface eth`."""
    ports = _eth_ports(eth)
    if not ports:
        return block_text(eth)
    rows = [f"{'Port':<14}{'Speed':<13}{'Admin':<10}{'Max-frame':<11}Status changes"]
    rows += [f"{p:<14}{s:<13}{a:<10}{m:<11}{c}".rstrip() for p, s, a, m, c in ports]
    return "\n".join(rows)


_VLAN_ROW_RE = re.compile(r"^(eth_\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)\s*$", re.M)


def _vlan_id_cell(token: str) -> str:
    """Token VLAN-ID laporan: angka di luar 1..4094 bukan VLAN ("--")."""
    if token.isdigit() and _valid_vlan(token) is None:
        return "--"
    return token


def _vlan_list_cell(token: str) -> str:
    """Daftar VLAN laporan: tiap id/rentang divalidasi 1..4094."""
    out: list[str] = []
    for part in token.split(","):
        if part.isdigit():
            out.append(part if _valid_vlan(part) is not None else "--")
        elif re.fullmatch(r"\d+-\d+", part):
            lo, _, hi = part.partition("-")
            lo_v, hi_v = _valid_vlan(lo), _valid_vlan(hi)
            out.append(part if lo_v is not None and hi_v is not None and lo_v <= hi_v else "--")
        else:
            out.append(part)
    return ",".join(out)


def vlan_block(vlan: str, eth: str = "") -> str:
    """Blok 6: tabel VLAN realtime per port eth.

    Firmware ini menolak `remote-onu vlan` (%Error 20202): port eth dikenal
    dari keluaran interface eth, dan mode/VLAN per port memang tidak
    dilaporkan perangkat, jadi barisnya N/A / -- (bukan VLAN karangan).
    Bila perintah suatu saat menjawab tabel, barisnya dirender dengan
    VLAN-ID dan Vlan-list tervalidasi 1..4094 (D14-14).
    """
    text = clean_output(vlan)
    parsed = [tuple(row) for row in _VLAN_ROW_RE.findall(text)]
    if parsed:
        rows = [f"{'Interface':<14}{'Mode':<12}{'VLAN-ID':<11}{'Def-Prio':<12}Vlan-list"]
        rows += [
            f"{i:<14}{m:<12}{_vlan_id_cell(v):<11}{d:<12}{_vlan_list_cell(lst)}".rstrip()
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
    bentuk titik ZTE yang sah (D14-14). Format perangkat dipertahankan
    (wan_block meneruskan nilai perangkat; mac_block yang mengonversi
    ke kolon sesuai kontrak bloknya).
    """
    token = (text or "").strip()
    return token if _MAC_TOKEN_RE.fullmatch(token) else ""


def mac_block(macs: str) -> str:
    """Blok 7: tabel MAC dari `show mac gpon onu`, MAC ditulis format kolon.

    VLAN baris divalidasi 1..4094; di luar itu tampil "--", bukan angka
    mustahil yang diklaim ter-parse (D14-14).
    """
    parsed = _MAC_ROW_RE.findall(clean_output(macs))
    if not parsed:
        return block_text(macs)
    rows = [f"{'Mac address':<20}{'Vlan':<6}{'Type':<10}{'Port':<25}Vc"]
    rows += [
        f"{_mac_colon(mac):<20}{_vlan_id_cell(vlan):<6}{typ:<10}{port:<25}vport {vc}"
        for mac, vlan, typ, port, vc in parsed
    ]
    return "\n".join(rows)


_HOST_BLOCK_RE = re.compile(r"host\s+id\s*:\s*(\d+)(.*?)(?=host\s+id\s*:|$)", re.I | re.S)
_VLANFILTER_RE = re.compile(r"^\s*vlan-filter\s+iphost\s+(\d+)\s+.*?\s+vlan\s+(\d+)\s*$",
                            re.I | re.M)


def _valid_vlan(text: str) -> int | None:
    """Nomor VLAN 1..4094 dari teks perangkat; di luar itu bukan VLAN."""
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
    out, conflicted_hosts = _unique_map(
        (n_int, v) for n, raw in _VLANFILTER_RE.findall(text)
        if (v := _valid_vlan(raw)) is not None
        and (n_int := _small_int(n, 1, 64)) is not None)
    flows, _flow_conflicts = _unique_map(
        (f_int, v) for f, raw in _FLOW_RE.findall(text)
        if (v := _valid_vlan(raw)) is not None
        and (f_int := _small_int(f, 1, 64)) is not None)
    gems, _gem_conflicts = _unique_map(
        (g_int, f_int) for g, f in _GEM_FLOW_RE.findall(text)
        if (g_int := _small_int(g, 1, 64)) is not None
        and (f_int := _small_int(f, 1, 64)) is not None)
    for n, _ in _IPHOST_RE.findall(text):
        # BUG lama: `n` dari regex adalah str, sedangkan kunci `out` int — `n not in
        # out` selalu True, jadi fallback bisa MENIMPA pasangan vlan-filter yang sudah
        # benar dengan pasangan flow lama. Bandingkan dalam bentuk int.
        n_int = _small_int(n, 1, 64)
        if n_int is not None and n_int not in out and n_int not in conflicted_hosts \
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


def parse_wan_ip(report: str, running: str, management_vlans: set[int]) -> str | None:
    """Kebalikan `parse_current_ip`: IP blok Host yang terpasang ke VLAN NON-management
    (urutan Host ID, pertama yang bukan 0.0.0.0) — sumber kolom `onus.wan_ip_address`
    dan chip "Setup WAN". Tanpa pasangan running-config / semua host management /
    laporan kosong = None. `management_vlans` kosong = tidak ada yang bisa diverifikasi
    sebagai non-management -> None (tidak menebak)."""
    if not management_vlans:
        return None
    return _parse_host_ip(report, running, management_vlans, want_management=False)


def _valid_host_ip(text: str) -> str | None:
    """IP host yang sah untuk disimpan/ditampilkan sebagai tautan.

    Regex empat kelompok angka saja menerima 999.999.999.999; nilai
    semacam itu sebelumnya tersimpan ke onus.ip_address/wan_ip_address
    dan tampil sebagai tautan http://999... yang mustahil. 0.0.0.0 dan
    255.255.255.255 adalah penanda "belum terpasang" perangkat
    (DECISIONS.md), bukan IP host.
    """
    try:
        parsed = ip_address(text)
    except ValueError:
        return None
    if str(parsed) in ("0.0.0.0", "255.255.255.255"):
        return None
    return str(parsed)


def _host_ip_claims(report: str) -> dict[int, dict]:
    """Klaim IP per Host ID dari laporan ip-host, urut kemunculan pertama.

    Blok Host ID yang sama bisa muncul dua kali pada keluaran
    perangkat yang aneh (blok ganda/echo), dan satu blok bisa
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
        for raw in re.findall(
                r"Current IP address:\s*(\d+\.\d+\.\d+\.\d+)",
                block.group(2), re.I):
            claim = _valid_host_ip(raw) or raw
            if info["ip"] is None:
                info["ip"] = claim
            elif info["ip"] != claim:
                info["conflicted"] = True
    return out


def _parse_host_ip(report: str, running: str, management_vlans: set[int],
                   *, want_management: bool) -> str | None:
    vlans = _host_vlan_map(running)
    for host_id, info in _host_ip_claims(report).items():
        if info["conflicted"]:
            continue
        vlan = vlans.get(host_id)
        valid = _valid_host_ip(info["ip"]) if info["ip"] else None
        if not (valid and vlan is not None
                and (vlan in management_vlans) == want_management):
            continue
        return valid
    return None


def _onu_online(detail_info: str) -> bool | None:
    """ONU online menurut perangkat: `Phase state: working` di detail-info.

    Tanpa baris Phase state keadaannya tidak terbaca (None), bukan
    online: menganggapnya online menampilkan bacaan optik 0.00 dBm
    sebagai pengukuran sah (D17)."""
    phase = _kv_map(detail_info).get("phase state", "")
    if phase == "":
        return None
    return phase.lower() == "working"


def optical_block_offline() -> str:
    """Blok optik ONU tidak online: Tx/Rx tidak terukur, tampil N/A
    (bukan nilai lama yang seolah bacaan kini)."""
    rows = [
        f"{'Wavelength':<12}{'OLT':<22}{'ONU':<21}Attenuation",
        f"{'1310nm':<12}{'Rx :N/A':<22}{'Tx:N/A':<21}N/A",
        f"{'1490nm':<12}{'Tx :N/A':<22}{'Rx:N/A':<21}N/A",
        "ONU tidak online, level optik tidak terukur.",
    ]
    return "\n".join(rows)


def wan_block_offline(ip_host: str, running: str = "") -> str:
    """Blok WAN ONU tidak online: host tetap didaftar, IP host N/A dan
    PPPoE disconnected, karena IP lama bukan IP yang sedang terpasang."""
    blocks = list(_HOST_BLOCK_RE.finditer(clean_output(ip_host)))
    if not blocks:
        return block_text(ip_host)
    lines: list[str] = []
    # Host ID ganda adalah satu host (pola wan_block): baris WAN
    # ID yang sama tidak diduplikat hanya karena bloknya muncul
    # dua kali pada keluaran perangkat yang aneh.
    for host_id in _host_ip_claims(ip_host):
        lines.append(f"{'WAN ID:':<18}{host_id}")
        lines.append(f"{'IPv4 address:':<18}N/A")
    pppoe = parse_pppoe(running)
    if pppoe:
        nat = _PPPOE_NAT_RE.search(running or "")
        wan_id = _small_int(nat.group(1), 1, 64) if nat else 1
        lines.append("")
        lines.append(f"{'PPPoE WAN:':<18}{wan_id if wan_id is not None else nat.group(1)}")
        if nat:
            lines.append(f"{'NAT:':<18}{nat.group(2)}")
        lines.append(f"{'Username:':<18}{pppoe[0] or 'tidak terbaca'}")
        lines.append(f"{'Status:':<18}disconnected")
    return "\n".join(lines)


def status_report(*, attenuation: str, detail_info: str, ip_host: str,
                  eth: str, vlan: str, macs: str, equip: str = "",
                  running: str = "", olt_rx_dbm: float | None = None) -> str:
    online = _onu_online(detail_info)
    bodies = (
        optical_block_offline() if online is False
        else optical_block(attenuation, olt_rx_dbm),
        details_block(detail_info, equip),
        history_block(detail_info),
        wan_block_offline(ip_host, running) if online is False
        else wan_block(ip_host, running),
        lan_block(eth),
        vlan_block(vlan, eth),
        mac_block(macs),
    )
    return render(list(zip(STATUS_BLOCKS, bodies, strict=True)))


# --- Running config (3 blok) -------------------------------------------------------

def registration_block(detail_info: str, pon: str, onu_id: int) -> str:
    """Blok 1: `onu <id> type <T> sn <SN>` dari `show gpon onu detail-info` ONU itu saja.

    Nilainya dibaca dari perangkat (Type & Serial number), bukan dump config satu PON.
    """
    txt = clean_output(detail_info)
    # Baris Type/Serial ganda yang bertentangan tidak dipilihkan
    # diam-diam: blok registrasi yang salah serialnya lebih
    # berbahaya daripada tidak terbaca (pola _kv_map).
    types = set(re.findall(r"^\s*Type:\s*(\S+)", txt, re.M))
    serials = set(re.findall(r"^\s*Serial number:\s*(\S+)", txt, re.M))
    if len(types) != 1 or len(serials) != 1:
        return NOT_REPORTED
    return (f"interface gpon-olt_{pon}\n onu {onu_id} "
            f"type {next(iter(types))} sn {next(iter(serials))}")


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
_PPPOE_RE = re.compile(r"^\s*pppoe\s+\d+\b.*?\buser[ \t]+(\S+)(?:.*?\bpassword[ \t]+(\S+))?", re.I | re.M)
_PPPOE_LINE_RE = re.compile(r"^\s*pppoe\s+\d+\b.*$", re.I | re.M)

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
    pppoe_idx = next(
        (i for i, line in enumerate(lines) if _PPPOE_LINE_RE.match(line)), None)
    if pppoe_idx is None:
        return False
    for line in lines[pppoe_idx + 1:]:
        if re.match(r"\s*(user|password)\b", line, re.I):
            return True
    for line in lines[pppoe_idx + 1:]:
        stripped = line.strip()
        if not stripped:
            continue
        first = stripped.split(None, 1)[0].lower()
        if stripped.startswith("!") or first in _STANZA_END_STARTERS:
            return False
        return first not in MNG_STANZA_STARTERS
    return False


def parse_pppoe(running: str) -> tuple[str, str | None] | None:
    """(username, password) dari baris `pppoe N ... user U password P` di pon-onu-mng.

    None bila running-config tidak memuat PPPoE. PPPOE_UNREADABLE bila
    baris PPPoE ada tetapi pasangan tidak terbaca utuh. Hanya fakta dari
    perangkat; mode lain (DHCP/static/bridging) sengaja tidak ditebak
    dari teks ini.
    """
    if _pppoe_wrap_suspect(running):
        return PPPOE_UNREADABLE
    pairs = {(user, password or None)
             for user, password in _PPPOE_RE.findall(running or "")}
    if len(pairs) > 1:
        # Dua baris pppoe dengan pasangan berbeda: tidak bisa
        # diputuskan kredensial mana yang terpasang, tidak terbaca
        # (pola parse_wan_vlan), bukan baris pertama menang.
        return PPPOE_UNREADABLE
    m = _PPPOE_RE.search(running or "")
    if m:
        if len(m.group(1)) > 100:
            return PPPOE_UNREADABLE
        if m.group(2) is not None and len(m.group(2)) > 128:
            # Token raksasa dari baris rusak/tergabung bukan kredensial
            # sah; asimetris dengan username yang sudah dibatasi.
            return PPPOE_UNREADABLE
        if m.group(2) is None:
            line = _PPPOE_LINE_RE.search(running or "")
            if line and re.search(r"\bpassword\s*$", line.group(0), re.I):
                return PPPOE_UNREADABLE
        return (m.group(1), m.group(2))
    line = _PPPOE_LINE_RE.search(running or "")
    if line and re.search(r"\buser\b", line.group(0), re.I):
        return PPPOE_UNREADABLE
    return None


_WAN_FLOW_RE = re.compile(r"^\s*flow\s+1\s+pri\s+\d+\s+vlan\s+(\d+)\s*$", re.I | re.M)


def parse_wan_vlan(running: str) -> int | None:
    """VLAN WAN ONU = `flow 1 pri <p> vlan <N>` di stanza `pon-onu-mng`.

    `flow 1` adalah flow yang dipakai gemport 1 (layanan WAN) pada semua stanza nyata OLT
    ini; flow 2 dst. milik layanan lain (mgmt/VoIP) dan sengaja TIDAK dianggap VLAN WAN.
    None bila perangkat tidak melaporkan baris itu — tidak ada tebakan dari VLAN lain.
    Dua baris `flow 1` dengan VLAN berbeda = konflik, tidak ter-resolve
    (None), bukan baris pertama menang diam-diam.
    """
    values = {v for raw in _WAN_FLOW_RE.findall(running or "")
              if (v := _valid_vlan(raw)) is not None}
    return values.pop() if len(values) == 1 else None


_FLOW_RE = re.compile(r"^\s*flow\s+(\d+)\s+pri\s+\d+\s+vlan\s+(\d+)\s*$", re.I | re.M)
_GEM_FLOW_RE = re.compile(r"^\s*gemport\s+(\d+)\s+flow\s+(\d+)\s*$", re.I | re.M)
_IPHOST_RE = re.compile(r"^\s*ip-host\s+(\d+)\s+(.+)$", re.I | re.M)


def parse_ip_host_value(value: str) -> dict:
    """Nilai sesudah `ip-host N` -> {mode, ip, mask, gateway, dns}.

    Satu parser untuk kedua bentuk render perangkat (temuan
    putaran 56: dua parser lama tidak sepakat bentuknya sehingga
    satu jalur selalu membaca static sebagai tidak dikenal):
    bentuk running-config produksi `ip X mask Y gateway Z` dan
    bentuk `ip-address X[/prefix]`. Mode tidak dikenal menjawab
    {"mode": "unknown"}; pemanggil memutuskan jujur dari sana.
    IP sentinel 0.0.0.0/255.255.255.255 menjadi ip None dengan
    mode static tetap terbaca (penanda belum terpasang)."""
    text = (value or "").strip()
    if re.search(r"(?:^|\s)dhcp-enable\s+enable(?:\s|$)", text, re.I):
        return {"mode": "dhcp"}
    # Bentuk statis bisa diawali `dhcp-enable disable` (render
    # perangkat untuk ip-host statis): cari pola IP-nya di dalam
    # nilai, bukan hanya di awal.
    m = re.search(
        r"(?:^|\s)ip\s+(\S+)\s+mask\s+(\S+)\s+gateway\s+(\S+)"
        r"(?:\s+primary-dns\s+(\S+))?", text, re.I)
    if m:
        return {"mode": "static", "ip": _valid_host_ip(m.group(1)),
                "mask": m.group(2), "gateway": m.group(3),
                "dns": m.group(4)}
    m = re.search(
        r"(?:^|\s)ip-address\s+(\d+\.\d+\.\d+\.\d+)(?:/(\d+))?"
        r"(?:\s+mask\s+(\S+))?(?:\s+gateway\s+(\S+))?", text, re.I)
    if m:
        mask = m.group(3)
        if mask is None and m.group(2) is not None:
            # _small_int: prefix digit raksasa dari keluaran rusak
            # tidak boleh meledakkan int() dan menggagalkan parse.
            prefix = _small_int(m.group(2), 0, 32)
            if prefix is not None:
                mask = str(ip_network(f"0.0.0.0/{prefix}").netmask)
        return {"mode": "static", "ip": _valid_host_ip(m.group(1)),
                "mask": mask, "gateway": m.group(4), "dns": None}
    return {"mode": "unknown"}


def parse_management_ip(running: str) -> list[tuple[int, str, str | None]] | None:
    """Kandidat `(VLAN, mode, IP)` per flow, dari pasangan `ip-host N` ↔ `gemport N`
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
    flows, flow_conflicts = _unique_map(
        (f_int, v) for flow, raw in _FLOW_RE.findall(text)
        if (v := _valid_vlan(raw)) is not None
        and (f_int := _small_int(flow, 1, 64)) is not None)
    gems, gem_conflicts = _unique_map(
        (g_int, f_int) for gem, flow in _GEM_FLOW_RE.findall(text)
        if (g_int := _small_int(gem, 1, 64)) is not None
        and (f_int := _small_int(flow, 1, 64)) is not None)
    hosts, host_conflicts = _unique_map(
        (n_int, value.strip()) for n, value in _IPHOST_RE.findall(text)
        if (n_int := _small_int(n, 1, 64)) is not None)
    # Duplikat bertentangan pada rantai yang BERPASANGAN (gemport
    # menunjuk dua flow, flow ber-VLAN ganda, ip-host ganda berbeda)
    # adalah bentuk ambigu: seluruh daftar tidak ter-resolve (None),
    # bukan salah satu nilai dipilihkan diam-diam. Konflik pada host
    # tak berpasangan tetap dilewati seperti host tak berpasangan lain.
    if gem_conflicts or flow_conflicts & set(gems.values()) \
            or host_conflicts & set(gems):
        return None
    out: list[tuple[int, str, str | None]] = []
    for gem, flow in sorted(gems.items()):
        if flow not in flows:
            continue
        value = hosts.get(gem)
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
            else:
                return None  # bentuk tidak dikenal
        out.append((flows[flow], mode, ip))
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
    for vlan, _mode, _ip in candidates or []:
        if vlan not in management:
            return vlan
    return None


# --- Info SW ----------------------------------------------------------------------

_REGION_RE = re.compile(
    r"^\s*(?:Software\s+)?Region\s*(\d+)\s*(?:version)?\s*:.*$", re.I | re.M
)


def software_regions(equip: str) -> str:
    """Region 1/2 hanya ditampilkan bila perangkat benar-benar melaporkannya.

    Pada C300/C320 field per-region itu OMCI-only dan tidak keluar di CLI (dicatat juga
    oleh driver referensi). Tidak ada tebakan di sini.
    """
    lines = [m.group(0).strip() for m in _REGION_RE.finditer(equip or "")]
    return "\n".join(lines) if lines else f"{NOT_REPORTED} (CLI tidak mengekspos Region 1/2)"


def software_report(*, equip: str, capability: str) -> str:
    return render([
        (SOFTWARE_BLOCKS[0], block_text(equip)),
        (SOFTWARE_BLOCKS[1], block_text(capability)),
        (SOFTWARE_BLOCKS[2], software_regions(equip)),
    ])
