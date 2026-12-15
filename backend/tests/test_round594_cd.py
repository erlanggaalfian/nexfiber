"""Putaran 594 C/D: db.get(Onu/Vlan/Tr069Profile) baca-sedikit-kolom.

Sisa audit putaran 593: entitas Onu/Vlan/Tr069Profile dimuat utuh
padahal hanya sedikit kolom dibaca, sehingga auth/pppoe
password_enc (Onu), password_enc ACS (Tr069Profile), dan JSONB
uplink_ports (Vlan) ikut terbaca lalu dibuang:

- onu_action_service._prepare_mgmt_ip: gerbang VLAN manajemen
  hanya is_active/olt_id/type/vlan_id.
- onu_action_service.run_onu_mode_job: penanda terminal hanya
  id/deleted_at/config_state; penyembuhan failed hanya
  deleted_at/config_state plus mutasi config_state (load_only).
- onu_action_service attached-vlans: nomor VLAN primer lama saja.
- onu_service.delete_onu: cek idempoten hanya deleted_at.
- onu_service.set_onu_vlan: nomor VLAN lama saja.
- tr069_service.onu_detail: kolom tampilan profil, keberadaan
  password dinilai di SQL tanpa memuat nilainya.
- tr069_service.enqueue_action push-profile: gerbang is_active/
  pasangan kredensial/name/vlan_mode/mgmt_vlan, sama seperti di
  atas tanpa nilai password_enc.
- tr069_service._validate_tr069_push_path: keberadaan VLAN utama.
- tr069_service push internet: nomor VLAN internet saja.
- tr069_service._derive_own_session: load_only identitas/IP/WAN
  yang dibaca derive plus genieacs_device_id yang dimutasi.
- tr069_service cleanup ACS: load_only id/olt_id/deleted_at/
  genieacs_device_id baris asal dan baris hidup pengadopsi.

Yang SENGAJA tetap entitas penuh, dikunci tes penjaga di bawah:
_load/_load_onu_pon/run_acs_action (entitas kerja handler yang
dimutasi banyak kolom), _recover_onu_after_failure dan worker
replace conflict (populate_existing plus mutasi pemulihan),
authorize_onu dan worker push TR-069 (password_enc profil memang
didekripsi untuk builder), vlan_service._get_scoped/_load dan
speed_profile_service._get/fresh (dikembalikan ke pemanggil
mutasi atau kunci FOR UPDATE).
"""

import inspect
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import (
    DriverError, ForbiddenError, NotFoundError, ValidationAppError)
from app.models.onu import Onu
from app.models.tr069 import Tr069Profile
from app.models.vlan import Vlan

_ONU_SECRET = ("auth_password_enc", "pppoe_password_enc",
               "port_configs", "service_vlan_ids",
               "service_port_indices", "onus.description",
               "onus.address")


def _sql(stmt) -> str:
    return str(stmt.compile(
        compile_kwargs={"literal_binds": True})).lower()


def _assert_cols(sql: str, present, absent) -> None:
    for col in present:
        assert col in sql, f"kolom {col} hilang dari bacaan: {sql}"
    for col in absent:
        assert col not in sql, f"kolom {col} ikut terbaca: {sql}"


class _Result:
    def __init__(self, row=None, scalar_value=None):
        self._row = row
        self._scalar = scalar_value

    def first(self):
        return self._row

    def scalar(self):
        return self._scalar


class _Db:
    """Fake dua bentuk: get entitas (lama) dan execute/scalar (baru).

    execute_rows dan scalar_values adalah antrean hasil per
    panggilan; get_entities memetakan model ke entitas lama.
    """

    def __init__(self, *, execute_rows=(), scalar_values=(),
                 get_entities=None):
        self.execute_rows = list(execute_rows)
        self.scalar_values = list(scalar_values)
        self.get_entities = get_entities or {}
        self.get_calls = []
        self.statements = []
        self.scalar_statements = []

    async def get(self, model, pk, **_kw):
        self.get_calls.append((model, pk))
        return self.get_entities.get(model)

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        row = self.execute_rows.pop(0) if self.execute_rows else None
        scalar_value = row[0] if isinstance(row, tuple) and row else None
        return _Result(row=row, scalar_value=scalar_value)

    async def scalar(self, stmt, *_a, **_kw):
        self.scalar_statements.append(stmt)
        return self.scalar_values.pop(0) if self.scalar_values else None

    async def rollback(self):
        pass

    async def commit(self):
        pass


