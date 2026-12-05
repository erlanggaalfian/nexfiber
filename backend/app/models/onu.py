from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.mixins import TimestampMixin

OnuAuthType = Enum("sn", "loid", "password", name="onu_auth_type")
OnuStatus = Enum("online", "offline", "los", "dying_gasp", "power_off", "unknown", name="onu_status")
OnuConfigState = Enum("success", "failed", "configuring", "initial", name="onu_config_state")
OnuAdminState = Enum("enabled", "disabled", name="onu_admin_state")


class Onu(TimestampMixin, Base):
    __tablename__ = "onus"
    __table_args__ = (
        # Partial unique (PRD 4.6): a serial/slot can be reused once the old row is soft-deleted.
        Index(
            "uq_onu_olt_serial",
            "olt_id",
            "serial_number",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index(
            "uq_onu_ponport_index",
            "pon_port_id",
            "onu_index",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # Satu port splitter hanya boleh dipakai satu ONU aktif: cek aplikasi
        # sudah ada di authorize/update_info, tetapi balapan persis dua request
        # bersamaan tetap bisa lolos tanpa constraint DB ini. NULL diabaikan
        # Postgres pada unique index (baris tanpa splitter/port tidak saling
        # memblokir), dan baris ter-soft-delete tidak memblokir pemakaian ulang.
        Index(
            "uq_onu_splitter_port",
            "splitter_id",
            "splitter_port",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        # Indeks baca jalur panas (audit lapisan data 2026-12-03): detail
        # ONU dicari per serial saja (unique per-OLT tidak bisa seek dari
        # serial), cek customer_id per authorize/edit, hitungan dashboard
        # per (olt, status, rx), filter rx_warn/perhatian per rx, dan
        # hitungan master per FK (zone/tipe/vlan/preset/profile) yang
        # sebelumnya memindai tabel per baris master. Semua parsial
        # deleted_at IS NULL mengikuti predikat query daftar.
        Index("ix_onus_serial_olt_active", "serial_number", "olt_id",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["id"]),
        # Anti-join pending (_pending_visible) dan fallback serial
        # berhuruf campuran membandingkan upper(serial_number): indeks
        # serial biasa tidak bisa seek untuk ekspresi itu, jadi tiap
        # baris pending memindai onus. Indeks ekspresi ini membuat
        # keduanya probe indeks (migrasi e2130a000001).
        Index("ix_onus_upper_serial_olt_active", text("upper(serial_number)"),
              "olt_id", postgresql_where=text("deleted_at IS NULL")),
        # Keunikan global customer_id adalah keputusan produk; cek aplikasi
        # saja kalah balapan dua authorize/edit bersamaan, jadi constraint
        # DB yang menegakkannya. Indeks unik ini juga melayani lookup
        # exists_customer_id, menggantikan indeks baca lama.
        Index("uq_onus_customer_id_active", "customer_id", unique=True,
              postgresql_where=text("deleted_at IS NULL AND customer_id IS NOT NULL")),
        Index("ix_onus_olt_status_rx_active", "olt_id", "status", "rx_power_dbm",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["id"]),
        Index("ix_onus_rx_active", "rx_power_dbm",
              postgresql_where=text("deleted_at IS NULL AND rx_power_dbm IS NOT NULL"),
              postgresql_include=["id"]),
        Index("ix_onus_zone_active", "zone_id",
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_type_active", "onu_type_id",
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_vlan_active", "vlan_id",
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_preset_active", "preset_id",
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_dl_profile_active", "download_speed_profile_id",
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_ul_profile_active", "upload_speed_profile_id",
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_tr069_profile_active", "tr069_profile_id",
              postgresql_where=text("deleted_at IS NULL")),
        # Putaran kinerja kedua (2026-12-03): kolom sortir/filter
        # Configured yang belum terindeks (customer_name, olt_rx,
        # last_seen, onu_type string — indeks tipe lama menutupi FK
        # onu_type_id, sedangkan filter Configured memakai kolom
        # string onu_type) dan indeks penutup untuk hitungan per PON
        # (list_pon_ports: count + online + avg rx per pon_port_id).
        Index("ix_onus_customer_name_active", "customer_name",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["id"]),
        Index("ix_onus_olt_rx_active", "olt_rx_power_dbm",
              postgresql_where=text("deleted_at IS NULL AND olt_rx_power_dbm IS NOT NULL"),
              postgresql_include=["id"]),
        # ix_onus_last_seen_active DIBUANG putaran 72 E (migrasi
        # e2130a000019): indeks itu menghalangi HOT pada sentuhan
        # last_seen_at semenit sinkron status, dan hanya melayani
        # sortir Configured last_seen yang tetap murah atas
        # himpunan terfilter tanpa indeks.
        Index("ix_onus_onu_type_str_active", "onu_type",
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_pon_status_rx_active", "pon_port_id", "status",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["rx_power_dbm"]),
        # Filter Configured state=not_configured (config_state <>
        # 'success' dalam cakupan OLT) adalah satu-satunya kolom
        # filter daftar tanpa indeks (E putaran 15, migrasi
        # e2130a000006). Parsial pada baris belum-success saja:
        # himpunan itu kecil dan indeksnya tetap mungil.
        Index("ix_onus_olt_config_state_active", "olt_id", "config_state",
              postgresql_where=text(
                  "deleted_at IS NULL AND config_state <> 'success'")),
        # Pencarian q daftar ONU adalah ILIKE '%...%' di delapan kolom
        # teks (onu_repo.search): indeks trigram GIN supaya pola
        # berawalan wildcard tidak memindai tabel penuh (migrasi
        # d1820b000002, ekstensi pg_trgm).
        Index("ix_onus_serial_trgm", "serial_number",
              postgresql_using="gin",
              postgresql_ops={"serial_number": "gin_trgm_ops"},
              postgresql_where=text("deleted_at IS NULL")),
        # Pencarian q Logs mencocokkan serial tanpa predikat
        # deleted_at (baris soft-delete tetap ikut semantik log),
        # jadi indeks trigram parsial di atas tidak sah untuknya;
        # indeks non-parsial ini khusus jalur log (e2130a000015).
        Index("ix_onus_serial_trgm_all", "serial_number",
              postgresql_using="gin",
              postgresql_ops={"serial_number": "gin_trgm_ops"}),
        Index("ix_onus_customer_name_trgm", "customer_name",
              postgresql_using="gin",
              postgresql_ops={"customer_name": "gin_trgm_ops"},
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_customer_id_trgm", "customer_id",
              postgresql_using="gin",
              postgresql_ops={"customer_id": "gin_trgm_ops"},
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_mac_trgm", "mac_address",
              postgresql_using="gin",
              postgresql_ops={"mac_address": "gin_trgm_ops"},
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_name_trgm", "name",
              postgresql_using="gin",
              postgresql_ops={"name": "gin_trgm_ops"},
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_address_trgm", "address",
              postgresql_using="gin",
              postgresql_ops={"address": "gin_trgm_ops"},
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_pppoe_username_trgm", "pppoe_username",
              postgresql_using="gin",
              postgresql_ops={"pppoe_username": "gin_trgm_ops"},
              postgresql_where=text("deleted_at IS NULL")),
        Index("ix_onus_external_id_trgm", "external_id",
              postgresql_using="gin",
              postgresql_ops={"external_id": "gin_trgm_ops"},
              postgresql_where=text("deleted_at IS NULL")),
        # Gerbang egress VLAN dan penjaga hapus VLAN mencari ONU lewat
        # service_vlan_ids @> [nomor] (migrasi e2130a000005): indeks GIN
        # jsonb_path_ops parsial dinyatakan di model supaya autogenerate
        # Alembic tidak mengusulkan drop dan skema create_all memilikinya.
        Index("ix_onus_service_vlan_ids_gin", "service_vlan_ids",
              postgresql_using="gin",
              postgresql_ops={"service_vlan_ids": "jsonb_path_ops"},
              postgresql_where=text("deleted_at IS NULL")),
    )

    olt_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=False)
    pon_port_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("pon_ports.id"), nullable=False)
    # ONU ID within PON, 1-128/256. NULL until the authorize job picks a free ID from the OLT.
    onu_index: Mapped[int | None] = mapped_column(Integer, nullable=True)

    serial_number: Mapped[str] = mapped_column(String(50), nullable=False)
    auth_type: Mapped[str] = mapped_column(OnuAuthType, nullable=False, default="sn")
    loid: Mapped[str | None] = mapped_column(String(50), nullable=True)
    auth_password_enc: Mapped[bytes | None] = mapped_column(nullable=True)

    name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # Nilai `name`/`description` perangkat TERAKHIR TERLIHAT sinkron inventaris.
    # Pembeda perubahan luar (CLI langsung) dari edit aplikasi: sinkron hanya
    # mengadopsi nilai perangkat bila berbeda dari potret ini, jadi edit kolom
    # DB lewat aplikasi tidak tertimpa selama perangkat tidak berubah, dan
    # perubahan CLI selalu masuk pada sinkron berikutnya (keputusan pemilik
    # 2026-12-03: auto-sinkron semuanya dari perangkat).
    device_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    device_description: Mapped[str | None] = mapped_column(String(512), nullable=True)
    customer_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    customer_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)

    onu_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    vendor_id: Mapped[str | None] = mapped_column(String(20), nullable=True)
    hardware_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    software_version: Mapped[str | None] = mapped_column(String(50), nullable=True)

    status: Mapped[str] = mapped_column(OnuStatus, nullable=False, default="unknown")
    config_state: Mapped[str] = mapped_column(OnuConfigState, nullable=False, default="initial")
    match_state: Mapped[str | None] = mapped_column(String(50), nullable=True)
    admin_state: Mapped[str | None] = mapped_column(OnuAdminState, nullable=True)

    rx_power_dbm: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    tx_power_dbm: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    olt_rx_power_dbm: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    temperature_c: Mapped[float | None] = mapped_column(Numeric(5, 2), nullable=True)
    voltage_v: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    bias_current_ma: Mapped[float | None] = mapped_column(Numeric(8, 2), nullable=True)
    distance_m: Mapped[int | None] = mapped_column(Integer, nullable=True)

    vlan_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("vlans.id"), nullable=True)
    # VLAN layanan NYATA di perangkat: SEMUA `service-port ... vlan N` ONU ini, urutan
    # perangkat, dedupe. `vlan_id` di atas hanya satu VLAN primer (FK master) dan terbukti
    # kehilangan VLAN kedua pada 187/247 ONU di OLT WNG. NULL = belum pernah disinkron
    # (beda dari `[]` yang berarti ONU memang tidak punya service-port) — pembeda itu
    # dipakai UI untuk tidak menampilkan daftar karangan.
    service_vlan_ids: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Indeks service-port NYATA di perangkat (nomor sesudah `service-port`),
    # urutan perangkat. service_vlan_ids membuang nomor ini, padahal
    # pengurangan attached-VLAN harus mencabut indeks nyata: service-port
    # perangkat bisa tidak kontigu (mis. 1 dan 3). NULL = belum pernah
    # disinkron dengan pencatatan indeks; pengurangan menolak jujur sampai
    # sinkron berikutnya mengisinya.
    service_port_indices: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Konfigurasi port TERAKHIR DITULIS Nexfiber (bukan hasil baca perangkat):
    # {"eth": {"1": {enabled, mode, vlan_id, allowed_vlans, dhcp}},
    #  "wifi": {"1": {enabled, mode, vlan_id, allowed_vlans, ssid, auth_mode}}}.
    # Ditulis balik hanya saat aksi eth-port/wifi-port sukses (pola sama dengan
    # attached-vlans/onu-type di onu_action_service), dihapus per port saat
    # wifi-clear dan seluruhnya saat restore-factory. Sandi WiFi TIDAK PERNAH
    # disimpan di sini. NULL = belum pernah ditulis Nexfiber (UI tetap bilang
    # "belum dibaca", bukan mengarang nilai); perangkat bisa saja diubah dari
    # luar, jadi UI wajib melabelinya "terakhir ditulis Nexfiber", bukan
    # "konfigurasi perangkat saat ini". Baca perangkat yang sesungguhnya
    # (running-config) tidak memuat baris mode/VLAN port eth/wifi di fixture
    # yang ada, jadi parser baca-live tidak bisa menggantikan penyimpanan ini
    # tanpa mengarang field yang tidak terbaca.
    port_configs: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # TODO Speed Profile pisah Download/Upload (Opsi A): 1 FK gabungan -> 2 FK per arah.
    download_speed_profile_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("speed_profiles.id"), nullable=True
    )
    upload_speed_profile_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("speed_profiles.id"), nullable=True
    )
    splitter_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("splitters.id"), nullable=True)
    # Selebar device_profile_id (64): nama profil 61 + suffix arah.
    line_profile_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    srv_profile_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Metode konfigurasi WAN: omci (CLI OLT sumber kebenaran) atau tr069
    # (GenieACS sumber kebenaran WAN; sinkron CLI tidak menimpa WAN).
    config_method: Mapped[str] = mapped_column(
        String(10), nullable=False, default="omci")
    tr069_profile_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tr069_profiles.id", ondelete="SET NULL"),
        nullable=True)
    genieacs_device_id: Mapped[str | None] = mapped_column(String(100), nullable=True)

    zone_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("zones.id"), nullable=True)
    onu_type_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("onu_types.id"), nullable=True)
    preset_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("onu_presets.id"), nullable=True)
    splitter_port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    contact: Mapped[str | None] = mapped_column(String(100), nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    onu_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    wan_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # VLAN WAN NYATA di perangkat: angka pada `flow 1 pri <p> vlan <N>` di stanza
    # `pon-onu-mng` running-config. Bukan FK master (VLAN perangkat belum tentu terdaftar)
    # dan bukan turunan `service_vlan_ids` (daftar itu memuat juga VLAN mgmt/VoIP).
    # NULL = perangkat tidak melaporkan baris itu.
    wan_vlan: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pppoe_username: Mapped[str | None] = mapped_column(String(100), nullable=True)
    pppoe_password_enc: Mapped[bytes | None] = mapped_column(nullable=True)
    mgmt_ip_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # Akses Remote WAN (security-mgmt ingress-type wan): True = web/telnet
    # ONU terbuka dari internet luar. Diadopsi dari perangkat saat sinkron.
    wan_remote_access: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false")
    latitude: Mapped[float | None] = mapped_column(Numeric(9, 6), nullable=True)
    longitude: Mapped[float | None] = mapped_column(Numeric(9, 6), nullable=True)

    mac_address: Mapped[str | None] = mapped_column(String(17), nullable=True)
    # IP management: HANYA `Current IP address` host di VLAN bertanda `type ==
    # "management"` (aturan keras; sumber chip "Mgmt IP").
    ip_address: Mapped[str | None] = mapped_column(INET, nullable=True)
    # IP WAN: `Current IP address` host di VLAN NON-management (sumber chip "Setup
    # WAN"). Kolom terpisah — tidak pernah diturunkan dari `ip_address` atau
    # sebaliknya; NULL = tidak ada host non-management yang bisa dipasangkan.
    wan_ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)

    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_down_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_down_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    registered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    registered_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OnuTrafficHistory(Base):
    """Sampel counter octet per ONU + laju bps yang sudah dihitung saat sampling.

    bps dihitung di backend (bukan di frontend) karena hanya backend yang tahu sampel
    sebelumnya; kalau counter wrap/reset atau OLT tak terjangkau, bps-nya NULL — tidak
    pernah 0 palsu. Counter mentah tetap disimpan supaya laju bisa dihitung ulang kalau
    rumusnya diperbaiki.
    """

    __tablename__ = "onu_traffic_history"
    __table_args__ = (
        # INCLUDE bps: histori per-ONU (mentah 24h dan bucket) hanya
        # membaca sampled_at + bps; tanpa INCLUDE baris satu ONU yang
        # tersebar satu per blok memaksa kunjungan heap acak per baris
        # (terukur 509 ms untuk 30 hari, audit E putaran ketujuh).
        Index("ix_onu_traffic_onu_sampled_v2", "onu_id", "sampled_at",
              postgresql_include=["in_bps", "out_bps"]),
        # Agregat Graph Data tanpa filter ONU dan purge retensi memfilter
        # sampled_at saja; indeks (onu_id, sampled_at) tidak bisa seek
        # untuk itu. INCLUDE membuat agregat rata-rata bps index-only.
        Index("ix_onu_traffic_sampled_onu", "sampled_at", "onu_id",
              postgresql_include=["in_bps", "out_bps"]),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    onu_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("onus.id"), nullable=False)
    # Relatif ONU (schemas/onu_traffic.py): in = masuk ke ONU = download pelanggan.
    in_octets: Mapped[int] = mapped_column(Numeric(20, 0), nullable=False)
    out_octets: Mapped[int] = mapped_column(Numeric(20, 0), nullable=False)
    in_bps: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    out_bps: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OnuGraphRollup(Base):
    """Agregat per 30 menit dari dua tabel histori, untuk seri Graph Data.

    Seri 1m mengagregasi 30 hari sampel mentah (2,1 jt baris trafik pada
    248 ONU) setiap halaman dibuka — terukur 1797 ms di produksi
    2026-12-03, dan seri 1d bucket 30 menit membaca sekitar 600 ribu
    baris mentah per panggilan pada armada TGR (341 ms, putaran 63).
    Rollup ini menyimpan jumlah + hitungan per (ONU, jenis, bucket
    30 menit) sehingga seri semua rentang membaca baris rollup, bukan
    jutaan baris mentah. Isinya murni turunan: bisa dihitung ulang kapan
    pun dari tabel histori (graph_data_service.recompute_rollup), dan
    penghapusan histori mentah selalu diikuti hitung ulang jendela yang
    sama supaya rollup tidak pernah menampilkan data yang sudah dihapus.

    sum_a/n_a dan sum_b/n_b: traffic = (in_bps, out_bps), signal =
    (rx sah, olt_rx sah). Baris ada untuk setiap bucket yang punya sampel
    mentah, termasuk bucket yang semua nilainya NULL (n=0) — keberadaan
    baris itulah penanda cakupan ONU pada bucket. Bucket tanpa sampel
    tidak punya baris: celah data tampil sebagai celah. Kolom hour_start
    menyimpan awal bucket 30 menit (nama lama dari granularitas per jam
    sebelum putaran 66, dipertahankan tanpa migrasi).
    """

    __tablename__ = "onu_graph_rollup"
    __table_args__ = (
        Index("uq_onu_graph_rollup_onu_kind_hour", "onu_id", "kind", "hour_start",
              unique=True),
        Index("ix_onu_graph_rollup_kind_hour_onu", "kind", "hour_start", "onu_id",
              postgresql_include=["sum_a", "n_a", "sum_b", "n_b"]),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    onu_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("onus.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # "traffic" | "signal"
    hour_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sum_a: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    n_a: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sum_b: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    n_b: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class OnuSignalHistory(Base):
    """Separate from onus so the main row isn't UPDATEd thousands of times/day (PRD 4.6)."""

    __tablename__ = "onu_signal_history"
    __table_args__ = (
        # INCLUDE seluruh kolom yang dibaca agregasi per-ONU (bucket
        # membaca rx/tx/olt_rx/status/source + count()): index-only,
        # bukan kunjungan heap acak per baris (terukur 404 ms untuk
        # 30 hari sebelum INCLUDE, audit E putaran ketujuh).
        Index("ix_onu_signal_onu_sampled_v2", "onu_id", "sampled_at",
              postgresql_include=["rx_power_dbm", "tx_power_dbm",
                                  "olt_rx_power_dbm", "status", "source"]),
        # Sama seperti histori trafik: agregat sinyal per rentang waktu
        # dan purge retensi memfilter sampled_at saja. source ikut
        # di-INCLUDE karena ekspresi nilai seri armada mengecualikan
        # salinan status_change lewat kolom itu.
        Index("ix_onu_signal_sampled_onu_v2", "sampled_at", "onu_id",
              postgresql_include=["rx_power_dbm", "olt_rx_power_dbm", "source"]),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    onu_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("onus.id"), nullable=False)
    rx_power_dbm: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    tx_power_dbm: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    olt_rx_power_dbm: Mapped[float | None] = mapped_column(Numeric(6, 2), nullable=True)
    status: Mapped[str] = mapped_column(OnuStatus, nullable=False)
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Asal baris: "status_change" (poll status 1 menit / absent) atau "optical"
    # (poll optik 15 menit). None = baris lama, sumber tidak diketahui (tidak ditebak).
    source: Mapped[str | None] = mapped_column(String(32), nullable=True)
