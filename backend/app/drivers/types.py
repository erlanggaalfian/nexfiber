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
    # Sesi CLI teracuni kegagalan ini (timeout/putus tengah perintah,
    # putaran 242): sesi tidak boleh dipakai perintah berikutnya.
    # Penolakan perangkat tetap False.
    session_poisoned: bool = False
    # Finalisasi sinyal teracuni (putaran 245): True berarti thread
    # transport belum terbukti berakhir sesudah disconnect berbatas,
    # jadi worker/service menahan penulis berikutnya selama jendela
    # zombie. Hasil dibuat sebelum disconnect berjalan, jadi
    # bawaannya True (konservatif) dan transport memfinalisasinya
    # lewat register_poisoned di akhir disconnect(): disconnect
    # tuntas + thread berakhir membuktikan tidak ada zombie.
    # Hanya bermakna bila session_poisoned True.
    disconnect_incomplete: bool = True
    # Peta akhir service-port (indeks -> VLAN) sesudah aksi
    # attached-VLAN sukses (putaran 295): service menulis balik
    # indeks/VLAN persis peta ini, bukan rentang 1..N karangan
    # yang menukar ikatan vport manajemen. None = aksi tidak
    # melaporkan peta (jalur lama).
    attached_service_ports: dict[int, int] | None = None
    # True hanya bila attached-VLAN gagal DAN pemulihan keadaan
    # asal tidak terbukti (item 9): peta di atas adalah keadaan
    # aktual sebagian perangkat, service wajib menulisnya balik
    # dan menandai config_state failed, bukan tetap mengklaim
    # daftar lama success. Gagal yang terpulihkan utuh False
    # dengan peta asal.
    attached_partial: bool = False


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
    # Sesi CLI benar-benar terbuka siklus ini (connect diterima
    # perangkat), terpisah dari cli_read yang menuntut ketiga
    # perintah ter-parse: sesi yang terbuka tetapi satu perintahnya
    # ditolak tetap sesi yang dipegang, sedangkan connect yang
    # ditolak bukan sesi sama sekali. Hasil job metrik membawa
    # penanda ini supaya bukti "sesi CLI lain aktif" worker tidak
    # lahir dari siklus yang tidak pernah membuka sesi (putaran 170).
    cli_connected: bool = False


