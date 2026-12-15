"""Putaran 308 backend rotasi A (API) + B (lapisan data).

A308-1: Customer ID kosong pada authorize selalu 422:
validator clean_name menolak kosong dan gerbang service
menolak non-str, jadi derivasi dari username PPPoE/serial
(keputusan 2026-12-11) tidak pernah tercapai. Kini kosong
menjadi None, derivasi berjalan di _check_authorize sebelum
cek duplikat.

A308-2: payload rantai onu_mode sesudah authorize tidak
memuat wan_remote, jadi worker menulis security-mgmt
discard dan menimpa pilihan WAN remote access operator.
Payload rantai kini membawa wan_remote dari baris ONU.

A308-3: wan_mode=static authorize tidak bisa dipenuhi API
(tidak ada field trio). Kini AuthorizeBody membawa
wan_ip/subnet_mask/gateway/dns, trio dinilai kesatuan +
duplikat IP WAN di _check_authorize, tersimpan ke kolom
WAN baris yang dibaca rantai.

A308-4: trio IP manajemen statis authorize tanpa validasi
pintu masuk/duplikat. Kini cermin _prepare_mgmt_ip:
static wajib trio sah + VLAN/profil manajemen ada + IP
tidak dipegang ONU lain; dhcp/inactive menolak trio.

A308-5: tr069_profile_id authorize tidak divalidasi:
id asing menjawab 409 FK generik, profil nonaktif diganti
default diam-diam, enabled=false + profil mengikat
belakangan lewat resync. Kini 404/422 di pintu masuk.

A308-6: gerbang titik dua Name/Description tidak menyala
di service karena label "Name"/"Description" tidak cocok
label builder "ONU Name"/"ONU Description"; titik dua
lolos lalu ditulis ulang diam-diam worker. Label service
kini label builder.

A308-7: int query/path koersinya longgar. Pydantic menerima
"1.0" menjadi 1, "1_0" menjadi 10, "+5"/" 5" menjadi 5 atas
string query/path, jadi GET /api/olts/1_0 menjawab OLT 10 dan
?page=1_0 membuka halaman 10 — baris/halaman lain dari yang
ditulis klien, tanpa galat. BeforeValidator dibuang FastAPI
pada field query/path (probe putaran 304/308), jadi aturan
digit ASCII polos hidup di core schema DigitInt (kelas int):
PathId/SlotPort/QueryIdInt dan semua paginasi router
(limit/offset/page/size) kini menolak bentuk asing 422,
batas ge/le dan bentuk galat tidak berubah.

A308-8: nama berkas ekspor CSV beresolusi menit: dua
ekspor berfilter berbeda dalam menit yang sama menyarankan
nama sama. Cap kini berdetik.

B308-1: hitungan VPN total dan connected dua count terpisah
membaca dua snapshot; tunnel yang dibuat+terhubung di antara
keduanya membuat connected > total dan disconnected negatif.
Kini satu agregat count + count FILTER atas himpunan sama.

B308-2: total daftar dan halamannya dua statement terpisah
(log per ONU, profil TR-069, opsi tipe ONU) membaca dua
snapshot; baris yang masuk/keluar di antara keduanya membuat
total tidak menjumlah ke halaman yang disajikan. Kini satu
statement CTE halaman+total pola list_jobs_with_total.
"""

from types import SimpleNamespace

import pytest

MANAGER = SimpleNamespace(role="superadmin", id=1, admin_id=None)


# ---------------------------------------------------------------- A308-7
def _mini_client():
    from fastapi import FastAPI, Query
    from fastapi.testclient import TestClient

    from app.schemas.base import DigitInt, PathId, QueryIdInt

    app = FastAPI()

    @app.get("/olts/{olt_id}")
    def get_olt(olt_id: PathId):
        return {"id": olt_id}

    @app.get("/onus")
    def list_onus(page: DigitInt = Query(1, ge=1, le=10000),
                  olt_id: list[QueryIdInt] | None = Query(None)):
        return {"page": page, "olt_id": olt_id}

    return TestClient(app, raise_server_exceptions=False), app


