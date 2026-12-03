"""pysnmp async bulkwalk wrapper (PRD 4.3, 4.4). One bulkwalk = one round-trip per OID
table regardless of ONU count, which is why sync_onu_status can run every 1 minute.
"""

import time

from pysnmp.hlapi.asyncio import (
    CommunityData,
    ContextData,
    ObjectIdentity,
    ObjectType,
    SnmpEngine,
    UdpTransportTarget,
    bulkCmd,
)

from app.core.exceptions import DriverError

# Batas kewajaran satu walk: tabel terbesar yang dikenal (optical/provisioning
# OLT 32 PON) berorde ribuan baris. Agen perangkat yang rusak bisa mengulang
# halaman yang sama selamanya; tanpa batas ini loop di bawah tidak pernah
# selesai dan job menggantung sambil menumpuk baris duplikat di memori.
MAX_WALK_ROWS = 200_000
MAX_WALK_ROUNDS = 20_000
# Batas waktu TOTAL satu walk. Batas baris/putaran saja tidak cukup:
# agen yang meneteskan 25 baris tiap ~10 detik (timeout+retry per
# putaran) tetap "maju" tetapi walk-nya berjalan berjam-jam sampai
# batas keras job 30 menit membunuhnya, dan selama itu job sinkron
# menit berikutnya tertahan anti-tumpuk. Walk sah terlama terukur
# ~12 detik (tabel optical WNG); 180 detik margin besar di atasnya.
MAX_WALK_SECONDS = 180.0


def _in_subtree(oid: str, base_oid: str) -> bool:
    """OID berada di bawah base_oid pada batas komponen.

    Perbandingan awalan string polos salah: base "...1.1.4" adalah awalan
    string dari "...1.1.40.1" padahal itu tabel lain. Baris dari tabel
    sebelah yang lolos akan dipotong suffix-nya oleh pemanggil menjadi
    posisi karangan.
    """
    return oid == base_oid or oid.startswith(base_oid + ".")


class SnmpTransport:
    def __init__(self, host: str, community: str, port: int = 161, version: str = "2c") -> None:
        self._auth = CommunityData(community, mpModel=1 if version == "2c" else 0)
        self._host = host
        self._port = port

    async def bulkwalk(self, base_oid: str) -> list[tuple[str, object]]:
        """Walk every OID under base_oid, returning (oid_string, value) pairs.

        BUG NYATA (worker produksi, 26-10-2026): SnmpEngine dibuat sekali di __init__ dan
        membuka satu socket UDP yang TIDAK PERNAH ditutup. build_driver() memanggil
        SnmpTransport() untuk SETIAP job, jadi tiap job sync (≥2 per menit) membocorkan 1 fd.
        Setelah ~1 hari proses worker menyentuh batas 1024 fd (terukur: 1021 fd, 1012 socket
        UDP) dan SEJAK ITU setiap job gagal: SnmpEngine() tidak bisa lagi membuka file MIB
        -> "No module __SNMP-FRAMEWORK-MIB loaded". Dampak ke UI: job diagnostik Detail ONU
        gagal, pesan 409 "Pembacaan untuk ONU ini masih berjalan" bertahan lama karena job
        menggantung di retry/backoff.
        Karena itu engine dibuat PER walk dan dispatcher-nya ditutup di `finally` — socket
        dilepas walau walk gagal/di-cancel. Engine tidak bisa dipakai ulang setelah
        closeDispatcher() (pysnmp: "No suitable transport domain"), jadi jangan di-cache.
        """
        engine = SnmpEngine()
        try:
            # Default pysnmp (timeout=1s, retries=5) terlalu galak untuk OLT produksi:
            # terukur di OLT WNG (247 ONU, 2026-10-26) satu bulkwalk tabel optical butuh
            # 9-12 detik untuk ~10 round-trip, dan agen SNMP C320 kadang menjawab > 1 detik
            # per permintaan -> job sync_olt_metrics gagal "No SNMP response received before
            # timeout" dan histori sinyal berhenti terisi. 3 detik memberi ruang jeda agen
            # tanpa menggantung job; retries diturunkan supaya total waktu buruk tidak naik.
            target = UdpTransportTarget((self._host, self._port), timeout=3, retries=3)
            results: list[tuple[str, object]] = []
            obj = ObjectType(ObjectIdentity(base_oid))
            previous_last: str | None = None
            deadline = time.monotonic() + MAX_WALK_SECONDS
            for _round in range(MAX_WALK_ROUNDS):
                if time.monotonic() > deadline:
                    raise DriverError(
                        f"SNMP walk {base_oid} melebihi {MAX_WALK_SECONDS:.0f} detik; "
                        "agen perangkat diduga rusak")
                error_indication, error_status, _error_index, var_binds = await bulkCmd(
                    engine,
                    self._auth,
                    target,
                    ContextData(),
                    0,
                    25,
                    obj,
                    lexicographicMode=False,
                )
                if error_indication or error_status:
                    # Raise, not break: an unreachable OLT must fail the job, not look like
                    # "0 ONUs".
                    reason = error_indication or error_status
                    raise DriverError(f"SNMP walk {base_oid} failed: {reason}")
                if not var_binds:
                    break
                # pysnmp 6.x bulkCmd: var_binds = list baris, tiap baris list berisi 1 tuple
                # (oid, value). Pakai SEMUA baris balasan (25 per round-trip), bukan hanya baris
                # pertama -- tabel besar (WNG, 32 PON) jadi ratusan kali lebih cepat.
                last = None
                done = False
                for row in var_binds:
                    if not row:
                        continue
                    oid, value = row[0]
                    if type(value).__name__ in (
                            "EndOfMibView", "NoSuchObject", "NoSuchInstance"):
                        # Agen menandai akhir tabel dengan varbind exception
                        # ber-OID sama seperti baris terakhir: tanpa saringan
                        # ini baris exception ikut terkumpul sebagai data
                        # dan putaran berikutnya gagal "tidak maju".
                        done = True
                        break
                    if not _in_subtree(str(oid), base_oid):
                        done = True
                        break
                    results.append((str(oid), value))
                    last = oid
                if done or last is None:
                    break
                if len(results) > MAX_WALK_ROWS:
                    raise DriverError(
                        f"SNMP walk {base_oid} melebihi {MAX_WALK_ROWS} baris; "
                        "agen perangkat diduga rusak")
                if str(last) == previous_last:
                    # Agen mengembalikan halaman yang sama: walk tidak maju.
                    # Gagal jujur (job retry) lebih baik daripada loop
                    # selamanya menumpuk duplikat.
                    raise DriverError(
                        f"SNMP walk {base_oid} tidak maju dari {last}; "
                        "agen perangkat diduga rusak")
                previous_last = str(last)
                obj = ObjectType(ObjectIdentity(last))
            else:
                raise DriverError(
                    f"SNMP walk {base_oid} melebihi {MAX_WALK_ROUNDS} putaran; "
                    "agen perangkat diduga rusak")
            return results
        finally:
            dispatcher = engine.transportDispatcher
            if dispatcher is not None:
                dispatcher.closeDispatcher()
