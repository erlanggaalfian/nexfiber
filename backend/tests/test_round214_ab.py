"""Putaran 214 (rotasi A API + B lapisan data) — tes.

B214-1: balapan transfer OLT of splitter pakai-ulang tanpa kunci
(sisa putaran 211). _clone_shared_splitters membaca port dan
kapasitas target tanpa FOR UPDATE, padahal authorize/edit info
mengunci baris of splitter sebelum cek port/kapasitasnya. ONU baru
yang masuk ke target di antara _check_reuse_fit dan pengalihan
massal membuat kapasitas terlampaui diam-diam (port bebas atau
tanpa port) or remap menabrak uq_onu_splitter_port generik.
Perbaikan: kunci baris of splitter sumber + kandidat target urutan
id menaik, baca ulang kandidat after kunci, Value muat dari
keadaan terkunci; tabrakan unik clone yang tetap lolos dijawab
ConflictError transfer yang bisa dicoba lagi.
"""

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.services import olt_service


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix):
    return User(username=f"t214{suffix}_{tag}", full_name=tag,
                password_hash="x", role="admin")


def _olt(tag, owner_id, suffix=""):
    return Olt(name=f"t214{suffix}_{tag}", host="192.0.2.61", vendor="zte",
               model="C320", cli_username="x", cli_password_enc=b"x",
               snmp_community_enc=b"x", owner_id=owner_id,
               cli_port=27000 + (int(tag, 16)
                                 + sum(map(ord, suffix)) * 977) % 8000,
               pon_port_count=2, max_onu_per_port=128)


async def _cleanup(user_ids=(), olt_ids=(), zone_ids=(), splitter_ids=()):
    async with SessionLocal() as db:
        if user_ids:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_(list(user_ids))))
        if olt_ids:
            onu_ids = (await db.execute(select(Onu.id).where(
                Onu.olt_id.in_(list(olt_ids))))).scalars().all()
            if onu_ids:
                await db.execute(delete(ActivityLog).where(
                    ActivityLog.onu_id.in_(onu_ids)))
                await db.execute(delete(OnuSignalHistory).where(
                    OnuSignalHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(Onu).where(
                Onu.olt_id.in_(list(olt_ids))))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(list(olt_ids))))
        if splitter_ids:
            await db.execute(delete(Splitter).where(
                Splitter.id.in_(list(splitter_ids))))
        if zone_ids:
            await db.execute(delete(Zone).where(
                Zone.id.in_(list(zone_ids))))
        if olt_ids:
            await db.execute(delete(Olt).where(
                Olt.id.in_(list(olt_ids))))
        if user_ids:
            await db.execute(delete(User).where(
                User.id.in_(list(user_ids))))
        await db.commit()


# --- B214-1: transfer vs authorize bersamaan ke target pakai-ulang -------

async def _race_fixture(tag, *, target_attached_ports):
    """Splitter bersama manual di pemilik lama (ONU pindahan port
    3) dan of splitter seidentitas with capacity 4 di pemilik baru
    dengan ONU installed on port-port yang diberikan."""
    async with SessionLocal() as db:
        old, new = _user(tag, "o"), _user(tag, "n")
        db.add_all([old, new])
        await db.flush()
        olt = _olt(tag, old.id)
        olt_other = _olt(tag, old.id, "x")
        olt_new = _olt(tag, new.id, "y")
        db.add_all([olt, olt_other, olt_new])
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        pon_other = PonPort(olt_id=olt_other.id, slot=1, port=1)
        pon_new = PonPort(olt_id=olt_new.id, slot=1, port=1)
        db.add_all([pon, pon_other, pon_new])
        await db.flush()
        zone_old = Zone(owner_id=old.id, name=f"Zone {tag}")
        zone_new = Zone(owner_id=new.id, name=f"Zone {tag}")
        db.add_all([zone_old, zone_new])
        await db.flush()
        shared = Splitter(zone_id=zone_old.id, name=f"ODP {tag}",
                          type="odp", ratio="1:8", capacity=8)
        target = Splitter(zone_id=zone_new.id, name=f"ODP {tag}",
                          type="odp", ratio="1:4", capacity=4)
        db.add_all([shared, target])
        await db.flush()
        moving = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                     serial_number=f"T214{tag}M", zone_id=zone_old.id,
                     splitter_id=shared.id, splitter_port=3)
        staying = Onu(olt_id=olt_other.id, pon_port_id=pon_other.id,
                      onu_index=1, serial_number=f"T214{tag}S",
                      zone_id=zone_old.id, splitter_id=shared.id,
                      splitter_port=4)
        db.add_all([moving, staying])
        await db.flush()
        for i, port in enumerate(target_attached_ports):
            db.add(Onu(olt_id=olt_new.id, pon_port_id=pon_new.id,
                       onu_index=10 + i,
                       serial_number=f"T214{tag}T{i}",
                       zone_id=zone_new.id, splitter_id=target.id,
                       splitter_port=port))
        await db.flush()
        ids = SimpleNamespace(
            old=old.id, new=new.id, olt=olt.id, olt_new=olt_new.id,
            pon_new=pon_new.id, zone_new=zone_new.id,
            olts=[olt.id, olt_other.id, olt_new.id],
            zones=[zone_old.id, zone_new.id],
            splitters=[shared.id, target.id],
            shared=shared.id, moving=moving.id, target=target.id)
        await db.commit()
        return ids


