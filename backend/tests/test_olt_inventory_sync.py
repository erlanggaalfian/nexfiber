"""Regresi bug "inventory OLT selalu kosong" (OLT SBI, C300 nyata, 2026-10-24).

Semua fixture di tests/fixtures/cli/zte_show_* adalah transkrip read-only dari device
nyata (serial disanitasi). Tiga bug yang ditutup di sini:

1. `PHASE_STATE_TO_STATUS` bergeser satu Value -> seluruh ONU working (SNMP 3) dibaca
   "unknown" dan DyingGasp (4) dibaca "online".
2. `fetch_inventory()` memakai sintaks karangan (`show gpon onu state` dianggap memuat
   SN) dan is not pernah mengembalikan VLAN.
3. `sync_olt_metrics` is not pernah memanggil `fetch_inventory()`, jadi is not ada baris
   ONU/VLAN yang pernah created dari discovery.
"""

from pathlib import Path
from types import SimpleNamespace

from app.drivers.types import OltInventory, OnuSnapshot
from app.drivers.zte_c320 import (
    _parse_onu_baseinfo,
    _parse_onu_metadata,
    _parse_onu_state,
    _parse_vlan_summary,
    decode_optical_ifindex,
    decode_pon_ifindex,
    encode_pon_ifindex,
    phase_state_to_status,
)
from app.services import sync_service
from app.worker import handlers

FIXTURES = Path(__file__).parent / "fixtures" / "cli"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def test_phase_state_matches_device_transcript():
    """SNMP walk OLT SBI: 1/6/1:7 DyingGasp = 4, sisanya working = 3 (NEXFIBER-SNMP-OID)."""
    assert phase_state_to_status(3) == "online"
    assert phase_state_to_status(4) == "dying_gasp"
    assert phase_state_to_status(1) == "los"
    assert phase_state_to_status(6) == "offline"
    for transitional in (0, 2, 5):
        assert phase_state_to_status(transitional) == "unknown"


def test_phase_text_and_snmp_agree():
    states = _parse_onu_state(_fixture("zte_show_gpon_onu_state.txt"))
    by_pos = {(s.slot, s.port, s.onu_id): s.status for s in states}
    assert by_pos[(6, 1, 7)] == phase_state_to_status(4) == "dying_gasp"
    assert by_pos[(6, 1, 1)] == phase_state_to_status(3) == "online"


def test_parse_onu_state_reads_all_pons():
    states = _parse_onu_state(_fixture("zte_show_gpon_onu_state.txt"))
    assert len(states) == 5  # baris header/footer tidak ikut
    assert {(s.slot, s.port) for s in states} == {(6, 1), (6, 2)}
    assert all(s.admin_state == "enabled" for s in states)


def test_parse_onu_baseinfo_gives_serials():
    rows = _parse_onu_baseinfo(_fixture("zte_show_gpon_onu_baseinfo.txt"))
    assert rows[(6, 1, 2)] == ("TEST00000002", "HG8145V5")
    assert len(rows) == 3


def test_parse_onu_metadata_reads_name_and_description():
    """Satu-satunya metadata pelanggan yang ADA di device: baris `name`/`description`
    di stanza `interface gpon-onu_...` on `show running-config`."""
    rows = _parse_onu_metadata(_fixture("zte_show_running_config_inventory.txt"))
    assert rows[(6, 1, 1)] == ("Pelanggan Satu", "Alamat bebas tanpa pemisah")
    # Stanza terbaca tetapi baris name tidak ada -> "" (device memang tidak
    # punya nama; sinkron boleh mengosongkan), bukan None dan bukan tebakan.
    assert rows[(6, 1, 7)] == ("", "zone_WILAYAHB")
    # Stanza terbaca tetapi baris description tidak ada -> "".
    assert rows[(6, 2, 1)] == ("Pelanggan Empat", "")
    # stanza `interface gpon-olt_...` (bukan ONU) tidak boleh ikut terparsing
    assert len(rows) == 5


def test_parse_onu_metadata_does_not_invent_zone_or_splitter():
    """`description` di device nyata adalah teks bebas: 35/39 ONU OLT SBI is not punya
    pemisah apa pun. Parser SENGAJA is not memecah token zone_/odb_ jadi relasi."""
    rows = _parse_onu_metadata(_fixture("zte_show_running_config_inventory.txt"))
    assert rows[(6, 1, 2)][1] == "zone_WILAYAHA_descr_Alamat_Dua_authd_20260901"


