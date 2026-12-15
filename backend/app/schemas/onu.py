from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.serial import CLI_TOKEN_PATTERN, GPON_SERIAL_PATTERN, serial_out
from app.core.signal import (
    BUCKETS,
    valid_bias_current_ma,
    valid_rx_dbm,
    valid_temperature_c,
    valid_tx_dbm,
    valid_voltage_v,
)
from app.schemas.base import (
    FiniteFloat,
    IdInt,
    PatchModel,
    RequestModel,
    SplitterPort,
    StrictBool,
    StrictBoolOpt,
    StrictFloat,
    StrictInt,
    bounded_text_or_none,
    check_coordinate_pair,
)
from app.schemas.master_data import clean_name, clean_optional_text, required_text_out
from app.schemas.onu_traffic import BatchSerial

# Token CLI (tipe ONU): pola bersama dari core.serial.

# Bucket RX: nilainya dari app.core.signal (satu definisi untuk seluruh backend).
SignalBucket = Literal[BUCKETS]  # type: ignore[valid-type]
OnuStatus = Literal["online", "offline", "los", "dying_gasp", "power_off", "unknown"]
# Asal nilai mode ONU/WAN yang dikirim ke UI: "cli" = benar-benar terbaca dari
# running-config OLT, "default" = tidak ada di CLI sehingga dipakai default pemilik.
ModeSource = Literal["cli", "default", "tr069"]
# Default pemilik saat mode tidak terbaca di CLI (DECISIONS.md): Routing + webpage.
# Hanya untuk tampilan/nilai awal modal; tidak pernah disimpan ke kolom `onus`.
DEFAULT_ONU_MODE = "routing"
DEFAULT_WAN_MODE = "webpage"


def _canonical_onu_status(value):
    # Status di luar enum kode ini dibaca unknown, definisi yang
    # sama dengan hitungan dashboard dan filter Configured
    # (putaran 365): baris yang dihitung unknown tidak boleh
    # tampil berstatus asing mentah. Impor malas: models menarik
    # core.db, skema tidak boleh menariknya saat impor modul.
    from app.models.onu import canonical_onu_status

    return canonical_onu_status(value) if isinstance(value, str) else value


def _canonical_admin_state(value):
    # Admin state asing (enum masa depan sesudah rollback) adalah
    # belum terbaca, bukan label asing mentah (putaran 475).
    from app.models.onu import canonical_admin_state

    return canonical_admin_state(value) \
        if isinstance(value, str) or value is None else value


def _canonical_olt_status(value):
    from app.models.olt import canonical_olt_status

    return canonical_olt_status(value) if isinstance(value, str) else value


def _no_control_chars(value):
    """Tolak karakter kontrol/baris baru pada teks yang bisa masuk perintah
    CLI OLT (nama, deskripsi, serial number, profil): string JSON dapat memuat
    newline, dan satu nilai ber-newline adalah perintah config tambahan di
    device. Spasi biasa tetap boleh."""
    if isinstance(value, str) and any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("must not contain control characters or newlines")
    return value


