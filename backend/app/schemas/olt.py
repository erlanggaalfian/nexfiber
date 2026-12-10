from datetime import datetime
from ipaddress import IPv4Address
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.core.ipv4 import StaticIpv4Error, normalize_ipv4
from app.schemas.base import FiniteFloat, IdInt, PatchModel, RequestModel, StrictBool, StrictBoolOpt, StrictInt
from app.schemas.master_data import (
    clean_community,
    clean_name,
    clean_optional_community,
)


def _olt_host(value):
    """Host OLT wajib alamat host IPv4 unicast yang sah (putaran 175).

    IPv4Address polos menerima 0.0.0.0/multicast/reserved: OLT
    tersimpan menunjuk alamat yang tidak pernah menjadi device,
    dan uji koneksi ke 0.0.0.0 menyambung ke localhost server
    sendiri. Satu definisi core.ipv4 dengan trio statis (loopback
    tetap sah untuk lab); gerbang service memakai definisi yang
    sama lewat _validate_olt_conn_values.
    """
    if value is None:
        return value
    try:
        return IPv4Address(normalize_ipv4(str(value), "Host OLT"))
    except StaticIpv4Error as exc:
        raise ValueError(str(exc)) from exc


def _cli_username(value):
    """Username CLI adalah token tanpa spasi (putaran 175).

    clean_name hanya membuang spasi tepi: "ad min" tersimpan lalu
    setiap login CLI gagal dengan sebab autentikasi menyesatkan.
    Spasi di tengah ditolak di pintu masuk seperti token CLI lain.
    """
    cleaned = clean_name(value)
    if cleaned is not None and any(c.isspace() for c in cleaned):
        raise ValueError("CLI username must not contain spaces")
    return cleaned