def test_parse_vlan_summary():
    assert _parse_vlan_summary(_fixture("zte_show_vlan_summary.txt")) == [
        1, 15, 19, 68, 100, 3045
    ]
    assert _parse_vlan_summary("    10-12,20 \n") == [10, 11, 12, 20]
    # uncfg-style error / prompt bukan VLAN
    assert _parse_vlan_summary("%Code 62310-GPONSRV : No related information\nOLT#") == []


def test_encode_pon_ifindex_roundtrip():
    # ifDescr C300 kosong -> ifindex PON harus dihitung.
    assert encode_pon_ifindex(6, 1) == 268828928
    assert encode_pon_ifindex(6, 2) == 268829184


def test_decode_optical_ifindex_uses_second_index_scheme():
    """Index tabel 1082.500 (Value nyata OLT SBI) not skema 1012.3.28.

    Dibuktikan silang: ONU-RX index 285279745 must be PON 6/1 — dengan decode_pon_ifindex
    lama hasilnya slot=257 sehingga is not ada ONU yang cocok dan Rx tetap NULL.
    """
    assert decode_optical_ifindex(285279745) == (6, 1)
    assert decode_optical_ifindex(285279746) == (6, 2)
    assert decode_pon_ifindex(285279745) != (6, 1)


# --- adopsi inventory ke DB -------------------------------------------------

class _Olt:
    id = 31
    status = None
    last_sync_at = None
    last_error = None



def _insert_rows(stmt):
    """Baris INSERT massal dari parameter terkompilasi (berindeks _m0.._mN)."""
    params = stmt.compile().params
    if "serial_number_m0" not in params:
        return [params]
    rows, idx = [], 0
    while f"serial_number_m{idx}" in params:
        suffix = f"_m{idx}"
        rows.append({k[: -len(suffix)]: v for k, v in params.items()
                     if k.endswith(suffix)})
        idx += 1
    return rows


class _Result:
    rowcount = 1

    def __init__(self, rows=()):
        self._rows = list(rows)

    def scalars(self):
        return iter(())

    def all(self):
        return list(self._rows)

    def __iter__(self):
        return iter(())


class _Db:
    """Session minimal: PON port 6/1 sudah ada, 6/2 belum (uji skipped_unknown_port).

    `_adopt_inventory` membuat baris ONU baru lewat `INSERT ... ON CONFLICT DO NOTHING`
    (aman kalau dua proses sync menulis bersamaan), jadi fake ini mencatat Value INSERT
    sebagai objek supaya tes tetap bisa memeriksa isi barisnya seperti dulu.
    """

    def __init__(self, pon_rows=((6, 1, 9),)):
        self.pon_rows = pon_rows
        self.added: list = []
        self.statements = 0

    async def execute(self, stmt):
        self.statements += 1
        text = str(stmt)
        if "pon_ports" in text and text.strip().lower().startswith("select"):
            return iter(self.pon_rows)
        if "INSERT INTO onus" in text:
            rows = _insert_rows(stmt)
            self.added.extend(SimpleNamespace(**row) for row in rows)
            result = _Result([(900 + i, row.get("serial_number"))
                               for i, row in enumerate(rows)])
            result.rowcount = len(rows)
            return result
        return _Result()

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, stmt):
        return None  # katalog tipe ONU kosong: get_or_create membuat baris baru

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = 500 + len([o for o in self.added if getattr(o, "id", None) is not None])

    def begin_nested(self):
        # get_or_create master kini insert di dalam savepoint (ketahanan
        # balapan unique); fake cukup menyediakan konteksnya.
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _savepoint():
            yield

        return _savepoint()


class _InventoryDriver:
    def __init__(self, inv: OltInventory):
        self.inv = inv
        self.calls: list[str] = []

    async def fetch_inventory(self):
        self.calls.append("fetch_inventory")
        return self.inv


