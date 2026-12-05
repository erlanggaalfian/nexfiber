"""Pembangun perintah CLI ZTE C320 untuk aksi/konfigurasi ONU (modal SmartOLT).

Semua fungsi di sini PURE (list[str] perintah, tanpa I/O) supaya bisa diuji tanpa OLT.
Driver hanya mengirimkannya lewat `send_config_set`.

Sumber sintaks: probe `?` (context-sensitive help) langsung di OLT TGR (id=8) pada ONU uji
gpon-onu_1/4/1:11, 2026-10-25. Yang TIDAK terbukti di perangkat TIDAK ditulis di sini —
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
    "wifi-port": (True, "Butuh ONU dengan UNI WiFi; OLT menolak bila ONU tanpa WiFi."),
    "wifi-clear": (True, None),
    "external-id": (False, "Hanya kolom DB Nexfiber."),
    "onu-type": (True, None),
    "speed-profile": (True, None),
    "mgmt-ip": (True, "IP Manajemen ip-host 2: VLAN bertipe management + profil tcont manajemen di OLT."),
    "onu-mode": (True, "Mode ONU + Setup WAN: OMCI memakai sintaks produksi SmartOLT (pppoe 1, ip-host 1) sebagai job; TR-069 lewat ACS."),
    "voip-enable": (True, None),
    "voip-disable": (True, None),
    "reboot": (True, None),
    "disable": (True, None),
    "enable": (True, None),
    "resync-config": (True, None),
    "replace-sn": (True, "Dijalankan sebagai job Replace ONU (hapus lalu otorisasi penuh)."),
    "move": (True, "Dijalankan sebagai job pindah PON (hapus lalu otorisasi penuh di PON tujuan)."),
    "delete": (True, None),
}

#: kind -> alasan 501. Sintaks belum terbukti di perangkat; jangan dikarang.
UNSUPPORTED_KINDS: dict[str, str] = {
    "restore-factory": (
        "Sintaks restore factory belum terbukti di perangkat uji: "
        "perintahnya hanya disusun mengikuti pola pon-onu-mng tanpa "
        "transkrip CLI. Butuh bukti perintah dari perangkat uji."
    ),
    "iptv": (
        "Perintah IPTV pada antarmuka ONU membutuhkan profil IPTV (kanal, paket, "
        "dan hak akses) yang belum ada di Nexfiber; tanpa profil, perintah ditolak OLT."
    ),
}


def onu_iface(slot: int, port: int, onu_id: int) -> str:
    return f"gpon-onu_{RACK}/{slot}/{port}:{onu_id}"


def olt_iface(slot: int, port: int) -> str:
    return f"gpon-olt_{RACK}/{slot}/{port}"


def validate_vlan(vlan: int | None) -> int:
    if not isinstance(vlan, int) or isinstance(vlan, bool) or not VLAN_MIN <= vlan <= VLAN_MAX:
        raise CommandValidationError(f"VLAN harus {VLAN_MIN}..{VLAN_MAX}, dapat {vlan!r}")
    return vlan


#: Batas wajar service-port tercatat per ONU untuk pencabutan sisa:
#: daftar baru maksimal 32 VLAN, dan perangkat nyata tidak memasang
#: ratusan service-port pada satu ONU. Di atas ini data DB korup.
MAX_PREVIOUS_SERVICE_PORTS = 64
MAX_SERVICE_PORT_INDEX = 512


def validate_vlans(vlans: list[int]) -> list[int]:
    if not isinstance(vlans, (list, tuple)) or not vlans:
        raise CommandValidationError("Daftar VLAN tidak boleh kosong")
    out = sorted({validate_vlan(v) for v in vlans})
    if len(out) > 32:
        raise CommandValidationError("Maksimal 32 VLAN per ONU")
    return out


def validate_ip(value: str) -> str:
    # Payload job lama/JSON bisa membawa non-string (None, angka,
    # list): tanpa penjaga tipe, .strip() meledak AttributeError yang
    # bukan CommandValidationError, sehingga worker me-retry kegagalan
    # deterministik ini tiga kali dan melaporkannya "kesalahan
    # internal" alih-alih validasi permanen yang jujur.
    if not isinstance(value, str):
        raise CommandValidationError(f"IP tidak valid: {value!r}")
    try:
        return str(ipaddress.IPv4Address(value.strip()))
    except Exception as exc:  # noqa: BLE001 - pesan pendek untuk API
        raise CommandValidationError(f"IP tidak valid: {value!r}") from exc


def validate_netmask(value: str) -> str:
    ip = validate_ip(value)
    try:
        network = ipaddress.IPv4Network(f"0.0.0.0/{ip}", strict=False)
    except ValueError as exc:
        # Netmask tidak kontigu (255.255.0.255) melempar NetmaskValueError
        # dari konstruksi IPv4Network: itu galat masukan klien (422),
        # bukan bug server (500).
        raise CommandValidationError("Netmask tidak valid") from exc
    return str(network.netmask)


_UNI_RE = re.compile(r"^(eth|wifi|veip)_\d+/\d+$")


def eth_uni(port: int) -> str:
    # bool adalah subclass int: eth_uni(True) sebelumnya menjawab
    # eth_0/1 karangan dari nilai boolean payload.
    if not isinstance(port, int) or isinstance(port, bool) \
            or not 1 <= port <= 24:
        raise CommandValidationError("Port eth 1..24")
    return f"eth_0/{port}"


def wifi_uni(port: int) -> str:
    if not isinstance(port, int) or isinstance(port, bool) \
            or not 1 <= port <= 8:
        raise CommandValidationError("Port WiFi 1..8")
    return f"wifi_0/{port}"


def validate_uni(name: str) -> str:
    if not isinstance(name, str) or not _UNI_RE.match(name):
        raise CommandValidationError(f"Nama UNI tidak valid: {name!r}")
    return name


def validate_ssid(ssid: str) -> str:
    if not isinstance(ssid, str):
        raise CommandValidationError(f"SSID tidak valid: {ssid!r}")
    ssid = ssid.strip()
    if not 1 <= len(ssid) <= SSID_MAX:
        raise CommandValidationError(f"SSID 1..{SSID_MAX} karakter")
    # Batas perangkat 1..32 adalah byte (WORD CLI dan SSID 802.11
    # sama-sama berorde byte): SSID multibyte 32 karakter bisa
    # melebihi 32 byte dan ditolak/dipotong perangkat sesudah
    # perintah terkirim. Tolak di validator dengan sebab yang benar.
    if len(ssid.encode("utf-8")) > SSID_MAX:
        raise CommandValidationError(f"SSID maksimal {SSID_MAX} byte")
    if any(c.isspace() and c != " " for c in ssid) or '"' in ssid or "?" in ssid:
        raise CommandValidationError("SSID memuat karakter yang tidak diterima CLI OLT")
    return ssid


def validate_wpa_key(key: str) -> str:
    if not isinstance(key, str):
        raise CommandValidationError("Password WiFi tidak valid")
    if not WPA_KEY_MIN <= len(key) <= WPA_KEY_MAX:
        raise CommandValidationError(f"Password WiFi {WPA_KEY_MIN}..{WPA_KEY_MAX} karakter")
    if any(c.isspace() for c in key) or "?" in key:
        raise CommandValidationError("Password WiFi tidak boleh memuat spasi atau '?'")
    return key


def validate_cli_text(value: str, label: str = "Teks") -> str:
    """Teks bebas yang masuk perintah config (name/description ONU, deskripsi
    VLAN): spasi boleh (nama pelanggan memang ber-spasi), tetapi karakter
    kontrol dan baris baru ditolak — string JSON bisa memuat newline, dan
    satu perintah yang mengandung newline adalah dua perintah di CLI
    perangkat (injeksi perintah config)."""
    if not isinstance(value, str):
        raise CommandValidationError(f"{label} tidak valid: {value!r}")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise CommandValidationError(
            f"{label} memuat karakter kontrol atau baris baru")
    # "?" di CLI ZTE memicu help seketika: perintah berhenti di sana
    # dan keluaran help tanpa pola error terbaca sukses palsu (D18).
    if "?" in value:
        raise CommandValidationError(
            f"{label} tidak boleh memuat tanda tanya (memicu help CLI perangkat)")
    return value


def validate_profile_name(name: str) -> str:
    if not isinstance(name, str):
        raise CommandValidationError(f"Nama profil tidak valid: {name!r}")
    name = name.strip()
    if not name or len(name) > 64 or not re.match(r"^[\w.:/-]+$", name):
        raise CommandValidationError(f"Nama profil tidak valid: {name!r}")
    return name


def _vlan_list(vlans: list[int]) -> str:
    return ",".join(str(v) for v in vlans)


def build_attached_vlans(slot: int, port: int, onu_id: int, vlans: list[int],
                         previous_count: int | None = None,
                         previous_indices: list[int] | None = None) -> list[str]:
    """Update attached VLANs lewat `service-port` di interface ONU.

    `no service-port N` dulu supaya idempotent (mengirim ulang nilai yang sama tidak
    ditolak OLT) — terbukti di ONU uji 2026-10-25.

    Mengurangi daftar juga menghapus service-port sisa: indeks di atas jumlah VLAN baru
    (sampai `previous_count`, yaitu jumlah service-port yang diketahui dari DB) ikut
    dikirim `no service-port N`. Tanpa ini, mengurangi 3 VLAN jadi 1 hanya menulis ulang
    port 1 dan port 2/3 tetap aktif di perangkat. Batasan jujur: indeks perangkat yang
    tidak tercatat di DB sama sekali tidak bisa dihapus dari sini — tidak ada perintah
    baca service-port yang terbukti di repo untuk menentukannya.

    SENGAJA TIDAK menyentuh `flow`/`gemport`/`vlan-filter` di `pon-onu-mng`: di C320
    `no flow N` MENGHAPUS seluruh definisi flow dan sesudahnya `flow N pri ... vlan ...`
    dijawab "%Code 63953-GPONRM : Flow does not exist." sampai flow dibuat ulang satu per
    satu — sekali salah urutan, trafik ONU mati. VLAN yang dipakai UI SmartOLT memang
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
            f"Jumlah service-port tercatat tidak wajar: {previous_count!r}")
    known_indices: set[int] = set()
    if previous_indices is not None:
        if not isinstance(previous_indices, list) \
                or len(previous_indices) > MAX_PREVIOUS_SERVICE_PORTS:
            raise CommandValidationError(
                f"Indeks service-port tercatat tidak wajar: {previous_indices!r}")
        for idx in previous_indices:
            if isinstance(idx, bool) or not isinstance(idx, int) \
                    or not 1 <= idx <= MAX_SERVICE_PORT_INDEX:
                raise CommandValidationError(
                    f"Indeks service-port tercatat tidak wajar: {idx!r}")
            known_indices.add(idx)
    # Indeks tujuan selalu 1..len(vlans) (builder menulis ulang urut).
    # Pencabutan memakai indeks nyata perangkat bila diketahui: indeks
    # tidak kontigu seperti 3 ikut tercabut walau jumlah VLAN hanya 2.
    # Tanpa indeks nyata, fallback kontigu 1..previous_count.
    desired = set(range(1, len(vlans) + 1))
    removals = (known_indices - desired) if previous_indices is not None \
        else set(range(len(vlans) + 1, (previous_count or 0) + 1))
    cmds = [f"interface {onu_iface(slot, port, onu_id)}"]
    for i in sorted(desired | removals):
        cmds.append(f"no service-port {i}")
        if i in desired:
            vlan = vlans[i - 1]
            cmds.append(f"service-port {i} vport {i} user-vlan {vlan} vlan {vlan}")
    cmds.append("exit")
    return cmds