@pytest.mark.parametrize("raw", ["1_0", "1.0", "+5", "%205", "-5", "5e1"])
def test_a308_7_path_id_menolak_bentuk_asing(raw):
    client, _app = _mini_client()
    assert client.get(f"/olts/{raw}").status_code == 422
    ok = client.get("/olts/5")
    assert ok.status_code == 200 and ok.json() == {"id": 5}


@pytest.mark.parametrize("raw", ["1_0", "1.0", "+2", "%202"])
def test_a308_7_paginasi_dan_filter_id_menolak_bentuk_asing(raw):
    client, _app = _mini_client()
    assert client.get(f"/onus?page={raw}").status_code == 422
    assert client.get(f"/onus?olt_id={raw}").status_code == 422
    ok = client.get("/onus?page=2&olt_id=3&olt_id=4")
    assert ok.status_code == 200
    assert ok.json() == {"page": 2, "olt_id": [3, 4]}
    # Tanpa parameter: default int Query ikut divalidasi
    # FastAPI dan harus lolos cabang int ketat DigitInt.
    default = client.get("/onus")
    assert default.status_code == 200
    assert default.json() == {"page": 1, "olt_id": None}
    # Batas ge/le lama tetap dinilai sesudah pola digit.
    assert client.get("/onus?page=0").status_code == 422
    assert client.get("/onus?page=10001").status_code == 422


def test_a308_7_openapi_tetap_integer():
    _client, app = _mini_client()
    params = app.openapi()["paths"]["/onus"]["get"]["parameters"]
    page = next(p for p in params if p["name"] == "page")
    assert page["schema"]["type"] == "integer"
    assert page["schema"]["ge"] == 1 and page["schema"]["le"] == 10000


# ---------------------------------------------------------------- B308-1
class _Result:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)

    def one(self):
        return self._rows[0]

    def scalars(self):
        return self

    def all(self):
        return [row[0] if isinstance(row, tuple) else row
                for row in self._rows]


class _FakeDb:
    """Sesi palsu: execute menjawab baris antrean per panggilan,
    scalar dicatat (jalur baru tidak boleh memanggilnya)."""

    def __init__(self, execute_rows):
        self._queue = list(execute_rows)
        self.execute_stmts = []
        self.scalar_calls = 0

    async def execute(self, stmt):
        self.execute_stmts.append(stmt)
        return _Result(self._queue.pop(0))

    async def scalar(self, stmt):
        self.scalar_calls += 1
        return 999


@pytest.mark.asyncio
async def test_b308_1_vpn_total_connected_satu_agregat(monkeypatch):
    from app.services import vpn_service

    async def fake_settings(db):
        return {"subnet": "10.0.0.0/24", "server_host": "vpn.example",
                "port": 1194, "enabled": True}

    async def fake_live():
        return {"u1": {}}

    monkeypatch.setattr(vpn_service, "get_settings", fake_settings)
    monkeypatch.setattr(vpn_service, "_read_live_status", fake_live)
    # Satu execute (putaran 324 E): CTE agregat (total,
    # connected, disconnected eksplisit putaran 316) dan
    # halaman dalam statement yang sama, bukan agregat lalu
    # halaman pada dua snapshot.
    def _tunnel(i, name):
        return SimpleNamespace(
            id=i, username=name, routes=[], status="disconnected",
            client_ip=None, tunnel_ip=None, last_seen_at=None,
            cert_issued_at=None, created_at=None, updated_at=None)

    db = _FakeDb([[(_tunnel(1, "u1"), 3, 1, 2),
                   (_tunnel(2, "u2"), 3, 1, 2),
                   (_tunnel(3, "u3"), 3, 1, 2)]])
    out = await vpn_service.list_tunnels(db, MANAGER)
    assert out["total"] == 3
    assert out["connected"] == 1
    assert out["disconnected"] == 2
    assert [t["username"] for t in out["tunnels"]] == ["u1", "u2", "u3"]
    assert db.scalar_calls == 0
    assert len(db.execute_stmts) == 1
    from sqlalchemy.dialects import postgresql

    sql = str(db.execute_stmts[0].compile(
        dialect=postgresql.dialect()))
    assert sql.lstrip().upper().startswith("WITH")
    assert "count" in sql.lower() and "filter" in sql.lower()