class OnuRow(BaseModel):
    id: int
    serial_number: str
    # Teks pelanggan kanonis saat dibaca (putaran 545): jalur tulis
    # men-strip dan menolak kontrol (OnuInfoBody), tetapi baris
    # warisan tampil mentah di Configured/Detail dan modal edit
    # yang prefill dari detail tertahan 422 untuk field yang tidak
    # disentuh operator. Spasi-saja/berkontrol menjadi None;
    # customer_id identitas: strip bila sah, di luar domain tampil
    # apa adanya supaya tidak hilang (pola required_text_out 541).
    name: bounded_text_or_none(100) = None
    customer_name: bounded_text_or_none(255) = None
    customer_id: str | None = None
    olt_id: int
    olt_name: str
    slot: int
    port: int
    onu_index: int | None
    onu_type: str | None
    status: str
    config_state: str
    admin_state: str | None
    rx_power_dbm: float | None
    olt_rx_power_dbm: float | None
    download_profile_name: str | None
    upload_profile_name: str | None
    # Laju profil terpasang supaya kartu Profil Kecepatan menampilkan Mbps
    # di samping nama, sama seperti pilihan di modal dan tab Preset.
    download_profile_kbps: int | None = None
    upload_profile_kbps: int | None = None
    vlan_number: int | None
    zone_name: str | None
    splitter_name: str | None
    last_seen_at: datetime | None
    last_down_at: datetime | None
    # Opsional seperti AttentionRow (putaran 557): strip,
    # spasi-saja/berkontrol menjadi None.
    last_down_reason: bounded_text_or_none(255) = None

    # Baris lama bisa menyimpan artefak Rx >= 0 atau NaN (belum
    # terukur/suntingan manual): API menyajikannya sebagai tanpa
    # bacaan supaya daftar dan detail jujur sama seperti histori
    # sinyal (SignalPoint), bukan angka karangan atau token NaN
    # yang membuat JSON tidak bisa di-parse klien.
    @field_validator("rx_power_dbm", "olt_rx_power_dbm", mode="before")
    @classmethod
    def _rx_sah(cls, v: float | None) -> float | None:
        return valid_rx_dbm(v)

    _v_status = field_validator("status", mode="before")(_canonical_onu_status)
    _v_admin_state = field_validator(
        "admin_state", mode="before")(_canonical_admin_state)
    _v_customer_id = field_validator(
        "customer_id", mode="before")(required_text_out(50))
    # Identitas kanonis seperti permukaan entitasnya (putaran
    # 563, pola LogRow/AttentionRow 557): serial uppercase
    # tanpa spasi tepi, nama join OLT/zona/splitter/profil
    # strip maks 100 kolomnya, tipe ONU strip maks 50
    # kolomnya; nilai warisan di luar domain tulis tampil apa
    # adanya, baris tidak hilang. Detail ONU mewarisi ini.
    _v_serial_out = field_validator("serial_number", mode="before")(
        serial_out)
    _v_joined_names_out = field_validator(
        "olt_name", "zone_name", "splitter_name",
        "download_profile_name", "upload_profile_name",
        mode="before")(required_text_out(100))
    _v_onu_type_out = field_validator("onu_type", mode="before")(
        required_text_out(50))

class OnuServiceVlan(BaseModel):
    """Satu VLAN layanan NYATA di device (dari `service-port` ONU).

    `vlan_id` = nomor VLAN di device (bukan id baris `vlans`) — sengaja beda dari
    `OnuDetail.vlan_id` yang FK master, karena VLAN device belum tentu terdaftar.
    `in_master=False` = ada di device tapi belum ada di master; tetap dikirim apa
    adanya, bukan dibuang. `is_management` HANYA dari `vlans.type == "management"` —
    tidak ada nomor VLAN yang di-hardcode sebagai management.
    """

    vlan_id: int
    name: str | None = None
    is_management: bool = False

    # Nama master VLAN kanonis domain tulisnya (putaran 554,
    # pola required_text_out 541): baris warisan ber-spasi tepi
    # tampil seperti bentuk yang dihasilkan jalur tulis; di
    # luar domain tampil apa adanya, None tetap None.
    _v_name = field_validator("name", mode="before")(
        required_text_out(100))
    in_master: bool = False
    # True bila indeks service-port ONU ini tercatat sah dari
    # perangkat (recorded_service_port_indices): pengurangan
    # Attached VLANs ditolak backend selama False, jadi modal
    # bisa menggerbangi pengurangan alih-alih menerima 422
    # sesudah operator menyunting (putaran 280).
    index_recorded: bool = False


class DeviceMetadataOut(BaseModel):
    zone: str | None = None
    address: str | None = None
    splitter: str | None = None
    contact: str | None = None
    external_id: str | None = None
    authorized_on: str | None = None
    structured: bool = False


