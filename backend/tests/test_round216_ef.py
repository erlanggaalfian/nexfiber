"""Putaran 216 (rotasi E kinerja + F tes).

E216-1: probe celah rollup (_rollup_gap_min_subquery) membaca
sampel pertama per kandidat lewat probe ujung indeks
(_edge_probe), not join histori + GROUP BY. Bentuk join
menyerahkan pilihan ke planner, yang for signal memilih
hash join + seq scan seluruh histori (terukur produksi
2026-12-09: 406 ms dan 35.520 buffer read per refresh rollup
15-minute time limit for nol kandidat ber-sampel); bentuk probe terukur
165 ms dan 332 buffer read, hasil identik (min luar
mengabaikan NULL kandidat tanpa sampel persis seperti join
membuangnya).

E216-2: ujung tertua stats per OLT menumpang lintasan count
penyegar latar (_compute_stats_by_olt: count + min(sampled_at)
dalam satu GROUP BY per jenis). Bentuk probe per ONU
sebelumnya membayar 4.729 probe indeks per jenis tiap
penyegaran 120 seconds, terukur produksi 2026-12-09 6,1 seconds
for kedua jenis (42.901 heap fetch on probe signal:
entri indeks tertua tiap ONU menunjuk tuple mati sisa purge
sehingga probe LIMIT 1 berjalan melewati entri mati satu per
satu), padahal lintasan count yang sama sudah mengunjungi
setiap baris itu. Bentuk gabungan terukur 1,09-1,21 seconds per
jenis, sama dengan count saja, dan min per OLT-nya identik
dengan bentuk probe (min dari min per ONU = min kelompok;
terbukti di produksi for ketiga OLT ber-sampel dan OLT
tanpa sampel menjawab None di kedua bentuk).

F216: kedua bentuk dikunci tes bentuk SQL + semantik di
bawah, dan paritas DB nyata putaran 165 mengikuti fungsi
gabungannya.
"""

import re
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.services import graph_data_service as graph_svc

