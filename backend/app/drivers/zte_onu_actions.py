"""Pembangun perintah CLI ZTE C320 untuk aksi/konfigurasi ONU (modal SmartOLT).

Semua fungsi di sini PURE (list[str] perintah, tanpa I/O) supaya bisa diuji tanpa OLT.
Driver hanya mengirimkannya lewat `send_config_set`.

Sumber sintaks: probe `?` (context-sensitive help) langsung di OLT TGR (id=8) pada ONU uji
gpon-onu_1/4/1:11, 2026-10-25. Yang TIDAK terbukti di device TIDAK ditulis di sini —
`SUPPORTED_KINDS` adalah daftar putihnya, sisanya dijawab 501 oleh service.

Transkrip help yang dipakai (ringkas, mode `pon-onu-mng`):
  vlan port <uni> mode {tag|hybrid|trunk|transparent} [vlan <id>|def-vlan <id>]
  vlan port <uni> vlan {<1-4094>|all}       (daftar: "X,X..." atau "X-X")
  vlan-filter ethuni <eth> pri <0-7> vlan <id>
  vlan-filter-mode ethuni <eth> tag-filter {discard|forward|vlan-filter|...}
  dhcp-ip ethuni <eth> {no-ctrl|from-internet|from-onu|forbidden}
  interface eth <eth> state {lock|unlock}
  interface wifi <wifi> state {lock|unlock}
  ssid ctrl <wifi> name <WORD 1-32>
  ssid auth wpa <wifi> {wpa-psk|wpa2-psk|wpa-wpa2-psk} encrypt {aes|tkip|...} key <WORD 8-63>
  no ssid ctrl <wifi>
  voip protocol {sip|h248|mgcp|none|non-omci}
  mgmt-ip {<A.B.C.D> <mask>|auto-assign [host]|release}
mode `interface gpon-onu_...`:
  name <WORD>, description <WORD>, type <WORD>, enable, disable, clear,
  service-port N vport N user-vlan V vlan V, tcont/gemport, iptv ...
mode `interface gpon-olt_...`: onu <id> type <nama> [sn ...]
"""

from __future__ import annotations

import ipaddress
import re

from app.core.exceptions import short_repr
from app.core.ipv4 import (
    StaticIpv4Error,
    normalize_ipv4,
    normalize_static_ipv4,
    validate_url_host,
    validate_url_path,
)
from app.core.serial import CLI_TOKEN_PATTERN, normalize_serial
from app.drivers.errors import CommandValidationError

VLAN_MIN, VLAN_MAX = 1, 4094

#: Rack OLT di semua nama interface `gpon-onu_`/`gpon-olt_`. SATU-SATUNYA sumber
#: rack yang tersedia: tidak ada kolom rack di `olts`/`pon_ports` (hanya slot, port,
#: dan ifindex), dan skema ifindex PON (1012.3.28) hanya mengkode slot/port — jadi
#: rack tidak bisa diturunkan dari DB mana pun. `show card` memang punya kolom Rack,
#: tapi kartu tidak disimpan per PON. Semua transkrip di repo memakai rack 1 (C320
#: satu rak yang teramati); bila OLT multi-rak dipakai, rack harus jadi kolom DB +
#: migrasi, bukan sekadar mengganti angka di sini.
RACK = 1

# Mode port eth: label SmartOLT -> mode CLI ZTE. "lan"/"access" dua-duanya tagged
# single-VLAN di ZTE (tidak ada kata "lan"/"access" di CLI-nya).
ETH_MODE_CLI = {
    "lan": "tag",
    "access": "tag",
    "hybrid": "hybrid",
    "trunk": "trunk",
    "transparent": "transparent",
}
WIFI_MODES = ("lan", "access", "hybrid", "trunk")
DHCP_CLI = {
    "none": "no-ctrl",
    "isp": "from-internet",
    "onu": "from-onu",
    "forbidden": "forbidden",
}
# Auth WiFi SmartOLT -> kata kunci `ssid auth wpa`. "open" = hapus auth (tanpa key).
WIFI_AUTH_CLI = {"wpa2": "wpa2-psk", "auto": "wpa-wpa2-psk"}

SSID_MAX = 32
WPA_KEY_MIN, WPA_KEY_MAX = 8, 63

#: kind -> (menulis ke perangkat?, catatan). Satu-satunya daftar putih aksi.
SUPPORTED_KINDS: dict[str, tuple[bool, str | None]] = {
    "attached-vlans": (True, None),
    "eth-port": (True, None),
    "wifi-port": (True, "Requires an ONU with a WiFi UNI; the OLT rejects ONUs without WiFi."),
    # Catatan wajib tampil: clear tidak menghapus auth/key WPA
    # (batas firmware di docstring build_wifi_clear), jadi aksi
    # ini tidak boleh terbaca sebagai WiFi bersih total.
    "wifi-clear": (True, "Only resets the SSID name, port VLAN, and state; "
                         "the old WPA auth/key cannot be removed by the firmware "
                         "and stays active until overwritten by the next WiFi "
                         "settings."),
    "external-id": (False, "Nexfiber DB column only."),
    "onu-type": (True, None),
    "speed-profile": (True, None),
    "mgmt-ip": (True, "Management IP ip-host 2: management-type VLAN + management tcont profile on the OLT."),
    "onu-mode": (True, "ONU Mode + WAN Setup: OMCI uses the SmartOLT production syntax (pppoe 1, ip-host 1) as a job; TR-069 via ACS."),
    "voip-enable": (True, None),
    "voip-disable": (True, None),
    "reboot": (True, None),
    "disable": (True, None),
    "enable": (True, None),
    "resync-config": (True, None),
    "replace-sn": (True, "Run as a Replace ONU job (delete, then full authorization)."),
    "move": (True, "Run as a move PON job (delete, then full authorization on the target PON)."),
    "delete": (True, None),
}

#: kind -> alasan 501. Sintaks belum terbukti di perangkat; jangan dikarang.
UNSUPPORTED_KINDS: dict[str, str] = {
    "restore-factory": (
        "Factory restore syntax is not yet proven on a test device: "
        "the command is only assembled following the pon-onu-mng pattern without "
        "a CLI transcript. Command evidence from a test device is required."
    ),
    "iptv": (
        "IPTV commands on an ONU interface require an IPTV profile (channel, package, "
        "and access rights) that does not exist yet in Nexfiber; without a profile, the OLT rejects the command."
    ),
}


def validate_position(slot: int, port: int,
                      onu_id: int | None = None) -> tuple[int, int, int | None]:
    """Posisi PON/ONU yang sah untuk nama interface CLI.

    Batas keluarga (slot/port 1..64, onu_id 1..256, sama dengan
    MAX_SLOT/MAX_PORT/MAX_ONU_ID driver): batas sasis per model
    (C300: slot 14) ditegakkan driver pemanggil lewat hook
    MAX_SLOT-nya. Int sejati: bool/float/teks dari payload atau
    baris korup sebelumnya terinterpolasi apa adanya menjadi
    nama interface karangan (`gpon-onu_1/True/1:1`,
    `gpon-onu_1/1.5/1:1`) yang dikirim ke device dan ditolak
    dengan sebab yang tidak menunjuk posisi rusaknya, atau
    meledak TypeError di perbandingan batas (putaran 143 D2)."""
    for value, lo, hi, label in (
            (slot, 1, 64, "Slot"), (port, 1, 64, "Port"),
            (onu_id, 1, 256, "ONU ID")):
        if value is None and label == "ONU ID":
            continue
        if not isinstance(value, int) or isinstance(value, bool)\
                or not lo <= value <= hi:
            raise CommandValidationError(
                f"{label} must be {lo}..{hi}, got {short_repr(value)}")
    return slot, port, onu_id


def onu_iface(slot: int, port: int, onu_id: int) -> str:
    if onu_id is None:
        raise CommandValidationError("ONU ID must be 1..256, got None")
    validate_position(slot, port, onu_id)
    return f"gpon-onu_{RACK}/{slot}/{port}:{onu_id}"


def olt_iface(slot: int, port: int) -> str:
    validate_position(slot, port)
    return f"gpon-olt_{RACK}/{slot}/{port}"


def validate_vlan(vlan: int | None) -> int:
    if not isinstance(vlan, int) or isinstance(vlan, bool) or not VLAN_MIN <= vlan <= VLAN_MAX:
        raise CommandValidationError(f"VLAN must be {VLAN_MIN}..{VLAN_MAX}, got {short_repr(vlan)}")
    return vlan


def _require_bool(value: bool, label: str) -> bool:
    """Boolean sejati untuk sakelar perintah CLI (putaran 218 D1).

    Builder memakai truthiness (`'unlock' if enabled else 'lock'`,
    `'forward' if wan_remote else 'discard'`), jadi nilai non-bool
    truthy dari payload/baris korup ("false", 1, "true") menghasilkan
    perintah KEBALIKAN niat: ONU yang diminta nonaktif justru
    di-enable, dan akses WAN yang diminta tertutup justru dibuka
    forward. Validator lain di berkas ini (posisi, VLAN, kbps)
    menolak tipe salah di titik terakhir; sakelar boolean kini
    sama. Lapisan service sudah menolak non-bool dengan 422, jadi
    ini pagar terakhir di builder, bukan perubahan kontrak API.
    """
    if not isinstance(value, bool):
        raise CommandValidationError(
            f"{label} must be boolean, got {short_repr(value)}")
    return value


#: Batas wajar service-port tercatat per ONU untuk pencabutan sisa:
#: daftar baru maksimal 32 VLAN, dan perangkat nyata tidak memasang
#: ratusan service-port pada satu ONU. Di atas ini data DB korup.
MAX_PREVIOUS_SERVICE_PORTS = 64
MAX_SERVICE_PORT_INDEX = 512


def validate_vlans(vlans: list[int]) -> list[int]:
    if not isinstance(vlans, (list, tuple)) or not vlans:
        raise CommandValidationError("VLAN list must not be empty")
    out = sorted({validate_vlan(v) for v in vlans})
    if len(out) > 32:
        raise CommandValidationError("Maximum 32 VLANs per ONU")
    return out


def validate_ip(value: str) -> str:
    # Payload job lama/JSON bisa membawa non-string (None, angka,
    # list): tanpa penjaga tipe, .strip() meledak AttributeError yang
    # bukan CommandValidationError, sehingga worker me-retry kegagalan
    # deterministik ini tiga kali dan melaporkannya "kesalahan
    # internal" alih-alih validasi permanen yang jujur.
    if not isinstance(value, str):
        raise CommandValidationError(f"Invalid IP: {short_repr(value)}")
    try:
        return str(ipaddress.IPv4Address(value.strip()))
    except Exception as exc:  # noqa: BLE001 - pesan pendek untuk API
        raise CommandValidationError(f"Invalid IP: {short_repr(value)}") from exc


def validate_netmask(value: str) -> str:
    ip = validate_ip(value)
    try:
        network = ipaddress.IPv4Network(f"0.0.0.0/{ip}", strict=False)
    except ValueError as exc:
        # Netmask tidak kontigu (255.255.0.255) melempar NetmaskValueError
        # dari konstruksi IPv4Network: itu galat masukan klien (422),
        # bukan bug server (500).
        raise CommandValidationError("Invalid netmask") from exc
    return str(network.netmask)


