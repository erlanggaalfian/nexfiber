"""Plain data objects passed between driver and service (PRD 4.3). Driver never touches
the DB; service maps these into/out of SQLAlchemy models.
"""

from dataclasses import dataclass, field


@dataclass
class DriverResult:
    success: bool
    raw_command: str
    raw_output: str
    message: str = ""
    # Kegagalan sesaat yang layak dicoba lagi (mis. `write` tidak selesai
    # karena timeout/sesi putus): pemanggil mengangkatnya sebagai
    # DriverError (retry/backoff worker), bukan CommandRejectedError
    # permanen. Penolakan perintah oleh perangkat tetap transient=False.
    transient: bool = False


# Potongan command+output yang dibawa ke result job supaya UI bisa menampilkan jejak CLI
# live setelah aksi push (bukan histori Logs). Dibatasi supaya JSONB result tidak membesar.
DEBUG_LOG_LIMIT = 4000


def debug_log(result: "DriverResult") -> dict:
    """Jejak CLI satu aksi push: command yang dikirim + respons mentah OLT.

    Diredaksi lagi di sini sebagai jaring pengaman terakhir sebelum masuk
    job.result (JSONB yang tampil di UI): DriverResult dari driver ZTE
    sudah teredaksi, tetapi driver lain/fake tidak boleh membocorkan
    rahasia lewat jalur ini.
    """
    from app.drivers.errors import redact_secrets

    return {
        "command": redact_secrets(result.raw_command)[:DEBUG_LOG_LIMIT],
        "output": redact_secrets(result.raw_output)[:DEBUG_LOG_LIMIT],
        "success": result.success,
    }


@dataclass
class ConnectionCheck:
    """Hasil tes koneksi: CLI dan SNMP diuji TERPISAH, masing-masing boolean sendiri.

    DECISIONS "Audit fitur SmartOLT": status satu protokol tidak boleh ditentukan dari
    mencocokkan teks pesan protokol lain — itu bug nyata di SmartOLT. Setiap field di
    sini berasal dari percobaan protokolnya sendiri.
    """

    cli_ok: bool
    snmp_ok: bool
    cli_message: str = ""
    snmp_message: str = ""
    raw_command: str = ""
    raw_output: str = ""


@dataclass
class OltCard:
    """Satu kartu/board seperti dilaporkan `show card` (disimpan apa adanya ke olts.cards)."""

    slot: int
    cfg_type: str | None = None
    real_type: str | None = None
    port_count: int | None = None
    hardware_version: str | None = None
    software_version: str | None = None
    status: str | None = None
    cpu_pct: float | None = None
    ram_pct: float | None = None


@dataclass
class OltHealth:
    """Kesehatan OLT untuk tab Monitoring (PRD 3.4.7). cpu/ram = kartu main control."""

    cpu_pct: float | None = None
    ram_pct: float | None = None
    temperature_c: float | None = None
    uptime_seconds: int | None = None
    software_version: str | None = None
    cards: list[OltCard] = field(default_factory=list)
    uplink_ports: list[str] = field(default_factory=list)
    # Info sistem SNMP standar (sysName/sysLocation) — dibaca di siklus health yang sama,
    # bukan endpoint/job sendiri.
    sys_name: str | None = None
    sys_location: str | None = None
    # Sumber yang benar-benar terbaca siklus ini: cap waktu health per
    # sumber hanya maju bila sumbernya terbaca, supaya nilai lama satu
    # sumber tidak tampil segar karena sumber lain menjawab.
    cli_read: bool = False
    snmp_read: bool = False


@dataclass
class InterfaceStatus:
    """Satu port uplink fisik apa adanya dari perangkat (tab Interfaces, PRD 3.4.7 butir 2
    "edit port: auto-negotiation, speed, duplex"). Dibaca live, tidak disimpan ke DB.
    """

    name: str
    media: str | None = None
    pvid: int | None = None
    auto_nego: str | None = None  # "enable" | "disable"
    speed: str | None = None  # "auto" atau angka Mbps apa adanya
    duplex: str | None = None
    flow_ctrl: str | None = None
    admin_status: str | None = None
    link: str | None = None  # "up" | "down"



