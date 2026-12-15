"""Putaran 42 (F5/F6 kebenaran WAN TR-069 + E-13 kinerja graph).

F5/F6: saringan WAN internet lama only mengenal nama TR069/MGMT/
MANAGEMENT, sehingga koneksi VOIP/IPTV bisa terpilih sebagai WAN
internet (IP/VLAN suara/gambar tertulis ke kolom WAN), nama TR-069
berstrip lolos, dan _disable_other_wan bisa menonaktifkan koneksi
suara. Klasifikasi bukan-internet kini satu definisi bersama:
X_HW_SERVICELIST menentukan bila ada (not internet bila tidak
memuat INTERNET), pola nama jadi cadangan bila daftar layanan kosong.

E-13: probe celah rollup is not lagi distinct EXCEPT atas seluruh
histori (kandidat dari onus + NOT EXISTS rollup, min per kandidat),
jalur rollup is not lagi memasang work_mem, dan hapus berbatch per
OLT satu statement per batch (CTE DELETE ... RETURNING + GROUP BY).
"""

import re
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.services import genieacs_service as acs
from app.services import graph_data_service as graph_svc
from app.services import tr069_service as tr069


def _val(v):
    return {"_value": v}


def _wan_conn(name, enable, status="Connected", **extra):
    node = {"Name": _val(name), "Enable": _val(enable),
            "ConnectionStatus": _val(status)}
    node.update({k: _val(v) for k, v in extra.items()})
    return node


def _device(ppp=None, ip=None):
    wcd = {}
    if ppp:
        wcd["1"] = {"WANPPPConnection": {str(i + 1): n for i, n in enumerate(ppp)}}
    if ip:
        wcd[str(len(wcd) + 1)] = {
            "WANIPConnection": {str(i + 1): n for i, n in enumerate(ip)}}
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": wcd}}}}


class _FakeDb:
    async def commit(self):
        pass


class _FakeOnu:
    id = 7
    olt_id = 3
    config_method = "tr069"
    onu_mode = None
    wan_mode = None
    wan_vlan = None
    wan_ip_address = None
    pppoe_username = None
    pppoe_password_enc = None


async def _derive(monkeypatch, device):
    class C:
        async def get_device(self, _id):
            return device

    async def resolve(_db, _onu, **_kw):
        return C(), "dev1", device

    monkeypatch.setattr(tr069, "_resolve_device_raw", resolve)
    return await tr069.derive_wan_modes(_FakeDb(), _FakeOnu())


def _ip_internet(ip="172.29.97.35", vlan=200, **kw):
    return _wan_conn("INTERNET", kw.pop("enable", True),
                     kw.pop("status", "Connected"),
                     ExternalIPAddress=ip, AddressingType="DHCP",
                     ConnectionType="IP_Routed", X_HW_VLAN=vlan, **kw)


# --------------------------------------- ringkasan device: service_list

def test_device_summary_memuat_service_list():
    device = _device(
        ppp=[_wan_conn("INTERNET", True, ConnectionType="IP_Routed",
                       X_HW_SERVICELIST="INTERNET")],
        ip=[_wan_conn("2_R_VID_80", True, ConnectionType="IP_Routed",
                      X_HW_SERVICELIST="VOIP")])
    summary = acs.device_summary(device)
    assert summary["ppp"][0]["service_list"] == "INTERNET"
    assert summary["ip"][0]["service_list"] == "VOIP"


def test_klasifikasi_bukan_internet_satu_definisi():
    f = tr069._is_non_internet_wan
    # Daftar layanan menentukan bila ada: gabungan memuat INTERNET
    # tetap kandidat, murni non-internet tersaring walau namanya netral.
    assert f("INTERNET_VOIP", "INTERNET,VOIP") is False
    assert f("2_R_VID_80", "VOIP") is True
    assert f("INTERNET", "TR069") is True
    # Daftar layanan kosong: pola nama cadangan.
    assert f("1_TR-069_R_VID_100", None) is True
    assert f("2_VOIP_R_VID_80", "") is True
    assert f("3_IPTV_R_VID_85", None) is True
    assert f("INTERNET", None) is False
    assert f("MGMT", None) is True


# ------------------------------------------------- derive memilih WAN