def _row(**kw):
    return SimpleNamespace(**kw)


# --- onu_action_service: gerbang VLAN manajemen ---------------------------


@pytest.mark.asyncio
async def test_prepare_mgmt_ip_vlan_empat_kolom(monkeypatch):
    from app.services import onu_action_service as oas

    async def fake_profile_name(_db, _olt_id):
        return "MNG-PROFILE"

    monkeypatch.setattr(oas, "_mgmt_tcont_profile_name",
                        fake_profile_name)
    db = _Db(
        execute_rows=[_row(is_active=True, olt_id=None,
                           type="management", vlan_id=100)],
        get_entities={Vlan: _row(is_active=True, olt_id=None,
                                 type="management", vlan_id=100)})
    onu = _row(olt_id=3, download_speed_profile_id=None)
    body = await oas._prepare_mgmt_ip(
        db, onu, {"mode": "dhcp", "vlan_id": 7, "wan_remote": True})
    assert body["_mgmt_vlan_number"] == 100
    assert [m for m, _pk in db.get_calls if m is Vlan] == []
    assert len(db.statements) == 1
    _assert_cols(_sql(db.statements[0]),
                 ("vlans.is_active", "vlans.olt_id", "vlans.type",
                  "vlans.vlan_id"),
                 ("uplink_ports", "vlans.name", "description",
                  "gemport", "user_vlan"))


@pytest.mark.asyncio
async def test_prepare_mgmt_ip_vlan_bukan_management_tetap_ditolak(
        monkeypatch):
    from app.services import onu_action_service as oas

    db = _Db(
        execute_rows=[_row(is_active=True, olt_id=3,
                           type="internet", vlan_id=68)],
        get_entities={Vlan: _row(is_active=True, olt_id=3,
                                 type="internet", vlan_id=68)})
    onu = _row(olt_id=3, download_speed_profile_id=None)
    with pytest.raises(Exception, match="not marked as management"):
        await oas._prepare_mgmt_ip(
            db, onu, {"mode": "dhcp", "vlan_id": 7,
                      "wan_remote": True})
    assert [m for m, _pk in db.get_calls if m is Vlan] == []


# --- onu_action_service: run_onu_mode_job ---------------------------------


def _mode_job():
    return SimpleNamespace(id=9, onu_id=7, created_by=5, payload={},
                           started_at=None, attempts=1, max_attempts=3)


@pytest.mark.asyncio
async def test_run_onu_mode_job_gagal_penanda_tiga_kolom(monkeypatch):
    from app.services import onu_action_service as oas

    seen = {}

    async def fake_actor(_db, _uid):
        return _row(id=5, role="admin", admin_id=None,
                    deleted_at=None, is_active=True)

    async def fake_run_action(*_a, **_kw):
        raise ValidationAppError("WAN ditolak")

    async def fake_mark(_db, **kw):
        seen.update(kw)

    monkeypatch.setattr(oas, "load_actor", fake_actor)
    monkeypatch.setattr(oas, "run_action", fake_run_action)
    monkeypatch.setattr(oas.onu_service,
                        "mark_wan_chain_failed_if_terminal", fake_mark)
    db = _Db(
        execute_rows=[_row(id=7, deleted_at=None,
                           config_state="success")],
        get_entities={Onu: _row(id=7, deleted_at=None,
                                config_state="success")})
    with pytest.raises(ValidationAppError, match="WAN ditolak"):
        await oas.run_onu_mode_job(db, _mode_job(), None)
    assert (seen["onu"].id, seen["onu"].config_state) == (7, "success")
    assert seen["onu"].deleted_at is None
    assert [m for m, _pk in db.get_calls if m is Onu] == []
    assert len(db.statements) == 1
    _assert_cols(_sql(db.statements[0]),
                 ("onus.id", "onus.deleted_at", "onus.config_state"),
                 _ONU_SECRET)


