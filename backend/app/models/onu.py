from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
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
from app.core.serial import ascii_lower_sql_text
from app.models.mixins import TimestampMixin

# Lebar kolom onus.genieacs_device_id; gerbang binding di
# tr069_service memakai konstanta ini supaya tidak menyimpang
# dari lebar kolom (putaran 304 B1).
GENIEACS_DEVICE_ID_MAX_LEN = 255

OnuAuthType = TolerantEnum("sn", "loid", "password", name="onu_auth_type")
OnuStatus = TolerantEnum("online", "offline", "los", "dying_gasp", "power_off", "unknown", name="onu_status")
OnuConfigState = TolerantEnum("success", "failed", "configuring", "initial", name="onu_config_state")
OnuAdminState = TolerantEnum("enabled", "disabled", name="onu_admin_state")

ONU_STATUS_VALUES = frozenset(OnuStatus.enums)
ONU_ADMIN_STATE_VALUES = frozenset(OnuAdminState.enums)


def canonical_admin_state(value: str | None) -> str | None:
    """Admin state di luar enum kode ini dibaca belum terbaca.

    TolerantEnum meneruskan nilai asing apa adanya (rollback kode
    sesudah deploy menambah nilai onu_admin_state). Nilai itu bukan
    enabled/disabled yang dikenal konsumen mana pun: respons
    menampilkannya sebagai None (belum terbaca, sama seperti
    ringkasan bulk menghitungnya unknown) dan filter
    admin_state=none wajib ikut menangkapnya, bukan hanya IS NULL
    (putaran 475, pola canonical_onu_status putaran 353).
    """
    return value if value in ONU_ADMIN_STATE_VALUES else None


