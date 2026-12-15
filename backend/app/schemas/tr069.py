"""Payload TR-069: profil ACS, pengaturan, aksi per ONU."""

import math
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field, field_validator

from app.core.payload_int import strict_int
from app.core.serial import serial_out
from app.schemas.base import FiniteFloat, IdInt, PatchModel, RequestModel, StrictBool, StrictBoolOpt, StrictInt, bounded_text_or_none

# Gerbang bool/float kini satu definisi StrictInt di schemas/base
# (putaran 85); validator lokal putaran 51 untuk mgmt_priority
# dilebur ke sana supaya tidak ada dua salinan aturan yang sama.


class Tr069SettingsOut(BaseModel):
    enabled: bool
    nbi_url: str
    cwmp_url: str


class Tr069SettingsUpdate(PatchModel):
    # PatchModel: null eksplisit ditolak 422, bukan diabaikan diam-diam
    # sambil menjawab 200 dengan nilai lama (sukses palsu). Tidak ada
    # field yang boleh dikosongkan: enabled/URL selalu punya nilai.
    enabled: StrictBoolOpt = None
    nbi_url: str | None = Field(None, max_length=255)
    cwmp_url: str | None = Field(None, max_length=255)


class Tr069ProfileCreate(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    acs_url: str = Field(min_length=1, max_length=255)
    username: str | None = Field(None, max_length=100)
    password: str | None = Field(None, max_length=255)
    periodic_inform_interval: StrictInt = Field(300, ge=30, le=86400)
    mgmt_vlan: StrictInt | None = Field(None, ge=1, le=4094)
    mgmt_priority: StrictInt = Field(2, ge=0, le=7)
    vlan_mode: Literal["management", "internet"] = "management"
    is_default: StrictBool = False
    is_active: StrictBool = True
    description: str | None = Field(None, max_length=255)


class Tr069ProfileUpdate(PatchModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    acs_url: str | None = Field(None, min_length=1, max_length=255)
    username: str | None = Field(None, max_length=100)
    password: str | None = Field(None, max_length=255)
    periodic_inform_interval: StrictInt | None = Field(None, ge=30, le=86400)
    mgmt_vlan: StrictInt | None = Field(None, ge=1, le=4094)
    mgmt_priority: StrictInt | None = Field(None, ge=0, le=7)
    vlan_mode: Literal["management", "internet"] | None = None
    is_default: StrictBoolOpt = None
    is_active: StrictBoolOpt = None
    description: str | None = Field(None, max_length=255)

    # password null eksplisit mengosongkan kata sandi tersimpan
    # (jalan keluar pasangan kredensial); password kosong/absen
    # tetap berarti pertahankan, sama seperti form.
    CLEARABLE = {"username", "password", "mgmt_vlan", "description"}


class Tr069ProfileOut(BaseModel):
    id: int
    name: str
    acs_url: str
    username: str | None
    has_password: bool
    periodic_inform_interval: int
    mgmt_vlan: int | None
    mgmt_priority: int
    vlan_mode: str
    is_default: bool
    is_active: bool
    description: str | None
    created_at: datetime
    updated_at: datetime


class Tr069ServiceOut(BaseModel):
    name: str
    port: int
    status: str
    http_code: int


class Tr069StatusOut(BaseModel):
    enabled: bool
    cwmp_url: str
    nbi_url: str
    services: dict[str, Tr069ServiceOut]
    nbi_ok: bool
    device_count: int
    online_24h: int
    faults_count: int
    tr069_onu_count: int


class Tr069DeviceRow(BaseModel):
    device_id: str
    serial_number: str | None
    manufacturer: str | None
    model: str | None
    software_version: str | None
    last_inform: str | None
    # Angka finite atau None (putaran 121): sebelumnya object
    # meneruskan _value ACS apa adanya sehingga pohon rusak bisa
    # mengubah bentuk tipe respons diam-diam.
    optical_power: FiniteFloat | None
    onu_id: int | None
    onu_name: bounded_text_or_none(100)
    config_method: str | None

    # Serial device/ONU kanonis seperti OnuRow (putaran 566,
    # pola 557/563); di luar domain tulis tampil apa adanya.
    # onu_name opsional mengikuti name OnuRow (bounded 100).
    _v_serial_out = field_validator("serial_number", mode="before")(
        serial_out)


# Tr069FaultRow didefinisikan sesudah validator ACS di bawah
# supaya retries memakai batas AcsCounter yang sama (putaran
# 277); int polos lama meneruskan retries negatif/raksasa dari
# pohon ACS rusak menjadi angka JSON bergeser.


# --- Detail TR-069 per ONU (putaran 259) -------------------------------
# Bentuk ringkasan device tetap (konstruksi device_summary backend,
# bukan pohon ACS mentah), jadi model responsnya bisa dikunci penuh:
# field asing tersaring di pintu keluar dan daun skalar dari pohon
# ACS rusak (dict/list/NaN/teks bukan-bool) menjadi None (tidak
# terbaca) lewat validator di bawah, bukan ValidationError 500 yang
# menjatuhkan seluruh panel karena satu parameter rusak. Nilai sah
# (teks, bool JSON, angka, string digit, "true"/"0") lolos apa
# adanya atau terkoersi ke tipe kontrak frontend.

def _acs_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value) if abs(value) < 10 ** 18 else None
    if isinstance(value, float):
        return str(value) if math.isfinite(value) else None
    return None


def _acs_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, float) and value in (0.0, 1.0):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true"):
            return True
        if lowered in ("0", "false"):
            return False
    return None


