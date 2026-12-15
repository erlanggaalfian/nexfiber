"""Putaran 151 backend A/B: gerbang id move_onu, id kanonis daftar
splitter, baris chap-secrets warisan, bentuk record rantai sinkron,
dan sisa kelas safe_float di schemas/base."""

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.core.exceptions import NotFoundError, ValidationAppError
from app.schemas.base import FiniteFloat, check_coordinate_pair, finite_or_none

# --- A151-2: pon_port_id move_onu wajib payload_id --------------------

class _MoveDb:
    def __init__(self):
        self.calls = []

    async def get(self, _model, pk):
        self.calls.append(pk)
        return None

    async def execute(self, stmt):
        # Bacaan kolom target move (putaran 595): catat id
        # kanonis dari parameter, baris tidak ada.
        self.calls.append(next(iter(stmt.compile().params.values())))
        return SimpleNamespace(first=lambda: None)


def _move_onu():
    return SimpleNamespace(
        id=5, olt_id=1, vlan_id=None, serial_number="ZTEG12345678",
        pon_port_id=9, config_state="success", onu_index=1,
        splitter_id=None)


@pytest.mark.parametrize("pid", [10**30, 2**63, 0, -3, True, 1.5, "abc"])
async def test_move_pon_port_id_tidak_sah_422_tanpa_db_get(pid):
    from app.services.onu_service import _validate_job_payload

    db = _MoveDb()
    with pytest.raises(ValidationAppError):
        await _validate_job_payload(db, _move_onu(), "move_onu",
                                    {"pon_port_id": pid})
    assert db.calls == []


async def test_move_pon_port_id_hilang_pesan_tetap():
    from app.services.onu_service import _validate_job_payload

    with pytest.raises(ValidationAppError, match="move_onu requires pon_port_id"):
        await _validate_job_payload(_MoveDb(), _move_onu(), "move_onu", {})


@pytest.mark.parametrize("pid", [7, "7"])
async def test_move_pon_port_id_sah_kanonis_ke_db_get(pid):
    from app.services.onu_service import _validate_job_payload

    db = _MoveDb()
    with pytest.raises(NotFoundError):
        await _validate_job_payload(db, _move_onu(), "move_onu",
                                    {"pon_port_id": pid})
    assert db.calls == [7]


# --- A151-3: zone_id daftar splitter diteruskan kanonis ---------------

async def test_list_splitters_zone_id_string_digit_kanonis(monkeypatch):
    from app.services import master_data_service

    captured = {}

    async def fake_list(_db, _owner, _q, zone_id, _scope=None, *,
                        limit, offset):
        captured["zone_id"] = zone_id
        return [], 0

    monkeypatch.setattr(master_data_service.repo,
                        "list_splitters_with_total", fake_list)

    class FakeDb:
        async def get(self, _model, pk):
            return SimpleNamespace(id=pk, owner_id=1)

    viewer = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    out = (await master_data_service.list_splitters_page(FakeDb(), viewer, None, "5"))[0]
    assert out == []
    assert captured["zone_id"] == 5
    assert isinstance(captured["zone_id"], int)


async def test_list_splitters_zone_id_bool_422(monkeypatch):
    from app.services import master_data_service

    async def fake_list(_db, _owner, _q, _zone_id, _scope=None, *,
                        limit, offset):  # pragma: no cover
        raise AssertionError("repo is not boleh terpanggil")

    monkeypatch.setattr(master_data_service.repo,
                        "list_splitters_with_total", fake_list)

    class FakeDb:
        async def get(self, _model, pk):  # pragma: no cover
            raise AssertionError("db.get is not boleh terpanggil")

    viewer = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    with pytest.raises(ValidationAppError):
        (await master_data_service.list_splitters_page(FakeDb(), viewer, None, True))[0]


# --- B151-1: baris chap-secrets warisan --------------------------------

def _chap_fields(line: str) -> list[str]:
    """Tokenizer getword pppd: whitespace memisah, quote dua dan
    escape backslash dikenali di dalam kata."""
    fields: list[str] = []
    i, n = 0, len(line)
    while i < n:
        while i < n and line[i] in " \t":
            i += 1
        if i >= n:
            break
        word = []
        while i < n and line[i] not in " \t":
            if line[i] == '"':
                i += 1
                while i < n and line[i] != '"':
                    if line[i] == "\\" and i + 1 < n:
                        i += 1
                    word.append(line[i])
                    i += 1
                i += 1  # quote penutup
            elif line[i] == "\\" and i + 1 < n:
                i += 1
                word.append(line[i])
                i += 1
            else:
                word.append(line[i])
                i += 1
        fields.append("".join(word))
    return fields


@pytest.mark.parametrize("password", [
    "secret-baik", "abc def", 'ka"ta', "back\\slash", "#awal", "",
    "dua  spasi", 'campur "x" \\ y',
])
def test_chap_line_round_trip(password):
    from app.services.vpn_service import _chap_line

    line = _chap_line("mikrotik-1", password)
    assert line is not None
    assert _chap_fields(line) == ["mikrotik-1", "l2tp-server", password, "*"]


def test_chap_line_password_polos_tidak_berubah():
    from app.services.vpn_service import _chap_line

    assert _chap_line("mikrotik-1", "secret-baik") == \
        "mikrotik-1    l2tp-server    secret-baik    *"


@pytest.mark.parametrize("password", ["x\ny", "x\ty", "x\x00y", "x\x7fy"])
def test_chap_line_kontrol_ditolak(password):
    from app.services.vpn_service import _chap_line

    assert _chap_line("mikrotik-1", password) is None