async def _run_transfer_race(ids, *, racer_port):
    """Transaksi B (authorize bersamaan) mengunci target dan
    memasang ONU baru belum commit; transaksi A menjalankan
    transfer. Mengembalikan (a_blocked, a_error)."""
    async with SessionLocal() as db_b:
        # B meniru authorize: kunci baris splitter dulu, lalu
        # pasang ONU (belum commit).
        await db_b.scalar(select(Splitter).where(
            Splitter.id == ids.target).with_for_update())
        db_b.add(Onu(olt_id=ids.olt_new, pon_port_id=ids.pon_new,
                     onu_index=99,
                     serial_number=f"T214RACE{ids.target}",
                     zone_id=ids.zone_new, splitter_id=ids.target,
                     splitter_port=racer_port))
        await db_b.flush()

        async def _transfer():
            async with SessionLocal() as db_a:
                try:
                    await olt_service._transfer_masters(
                        db_a, ids.olt, ids.old, ids.new)
                    await db_a.commit()
                    return None
                except Exception as exc:  # noqa: BLE001 - dinilai pemanggil
                    await db_a.rollback()
                    return exc

        task = asyncio.create_task(_transfer())
        await asyncio.sleep(0.5)
        a_blocked = not task.done()
        await db_b.commit()
        a_error = await asyncio.wait_for(task, timeout=15)
        return a_blocked, a_error


async def test_b214_transfer_terkunci_sampai_authorize_selesai_lalu_ditolak_kapasitas():
    await _require_db()
    tag = _tag()
    # Target 3/4 terisi (port 1,2,4); pindahan port 3 muat persis
    # 4/4 sebelum balapan. B memasang ONU tanpa port (4/4), jadi
    # sesudah B commit pindahan tidak muat lagi.
    ids = await _race_fixture(tag, target_attached_ports=[1, 2, 4])
    try:
        a_blocked, a_error = await _run_transfer_race(
            ids, racer_port=None)
        assert a_blocked, (
            "transfer is not menunggu kunci of splitter target: "
            "cek muat membaca keadaan sebelum authorize commit")
        assert isinstance(a_error, ConflictError), repr(a_error)
        assert "capacity" in str(a_error)
        async with SessionLocal() as db:
            moving = await db.get(Onu, ids.moving)
            assert moving.splitter_id == ids.shared
            attached = (await db.execute(select(Onu.id).where(
                Onu.splitter_id == ids.target,
                Onu.deleted_at.is_(None)))).scalars().all()
            assert len(attached) == 4
    finally:
        await _cleanup([ids.old, ids.new], ids.olts, ids.zones,
                       ids.splitters)


async def test_b214_transfer_terkunci_lalu_ditolak_port_bentrok():
    await _require_db()
    tag = _tag()
    # Target kosong; B mengambil port 3 yang sama dengan ONU
    # pindahan. Sesudah B commit transfer harus menolak dengan
    # sebab port, bukan menabrak indeks unik generik.
    ids = await _race_fixture(tag, target_attached_ports=[])
    try:
        a_blocked, a_error = await _run_transfer_race(
            ids, racer_port=3)
        assert a_blocked, (
            "transfer is not menunggu kunci of splitter target")
        assert isinstance(a_error, ConflictError), repr(a_error)
        assert "port 3" in str(a_error)
        async with SessionLocal() as db:
            moving = await db.get(Onu, ids.moving)
            assert moving.splitter_id == ids.shared
    finally:
        await _cleanup([ids.old, ids.new], ids.olts, ids.zones,
                       ids.splitters)


