"""Putaran 595 C/D: PonPort/SpeedProfile/Vlan baca-sedikit-kolom.

Sisa putaran 594: keluarga PonPort dan SpeedProfile plus snapshot
Vlan validate/bulk masih memuat entitas utuh padahal hanya sedikit
kolom dibaca (description/ifindex PonPort, nama/deskripsi/gemport
Vlan, kolom tampilan SpeedProfile ikut terbaca lalu dibuang).
Semantik dipertahankan: scope, pesan 404/409/422, nilai kembalian,
urutan flush/commit.

Yang SENGAJA tetap entitas penuh, dikunci tes penjaga di bawah:
_load/_load_onu_pon PonPort (entitas kerja handler), bacaan
terkunci FOR UPDATE/FOR SHARE populate_existing (lock_*_share,
kunci PON authorize/move, profil terkunci authorize), list_vlans
dan _get/_get_scoped (dikembalikan ke pemanggil mutasi/tampilan),
fresh push_to_olt (FOR UPDATE, mutasi device_profile_id).
"""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from app.models.olt import PonPort
from app.models.speed_profile import SpeedProfile
from app.models.vlan import Vlan

_PON_ABSENT = ("pon_ports.description", "pon_ports.ifindex",
               "pon_ports.created_at", "pon_ports.updated_at")
_VLAN_ABSENT = ("vlans.name", "vlans.description", "vlans.gemport",
                "vlans.tag_action", "vlans.user_vlan",
                "vlans.created_at")
_PROFILE_ABSENT = ("speed_profiles.description",
                   "speed_profiles.created_at",
                   "speed_profiles.updated_at")


def _sql(stmt) -> str:
    return str(stmt.compile(
        compile_kwargs={"literal_binds": True})).lower()


def _assert_cols(sql, present, absent):
    for col in present:
        assert col in sql, f"kolom {col} hilang: {sql}"
    for col in absent:
        assert col not in sql, f"kolom {col} ikut terbaca: {sql}"


class _Result:
    def __init__(self, row=None, rows=(), scalar_value=None):
        self._row = row
        self._rows = list(rows or ())
        self._scalar = scalar_value

    def first(self):
        return self._row

    def scalar_one(self):
        return self._scalar

    def scalar_one_or_none(self):
        return self._row

    def all(self):
        return list(self._rows)

    def scalars(self):
        return iter(self._rows)

    def __iter__(self):
        return iter(self._rows)


class _Db:
    """Fake antrean: execute/scalar hasil berurutan, get entitas lama."""

    def __init__(self, *, execute=(), scalar_values=(), get_entities=None):
        # execute: daftar (row, rows, scalar_value) atau row polos
        self.execute_queue = list(execute)
        self.scalar_values = list(scalar_values)
        self.get_entities = get_entities or {}
        self.get_calls = []
        self.statements = []
        self.scalar_statements = []
        self.added = []

    async def get(self, model, pk, **_kw):
        self.get_calls.append((model, pk))
        ent = self.get_entities.get(model)
        return ent() if callable(ent) else ent

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        item = self.execute_queue.pop(0) if self.execute_queue else None
        if isinstance(item, tuple) and len(item) == 3:
            return _Result(row=item[0], rows=item[1],
                           scalar_value=item[2])
        rows = item if isinstance(item, list) else []
        scalar_value = item[0] if isinstance(item, tuple) and item else None
        return _Result(row=item, rows=rows, scalar_value=scalar_value)

    async def scalar(self, stmt, *_a, **_kw):
        self.scalar_statements.append(stmt)
        return self.scalar_values.pop(0) if self.scalar_values else None

    def add(self, obj):
        self.added.append(obj)

    async def rollback(self):
        pass

    async def commit(self):
        pass


def _row(**kw):
    return SimpleNamespace(**kw)


def _no_get(db, *models):
    assert [m for m, _ in db.get_calls if m in models] == []


# --- onu_service.splitter_pon_conflict: slot/port dua baris ---------------