def validate_static_trio(ip: str | None, netmask: str | None,
                         gateway: str | None) -> tuple[str, str, str]:
    """Trio statis (ip, mask, gateway) kanonis untuk builder.

    Builder adalah titik terakhir semua pemanggil (payload job
    lama/korup bisa mencapainya tanpa lewat service): validasi
    per-field saja meloloskan IP multicast, mask 0.0.0.0,
    gateway di luar subnet, dan IP sama gateway ke device
    (putaran 179 D3). Satu definisi dengan service lewat
    normalize_static_ipv4; gateway wajib karena bentuk
    ip-host tanpa gateway belum terbukti di device dan
    IP manajemen tanpa gateway tidak bisa menjangkau ACS."""
    if not ip:
        raise CommandValidationError("static mode requires ip")
    if not netmask:
        raise CommandValidationError("static mode requires netmask")
    if not gateway:
        raise CommandValidationError("static mode requires gateway")
    try:
        ip_c, mask_c, gw_c = normalize_static_ipv4(ip, netmask, gateway)
    except StaticIpv4Error as exc:
        raise CommandValidationError(str(exc)) from None
    return ip_c, mask_c, gw_c


# [0-9] bukan \d (putaran 155 D1): \d menerima digit Unicode
# (mis. Arab) yang bukan bentuk UNI perangkat ASCII.
# \Z bukan $ (putaran 357 D1, kelas 353): $ cocok sebelum newline
# penutup, jadi "eth_0/1\n" dikembalikan sebagai nama UNI sah.
_UNI_RE = re.compile(r"^(eth|wifi|veip)_[0-9]+/[0-9]+\Z")


def eth_uni(port: int) -> str:
    # bool adalah subclass int: eth_uni(True) sebelumnya menjawab
    # eth_0/1 karangan dari nilai boolean payload.
    if not isinstance(port, int) or isinstance(port, bool)\
            or not 1 <= port <= 24:
        raise CommandValidationError("Port eth 1..24")
    return f"eth_0/{port}"


def wifi_uni(port: int) -> str:
    if not isinstance(port, int) or isinstance(port, bool)\
            or not 1 <= port <= 8:
        raise CommandValidationError("Port WiFi 1..8")
    return f"wifi_0/{port}"


def validate_uni(name: str) -> str:
    if not isinstance(name, str) or not _UNI_RE.match(name):
        raise CommandValidationError(f"Invalid UNI name: {short_repr(name)}")
    return name


def validate_ssid(ssid: str) -> str:
    if not isinstance(ssid, str):
        raise CommandValidationError(f"Invalid SSID: {short_repr(ssid)}")
    ssid = ssid.strip()
    if not 1 <= len(ssid) <= SSID_MAX:
        raise CommandValidationError(f"SSID 1..{SSID_MAX} characters")
    # Batas perangkat 1..32 adalah byte (WORD CLI dan SSID 802.11
    # sama-sama berorde byte): SSID multibyte 32 karakter bisa
    # melebihi 32 byte dan ditolak/dipotong perangkat sesudah
    # perintah terkirim. Tolak di validator dengan sebab yang benar.
    # Surogat tunggal tidak bisa dikodekan UTF-8: UnicodeEncodeError
    # bukan CommandValidationError sehingga sebelumnya lolos menjadi
    # 500 (putaran 288); nilai tak terkodekan adalah masukan tidak sah.
    try:
        ssid_bytes = ssid.encode("utf-8")
    except UnicodeEncodeError:
        raise CommandValidationError(
            "SSID contains characters that cannot be encoded") from None
    if len(ssid_bytes) > SSID_MAX:
        raise CommandValidationError(f"SSID maximum {SSID_MAX} bytes")
    # Karakter kontrol non-whitespace (\x03, \x07, \x1b, \x7f)
    # tidak tertutup cek isspace: tanpa penolakan eksplisit SSID
    # lolos builder lalu ditolak transport sesudah sesi CLI
    # dibuka, berakhir gagal generik alih-alih 422 di pintu masuk
    # (paritas validator SSID TR-069).
    if any(ord(c) < 32 or ord(c) == 127 for c in ssid):
        raise CommandValidationError("SSID contains control characters")
    if any(c.isspace() and c != " " for c in ssid) or '"' in ssid or "?" in ssid:
        raise CommandValidationError("SSID contains characters not accepted by the OLT CLI")
    # Titik koma pemisah perintah parser perangkat (putaran
    # 323 D3, paritas _validate_cli_token putaran 299 D2):
    # SSID ber-";" terpasang berbeda dari yang tercatat atau
    # fragmen sesudahnya dieksekusi sebagai perintah lain.
    if ";" in ssid:
        raise CommandValidationError(
            "SSID must not contain semicolons (device CLI command separator)")
    return ssid


def validate_wpa_key(key: str) -> str:
    if not isinstance(key, str):
        raise CommandValidationError("Invalid WiFi Password")
    # Batas atas frasa WPA adalah byte, bukan karakter (269
    # D7, paritas validator TR-069 putaran 157): 63 karakter
    # multibyte bisa 252 byte dan perangkat menolak atau
    # memotongnya sehingga kunci terpasang berbeda dari yang
    # tercatat. Batas bawah tetap 8 karakter frasa.
    try:
        key_bytes = key.encode("utf-8")
    except UnicodeEncodeError:
        raise CommandValidationError(
            "WiFi Password contains characters that cannot be encoded") from None
    if len(key) < WPA_KEY_MIN or len(key_bytes) > WPA_KEY_MAX:
        raise CommandValidationError(
            f"WiFi Password {WPA_KEY_MIN}..{WPA_KEY_MAX} characters "
            f"(max {WPA_KEY_MAX} bytes)")
    if any(ord(c) < 32 or ord(c) == 127 for c in key):
        raise CommandValidationError("WiFi Password contains control characters")
    if any(c.isspace() for c in key) or "?" in key:
        raise CommandValidationError("WiFi Password must not contain spaces or '?'")
    # Kunci dikirim sebagai token tak terkuotasi terakhir
    # (`... key {password}`): tanda kutip bisa membuka string
    # terkuotasi di parser CLI perangkat sehingga kunci yang
    # terpasang berbeda dari yang tercatat, atau perintah
    # ditolak dengan sebab yang tidak menunjuk kuncinya. Tolak
    # di validator seperti SSID (putaran 104 D4).
    if '"' in key:
        raise CommandValidationError(
            "WiFi Password must not contain quotes")
    # Titik koma pemisah perintah parser perangkat (putaran
    # 323 D3, paritas _validate_cli_token): kunci ber-";"
    # terpasang berbeda dari kunci tercatat tanpa readback
    # yang menangkapnya.
    if ";" in key:
        raise CommandValidationError(
            "WiFi Password must not contain semicolons "
            "(device CLI command separator)")
    return key


def validate_cli_text(value: str, label: str = "Text") -> str:
    """Teks bebas yang masuk perintah config (name/description ONU, deskripsi
    VLAN): spasi boleh (nama pelanggan memang ber-spasi), tetapi karakter
    kontrol dan baris baru ditolak — string JSON bisa memuat newline, dan
    satu perintah yang mengandung newline adalah dua perintah di CLI
    device (injeksi perintah config)."""
    if not isinstance(value, str):
        raise CommandValidationError(f"{label} is invalid: {short_repr(value)}")
    # Batas panjang titik terakhir builder (putaran 345 D3),
    # paritas validator token/profil/SSID di berkas ini: teks
    # raksasa dari payload/baris korup terkirim sebagai satu
    # perintah CLI raksasa yang dipotong atau ditolak
    # perangkat, terpasang berbeda dari nilai tercatat. 512
    # adalah lebar kolom terlebar pemanggilnya (description
    # ONU); skema API jauh lebih ketat (100/128/255).
    if len(value) > 512:
        raise CommandValidationError(
            f"{label} must be at most 512 characters")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise CommandValidationError(
            f"{label} contains control characters or newlines")
    # Surogat tunggal lolos cek kontrol di atas (ord-nya bukan
    # kontrol) tetapi tidak bisa dikodekan UTF-8 ke transport:
    # tolak sebagai masukan tidak sah, bukan galat transport
    # generik sesudah sesi CLI dibuka (putaran 288).
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise CommandValidationError(
            f"{label} contains characters that cannot be encoded") from None
    # "?" di CLI ZTE memicu help seketika: perintah berhenti di sana
    # dan keluaran help tanpa pola error terbaca sukses palsu (D18).
    if "?" in value:
        raise CommandValidationError(
            f"{label} must not contain a question mark (triggers device CLI help)")
    # Titik dua pada name/description ONU dibuang diam-diam
    # oleh C300 tanpa %Error (terbukti live TGR 2026-12-11:
    # description ONU-6:106 diterima prompt tetapi tidak
    # pernah muncul di running-config, sedangkan ONU-6-106
    # tersimpan): verifikasi keadaan akhir lalu gagal
    # selamanya. Tolak di builder supaya gagalnya jujur dan
    # bisa diperbaiki operator.
    if ":" in value and label in ("ONU Name", "ONU Description"):
        raise CommandValidationError(
            f"{label} must not contain a colon (the device silently "
            "drops colon text); use a dash instead")
    # Tanda kutip ganda membuka string terkuotasi di parser
    # perangkat: teks bebas yang memuatnya terpasang berbeda dari
    # nilai tercatat (atau menunggu penutup kutip di prompt
    # berikutnya), alasan yang sama yang sudah menolaknya pada
    # token CLI dan SSID/WPA (putaran 104 D4) tetapi tertinggal
    # di teks bebas (putaran 215 D1). Kutip tunggal tidak
    # ditolak: perangkat menggemakan name/description tanpa
    # kuotasi dan nama pelanggan sah memuatnya.
    if '"' in value:
        raise CommandValidationError(
            f"{label} must not contain double quotes "
            "(opens a quoted string in the device CLI parser)")
    # Titik koma pemisah perintah parser perangkat (putaran
    # 323 D3, paritas _validate_cli_token putaran 299 D2):
    # teks bebas ber-";" mengeksekusi fragmen sesudahnya
    # sebagai perintah terpisah di mode yang sama.
    if ";" in value:
        raise CommandValidationError(
            f"{label} must not contain semicolons "
            "(device CLI command separator)")
    # Spasi tepi dikanonisasi dan hasil kosong ditolak, sama
    # seperti validator SSID/profil/token CLI di berkas ini dan
    # clean_optional_text skema (putaran 512 D1): perangkat
    # menyimpan bentuk ter-strip-nya (verifikasi keadaan akhir
    # _verify_onu_text_fields men-strip nilai yang diharapkan),
    # jadi nilai warisan ber-spasi tepi yang dikembalikan apa
    # adanya tidak pernah sama dengan keadaan terbaca dan
    # upsert mengirim ulang name/description pada setiap jalan,
    # sedangkan nilai spasi-saja yang truthy terkirim sebagai
    # perintah tanpa isi. Pemeriksaan kontrol di atas tetap
    # atas nilai mentah: newline di tepi tidak diselamatkan
    # strip ini.
    cleaned = value.strip()
    if not cleaned:
        raise CommandValidationError(f"{label} must not be empty")
    return cleaned