def _acs_int(value):
    number = strict_int(value)
    if number is None and isinstance(value, float) \
            and math.isfinite(value) and value.is_integer():
        number = int(value)
    # Batas aman JSON klien (putaran 262): nilai di atas 2^53-1
    # kehilangan presisi saat JSON.parse frontend, sehingga
    # panel menampilkan angka bergeser seolah nilai perangkat.
    # Di luar batas itu nilainya tidak terbaca (None), sama
    # seperti daun rusak lain.
    if number is None or not -(2 ** 53 - 1) <= number <= 2 ** 53 - 1:
        return None
    return number


def _acs_u16(value):
    # Port dan MRU adalah nilai 16-bit: pohon ACS rusak yang
    # memuat 18446744073709551615 pada external_port bukan
    # nilai perangkat, jadi tidak terbaca (putaran 262).
    number = _acs_int(value)
    return number if number is not None and 0 <= number <= 65535 else None


def _acs_u32(value):
    # Lease duration/time adalah detik unsigned 32-bit.
    number = _acs_int(value)
    return number if number is not None \
        and 0 <= number <= 4294967295 else None


def _acs_counter(value):
    number = _acs_int(value)
    return number if number is not None and number >= 0 else None


def _acs_number(value):
    # Batas int yang sama dengan _acs_int (putaran 271): batas
    # 1e18 lama dan konversi float integral tanpa batas
    # (int(1e300)) menampilkan angka bergeser/300 digit
    # seolah nilai perangkat.
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if abs(value) <= 2 ** 53 - 1 else None
    if isinstance(value, float) and math.isfinite(value):
        if value.is_integer():
            return int(value) if abs(value) <= 2 ** 53 - 1 else None
        return value
    return None