async def test_adopt_inventory_creates_onu_rows_and_vlans():
    from datetime import UTC, datetime

    inv = OltInventory(
        onus=[
            OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000001",
                        status="online", onu_type="ALL-ONT", admin_state="enabled"),
            OnuSnapshot(slot=6, port=1, onu_id=7, serial_number="TEST00000007",
                        status="dying_gasp", onu_type="ALL-ONT", admin_state="enabled"),
        ],
        vlan_ids=[1, 100],
    )
    db, driver = _Db(), _InventoryDriver(inv)
    out = await sync_service._adopt_inventory(db, _Olt(), driver, datetime.now(UTC))
    assert out["onus_added"] == 2
    assert out["onus_skipped_unknown_port"] == 0
    assert out["vlans_on_device"] == 2
    onu_rows = [o for o in db.added if hasattr(o, "serial_number")]
    serials = sorted(o.serial_number for o in onu_rows)
    assert serials == ["TEST00000001", "TEST00000007"]
    assert {o.status for o in onu_rows} == {"online", "dying_gasp"}
    assert all(o.config_state == "success" and o.onu_index in (1, 7) for o in onu_rows)
    # Tipe device menjadi master katalog otomatis dan baris ONU tertaut.
    type_rows = [o for o in db.added if o.__class__.__name__ == "OnuType"]
    assert [t.name for t in type_rows] == ["ALL-ONT"]
    assert all(o.onu_type_id == type_rows[0].id for o in onu_rows)


async def test_adopt_inventory_refreshes_truncated_type_and_links_catalog():
    """Baris lama dengan nama tipe terpotong parser lama (`ONU-type-et`) diperbaiki
    dari snapshot utuh lalu ditautkan ke katalog; baris terikat katalog operator
    is not disentuh."""
    from datetime import UTC, datetime

    class _ExistingOnu:
        serial_number = "TEST00000003"
        pon_port_id = onu_index = None
        status = "unknown"
        last_sync_at = last_seen_at = None
        onu_type = "ONU-type-et"  # terpotong parser lama
        onu_type_id = None
        admin_state = "enabled"
        name = description = None

    existing = _ExistingOnu()

    class _DbWithRow(_Db):
        async def execute(self, stmt):
            text = str(stmt)
            if "pon_ports" in text and text.strip().lower().startswith("select"):
                return iter(self.pon_rows)

            class _R(_Result):
                def scalars(self_inner):
                    return iter([existing])

            return _R()

    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=3, serial_number="TEST00000003",
                          status="online", onu_type="ONU-type-eth-4-pots-2-catv-0")],
        vlan_ids=[], state_total=1, state_unresolved=0,
    )
    db = _DbWithRow()
    out = await sync_service._adopt_inventory(db, _Olt(), _InventoryDriver(inv),
                                              datetime.now(UTC))
    assert existing.onu_type == "ONU-type-eth-4-pots-2-catv-0"
    type_rows = [o for o in db.added if o.__class__.__name__ == "OnuType"]
    assert [t.name for t in type_rows] == ["ONU-type-eth-4-pots-2-catv-0"]
    assert existing.onu_type_id == type_rows[0].id
    assert out["onu_types_linked"] == 1


async def test_adopt_inventory_fills_device_metadata_without_guessing_zone():
    """Nama/deskripsi device masuk kolom onus.name/description dan nama
    pelanggan mengikuti nama device (device sumber kebenaran,
    keputusan auto-sinkron 2026-12-03 — sama seperti jalur update baris
    yang sudah ada); zone & of splitter tetap NULL di jalur adopsi ini karena
    token deskripsi diteruskan sinkron turunan, not ditebak di sini."""
    from datetime import UTC, datetime

    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000001",
                          status="online", name="Pelanggan Satu",
                          description="zone_WILAYAHA_descr_Alamat")],
        vlan_ids=[],
    )
    db = _Db()
    out = await sync_service._adopt_inventory(db, _Olt(), _InventoryDriver(inv),
                                              datetime.now(UTC))
    row = db.added[0]
    assert row.name == "Pelanggan Satu"
    assert row.description == "zone_WILAYAHA_descr_Alamat"  # apa adanya, tidak dipecah
    assert getattr(row, "zone_id", None) is None
    assert getattr(row, "splitter_id", None) is None
    # Baris baru hasil adopsi belum punya nilai operator: nama pelanggan
    # diisi dari nama device, konsisten dengan adopsi perubahan nama
    # pada baris yang sudah ada (device-wins 2026-12-03).
    assert row.customer_name == "Pelanggan Satu"
    assert out["onus_with_device_name"] == 1
    assert out["onus_with_device_description"] == 1