@dataclass
class OnuLiveDetail:
    """Hasil baca live satu ONU (PRD 3.4.6 tab Status / Running config / Info software).

    Semua field opsional: parser CLI sengaja toleran, field yang tidak ketemu tetap None
    supaya job "Cek ulang" tidak gagal hanya karena format keluaran berbeda sedikit.
    """

    phase_state: str | None = None
    status: str | None = None
    rx_power_dbm: float | None = None
    tx_power_dbm: float | None = None
    olt_rx_power_dbm: float | None = None
    temperature_c: float | None = None
    voltage_v: float | None = None
    distance_m: int | None = None
    software_version: str | None = None
    software_version_standby: str | None = None
    hardware_version: str | None = None
    online_duration_s: int | None = None
    running_config: str = ""
    raw_command: str = ""


@dataclass
class OnuReport:
    """Satu panel output diagnostik ONU (tombol Status / Running config / Info SW).

    `output` = teks final siap tampil (blok + judul), dirakit di backend supaya tidak ada
    formatter kedua di frontend. `view` = nama tombolnya.
    """

    view: str  # "status" | "running" | "software"
    output: str
    raw_command: str = ""


@dataclass
class UnconfiguredOnu:
    slot: int
    port: int
    serial_number: str
    onu_type: str | None = None

@dataclass
class AuthorizeRequest:
    slot: int
    port: int
    onu_id: int
    serial_number: str
    auth_type: str  # "sn" | "loid" | "password"
    # ZTE "onu <id> type <X> sn <sn>" needs the ONU's model string, not a fixed value — real
    # transcripts show "ALL-ONT" (generic/auto), "ONU-type-eth-4-pots-2-catv-0", "HG8245H5".
    # "ALL-ONT" works as a safe default when the exact model is unknown (e.g. discovery
    # didn't report one), but callers should pass through UnconfiguredOnu.onu_type when set.
    onu_type: str = "ALL-ONT"
    name: str = ""
    description: str | None = None
    loid: str | None = None
    password: str | None = None
    # Nama profile di device: upload = T-CONT, download = traffic (speed_profile_service
    # menamainya <profile>_UP / <profile>_DN saat push ke OLT).
    upload_profile: str | None = None
    download_profile: str | None = None
    vlan_id: int | None = None  # nomor VLAN 1..4094, bukan id baris tabel vlans

@dataclass
class ModifyRequest:
    slot: int
    port: int
    onu_id: int
    name: str | None = None
    # Nama profile di perangkat, dengan arah yang eksplisit (bukan line/srv lama):
    # upload -> tcont, download -> gemport traffic-limit, sama seperti authorize.
    upload_profile: str | None = None
    download_profile: str | None = None
    vlan_id: int | None = None

