"""Fake bersama tes Detail ONU: driver/DB/job palsu + fixture CLI.

Dipakai test_onu_detail_c2 dan test_optical_clear_on_refresh.
Sebelumnya fake ini hidup di test_onu_detail_c2 dan berkas optik
mengimpornya dari modul tes lain: kegagalan koleksi satu berkas
menular ke berkas lain dan impor antar-modul tes only bekerja
pada mode impor prepend pytest. Modul ini not berkas tes
(tanpa awalan test_) supaya koleksi tiap berkas tes berdiri
sendiri (putaran 57).
"""

from app.drivers.types import DriverResult
from app.drivers.zte_c320 import _parse_equip, _parse_onu_detail_info
from app.models.onu import Onu

DETAIL_INFO = """
ONU interface: gpon-onu_1/4/1:11
Name: Rumah A
Type: F660
State: enable
Admin state: enable
Phase state: working
Channel: 1
OMCC state: OMCI
Config state: success
Authentic type: SN
Serial number: ZTEGC1234567
Password:
Online Duration: 3 day 04:31:22
ONU Distance: 1832 m
ONU RX power: -26.514(dbm)
ONU TX power: 2.113(dbm)
OLT RX power: -18.240(dbm)
Temperature: 43.50(C)
Supply Voltage: 3.28(V)
Software version: V1.2.3P4
Hardware version: V5.0
"""

ATTENUATION = """
OltRxOnuTx: -18.24(dbm)   Up   Rx : -18.24(dbm)
OnuRxOltTx: -26.51(dbm)   Down Rx : -26.51(dbm)
"""

EQUIP = """
Active software version   : V1.2.3P4
Standby software version  : V1.2.2P9
Hardware version          : V5.0
"""


class FakeDriver:
    """Mencatat panggilan; is not ada koneksi network sama sekali."""

    def __init__(self, success=True):
        self.success = success
        self.calls: list[tuple] = []

    async def fetch_onu_detail(self, slot, port, onu_id):
        self.calls.append(("fetch_onu_detail", slot, port, onu_id))
        detail = _parse_onu_detail_info(DETAIL_INFO)
        detail.software_version, detail.software_version_standby, detail.hardware_version = (
            _parse_equip(EQUIP, detail.hardware_version)
        )
        detail.running_config = "interface gpon-onu_1/4/1:11\n name Rumah A\n"
        detail.raw_command = "show gpon onu detail-info gpon-onu_1/4/1:11"
        return detail

    async def set_onu_vlan(self, slot, port, onu_id, old_vlan, new_vlan):
        self.calls.append(("set_onu_vlan", slot, port, onu_id, old_vlan, new_vlan))
        return self._result(f"flow 1 pri 0 vlan {new_vlan}")

    async def restore_factory(self, slot, port, onu_id):
        self.calls.append(("restore_factory", slot, port, onu_id))
        return self._result("restore factory")

    async def delete(self, slot, port, onu_id):
        self.calls.append(("delete", slot, port, onu_id))
        return self._result(f"no onu {onu_id}")

    def _result(self, command):
        return DriverResult(
            success=self.success, raw_command=command,
            raw_output="" if self.success else "%Error: command rejected",
            message="" if self.success else "OLT rejected command",
        )


class FakeJob:
    id = 42
    created_by = None
    olt_id = 8
    onu_id = 1

    def __init__(self, payload=None):
        self.payload = payload or {}


class FakeDb:
    def __init__(self, objects: dict | None = None):
        self.objects = objects or {}
        self.flushes = 0
        self.commits = 0

    async def get(self, model, pk, **_kw):
        found = self.objects.get((model.__name__, pk))
        if found is None and model.__name__ == "Olt":
            # Gate is_active di enqueue: default OLT aktif kecuali tes
            # menyisipkan baris Olt sendiri ke objects.
            from types import SimpleNamespace
            return SimpleNamespace(id=pk, is_active=True, deleted_at=None)
        return found

    async def flush(self):
        self.flushes += 1

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        pass

    @property
    def no_autoflush(self):
        # Cek bentrok dini authorize (putaran 182 C1) berjalan di
        # bawah no_autoflush: fake menjawab konteks kosong.
        import contextlib
        return contextlib.nullcontext()

    async def execute(self, _stmt):
        # Kapasitas default OLT satu kolom (putaran 587).
        _row = (128,) if "max_onu_per_port" in str(_stmt) else None

        class _Result:
            def first(self):
                return _row

            def all(self):
                return []

            def __iter__(self):
                return iter(())

            def scalars(self):
                return iter(())

            def scalar(self):
                return None

        return _Result()

    async def scalar(self, stmt):
        # Baca ulang identitas posisi sesudah CLI (putaran 26):
        # baris yang sama, identitas tidak berubah.
        if "onus" in str(stmt):
            from types import SimpleNamespace
            return SimpleNamespace(pon_port_id=3, onu_index=11,
                                   serial_number="ZTEGC1234567")
        if "vlans" in str(stmt):
            params = stmt.compile().params
            pk = next((v for v in params.values()
                       if isinstance(v, int) and not isinstance(v, bool)), None)
            row = self.objects.get(("Vlan", pk))
            if "for update" not in str(stmt).lower():
                # Nomor VLAN lama skalar (putaran 594).
                return row.vlan_id if row is not None else None
            # Bacaan master terkunci FOR SHARE (putaran 106): baris
            # yang sama dengan yang disisipkan tes lewat objects.
            return row
        return None


def _onu() -> Onu:
    return Onu(
        id=1, olt_id=8, pon_port_id=3, serial_number="ZTEGC1234567", onu_index=11,
        status="online", config_state="success", admin_state="enabled", vlan_id=None,
    )


def _pon():
    from app.models.olt import PonPort

    return PonPort(id=3, olt_id=8, slot=4, port=1)