async def test_adopt_inventory_adopts_device_change_but_keeps_operator_edit():
    """Auto-sinkron 2026-12-03: Value device yang BERUBAH dari potret
    terakhir terlihat diadopsi (perubahan CLI masuk, nama pelanggan ikut);
    device is not berubah -> edit kolom DB operator bertahan."""
    from datetime import UTC, datetime

    class _ExistingOnu:
        id = 7
        serial_number = "TEST00000001"
        pon_port_id = onu_index = None
        status = "unknown"
        last_sync_at = last_seen_at = None
        onu_type = None
        admin_state = "enabled"
        name = "Label diisi operator"
        description = "Alamat diisi operator"
        customer_name = "Pelanggan Operator"
        # Potret device terakhir terlihat = nilai device sebelum CLI diubah.
        device_name = "Nama lama OLT"
        device_description = "Deskripsi lama OLT"

    existing = _ExistingOnu()

    class _DbWithRow(_Db):
        async def execute(self, stmt):
            text = str(stmt)
            if "pon_ports" in text and text.strip().lower().startswith("select"):
                return iter(self.pon_rows)

            class _R(_Result):
                def scalars(self_inner):
                    return iter([existing])

            return _R()

    # Device berubah lewat CLI: nama + deskripsi baru diadopsi.
    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000001",
                          status="online", name="Nama baru CLI",
                          description="Deskripsi baru CLI")],
        vlan_ids=[],
    )
    out = await sync_service._adopt_inventory(_DbWithRow(), _Olt(), _InventoryDriver(inv),
                                              datetime.now(UTC))
    assert out["onus_updated"] == 1
    assert existing.name == "Nama baru CLI"
    assert existing.customer_name == "Nama baru CLI"  # nama pelanggan mengikuti device
    assert existing.description == "Deskripsi baru CLI"
    assert existing.status == "online"
    assert out["names_adopted"] == out["descriptions_adopted"] == 1
    assert out["description_changed_onu_ids"] == [7]

    # Device tidak berubah lagi: edit operator sesudahnya bertahan.
    existing.name = "Edit operator sesudahnya"
    existing.customer_name = "Pelanggan Edit"
    existing.description = "Alamat edit operator"
    out2 = await sync_service._adopt_inventory(_DbWithRow(), _Olt(), _InventoryDriver(inv),
                                               datetime.now(UTC))
    assert existing.name == "Edit operator sesudahnya"
    assert existing.customer_name == "Pelanggan Edit"
    assert existing.description == "Alamat edit operator"
    assert out2["names_adopted"] == out2["descriptions_adopted"] == 0


async def test_adopt_inventory_writes_wan_vlan_from_device_to_existing_onu():
    """VLAN WAN device (`flow 1 ... vlan N`) menimpa kolom DB: device sumber kebenaran.

    Data uji SINTETIS (serial TESTSN..., not data pelanggan).
    """
    from datetime import UTC, datetime

    class _ExistingOnu:
        serial_number = "TEST00000002"
        pon_port_id = onu_index = None
        status = "unknown"
        last_sync_at = last_seen_at = None
        onu_type = None
        admin_state = "enabled"
        name = description = None
        wan_vlan = 999  # nilai lama, harus tergantikan

    existing = _ExistingOnu()

    class _DbWithRow(_Db):
        async def execute(self, stmt):
            text = str(stmt)
            if "pon_ports" in text and text.strip().lower().startswith("select"):
                return iter(self.pon_rows)

            class _R(_Result):
                def scalars(self_inner):
                    return iter([existing])

            return _R()

    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000002",
                          status="online", wan_vlan=15)],
        vlan_ids=[],
    )
    out = await sync_service._adopt_inventory(_DbWithRow(), _Olt(), _InventoryDriver(inv),
                                              datetime.now(UTC))
    assert existing.wan_vlan == 15
    assert out["onus_with_wan_vlan"] == 1