@dataclass
class OnuSnapshot:
    slot: int
    port: int
    onu_id: int
    serial_number: str
    status: str
    # `name`/`description` = dua field metadata yang MEMANG ada di interface ONU perangkat
    # (ZTE: baris `name ...` dan `description ...` di running-config). Diteruskan apa adanya;
    # pemetaan ke nama pelanggan/alamat/zone TIDAK ditebak di driver. None = stanza interface
    # ONU tidak ditemukan di running-config (tidak terbaca, kolom DB tidak disentuh);
    # "" = stanza terbaca tetapi barisnya tidak ada (perangkat memang tidak punya nilai).
    name: str | None = None
    description: str | None = None
    onu_type: str | None = None
    admin_state: str | None = None  # "enabled" | "disabled" (nilai enum onus.admin_state)
    # Dari stanza `pon-onu-mng` running-config; None = ONU tanpa PPPoE di perangkat.
    pppoe_username: str | None = None
    pppoe_password: str | None = None
    # Baris PPPoE ada tetapi pasangan tidak terbaca utuh: sinkron menahan
    # adopsi dan pengosongan WAN PPPoE siklus ini.
    pppoe_unreadable: bool = False
    # VLAN WAN nyata dari `flow 1 ... vlan N` di stanza `pon-onu-mng`; None = tidak dilaporkan.
    wan_vlan: int | None = None
    # Semua kandidat flow ber-ip-host; layer service memilih VLAN bertipe management.
    # None = stanza tidak terbaca atau parse ambigu (kolom DB tidak disentuh);
    # [] = stanza terbaca dan memang tidak ada kandidat (kolom DB boleh dikosongkan).
    management_ips: list[tuple[int, str, str | None]] | None = None
    # Stanza `pon-onu-mng` ONU ini ditemukan di running-config. Hanya bila True
    # ketiadaan PPPoE/flow WAN berarti "perangkat memang tidak punya", bukan
    # "tidak terbaca" — syarat mengosongkan kolom WAN saat sinkron.
    mng_read: bool = False
    # Indeks service-port nyata dari stanza interface running-config.
    # None = stanza tidak terbaca (kolom DB tidak disentuh); [] = stanza
    # terbaca dan memang tidak ada service-port.
    service_port_indices: list[int] | None = None
    # Akses Remote WAN dari `security-mgmt 1 ... ingress-type wan` stanza
    # pon-onu-mng: True = forward (terbuka), False = discard, None = tidak
    # ada barisnya (kolom DB tidak disentuh).
    wan_remote_access: bool | None = None


@dataclass
class OltInventory:
    """Isi nyata OLT yang dibaca read-only dalam satu sesi CLI: ONU yang sudah
    terdaftar (configured) + VLAN yang ada di perangkat.

    `state_total` = jumlah baris ONU pada pembacaan state perangkat;
    `state_unresolved` = baris state yang serialnya TIDAK berhasil dibaca
    (mis. baseinfo satu PON gagal). Keduanya penanda keutuhan snapshot:
    rekonsiliasi yang menghapus baris DB hanya boleh jalan bila
    state_total > 0 dan state_unresolved == 0.
    """

    onus: list[OnuSnapshot]
    vlan_ids: list[int]
    state_total: int = 0
    state_unresolved: int = 0

@dataclass
class OnuStatusSample:
    slot: int
    port: int
    onu_id: int
    status: str  # one of onus.status enum values
    # Serial perangkat pada posisi ini (walk OID serial yang sama
    # dengan metadata). None = driver tidak menyediakan serial
    # (sampel lama/fake): sinkron berjalan berbasis posisi seperti
    # sebelumnya. String kosong = posisi terbaca statusnya tetapi
    # serialnya tidak terbaca/ambigu: tidak terverifikasi, sinkron
    # melewati sampel ini. Serial terisi yang berbeda dari baris DB
    # pada posisi itu berarti posisi sedang dipakai ONU lain
    # (pindah/pertukaran belum teradopsi metadata): status tidak
    # boleh ditulis ke baris pasangan yang salah.
    serial_number: str | None = None

@dataclass
class OnuMetadataSample:
    """Metadata ONU dari SNMP (tabel 1012.3.28.1): nama, deskripsi, tipe, serial.

    Nilai string kosong berarti barisnya terbaca dan perangkat memang tidak
    punya nilai itu; ONU yang tidak muncul di tabel tidak menghasilkan sampel
    sama sekali (tidak terbaca), supaya pemanggil tidak mengosongkan data
    hanya karena barisnya absen. `description` None berarti baris deskripsi
    ONU itu absen dari tabelnya walau baris nama ada: tidak terbaca, kolom
    DB tidak disentuh (sama seperti `onu_type` None).
    """

    slot: int
    port: int
    onu_id: int
    name: str | None
    description: str | None
    onu_type: str | None
    serial_number: str | None


