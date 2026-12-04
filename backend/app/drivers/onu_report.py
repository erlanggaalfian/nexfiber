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

import re
from ipaddress import ip_address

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
    spasi sebelum titik dua ditoleransi seperti keluaran equip). Baris pertama
    per label menang; baris tanpa titik dua dilewati."""
    out: dict[str, str] = {}
    for line in clean_output(text).split("\n"):
        m = re.match(r"^\s*([A-Za-z][^:]{1,40}?)\s*:\s*(.*)$", line)
        key = m.group(1).strip().lower() if m else ""
        if m and key not in out:
            out[key] = m.group(2).strip()
    return out


_ATT_UP_RE = re.compile(
    r"^\s*up\s+Rx\s*:\s*(-?[\d.]+)\(dbm\)\s+Tx\s*:\s*(-?[\d.]+)\(dbm\)\s+(-?[\d.]+)\(dB\)",
    re.I | re.M)
_ATT_DOWN_RE = re.compile(
    r"^\s*down\s+Tx\s*:\s*(-?[\d.]+)\(dbm\)\s+Rx\s*:\s*(-?[\d.]+)\(dbm\)\s+(-?[\d.]+)\(dB\)",
    re.I | re.M)
_ATT_1310_RE = re.compile(
    r"^\s*1310nm\s+Rx\s*:\s*(-?[\d.]+)\(dbm\)\s+Tx\s*:\s*(-?[\d.]+)\(dbm\)\s+(-?[\d.]+)\(dB\)",
    re.I | re.M)
_ATT_1490_RE = re.compile(
    r"^\s*1490nm\s+Tx\s*:\s*(-?[\d.]+)\(dbm\)\s+Rx\s*:\s*(-?[\d.]+)\(dbm\)\s+(-?[\d.]+)\(dB\)",
    re.I | re.M)


def optical_block(attenuation: str, olt_rx_dbm: float | None) -> str:
    """Blok 1: tabel gelombang 1310/1490 dari `show pon power attenuation`.

    Perangkat melaporkan baris `up` (1310nm: Rx OLT, Tx ONU) dan `down`
    (1490nm: Tx OLT, Rx ONU) beserta atenuasinya; nilai diteruskan apa
    adanya. Bila tabel tidak ter-parse, jatuh ke teks perangkat + baris Rx
    OLT SNMP bila ada (jalur lama).
    """
    text = clean_output(attenuation)
    up = _ATT_UP_RE.search(text) or _ATT_1310_RE.search(text)
    down = _ATT_DOWN_RE.search(text) or _ATT_1490_RE.search(text)
    if up and down:
        def _cell(raw: str, kind: str) -> str:
            try:
                value = float(raw)
            except ValueError:
                return "N/A"
            # 0.00 dari CLI = belum terukur, bukan bacaan (D17):
            # Rx sah -40..0, Tx sah -10..+15 (sama decoder refresh).
            if kind == "rx" and not -40.0 <= value < 0:
                return "N/A"
            if kind == "tx" and not -10.0 <= value <= 15.0:
                return "N/A"
            return f"{raw}(dbm)"

        up_rx = "Rx :" + _cell(up.group(1), "rx")
        up_tx = "Tx:" + _cell(up.group(2), "tx")
        down_tx = "Tx :" + _cell(down.group(1), "tx")
        down_rx = "Rx:" + _cell(down.group(2), "rx")
        rows = [
            f"{'Wavelength':<12}{'OLT':<22}{'ONU':<21}Attenuation",
            f"{'1310nm':<12}{up_rx:<22}{up_tx:<21}{up.group(3)}(dB)",
            f"{'1490nm':<12}{down_tx:<22}{down_rx:<21}{down.group(3)}(dB)",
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
    m = re.search(rf"{re.escape(label)}:\s*(\S+)", block, re.I)
    return m.group(1) if m else ""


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
    lines: list[str] = []
    active: dict[int, bool] = {}
    for block in blocks:
        host_id = _small_int(block.group(1), 1, 64)
        if host_id is None:
            continue
        body = block.group(2)
        ip = _host_field(body, "Current IP address")
        is_active = _valid_host_ip(ip) is not None
        active[host_id] = is_active
        lines.append(f"{'WAN ID:':<18}{host_id}")
        if not is_active:
            continue
        for label, value in (
            ("MAC address", _host_field(body, "MAC address")),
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


def vlan_block(vlan: str, eth: str = "") -> str:
    """Blok 6: tabel VLAN realtime per port eth.

    Firmware ini menolak `remote-onu vlan` (%Error 20202): port eth dikenal
    dari keluaran interface eth, dan mode/VLAN per port memang tidak
    dilaporkan perangkat, jadi barisnya N/A / -- (bukan VLAN karangan).
    Bila perintah suatu saat menjawab tabel, barisnya dirender apa adanya.
    """
    text = clean_output(vlan)
    parsed = [tuple(row) for row in _VLAN_ROW_RE.findall(text)]
    if parsed:
        rows = [f"{'Interface':<14}{'Mode':<12}{'VLAN-ID':<11}{'Def-Prio':<12}Vlan-list"]
        rows += [f"{i:<14}{m:<12}{v:<11}{d:<12}{lst}".rstrip() for i, m, v, d, lst in parsed]
        return "\n".join(rows)
    ports = [p for p, *_ in _eth_ports(eth)]
    if not ports:
        return block_text(vlan)
    rows = [f"{'Interface':<14}{'Mode':<12}{'VLAN-ID':<11}{'Def-Prio':<12}Vlan-list"]
    rows += [f"{p:<14}{'N/A':<12}{'--':<11}{'--':<12}--" for p in ports]
    return "\n".join(rows)


_MAC_ROW_RE = re.compile(
    r"^([0-9a-fA-F]{4}\.[0-9a-fA-F]{4}\.[0-9a-fA-F]{4}|[0-9a-fA-F:]{17})"
    r"\s+(\d+)\s+(\S+)\s+(\S+)\s+vport\s+(\d+)", re.M)


def _mac_colon(mac: str) -> str:
    if ":" in mac:
        return mac.lower()
    digits = mac.replace(".", "").lower()
    return ":".join(digits[i:i + 2] for i in range(0, 12, 2))


def mac_block(macs: str) -> str:
    """Blok 7: tabel MAC dari `show mac gpon onu`, MAC ditulis format kolon."""
    parsed = _MAC_ROW_RE.findall(clean_output(macs))
    if not parsed:
        return block_text(macs)
    rows = [f"{'Mac address':<20}{'Vlan':<6}{'Type':<10}{'Port':<25}Vc"]
    rows += [
        f"{_mac_colon(mac):<20}{vlan:<6}{typ:<10}{port:<25}vport {vc}"
        for mac, vlan, typ, port, vc in parsed
    ]
    return "\n".join(rows)


_HOST_BLOCK_RE = re.compile(r"host\s+id\s*:\s*(\d+)(.*?)(?=host\s+id\s*:|$)", re.I | re.S)
_VLANFILTER_RE = re.compile(r"^\s*vlan-filter\s+iphost\s+(\d+)\s+.*?\s+vlan\s+(\d+)\s*$",
                            re.I | re.M)


def _valid_vlan(text: str) -> int | None:
    """Nomor VLAN 1..4094 dari teks perangkat; di luar itu bukan VLAN."""
    return _small_int(text, 1, 4094)


def _host_vlan_map(running: str) -> dict[int, int]:
    """VLAN tiap host `N` dari running-config: pasangan PERTAMA `vlan-filter iphost N
    ... vlan V` (jalur nyata — host bisa punya IP walau tanpa baris `ip-host N`, lihat
    laporan produksi), fallback pasangan lama `ip-host N` ↔ `gemport N flow F`
    ↔ `flow F ... vlan V` (aturan DECISIONS.md). Host tanpa pasangan dilewati."""
    text = running or ""
    out = {n_int: v for n, raw in _VLANFILTER_RE.findall(text)
           if (v := _valid_vlan(raw)) is not None
           and (n_int := _small_int(n, 1, 64)) is not None}
    flows = {f_int: v for f, raw in _FLOW_RE.findall(text)
             if (v := _valid_vlan(raw)) is not None
             and (f_int := _small_int(f, 1, 64)) is not None}
    gems = {g_int: f_int for g, f in _GEM_FLOW_RE.findall(text)
            if (g_int := _small_int(g, 1, 64)) is not None
            and (f_int := _small_int(f, 1, 64)) is not None}
    for n, _ in _IPHOST_RE.findall(text):
        # BUG lama: `n` dari regex adalah str, sedangkan kunci `out` int — `n not in
        # out` selalu True, jadi fallback bisa MENIMPA pasangan vlan-filter yang sudah
        # benar dengan pasangan flow lama. Bandingkan dalam bentuk int.
        n_int = _small_int(n, 1, 64)
        if n_int is not None and n_int not in out and n_int in gems and gems[n_int] in flows:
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


def _parse_host_ip(report: str, running: str, management_vlans: set[int],
                   *, want_management: bool) -> str | None:
    vlans = _host_vlan_map(running)
    for block in _HOST_BLOCK_RE.finditer(report or ""):
        ip = re.search(r"Current IP address:\s*(\d+\.\d+\.\d+\.\d+)", block.group(2), re.I)
        host_id = _small_int(block.group(1), 1, 64)
        vlan = vlans.get(host_id) if host_id is not None else None
        valid = _valid_host_ip(ip.group(1)) if ip else None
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
    for block in blocks:
        host_id = _small_int(block.group(1), 1, 64)
        if host_id is None:
            continue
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
    typ = re.search(r"^\s*Type:\s*(\S+)", txt, re.M)
    sn = re.search(r"^\s*Serial number:\s*(\S+)", txt, re.M)
    if not (typ and sn):
        return NOT_REPORTED
    return f"interface gpon-olt_{pon}\n onu {onu_id} type {typ.group(1)} sn {sn.group(1)}"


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


def parse_pppoe(running: str) -> tuple[str, str | None] | None:
    """(username, password) dari baris `pppoe N ... user U password P` di pon-onu-mng.

    None bila running-config tidak memuat PPPoE. PPPOE_UNREADABLE bila
    baris PPPoE ada tetapi pasangan tidak terbaca utuh. Hanya fakta dari
    perangkat; mode lain (DHCP/static/bridging) sengaja tidak ditebak
    dari teks ini.
    """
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
    """
    m = _WAN_FLOW_RE.search(running or "")
    return _valid_vlan(m.group(1)) if m else None