def canonical_onu_status(status: str) -> str:
    """Status ONU di luar enum kode ini dibaca sebagai unknown.

    TolerantEnum meneruskan nilai asing apa adanya (rollback kode
    sesudah deploy menambah nilai onu_status, atau suntingan
    manual). Hitungan yang meneruskannya mentah menampilkan kunci
    status yang tidak dikenal konsumen himpunan tertutup mana pun,
    jadi jumlah kategori sah tidak lagi menjumlah ke totalnya.
    unknown adalah kategori sah enum yang sama dan perilaku
    perhatiannya identik untuk status asing. Satu definisi untuk
    dashboard, Detail OLT, dan filter Configured (putaran 353
    B353-1: bentuk lama hanya dashboard yang dikanonisasi).
    """
    return status if status in ONU_STATUS_VALUES else "unknown"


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
        # INCLUDE olt_id (putaran 413, migrasi e2130a000072):
        # indeks kolom filter Configured dan hitungan master
        # ter-scope di bawah ini semuanya dinilai bersama
        # predikat scope olt_id pemanggil (rbac.scope_olt_ids)
        # untuk Admin/User, tetapi olt_id tidak ada di indeksnya
        # sehingga tiap baris cocok membayar kunjungan heap
        # hanya untuk menilai scope. Hitungan zone ter-scope
        # putaran 408 dan tipe putaran 211 menambah predikat
        # itu ke agregat yang sebelumnya index-only; opsi tipe
        # Configured (group by lower(onu_type), putaran 302)
        # dan probe keberadaan tipe ter-scope membaca onu_type
        # aslinya juga. olt_id hanya berubah saat ONU pindah
        # OLT dan sudah kolom kunci indeks lain, jadi pelebaran
        # ini tidak menambah kehilangan HOT baru.
        Index(
            "uq_onu_ponport_index",
            "pon_port_id",
            "onu_index",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            postgresql_include=["olt_id"],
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
            postgresql_include=["olt_id"],
        ),
        # Indeks baca jalur panas (audit lapisan data 2026-12-03): detail
        # ONU dicari per serial saja (unique per-OLT tidak bisa seek dari
        # serial), cek customer_id per authorize/edit, hitungan dashboard
        # per (olt, status, rx), filter rx_warn/perhatian per rx, dan
        # hitungan master per FK (zone/tipe/vlan/preset/profile) yang
        # sebelumnya memindai tabel per baris master. Semua parsial
        # deleted_at IS NULL mengikuti predikat query daftar.
        # INCLUDE status/rx_power_dbm (putaran 249 E, migrasi
        # e2130a000049): CTE halaman Configured berjalan di indeks
        # ini (urutan serial + berhenti di LIMIT), tetapi saringan
        # status/signal/state/rx_warn menilai kolom di luar indeks
        # sehingga tiap baris kandidat membayar kunjungan heap
        # sebelum LIMIT bisa berhenti — terukur produksi
        # 2026-12-10, halaman state=down (252 cocok dari 2.604)
        # memindai 728 kandidat dengan 1.320 buffer dan 7,5 ms
        # hanya untuk CTE halamannya, dan CTE totalnya Bitmap Heap
        # Scan 1.318 blok. Dengan kedua kolom di INCLUDE, saringan
        # itu dinilai index-only pada sapuan berurutan yang sama
        # dan CTE total/attention/dashboard counts mendapat jalur
        # index-only atas indeks yang sama. status dan
        # rx_power_dbm sudah kolom kunci indeks lain
        # (ix_onus_olt_status_rx_active, ix_onus_pon_status_rx_active,
        # ix_onus_rx_active), jadi UPDATE-nya sudah non-HOT dan
        # pelebaran ini tidak menambah kehilangan HOT baru.
        Index("ix_onus_serial_olt_active", "serial_number", "olt_id",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["id", "status", "rx_power_dbm"]),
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
        # Indeks urutan sortir bawaan Configured (putaran 404,
        # migrasi e2130a000071): auth date terbaru dulu
        # (sort=-auth_date, permintaan pemilik 2026-12-12) lahir
        # tanpa indeks urutan, jadi tiap muat halaman bawaan
        # mematerialisasi + mengurutkan seluruh armada aktif
        # sebelum LIMIT bisa berhenti (terukur produksi
        # 2026-12-12: 2.601 baris aktif, 1.326 buffer, 17,2 ms
        # untuk halaman 50, berbanding 102 buffer dan 2,0 ms
        # bentuk berindeks serial). DESC NULLS LAST dinyatakan
        # eksplisit karena sapuan mundur indeks ASC menaruh NULL
        # di depan, bukan di ujung seperti yang diminta sortir;
        # id sebagai kunci kedua adalah pemecah seri ORDER BY
        # halaman. INCLUDE olt_id/status/rx_power_dbm pola
        # ix_onus_serial_olt_active (putaran 249): saringan
        # scope/status/signal/state dinilai index-only pada
        # sapuan berurutan yang sama tanpa kunjungan heap per
        # kandidat. registered_at hanya berubah saat authorize
        # atau token _authd_ perangkat, dan status/rx sudah
        # kolom indeks lain sehingga UPDATE-nya sudah non-HOT.
        Index("ix_onus_registered_at_active",
              text("registered_at DESC NULLS LAST"), "id",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["olt_id", "status", "rx_power_dbm"]),
        # Daftar id ONU per OLT TANPA saringan deleted_at
        # (putaran 138 E, migrasi e2130a000030): hitungan dan
        # ujung statistik Graph Data ter-scope menghitung histori
        # ONU terhapus juga, jadi subquery cakupannya tidak bisa
        # memakai indeks parsial deleted_at IS NULL di atas dan
        # sebelumnya memindai heap onus penuh (terukur produksi
        # 2026-12-07: 18.469 halaman, 94-154 ms untuk cakupan
        # satu OLT 254 ONU). Indeks non-parsial (olt_id, id) ini
        # menjawab daftar id itu index-only.
        # INCLUDE created_at/deleted_at (putaran 225 E, migrasi
        # e2130a000043): larik armada seri Graph Data
        # (_fleet_arrays) membaca persis dua kolom itu untuk
        # seluruh cakupan, dan heap onus yang membengkak (144 MB,
        # 18.469 halaman untuk 4.730 baris) membuat seq scan-nya
        # membaca 17.717 halaman dari disk pada tiap cache miss
        # (terukur produksi 2026-12-09: 113 ms, dan penghangat
        # seri membayarnya tiap siklus 30 detik). Dengan INCLUDE
        # kedua kolom, sapuan armada dijawab index-only dari
        # indeks ini. created_at tidak pernah berubah dan
        # deleted_at hanya berubah sekali per baris (sudah
        # non-HOT lewat indeks parsial deleted_at), jadi biaya
        # pemeliharaannya tidak bertambah berarti.
        # INCLUDE pon_port_id (putaran 325 B325-3, migrasi
        # e2130a000068): legacy_ids seri PON Graph Data membaca
        # id ONU per pon_port_id termasuk yang ter-soft-delete,
        # sehingga indeks parsial deleted_at IS NULL tidak bisa
        # melayaninya dan query itu memindai heap onus penuh;
        # dengan pon_port_id di INCLUDE indeks ini, probe
        # per-OLT (olt_id = X AND pon_port_id = Y) dijawab
        # index-only tanpa indeks baru.
        Index("ix_onus_olt_id_all", "olt_id", "id",
              postgresql_include=["created_at", "deleted_at",
                                  "pon_port_id"]),
        Index("ix_onus_rx_active", "rx_power_dbm",
              postgresql_where=text("deleted_at IS NULL AND rx_power_dbm IS NOT NULL"),
              postgresql_include=["id", "olt_id"]),
        Index("ix_onus_zone_active", "zone_id",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["olt_id"]),
        Index("ix_onus_type_active", "onu_type_id",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["olt_id"]),
        Index("ix_onus_vlan_active", "vlan_id",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["olt_id"]),
        # ix_onus_preset_active DIBUANG putaran 213 E (migrasi
        # e2130a000042): konsumennya hitungan ONU per preset
        # (daftar preset LEFT JOIN GROUP BY dan count_onus per
        # preset pada ubah/hapus preset), tetapi produksi
        # 2026-12-09 tidak punya satu pun preset dan tidak ada
        # ONU ber-preset_id: idx_scan 21 sepanjang umur
        # statistik, dan bentuk daftarnya dijawab Nested Loop
        # yang tidak pernah mengeksekusi indeks itu. Tanpa
        # indeks, hitungan per preset dijawab hash join / scan
        # atas himpunan aktif (terikat ukuran armada, terukur
        # ~14 ms bentuk scan penuh 2.610 baris) pada aksi
        # preset yang langka, sementara indeksnya dipelihara
        # tiap UPDATE non-HOT onus (~359/menit terukur
        # 2026-12-09). Hasil query tidak berubah.
        Index("ix_onus_dl_profile_active", "download_speed_profile_id",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["olt_id"]),
        Index("ix_onus_ul_profile_active", "upload_speed_profile_id",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["olt_id"]),
        Index("ix_onus_tr069_profile_active", "tr069_profile_id",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["olt_id"]),
        # Pencocokan device TR-069 cadangan IP manajemen dan cek
        # pemegang IP manajemen statis mencari per ip_address
        # (putaran 93 E, migrasi e2130a000023): tanpa indeks ini
        # cabang IP pada OR _match_devices tidak bisa digabung
        # BitmapOr dengan cabang serial dan memaksa pemindaian
        # penuh. Parsial pada baris ber-IP saja.
        Index("ix_onus_ip_active", "ip_address",
              postgresql_where=text(
                  "deleted_at IS NULL AND ip_address IS NOT NULL")),
        # Perbandingan host IP manajemen (putaran 661, migrasi
        # e2130a000078): ip_address INET sah ber-netmask
        # (10.0.0.5/24) dan kesamaan INET polos menilai netmask
        # juga, jadi pencocokan device TR-069, hitungan
        # ambiguitasnya, dan cek pemegang IP manajemen statis
        # menilai host(ip_address). Tanpa indeks ekspresi ini
        # ketiganya memindai onus penuh dan cabang IP
        # _match_devices kehilangan probe BitmapOr-nya.
        # Parsial pada himpunan yang sama dengan indeks di atas.
        Index("ix_onus_ip_host_active", text("host(ip_address)"),
              postgresql_where=text(
                  "deleted_at IS NULL AND ip_address IS NOT NULL")),
        # Penjaga IP WAN statis ganda (static_wan_ip_holder dan
        # varian any-VLAN, putaran 265) menyaring
        # btrim(wan_ip_address) per OLT di bawah kunci advisory:
        # tanpa indeks ekspresi ini predikatnya memindai subset
        # statis satu OLT dan membaca heap per cek, termasuk
        # recheck worker (putaran 271). INCLUDE membuat kedua
        # query holder index-only (serial yang dipilih,
        # wan_vlan dan id yang disaring).
        Index("ix_onus_wan_ip_static_active", "olt_id",
              text("btrim(wan_ip_address)"),
              postgresql_where=text(
                  "deleted_at IS NULL AND wan_mode = 'static' "
                  "AND wan_ip_address IS NOT NULL"),
              postgresql_include=["wan_vlan", "serial_number", "id"]),
        # Hitungan ONU TR-069 status Settings menyaring
        # config_method='tr069' (+ scope OLT): indeks parsial
        # per olt_id menjawabnya index-only (putaran 93 E).
        Index("ix_onus_tr069_method_active", "olt_id",
              postgresql_where=text(
                  "deleted_at IS NULL AND config_method = 'tr069'")),
        # Penjaga cleanup ACS (putaran 263 C1) menanyakan ONU
        # hidup pemakai satu genieacs_device_id dua kali per job
        # cleanup: tanpa indeks ia memindai seluruh onus
        # termasuk baris ter-soft-delete (putaran 265).
        # Unik sejak putaran 274: satu device GenieACS hanya
        # boleh terikat ke satu ONU aktif. Indeks biasa lama
        # membiarkan serial yang sama di dua OLT (unik serial
        # hanya per OLT) atau pencocokan IP manajemen mengikat
        # device yang sama ke baris kedua, sehingga panel dan
        # aksi ACS baris A menyasar CPE pelanggan B. Baris
        # ter-soft-delete tetap boleh digantikan baris baru
        # (predikat parsial yang sama).
        Index("ix_onus_genieacs_device_active", "genieacs_device_id",
              unique=True,
              postgresql_where=text(
                  "deleted_at IS NULL AND genieacs_device_id IS NOT NULL")),
        # Filter layanan/akses Configured (perintah pemilik
        # 2026-12-09: config_method, wan_mode, onu_mode,
        # admin_state, wan_remote_access, keberadaan IP
        # manajemen) menyaring kolom tanpa indeks: CTE total
        # pencarian menilai saringannya lewat Bitmap Heap Scan
        # atas seluruh himpunan aktif (bitmap dari indeks parsial
        # deleted_at mana pun, lalu heap-fetch tiap baris untuk
        # membaca kolom filternya). Terukur produksi 2026-12-09
        # (EXPLAIN ANALYZE bentuk _search_ctes): total
        # wan_modes=webpage 5,8-16,4 ms atas 1.317 blok heap,
        # onu_modes=routing 16,4 ms, config_methods=omci
        # 6,0 ms, wan_remote=aktif 5,2 ms, mgmt_ip=tidak
        # 4,1 ms, sedangkan filter terindeks mgmt_ip=ada
        # menjawab totalnya 0,07 ms index-only. Indeks penutup
        # ini membuat keenam saringan itu dinilai index-only:
        # olt_id memimpin untuk seek scope pemanggil, kolom
        # filter berikutnya dinilai dari entri indeks (termasuk
        # bentuk IS NULL/'' mode efektif dan IS NULL
        # ip_address lewat INCLUDE), dan id ikut INCLUDE supaya
        # CTE halaman selektif (mis. admin_state=disabled,
        # 1 baris dari 2.604: halaman lama memindai indeks
        # serial + heap-fetch seluruh armada 4,1 ms) bisa
        # memilih bitmap index-only + sortir himpunan kecil.
        # Satu indeks untuk enam saringan, bukan enam indeks:
        # kolom-kolom ini berubah langka (mode/metode/akses
        # hanya berubah lewat aksi operator atau sinkron
        # perubahan perangkat), jadi biaya pemeliharaan per
        # UPDATE non-HOT onus adalah satu entri indeks.
        Index("ix_onus_service_filter_active", "olt_id",
              "config_method", "wan_mode", "onu_mode",
              "admin_state", "wan_remote_access",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["id", "ip_address"]),
        # Putaran kinerja kedua (2026-12-03): kolom sortir/filter
        # Configured yang belum terindeks (customer_name, olt_rx,
        # last_seen, onu_type string — indeks tipe lama menutupi FK
        # onu_type_id, sedangkan filter Configured memakai kolom
        # string onu_type) dan indeks penutup untuk hitungan per PON
        # (list_pon_ports: count + online + avg rx per pon_port_id).
        # ix_onus_customer_name_active DIBUANG putaran 124 B
        # (migrasi e2130a000028): satu-satunya konsumennya sortir
        # Configured customer, tetapi frontend selalu mengirim
        # sort=serial (daftar dan ekspor), jadi bentuk itu tidak
        # pernah berjalan di produksi — idx_scan 0 sejak indeks
        # dibangun ulang migrasi e2130a000015 (2026-12-04),
        # terverifikasi pg_stat produksi 2026-12-07. Planner memang
        # memilihnya pada EXPLAIN bentuk sort=customer (22 ms),
        # tetapi tanpa indeks bentuk yang sama dijawab seq/bitmap
        # + sortir atas himpunan terfilter (terukur 116 ms atas
        # 2.305 baris aktif; window count memang memaksa scan
        # himpunan penuh), sementara indeks teks 14 MB itu
        # dipelihara tiap UPDATE non-HOT onus (3,78 jt tercatat).
        # Sortir customer tetap benar, hanya tanpa indeks khusus.
        # ix_onus_olt_rx_active DIBUANG putaran 123 E (migrasi
        # e2130a000027): satu-satunya konsumennya sortir Configured
        # olt_rx, tetapi indeks parsial NOT NULL tidak bisa memberi
        # urutan penuh NULLS LAST + window count, jadi planner
        # tidak pernah memilihnya (EXPLAIN bentuk ter-scope dan
        # tak ter-scope sama-sama bitmap+sort; idx_scan 0 sepanjang
        # umur statistik produksi) sementara tiap UPDATE non-HOT
        # onus tetap membayar pemeliharaannya.
        # ix_onus_last_seen_active DIBUANG putaran 72 E (migrasi
        # e2130a000019): indeks itu menghalangi HOT pada sentuhan
        # last_seen_at semenit sinkron status, dan hanya melayani
        # sortir Configured last_seen yang tetap murah atas
        # himpunan terfilter tanpa indeks.
        Index("ix_onus_onu_type_str_active", "onu_type",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["olt_id"]),
        # Probe keberadaan filter tipe ONU membandingkan
        # lower(btrim(onu_type)) (katalog unik per lower(name),
        # ejaan perangkat bisa berbeda huruf dan ber-spasi tepi
        # sejak putaran 442): indeks string biasa tidak bisa seek
        # untuk ekspresi itu, jadi probe memindai seluruh indeks
        # tipe dengan Filter (terukur produksi 2026-12-08 bentuk
        # lower polos: 9,9 ms, 2.610 baris disaring). Indeks
        # ekspresi ini membuat probe yang sama Index Cond (bentuk
        # setara ejaan persis terukur 2,1 ms; migrasi
        # e2130a000037, ekspresi btrim e2130a000074 putaran 444:
        # indeks lower polos tidak lagi cocok dengan predikat
        # btrim query, dan GROUP BY lower(btrim(...))
        # type-options memakai sapuan index-only berurutannya).
        # Ekspresi ascii_lower (putaran 673): lower() menyatukan
        # string tipe warisan "K609" dengan "K609".
        Index("ix_onus_lower_onu_type_active",
              text(ascii_lower_sql_text("btrim(onu_type)")),
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["olt_id", "onu_type"]),
        Index("ix_onus_pon_status_rx_active", "pon_port_id", "status",
              postgresql_where=text("deleted_at IS NULL"),
              postgresql_include=["rx_power_dbm"]),
        # ix_onus_olt_config_state_active DIBUANG putaran 124 B
        # (migrasi e2130a000028): satu-satunya konsumennya filter
        # Configured state=not_configured, tetapi frontend tidak
        # pernah mengirim parameter state (filter UI memakai
        # status/signal), jadi bentuk itu tidak pernah berjalan —
        # idx_scan 0 sejak migrasi e2130a000006 (2026-12-04;
        # satu-satunya scan tercatat adalah probe EXPLAIN
        # putaran ini). Semua filter config_state lain berjangkar
        # PK (job_repo). Tanpa indeks, filter not_configured
        # dijawab indeks olt_id + saringan atas himpunan
        # terfilter (baris belum-success langka dan transien;
        # 0 baris di produksi saat diukur), hasil query tidak
        # berubah.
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
        # ix_onus_service_vlan_ids_gin DIBUANG putaran 123 E
        # (migrasi e2130a000027): kedua penjaga @> (hapus VLAN dan
        # pemegang IP manajemen statis) selalu berpredikat olt_id
        # atau ip_address yang sudah terindeks dan ber-LIMIT 1,
        # jadi probe per OLT/IP menjawabnya tanpa GIN; bentuk tak
        # ter-scope-nya pun hanya memindai baris aktif (ribuan)
        # pada aksi operator langka. GIN adalah indeks termahal
        # dipelihara pada UPDATE non-HOT onus (jutaan update
        # sinkron), dan idx_scan-nya 0 sepanjang umur statistik
        # produksi: planner tidak pernah memilihnya.
        # Kolom mode adalah String bebas di DB tetapi himpunan
        # nilainya tertutup di semua penulis (aksi, sinkron CLI,
        # derive ACS): tanpa check constraint, nilai di luar
        # himpunan (penulis masa depan, perbaikan manual) tersimpan
        # lalu tampil sebagai mode yang tidak dikenal UI dan
        # builder. Constraint membuat DB menolaknya di sumber
        # (putaran 181, migrasi e2130a000033; nilai produksi
        # terverifikasi di dalam himpunan sebelum migrasi ditulis).
        CheckConstraint("config_method IN ('omci', 'tr069')",
                        name="ck_onus_config_method"),
        CheckConstraint(
            "onu_mode IS NULL OR onu_mode IN ('routing', 'bridging')",
            name="ck_onus_onu_mode"),
        CheckConstraint(
            "wan_mode IS NULL OR wan_mode IN "
            "('webpage', 'dhcp', 'static', 'pppoe', 'bridging')",
            name="ck_onus_wan_mode"),
        CheckConstraint(
            "mgmt_ip_mode IS NULL OR mgmt_ip_mode IN "
            "('dhcp', 'static', 'inactive')",
            name="ck_onus_mgmt_ip_mode"),
        CheckConstraint("wan_vlan IS NULL OR wan_vlan BETWEEN 1 AND 4094",
                        name="ck_onus_wan_vlan"),
        CheckConstraint("onu_index IS NULL OR onu_index >= 1",
                        name="ck_onus_onu_index"),
        # Putaran 184 (migrasi e2130a000035): rentang yang selama
        # ini hanya dijaga gerbang tulis (decoder, sinkron optik,
        # skema koordinat) ditegakkan DB juga: suhu -40..150,
        # tegangan 0..30, arus bias 0..200, jarak 1..100000 m.
        # Nilai produksi terverifikasi di dalam rentang sebelum
        # migrasi ditulis.
        CheckConstraint(
            "splitter_port IS NULL OR splitter_port >= 1",
            name="ck_onus_splitter_port"),
        # Kolom daya optik (rx/olt_rx/tx) SENGAJA tanpa check
        # constraint rentang: artefak warisan (rx 0,00 dari era
        # sebelum pembatasan penulis, NaN suntingan manual)
        # adalah kenyataan yang jalur baca dibangun untuk
        # menoleransinya (valid_rx_dbm, penjaga finite, tes
        # putaran 109), dan produksi masih memuat 3 baris
        # histori rx=0,00. Penulis masa kini membatasi nilai
        # sebelum menulis; constraint di sini akan menggagalkan
        # migrasi pada baris warisan dan menghapus kemampuan
        # menguji toleransi itu (putaran 184).
        CheckConstraint(
            "temperature_c IS NULL OR "
            "temperature_c BETWEEN -40 AND 150",
            name="ck_onus_temperature_c"),
        CheckConstraint(
            "voltage_v IS NULL OR voltage_v BETWEEN 0 AND 30",
            name="ck_onus_voltage_v"),
        CheckConstraint(
            "bias_current_ma IS NULL OR "
            "bias_current_ma BETWEEN 0 AND 200",
            name="ck_onus_bias_current_ma"),
        CheckConstraint(
            "distance_m IS NULL OR distance_m BETWEEN 1 AND 100000",
            name="ck_onus_distance_m"),
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL) AND "
            "(latitude IS NULL OR "
            "(latitude BETWEEN -90 AND 90 AND "
            "longitude BETWEEN -180 AND 180))",
            name="ck_onus_latlon"),
        # Putaran 241 (sisa B238-5): PON yang ditunjuk ONU harus
        # milik OLT ONU itu sendiri. FK satuan lama hanya
        # membuktikan PON-nya ada; pasangan lintas OLT lolos
        # diam-diam lalu semua agregat per PON/OLT mengatribusi
        # ONU ke dua OLT sekaligus. FK gabungan ini menggantikan
        # FK satuan pon_port_id (unik (id, olt_id) di PonPort).
        # FK gabungan vlan/profil/splitter sengaja TIDAK dipasang:
        # baris global ber-olt_id NULL sah dipakai lintas OLT.
        # Pasangan per-OLT/global ketiga master itu ditegakkan
        # trigger trg_onus_master_pairing + trigger penyempitan
        # master (putaran 244, migrasi e2130a000047).
        ForeignKeyConstraint(
            ["pon_port_id", "olt_id"], ["pon_ports.id", "pon_ports.olt_id"],
            name="fk_onus_pon_port_olt"),
        # Putaran 277 (sisa B241): target unik FK gabungan
        # (onu_id, olt_id) di jobs/activity_logs. id saja
        # sudah PK, tetapi FK gabungan Postgres menuntut
        # unik atas pasangan kolomnya persis.
        UniqueConstraint("id", "olt_id", name="uq_onus_id_olt"),
        # Putaran 241 (sisa B238-4): bentuk JSONB yang dibaca
        # guard SQL/Python ditegakkan DB: service_vlan_ids array
        # bilangan bulat 1..4094 (contains() dan _clean_vlan_numbers
        # mengandaikannya), port_configs objek (stored_port_configs
        # mengandaikannya). Produksi 2026-12-09: 4.693 array sah,
        # 39 NULL, port_configs seluruhnya NULL.
        CheckConstraint(
            "service_vlan_ids IS NULL OR ("
            "jsonb_typeof(service_vlan_ids) = 'array' AND NOT "
            "jsonb_path_exists(service_vlan_ids, "
            "'$[*] ? (@.type() != \"number\" || @ < 1 || @ > 4094 "
            "|| @ != @.floor())'))",
            name="ck_onus_service_vlan_ids"),
        CheckConstraint(
            "port_configs IS NULL OR "
            "jsonb_typeof(port_configs) = 'object'",
            name="ck_onus_port_configs"),
        CheckConstraint(
            "service_port_indices IS NULL OR ("
            "jsonb_typeof(service_port_indices) = 'array' AND NOT "
            "jsonb_path_exists(service_port_indices, "
            "'$[*] ? (@.type() != \"number\" || @ < 1 "
            "|| @ != @.floor())'))",
            name="ck_onus_service_port_indices"),
    )

    olt_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=False)
    # FK-nya gabungan (pon_port_id, olt_id) di __table_args__
    # (putaran 241), bukan FK satuan ke pon_ports.id.
    pon_port_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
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
    # none_as_null (putaran 241): JSONB polos menulis Python None
    # sebagai JSON 'null', bukan SQL NULL, sehingga jalur
    # "hapus konfigurasi" (port_configs/service_port_indices =
    # None) menyimpan JSON null yang pembaca harus tebak-tebak
    # (produksi: 2 baris service_port_indices JSON null). NULL
    # di komentar bawah berarti SQL NULL.
    service_vlan_ids: Mapped[list | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True)
    # Indeks service-port NYATA di perangkat (nomor sesudah `service-port`),
    # urutan perangkat. service_vlan_ids membuang nomor ini, padahal
    # pengurangan attached-VLAN harus mencabut indeks nyata: service-port
    # perangkat bisa tidak kontigu (mis. 1 dan 3). NULL = belum pernah
    # disinkron dengan pencatatan indeks; pengurangan menolak jujur sampai
    # sinkron berikutnya mengisinya.
    service_port_indices: Mapped[list | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True)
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
    port_configs: Mapped[dict | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True)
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
    # Tanpa ON DELETE SET NULL (putaran 91, migrasi e2130a000022):
    # pola master lain adalah detach rujukan ONU ter-soft-delete +
    # FK 409 jujur. SET NULL melepas profil ONU aktif diam-diam
    # bila push-profil menempelkannya di antara cek hapus dan
    # commit hapus profil.
    tr069_profile_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("tr069_profiles.id"),
        nullable=True)
    # Lebar kolom dan gerbang binding memakai konstanta yang
    # sama (putaran 304 B1): id ACS berbentuk OUI-productclass-
    # serial bisa melewati 100 karakter pada product class dan
    # serial panjang; kolom 100 membuat device seperti itu
    # tidak pernah terikat.
    genieacs_device_id: Mapped[str | None] = mapped_column(
        String(GENIEACS_DEVICE_ID_MAX_LEN), nullable=True)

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
    # Trio statis terakhir terbukti (putaran 282, migrasi
    # e2130a000058): pasangan mask/gateway/DNS primer dari
    # wan_ip_address (WAN) dan ip_address (manajemen) saat mode
    # static. Ditulis writeback Mode ONU/Mgmt IP, sinkron CLI,
    # dan derive TR-069 dari nilai perangkat yang tervalidasi
    # sebagai kesatuan; mode terbukti bukan static
    # mengosongkannya. Tanpa kolom ini modal Mode ONU/Mgmt IP
    # tidak bisa prefill trio dan perubahan sekecil WAN VLAN
    # menuntut operator mengarang ulang trio (DNS kosong bahkan
    # menghapus DNS perangkat).
    wan_subnet_mask: Mapped[str | None] = mapped_column(String(45), nullable=True)
    wan_gateway: Mapped[str | None] = mapped_column(String(45), nullable=True)
    wan_dns: Mapped[str | None] = mapped_column(String(45), nullable=True)
    # Sisa daftar DNSServers TR-069 sesudah primer (putaran 284,
    # migrasi e2130a000060): koma kanonis, None = tidak ada
    # sekunder terbukti. Disimpan supaya simpan static TR-069
    # berikutnya tidak menghapus DNS sekunder perangkat saat
    # operator hanya mengubah hal lain; OMCI (primary-dns saja)
    # dan mode bukan static mengosongkannya.
    wan_dns_secondary: Mapped[str | None] = mapped_column(
        String(255), nullable=True)
    mgmt_subnet_mask: Mapped[str | None] = mapped_column(String(45), nullable=True)
    mgmt_gateway: Mapped[str | None] = mapped_column(String(45), nullable=True)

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
        # octet + identitas serial-posisi ikut INCLUDE (putaran 210
        # E): probe sampel sebelumnya sampler (_previous, DISTINCT
        # ON per ONU tiap siklus 5 menit per OLT) membaca persis
        # kolom-kolom itu, dan tanpa INCLUDE tiap baris jendela
        # DISTINCT ON membayar kunjungan heap acak hanya untuk
        # membaca counter baseline-nya.
        Index("ix_onu_traffic_onu_sampled_v2", "onu_id", "sampled_at",
              postgresql_include=["in_bps", "out_bps", "slot", "port",
                                  "in_octets", "out_octets",
                                  "serial_number", "onu_index"]),
        # Agregat Graph Data tanpa filter ONU dan purge retensi memfilter
        # sampled_at saja; indeks (onu_id, sampled_at) tidak bisa seek
        # untuk itu. INCLUDE membuat agregat rata-rata bps index-only.
        # slot/port ikut di-INCLUDE supaya seri per PON (atribusi
        # posisi saat sampel, putaran 109) tetap index-only.
        Index("ix_onu_traffic_sampled_onu", "sampled_at", "onu_id",
              postgresql_include=["in_bps", "out_bps", "slot", "port"]),
        # Penyumbang seri PON (putaran 132 E): loose index scan
        # melompat antar ONU bercap PON ini membaca sampel terakhir
        # per ONU; urutan (slot, port, onu_id, sampled_at DESC)
        # membuat tiap lompatan satu seek. INCLUDE bps membuat
        # agregasi mentah per PON index-only. Parsial bercap saja:
        # baris warisan slot NULL tidak pernah dicari lewat indeks
        # ini dan sampler hanya menulis baris bercap.
        Index("ix_onu_traffic_pon_scan", "slot", "port", "onu_id",
              text("sampled_at DESC"),
              postgresql_include=["in_bps", "out_bps"],
              postgresql_where=text("slot IS NOT NULL")),
        # Probe warisan penyumbang PON: anggota PON saat ini dengan
        # sampel slot NULL pada rentang. Parsial slot NULL membuat
        # probe EXISTS berhenti pada entri pertama per anggota;
        # baris baru sampler selalu bercap sehingga indeks ini
        # hanya menyusut mengikuti retensi.
        Index("ix_onu_traffic_legacy_scan", "onu_id", "sampled_at",
              postgresql_where=text("slot IS NULL")),
        # Putaran 241 (sisa B238-4): invarian sampler ditegakkan
        # DB. Counter octet dan bps tidak pernah negatif (wrap/
        # reset menghasilkan bps NULL, bukan negatif), identitas
        # posisi mulai dari 1 dan slot/port selalu berpasangan.
        # Produksi 2026-12-09: 0 pelanggaran.
        CheckConstraint("in_octets >= 0 AND out_octets >= 0",
                        name="ck_onu_traffic_octets"),
        CheckConstraint(
            "(in_bps IS NULL OR in_bps >= 0) AND "
            "(out_bps IS NULL OR out_bps >= 0)",
            name="ck_onu_traffic_bps"),
        CheckConstraint(
            "(slot IS NULL OR slot >= 1) AND "
            "(port IS NULL OR port >= 1) AND "
            "(onu_index IS NULL OR onu_index >= 1) AND "
            "(slot IS NULL) = (port IS NULL)",
            name="ck_onu_traffic_pos"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    onu_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("onus.id"), nullable=False)
    # Relatif ONU (schemas/onu_traffic.py): in = masuk ke ONU = download pelanggan.
    in_octets: Mapped[int] = mapped_column(Numeric(20, 0), nullable=False)
    out_octets: Mapped[int] = mapped_column(Numeric(20, 0), nullable=False)
    in_bps: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    out_bps: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Identitas serial-posisi saat sampel diambil (putaran 90):
    # counter perangkat mengikuti entri posisi, jadi baseline delta
    # hanya sah bila sampel sebelumnya beridentitas sama. Replace-sn
    # (serial berganti, baris sama) dan move (posisi berganti, serial
    # sama) memulai baseline baru. NULL pada baris lama sebelum
    # migrasi: identitasnya tidak diketahui, delta pertamanya jujur
    # None, bukan dihitung melawan counter identitas lain.
    serial_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    onu_index: Mapped[int | None] = mapped_column(Integer, nullable=True)


