"""Putaran 127 (Area A API + B lapisan data): invariant splitter-PON
pada pindah PON.

B127-1: job move_onu mempertahankan splitter_id/splitter_port walau
splitter-nya is bound to PON asal. Baris hasil pindah melanggar invariant
splitter-PON yang dijaga _update_info_onu/_check_authorize: port
splitter tampil terpakai ONU di pohon PON lain dan setiap edit info
berikutnya is rejected "Splitter is bound to PON lain" sampai splitter
dilepas. Gerbang enqueue kini menolak move semacam itu (422),
worker meValue ulang sebelum entry asal dihapus, dan cek bentrok
aksi langsung memakai definisi yang sama
(onu_service.splitter_pon_conflict).

B127-2: penulis posisi sinkron (pindah/swap metadata semenit dan
adopsi inventaris) menulis pon_port_id baru tanpa meValue splitter
terpasang, menciptakan baris tak konsisten yang sama dari arah
device. Posisi terbukti device menang, jadi tautan splitter
yang is bound to PON lain dilepas siklus itu juga
(sync_service._detach_splitter_if_pon_mismatch), dan turunan
deskripsi is not menautkan of splitter yang is bound to PON lain
(onboarding_sync, dihitung splitter_pon_skipped).

Tiga bug 2026-12-02 is not disentuh putaran ini: status perhatian
tetap Value enum onu_status, rx_power_dbm tetap angka, interval
date_bin tetap timedelta.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import CommandRejectedError, ValidationAppError
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.services import onu_action_service, onu_service, sync_service


def _pon(pid, slot=1, port=1, olt_id=1):
    return SimpleNamespace(id=pid, slot=slot, port=port, olt_id=olt_id,
                           max_onus=None)


def _splitter(sid=10, pon_port_id=1, name="WNG-01B0101"):
    return SimpleNamespace(id=sid, name=name, pon_port_id=pon_port_id)


def _onu(splitter_id=10, pon_port_id=1):
    return SimpleNamespace(
        id=5, olt_id=1, pon_port_id=pon_port_id, onu_index=3,
        serial_number="HWTC12700001", splitter_id=splitter_id,
        splitter_port=4, deleted_at=None, vlan_id=None)


class _FakeDb:
    """db.get per model dari peta id; execute menjawab hitungan 0."""

    def __init__(self, pons=(), splitters=()):
        self._pons = {p.id: p for p in pons}
        self._splitters = {s.id: s for s in splitters}

    async def get(self, model, _id):
        if model is PonPort:
            return self._pons.get(_id)
        if model is Splitter:
            return self._splitters.get(_id)
        return None

    async def scalar(self, stmt):
        # Gerbang PON-penuh move (putaran 181): kunci PON tujuan
        # menjawab PON yang sama, OLT menjawab default 128, dan
        # hitungan indeks terpakai 0 (PON tujuan tidak penuh).
        text = str(stmt).lower()
        if "from splitters" in text:
            # pon_port_id saja (putaran 596): pelepasan splitter.
            params = stmt.compile().params
            sp = self._splitters.get(next(iter(params.values()), None))
            return sp.pon_port_id if sp is not None else None
        if "count(" in text:
            return 0
        if "from pon_ports" in text:
            params = stmt.compile().params
            return self._pons.get(next(iter(params.values()), None))
        if "from olts" in text:
            return SimpleNamespace(max_onu_per_port=128)
        return None

    async def execute(self, stmt):
        # Bacaan kolom PON (putaran 595) menjawab baris PON-nya;
        # sisanya kapasitas default OLT (587) dan hitungan 0.
        if "splitters" in str(stmt):
            # name/pon_port_id saja (putaran 596): label konflik.
            params = stmt.compile().params
            sp = self._splitters.get(next(iter(params.values()), None))
            return SimpleNamespace(first=lambda: sp)
        if "pon_ports" in str(stmt):
            params = stmt.compile().params
            pon = self._pons.get(next(iter(params.values()), None))
            return SimpleNamespace(first=lambda: pon,
                                   scalar_one=lambda: 0)
        return SimpleNamespace(
            first=lambda: (128,),  # kapasitas default OLT (587)
            scalar_one=lambda: 0,
            scalars=lambda: SimpleNamespace(first=lambda: None))


def _db(splitter_pon=1):
    return _FakeDb(
        pons=[_pon(1, port=1), _pon(2, port=2)],
        splitters=[_splitter(pon_port_id=splitter_pon)])


# --- B127-1: helper + gerbang enqueue ---------------------------------------


async def test_splitter_pon_conflict_terikat_pon_asal():
    conflict = await onu_service.splitter_pon_conflict(_db(1), _onu(), 2)
    assert conflict is not None
    assert "WNG-01B0101" in conflict
    assert "PON 1/1" in conflict
    assert "target PON 1/2" in conflict


async def test_splitter_pon_conflict_lolos_bentuk_sah():
    # Terikat PON tujuan: tautan tetap sah sesudah pindah.
    assert await onu_service.splitter_pon_conflict(_db(2), _onu(), 2) is None
    # Tanpa ikatan PON: sah di PON mana pun.
    assert await onu_service.splitter_pon_conflict(_db(None), _onu(), 2) is None
    # Tanpa splitter terpasang.
    assert await onu_service.splitter_pon_conflict(
        _db(1), _onu(splitter_id=None), 2) is None
    # Splitter sudah tidak ada (baris yatim): bukan bentrok pindah,
    # FK yang menilai keberadaannya di jalur lain.
    db = _FakeDb(pons=[_pon(1), _pon(2, port=2)], splitters=[])
    assert await onu_service.splitter_pon_conflict(db, _onu(), 2) is None


async def test_validate_payload_move_menolak_splitter_pon_asal():
    with pytest.raises(ValidationAppError, match="bound to PON 1/1"):
        await onu_service._validate_job_payload(
            _db(1), _onu(), "move_onu", {"pon_port_id": 2})


async def test_validate_payload_move_membaca_splitter_enqueuetarget():
    # Jalur produksi enqueue menerima EnqueueTarget ramping, bukan
    # baris Onu penuh: splitter_id harus ikut terbawa resolusi,
    # kalau tidak gerbang move tidak pernah menyala.
    from app.repositories.onu_repo import EnqueueTarget

    target = EnqueueTarget(id=5, olt_id=1, pon_port_id=1, onu_index=3,
                           config_state="success", vlan_id=None,
                           serial_number="HWTC12700001", splitter_id=10)
    with pytest.raises(ValidationAppError, match="bound to PON 1/1"):
        await onu_service._validate_job_payload(
            _db(1), target, "move_onu", {"pon_port_id": 2})


async def test_validate_payload_move_lolos_splitter_tujuan_dan_bebas():
    await onu_service._validate_job_payload(
        _db(2), _onu(), "move_onu", {"pon_port_id": 2})
    await onu_service._validate_job_payload(
        _db(None), _onu(), "move_onu", {"pon_port_id": 2})
    await onu_service._validate_job_payload(
        _db(1), _onu(splitter_id=None), "move_onu", {"pon_port_id": 2})


async def test_identity_conflict_move_menolak_splitter_pon_asal():
    conflict = await onu_action_service._identity_conflict(
        _db(1), "move", _onu(), {}, 2,
        SimpleNamespace(max_onu_per_port=128))
    assert conflict is not None
    assert "WNG-01B0101" in conflict


async def test_identity_conflict_move_lolos_tanpa_bentrok():
    conflict = await onu_action_service._identity_conflict(
        _db(2), "move", _onu(), {}, 2,
        SimpleNamespace(max_onu_per_port=128))
    assert conflict is None


# --- B127-2: pelepasan splitter pada pindah posisi sinkron -------------------


async def test_detach_splitter_pon_mismatch():
    db = _db(1)
    onu = _onu(pon_port_id=2)  # sudah berpindah ke PON 2
    assert await sync_service._detach_splitter_if_pon_mismatch(db, onu) is True
    assert onu.splitter_id is None
    assert onu.splitter_port is None


async def test_detach_splitter_pon_cocok_atau_bebas_tetap():
    onu = _onu(pon_port_id=1)
    assert await sync_service._detach_splitter_if_pon_mismatch(_db(1), onu) is False
    assert onu.splitter_id == 10
    onu2 = _onu(pon_port_id=2)
    assert await sync_service._detach_splitter_if_pon_mismatch(_db(None), onu2) is False
    assert onu2.splitter_id == 10
    onu3 = _onu(splitter_id=None, pon_port_id=2)
    assert await sync_service._detach_splitter_if_pon_mismatch(_db(1), onu3) is False


# --- B127-2: turunan deskripsi tidak menautkan splitter PON lain ------------

def _patch_bulk_kosong(monkeypatch, onboarding_sync):
    """Pra-resolusi massal putaran 267 kosong: fallback
    get_or_create yang melayani, seperti jalur sebelumnya."""

    async def fake_zones_bulk(db, owner_id, names):
        return {}

    async def fake_splitters_bulk(db, *, olt_id, requests, existing_ids=()):
        return {}, set(), {}, set()

    async def fake_owners_bulk(db, zone_ids):
        return {}

    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "find_zones_bulk", fake_zones_bulk)
    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "find_splitters_bulk", fake_splitters_bulk)
    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "zone_owners_bulk", fake_owners_bulk)



async def test_turunan_deskripsi_melewati_splitter_terikat_pon_lain(monkeypatch):
    from app.services import onboarding_sync

    async def fake_zone(db, owner_id, name, *, create=True):
        return SimpleNamespace(id=11)

    async def fake_splitter(db, name, *, zone_id, olt_id, create=True):
        # ODP hasil token terikat PON 1; ONU berada di PON 2.
        return SimpleNamespace(id=22, pon_port_id=1)

    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "get_or_create_zone", fake_zone)
    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "get_or_create_splitter", fake_splitter)
    _patch_bulk_kosong(monkeypatch, onboarding_sync)
    onu = SimpleNamespace(
        id=7, pon_port_id=2,
        description="zone_WILAYAHB_descr_Alamat Baru_odb_WNG-01B0202",
        zone_id=11, splitter_id=21, splitter_port=5, address=None,
        contact=None, external_id=None, registered_at=None)
    stats = await onboarding_sync._metadata_from_description(
        object(), SimpleNamespace(id=1, owner_id=9), [onu],
        create_master=True, description_changed_ids={7})
    # Tautan lama dilepas, splitter PON lain tidak ditautkan.
    assert onu.splitter_id is None
    assert onu.splitter_port is None
    assert stats["splitter_pon_skipped"] == 1
    assert stats["filled_splitter"] == 0


async def test_turunan_deskripsi_menautkan_splitter_pon_sama(monkeypatch):
    from app.services import onboarding_sync

    async def fake_zone(db, owner_id, name, *, create=True):
        return SimpleNamespace(id=11)

    async def fake_splitter(db, name, *, zone_id, olt_id, create=True):
        return SimpleNamespace(id=22, pon_port_id=2)

    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "get_or_create_zone", fake_zone)
    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "get_or_create_splitter", fake_splitter)
    _patch_bulk_kosong(monkeypatch, onboarding_sync)
    onu = SimpleNamespace(
        id=7, pon_port_id=2,
        description="zone_WILAYAHB_descr_Alamat Baru_odb_WNG-01B0202",
        zone_id=11, splitter_id=21, splitter_port=5, address=None,
        contact=None, external_id=None, registered_at=None)
    stats = await onboarding_sync._metadata_from_description(
        object(), SimpleNamespace(id=1, owner_id=9), [onu],
        create_master=True, description_changed_ids={7})
    assert onu.splitter_id == 22
    assert onu.splitter_port is None
    assert stats["splitter_pon_skipped"] == 0


# --- DB server: worker move + detach nyata ------------------------------------


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _seed(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r127_{tag}", full_name=tag,
                     password_hash="x", role="superadmin", is_active=True)
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r127_{tag}", host="192.0.2.127", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=33000 + int(tag, 16) % 10000)
        db.add(olt)
        await db.flush()
        zone = Zone(owner_id=admin.id, name=f"r127_{tag}")
        db.add(zone)
        pons = []
        for port in (1, 2):
            pon = PonPort(olt_id=olt.id, slot=1, port=port)
            db.add(pon)
            pons.append(pon)
        await db.flush()
        splitter = Splitter(name=f"WNG-01B{tag.upper()}", type="odp",
                            zone_id=zone.id, olt_id=olt.id,
                            pon_port_id=pons[0].id, ratio="1:8",
                            capacity=8)
        db.add(splitter)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pons[0].id, onu_index=3,
                  serial_number=f"R127{tag.upper()}0001",
                  status="online", config_state="success",
                  splitter_id=splitter.id, splitter_port=4,
                  zone_id=zone.id)
        db.add(onu)
        await db.flush()
        ids = SimpleNamespace(
            admin_id=admin.id, olt_id=olt.id, zone_id=zone.id,
            splitter_id=splitter.id, onu_id=onu.id,
            pon_ids=[p.id for p in pons])
        await db.commit()
        return ids


async def _cleanup(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(Onu).where(Onu.id == ids.onu_id))
        await db.execute(delete(Splitter).where(Splitter.id == ids.splitter_id))
        await db.execute(delete(PonPort).where(PonPort.id.in_(ids.pon_ids)))
        await db.execute(delete(Zone).where(Zone.id == ids.zone_id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt_id))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


async def test_db_move_worker_menolak_sebelum_delete(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    ids = await _seed(uuid.uuid4().hex[:6])
    calls = {"delete": 0, "list": 0}

    class _Driver:
        async def list_onu_ids(self, _slot, _port):
            calls["list"] += 1
            return set()

        async def delete(self, *_a):
            calls["delete"] += 1
            raise AssertionError("delete is not boleh terpanggil")

    job = SimpleNamespace(
        id=990127, job_type="move_onu", onu_id=ids.onu_id,
        olt_id=ids.olt_id, payload={"pon_port_id": ids.pon_ids[1]},
        created_by=ids.admin_id)
    try:
        async with SessionLocal() as db:
            with pytest.raises(CommandRejectedError, match="bound to PON 1/1"):
                await onu_service.move_onu(db, job, _Driver())
        assert calls["delete"] == 0
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu_id)
            assert onu.pon_port_id == ids.pon_ids[0]
            assert onu.onu_index == 3
            assert onu.config_state == "success"
            assert onu.splitter_id == ids.splitter_id
    finally:
        await _cleanup(ids)


async def test_db_detach_splitter_sesudah_posisi_berpindah():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    ids = await _seed(uuid.uuid4().hex[:6])
    try:
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu_id)
            # Keadaan warisan tak konsisten: posisi sudah di PON 2,
            # splitter masih terikat PON 1.
            onu.pon_port_id = ids.pon_ids[1]
            await db.flush()
            assert await sync_service._detach_splitter_if_pon_mismatch(
                db, onu) is True
            await db.commit()
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu_id)
            assert onu.splitter_id is None
            assert onu.splitter_port is None
            assert onu.pon_port_id == ids.pon_ids[1]
    finally:
        await _cleanup(ids)