def build_eth_port(slot: int, port: int, onu_id: int, *, eth_port: int, enabled: bool,
                   mode: str, vlan_id: int | None, allowed_vlans: list[int] | None,
                   dhcp: str) -> list[str]:
    """Configure ethernet port eth_0/N (modal SmartOLT "Configure ethernet port")."""
    if mode not in ETH_MODE_CLI:
        raise CommandValidationError(f"Mode eth harus salah satu {sorted(ETH_MODE_CLI)}")
    if dhcp not in DHCP_CLI:
        raise CommandValidationError(f"DHCP harus salah satu {sorted(DHCP_CLI)}")
    uni = eth_uni(eth_port)
    cli_mode = ETH_MODE_CLI[mode]
    iface = onu_iface(slot, port, onu_id)
    cmds = [f"pon-onu-mng {iface}", f"interface eth {uni} state {'unlock' if enabled else 'lock'}"]

    if cli_mode == "transparent":
        cmds.append(f"vlan port {uni} mode transparent")
    elif cli_mode == "tag":
        cmds.append(f"vlan port {uni} mode tag vlan {validate_vlan(vlan_id)}")
    elif cli_mode == "hybrid":
        cmds.append(f"vlan port {uni} mode hybrid def-vlan {validate_vlan(vlan_id)}")
        if allowed_vlans:
            cmds.append(f"vlan port {uni} vlan {_vlan_list(validate_vlans(allowed_vlans))}")
    else:  # trunk
        cmds.append(f"vlan port {uni} mode trunk")
        if allowed_vlans:
            cmds.append(f"vlan port {uni} vlan {_vlan_list(validate_vlans(allowed_vlans))}")
    cmds.append(f"dhcp-ip ethuni {uni} {DHCP_CLI[dhcp]}")
    cmds.append("exit")
    return cmds