@pytest.mark.asyncio
async def test_derive_melewati_ip_voip_service_list(monkeypatch):
    # Koneksi suara Connected lebih dulu, namanya netral: hanya
    # X_HW_SERVICELIST yang menandainya bukan internet.
    device = _device(ip=[
        _wan_conn("2_R_VID_80", True, ExternalIPAddress="10.20.30.40",
                  AddressingType="DHCP", ConnectionType="IP_Routed",
                  X_HW_VLAN=80, X_HW_SERVICELIST="VOIP"),
        _ip_internet(X_HW_SERVICELIST="INTERNET"),
    ])
    derived = await _derive(monkeypatch, device)
    assert derived["wan_ip_address"] == "172.29.97.35"
    assert derived["wan_vlan"] == 200


@pytest.mark.asyncio
async def test_derive_melewati_ip_voip_nama(monkeypatch):
    # Tanpa daftar layanan, nama 2_VOIP_R_VID tetap tersaring.
    device = _device(ip=[
        _wan_conn("2_VOIP_R_VID_80", True, ExternalIPAddress="10.20.30.40",
                  AddressingType="DHCP", ConnectionType="IP_Routed",
                  X_HW_VLAN=80),
        _ip_internet(),
    ])
    derived = await _derive(monkeypatch, device)
    assert derived["wan_ip_address"] == "172.29.97.35"
    assert derived["wan_vlan"] == 200


@pytest.mark.asyncio
async def test_derive_melewati_ip_iptv(monkeypatch):
    device = _device(ip=[
        _wan_conn("3_IPTV_R_VID_85", True, ExternalIPAddress="10.20.30.50",
                  AddressingType="DHCP", ConnectionType="IP_Routed",
                  X_HW_VLAN=85, X_HW_SERVICELIST="IPTV"),
        _ip_internet(),
    ])
    derived = await _derive(monkeypatch, device)
    assert derived["wan_ip_address"] == "172.29.97.35"
    assert derived["wan_vlan"] == 200


@pytest.mark.asyncio
async def test_derive_gabungan_internet_voip_tetap_kandidat(monkeypatch):
    device = _device(ip=[
        _wan_conn("INTERNET_VOIP", True, ExternalIPAddress="172.29.97.35",
                  AddressingType="DHCP", ConnectionType="IP_Routed",
                  X_HW_VLAN=200, X_HW_SERVICELIST="INTERNET,VOIP"),
    ])
    derived = await _derive(monkeypatch, device)
    assert derived["wan_mode"] == "dhcp"
    assert derived["wan_ip_address"] == "172.29.97.35"


@pytest.mark.asyncio
async def test_derive_melewati_ppp_manajemen_memilih_ppp_internet(monkeypatch):
    device = _device(ppp=[
        _wan_conn("1_TR069_R_VID_100", True, Username="mgmt",
                  ExternalIPAddress="10.111.199.172",
                  ConnectionType="IP_Routed", X_HW_VLAN=100,
                  X_HW_SERVICELIST="TR069"),
        _wan_conn("INTERNET", True, Username="pelanggan1",
                  ExternalIPAddress="172.29.94.211",
                  ConnectionType="IP_Routed", X_HW_VLAN=200,
                  X_HW_SERVICELIST="INTERNET"),
    ])
    derived = await _derive(monkeypatch, device)
    assert derived["wan_mode"] == "pppoe"
    assert derived["pppoe_username"] == "pelanggan1"
    assert derived["wan_ip_address"] == "172.29.94.211"
    assert derived["wan_vlan"] == 200


@pytest.mark.asyncio
async def test_derive_nama_tr069_berstrip_tersaring(monkeypatch):
    device = _device(ip=[
        _wan_conn("1_TR-069_R_VID_100", True,
                  ExternalIPAddress="10.111.199.172",
                  AddressingType="DHCP", ConnectionType="IP_Routed",
                  X_HW_VLAN=100),
        _ip_internet(),
    ])
    derived = await _derive(monkeypatch, device)
    assert derived["wan_ip_address"] == "172.29.97.35"
    assert derived["wan_vlan"] == 200


@pytest.mark.asyncio
async def test_derive_enable_belum_terbaca_tetap_dipilih(monkeypatch):
    device = _device(ip=[_ip_internet(enable=None)])
    derived = await _derive(monkeypatch, device)
    assert derived["wan_mode"] == "dhcp"
    assert derived["wan_ip_address"] == "172.29.97.35"