def validate_profile_name(name: str) -> str:
    if not isinstance(name, str):
        raise CommandValidationError(f"Invalid profile name: {short_repr(name)}")
    name = name.strip()
    # Satu definisi token CLI bersama (app.core.serial, putaran
    # 155 D1): salinan regex di sini sebelumnya menerima huruf
    # Unicode yang ditolak perangkat.
    if not name or len(name) > 64 or not re.match(CLI_TOKEN_PATTERN, name):
        raise CommandValidationError(f"Invalid profile name: {short_repr(name)}")
    return name


def _vlan_list(vlans: list[int]) -> str:
    return ",".join(str(v) for v in vlans)


def attached_vlans_plan(slot: int, port: int, onu_id: int, vlans: list[int],
                        previous_count: int | None = None,
                        previous_indices: list[int] | None = None,
                        current_map: dict[int, int] | None = None,
                        management_vlans=None) -> tuple[list[str], dict[int, int] | None]:
    """Rencana attached-VLAN: (perintah, peta akhir indeks->VLAN).

    Dengan `current_map` (keadaan perangkat terbaca, putaran
    295): VLAN yang sudah terpasang mempertahankan indeks dan
    vport-nya, indeks ber-VLAN manajemen tidak pernah disentuh
    (service-port 2/vport 2 milik IP Manajemen; menulis ulang
    urut 1..N menukar ikatan vport WAN dan manajemen lalu
    memutus internet dan jalur TR-069 sekaligus), VLAN baru
    memakai ulang indeks yang dibebaskan pencabutan atau lubang
    indeks terkecil (item 9: tukar 68 ke 69 yang mengambil
    indeks 3/vport 3 ditolak OLT karena gemport 3 tidak ada pada
    templat authorize, sesudah service-port 1 terlanjur dihapus),
    baru di atas indeks terbesar bila tidak ada yang bebas, dan
    pencabutan hanya untuk indeks yang VLAN-nya memang
    keluar dari daftar tujuan. VLAN manajemen yang belum
    terpasang tidak dibuat di sini: service-port manajemen
    milik jalur IP Manajemen, bukan modal attached-VLAN.
    Tanpa `current_map` perilaku lama dipertahankan persis
    (tulis ulang urut 1..N, terbukti di ONU uji) dan peta
    akhir None karena keadaan perangkat tidak diketahui.

    Update attached VLANs lewat `service-port` di interface ONU.

    `no service-port N` dulu supaya idempotent (mengirim ulang nilai yang sama tidak
    ditolak OLT) — terbukti di ONU uji 2026-10-25.

    Mengurangi daftar juga menghapus service-port sisa: indeks di atas jumlah VLAN baru
    (sampai `previous_count`, yaitu jumlah service-port yang diketahui dari DB) ikut
    dikirim `no service-port N`. Tanpa ini, mengurangi 3 VLAN jadi 1 hanya menulis ulang
    port 1 dan port 2/3 tetap aktif di device. Batasan jujur: indeks device yang
    tidak tercatat di DB sama sekali tidak bisa dihapus dari sini — tidak ada perintah
    baca service-port yang terbukti di repo untuk menentukannya.

    SENGAJA TIDAK menyentuh `flow`/`gemport`/`vlan-filter` di `pon-onu-mng`: di C320
    `no flow N` MENGHAPUS seluruh definisi flow dan sesudahnya `flow N pri ... vlan ...`
    dijawab "%Code 63953-GPONRM : Flow does not exist." sampai flow dibuat ulang satu per
    satu — sekali salah urutan, traffic ONU mati. VLAN yang dipakai UI SmartOLT memang
    dibaca dari `service-port`, jadi bagian itu cukup dan aman.
    """
    vlans = validate_vlans(vlans)
    if previous_count is not None and (
            isinstance(previous_count, bool) or not isinstance(previous_count, int)
            or not 0 <= previous_count <= MAX_PREVIOUS_SERVICE_PORTS):
        # previous_count datang dari DB (len service_vlan_ids): nilai
        # mustahil berarti data korup, dan menerjemahkannya menjadi
        # ribuan perintah `no service-port` ke perangkat adalah
        # kegagalan yang harus jujur, bukan diam-diam dipotong.
        raise CommandValidationError(
            f"Recorded service-port count is implausible: {short_repr(previous_count)}")
    known_indices: set[int] = set()
    if previous_indices is not None:
        if not isinstance(previous_indices, list)\
                or len(previous_indices) > MAX_PREVIOUS_SERVICE_PORTS:
            raise CommandValidationError(
                f"Recorded service-port index is implausible: {short_repr(previous_indices)}")
        for idx in previous_indices:
            if isinstance(idx, bool) or not isinstance(idx, int)\
                    or not 1 <= idx <= MAX_SERVICE_PORT_INDEX:
                raise CommandValidationError(
                    f"Recorded service-port index is implausible: {short_repr(idx)}")
            known_indices.add(idx)
    if current_map is not None:
        if not isinstance(current_map, dict) or len(current_map) > MAX_PREVIOUS_SERVICE_PORTS:
            raise CommandValidationError(
                f"Recorded service-port map is implausible: {short_repr(current_map)}")
        current: dict[int, int] = {}
        for idx, vlan in current_map.items():
            if isinstance(idx, bool) or not isinstance(idx, int)\
                    or not 1 <= idx <= MAX_SERVICE_PORT_INDEX:
                raise CommandValidationError(
                    f"Recorded service-port index is implausible: {short_repr(idx)}")
            current[idx] = validate_vlan(vlan)
        mgmt = set()
        for vlan in (management_vlans or ()):
            mgmt.add(validate_vlan(vlan))
        protected = {i for i, v in current.items() if v in mgmt}
        # Satu VLAN satu indeks: duplikat VLAN yang sama di dua
        # indeks mempertahankan indeks terkecil, sisanya
        # pencabutan (keadaan perangkat menyimpang dari model
        # satu service-port per VLAN).
        by_vlan: dict[int, int] = {}
        for idx in sorted(current):
            if idx not in protected:
                by_vlan.setdefault(current[idx], idx)
        wanted = [v for v in vlans if v not in mgmt]
        kept = {by_vlan[v]: v for v in wanted if v in by_vlan}
        removals = {i for i in current
                    if i not in protected and i not in kept}
        final = {i: current[i] for i in protected}
        final.update(kept)
        # Alokasi indeks tambahan (item 9): lubang di bawah
        # indeks terbesar (service-port hilang, pemulihan) lalu
        # indeks yang dibebaskan pencabutan (tukar satu-satu
        # memakai vport lama yang gemport-nya terbukti ada),
        # baru indeks segar di atas terbesar. Bentuk lama selalu
        # di atas terbesar: tukar 68 ke 69 membuat service-port
        # 3 vport 3 yang ditolak OLT sesudah yang lama dihapus.
        ceiling = max([*current, *known_indices], default=0)
        holes = [i for i in range(1, ceiling + 1)
                 if i not in current and i not in known_indices]
        free = holes + sorted(removals)
        additions: dict[int, int] = {}
        for vlan in wanted:
            if vlan in by_vlan:
                continue
            if free:
                idx = free.pop(0)
            else:
                ceiling += 1
                idx = ceiling
            if idx > MAX_SERVICE_PORT_INDEX:
                raise CommandValidationError(
                    "No free service-port index for attached VLANs")
            additions[idx] = vlan
            final[idx] = vlan
        if not removals and not additions:
            return [], final
        cmds = [f"interface {onu_iface(slot, port, onu_id)}"]
        # Tambahan di indeks yang tidak perlu dihapus dulu dibuat
        # lebih dulu: penolakannya menghentikan urutan sebelum
        # service-port lama mana pun terhapus. Tambahan yang
        # memakai ulang indeks pencabutan wajib sesudah no-nya.
        for i in sorted(additions):
            if i not in removals:
                vlan = additions[i]
                cmds.append(
                    f"service-port {i} vport {i} user-vlan {vlan} vlan {vlan}")
        for i in sorted(removals):
            cmds.append(f"no service-port {i}")
            if i in additions:
                vlan = additions[i]
                cmds.append(
                    f"service-port {i} vport {i} user-vlan {vlan} vlan {vlan}")
        cmds.append("exit")
        return cmds, final
    # Indeks tujuan selalu 1..len(vlans) (builder menulis ulang urut).
    # Pencabutan memakai indeks nyata perangkat bila diketahui: indeks
    # tidak kontigu seperti 3 ikut tercabut walau jumlah VLAN hanya 2.
    # Tanpa indeks nyata, fallback kontigu 1..previous_count.
    desired = set(range(1, len(vlans) + 1))
    removals = (known_indices - desired) if previous_indices is not None\
        else set(range(len(vlans) + 1, (previous_count or 0) + 1))
    cmds = [f"interface {onu_iface(slot, port, onu_id)}"]
    for i in sorted(desired | removals):
        cmds.append(f"no service-port {i}")
        if i in desired:
            vlan = vlans[i - 1]
            cmds.append(f"service-port {i} vport {i} user-vlan {vlan} vlan {vlan}")
    cmds.append("exit")
    return cmds, None


def build_attached_vlans(slot: int, port: int, onu_id: int, vlans: list[int],
                         previous_count: int | None = None,
                         previous_indices: list[int] | None = None,
                         current_map: dict[int, int] | None = None,
                         management_vlans=None) -> list[str]:
    cmds, _final = attached_vlans_plan(
        slot, port, onu_id, vlans, previous_count=previous_count,
        previous_indices=previous_indices, current_map=current_map,
        management_vlans=management_vlans)
    return cmds