def build_wifi_port(slot: int, port: int, onu_id: int, *, wifi_port: int, enabled: bool,
                    mode: str, vlan_id: int | None, allowed_vlans: list[int] | None,
                    ssid: str | None, auth_mode: str, password: str | None,
                    dhcp: str) -> list[str]:
    """Configure WiFi port wifi_0/N. `password` tidak pernah di-log pemanggil.

    `dhcp` hanya divalidasi, tidak dikirim ke perangkat: tidak ada sintaks DHCP WiFi
    yang terbukti di repo, jadi UI tidak lagi menawarkan field ini daripada dibuang
    diam-diam. Jangan mengarang perintah `dhcp-ip wifiuni ...` tanpa transkrip.
    """
    if mode not in WIFI_MODES:
        raise CommandValidationError(f"Mode WiFi harus salah satu {sorted(WIFI_MODES)}")
    if auth_mode not in (*WIFI_AUTH_CLI, "open"):
        raise CommandValidationError("auth_mode harus wpa2, auto, atau open")
    if dhcp not in DHCP_CLI:
        raise CommandValidationError(f"DHCP harus salah satu {sorted(DHCP_CLI)}")
    if dhcp != "none":
        # Sintaks DHCP WiFi belum terbukti: pilihan selain none
        # ditolak jujur, bukan diterima lalu dibuang diam-diam (D23).
        raise CommandValidationError(
            "Pengaturan DHCP WiFi belum terbukti di perangkat; "
            "hanya pilihan none yang bisa diterapkan")
    if auth_mode == "open":
        # Firmware tidak bisa menghapus baris ssid auth wpa lama (bukti
        # di docstring build_wifi_clear): menerima open berarti DB/UI
        # mengklaim terbuka padahal perangkat tetap meminta kunci lama.
        # Ditolak jujur seperti DHCP WiFi, bukan dibuang diam-diam (D23).
        raise CommandValidationError(
            "Auth WiFi terbuka belum terbukti di perangkat: firmware "
            "tidak bisa menghapus auth WPA lama, jadi pilihan terbuka "
            "tidak bisa diterapkan")
    if not password:
        raise CommandValidationError("Password wajib untuk auth wpa2/auto")
    validate_wpa_key(password)
    uni = wifi_uni(wifi_port)
    iface = onu_iface(slot, port, onu_id)
    cmds = [f"pon-onu-mng {iface}",
            f"interface wifi {uni} state {'unlock' if enabled else 'lock'}"]
    if ssid:
        cmds.append(f"ssid ctrl {uni} name {validate_ssid(ssid)}")
    cmds.append(
        f"ssid auth wpa {uni} {WIFI_AUTH_CLI[auth_mode]} encrypt aes key {password}"
    )
    cli_mode = ETH_MODE_CLI[mode]
    if cli_mode == "tag":
        cmds.append(f"vlan port {uni} mode tag vlan {validate_vlan(vlan_id)}")
    elif cli_mode == "hybrid":
        cmds.append(f"vlan port {uni} mode hybrid def-vlan {validate_vlan(vlan_id)}")
        if allowed_vlans:
            cmds.append(f"vlan port {uni} vlan {_vlan_list(validate_vlans(allowed_vlans))}")
    else:  # trunk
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
        raise CommandValidationError("Minimal satu arah profil harus diisi")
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
            raise CommandValidationError("mode manual butuh ip")
        inner = f"mgmt-ip {validate_ip(ip)} {validate_netmask(netmask or '255.255.255.0')}"
    else:
        raise CommandValidationError("mode harus pool, manual, atau release")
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
    return [f"pon-onu-mng {onu_iface(slot, port, onu_id)}",
            f"voip protocol {'sip' if enabled else 'none'}", "exit"]