@pytest.mark.asyncio
async def test_splitter_pon_conflict_slot_port_saja():
    from app.models.splitter import Splitter
    from app.services import onu_service as svc

    db = _Db(
        execute=[_row(name="SPL-A", pon_port_id=10),
                 _row(slot=1, port=2), _row(slot=1, port=3)],
        get_entities={
            Splitter: _row(name="SPL-A", pon_port_id=10),
            PonPort: _row(slot=1, port=2),
        })
    onu = _row(splitter_id=5)
    msg = await svc.splitter_pon_conflict(db, onu, 11)
    assert "bound to PON 1/2" in msg and "target PON 1/3" in msg
    _no_get(db, PonPort)
    # Statement pertama bacaan splitter (putaran 596).
    assert len(db.statements) == 3
    for stmt in db.statements[1:]:
        _assert_cols(_sql(stmt), ("pon_ports.slot", "pon_ports.port"),
                     _PON_ABSENT + ("pon_ports.max_onus",
                                    "pon_ports.oper_state"))


# --- _validate_job_payload: SpeedProfile, Vlan, PonPort -------------------


@pytest.mark.asyncio
async def test_validate_speed_profile_tiga_kolom():
    from app.services import onu_service as svc

    db = _Db(
        execute=[_row(is_active=True, olt_id=None,
                      direction="download")],
        get_entities={SpeedProfile: _row(
            is_active=True, olt_id=None, direction="download")})
    onu = _row(id=7, olt_id=3, vlan_id=1, pon_port_id=10,
               splitter_id=None)
    await svc._validate_job_payload(
        db, onu, "apply_speed_profile",
        {"download_speed_profile_id": 4})
    _no_get(db, SpeedProfile)
    _assert_cols(_sql(db.statements[0]),
                 ("speed_profiles.is_active", "speed_profiles.olt_id",
                  "speed_profiles.direction"),
                 _PROFILE_ABSENT + ("speed_profiles.name",
                                    "speed_profiles.speed_kbps",
                                    "speed_profiles.device_profile_id"))


@pytest.mark.asyncio
async def test_validate_set_onu_vlan_snapshot_kolom():
    from app.services import onu_service as svc

    vlan = _row(id=8, is_active=True, olt_id=3, type="internet",
                vlan_id=68, uplink_ports={"xgei_1/1/1": "tagged"})
    db = _Db(execute=[vlan], get_entities={Vlan: vlan})
    onu = _row(id=7, olt_id=3, vlan_id=1, pon_port_id=10,
               splitter_id=None)
    await svc._validate_job_payload(db, onu, "set_onu_vlan",
                                    {"vlan_id": 8})
    _no_get(db, Vlan)
    _assert_cols(_sql(db.statements[0]),
                 ("vlans.id", "vlans.is_active", "vlans.olt_id",
                  "vlans.type", "vlans.vlan_id", "vlans.uplink_ports"),
                 _VLAN_ABSENT)


@pytest.mark.asyncio
async def test_validate_move_target_kolom_lalu_terkunci():
    from app.services import onu_service as svc

    target = _row(id=11, olt_id=3, slot=1, port=3,
                  oper_state="up", max_onus=64)
    db = _Db(
        execute=[target, (128,)],
        scalar_values=[None, 0],
        get_entities={PonPort: target})
    onu = _row(id=7, olt_id=3, vlan_id=1, pon_port_id=10,
               splitter_id=None)
    await svc._validate_job_payload(db, onu, "move_onu",
                                    {"pon_port_id": 11})
    _no_get(db, PonPort)
    _assert_cols(_sql(db.statements[0]),
                 ("pon_ports.id", "pon_ports.olt_id", "pon_ports.slot",
                  "pon_ports.port", "pon_ports.oper_state",
                  "pon_ports.max_onus"),
                 _PON_ABSENT + ("pon_ports.admin_state",))
    # Baris terkunci FOR UPDATE populate_existing tetap entitas penuh.
    assert "for update" in _sql(db.scalar_statements[0])


# --- enqueue_bulk: snapshot profil dan VLAN -------------------------------