class OnuDetail(OnuRow):
    pppoe_password: str | None = None  # hanya diisi untuk role manager
    pon_port_id: int
    auth_type: str
    loid: str | None
    match_state: str | None
    bias_current_ma: FiniteFloat
    last_sync_at: datetime | None
    preset_id: int | None
    preset_name: str | None
    onu_type_id: int | None
    registered_by_name: str | None
    # Batas kolom (description 512 dari perangkat, bukan 128
    # domain tulis) supaya deskripsi sah tidak hilang (545).
    description: bounded_text_or_none(512) = None
    address: bounded_text_or_none(500) = None
    phone: bounded_text_or_none(30) = None
    contact: bounded_text_or_none(100) = None
    external_id: bounded_text_or_none(50) = None
    tx_power_dbm: FiniteFloat
    temperature_c: FiniteFloat
    voltage_v: FiniteFloat
    distance_m: int | None
    mac_address: str | None
    ip_address: str | None
    # IP WAN dari host laporan ip-host di VLAN NON-management (chip "Setup WAN");
    # None = belum terbaca/tidak bisa dipasangkan — bukan IP management.
    wan_ip_address: str | None = None
    # IP terakhir diketahui gabungan CLI ip-host dan ACS;
    # True berarti sumber terakhir menyatakan basi/nonaktif,
    # chip tetap tampil sebagai last known (2026-12-14).
    ip_address_stale: bool = False
    wan_ip_address_stale: bool = False
    # Trio statis WAN terakhir terbukti (writeback Mode ONU, sinkron
    # CLI, derive TR-069; putaran 282): subnet mask, gateway, dan
    # DNS primer pasangan wan_ip_address saat wan_mode static.
    # None = belum pernah terbukti; mode bukan static mengosongkannya.
    # Sumber prefill modal Mode ONU supaya perubahan sekecil WAN
    # VLAN tidak menuntut trio dikarang ulang.
    wan_subnet_mask: str | None = None
    wan_gateway: str | None = None
    wan_dns: str | None = None
    # Sisa daftar DNSServers TR-069 sesudah primer (putaran 284):
    # ditampilkan apa adanya untuk kejujuran prefill; jalur simpan
    # TR-069 mempertahankannya di backend bila primer tidak berubah.
    wan_dns_secondary: str | None = None
    vlan_id: int | None
    zone_id: int | None
    splitter_id: int | None
    splitter_port: int | None
    download_speed_profile_id: int | None
    upload_speed_profile_id: int | None
    line_profile_id: str | None
    srv_profile_id: str | None
    # Metode konfigurasi WAN (omci/tr069) + profil TR-069 terpasang.
    config_method: str = "omci"
    # True bila derive WAN dari ACS masih berjalan di latar belakang
    # (fetch lambat); frontend mengambil ulang detail sesaat lagi.
    wan_derive_pending: bool = False
    tr069_profile_id: int | None = None
    tr069_profile_name: str | None = None
    wan_remote_access: bool = False
    software_version: str | None
    hardware_version: str | None
    # Mode EFEKTIF yang dipakai UI: hasil baca CLI/running-config bila ada, kalau tidak
    # terbaca memakai default pemilik (routing + webpage). Default TIDAK pernah ditulis ke
    # DB sebagai hasil CLI palsu — hanya diisi di respons ini, dan `*_source` menyebut
    # asalnya ("cli" | "default"). Kelak sumber ketiga (TR-069) ikut lewat jalur yang sama.
    onu_mode: str | None
    wan_mode: str | None
    # VLAN WAN nyata perangkat (`flow 1 ... vlan N`), nomor VLAN apa adanya — bukan FK
    # master dan bukan diambil dari `service_vlans`. None = perangkat tidak melaporkannya.
    wan_vlan: int | None = None
    onu_mode_source: ModeSource = "cli"
    wan_mode_source: ModeSource = "cli"
    mgmt_ip_mode: str | None
    mgmt_vlan: int | None = None  # nomor VLAN management, bukan FK `onus.vlan_id`
    # Trio statis manajemen terakhir terbukti (pasangan ip_address
    # saat mgmt_ip_mode static; putaran 282). Sumber prefill modal
    # Mgmt IP; mode dhcp/inactive mengosongkannya.
    mgmt_subnet_mask: str | None = None
    mgmt_gateway: str | None = None
    pppoe_username: str | None
    latitude: FiniteFloat
    longitude: FiniteFloat
    registered_at: datetime | None
    # VLAN layanan terpasang di perangkat, DAFTAR. `None` = belum pernah disinkron
    # (UI harus bilang "belum tersedia", bukan menampilkan daftar kosong karangan);
    # `[]` = ONU memang tidak punya service-port. Sumber centang awal modal
    # "Update attached VLANs" dan VLAN WAN "Update ONU mode".
    service_vlans: list[OnuServiceVlan] | None = None
    # Keadaan OLT pemilik ONU ini (enum olt_status + sinkron terakhir):
    # Detail ONU memakainya untuk banner "OLT tidak terjangkau" dan
    # menonaktifkan aksi perangkat, tanpa panggilan tambahan.
    olt_status: str = "online"
    olt_last_sync_at: datetime | None = None
    # Saklar aktif OLT pemilik (putaran 282): olt_status adalah
    # keadaan jangkauan terakhir yang membeku saat OLT
    # dinonaktifkan, jadi Detail ONU tidak bisa menggerbangi OLT
    # nonaktif di muka dari status saja dan aksi berakhir 409
    # sesudah form diisi. False = OLT dinonaktifkan operator;
    # aksi perangkat akan ditolak 409 sampai OLT diaktifkan.
    olt_is_active: bool = True
    # Host OLT pemilik (putaran 321, kebutuhan frontend 320):
    # label OLT Detail ONU menampilkan nama berhost ("WNG ·
    # 10.0.0.1") supaya dua OLT bernama sama antar-tenant
    # terbedakan tanpa panggilan tambahan. Host bukan
    # kredensial; kolom yang sama sudah tampil di daftar OLT.
    olt_host: str | None = None
    # Hasil parse `description` perangkat (read-only, sumber kedua saat kolom
    # master kosong; frontend sudah menampilkannya dengan label asal).
    device_metadata: DeviceMetadataOut | None = None
    # Konfigurasi port terakhir ditulis Nexfiber (lihat model Onu.port_configs).
    # None = belum pernah ditulis; UI melabelinya sebagai itu, bukan sebagai
    # hasil baca perangkat.
    port_configs: dict | None = None

    # Baris lama bisa menyimpan jarak 0 dari bacaan belum ter-ranging;
    # API menyajikannya sebagai tanpa bacaan (parser kini menolak 0 di
    # sumbernya, ini menjaga baris yang sudah terlanjur tersimpan).
    # Artefak Tx warisan di luar domain penulis -10..15 dBm
    # adalah tanpa bacaan, sama seperti Rx (putaran 374).
    @field_validator("tx_power_dbm", mode="before")
    @classmethod
    def _tx_sah(cls, v):
        return valid_tx_dbm(v)

    # Kolom optik pendamping sama seperti Tx: artefak warisan di
    # luar domain penulis (suhu -40..125 C bukan 0, tegangan
    # (0,30] V, arus bias 0..200 mA) adalah tanpa bacaan, bukan
    # pengukuran (putaran 388).
    _v_temperature = field_validator(
        "temperature_c", mode="before")(valid_temperature_c)
    _v_voltage = field_validator(
        "voltage_v", mode="before")(valid_voltage_v)
    _v_bias = field_validator(
        "bias_current_ma", mode="before")(valid_bias_current_ma)

    @field_validator("distance_m", mode="before")
    @classmethod
    def _jarak_sah(cls, v: int | None) -> int | None:
        return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None

    _v_olt_status = field_validator("olt_status", mode="before")(
        _canonical_olt_status)

