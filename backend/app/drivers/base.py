from abc import ABC, abstractmethod

from app.core.exceptions import NotSupportedError
from app.drivers.types import (
    AuthorizeRequest,
    ConnectionCheck,
    DriverResult,
    InterfaceStatus,
    ModifyRequest,
    OltHealth,
    OltInventory,
    OltProvisioning,
    OnuLiveDetail,
    OnuMetadataSample,
    OnuReport,
    OnuStatusSample,
    OpticalSample,
    PonPortInfo,
    TrafficProfile,
    UnconfiguredOnu,
)


class OltDriver(ABC):
    """Vendor-agnostic contract (PRD 4.3). MVP ships a ZTE implementation only; CDATA
    remains Phase 2. TR-069 profile push joined the contract 2026-12-04
    (ZTE implementation proven in SmartOLT production).
    """

    vendor: str
    model: str
    port_range: tuple[int, int]
    capabilities: set[str]  # e.g. {"snmp_rx", "cli_rx", "tr069_profile", "wan_config"}

    @abstractmethod
    async def test_connection(self) -> ConnectionCheck:
        """CLI dan SNMP diuji terpisah; satu boolean per protokol (lihat ConnectionCheck)."""

    @abstractmethod
    async def fetch_health(self) -> OltHealth:
        """CPU/RAM/temperature/uptime/versi/kartu untuk tab Monitoring (PRD 3.4.7)."""

    @abstractmethod
    async def set_vlan_ports(self, vlan_id: int, ports: dict[str, str],
                             removed_ports: tuple[str, ...] = ()) -> DriverResult:
        """{nama_port: "tagged"|"untagged"} di port uplink; `removed_ports`
        dicabut keanggotaan VLAN-nya dari port tersebut."""

    @abstractmethod
    async def set_pon_admin(self, slot: int, port: int, enabled: bool) -> DriverResult:
        """Aktif/nonaktif admin satu port PON; sukses hanya sesudah
        keadaan terbaca ulang dari device sesuai tujuan."""

    @abstractmethod
    async def fetch_interfaces(self, force: bool = False) -> list[InterfaceStatus]:
        """Status live tiap port uplink fisik untuk tab Interfaces (PRD 3.4.7)."""

    @abstractmethod
    async def set_port_config(self, port: str, auto_nego: str, speed: str | None,
                              duplex: str | None) -> DriverResult:
        """Auto-negotiation/speed/duplex satu port uplink. auto_nego="enable" mengabaikan
        speed/duplex (device yang menentukan).
        """

    @abstractmethod
    async def list_unconfigured(self) -> list[UnconfiguredOnu]: ...

    @abstractmethod
    async def authorize(self, req: AuthorizeRequest) -> DriverResult: ...

    @abstractmethod
    async def modify(self, req: ModifyRequest) -> DriverResult: ...

    @abstractmethod
    async def delete(self, slot: int, port: int, onu_id: int,
                     expected_serial: str | None = None) -> DriverResult: ...

    @abstractmethod
    async def set_state(self, slot: int, port: int, onu_id: int, enabled: bool) -> DriverResult: ...

    @abstractmethod
    async def reboot(self, slot: int, port: int, onu_id: int) -> DriverResult: ...

    async def set_tr069_profile(self, slot: int, port: int, onu_id: int, *,
                                acs_url: str | None,
                                username: str | None = None,
                                password: str | None = None,
                                mgmt_vlan: int | None = None,
                                mgmt_priority: int = 2,
                                vlan_mode: str = "management",
                                internet_vlan: int | None = None) -> DriverResult:
        """Dorong/lepas profil TR-069 (acs_url None = nonaktifkan).

        Bawaan: tidak didukung vendor ini (501 jujur, sintaks tidak
        dikarang). Implementasi ZTE memakai sintaks produksi SmartOLT.
        """
        raise NotSupportedError(
            "TR-069 profile is not supported by this vendor driver yet")

    async def set_mgmt_ip_host(self, slot: int, port: int, onu_id: int, *,
                               mode: str, vlan: int | None = None,
                               ip: str | None = None,
                               netmask: str | None = None,
                               gateway: str | None = None,
                               profile: str | None = None,
                               wan_remote: bool = False) -> DriverResult:
        """IP Manajemen upsert terhadap keadaan device.

        Bawaan: tidak didukung vendor ini (501 jujur). Implementasi ZTE
        membaca running-config ONU lalu mengirim selisihnya saja.
        """
        raise NotSupportedError(
            "Management IP is not supported by this vendor driver yet")

    async def set_onu_mode_omci(self, slot: int, port: int, onu_id: int, *,
                                onu_mode: str, wan_mode: str,
                                wan_vlan: int, old_vlan: int | None = None,
                                pppoe_username: str | None = None,
                                pppoe_password: str | None = None,
                                wan_ip: str | None = None,
                                subnet_mask: str | None = None,
                                gateway: str | None = None,
                                dns: str | None = None,
                                wan_remote: bool = False) -> DriverResult:
        """Mode ONU + Setup WAN lewat OMCI upsert.

        Bawaan: tidak didukung vendor ini (501 jujur). Implementasi ZTE
        memakai sintaks produksi SmartOLT (pppoe 1, ip-host 1).
        """
        raise NotSupportedError(
            "OMCI ONU mode is not supported by this vendor driver yet")

    @abstractmethod
    async def fetch_inventory(self) -> OltInventory: ...

    @abstractmethod
    async def fetch_onu_status(self) -> list[OnuStatusSample]: ...

    @abstractmethod
    async def fetch_onu_metadata(self) -> list[OnuMetadataSample]:
        """Nama, deskripsi, tipe, dan serial SETIAP ONU, satu kali baca untuk
        seluruh OLT (SNMP-first). Untuk sinkron metadata cepat berkala;
        inventaris CLI tetap jalur rekonsiliasi penuh dan cadangan bila
        pembacaan ini gagal.
        """

    @abstractmethod
    async def fetch_optical(self, slot: int | None, port: int | None) -> list[OpticalSample]: ...

    @abstractmethod
    async def fetch_provisioning(self) -> OltProvisioning:
        """Profil speed terpakai + VLAN service-port + jarak SETIAP ONU, satu kali baca
        untuk seluruh OLT (SNMP-first; jangan per-PON/per-ONU). Dipakai onboarding_sync.
        """

    @abstractmethod
    async def backup_config(self) -> str: ...

    @abstractmethod
    async def save_config(self) -> DriverResult:
        """Simpan running-config ke startup-config di device (`write`).

        Sukses hanya bila device benar-benar menyelesaikan penyimpanan
        (tanda selesai device terbaca), bukan sekadar perintah terkirim.
        """

    @abstractmethod
    async def list_pon_ports(self) -> list[PonPortInfo]: ...

    async def fetch_snmp_communities(self) -> tuple[str | None, str | None]:
        """Community SNMP (baca, tulis) dari konfigurasi device via CLI.

        Non-abstrak: driver tanpa kemampuan ini menjawab (None, None)
        dan pemanggil meminta operator mengisi manual.
        """
        return None, None

    async def ensure_snmp_communities(
            self, snmp_port: int = 161,
            snmp_version: str = "2c",
            allow_create: bool = True) -> tuple[str | None, str | None, bool, bool, bool | None]:
        """Community SNMP device: (baca, tulis, dibuat, terverifikasi,
        tulis_terverifikasi).

        Driver tanpa kemampuan ini menjawab (None, None, False,
        False, None) dan pemanggil meminta operator mengisi manual.
        allow_create=False (beku tulis, putaran 300): driver hanya
        membaca community yang sudah ada dan tidak mengirim
        perintah konfigurasi apa pun.
        """
        return None, None, False, False, None

    async def fetch_pon_oper_states(self) -> dict[tuple[int, int], str | None]:
        """ifOperStatus per PON {(slot, port): "up"|"down"|None tidak terbaca}.

        Non-abstrak (default {}) supaya FakeDriver di tes lama tidak wajib mengisi;
        implementasi ZTE ada di zte_c320. sync_service tetap memanggil lewat getattr
        sebagai jaring pengaman untuk driver/fake yang lebih lama lagi.
        """
        return {}

    async def verify_onu_serial(self, slot: int, port: int, onu_id: int,
                                expected_serial: str) -> str:
        """Verifikasi serial fisik penghuni posisi sebelum perintah tulis.

        Mengembalikan "ok" (serial cocok), "absent" (posisi terbukti
        kosong dari bacaan yang terbaca utuh), "mismatch" (posisi
        dipakai serial lain), "unverified" (serial posisi tidak
        terbaca), atau "legacy" (driver tidak menyediakan verifikasi).
        Jalur tulis berbasis posisi wajib memanggil ini sebelum
        perintah tulis pertama: ONU fisik bisa diganti di posisi yang
        sama sebelum inventaris menyadarinya, dan perintah delete/
        reboot/modify untuk baris lama tidak boleh mengenai ONU
        pengganti (putaran 107 D1). Default "legacy" supaya
        FakeDriver tes lama tidak wajib mengisi; driver ZTE
        mengimplementasikannya lewat baseinfo PON.
        """
        return "legacy"

    @abstractmethod
    async def list_onu_ids(self, slot: int, port: int) -> list[int]:
        """ONU IDs currently configured on one PON, read live (authorize picks a free one)."""

    @abstractmethod
    async def fetch_onu_detail(self, slot: int, port: int, onu_id: int) -> OnuLiveDetail:
        """Baca live satu ONU untuk halaman Detail ONU (PRD 3.4.6): optical, jarak,
        versi software/hardware dan running-config read-only.
        """

    @abstractmethod
    async def fetch_onu_status_report(self, slot: int, port: int, onu_id: int) -> OnuReport:
        """Laporan read-only 9 blok untuk tombol `Status` di Detail ONU."""

    async def fetch_onu_ip_host(self, slot: int, port: int, onu_id: int) -> tuple[str, str, str]:
        """Tripel (laporan `show gpon remote-onu ip-host`, `show onu running config`,
        serial posisi), read-only, satu sesi CLI: laporan memuat IP per blok
        `Host ID`, running-config memuat pemetaan `ip-host N` -> VLAN untuk
        verifikasi (lihat `parse_current_ip`), dan serial posisi (semantik
        parse_detail_serial: "" = tidak terverifikasi) wajib diverifikasi
        pemanggil sebelum IP ditulis ke baris DB (putaran 107 D2).
        # ponytail: default non-abstrak supaya FakeDriver di tes tidak wajib mengisi;
        # naikkan jadi @abstractmethod saat vendor selain ZTE muncul."""
        raise NotSupportedError(
            f"{self.vendor} {self.model} does not support reading ONU IP yet")

    @abstractmethod
    async def fetch_onu_running_config(self, slot: int, port: int, onu_id: int) -> OnuReport:
        """Running-config ONU 3 blok (registrasi + interface + pon-onu-mng), read-only.

        Isi bisa memuat kredensial pelanggan: pemanggil wajib sudah memeriksa role.
        """

    @abstractmethod
    async def fetch_onu_software_report(self, slot: int, port: int, onu_id: int) -> OnuReport:
        """Info hardware/software + kemampuan ONU untuk tombol `Info SW`, read-only."""

    @abstractmethod
    async def set_onu_vlan(self, slot: int, port: int, onu_id: int, old_vlan: int | None,
                           new_vlan: int) -> DriverResult:
        """Pindahkan ONU ke VLAN lain; old_vlan dibutuhkan untuk mencabut flow yang lama."""

    @abstractmethod
    async def restore_factory(self, slot: int, port: int, onu_id: int) -> DriverResult:
        """Reset ONU ke setelan pabrik (aksi destruktif, selalu lewat job + konfirmasi UI)."""

    async def run_onu_commands(self, commands: list[str], *,
                               tolerated: frozenset[str] = frozenset()) -> DriverResult:
        """Kirim satu blok perintah config ONU yang sudah dibangun pemanggil.

        Dipakai aksi/konfigurasi ONU (modal SmartOLT) supaya setiap kind tidak perlu
        method driver sendiri: pembangun perintahnya per-vendor, pengirimannya satu pintu.
        Driver yang belum mendukung menolaknya.
        """
        raise NotSupportedError(f"{self.vendor} {self.model} does not support this ONU action yet")


    @abstractmethod
    async def create_vlan(self, vlan_id: int, description: str | None) -> DriverResult: ...

    @abstractmethod
    async def delete_vlan(self, vlan_id: int) -> DriverResult: ...

    @abstractmethod
    async def create_traffic_profile(
        self, name: str, direction: str, kbps: int
    ) -> DriverResult:
        """Satu profile T-CONT (upload) atau traffic (download) di device, per arah."""

    @abstractmethod
    async def list_traffic_profiles(self) -> list[TrafficProfile]: ...