class OltCreate(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    host: IPv4Address
    # vendor adalah ENUM Postgres (zte|cdata): nilai di luar itu sebelumnya
    # lolos skema lalu meledak DataError 500 di flush. model String(50) di
    # DB. Kombinasi vendor/model tanpa driver ditolak 501 di service.
    vendor: str = Field("zte", pattern="^(zte|cdata)$")
    model: str = Field("C320", min_length=1, max_length=50)
    cli_protocol: str = Field("ssh", pattern="^(ssh|telnet)$")
    cli_port: StrictInt = Field(22, ge=1, le=65535)
    cli_username: str = Field(min_length=1, max_length=100)
    cli_password: str = Field(min_length=1, max_length=1024)
    cli_enable_password: str | None = Field(None, max_length=1024)
    snmp_community: str = Field(min_length=1, max_length=255)
    snmp_community_rw: str | None = Field(None, max_length=255)
    snmp_port: StrictInt = Field(161, ge=1, le=65535)
    snmp_version: str = Field("2c", pattern="^(1|2c)$")
    # Jumlah port PON bukan isian operator: aplikasi memindai port
    # dari perangkat dan menulis hitungannya (keputusan pemilik
    # 2026-12-05). Field dipertahankan supaya klien lama yang masih
    # mengirimnya tidak ditolak extra=forbid; nilainya diabaikan
    # service dan mulai dari 0 sampai scan pertama.
    pon_port_count: StrictInt = Field(0, ge=0, le=256)
    max_onu_per_port: StrictInt = Field(128, ge=1, le=256)
    location: str | None = Field(None, max_length=255)
    owner_id: IdInt | None = None  # Superadmin only; Admin always owns what it creates (PRD 3.7)
    # Admin/Superadmin lain yang ikut diberi akses penuh ke OLT ini (tabel olt_access).
    access_user_ids: list[IdInt] | None = Field(None, max_length=200)

    _v_name = field_validator("name", "model")(clean_name)
    _v_cli_username = field_validator("cli_username")(_cli_username)
    _v_host = field_validator("host")(_olt_host)
    _v_community = field_validator("snmp_community")(clean_community)
    _v_community_rw = field_validator("snmp_community_rw")(clean_optional_community)

class OltUpdate(PatchModel):
    """Omitted fields stay unchanged; secrets are only overwritten when sent non-empty
    (blank password field in the form = keep the stored credential, PRD 3.4.8)."""

    # location dan snmp_community_rw kolom nullable; owner_id,
    # access_user_ids, dan rahasia mempertahankan semantik "null =
    # pertahankan nilai tersimpan" yang sudah diterapkan service.
    CLEARABLE = frozenset({
        "location", "snmp_community_rw", "owner_id", "access_user_ids",
        "cli_password", "cli_enable_password", "snmp_community",
    })

    name: str | None = Field(None, min_length=1, max_length=100)
    host: IPv4Address | None = None
    # Vendor/model menentukan driver per model (putaran 61-64):
    # OLT yang salah pilih model saat buat (C320 padahal C300)
    # berjalan dengan hook firmware model lain dan sebelumnya
    # tidak bisa dikoreksi tanpa hapus-buat ulang. Pasangan
    # efektif divalidasi service seperti create (kanonisasi +
    # 501 bila tanpa driver) sebelum tulis apa pun.
    vendor: str | None = Field(None, pattern="^(zte|cdata)$")
    model: str | None = Field(None, min_length=1, max_length=50)
    cli_protocol: str | None = Field(None, pattern="^(ssh|telnet)$")
    cli_port: StrictInt | None = Field(None, ge=1, le=65535)
    cli_username: str | None = Field(None, min_length=1, max_length=100)
    cli_password: str | None = Field(None, max_length=1024)
    cli_enable_password: str | None = Field(None, max_length=1024)
    snmp_community: str | None = Field(None, max_length=255)
    snmp_community_rw: str | None = Field(None, max_length=255)
    snmp_port: StrictInt | None = Field(None, ge=1, le=65535)
    snmp_version: str | None = Field(None, pattern="^(1|2c)$")
    # Diabaikan: jumlah port PON hasil scan aplikasi (lihat OltCreate).
    pon_port_count: StrictInt | None = Field(None, ge=0, le=256)
    max_onu_per_port: StrictInt | None = Field(None, ge=1, le=256)
    location: str | None = Field(None, max_length=255)
    is_active: StrictBoolOpt = None
    owner_id: IdInt | None = None  # Superadmin only: pindah pemilik OLT (PRD 3.7 aturan 4)
    access_user_ids: list[IdInt] | None = Field(None, max_length=200)  # kirim daftar utuh = ganti seluruh daftar akses

    _v_name = field_validator("name", "model")(clean_name)
    _v_cli_username = field_validator("cli_username")(_cli_username)
    _v_host = field_validator("host")(_olt_host)
    # PATCH: community wajib tetap wajib berisi sesudah strip;
    # kosong eksplisit pada field ini berarti pertahankan tersimpan
    # (disaring service), jadi validator opsional dipakai supaya
    # "" tidak ditolak sebelum service melihatnya.
    _v_community = field_validator("snmp_community", "snmp_community_rw")(
        clean_optional_community)

class OltTestRequest(RequestModel):
    """Cek koneksi sebelum simpan (PRD 3.4.8). Tanpa id: pakai nilai di form."""

    host: IPv4Address
    snmp_community: str = Field(min_length=1, max_length=255)
    snmp_port: StrictInt = Field(161, ge=1, le=65535)
    snmp_version: str = Field("2c", pattern="^(1|2c)$")
    # Opsional (putaran 181): bila vendor/model form dikirim,
    # pasangan tanpa driver dijawab 501 sebelum walk SNMP, bukan
    # "subtree ZTE kosong" yang menyesatkan untuk vendor lain.
    # Tanpa keduanya perilaku lama persis (uji subtree ZTE).
    vendor: str | None = Field(None, pattern="^(zte|cdata)$")
    model: str | None = Field(None, min_length=1, max_length=50)

    _v_host = field_validator("host")(_olt_host)
    _v_community = field_validator("snmp_community")(clean_community)

class OltTestResult(BaseModel):
    success: bool
    message: str

class SnmpCommunityProbeRequest(RequestModel):
    """Deteksi community SNMP dari konfigurasi device lewat CLI.

    Operator membuktikan akses SSH/Telnet; community dibaca dari
    konfigurasi device, bukan ditebak. Kredensial hanya dipakai
    untuk koneksi probe ini dan tidak disimpan.
    """

    host: IPv4Address
    vendor: str = Field("zte", pattern="^(zte|cdata)$")
    model: str = Field("C320", min_length=1, max_length=50)
    cli_protocol: str = Field("ssh", pattern="^(ssh|telnet)$")
    cli_port: StrictInt = Field(22, ge=1, le=65535)
    cli_username: str = Field(min_length=1, max_length=100)
    # Batas kata sandi sama dengan OltCreate (1024): kredensial yang
    # sah disimpan tidak boleh ditolak deteksi hanya karena probe
    # memakai batas lebih sempit (putaran 58).
    cli_password: str = Field(min_length=1, max_length=1024)
    cli_enable_password: str | None = Field(None, max_length=1024)
    # Dipakai menguji community hasil deteksi/pembuatan.
    snmp_port: StrictInt = Field(161, ge=1, le=65535)
    snmp_version: str = Field("2c", pattern="^(1|2c)$")

    # Sama seperti OltCreate: model/nama pengguna spasi-saja ditolak
    # 422 di pintu masuk, bukan diteruskan menjadi percobaan login
    # CLI yang gagal dengan sebab menyesatkan.
    _v_name = field_validator("model")(clean_name)
    _v_cli_username = field_validator("cli_username")(_cli_username)
    _v_host = field_validator("host")(_olt_host)

class SnmpCommunityProbeResult(BaseModel):
    community: str
    community_rw: str | None = None
    # True bila community belum ada di perangkat dan baru dibuat
    # otomatis; verified True bila SNMP menjawab sysDescr dengan
    # community itu dan view-nya mencakup subtree ZTE (walk nama
    # papan), bukan hanya MIB-2.
    created: bool = False
    verified: bool = True
    # Uji baca yang sama dengan community tulis: True = community
    # tulis sah dan view mencakup ZTE (izin SET tidak dibuktikan,
    # tidak ada penulisan uji ke perangkat); False = community
    # tulis ada tetapi belum terbukti menjawab; None = tidak ada
    # community tulis terpisah.
    verified_rw: bool | None = None

class OltOut(BaseModel):
    """Never exposes credentials, encrypted or not.

    cli_username adalah separuh kredensial CLI (pasangannya host dan port
    ikut terkirim), jadi nilainya dimasker untuk semua peran selaras jalur
    settings (cli_username_masked, temuan S6). Form edit yang menerima
    nilai masker ini tidak boleh menimpanya ke DB: update_olt dan
    update_olt_settings memperlakukan "********" sebagai tidak berubah."""

    id: int
    name: str
    # Respons memakai teks, bukan IPv4Address (putaran 115): kolom
    # olts.host bertipe INET menerima IPv6 warisan/manual, dan
    # IPv4Address di skema respons membuat satu baris seperti itu
    # menggagalkan seluruh daftar/detail OLT. Jalur tulis tetap
    # mewajibkan IPv4 (OltCreate/OltUpdate/gerbang service).
    host: str
    vendor: str
    model: str
    firmware_version: str | None
    cli_protocol: str
    cli_port: int
    cli_username: str
    snmp_port: int
    snmp_version: str = "2c"
    pon_port_count: int
    max_onu_per_port: int
    location: str | None
    status: str
    last_sync_at: datetime | None
    health_cli_at: datetime | None = None
    health_snmp_at: datetime | None = None
    last_error: str | None
    is_active: bool
    owner_id: int

    model_config = {"from_attributes": True}

    @field_validator("host", mode="before")
    @classmethod
    def _host_text(cls, v):
        return str(v)

    @field_validator("cli_username", mode="before")
    @classmethod
    def _mask_cli_username(cls, v):
        return "********" if v else ""

    @field_validator("last_error", mode="before")
    @classmethod
    def _redact_last_error(cls, v):
        # last_error ditulis teredaksi sejak putaran 124; baris
        # warisan sebelum itu bisa memuat potongan teks perangkat
        # berrahasia. Redaksi jalur baca yang sama dengan
        # raw_command/raw_output pada redact_job menutupnya untuk
        # semua pembaca tanpa mengubah baris tersimpan.
        if not isinstance(v, str) or not v:
            return v
        from app.drivers.errors import redact_secrets

        return redact_secrets(v)

class OltQuickSearchOut(BaseModel):
    """Baris Quick Search OLT: identitas + status saja, tanpa hitungan
    ONU (endpoint ringan per jeda ketik, E-09 putaran 40)."""

    id: int
    name: str
    # Teks seperti OltOut: host IPv6 warisan tidak boleh
    # menggagalkan Quick Search (putaran 115).
    host: str
    model: str
    status: str

    @field_validator("host", mode="before")
    @classmethod
    def _host_text(cls, v):
        return str(v)


class OltRow(OltOut):
    """List row for OLT Management (PRD 3.4.8) + Dashboard baris 3 (PRD 3.4.2) — satu
    query/skema dipakai dua halaman, jangan buat baris OLT kedua yang terpisah."""

    owner_name: str
    access_user_ids: list[int] = []
    onu_count: int
    onu_online: int
    onu_los: int = 0
    cpu_pct: FiniteFloat = None
    ram_pct: FiniteFloat = None
    temperature_c: FiniteFloat = None

class PonPortOut(BaseModel):
    id: int
    slot: int
    port: int
    ifindex: int | None
    oper_state: str | None
    onu_count: int
    capacity: int
    last_sync_at: datetime | None
    # Pengayaan prototipe 2026-12-02: semua dari data sinkron dan hitungan DB.
    description: str | None = None
    admin_state: str | None = None
    tx_power_dbm: FiniteFloat = None
    temperature_c: FiniteFloat = None
    online_count: int = 0
    avg_rx_dbm: FiniteFloat = None
    max_onus: int | None = None


class PonPortUpdate(RequestModel):
    """Configure port PON. `max_onus` adalah metadata aplikasi; field
    device (admin_state, range_m, rogue_detect) dijawab 501 sampai
    perintah CLI-nya terverifikasi di device nyata."""

    max_onus: StrictInt | None = Field(None, ge=1, le=256)
    # Batas dipasang sekarang walau service masih menjawab 501: saat
    # CLI-nya terverifikasi nanti, validasi pintu masuk sudah ada.
    admin_state: Literal["enabled", "disabled"] | None = None
    range_m: StrictInt | None = Field(None, ge=0, le=100000)
    rogue_detect: StrictBoolOpt = None


class PonAdminChange(RequestModel):
    """Aktif/nonaktif admin port PON (job pon_port_admin)."""

    enabled: StrictBool
    # Shutdown PON memutus seluruh ONU di port itu: konfirmasi
    # server wajib untuk enabled=false (putaran 274), sama
    # seperti reboot massal PON yang sudah wajib confirm.
    confirm: StrictBool = False


class PonZoneChange(RequestModel):
    # null = lepas zone (Tanpa zona di UI): semua ONU aktif PON ini
    # menjadi tanpa zone, kecuali yang splitter-nya ber-zone (409).
    zone_id: IdInt | None


class RebootOnusBody(RequestModel):
    # Reboot massal menulis ke banyak perangkat sekaligus:
    # konfirmasi server wajib, bukan hanya dialog UI
    # (putaran 265).
    confirm: StrictBool = False


class PonBulkResult(BaseModel):
    affected: int
    job_ids: list[int] = []
    # Kontrak toast frontend: reboot membaca queued/skipped, pindah
    # zone membaca updated_onus. affected dipertahankan untuk klien lama.
    queued: int = 0
    skipped: int = 0
    updated_onus: int = 0

class OltCardOut(BaseModel):
    """Satu baris olts.cards (JSONB). Bentuknya mengikuti drivers.types.OltCard."""

    # Int ketat berbingkai sama dengan parser driver (slot
    # 0..64 termasuk kartu kontrol slot 0, port per kartu
    # 0..128): koersi int longgar lama mengubah slot=true
    # menjadi slot 1 dan port_count raksasa menjadi angka
    # karangan, sehingga kartu korup lolos sanitasi
    # _cards_out dan ikut membuktikan keberadaan slot pada
    # card_reboot (putaran 274).
    slot: StrictInt = Field(ge=0, le=64)
    cfg_type: str | None = None
    real_type: str | None = None
    port_count: StrictInt | None = Field(None, ge=0, le=128)
    hardware_version: str | None = None
    software_version: str | None = None
    status: str | None = None
    cpu_pct: FiniteFloat = None
    ram_pct: FiniteFloat = None

class InterfaceOut(BaseModel):
    """Satu port uplink dibaca live (GET /api/olts/{id}/interfaces). Bentuk mengikuti
    drivers.types.InterfaceStatus."""

    name: str
    media: str | None = None
    pvid: int | None = None
    auto_nego: str | None = None
    speed: str | None = None
    duplex: str | None = None
    flow_ctrl: str | None = None
    admin_status: str | None = None
    link: str | None = None
    # Stanza interface dibaca live pada bacaan yang sama (bukan
    # cadangan konfigurasi): None bila barisnya tidak ada di stanza.
    description: str | None = None
    mtu: int | None = None
    mode: str | None = None
    tagged_vlans: str | None = None
    untagged_vlans: str | None = None
    # Kecepatan terukur saat tautan up (SNMP ifHighSpeed); untuk
    # smartgroup gabungan kecepatan anggota aktif.
    actual_speed_mbps: int | None = None
    kind: str = "physical"
    lacp_group: int | None = None
    lacp_mode: str | None = None
    members: list[str] | None = None


class InterfacesOut(BaseModel):
    """Amplop bacaan tab Uplink: baris potret terakhir + kesegarannya.

    Tab dibuka menampilkan potret bacaan device terakhir
    seketika (bacaan CLI penuh 7-60 detik); `refreshing` true
    berarti bacaan live latar belakang sedang berjalan dan
    klien mengambil ulang sampai potret berganti. `fetched_at`
    adalah cap waktu bacaan yang menghasilkan `items`, supaya
    umur data tidak pernah diklaim lebih segar dari aslinya.
    """

    items: list[InterfaceOut]
    fetched_at: datetime | None = None
    refreshing: bool = False


class PortConfigRequest(RequestModel):
    """Form edit port tab Interfaces. speed/duplex terisi bersama
    auto_nego=enable ditolak builder driver (satu sumber aturan per
    vendor), bukan diabaikan diam-diam (putaran 91)."""

    auto_nego: str = Field(pattern="^(enable|disable)$")
    speed: str | None = Field(None, pattern="^(10|100|1000|10000)$")
    duplex: str | None = Field(None, pattern="^(full|half)$")


class OltDetail(OltOut):
    """Satu panggilan untuk seluruh halaman Detail OLT (PRD 3.4.7): identitas + kesehatan
    + PON + ringkasan ONU. Nama port uplink diambil dari pon_ports/cards yang sudah
    disinkron job sync_olt_metrics, bukan panggilan langsung ke device.
    """

    owner_name: str
    access_user_ids: list[int] = []
    onu_count: int
    onu_by_status: dict[str, int]
    cpu_pct: FiniteFloat
    ram_pct: FiniteFloat
    temperature_c: FiniteFloat
    uptime_seconds: int | None
    software_version: str | None
    sys_name: str | None = None
    sys_location: str | None = None
    cards: list[OltCardOut]
    pon_ports: list[PonPortOut]
    uplink_ports: list[str]

class OltSyncStage(BaseModel):
    """Satu tahap rantai sinkron otomatis (olt_onboarding.STAGES)."""

    key: str
    label: str
    status: str  # pending | running | success | failed | skipped
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    count: int | None = None
    job_id: int | None = None

class OltSyncStatus(BaseModel):
    """GET /api/olts/{id}/sync-status: progres rantai sinkron penuh satu OLT."""

    olt_id: int
    state: str  # pending | running | success | failed
    trigger: str | None = None
    updated_at: datetime | None = None
    stages: list[OltSyncStage]

class JobAccepted(BaseModel):
    job_id: int