class OnuPage(BaseModel):
    items: list[OnuRow]
    total: int
    page: int
    size: int


class CustomerIdTaken(BaseModel):
    taken: bool

class PendingOnu(BaseModel):
    id: int
    olt_id: int
    olt_name: str
    pon_port_id: int
    slot: int
    port: int
    serial_number: str
    onu_type: str | None
    first_seen_at: datetime
    last_seen_at: datetime
    # Cap pindai unconfigured terakhir yang benar-benar selesai
    # untuk OLT baris ini (job sync_unconfigured sukses, bukan
    # hasil kosong tak terpercaya): label "Last scan" Unconfigured
    # membaca ini, bukan last_seen_at baris terbaru yang membeku
    # saat antrean pending kosong/scan gagal (putaran 294).
    # None = belum ada pindai sukses tercatat.
    last_scan_at: datetime | None = None

ONU_MODES = "^(routing|bridging)$"
WAN_MODES = "^(webpage|dhcp|static|pppoe)$"


class AuthorizeBody(RequestModel):
    """Form Otorisasi (PRD 3.4.4). `vlan_id` = id baris tabel `vlans` (dropdown VLAN
    existing, DECISIONS "Scope authorize_onu"), bukan nomor VLAN."""

    olt_id: IdInt
    serial_number: str = Field(min_length=12, max_length=12, pattern=GPON_SERIAL_PATTERN)
    # Customer ID boleh kosong (2026-12-11): operator tidak
    # selalu punya ID pelanggan saat otorisasi; kosong berarti
    # diturunkan dari username PPPoE atau serial di service,
    # bukan ditolak. ONU external ID kosong berarti serial.
    customer_id: str | None = Field(None, max_length=50)
    customer_name: str = Field(min_length=1, max_length=255)
    address: str | None = Field(None, max_length=500)
    name: str | None = Field(None, max_length=100)
    description: str | None = Field(None, max_length=128)
    phone: str | None = Field(None, max_length=30)
    contact: str | None = Field(None, max_length=100)
    external_id: str | None = Field(None, max_length=50)
    onu_type: str | None = Field(None, max_length=50, pattern=CLI_TOKEN_PATTERN)
    onu_type_id: IdInt | None = None
    vlan_id: IdInt | None = None
    download_speed_profile_id: IdInt | None = None
    upload_speed_profile_id: IdInt | None = None
    line_profile_id: str | None = Field(None, max_length=50)
    srv_profile_id: str | None = Field(None, max_length=50)
    zone_id: IdInt | None = None
    splitter_id: IdInt | None = None
    splitter_port: SplitterPort | None = None
    preset_id: IdInt | None = None
    onu_mode: str | None = Field(None, pattern=ONU_MODES)
    wan_mode: str | None = Field(None, pattern=WAN_MODES)
    # Pengaturan manajemen + TR-069 saat otorisasi
    # (2026-12-11): templat penuh authorize menerapkan IP
    # Manajemen dan profil TR-069; form memilihnya di muka
    # alih-alih aksi manual sesudahnya. mgmt_mode kosong =
    # dhcp; tr069_profile_id kosong = profil default;
    # tr069_enabled false = tanpa tr069-mgmt.
    mgmt_mode: str | None = Field(None, pattern="^(dhcp|static|inactive)$")
    mgmt_ip: str | None = Field(None, max_length=45)
    mgmt_subnet_mask: str | None = Field(None, max_length=45)
    mgmt_gateway: str | None = Field(None, max_length=45)
    tr069_enabled: StrictBool = True
    tr069_profile_id: IdInt | None = None
    wan_remote: StrictBool = False
    # Trio WAN statis (putaran 308 A3): wan_mode=static tanpa
    # field ini tidak bisa dipenuhi API — baris lahir bertrio
    # kosong dan job rantai onu_mode gagal di builder worker.
    # Trio dinilai sebagai kesatuan di service (normalize_static_ipv4).
    wan_ip: str | None = Field(None, max_length=45)
    subnet_mask: str | None = Field(None, max_length=45)
    gateway: str | None = Field(None, max_length=45)
    dns: str | None = Field(None, max_length=45)
    pppoe_username: str | None = Field(None, max_length=100)
    pppoe_password: str | None = Field(None, max_length=100)  # disimpan terenkripsi
    latitude: StrictFloat | None = Field(None, ge=-90, le=90)
    longitude: StrictFloat | None = Field(None, ge=-180, le=180)
    # Kapasitas PON maksimum 256 (batas PonPortUpdate.max_onus dan
    # max_onu_per_port): index di atas itu tidak pernah sah, tolak di
    # skema bukan menunggu validasi kapasitas per PON.
    onu_index: StrictInt | None = Field(None, ge=1, le=256, description="Empty = smallest free ID on the OLT")

    @field_validator("serial_number", "onu_type", "line_profile_id", "srv_profile_id",
                     "pppoe_username", "pppoe_password", mode="after")
    @classmethod
    def _cli_safe_text(cls, v):
        return _no_control_chars(v)

    @field_validator("onu_type", mode="after")
    @classmethod
    def _onu_type_not_fragment(cls, v):
        # Nama berakhir tanda hubung adalah fragmen wrap keluaran
        # perangkat (mis. "FIBERHOME-"), bukan nama tipe yang bisa
        # dipakai perintah CLI `onu N type <nama>`: tolak di pintu
        # masuk seperti nama katalog (clean_onu_type_name), bukan
        # sesudah baris ONU dibuat dan job authorize gagal di
        # perangkat.
        if isinstance(v, str) and v.endswith("-"):
            raise ValueError(
                "type name must not end with a hyphen (truncated name)")
        return v

    # Spasi-saja bukan nama: builder akan menghasilkan perintah
    # `name    ` tanpa argumen yang ditolak perangkat dan menghentikan
    # blok apply. Nama wajib ditolak, teks opsional menjadi kosong.
    _v_customer_name = field_validator("customer_name")(clean_name)
    _v_optional_text = field_validator("name", "description")(clean_optional_text)
    # Customer ID boleh kosong (2026-12-11): kosong/spasi menjadi
    # None lalu diturunkan di service; clean_name menolak kosong
    # sehingga derivasi tidak pernah tercapai (putaran 308 A1).
    # Karakter kontrol tetap ditolak clean_optional_text.
    _v_customer_id = field_validator("customer_id")(clean_optional_text)
    _v_contact_text = field_validator(
        "address", "phone", "contact", "external_id")(clean_optional_text)

    @model_validator(mode="after")
    def _coords_paired(self):
        check_coordinate_pair(self.latitude, self.longitude)
        return self


