"""Putaran 316 (rotasi A API + B lapisan data) — KPI VPN jujur.

A316-1/B316-1: hitungan VPN menghitung semua status
non-connected sebagai disconnected (disconnected = total -
connected) di list_tunnels dan kedua jalur sync_status,
selaras temuan frontend F315-5 yang sudah membuat pill
status asing menjadi Unknown. Domain DB memang terikat
constraint dua nilai, tetapi hitungan tidak boleh bergantung
pada asumsi itu: status asing jatuh ke unknown.

B316-2: sync_status menghitung connected sebelum commit dan
memasukkan tunnel yang terhapus di tengah siklus ke total:
tunnel yang commit-nya gagal (rollback, status DB lama
bertahan) tetap terhitung connected, dan tunnel terhapus
terhitung disconnected. Hitungan hasil kini dinilai dari
status yang benar-benar ter-commit siklus ini.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import SQLAlchemyError

from app.services import vpn_service as vpn


def _tunnel(username="mikrotik-1", status="disconnected", **over):
    base = dict(
        id=1, username=username, status=status,
        client_ip=None, tunnel_ip=None,
        last_seen_at=datetime.now(UTC), routes=[],
        cert_issued_at=None, created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC))
    base.update(over)
    return SimpleNamespace(**base)


class _SyncDb:
    """Fake sesi sync: commit bisa digagalkan per username."""

    def __init__(self, tunnels, fail_commit_for=()):
        self.tunnels = tunnels
        self.fail_commit_for = set(fail_commit_for)
        self._current = None

    async def execute(self, stmt):
        tunnels = self.tunnels

        class _Scalars:
            def all(self_inner):
                return list(tunnels)

        class _R:
            def scalars(self_inner):
                return _Scalars()
        return _R()

    async def commit(self):
        if self._current in self.fail_commit_for:
            raise SQLAlchemyError("commit gagal (tes)")

    async def rollback(self):
        pass


def _wire_sync(monkeypatch, live, deleted_ids=()):
    async def fake_read():
        return live

    async def fake_lock(db, tunnel_id):
        if tunnel_id in deleted_ids:
            return None
        db._current = next(
            t.username for t in db.tunnels if t.id == tunnel_id)
        return next(t for t in db.tunnels if t.id == tunnel_id)

    async def fake_noop(*args, **kwargs):
        return None

    async def fake_chap(db, tunnels=None):
        return []

    monkeypatch.setattr(vpn, "_read_live_status", fake_read)
    monkeypatch.setattr(vpn, "_lock_tunnel", fake_lock)
    monkeypatch.setattr(vpn, "_apply_routes", fake_noop)
    monkeypatch.setattr(vpn, "_ccd_write", fake_noop)
    monkeypatch.setattr(vpn, "_sweep_orphan_routes", fake_noop)
    monkeypatch.setattr(vpn, "_sync_chap_secrets", fake_chap)


_LIVE = {"mikrotik-1": {"client_ip": "203.0.113.9",
                        "tunnel_ip": "10.198.198.2"}}


@pytest.mark.asyncio
async def test_b316_2_commit_gagal_tidak_terhitung_connected(monkeypatch):
    a = _tunnel("mikrotik-1", id=1)
    b = _tunnel("mikrotik-2", id=2)
    _wire_sync(monkeypatch, _LIVE)
    out = await vpn.sync_status(
        _SyncDb([a, b], fail_commit_for={"mikrotik-1"}))
    # Commit tunnel A rollback: status DB-nya tidak berubah,
    # jadi hasil tidak boleh mengakuinya connected maupun
    # memasukkannya ke total siklus ini.
    assert out["route_failures"] == ["mikrotik-1"]
    assert out["total"] == 1
    assert out["connected"] == 0
    assert out["disconnected"] == 1
    assert out["unknown"] == 0


@pytest.mark.asyncio
async def test_b316_2_tunnel_terhapus_tengah_siklus_tidak_terhitung(
        monkeypatch):
    a = _tunnel("mikrotik-1", id=1)
    b = _tunnel("mikrotik-2", id=2)
    _wire_sync(monkeypatch, _LIVE, deleted_ids={1})
    out = await vpn.sync_status(_SyncDb([a, b]))
    # Tunnel terhapus di bawah kunci tidak ada lagi di DB:
    # bukan disconnected, memang tidak ada.
    assert out["total"] == 1
    assert out["connected"] == 0
    assert out["disconnected"] == 1


@pytest.mark.asyncio
async def test_a316_1_status_asing_sync_menjadi_unknown(monkeypatch):
    a = _tunnel("mikrotik-1", id=1, status="weird")
    _wire_sync(monkeypatch, {})
    out = await vpn.sync_status(_SyncDb([a]))
    assert out["total"] == 1
    assert out["connected"] == 0
    assert out["disconnected"] == 0
    assert out["unknown"] == 1


@pytest.mark.asyncio
async def test_a316_1_status_asing_log_tak_terbaca_menjadi_unknown(
        monkeypatch):
    async def fake_read():
        raise OSError("log hilang (tes)")

    monkeypatch.setattr(vpn, "_read_live_status", fake_read)
    a = _tunnel("mikrotik-1", id=1, status="weird")
    b = _tunnel("mikrotik-2", id=2, status="connected")
    out = await vpn.sync_status(_SyncDb([a, b]))
    assert out["status_log_readable"] is False
    assert out["total"] == 2
    assert out["connected"] == 1
    assert out["disconnected"] == 0
    assert out["unknown"] == 1


@pytest.mark.asyncio
async def test_b316_2_helper_gagal_commit_sukses_tetap_terhitung(
        monkeypatch):
    # Penjaga: kegagalan helper bukan kegagalan DB; status
    # tunnel tetap ter-commit (semantik lama) dan terhitung.
    a = _tunnel("mikrotik-1", id=1)
    _wire_sync(monkeypatch, _LIVE)

    async def fake_routes(t, remove=False):
        raise RuntimeError("helper gagal (tes)")

    monkeypatch.setattr(vpn, "_apply_routes", fake_routes)
    out = await vpn.sync_status(_SyncDb([a]))
    assert out["route_failures"] == ["mikrotik-1"]
    assert out["total"] == 1
    assert out["connected"] == 1
    assert out["disconnected"] == 0


class _ListResult:
    def __init__(self, one=None, rows=()):
        self._one = one
        self._rows = rows

    def one(self):
        return self._one

    def scalars(self):
        rows = self._rows

        class _S:
            def all(self_inner):
                return list(rows)
        return _S()


class _ListDb:
    def __init__(self, aggregate):
        self.aggregate = aggregate
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        # Putaran 324 E: agregat + halaman satu statement;
        # halaman kosong membawa hitungan lewat baris
        # ber-tunnel NULL.
        return [(None, *self.aggregate)]


@pytest.mark.asyncio
async def test_a316_1_list_tunnels_disconnected_eksplisit(monkeypatch):
    async def fake_get_settings(_db):
        return dict(vpn.DEFAULTS)

    monkeypatch.setattr(vpn, "get_settings", fake_get_settings)

    async def fake_read():
        raise OSError("log hilang (tes)")

    monkeypatch.setattr(vpn, "_read_live_status", fake_read)
    # Agregat (total, connected, disconnected): satu baris
    # berstatus asing menyisakan unknown, bukan disconnected.
    db = _ListDb((3, 1, 1))
    out = await vpn.list_tunnels(db, SimpleNamespace(role="admin"))
    assert out["total"] == 3
    assert out["connected"] == 1
    assert out["disconnected"] == 1
    assert out["unknown"] == 1
    assert out["status_log_readable"] is False


# ---------------------------------------------------------------
# A316-2: pencocokan device TR-069 lintas tenant (temuan anak
# audit area A putaran 316). Serial yang sama sah terdaftar di
# OLT dua Admin; jalur TR-069 lama menilai ambiguitas hanya
# dalam scope pemanggil dan mengabaikan binding global,
# sehingga panel/daftar/faults/aksi tenant B bisa menyasar
# CPE tenant A.
# ---------------------------------------------------------------

from app.models.user import User
from app.services import genieacs_service as acs
from app.services import tr069_service


def _acs_device(device_id, serial, last_inform=None):
    dev = {"_id": device_id,
           "InternetGatewayDevice": {
               "DeviceInfo": {"SerialNumber": {"_value": serial}}}}
    if last_inform is not None:
        dev["_lastInform"] = last_inform
    return dev


def _onu316(onu_id, olt_id, serial="HWTC1234ABCD", **over):
    base = dict(id=onu_id, olt_id=olt_id, serial_number=serial,
                ip_address=None, name=f"ONU{onu_id}",
                config_method="tr069", genieacs_device_id=None,
                pppoe_username=None)
    base.update(over)
    return SimpleNamespace(**base)


class _MatchDb:
    """Fake DB pencocokan: satu statement kandidat onus global
    membawa kolom in_scope per baris (putaran 578); bentuk
    Superadmin tanpa kolom itu menjawab entitas polos."""

    def __init__(self, onus, scope_olt_ids):
        self._onus = onus
        self._scope = scope_olt_ids

    async def execute(self, stmt):
        if "in_scope" in str(stmt).lower():
            rows = [(onu, onu.olt_id in self._scope)
                    for onu in self._onus]
        else:
            rows = self._onus

        class _R:
            def scalars(self_inner):
                return SimpleNamespace(all=lambda: list(rows))

            def __iter__(self_inner):
                return iter(rows)
        return _R()


@pytest.mark.asyncio
async def test_a316_2_device_terikat_tenant_lain_tidak_teratribusi():
    onu_a = _onu316(1, olt_id=1, genieacs_device_id="dev-1")
    onu_b = _onu316(2, olt_id=2)
    devices = [_acs_device("dev-1", "HWTC1234ABCD")]
    admin_b = User(id=2, username="b", role="admin")
    matched_b = await tr069_service._match_devices(
        _MatchDb([onu_a, onu_b], [2]), admin_b, devices)
    # Device terikat ke A: B tidak melihatnya sama sekali.
    assert matched_b == {}
    admin_a = User(id=3, username="a", role="admin")
    matched_a = await tr069_service._match_devices(
        _MatchDb([onu_a, onu_b], [1]), admin_a, devices)
    assert matched_a["HWTC1234ABCD"] is onu_a


@pytest.mark.asyncio
async def test_a316_2_device_tak_terikat_serial_ambigu_global():
    onu_a = _onu316(1, olt_id=1)
    onu_b = _onu316(2, olt_id=2)
    devices = [_acs_device("dev-1", "HWTC1234ABCD")]
    admin_b = User(id=2, username="b", role="admin")
    matched_b = await tr069_service._match_devices(
        _MatchDb([onu_a, onu_b], [2]), admin_b, devices)
    # Dua ONU aktif berserial sama secara global: tidak ada
    # yang boleh mengklaim device tak terikat ini.
    assert matched_b == {}
    matched_b_solo = await tr069_service._match_devices(
        _MatchDb([onu_b], [2]), admin_b, devices)
    assert matched_b_solo["HWTC1234ABCD"] is onu_b


@pytest.mark.asyncio
async def test_a316_3_record_basi_berserial_sama_tidak_teratribusi():
    onu = _onu316(1, olt_id=1, genieacs_device_id="dev-new")
    devices = [
        _acs_device("dev-old", "HWTC1234ABCD",
                    "2026-12-01T00:00:00.000Z"),
        _acs_device("dev-new", "HWTC1234ABCD",
                    "2026-12-11T00:00:00.000Z"),
    ]
    admin = User(id=2, username="a", role="admin")
    ids = await tr069_service._scoped_device_ids(
        _MatchDb([onu], [1]), admin, devices)
    assert ids == {"dev-new"}
    # Tanpa binding, _lastInform terbaru yang menang.
    onu_unbound = _onu316(1, olt_id=1)
    ids = await tr069_service._scoped_device_ids(
        _MatchDb([onu_unbound], [1]), admin, devices)
    assert ids == {"dev-new"}


def _raw316(serial="HWTC1234ABCD", username=None):
    igd = {"DeviceInfo": {"SerialNumber": {"_value": serial}},
           "WANDevice": {"1": {"WANConnectionDevice": {"1": {
               "WANPPPConnection": {"1": {}}}}}}}
    if username is not None:
        igd["WANDevice"]["1"]["WANConnectionDevice"]["1"][
            "WANPPPConnection"]["1"]["Username"] = {"_value": username}
    return {"_id": "dev-1", "InternetGatewayDevice": igd}


class _ForeignDb:
    def __init__(self, holder=None, count=1):
        self._holder = holder
        self._count = count

    async def scalar(self, stmt):
        return self._count if "count" in str(stmt).lower()\
            else self._holder


@pytest.mark.asyncio
async def test_a316_2_device_foreign_penilaian():
    client = acs.GenieAcsClient("http://127.0.0.1:7557")
    onu_b = _onu316(2, olt_id=2, pppoe_username="bob")
    raw = _raw316(username="alice")
    # Terikat ke ONU aktif lain.
    assert await tr069_service._device_foreign(
        _ForeignDb(holder=1), onu_b, "dev-1", raw, client,
        None) == "holder"
    # Username PPPoE pohon milik pelanggan lain.
    assert await tr069_service._device_foreign(
        _ForeignDb(count=1), onu_b, "dev-1", raw, client,
        None) == "ambiguous"
    # Serial ambigu global (dua ONU aktif cocok).
    assert await tr069_service._device_foreign(
        _ForeignDb(count=2), onu_b, "dev-1", _raw316(), client,
        None) == "ambiguous"
    # Bukti tunggal dan bersih: bukan asing.
    assert await tr069_service._device_foreign(
        _ForeignDb(count=1), onu_b, "dev-1",
        _raw316(username="bob"), client, None) is None
    # Terikat ke ONU ini sendiri: bukan asing walau pohon
    # ber-username lama.
    onu_bound = _onu316(2, olt_id=2, pppoe_username="bob",
                        genieacs_device_id="dev-1")
    assert await tr069_service._device_foreign(
        _ForeignDb(count=2), onu_bound, "dev-1", raw, client,
        None) is None


def _wire_resolve(monkeypatch, *, lock=True, holder=None, count=1):
    client = acs.GenieAcsClient("http://127.0.0.1:7557")
    raw = _raw316(username="bob")

    async def fake_get(device_id, timeout=None, projection=None):
        return raw

    client.get_device = fake_get

    async def fake_client(_db):
        return client

    async def fake_mgmt_ip(_db, _onu):
        return None

    async def fake_verified(_client, _onu, _ip, **_kw):
        return "dev-1", raw

    async def fake_lock(_db, _device_id):
        return lock

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_onu_mgmt_ip", fake_mgmt_ip)
    monkeypatch.setattr(tr069_service, "_verified_device", fake_verified)
    monkeypatch.setattr(tr069_service, "lock_acs_device", fake_lock)
    return _ForeignDb(holder=holder, count=count)


class _ResolveDb(_ForeignDb):
    async def commit(self):
        return None

    async def rollback(self):
        return None


@pytest.mark.asyncio
async def test_a316_2_kunci_gagal_menjawab_galat_sesaat(monkeypatch):
    from app.core.exceptions import DriverError

    db = _ResolveDb(holder=None, count=1)
    _wire_resolve(monkeypatch, lock=False)
    onu = _onu316(2, olt_id=2, pppoe_username="bob")
    with pytest.raises(DriverError, match="busy"):
        await tr069_service._resolve_device_raw(db, onu)
    # Binding tidak tersimpan dan device tidak dikembalikan
    # untuk dieksekusi aksi.
    assert onu.genieacs_device_id is None


@pytest.mark.asyncio
async def test_a316_2_resolve_ambigu_global_ditolak(monkeypatch):
    from app.core.exceptions import CommandRejectedError

    db = _ResolveDb(holder=None, count=2)
    _wire_resolve(monkeypatch, lock=True)
    onu = _onu316(2, olt_id=2, pppoe_username="bob")
    with pytest.raises(CommandRejectedError, match="not yet registered"):
        await tr069_service._resolve_device_raw(db, onu)
    assert onu.genieacs_device_id is None


# ------------------------------------------------- B316 holder NULL

class _CaptureDb:
    def __init__(self):
        self.stmt = None

    async def scalar(self, stmt):
        self.stmt = stmt
        return None


async def test_b316_wan_holder_menilai_wan_vlan_null():
    from app.repositories import onu_repo
    db = _CaptureDb()
    assert await onu_repo.static_wan_ip_holder(
        db, 1, "198.51.100.10", 200, 9) is None
    sql = str(db.stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "wan_vlan IS NULL" in sql


async def test_b316_mgmt_holder_menilai_service_vlan_kosong():
    from app.repositories import onu_repo
    db = _CaptureDb()
    assert await onu_repo.static_mgmt_ip_holder(
        db, 1, "198.51.100.20", 100, 9) is None
    sql = str(db.stmt.compile())
    assert "service_vlan_ids IS NULL" in sql
