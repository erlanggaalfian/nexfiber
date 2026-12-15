"""Putaran 294 backend A/B.

A294-1: respons pending membawa cap pindai unconfigured
sukses terakhir per OLT (last_scan_at, aditif): label
"Last scan" Unconfigured sebelumnya diturunkan frontend
dari last_seen_at baris pending terbaru, yang membeku
saat antrean kosong atau scan gagal. Sumbernya job
sync_unconfigured sukses terakhir; hasil kosong tak
terpercaya (wipe_skipped_empty_untrusted) tidak dihitung
karena scan itu tidak terbukti membaca perangkat.

A294-2: Admin membuat User dengan admin_id eksplisit milik
Admin lain (atau hantu) sebelumnya ditimpa actor.id
diam-diam dan dijawab 201: user lahir di tenant aktor
padahal permintaan menunjuk induk lain. Cabang non-User
sudah menolak pola yang sama; cabang User kini sejajar.

A294-3: aksi destruktif ONU satuan (reboot, set_state
nonaktif, restore-factory) tidak punya gerbang confirm
server, padahal bulk mewajibkannya sejak putaran 274 dan
doktrin aksi per-id mewajibkan confirm=true dicek server.
Gerbang di _enqueue_for_onu; enable tetap tanpa confirm.

A294-4: kinds duplikat GraphDeleteRequest (["traffic",
"traffic"]) lolos batas panjang dan didedupe service
diam-diam. Ditolak di skema dan service.

A294-5: note master network (pool/ACL/VoIP) tanpa
pembersih: "", "   ", dan karakter kontrol tersimpan
apa adanya, menyimpang dari clean_optional_text master
lain. Validator skema + cermin service.

A294-6: GET /pending/count dan GET /auth/setup tidak
membawa Cache-Control no-store, menyimpang dari pola
repo untuk respons yang dipolling/menentukan halaman.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo
from app.schemas.onu import PendingOnu
from app.services import onu_service

SCAN_AT = datetime(2026, 12, 11, 4, 0, tzinfo=UTC)
SEEN_AT = datetime(2026, 12, 11, 3, 30, tzinfo=UTC)


def _user(role="superadmin", admin_id=None):
    return SimpleNamespace(id=1, role=role, admin_id=admin_id,
                           is_active=True, deleted_at=None)


class _ScanDb:
    """DB palsu probe last_scan_at: mencatat statement,
    menjawab baris (olt_id, cap) untuk OLT bercap dari peta
    (satu statement unnest+LATERAL sejak putaran 312 E)."""

    def __init__(self, answers):
        self.answers = answers
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return [(olt_id, value) for olt_id, value
                in self.answers.items() if value is not None]


async def test_last_scan_at_probe_per_olt_sukses_terpercaya():
    db = _ScanDb({7: SCAN_AT, 9: None})
    out = await onu_repo.last_unconfigured_scan_at(db, {9, 7, 7})
    assert out == {7: SCAN_AT}
    # Satu statement untuk semua OLT berbeda (unnest+LATERAL
    # putaran 312 E), bukan satu probe per OLT apalagi per
    # baris pending.
    assert len(db.statements) == 1
    sql = str(db.statements[0].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))
    assert "sync_unconfigured" in sql
    assert "'success'" in sql
    assert "wipe_skipped_empty_untrusted" in sql
    assert "ORDER BY jobs.id DESC" in sql
    assert "LIMIT 1" in sql
    assert "LATERAL" in sql
    assert "unnest(ARRAY[7, 9])" in sql


async def test_pending_membawa_last_scan_at_per_olt(monkeypatch):
    pending = SimpleNamespace(
        id=11, olt_id=7, pon_port_id=3, serial_number="ZTEG00000001",
        onu_type=None, first_seen_at=SEEN_AT, last_seen_at=SEEN_AT)
    pending_tanpa_scan = SimpleNamespace(
        id=12, olt_id=9, pon_port_id=4, serial_number="ZTEG00000002",
        onu_type=None, first_seen_at=SEEN_AT, last_seen_at=SEEN_AT)

    async def _rows(db, olt_id, scope, limit=1000, offset=0):
        return [(pending, "OLT-A", 1, 1),
                (pending_tanpa_scan, "OLT-B", 1, 2)], 2

    async def _scan(db, olt_ids):
        assert olt_ids == {7, 9}
        return {7: SCAN_AT}

    monkeypatch.setattr(onu_repo, "list_pending_with_total", _rows)
    monkeypatch.setattr(onu_repo, "last_unconfigured_scan_at", _scan)
    rows, total = await onu_service.list_pending_with_total(
        object(), None, _user())
    assert total == 2
    assert rows[0].last_scan_at == SCAN_AT
    # OLT tanpa pindai sukses tercatat: None jujur, bukan
    # last_seen_at barisnya.
    assert rows[1].last_scan_at is None


def test_pending_onu_last_scan_at_opsional_di_skema():
    row = PendingOnu(
        id=1, olt_id=7, olt_name="OLT-A", pon_port_id=3, slot=1, port=1,
        serial_number="ZTEG00000001", onu_type=None,
        first_seen_at=SEEN_AT, last_seen_at=SEEN_AT)
    assert row.last_scan_at is None
    dumped = row.model_dump(mode="json")
    assert "last_scan_at" in dumped

# --- A294-2: admin_id eksplisit Admin lain ditimpa diam-diam ---------------

async def test_admin_id_admin_lain_ditolak_422():
    from app.core.exceptions import ValidationAppError
    from app.services import user_service

    actor = SimpleNamespace(id=5, role="admin")
    with pytest.raises(ValidationAppError):
        await user_service._parent_id(
            None, "user", 9, actor, admin_id_explicit=True)
    # Id hantu pun ditolak sebelum menyentuh DB.
    with pytest.raises(ValidationAppError):
        await user_service._parent_id(
            None, "user", 999999, actor, admin_id_explicit=True)


async def test_admin_id_diri_sendiri_dan_absen_sah(monkeypatch):
    from app.repositories import user_repo
    from app.services import user_service

    async def fake_lock(db, user_id):
        return SimpleNamespace(id=user_id, role="admin",
                               is_active=True, deleted_at=None)

    monkeypatch.setattr(user_repo, "lock_user", fake_lock)
    actor = SimpleNamespace(id=5, role="admin")
    assert await user_service._parent_id(
        None, "user", 5, actor, admin_id_explicit=True) == 5
    assert await user_service._parent_id(
        None, "user", None, actor, admin_id_explicit=False) == 5


# --- A294-3: aksi destruktif ONU satuan wajib confirm ----------------------

def _patch_enqueue294(monkeypatch):
    from app.services import onu_service

    captured = {}

    async def fake_scoped(db, onu_id, scope):
        return (SimpleNamespace(id=onu_id, olt_id=2, config_state="success",
                                onu_index=1), None)

    async def fake_states(db, olt_ids):
        return {2: (True, None)}

    async def fake_gate(db, onu, job_type):
        return None

    async def fake_enqueue(db, job_type, olt_id=None, onu_id=None,
                           payload=None, created_by=None):
        captured.update(job_type=job_type, payload=payload)
        return SimpleNamespace(id=77)

    class _Db:
        async def commit(self):
            pass

    monkeypatch.setattr(onu_service.onu_repo, "get_scoped_onu_with_pon",
                        fake_scoped)
    monkeypatch.setattr(onu_service, "_olt_states", fake_states)
    monkeypatch.setattr(onu_service, "_check_onu_job_gate", fake_gate)
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    monkeypatch.setattr(onu_service.job_service, "enqueue", fake_enqueue)
    return _Db(), captured


async def test_delete_per_id_meneruskan_confirm_ke_enqueue(monkeypatch):
    # Putaran 300 mewajibkan confirm pada delete_onu di gerbang
    # enqueue, tetapi run_action hanya meneruskan confirm untuk
    # reboot/disable: dialog Delete (sudah mengetik serial)
    # ditolak "requires confirm=true" (2026-12-11).
    from app.services import onu_action_service, onu_service

    captured = {}

    async def fake_onu_and_pon(db, onu_id, user):
        onu = SimpleNamespace(
            id=onu_id, olt_id=2, config_method="omci",
            config_state="success", onu_index=1, wan_remote_access=False)
        return onu, SimpleNamespace(slot=1, port=1)

    async def fake_enqueue_by_id(db, onu_id, job_type, user, payload):
        captured.update(job_type=job_type, payload=payload)
        return 88

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    monkeypatch.setattr(onu_service, "enqueue_onu_job_by_id",
                        fake_enqueue_by_id)
    result = await onu_action_service.run_action(
        object(), 22, "delete",
        {"reason": "pelanggan_berhenti", "details": None, "confirm": True},
        _user())
    assert result["job_id"] == 88
    assert captured["job_type"] == "delete_onu"
    assert captured["payload"]["confirm"] is True


async def test_reboot_satuan_tanpa_confirm_422(monkeypatch):
    from app.core.exceptions import ValidationAppError
    from app.services import onu_service

    db, captured = _patch_enqueue294(monkeypatch)
    with pytest.raises(ValidationAppError, match="confirm=true"):
        await onu_service.enqueue_onu_job_by_id(db, 22, "reboot_onu",
                                                _user(), {})
    assert captured == {}
    job_id = await onu_service.enqueue_onu_job_by_id(
        db, 22, "reboot_onu", _user(), {"confirm": True})
    assert job_id == 77
    # confirm tidak ikut tersimpan sebagai payload job.
    assert captured["payload"] == {}


async def test_set_state_nonaktif_tanpa_confirm_422_aktif_sah(monkeypatch):
    from app.core.exceptions import ValidationAppError
    from app.services import onu_service

    db, captured = _patch_enqueue294(monkeypatch)
    with pytest.raises(ValidationAppError, match="confirm=true"):
        await onu_service.enqueue_onu_job_by_id(
            db, 22, "set_state", _user(), {"enabled": False})
    assert captured == {}
    assert await onu_service.enqueue_onu_job_by_id(
        db, 22, "set_state", _user(),
        {"enabled": False, "confirm": True}) == 77
    assert captured["payload"] == {"enabled": False}
    # Enable tidak butuh konfirmasi.
    assert await onu_service.enqueue_onu_job_by_id(
        db, 22, "set_state", _user(), {"enabled": True}) == 77


async def test_restore_factory_confirm_mendahului_501(monkeypatch):
    from app.core.exceptions import NotSupportedError, ValidationAppError
    from app.services import onu_service

    db, _captured = _patch_enqueue294(monkeypatch)
    with pytest.raises(ValidationAppError, match="confirm=true"):
        await onu_service.enqueue_onu_job_by_id(
            db, 22, "restore_factory", _user(), {})
    with pytest.raises(NotSupportedError):
        await onu_service.enqueue_onu_job_by_id(
            db, 22, "restore_factory", _user(), {"confirm": True})


def test_state_body_membawa_confirm():
    from app.schemas.onu import ConfirmBody, StateBody

    assert StateBody(enabled=False).confirm is False
    assert StateBody(enabled=False, confirm=True).confirm is True
    assert ConfirmBody().confirm is False
    with pytest.raises(Exception):
        ConfirmBody.model_validate({"confirm": "ya"})


# --- A294-4: kinds duplikat GraphDeleteRequest -----------------------------

def test_graph_delete_kinds_duplikat_422():
    from pydantic import ValidationError

    from app.schemas.graph_data import GraphDeleteRequest

    with pytest.raises(ValidationError):
        GraphDeleteRequest.model_validate({
            "kinds": ["traffic", "traffic"],
            "date_from": "2026-12-01", "date_to": "2026-12-02"})
    ok = GraphDeleteRequest.model_validate({
        "kinds": ["traffic", "signal"],
        "date_from": "2026-12-01", "date_to": "2026-12-02"})
    assert ok.kinds == ["traffic", "signal"]


def test_require_kinds_duplikat_service_422():
    from app.core.exceptions import ValidationAppError
    from app.services.graph_data_service import _require_kinds

    with pytest.raises(ValidationAppError):
        _require_kinds(["traffic", "traffic"])
    _require_kinds(["traffic", "signal"])


# --- A294-5: note master network bersih ------------------------------------

def test_note_master_network_dibersihkan():
    from pydantic import ValidationError

    from app.schemas.network_masters import IpPoolIn, VoipProfileIn

    pool = IpPoolIn.model_validate({
        "name": "Pool A", "kind": "wan", "cidr": "10.0.0.0/24",
        "note": "  catatan  "})
    assert pool.note == "catatan"
    kosong = IpPoolIn.model_validate({
        "name": "Pool A", "kind": "wan", "cidr": "10.0.0.0/24",
        "note": "   "})
    assert kosong.note is None
    with pytest.raises(ValidationError):
        VoipProfileIn.model_validate({
            "name": "VoIP A", "sip_server": "sip.example",
            "note": "a\x01b"})


def test_validated_note_service_mencerminkan_skema():
    from app.core.exceptions import ValidationAppError
    from app.services.network_master_service import _validated_note

    values = {"note": "  x  "}
    _validated_note(values)
    assert values["note"] == "x"
    values = {"note": "   "}
    _validated_note(values)
    assert values["note"] is None
    with pytest.raises(ValidationAppError):
        _validated_note({"note": "a\nb"})


# --- A294-6: no-store pending/count dan setup ------------------------------

async def test_pending_count_dan_setup_no_store():
    from fastapi import Response

    from app.routers import auth as auth_router
    from app.routers import onus as onus_router
    from app.services import auth_service, onu_service

    async def fake_count(db, olt_id, user):
        return 3

    async def fake_setup(db):
        return True

    orig_count, orig_setup = onu_service.count_pending, auth_service.needs_setup
    onu_service.count_pending = fake_count
    auth_service.needs_setup = fake_setup
    try:
        resp = Response()
        out = await onus_router.pending_count(resp, None, object(), _user())
        assert out.count == 3
        assert resp.headers["cache-control"] == "no-store"
        resp2 = Response()
        status = await auth_router.setup_status(resp2, object())
        assert status.needed is True
        assert resp2.headers["cache-control"] == "no-store"
    finally:
        onu_service.count_pending = orig_count
        auth_service.needs_setup = orig_setup