async def test_adopt_inventory_management_does_not_touch_primary_vlan():
    """VLAN management BUKAN VLAN utama: `onus.vlan_id` milik "Update VLAN", is not boleh
    ditimpa sinkron management. Data uji SINTETIS (serial TESTSN..., not data pelanggan).
    """
    from datetime import UTC, datetime
    from types import SimpleNamespace

    class _ExistingOnu:
        serial_number = "TEST00000005"
        pon_port_id = onu_index = None
        status = "unknown"
        last_sync_at = last_seen_at = None
        onu_type = None
        admin_state = "enabled"
        name = description = None
        wan_vlan = None
        pppoe_username = None
        vlan_id = 42  # VLAN utama, TIDAK boleh berubah
        mgmt_ip_mode = None
        ip_address = None

    existing = _ExistingOnu()

    class _DbMgmt(_Db):
        async def execute(self, stmt):
            text = str(stmt)
            if "FROM vlans" in text:
                class _Rv(_Result):
                    def __iter__(self_inner):
                        return iter([SimpleNamespace(id=7, vlan_id=15, type="management",
                                                    olt_id=None)])

                    def scalars(self_inner):
                        return iter([SimpleNamespace(id=7, vlan_id=15, type="management",
                                                    olt_id=None)])
                return _Rv()
            if "FROM onus" in text and text.strip().lower().startswith("select"):
                class _Ro(_Result):
                    def scalars(self_inner):
                        return iter([existing])
                return _Ro()
            return await super().execute(stmt)

    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000005",
                          status="online", management_ips=[(15, "dhcp", None)])],
        vlan_ids=[],
    )
    out = await sync_service._adopt_inventory(_DbMgmt(), _Olt(), _InventoryDriver(inv),
                                              datetime.now(UTC))
    assert existing.mgmt_ip_mode == "dhcp"
    assert existing.ip_address is None
    assert existing.vlan_id == 42  # VLAN utama tidak disentuh
    assert out["onus_with_management_ip"] == 1


from datetime import UTC, datetime  # noqa: E402  (blok tes management di bawah)


class _ExistingOnu(SimpleNamespace):
    """Baris ONU existing at least for jalur update management (data sintetis)."""

    def __init__(self, serial, ip=None):
        super().__init__(serial_number=serial, pon_port_id=None, onu_index=None,
                         status="unknown", last_sync_at=None, last_seen_at=None,
                         onu_type=None, admin_state="enabled", name=None,
                         description=None, wan_vlan=None, pppoe_username=None,
                         pppoe_password_enc=None, wan_mode=None, onu_mode=None,
                         customer_name=None, device_name=None, device_description=None,
                         wan_ip_address=None,
                         vlan_id=42, mgmt_ip_mode=None, ip_address=ip)


def _mgmt_db(existing, mgmt_vlan_ids):
    """`_Db` + master VLAN management (angka bebas, not tetap 100); existing=None = insert."""
    class _DbMgmt(_Db):
        async def execute(self, stmt):
            text = str(stmt)
            if "FROM vlans" in text:
                class _Rv(_Result):
                    def __iter__(self_inner):
                        return iter([SimpleNamespace(id=i, vlan_id=v, type="management",
                                                    olt_id=None)
                                     for i, v in enumerate(mgmt_vlan_ids, 1)])

                    def scalars(self_inner):
                        return iter([SimpleNamespace(id=i, vlan_id=v, type="management",
                                                    olt_id=None)
                                     for i, v in enumerate(mgmt_vlan_ids, 1)])
                return _Rv()
            if (existing is not None and "FROM onus" in text
                    and text.strip().lower().startswith("select")):
                class _Ro(_Result):
                    def scalars(self_inner):
                        return iter([existing])
                return _Ro()
            return await super().execute(stmt)
    return _DbMgmt()


async def test_adopt_inventory_insert_fills_ip_from_management_vlan():
    """1 IP management -> `ip_address` terisi di jalur insert (dulu only bila tepat satu)."""
    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000021",
                          status="online", management_ips=[(23, "static", "10.23.0.9")])],
        vlan_ids=[])
    db = _mgmt_db(None, [23])
    out = await sync_service._adopt_inventory(db, _Olt(), _InventoryDriver(inv),
                                              datetime.now(UTC))
    assert out["onus_added"] == 1
    assert db.added[0].ip_address == "10.23.0.9"
    assert db.added[0].mgmt_ip_mode == "static"