class StateBody(RequestModel):
    enabled: StrictBool
    # Nonaktif memutus layanan pelanggan: konfirmasi server
    # wajib untuk enabled=false (putaran 294), sejajar bulk
    # set_state putaran 274. Enable tidak butuh konfirmasi.
    confirm: StrictBool = False


class ConfirmBody(RequestModel):
    """Body aksi destruktif satuan tanpa field lain (reboot,
    restore-factory): konfirmasi server wajib, bukan hanya
    dialog UI (putaran 294)."""

    confirm: StrictBool = False

class OnuInfoBody(PatchModel):
    """Edit data pelanggan/lokasi di Detail ONU (PRD 3.4.6 "bisa diedit lewat dialog kecil").

    Hanya kolom database — tidak ada perintah ke OLT, jadi bukan job. Field yang
    mengubah konfigurasi device (speed, VLAN, SN) tetap lewat endpoint job masing-masing.
    """

    # Semua field boleh dikosongkan kecuali customer_id: identitas
    # pelanggan yang diwajibkan authorize tidak boleh terhapus lewat
    # null eksplisit (dulu null lolos dan menghapusnya diam-diam).
    # zone_id null saat splitter masih terpasang ditolak service:
    # zona ONU harus mengikuti splitter-nya atau splitter dilepas dulu.
    CLEARABLE = frozenset({
        "customer_name", "name", "description", "address", "phone",
        "contact", "external_id", "zone_id", "splitter_id",
        "splitter_port", "latitude", "longitude",
    })

    customer_name: str | None = Field(None, max_length=255)
    customer_id: str | None = Field(None, max_length=50)
    name: str | None = Field(None, max_length=100)
    description: str | None = Field(None, max_length=128)
    address: str | None = Field(None, max_length=500)
    phone: str | None = Field(None, max_length=30)
    contact: str | None = Field(None, max_length=100)
    external_id: str | None = Field(None, max_length=50)
    zone_id: IdInt | None = None
    splitter_id: IdInt | None = None
    splitter_port: SplitterPort | None = None
    latitude: StrictFloat | None = Field(None, ge=-90, le=90)
    longitude: StrictFloat | None = Field(None, ge=-180, le=180)

    _v_optional_text = field_validator(
        "customer_name", "name", "description")(clean_optional_text)
    # Sama seperti AuthorizeBody (putaran 115): customer_id
    # berkarakter kontrol ditolak di skema, teks kontak spasi-saja
    # menjadi kosong jujur, bukan tersimpan apa adanya.
    _v_customer_id = field_validator("customer_id")(clean_name)
    _v_contact_text = field_validator(
        "address", "phone", "contact", "external_id")(clean_optional_text)