@dataclass
class InterfaceStatus:
    """Satu port uplink fisik apa adanya dari device (tab Interfaces, PRD 3.4.7 butir 2
    "edit port: auto-negotiation, speed, duplex"). Dibaca live, tidak disimpan ke DB.

    Field stanza (description/mtu/mode/tagged/untagged) dibaca live
    dari `show running-config interface <nama>` pada bacaan yang
    sama, bukan dari cadangan konfigurasi: cadangan bisa basi dan
    daftar VLAN-nya tidak lengkap (keluhan pemilik 2026-12-08).
    `actual_speed_mbps` adalah speed terukur saat tautan up
    (SNMP ifHighSpeed), terpisah dari `speed` konfigurasi
    port-status ("auto" atau angka paksaan). Baris smartgroup
    (LACP) memakai kind="smartgroup" dengan members terisi;
    port fisik anggota membawa lacp_group/lacp_mode.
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
    description: str | None = None
    mtu: int | None = None
    mode: str | None = None
    tagged_vlans: str | None = None
    untagged_vlans: str | None = None
    actual_speed_mbps: int | None = None
    kind: str = "physical"  # "physical" | "smartgroup"
    lacp_group: int | None = None
    lacp_mode: str | None = None
    members: list[str] | None = None
    # Stanza port ini terbaca utuh (termasuk daftar VLAN-nya
    # dapat dipercaya): penanda internal service untuk sinkron
    # keanggotaan VLAN per port ke DB; stanza gagal terbaca
    # tidak boleh menyimpulkan port tidak membawa VLAN apa pun.
    stanza_read: bool = False



@dataclass
class OnuLiveDetail:
    """Hasil baca live satu ONU (PRD 3.4.6 tab Status / Running config / Info software).

    Semua field opsional: parser CLI sengaja toleran, field yang tidak ketemu tetap None
    supaya job "Cek ulang" tidak gagal hanya karena format keluaran berbeda sedikit.
    """

    # Serial perangkat pada posisi yang dibaca, untuk verifikasi
    # identitas sebelum layanan menulis hasil baca ke baris DB
    # (putaran 104 D1). None: driver tidak menyediakannya (jalur
    # legacy berbasis posisi). "": label ada tetapi tidak terbaca
    # sah — identitas tidak terverifikasi. Selain itu serial
    # kanonis. Semantik sama dengan serial_verdict.
    serial_number: str | None = None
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
    # Serial perangkat dari blok detail-info laporan ini, semantik
    # sama dengan OnuLiveDetail.serial_number: layanan memverifikasi
    # identitas posisi sebelum menampilkan/menyinkronkan laporan
    # (putaran 104 D1). View software tidak membaca detail-info
    # sehingga tetap None (legacy).
    serial_number: str | None = None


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
    # Templat penuh authorize/replace (2026-12-11): konfigurasi
    # manajemen + TR-069 seperti templat SmartOLT produksi
    # (tcont 2/gemport 2/service-port 2 VLAN manajemen, flow,
    # bind iphost/veip, ip-host 2 DHCP, dhcp-ip ethuni,
    # security-mgmt LAN 998/999, tr069-mgmt). Diisi service
    # dari VLAN manajemen efektif OLT, profil tcont manajemen
    # katalog, dan profil TR-069 default; kosong berarti blok
    # templat tidak dikirim (OLT tanpa VLAN manajemen).
    mgmt_vlan: int | None = None
    mgmt_profile: str | None = None
    # Mode IP Manajemen templat: dhcp (bawaan) | static |
    # inactive (tanpa infrastruktur manajemen dan TR-069,
    # hanya bawaan OMCI flow 1/binds/dhcp-ip/security LAN).
    mgmt_mode: str = "dhcp"
    mgmt_ip: str | None = None
    mgmt_subnet_mask: str | None = None
    mgmt_gateway: str | None = None
    wan_remote: bool = False
    tr069_acs_url: str | None = None
    tr069_username: str | None = None
    tr069_password: str | None = None
    tr069_priority: int = 2
    eth_port_count: int = 4

@dataclass
class ModifyRequest:
    slot: int
    port: int
    onu_id: int
    name: str | None = None
    # Nama profile di perangkat, dengan arah yang eksplisit (bukan line/srv lama):
    # upload -> tcont, download -> gemport traffic-limit, sama seperti authorize.
    # VLAN sengaja BUKAN field di sini: modify tidak pernah
    # menerapkannya (perubahan VLAN lewat set_onu_vlan), dan field
    # yang diam-diam tidak diterapkan menjanjikan kontrak palsu
    # ke pemanggil masa depan (putaran 104 D14).
    upload_profile: str | None = None
    download_profile: str | None = None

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
    # Baris `flow 1` ada tetapi VLAN-nya tidak ter-resolve (berbentuk
    # flow tetapi rusak/berkonflik): sinkron menahan pengosongan
    # wan_vlan siklus ini, pola pppoe_unreadable (putaran 212 D1).
    wan_vlan_unreadable: bool = False
    # Semua kandidat flow ber-ip-host; layer service memilih VLAN bertipe management.
    # None = stanza tidak terbaca atau parse ambigu (kolom DB tidak disentuh);
    # [] = stanza terbaca dan memang tidak ada kandidat (kolom DB boleh dikosongkan).
    # Kandidat (VLAN, mode, IP, mask, gateway, DNS) per flow;
    # trio hanya terisi pada mode static (putaran 282).
    management_ips: list[tuple[int, str, str | None, str | None, str | None, str | None]] | None = None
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
    terdaftar (configured) + VLAN yang ada di device.

    `state_total` = jumlah baris ONU pada pembacaan state device;
    `state_unresolved` = baris state yang serialnya TIDAK berhasil dibaca
    (mis. baseinfo satu PON gagal). Keduanya penanda keutuhan snapshot:
    rekonsiliasi yang menghapus baris DB hanya boleh jalan bila
    state_total > 0 dan state_unresolved == 0.
    """

    onus: list[OnuSnapshot]
    vlan_ids: list[int]
    state_total: int = 0
    state_unresolved: int = 0
    # Keanggotaan VLAN per port uplink hasil inversi stanza
    # running-config: vlan_id -> {nama port: "tagged"|"untagged"}.
    # None = stanza uplink tidak terbaca utuh pada snapshot ini
    # (sinkron ke DB dilewati); dict (termasuk kosong) = terbaca.
    uplink_vlan_ports: dict[int, dict[str, str]] | None = None
    # Nama port uplink fisik yang stanzanya terbaca, untuk
    # daftar nama port OLT di DB (drawer Port dan strip
    # kesehatan tidak bergantung nama SNMP ifDescr).
    uplink_port_names: list[str] | None = None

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

    Nilai string kosong berarti barisnya terbaca dan device memang tidak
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
    """Provisioning satu ONU yang dibaca lewat SNMP (bukan CLI): speed profile per arah,
    VLAN layanan, dan jarak. Nama profil dikembalikan APA ADANYA seperti di device.
    """

    slot: int
    port: int
    onu_id: int
    # Semantik sama OnuStatusSample.serial_number: None = driver
    # tidak menyediakan serial, "" = tidak terverifikasi, terisi =
    # serial perangkat pada posisi ini. Cermin provisioning wajib
    # memverifikasinya sebelum profil/VLAN posisi ini ditulis ke
    # baris DB-nya (putaran 90).
    serial_number: str | None = None
    upload_profile: str | None = None
    download_profile: str | None = None
    # Referensi profil arah ini ADA di perangkat tetapi namanya tidak
    # teresolusi katalog siklus ini: profil None berarti tidak terbaca,
    # bukan dicabut — cermin wajib mempertahankan tautan lama.
    upload_unresolved: bool = False
    download_unresolved: bool = False
    # Baris VLAN service-port posisi ini ADA tetapi tidak terbaca
    # (suffix rusak teratribusi ke posisi ini, atau nilai gagal
    # decode): vlan_ids parsial/kosong bukan bukti semua VLAN
    # dicabut — cermin wajib mempertahankan daftar dan VLAN utama
    # lama (putaran 107 D6).
    vlan_unresolved: bool = False
    vlan_ids: list[int] = field(default_factory=list)
    distance_m: int | None = None


