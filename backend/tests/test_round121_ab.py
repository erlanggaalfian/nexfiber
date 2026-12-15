"""Putaran 121 (A API + B lapisan data).

Temuan yang diperbaiki:

A121-1 Gerbang bentuk ganti password di service. change_password
adalah satu-satunya jalur password tanpa gerbang service cermin
skema router (login, setup, dan user_service sudah punya):
password baru kosong tersimpan sebagai hash kosong yang lalu
lolos login, dan password not teks meledak AttributeError dari
argon2 (verify_password memanggil .encode() atas None/int).
Perbaikan: gerbang 1-128 characters di change_password sebelum
lockout/verifikasi (urutan HTTP yang sama), dan verify_password
menjawab False for Value not teks/bytes di definisi bersama.

A121-2 Id ketat di pintu service berkunci id yang membaca repo
langsung tanpa payload_id: get_job (dan cancel_job lewatnya),
sync_status, get_detail, _onu_and_pon, get_onu_by_id,
update_info_by_id, _scoped_onu TR-069. Bool True menyamar sebagai
baris 1 dan id raksasa meledak galat tipe parameter bigint bagi
pemanggil non-router; router PathId sudah menjaga jalur HTTP.

B121-1 Penjaga enum on penulis status tunggal
apply_status_transition: Value di luar enum onu_status menjadi
"unknown" (keadaan jujur for status tak terbaca, sama seperti
default pemetaan driver), not DataError enum Postgres yang
menggagalkan seluruh siklus sinkron saat flush.

B121-2 Kunci baris OLT wajib terpegang on authorize. Enqueue
mengunci baris yang sama tetapi jalur cadangannya membaca tanpa
kunci bila kunci sibuk; for job biasa recheck worker cukup,
tetapi authorize juga menyisipkan baris ONU sehingga
hapus/nonaktifkan OLT yang commit di jendela itu meninggalkan
baris configuring aktif di bawah OLT terhapus. Kunci tidak
terpegang kini menjawab 409 yang bisa dicoba lagi, dan keadaan
diValue ulang dari baris terkunci.

A121-3 Daftar faults TR-069 adalah awalan urutan ACS berplafon:
fault terbaru berhenti tampil after total melewati limit dan
fault ter-scope after 1000 fault tenant lain is not terlihat.
Kini ambil plafon 5000 (per device for scope), urutkan
menurun menurut timestamp, baru potong; hitungan status
ter-scope memakai query per device yang sama.

A121-4 Field terisi yang is not diterapkan mode dibuang
diam-diam on eth-port/wifi-port (vlan_id/allowed_vlans per
mode) dan mgmt-ip (trio statis on dhcp, semua field pada
inactive): kini is rejected 422 di builder/_prepare_mgmt_ip,
null dan daftar kosong kiriman UI tetap sah.

A121-5 Cermin gerbang peran service belum lengkap pada
master_data (zone/splitter/preset), graph_data (retention
Superadmin, stats/pratinjau/hapus manager), tr069
(status/devices/faults/detail/aksi), dan olt (advanced
Superadmin, test/probe manager): require_manager/
require_superadmin ditambah di pintu service.

A121-6 optical_power diteruskan sebagai object _value ACS apa
adanya: kini koersi float finite or None dan skema
FiniteFloat.

B121-3 recompute_rollup hapus+insert tanpa kunci menabrak
indeks unik saat delete_range dan refresh worker tumpang
tindih: kunci advisory per jenis sebelum hapus, dan filter
ONU memakai ANY(array) satu definisi dengan jalur seri.

B121-4 set_retention baca-ubah-tulis tanpa kunci settings:
log penulis kedua berdiff terhadap potret awal. Kini
lock_setting sebelum baca.

B121-5 Sapuan job: log stale-release flush per baris dan
cancel OLT nonaktif 1-2 UPDATE per OLT. Kini satu flush
massal dan satu UPDATE EXISTS for semua OLT.

B121-6 Heartbeat penanda kotor get+ubah+commit bisa kena
StaleDataError bila refresh menghapus penanda di antaranya:
kini satu UPDATE bersyarat jsonb_typeof, 0 baris berarti diam.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import (ConflictError, NotFoundError,
                                 UnauthorizedError, ValidationAppError)
from app.core.security import hash_password, verify_password
from app.services import auth_service, job_service, olt_service, onu_service
from app.services import sync_service, tr069_service
from app.services import onu_action_service


# --- A121-1: verify_password + gerbang ganti password -------------------

def test_verify_password_non_text_is_false_not_error():
    hashed = hash_password("lama-12345")
    assert verify_password(None, hashed) is False
    assert verify_password(123, hashed) is False
    assert verify_password(["lama-12345"], hashed) is False
    assert verify_password("lama-12345", None) is False
    # Perilaku lama yang dipertahankan: bytes sah tetap terverifikasi.
    assert verify_password(b"lama-12345", hashed) is True
    assert verify_password("lama-12345", hashed) is True
    assert verify_password("salah", hashed) is False


class _FakeDb:
    def __init__(self):
        self.added = []
        self.commits = 0

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        self.commits += 1


def _user(**kw):
    base = dict(id=7, username="budi", password_hash=hash_password("lama-12345"),
                must_change_password=True)
    base.update(kw)
    return SimpleNamespace(**base)


async def test_change_password_empty_new_rejected():
    auth_service._fails.clear()
    user = _user()
    before = user.password_hash
    with pytest.raises(ValidationAppError) as exc:
        await auth_service.change_password(
            _FakeDb(), user, "lama-12345", "", ip="10.0.0.1")
    assert exc.value.status_code == 422
    # Hash kosong tidak tersimpan: login password kosong tetap gagal.
    assert user.password_hash == before
    assert user.must_change_password is True


async def test_change_password_non_text_new_rejected():
    auth_service._fails.clear()
    user = _user()
    before = user.password_hash
    for bad in (None, 123, ["baru"]):
        with pytest.raises(ValidationAppError):
            await auth_service.change_password(
                _FakeDb(), user, "lama-12345", bad, ip="10.0.0.1")
    assert user.password_hash == before


async def test_change_password_overlong_new_rejected():
    auth_service._fails.clear()
    user = _user()
    with pytest.raises(ValidationAppError):
        await auth_service.change_password(
            _FakeDb(), user, "lama-12345", "x" * 129, ip="10.0.0.1")
    assert user.must_change_password is True


async def test_change_password_non_text_old_is_wrong_password():
    auth_service._fails.clear()
    user = _user()
    before = user.password_hash
    # Putaran 247: password lama salah (termasuk bukan teks)
    # menjawab 401 UnauthorizedError, sejajar login.
    with pytest.raises(UnauthorizedError) as exc:
        await auth_service.change_password(
            _FakeDb(), user, None, "baru-beda-678", ip="10.0.0.1")
    assert "Current password is incorrect" in exc.value.message
    assert user.password_hash == before


async def test_change_password_valid_still_works():
    auth_service._fails.clear()
    user = _user()
    await auth_service.change_password(
        _FakeDb(), user, "lama-12345", "baru-beda-678", ip="10.0.0.1")
    assert user.must_change_password is False
    assert verify_password("baru-beda-678", user.password_hash)


# --- A121-2: payload_id di pintu service berkunci id --------------------

class _ExplodingDb:
    """Db yang meledak bila query apa pun dijalankan: gerbang id
    wajib menolak sebelum query pertama."""

    async def scalar(self, *_a, **_k):
        raise AssertionError("query is not boleh jalan for id is not sah")

    async def execute(self, *_a, **_k):
        raise AssertionError("query is not boleh jalan for id is not sah")


async def test_get_job_rejects_bool_and_huge_id():
    for bad in (True, 1.5, 2**63, "job-1"):
        with pytest.raises(ValidationAppError):
            await job_service.get_job(_ExplodingDb(), bad, None)


async def test_get_job_digit_string_canonical():
    class _Db:
        async def scalar(self, _stmt):
            return None

    with pytest.raises(NotFoundError):
        await job_service.get_job(_Db(), "5", None)


async def test_onu_and_pon_rejects_bool_id():
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await onu_action_service._onu_and_pon(_ExplodingDb(), True, user)


async def test_get_onu_by_id_rejects_float_id():
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await onu_service.get_onu_by_id(_ExplodingDb(), 1.5, user)


async def test_update_info_by_id_rejects_huge_id():
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await onu_service.update_info_by_id(
            _ExplodingDb(), 2**63, SimpleNamespace(), user)


async def test_sync_status_and_detail_reject_bad_id():
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await olt_service.sync_status(_ExplodingDb(), True, user)
    with pytest.raises(ValidationAppError):
        await olt_service.get_detail(_ExplodingDb(), "olt-1", user)


async def test_tr069_scoped_onu_rejects_none_id():
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await tr069_service._scoped_onu(_ExplodingDb(), None, user)


# --- B121-1: penjaga enum penulis status --------------------------------

def _onu(status="online"):
    return SimpleNamespace(
        id=11, status=status, rx_power_dbm=Decimal("-22.44"),
        tx_power_dbm=Decimal("2.10"), olt_rx_power_dbm=Decimal("-24.50"),
        temperature_c=Decimal("45.00"), voltage_v=Decimal("3.30"),
        bias_current_ma=Decimal("12.00"), last_down_at=None,
        last_down_reason=None, last_seen_at=None)


def test_status_transition_invalid_becomes_unknown():
    db = _FakeDb()
    onu = _onu()
    changed = sync_service.apply_status_transition(
        db, onu, "syncMib", datetime.now(UTC))
    assert changed is True
    assert onu.status == "unknown"
    # History status_change ikut nilai sah yang sama (kolomnya enum juga).
    assert db.added and db.added[0].status == "unknown"
    # unknown bukan bukti mati: optik terakhir dipertahankan.
    assert onu.rx_power_dbm == Decimal("-22.44")


def test_status_transition_non_text_becomes_unknown():
    db = _FakeDb()
    onu = _onu()
    sync_service.apply_status_transition(db, onu, None, datetime.now(UTC))
    assert onu.status == "unknown"


def test_status_transition_valid_down_still_clears_optical():
    db = _FakeDb()
    onu = _onu()
    changed = sync_service.apply_status_transition(
        db, onu, "los", datetime.now(UTC))
    assert changed is True
    assert onu.status == "los"
    assert onu.rx_power_dbm is None
    assert onu.last_down_reason == "los"


# --- B121-2: kunci OLT wajib terpegang pada authorize -------------------

async def _check_authorize(monkeypatch, lock_result):
    from app.schemas.onu import AuthorizeBody

    async def fake_exists_active(_db, _olt_id, _scope):
        return True

    async def fake_try_lock(_db, _olt_id, timeout_ms=None, **_kw):
        return lock_result

    async def fake_pending(_db, _olt_id, _serial):
        return SimpleNamespace(pon_port_id=1)

    async def fake_false(*_args, **_kwargs):
        return False

    monkeypatch.setattr(onu_service.olt_repo, "exists_active", fake_exists_active)
    # Putaran 298: authorize menilai ulang scope terkunci.
    monkeypatch.setattr(onu_service.olt_repo, "exists_active_share",
                        fake_exists_active)
    monkeypatch.setattr(onu_service.olt_repo, "try_lock_olt", fake_try_lock)
    monkeypatch.setattr(onu_service.onu_repo, "get_pending", fake_pending)
    monkeypatch.setattr(onu_service, "_serial_taken", fake_false)
    monkeypatch.setattr(onu_service.onu_repo, "exists_customer_id", fake_false)
    body = AuthorizeBody(
        olt_id=1, serial_number="HWTC00000001", customer_id="CUST1",
        customer_name="Customer")
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    # scalar PON-lock authorize (putaran 181) menjawab None.
    db = SimpleNamespace(scalar=AsyncMock(return_value=None),
                         get=AsyncMock(return_value=None))
    return await onu_service._check_authorize(db, body, user)


async def test_authorize_lock_not_held_is_409(monkeypatch):
    locked = SimpleNamespace(id=1, is_active=True, deleted_at=None,
                             max_onu_per_port=128)
    with pytest.raises(ConflictError):
        await _check_authorize(monkeypatch, (locked, False))


async def test_authorize_locked_deleted_olt_is_404(monkeypatch):
    locked = SimpleNamespace(
        id=1, is_active=False, deleted_at=datetime.now(UTC),
        max_onu_per_port=128)
    with pytest.raises(NotFoundError):
        await _check_authorize(monkeypatch, (locked, True))


async def test_authorize_locked_inactive_olt_is_409(monkeypatch):
    locked = SimpleNamespace(id=1, is_active=False, deleted_at=None,
                             max_onu_per_port=128)
    with pytest.raises(ConflictError):
        await _check_authorize(monkeypatch, (locked, True))


async def test_authorize_lock_held_active_passes(monkeypatch):
    locked = SimpleNamespace(id=1, is_active=True, deleted_at=None,
                             max_onu_per_port=128)
    pending = await _check_authorize(monkeypatch, (locked, True))
    assert pending.pon_port_id == 1


# --- A121-2b: filter olt_id opsional pada daftar ---------------------------


async def test_list_vlans_rejects_bool_olt_id(monkeypatch):
    from app.services import vlan_service

    async def _exploding_get_active(*args, **kwargs):
        raise AssertionError("query is not boleh jalan for id is not sah")

    monkeypatch.setattr(vlan_service.olt_repo, "get_active",
                        _exploding_get_active)
    monkeypatch.setattr(vlan_service.olt_repo, "exists_active",
                        _exploding_get_active)
    with pytest.raises(ValidationAppError):
        (await vlan_service.list_vlans_page(_ExplodingDb(), True, _user()))[0]


async def test_list_profiles_rejects_huge_olt_id(monkeypatch):
    from app.services import speed_profile_service

    async def _exploding_get_active(*args, **kwargs):
        raise AssertionError("query is not boleh jalan for id is not sah")

    monkeypatch.setattr(speed_profile_service.olt_repo, "get_active",
                        _exploding_get_active)
    monkeypatch.setattr(speed_profile_service.olt_repo, "exists_active",
                        _exploding_get_active)
    with pytest.raises(ValidationAppError):
        (await speed_profile_service.list_profiles_page(
            _ExplodingDb(), 2**63, _user()))[0]


async def test_validate_list_olt_returns_canonical_and_rejects_bool():
    from app.services import network_master_service

    # Putaran 548: prolog daftar master network sinkron tanpa
    # query (putusan scope ikut statement halaman); id kanonis
    # dan penolakan bool tetap sama.
    assert network_master_service._canonical_list_olt("5") == 5
    assert network_master_service._canonical_list_olt(None) is None
    with pytest.raises(ValidationAppError):
        network_master_service._canonical_list_olt(True)


async def test_list_pending_rejects_bool_olt_id():
    with pytest.raises(ValidationAppError):
        await onu_service.list_pending_with_total(
            _ExplodingDb(), True, _user())
    with pytest.raises(ValidationAppError):
        await onu_service.count_pending(_ExplodingDb(), 1.5, _user())


async def test_graph_onu_ids_rejects_bad_olt_and_serial():
    from app.services import graph_data_service

    with pytest.raises(ValidationAppError):
        await graph_data_service._onu_ids(_ExplodingDb(), _user(), True)
    with pytest.raises(ValidationAppError):
        await graph_data_service._onu_ids(
            _ExplodingDb(), _user(), None, onu_serial=123)


# --- A121-3: faults TR-069 terbaru dan ter-scope terlihat ------------------


def _fault(fid, device, ts):
    return {"_id": fid, "device": device, "code": "9007", "message": "m",
            "detail": None, "timestamp": ts, "retries": 1}


class _FaultClient:
    """Klien ACS palsu: menghormati limit atas himpunan yang diminta
    (global or per device), urutan NBI mentah = urutan daftar."""

    def __init__(self, faults):
        self._faults = faults
        self.calls = []

    async def faults(self, limit, device_ids=None):
        self.calls.append((limit, device_ids))
        rows = self._faults
        if device_ids is not None:
            rows = [f for f in rows if f["device"] in set(device_ids)]
        return rows[:limit]

    async def list_devices(self):
        return []

    async def health(self):
        return {"nbi_ok": True, "services": {}, "device_count": 0,
                "devices": []}


class _CommitDb:
    async def commit(self):
        return None


def _fault_ts(i):
    return f"2026-12-06T00:{i // 60:02d}:{i % 60:02d}Z"


async def test_list_faults_superadmin_newest_first(monkeypatch):
    from app.services import tr069_service

    faults = [_fault(f"f{i}", "dev-a", _fault_ts(i)) for i in range(60)]
    client = _FaultClient(faults)

    async def _fake_client(db):
        return client

    monkeypatch.setattr(tr069_service, "_client", _fake_client)
    rows = (await tr069_service.list_faults_page(
        _CommitDb(), _user(role="superadmin", admin_id=None), 50))[0]
    assert [r["id"] for r in rows] == [f"f{i}" for i in range(59, 9, -1)]


async def test_list_faults_scoped_beyond_global_prefix(monkeypatch):
    from app.services import tr069_service

    faults = [_fault(f"x{i}", "dev-lain", _fault_ts(i % 3600))
              for i in range(1000)]
    faults.append(_fault("scoped", "dev-a", "2026-12-06T01:00:00Z"))
    client = _FaultClient(faults)

    async def _fake_client(db):
        return client

    async def _fake_scoped_ids(db, user, devices):
        return {"dev-a"}

    monkeypatch.setattr(tr069_service, "_client", _fake_client)
    monkeypatch.setattr(tr069_service, "_scoped_device_ids",
                        _fake_scoped_ids)
    rows = (await tr069_service.list_faults_page(
        _CommitDb(), _user(role="admin", admin_id=2), 50))[0]
    assert [r["id"] for r in rows] == ["scoped"]
    assert client.calls[-1][1] == {"dev-a"}


async def test_status_faults_count_scoped_beyond_global_cap(monkeypatch):
    from app.services import tr069_service

    faults = [_fault(f"x{i}", "dev-lain", _fault_ts(i % 3600))
              for i in range(6000)]
    faults += [_fault(f"s{i}", "dev-a", _fault_ts(i)) for i in range(3)]
    client = _FaultClient(faults)

    async def _fake_settings(db):
        return {"enabled": True, "cwmp_url": "http://acs:7547",
                "nbi_url": "http://acs:7559"}

    async def _fake_scoped_ids(db, user, devices):
        return {"dev-a"}

    class _Db:
        async def scalar(self, stmt):
            return 0

        async def commit(self):
            pass

    monkeypatch.setattr(tr069_service, "get_settings", _fake_settings)
    monkeypatch.setattr(tr069_service, "_scoped_device_ids",
                        _fake_scoped_ids)
    monkeypatch.setattr(tr069_service.acs, "GenieAcsClient",
                        lambda url: client)
    st = await tr069_service.status(_Db(), _user(role="admin", admin_id=2))
    assert st["faults_count"] == 3


# --- A121-4: field terisi tak terpakai ditolak 422 --------------------------


def test_eth_port_irrelevant_fields_rejected():
    from app.drivers import zte_onu_actions as za

    base = dict(eth_port=1, enabled=True, dhcp="none")
    with pytest.raises(ValueError):
        za.build_eth_port(1, 4, 11, mode="trunk", vlan_id=100,
                          allowed_vlans=[10, 20], **base)
    with pytest.raises(ValueError):
        za.build_eth_port(1, 4, 11, mode="transparent", vlan_id=100,
                          allowed_vlans=None, **base)
    with pytest.raises(ValueError):
        za.build_eth_port(1, 4, 11, mode="access", vlan_id=100,
                          allowed_vlans=[10], **base)
    # Kasus sah tetap membangun perintah.
    cmds = za.build_eth_port(1, 4, 11, mode="hybrid", vlan_id=100,
                             allowed_vlans=[10, 20], **base)
    assert any("hybrid def-vlan 100" in c for c in cmds)
    cmds = za.build_eth_port(1, 4, 11, mode="trunk", vlan_id=None,
                             allowed_vlans=[10], **base)
    assert any("mode trunk" in c for c in cmds)


def test_wifi_port_irrelevant_fields_rejected():
    from app.drivers import zte_onu_actions as za

    base = dict(wifi_port=1, enabled=True, ssid="X", auth_mode="wpa2",
                password="rahasia123", dhcp="none")
    with pytest.raises(ValueError):
        za.build_wifi_port(1, 4, 11, mode="trunk", vlan_id=100,
                           allowed_vlans=[10], **base)
    with pytest.raises(ValueError):
        za.build_wifi_port(1, 4, 11, mode="access", vlan_id=100,
                           allowed_vlans=[10], **base)
    cmds = za.build_wifi_port(1, 4, 11, mode="access", vlan_id=100,
                              allowed_vlans=None, **base)
    assert any("mode tag vlan 100" in c for c in cmds)


async def test_mgmt_ip_irrelevant_fields_rejected(monkeypatch):
    from app.services import onu_action_service

    onu = SimpleNamespace(olt_id=1, download_speed_profile_id=None)

    class _Db:
        async def get(self, model, key):
            return SimpleNamespace(is_active=True, olt_id=None,
                                   type="management", vlan_id=100)

        async def execute(self, _stmt):
            # Gerbang VLAN empat kolom (putaran 594).
            row = SimpleNamespace(is_active=True, olt_id=None,
                                  type="management", vlan_id=100)
            return SimpleNamespace(first=lambda: row)

    async def _profile(db, olt_id):
        return "prof-mgmt"

    monkeypatch.setattr(onu_action_service, "_mgmt_tcont_profile_name",
                        _profile)
    with pytest.raises(ValidationAppError):
        await onu_action_service._prepare_mgmt_ip(
            _Db(), onu, {"mode": "dhcp", "vlan_id": 5, "ip": "10.0.0.5"})
    with pytest.raises(ValidationAppError):
        await onu_action_service._prepare_mgmt_ip(
            _Db(), onu, {"mode": "inactive", "vlan_id": 999})
    with pytest.raises(ValidationAppError):
        await onu_action_service._prepare_mgmt_ip(
            _Db(), onu, {"mode": "inactive", "wan_remote": True})
    prepared = await onu_action_service._prepare_mgmt_ip(
        _Db(), onu, {"mode": "dhcp", "vlan_id": 5, "wan_remote": False})
    assert prepared["_mgmt_vlan_number"] == 100
    prepared = await onu_action_service._prepare_mgmt_ip(
        _Db(), onu, {"mode": "inactive"})
    assert prepared["mode"] == "inactive"


# --- A121-5: cermin gerbang peran service -----------------------------------


async def test_master_data_write_role_mirror():
    from app.core.exceptions import ForbiddenError
    from app.services import master_data_service

    user = _user(role="user", admin_id=2)
    db = _ExplodingDb()
    with pytest.raises(ForbiddenError):
        await master_data_service.create_zone(db, SimpleNamespace(), user)
    with pytest.raises(ForbiddenError):
        await master_data_service.update_zone(
            db, 1, SimpleNamespace(), user)
    with pytest.raises(ForbiddenError):
        await master_data_service.delete_zone(db, 1, user)
    with pytest.raises(ForbiddenError):
        await master_data_service.create_splitter(
            db, SimpleNamespace(), user)
    with pytest.raises(ForbiddenError):
        await master_data_service.update_preset(
            db, 1, SimpleNamespace(), user)
    with pytest.raises(ForbiddenError):
        await master_data_service.delete_preset(db, 1, user)


async def test_graph_data_role_mirror():
    from app.core.exceptions import ForbiddenError
    from app.schemas.graph_data import GraphRetention
    from app.services import graph_data_service

    db = _ExplodingDb()
    with pytest.raises(ForbiddenError):
        await graph_data_service.set_retention(
            db, GraphRetention(traffic=30, signal=90),
            _user(role="admin", admin_id=2))
    user = _user(role="user", admin_id=2)
    with pytest.raises(ForbiddenError):
        await graph_data_service.stats(db, user)
    with pytest.raises(ForbiddenError):
        await graph_data_service.preview_delete(db, SimpleNamespace(), user)
    with pytest.raises(ForbiddenError):
        await graph_data_service.delete_range(db, SimpleNamespace(), user)


async def test_tr069_role_mirror():
    from app.core.exceptions import ForbiddenError
    from app.services import tr069_service

    db = _ExplodingDb()
    user = _user(role="user", admin_id=2)
    with pytest.raises(ForbiddenError):
        await tr069_service.status(db, user)
    with pytest.raises(ForbiddenError):
        (await tr069_service.list_devices_page(db, user))[0]
    with pytest.raises(ForbiddenError):
        (await tr069_service.list_faults_page(db, user, 50))[0]
    with pytest.raises(ForbiddenError):
        await tr069_service.onu_detail(db, 1, user)
    with pytest.raises(ForbiddenError):
        await tr069_service.enqueue_action(db, 1, "reboot", {}, user)


async def test_olt_role_mirror():
    from app.core.exceptions import ForbiddenError

    db = _ExplodingDb()
    with pytest.raises(ForbiddenError):
        await olt_service.update_advanced_settings(
            db, SimpleNamespace(), _user(role="admin", admin_id=2))
    user = _user(role="user", admin_id=2)
    with pytest.raises(ForbiddenError):
        await olt_service.test_connection(db, SimpleNamespace(), user)
    with pytest.raises(ForbiddenError):
        await olt_service.probe_snmp_community(
            db, SimpleNamespace(), user)


# --- A121-6: optical_power angka finite --------------------------------------


def test_optical_power_coercion():
    from app.services import genieacs_service as acs

    def dev(value):
        return {"VirtualParameters": {"OpticalPower": {"_value": value}}}

    assert acs._optical_power(dev(-21.5)) == -21.5
    assert acs._optical_power(dev("-23.25")) == -23.25
    assert acs._optical_power(dev({"x": 1})) is None
    assert acs._optical_power(dev([1])) is None
    assert acs._optical_power(dev(True)) is None
    assert acs._optical_power(dev("bukan-angka")) is None
    assert acs._optical_power({}) is None
    row = acs.device_list_row(dev({"x": 1}))
    assert row["optical_power"] is None


# --- B121-3: kunci advisory rollup + ANY -------------------------------------


async def test_recompute_rollup_locks_per_kind_and_uses_any():
    from app.services import graph_data_service

    executed = []

    class _Result:
        rowcount = 1

    class _Db:
        bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))

        async def execute(self, stmt, params=None):
            executed.append((stmt, params))
            return _Result()

    now = datetime.now(UTC)
    await graph_data_service.recompute_rollup(
        _Db(), now - timedelta(hours=1), now, onu_ids=[1, 2],
        kinds=("traffic",))
    lock_stmt, lock_params = executed[0]
    assert "pg_advisory_xact_lock" in str(lock_stmt)
    assert lock_params == {"key": "nexfiber:rollup:traffic"}
    delete_sql = str(executed[1][0])
    assert "ANY" in delete_sql


# --- B121-4: set_retention mengunci sebelum membaca --------------------------


async def test_set_retention_locks_before_read(monkeypatch):
    from app.schemas.graph_data import GraphRetention
    from app.services import graph_data_service

    order = []

    async def _lock(db, key):
        order.append("lock")

    async def _current(db):
        order.append("read")
        return GraphRetention(traffic=30, signal=90)

    async def _log(db, **kwargs):
        order.append("log")

    class _Db:
        async def execute(self, stmt):
            order.append("write")
            return SimpleNamespace(rowcount=1)

    monkeypatch.setattr(graph_data_service.setting_repo, "lock_setting",
                        _lock)
    monkeypatch.setattr(graph_data_service, "get_retention", _current)
    monkeypatch.setattr(
        graph_data_service.activity_log_repo, "log_activity", _log)
    out = await graph_data_service.set_retention(
        _Db(), GraphRetention(traffic=7, signal=90),
        _user(role="superadmin", admin_id=None))
    assert out.traffic == 7
    assert order[:2] == ["lock", "read"]


# --- B121-5: log massal satu flush -------------------------------------------


async def test_log_activity_flush_flag():
    from app.repositories import activity_log_repo

    class _Db:
        def __init__(self):
            self.added = []
            self.flushes = 0

        def add(self, obj):
            self.added.append(obj)

        async def flush(self):
            self.flushes += 1

    db = _Db()
    await activity_log_repo.log_activity(
        db, action="onu.write.worker_died", entity_type="onu",
        success=False, flush=False)
    await activity_log_repo.log_activity(
        db, action="onu.write.worker_died", entity_type="onu",
        success=False, flush=False)
    assert db.flushes == 0 and len(db.added) == 2
    await activity_log_repo.log_activity(
        db, action="onu.write.worker_died", entity_type="onu",
        success=False)
    assert db.flushes == 1


# --- B121-6: heartbeat penanda satu UPDATE bersyarat -------------------------


async def test_dirty_heartbeat_single_update_no_get():
    from app.services import graph_data_service

    class _Db:
        def __init__(self, rowcount):
            self.rowcount = rowcount
            self.statements = []
            self.commits = 0

        async def get(self, model, key):
            raise AssertionError("heartbeat is not boleh db.get lagi")

        async def execute(self, stmt):
            self.statements.append(str(stmt))
            return SimpleNamespace(rowcount=self.rowcount)

        async def commit(self):
            self.commits += 1

    db = _Db(1)
    await graph_data_service._dirty_heartbeat(db, "graph_dirty:x")
    assert "UPDATE settings" in db.statements[0]
    assert "jsonb_typeof" in db.statements[0]
    assert db.commits == 1

    db0 = _Db(0)
    await graph_data_service._mark_dirty_ready(db0, "graph_dirty:x")
    assert db0.commits == 0
    db1 = _Db(1)
    await graph_data_service._mark_dirty_ready(db1, "graph_dirty:x")
    assert db1.commits == 1