@pytest.mark.asyncio
async def test_derive_enable_string_nol_dilewati(monkeypatch):
    device = _device(ip=[
        _ip_internet(ip="172.29.1.1", enable="0"),
        _ip_internet(ip="172.29.2.2"),
    ])
    derived = await _derive(monkeypatch, device)
    assert derived["wan_ip_address"] == "172.29.2.2"


@pytest.mark.asyncio
async def test_derive_prioritas_connected_di_antara_enabled(monkeypatch):
    device = _device(ip=[
        _ip_internet(ip="172.29.1.1", status="Disconnected"),
        _ip_internet(ip="172.29.2.2", status="Connected"),
    ])
    derived = await _derive(monkeypatch, device)
    assert derived["wan_ip_address"] == "172.29.2.2"


# --------------------------------------- _disable_other_wan: hanya internet

class _WanClient:
    def __init__(self, device):
        self.device = device
        self.calls = []

    async def get_device(self, _id):
        return self.device

    async def set_params(self, _id, params):
        self.calls.append(params)
        return False


@pytest.mark.asyncio
async def test_disable_other_wan_dhcp_ke_pppoe_tidak_menyentuh_noninternet():
    # Arah DHCP ke PPPoE (keep ppp): IP internet lama dinonaktifkan,
    # koneksi manajemen/VOIP/IPTV tidak pernah disentuh.
    device = _device(
        ppp=[_wan_conn("INTERNET", True, ConnectionType="IP_Routed",
                       X_HW_SERVICELIST="INTERNET")],
        ip=[
            _wan_conn("1_TR069_R_VID_100", True, ConnectionType="IP_Routed",
                      X_HW_SERVICELIST="TR069"),
            _wan_conn("2_VOIP_R_VID_80", True, ConnectionType="IP_Routed",
                      X_HW_SERVICELIST="VOIP"),
            _wan_conn("INTERNET", True, ConnectionType="IP_Routed",
                      X_HW_SERVICELIST="INTERNET"),
            _wan_conn("3_IPTV_R_VID_85", True, ConnectionType="IP_Routed",
                      X_HW_SERVICELIST="IPTV"),
        ])
    client = _WanClient(device)
    res = await tr069._disable_other_wan(client, "dev1", "ppp")
    assert not res["failed"]
    sent = [p for call in client.calls for p in call]
    # IP internet adalah WANIPConnection.3 di WANConnectionDevice.2.
    assert any(p.endswith("WANIPConnection.3.Enable") for p in sent)
    for untouched in ("WANIPConnection.1.", "WANIPConnection.2.",
                      "WANIPConnection.4."):
        assert not any(untouched in p for p in sent), untouched


# ------------------------------------------------- E-13: probe celah rollup

class _CaptureDb:
    def __init__(self, scalar_value=None):
        self.scalar_value = scalar_value
        self.scalar_stmts = []
        self.execute_stmts = []

    async def scalar(self, stmt):
        self.scalar_stmts.append(stmt)
        return self.scalar_value

    async def execute(self, stmt):
        self.execute_stmts.append(stmt)
        return _ProbeRows()


class _ProbeRows(list):
    """Baris kosong yang juga menjawab probe ekor rollup
    putaran 288: (lo, hi, raw_min) kosong berarti tanpa ekor."""

    def one(self):
        return (None, None, None)


def _pg_sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_probe_celah_rollup_tanpa_except_berakar_onus():
    edge = datetime(2026, 12, 1, tzinfo=UTC)
    db = _CaptureDb(scalar_value=edge)
    got = await graph_svc._rollup_gap_min(db, "traffic",
                                          graph_svc.MODELS["traffic"])
    assert got == edge
    assert len(db.scalar_stmts) == 1
    sql = _pg_sql(db.scalar_stmts[0])
    assert "EXCEPT" not in sql.upper()
    assert "onus" in sql
    assert re.search(r"NOT\s*\(?\s*EXISTS", sql.upper())
    assert "onu_graph_rollup" in sql
    assert "min(" in sql.lower()


# ------------------------------------------------- E-13: work_mem per jalur