@pytest.mark.asyncio
async def test_enqueue_bulk_profil_snapshot_kolom():
    from app.services import onu_service as svc

    profile = _row(id=4, is_active=True, olt_id=None,
                   direction="upload", device_profile_id="P-UP")
    db = _Db(execute=[profile], get_entities={SpeedProfile: profile})
    with pytest.raises(ValidationAppError, match="direction is upload"):
        await svc.enqueue_bulk(
            db, ["ZTEG1"], "apply_speed_profile", _row(),
            {"download_speed_profile_id": 4})
    _no_get(db, SpeedProfile)
    _assert_cols(_sql(db.statements[0]),
                 ("speed_profiles.id", "speed_profiles.is_active",
                  "speed_profiles.direction",
                  "speed_profiles.device_profile_id",
                  "speed_profiles.olt_id"),
                 _PROFILE_ABSENT + ("speed_profiles.name",
                                    "speed_profiles.speed_kbps"))


@pytest.mark.asyncio
async def test_enqueue_bulk_vlan_snapshot_kolom():
    from app.services import onu_service as svc

    vlan = _row(id=8, is_active=True, olt_id=None,
                type="management", vlan_id=100, uplink_ports={})
    db = _Db(execute=[vlan], get_entities={Vlan: vlan})
    with pytest.raises(ValidationAppError, match="management VLAN"):
        await svc.enqueue_bulk(db, ["ZTEG1"], "set_onu_vlan", _row(),
                               {"vlan_id": 8})
    _no_get(db, Vlan)
    _assert_cols(_sql(db.statements[0]),
                 ("vlans.id", "vlans.is_active", "vlans.olt_id",
                  "vlans.type", "vlans.vlan_id", "vlans.uplink_ports"),
                 _VLAN_ABSENT)


# --- _effective_vlans_bulk + require_vlan_egress bayangan -----------------


@pytest.mark.asyncio
async def test_effective_vlans_bulk_kolom_snapshot():
    from app.services import onu_service as svc

    shadow = _row(id=9, is_active=True, olt_id=3, type="internet",
                  vlan_id=68, uplink_ports={"xgei_1/1/1": "tagged"})
    db = _Db(execute=[(None, [shadow], None)])
    vlan = _row(id=8, is_active=True, olt_id=None, type="internet",
                vlan_id=68, uplink_ports={})
    eff = await svc._effective_vlans_bulk(db, vlan, [3, 4])
    assert eff[3].id == 9 and eff[4].id == 8
    _assert_cols(_sql(db.statements[0]),
                 ("vlans.id", "vlans.is_active", "vlans.olt_id",
                  "vlans.type", "vlans.vlan_id", "vlans.uplink_ports"),
                 _VLAN_ABSENT)


@pytest.mark.asyncio
async def test_require_vlan_egress_bayangan_tiga_kolom():
    from app.services import onu_service as svc

    shadow = _row(id=9, olt_id=3, uplink_ports={"xgei_1/1/1": "tagged"})
    db = _Db(execute=[shadow], scalar_values=[shadow])
    vlan = _row(id=8, olt_id=None, vlan_id=68, uplink_ports={})
    await svc.require_vlan_egress(db, vlan, 3, exclude_onu_id=7)
    assert len(db.statements) == 1
    _assert_cols(_sql(db.statements[0]),
                 ("vlans.id", "vlans.olt_id", "vlans.uplink_ports"),
                 _VLAN_ABSENT + ("vlans.type", "vlans.is_active"))


# --- _reject_if_pon_full: kolom, bukan populate_existing penuh ------------


@pytest.mark.asyncio
async def test_reject_if_pon_full_kolom():
    from app.services import onu_service as svc

    pon = _row(id=10, olt_id=3, slot=1, port=2, max_onus=64)
    db = _Db(execute=[pon, (128,)], scalar_values=[0])
    onu = _row(id=7, pon_port_id=10)
    await svc._reject_if_pon_full(db, onu)
    _assert_cols(_sql(db.statements[0]),
                 ("pon_ports.id", "pon_ports.olt_id", "pon_ports.slot",
                  "pon_ports.port", "pon_ports.max_onus"),
                 _PON_ABSENT)
    # Satu-satunya scalar tersisa adalah hitungan indeks.
    assert len(db.scalar_statements) == 1
    assert "pon_ports" not in _sql(db.scalar_statements[0])


# --- onu_action_service: _identity_conflict move + resolusi board/port ----


