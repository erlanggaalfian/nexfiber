"""Putaran 57 (E kinerja + F tes): jalur panas TR-069/VPN/Graph Data/Detail ONU.

E:
- Resolusi ONU ter-scope satu query (TR-069 _scoped_onu dan aksi ONU
  _onu_and_pon), not pasangan cek-scope + db.get (+ db.get PonPort).
- Pencocokan device ACS contains kolom ramping, not entitas Onu penuh
  (kredensial terenkripsi is not ikut menyeberang).
- Identitas device ACS dibaca tanpa membangun ringkasan penuh;
  daftar device menyaring scope sebelum ringkasan dibangun.
- Cache faults berbagi awalan antar-limit (status 5000 melayani
  daftar 50 tanpa download kedua).
- Nama profil TR-069 Detail ONU datang dari join _onu_rows, bukan
  scalar terpisah per muat detail.
- Probe rollup satu pernyataan dan is not di-cache on sesi
  non-Postgres (fake tes is not saling mewarisi probe).
- Ukuran tabel stats Graph Data satu pernyataan for dua jenis.
- Skrip MikroTik membaca pengaturan sekali; daftar tunnel ramping
  tanpa password_enc.

F:
- reset_module_caches conftest benar-benar mengosongkan cache modul.
- Tidak ada impor antar-modul tes (from test_...) yang tersisa:
  koleksi berkas tes is not lagi bergantung on berkas tes lain.
- Tes DB: semantik get_scoped_onu (scope, soft-delete) di Postgres
  nyata; dilewati jujur tanpa DB lokal.
"""

import base64
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError
from app.core.security import encrypt_secret
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.onu import OnuRow
from app.services import genieacs_service as acs
from app.services import graph_data_service as gsvc
from app.services import onu_action_service, onu_service, tr069_service, vpn_service