@pytest.mark.asyncio
async def test_jalur_rollup_work_mem_hanya_bucket_di_atas_granularitas(monkeypatch):
    # Putaran 109 (P6) membalik pin bucket 30 menit putaran 66:
    # rollup traffic kini terpisah per posisi PON, jadi satu ONU bisa
    # punya dua baris pada bucket 30 menit yang sama dan agregasi
    # satu tingkat lama akan menghitungnya dua kali. Semua bucket
    # rollup kini dua tingkat (grup per bucket+ONU) dan memasang
    # work_mem lokal seperti jalur mentah supaya hash tingkat dalam
    # tidak meluap ke disk.
    calls = []

    async def _record(db, *_a, **_k):
        calls.append(db)

    # Penalaan satu statement putaran 507 memuat work_mem ini.
    monkeypatch.setattr(graph_svc, "_set_series_tuning", _record)
    db = _CaptureDb()
    start = datetime(2026, 12, 1, tzinfo=UTC)
    end = start + timedelta(days=1)
    rows = await graph_svc._series_rows_rollup(db, "traffic", start, end,
                                               None, 30)
    assert rows == []
    assert calls == [db], "bucket 30-minute time limit kini dua tingkat + work_mem"
    rows = await graph_svc._series_rows_rollup(db, "traffic", start, end,
                                               None, 240)
    assert rows == []
    assert calls == [db, db], "bucket di atas granularitas memasang work_mem"
    # Kontrol: jalur mentah tetap memasangnya.
    await graph_svc._series_rows_raw(db, "traffic", start, end, None, 240)
    assert calls == [db, db, db]


# ------------------------------------------------- E-13: hapus per OLT 1 statement

class _DeleteDb:
    """Fake bentuk kursor keyset (putaran 325 B325-2): tiap batch
    dua statement, SELECT kunci (id, sampled_at, onu_id) lewat
    .all() lalu DELETE ... RETURNING teragregasi per OLT yang
    diiterasi langsung. batches = daftar (kunci, baris_per_olt);
    sesudah batch habis SELECT kunci menjawab kosong (sapuan
    ulang penutup)."""

    def __init__(self, batches):
        self.batches = list(batches)
        self.execute_stmts = []
        self.commits = 0
        self._pending_delete = None

    async def execute(self, stmt):
        self.execute_stmts.append(stmt)
        sql = str(stmt).upper()
        if "DELETE" in sql:
            rows, self._pending_delete = self._pending_delete, None
            return rows
        keys, per_olt = (self.batches.pop(0) if self.batches
                         else ([], []))
        self._pending_delete = per_olt

        class _Keys:
            def all(self_inner):
                return keys

        return _Keys()

    async def commit(self):
        self.commits += 1


@pytest.mark.asyncio
async def test_delete_batched_by_olt_satu_execute_per_batch(monkeypatch):
    monkeypatch.setattr(graph_svc, "BATCH", 3)
    model = graph_svc.MODELS["signal"]
    from datetime import datetime, timedelta, timezone
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    db = _DeleteDb([
        ([(1, t0, 1), (2, t0 + timedelta(minutes=1), 2),
          (3, t0 + timedelta(minutes=2), 3)], [(11, 2), (12, 1)]),
        ([(4, t0 + timedelta(minutes=3), 1)], [(11, 1)]),
    ])
    total, per_olt = await graph_svc._delete_batched_by_olt(
        db, model, [model.onu_id.in_([1, 2, 3])])
    assert total == 4
    assert per_olt == {11: 3, 12: 1}
    assert sum(per_olt.values()) == total
    # Dua statement per batch (kunci + hapus) plus satu SELECT
    # kunci sapuan ulang penutup yang menjawab kosong.
    assert len(db.execute_stmts) == 5
    assert db.commits == 2
    # SELECT kunci batch kedua membawa perbandingan tupel kursor
    # sesudah kunci terakhir batch pertama.
    key_sql = _pg_sql(db.execute_stmts[2])
    assert "sampled_at" in key_sql and ">" in key_sql
    sql = _pg_sql(db.execute_stmts[1])
    assert "WITH del AS" in sql
    assert "DELETE" in sql.upper() and "RETURNING" in sql.upper()
    assert "GROUP BY" in sql.upper()
    assert "onus" in sql