async def test_adopt_inventory_many_management_ips_takes_first_reported():
    """2+ IP management -> kandidat pertama urutan dilaporkan device, deterministik."""
    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000022",
                          status="online",
                          management_ips=[(2310, "static", "10.31.0.2"),
                                          (23, "static", "10.23.0.8"),
                                          (2310, "static", "10.31.0.3")])],
        vlan_ids=[])
    db = _mgmt_db(None, [23, 2310])
    await sync_service._adopt_inventory(db, _Olt(), _InventoryDriver(inv), datetime.now(UTC))
    assert db.added[0].ip_address == "10.31.0.2"


async def test_adopt_inventory_update_takes_first_management_ip():
    """Jalur update sama aturannya: 2+ IP management -> yang pertama, menimpa Value lama."""
    existing = _ExistingOnu("TEST00000005", ip="10.50.0.7")
    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000005",
                          status="online",
                          management_ips=[(231, "static", "10.21.0.2"),
                                          (231, "static", "10.21.0.3")])],
        vlan_ids=[])
    out = await sync_service._adopt_inventory(_mgmt_db(existing, [231]), _Olt(),
                                              _InventoryDriver(inv), datetime.now(UTC))
    assert existing.ip_address == "10.21.0.2"
    assert out["onus_updated"] == 1


async def test_adopt_inventory_no_management_ip_never_clears_ip():
    """Stanza unreadable -> ip_address is not disentuh; kandidat management
    terbaca mode dhcp -> IP statis lama dikosongkan (device sumber kebenaran)."""
    existing = _ExistingOnu("TEST00000005", ip="10.50.0.7")
    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000005",
                          status="online", management_ips=[(77, "static", "192.0.2.7")])],
        vlan_ids=[])
    await sync_service._adopt_inventory(_mgmt_db(existing, [231]), _Olt(),
                                        _InventoryDriver(inv), datetime.now(UTC))
    assert existing.ip_address == "10.50.0.7"  # IP non-management tidak menimpa

    existing2 = _ExistingOnu("TEST00000005", ip="10.50.0.7")
    inv2 = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000005",
                          status="online", management_ips=[(231, "dhcp", None)],
                          mng_read=True)],
        vlan_ids=[])
    await sync_service._adopt_inventory(_mgmt_db(existing2, [231]), _Olt(),
                                        _InventoryDriver(inv2), datetime.now(UTC))
    # Kandidat management terbaca mode dhcp: tidak ada IP statis di device,
    # IP lama yang basi dikosongkan, mode-nya mengikuti device.
    assert existing2.ip_address is None
    assert existing2.mgmt_ip_mode == "dhcp"


async def test_adopt_inventory_only_management_vlan_ip_is_stored():
    """IP non-management is not pernah masuk `ip_address` — insert maupun update."""
    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000023",
                          status="online",
                          management_ips=[(77, "static", "192.0.2.7"),
                                          (2310, "static", "10.31.0.9")])],
        vlan_ids=[])
    db = _mgmt_db(None, [23, 2310])
    await sync_service._adopt_inventory(db, _Olt(), _InventoryDriver(inv), datetime.now(UTC))
    assert db.added[0].ip_address == "10.31.0.9"

    existing = _ExistingOnu("TEST00000024", ip="10.50.0.7")
    inv2 = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000024",
                          status="online",
                          management_ips=[(77, "static", "192.0.2.7"),
                                          (2310, "static", "10.31.0.9")])],
        vlan_ids=[])
    await sync_service._adopt_inventory(_mgmt_db(existing, [23, 2310]), _Olt(),
                                        _InventoryDriver(inv2), datetime.now(UTC))
    assert existing.ip_address == "10.31.0.9"