def build_eth_port(slot: int, port: int, onu_id: int, *, eth_port: int, enabled: bool,
                   mode: str, vlan_id: int | None, allowed_vlans: list[int] | None,
                   dhcp: str) -> list[str]:
    """Configure ethernet port eth_0/N (modal SmartOLT "Configure ethernet port")."""
    enabled = _require_bool(enabled, "Eth port state")
    # isinstance lebih dulu (putaran 221 D2): keanggotaan dict
    # pada nilai tak-hashable (list/dict/set dari payload atau
    # baris korup) meledak TypeError alih-alih validasi permanen.
    if not isinstance(mode, str) or mode not in ETH_MODE_CLI:
        raise CommandValidationError(f"Eth mode must be one of {sorted(ETH_MODE_CLI)}")
    if not isinstance(dhcp, str) or dhcp not in DHCP_CLI:
        raise CommandValidationError(f"DHCP must be one of {sorted(DHCP_CLI)}")
    cli_mode = ETH_MODE_CLI[mode]
    # Field terisi yang tidak diterapkan mode ditolak jujur
    # (putaran 121, pola D23/BulkActionBody): trunk dengan
    # vlan_id terisi sebelumnya sukses tanpa VLAN itu pernah
    # diterapkan, transparent membuang keduanya diam-diam.
    # Null dan daftar kosong (kiriman UI untuk mode yang tidak
    # memakainya) tetap sah.
    if cli_mode == "transparent":
        if vlan_id is not None:
            raise CommandValidationError(
                "Transparent mode does not apply vlan_id; clear vlan_id")
        if allowed_vlans:
            raise CommandValidationError(
                "Transparent mode does not apply allowed_vlans; "
                "clear allowed_vlans")
    elif cli_mode == "tag":
        if allowed_vlans:
            raise CommandValidationError(
                f"Mode {mode} does not apply allowed_vlans; "
                "clear allowed_vlans or use hybrid/trunk mode")
    elif cli_mode == "trunk":
        if vlan_id is not None:
            raise CommandValidationError(
                "Trunk mode does not apply vlan_id; clear vlan_id "
                "or use hybrid mode for the default VLAN")
    uni = eth_uni(eth_port)
    iface = onu_iface(slot, port, onu_id)
    cmds = [f"pon-onu-mng {iface}", f"interface eth {uni} state {'unlock' if enabled else 'lock'}"]

    if cli_mode == "transparent":
        cmds.append(f"vlan port {uni} mode transparent")
    elif cli_mode == "tag":
        cmds.append(f"vlan port {uni} mode tag vlan {validate_vlan(vlan_id)}")
    elif cli_mode == "hybrid":
        if not allowed_vlans:
            # Tanpa daftar, perintah vlan tidak terkirim dan daftar
            # lama perangkat bertahan diam-diam (putaran 110).
            raise CommandValidationError(
                "Hybrid mode requires at least one allowed VLAN")
        cmds.append(f"vlan port {uni} mode hybrid def-vlan {validate_vlan(vlan_id)}")
        cmds.append(f"vlan port {uni} vlan {_vlan_list(validate_vlans(allowed_vlans))}")
    else:  # trunk
        if not allowed_vlans:
            raise CommandValidationError(
                "Trunk mode requires at least one allowed VLAN")
        cmds.append(f"vlan port {uni} mode trunk")
        cmds.append(f"vlan port {uni} vlan {_vlan_list(validate_vlans(allowed_vlans))}")
    cmds.append(f"dhcp-ip ethuni {uni} {DHCP_CLI[dhcp]}")
    cmds.append("exit")
    return cmds


def build_wifi_port(slot: int, port: int, onu_id: int, *, wifi_port: int, enabled: bool,
                    mode: str, vlan_id: int | None, allowed_vlans: list[int] | None,
                    ssid: str | None, auth_mode: str, password: str | None,
                    dhcp: str) -> list[str]:
    """Configure WiFi port wifi_0/N. `password` tidak pernah di-log pemanggil.

    `dhcp` hanya divalidasi, tidak dikirim ke device: tidak ada sintaks DHCP WiFi
    yang terbukti di repo, jadi UI tidak lagi menawarkan field ini daripada dibuang
    diam-diam. Jangan mengarang perintah `dhcp-ip wifiuni ...` tanpa transkrip.
    """
    enabled = _require_bool(enabled, "WiFi port state")
    if mode not in WIFI_MODES:
        raise CommandValidationError(f"WiFi mode must be one of {sorted(WIFI_MODES)}")
    if auth_mode not in (*WIFI_AUTH_CLI, "open"):
        raise CommandValidationError("auth_mode must be wpa2, auto, or open")
    if not isinstance(dhcp, str) or dhcp not in DHCP_CLI:
        raise CommandValidationError(f"DHCP must be one of {sorted(DHCP_CLI)}")
    if dhcp != "none":
        # Sintaks DHCP WiFi belum terbukti: pilihan selain none
        # ditolak jujur, bukan diterima lalu dibuang diam-diam (D23).
        raise CommandValidationError(
            "WiFi DHCP settings are not yet proven on the device; "
            "only the none option can be applied")
    if auth_mode == "open":
        # Firmware tidak bisa menghapus baris ssid auth wpa lama (bukti
        # di docstring build_wifi_clear): menerima open berarti DB/UI
        # mengklaim terbuka padahal perangkat tetap meminta kunci lama.
        # Ditolak jujur seperti DHCP WiFi, bukan dibuang diam-diam (D23).
        raise CommandValidationError(
            "Open WiFi auth is not yet proven on the device: the firmware "
            "cannot remove the old WPA auth, so the open option "
            "cannot be applied")
    if not password:
        raise CommandValidationError("Password is required for wpa2/auto auth")
    validate_wpa_key(password)
    # SSID wajib pada wifi-port (putaran 263 D10): tanpa SSID
    # perintah nama dilewati tetapi auth/VLAN tetap diterapkan
    # dan tulis-balik port_configs menyimpan ssid null, padahal
    # perangkat tetap menyiarkan SSID lama dengan kata sandi
    # baru. Konfigurasi port WiFi tanpa nama bukan keadaan yang
    # bisa dinyatakan jujur, jadi ditolak di validator seperti
    # password.
    ssid = validate_ssid(ssid)
    # Field VLAN terisi yang tidak diterapkan mode ditolak jujur
    # (putaran 121, sama seperti build_eth_port): tag membuang
    # allowed_vlans dan trunk membuang vlan_id diam-diam.
    if ETH_MODE_CLI[mode] == "tag" and allowed_vlans:
        raise CommandValidationError(
            f"Mode {mode} does not apply allowed_vlans; "
            "clear allowed_vlans or use hybrid/trunk mode")
    if ETH_MODE_CLI[mode] == "trunk" and vlan_id is not None:
        raise CommandValidationError(
            "Trunk mode does not apply vlan_id; clear vlan_id "
            "or use hybrid mode for the default VLAN")
    uni = wifi_uni(wifi_port)
    iface = onu_iface(slot, port, onu_id)
    cmds = [f"pon-onu-mng {iface}",
            f"interface wifi {uni} state {'unlock' if enabled else 'lock'}"]
    cmds.append(f"ssid ctrl {uni} name {ssid}")
    cmds.append(
        f"ssid auth wpa {uni} {WIFI_AUTH_CLI[auth_mode]} encrypt aes key {password}"
    )
    cli_mode = ETH_MODE_CLI[mode]
    if cli_mode == "tag":
        cmds.append(f"vlan port {uni} mode tag vlan {validate_vlan(vlan_id)}")
    elif cli_mode == "hybrid":
        if not allowed_vlans:
            raise CommandValidationError(
                "Hybrid mode requires at least one allowed VLAN")
        cmds.append(f"vlan port {uni} mode hybrid def-vlan {validate_vlan(vlan_id)}")
        cmds.append(f"vlan port {uni} vlan {_vlan_list(validate_vlans(allowed_vlans))}")
    else:  # trunk
        if not allowed_vlans:
            raise CommandValidationError(
                "Trunk mode requires at least one allowed VLAN")
        cmds.append(f"vlan port {uni} mode trunk")
        if allowed_vlans:
            cmds.append(f"vlan port {uni} vlan {_vlan_list(validate_vlans(allowed_vlans))}")
    cmds.append("exit")
    return cmds


def build_wifi_clear(slot: int, port: int, onu_id: int, *, wifi_port: int) -> list[str]:
    """Tombol "Clear WiFi port settings".

    BATAS FIRMWARE (terbukti di ONU uji 2026-10-25, ZTE-F670L di C320): baris
    `ssid auth wpa <uni> ...` TIDAK bisa dihapus — `no ssid auth ...` dijawab
    "%Error 20206: Unrecognized command" dan `restore wifi` pun tidak membuangnya.
    Jadi clear hanya mengembalikan nama SSID, VLAN port, dan state; auth/key lama
    tetap tertulis di OMCI sampai ditimpa `build_wifi_port` berikutnya.
    `no ssid ctrl <uni>` saja dijawab "Incomplete command." — wajib sampai `name`.
    """
    uni = wifi_uni(wifi_port)
    iface = onu_iface(slot, port, onu_id)
    return [f"pon-onu-mng {iface}", f"no ssid ctrl {uni} name",
            f"no vlan port {uni} mode", "restore wifi", "exit"]


def build_onu_type(slot: int, port: int, onu_id: int, *, onu_type: str) -> list[str]:
    """Change ONU type — `type <nama>` di interface ONU (terbukti ada di help)."""
    return [f"interface {onu_iface(slot, port, onu_id)}",
            f"type {validate_profile_name(onu_type)}", "exit"]


def build_speed_profile(slot: int, port: int, onu_id: int, *, upload_profile: str | None,
                        download_profile: str | None) -> list[str]:
    """Configure speed profiles: tcont (upload) + gemport traffic-limit (download).

    TIDAK dipakai jalur produksi mana pun (speed profile lewat job memakai
    `zte_c320.modify`); dipertahankan karena `tests/test_onu_actions.py` masih
    mengujinya dan file tes itu di luar kepemilikan area ini. Menghapusnya tanpa
    memperbarui tes tersebut hanya akan memecahkan tes, bukan membersihkan kode.
    """
    if not upload_profile and not download_profile:
        raise CommandValidationError("At least one profile direction must be filled in")
    cmds = [f"interface {onu_iface(slot, port, onu_id)}"]
    if upload_profile:
        cmds.append(f"tcont 1 profile {validate_profile_name(upload_profile)}")
        cmds.append("gemport 1 tcont 1")
    if download_profile:
        cmds.append(
            f"gemport 1 traffic-limit downstream {validate_profile_name(download_profile)}"
        )
    cmds.append("exit")
    return cmds


def build_mgmt_ip(slot: int, port: int, onu_id: int, *, mode: str, ip: str | None,
                  netmask: str | None = "255.255.255.0") -> list[str]:
    """Update Management IP. mode: pool (auto-assign) | manual | release."""
    iface = onu_iface(slot, port, onu_id)
    if mode == "pool":
        inner = "mgmt-ip auto-assign"
    elif mode == "release":
        inner = "mgmt-ip release"
    elif mode == "manual":
        if not ip:
            raise CommandValidationError("manual mode requires ip")
        # Sintaks mgmt-ip memang tanpa gateway; pasangan ip/mask
        # tetap dinilai sebagai host sah (bukan multicast/mask
        # nol) lewat definisi trio yang sama (putaran 179 D3).
        try:
            ip_c, mask_c, _gw = normalize_static_ipv4(
                ip, netmask or "255.255.255.0", None,
                gateway_required=False)
        except StaticIpv4Error as exc:
            raise CommandValidationError(str(exc)) from None
        inner = f"mgmt-ip {ip_c} {mask_c}"
    else:
        raise CommandValidationError("mode must be pool, manual, or release")
    return [f"pon-onu-mng {iface}", inner, "exit"]