# --- A214: temuan auditor API ---------------------------------------------

from app.core.exceptions import ForbiddenError, NotFoundError
from app.models.job import Job
from app.schemas.onu import OnuInfoBody
from app.services import (
    master_data_service,
    onu_action_service,
    onu_service,
    tr069_service,
    user_service,
)


async def _a214_fixture(tag, *, config_method="tr069",
                        splitter_zone=True):
    """Admin pemilik OLT + User di bawahnya + ONU; splitter
    installed di zone admin or tanpa zone (auto-provision)."""
    async with SessionLocal() as db:
        admin = _user(tag, "a")
        other = _user(tag, "z")
        db.add_all([admin, other])
        await db.flush()
        member = User(username=f"t214u_{tag}", full_name=tag,
                      password_hash="x", role="user",
                      admin_id=admin.id)
        db.add(member)
        olt = _olt(tag, admin.id)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        zone = Zone(owner_id=admin.id, name=f"Zone {tag}")
        db.add(zone)
        await db.flush()
        splitter = Splitter(
            zone_id=zone.id if splitter_zone else None,
            olt_id=None if splitter_zone else olt.id,
            name=f"ODP {tag}", type="odp", ratio="1:8", capacity=8)
        db.add(splitter)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T214{tag}A", zone_id=zone.id,
                  splitter_id=splitter.id, splitter_port=1,
                  config_method=config_method)
        db.add(onu)
        await db.flush()
        ids = SimpleNamespace(
            admin=admin.id, member=member.id, other=other.id,
            olt=olt.id, zone=zone.id, splitter=splitter.id,
            onu=onu.id)
        await db.commit()
        return ids


async def _a214_cleanup(ids):
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            ActivityLog.onu_id == ids.onu))
        # Job cleanup ACS tidak membawa onu_id sejak putaran 236
        # C2 (id ONU asal di payload cleanup_onu_id): menghapus
        # per onu_id meninggalkan job itu dan delete Olt di bawah
        # menabrak FK jobs_olt_id_fkey (putaran 238).
        await db.execute(delete(Job).where(Job.olt_id == ids.olt))
        await db.commit()
    await _cleanup([ids.admin, ids.member, ids.other], [ids.olt],
                   [ids.zone], [ids.splitter])


def _actor(user_id, role, admin_id=None):
    return SimpleNamespace(id=user_id, role=role, admin_id=admin_id)


async def test_a214_user_boleh_antre_wan_mode_tr069_tetapi_tidak_aksi_lain():
    await _require_db()
    tag = _tag()
    ids = await _a214_fixture(tag)
    try:
        member = _actor(ids.member, "user", ids.admin)
        async with SessionLocal() as db:
            # Jalur internal onu-mode: User boleh mengantre
            # set-params wan_mode (hak ubah mode PRD 3.7 tidak
            # bergantung metode kirim).
            job_id = await tr069_service.enqueue_action(
                db, ids.onu, "set-params",
                {"section": "wan_mode",
                 "fields": {"onu_mode": "routing",
                            "wan_mode": "dhcp"}},
                member, allow_user_wan_mode=True)
            assert job_id
            await db.commit()
        async with SessionLocal() as db:
            # Tanpa penanda internal (jalur router TR-069) tetap
            # manager-only.
            with pytest.raises(ForbiddenError):
                await tr069_service.enqueue_action(
                    db, ids.onu, "set-params",
                    {"section": "wan_mode", "fields": {}}, member)
            await db.rollback()
        async with SessionLocal() as db:
            # Penanda tidak membuka section lain.
            with pytest.raises(ForbiddenError):
                await tr069_service.enqueue_action(
                    db, ids.onu, "set-params",
                    {"section": "ppp", "fields": {}}, member,
                    allow_user_wan_mode=True)
            await db.rollback()
        async with SessionLocal() as db:
            with pytest.raises(ForbiddenError):
                await tr069_service.enqueue_action(
                    db, ids.onu, "reboot", {}, member,
                    allow_user_wan_mode=True)
            await db.rollback()
    finally:
        await _a214_cleanup(ids)


