"""Zone / ONU type / Splitter payloads (PRD 3.4.10, 3.4.11, 4.6). One module: the three
entities share validation vocabulary (ratio, koordinat) and are edited from the same pages.
"""

from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.serial import CLI_TOKEN_PATTERN, serial_out
from app.schemas.base import (
    FiniteFloat,
    IdInt,
    PatchModel,
    RequestModel,
    StrictFloat,
    StrictBool,
    StrictBoolOpt,
    StrictInt,
    check_coordinate_pair,
)

PON_TYPES = "^(gpon|epon|xgpon|xgspon)$"
CAPABILITIES = "^(bridging|bridging_routing)$"
SPLITTER_TYPES = "^(odc|odp)$"
RATIOS = ("1:2", "1:4", "1:8", "1:16", "1:32", "1:64")
RATIO_PATTERN = "^1:(2|4|8|16|32|64)$"

LAT = Field(None, ge=-90, le=90)
LON = Field(None, ge=-180, le=180)


def clean_name(value):
    """Nama master: spasi tepi dibuang, hasil kosong ditolak, karakter
    kontrol ditolak.

    min_length=1 saja meloloskan nama berisi spasi saja ("   "), yang
    sesudah strip di service menjadi nama kosong tersimpan di DB (atau
    nama spasi utuh pada tipe ONU). Nama master juga masuk token
    description device dan ekspor CSV, jadi karakter kontrol/baris
    baru tidak sah di sini."""
    if value is None:
        return value
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("must not contain control characters or newlines")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("must not be empty")
    return cleaned


def clean_onu_type_name(value):
    """Nama tipe ONU: clean_name plus tolak fragmen berakhir tanda hubung.

    Nama tipe masuk perintah CLI `onu N type <nama>`; nama berakhir "-"
    (mis. "FIBERHOME-") adalah potongan wrap keluaran device, bukan
    nama tipe utuh yang bisa dipakai perintah itu. Menolaknya di API
    menjaga katalog dari master potongan, sama seperti penjaga sinkron
    otomatis."""
    cleaned = clean_name(value)
    if cleaned is not None and cleaned.endswith("-"):
        raise ValueError("type name must not end with a hyphen (truncated name)")
    return cleaned


def clean_community(value):
    """Community SNMP wajib: spasi tepi dibuang, hasil kosong dan
    karakter kontrol ditolak (putaran 58).

    Community adalah token konfigurasi device dan nilai oktet
    SNMP yang dibandingkan persis: " public " yang tersimpan apa
    adanya membuat setiap walk SNMP gagal autentikasi tanpa sebab
    yang terlihat di formulir, dan community berisi spasi saja
    lolos min_length=1 lalu tersimpan sebagai kredensial yang tidak
    akan pernah cocok. Spasi di tengah dibiarkan: community adalah
    octet string SNMP, hanya tepinya yang tidak pernah bermakna."""
    if value is None:
        return value
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("community must not contain control characters or newlines")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("community must not be empty")
    return cleaned


def clean_optional_community(value):
    """Community SNMP opsional (rw): strip seperti clean_community,
    tetapi hasil kosong menjadi "" supaya semantik rahasia kosong
    pada PATCH (pertahankan nilai tersimpan) dan penyimpanan
    create (kosong = tidak ada) tetap berjalan apa adanya."""
    if value is None:
        return value
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("community must not contain control characters or newlines")
    return value.strip()


def clean_optional_text(value):
    """Teks opsional master (kode, ID eksternal): strip, kosong menjadi
    None supaya "" dan tidak-ada tidak jadi dua nilai berbeda."""
    if value is None:
        return value
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("must not contain control characters or newlines")
    return value.strip() or None


def required_text_out(max_len: int):
    """Validator respons teks wajib tersimpan (putaran 541).

    Bentuk kanonis jalur tulis clean_name (strip) untuk nilai
    yang sah; nilai di luar domain tulis (bukan teks, hasil
    kosong, kontrol, melebihi kolom) tampil apa adanya: teks
    wajib tidak boleh menjadi None atau dikarang dan barisnya
    tidak boleh hilang dari daftar (pola _name_out master
    putaran 532, kini satu definisi untuk skema respons).
    """

    def validate(value):
        if not isinstance(value, str):
            return value
        cleaned = value.strip()
        if not cleaned or len(cleaned) > max_len or any(
                ord(c) < 32 or ord(c) == 127 for c in cleaned):
            return value
        return cleaned

    return validate