def build_state(slot: int, port: int, onu_id: int, *, enabled: bool) -> list[str]:
    """Enable/Disable ONU — `enable`/`disable` di interface ONU (terbukti di help)."""
    return [f"interface {onu_iface(slot, port, onu_id)}",
            "enable" if enabled else "disable", "exit"]


def _validate_cli_token(value: str, label: str, suffix: str = "") -> str:
    """Token tunggal perintah CLI: tanpa spasi/kontrol/'?'.

    '?' di CLI ZTE membuka bantuan interaktif dan memotong perintah
    di tengah jalan, jadi token yang mengandungnya tidak pernah
    boleh sampai ke perangkat (putaran 44 D-P2).
    """
    if not isinstance(value, str):
        raise CommandValidationError(f"{label} tidak valid: {value!r}")
    value = value.strip()
    if not value or len(value) > 255 or any(
            c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value) or "?" in value:
        raise CommandValidationError(f"{label}{suffix} tidak valid")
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
    dihapus di perangkat, dibiarkan). Mode management memakai iphost 2
    lewat `veip 1 port udp 1232 host 2`; mode internet ikut iphost 1.
    Tanpa veip bind, klien TR-069 ONU tidak tahu host mana yang dipakai
    walau tag VLAN sudah benar.
    """
    iface = onu_iface(slot, port, onu_id)
    if not acs_url:
        return [f"pon-onu-mng {iface}", "tr069-mgmt 1 state lock",
                "no tr069-mgmt 1 acs", "exit"]
    url = _validate_acs_token(acs_url, "URL ACS")
    if not (url.startswith("http://") or url.startswith("https://")):
        raise CommandValidationError("URL ACS harus http:// atau https://")
    # Tipe dicek sebelum rentang: perbandingan rentang saja
    # meloloskan bool (True menjadi "pri True") dan float
    # ("pri 2.5") ke perintah CLI. Builder adalah titik terakhir
    # semua pemanggil, jadi penolakan jujurnya di sini juga
    # (putaran 51).
    if isinstance(mgmt_priority, bool) or not isinstance(mgmt_priority, int) \
            or not 0 <= mgmt_priority <= 7:
        raise CommandValidationError("Prioritas VLAN manajemen harus 0..7")
    if vlan_mode not in ("management", "internet"):
        raise CommandValidationError("Mode VLAN TR-069 harus management atau internet")
    if vlan_mode == "management" and not mgmt_vlan:
        # Tanpa tag VLAN tidak ada veip bind host 2: perintah yang
        # terkirim hanya unlock + ACS, klien TR-069 ONU tidak tahu
        # host mana yang dipakai dan tidak akan inform, tetapi job
        # lama melaporkan profil terpasang. Tolak jujur di builder
        # (satu-satunya titik semua pemanggil melewati).
        raise CommandValidationError(
            "Mode management TR-069 butuh VLAN manajemen: tanpa tag "
            "VLAN dan veip bind host 2 klien TR-069 tidak bisa inform")
    # Pasangan pincang tidak boleh diam-diam kehilangan klausa
    # validate: job akan melaporkan profil terpasang padahal
    # autentikasi tidak terkirim dan ONU tidak bisa inform ke ACS
    # ber-auth. Titik ini dilewati semua pemanggil, jadi penolakan
    # jujurnya di sini (pintu API menolak lebih dulu dengan 422).
    has_user = bool(username and str(username).strip())
    has_pass = bool(password and str(password).strip())
    if has_user != has_pass:
        raise CommandValidationError(
            "Username dan kata sandi ACS harus berpasangan: isi "
            "keduanya atau kosongkan keduanya")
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
        raise CommandValidationError(f"Serial number tidak valid: {new_sn!r}")
    sn = new_sn.strip().upper()
    if not re.match(r"^[A-Z0-9]{8,20}$", sn):
        raise CommandValidationError(f"Serial number tidak valid: {new_sn!r}")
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
        raise CommandValidationError("mode harus inactive, dhcp, atau static")
    if vlan is None:
        raise CommandValidationError("mode dhcp/static butuh VLAN manajemen")
    v = validate_vlan(vlan)
    if not profile:
        raise CommandValidationError("profil tcont manajemen wajib diisi")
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
        if not ip:
            raise CommandValidationError("mode static butuh ip")
        if not netmask:
            raise CommandValidationError("mode static butuh netmask")
        if not gateway:
            # Gateway karangan 0.0.0.0 memasang IP manajemen yang
            # tidak bisa menjangkau ACS lalu job dilaporkan sukses.
            raise CommandValidationError("mode static butuh gateway")
        commands.append(
            f"ip-host 2 ip {validate_ip(ip)} "
            f"mask {validate_netmask(netmask)} "
            f"gateway {validate_ip(gateway)}")
    ingress = "forward" if wan_remote else "discard"
    commands.append(
        f"security-mgmt 1 state enable mode {ingress} ingress-type wan protocol web")
    commands.append(
        f"security-mgmt 2 state enable mode {ingress} ingress-type wan protocol telnet")
    commands.append("exit")
    return commands


def build_mgmt_ip_host_upsert(slot: int, port: int, onu_id: int, *, mode: str,
                              vlan: int | None = None, ip: str | None = None,
                              netmask: str | None = None,
                              gateway: str | None = None,
                              profile: str | None = None,
                              wan_remote: bool = False,
                              iface_state: dict, mng_state: dict) -> list[str]:
    """IP Manajemen sebagai upsert terhadap keadaan perangkat saat ini.

    Konsep pemilik (2026-12-04): tambahkan yang belum ada, perbarui
    yang berbeda, jangan sentuh yang sudah sama. Tidak ada bongkar
    pasang ulang: service-port hanya diganti bila VLAN-nya berbeda
    (perangkat menolak service-port yang sama dengan 66661), baris
    lain diperbarui di tempat dengan mengirim baris barunya saja.
    Daftar kosong berarti perangkat sudah persis seperti yang diminta.
    """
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
        if 2 in mng_state.get("flow_switch", {}) \
                or 2 in mng_state.get("flow_pri_vlan", {}):
            mng_cmds.append("no flow 2")
        commands: list[str] = []
        if iface_cmds:
            commands += [f"interface {iface}", *iface_cmds, "exit"]
        if mng_cmds:
            commands += [f"pon-onu-mng {iface}", *mng_cmds, "exit"]
        return commands
    if mode not in ("dhcp", "static"):
        raise CommandValidationError("mode harus inactive, dhcp, atau static")
    if vlan is None:
        raise CommandValidationError("mode dhcp/static butuh VLAN manajemen")
    v = validate_vlan(vlan)
    if not profile:
        raise CommandValidationError("profil tcont manajemen wajib diisi")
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
    if mng_state.get("flow_mode", {}).get(2) != \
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
    if mng_state.get("vlan_filter_mode", {}).get(2) != \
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
            mng_cmds.append(
                "ip-host 2 dhcp-enable enable ping-response enable "
                "traceroute-response enable")
    else:
        if not ip:
            raise CommandValidationError("mode static butuh ip")
        if not netmask:
            raise CommandValidationError("mode static butuh netmask")
        if not gateway:
            raise CommandValidationError("mode static butuh gateway")
        # Bentuk desired sama persis dengan parser keadaan perangkat:
        # parser selalu menyertakan dns (None bila primary-dns absen),
        # jadi desired tanpa kunci dns tidak pernah sama dan upsert
        # mengirim ulang ip-host statis pada setiap penerapan.
        desired_ip = {"mode": "static", "ip": validate_ip(ip),
                      "mask": validate_netmask(netmask),
                      "gateway": validate_ip(gateway),
                      "dns": None}
        if current_ip != desired_ip:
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

    Keadaan perangkat yang menentukan: entri tujuan yang sudah ada
    tidak disentuh, yang belum ada ditambahkan, dan hanya entri VLAN
    WAN lama (old_vlan) yang diganti. Entri lain pada flow 1 adalah
    VLAN terpasang dan tidak boleh ikut terhapus.
    """
    v = validate_vlan(new_vlan)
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
    if old_vlan is not None and old_vlan != v and (0, old_vlan) in flow1:
        mng_cmds.append(f"no flow 1 pri 0 vlan {old_vlan}")
    if (0, v) not in flow1:
        mng_cmds.append(f"flow 1 pri 0 vlan {v}")
    vf1 = mng_state.get("vlan_filter", {}).get(1, [])
    if old_vlan is not None and old_vlan != v and (0, old_vlan) in vf1:
        mng_cmds.append(f"no vlan-filter iphost 1 pri 0 vlan {old_vlan}")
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
    """Selisih L3 Mode ONU OMCI terhadap keadaan perangkat.

    Sintaks produksi driver SmartOLT di OLT yang sama: `pppoe 1 nat
    enable user ... password ...`, `ip-host 1 ip ... mask ...
    gateway ...`, DHCP `ip-host 1 dhcp-enable enable ...`. Bridging
    dan webpage tidak memakai L3 OMCI: pppoe/ip-host 1 yang ada
    dilepas, L2 tetap dari build_wan_vlan_upsert.
    """
    cmds: list[str] = []
    pppoe1 = mng_state.get("pppoe", {}).get(1)
    ip1 = mng_state.get("ip_host", {}).get(1)
    routing = onu_mode == "routing"
    if routing and wan_mode == "pppoe":
        # Token diinterpolasi mentah ke CLI: validasi di builder juga,
        # bukan hanya di service, supaya jalur pemanggil lain tidak
        # bisa menyelundupkan '?' atau spasi ke perangkat (D-P2).
        pppoe_username = _validate_cli_token(
            pppoe_username, "Nama pengguna PPPoE")
        pppoe_password = _validate_cli_token(
            pppoe_password, "Kata sandi PPPoE")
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
        wan_ip = validate_ip(wan_ip)
        subnet_mask = validate_netmask(subnet_mask)
        gateway = validate_ip(gateway)
        dns = validate_ip(dns) if dns else None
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
    ditambah selisih L3. Kosong berarti perangkat sudah sesuai."""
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
                             pppoe_username: str | None = None,
                             pppoe_password: str | None = None,
                             wan_ip: str | None = None,
                             subnet_mask: str | None = None,
                             gateway: str | None = None,
                             dns: str | None = None,
                             wan_remote: bool = False) -> list[str]:
    """Urutan penuh Mode ONU OMCI untuk keadaan perangkat yang tidak
    terbaca: bongkar dulu yang mungkin ada, lalu pasang tujuan."""
    v = validate_vlan(wan_vlan)
    iface = onu_iface(slot, port, onu_id)
    empty_mng = {"pppoe": {1: {}}, "ip_host": {1: {"mode": "unknown"}},
                 "security_mgmt": {}}
    l3 = _onu_mode_l3_cmds(
        onu_mode=onu_mode, wan_mode=wan_mode,
        pppoe_username=pppoe_username, pppoe_password=pppoe_password,
        wan_ip=wan_ip, subnet_mask=subnet_mask, gateway=gateway, dns=dns,
        wan_remote=wan_remote, mng_state=empty_mng)
    return [
        f"interface {iface}",
        "no service-port 1",
        f"service-port 1 vport 1 user-vlan {v} vlan {v}",
        "exit",
        f"pon-onu-mng {iface}",
        f"flow 1 pri 0 vlan {v}",
        f"vlan-filter iphost 1 pri 0 vlan {v}",
        *l3,
        "exit",
    ]