# ---------------------------------------------------------------- B308-2
@pytest.mark.asyncio
async def test_b308_2_log_per_onu_satu_statement():
    from app.repositories import onu_repo

    log1 = SimpleNamespace(id=11)
    log2 = SimpleNamespace(id=10)
    db = _FakeDb([[(log1, "andi", True, 7), (log2, None, False, 7)]])
    rows, total = await onu_repo.logs_with_total(db, 42, 50, 0)
    assert total == 7
    assert rows == [(log1, "andi", True), (log2, None, False)]
    assert db.scalar_calls == 0
    assert len(db.execute_stmts) == 1
    from sqlalchemy.dialects import postgresql

    sql = str(db.execute_stmts[0].compile(
        dialect=postgresql.dialect()))
    assert sql.lstrip().upper().startswith("WITH")
    # Ekor paginasi: halaman kosong tetap membawa total.
    db_empty = _FakeDb([[(None, None, None, 7)]])
    rows, total = await onu_repo.logs_with_total(db_empty, 42, 50, 500)
    assert rows == [] and total == 7


@pytest.mark.asyncio
async def test_b308_2_profil_tr069_satu_statement():
    from app.services import tr069_service

    profile = SimpleNamespace(
        id=3, name="ACS", acs_url="http://acs.example",
        username="acs", password_enc=b"x",
        periodic_inform_interval=300, mgmt_vlan=100,
        mgmt_priority=2, vlan_mode="management",
        is_default=True, is_active=True, description=None,
        created_at=None, updated_at=None)
    db = _FakeDb([[(profile, 5)]])
    rows, total = await tr069_service.list_profiles_page(db, MANAGER)
    assert total == 5
    assert [r["id"] for r in rows] == [3]
    assert db.scalar_calls == 0
    assert len(db.execute_stmts) == 1


@pytest.mark.asyncio
async def test_b308_2_opsi_tipe_onu_satu_statement():
    from app.services import onu_service

    db = _FakeDb([[("HG8245", 3), ("F660", 3)]])
    rows, total = await onu_service.list_onu_type_options(
        db, MANAGER, limit=100, offset=0)
    assert rows == ["HG8245", "F660"]
    assert total == 3
    assert db.scalar_calls == 0
    assert len(db.execute_stmts) == 1


# ---------------------------------------------------------------- A308-1..6
def _authorize_body(**kw):
    from app.schemas.onu import AuthorizeBody

    # customer_id eksplisit supaya tes gerbang lain gagal di
    # kode lama karena gerbangnya, bukan karena penolakan
    # customer_id kosong lama.
    base = {"olt_id": 1, "serial_number": "FHTTC19C68C4",
            "customer_name": "Budi", "customer_id": "CUST-1"}
    base.update(kw)
    return AuthorizeBody(**base)


class _AuthorizeDb:
    """Sesi palsu _check_authorize: scalar menjawab baris PON,
    get menjawab profil TR-069 antrean."""

    def __init__(self, profile=None):
        self.profile = profile
        self.customer_checks = []

    async def scalar(self, stmt):
        return SimpleNamespace(id=5, max_onus=128, slot=1, port=1)

    async def get(self, model, pk):
        return self.profile