@pytest.mark.asyncio
async def test_run_onu_mode_job_sukses_sembuh_load_only(monkeypatch):
    from app.services import onu_action_service as oas

    async def fake_actor(_db, _uid):
        return _row(id=5, role="admin", admin_id=None,
                    deleted_at=None, is_active=True)

    async def fake_run_action(*_a, **_kw):
        return {"ok": True, "executed": True, "detail": "ok"}

    monkeypatch.setattr(oas, "load_actor", fake_actor)
    monkeypatch.setattr(oas, "run_action", fake_run_action)
    onu = _row(id=7, deleted_at=None, config_state="failed")
    db = _Db(scalar_values=[onu], get_entities={Onu: onu})
    out = await oas.run_onu_mode_job(db, _mode_job(), None)
    assert out["ok"] is True
    assert onu.config_state == "success"
    assert [m for m, _pk in db.get_calls if m is Onu] == []
    assert len(db.scalar_statements) == 1
    _assert_cols(_sql(db.scalar_statements[0]),
                 ("onus.id", "onus.deleted_at", "onus.config_state"),
                 _ONU_SECRET)


# --- onu_service: delete idempoten dan set_onu_vlan -----------------------


@pytest.mark.asyncio
async def test_delete_onu_idempoten_hanya_deleted_at(monkeypatch):
    from app.services import onu_service

    monkeypatch.setattr(onu_service, "ensure_writes_allowed",
                        lambda: None)
    deleted = datetime.now(UTC)
    db = _Db(execute_rows=[(deleted,)],
             get_entities={Onu: _row(id=7, deleted_at=deleted)})
    job = _row(id=9, onu_id=7, payload={}, created_by=5)
    out = await onu_service.delete_onu(db, job, None)
    assert out == {"raw_command": "", "idempotent": True}
    assert [m for m, _pk in db.get_calls if m is Onu] == []
    assert len(db.statements) == 1
    _assert_cols(_sql(db.statements[0]), ("onus.deleted_at",),
                 _ONU_SECRET + ("onus.config_state", "serial_number"))


@pytest.mark.asyncio
async def test_set_onu_vlan_nomor_lama_skalar(monkeypatch):
    from app.services import onu_service

    onu = _row(id=7, olt_id=3, onu_index=4, vlan_id=11,
               service_vlan_ids=[68, 300])
    pon = _row(slot=1, port=2)
    vlan = _row(id=12, vlan_id=200, is_active=True, olt_id=3)
    seen = {}

    async def fake_load_positioned(_db, _job):
        return onu, pon

    async def fake_lock(_db, _vlan_id):
        return vlan

    async def fake_none(*_a, **_kw):
        return None

    async def fake_record(*_a, **_kw):
        return None

    class _Driver:
        async def set_onu_vlan(self, slot, port, index, old, new):
            seen.update(old=old, new=new)
            return _row(success=True, raw_command="cmd",
                        raw_output="")

    monkeypatch.setattr(onu_service, "ensure_writes_allowed",
                        lambda: None)
    monkeypatch.setattr(onu_service, "_load_positioned",
                        fake_load_positioned)
    monkeypatch.setattr(onu_service.onu_repo, "lock_vlan_share",
                        fake_lock)
    monkeypatch.setattr(onu_service,
                        "_reject_effective_management_vlan", fake_none)
    monkeypatch.setattr(onu_service, "require_vlan_egress", fake_none)
    monkeypatch.setattr(onu_service, "_require_position_serial",
                        fake_none)
    monkeypatch.setattr(onu_service, "_record", fake_record)
    monkeypatch.setattr(onu_service, "_result",
                        lambda result: {"ok": True})
    db = _Db(scalar_values=[68],
             get_entities={Vlan: _row(id=11, vlan_id=68)})
    job = _row(id=9, onu_id=7, payload={"vlan_id": 12}, created_by=5)
    out = await onu_service.set_onu_vlan(db, job, _Driver())
    assert out == {"ok": True}
    assert seen == {"old": 68, "new": 200}
    assert onu.vlan_id == 12
    assert onu.service_vlan_ids == [200, 300]
    assert [m for m, _pk in db.get_calls if m is Vlan] == []
    assert len(db.scalar_statements) == 1
    _assert_cols(_sql(db.scalar_statements[0]), ("vlans.vlan_id",),
                 ("uplink_ports", "vlans.name", "description",
                  "vlans.is_active", "vlans.type"))


# --- tr069_service: profil tanpa nilai password_enc -----------------------