def _compile(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


class _CountingResult:
    def __init__(self, *, first=None, rows=(), one=None):
        self._first = first
        self._rows = list(rows)
        self._one = one

    def scalars(self):
        outer = self

        class _Scalars:
            def first(self):
                return outer._first

            def all(self):
                return list(outer._rows)

        return _Scalars()

    def first(self):
        return self._first

    def __iter__(self):
        return iter(self._rows)

    def one(self):
        return self._one

    def all(self):
        return list(self._rows)


class _CountingDb:
    """DB palsu pencatat statement: hasil diatur per potongan SQL."""

    def __init__(self, handler):
        self.handler = handler
        self.statements: list = []
        self.scalar_calls = 0

    async def execute(self, stmt):
        self.statements.append(stmt)
        return self.handler(_compile(stmt))

    async def commit(self):
        return None

    async def scalar(self, stmt):
        self.scalar_calls += 1
        return self.handler(_compile(stmt))


# ---------------------------------------------------------------- E: scope 1 query

async def test_scoped_onu_satu_query_dan_404():
    onu = SimpleNamespace(id=7)
    db = _CountingDb(lambda _sql: _CountingResult(first=onu))
    user = User(id=1, username="root", role="superadmin")
    assert await tr069_service._scoped_onu(db, 7, user) is onu
    assert len(db.statements) == 1
    sql = _compile(db.statements[0])
    assert "deleted_at IS NULL" in sql

    db_none = _CountingDb(lambda _sql: _CountingResult(first=None))
    with pytest.raises(NotFoundError):
        await tr069_service._scoped_onu(db_none, 7, user)
    assert len(db_none.statements) == 1


async def test_onu_and_pon_satu_query_join():
    pair = (SimpleNamespace(id=7), SimpleNamespace(id=3))
    db = _CountingDb(lambda _sql: _CountingResult(first=pair))
    user = User(id=1, username="root", role="superadmin")
    assert await onu_action_service._onu_and_pon(db, 7, user) == pair
    assert len(db.statements) == 1
    assert "pon_ports" in _compile(db.statements[0])


# ------------------------------------------------------- E: detail profil dari join

def test_onu_rows_join_nama_profil_tr069():
    sql = _compile(onu_repo._onu_rows())
    assert "tr069_profiles" in sql
    assert "tr069_profiles.name" in sql
    # Hanya nama profil: kredensial profil tidak ikut query detail.
    assert "password_enc" not in sql.split("tr069_profiles.name")[0].split("FROM")[0] \
        or "tr069_profiles.password_enc" not in sql


def test_row_membawa_nama_profil_hanya_untuk_detail():
    onu = Onu(id=1, olt_id=8, pon_port_id=3, serial_number="ZTEGC1234567",
              onu_index=11, status="online", config_state="success",
              admin_state="enabled", auth_type="sn", wan_remote_access=False)
    detail = onu_service._row(onu, "OLT", 4, 1, None,
                              tr069_profile_name="ACS-Smartolt")
    assert detail["tr069_profile_name"] == "ACS-Smartolt"
    row = onu_service._row(onu, "OLT", 4, 1, None,
                           tr069_profile_name="ACS-Smartolt",
                           fields=OnuRow.model_fields)
    assert "tr069_profile_name" not in row


async def test_detail_tanpa_scalar_profil_terpisah():
    onu = Onu(id=1, olt_id=8, pon_port_id=3, serial_number="ZTEGC1234567",
              onu_index=11, status="online", config_state="success",
              admin_state="enabled", config_method="omci", auth_type="sn",
              wan_remote_access=False,
              tr069_profile_id=5, service_vlan_ids=None)
    row = (onu, "OLT", 4, 1, None, None, 100, None, None, None, None,
           None, None, "online", None, "ACS-Smartolt")
    db = _CountingDb(lambda _sql: _CountingResult())
    user = User(id=1, username="admin", role="admin")
    detail = await onu_service._detail_from_row(db, row, user)
    assert detail.tr069_profile_name == "ACS-Smartolt"
    assert db.scalar_calls == 0
    assert db.statements == []


# ------------------------------------------------------- E: pencocokan device ramping

def _acs_device(serial: str, cr_url: str | None = None) -> dict:
    mgmt = {}
    if cr_url:
        mgmt = {"ManagementServer": {"ConnectionRequestURL": {"_value": cr_url}}}
    return {"_id": f"dev-{serial}",
            "InternetGatewayDevice": {
                "DeviceInfo": {"SerialNumber": {"_value": serial}}, **mgmt}}


async def test_match_devices_query_ramping_tanpa_kredensial():
    onu = SimpleNamespace(id=1, serial_number="HWTC12345678", ip_address=None,
                          name="Customer", config_method="tr069", olt_id=1)
    db = _CountingDb(lambda _sql: _CountingResult(rows=[onu]))
    user = User(id=1, username="root", role="superadmin")
    matched = await tr069_service._match_devices(db, user, [_acs_device("HWTC12345678")])
    assert matched["HWTC12345678"] is onu
    sql = _compile(db.statements[0])
    assert "onus.serial_number" in sql
    assert "pppoe_password_enc" not in sql
    assert "service_vlan_ids" not in sql
    assert "port_configs" not in sql


def test_device_identity_sama_dengan_summary():
    devices = [
        _acs_device("HWTC12345678"),
        {"_id": "dev-x"},
        {"_id": "dev-y", "InternetGatewayDevice": {"DeviceInfo": {"SerialNumber": "bukan-dict"}}},
        {"InternetGatewayDevice": {"DeviceInfo": {"SerialNumber": {"_value": "ZTEG00000001"}}}},
        {},
    ]
    for d in devices:
        summary = acs.device_summary(d)
        assert acs.device_identity(d) == (summary["device_id"], summary["serial_number"])


async def test_scoped_device_ids_tanpa_ringkasan_penuh(monkeypatch):
    def _boom(_d):
        raise AssertionError("device_summary is not boleh dipanggil for identitas")

    monkeypatch.setattr(acs, "device_summary", _boom)
    onu = SimpleNamespace(id=1, serial_number="HWTC12345678", ip_address=None,
                          name="A", config_method="tr069", olt_id=1)
    # Putaran 578: kandidat ONU global satu statement dengan
    # kolom in_scope per baris.
    db = _CountingDb(lambda sql: _CountingResult(rows=[(onu, True)])
                     if "in_scope" in sql.lower()
                     else _CountingResult(rows=[onu]))
    admin = User(id=2, username="admin", role="admin")
    ids = await tr069_service._scoped_device_ids(
        db, admin, [_acs_device("HWTC12345678"), _acs_device("HWTC99999999")])
    assert ids == {"dev-HWTC12345678"}


async def test_list_devices_saring_sebelum_ringkasan(monkeypatch):
    calls: list[str] = []
    real_summary = acs.device_summary

    def counting_summary(d):
        calls.append(str(d.get("_id")))
        return real_summary(d)

    monkeypatch.setattr(acs, "device_summary", counting_summary)
    devices = [_acs_device("HWTC12345678"), _acs_device("HWTC99999999")]

    class _Client:
        async def list_devices(self):
            return devices

    async def fake_client(_db):
        return _Client()

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    onu = SimpleNamespace(id=1, serial_number="HWTC12345678", ip_address=None,
                          name="A", config_method="tr069", olt_id=1)
    # Putaran 578: kandidat ONU global satu statement dengan
    # kolom in_scope per baris.
    db = _CountingDb(lambda sql: _CountingResult(rows=[(onu, True)])
                     if "in_scope" in sql.lower()
                     else _CountingResult(rows=[onu]))
    admin = User(id=2, username="admin", role="admin")
    out = (await tr069_service.list_devices_page(db, admin))[0]
    assert [r["serial_number"] for r in out] == ["HWTC12345678"]
    # Putaran 102 E: baris daftar kini memakai device_list_row,
    # jadi ringkasan penuh tidak dibangun untuk device mana pun,
    # termasuk yang tampil.
    assert calls == []


# ---------------------------------------------------------------- E: cache faults

async def test_faults_cache_awalan_antar_limit():
    client = acs.GenieAcsClient("http://acs57.test")
    calls: list[str] = []

    async def fake_request(_method, path, _body=None, timeout=10.0):
        calls.append(path)
        return [{"_id": "f1"}, {"_id": "f2"}, {"_id": "f3"}]

    client._request = fake_request
    assert len(await client.faults(5000)) == 3
    assert len(await client.faults(50)) == 3
    assert [f["_id"] for f in await client.faults(2)] == ["f1", "f2"]
    assert len(calls) == 1
    # Putaran 190: cache menyimpan himpunan lengkap hasil
    # paginasi; limit di atas ukuran himpunan tetap dilayani
    # cache yang sama (kontrak lama download ulang).
    assert len(await client.faults(6000)) == 3
    assert len(calls) == 1


# ---------------------------------------------------------------- E: Graph Data

async def test_rollup_probe_satu_pernyataan_tanpa_cache_fake():
    db = _CountingDb(lambda _sql: _CountingResult(one=("lo", "hi", "raw")))
    assert await gsvc._rollup_probe(db, "traffic") == ("lo", "hi", "raw")
    assert len(db.statements) == 1
    sql = _compile(db.statements[0])
    assert sql.count("onu_graph_rollup") >= 2
    # Sesi non-Postgres tidak memakai cache: panggilan kedua membaca lagi.
    assert await gsvc._rollup_probe(db, "traffic") == ("lo", "hi", "raw")
    assert len(db.statements) == 2


async def test_stats_ukuran_tabel_satu_pernyataan():
    def handler(sql: str):
        if "pg_total_relation_size" in sql:
            # Ukuran menumpang statement ujung (putaran 565):
            # empat ujung lalu dua ukuran.
            return _CountingResult(one=(None, None, None, None, 111, 222))
        if "count(*)" in sql:
            # Kedua hitungan satu pernyataan (putaran 114).
            return _CountingResult(one=(0, 0))
        # Ujung kedua jenis satu pernyataan (putaran 63): empat ujung.
        return _CountingResult(one=(None, None, None, None))

    db = _CountingDb(handler)
    user = User(id=1, username="root", role="superadmin")
    out = await gsvc.stats(db, user)
    size_sql = [s for s in db.statements if "pg_total_relation_size" in _compile(s)]
    assert len(size_sql) == 1
    by_kind = {s.kind: s for s in out}
    assert by_kind["traffic"].size_bytes == 111
    assert by_kind["signal"].size_bytes == 222


# ---------------------------------------------------------------- E: VPN

async def test_mikrotik_script_satu_bacaan_pengaturan(monkeypatch):
    cfg = dict(vpn_service.DEFAULTS)
    cfg.update({
        "server_host": "vpn.example.test",
        "api_token_enc": base64.b64encode(encrypt_secret("token-induk-uji")).decode(),
    })
    reads: list[int] = []

    async def fake_get_settings(_db):
        reads.append(1)
        return dict(cfg)

    async def fake_ensure_cert(_username):
        return True

    # Skrip membaca pengaturan mentah untuk validasi titik pakai
    # (putaran 265); satu bacaan tetap dijaga.
    monkeypatch.setattr(vpn_service, "_raw_settings", fake_get_settings)
    monkeypatch.setattr(vpn_service, "_ensure_cert", fake_ensure_cert)
    tunnel = SimpleNamespace(
        id=1, username="mikrotik-1",
        password_enc=encrypt_secret("kata-sandi-tunnel-uji"))

    class _Db:
        async def get(self, _model, _pk):
            return tunnel

    name, content = await vpn_service.mikrotik_script(_Db(), 1)
    assert name.endswith("mikrotik-1.rsc")
    assert "vpn.example.test" in content
    assert len(reads) == 1


async def test_list_tunnels_query_ramping_tanpa_password(monkeypatch, tmp_path):
    async def fake_get_settings(_db):
        return dict(vpn_service.DEFAULTS)

    monkeypatch.setattr(vpn_service, "get_settings", fake_get_settings)
    monkeypatch.setattr(vpn_service, "STATUS_LOG", tmp_path / "tidak-ada.log")
    # Putaran 308 B1: hitungan global satu statement agregat
    # (execute pertama), halaman tunnel execute berikutnya.
    # Putaran 316: agregat membawa disconnected eksplisit
    # sebagai kolom ketiga.
    # Putaran 324 E: satu statement agregat+halaman; halaman
    # kosong membawa hitungan (0,0,0) lewat baris NULL.
    db = _CountingDb(
        lambda sql: _CountingResult(rows=[(None, 0, 0, 0)]))
    out = await vpn_service.list_tunnels(db, SimpleNamespace(role="admin"))
    assert out["total"] == 0
    sql = _compile(db.statements[-1])
    assert "vpn_tunnels.username" in sql
    assert "password_enc" not in sql


# ---------------------------------------------------------------- F: kebersihan suite

def test_reset_module_caches_mengosongkan_semua_cache():
    from conftest import reset_module_caches

    from app.services import (
        auth_service,
        genieacs_service,
        graph_data_service,
        olt_service,
        onu_action_service,
        onu_traffic_service,
    )

    auth_service._fails[("u", "1.1.1.1")] = [1.0]
    genieacs_service._devices_cache[("x", None)] = (0.0, [])
    genieacs_service._faults_cache[("x", None)] = (0.0, 50, [])
    graph_data_service._stats_count_cache[("traffic", None)] = (0.0, 1)
    graph_data_service._rollup_probe_cache["traffic"] = (0.0, graph_data_service._cache_generation, (None, None, None))
    graph_data_service._fleet_cache[None] = (0.0, (0, [], [], 0))
    olt_service._interfaces_cache[1] = (0.0, [])
    onu_action_service._refresh_ip_state[1] = {"at": 1.0}
    onu_traffic_service._live_prev[1] = (0.0, 0, 0, 0, 0)
    tr069_service._DERIVE_CACHE[1] = (0.0, None, None)

    reset_module_caches()

    assert auth_service._fails == {}
    assert genieacs_service._devices_cache == {}
    assert genieacs_service._faults_cache == {}
    assert graph_data_service._stats_count_cache == {}
    assert graph_data_service._rollup_probe_cache == {}
    assert graph_data_service._fleet_cache == {}
    assert olt_service._interfaces_cache == {}
    assert onu_action_service._refresh_ip_state == {}
    assert onu_traffic_service._live_prev == {}
    assert tr069_service._DERIVE_CACHE == {}


def test_tidak_ada_impor_antar_modul_tes():
    """Impor from test_... membuat koleksi berkas bergantung berkas lain."""
    offenders = []
    for path in sorted(Path(__file__).parent.glob("test_*.py")):
        for line in path.read_text().splitlines():
            stripped = line.strip()
            if stripped.startswith(("from test_", "import test_")):
                offenders.append(f"{path.name}: {stripped}")
    assert offenders == []


# ---------------------------------------------------------------- F/E: DB nyata

async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def test_get_scoped_onu_semantik_scope_dan_soft_delete():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        owner = User(username=f"r57_{tag}", full_name=tag, password_hash="x",
                     role="admin")
        other = User(username=f"r57o_{tag}", full_name=tag, password_hash="x",
                     role="admin")
        db.add_all([owner, other])
        await db.flush()
        olt = Olt(name=f"r57_{tag}", host="192.0.2.57", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=owner.id, pon_port_count=16,
                  cli_port=41000 + int(tag, 16) % 10000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R57{tag}1", status="online",
                  config_state="success")
        db.add(onu)
        await db.commit()
        ids = (owner.id, other.id, olt.id, pon.id, onu.id)
    try:
        owner_id, other_id, _olt_id, pon_id, onu_id = ids
        async with SessionLocal() as db:
            owner = await db.get(User, owner_id)
            other = await db.get(User, other_id)
            from app.core.rbac import scope_olt_ids

            found = await onu_repo.get_scoped_onu(db, onu_id, scope_olt_ids(owner))
            assert found is not None and found.id == onu_id
            assert await onu_repo.get_scoped_onu(
                db, onu_id, scope_olt_ids(other)) is None
            pair = await onu_repo.get_scoped_onu_with_pon(
                db, onu_id, scope_olt_ids(owner))
            assert pair is not None and pair[1].id == pon_id
            # Soft-delete: resolusi yang sama menjawab None (404 di service).
            onu = await db.get(Onu, onu_id)
            from datetime import UTC, datetime

            onu.deleted_at = datetime.now(UTC)
            await db.commit()
            assert await onu_repo.get_scoped_onu(
                db, onu_id, scope_olt_ids(owner)) is None
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id == ids[4]))
            await db.execute(delete(PonPort).where(PonPort.id == ids[3]))
            await db.execute(delete(Olt).where(Olt.id == ids[2]))
            await db.execute(delete(User).where(User.id.in_([ids[0], ids[1]])))
            await db.commit()