async def test_a214_splitter_tanpa_zone_terlihat_pemilik_olt_saja():
    await _require_db()
    tag = _tag()
    ids = await _a214_fixture(tag, splitter_zone=False)
    try:
        admin = _actor(ids.admin, "admin")
        other = _actor(ids.other, "admin")
        async with SessionLocal() as db:
            row = await master_data_service.require_splitter(
                db, ids.splitter, admin)
            assert row.id == ids.splitter
            listed = (await master_data_service.list_splitters_page(
                db, admin, None, None))[0]
            assert ids.splitter in {s.id for s in listed}
            options = await onu_action_service.config_options(
                db, ids.onu, admin)
            assert ids.splitter in {
                s["id"] for s in options["splitters"]}
        async with SessionLocal() as db:
            with pytest.raises(NotFoundError):
                await master_data_service.require_splitter(
                    db, ids.splitter, other)
            listed_other = (await master_data_service.list_splitters_page(
                db, other, None, None))[0]
            assert ids.splitter not in {s.id for s in listed_other}
        # Simpan lokasi dengan splitter terpasang yang sama tidak
        # lagi 404 (bug asal: PUT lokasi selalu mengirim
        # splitter_id).
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu)
            await onu_service._update_info_onu(
                db, onu,
                OnuInfoBody(splitter_id=ids.splitter,
                            address="Jl. Uji 214"),
                admin)
            await db.commit()
            onu = await db.get(Onu, ids.onu)
            assert onu.address == "Jl. Uji 214"
            assert onu.splitter_id == ids.splitter
    finally:
        await _a214_cleanup(ids)


async def test_a214_prasyarat_keadaan_dijawab_409():
    await _require_db()
    tag = _tag()
    ids = await _a214_fixture(tag, config_method="omci")
    try:
        admin = _actor(ids.admin, "admin")
        async with SessionLocal() as db:
            # Aksi ACS pada ONU OMCI: keadaan, bukan isian.
            with pytest.raises(ConflictError, match="TR-069"):
                await tr069_service.enqueue_action(
                    db, ids.onu, "reboot", {"confirm": True}, admin)
            await db.rollback()
        async with SessionLocal() as db:
            # Nonaktif Admin yang masih memiliki OLT: keadaan.
            target = await db.get(User, ids.admin)
            with pytest.raises(ConflictError, match="OLT"):
                await user_service._check_deactivable(db, target, 1)
            await db.rollback()
    finally:
        await _a214_cleanup(ids)


async def test_a214_panel_tidak_menghidupkan_id_sesudah_detach(monkeypatch):
    await _require_db()
    tag = _tag()
    ids = await _a214_fixture(tag)
    try:
        admin = _actor(ids.admin, "admin")

        class _FakeClient:
            # Panel kini memverifikasi serial lewat klien
            # (serial_matches) sebelum menyimpan id.
            def serial_matches(self, serial, raw):
                return True

            def ip_matches(self, mgmt_ip, raw):
                return False

            async def get_device(self, device_id):
                return {"_id": device_id}

        async def _fake_client(db):
            return _FakeClient()

        async def _fake_verified(client, onu, mgmt_ip, **kw):
            # Detach commit di tengah resolusi NBI: metode
            # menjadi omci dan id dikosongkan, serial sama.
            async with SessionLocal() as other_db:
                row = await other_db.get(Onu, ids.onu)
                row.config_method = "omci"
                row.genieacs_device_id = None
                await other_db.commit()
            # raw harus truthy: cabang simpan id panel hanya
            # jalan bila device_id dan raw sama-sama ada.
            return "dev-214", {"InternetGatewayDevice": {}}

        monkeypatch.setattr(tr069_service, "_client", _fake_client)
        monkeypatch.setattr(tr069_service, "_verified_device",
                            _fake_verified)
        async with SessionLocal() as db:
            await tr069_service.onu_detail(db, ids.onu, admin)
        async with SessionLocal() as db:
            row = await db.get(Onu, ids.onu)
            assert row.genieacs_device_id is None
            assert row.config_method == "omci"
    finally:
        await _a214_cleanup(ids)