def test_profile_out_has_password_dari_bacaan_kolom():
    from app.services import tr069_service as ts

    base = dict(id=1, name="ACS", acs_url="http://acs.example/cwmp",
                username="acs", periodic_inform_interval=300,
                mgmt_vlan=100, mgmt_priority=2,
                vlan_mode="management", is_default=True,
                is_active=True, description=None,
                created_at=None, updated_at=None)
    # Bentuk bacaan kolom: has_password saja, tanpa password_enc.
    out = ts._profile_out(_row(has_password=True, **base))
    assert out["has_password"] is True
    out = ts._profile_out(_row(has_password=False, **base))
    assert out["has_password"] is False
    # Entitas penuh jalur daftar/simpan tetap dinilai dari nilai.
    out = ts._profile_out(_row(password_enc=b"enc", **base))
    assert out["has_password"] is True
    out = ts._profile_out(_row(password_enc=None, **base))
    assert out["has_password"] is False


@pytest.mark.asyncio
async def test_onu_detail_profil_tanpa_nilai_password(monkeypatch):
    from app.services import tr069_service as ts

    onu = _row(id=7, serial_number="TEST00000594",
               config_method="tr069", genieacs_device_id=None,
               tr069_profile_id=4)
    now = datetime.now(UTC)
    profile_row = _row(
        id=4, name="ACS", acs_url="http://acs.example/cwmp",
        username="acs", has_password=True,
        periodic_inform_interval=300, mgmt_vlan=100, mgmt_priority=2,
        vlan_mode="management", is_default=False, is_active=True,
        description=None, created_at=now, updated_at=now)
    profile_entity = _row(
        id=4, name="ACS", acs_url="http://acs.example/cwmp",
        username="acs", password_enc=b"enc",
        periodic_inform_interval=300, mgmt_vlan=100, mgmt_priority=2,
        vlan_mode="management", is_default=False, is_active=True,
        description=None, created_at=now, updated_at=now)

    async def fake_scoped(_db, _onu_id, _user):
        return onu

    async def fake_client(_db):
        raise ForbiddenError("TR-069 nonaktif")

    monkeypatch.setattr(ts, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(ts, "_client", fake_client)
    db = _Db(execute_rows=[profile_row],
             get_entities={Tr069Profile: profile_entity})
    user = _row(id=5, role="admin", admin_id=None)
    out = await ts.onu_detail(db, 7, user)
    assert out["profile"]["id"] == 4
    assert out["profile"]["has_password"] is True
    assert [m for m, _pk in db.get_calls if m is Tr069Profile] == []
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert "password_enc is not null" in sql, sql
    _assert_cols(sql,
                 ("tr069_profiles.name", "tr069_profiles.acs_url",
                  "tr069_profiles.username"),
                 ("password_enc as", "password_enc,"))


@pytest.mark.asyncio
async def test_enqueue_push_profile_gerbang_tanpa_nilai_password(
        monkeypatch):
    from app.services import tr069_service as ts

    onu = _row(id=7, olt_id=3, config_method="omci", vlan_id=11)
    seen = {}

    async def fake_scoped(_db, _onu_id, _user):
        return onu

    async def fake_validate(_db, _onu, profile, mode):
        seen.update(profile=profile, mode=mode)

    async def fake_enqueue(_db, job_type, **kw):
        seen.update(job_type=job_type, **kw)
        return _row(id=99)

    monkeypatch.setattr(ts, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(ts, "_validate_tr069_push_path", fake_validate)
    monkeypatch.setattr(ts, "enqueue", fake_enqueue)
    monkeypatch.setattr(ts.app_settings, "allow_write_commands", True)
    db = _Db(
        execute_rows=[_row(is_active=True, username="acs",
                           has_password=True, name="ACS",
                           vlan_mode="management", mgmt_vlan=100)],
        get_entities={Tr069Profile: _row(
            is_active=True, username="acs", password_enc=b"enc",
            name="ACS", vlan_mode="management", mgmt_vlan=100)})
    user = _row(id=5, role="admin", admin_id=None)
    job_id = await ts.enqueue_action(
        db, 7, "push-profile", {"profile_id": 4}, user)
    assert job_id == 99
    assert seen["job_type"] == "tr069_push"
    assert seen["payload"] == {"profile_id": 4, "vlan_mode": None}
    assert seen["mode"] == "management"
    assert seen["profile"].mgmt_vlan == 100
    assert [m for m, _pk in db.get_calls if m is Tr069Profile] == []
    assert len(db.statements) == 1
    sql = _sql(db.statements[0])
    assert "password_enc is not null" in sql, sql
    _assert_cols(sql,
                 ("tr069_profiles.is_active",
                  "tr069_profiles.username", "tr069_profiles.name",
                  "tr069_profiles.vlan_mode",
                  "tr069_profiles.mgmt_vlan"),
                 ("acs_url", "description", "password_enc as",
                  "password_enc,"))


@pytest.mark.asyncio
async def test_enqueue_push_profile_pincang_tetap_ditolak(monkeypatch):
    from app.services import tr069_service as ts

    onu = _row(id=7, olt_id=3, config_method="omci", vlan_id=11)

    async def fake_scoped(_db, _onu_id, _user):
        return onu

    monkeypatch.setattr(ts, "_scoped_onu", fake_scoped)
    monkeypatch.setattr(ts.app_settings, "allow_write_commands", True)
    db = _Db(
        execute_rows=[_row(is_active=True, username="acs",
                           has_password=False, name="ACS",
                           vlan_mode="management", mgmt_vlan=100)],
        get_entities={Tr069Profile: _row(
            is_active=True, username="acs", password_enc=None,
            name="ACS", vlan_mode="management", mgmt_vlan=100)})
    user = _row(id=5, role="admin", admin_id=None)
    with pytest.raises(ValidationAppError, match="unpaired"):
        await ts.enqueue_action(
            db, 7, "push-profile", {"profile_id": 4}, user)
    assert [m for m, _pk in db.get_calls if m is Tr069Profile] == []


@pytest.mark.asyncio
async def test_validate_push_path_internet_probe_id_vlan():
    from app.services import tr069_service as ts

    onu = _row(id=7, vlan_id=11)
    profile = _row(mgmt_vlan=None)
    db = _Db(scalar_values=[11],
             get_entities={Vlan: _row(id=11, vlan_id=68)})
    await ts._validate_tr069_push_path(db, onu, profile, "internet")
    assert [m for m, _pk in db.get_calls if m is Vlan] == []
    assert len(db.scalar_statements) == 1
    _assert_cols(_sql(db.scalar_statements[0]), ("vlans.id",),
                 ("uplink_ports", "vlans.vlan_id", "vlans.name"))

    db = _Db(scalar_values=[None], get_entities={Vlan: None})
    with pytest.raises(ValidationAppError, match="not found in the VLAN"):
        await ts._validate_tr069_push_path(db, onu, profile, "internet")
    assert [m for m, _pk in db.get_calls if m is Vlan] == []


# --- tr069_service: derive dan cleanup load_only --------------------------


@pytest.mark.asyncio
async def test_derive_own_session_load_only_delapan_kolom(monkeypatch):
    from app.services import tr069_service as ts

    onu = _row(id=7, olt_id=3, deleted_at=None,
               serial_number="TEST00000594", genieacs_device_id=None,
               pppoe_username="user", ip_address=None, wan_vlan=68)
    db = _Db(scalar_values=[onu], get_entities={Onu: onu})
    seen = {}

    class _Session:
        async def __aenter__(self):
            return db

        async def __aexit__(self, *_a):
            return False

    async def fake_derive(_db, got_onu):
        seen["onu"] = got_onu
        return {"wan_mode": "pppoe"}

    monkeypatch.setattr(ts, "_derive_session_factory",
                        lambda: lambda: _Session())
    monkeypatch.setattr(ts, "derive_wan_modes", fake_derive)
    out = await ts._derive_own_session(7, None, None)
    assert out == {"wan_mode": "pppoe"}
    assert seen["onu"] is onu
    assert [m for m, _pk in db.get_calls if m is Onu] == []
    assert len(db.scalar_statements) == 1
    _assert_cols(
        _sql(db.scalar_statements[0]),
        ("onus.id", "onus.olt_id", "onus.deleted_at",
         "onus.serial_number", "onus.genieacs_device_id",
         "onus.pppoe_username", "onus.ip_address", "onus.wan_vlan"),
        _ONU_SECRET + ("onus.config_state", "onus.status"))


@pytest.mark.asyncio
async def test_cleanup_acs_load_only_empat_kolom(monkeypatch):
    from app.services import tr069_service as ts

    deleted = datetime.now(UTC)
    origin = _row(id=7, olt_id=3, deleted_at=deleted,
                  genieacs_device_id="dev-1")
    live = _row(id=8, olt_id=3, deleted_at=None,
                genieacs_device_id="dev-1")
    seen = {}

    async def fake_record(_db, _job, onu, action, success, message):
        seen.update(onu=onu, action=action, success=success,
                    message=message)

    monkeypatch.setattr(ts, "_record_acs", fake_record)
    # Urutan scalar: baris asal, lalu baris hidup pengadopsi.
    # execute pertama adalah probe id baris hidup.
    db = _Db(execute_rows=[(8,)], scalar_values=[origin, live],
             get_entities={Onu: origin})
    job = _row(id=9, job_type="tr069_delete_device", onu_id=None,
               payload={"cleanup_device_id": "dev-1",
                        "cleanup_onu_id": 7},
               created_by=5)
    out = await ts.run_acs_action(db, job)
    assert out["queued"] is False
    assert "in use again" in out["message"]
    assert origin.genieacs_device_id is None
    assert seen["onu"] is live
    assert [m for m, _pk in db.get_calls if m is Onu] == []
    assert len(db.scalar_statements) == 2
    for stmt in db.scalar_statements:
        _assert_cols(
            _sql(stmt),
            ("onus.id", "onus.olt_id", "onus.deleted_at",
             "onus.genieacs_device_id"),
            _ONU_SECRET + ("onus.serial_number", "onus.config_state"))


# --- penjaga entitas penuh yang sengaja dipertahankan ---------------------


def test_situs_entitas_penuh_tetap_utuh():
    from app.services import onu_service, tr069_service
    from app.services import speed_profile_service, vlan_service
    from app.worker import main as worker_main

    onu_src = inspect.getsource(onu_service)
    # _load entitas kerja handler dan pemulihan populate_existing.
    assert "onu = await db.get(Onu, job.onu_id)" in onu_src
    assert "onu = await db.get(Onu, onu_id, populate_existing=True)" \
        in onu_src
    # Authorize memang mendekripsi password profil untuk builder.
    assert "tr069_profile = await db.get(Tr069Profile," in onu_src
    assert "decrypt_secret(tr069_profile.password_enc)" in onu_src

    tr069_src = inspect.getsource(tr069_service)
    # _load_onu_pon dan run_acs_action entitas kerja handler.
    assert tr069_src.count("await db.get(Onu, job.onu_id)") >= 2
    # Worker push profil terkunci dan password didekripsi.
    assert "select(Tr069Profile).where(Tr069Profile.id == profile_id)" \
        in tr069_src
    assert "profile.password_enc" in tr069_src

    vlan_src = inspect.getsource(vlan_service)
    # _get_scoped/_load dikembalikan ke pemanggil mutasi worker/API.
    assert "vlan = await db.get(Vlan, vlan_db_id)" in vlan_src
    assert "vlan = await db.get(Vlan, vlan_id)" in vlan_src

    speed_src = inspect.getsource(speed_profile_service)
    assert "profile = await db.get(SpeedProfile, profile_id)" \
        in speed_src
    assert "populate_existing=True, with_for_update=True" in speed_src

    worker_src = inspect.getsource(worker_main)
    assert "db.get(Onu, job.onu_id, populate_existing=True)" \
        in worker_src


def test_situs_sempit_tidak_kembali_db_get():
    from app.services import onu_action_service, onu_service
    from app.services import tr069_service

    oas_src = inspect.getsource(onu_action_service)
    assert "db.get(Vlan, vlan_master_id)" not in oas_src
    assert "db.get(Vlan, onu.vlan_id)" not in oas_src
    assert oas_src.count("db.get(Onu, onu_id)") == 0

    onu_src = inspect.getsource(onu_service)
    assert "db.get(Vlan, onu.vlan_id)" not in onu_src
    assert "existing = await db.get(Onu, job.onu_id)" not in onu_src

    tr069_src = inspect.getsource(tr069_service)
    assert "db.get(Tr069Profile, onu.tr069_profile_id)" not in tr069_src
    assert "db.get(Tr069Profile, profile_id)" not in tr069_src
    assert "db.get(Vlan, onu.vlan_id)" not in tr069_src
    assert "db.get(Onu, onu_id)" not in tr069_src
    assert "db.get(Onu, cleanup_onu_id)" not in tr069_src
    assert "db.get(Onu, live_id)" not in tr069_src