def _stub_authorize(monkeypatch, db, *, customer_taken=False,
                    mgmt_holder=None, wan_holder=None,
                    mgmt_numbers=frozenset({100})):
    from app.services import onu_service

    olt = SimpleNamespace(id=1, is_active=True, deleted_at=None,
                          max_onu_per_port=128)

    async def _true(*a, **k):
        return True

    async def _false(*a, **k):
        return False

    async def _lock(*a, **k):
        return olt, True

    async def _pending(*a, **k):
        return SimpleNamespace(pon_port_id=5, onu_type="ALL-ONT")

    async def _customer(db_, cid):
        db.customer_checks.append(cid)
        return customer_taken

    async def _profiles_share(*a, **k):
        return {}

    async def _vlan_share(*a, **k):
        return SimpleNamespace(id=9, vlan_id=200, is_active=True,
                               olt_id=1, type="wan")

    async def _egress(*a, **k):
        return None

    async def _mgmt_numbers(*a, **k):
        return set(mgmt_numbers)

    async def _mgmt_holder(*a, **k):
        return mgmt_holder

    async def _wan_holder(*a, **k):
        return wan_holder

    monkeypatch.setattr(onu_service.olt_repo, "exists_active", _true)
    monkeypatch.setattr(onu_service.olt_repo, "try_lock_olt", _lock)
    monkeypatch.setattr(onu_service.olt_repo, "exists_active_share", _true)
    monkeypatch.setattr(onu_service.onu_repo, "get_pending", _pending)
    monkeypatch.setattr(onu_service, "_serial_taken", _false)
    monkeypatch.setattr(onu_service.onu_repo, "exists_customer_id",
                        _customer)
    monkeypatch.setattr(onu_service, "_pon_index_full", _false)
    monkeypatch.setattr(onu_service.onu_repo, "lock_speed_profiles_share",
                        _profiles_share)
    monkeypatch.setattr(onu_service.onu_repo, "lock_vlan_share",
                        _vlan_share)
    monkeypatch.setattr(onu_service, "require_vlan_egress", _egress)
    monkeypatch.setattr(onu_service.onu_repo, "management_vlan_numbers",
                        _mgmt_numbers)
    monkeypatch.setattr(onu_service.onu_repo, "static_mgmt_ip_holder",
                        _mgmt_holder)
    monkeypatch.setattr(onu_service.onu_repo, "static_wan_ip_holder",
                        _wan_holder)
    from app.services import onu_action_service

    async def _tcont(*a, **k):
        return "MGMT-10M"

    monkeypatch.setattr(onu_action_service, "_mgmt_tcont_profile_name",
                        _tcont)
    return onu_service


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_a308_1_customer_id_kosong_lolos_skema(raw):
    body = _authorize_body(customer_id=raw)
    assert body.customer_id is None


@pytest.mark.asyncio
async def test_a308_1_derivasi_customer_id_dari_pppoe(monkeypatch):
    db = _AuthorizeDb()
    svc = _stub_authorize(monkeypatch, db)
    body = _authorize_body(
        customer_id=None, wan_mode="pppoe",
        pppoe_username="budi@isp", pppoe_password="rahasia1")
    await svc._check_authorize(db, body, MANAGER)
    assert body.customer_id == "budi"
    assert db.customer_checks == ["budi"]


@pytest.mark.asyncio
async def test_a308_1_derivasi_customer_id_dari_serial(monkeypatch):
    db = _AuthorizeDb()
    svc = _stub_authorize(monkeypatch, db)
    body = _authorize_body(customer_id="")
    await svc._check_authorize(db, body, MANAGER)
    assert body.customer_id == "FHTTC19C68C4"
    assert db.customer_checks == ["FHTTC19C68C4"]


@pytest.mark.asyncio
async def test_a308_1_duplikat_nilai_turunan_409(monkeypatch):
    from app.core.exceptions import ConflictError

    db = _AuthorizeDb()
    svc = _stub_authorize(monkeypatch, db, customer_taken=True)
    body = _authorize_body(
        customer_id=None, wan_mode="pppoe",
        pppoe_username="budi@isp", pppoe_password="rahasia1")
    with pytest.raises(ConflictError):
        await svc._check_authorize(db, body, MANAGER)