def build_voip(slot: int, port: int, onu_id: int, *, enabled: bool) -> list[str]:
    """Enable/Disable VoIP: `voip protocol sip` vs `voip protocol none`.

    Hanya itu yang terbukti: round-trip sip -> none -> sip di ONU uji
    gpon-onu_1/4/1:11, 2026-10-25 (tests/test_live_onu_actions.py). TIDAK ada
    sintaks akun SIP (nomor telepon/sandi) yang terbukti di repo — probe help
    `pon-onu-mng` hanya memuat `voip protocol {sip|h248|mgcp|none|non-omci}`,
    dan NEXFIBER-CLI-REFERENCE tidak punya blok akun SIP. Karena itu builder ini
    sengaja TIDAK menerima nomor/sandi, dan service menolaknya eksplisit bila
    dikirim — daripada diam-diam membuangnya seperti dulu.
    """
    enabled = _require_bool(enabled, "VoIP state")
    return [f"pon-onu-mng {onu_iface(slot, port, onu_id)}",
            f"voip protocol {'sip' if enabled else 'none'}", "exit"]


def build_state(slot: int, port: int, onu_id: int, *, enabled: bool) -> list[str]:
    """Enable/Disable ONU — `enable`/`disable` di interface ONU (terbukti di help)."""
    enabled = _require_bool(enabled, "ONU state")
    return [f"interface {onu_iface(slot, port, onu_id)}",
            "enable" if enabled else "disable", "exit"]


def _validate_cli_token(value: str, label: str, suffix: str = "") -> str:
    """Token tunggal perintah CLI: tanpa spasi/kontrol/'?'/'"'.

    '?' di CLI ZTE membuka bantuan interaktif dan memotong perintah
    di tengah jalan, jadi token yang mengandungnya tidak pernah
    boleh sampai ke device (putaran 44 D-P2). Tanda kutip bisa
    membuka string terkuotasi di parser device sehingga token
    yang terpasang berbeda dari nilai yang tercatat (putaran 104
    D4, paritas validator SSID/WPA). Titik koma dikeluarkan
    aturan token proyek sendiri (core.pppoe: password tanpa
    ';') karena parser device memperlakukannya sebagai
    pemisah/pengakhir perintah; token ber-';' yang lolos
    memasang kredensial berbeda tanpa readback yang
    menangkapnya (putaran 299 D2).
    """
    if not isinstance(value, str):
        raise CommandValidationError(f"{label} is invalid: {short_repr(value)}")
    value = value.strip()
    # Surogat tunggal lolos cek spasi/kontrol di bawah tetapi
    # tidak bisa dikodekan UTF-8 ke transport: builder adalah
    # titik terakhir, jadi tolak sebagai validasi permanen di
    # sini, bukan galat transport generik sesudah sesi CLI
    # dibuka (paritas SSID/WPA/teks bebas putaran 288,
    # tertinggal di token tunggal, putaran 613).
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise CommandValidationError(
            f"{label}{suffix} is invalid") from None
    if not value or len(value) > 255 or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)\
            or "?" in value or '"' in value or ";" in value:
        raise CommandValidationError(f"{label}{suffix} is invalid")
    return value


def _validate_acs_token(value: str, label: str) -> str:
    """Token tunggal perintah tr069-mgmt: tanpa spasi/kontrol/'?'."""
    return _validate_cli_token(value, label, " TR-069")


def build_tr069(slot: int, port: int, onu_id: int, *, acs_url: str | None,
                username: str | None = None, password: str | None = None,
                mgmt_vlan: int | None = None, mgmt_priority: int = 2,
                vlan_mode: str = "management",
                internet_vlan: int | None = None) -> list[str]:
    """Dorong/lepas profil TR-069 ke ONU (sintaks produksi SmartOLT C320).

    acs_url kosong = nonaktifkan: lock + hapus ACS (tag VLAN tidak bisa
    dihapus di device, dibiarkan). Mode management memakai iphost 2
    lewat `veip 1 port udp 1232 host 2`; mode internet ikut iphost 1.
    Tanpa veip bind, klien TR-069 ONU tidak tahu host mana yang dipakai
    walau tag VLAN sudah benar.
    """
    iface = onu_iface(slot, port, onu_id)
    # Hanya None/string kosong yang berarti nonaktifkan
    # (putaran 467 D1): acs_url falsy bukan teks (0/False/[]/{}
    # dari payload job lama/korup) sebelumnya jatuh ke cabang
    # nonaktifkan lewat truthiness, sehingga lock + hapus ACS
    # terkirim dan job sukses tanpa niat menonaktifkan yang
    # terbaca. Builder titik terakhir semua pemanggil, pola
    # _require_bool: tipe salah adalah validasi permanen.
    if acs_url is not None and not isinstance(acs_url, str):
        # Nilai tidak masuk pesan: URL bisa memuat kredensial
        # tertanam dan pesan ini mengalir ke job/log.
        raise CommandValidationError("URL ACS is invalid")
    if not acs_url:
        return [f"pon-onu-mng {iface}", "tr069-mgmt 1 state lock",
                "no tr069-mgmt 1 acs", "exit"]
    url = _validate_acs_token(acs_url, "URL ACS")
    # Skema URL tidak peka huruf dan validator simpan profil
    # menilainya lewat urlsplit (skema ternormalisasi huruf
    # kecil), jadi "HTTP://acs.../cwmp" sah tersimpan apa
    # adanya: awalan persis huruf kecil di sini membuat profil
    # sah itu selalu gagal di job push/templat (putaran 476).
    # Terima bentuk yang sama dan kirim skema kanonis huruf
    # kecil ke perangkat; sisa URL tidak diubah.
    lowered = url.lower()
    if lowered.startswith("https://"):
        url = "https://" + url[len("https://"):]
    elif lowered.startswith("http://"):
        url = "http://" + url[len("http://"):]
    else:
        raise CommandValidationError("ACS URL must be http:// or https://")
    # Builder adalah titik terakhir untuk baris warisan/impor
    # lama (putaran 291 D13): service menolak kredensial
    # tertanam saat simpan profil, tetapi URL ber-userinfo atau
    # tanpa host yang lolos builder terkirim ke perangkat,
    # job menjawab sukses, dan ONU tidak pernah inform.
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        raise CommandValidationError(
            "ACS URL is invalid: port out of range") from None
    if parsed.username or parsed.password:
        raise CommandValidationError(
            "ACS URL must not contain embedded credentials")
    if not parsed.hostname:
        raise CommandValidationError(
            "ACS URL must be http:// or https:// with a host filled in")
    # Host dinilai satu definisi dengan validator simpan profil
    # (putaran 372): penilaian ulang worker tr069_push tidak
    # dilewati jalur templat authorize/resync/replace, jadi host
    # rusak/multicast/loopback/link-local baris warisan wajib
    # ditolak di titik terakhir ini sebelum terkirim ke ONU.
    try:
        validate_url_host(parsed.hostname, "ACS", allow_loopback=False)
        # Path dinilai definisi yang sama dengan validator simpan
        # (putaran 656): baris warisan berpath bukan URI sah tidak
        # terkirim ke ONU sebagai URL yang dibaca berbeda/ditolak
        # klien HTTP-nya sementara job mengaku sukses.
        validate_url_path(parsed.path, "ACS")
    except StaticIpv4Error as exc:
        raise CommandValidationError(str(exc)) from None
    if port is not None and not 1 <= port <= 65535:
        raise CommandValidationError(
            "ACS URL is invalid: port out of range")
    if parsed.fragment:
        raise CommandValidationError(
            "ACS URL must not contain a query or fragment")
    # Tipe dicek sebelum rentang: perbandingan rentang saja
    # meloloskan bool (True menjadi "pri True") dan float
    # ("pri 2.5") ke perintah CLI. Builder adalah titik terakhir
    # semua pemanggil, jadi penolakan jujurnya di sini juga
    # (putaran 51).
    if isinstance(mgmt_priority, bool) or not isinstance(mgmt_priority, int)\
            or not 0 <= mgmt_priority <= 7:
        raise CommandValidationError("Management VLAN priority must be 0..7")
    if vlan_mode not in ("management", "internet"):
        raise CommandValidationError("TR-069 VLAN mode must be management or internet")
    if vlan_mode == "management" and not mgmt_vlan:
        # Tanpa tag VLAN tidak ada veip bind host 2: perintah yang
        # terkirim hanya unlock + ACS, klien TR-069 ONU tidak tahu
        # host mana yang dipakai dan tidak akan inform, tetapi job
        # lama melaporkan profil terpasang. Tolak jujur di builder
        # (satu-satunya titik semua pemanggil melewati).
        raise CommandValidationError(
            "TR-069 management mode requires a management VLAN: without a VLAN tag "
            "and veip bind host 2, the TR-069 client cannot inform")
    if vlan_mode == "internet" and not internet_vlan:
        # Cermin mode management (putaran 293): jalur service
        # menuntut VLAN utama untuk mode internet, tetapi
        # builder yang dipanggil langsung tetap mengirim veip
        # host 1 tanpa tag dan job melaporkan profil
        # terpasang padahal host 1 belum tentu ber-IP.
        raise CommandValidationError(
            "TR-069 internet mode requires the main internet VLAN: "
            "without a VLAN tag, host 1 may have no IP and the "
            "TR-069 client cannot inform")
    # Pasangan pincang tidak boleh diam-diam kehilangan klausa
    # validate: job akan melaporkan profil terpasang padahal
    # autentikasi tidak terkirim dan ONU tidak bisa inform ke ACS
    # ber-auth. Titik ini dilewati semua pemanggil, jadi penolakan
    # jujurnya di sini (pintu API menolak lebih dulu dengan 422).
    # Kredensial falsy bukan teks (putaran 467 D1, pasangan
    # acs_url di atas): dinilai absen berpasangan oleh
    # truthiness sehingga klausa validate dibuang diam-diam
    # dan profil terpasang tanpa autentikasi. Hanya None/
    # string kosong yang absen; tipe lain validasi permanen.
    for value, label in ((username, "Username ACS"),
                         (password, "Password ACS")):
        if value is not None and not isinstance(value, str):
            # Nilai tidak masuk pesan (kredensial, pola
            # _validate_cli_token).
            raise CommandValidationError(f"{label} is invalid")
    has_user = bool(username and username.strip())
    has_pass = bool(password and password.strip())
    if has_user != has_pass:
        raise CommandValidationError(
            "ACS Username and Password must be paired: fill in "
            "both or clear both")
    validate = ""
    if has_user and has_pass:
        validate = (f" validate basic username {_validate_acs_token(username, 'Username ACS')}"
                    f" password {_validate_acs_token(password, 'Password ACS')}")
    commands = [f"pon-onu-mng {iface}", "tr069-mgmt 1 state unlock",
                f"tr069-mgmt 1 acs {url}{validate}"]
    if vlan_mode == "internet":
        if internet_vlan:
            commands.append(
                f"tr069-mgmt 1 tag pri {mgmt_priority} vlan {validate_vlan(internet_vlan)}")
        commands.append("veip 1 port udp 1232 host 1")
    elif mgmt_vlan:
        commands.append(
            f"tr069-mgmt 1 tag pri {mgmt_priority} vlan {validate_vlan(mgmt_vlan)}")
        commands.append("veip 1 port udp 1232 host 2")
    commands.append("exit")
    return commands