class ZoneCreate(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    external_id: str | None = Field(None, max_length=50)
    latitude: StrictFloat | None = LAT
    longitude: StrictFloat | None = LON

    _v_name = field_validator("name")(clean_name)
    _v_external = field_validator("external_id")(clean_optional_text)

    @model_validator(mode="after")
    def _coords_paired(self):
        check_coordinate_pair(self.latitude, self.longitude)
        return self


class ZoneUpdate(PatchModel):
    # name wajib ada isinya; sisanya kolom nullable yang boleh dikosongkan.
    CLEARABLE = frozenset({"external_id", "latitude", "longitude"})

    name: str | None = Field(None, min_length=1, max_length=100)
    external_id: str | None = Field(None, max_length=50)
    latitude: StrictFloat | None = LAT
    longitude: StrictFloat | None = LON

    _v_name = field_validator("name")(clean_name)
    _v_external = field_validator("external_id")(clean_optional_text)


class ZoneOut(BaseModel):
    id: int
    owner_id: int
    name: str
    external_id: str | None
    latitude: FiniteFloat
    longitude: FiniteFloat
    splitter_count: int
    onu_count: int


class OnuTypeCreate(RequestModel):
    pon_type: str = Field("gpon", pattern=PON_TYPES)
    # Nama tipe masuk perintah `onu N type <nama>` sebagai token.
    name: str = Field(min_length=1, max_length=50, pattern=CLI_TOKEN_PATTERN)
    eth_ports: StrictInt = Field(1, ge=0, le=32)
    wifi_ssids: StrictInt = Field(0, ge=0, le=32)
    voip_ports: StrictInt = Field(0, ge=0, le=32)
    catv: StrictBool = False
    capability: str = Field("bridging", pattern=CAPABILITIES)
    allow_custom_profiles: StrictBool = False
    is_active: StrictBool = True

    _v_name = field_validator("name")(clean_onu_type_name)


class OnuTypeUpdate(PatchModel):
    # Tidak ada field yang boleh dikosongkan: semua kolom katalog NOT NULL.
    CLEARABLE = frozenset()

    pon_type: str | None = Field(None, pattern=PON_TYPES)
    name: str | None = Field(None, min_length=1, max_length=50, pattern=CLI_TOKEN_PATTERN)
    eth_ports: StrictInt | None = Field(None, ge=0, le=32)
    wifi_ssids: StrictInt | None = Field(None, ge=0, le=32)
    voip_ports: StrictInt | None = Field(None, ge=0, le=32)
    catv: StrictBoolOpt = None
    capability: str | None = Field(None, pattern=CAPABILITIES)
    allow_custom_profiles: StrictBoolOpt = None
    is_active: StrictBoolOpt = None

    _v_name = field_validator("name")(clean_onu_type_name)


class OnuTypeOut(BaseModel):
    id: int
    pon_type: str
    name: str
    eth_ports: int
    wifi_ssids: int
    voip_ports: int
    catv: bool
    capability: str
    allow_custom_profiles: bool
    is_active: bool
    onu_count: int
    # Preset yang merujuk tipe ini, ter-scope pemilik pemanggil
    # sama seperti daftar preset (putaran 284): Superadmin
    # melihat total global yang dijaga guard ganti nama/
    # nonaktif/hapus, pemanggil ter-scope hanya presetnya
    # sendiri (prinsip anti-bocor hitungan putaran 211).
    preset_count: int = 0


class SplitterCreate(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    type: str = Field("odp", pattern=SPLITTER_TYPES)
    ratio: str = Field("1:8", pattern=RATIO_PATTERN)
    zone_id: IdInt  # zone menentukan pemilik splitter (PRD 3.4.11)
    parent_id: IdInt | None = None  # ODC -> ODP
    olt_id: IdInt | None = None
    pon_port_id: IdInt | None = None
    code: str | None = Field(None, max_length=50)
    location: str | None = Field(None, max_length=255)
    latitude: StrictFloat | None = LAT
    longitude: StrictFloat | None = LON
    insertion_loss_db: StrictFloat | None = Field(None, ge=0, le=99)
    notes: str | None = Field(None, max_length=500)

    _v_name = field_validator("name")(clean_name)
    _v_code = field_validator("code")(clean_optional_text)

    @model_validator(mode="after")
    def _coords_paired(self):
        check_coordinate_pair(self.latitude, self.longitude)
        return self


class SplitterUpdate(PatchModel):
    # ratio dan zone_id tidak boleh null: ratio kosong meninggalkan
    # capacity lama yang tak konsisten, zone menentukan pemilik splitter
    # (service juga menolak zone_id null). Sisanya kolom nullable.
    CLEARABLE = frozenset({
        "parent_id", "olt_id", "pon_port_id", "code", "location",
        "latitude", "longitude", "insertion_loss_db", "notes",
    })

    name: str | None = Field(None, min_length=1, max_length=100)
    type: str | None = Field(None, pattern=SPLITTER_TYPES)
    ratio: str | None = Field(None, pattern=RATIO_PATTERN)
    zone_id: IdInt | None = None
    parent_id: IdInt | None = None
    olt_id: IdInt | None = None
    pon_port_id: IdInt | None = None
    code: str | None = Field(None, max_length=50)
    location: str | None = Field(None, max_length=255)
    latitude: StrictFloat | None = LAT
    longitude: StrictFloat | None = LON
    insertion_loss_db: StrictFloat | None = Field(None, ge=0, le=99)
    notes: str | None = Field(None, max_length=500)

    _v_name = field_validator("name")(clean_name)
    _v_code = field_validator("code")(clean_optional_text)


class SplitterOut(BaseModel):
    id: int
    name: str
    code: str | None
    type: str
    ratio: str | None
    capacity: int | None
    zone_id: int | None
    zone_name: str | None
    parent_id: int | None
    parent_name: str | None
    olt_id: int | None
    pon_port_id: int | None
    location: str | None
    latitude: FiniteFloat
    longitude: FiniteFloat
    insertion_loss_db: FiniteFloat
    notes: str | None
    onu_count: int


class SplitterOnu(BaseModel):
    id: int
    serial_number: str
    name: str | None
    customer_name: str | None
    splitter_port: int | None

    # Serial hasil join kanonis seperti OnuRow/LogRow (putaran
    # 566, pola 557/563); name/customer_name sudah dikanonisasi
    # service. Di luar domain tulis tampil apa adanya.
    _v_serial_out = field_validator("serial_number", mode="before")(
        serial_out)


class SplitterDetail(SplitterOut):
    onus: list[SplitterOnu]


# --- onu presets (PRD 3.4.4 "Gunakan preset" / 4.6 onu_presets) ---------------

class OnuPresetCreate(RequestModel):
    """Isi form Otorisasi yang disimpan ulang. `vlan` + nama profile disimpan sebagai
    nilai, bukan FK ke baris OLT tertentu — dicocokkan per OLT saat preset dipakai (PRD 4.6)."""

    name: str = Field(min_length=1, max_length=100)
    onu_type_id: IdInt
    vlan: StrictInt | None = Field(None, ge=1, le=4094)
    download_profile: str | None = Field(None, max_length=100)
    upload_profile: str | None = Field(None, max_length=100)
    onu_mode: str = Field("routing", pattern="^(routing|bridging)$")
    wan_mode: str = Field("dhcp", pattern="^(webpage|dhcp|static|pppoe)$")
    zone_id: IdInt | None = None
    splitter_id: IdInt | None = None

    _v_name = field_validator("name")(clean_name)
    _v_profiles = field_validator("download_profile", "upload_profile")(
        clean_optional_text)


class OnuPresetPatch(PatchModel):
    """PATCH parsial preset: hanya field terkirim yang berubah; validasi
    referensi berjalan terhadap keadaan akhir (lama + patch)."""

    CLEARABLE = frozenset({"vlan", "download_profile", "upload_profile",
                           "zone_id", "splitter_id"})

    name: str | None = Field(None, min_length=1, max_length=100)
    onu_type_id: IdInt | None = None
    vlan: StrictInt | None = Field(None, ge=1, le=4094)
    download_profile: str | None = Field(None, max_length=100)
    upload_profile: str | None = Field(None, max_length=100)
    onu_mode: str | None = Field(None, pattern="^(routing|bridging)$")
    wan_mode: str | None = Field(None, pattern="^(webpage|dhcp|static|pppoe)$")
    zone_id: IdInt | None = None
    splitter_id: IdInt | None = None

    _v_name = field_validator("name")(clean_name)
    _v_profiles = field_validator("download_profile", "upload_profile")(
        clean_optional_text)


class OnuPresetOut(BaseModel):
    """Bentuk respons preset: TIDAK mewarisi validator tulis
    OnuPresetCreate (putaran 115), supaya baris warisan/manual
    tidak menggagalkan seluruh daftar preset. Bentuk field sama
    persis dengan respons sebelumnya."""

    id: StrictInt
    owner_id: StrictInt
    name: str
    onu_type_id: StrictInt
    vlan: StrictInt | None
    download_profile: str | None
    upload_profile: str | None
    onu_mode: str
    wan_mode: str
    zone_id: StrictInt | None
    splitter_id: StrictInt | None
    # Jumlah ONU yang memakai preset ini; UI menonaktifkan Hapus bila > 0
    # (backend menolak hapus preset yang masih dipakai ONU).
    onu_count: StrictInt = 0

    model_config = {"from_attributes": True}
