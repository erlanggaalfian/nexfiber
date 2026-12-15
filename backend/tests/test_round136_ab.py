"""Putaran 136 (2026-12-07): audit A API + B lapisan data.

Tema: gerbang validasi lapisan service adalah gerbang terakhir bagi
pemanggil non-router (objek dimutasi/model_construct, pemanggil
internal), pola putaran 115/121/124. Skema router sudah menolak
bentuk-bentuk ini di HTTP, tetapi service sebelumnya meneruskannya
ke query/DB/device: profile_id bool menyamar profil 1 lalu push
menulis ke OLT, vlan_id bool/4095 dan enum VLAN asing meledak di
DB, of splitter tanpa zone menjadi yatim tak terlihat after commit,
dan badan authorize ber-id/mode karangan tersimpan apa adanya.
Dikunci di sini: semuanya dijawab 422 sebelum DB disentuh dan id
digit sah dikanonikkan menjadi int.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import ValidationAppError
from app.schemas.master_data import SplitterCreate
from app.schemas.onu import AuthorizeBody
from app.schemas.vlan import VlanCreate, VlanUpdate
from app.services import master_data_service, onu_service, tr069_service, vlan_service


async def _noop_log(*_args, **_kwargs):
    return None


# --- A136-1: profile_id push-profile TR-069 dinilai payload_id ----------------

class _ProfileDb:
    def __init__(self, profile):
        self._profile = profile
        self.get_calls = []

    async def get(self, model, pk):
        # Gerbang jalur inform putaran 169 membaca master VLAN
        # utama ONU; bacaan itu bukan pengambilan profil yang
        # dihitung get_calls.
        if model.__name__ == "Vlan":
            return SimpleNamespace(id=pk, vlan_id=100)
        self.get_calls.append(pk)
        return self._profile

    async def execute(self, stmt):
        # Gerbang profil bacaan kolom (putaran 594): keberadaan
        # password saja, bukan nilainya.
        params = stmt.compile().params
        pk = next((v for v in params.values()
                   if isinstance(v, int) and not isinstance(v, bool)),
                  None)
        self.get_calls.append(pk)
        p = self._profile
        row = SimpleNamespace(
            is_active=p.is_active,
            username=getattr(p, "username", None),
            has_password=getattr(p, "password_enc", None) is not None,
            name=getattr(p, "name", None), vlan_mode=p.vlan_mode,
            mgmt_vlan=p.mgmt_vlan) if p is not None else None
        return SimpleNamespace(first=lambda: row)

    async def scalar(self, stmt):
        # Probe keberadaan VLAN utama (putaran 594).
        params = stmt.compile().params
        return next((v for v in params.values()
                     if isinstance(v, int)
                     and not isinstance(v, bool)), None)

    async def commit(self):
        pass


def _tr069_push_setup(monkeypatch):
    # vlan_id master terisi: mode internet putaran 169 butuh
    # VLAN utama ONU sebagai jalur inform host 1.
    onu = SimpleNamespace(id=7, olt_id=3, config_method="omci",
                          service_vlan_ids=None, vlan_id=9)

    async def fake_scoped(_db, _onu_id, _user):
        return onu

    enqueued = {}

    async def fake_enqueue(_db, kind, **kw):
        enqueued.update(kw)
        enqueued["kind"] = kind
        return SimpleNamespace(id=11)

    monkeypatch.setattr(tr069_service, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(tr069_service, "enqueue", fake_enqueue)
    monkeypatch.setattr(tr069_service.app_settings,
                        "allow_write_commands", True)
    profile = SimpleNamespace(id=5, is_active=True, vlan_mode="internet",
                              mgmt_vlan=None, username=None,
                              password_enc=None, name="ACS-Uji")
    user = SimpleNamespace(id=1, role="superadmin")
    return profile, user, enqueued


@pytest.mark.parametrize("bad", [True, "abc", 5.0, 0, -1])
async def test_push_profile_profile_id_rusak_422(monkeypatch, bad):
    profile, user, enqueued = _tr069_push_setup(monkeypatch)
    db = _ProfileDb(profile)
    with pytest.raises(ValidationAppError):
        await tr069_service.enqueue_action(
            db, 7, "push-profile", {"profile_id": bad}, user)
    assert db.get_calls == []
    assert enqueued == {}


async def test_push_profile_profile_id_digit_dikanonikkan(monkeypatch):
    profile, user, enqueued = _tr069_push_setup(monkeypatch)
    db = _ProfileDb(profile)
    job_id = await tr069_service.enqueue_action(
        db, 7, "push-profile", {"profile_id": "5"}, user)
    assert job_id == 11
    assert db.get_calls == [5]
    assert enqueued["payload"]["profile_id"] == 5
    assert isinstance(enqueued["payload"]["profile_id"], int)


# --- A136-2: gerbang nilai VLAN di service ------------------------------------

class _FakeResult:
    def __init__(self, first=None):
        self._first = first

    def first(self):
        return self._first

    def all(self):
        return []

    def scalars(self):
        return self


class _VlanDb:
    def __init__(self):
        self.added = []
        self.vlan = None
        self._scalar_calls = 0

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def refresh(self, _obj):
        pass

    async def rollback(self):
        pass

    async def get(self, _model, _pk):
        return self.vlan

    async def execute(self, _stmt, *_args, **_kwargs):
        return _FakeResult()

    async def scalar(self, _stmt, *_args, **_kwargs):
        # Panggilan pertama = kunci FOR UPDATE baris VLAN; probe
        # berikutnya (port_configs) menjawab kosong.
        self._scalar_calls += 1
        return self.vlan if self._scalar_calls == 1 else None


def _vlan_create_body(**overrides):
    values = {
        "olt_id": None, "vlan_id": 100, "name": "VLAN100",
        "type": "internet", "description": None, "gemport": None,
        "tag_action": "tag", "user_vlan": None,
    }
    values.update(overrides)
    return VlanCreate.model_construct(**values)


@pytest.mark.parametrize("overrides", [
    {"vlan_id": True},
    {"vlan_id": 0},
    {"vlan_id": 4095},
    {"vlan_id": "abc"},
    {"type": "bogus"},
    {"type": None},
    {"tag_action": "bogus"},
    {"gemport": 0},
    {"gemport": True},
    {"gemport": -3},
    {"user_vlan": 0},
    {"user_vlan": 4095},
    {"name": "   "},
    {"name": "VLAN\n100"},
    {"name": "x" * 101},
    {"description": "baris\nbaru"},
    {"olt_id": True},
])
async def test_create_vlan_nilai_rusak_422(monkeypatch, overrides):
    monkeypatch.setattr(vlan_service, "log_activity", _noop_log)
    user = SimpleNamespace(id=1, role="superadmin")
    db = _VlanDb()
    with pytest.raises(ValidationAppError):
        await vlan_service.create_vlan(
            db, _vlan_create_body(**overrides), user)
    assert db.added == []


async def test_create_vlan_digit_dikanonikkan(monkeypatch):
    monkeypatch.setattr(vlan_service, "log_activity", _noop_log)
    user = SimpleNamespace(id=1, role="superadmin")
    db = _VlanDb()
    vlan, job_id = await vlan_service.create_vlan(
        db, _vlan_create_body(vlan_id="100", name="  VLAN100  ",
                              gemport="7"), user)
    assert job_id is None
    assert vlan.vlan_id == 100
    assert isinstance(vlan.vlan_id, int)
    assert vlan.name == "VLAN100"
    assert vlan.gemport == 7


def _vlan_update_setup(monkeypatch):
    vlan = SimpleNamespace(id=5, olt_id=1, vlan_id=100, name="VLAN100",
                           type="internet", description=None,
                           gemport=None, tag_action="tag", user_vlan=None)

    async def fake_get_scoped(_db, _vid, _user, **_kw):
        return vlan

    monkeypatch.setattr(vlan_service, "_get_scoped", fake_get_scoped)
    monkeypatch.setattr(vlan_service, "log_activity", _noop_log)
    db = _VlanDb()
    db.vlan = vlan
    user = SimpleNamespace(id=1, role="admin")
    return vlan, db, user


@pytest.mark.parametrize("field,value", [
    ("type", "bogus"),
    ("type", None),
    ("tag_action", "bogus"),
    ("gemport", -1),
    ("gemport", True),
    ("user_vlan", 9999),
    ("name", "   "),
    ("name", None),
    ("description", "a\nb"),
])
async def test_update_vlan_nilai_rusak_422(monkeypatch, field, value):
    vlan, db, user = _vlan_update_setup(monkeypatch)
    before = getattr(vlan, field)
    body = VlanUpdate.model_construct(_fields_set={field}, **{field: value})
    with pytest.raises(ValidationAppError):
        await vlan_service.update_vlan(db, 5, body, user)
    assert getattr(vlan, field) == before


async def test_update_vlan_digit_dikanonikkan(monkeypatch):
    vlan, db, user = _vlan_update_setup(monkeypatch)
    body = VlanUpdate.model_construct(_fields_set={"gemport"}, gemport="7")
    out = await vlan_service.update_vlan(db, 5, body, user)
    assert out.gemport == 7
    assert isinstance(out.gemport, int)


# --- A136-3: splitter wajib zone + id dikanonikkan ----------------------------

class _SplitterDb:
    def __init__(self):
        self.added = []
        self.bind = None

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def refresh(self, _obj):
        pass

    async def rollback(self):
        pass

    async def get(self, _model, _pk):
        return SimpleNamespace(id=1, owner_id=1)

    async def execute(self, _stmt, *_args, **_kwargs):
        return _FakeResult()

    async def scalar(self, _stmt, *_args, **_kwargs):
        return None


def _splitter_body(**overrides):
    values = {
        "name": "ODP Uji", "type": "odp", "ratio": "1:8", "zone_id": 1,
        "parent_id": None, "olt_id": None, "pon_port_id": None,
        "code": None, "location": None, "latitude": None,
        "longitude": None, "insertion_loss_db": None, "notes": None,
    }
    values.update(overrides)
    return SplitterCreate.model_construct(**values)


async def test_create_splitter_tanpa_zone_422(monkeypatch):
    monkeypatch.setattr(master_data_service, "log_activity", _noop_log)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    db = _SplitterDb()
    with pytest.raises(ValidationAppError):
        await master_data_service.create_splitter(
            db, _splitter_body(zone_id=None), user)
    assert db.added == []


@pytest.mark.parametrize("overrides", [
    {"parent_id": True},
    {"parent_id": "abc"},
    {"olt_id": "abc"},
    {"pon_port_id": 0},
    {"zone_id": True},
])
async def test_create_splitter_id_rusak_422(monkeypatch, overrides):
    monkeypatch.setattr(master_data_service, "log_activity", _noop_log)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    db = _SplitterDb()
    with pytest.raises(ValidationAppError):
        await master_data_service.create_splitter(
            db, _splitter_body(**overrides), user)
    assert db.added == []


# --- A136-4: badan authorize dinilai di gerbang service -----------------------

def _authorize_body(**overrides):
    values = {
        "olt_id": 1, "serial_number": "HWTC00000001",
        "customer_id": "CUST1", "customer_name": "Customer",
        "address": None, "name": None, "description": None,
        "phone": None, "contact": None, "external_id": None,
        "onu_type": None, "onu_type_id": None, "vlan_id": None,
        "download_speed_profile_id": None,
        "upload_speed_profile_id": None, "line_profile_id": None,
        "srv_profile_id": None, "zone_id": None, "splitter_id": None,
        "splitter_port": None, "preset_id": None, "onu_mode": None,
        "wan_mode": None, "pppoe_username": None, "pppoe_password": None,
        "latitude": None, "longitude": None, "onu_index": None,
    }
    values.update(overrides)
    return AuthorizeBody.model_construct(**values)


@pytest.mark.parametrize("overrides", [
    {"olt_id": True},
    {"olt_id": "abc"},
    {"olt_id": 0},
    {"serial_number": 123},
    {"customer_id": 42},
    {"customer_name": "   "},
    {"customer_name": "x" * 256},
    {"zone_id": 0},
    {"splitter_id": "abc"},
    {"preset_id": True},
    {"onu_type_id": -1},
    {"vlan_id": 0},
    {"download_speed_profile_id": "x"},
    {"splitter_port": True},
    {"splitter_port": 0},
    {"onu_index": 0},
    {"onu_index": 300},
    {"onu_index": 1.5},
    {"onu_mode": "bogus"},
    {"wan_mode": "bogus"},
    {"latitude": 10.0},
    {"latitude": 999.0, "longitude": 10.0},
    {"name": "x" * 101},
    {"description": "x" * 129},
])
async def test_authorize_badan_rusak_422_sebelum_db(overrides):
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await onu_service._check_authorize(
            SimpleNamespace(), _authorize_body(**overrides), user)


def _authorize_fakes(monkeypatch):
    async def fake_exists_active(_db, _olt_id, _scope):
        return True

    async def fake_try_lock(_db, _olt_id, timeout_ms=None, **_kw):
        return SimpleNamespace(id=1, is_active=True, deleted_at=None,
                               max_onu_per_port=128), True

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
    monkeypatch.setattr(onu_service.onu_repo, "exists_customer_id",
                        fake_false)


async def test_authorize_sah_dikanonikkan(monkeypatch):
    _authorize_fakes(monkeypatch)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    body = _authorize_body(olt_id="1", name="   ", address="  Jl. Uji  ",
                           customer_name="  Pelanggan  ")
    # scalar PON-lock authorize (putaran 181) menjawab None.
    db = SimpleNamespace(scalar=AsyncMock(return_value=None),
                         get=AsyncMock(return_value=None))
    pending = await onu_service._check_authorize(db, body, user)
    assert pending.pon_port_id == 1
    assert body.olt_id == 1
    assert isinstance(body.olt_id, int)
    assert body.name is None
    assert body.address == "Jl. Uji"
    assert body.customer_name == "Pelanggan"
