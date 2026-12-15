from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, TolerantEnum
from app.models.mixins import TimestampMixin

JobType = TolerantEnum(
    "authorize_onu",
    "delete_onu",
    "reboot_onu",
    "set_state",
    "sync_onu_status",
    "sync_onu_metadata",
    "sync_onu_optical",
    "sync_olt_metrics",
    "sync_unconfigured",
    "sample_onu_traffic",
    "backup_olt_config",
    "save_olt_config",
    "apply_speed_profile",
    "create_vlan",
    "delete_vlan",
    "set_vlan_ports",
    "set_port_config",
    "pon_port_admin",
    "push_speed_profile",
    "sync_speed_profiles",
    "tr069_push",
    "tr069_reboot",
    "tr069_factory_reset",
    "tr069_refresh",
    "tr069_set_params",
    "tr069_delete_device",
    "onu_mgmt_ip",
    "onu_mode",
    "test_connection",
    "refresh_onu_detail",
    "resync_onu",
    "set_onu_vlan",
    "replace_onu",
    "move_onu",
    "restore_factory",
    "read_onu_status",
    "read_onu_running_config",
    "read_onu_software",
    name="job_type",
)
JobStatus = TolerantEnum("pending", "running", "success", "failed", "cancelled", name="job_status")


class Job(TimestampMixin, Base):
    """Queue + history table, core of the SKIP LOCKED decision (PRD 4.5.A)."""

    __tablename__ = "jobs"
    __table_args__ = (
        # Indeks klaim lama ix_jobs_claim (status, run_after,
        # priority) dibuang putaran 283 (migrasi e2130a000059):
        # klaim dua langkah di bawah menanggungnya dan sapuan
        # clamp run_after terlayani indeks parsial pending yang
        # sama, terbukti EXPLAIN + statistik produksi sesudah
        # 057 live.
        # Indeks klaim dua langkah (putaran 279 E, migrasi
        # e2130a000057): urutan klaim lama ORDER BY CASE tier
        # aging tidak bisa dilayani indeks, jadi tiap klaim
        # mengurutkan seluruh himpunan pending runnable.
        # Klaim kini dua pemindaian berurutan indeks parsial
        # pending yang berhenti pada baris cocok pertama:
        # tier aged FIFO (created_at, priority, id) lalu tier
        # muda (priority, id). INCLUDE run_after/olt_id/
        # job_type (dan created_at pada tier muda) membuat
        # saringan runnable/OLT/sibuk-tulis dinilai dari entri
        # indeks selama pemindaian; baris terpilih tetap
        # membayar satu heap fetch untuk FOR UPDATE. Parsial
        # pending membuat kedua indeks tetap kecil (pending
        # segelintir di luar ledakan bulk) dan biaya
        # pemeliharaannya satu entri per transisi status.
        Index(
            "ix_jobs_claim_aged",
            "created_at", "priority", "id",
            postgresql_where=text("status = 'pending'"),
            postgresql_include=["run_after", "olt_id", "job_type"],
        ),
        Index(
            "ix_jobs_claim_young",
            "priority", "id",
            postgresql_where=text("status = 'pending'"),
            postgresql_include=["run_after", "created_at",
                                "olt_id", "job_type"],
        ),
        # INCLUDE id/job_type/status/olt_id (putaran 81 E, migrasi
        # e2130a000020): probe aktif per ONU (active_id_for_onu dan
        # kawan-kawan) dan daftar jobs terfilter onu_id membaca
        # (id, job_type, status, olt_id) sesudah seek onu_id; tanpa
        # kolom itu di indeks tiap kandidat membayar heap fetch.
        Index("ix_jobs_onu_created", "onu_id", "created_at",
              postgresql_include=["id", "job_type", "status", "olt_id"]),
        Index("ix_jobs_olt_created", "olt_id", "created_at"),
        # Daftar jobs ter-scope mengurutkan id menurun dengan window
        # count atas himpunan terfilter (list_jobs_with_total):
        # indeks (olt_id, id) memberi hitungan + urutan index-only
        # per OLT tanpa sortir himpunan terfilter, dan INCLUDE
        # job_type/status/onu_id melayani probe aktif per OLT
        # (active_id_for_olt, count_running_for_olt) dari indeks
        # yang sama (putaran 81 E).
        Index("ix_jobs_olt_id_id", "olt_id", "id",
              postgresql_include=["job_type", "status", "onu_id"]),
        # Stream SSE membaca perubahan per (updated_at, id) tiap detik
        # per klien (job_service._changed_keys, paginasi keyset).
        # Tanpa indeks ini tiap tick memindai seluruh jobs (retensi
        # 180 hari; terukur produksi 2026-12-03: Parallel Seq Scan +
        # Sort atas 117 ribu baris). INCLUDE olt_id (putaran 72 E,
        # migrasi e2130a000018): saringan scope fase 1 stream
        # menambah olt_id IN (...), tanpa kolom itu di indeks klien
        # ter-scope membayar heap fetch per baris jendela.
        Index("ix_jobs_updated_id", "updated_at", "id",
              postgresql_include=["olt_id"]),
        # Daftar jobs memfilter status lalu mengurutkan id menurun
        # dengan LIMIT; indeks klaim parsial tidak memberi urutan
        # id sehingga himpunan terfilter diurutkan ulang. Indeks
        # ini melayani filter + urutan + limit sekaligus.
        # INCLUDE olt_id/onu_id (putaran 81 E): daftar terfilter
        # status yang juga ter-scope (olt_id IN scope, onu_id=?)
        # menyaring kedua kolom itu per baris; tanpa keduanya di
        # indeks, window count daftar membayar heap fetch per baris
        # berstatus itu (status success adalah mayoritas tabel).
        Index("ix_jobs_status_id", "status", "id",
              postgresql_include=["olt_id", "onu_id"]),
        # Purge malam (housekeeping_service.purge_jobs) menyaring job
        # terminal dengan finished_at < cutoff: tanpa indeks ini tiap
        # batch memindai seluruh himpunan terminal yang tumbuh terus.
        Index(
            "ix_jobs_terminal_finished",
            "finished_at",
            postgresql_where=text("status IN ('success','failed','cancelled')"),
        ),
        # Predikat sibuk-tulis klaim dan probe zombie timeout
        # (putaran 274): EXISTS per kandidat tulis menilai
        # job running atau ber-error_code bukti zombie pada
        # OLT saudara, membaca job_type/status/error_code dan
        # jendela finished_at/updated_at. Tanpa indeks ini
        # keadaan umum "device tidak sibuk" membuktikan
        # ketiadaan baris cocok dengan memindai riwayat job
        # OLT itu dan heap fetch per baris untuk error_code
        # dan kolom jendela. Indeks parsial ini hanya memuat
        # baris running/bukti-zombie (segelintir), predikat
        # kedua query mengimplikasikan predikat parsialnya,
        # dan INCLUDE membuat penilaiannya index-only sesudah
        # seek olt_id dari himpunan saudara. Predikat memuat
        # WorkerDied sejak putaran 289 C3 (ZOMBIE_EVIDENCE_
        # ERROR_CODES bertambah pada 281; predikat lama hanya
        # JobTimeoutError membuat indeks tidak terpakai).
        Index(
            "ix_jobs_write_busy_olt",
            "olt_id",
            postgresql_where=text(
                "status = 'running' OR error_code IN "
                "('JobTimeoutError', 'WorkerDied')"),
            # zombie_until ikut INCLUDE (putaran 325 B325-3,
            # migrasi e2130a000068): predikat _zombie_until_active
            # di EXISTS klaim dan probe zombie membaca kolom itu
            # per kandidat, dan baris bukti zombie terminal tidak
            # pernah keluar dari indeks parsial ini, jadi tanpa
            # INCLUDE tiap klaim membayar heap fetch yang tumbuh
            # mengikuti riwayat WorkerDied/JobTimeoutError.
            postgresql_include=["id", "job_type", "status",
                                "error_code", "finished_at",
                                "updated_at", "zombie_until"],
        ),
        # Gerbang save per jam (tick 5 menit) membaca cap save
        # sukses terakhir per OLT dan catch-up backup harian
        # (per jam) membaca bukti backup hari ini per OLT
        # (putaran 270 E, migrasi e2130a000052): keduanya
        # menyaring (olt_id, job_type, status, created_at) atas
        # tabel jobs yang mayoritasnya job sinkron semenit, jadi
        # indeks umum (olt_id, created_at)/(olt_id, id) memindai
        # seluruh entri OLT itu dan menyaring job_type/status
        # per baris. Indeks parsial per tipe ini hanya memuat
        # baris save/backup yang relevan (segelintir per hari),
        # dan max()/range-nya terjawab dari ujung indeks tanpa
        # menyentuh himpunan sinkron.
        # Bentuknya mengikuti predikat query KINI (putaran 273 E,
        # migrasi e2130a000054): gerbang save menilai
        # max(coalesce(finished_at, created_at)) sejak putaran
        # 272 C3, jadi kunci indeksnya ekspresi coalesce yang
        # sama — bentuk (olt_id, created_at) lama tidak memuat
        # finished_at sehingga tiap baris save sukses membayar
        # heap fetch per tick 5 menit. Probe backup menghitung
        # backup cancelled-operator sebagai terpenuhi sejak
        # putaran 272 C1, jadi predikat parsialnya memuat cabang
        # itu (literalnya OPERATOR_CANCEL_MESSAGE job_repo);
        # predikat lama tidak lagi diimplikasikan query-nya dan
        # probe jatuh ke pemindaian indeks umum + heap fetch
        # status/error_message per baris.
        Index(
            "ix_jobs_save_success_olt_created",
            "olt_id", text("coalesce(finished_at, created_at)"),
            postgresql_where=text(
                "job_type = 'save_olt_config' AND status = 'success'"),
        ),
        Index(
            "ix_jobs_backup_cover_olt_created",
            "olt_id", "created_at",
            postgresql_where=text(
                "job_type = 'backup_olt_config' AND (status IN "
                "('success','pending','running') OR (status = "
                "'cancelled' AND error_message = "
                "'Cancelled by operator'))"),
        ),
        # Probe cleanup ACS menyaring payload JSONB
        # cleanup_device_id (putaran 306 B2, migrasi
        # e2130a000066): sapuan per jam housekeeping menilai
        # device/status/finished_at job tr069_delete_device
        # tanpa predikat status, dan idempotensi cleanup
        # job_service menilai himpunan aktif lintas OLT.
        # Tanpa indeks ekspresi ini sapuan memindai seluruh
        # tabel jobs (retensi 180 hari) dengan evaluasi ->>
        # per baris, berulang per batch keyset. Indeks
        # parsial ini hanya memuat baris cleanup (segelintir)
        # dan INCLUDE membuat sapuan index-only; astext
        # terkompilasi menjadi ->> yang sama persis.
        Index(
            "ix_jobs_cleanup_device",
            text("(payload ->> 'cleanup_device_id')"),
            postgresql_where=text(
                "job_type = 'tr069_delete_device'"),
            postgresql_include=["status", "finished_at"],
        ),
        # Anti-numpuk per ONU: satu job tipe sama per ONU yang masih pending/running.
        # Pengganti cek aplikasi (exists_active_for_onu) yang bisa dilewati balapan dua
        # proses: index inilah yang memutuskan siapa menang.
        Index(
            "uq_jobs_active_per_onu",
            "job_type",
            "onu_id",
            unique=True,
            postgresql_where=text("status IN ('pending','running') AND onu_id IS NOT NULL"),
        ),
        Index(
            "uq_jobs_sync_pending_per_olt",
            "job_type",
            "olt_id",
            unique=True,
            # LIKE on a casted enum needs ::text, whose output function isn't IMMUTABLE and
            # Postgres rejects that in an index predicate — so list the sync_* values explicitly.
            # Diperluas (area 5): backup_olt_config, sync_speed_profiles, dan
            # test_connection adalah operasi satu-OLT yang tidak boleh menumpuk.
            # save_olt_config (2026-12-01) masuk daftar yang sama: satu `write`
            # per OLT pada satu waktu, jadwal per jam tidak menumpuk.
            # TIDAK mencakup create/delete_vlan, set_vlan_ports, set_port_config,
            # push_speed_profile: payload-nya berbeda-beda per job dan antrean
            # berurutan lewat CLI lock sudah cukup; unique per-OLT akan menolak
            # operasi berbeda yang sah. Jangan klaim indeks ini mencakup semua job.
            postgresql_where=text(
                "status IN ('pending','running') "
                "AND job_type IN ('sync_onu_status','sync_onu_metadata','sync_onu_optical','sync_unconfigured',"
                "'sync_olt_metrics','sample_onu_traffic','backup_olt_config',"
                "'sync_speed_profiles','test_connection','save_olt_config')"
            ),
        ),
        # Penghitung percobaan tidak pernah negatif (putaran
        # 184, migrasi e2130a000035): attempts negatif membuat
        # logika retry membaca job seolah belum pernah dicoba.
        # max_attempts 0 warisan SENGAJA tidak dilarang: sapuan
        # klaim worker membacanya sebagai anggaran habis dan
        # menutup job failed (tes putaran 144).
        CheckConstraint("attempts >= 0",
                        name="ck_jobs_attempts"),
        # Prioritas 0..32767 dan anggaran percobaan 0..10
        # (putaran 238, migrasi e2130a000044): gerbang enqueue
        # menolak di luar itu, DB menegakkan supaya penulis
        # menyimpang tidak menyimpan prioritas negatif yang
        # melompati antrean di depan job operator (urutan klaim
        # priority ASC). Batas bawah max_attempts 0, bukan 1:
        # nilai 0 warisan dibaca sapuan klaim sebagai anggaran
        # habis (tes putaran 144).
        CheckConstraint("priority BETWEEN 0 AND 32767",
                        name="ck_jobs_priority"),
        CheckConstraint("max_attempts BETWEEN 0 AND 10",
                        name="ck_jobs_max_attempts"),
        # Putaran 277 (sisa B241): pasangan (onu_id, olt_id)
        # ditegakkan DB. FK satuan onu_id lama hanya
        # membuktikan ONU-nya ada; job berpasangan lintas
        # OLT lolos diam-diam lalu worker membangun driver
        # dari job.olt_id tetapi membaca posisi dari baris
        # ONU (cek pusat enqueue putaran 124 menutup jalur
        # aplikasi, DB menutup penulis lain). CHECK pasangan
        # menutup celah MATCH SIMPLE: onu terisi wajib
        # membawa olt-nya. Pra-cek produksi 2026-12-10:
        # pasangan silang 0, onu tanpa olt 0, yatim 0.
        ForeignKeyConstraint(
            ["onu_id", "olt_id"], ["onus.id", "onus.olt_id"],
            name="fk_jobs_onu_olt"),
        CheckConstraint(
            "onu_id IS NULL OR olt_id IS NOT NULL",
            name="ck_jobs_onu_olt_pair"),
        # Bentuk JSONB sisa putaran 241: payload selalu objek
        # (enqueue menulis dict), result objek atau NULL
        # (mark_success menormalkan bukan-dict menjadi NULL).
        # JobOut.result dict | None mengandaikan bentuk ini;
        # bentuk korup sebelumnya baru meledak sebagai 500
        # di jalur baca job.
        CheckConstraint(
            "jsonb_typeof(payload) = 'object'",
            name="ck_jobs_payload"),
        CheckConstraint(
            "result IS NULL OR jsonb_typeof(result) = 'object'",
            name="ck_jobs_result"),
    )

    job_type: Mapped[str] = mapped_column(JobType, nullable=False)
    status: Mapped[str] = mapped_column(JobStatus, nullable=False, default="pending")
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=100)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # none_as_null (putaran 300, pola putaran 241): JSONB polos
    # menulis Python None sebagai JSON 'null' yang melanggar
    # ck_jobs_result; penugasan result=None eksplisit (handler
    # tanpa hasil) wajib menjadi SQL NULL.
    result: Mapped[dict | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True)
    olt_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("olts.id"), nullable=True)
    # FK-nya gabungan (onu_id, olt_id) di __table_args__
    # (putaran 277), bukan FK satuan ke onus.id.
    onu_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_by: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=True)

    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    # Default Python now (putaran 240): kolom NOT NULL tanpa
    # default membuat setiap konstruksi Job yang lupa run_after
    # meledak IntegrityError saat flush, padahal semantik
    # "siap jalan sekarang" adalah bawaan yang sama dengan
    # status/priority. Jalur enqueue tetap menulis eksplisit;
    # default ini jaring untuk konstruksi lain (fixture, job
    # sistem baru) supaya lupa tidak menjadi 500.
    run_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(UTC))
    locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    locked_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Klaim pertama job ini (tidak pernah dibersihkan requeue):
    # batas penundaan tanpa penalti diukur dari sini, bukan dari
    # created_at, supaya job ekor antrean massal yang baru
    # diklaim sesudah menunggu lama tidak langsung kedaluwarsa
    # pada pemeriksaan penundaan pertamanya (putaran 122).
    first_claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Handler klaim ini sudah mulai jalan (diisi worker tepat
    # sebelum handler dipanggil, dibersihkan tiap klaim baru).
    # Stale-release membedakan klaim yatim pra-handler (commit
    # klaim mendarat tetapi task tidak pernah dibuat: handler
    # tidak pernah jalan, attempts tidak boleh terhitung) dari
    # worker mati di tengah handler (kelas sekali-percobaan
    # ditutup terminal). Tanpa penanda persisten ini keduanya
    # tampak sama dari baris running yang basi (putaran 179 C3).
    handler_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Bukti persisten percobaan sebelumnya bisa sudah menyentuh
    # perangkat (putaran 299 C2): diisi saat klaim berakhir dengan
    # handler yang sudah berjalan dan kegagalan bukan validasi
    # pra-device (mark_failed berpenanda divergensi, shutdown di
    # tengah handler, stale-release handler-started). Pembatalan
    # job pending menilai kolom ini, bukan attempts: attempts
    # terhitung juga untuk kegagalan validasi pra-device (penanda
    # divergensi palsu) dan dikembalikan requeue shutdown
    # (penanda hilang padahal perintah bisa sudah terkirim).
    device_may_be_touched: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False,
        server_default=text("false"))
    # Akhir jendela zombie eksekusi sebelumnya (putaran 323
    # C1): untuk WorkerDied, handler zombie bisa hidup sampai
    # handler_started_at + batas keras job + jendela thread,
    # jauh melewati jendela 300 detik dari pencatatan
    # stale-release. Diisi titik berakhirnya klaim ber-bukti
    # zombie, dibersihkan klaim baru dan sukses.
    zombie_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