def test_a308_2_payload_rantai_membawa_wan_remote():
    from app.services import onu_service
    from app.services.onu_action_service import _parse_wan_remote

    onu = SimpleNamespace(
        onu_mode="routing", wan_mode="pppoe", wan_vlan=200,
        wan_remote_access=True, pppoe_username="budi@isp",
        pppoe_password_enc=None)
    payload = onu_service._chained_wan_payload(onu, None)
    assert payload["wan_remote"] is True
    assert _parse_wan_remote(payload) is True
    onu.wan_remote_access = False
    payload = onu_service._chained_wan_payload(onu, None)
    assert payload["wan_remote"] is False
    assert _parse_wan_remote(payload) is False


@pytest.mark.asyncio
async def test_a308_3_wan_static_tanpa_trio_422(monkeypatch):
    from app.core.exceptions import ValidationAppError

    db = _AuthorizeDb()
    svc = _stub_authorize(monkeypatch, db)
    body = _authorize_body(wan_mode="static", vlan_id=9)
    with pytest.raises(ValidationAppError):
        await svc._check_authorize(db, body, MANAGER)


@pytest.mark.asyncio
async def test_a308_3_wan_static_bertrio_sah(monkeypatch):
    db = _AuthorizeDb()
    svc = _stub_authorize(monkeypatch, db)
    body = _authorize_body(
        wan_mode="static", vlan_id=9, wan_ip="10.20.0.10",
        subnet_mask="255.255.255.0", gateway="10.20.0.1",
        dns="8.8.8.8")
    await svc._check_authorize(db, body, MANAGER)
    assert body.wan_ip == "10.20.0.10"
    assert body.subnet_mask == "255.255.255.0"
    assert body.gateway == "10.20.0.1"
    assert body.dns == "8.8.8.8"


@pytest.mark.asyncio
async def test_a308_3_wan_static_duplikat_dan_trio_asing(monkeypatch):
    from app.core.exceptions import ValidationAppError

    db = _AuthorizeDb()
    svc = _stub_authorize(monkeypatch, db, wan_holder="FHTTC9999999")
    body = _authorize_body(
        wan_mode="static", vlan_id=9, wan_ip="10.20.0.10",
        subnet_mask="255.255.255.0", gateway="10.20.0.1")
    with pytest.raises(ValidationAppError):
        await svc._check_authorize(db, body, MANAGER)
    body2 = _authorize_body(wan_mode="dhcp", wan_ip="10.20.0.10")
    with pytest.raises(ValidationAppError):
        await svc._check_authorize(db, body2, MANAGER)


@pytest.mark.asyncio
async def test_a308_4_mgmt_static_sampah_dan_trio_dhcp_422(monkeypatch):
    from app.core.exceptions import ValidationAppError

    db = _AuthorizeDb()
    svc = _stub_authorize(monkeypatch, db)
    body = _authorize_body(mgmt_mode="static", mgmt_ip="999.1.1.1",
                           mgmt_subnet_mask="255.255.255.0",
                           mgmt_gateway="10.111.0.1")
    with pytest.raises(ValidationAppError):
        await svc._check_authorize(db, body, MANAGER)
    body2 = _authorize_body(mgmt_mode="dhcp", mgmt_ip="10.111.0.10")
    with pytest.raises(ValidationAppError):
        await svc._check_authorize(db, body2, MANAGER)
    body3 = _authorize_body(mgmt_mode="static",
                            mgmt_ip="10.111.0.10",
                            mgmt_subnet_mask="255.255.255.0")
    with pytest.raises(ValidationAppError):
        await svc._check_authorize(db, body3, MANAGER)