@dataclass
class OltProvisioning:
    """Satu kali baca SNMP untuk seluruh OLT: katalog profil device + provisioning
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
    # Baris katalog profil SNMP bersuffix sah tetapi nama tidak
    # sah per arah ({"upload": n, "download": n}): katalog arah
    # itu parsial siklus ini. Nama tidak sah tetap tidak masuk
    # master dan referensinya unresolved, tetapi penanda ini
    # membuat kepartialan itu tercatat di hasil sinkron, bukan
    # hilang diam-diam di balik hitungan profil yang lebih
    # kecil (putaran 305 D7). None = driver tidak melaporkan.
    profile_catalog_invalid_rows: dict[str, int] | None = None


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
    # True = bacaan Rx ONU siklus ini tidak diketahui (baris
    # walk hilang atau nilai rusak, putaran 390 item 10),
    # berbeda dari rx_power_dbm None sentinel eksplisit
    # "perangkat melaporkan tidak terukur": konsumen
    # mempertahankan Rx tersimpan, bukan mengosongkannya
    # seolah sentinel. Cermin olt_rx_unknown di bawah.
    rx_unknown: bool = False
    # True = bacaan Rx OLT siklus ini berkonflik/tidak terbaca
    # (putaran 295) atau baris walk-nya hilang/rusak (putaran
    # 390), berbeda dari olt_rx_power_dbm None sentinel
    # "perangkat melaporkan tidak terukur": konsumen
    # mempertahankan Rx OLT tersimpan, bukan
    # mengosongkannya seolah sentinel.
    olt_rx_unknown: bool = False
    temperature_c: float | None = None
    voltage_v: float | None = None
    bias_current_ma: float | None = None