# --- B214-2..5: temuan auditor lapisan data -------------------------------

from datetime import UTC, datetime, timedelta

from app.drivers.types import OltInventory, OnuSnapshot
from app.models.vlan import Vlan
from app.services import sync_service, vlan_service


async def test_b214_hapus_vlan_balapan_fk_menjawab_409_bukan_500(monkeypatch):
    await _require_db()
    tag = _tag()
    ids = await _a214_fixture(tag)
    vlan_id = None
    try:
        async with SessionLocal() as db:
            vlan = Vlan(olt_id=None, vlan_id=3900 + int(tag, 16) % 100,
                        name=f"V{tag}")
            db.add(vlan)
            await db.flush()
            vlan_id = vlan.id
            onu = await db.get(Onu, ids.onu)
            onu.vlan_id = vlan.id
            await db.commit()

        async def _unused_noop(db, vlan, reason="delete"):
            return None

        # Balapan FK: rujukan lahir sesudah probe pemakaian;
        # commit delete menabrak FK dan handler wajib menjawab
        # 409 terbaca, bukan MissingGreenlet dari atribut yang
        # kedaluwarsa rollback.
        monkeypatch.setattr(vlan_service, "_ensure_unused",
                            _unused_noop)
        root = _actor(ids.admin, "superadmin")
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="still in use"):
                await vlan_service.delete_vlan(db, vlan_id, root)
            await db.rollback()
    finally:
        if vlan_id is not None:
            async with SessionLocal() as db:
                onu = await db.get(Onu, ids.onu)
                if onu is not None:
                    onu.vlan_id = None
                await db.execute(delete(Vlan).where(Vlan.id == vlan_id))
                await db.commit()
        await _a214_cleanup(ids)


async def test_b214_persist_derive_tidak_menimpa_writeback_job():
    await _require_db()
    tag = _tag()
    ids = await _a214_fixture(tag)
    try:
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu)
            onu.wan_mode = "dhcp"
            onu.pppoe_username = "baru@x"
            db.add(Job(job_type="tr069_set_params", olt_id=ids.olt,
                       onu_id=ids.onu, status="success",
                       run_after=datetime.now(UTC),
                       finished_at=datetime.now(UTC)))
            await db.commit()
        fetched_at = datetime.now(UTC) - timedelta(minutes=5)
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu)
            await onu_service._persist_derived_wan(db, onu, {
                "wan_mode": "pppoe", "pppoe_username": "lama@x",
                "pppoe_password": "lama", "_fetched_at": fetched_at})
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu)
            assert onu.wan_mode == "dhcp"
            assert onu.pppoe_username == "baru@x"
    finally:
        await _a214_cleanup(ids)


async def test_b214_adopsi_snapshot_basi_tidak_menimpa_tulis_selesai():
    await _require_db()
    tag = _tag()
    ids = await _a214_fixture(tag)
    try:
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu)
            onu.wan_mode = "dhcp"
            onu.pppoe_username = "baru@x"
            onu.config_state = "success"
            onu.last_sync_at = datetime.now(UTC)
            await db.commit()
        serial = f"T214{tag}A"

        class _FakeDriver:
            async def fetch_inventory(self):
                # Job tulis selesai DI TENGAH fetch: write-back-nya
                # sudah commit sebelum snapshot diterapkan.
                async with SessionLocal() as other:
                    other.add(Job(
                        job_type="onu_mode", olt_id=ids.olt,
                        onu_id=ids.onu, status="success",
                        run_after=datetime.now(UTC),
                        finished_at=datetime.now(UTC)))
                    await other.commit()
                return OltInventory(
                    onus=[OnuSnapshot(
                        slot=1, port=1, onu_id=1,
                        serial_number=serial, status="online",
                        pppoe_username="lama@x",
                        pppoe_password="lama", mng_read=True,
                        management_ips=[])],
                    vlan_ids=[], state_total=1, state_unresolved=0)

        async with SessionLocal() as db:
            olt = await db.get(Olt, ids.olt)
            await sync_service._adopt_inventory(
                db, olt, _FakeDriver(), datetime.now(UTC))
            await db.commit()
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu)
            assert onu.wan_mode == "dhcp"
            assert onu.pppoe_username == "baru@x"
    finally:
        await _a214_cleanup(ids)