@pytest.mark.asyncio
async def test_identity_conflict_move_target_kolom(monkeypatch):
    from app.services import onu_action_service as oas

    async def no_conflict(_db, _onu, _target):
        return None

    monkeypatch.setattr(oas.onu_service, "splitter_pon_conflict",
                        no_conflict)
    target = _row(id=11, slot=1, port=3, max_onus=64)
    db = _Db(execute=[target, (None, None, 0)],
             get_entities={PonPort: target})
    onu = _row(id=7, olt_id=3, pon_port_id=10, onu_index=None,
               deleted_at=None)
    olt = _row(max_onu_per_port=128)
    assert await oas._identity_conflict(
        db, "move", onu, {}, 11, olt) is None
    _no_get(db, PonPort)
    _assert_cols(_sql(db.statements[0]),
                 ("pon_ports.id", "pon_ports.slot", "pon_ports.port",
                  "pon_ports.max_onus"),
                 _PON_ABSENT + ("pon_ports.oper_state",))


# --- olt_service.push_pon_admin: load_only, mutasi tetap ------------------


@pytest.mark.asyncio
async def test_push_pon_admin_load_only_mutasi(monkeypatch):
    from app.services import olt_service as svc

    monkeypatch.setattr(svc, "ensure_writes_allowed", lambda: None)

    async def fake_log(*_a, **_kw):
        pass

    monkeypatch.setattr(svc, "log_activity", fake_log)
    pon = _row(id=10, olt_id=3, slot=1, port=2,
               admin_state="disabled", oper_state="down")
    db = _Db(scalar_values=[pon], get_entities={PonPort: pon})
    job = _row(id=9, olt_id=3, created_by=5,
               payload={"pon_port_id": 10, "enabled": True},
               started_at=None)

    class Driver:
        async def set_pon_admin(self, slot, port, enabled):
            return _row(success=True, raw_command="cmd",
                        raw_output="")

    out = await svc.push_pon_admin(db, job, Driver())
    assert pon.admin_state == "enabled"
    assert out["oper_state"] == "down"
    _no_get(db, PonPort)
    assert len(db.scalar_statements) == 1
    _assert_cols(_sql(db.scalar_statements[0]),
                 ("pon_ports.id", "pon_ports.olt_id", "pon_ports.slot",
                  "pon_ports.port", "pon_ports.admin_state",
                  "pon_ports.oper_state"),
                 _PON_ABSENT + ("pon_ports.max_onus",))


# --- speed_profile_service: push_to_olt + sync_from_olt -------------------


@pytest.mark.asyncio
async def test_push_to_olt_profil_kolom_fresh_tetap_penuh(monkeypatch):
    from app.services import speed_profile_service as svc

    monkeypatch.setattr(svc, "ensure_writes_allowed", lambda: None)

    async def fake_log(*_a, **_kw):
        pass

    monkeypatch.setattr(svc, "log_activity", fake_log)
    profile = _row(id=4, is_active=True, olt_id=3, name="Paket20",
                   direction="download", speed_kbps=20480)
    fresh = _row(name="Paket20", direction="download",
                 speed_kbps=20480, olt_id=3, is_active=True,
                 device_profile_id=None)
    db = _Db(execute=[profile],
             get_entities={SpeedProfile: fresh})
    job = _row(id=9, olt_id=3, created_by=5,
               payload={"speed_profile_id": 4}, started_at=None)

    class Driver:
        async def create_traffic_profile(self, name, direction, kbps):
            return _row(success=True, raw_command="cmd",
                        raw_output="")

    out = await svc.push_to_olt(db, job, Driver())
    assert out["raw_command"] == "cmd"
    assert fresh.device_profile_id == "Paket20_DN"
    # Satu-satunya db.get adalah fresh terkunci FOR UPDATE.
    assert db.get_calls == [(SpeedProfile, 4)]
    _assert_cols(_sql(db.statements[0]),
                 ("speed_profiles.id", "speed_profiles.is_active",
                  "speed_profiles.olt_id", "speed_profiles.name",
                  "speed_profiles.direction",
                  "speed_profiles.speed_kbps"),
                 _PROFILE_ABSENT + ("speed_profiles.device_profile_id",))