async def test_adopt_inventory_fills_wan_ip_from_non_management_candidate():
    """Kolom `wan_ip_address` = kandidat IP VLAN NON-management pertama (urutan
    `management_ips`); `ip_address` tetap only VLAN management — keduanya is not boleh
    pernah tumpang tindih."""
    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000031",
                          status="online",
                          management_ips=[(77, "static", "192.0.2.7"),
                                          (2310, "static", "10.31.0.9")])],
        vlan_ids=[])
    db = _mgmt_db(None, [23, 2310])
    await sync_service._adopt_inventory(db, _Olt(), _InventoryDriver(inv), datetime.now(UTC))
    assert db.added[0].ip_address == "10.31.0.9"
    assert db.added[0].wan_ip_address == "192.0.2.7"

    existing = _ExistingOnu("TEST00000032", ip="10.50.0.7")
    existing.wan_ip_address = "10.60.0.7"
    inv2 = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000032",
                          status="online",
                          management_ips=[(77, "dhcp", None),
                                          (2310, "static", "10.31.0.9")])],
        vlan_ids=[])
    await sync_service._adopt_inventory(_mgmt_db(existing, [23, 2310]), _Olt(),
                                        _InventoryDriver(inv2), datetime.now(UTC))
    assert existing.ip_address == "10.31.0.9"
    # Tanpa kandidat non-management ber-IP: kolom tidak disentuh, tidak dikosongkan.
    assert existing.wan_ip_address == "10.60.0.7"

    kosong = _ExistingOnu("TEST00000033")
    inv3 = OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000033",
                          status="online", management_ips=[(231, "dhcp", None)])],
        vlan_ids=[])
    await sync_service._adopt_inventory(_mgmt_db(kosong, [231]), _Olt(),
                                        _InventoryDriver(inv3), datetime.now(UTC))
    assert getattr(kosong, "wan_ip_address", None) is None  # tidak pernah menebak


async def test_adopt_inventory_skips_unknown_pon_port():
    from datetime import UTC, datetime

    inv = OltInventory(
        onus=[OnuSnapshot(slot=6, port=2, onu_id=1, serial_number="TEST00000099",
                          status="online")],
        vlan_ids=[],
    )
    db = _Db(pon_rows=())  # tidak ada PON terdaftar
    out = await sync_service._adopt_inventory(db, _Olt(), _InventoryDriver(inv),
                                              datetime.now(UTC))
    assert out["onus_added"] == 0 and out["onus_skipped_unknown_port"] == 1
    assert db.added == []


def test_metrics_job_is_the_single_inventory_entrypoint():
    """Tidak ada job type baru: adopsi masuk sync_olt_metrics (DECISIONS job & scheduling)."""
    assert "sync_olt_metrics" in handlers.HANDLERS
    assert "sync_inventory" not in handlers.HANDLERS
    assert "_apply_adoption" in sync_service.sync_olt_metrics.__code__.co_names


# --- auto-hapus ONU yang sudah tidak ada di OLT (keputusan pemilik 2026-12-01) ---

def _auto_delete_db(existing_rows, active_job_onu_ids=()):
    """`_Db` + baris ONU existing + daftar onu_id berjob aktif + flush for log_activity."""
    class _DbAuto(_Db):
        async def flush(self):
            return None

        async def execute(self, stmt):
            text = str(stmt)
            if text.strip().lower().startswith("update onus") \
                    and "deleted_at" in text:
                # UPDATE auto-hapus massal RETURNING id (240):
                # kandidat tanpa job aktif terhapus.
                ids = []
                for value in stmt.compile().params.values():
                    if isinstance(value, (list, tuple)):
                        ids.extend(v for v in value if isinstance(v, int))
                ids = [i for i in ids if i not in active_job_onu_ids]

                class _Rd(_Result):
                    def scalars(self_inner):
                        return iter(ids)
                return _Rd()
            if "FROM jobs" in text:
                class _Rj(_Result):
                    def scalars(self_inner):
                        return iter(active_job_onu_ids)
                return _Rj()
            if "FROM onus" in text and text.strip().lower().startswith("select"):
                class _Ro(_Result):
                    def scalars(self_inner):
                        return iter(existing_rows)
                return _Ro()
            return await super().execute(stmt)
    return _DbAuto()


def _db_onu(id_, serial, *, last_sync_at="seen"):
    row = _ExistingOnu(serial)
    row.id = id_
    row.deleted_at = None
    row.customer_name = f"Pelanggan {id_}"
    row.last_sync_at = datetime.now(UTC) if last_sync_at == "seen" else None
    return row


def _complete_inv(serials, *, unresolved=0):
    return OltInventory(
        onus=[OnuSnapshot(slot=6, port=1, onu_id=i + 1, serial_number=s, status="online")
              for i, s in enumerate(serials)],
        vlan_ids=[],
        state_total=len(serials) + unresolved,
        state_unresolved=unresolved,
    )