def build_replace_sn(slot: int, port: int, onu_id: int, *, onu_type: str,
                     new_sn: str) -> list[str]:
    """Replace ONU by SN: daftar ulang onu id yang sama dengan SN baru."""
    if not isinstance(new_sn, str):
        raise CommandValidationError(f"Invalid Serial Number: {short_repr(new_sn)}")
    # normalize_serial, bukan strip().upper() (putaran 662, pola
    # 654): upper() memetakan ß menjadi SS dan sekeluarganya,
    # sehingga replace menghapus entry lama lalu mengauthorize
    # serial sah lain yang tidak pernah diketik operator.
    sn = normalize_serial(new_sn)
    if not re.match(r"^[A-Z0-9]{8,20}$", sn):
        raise CommandValidationError(f"Invalid Serial Number: {short_repr(new_sn)}")
    # onu_id diinterpolasi mentah ke perintah tulis di bawah:
    # validator posisi yang sama dengan builder lain wajib
    # menolak non-int/di luar rentang di titik terakhir ini,
    # bukan mengirim `onu True type ...` ke perangkat
    # (putaran 263, pola 143 D2). None ikut ditolak: perintah
    # ini selalu menunjuk satu ONU, bukan PON-nya.
    if onu_id is None:
        raise CommandValidationError("ONU ID must be 1..256, got None")
    validate_position(slot, port, onu_id)
    return [f"interface {olt_iface(slot, port)}",
            f"onu {onu_id} type {validate_profile_name(onu_type)} sn {sn}", "exit"]


def build_mgmt_ip_host(slot: int, port: int, onu_id: int, *, mode: str,
                       vlan: int | None = None, ip: str | None = None,
                       netmask: str | None = None, gateway: str | None = None,
                       profile: str | None = None,
                       wan_remote: bool = False) -> list[str]:
    """IP Manajemen ip-host 2 (bentuk popup SmartOLT, sintaks produksi C320).

    mode: inactive | dhcp | static. DHCP/Static membangun infrastruktur
    VLAN manajemen penuh (tcont 2, gemport 2, service-port 2, flow 2,
    vlan-filter iphost 2) lalu mengisi ip-host 2. Inactive membongkar
    infrastruktur itu dan mengunci TR-069 yang menumpang iphost 2.
    Akses Remote WAN memakai security-mgmt ingress-type wan (web dan
    telnet); sebagian ONT tidak mendukungnya, pengirim menoleransinya.
    """
    wan_remote = _require_bool(wan_remote, "WAN Remote Access")
    iface = onu_iface(slot, port, onu_id)
    if mode == "inactive":
        return [
            f"interface {iface}",
            "no service-port 2",
            "no gemport 2",
            "no tcont 2",
            "exit",
            f"pon-onu-mng {iface}",
            "tr069-mgmt 1 state lock",
            "no tr069-mgmt 1 acs",
            "no ip-host 2",
            "no vlan-filter-mode iphost 2",
            "no flow 2",
            "exit",
        ]
    if mode not in ("dhcp", "static"):
        raise CommandValidationError("mode must be inactive, dhcp, or static")
    if vlan is None:
        raise CommandValidationError("dhcp/static mode requires a management VLAN")
    v = validate_vlan(vlan)
    if not profile:
        raise CommandValidationError("management tcont profile is required")
    prof = validate_profile_name(profile)
    # Infrastruktur lama dibongkar dulu (pola set_onu_vlan): ONU yang sudah
    # terprovisi SmartOLT menolak `service-port 2 ...` ulang dengan
    # %Code 66661 "The service is already existed" (terbukti live
    # 2026-12-04). Perintah `no ...` ditoleransi pengirim bila targetnya
    # memang belum ada, jadi urutan ini aman untuk ONU baru maupun lama,
    # dan VLAN yang berbeda dari infrastruktur lama ikut terkoreksi.
    commands = [
        f"interface {iface}",
        f"tcont 2 profile {prof}",
        "gemport 2 tcont 2",
        f"gemport 2 traffic-limit downstream {prof}",
        "no service-port 2",
        f"service-port 2 vport 2 user-vlan {v} vlan {v}",
        "exit",
        f"pon-onu-mng {iface}",
        "no ip-host 2",
        "no vlan-filter-mode iphost 2",
        "no flow 2",
        "flow 2 switch switch_0/1",
        "flow mode 2 tag-filter vlan-filter untag-filter discard",
        f"flow 2 pri 2 vlan {v}",
        "gemport 2 flow 2",
        "switchport-bind switch_0/1 iphost 2",
        "vlan-filter-mode iphost 2 tag-filter vlan-filter untag-filter discard",
        f"vlan-filter iphost 2 pri 2 vlan {v}",
    ]
    if mode == "dhcp":
        commands.append(
            "ip-host 2 dhcp-enable enable ping-response enable "
            "traceroute-response enable")
    else:
        ip_c, mask_c, gw_c = validate_static_trio(ip, netmask, gateway)
        commands.append(
            f"ip-host 2 ip {ip_c} mask {mask_c} gateway {gw_c}")
    ingress = "forward" if wan_remote else "discard"
    commands.append(
        f"security-mgmt 1 state enable mode {ingress} ingress-type wan protocol web")
    commands.append(
        f"security-mgmt 2 state enable mode {ingress} ingress-type wan protocol telnet")
    commands.append("exit")
    return commands


def build_onu_full_template(slot: int, port: int, onu_id: int, *,
                            wan_vlan: int, mgmt_vlan: int,
                            mgmt_profile: str,
                            mgmt_mode: str = "dhcp",
                            mgmt_ip: str | None = None,
                            mgmt_subnet_mask: str | None = None,
                            mgmt_gateway: str | None = None,
                            wan_remote: bool = False,
                            tr069_url: str | None = None,
                            tr069_username: str | None = None,
                            tr069_password: str | None = None,
                            tr069_priority: int = 2,
                            eth_port_count: int = 4,
                            iface_state: dict | None = None,
                            mng_state: dict | None = None) -> list[str]:
    """Templat konfigurasi penuh authorize/replace (2026-12-11).

    Meniru templat produksi SmartOLT yang terbukti pada ONU
    1701 (WNG 1/2/3:20): infrastruktur manajemen tcont 2 /
    gemport 2 / service-port 2 pada VLAN manajemen, flow 1
    (WAN) dan flow 2 (manajemen), bind iphost 1/2 dan veip 1,
    ip-host 2 DHCP, vlan-filter iphost 1/2, dhcp-ip ethuni
    from-onu, tr069-mgmt (bila URL ACS diberikan), dan
    security-mgmt LAN 998 (web https) + 999 (ftp telnet ssh
    snmp tr069). Blok interface tcont 1/gemport 1/service-port
    1 tetap milik blok penerapan authorize; templat ini hanya
    menambah sisanya supaya authorize dan replace modem
    berakhir dengan konfigurasi lengkap tanpa aksi manual
    lanjutan. Bongkar-dulu seperti build_mgmt_ip_host supaya
    pengiriman ulang (resync/replace) idempoten; perintah
    `no ...` ditoleransi pengirim bila target belum ada.

    Keadaan terbaca (iface_state/mng_state dari
    parse_onu_running_state, putaran 378): penghapusan hanya
    dikirim bila targetnya terbukti ada, dan service-port 2
    yang sudah persis tidak dibongkar-pasang ulang (konsep
    upsert pemilik 2026-12-04). Bongkar buta menggagalkan
    authorize ONU baru di TGR C300 (job 232883, 2026-12-12):
    `no service-port 2` pada target yang belum ada ditolak
    dengan teks ketiadaan yang tidak dikenali absent_ok,
    sehingga seluruh templat berhenti dan ONU tertinggal
    config_state failed; resync baris failed itu menabrak
    titik yang sama. Keadaan tidak terbaca (None) tetap
    jatuh ke urutan penuh lama + absent_ok.

    Flow 1 pada ONU baru (putaran 381): stanza pon-onu-mng
    kosong, tetapi `flow 1 switch switch_0/1` ditolak C300
    TGR dengan %Code 63869 "Record already exists" (job
    233216, 2026-12-12): record flow 1 switch_0/1 implisit
    bawaan dan tidak tampil di stanza kosong. SmartOLT
    produksi tidak pernah mengirim baris itu, langsung flow
    mode/pri/gemport/bind flow 1 dan hanya membuat flow 2
    switch. Jadi bila keadaan terbaca dan flow 1 tanpa
    jejak, baris pembuatan flow 1 switch dilewati; bila
    flow 1 terbukti ada, `no flow 1` di atas sudah
    membongkarnya sehingga buat ulang tetap dikirim.
    """
    iface = onu_iface(slot, port, onu_id)
    w = validate_vlan(wan_vlan)
    v = validate_vlan(mgmt_vlan)
    prof = validate_profile_name(mgmt_profile)
    if mgmt_mode not in ("dhcp", "static", "inactive"):
        raise CommandValidationError(
            "mgmt_mode must be dhcp, static, or inactive")
    wan_remote = _require_bool(wan_remote, "WAN Remote Access")
    if not isinstance(eth_port_count, int) or isinstance(eth_port_count, bool) \
            or not 0 <= eth_port_count <= 8:
        raise CommandValidationError("eth_port_count must be 0..8")
    mgmt_on = mgmt_mode != "inactive"

    def _flow_present(no: int) -> bool:
        # Flow terbukti ada bila salah satu jejaknya terbaca:
        # baris switch, mode, entri pri/vlan, atau ikatan
        # gemport. Tanpa jejak apa pun `no flow N` adalah
        # penghapusan buta yang sama dengan service-port.
        return mng_state is None or any(
            no in mng_state.get(key, {})
            for key in ("flow_switch", "flow_mode", "flow_pri_vlan",
                        "gemport_flow"))

    def _mng_present(key: str, no: int) -> bool:
        return mng_state is None or no in mng_state.get(key, {})

    commands = [f"interface {iface}"]
    if mgmt_on:
        commands += [
            f"tcont 2 profile {prof}",
            "gemport 2 tcont 2",
            f"gemport 2 traffic-limit downstream {prof}",
        ]
        # service-port 2 upsert (pola build_mgmt_ip_host_upsert):
        # belum ada -> buat saja; sudah persis -> jangan sentuh
        # (buat ulang ditolak 66661); berbeda -> bongkar lalu
        # buat. Keadaan tidak terbaca -> bongkar dulu lama.
        sp2 = None if iface_state is None else \
            iface_state.get("service_port", {}).get(2)
        sp2_target = {"vport": 2, "user_vlan": v, "vlan": v}
        if iface_state is None or (sp2 is not None and sp2 != sp2_target):
            commands.append("no service-port 2")
        if iface_state is None or sp2 != sp2_target:
            commands.append(
                f"service-port 2 vport 2 user-vlan {v} vlan {v}")
    commands += ["exit", f"pon-onu-mng {iface}"]
    if _mng_present("vlan_filter_mode", 1):
        commands.append("no vlan-filter-mode iphost 1")
    if _flow_present(1):
        commands.append("no flow 1")
        # Buat ulang hanya sesudah bongkar terbukti di atas
        # (atau keadaan tidak terbaca, urutan lama). Keadaan
        # terbaca tanpa jejak flow 1: record switch_0/1
        # implisit sudah ada, membuatnya ditolak 63869.
        commands.append("flow 1 switch switch_0/1")
    commands += [
        "flow mode 1 tag-filter vlan-filter untag-filter discard",
        f"flow 1 pri 0 vlan {w}",
        "gemport 1 flow 1",
        "switchport-bind switch_0/1 iphost 1",
        "switchport-bind switch_0/1 veip 1",
        "vlan-filter-mode iphost 1 tag-filter vlan-filter untag-filter discard",
        f"vlan-filter iphost 1 pri 0 vlan {w}",
    ]
    if mgmt_on:
        if _mng_present("ip_host", 2):
            commands.append("no ip-host 2")
        if _mng_present("vlan_filter_mode", 2):
            commands.append("no vlan-filter-mode iphost 2")
        if _flow_present(2):
            commands.append("no flow 2")
        commands += [
            "flow 2 switch switch_0/1",
            "flow mode 2 tag-filter vlan-filter untag-filter discard",
            f"flow 2 pri 2 vlan {v}",
            "gemport 2 flow 2",
            "switchport-bind switch_0/1 iphost 2",
            "vlan-filter-mode iphost 2 tag-filter vlan-filter "
            "untag-filter discard",
            f"vlan-filter iphost 2 pri 2 vlan {v}",
        ]
        if mgmt_mode == "dhcp":
            commands.append(
                "ip-host 2 dhcp-enable enable ping-response enable "
                "traceroute-response enable")
        else:
            ip_c, mask_c, gw_c = validate_static_trio(
                mgmt_ip, mgmt_subnet_mask, mgmt_gateway)
            commands.append(
                f"ip-host 2 ip {ip_c} mask {mask_c} gateway {gw_c}")
    for idx in range(1, eth_port_count + 1):
        commands.append(f"dhcp-ip ethuni eth_0/{idx} from-onu")
    if tr069_url and mgmt_on:
        tr069 = build_tr069(
            slot, port, onu_id, acs_url=tr069_url,
            username=tr069_username, password=tr069_password,
            mgmt_vlan=v, mgmt_priority=tr069_priority,
            vlan_mode="management")
        # Buang pembuka/penutup blok pon-onu-mng build_tr069:
        # barisnya menyatu ke blok templat ini.
        commands.extend(tr069[1:-1])
    ingress = "forward" if wan_remote else "discard"
    commands.append(
        f"security-mgmt 1 state enable mode {ingress} "
        "ingress-type wan protocol web")
    commands.append(
        f"security-mgmt 2 state enable mode {ingress} "
        "ingress-type wan protocol telnet")
    commands.append(
        "security-mgmt 998 state enable mode forward "
        "ingress-type lan protocol web https")
    commands.append(
        "security-mgmt 999 state enable ingress-type lan "
        "protocol ftp telnet ssh snmp tr069")
    commands.append("exit")
    return commands


