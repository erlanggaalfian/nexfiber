"""Putaran 90: tiga temuan C/D tertunda putaran 89 + rotasi E/F.

1. Sukses palsu urutan penuh Mode ONU OMCI: entri flow/vlan-filter
   VLAN lama dibongkar eksplisit dan hasil jalur penuh diverifikasi
   baca-ulang sebelum sukses dilaporkan.
2. Cermin provisioning SNMP berbasis posisi tanpa bukti serial:
   item provisioning membawa serial posisi, cermin melewati posisi
   mismatch/not verified.
3. Baseline LIVE/histori traffic tanpa identitas serial-posisi:
   replace/move memulai baseline baru, not menghitung laju dari
   counter identitas lama.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fakes_onu_traffic import Counter32, _FakeOnu, _patch, _row, _rows, _test_user

from app.core.serial import serial_verdict
from app.drivers import zte_onu_actions as za
from app.drivers.types import DriverResult, OltProvisioning, OnuProvisioning
from app.drivers.zte_c320 import ZteC320Driver
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuTrafficHistory
from app.models.vlan import Vlan
from app.services import onboarding_sync
from app.services import onu_traffic_history_service as hist
from app.services import onu_traffic_service as svc

# ---------------------------------------------------------------- temuan 1


def test_full_omci_membongkar_vlan_lama_sebelum_pasang_tujuan():
    cmds = za.build_onu_mode_omci_full(
        2, 3, 46, onu_mode="bridging", wan_mode="webpage", wan_vlan=200,
        old_vlan=100)
    assert cmds.index("no flow 1 pri 0 vlan 100") \
        < cmds.index("flow 1 pri 0 vlan 200")
    assert cmds.index("no vlan-filter iphost 1 pri 0 vlan 100") \
        < cmds.index("vlan-filter iphost 1 pri 0 vlan 200")


def test_full_omci_tanpa_vlan_lama_tidak_membongkar():
    for old in (None, 200):
        cmds = za.build_onu_mode_omci_full(
            2, 3, 46, onu_mode="bridging", wan_mode="webpage",
            wan_vlan=200, old_vlan=old)
        assert not any(c.startswith("no flow 1") for c in cmds)
        assert not any(c.startswith("no vlan-filter iphost 1") for c in cmds)
        assert "flow 1 pri 0 vlan 200" in cmds


class _SeqCli:
    """CLI palsu berurutan: jawaban per perintah adalah queue."""

    def __init__(self, answers: dict[str, list[str]]):
        self.answers = {k: list(v) for k, v in answers.items()}
        self.sent: list[str] = []

    async def show(self, command, read_timeout=60):
        self.sent.append(command)
        queue = self.answers.get(command, [])
        return queue.pop(0) if queue else ""

    async def send_command(self, command, **_kw):
        return await self.show(command)


class _CliCtx:
    def __init__(self, cli):
        self._cli = cli

    async def __aenter__(self):
        return self._cli

    async def __aexit__(self, *_exc):
        return None


def _running_iface(vlan: int) -> str:
    return (
        "interface gpon-onu_1/2/3:46\n"
        "  name Pelanggan\n"
        "  tcont 1 profile 50M\n"
        "  gemport 1 tcont 1\n"
        f"  service-port 1 vport 1 user-vlan {vlan} vlan {vlan}\n"
        "!\n"
    )


def _running_mng(vlan: int) -> str:
    return (
        "pon-onu-mng gpon-onu_1/2/3:46\n"
        f"  flow 1 pri 0 vlan {vlan}\n"
        f"  vlan-filter iphost 1 pri 0 vlan {vlan}\n"
        "  gemport 1 flow 1\n"
        "!\n"
    )


async def _full_mode_result(monkeypatch, verify_vlan: int):
    # Bacaan awal kosong -> jalur penuh. _send_config dipalsukan
    # sukses (toleransi duplikat menelan error device); bacaan
    # verifikasi sesudahnya menentukan hasil akhir.
    cli = _SeqCli({
        "show running-config interface gpon-onu_1/2/3:46":
            ["", _running_iface(verify_vlan)],
        "show onu running config gpon-onu_1/2/3:46":
            ["", _running_mng(verify_vlan)],
    })
    drv = ZteC320Driver("192.0.2.90", "u", "p", "ssh", 22, "c", 161)
    monkeypatch.setattr(drv, "_open_cli", lambda: _CliCtx(cli))
    captured: dict = {}

    async def fake_send(_cli, commands, **kw):
        captured["commands"] = commands
        captured["tolerated"] = kw.get("tolerated_ok", frozenset())
        return DriverResult(success=True,
                            raw_command=" ; ".join(commands), raw_output="")

    monkeypatch.setattr(drv, "_send_config", fake_send)
    result = await drv.set_onu_mode_omci(
        2, 3, 46, onu_mode="bridging", wan_mode="webpage",
        wan_vlan=200, old_vlan=100)
    return result, captured


@pytest.mark.asyncio
async def test_full_omci_verifikasi_gagal_bukan_sukses_palsu(monkeypatch):
    # Device masih memuat VLAN lama 100 sesudah kirim: entri baru
    # ditolak duplikat pri dan toleransi menelannya, tetapi hasil
    # akhir wajib gagal jujur.
    result, captured = await _full_mode_result(monkeypatch, verify_vlan=100)
    assert "no flow 1 pri 0 vlan 100" in captured["commands"]
    assert not result.success
    assert "verification" in result.message


@pytest.mark.asyncio
async def test_full_omci_verifikasi_lolos_sukses(monkeypatch):
    result, _captured = await _full_mode_result(monkeypatch, verify_vlan=200)
    assert result.success


# ---------------------------------------------------------------- temuan 2


def test_serial_verdict_satu_definisi():
    assert serial_verdict(None, "ZTEG00000003") == "legacy"
    assert serial_verdict("", "ZTEG00000003") == "unverified"
    assert serial_verdict("zteg00000003", "ZTEG00000003") == "ok"
    assert serial_verdict("ZTEG00000099", "ZTEG00000003") == "mismatch"


class _FakeDb:
    """DB in-memory secukupnya for _provisioning_from_snmp."""

    def __init__(self, objects):
        self.objects = list(objects)
        self.added: list[object] = []

    async def execute(self, stmt):
        model = stmt.column_descriptions[0]["entity"]
        rows = [o for o in self.objects if isinstance(o, model)]
        cols = [c["name"] for c in stmt.column_descriptions]
        if len(cols) == 1 and cols[0] == model.__name__:
            return _Result([(o,) for o in rows])
        return _Result([_Row(cols, o) for o in rows])

    def add(self, obj):
        self.added.append(obj)
        self.objects.append(obj)

    async def flush(self):
        pass


class _Row(SimpleNamespace):
    """Baris kolom fake: akses atribut dan unpack seperti Row SQLAlchemy."""

    def __init__(self, cols, obj):
        super().__init__(**{c: getattr(obj, c) for c in cols})
        self._cols = cols

    def __iter__(self):
        return iter(getattr(self, c) for c in self._cols)

    def __getitem__(self, index):
        return getattr(self, self._cols[index])


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)

    def scalars(self):
        return [r[0] for r in self._rows]

    def all(self):
        return list(self._rows)

    def first(self):
        return self._rows[0] if self._rows else None


def _mirror_scenario(item_serial):
    olt = Olt(name="WNG", owner_id=1)
    olt.id = 158
    pon = PonPort(olt_id=158, slot=2, port=1)
    pon.id = 500
    onu = Onu(olt_id=158, pon_port_id=500, onu_index=3,
              serial_number="ZTEG00000003")
    onu.id = 1
    onu.service_vlan_ids = [999]
    onu.distance_m = 111
    vlan15 = Vlan(olt_id=158, vlan_id=15, name="VLAN15", type="internet")
    vlan15.id = 70
    db = _FakeDb([olt, pon, onu, vlan15])
    provisioning = OltProvisioning(
        profiles=[],
        onus=[OnuProvisioning(slot=2, port=1, onu_id=3,
                              serial_number=item_serial,
                              vlan_ids=[15], distance_m=6899)],
        vlan_rows_decoded=1)
    return db, olt, onu, provisioning


@pytest.mark.asyncio
async def test_cermin_provisioning_serial_mismatch_dilewati():
    db, olt, onu, provisioning = _mirror_scenario("ZTEG00000099")
    stats = await onboarding_sync._provisioning_from_snmp(
        db, olt, provisioning, [onu], datetime.now(UTC))
    assert stats["provisioning_serial_mismatch_skipped"] == 1
    assert stats["provisioning_matched"] == 0
    # Profil/VLAN/jarak ONU device lain tidak menempel ke baris ini.
    assert onu.service_vlan_ids == [999]
    assert onu.distance_m == 111
    assert onu.vlan_id is None


@pytest.mark.asyncio
async def test_cermin_provisioning_serial_tidak_terverifikasi_dilewati():
    db, olt, onu, provisioning = _mirror_scenario("")
    stats = await onboarding_sync._provisioning_from_snmp(
        db, olt, provisioning, [onu], datetime.now(UTC))
    assert stats["provisioning_serial_unverified_skipped"] == 1
    assert onu.service_vlan_ids == [999]
    assert onu.distance_m == 111


@pytest.mark.asyncio
async def test_cermin_provisioning_serial_cocok_diterapkan():
    db, olt, onu, provisioning = _mirror_scenario("zteg00000003")
    stats = await onboarding_sync._provisioning_from_snmp(
        db, olt, provisioning, [onu], datetime.now(UTC))
    assert stats["provisioning_matched"] == 1
    assert onu.service_vlan_ids == [15]
    assert onu.distance_m == 6899
    assert onu.vlan_id == 70


# ---------------------------------------------------------------- temuan 3


def test_traffic_key_berubah_saat_replace_dan_move():
    base = SimpleNamespace(olt_id=1, serial_number="ZTEG00000003",
                           slot=2, port=1, onu_index=3)
    replaced = SimpleNamespace(olt_id=1, serial_number="ZTEG00000099",
                               slot=2, port=1, onu_index=3)
    moved = SimpleNamespace(olt_id=1, serial_number="ZTEG00000003",
                            slot=2, port=2, onu_index=3)
    assert svc._traffic_key(base) != svc._traffic_key(replaced)
    assert svc._traffic_key(base) != svc._traffic_key(moved)
    assert svc._traffic_key(base) == svc._traffic_key(
        SimpleNamespace(olt_id=1, serial_number="zteg00000003",
                        slot=2, port=1, onu_index=3))


@pytest.mark.asyncio
async def test_live_replace_tidak_memakai_baseline_lama(monkeypatch):
    monkeypatch.setattr(svc, "LIVE_COLD_READ_GAP_S", 0.05)
    # Jam monotonik palsu (pola putaran 45): laju pasangan segar
    # dihitung dari dt eksak 1 detik, bukan jeda tidur nyata yang
    # membengkak di bawah beban suite penuh (putaran 103).
    clock = {"t": 1000.0}
    monkeypatch.setattr(svc, "time", SimpleNamespace(
        monotonic=lambda: clock["t"]))
    db = _patch(monkeypatch, row=_row(), rows=_rows(
        up=Counter32(2_000), down=Counter32(3_000_000_000)))
    first = await svc.read_live(db, "TEST0001", user=_test_user())
    assert first.serial_number == "TEST0001"
    old_prev = dict(svc._live_prev)
    assert old_prev

    # Replace-sn: baris sama (id 42), serial baru, counter entri
    # posisi mulai dari kecil. Baseline lama (3e9) melawan counter
    # baru akan menghasilkan laju karangan; jalur dingin wajib
    # membaca dua kali dan menghitung dari pasangan segar saja.
    reads = {"n": 0}

    def rows_for(call: int):
        # Serial posisi mengikuti serial baru hasil replace-sn
        # (putaran 103: LIVE memverifikasi serial posisi).
        if call <= 2:
            return _rows(up=Counter32(1_000), down=Counter32(10_000),
                         serial="TEST0002")
        return _rows(up=Counter32(2_250), down=Counter32(22_500),
                     serial="TEST0002")

    async def fake_walk(_self, base_oid, stop_oid=None):
        if base_oid.startswith(svc.OID_ONU_SERIAL):
            return rows_for(1).get(base_oid, [])
        reads["n"] += 1
        if reads["n"] > 2:  # bacaan kedua tepat 1 detik sesudahnya
            clock["t"] = 1001.0
        return rows_for(reads["n"]).get(base_oid, [])

    db2 = _patch(monkeypatch,
                 row=_row(onu=_FakeOnu(serial="TEST0002")), rows={})
    monkeypatch.setattr(
        "app.drivers.transport.snmp.SnmpTransport.bulkwalk", fake_walk)
    svc._live_prev.update(old_prev)
    sample = await svc.read_live(db2, "TEST0002", user=_test_user())
    assert sample.serial_number == "TEST0002"
    assert sample.in_octets == "22500"
    # Laju dari pasangan segar (12_500 octet / 1 dtk jam palsu),
    # bukan dari baseline 3e9 identitas lama.
    assert sample.download_bps == 100_000


_PON_IFINDEX = 268566784       # gpon-olt_1/2/1 (skema 1012.3.28)
_OPTICAL_IFINDEX = 285278721   # skema 1082.500 untuk slot/port sama


class _HistDb:
    def __init__(self, prev_row, current_serial: str):
        self.prev_row = prev_row
        self.current_serial = current_serial
        self.added: list[object] = []

    async def execute(self, stmt):
        if "onu_traffic_history" in str(stmt):
            return [self.prev_row] if self.prev_row is not None else []
        return [(2, 1, 1, 3, self.current_serial)]

    def add(self, obj):
        self.added.append(obj)


async def _sample(monkeypatch, prev_row, current_serial: str):
    from app.drivers.zte_c320 import OID_ONU_SERIAL

    async def fake_walk(_self, base_oid, stop_oid=None):
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{_PON_IFINDEX}.3", current_serial)]
        if base_oid == svc.OID_OLT_RX_OCTETS:
            return [(f"{base_oid}.{_OPTICAL_IFINDEX}.3", Counter32(500))]
        if base_oid == svc.OID_OLT_TX_OCTETS:
            return [(f"{base_oid}.{_OPTICAL_IFINDEX}.3", Counter32(1_000))]
        return []

    monkeypatch.setattr(
        "app.drivers.transport.snmp.SnmpTransport.bulkwalk", fake_walk)
    monkeypatch.setattr(hist, "decrypt_credential",
                        lambda _b, _label=None: "public")

    async def fake_settings(_db):
        return {}

    monkeypatch.setattr(
        "app.services.olt_service.get_advanced_settings", fake_settings)
    olt = SimpleNamespace(id=158, host="192.0.2.1",
                          snmp_community_enc=b"enc", snmp_port=161,
                          snmp_version="2c")
    db = _HistDb(prev_row, current_serial)
    await hist.sample_olt(db, olt)
    rows = [o for o in db.added if isinstance(o, OnuTrafficHistory)]
    assert len(rows) == 1
    return rows[0]


@pytest.mark.asyncio
async def test_histori_replace_baseline_baru_bukan_lonjak(monkeypatch):
    # Sampel sebelumnya milik serial lama dengan counter 32-bit
    # 3e9: delta ke counter baru 1000 lolos uji setengah-modulus
    # (1,29e9 < 2^31) dan akan jadi ~34 Mbps karangan bila baseline
    # lintas identitas dipakai.
    prev = SimpleNamespace(
        onu_id=1, sampled_at=datetime.now(UTC) - timedelta(seconds=300),
        in_octets=3_000_000_000, out_octets=3_000_000_000,
        serial_number="ZTEG00000003", slot=2, port=1, onu_index=3)
    row = await _sample(monkeypatch, prev, "ZTEG00000099")
    assert row.in_bps is None and row.out_bps is None
    assert row.serial_number == "ZTEG00000099"
    assert (row.slot, row.port, row.onu_index) == (2, 1, 3)


@pytest.mark.asyncio
async def test_histori_identitas_sama_delta_tetap_dihitung(monkeypatch):
    prev = SimpleNamespace(
        onu_id=1, sampled_at=datetime.now(UTC) - timedelta(seconds=300),
        in_octets=0, out_octets=0,
        serial_number="ZTEG00000003", slot=2, port=1, onu_index=3)
    row = await _sample(monkeypatch, prev, "ZTEG00000003")
    assert row.in_bps == 1000 * 8 // 300
    assert row.out_bps == 500 * 8 // 300


@pytest.mark.asyncio
async def test_histori_baris_lama_tanpa_identitas_baseline_baru(monkeypatch):
    prev = SimpleNamespace(
        onu_id=1, sampled_at=datetime.now(UTC) - timedelta(seconds=300),
        in_octets=0, out_octets=0,
        serial_number=None, slot=None, port=None, onu_index=None)
    row = await _sample(monkeypatch, prev, "ZTEG00000003")
    assert row.in_bps is None and row.out_bps is None