class _FakeAcsClient:
    def __init__(self, devices):
        self.devices = devices
        self.deleted = []

    def serial_matches(self, serial, raw):
        return raw.get("_serial") == serial

    def ip_matches(self, ip, raw):
        return bool(ip) and raw.get("_ip") == ip

    def pppoe_matches(self, username, raw):
        return bool(username) and raw.get("_pppoe") == username

    async def find_device_id(self, serial, ip, **kw):
        return self.devices.get("_found")

    async def get_device(self, device_id, **kw):
        return self.devices.get(device_id)

    async def delete_device(self, device_id):
        self.deleted.append(device_id)
        self.devices.pop(device_id, None)


async def test_b214_id_tersimpan_cocok_ip_saja_dinilai_ambiguitas():
    await _require_db()
    tag = _tag()
    ids = await _a214_fixture(tag)
    try:
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu)
            onu.genieacs_device_id = "dev-basi"
            onu.ip_address = "10.0.0.10"
            await db.commit()
            raw = {"_serial": "SERIAL-LAIN", "_ip": "10.0.0.10"}
            # Pencarian penuh ambigu (dua device ber-host sama):
            # id tersimpan tidak boleh dipercaya hanya dari IP.
            client = _FakeAcsClient({"dev-basi": raw, "_found": None})
            found_id, found_raw = await tr069_service._verified_device(
                client, onu, "10.0.0.10")
            assert found_id is None and found_raw is None
            # Pencarian menunjuk device yang sama: sah dipercaya.
            client2 = _FakeAcsClient({"dev-basi": raw,
                                      "_found": "dev-basi"})
            found_id, found_raw = await tr069_service._verified_device(
                client2, onu, "10.0.0.10")
            assert found_id == "dev-basi"
    finally:
        await _a214_cleanup(ids)


async def test_b214_penantian_push_menolak_device_basi_ip_sama():
    stale = {"_serial": "LAIN", "_ip": "10.0.0.10",
             "_lastInform": "2020-01-01T00:00:00.000Z"}
    fresh = {"_serial": "T214FRESH", "_ip": "10.0.0.10",
             "_lastInform": datetime.now(UTC).isoformat()}

    class _SeqClient(_FakeAcsClient):
        def __init__(self):
            super().__init__({"dev-basi": stale, "dev-baru": fresh})
            self.calls = 0

        async def find_device_id(self, serial, ip, **kw):
            self.calls += 1
            return "dev-basi" if self.calls == 1 else "dev-baru"

    client = _SeqClient()
    found = await tr069_service._await_registration(
        client, "T214FRESH", "10.0.0.10")
    assert found == "dev-baru"


async def test_b214_pembersihan_device_yatim_sesudah_onu_dihapus(monkeypatch):
    await _require_db()
    tag = _tag()
    ids = await _a214_fixture(tag)
    try:
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids.onu)
            onu.genieacs_device_id = "dev-yatim"
            onu.deleted_at = datetime.now(UTC)
            await db.commit()
            await tr069_service.enqueue_device_cleanup(
                db, olt_id=ids.olt, onu_id=ids.onu,
                device_id="dev-yatim", created_by=ids.admin)
            await db.commit()
            # Job cleanup tidak lagi membawa onu_id (putaran 236
            # C2): id ONU asal ada di payload cleanup_onu_id.
            job = await db.scalar(select(Job).where(
                Job.olt_id == ids.olt,
                Job.job_type == "tr069_delete_device"))
            assert job is not None
            assert job.onu_id is None
            assert job.payload["cleanup_device_id"] == "dev-yatim"
            assert job.payload["cleanup_onu_id"] == ids.onu
        client = _FakeAcsClient({"dev-yatim": {"_id": "dev-yatim"}})

        async def _fake_client(db):
            return client

        monkeypatch.setattr(tr069_service, "_client", _fake_client)
        async with SessionLocal() as db:
            job = await db.scalar(select(Job).where(
                Job.olt_id == ids.olt,
                Job.job_type == "tr069_delete_device"))
            out = await tr069_service.run_acs_action(db, job)
            await db.commit()
            assert "deleted" in out["message"]
        assert client.deleted == ["dev-yatim"]
    finally:
        await _a214_cleanup(ids)