@dataclass
class PonPortInfo:
    slot: int
    port: int
    ifindex: int | None = None


@dataclass
class TrafficProfile:
    """One upload (T-CONT) or download (traffic) profile as the OLT reports it."""

    name: str
    direction: str  # "upload" | "download"
    kbps: int | None = None


@dataclass
class OnuProvisioning:
    """Provisioning satu ONU yang dibaca lewat SNMP (bukan CLI): profil kecepatan per arah,
    VLAN layanan, dan jarak. Nama profil dikembalikan APA ADANYA seperti di perangkat.
    """

    slot: int
    port: int
    onu_id: int
    upload_profile: str | None = None
    download_profile: str | None = None
    # Referensi profil arah ini ADA di perangkat tetapi namanya tidak
    # teresolusi katalog siklus ini: profil None berarti tidak terbaca,
    # bukan dicabut — cermin wajib mempertahankan tautan lama.
    upload_unresolved: bool = False
    download_unresolved: bool = False
    vlan_ids: list[int] = field(default_factory=list)
    distance_m: int | None = None


@dataclass
class OltProvisioning:
    """Satu kali baca SNMP untuk seluruh OLT: katalog profil perangkat + provisioning
    tiap ONU. Dipakai rantai onboarding supaya tidak ada walk per-PON berulang.
    """

    profiles: list["TrafficProfile"]
    onus: list[OnuProvisioning]
    # Bukti kelengkapan walk VLAN: jumlah baris service-port yang berhasil
    # ter-decode menjadi nomor VLAN sah siklus ini. Nol berarti walk VLAN
    # tidak terbaca (terpotong / semua nilai gagal decode), bukan "tidak
    # ada service-port": cermin VLAN wajib dilewati pada nol (DECISIONS.md).
    vlan_rows_decoded: int = 0
    # Baris referensi profil per arah yang berhasil ter-decode siklus ini
    # ({"download": n, "upload": n}). Nol pada arah berkatalog berarti
    # walk referensi arah itu tidak terbaca: cermin arah itu dilewati
    # supaya tautan semua ONU tidak terlepas massal. None = driver tidak
    # melaporkan hitungan (dianggap terbaca, perilaku lama).
    profile_ref_rows: dict[str, int] | None = None
    # Jangkauan tiap walk destruktif ({"download": ..., "upload": ...,
    # "vlan": ...}): posisi (slot, port, onu_id) baris TERAKHIR yang
    # dicapai walk itu dalam urutan walk (OID naik per PON lalu ONU).
    # Walk berjalan per PON berurutan, jadi PON sebelum jangkauan
    # terbukti dilewati utuh; PON jangkauan sendiri hanya utuh bila
    # tidak ada PON dikenal sesudahnya (walk berhenti di tengah PON itu
    # tidak bisa dibedakan dari berhenti di ujung tabel tanpa bukti
    # PON berikutnya). Nilai None per walk = walk tidak membaca baris
    # apa pun. Dict None = driver tidak melaporkan jangkauan
    # (perilaku lama: hanya penjaga global + hitungan item per PON).
    walk_reach: dict[str, tuple[int, int, int] | None] | None = None


@dataclass
class OpticalSample:
    slot: int
    port: int
    onu_id: int
    # Semantik sama OnuStatusSample.serial_number: None = driver
    # tidak menyediakan serial, "" = tidak terverifikasi, terisi =
    # serial perangkat pada posisi ini untuk verifikasi sebelum
    # nilai optik ditulis ke baris DB posisi itu.
    serial_number: str | None = None
    rx_power_dbm: float | None = None
    tx_power_dbm: float | None = None
    olt_rx_power_dbm: float | None = None
    temperature_c: float | None = None
    voltage_v: float | None = None
    bias_current_ma: float | None = None