@pytest.mark.asyncio
async def test_sync_from_olt_existing_tiga_kolom(monkeypatch):
    from app.services import speed_profile_service as svc

    async def fake_log(*_a, **_kw):
        pass

    monkeypatch.setattr(svc, "log_activity", fake_log)
    existing = [_row(name="Paket20", direction="download",
                     device_profile_id="Paket20_DN")]
    db = _Db(execute=[(None, existing, None)])

    class Driver:
        async def list_traffic_profiles(self):
            return []

    job = _row(id=9, olt_id=3, created_by=5)
    out = await svc.sync_from_olt(db, job, Driver())
    assert out == {"found": 0, "added": 0, "unmapped": 0}
    _assert_cols(_sql(db.statements[0]),
                 ("speed_profiles.name", "speed_profiles.direction",
                  "speed_profiles.device_profile_id"),
                 _PROFILE_ABSENT + ("speed_profiles.speed_kbps",
                                    "speed_profiles.is_active"))


# --- tr069_service._installed_mgmt_vlan: tiga kolom -----------------------


@pytest.mark.asyncio
async def test_installed_mgmt_vlan_tiga_kolom():
    from app.services import tr069_service as svc

    rows = [_row(vlan_id=100, olt_id=3, type="management")]
    db = _Db(execute=[(None, rows, None)])
    onu = _row(olt_id=3, service_vlan_ids=[100])
    assert await svc._installed_mgmt_vlan(db, onu) == 100
    _assert_cols(_sql(db.statements[0]),
                 ("vlans.vlan_id", "vlans.olt_id", "vlans.type"),
                 _VLAN_ABSENT + ("vlans.uplink_ports", "vlans.is_active"))


# --- penjaga sumber --------------------------------------------------------


def test_sumber_situs_sempit_tidak_kembali_db_get():
    root = Path(__file__).resolve().parents[1] / "app"
    hits = {}
    for path in sorted(root.rglob("*.py")):
        code = "\n".join(
            line for line in path.read_text().splitlines()
            if not line.lstrip().startswith("#"))
        for match in re.finditer(
                r"await db\.get\((PonPort|SpeedProfile|Vlan)\b", code):
            hits.setdefault(path.name, []).append(match.group(1))
    # Sisa db.get keluarga ini hanya entitas kerja/terkunci:
    # onu_service._load, tr069 _load_onu_pon, vlan_service
    # _get_scoped/_load, speed_profile _get + fresh terkunci.
    assert hits == {
        "onu_service.py": ["PonPort"],
        "speed_profile_service.py": ["SpeedProfile", "SpeedProfile"],
        "tr069_service.py": ["PonPort"],
        "vlan_service.py": ["Vlan", "Vlan"],
    }, hits


def test_sumber_master_data_pon_olt_id_saja():
    src = (Path(__file__).resolve().parents[1]
           / "app/services/master_data_service.py").read_text()
    assert "select(PonPort.olt_id)" in src
    assert "db.get(PonPort" not in src


def test_sumber_onboarding_vlan_kolom():
    src = (Path(__file__).resolve().parents[1]
           / "app/services/onboarding_sync.py").read_text()
    assert "select(Vlan.id, Vlan.vlan_id, Vlan.type, Vlan.is_active)" \
        in src
    assert "select(Vlan).where(or_(Vlan.olt_id == olt.id" not in src


def test_sumber_terkunci_tetap_entitas_penuh():
    root = Path(__file__).resolve().parents[1] / "app"
    onu_repo = (root / "repositories/onu_repo.py").read_text()
    # lock_vlan_share/lock_vlans_share/lock_speed_profiles_share dan
    # list_vlans mengembalikan entitas ke pemanggil: tetap penuh.
    assert onu_repo.count("select(Vlan)") >= 3
    assert "select(SpeedProfile)" in onu_repo
    onu_service = (root / "services/onu_service.py").read_text()
    # Kunci PON authorize/move dan profil terkunci authorize tetap
    # select entitas FOR UPDATE/FOR SHARE populate_existing.
    assert onu_service.count("select(PonPort)") >= 3
    assert "select(SpeedProfile)" in onu_service