class SpeedProfileBody(RequestModel):
    """Body endpoint "Ubah speed" (PATCH .../speed-profile) — boleh ganti satu arah saja,
    download/upload independen, bukan paket gabungan lagi (Opsi A)."""

    download_speed_profile_id: IdInt | None = None
    upload_speed_profile_id: IdInt | None = None

class VlanBody(RequestModel):
    """`vlan_id` = id baris tabel `vlans`, bukan nomor VLAN (konsisten dengan AuthorizeBody)."""

    vlan_id: IdInt

class ReplaceOnuBody(RequestModel):
    """Ganti ONU: SN baru menggantikan SN lama, data pelanggan di baris yang sama tetap.

    Serial dan tipe adalah token CLI: pola token menolak spasi/newline
    di pintu masuk, sebelum worker menghapus entry ONU lama dari
    device lalu gagal di builder authorize.
    """

    serial_number: str = Field(min_length=12, max_length=12, pattern=GPON_SERIAL_PATTERN)
    onu_type: str | None = Field(None, max_length=50, pattern=CLI_TOKEN_PATTERN)
    # Replace menghapus entry ONU lama di device sebelum
    # authorize SN baru: konfirmasi server wajib, sama seperti
    # pintu replace-sn pada aksi ONU (putaran 274).
    confirm: StrictBool = False

    @field_validator("serial_number", "onu_type", mode="after")
    @classmethod
    def _cli_safe_text(cls, v):
        return _no_control_chars(v)

    @field_validator("onu_type", mode="after")
    @classmethod
    def _onu_type_not_fragment(cls, v):
        # Fragmen wrap berakhir tanda hubung bukan nama tipe utuh
        # (pola AuthorizeBody): replace menghapus entry lama
        # sebelum authorize ulang, jadi tipe fragmen yang lolos
        # sampai worker gagal sesudah entry lama terhapus.
        if isinstance(v, str) and v.endswith("-"):
            raise ValueError(
                "type name must not end with a hyphen (truncated name)")
        return v