# ------------------------------------------------- E-13: semantik di DB nyata

async def _db_up() -> bool:
    try:
        from app.core.db import engine
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _seed_graph(tag: str, n_onu: int = 3):
    from app.core.db import SessionLocal
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User

    async with SessionLocal() as db:
        admin = User(username=f"r42{tag}", full_name="Admin",
                     password_hash="x", role="admin", is_active=True)
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"R42-{tag}", host="192.0.2.42", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, is_active=True)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onus = []
        for idx in range(1, n_onu + 1):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                      serial_number=f"R42{tag}{idx}".upper(), status="online")
            db.add(onu)
            onus.append(onu)
        await db.flush()
        ids = (admin.id, olt.id, pon.id, [o.id for o in onus])
        await db.commit()
    return ids


async def _cleanup_graph(ids) -> None:
    from app.core.db import SessionLocal
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu, OnuGraphRollup, OnuSignalHistory
    from app.models.user import User

    admin_id, olt_id, pon_id, onu_ids = ids
    async with SessionLocal() as db:
        await db.execute(delete(OnuGraphRollup).where(
            OnuGraphRollup.onu_id.in_(onu_ids)))
        await db.execute(delete(OnuSignalHistory).where(
            OnuSignalHistory.onu_id.in_(onu_ids)))
        await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.id == pon_id))
        await db.execute(delete(Olt).where(Olt.id == olt_id))
        await db.execute(delete(User).where(User.id == admin_id))
        await db.commit()


@pytest.mark.asyncio
async def test_probe_celah_rollup_semantik_sama_di_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from app.core.db import SessionLocal
    from app.models.onu import OnuGraphRollup, OnuSignalHistory

    ids = await _seed_graph(uuid.uuid4().hex[:6])
    _admin_id, _olt_id, _pon_id, onu_ids = ids
    gap_onu, rolled_onu, empty_onu = onu_ids
    base = datetime(2026, 11, 20, tzinfo=UTC)
    try:
        async with SessionLocal() as db:
            # ONU ber-rollup punya sampel paling tua: tidak boleh menarik
            # jendela. ONU celah (histori tanpa rollup) menentukan gap_min.
            db.add(OnuSignalHistory(onu_id=rolled_onu, rx_power_dbm=-20.0,
                                    status="online", sampled_at=base))
            db.add(OnuSignalHistory(onu_id=gap_onu, rx_power_dbm=-20.0,
                                    status="online",
                                    sampled_at=base + timedelta(hours=5)))
            db.add(OnuSignalHistory(onu_id=gap_onu, rx_power_dbm=-21.0,
                                    status="online",
                                    sampled_at=base + timedelta(hours=9)))
            db.add(OnuGraphRollup(onu_id=rolled_onu, kind="signal",
                                  hour_start=base, sum_a=-20.0, n_a=1,
                                  sum_b=None, n_b=0))  # sum NULL bila n=0 (CHECK 241)
            await db.commit()
        async with SessionLocal() as db:
            got = await graph_svc._rollup_gap_min(
                db, "signal", graph_svc.MODELS["signal"])
        assert got == base + timedelta(hours=5)
    finally:
        await _cleanup_graph(ids)


@pytest.mark.asyncio
async def test_delete_batched_by_olt_db_nyata(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from app.core.db import SessionLocal
    from app.models.onu import OnuSignalHistory

    monkeypatch.setattr(graph_svc, "BATCH", 2)
    ids = await _seed_graph(uuid.uuid4().hex[:6], n_onu=2)
    _admin_id, olt_id, _pon_id, onu_ids = ids
    base = datetime(2026, 11, 20, tzinfo=UTC)
    try:
        async with SessionLocal() as db:
            for i in range(5):
                db.add(OnuSignalHistory(
                    onu_id=onu_ids[i % 2], rx_power_dbm=-20.0,
                    status="online", sampled_at=base + timedelta(hours=i)))
            await db.commit()
        async with SessionLocal() as db:
            model = graph_svc.MODELS["signal"]
            total, per_olt = await graph_svc._delete_batched_by_olt(
                db, model, [model.onu_id.in_(onu_ids)])
        assert total == 5
        assert per_olt == {olt_id: 5}
        assert sum(per_olt.values()) == total
    finally:
        await _cleanup_graph(ids)