class OnuGraphRollup(Base):
    """Agregat per 30 menit dari dua tabel histori, untuk seri Graph Data.

    Seri 1m mengagregasi 30 hari sampel mentah (2,1 jt baris traffic pada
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

    slot/port (putaran 109, P6): posisi PON saat sampel traffic diambil,
    disalin dari cap slot/port histori traffic (putaran 90) supaya seri
    per PON mengatribusikan histori ke PON tempat sampel itu benar-benar
    diambil, bukan keanggotaan PON saat ini. ONU yang pindah PON di
    tengah bucket menghasilkan dua baris rollup bucket itu (satu per
    posisi); seri armada/per-ONU menjumlahkannya kembali per ONU di
    tingkat dalam. Baris signal dan baris traffic dari sampel lama
    tanpa cap posisi ber-slot/port NULL; seri PON mengatribusikan
    baris NULL itu ke keanggotaan PON saat ini (satu-satunya atribusi
    yang tersedia untuk histori sebelum cap posisi ada).
    """

    __tablename__ = "onu_graph_rollup"
    __table_args__ = (
        # kind himpunan tertutup dua nilai (putaran 187, migrasi
        # e2130a000036): pembaca seri menyaring kind persis
        # 'traffic'/'signal', jadi baris ber-kind asing adalah
        # data tak terlihat yang hilang diam-diam. Penulis kini
        # konstanta internal; constraint menolak penulis masa
        # depan/manual di titik tulis. Produksi terverifikasi
        # 2026-12-08: hanya traffic/signal.
        CheckConstraint("kind IN ('traffic', 'signal')",
                        name="ck_onu_graph_rollup_kind"),
        # Putaran 241 (sisa B238-4): invarian recompute_rollup
        # ditegakkan DB: hitungan tidak negatif, sum NULL tepat
        # bila hitungannya 0 (SUM atas nilai semua-NULL), sum
        # trafik tidak negatif (bps), hour_start selaras bucket
        # 30 menit dari epoch (date_bin penulis), posisi mulai
        # dari 1 dan berpasangan. Produksi 2026-12-09: 0
        # pelanggaran.
        CheckConstraint("n_a >= 0 AND n_b >= 0",
                        name="ck_onu_graph_rollup_n"),
        CheckConstraint(
            "(n_a = 0) = (sum_a IS NULL) AND "
            "(n_b = 0) = (sum_b IS NULL)",
            name="ck_onu_graph_rollup_sum_n"),
        CheckConstraint(
            "kind <> 'traffic' OR (coalesce(sum_a, 0) >= 0 AND "
            "coalesce(sum_b, 0) >= 0)",
            name="ck_onu_graph_rollup_traffic_sum"),
        CheckConstraint(
            "hour_start = date_bin(INTERVAL '30 minutes', "
            "hour_start, TIMESTAMPTZ '1970-01-01 00:00:00+00')",
            name="ck_onu_graph_rollup_bucket30"),
        CheckConstraint(
            "(slot IS NULL OR slot >= 1) AND "
            "(port IS NULL OR port >= 1) AND "
            "(slot IS NULL) = (port IS NULL)",
            name="ck_onu_graph_rollup_pos"),
        # INCLUDE jumlah/hitungan (putaran 180 E): pembacaan rollup
        # per ONU (histori trafik 7d/30d) memindai indeks ini per
        # onu_id; tanpa INCLUDE tiap baris membayar kunjungan heap
        # acak untuk sum_a/n_a/sum_b/n_b (terukur produksi
        # 2026-12-08: batch 12 ONU 30 hari 114 ms bentuk heap).
        # INCLUDE tidak ikut keunikan, jadi semantik unik
        # (onu_id, kind, hour_start, slot, port) tidak berubah.
        Index("uq_onu_graph_rollup_onu_kind_hour_pos", "onu_id", "kind",
              "hour_start", "slot", "port", unique=True,
              postgresql_nulls_not_distinct=True,
              postgresql_include=["sum_a", "n_a", "sum_b", "n_b"]),
        Index("ix_onu_graph_rollup_kind_hour_onu", "kind", "hour_start", "onu_id",
              postgresql_include=["sum_a", "n_a", "sum_b", "n_b", "slot", "port"]),
        # Penyumbang + agregasi seri PON dari rollup (putaran 132 E):
        # loose index scan per ONU bercap PON ini dan tingkat dalam
        # per PON membaca hanya baris PON itu, bukan seluruh rentang
        # kind. Parsial trafik: seri PON hanya trafik, baris sinyal
        # tidak membayar pemeliharaan indeks ini.
        Index("ix_onu_graph_rollup_pon_scan", "slot", "port", "onu_id",
              text("hour_start DESC"),
              postgresql_include=["sum_a", "n_a", "sum_b", "n_b"],
              postgresql_where=text("kind = 'traffic' AND slot IS NOT NULL")),
        # Probe warisan penyumbang PON pada rollup: pasangan
        # ix_onu_traffic_legacy_scan untuk baris rollup slot NULL.
        Index("ix_onu_graph_rollup_legacy_scan", "onu_id", "hour_start",
              postgresql_where=text("kind = 'traffic' AND slot IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    onu_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("onus.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # "traffic" | "signal"
    hour_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sum_a: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    n_a: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sum_b: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    n_b: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class OnuGraphRollupCoarse(Base):
    """Tingkat kasar rollup Graph Data: agregat per 240 menit (putaran 183 E).

    Seri 1w (bucket 240) dan 1m (bucket 720) menyusun bucketnya dari
    delapan/dua puluh empat baris rollup 30 menit per ONU: tingkat
    dalam 1m armada memindai 676 ribu baris rollup dan mengurutkannya
    (terukur produksi 2026-12-08: 976 ms dingin, dan penghangat seri
    membayar agregasi yang sama tiap 30 detik). Tingkat kasar ini
    menyimpan jumlah + hitungan per (ONU, jenis, bucket 240 menit,
    posisi) yang diturunkan DARI rollup 30 menit (jumlah dari jumlah,
    hitungan dari hitungan), jadi rata-rata per bucket-nya identik
    dengan penyusunan dari tingkat halus dan masukan tingkat dalam
    1w/1m menyusut 8x/24x. Bucket 240 membagi bucket 1w (240) dan 1m
    (720) tanpa sisa; rentang 1d/2d tetap dilayani tingkat halus.

    Isinya murni turunan tingkat halus: dihitung ulang dari
    onu_graph_rollup oleh refresh yang sama
    (graph_data_service.recompute_coarse_rollup), dan setiap
    penghapusan/purge yang menghitung ulang tingkat halus ikut
    menghitung ulang tingkat kasar jendelanya. Baris ada persis untuk
    bucket yang punya baris tingkat halus (termasuk bucket yang
    semua nilainya NULL, n=0): keberadaan baris tetap penanda
    cakupan, bucket tanpa sampel tetap celah. slot/port mengikuti
    tingkat halus (traffic terpisah per posisi PON, signal NULL).
    """

    __tablename__ = "onu_graph_rollup_coarse"
    __table_args__ = (
        # Himpunan kind tertutup yang sama dengan tingkat halus
        # (putaran 187, migrasi e2130a000036).
        CheckConstraint("kind IN ('traffic', 'signal')",
                        name="ck_onu_graph_rollup_coarse_kind"),
        # Putaran 241 (sisa B238-4): invarian yang sama dengan
        # tingkat halus, bucket 240 menit. Produksi 2026-12-09:
        # 0 pelanggaran (199.225 baris selaras epoch UTC).
        CheckConstraint("n_a >= 0 AND n_b >= 0",
                        name="ck_onu_graph_rollup_coarse_n"),
        CheckConstraint(
            "(n_a = 0) = (sum_a IS NULL) AND "
            "(n_b = 0) = (sum_b IS NULL)",
            name="ck_onu_graph_rollup_coarse_sum_n"),
        CheckConstraint(
            "kind <> 'traffic' OR (coalesce(sum_a, 0) >= 0 AND "
            "coalesce(sum_b, 0) >= 0)",
            name="ck_onu_graph_rollup_coarse_traffic_sum"),
        CheckConstraint(
            "bucket_start = date_bin(INTERVAL '240 minutes', "
            "bucket_start, TIMESTAMPTZ '1970-01-01 00:00:00+00')",
            name="ck_onu_graph_rollup_coarse_bucket240"),
        CheckConstraint(
            "(slot IS NULL OR slot >= 1) AND "
            "(port IS NULL OR port >= 1) AND "
            "(slot IS NULL) = (port IS NULL)",
            name="ck_onu_graph_rollup_coarse_pos"),
        Index("uq_onu_graph_rollup_coarse_onu_kind_bucket_pos", "onu_id",
              "kind", "bucket_start", "slot", "port", unique=True,
              postgresql_nulls_not_distinct=True,
              postgresql_include=["sum_a", "n_a", "sum_b", "n_b"]),
        Index("ix_onu_graph_rollup_coarse_kind_bucket_onu", "kind",
              "bucket_start", "onu_id",
              postgresql_include=["sum_a", "n_a", "sum_b", "n_b",
                                  "slot", "port"]),
        Index("ix_onu_graph_rollup_coarse_pon_scan", "slot", "port",
              "onu_id", text("bucket_start DESC"),
              postgresql_include=["sum_a", "n_a", "sum_b", "n_b"],
              postgresql_where=text("kind = 'traffic' AND slot IS NOT NULL")),
        Index("ix_onu_graph_rollup_coarse_legacy_scan", "onu_id",
              "bucket_start",
              postgresql_where=text("kind = 'traffic' AND slot IS NULL")),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # CASCADE: isinya murni turunan tingkat halus, jadi baris kasar
    # tidak boleh menghalangi penghapusan baris ONU (cleanup tes dan
    # jalur hapus apa pun tidak perlu tahu tabel turunan ini ada).
    onu_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("onus.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # "traffic" | "signal"
    bucket_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sum_a: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    n_a: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sum_b: Mapped[float | None] = mapped_column(Numeric(20, 2), nullable=True)
    n_b: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class OnuSignalHistory(Base):
    """Separate from onus so the main row isn't UPDATEd thousands of times/day (PRD 4.6)."""

    __tablename__ = "onu_signal_history"
    __table_args__ = (
        # source himpunan tertutup penulis sinkron (putaran 187,
        # migrasi e2130a000036): agregasi membedakan bacaan optik
        # dari penanda perubahan status lewat source persis, jadi
        # nilai asing mengaburkan arti baris histori. NULL tetap
        # sah (baris tanpa penanda sumber). Produksi terverifikasi
        # 2026-12-08: optical 3.361.226, status_change 9.751.
        CheckConstraint(
            "source IS NULL OR source IN ('optical', 'status_change')",
            name="ck_onu_signal_history_source"),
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
        # Kolom daya optik histori tanpa check constraint
        # rentang, sama seperti baris ONU: artefak warisan
        # ditoleransi jalur baca (lihat catatan di Onu).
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