_FLOW_RE = re.compile(r"^\s*flow\s+(\d+)\s+pri\s+\d+\s+vlan\s+(\d+)\s*$", re.I | re.M)
_GEM_FLOW_RE = re.compile(r"^\s*gemport\s+(\d+)\s+flow\s+(\d+)\s*$", re.I | re.M)
_IPHOST_RE = re.compile(r"^\s*ip-host\s+(\d+)\s+(.+)$", re.I | re.M)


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
    flows = {f_int: v for flow, raw in _FLOW_RE.findall(text)
             if (v := _valid_vlan(raw)) is not None
             and (f_int := _small_int(flow, 1, 64)) is not None}
    gems = {g_int: f_int for gem, flow in _GEM_FLOW_RE.findall(text)
            if (g_int := _small_int(gem, 1, 64)) is not None
            and (f_int := _small_int(flow, 1, 64)) is not None}
    hosts = {n_int: value.strip() for n, value in _IPHOST_RE.findall(text)
             if (n_int := _small_int(n, 1, 64)) is not None}
    out: list[tuple[int, str, str | None]] = []
    for gem, flow in sorted(gems.items()):
        if flow not in flows:
            continue
        value = hosts.get(gem)
        if value is None:
            mode, ip = "inactive", None
        else:
            static = re.search(r"ip-address\s+(\d+\.\d+\.\d+\.\d+)(?:/\d+)?(?:\s|$)", value, re.I)
            if re.search(r"(?:^|\s)dhcp-enable\s+enable(?:\s|$)", value, re.I):
                mode, ip = "dhcp", None
            elif static:
                # Sentinel 0.0.0.0/255.255.255.255 = belum terpasang
                # (DECISIONS), bukan IP host (D13): mode static tetap
                # terbaca, IP kosong jujur.
                ip = _valid_host_ip(static.group(1))
                mode = "static"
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
