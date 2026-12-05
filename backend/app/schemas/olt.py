from datetime import datetime
from ipaddress import IPv4Address
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.base import IdInt, PatchModel, RequestModel
from app.schemas.master_data import (
    clean_community,
    clean_name,
    clean_optional_community,
)


class OltCreate(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    host: IPv4Address
    # vendor adalah ENUM Postgres (zte|cdata): nilai di luar itu sebelumnya
    # lolos skema lalu meledak DataError 500 di flush. model String(50) di
    # DB. Kombinasi vendor/model tanpa driver ditolak 501 di service.
    vendor: str = Field("zte", pattern="^(zte|cdata)$")
    model: str = Field("C320", min_length=1, max_length=50)
    cli_protocol: str = Field("ssh", pattern="^(ssh|telnet)$")
    cli_port: int = Field(22, ge=1, le=65535)
    cli_username: str = Field(min_length=1, max_length=100)
    cli_password: str = Field(min_length=1, max_length=1024)
    cli_enable_password: str | None = Field(None, max_length=1024)
    snmp_community: str = Field(min_length=1, max_length=255)
    snmp_community_rw: str | None = Field(None, max_length=255)
    snmp_port: int = Field(161, ge=1, le=65535)
    snmp_version: str = Field("2c", pattern="^(1|2c)$")
    # Jumlah port PON bukan isian operator: aplikasi memindai port
    # dari perangkat dan menulis hitungannya (keputusan pemilik
    # 2026-12-05). Field dipertahankan supaya klien lama yang masih
    # mengirimnya tidak ditolak extra=forbid; nilainya diabaikan
    # service dan mulai dari 0 sampai scan pertama.
    pon_port_count: int = Field(0, ge=0, le=256)
    max_onu_per_port: int = Field(128, ge=1, le=256)
    location: str | None = Field(None, max_length=255)
    owner_id: IdInt | None = None  # Superadmin only; Admin always owns what it creates (PRD 3.7)
    # Admin/Superadmin lain yang ikut diberi akses penuh ke OLT ini (tabel olt_access).
    access_user_ids: list[IdInt] | None = Field(None, max_length=200)

    _v_name = field_validator("name", "model", "cli_username")(clean_name)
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
    cli_port: int | None = Field(None, ge=1, le=65535)
    cli_username: str | None = Field(None, min_length=1, max_length=100)
    cli_password: str | None = Field(None, max_length=1024)
    cli_enable_password: str | None = Field(None, max_length=1024)
    snmp_community: str | None = Field(None, max_length=255)
    snmp_community_rw: str | None = Field(None, max_length=255)
    snmp_port: int | None = Field(None, ge=1, le=65535)
    snmp_version: str | None = Field(None, pattern="^(1|2c)$")
    # Diabaikan: jumlah port PON hasil scan aplikasi (lihat OltCreate).
    pon_port_count: int | None = Field(None, ge=0, le=256)
    max_onu_per_port: int | None = Field(None, ge=1, le=256)
    location: str | None = Field(None, max_length=255)
    is_active: bool | None = None
    owner_id: IdInt | None = None  # Superadmin only: pindah pemilik OLT (PRD 3.7 aturan 4)
    access_user_ids: list[IdInt] | None = Field(None, max_length=200)  # kirim daftar utuh = ganti seluruh daftar akses

    _v_name = field_validator("name", "model", "cli_username")(clean_name)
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
    snmp_port: int = Field(161, ge=1, le=65535)
    snmp_version: str = Field("2c", pattern="^(1|2c)$")

    _v_community = field_validator("snmp_community")(clean_community)

class OltTestResult(BaseModel):
    success: bool
    message: str

class SnmpCommunityProbeRequest(RequestModel):
    """Deteksi community SNMP dari konfigurasi perangkat lewat CLI.

    Operator membuktikan akses SSH/Telnet; community dibaca dari
    konfigurasi perangkat, bukan ditebak. Kredensial hanya dipakai
    untuk koneksi probe ini dan tidak disimpan.
    """

    host: IPv4Address
    vendor: str = Field("zte", pattern="^(zte|cdata)$")
    model: str = Field("C320", min_length=1, max_length=50)
    cli_protocol: str = Field("ssh", pattern="^(ssh|telnet)$")
    cli_port: int = Field(22, ge=1, le=65535)
    cli_username: str = Field(min_length=1, max_length=100)
    # Batas kata sandi sama dengan OltCreate (1024): kredensial yang
    # sah disimpan tidak boleh ditolak deteksi hanya karena probe
    # memakai batas lebih sempit (putaran 58).
    cli_password: str = Field(min_length=1, max_length=1024)
    cli_enable_password: str | None = Field(None, max_length=1024)
    # Dipakai menguji community hasil deteksi/pembuatan.
    snmp_port: int = Field(161, ge=1, le=65535)
    snmp_version: str = Field("2c", pattern="^(1|2c)$")

    # Sama seperti OltCreate: model/nama pengguna spasi-saja ditolak
    # 422 di pintu masuk, bukan diteruskan menjadi percobaan login
    # CLI yang gagal dengan sebab menyesatkan.
    _v_name = field_validator("model", "cli_username")(clean_name)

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
    host: IPv4Address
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

    @field_validator("cli_username", mode="before")
    @classmethod
    def _mask_cli_username(cls, v):
        return "********" if v else ""

class OltQuickSearchOut(BaseModel):
    """Baris Quick Search OLT: identitas + status saja, tanpa hitungan
    ONU (endpoint ringan per jeda ketik, E-09 putaran 40)."""

    id: int
    name: str
    host: IPv4Address
    model: str
    status: str


class OltRow(OltOut):
    """List row for OLT Management (PRD 3.4.8) + Dashboard baris 3 (PRD 3.4.2) — satu
    query/skema dipakai dua halaman, jangan buat baris OLT kedua yang terpisah."""

    owner_name: str
    access_user_ids: list[int] = []
    onu_count: int
    onu_online: int
    onu_los: int = 0
    cpu_pct: float | None = None
    ram_pct: float | None = None
    temperature_c: float | None = None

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
    tx_power_dbm: float | None = None
    temperature_c: float | None = None
    online_count: int = 0
    avg_rx_dbm: float | None = None
    max_onus: int | None = None


class PonPortUpdate(RequestModel):
    """Configure port PON. `max_onus` adalah metadata aplikasi; field
    perangkat (admin_state, range_m, rogue_detect) dijawab 501 sampai
    perintah CLI-nya terverifikasi di perangkat nyata."""

    max_onus: int | None = Field(None, ge=1, le=256)
    # Batas dipasang sekarang walau service masih menjawab 501: saat
    # CLI-nya terverifikasi nanti, validasi pintu masuk sudah ada.
    admin_state: Literal["enabled", "disabled"] | None = None
    range_m: int | None = Field(None, ge=0, le=100000)
    rogue_detect: bool | None = None


class PonZoneChange(RequestModel):
    # null = lepas zone (Tanpa zona di UI): semua ONU aktif PON ini
    # menjadi tanpa zone, kecuali yang splitter-nya ber-zone (409).
    zone_id: IdInt | None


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

    slot: int
    cfg_type: str | None = None
    real_type: str | None = None
    port_count: int | None = None
    hardware_version: str | None = None
    software_version: str | None = None
    status: str | None = None
    cpu_pct: float | None = None
    ram_pct: float | None = None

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
    # Dari stanza interface pada cadangan konfigurasi terakhir (bukan bacaan
    # live): None bila belum ada cadangan atau barisnya tidak ada.
    description: str | None = None
    mtu: int | None = None
    mode: str | None = None
    tagged_vlans: str | None = None
    untagged_vlans: str | None = None


class PortConfigRequest(RequestModel):
    """Form edit port tab Interfaces. speed/duplex diabaikan saat auto_nego=enable;
    nilai sah dicek lagi di driver (satu sumber aturan per vendor)."""

    auto_nego: str = Field(pattern="^(enable|disable)$")
    speed: str | None = Field(None, pattern="^(10|100|1000|10000)$")
    duplex: str | None = Field(None, pattern="^(full|half)$")


class OltDetail(OltOut):
    """Satu panggilan untuk seluruh halaman Detail OLT (PRD 3.4.7): identitas + kesehatan
    + PON + ringkasan ONU. Nama port uplink diambil dari pon_ports/cards yang sudah
    disinkron job sync_olt_metrics, bukan panggilan langsung ke perangkat.
    """

    owner_name: str
    access_user_ids: list[int] = []
    onu_count: int
    onu_by_status: dict[str, int]
    cpu_pct: float | None
    ram_pct: float | None
    temperature_c: float | None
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