@pytest.mark.asyncio
async def test_a308_4_mgmt_static_duplikat_dan_sah(monkeypatch):
    from app.core.exceptions import ValidationAppError

    db = _AuthorizeDb()
    svc = _stub_authorize(monkeypatch, db, mgmt_holder="FHTTC8888888")
    body = _authorize_body(mgmt_mode="static", mgmt_ip="10.111.0.10",
                           mgmt_subnet_mask="255.255.255.0",
                           mgmt_gateway="10.111.0.1")
    with pytest.raises(ValidationAppError):
        await svc._check_authorize(db, body, MANAGER)

    db2 = _AuthorizeDb()
    svc2 = _stub_authorize(monkeypatch, db2)
    body2 = _authorize_body(mgmt_mode="static", mgmt_ip="10.111.0.10",
                            mgmt_subnet_mask="255.255.255.0",
                            mgmt_gateway="10.111.0.1")
    await svc2._check_authorize(db2, body2, MANAGER)
    assert body2.mgmt_ip == "10.111.0.10"


@pytest.mark.asyncio
async def test_a308_5_profil_tr069_tidak_ada_404(monkeypatch):
    from app.core.exceptions import NotFoundError

    db = _AuthorizeDb(profile=None)
    svc = _stub_authorize(monkeypatch, db)
    body = _authorize_body(tr069_profile_id=999999)
    with pytest.raises(NotFoundError):
        await svc._check_authorize(db, body, MANAGER)


@pytest.mark.asyncio
async def test_a308_5_profil_tr069_nonaktif_dan_mati_berprofil(
        monkeypatch):
    from app.core.exceptions import NotFoundError, ValidationAppError

    inactive = SimpleNamespace(id=4, is_active=False)
    db = _AuthorizeDb(profile=inactive)
    svc = _stub_authorize(monkeypatch, db)
    with pytest.raises(NotFoundError):
        await svc._check_authorize(
            db, _authorize_body(tr069_profile_id=4), MANAGER)

    active = SimpleNamespace(id=4, is_active=True)
    db2 = _AuthorizeDb(profile=active)
    svc2 = _stub_authorize(monkeypatch, db2)
    with pytest.raises(ValidationAppError):
        await svc2._check_authorize(
            db2, _authorize_body(tr069_profile_id=4,
                                 tr069_enabled=False), MANAGER)
    await svc2._check_authorize(
        db2, _authorize_body(tr069_profile_id=4), MANAGER)


@pytest.mark.asyncio
async def test_a308_6_titik_dua_ditolak_authorize_dan_update_info(
        monkeypatch):
    from app.core.exceptions import ValidationAppError
    from app.schemas.onu import OnuInfoBody

    db = _AuthorizeDb()
    svc = _stub_authorize(monkeypatch, db)
    with pytest.raises(ValidationAppError):
        await svc._check_authorize(
            db, _authorize_body(name="ONU-6:106"), MANAGER)
    with pytest.raises(ValidationAppError):
        await svc._check_authorize(
            db, _authorize_body(description="desc: x"), MANAGER)
    await svc._check_authorize(
        db, _authorize_body(name="ONU-6-106"), MANAGER)

    class _BoomDb:
        def __getattr__(self, name):
            raise AssertionError("db disentuh sebelum validasi")

    onu = SimpleNamespace(id=1, customer_id="C1")
    with pytest.raises(ValidationAppError):
        await svc._update_info_onu(
            _BoomDb(), onu, OnuInfoBody(name="ONU-6:106"), MANAGER)


# ---------------------------------------------------------------- A308-8
@pytest.mark.asyncio
async def test_a308_8_nama_berkas_csv_berdetik(monkeypatch):
    import re

    from app.routers import onus as onus_router
    from app.services import onu_service

    async def fake_export(*a, **k):
        async def chunks():
            yield b"serial\n"

        return SimpleNamespace(chunks=chunks(), total=1)

    monkeypatch.setattr(onu_service, "open_csv_export", fake_export)
    response = await onus_router.export_csv(
        db=None, user=MANAGER)
    disposition = response.headers["Content-Disposition"]
    assert re.search(r'filename="onu-\d{8}-\d{6}\.csv"', disposition)