@pytest.mark.parametrize("username", ["ada spasi", "a/b", "", "x" * 65, None])
def test_chap_line_username_tidak_sah_ditolak(username):
    from app.services.vpn_service import _chap_line

    assert _chap_line(username, "secret-baik") is None


async def test_chap_sync_warisan_spasi_dan_kontrol(monkeypatch):
    from app.services import vpn_service

    rows = [
        SimpleNamespace(username="tunnel-spasi", password_enc=b"spasi"),
        SimpleNamespace(username="tunnel-kontrol", password_enc=b"kontrol"),
        SimpleNamespace(username="nama spasi", password_enc=b"baik"),
    ]
    secrets = {b"spasi": "abc def", b"kontrol": "x\njahat l2tp-server y *",
               b"baik": "secret-baik"}

    class FakeDb:
        async def execute(self, _stmt):
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: rows))

    written = {}

    async def fake_run(_args, *, stdin=None, timeout=30.0):
        written["stdin"] = stdin

    monkeypatch.setattr(vpn_service, "decrypt_credential",
                        lambda value, _label: secrets[value])
    monkeypatch.setattr(vpn_service, "_run", fake_run)
    failed = await vpn_service._sync_chap_secrets(FakeDb())
    assert failed == ["tunnel-kontrol", "nama spasi"]
    body = [ln for ln in written["stdin"].splitlines()
            if ln and not ln.startswith("#")]
    assert len(body) == 1
    assert _chap_fields(body[0]) == ["tunnel-spasi", "l2tp-server", "abc def", "*"]
    assert "jahat" not in written["stdin"]


# --- B151-2: bentuk record rantai sinkron ------------------------------

def _blank_record():
    from app.services.olt_onboarding import _blank

    return _blank(datetime.now(UTC), "manual")


def test_stage_shape_cap_rusak_ditolak():
    from app.services.olt_onboarding import _stage_shape_ok

    stage = dict(_blank_record()["stages"][0])
    stage["started_at"] = "kemarin"
    assert _stage_shape_ok(stage) is False
    stage["started_at"] = "2026-12-08T01:00:00+00:00"
    assert _stage_shape_ok(stage) is True
    stage["finished_at"] = "2026-12-08T01:00:00Z"
    assert _stage_shape_ok(stage) is True


@pytest.mark.parametrize("count", [-1, 1_000_001, 10**30])
def test_stage_shape_count_di_luar_rentang_ditolak(count):
    from app.services.olt_onboarding import _stage_shape_ok

    stage = dict(_blank_record()["stages"][0])
    stage["count"] = count
    assert _stage_shape_ok(stage) is False


class _SettingDb:
    def __init__(self, value):
        self._value = value

    async def get(self, _model, _key):
        return SimpleNamespace(value=self._value)


async def test_load_record_cap_rusak_tidak_terpakai():
    from app.services.olt_onboarding import _load

    record = _blank_record()
    record["stages"][0]["started_at"] = "kemarin"
    assert await _load(_SettingDb(record), 1) is None


async def test_load_normalisasi_created_by_trigger_updated_at():
    from app.schemas.olt import OltSyncStatus
    from app.services.olt_onboarding import _load, status_payload

    record = _blank_record()
    record["created_by"] = 10**30
    record["trigger"] = {"x": 1}
    record["updated_at"] = "bukan-tanggal"
    loaded = await _load(_SettingDb(record), 1)
    assert loaded is not None
    assert loaded["created_by"] is None
    assert loaded["trigger"] is None
    assert loaded["updated_at"] is None
    out = OltSyncStatus(**status_payload(1, None, loaded))
    assert out.trigger is None and out.updated_at is None


@pytest.mark.parametrize("created_by", [-1, 0, 2**63])
async def test_load_created_by_di_luar_bigint_jadi_none(created_by):
    from app.services.olt_onboarding import _load

    record = _blank_record()
    record["created_by"] = created_by
    loaded = await _load(_SettingDb(record), 1)
    assert loaded["created_by"] is None


async def test_load_created_by_sah_bertahan():
    from app.services.olt_onboarding import _load

    record = _blank_record()
    record["created_by"] = 7
    loaded = await _load(_SettingDb(record), 1)
    assert loaded["created_by"] == 7


# --- B151-3: sisa kelas safe_float di schemas/base ---------------------

@pytest.mark.parametrize("value", [
    Decimal("1E+999"), Decimal("-1E+999"), Decimal("NaN"),
    Decimal("Infinity"), 10**400, -(10**400), True, False,
    float("nan"), float("inf"), None,
])
def test_finite_or_none_tanpa_bacaan(value):
    assert finite_or_none(value) is None


@pytest.mark.parametrize("value,expected", [
    (Decimal("-21.5"), -21.5), (3.5, 3.5), (7, 7.0), ("2.5", 2.5),
])
def test_finite_or_none_sah(value, expected):
    assert finite_or_none(value) == expected


class _FiniteModel(BaseModel):
    v: FiniteFloat


@pytest.mark.parametrize("value", [10**400, Decimal("1E+999"), True])
def test_finite_float_respons_tidak_meledak(value):
    assert _FiniteModel(v=value).v is None


def test_check_coordinate_pair_int_raksasa_value_error():
    with pytest.raises(ValueError):
        check_coordinate_pair(10**400, 0)
    with pytest.raises(ValueError):
        check_coordinate_pair(0, -(10**400))


def test_check_coordinate_pair_sah_dan_di_luar_rentang():
    check_coordinate_pair(-6.2, 106.8)
    check_coordinate_pair(Decimal("-6.200000"), Decimal("106.800000"))
    with pytest.raises(ValueError):
        check_coordinate_pair(Decimal("NaN"), 0)
    with pytest.raises(ValueError):
        check_coordinate_pair(999, 0)
