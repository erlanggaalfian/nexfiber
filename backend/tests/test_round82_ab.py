"""Putaran 82 (rotasi backend A API + B lapisan data).

- A1 Gerbang tipe _validate_search_filters: sort/q/state/status/
  signal/onu_type(s) bukan-teks, id tunggal dan olt_ids bool/float/
  teks non-digit, item None on filter multi-id, dan wadah bukan
  list is rejected 422 sebelum query (sebelumnya AttributeError/
  ValueError/TypeError 500, bool True menyamar sebagai id 1, float
  1.5 terpotong diam-diam menjadi 1, dan item None berubah menjadi
  token "none" alias filter kolom kosong). Id sah dikembalikan
  kanonis sebagai int.
- A2 Gerbang id payload job di _validate_job_payload dan pra-cek
  bulk enqueue_bulk: id profil/VLAN bool/float/teks bebas ditolak
  422 sebelum db.get (sebelumnya db.get(True) mengambil baris id 1
  dan db.get("abc") meledak galat tipe 500); string digit diterima
  dan dikanonisasi sama seperti payload_id di worker.
- A3 Audit kegagalan ganti password: password lama salah, lockout
  penuh, dan password baru sama dengan lama kini tercatat
  user.change_password success=False beserta alasannya dan
  di-commit sebelum galat dilempar, sejajar _log_login (sebelumnya
  sesi curian yang menebak password lama is not meninggalkan jejak
  audit sama sekali).
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import UnauthorizedError, ValidationAppError
from app.core.security import hash_password
from app.models.user import User
from app.services import auth_service, onu_service


class _ExplodingDb:
    """DB palsu yang meledak bila disentuh: gerbang must be menolak
    sebelum query apa pun dieksekusi."""

    def __init__(self):
        self.touched = []

    async def execute(self, *args, **kwargs):
        self.touched.append("execute")
        raise AssertionError("execute is not boleh terpanggil")

    async def scalar(self, *args, **kwargs):
        self.touched.append("scalar")
        raise AssertionError("scalar is not boleh terpanggil")

    async def scalars(self, *args, **kwargs):
        self.touched.append("scalars")
        raise AssertionError("scalars is not boleh terpanggil")

    async def get(self, *args, **kwargs):
        self.touched.append("get")
        raise AssertionError("get is not boleh terpanggil")


def _filters(**overrides):
    base = {"sort": "serial", "signal": None}
    base.update(overrides)
    return onu_service._validate_search_filters(**base)


# --- A1: gerbang tipe filter pencarian ---------------------------------------


@pytest.mark.parametrize("sort", [None, 5, ["serial"], b"serial"])
def test_sort_bukan_teks_ditolak_422(sort):
    with pytest.raises(ValidationAppError):
        _filters(sort=sort)


@pytest.mark.parametrize("q", [5, 1.5, ["budi"], {"q": "budi"}])
def test_q_bukan_teks_ditolak_422(q):
    with pytest.raises(ValidationAppError):
        _filters(q=q)


@pytest.mark.parametrize("state", [5, [], ["online"], {"s": 1}])
def test_state_bukan_teks_ditolak_422(state):
    with pytest.raises(ValidationAppError):
        _filters(state=state)


@pytest.mark.parametrize("signal", [5, "good", {"good": 1}])
def test_signal_bukan_daftar_ditolak_422(signal):
    with pytest.raises(ValidationAppError):
        _filters(signal=signal)


@pytest.mark.parametrize("status", [5, "online", [["online"]], [5], [None]])
def test_status_bukan_daftar_teks_ditolak_422(status):
    with pytest.raises(ValidationAppError):
        _filters(status=status)


@pytest.mark.parametrize(
    "field,value",
    [
        ("olt_id", "abc"),
        ("olt_id", True),
        ("olt_id", 1.5),
        ("olt_id", 0),
        ("olt_id", -3),
        ("olt_id", 2**63),
        ("pon_port_id", "x1"),
        ("vlan_id", False),
        ("zone_id", 2.9),
        ("splitter_id", [5]),
        ("download_speed_profile_id", "lima"),
        ("upload_speed_profile_id", 1e20),
    ],
)
def test_id_tunggal_asing_ditolak_422(field, value):
    with pytest.raises(ValidationAppError):
        _filters(**{field: value})


@pytest.mark.parametrize(
    "olt_ids", [["abc"], [True], [1.5], [0], [None], 5, "5", {"id": 5}]
)
def test_olt_ids_asing_ditolak_422(olt_ids):
    with pytest.raises(ValidationAppError):
        _filters(olt_ids=olt_ids)


@pytest.mark.parametrize(
    "field,value",
    [
        ("vlan_ids", [None]),
        ("vlan_ids", [True]),
        ("vlan_ids", [1.5]),
        ("zone_ids", ["²"]),
        ("splitter_ids", 5),
        ("download_speed_profile_ids", [None]),
        ("upload_speed_profile_ids", [""]),
    ],
)
def test_multi_id_asing_ditolak_422(field, value):
    with pytest.raises(ValidationAppError):
        _filters(**{field: value})


@pytest.mark.parametrize(
    "field,value",
    [("onu_type", 5), ("onu_types", [5]), ("onu_types", [None]),
     ("onu_types", 5), ("onu_types", "F609")],
)
def test_onu_type_asing_ditolak_422(field, value):
    with pytest.raises(ValidationAppError):
        _filters(**{field: value})


def test_filter_sah_dikanonisasi():
    out = _filters(
        sort="-serial", q="  budi ", olt_id="5", pon_port_id=7,
        olt_ids=["9", 11], vlan_ids=["none", 13], zone_ids=["17"],
        signal=["good"], status=["online"], state="online",
        onu_type="F609", onu_types=["F660", "none"],
    )
    assert out["q"] == "budi"
    assert out["olt_id"] == 5 and isinstance(out["olt_id"], int)
    assert out["pon_port_id"] == 7
    assert out["olt_ids"] == [9, 11]
    assert out["vlan_ids"] == ["none", "13"]
    assert out["zone_ids"] == ["17"]


async def test_search_onus_id_bool_ditolak_sebelum_db():
    db = _ExplodingDb()
    user = User(id=1, username="r82", full_name="R82",
                password_hash="x", role="superadmin")
    with pytest.raises(ValidationAppError):
        await onu_service.search_onus(
            db, user, q=None, olt_id=True, sort="serial", page=1, size=10)
    assert db.touched == []


# --- A2: gerbang id payload job ----------------------------------------------


def _onu():
    return SimpleNamespace(
        id=10, olt_id=1, vlan_id=3, serial_number="ZTEG00000001",
        pon_port_id=2)


@pytest.mark.parametrize(
    "payload",
    [
        {"download_speed_profile_id": True},
        {"download_speed_profile_id": "abc"},
        {"upload_speed_profile_id": 1.5},
        {"upload_speed_profile_id": 0},
        {"download_speed_profile_id": 2**63},
    ],
)
async def test_apply_speed_profile_id_asing_ditolak_sebelum_db(payload):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await onu_service._validate_job_payload(
            db, _onu(), "apply_speed_profile", payload)
    assert db.touched == []


async def test_apply_speed_profile_tanpa_id_tetap_ditolak():
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await onu_service._validate_job_payload(
            db, _onu(), "apply_speed_profile", {})
    assert db.touched == []


@pytest.mark.parametrize("vlan_id", [True, "abc", 1.5, 0, -1, 2**63, [7]])
async def test_set_onu_vlan_id_asing_ditolak_sebelum_db(vlan_id):
    db = _ExplodingDb()
    with pytest.raises(ValidationAppError):
        await onu_service._validate_job_payload(
            db, _onu(), "set_onu_vlan", {"vlan_id": vlan_id})
    assert db.touched == []


class _RecordingDb:
    """DB palsu pencatat db.get: membuktikan id dikanonisasi ke int
    sebelum diambil, dan mengembalikan baris potret yang sah."""

    def __init__(self, rows):
        self.rows = rows
        self.gets = []

    async def get(self, model, pk):
        self.gets.append(pk)
        return self.rows.get(pk)

    async def execute(self, stmt):
        # Bacaan kolom validate (putaran 595): catat id kanonis.
        pk = next(iter(stmt.compile().params.values()))
        self.gets.append(pk)
        row = self.rows.get(pk)
        return SimpleNamespace(first=lambda: row)

    async def scalar(self, _stmt):
        # Probe baris bayangan VLAN global (putaran 313
        # A313-1): tidak ada baris OLT bernomor sama.
        return None


async def test_apply_speed_profile_string_digit_dikanonisasi():
    profile = SimpleNamespace(
        id=5, is_active=True, direction="download",
        device_profile_id="P5", olt_id=None)
    db = _RecordingDb({5: profile})
    await onu_service._validate_job_payload(
        db, _onu(), "apply_speed_profile",
        {"download_speed_profile_id": "5"})
    assert db.gets == [5]


async def test_set_onu_vlan_string_digit_dikanonisasi():
    vlan = SimpleNamespace(
        id=7, is_active=True, olt_id=None, type="internet", vlan_id=200)
    db = _RecordingDb({7: vlan})
    await onu_service._validate_job_payload(
        db, _onu(), "set_onu_vlan", {"vlan_id": "7"},
        egress_provers={1: {999}})
    assert db.gets == [7]


# --- A3: audit kegagalan ganti password ---------------------------------------


class _AuditDb:
    def __init__(self):
        self.commits = 0

    async def commit(self):
        self.commits += 1


@pytest.fixture
def audit(monkeypatch):
    logs = []

    async def fake_log(db, **kwargs):
        logs.append(kwargs)

    monkeypatch.setattr(auth_service, "log_activity", fake_log)
    auth_service._fails.clear()
    yield logs
    auth_service._fails.clear()


def _user() -> User:
    return User(
        id=42, username="r82user", full_name="R82",
        password_hash=hash_password("lama-benar-123"), role="user",
        must_change_password=True)


async def test_ganti_password_lama_salah_tercatat_audit(audit):
    db = _AuditDb()
    # Putaran 247: password lama salah menjawab 401
    # (UnauthorizedError); audit kegagalannya tidak berubah.
    with pytest.raises(UnauthorizedError):
        await auth_service.change_password(
            db, _user(), "lama-salah", "baru-456", ip="10.0.0.9")
    assert len(audit) == 1
    entry = audit[0]
    assert entry["action"] == "user.change_password"
    assert entry["success"] is False
    assert entry["user_id"] == 42
    assert entry["entity_id"] == "42"
    assert entry["ip_address"] == "10.0.0.9"
    assert entry["after"] == {"reason": "wrong_old_password"}
    assert db.commits == 1


async def test_ganti_password_sama_dengan_lama_tercatat_audit(audit):
    db = _AuditDb()
    with pytest.raises(ValidationAppError):
        await auth_service.change_password(
            db, _user(), "lama-benar-123", "lama-benar-123", ip="10.0.0.9")
    assert len(audit) == 1
    assert audit[0]["success"] is False
    assert audit[0]["after"] == {"reason": "same_password"}
    assert db.commits == 1


async def test_ganti_password_lockout_tercatat_audit(audit, monkeypatch):
    monkeypatch.setattr(
        auth_service, "_recent_fails",
        lambda key: [0.0] * auth_service.MAX_FAILS)
    db = _AuditDb()
    with pytest.raises(auth_service.TooManyAttempts):
        await auth_service.change_password(
            db, _user(), "lama-benar-123", "baru-456", ip="10.0.0.9")
    assert len(audit) == 1
    assert audit[0]["success"] is False
    assert audit[0]["after"] == {"reason": "lockout"}
    assert db.commits == 1


async def test_ganti_password_sukses_tetap_tercatat(audit):
    db = _AuditDb()
    user = _user()
    await auth_service.change_password(
        db, user, "lama-benar-123", "baru-456", ip="10.0.0.9")
    assert len(audit) == 1
    assert audit[0]["success"] is True
    assert user.must_change_password is False
    assert db.commits == 1