async def test_auto_delete_removes_onu_missing_from_olt():
    """Pelanggan dicabut dari OLT -> baris DB ikut ter-soft-delete + tercatat di log."""
    keep = _db_onu(4, "TEST00000004")
    gone = _db_onu(5, "TEST00000005")
    db = _auto_delete_db([keep, gone])
    out = await sync_service._adopt_inventory(
        db, _Olt(), _InventoryDriver(_complete_inv(["TEST00000004"])), datetime.now(UTC))
    assert out["onus_auto_deleted"] == 1
    assert out["auto_delete_skipped"] == {}
    assert gone.deleted_at is not None
    assert keep.deleted_at is None
    logs = [o for o in db.added if getattr(o, "action", None) == "onu.delete"]
    assert len(logs) == 1
    assert logs[0].onu_id == 5 and logs[0].user_id is None
    assert logs[0].after["reason"].startswith("auto:")


async def test_auto_delete_skips_incomplete_snapshot():
    """Satu baris state gagal ter-resolve serialnya (baseinfo PON gagal) -> is not ada hapus."""
    gone = _db_onu(5, "TEST00000005")
    inv = _complete_inv(["TEST00000004"], unresolved=1)
    db = _auto_delete_db([_db_onu(4, "TEST00000004"), gone])
    out = await sync_service._adopt_inventory(db, _Olt(), _InventoryDriver(inv),
                                              datetime.now(UTC))
    assert out["onus_auto_deleted"] == 0
    assert out["auto_delete_skipped"] == {"snapshot_tidak_utuh": 1}
    assert gone.deleted_at is None


async def test_auto_delete_skips_empty_snapshot():
    """State device kosong (OLT baru reboot/parse gagal) is not boleh menghapus apa pun."""
    gone = _db_onu(5, "TEST00000005")
    inv = OltInventory(onus=[], vlan_ids=[], state_total=0, state_unresolved=0)
    db = _auto_delete_db([gone])
    out = await sync_service._adopt_inventory(db, _Olt(), _InventoryDriver(inv),
                                              datetime.now(UTC))
    assert out["onus_auto_deleted"] == 0
    assert out["auto_delete_skipped"] == {"snapshot_tidak_utuh": 1}
    assert gone.deleted_at is None


async def test_auto_delete_skips_never_seen_onu():
    """Baris authorize yang belum pernah terkonfirmasi di device not kandidat hapus."""
    gone = _db_onu(5, "TEST00000005", last_sync_at=None)
    db = _auto_delete_db([_db_onu(4, "TEST00000004"), gone])
    out = await sync_service._adopt_inventory(
        db, _Olt(), _InventoryDriver(_complete_inv(["TEST00000004"])), datetime.now(UTC))
    assert out["onus_auto_deleted"] == 0
    assert out["auto_delete_skipped"] == {"belum_pernah_terlihat": 1}
    assert gone.deleted_at is None


async def test_auto_delete_skips_onu_with_active_job():
    """ONU dengan job pending/running is not dihapus di tengah jalan."""
    gone = _db_onu(5, "TEST00000005")
    db = _auto_delete_db([_db_onu(4, "TEST00000004"), gone], active_job_onu_ids=(5,))
    out = await sync_service._adopt_inventory(
        db, _Olt(), _InventoryDriver(_complete_inv(["TEST00000004"])), datetime.now(UTC))
    assert out["onus_auto_deleted"] == 0
    assert out["auto_delete_skipped"] == {"job_berjalan": 1}
    assert gone.deleted_at is None


async def test_auto_delete_skips_mass_disappearance():
    """Hilang massal (>10 dan >20% baris) = hampir pasti gangguan baca: lewati semua."""
    rows = [_db_onu(4, "TEST00000004")] + [
        _db_onu(100 + i, f"TEST{100 + i:08d}") for i in range(12)
    ]
    db = _auto_delete_db(rows)
    out = await sync_service._adopt_inventory(
        db, _Olt(), _InventoryDriver(_complete_inv(["TEST00000004"])), datetime.now(UTC))
    assert out["onus_auto_deleted"] == 0
    assert out["auto_delete_skipped"] == {"hilang_massal": 12}
    assert all(r.deleted_at is None for r in rows)