class DiagnosticBody(RequestModel):
    """Tombol diagnostik Detail ONU. Satu endpoint, tiga view read-only.

    `running` memuat kredensial pelanggan → dibatasi role manager di service.
    """

    view: Literal["status", "running", "software"]

BULK_ACTIONS = ("reboot_onu", "resync_onu", "set_state", "apply_speed_profile",
                "set_onu_vlan", "delete_onu")

class BulkActionBody(RequestModel):
    """Aksi massal tabel Configured (PRD 3.4.5): satu job per ONU, bukan satu job gabungan."""

    # Panjang per item sama dengan SerialPath dan kolom
    # serial_number String(50) (putaran 169): batas 32 lama membuat
    # ONU berserial 33-50 karakter (baris lama) bisa diaksi satuan
    # tetapi ditolak bulk 422. Serial raksasa tetap tidak pernah
    # cocok baris mana pun dan hanya membebani query per item.
    # BatchSerial yang sama dengan batch histori trafik (putaran
    # 193): item kosong/spasi saja sebelumnya lolos skema lalu
    # menjawab 202 berisi galat per item "ONU  tidak ditemukan",
    # menyamarkan kesalahan bentuk permintaan sebagai kegagalan
    # per ONU; kini 422 di pintu masuk seperti batch histori.
    serials: list[BatchSerial] = Field(min_length=1, max_length=200)
    action: Literal[BULK_ACTIONS]  # type: ignore[valid-type]
    enabled: StrictBoolOpt = None          # untuk set_state
    download_speed_profile_id: IdInt | None = None  # untuk apply_speed_profile
    upload_speed_profile_id: IdInt | None = None    # untuk apply_speed_profile
    vlan_id: IdInt | None = None           # untuk set_onu_vlan
    # Alasan hapus massal, sama seperti hapus satuan (payload delete_onu
    # divalidasi _validate_job_payload): tanpa field ini bulk delete
    # tidak pernah bisa membawa alasan, dan klien yang mengirimnya
    # ditolak extra=forbid.
    reason: str | None = Field(None, max_length=50)    # untuk delete_onu
    details: str | None = Field(None, max_length=500)  # untuk delete_onu
    # Aksi massal destruktif (delete/reboot/set_state nonaktif)
    # wajib konfirmasi server, bukan hanya dialog UI (pola
    # RebootOnusBody putaran 265, diperluas putaran 274).
    confirm: StrictBool = False

    @model_validator(mode="after")
    def _reject_irrelevant_fields(self):
        # Field aksi lain yang TERISI sebelumnya dibuang diam-diam
        # dari payload job (router hanya meneruskan field bukan
        # None): set_state + reason menjawab 202 seolah alasan
        # tercatat, reboot_onu + vlan_id seolah VLAN ikut berubah.
        # Tolak 422 dengan nama field-nya. Null eksplisit tetap sah
        # (bukan field terisi), jadi klien yang selalu mengirim
        # seluruh field sebagai null tidak berubah perilaku.
        relevant = {
            "set_state": {"enabled"},
            "apply_speed_profile": {
                "download_speed_profile_id", "upload_speed_profile_id"},
            "set_onu_vlan": {"vlan_id"},
            "delete_onu": {"reason", "details"},
        }.get(self.action, set())
        filled = {
            name for name in (
                "enabled", "download_speed_profile_id",
                "upload_speed_profile_id", "vlan_id", "reason", "details")
            if getattr(self, name) is not None}
        foreign = sorted(filled - relevant)
        if foreign:
            raise ValueError(
                f"Field is not relevant for action {self.action}: "
                f"{', '.join(foreign)}")
        return self

class BulkActionItem(BaseModel):
    serial_number: str
    job_id: int | None
    error: str | None

class BulkActionResult(BaseModel):
    """Per-serial, supaya UI bisa menunjukkan ONU mana yang gagal tanpa menebak."""

    items: list[BulkActionItem]
    queued: int
    failed: int