def build_mgmt_ip_host_upsert(slot: int, port: int, onu_id: int, *, mode: str,
                              vlan: int | None = None, ip: str | None = None,
                              netmask: str | None = None,
                              gateway: str | None = None,
                              profile: str | None = None,
                              wan_remote: bool = False,
                              iface_state: dict, mng_state: dict) -> list[str]:
    """IP Manajemen sebagai upsert terhadap keadaan device saat ini.

    Konsep pemilik (2026-12-04): tambahkan yang belum ada, perbarui
    yang berbeda, jangan sentuh yang sudah sama. Tidak ada bongkar
    pasang ulang: service-port hanya diganti bila VLAN-nya berbeda
    (device menolak service-port yang sama dengan 66661), baris
    lain diperbarui di tempat dengan mengirim baris barunya saja.
    Daftar kosong berarti device sudah persis seperti yang diminta.
    """
    wan_remote = _require_bool(wan_remote, "WAN Remote Access")
    iface = onu_iface(slot, port, onu_id)
    if mode == "inactive":
        iface_cmds: list[str] = []
        if 2 in iface_state.get("service_port", {}):
            iface_cmds.append("no service-port 2")
        if 2 in iface_state.get("gemport_tcont", {}):
            iface_cmds.append("no gemport 2")
        if 2 in iface_state.get("tcont", {}):
            iface_cmds.append("no tcont 2")
        mng_cmds: list[str] = []
        if mng_state.get("tr069_present") and not mng_state.get("tr069_locked"):
            mng_cmds.append("tr069-mgmt 1 state lock")
        if mng_state.get("tr069_acs_present"):
            mng_cmds.append("no tr069-mgmt 1 acs")
        if 2 in mng_state.get("ip_host", {}):
            mng_cmds.append("no ip-host 2")
        if 2 in mng_state.get("vlan_filter_mode", {}):
            mng_cmds.append("no vlan-filter-mode iphost 2")
        if 2 in mng_state.get("flow_switch", {})\
                or 2 in mng_state.get("flow_pri_vlan", {}):
            mng_cmds.append("no flow 2")
        commands: list[str] = []
        if iface_cmds:
            commands += [f"interface {iface}", *iface_cmds, "exit"]
        if mng_cmds:
            commands += [f"pon-onu-mng {iface}", *mng_cmds, "exit"]
        return commands
    if mode not in ("dhcp", "static"):
        raise CommandValidationError("mode must be inactive, dhcp, or static")
    if vlan is None:
        raise CommandValidationError("dhcp/static mode requires a management VLAN")
    v = validate_vlan(vlan)
    if not profile:
        raise CommandValidationError("management tcont profile is required")
    prof = validate_profile_name(profile)

    iface_cmds = []
    if iface_state.get("tcont", {}).get(2) != prof:
        iface_cmds.append(f"tcont 2 profile {prof}")
    if iface_state.get("gemport_tcont", {}).get(2) != 2:
        iface_cmds.append("gemport 2 tcont 2")
    if iface_state.get("gemport_downstream", {}).get(2) != prof:
        iface_cmds.append(f"gemport 2 traffic-limit downstream {prof}")
    sp = iface_state.get("service_port", {}).get(2)
    if sp is None:
        iface_cmds.append(f"service-port 2 vport 2 user-vlan {v} vlan {v}")
    elif sp != {"vport": 2, "user_vlan": v, "vlan": v}:
        iface_cmds.append("no service-port 2")
        iface_cmds.append(f"service-port 2 vport 2 user-vlan {v} vlan {v}")

    mng_cmds = []
    if mng_state.get("flow_switch", {}).get(2) != "switch_0/1":
        mng_cmds.append("flow 2 switch switch_0/1")
    if mng_state.get("flow_mode", {}).get(2) !=\
            "tag-filter vlan-filter untag-filter discard":
        mng_cmds.append("flow mode 2 tag-filter vlan-filter untag-filter discard")
    flow2 = mng_state.get("flow_pri_vlan", {}).get(2, [])
    for pri, fvlan in flow2:
        if (pri, fvlan) != (2, v):
            mng_cmds.append(f"no flow 2 pri {pri} vlan {fvlan}")
    if (2, v) not in flow2:
        mng_cmds.append(f"flow 2 pri 2 vlan {v}")
    if mng_state.get("gemport_flow", {}).get(2) != 2:
        mng_cmds.append("gemport 2 flow 2")
    if mng_state.get("switchport_bind_iphost", {}).get(2) != "switch_0/1":
        mng_cmds.append("switchport-bind switch_0/1 iphost 2")
    if mng_state.get("vlan_filter_mode", {}).get(2) !=\
            "tag-filter vlan-filter untag-filter discard":
        mng_cmds.append(
            "vlan-filter-mode iphost 2 tag-filter vlan-filter untag-filter discard")
    vf2 = mng_state.get("vlan_filter", {}).get(2, [])
    for pri, fvlan in vf2:
        if (pri, fvlan) != (2, v):
            mng_cmds.append(f"no vlan-filter iphost 2 pri {pri} vlan {fvlan}")
    if (2, v) not in vf2:
        mng_cmds.append(f"vlan-filter iphost 2 pri 2 vlan {v}")
    current_ip = mng_state.get("ip_host", {}).get(2)
    if mode == "dhcp":
        if current_ip != {"mode": "dhcp"}:
            # Hapus dulu entri lama (putaran 295, cermin jalur
            # L3 ip-host 1): pengiriman ulang baris ip-host
            # adalah update parsial di firmware ini, jadi
            # primary-dns statis lama bertahan di bawah mode
            # DHCP dan diff yang sama muncul selamanya.
            if current_ip is not None:
                mng_cmds.append("no ip-host 2")
            mng_cmds.append(
                "ip-host 2 dhcp-enable enable ping-response enable "
                "traceroute-response enable")
    else:
        ip_c, mask_c, gw_c = validate_static_trio(ip, netmask, gateway)
        # Bentuk desired sama persis dengan parser keadaan perangkat:
        # parser selalu menyertakan dns (None bila primary-dns absen),
        # jadi desired tanpa kunci dns tidak pernah sama dan upsert
        # mengirim ulang ip-host statis pada setiap penerapan.
        desired_ip = {"mode": "static", "ip": ip_c,
                      "mask": mask_c,
                      "gateway": gw_c,
                      "dns": None}
        if current_ip != desired_ip:
            # Hapus dulu entri lama (putaran 295): baris statis
            # baru tanpa klausa primary-dns tidak mencabut
            # primary-dns lama pada update parsial, jadi job
            # sukses mengaku DNS kosong padahal perangkat
            # masih memegangnya dan penerapan berikutnya
            # mengulang diff yang sama tanpa konvergen.
            if current_ip is not None:
                mng_cmds.append("no ip-host 2")
            mng_cmds.append(
                f"ip-host 2 ip {desired_ip['ip']} mask {desired_ip['mask']} "
                f"gateway {desired_ip['gateway']}")
    ingress = "forward" if wan_remote else "discard"
    security = mng_state.get("security_mgmt", {})
    if security.get(1) != ingress:
        mng_cmds.append(
            f"security-mgmt 1 state enable mode {ingress} "
            "ingress-type wan protocol web")
    if security.get(2) != ingress:
        mng_cmds.append(
            f"security-mgmt 2 state enable mode {ingress} "
            "ingress-type wan protocol telnet")

    commands = []
    if iface_cmds:
        commands += [f"interface {iface}", *iface_cmds, "exit"]
    if mng_cmds:
        commands += [f"pon-onu-mng {iface}", *mng_cmds, "exit"]
    return commands