def _acs_scalar(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return value if abs(value) <= 2 ** 53 - 1 else None
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        if value.is_integer() and abs(value) > 2 ** 53 - 1:
            return None
        return value
    return None


def _acs_channel(value):
    # Channel WLAN adalah nomor kanal utuh 0..255 (0 = auto/
    # belum terpasang, kanal 6 GHz tertinggi 233): bool dan
    # angka mustahil dari pohon rusak bukan kanal perangkat
    # (269 D12). String digit diterima seperti _acs_int.
    number = _acs_int(value)
    return number if number is not None and 0 <= number <= 255 else None


def _acs_signal(value):
    # Signal associated device: dBm negatif atau persen
    # 0..100 bergantung firmware; bool dan angka di luar
    # kedua rentang itu tidak terbaca (269 D12).
    number = _acs_int(value)
    return number if number is not None and -120 <= number <= 100 else None


def _acs_scalar_no_bool(value):
    # Field numerik/teks campuran (speed, max_bit_rate bisa
    # "Auto"): bool bukan nilai perangkat untuk field ini
    # (269 D12), bentuk lain mengikuti _acs_scalar.
    if isinstance(value, bool):
        return None
    return _acs_scalar(value)


def _acs_vlan(value):
    number = _acs_int(value)
    return number if number is not None and 1 <= number <= 4094 else None


def _acs_index(value):
    # Indeks instance dibangun device_summary dari kunci digit
    # pohon: selalu int >= 0. Bentuk lain tidak mungkin dari
    # konstruksi itu; 0 menjaga model tidak pernah 500 karenanya.
    number = _acs_int(value)
    return number if number is not None and number >= 0 else 0


AcsText = Annotated[str | None, BeforeValidator(_acs_text)]
AcsBool = Annotated[bool | None, BeforeValidator(_acs_bool)]
AcsInt = Annotated[int | None, BeforeValidator(_acs_int)]
AcsCounter = Annotated[int | None, BeforeValidator(_acs_counter)]
AcsNumber = Annotated[int | float | None, BeforeValidator(_acs_number)]
AcsScalar = Annotated[str | int | float | bool | None,
                      BeforeValidator(_acs_scalar)]
AcsChannel = Annotated[int | None, BeforeValidator(_acs_channel)]
AcsSignal = Annotated[int | None, BeforeValidator(_acs_signal)]
AcsScalarNoBool = Annotated[str | int | float | None,
                            BeforeValidator(_acs_scalar_no_bool)]
AcsVlan = Annotated[int | None, BeforeValidator(_acs_vlan)]
AcsIndex = Annotated[int, BeforeValidator(_acs_index)]
AcsU16 = Annotated[int | None, BeforeValidator(_acs_u16)]
AcsU32 = Annotated[int | None, BeforeValidator(_acs_u32)]


def _acs_classification(value):
    # Klasifikasi WAN dari device_summary; bentuk asing tidak
    # terbaca sebagai unknown, bukan internet karangan.
    return value if value in ("internet", "non_internet",
                              "unknown") else "unknown"


AcsClassification = Annotated[
    Literal["internet", "non_internet", "unknown"],
    BeforeValidator(_acs_classification)]


class Tr069FaultRow(BaseModel):
    id: str | None
    device_id: str | None
    code: str | None
    message: str | None
    detail: object | None
    timestamp: str | None
    # Penghitung percobaan GenieACS: batas yang sama dengan
    # penghitung ACS lain (>= 0, <= 2^53-1). Nilai di luar itu
    # tidak terbaca (None), bukan angka mustahil (putaran 277).
    retries: AcsCounter = None


class Tr069PortMappingOut(BaseModel):
    index: AcsIndex = 0
    path: str = ""
    enabled: AcsBool = None
    description: AcsText = None
    external_port: AcsU16 = None
    external_port_end: AcsU16 = None
    internal_port: AcsU16 = None
    internal_client: AcsText = None
    protocol: AcsText = None
    remote_host: AcsText = None
    lease_duration: AcsU32 = None


class Tr069PppOut(BaseModel):
    index: AcsIndex = 0
    path: str = ""
    name: AcsText = None
    enable: AcsBool = None
    username: AcsText = None
    password: AcsText = None
    connection_status: AcsText = None
    connection_type: AcsText = None
    external_ip: AcsText = None
    mac: AcsText = None
    vlan: AcsVlan = None
    vlan_untagged: bool = False
    nat: AcsBool = None
    service_list: AcsText = None
    classification: AcsClassification = "unknown"
    uptime: AcsCounter = None
    service_name: AcsText = None
    trigger: AcsText = None
    mru: AcsU16 = None
    max_mru: AcsU16 = None
    port_mappings: list[Tr069PortMappingOut] = Field(default_factory=list)


class Tr069IpOut(BaseModel):
    index: AcsIndex = 0
    path: str = ""
    name: AcsText = None
    enable: AcsBool = None
    connection_type: AcsText = None
    addressing_type: AcsText = None
    external_ip: AcsText = None
    subnet_mask: AcsText = None
    gateway: AcsText = None
    dns: AcsText = None
    # Penanda kosong terbukti trio statis (putaran 285):
    # True berarti perangkat melaporkan parameter itu kosong,
    # False berarti terisi atau tidak terbaca.
    mask_absent: bool = False
    gateway_absent: bool = False
    dns_absent: bool = False
    # Kelengkapan daftar DNS (putaran 287): dns_complete True
    # berarti semua token DNSServers perangkat sah IPv4;
    # dns_first_valid True berarti token pertamanya sah.
    dns_complete: bool = False
    dns_first_valid: bool = False
    mac: AcsText = None
    connection_status: AcsText = None
    vlan: AcsVlan = None
    vlan_untagged: bool = False
    nat: AcsBool = None
    service_list: AcsText = None
    classification: AcsClassification = "unknown"
    port_mappings: list[Tr069PortMappingOut] = Field(default_factory=list)


class Tr069WlanCountersOut(BaseModel):
    bytes_sent: AcsCounter = None
    bytes_received: AcsCounter = None
    packets_sent: AcsCounter = None
    packets_received: AcsCounter = None
    psk_failures: AcsCounter = None
    integrity_failures: AcsCounter = None


class Tr069AssociatedOut(BaseModel):
    mac: AcsText = None
    ip: AcsText = None
    signal: AcsSignal = None
    authenticated: AcsScalar = None


class Tr069WlanOut(BaseModel):
    index: AcsIndex = 0
    ssid: AcsText = None
    bssid: AcsText = None
    status: AcsText = None
    enable: AcsBool = None
    radio_enabled: AcsBool = None
    channel: AcsChannel = None
    auto_channel: AcsBool = None
    standard: AcsText = None
    rf_band: AcsText = None
    channel_width: AcsText = None
    ssid_broadcast: AcsBool = None
    beacon_type: AcsText = None
    wpa_encryption: AcsText = None
    regulatory_domain: AcsText = None
    tx_power: AcsNumber = None
    tx_power_supported: AcsText = None
    max_devices: AcsCounter = None
    wmm: AcsBool = None
    mac_filter: AcsBool = None
    password: AcsText = None
    total_associations: AcsCounter = None
    associated: list[Tr069AssociatedOut] = Field(default_factory=list)
    counters: Tr069WlanCountersOut = Field(
        default_factory=Tr069WlanCountersOut)


class Tr069LanOut(BaseModel):
    ip: AcsText = None
    subnet: AcsText = None
    dhcp_enable: AcsBool = None
    dhcp_start: AcsText = None
    dhcp_end: AcsText = None
    lease_time: AcsU32 = None
    dns_servers: AcsText = None
    ip_routers: AcsText = None
    domain_name: AcsText = None
    dhcp_relay: AcsBool = None


class Tr069GeneralOut(BaseModel):
    manufacturer: AcsText = None
    manufacturer_oui: AcsText = None
    model: AcsText = None
    software_version: AcsText = None
    hardware_version: AcsText = None
    provisioning_code: AcsText = None
    serial_number: AcsText = None
    gpon_serial: AcsText = None
    cpu_usage: AcsNumber = None
    ram_total_kb: AcsCounter = None
    ram_free_kb: AcsCounter = None
    uptime: AcsCounter = None
    data_model: str = "TR-098 (InternetGatewayDevice)"
    device_type: AcsText = None
    access_type: AcsText = None
    led_switch: AcsBool = None
    device_log: AcsText = None


class Tr069LanCountersOut(BaseModel):
    bytes_sent: AcsCounter = None
    bytes_received: AcsCounter = None
    packets_sent: AcsCounter = None
    packets_received: AcsCounter = None
    errors_sent: AcsCounter = None
    errors_received: AcsCounter = None
    discard_sent: AcsCounter = None
    discard_received: AcsCounter = None


class Tr069LanPortOut(BaseModel):
    index: AcsIndex = 0
    name: AcsText = None
    enable: AcsBool = None
    status: AcsText = None
    mac: AcsText = None
    speed: AcsScalarNoBool = None
    max_bit_rate: AcsScalarNoBool = None
    duplex: AcsText = None
    duplex_mode: AcsText = None
    l3_enable: AcsBool = None
    flow_control: AcsBool = None
    counters: Tr069LanCountersOut = Field(
        default_factory=Tr069LanCountersOut)


class Tr069HostOut(BaseModel):
    mac: AcsText = None
    ip: AcsText = None
    hostname: AcsText = None
    interface_type: AcsText = None
    active: AcsBool = None
    address_source: AcsText = None


class Tr069WebUserOut(BaseModel):
    index: AcsIndex = 0
    enable: AcsBool = None
    username: AcsText = None


class Tr069SecurityOut(BaseModel):
    ftp_wan: AcsBool = None
    ftp_lan: AcsBool = None
    http_wan: AcsBool = None
    http_lan: AcsBool = None
    ssh_wan: AcsBool = None
    ssh_lan: AcsBool = None
    samba_wan: AcsBool = None
    samba_lan: AcsBool = None
    telnet_wan: AcsBool = None
    telnet_lan: AcsBool = None
    icmp_echo: AcsBool = None
    firewall_level: AcsText = None
    ssh_enable: AcsBool = None
    telnet_access: AcsBool = None
    telnet_port: AcsU16 = None
    telnet_wan_security: AcsBool = None
    cli_username: AcsText = None
    web_users: list[Tr069WebUserOut] = Field(default_factory=list)
    mac_filter: AcsBool = None


class Tr069FhRuleOut(BaseModel):
    index: AcsIndex = 0
    enable: AcsBool = None
    start_ip: AcsText = None
    end_ip: AcsText = None
    protocol: AcsText = None
    interface: AcsText = None
    direction: AcsInt = None
    wan_port: AcsU16 = None


class Tr069FhAclOut(BaseModel):
    enable: AcsBool = None
    mode: AcsText = None
    remote_access: AcsBool = None
    rules: list[Tr069FhRuleOut] = Field(default_factory=list)


class Tr069VoiceOut(BaseModel):
    profile_index: AcsIndex = 0
    line_index: AcsIndex = 0
    path: str = ""
    status: AcsText = None
    enable: AcsBool = None
    directory_number: AcsText = None
    sip_username: AcsText = None
    sip_server: AcsText = None
    sip_port: AcsU16 = None
    registrar: AcsText = None


class Tr069SurveyOut(BaseModel):
    ssid: AcsText = None
    bssid: AcsText = None
    channel: AcsChannel = None
    signal: AcsSignal = None
    security: AcsText = None
    standard: AcsText = None


class Tr069DeviceSummaryOut(BaseModel):
    # Id device tidak terbaca menjadi string kosong, pola baris
    # daftar device (skema wajib str di frontend).
    device_id: Annotated[str, BeforeValidator(
        lambda v: _acs_text(v) or "")] = ""
    manufacturer: AcsText = None
    model: AcsText = None
    product_class: AcsText = None
    serial_number: AcsText = None
    software_version: AcsText = None
    hardware_version: AcsText = None
    last_inform: AcsText = None
    registered: AcsText = None
    connection_request_url: AcsText = None
    periodic_inform_interval: AcsCounter = None
    optical_power: FiniteFloat = None
    general: Tr069GeneralOut = Field(default_factory=Tr069GeneralOut)
    ppp: list[Tr069PppOut] = Field(default_factory=list)
    ip: list[Tr069IpOut] = Field(default_factory=list)
    wlan: list[Tr069WlanOut] = Field(default_factory=list)
    lan: Tr069LanOut = Field(default_factory=Tr069LanOut)
    lan_ports: list[Tr069LanPortOut] = Field(default_factory=list)
    hosts: list[Tr069HostOut] = Field(default_factory=list)
    security: Tr069SecurityOut = Field(default_factory=Tr069SecurityOut)
    fh_acl: Tr069FhAclOut | None = None
    voice: list[Tr069VoiceOut] = Field(default_factory=list)
    site_survey: list[Tr069SurveyOut] = Field(default_factory=list)


class OnuTr069DetailOut(BaseModel):
    onu_id: int
    serial_number: str
    config_method: str
    profile: Tr069ProfileOut | None = None
    device: Tr069DeviceSummaryOut | None = None
    acs_error: str | None = None
    section_timestamps: dict[str, AcsInt] = Field(default_factory=dict)

    _v_serial_out = field_validator("serial_number", mode="before")(
        serial_out)


class Tr069GenericItem(RequestModel):
    path: str = Field(min_length=1, max_length=300)
    # value wajib hadir (putaran 290): bawaan "" membuat item
    # tanpa value mengosongkan parameter teks perangkat
    # diam-diam; string kosong tetap sah bila dikirim eksplisit.
    value: object
    type: str = Field("xsd:string", max_length=30)


class Tr069ActionBody(RequestModel):
    profile_id: IdInt | None = None
    # Override mode VLAN untuk push ini (popup pemilih profil).
    # Tanpa field ini RequestModel extra=forbid menolak setiap push
    # dari UI dengan 422 (putaran 25).
    vlan_mode: Literal["management", "internet"] | None = None
    section: Literal["ppp", "wlan", "ip", "generic", "security",
                     "security_fh",
                     "lan_dhcp", "lan_port", "voice", "general",
                     "port_forward", "wan_mode"] | None = None
    # Batas sama dengan validator service (index 1-64, refresh maks
    # 8 path, generic maks 64 parameter): OpenAPI mengiklankan
    # kontrak yang sama dengan yang ditegakkan service, dan nilai
    # raksasa ditolak 422 di pintu masuk.
    index: StrictInt | None = Field(None, ge=1, le=64)
    paths: list[Annotated[str, Field(max_length=300)]] | None = Field(
        None, max_length=8)
    path: str | None = Field(None, max_length=300)
    fields: dict | None = None
    items: list[Tr069GenericItem] | None = Field(None, max_length=64)
    wlan_index: StrictInt = Field(1, ge=1, le=32)
    base_path: str | None = Field(None, max_length=300)
    # Konfirmasi server untuk aksi destruktif (putaran 265):
    # factory-reset dan delete-device wajib confirm=true,
    # dinilai service sesudah scope 404.
    confirm: StrictBool = False