T0 = datetime(2026, 11, 8, 3, 0, tzinfo=UTC)
T1 = datetime(2026, 12, 5, 15, 59, tzinfo=UTC)
S0 = datetime(2026, 11, 8, 3, 12, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _clean_stats_caches():
    graph_svc._invalidate_stats_counts()
    # Gerbang permintaan putaran 324: penyegar hanya berjalan
    # sesudah permintaan stats nyata; tes kontrak penyegar
    # ini menyatakan permintaan itu ada.
    graph_svc._note_stats_demand()
    yield
    graph_svc._invalidate_stats_counts()


def _sql(stmt) -> str:
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


class _CaptureDb:
    """Sesi semu penangkap statement scalar (pola putaran 42)."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self, scalar_value=None):
        self.scalar_value = scalar_value
        self.scalar_stmts: list = []

    async def scalar(self, stmt, *a, **k):
        self.scalar_stmts.append(stmt)
        return self.scalar_value


# ------------------------------------------------- E216-1: probe celah rollup

@pytest.mark.asyncio
async def test_probe_celah_rollup_probe_ujung_bukan_join_group():
    edge = datetime(2026, 12, 1, tzinfo=UTC)
    db = _CaptureDb(scalar_value=edge)
    got = await graph_svc._rollup_gap_min(
        db, "signal", graph_svc.MODELS["signal"])
    assert got == edge
    assert len(db.scalar_stmts) == 1
    sql = _sql(db.scalar_stmts[0])
    upper = sql.upper()
    # Kandidat tetap berakar onus + NOT EXISTS rollup (kontrak
    # putaran 42 tidak berubah).
    assert "onus" in sql
    assert re.search(r"NOT\s*\(?\s*EXISTS", upper)
    assert "onu_graph_rollup" in sql
    # Sampel pertama per kandidat adalah probe ujung indeks
    # berbatas satu baris, bukan join histori yang diagregasi:
    # tanpa GROUP BY planner tidak bisa memilih seq scan
    # seluruh histori untuk mengagregasi kandidat.
    assert "GROUP BY" not in upper
    assert "JOIN onu_signal_history" not in sql
    assert "onu_signal_history" in sql
    assert "LIMIT 1" in upper
    assert "min(" in sql.lower()


@pytest.mark.asyncio
async def test_probe_celah_rollup_kedua_jenis_bentuk_sama():
    for kind, table in (("traffic", "onu_traffic_history"),
                        ("signal", "onu_signal_history")):
        db = _CaptureDb(scalar_value=None)
        got = await graph_svc._rollup_gap_min(
            db, kind, graph_svc.MODELS[kind])
        assert got is None
        sql = _sql(db.scalar_stmts[0])
        assert table in sql
        assert "GROUP BY" not in sql.upper()
        # Urutan probe menaik dari ujung tertua indeks
        # (onu_id, sampled_at): entri pertama kandidat adalah
        # sampel tertuanya.
        assert "ORDER BY" in sql.upper()
        assert "DESC" not in sql.upper().split("LIMIT")[0]


# ------------------------------------------ E216-2: count + tertua satu lintasan

class _ByOltDb:
    """Sesi semu lintasan tergrup: traffic {101: (30, T1),
    102: (11, T0)}, signal {101: (7, S0)}; OLT 102 tanpa baris
    signal is not muncul sebagai kelompok."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    def __init__(self):
        self.statements: list[str] = []

    async def execute(self, stmt, *a, **k):
        sql = _sql(stmt)
        self.statements.append(sql)
        if "set_config" in sql:
            return SimpleNamespace(one=lambda: (None, None, None))
        if "onu_traffic_history" in sql:
            return [(101, 30, T1), (102, 11, T0)]
        return [(101, 7, S0)]


@pytest.mark.asyncio
async def test_stats_per_olt_satu_lintasan_count_dan_tertua():
    db = _ByOltDb()
    counts, oldest = await graph_svc._compute_stats_by_olt(db)
    # Tepat satu pernyataan per jenis, masing-masing membawa
    # count DAN min(sampled_at) dalam GROUP BY yang sama:
    # tidak ada pernyataan probe ujung terpisah.
    grouped = [s for s in db.statements if "set_config" not in s]
    assert len(grouped) == 2
    for sql in grouped:
        assert "count(*)" in sql
        assert "min(" in sql.lower()
        assert "GROUP BY onus.olt_id" in sql
        assert "JOIN onus" in sql
    assert counts == {"traffic": {101: 30, 102: 11},
                      "signal": {101: 7}}
    assert oldest == {"traffic": {101: T1, 102: T0},
                      "signal": {101: S0}}
    # Penggabung cakupan membaca kelompok yang sama seperti
    # bentuk probe lama: OLT tanpa kelompok menjawab
    # nol/None, minimum cakupan adalah minimum kelompoknya.
    assert graph_svc._scope_count_from_by_olt(
        counts["traffic"], (101, 102)) == 41
    assert graph_svc._scope_oldest_from_by_olt(
        oldest["traffic"], (101, 102)) == T0
    assert graph_svc._scope_oldest_from_by_olt(
        oldest["signal"], (102,)) is None
    assert graph_svc._scope_count_from_by_olt(
        counts["signal"], (102,)) == 0


@pytest.mark.asyncio
async def test_penyegar_tidak_menembak_probe_tertua_terpisah():
    # Cakupan ter-scope ada di cache: penyegar tetap hanya
    # membayar dua lintasan tergrup (count+tertua), tanpa
    # pernyataan probe per ONU (bentuk lama: pernyataan ketiga
    # berisi subquery LIMIT 1 per ONU tergrup olt_id).
    graph_svc._store_stats_count(
        ("traffic", (101,)), 1, graph_svc._cache_generation)

    class _FactoryDb(_ByOltDb):
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    sessions: list[_FactoryDb] = []

    def factory():
        db = _FactoryDb()
        sessions.append(db)
        return db

    await graph_svc._refresh_stats_once(session_factory=factory)
    assert len(sessions) == 1
    grouped = [s for s in sessions[0].statements
               if "set_config" not in s]
    assert len(grouped) == 2
    assert not any("LIMIT 1" in s.upper() for s in grouped)
    # Ujung tertua ter-scope tetap tersimpan dari lintasan
    # yang sama.
    assert graph_svc._stats_oldest_cache[
        ("traffic", (101,))][2] == T1
    assert graph_svc._stats_count_cache[
        ("traffic", (101,))][1] == 30


def test_fungsi_probe_tertua_lama_tidak_ada():
    # Bentuk probe per ONU tergrup dibuang putaran 216 E;
    # menghidupkannya lagi berarti membayar probe 6,1 detik
    # tiap penyegaran tanpa kebutuhan (min menumpang count).
    assert not hasattr(graph_svc, "_stats_oldest_by_olt")
    assert not hasattr(graph_svc, "_compute_stats_counts_by_olt")


# ------------------------------------------ D216-1: wan_vlan terbukti tanpa tag

from app.services import genieacs_service as acs
from app.services import tr069_service


def _v(value):
    return {"_value": value}


def _device_vlan(x_hw_vlan="absen", vlan_id="absen", ppp_type="IP_Routed"):
    ppp = {
        "Name": _v("2_INTERNET_R"),
        "Enable": _v(True),
        "ConnectionStatus": _v("Connected"),
        "ConnectionType": _v(ppp_type),
        "ExternalIPAddress": _v("172.29.1.10"),
        "Username": _v("pel216@example.net"),
    }
    if x_hw_vlan != "absen":
        ppp["X_HW_VLAN"] = _v(x_hw_vlan)
    if vlan_id != "absen":
        ppp["VLANID"] = _v(vlan_id)
    return {
        "_id": "000AC2-TEST-216",
        "InternetGatewayDevice": {
            "WANDevice": {"1": {"WANConnectionDevice": {
                "2": {"WANPPPConnection": {"1": ppp}},
            }}},
        },
    }


def _onu216():
    return SimpleNamespace(
        onu_mode="routing", wan_mode="pppoe",
        pppoe_username="pel216@example.net",
        pppoe_password_enc="cipher", wan_ip_address="172.29.1.10",
        wan_vlan=15, ip_address=None, mgmt_ip_mode=None)


def test_wan_entries_tandai_x_hw_vlan_nol_tanpa_tag():
    entry = acs.wan_entries(_device_vlan(x_hw_vlan=0))["ppp"][0]
    assert entry["vlan"] is None
    assert entry["vlan_untagged"] is True
    # X_HW_VLAN 0 menang atas VLANID basi: laporan tanpa tag
    # device tidak boleh jatuh ke VLANID lama.
    entry = acs.wan_entries(
        _device_vlan(x_hw_vlan=0, vlan_id=15))["ppp"][0]
    assert entry["vlan"] is None
    assert entry["vlan_untagged"] is True
    # Parameter absen bukan laporan tanpa tag.
    entry = acs.wan_entries(_device_vlan())["ppp"][0]
    assert entry["vlan"] is None
    assert entry["vlan_untagged"] is False
    # Nilai rusak/di luar rentang bukan bukti tanpa tag.
    for rusak in (4095, "abc", True):
        entry = acs.wan_entries(
            _device_vlan(x_hw_vlan=rusak))["ppp"][0]
        assert entry["vlan_untagged"] is False, rusak
    # VLAN sah tidak ditandai.
    entry = acs.wan_entries(_device_vlan(x_hw_vlan=15))["ppp"][0]
    assert entry["vlan"] == 15
    assert entry["vlan_untagged"] is False


def test_derive_x_hw_vlan_nol_mengosongkan_wan_vlan_basi():
    derived = tr069_service._derive_from_device(
        _device_vlan(x_hw_vlan=0))
    assert derived["_wan_vlan_proven_absent"] is True
    assert derived["wan_vlan"] is None
    onu = _onu216()
    assert tr069_service.apply_derived_wan(onu, derived) is True
    assert onu.wan_vlan is None
    # Mode PPPoE tetap terbaca: IP dan kredensial tidak ikut
    # dibersihkan oleh pengosongan VLAN.
    assert onu.wan_ip_address == "172.29.1.10"
    assert onu.pppoe_username == "pel216@example.net"


def test_derive_vlan_absen_wan_vlan_lama_bertahan():
    derived = tr069_service._derive_from_device(_device_vlan())
    assert derived.get("_wan_vlan_proven_absent") is not True
    onu = _onu216()
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_vlan == 15


def test_derive_bridging_tanpa_tag_mengosongkan_wan_vlan():
    derived = tr069_service._derive_from_device(
        _device_vlan(x_hw_vlan=0, ppp_type="PPPoE_Bridged"))
    assert derived["wan_mode"] == "bridging"
    assert derived["_wan_vlan_proven_absent"] is True
    onu = _onu216()
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_vlan is None
    # IP WAN terakhir tetap tampil (perintah pemilik 2026-12-14).
    assert onu.wan_ip_address == "172.29.1.10"


def test_derive_vlan_sah_menimpa_wan_vlan_lama():
    derived = tr069_service._derive_from_device(
        _device_vlan(x_hw_vlan=200))
    assert derived.get("_wan_vlan_proven_absent") is not True
    onu = _onu216()
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_vlan == 200