def build_wan_vlan_upsert(slot: int, port: int, onu_id: int, *, new_vlan: int,
                          old_vlan: int | None = None,
                          iface_state: dict, mng_state: dict) -> list[str]:
    """Setup WAN (service-port 1 + flow 1 + vlan-filter iphost 1) upsert.

    Keadaan device yang menentukan: entri tujuan yang sudah ada
    tidak disentuh, yang belum ada ditambahkan, dan entri pri 0
    lain diganti. Pri 0 adalah slot pembawa WAN (semantik
    _resolve_pri_vlan): entri pri 0 asing berarti old_vlan DB
    basi/kosong, dan membiarkannya lalu menambahkan pri 0 kedua
    membuat device menolak (retry macet permanen sesudah
    service-port berpindah) atau pri 0 ambigu (putaran 236 D4).
    Entri pri bukan 0 pada flow 1 adalah VLAN terpasang dan
    tidak boleh ikut terhapus.
    """
    v = validate_vlan(new_vlan)
    # old_vlan ikut diinterpolasi ke perintah pencabutan: validasi
    # sama seperti build_onu_mode_omci_full, supaya nilai non-int
    # dari baris korup tidak menjadi token CLI karangan (218 D2).
    old = validate_vlan(old_vlan) if old_vlan is not None else None
    iface = onu_iface(slot, port, onu_id)
    iface_cmds: list[str] = []
    sp = iface_state.get("service_port", {}).get(1)
    if sp is None:
        iface_cmds.append(f"service-port 1 vport 1 user-vlan {v} vlan {v}")
    elif sp != {"vport": 1, "user_vlan": v, "vlan": v}:
        iface_cmds.append("no service-port 1")
        iface_cmds.append(f"service-port 1 vport 1 user-vlan {v} vlan {v}")
    mng_cmds: list[str] = []
    flow1 = mng_state.get("flow_pri_vlan", {}).get(1, [])
    # Semua entri pri 0 selain tujuan dicabut, bukan hanya
    # (0, old): old_vlan DB bisa basi/kosong selagi perangkat
    # memegang pri 0 lain (236 D4). Urutan stabil menurut
    # VLAN supaya perintah deterministik.
    for pri, vlan in sorted(set(flow1)):
        if pri == 0 and vlan != v:
            mng_cmds.append(f"no flow 1 pri 0 vlan {vlan}")
    if (0, v) not in flow1:
        mng_cmds.append(f"flow 1 pri 0 vlan {v}")
    vf1 = mng_state.get("vlan_filter", {}).get(1, [])
    for pri, vlan in sorted(set(vf1)):
        if pri == 0 and vlan != v:
            mng_cmds.append(f"no vlan-filter iphost 1 pri 0 vlan {vlan}")
    if (0, v) not in vf1:
        mng_cmds.append(f"vlan-filter iphost 1 pri 0 vlan {v}")
    commands: list[str] = []
    if iface_cmds:
        commands += [f"interface {iface}", *iface_cmds, "exit"]
    if mng_cmds:
        commands += [f"pon-onu-mng {iface}", *mng_cmds, "exit"]
    return commands


def _onu_mode_l3_cmds(*, onu_mode: str, wan_mode: str,
                      pppoe_username: str | None, pppoe_password: str | None,
                      wan_ip: str | None, subnet_mask: str | None,
                      gateway: str | None, dns: str | None,
                      wan_remote: bool, mng_state: dict) -> list[str]:
    """Selisih L3 Mode ONU OMCI terhadap keadaan device.

    Sintaks produksi driver SmartOLT di OLT yang sama: `pppoe 1 nat
    enable user ... password ...`, `ip-host 1 ip ... mask ...
    gateway ...`, DHCP `ip-host 1 dhcp-enable enable ...`. Bridging
    dan webpage tidak memakai L3 OMCI: pppoe/ip-host 1 yang ada
    dilepas, L2 tetap dari build_wan_vlan_upsert.
    """
    wan_remote = _require_bool(wan_remote, "WAN Remote Access")
    cmds: list[str] = []
    # Enum divalidasi di builder juga: cabang else di bawah hanya
    # untuk bridging/webpage sah, dan wan_mode salah ketik tidak
    # boleh jatuh ke sana lalu menghapus L3 pelanggan (putaran 110).
    if onu_mode not in ("routing", "bridging"):
        raise CommandValidationError(
            "onu_mode must be routing or bridging")
    if onu_mode == "routing" and wan_mode not in (
            "webpage", "dhcp", "static", "pppoe"):
        raise CommandValidationError(
            "wan_mode must be webpage, dhcp, static, or pppoe")
    pppoe1 = mng_state.get("pppoe", {}).get(1)
    ip1 = mng_state.get("ip_host", {}).get(1)
    routing = onu_mode == "routing"
    if routing and wan_mode == "pppoe":
        # Token diinterpolasi mentah ke CLI: validasi di builder juga,
        # bukan hanya di service, supaya jalur pemanggil lain tidak
        # bisa menyelundupkan '?' atau spasi ke perangkat (D-P2).
        pppoe_username = _validate_cli_token(
            pppoe_username, "Username PPPoE")
        pppoe_password = _validate_cli_token(
            pppoe_password, "Password PPPoE")
        desired = {"nat": True, "user": pppoe_username,
                   "password": pppoe_password}
        if pppoe1 != desired:
            if pppoe1 is not None:
                cmds.append("no pppoe 1")
            cmds.append(f"pppoe 1 nat enable user {pppoe_username} "
                        f"password {pppoe_password}")
        if ip1 is not None:
            cmds.append("no ip-host 1")
    elif routing and wan_mode == "dhcp":
        if pppoe1 is not None:
            cmds.append("no pppoe 1")
        if not ip1 or ip1.get("mode") != "dhcp":
            if ip1 is not None:
                cmds.append("no ip-host 1")
            cmds.append("ip-host 1 dhcp-enable enable ping-response "
                        "enable traceroute-response enable")
    elif routing and wan_mode == "static":
        if pppoe1 is not None:
            cmds.append("no pppoe 1")
        wan_ip, subnet_mask, gateway = validate_static_trio(
            wan_ip, subnet_mask, gateway)
        # DNS dinilai definisi bersama yang sama dengan service
        # (putaran 227 D1): validate_ip + cek multicast saja
        # meloloskan 0.0.0.0, 255.255.255.255, dan alamat
        # reserved 240/4 ke perintah primary-dns, padahal
        # ketiganya tidak pernah menjawab sebagai resolver dan
        # jalur service menolaknya 422. Builder adalah titik
        # terakhir payload job lama/korup, jadi penolakannya
        # wajib sama. Loopback tetap sah (resolver lokal).
        if dns:
            try:
                dns = normalize_ipv4(dns, "DNS")
            except StaticIpv4Error as exc:
                raise CommandValidationError(str(exc)) from None
        else:
            dns = None
        desired = {"mode": "static", "ip": wan_ip, "mask": subnet_mask,
                   "gateway": gateway, "dns": dns}
        if ip1 != desired:
            if ip1 is not None:
                cmds.append("no ip-host 1")
            cmd = (f"ip-host 1 ip {wan_ip} mask {subnet_mask} "
                   f"gateway {gateway}")
            if dns:
                cmd += f" primary-dns {dns}"
            cmds.append(cmd)
    else:
        # Bridging atau webpage: L3 tidak diatur OMCI.
        if pppoe1 is not None:
            cmds.append("no pppoe 1")
        if ip1 is not None:
            cmds.append("no ip-host 1")
    security = mng_state.get("security_mgmt", {})
    for idx, proto in ((1, "web"), (2, "telnet")):
        want = "forward" if wan_remote else "discard"
        if security.get(idx) != want:
            cmds.append(f"security-mgmt {idx} state enable mode {want} "
                        f"ingress-type wan protocol {proto}")
    return cmds


def build_onu_mode_omci_upsert(slot: int, port: int, onu_id: int, *,
                               onu_mode: str, wan_mode: str,
                               wan_vlan: int, old_vlan: int | None = None,
                               pppoe_username: str | None = None,
                               pppoe_password: str | None = None,
                               wan_ip: str | None = None,
                               subnet_mask: str | None = None,
                               gateway: str | None = None,
                               dns: str | None = None,
                               wan_remote: bool = False,
                               iface_state: dict, mng_state: dict) -> list[str]:
    """Mode ONU + Setup WAN OMCI upsert: L2 dari build_wan_vlan_upsert
    ditambah selisih L3. Kosong berarti device sudah sesuai."""
    commands = build_wan_vlan_upsert(
        slot, port, onu_id, new_vlan=wan_vlan, old_vlan=old_vlan,
        iface_state=iface_state, mng_state=mng_state)
    l3 = _onu_mode_l3_cmds(
        onu_mode=onu_mode, wan_mode=wan_mode,
        pppoe_username=pppoe_username, pppoe_password=pppoe_password,
        wan_ip=wan_ip, subnet_mask=subnet_mask, gateway=gateway, dns=dns,
        wan_remote=wan_remote, mng_state=mng_state)
    if l3:
        iface = onu_iface(slot, port, onu_id)
        commands += [f"pon-onu-mng {iface}", *l3, "exit"]
    return commands


def build_onu_mode_omci_full(slot: int, port: int, onu_id: int, *,
                             onu_mode: str, wan_mode: str, wan_vlan: int,
                             old_vlan: int | None = None,
                             pppoe_username: str | None = None,
                             pppoe_password: str | None = None,
                             wan_ip: str | None = None,
                             subnet_mask: str | None = None,
                             gateway: str | None = None,
                             dns: str | None = None,
                             wan_remote: bool = False) -> list[str]:
    """Urutan penuh Mode ONU OMCI untuk keadaan device yang tidak
    terbaca: bongkar dulu yang mungkin ada, lalu pasang tujuan.

    VLAN WAN lama yang diketahui (old_vlan dari baris DB) dibongkar
    eksplisit sebelum entri tujuan dipasang (putaran 90): bentuk lama
    hanya menambah `flow 1 pri 0 vlan <baru>` di samping entri lama
    pri 0 yang sama, device menolaknya sebagai duplikat pri dan
    toleransi duplikat di driver menelannya sebagai sukses palsu
    padahal VLAN WAN tidak pernah berganti. Penghapusan yang targetnya
    sudah tidak ada ditoleransi absent_ok di driver, jadi aman walau
    keadaan device ternyata sudah bersih. Entri flow 1 selain
    old_vlan adalah VLAN terpasang dan tidak disentuh, sama seperti
    build_wan_vlan_upsert."""
    v = validate_vlan(wan_vlan)
    old = validate_vlan(old_vlan) if old_vlan is not None else None
    iface = onu_iface(slot, port, onu_id)
    empty_mng = {"pppoe": {1: {}}, "ip_host": {1: {"mode": "unknown"}},
                 "security_mgmt": {}}
    l3 = _onu_mode_l3_cmds(
        onu_mode=onu_mode, wan_mode=wan_mode,
        pppoe_username=pppoe_username, pppoe_password=pppoe_password,
        wan_ip=wan_ip, subnet_mask=subnet_mask, gateway=gateway, dns=dns,
        wan_remote=wan_remote, mng_state=empty_mng)
    removals: list[str] = []
    if old is not None and old != v:
        removals = [f"no flow 1 pri 0 vlan {old}",
                    f"no vlan-filter iphost 1 pri 0 vlan {old}"]
    return [
        f"interface {iface}",
        "no service-port 1",
        f"service-port 1 vport 1 user-vlan {v} vlan {v}",
        "exit",
        f"pon-onu-mng {iface}",
        *removals,
        f"flow 1 pri 0 vlan {v}",
        f"vlan-filter iphost 1 pri 0 vlan {v}",
        *l3,
        "exit",
    ]
