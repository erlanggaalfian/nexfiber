"""Fake bersama tes traffic LIVE ONU: counter SNMP palsu + patch service.

Dipakai test_onu_traffic dan test_round21_1550. Sebelumnya
test_round21_1550 mengimpor helper ini dari modul tes lain;
modul ini not berkas tes (tanpa awalan test_) supaya koleksi
tiap berkas tes berdiri sendiri (putaran 57).
"""

from app.models.user import User
from app.services import onu_traffic_service as svc

RX = svc.OID_OLT_RX_OCTETS   # OLT terima dari ONU = upload pelanggan
TX = svc.OID_OLT_TX_OCTETS   # OLT kirim ke ONU   = download pelanggan
IFINDEX = svc.encode_perf_ifindex(1, 6)  # PON 1/6
ONU_INDEX = 11


class Counter64(int):
    """Berperan sebagai tipe pysnmp Counter64: deteksi lebar counter lewat nama kelas."""


class Counter32(int):
    pass


def _fake_walk(rows: dict[str, list[tuple[str, object]]]):
    async def walk(self, base_oid: str, stop_oid=None):  # noqa: ANN001
        return rows.get(base_oid, [])

    return walk


def _rows(up: object, down: object, onu_index: int = ONU_INDEX,
          serial: object = "TEST0001") -> dict:
    # Baris serial posisi (putaran 103): bacaan traffic kini
    # memverifikasi serial device pada posisi sebelum counter
    # dijawab sebagai traffic ONU ini.
    serial_prefix = f"{svc.OID_ONU_SERIAL}.{svc.encode_pon_ifindex(1, 6)}"
    return {
        f"{RX}.{IFINDEX}": [(f"{RX}.{IFINDEX}.{onu_index}", up)],
        f"{TX}.{IFINDEX}": [(f"{TX}.{IFINDEX}.{onu_index}", down)],
        serial_prefix: [(f"{serial_prefix}.{onu_index}", serial)],
    }


# --- pembacaan sample lewat service (DB + SNMP dipalsukan) ---

def _test_user(role: str = "admin") -> User:
    """User asli (belum disimpan) supaya rbac.scope_olt_ids benar-benar dijalankan."""
    u = User(username="t_traffic", full_name="t", password_hash="x", role=role)
    u.id = 7
    return u


class _FakeOnu:
    def __init__(self, serial="TEST0001", onu_index=ONU_INDEX, olt_id=1, onu_id=42):
        self.id = onu_id
        self.serial_number = serial
        self.onu_index = onu_index
        self.olt_id = olt_id


class _FakeOlt:
    host = "192.0.2.10"
    snmp_community_enc = b"enc"
    snmp_port = 161
    deleted_at = None
    id = 1


class _FakeDb:
    """Cukup for service: `db.get(Olt, id)` saja.

    commit ada sejak putaran 38 (E-02): service mengakhiri transaksi
    resolusi sebelum SNMP, fake memodelkan kontrak sesi itu."""

    def __init__(self, olt=None):
        self._olt = olt
        self.commits = 0

    async def get(self, _model, _pk):
        return self._olt

    async def commit(self):
        self.commits += 1


def _patch(monkeypatch, *, row, rows=None, olt=_FakeOlt()):
    async def get_traffic_target(_db, _serial, _scope):
        if row is None:
            return None
        onu, _name, slot, port = row
        return (onu.id, onu.serial_number, onu.onu_index, onu.olt_id,
                slot, port, olt.host, olt.snmp_port, olt.snmp_community_enc,
                getattr(olt, "is_active", True), olt.deleted_at,
                getattr(olt, "snmp_version", "2c"))

    monkeypatch.setattr("app.repositories.onu_repo.get_traffic_target",
                        get_traffic_target)
    monkeypatch.setattr(svc, "decrypt_credential", lambda _b, _label=None: "public")
    monkeypatch.setattr(
        "app.drivers.transport.snmp.SnmpTransport.bulkwalk", _fake_walk(rows or {})
    )
    # GET daun (putaran 20) menjawab None di fake ini supaya jalur
    # bulkwalk yang dipaku tes-tes ini tetap yang berjalan.
    async def _get_none(_self, _oid):
        return None

    monkeypatch.setattr("app.drivers.transport.snmp.SnmpTransport.get", _get_none)
    svc._sample_cache.clear()
    svc._sample_locks.clear()
    svc._live_cache.clear()
    svc._live_locks.clear()
    svc._live_prev.clear()
    svc._leaf_unsupported.clear()
    return _FakeDb(olt)


def _row(onu=None, slot=1, port=6):
    return (onu or _FakeOnu(), "OLT8", slot, port)
