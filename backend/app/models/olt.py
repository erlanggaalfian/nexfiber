from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TolerantEnum
from app.models.mixins import TimestampMixin

OltVendor = TolerantEnum("zte", "cdata", name="olt_vendor")  # MVP driver only supports zte (PRD trade-off #1)
CliProtocol = TolerantEnum("ssh", "telnet", name="olt_cli_protocol")
OltStatus = TolerantEnum("online", "offline", "unreachable", name="olt_status")

OLT_STATUS_VALUES = frozenset(OltStatus.enums)


def canonical_olt_status(status: str) -> str:
    """Status OLT di luar enum kode ini dibaca sebagai unknown.

    Cermin canonical_onu_status: hitungan dashboard dan jalur
    hitungan lama tidak boleh meneruskan kunci asing mentah
    (putaran 353 B353-1).
    """
    return status if status in OLT_STATUS_VALUES else "unknown"


class Olt(TimestampMixin, Base):
    __tablename__ = "olts"
    # Partial unique: OLT ter-soft-delete tidak lagi memblokir OLT pengganti
    # dengan host/port yang sama (baris terhapus dikecualikan dari index).
    __table_args__ = (
        Index(
            "uq_olt_host_cliport", "host", "cli_port", unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # Pencarian q daftar OLT ILIKE '%...%' pada nama/model
        # (migrasi d1820b000002).
        Index(
            "ix_olts_name_trgm", "name", postgresql_using="gin",
            postgresql_ops={"name": "gin_trgm_ops"},
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "ix_olts_model_trgm", "model", postgresql_using="gin",
            postgresql_ops={"model": "gin_trgm_ops"},
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # Kapasitas PON 1..256 di semua gerbang tulis; DB
        # menegakkannya juga (putaran 181, migrasi e2130a000033).
        CheckConstraint("max_onu_per_port BETWEEN 1 AND 256",
                        name="ck_olts_max_onu_per_port"),
        CheckConstraint("pon_port_count >= 0",
                        name="ck_olts_pon_port_count"),
        # Putaran 184 (migrasi e2130a000035): nilai yang selama
        # ini hanya dijaga gerbang tulis aplikasi ditegakkan DB
        # juga, supaya penulis masa depan/perbaikan manual tidak
        # menyimpan nilai mustahil yang lalu dibaca sebagai data
        # sah. Nilai produksi terverifikasi di dalam rentang
        # sebelum migrasi ditulis.
        CheckConstraint("snmp_version IN ('1', '2c')",
                        name="ck_olts_snmp_version"),
        # Port koneksi 1..65535 di skema + gerbang service;
        # ditegakkan DB juga (putaran 238, migrasi
        # e2130a000044): port 0/70000 dari penulis menyimpang
        # membuat OLT tak terjangkau permanen dan mengacaukan
        # pencocokan perangkat saudara per port.
        CheckConstraint("cli_port BETWEEN 1 AND 65535",
                        name="ck_olts_cli_port"),
        CheckConstraint("snmp_port BETWEEN 1 AND 65535",
                        name="ck_olts_snmp_port"),
        CheckConstraint(
            "cpu_pct IS NULL OR cpu_pct BETWEEN 0 AND 100",
            name="ck_olts_cpu_pct"),
        CheckConstraint(
            "ram_pct IS NULL OR ram_pct BETWEEN 0 AND 100",
            name="ck_olts_ram_pct"),
        CheckConstraint(
            "temperature_c IS NULL OR "
            "temperature_c BETWEEN -40 AND 150",
            name="ck_olts_temperature_c"),
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL) AND "
            "(latitude IS NULL OR "
            "(latitude BETWEEN -90 AND 90 AND "
            "longitude BETWEEN -180 AND 180))",
            name="ck_olts_latlon"),
        # Bentuk JSONB sisa putaran 241 (putaran 277):
        # pembaca (sanitasi _uplink_ports_out/_cards_out,
        # pengaturan per OLT, potret uplink) mengandaikan
        # bentuk-bentuk ini; penulis menyimpang sebelumnya
        # menyimpan bentuk korup yang disaring diam-diam
        # atau meledak di jalur baca. Pra-cek produksi
        # 2026-12-10 bersih untuk kelimanya.
        CheckConstraint(
            "jsonb_typeof(uplink_ports) = 'array' AND NOT "
            "jsonb_path_exists(uplink_ports, "
            "'$[*] ? (@.type() != \"string\")')",
            name="ck_olts_uplink_ports"),
        CheckConstraint(
            "jsonb_typeof(cards) = 'array' AND NOT "
            "jsonb_path_exists(cards, "
            "'$[*] ? (@.type() != \"object\")')",
            name="ck_olts_cards"),
        CheckConstraint(
            "jsonb_typeof(capabilities) = 'object'",
            name="ck_olts_capabilities"),
        CheckConstraint(
            "jsonb_typeof(settings) = 'object'",
            name="ck_olts_settings"),
        CheckConstraint(
            "uplink_snapshot IS NULL OR "
            "jsonb_typeof(uplink_snapshot) = 'array'",
            name="ck_olts_uplink_snapshot"),
    )

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    host: Mapped[str] = mapped_column(INET, nullable=False)
    vendor: Mapped[str] = mapped_column(OltVendor, nullable=False)
    model: Mapped[str] = mapped_column(String(50), nullable=False)
    firmware_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    cli_protocol: Mapped[str] = mapped_column(CliProtocol, nullable=False, default="ssh")
    cli_port: Mapped[int] = mapped_column(Integer, nullable=False, default=22)
    cli_username: Mapped[str] = mapped_column(String(100), nullable=False)
    cli_password_enc: Mapped[bytes] = mapped_column(nullable=False)
    cli_enable_password_enc: Mapped[bytes | None] = mapped_column(nullable=True)
    snmp_version: Mapped[str] = mapped_column(String(10), nullable=False, default="2c")
    snmp_community_enc: Mapped[bytes] = mapped_column(nullable=False)
    snmp_community_rw_enc: Mapped[bytes | None] = mapped_column(nullable=True)
    owner_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id"), nullable=False, index=True
    )
    snmp_port: Mapped[int] = mapped_column(Integer, nullable=False, default=161)
    pon_port_count: Mapped[int] = mapped_column(Integer, nullable=False)
    max_onu_per_port: Mapped[int] = mapped_column(Integer, nullable=False, default=128)
    capabilities: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    latitude: Mapped[float | None] = mapped_column(Numeric(9, 6), nullable=True)
    longitude: Mapped[float | None] = mapped_column(Numeric(9, 6), nullable=True)
    status: Mapped[str] = mapped_column(OltStatus, nullable=False, default="unreachable")
    # Kesehatan perangkat (DECISIONS "Kesehatan OLT — skema DB"): kolom langsung di olts,
    # data per-card sebagai JSONB. Diisi job sync_olt_metrics tiap 15 menit.
    cpu_pct: Mapped[float | None] = mapped_column(Numeric(5, 2), nullable=True)
    ram_pct: Mapped[float | None] = mapped_column(Numeric(5, 2), nullable=True)
    temperature_c: Mapped[float | None] = mapped_column(Numeric(5, 2), nullable=True)
    uptime_seconds: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    software_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Info sistem SNMP standar (sysName/sysLocation), ikut siklus health yang sama.
    sys_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    sys_location: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cards: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # Nama port uplink hasil scan (gei_1/5/1, ...), pilihan port di tab VLANs.
    uplink_ports: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # Potret bacaan live tab Uplink terakhir (baris InterfaceOut
    # sebagai JSON) + cap waktunya: tab dibuka menampilkan
    # potret ini seketika lalu memperbaruinya di latar belakang,
    # karena bacaan CLI penuh memakan 7-60 detik tergantung
    # kesibukan perangkat (keluhan pemilik 2026-12-08). NULL =
    # belum pernah terbaca; bacaan pertama tetap sinkron.
    # none_as_null: cermin Job.result (putaran 300); None eksplisit
    # wajib SQL NULL, bukan JSON 'null' penabrak
    # ck_olts_uplink_snapshot.
    uplink_snapshot: Mapped[list | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True)
    uplink_snapshot_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True)
    # Pengaturan per OLT (prototipe 2026-12-02): ambang sinyal, batas reject
    # authorize, NTP, IPTV, traps. Kredensial tetap kolom terenkripsi terpisah.
    settings: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # Cap waktu per sumber health: CLI (CPU/RAM/kartu/versi) dan SNMP
    # (suhu/uptime/sysName/sysLocation/uplink). NULL = sumber itu belum
    # pernah terbaca; umur health tidak boleh dihitung dari last_sync_at
    # bersama karena sumber lain bisa jauh lebih segar.
    health_cli_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    health_snmp_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Inventaris CLI penuh terakhir yang berhasil diadopsi: penentu
    # mode ringan/penuh job sync_olt_metrics (penuh bila NULL atau
    # berumur lebih dari satu jam).
    last_full_inventory_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OltAccess(Base):
    """Akses tambahan ke satu OLT untuk Admin/Superadmin lain (PRD 3.7 aturan 1 diperluas:
    `olts.owner_id` tetap pemilik utama, baris di sini hanya menambah yang boleh melihat/
    mengelola). Tabel junction murni: tanpa id/timestamp, PK gabungan."""

    __tablename__ = "olt_access"

    olt_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("olts.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class PonPort(TimestampMixin, Base):
    __tablename__ = "pon_ports"
    __table_args__ = (
        UniqueConstraint("olt_id", "slot", "port", name="uq_ponport_olt_slot_port"),
        # Target FK gabungan onus(pon_port_id, olt_id) putaran
        # 241: unik (id, olt_id) membuat pasangan PON-OLT yang
        # salah tidak bisa dirujuk ONU.
        UniqueConstraint("id", "olt_id", name="uq_ponport_id_olt"),
        CheckConstraint("max_onus IS NULL OR max_onus BETWEEN 1 AND 256",
                        name="ck_pon_ports_max_onus"),
        # Slot/port PON perangkat mulai dari 1 di semua decoder
        # (putaran 184, migrasi e2130a000035).
        CheckConstraint("slot >= 1 AND port >= 1",
                        name="ck_pon_ports_slot_port"),
        # State PON himpunan tertutup (putaran 211, migrasi
        # e2130a000041): semua penulis hanya menulis enabled/
        # disabled dan up/down (terverifikasi produksi
        # 2026-12-09), DB menegakkan supaya nilai asing dari
        # driver masa depan/suntingan manual tidak tersimpan
        # lalu tampil mentah di UI.
        CheckConstraint(
            "admin_state IS NULL OR admin_state IN ('enabled', 'disabled')",
            name="ck_pon_ports_admin_state"),
        CheckConstraint(
            "oper_state IS NULL OR oper_state IN ('up', 'down')",
            name="ck_pon_ports_oper_state"),
    )

    olt_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=False)
    slot: Mapped[int] = mapped_column(Integer, nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    ifindex: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    admin_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    oper_state: Mapped[str | None] = mapped_column(String(20), nullable=True)
    tx_power_dbm: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    rx_power_dbm: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    temperature_c: Mapped[float | None] = mapped_column(Numeric(5, 2), nullable=True)
    # Batas ONU per port yang diatur operator (prototipe 2026-12-02); None =
    # pakai olts.max_onu_per_port. Hanya metadata aplikasi untuk beban dan
    # penjagaan authorize, bukan perintah ke perangkat.
    max_onus: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # onu_count DIHAPUS pada migrasi area4-2026-10-28: tidak pernah dibaca/
    # ditulis kode mana pun — PonPortOut.onu_count diisi dari hitungan query
    # di olt_repo/olt_service, bukan dari kolom ini.
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


def pon_capacity(pon: PonPort, olt: Olt) -> int:
    """Kapasitas efektif satu PON: override operator menang atas default
    OLT. Satu sumber untuk authorize, pick index worker, move, dan
    guard penurunan kapasitas; jangan hitung ulang `pon.max_onus or
    olt.max_onu_per_port` di tempat lain."""
    return getattr(pon, "max_onus", None) or olt.max_onu_per_port


class OltConfigBackup(Base):
    __tablename__ = "olt_config_backups"
    # Backup terbaru per OLT dibaca urut taken_at desc; tanpa indeks ini
    # query memindai seluruh tabel backup (config_text besar) per OLT.
    __table_args__ = (
        Index("ix_olt_config_backups_olt_taken", "olt_id", "taken_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    olt_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=False)
    config_text: Mapped[str] = mapped_column(nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)  # sha256
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    taken_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    triggered_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