class BulkStateSummaryBody(RequestModel):
    """Pilihan massal yang ringkasan admin_state-nya diminta (putaran 300).

    Batas item yang sama dengan BulkActionBody: ringkasan hanya
    bermakna untuk pilihan yang benar-benar bisa diaksi massal."""

    serials: list[BatchSerial] = Field(min_length=1, max_length=200)

class BulkStateSummary(BaseModel):
    """Hitungan admin_state hidup pilihan massal dalam scope pemanggil.

    missing menyatukan tidak-ada/terhapus/di-luar-scope supaya
    keberadaan baris tenant lain tidak bocor; unknown adalah
    admin_state belum terbaca (NULL), bukan enabled karangan."""

    total: int
    enabled: int
    disabled: int
    unknown: int
    ambiguous: int
    missing: int
    all_disabled: bool

class SignalPoint(BaseModel):
    sampled_at: datetime
    rx_power_dbm: float | None
    tx_power_dbm: FiniteFloat
    olt_rx_power_dbm: float | None
    status: str
    source: str | None = None
    # Jumlah sampel mentah di titik ini: 1 untuk rentang 24h (mentah),
    # lebih untuk titik hasil bucket 7d/30d.
    sample_count: int = 1

    model_config = {"from_attributes": True}

    # Baris histori lama bisa menyimpan artefak Rx >= 0 (belum terukur);
    # API menyajikannya sebagai tanpa bacaan supaya grafik jujur.
    @field_validator("rx_power_dbm", "olt_rx_power_dbm", mode="before")
    @classmethod
    def _rx_sah(cls, v: float | None) -> float | None:
        return valid_rx_dbm(v)

    @field_validator("tx_power_dbm", mode="before")
    @classmethod
    def _tx_sah(cls, v):
        return valid_tx_dbm(v)

    _v_status = field_validator("status", mode="before")(_canonical_onu_status)

class OnuLog(BaseModel):
    id: int
    created_at: datetime
    username: str | None
    action: str
    success: bool
    job_id: int | None
    # Daftar log per ONU ramping: raw_* selalu None, has_raw menandai
    # ada transkrip perangkat; teks utuh diambil per id lewat
    # GET /api/logs/{id} (id yang sama).
    raw_command: str | None
    raw_output: str | None
    has_raw: bool = False
    raw_truncated: bool = False


class PendingCount(BaseModel):
    """Hitungan pending untuk badge: satu angka tanpa daftar baris."""

    count: int


class VlanOut(BaseModel):
    id: int
    olt_id: int | None
    vlan_id: int
    name: str
    type: str
    description: str | None
    gemport: int | None = None
    tag_action: str = "tag"
    user_vlan: int | None = None
    # {"<nama port uplink>": "tagged"|"untagged"} — tab VLANs Detail OLT (PRD 3.4.7).
    uplink_ports: dict[str, str] = {}
    is_active: bool = True
    # Keadaan push ke perangkat untuk baris milik OLT: "active" sudah
    # terpasang, "pending" job create_vlan masih berjalan, "failed" push
    # gagal dan bisa dipush ulang lewat POST /api/vlans/{id}/push.
    # VLAN global selalu "active" (tidak ada push).
    push_state: str = "active"
    # Jalan keluar uplink terbukti untuk OLT tujuan daftar ini
    # (putusan require_vlan_egress: global, uplink_ports terisi,
    # atau terbukti dipakai ONU aktif lain di OLT itu). Dropdown
    # Authorize menggerbangi VLAN tanpa egress dari field ini
    # alih-alih menerima 422 sesudah submit (putaran 283).
    # Default False = belum terbukti; nilai sebenarnya selalu
    # diisi vlan_service._vlan_out.
    has_egress: bool = False

    # Nama kanonis domain tulis VlanCreate/VlanUpdate (putaran
    # 554): strip maks 100 tanpa kontrol; warisan di luar domain
    # tampil apa adanya supaya baris tidak hilang dari daftar.
    _v_name = field_validator("name", mode="before")(
        required_text_out(100))

    model_config = {"from_attributes": True}

class SpeedProfileOut(BaseModel):
    id: int
    name: str
    direction: str  # toleran nilai enum asing (304 B3)
    speed_kbps: int
    olt_id: int | None
    device_profile_id: str | None

    model_config = {"from_attributes": True}
