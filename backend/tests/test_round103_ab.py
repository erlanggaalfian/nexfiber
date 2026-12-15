"""Putaran 103 (A API + B lapisan data).

A1 Log aktivitas is not boleh meledakkan jalur yang diauditnya:
   entity_id kolom String(50) sedangkan username login sah sampai
   64 characters, jadi percobaan login user tak dikenal berusername
   51-64 characters meledak StringDataRightTruncation 500, not 401.
   IP "-" (request tanpa client) lolos mentah ke kolom INET dan
   meledak galat sintaks inet yang sama. Titik simpan tunggal
   log_activity kini membatasi entity_id ke lebar kolom dan hanya
   meneruskan IP yang benar-benar terparse; username utuh tetap
   tersimpan di after.username.
A2 Alasan hapus ONU: tiga gerbang service (validasi enqueue,
   pra-cek bulk, worker delete_onu) melakukan `reason not in
   DELETE_REASONS` tanpa cek tipe, jadi reason berbentuk list/dict
   dari pemanggil non-router or payload tersimpan meledak
   TypeError unhashable (500/gagal job misterius), not 422.
   onu_action_service sudah menjaga ini di pintunya dengan
   komentar yang mengakui persis bahaya itu; kini satu helper
   bersama _validate_delete_reason dipakai ketiga gerbang.
A3 Teks VLAN bertanda tanya lolos API lalu job push gagal
   permanen di driver. Gerbang create/update/push ulang VLAN
   OLT kini memakai validate_cli_text yang sama dengan
   pembangun perintah (cermin gerbang nama/deskripsi ONU);
   VLAN global tanpa push is not dibatasi.
A4 SSID dan password WPA jalur OMCI menerima byte kontrol
   non-whitespace (\x03, \x07, \x1b, \x7f) yang lolos builder
   lalu is rejected transport after sesi CLI dibuka. Kedua
   validator kini menolak characters kontrol eksplisit, paritas
   validator SSID TR-069.
A5 Aksi onu-mode TR-069 membuang pilihan akses jarak jauh WAN
   diam diam sambil menjawab sukses. Perubahan pilihan kini
   is rejected 422 jujur yang mengarahkan ke kartu Security (jalur
   per-vendor yang benar); pilihan sama dengan keadaan sekarang
   tetap lolos sebagai no-op formulir.
A6 Kredensial PPPoE authorize diterima tanpa bentuk yang
   dituntut penerapan Mode ONU, dan pasangan bridging+wan_mode
   layanan tersimpan bertentangan. Satu definisi bentuk
   kredensial di core.pppoe dipakai gerbang authorize,
   penerapan OMCI, dan validasi wan_mode TR-069; bridging
   dengan wan_mode dhcp/static/pppoe is rejected 422.
B1 Transfer master OLT mencuri of splitter bersama dan preset
   hasil transfer bisa menunjuk of splitter di zone lama.
   Splitter global yang dirujuk ONU OLT lain, preset tidak
   berpindah, or of splitter anak di luar semesta kini
   digandakan/dipakai ulang for pemilik baru dan hanya
   tautan OLT yang ditransfer dialihkan; of splitter tidak
   bersama mengikuti remap zone. Keputusan of splitter preset
   satu helper murni _preset_splitter_after_transfer, dan
   daftar ONU detail of splitter disaring scope pemilik OLT-nya
   supaya tautan lintas tenant sisa is not membocorkan
   serial/nama pelanggan.
B2 Adopsi inventaris CLI menulis transisi status down tanpa
   efek transisi: Rx basi tetap tampil, last_down_at menunjuk
   kejadian lama, dan sinkron berikutnya is not pernah menulis
   kejadian itu. Satu helper apply_status_transition kini
   dipakai sinkron status, penanda absent, adopsi, eviksi
   posisi, dan penanda offline ACS.
B3 Pencocokan device ACS berbasis IP menimpa device lain yang
   berbagi Management IP sewaan. Peta IP-serial kini hanya
   contains IP tak ambigu (_ip_serial_map), semantik sama dengan
   penjaga ambiguitas kunci ONU dan find_device_id.
B4 Push speed profile yang balapan dengan edit menandai kbps
   baru sebagai sudah ter-push padahal device berisi kbps
   lama. Push kini membaca ulang baris terkunci after CLI
   dan menolak menandai bila Value device berubah; jalur
   update/hapus mengunci baris sejak baca.
B5 LIVE dan sampel traffic membaca counter posisi tanpa
   verifikasi serial: after pertukaran/pindah fisik yang
   belum teradopsi metadata, traffic ONU lain dijawab sebagai
   traffic ONU ini. Kedua bacaan kini memverifikasi serial
   device on posisi (cermin sampler histori putaran 66)
   dan gagal jujur on mismatch/tidak terbaca.
Paku tiga bug 2026-12-02: status perhatian Value enum sah,
   rx_power_dbm angka, interval date_bin timedelta.
"""
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.zone import Zone
from app.models.user import User
from app.repositories import activity_log_repo
from app.services import auth_service, graph_data_service, olt_service, onu_service


class _FakeDb:
    """Sesi palsu penangkap baris log: cukup add+flush."""

    def __init__(self):
        self.added = []

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


# --- A1: log aktivitas tidak meledakkan jalur yang diaudit --------------------


async def test_log_activity_entity_id_dibatasi_lebar_kolom():
    db = _FakeDb()
    await activity_log_repo.log_activity(
        db, action="user.login", entity_type="user", success=False,
        entity_id="u" * 64, ip_address="203.0.113.7")
    row = db.added[0]
    assert len(row.entity_id) <= 50
    assert row.ip_address == "203.0.113.7"


async def test_log_activity_ip_tidak_sah_jadi_none():
    for ip in ("-", "", "bukan-ip", "999.1.1.1", None):
        db = _FakeDb()
        await activity_log_repo.log_activity(
            db, action="user.login", entity_type="user", success=False,
            entity_id="admin", ip_address=ip)
        assert db.added[0].ip_address is None, ip


async def test_log_activity_ip_ipv6_dan_ipv4_diteruskan():
    db = _FakeDb()
    await activity_log_repo.log_activity(
        db, action="user.login", entity_type="user", success=True,
        entity_id="7", ip_address="2001:db8::1")
    assert db.added[0].ip_address == "2001:db8::1"


async def test_log_login_username_panjang_tanpa_client():
    # Skenario persis pemicunya: username tak dikenal 64 karakter
    # (sah menurut skema login) dan request tanpa client (ip "-").
    username = "u" * 64
    db = _FakeDb()
    await auth_service._log_login(
        db, username=username, user=None, success=False, ip="-")
    row = db.added[0]
    assert len(row.entity_id) <= 50
    assert row.ip_address is None
    # Username utuh tidak hilang: tetap tercatat di after.
    assert row.after == {"username": username}


# --- A2: alasan hapus ONU satu helper, tipe dicek dulu ------------------------


def _onu_stub():
    return SimpleNamespace(id=1, olt_id=1, vlan_id=None,
                           serial_number="HWTC00000001")


async def test_delete_reason_list_422_bukan_typeerror():
    with pytest.raises(ValidationAppError):
        await onu_service._validate_job_payload(
            None, _onu_stub(), "delete_onu", {"reason": ["x"]})


async def test_delete_reason_dict_dan_angka_422():
    for reason in ({"a": 1}, 123, 1.5, True):
        with pytest.raises(ValidationAppError):
            await onu_service._validate_job_payload(
                None, _onu_stub(), "delete_onu", {"reason": reason})


async def test_delete_reason_sah_tetap_lolos():
    for payload in ({}, {"reason": None}, {"reason": "duplikat"},
                    {"reason": "other", "details": "rincian"},
                    {"reason": "perangkat_rusak", "details": "x" * 500}):
        await onu_service._validate_job_payload(
            None, _onu_stub(), "delete_onu", payload)


async def test_delete_reason_other_tanpa_rincian_dan_rincian_panjang():
    with pytest.raises(ValidationAppError):
        await onu_service._validate_job_payload(
            None, _onu_stub(), "delete_onu", {"reason": "other"})
    with pytest.raises(ValidationAppError):
        await onu_service._validate_job_payload(
            None, _onu_stub(), "delete_onu",
            {"reason": "duplikat", "details": "x" * 501})
    with pytest.raises(ValidationAppError):
        await onu_service._validate_job_payload(
            None, _onu_stub(), "delete_onu",
            {"reason": "duplikat", "details": 123})


def test_validate_delete_reason_helper_bersama():
    reason, details = onu_service._validate_delete_reason(
        {"reason": "other", "details": "sebab"})
    assert (reason, details) == ("other", "sebab")
    assert onu_service._validate_delete_reason({}) == (None, None)
    with pytest.raises(ValidationAppError):
        onu_service._validate_delete_reason({"reason": ["x"]})


async def test_worker_delete_onu_reason_list_422(monkeypatch):
    monkeypatch.setattr(
        "app.services.onu_service.settings.allow_write_commands", True)

    class _Db:
        async def get(self, _model, _pk):
            return SimpleNamespace(deleted_at=None)

        async def execute(self, _stmt):
            # Cek idempoten deleted_at saja (putaran 594).
            return SimpleNamespace(first=lambda: (None,))

    job = SimpleNamespace(onu_id=1, payload={"reason": ["x"]})
    with pytest.raises(ValidationAppError):
        await onu_service.delete_onu(_Db(), job, None)


# --- B1: splitter preset sesudah transfer master OLT --------------------------


def _splitter_after(**kw):
    from app.services.olt_service import _preset_splitter_after_transfer

    base = dict(splitter_id=5, splitter_row=(None, 10), olt_id=1,
                remapped_ids=set(), zone_remap={}, preset_zone_id=10)
    base.update(kw)
    return _preset_splitter_after_transfer(**base)


def test_preset_splitter_zone_pindah_diperahankan():
    # Zone berpindah pemilik dengan id sama (remap identitas).
    assert _splitter_after(zone_remap={10: 10}) == 5


def test_preset_splitter_zone_clone_dilepas():
    # Zone tergandakan ke id baru dan splitter tidak ikut remap:
    # mempertahankannya membuat preset menunjuk splitter zone lama.
    assert _splitter_after(zone_remap={10: 99}) is None


def test_preset_splitter_ikut_remap_diperahankan():
    # Splitter terikat OLT ini: zone-nya ikut remap ke clone.
    assert _splitter_after(splitter_row=(1, 10), remapped_ids={5},
                           zone_remap={10: 99}) == 5


def test_preset_splitter_olt_lain_dan_hilang_dilepas():
    assert _splitter_after(splitter_row=(2, 10)) is None
    assert _splitter_after(splitter_row=None) is None
    assert _splitter_after(splitter_id=None, splitter_row=None) is None


def test_preset_tanpa_zone_splitter_harus_terlihat_pemilik_baru():
    # Zone splitter tidak ikut transfer sama sekali: splitter
    # tidak terlihat pemilik baru, lepas.
    assert _splitter_after(preset_zone_id=None, zone_remap={}) is None
    # Zone splitter berpindah pemilik (remap identitas): terlihat.
    assert _splitter_after(preset_zone_id=None,
                           zone_remap={10: 10}) == 5
    # Splitter ikut remap zone: terlihat di zone hasil remap.
    assert _splitter_after(preset_zone_id=None, splitter_row=(1, 10),
                           remapped_ids={5}, zone_remap={10: 99}) == 5


def test_preset_splitter_tanpa_zone_diperahankan():
    assert _splitter_after(splitter_row=(None, None),
                           preset_zone_id=None) == 5


async def _require_db() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag() -> str:
    return uuid.uuid4().hex[:8]


async def _seed_olt(db, tag: str, owner_id: int, suffix: str = ""):
    olt = Olt(name=f"r103{tag}{suffix}", host="192.0.2.103", vendor="zte",
              model="C320", cli_username="x", cli_password_enc=b"x",
              snmp_community_enc=b"x", owner_id=owner_id,
              pon_port_count=16,
              cli_port=20000 + uuid.uuid4().int % 40000)
    db.add(olt)
    await db.flush()
    pon = PonPort(olt_id=olt.id, slot=1, port=1)
    db.add(pon)
    await db.flush()
    return olt, pon


async def _seed_transfer(tag: str, *, zone_shared: bool,
                         splitter_shared: bool = False):
    """Satu OLT berpindah pemilik; preset menunjuk splitter
    ber-olt_id NULL di zone preset yang is not terikat ONU mana pun."""
    async with SessionLocal() as db:
        old = User(username=f"r103o_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        new = User(username=f"r103n_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add_all([old, new])
        await db.flush()
        olt_a, pon_a = await _seed_olt(db, tag, old.id, "a")
        olt_ids = [olt_a.id]
        pon_ids = [pon_a.id]
        if zone_shared:
            olt_b, pon_b = await _seed_olt(db, tag, old.id, "b")
            olt_ids.append(olt_b.id)
            pon_ids.append(pon_b.id)
        otype = OnuType(name=f"r103t_{tag}")
        db.add(otype)
        await db.flush()
        z1 = Zone(owner_id=old.id, name=f"Z1{tag}")
        db.add(z1)
        await db.flush()
        s1 = Splitter(olt_id=None, zone_id=z1.id, name=f"S1{tag}",
                      type="odp")
        db.add(s1)
        await db.flush()
        p1 = OnuPreset(owner_id=old.id, name=f"P1{tag}",
                       onu_type_id=otype.id, zone_id=z1.id,
                       splitter_id=s1.id)
        db.add(p1)
        await db.flush()
        a1 = Onu(olt_id=olt_a.id, pon_port_id=pon_a.id, onu_index=1,
                 serial_number=f"R103{tag}A1", status="online",
                 config_state="success", zone_id=z1.id, preset_id=p1.id)
        db.add(a1)
        b1_id = None
        if zone_shared:
            b1 = Onu(olt_id=olt_b.id, pon_port_id=pon_b.id, onu_index=1,
                     serial_number=f"R103{tag}B1", status="online",
                     config_state="success", zone_id=z1.id,
                     splitter_id=s1.id if splitter_shared else None,
                     splitter_port=2 if splitter_shared else None)
            db.add(b1)
            await db.flush()
            b1_id = b1.id
        if splitter_shared:
            a1.splitter_id = s1.id
            a1.splitter_port = 1
        await db.flush()
        await db.commit()
        keep = SimpleNamespace(
            old=old.id, new=new.id, olt_a=olt_a.id, z1=z1.id, s1=s1.id,
            p1=p1.id, a1=a1.id, b1=b1_id, tag=tag,
            user_ids=[old.id, new.id],
            olt_ids=olt_ids, pon_ids=pon_ids, type_ids=[otype.id])
    return keep


async def _cleanup_transfer(keep) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(Onu).where(
            Onu.olt_id.in_(keep.olt_ids or [0])))
        await db.execute(delete(OnuPreset).where(
            OnuPreset.owner_id.in_(keep.user_ids or [0])))
        await db.execute(delete(Splitter).where(
            Splitter.zone_id.in_(
                select(Zone.id).where(
                    Zone.owner_id.in_(keep.user_ids or [0])))))
        await db.execute(delete(Zone).where(
            Zone.owner_id.in_(keep.user_ids or [0])))
        await db.execute(delete(PonPort).where(
            PonPort.olt_id.in_(keep.olt_ids or [0])))
        await db.execute(delete(Olt).where(
            Olt.id.in_(keep.olt_ids or [0])))
        await db.execute(delete(OnuType).where(
            OnuType.id.in_(keep.type_ids or [0])))
        await db.execute(delete(User).where(
            User.id.in_(keep.user_ids or [0])))
        await db.commit()


@pytest.mark.asyncio
async def test_transfer_preset_splitter_zone_pindah_db():
    await _require_db()
    keep = await _seed_transfer(_tag(), zone_shared=False)
    try:
        async with SessionLocal() as db:
            out = await olt_service._transfer_masters(
                db, keep.olt_a, keep.old, keep.new)
            await db.commit()
        async with SessionLocal() as db:
            preset = await db.get(OnuPreset, keep.p1)
            splitter = await db.get(Splitter, keep.s1)
            zone = await db.get(Zone, keep.z1)
            # Zone berpindah pemilik (bukan tergandakan oleh
            # splitter presetnya sendiri) dan preset tetap
            # menunjuk splitter yang sama di zone yang sama.
            assert out["zones_moved"] == 1
            assert out["zones_cloned"] == 0
            assert zone.owner_id == keep.new
            assert preset.owner_id == keep.new
            assert preset.splitter_id == keep.s1
            assert preset.zone_id == splitter.zone_id == keep.z1
    finally:
        await _cleanup_transfer(keep)


@pytest.mark.asyncio
async def test_transfer_preset_splitter_zone_clone_db():
    await _require_db()
    keep = await _seed_transfer(_tag(), zone_shared=True)
    try:
        async with SessionLocal() as db:
            out = await olt_service._transfer_masters(
                db, keep.olt_a, keep.old, keep.new)
            await db.commit()
        async with SessionLocal() as db:
            preset = await db.get(OnuPreset, keep.p1)
            splitter = await db.get(Splitter, keep.s1)
            # Zone tergandakan karena ONU OLT lain di zone itu,
            # tetapi splitter hanya terikat preset yang berpindah:
            # splitter mengikuti remap ke zone salinan, jadi preset
            # hasil transfer tetap konsisten menunjuknya. Bentuk
            # lama meninggalkan splitter di zone lama dan preset
            # menunjuk splitter zone lain.
            assert out["zones_cloned"] == 1
            assert preset.owner_id == keep.new
            assert preset.zone_id is not None
            assert preset.zone_id != keep.z1
            assert splitter.zone_id == preset.zone_id
            assert preset.splitter_id == keep.s1
    finally:
        await _cleanup_transfer(keep)


@pytest.mark.asyncio
async def test_transfer_splitter_global_bersama_digandakan_db():
    """Splitter global used by an ONU dua OLT satu pemilik: transfer
    satu OLT is not boleh mencuri splitter-nya (pemilik lama
    kehilangan master dan pemilik baru melihat ONU tenant lain
    di detail splitter). Splitter digandakan for pemilik baru
    dan only tautan OLT yang ditransfer yang dialihkan."""
    await _require_db()
    keep = await _seed_transfer(_tag(), zone_shared=True,
                                splitter_shared=True)
    try:
        async with SessionLocal() as db:
            # Jalur produksi menerapkan owner_id OLT dulu baru
            # _transfer_masters; scope detail splitter menyaring
            # lewat Olt.owner_id, jadi cerminkan urutan itu.
            olt_a = await db.get(Olt, keep.olt_a)
            olt_a.owner_id = keep.new
            await db.flush()
            await olt_service._transfer_masters(
                db, keep.olt_a, keep.old, keep.new)
            await db.commit()
        async with SessionLocal() as db:
            from app.services import master_data_service

            a1 = await db.get(Onu, keep.a1)
            b1 = await db.get(Onu, keep.b1)
            original = await db.get(Splitter, keep.s1)
            preset = await db.get(OnuPreset, keep.p1)
            # Splitter asli tetap milik pemilik lama, ONU OLT lain
            # tetap menunjuknya.
            assert original.zone_id == keep.z1
            assert b1.splitter_id == keep.s1
            # ONU OLT yang ditransfer menunjuk salinan di zone
            # pemilik baru, preset ikut menunjuk salinan itu.
            assert a1.splitter_id is not None
            assert a1.splitter_id != keep.s1
            clone = await db.get(Splitter, a1.splitter_id)
            clone_zone = await db.get(Zone, clone.zone_id)
            assert clone_zone.owner_id == keep.new
            assert a1.zone_id == clone.zone_id
            assert preset.splitter_id == clone.id
            assert preset.zone_id == clone.zone_id
            # Detail splitter tidak membocorkan ONU tenant lain.
            new_user = await db.get(User, keep.new)
            old_user = await db.get(User, keep.old)
            detail_new = await master_data_service.get_splitter(
                db, clone.id, new_user)
            assert [o.serial_number for o in detail_new.onus] == [
                a1.serial_number]
            detail_old = await master_data_service.get_splitter(
                db, keep.s1, old_user)
            assert [o.serial_number for o in detail_old.onus] == [
                b1.serial_number]
    finally:
        await _cleanup_transfer(keep)


# --- B1 lanjutan: keputusan splitter hasil clone ------------------------------


def test_preset_splitter_hasil_clone_dipakai():
    # Splitter bersama digandakan: preset menunjuk salinannya
    # selama zone salinan sama dengan zone preset hasil remap.
    assert _splitter_after(
        zone_remap={10: 99}, splitter_targets={5: (77, 99)}) == 77
    # Salinan di zone lain dari zone preset: tidak konsisten, lepas.
    assert _splitter_after(
        zone_remap={10: 99}, splitter_targets={5: (77, 55)}) is None
    # Preset tanpa zone: salinan terlihat pemilik baru, pakai.
    assert _splitter_after(
        preset_zone_id=None, splitter_targets={5: (77, 99)}) == 77


async def test_splitter_onus_tersaring_scope_pemilik():
    from app.core.rbac import scope_olt_ids
    from app.repositories import master_data_repo

    captured = {}

    async def fake_execute(stmt):
        captured["sql"] = str(stmt.compile())
        return iter(())

    db = SimpleNamespace(execute=fake_execute)
    # Putaran 112: scope-nya scope_olt_ids (pemilik ATAU akses
    # bersama), bukan Olt.owner_id saja, supaya ONU sah pada OLT
    # bersama tampil di detail splitter seperti di daftar ONU.
    admin = SimpleNamespace(id=9, role="admin", admin_id=None)
    await master_data_repo.get_splitter_detail(
        db, 5, 9, scope_olt_ids(admin))
    assert "olts.owner_id" in captured["sql"]
    assert "olt_access" in captured["sql"]
    await master_data_repo.get_splitter_detail(db, 5, None, None)
    assert "olts.owner_id" not in captured["sql"]


# --- B2: transisi status adopsi menulis efek transisi -------------------------


def _onu_transition_stub(status="online"):
    return SimpleNamespace(
        id=42, status=status, rx_power_dbm=-22.0, tx_power_dbm=2.0,
        olt_rx_power_dbm=-25.0, temperature_c=40.0, voltage_v=3.3,
        bias_current_ma=10.0, last_down_at=None, last_down_reason=None,
        last_seen_at=None)


def test_transisi_online_ke_los_menulis_kejadian_down():
    from app.services.sync_service import apply_status_transition

    db = _FakeDb()
    onu = _onu_transition_stub()
    now = datetime.now(UTC)
    assert apply_status_transition(db, onu, "los", now) is True
    assert onu.status == "los"
    assert onu.rx_power_dbm is None
    assert onu.tx_power_dbm is None
    assert onu.last_down_at == now
    assert onu.last_down_reason == "los"
    assert len(db.added) == 1
    history = db.added[0]
    assert history.source == "status_change"
    assert history.status == "los"
    # History menyimpan angka terakhir sebelum dikosongkan.
    assert history.rx_power_dbm == -22.0


def test_transisi_down_ke_down_tidak_menulis_ulang_last_down():
    from app.services.sync_service import apply_status_transition

    db = _FakeDb()
    onu = _onu_transition_stub(status="los")
    first = datetime.now(UTC)
    onu.last_down_at = first
    onu.last_down_reason = "los"
    onu.rx_power_dbm = None
    assert apply_status_transition(db, onu, "offline",
                                   datetime.now(UTC)) is True
    assert onu.last_down_at == first
    assert onu.last_down_reason == "los"
    assert len(db.added) == 1


def test_transisi_tanpa_perubahan_tidak_menulis_riwayat():
    from app.services.sync_service import apply_status_transition

    db = _FakeDb()
    onu = _onu_transition_stub()
    assert apply_status_transition(db, onu, "online",
                                   datetime.now(UTC)) is False
    assert db.added == []
    assert onu.rx_power_dbm == -22.0
    # Sudah down dan tetap down yang sama: optik sisa tetap
    # dikosongkan (paritas penanda offline ACS), tanpa history.
    onu2 = _onu_transition_stub(status="offline")
    assert apply_status_transition(db, onu2, "offline",
                                   datetime.now(UTC)) is False
    assert onu2.rx_power_dbm is None
    assert db.added == []


def test_transisi_kembali_online_menulis_last_seen():
    from app.services.sync_service import apply_status_transition

    db = _FakeDb()
    onu = _onu_transition_stub(status="los")
    onu.rx_power_dbm = None
    now = datetime.now(UTC)
    assert apply_status_transition(db, onu, "online", now) is True
    assert onu.last_seen_at == now
    assert len(db.added) == 1


@pytest.mark.asyncio
async def test_adopsi_status_los_mengosongkan_optik_db():
    """Rekonsiliasi penuh CLI yang pertama melihat LOS is not boleh
    meninggalkan Rx basi: efek transisi yang sama dengan sinkron
    status-minute time limit must be tertulis, kalau is not sinkron berikutnya
    melihat status sudah sama dan kejadian down hilang permanen."""
    await _require_db()
    from app.drivers.types import OltInventory, OnuSnapshot
    from app.models.onu import OnuSignalHistory
    from app.services import sync_service

    tag = _tag()
    user_ids: list[int] = []
    olt_ids: list[int] = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"r103s_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            user_ids = [user.id]
            olt, pon = await _seed_olt(db, tag, user.id, "s")
            olt_ids = [olt.id]
            serial = f"R103{tag}S1"
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=serial, status="online",
                      config_state="success", rx_power_dbm=-22.0,
                      tx_power_dbm=2.0, olt_rx_power_dbm=-25.0)
            db.add(onu)
            await db.flush()
            await db.commit()
            keep = SimpleNamespace(olt=olt.id, onu=onu.id, serial=serial)

        class _Driver:
            async def fetch_inventory(self):
                return OltInventory(
                    onus=[OnuSnapshot(slot=1, port=1, onu_id=1,
                                      serial_number=keep.serial,
                                      status="los")],
                    vlan_ids=[], state_total=1, state_unresolved=0)

        async with SessionLocal() as db:
            olt = await db.get(Olt, keep.olt)
            await sync_service._adopt_inventory(
                db, olt, _Driver(), datetime.now(UTC))
            await db.commit()
        async with SessionLocal() as db:
            onu = await db.get(Onu, keep.onu)
            history = (await db.execute(
                select(OnuSignalHistory).where(
                    OnuSignalHistory.onu_id == keep.onu,
                    OnuSignalHistory.source == "status_change")
            )).scalars().all()
            assert onu.status == "los"
            assert onu.rx_power_dbm is None
            assert onu.tx_power_dbm is None
            assert onu.olt_rx_power_dbm is None
            assert onu.last_down_at is not None
            assert onu.last_down_reason == "los"
            assert len(history) == 1
            assert history[0].status == "los"
            assert float(history[0].rx_power_dbm) == -22.0
    finally:
        async with SessionLocal() as db:
            onu_ids = (await db.execute(
                select(Onu.id).where(
                    Onu.olt_id.in_(olt_ids or [0])))).scalars().all()
            if onu_ids:
                await db.execute(delete(OnuSignalHistory).where(
                    OnuSignalHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(Onu).where(
                Onu.olt_id.in_(olt_ids or [0])))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(olt_ids or [0])))
            await db.execute(delete(Olt).where(
                Olt.id.in_(olt_ids or [0])))
            await db.execute(delete(User).where(
                User.id.in_(user_ids or [0])))
            await db.commit()


# --- B3: IP manajemen ambigu tidak mengatribusi device ACS --------------------


def _acs_device(serial: str, cr_url: str) -> dict:
    return {
        "_id": f"dev-{serial}",
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": {"_value": serial}},
            "ManagementServer": {
                "ConnectionRequestURL": {"_value": cr_url}},
        },
    }


def test_ip_serial_map_ip_ambigu_dibuang():
    from app.services.tr069_service import _ip_serial_map

    devices = [
        _acs_device("AAAA1111", "http://10.0.0.5:7547/"),
        _acs_device("BBBB2222", "http://10.0.0.5:7547/"),
        _acs_device("CCCC3333", "http://10.0.0.6:7547/"),
    ]
    result = _ip_serial_map(devices)
    # IP diperebutkan dua device: tidak boleh memilih yang
    # terakhir (device pelanggan lama bisa menimpa yang baru).
    assert "10.0.0.5" not in result
    assert result == {"10.0.0.6": "CCCC3333"}


def test_ip_serial_map_device_sama_tidak_ambigu():
    from app.services.tr069_service import _ip_serial_map

    devices = [
        _acs_device("AAAA1111", "http://10.0.0.5:7547/"),
        _acs_device("AAAA1111", "http://10.0.0.5:7547/"),
    ]
    assert _ip_serial_map(devices) == {"10.0.0.5": "AAAA1111"}


# --- B4: push speed profile balapan dengan edit -------------------------------


class _PushDb:
    def __init__(self, profile):
        self.profile = profile
        self.committed = False

    async def get(self, _model, _pk, **_kw):
        return self.profile

    async def execute(self, _stmt):
        # Bacaan kolom profil awal push (putaran 595).
        profile = self.profile
        return SimpleNamespace(first=lambda: profile)

    async def scalar(self, _stmt):
        return self.profile

    def add(self, _obj):
        pass

    async def flush(self):
        pass

    async def commit(self):
        self.committed = True

    async def rollback(self):
        pass


def _push_profile():
    return SimpleNamespace(
        id=7, name="10Mbps", direction="download", speed_kbps=10000,
        olt_id=1, is_active=True, device_profile_id=None)


def _push_job():
    return SimpleNamespace(id=99, olt_id=1, created_by=1,
                           payload={"speed_profile_id": 7})


class _PushDriver:
    def __init__(self, profile, *, mutate: bool):
        self.profile = profile
        self.mutate = mutate

    async def create_traffic_profile(self, name, direction, kbps):
        if self.mutate:
            # Edit operator commit di tengah CLI: kbps DB berubah
            # dan penanda ter-push dikosongkan edit itu.
            self.profile.speed_kbps = 20000
            self.profile.device_profile_id = None
        return SimpleNamespace(success=True, raw_command="cmd",
                               raw_output="ok")


async def _noop_log(*_args, **_kwargs):
    return None


async def test_push_profile_berubah_di_tengah_cli_tidak_ditandai(monkeypatch):
    from app.core.exceptions import ConflictError
    from app.services import speed_profile_service

    monkeypatch.setattr(
        "app.services.onu_service.settings.allow_write_commands",
        True)
    monkeypatch.setattr(speed_profile_service, "log_activity", _noop_log)
    profile = _push_profile()
    with pytest.raises(ConflictError):
        await speed_profile_service.push_to_olt(
            _PushDb(profile), _push_job(), _PushDriver(profile, mutate=True))
    # kbps baru tidak boleh ditandai sudah ter-push: device
    # berisi profile kbps lama.
    assert profile.device_profile_id is None


async def test_push_profile_tanpa_perubahan_ditandai(monkeypatch):
    from app.services import speed_profile_service

    monkeypatch.setattr(
        "app.services.onu_service.settings.allow_write_commands",
        True)
    monkeypatch.setattr(speed_profile_service, "log_activity", _noop_log)
    profile = _push_profile()
    out = await speed_profile_service.push_to_olt(
        _PushDb(profile), _push_job(), _PushDriver(profile, mutate=False))
    assert profile.device_profile_id == "10Mbps_DN"
    assert out["raw_command"] == "cmd"


# --- A3: teks VLAN bertanda tanya ditolak sebelum job push --------------------


class _VlanDb:
    def __init__(self):
        self.added = []
        self.vlan = None

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, _stmt, *_args, **_kwargs):
        # Bacaan terkunci FOR UPDATE update_vlan (putaran 106):
        # kembalikan stub yang sama dengan _get_scoped palsu.
        return self.vlan

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def refresh(self, _obj):
        pass

    async def rollback(self):
        pass


async def _vlan_noop(*_args, **_kwargs):
    return None


async def test_create_vlan_tanda_tanya_422_sebelum_job(monkeypatch):
    from app.schemas.vlan import VlanCreate
    from app.services import vlan_service

    monkeypatch.setattr(vlan_service, "_get_olt", _vlan_noop)
    monkeypatch.setattr(vlan_service, "ensure_writes_allowed",
                        lambda: None)
    monkeypatch.setattr(vlan_service, "_require_olt_active", _vlan_noop)
    user = SimpleNamespace(id=1, role="admin")
    for body in (
            VlanCreate(olt_id=1, vlan_id=100, name="VLAN?100"),
            VlanCreate(olt_id=1, vlan_id=100, name="VLAN100",
                       description="internet?cepat")):
        db = _VlanDb()
        with pytest.raises(ValidationAppError):
            await vlan_service.create_vlan(db, body, user)
        assert db.added == []


async def test_create_vlan_global_tanda_tanya_tetap_sah(monkeypatch):
    # VLAN global tidak pernah di-push ke device: tanda tanya
    # di namanya tidak memicu help CLI apa pun.
    from app.schemas.vlan import VlanCreate
    from app.services import vlan_service

    monkeypatch.setattr(vlan_service, "log_activity", _noop_log)
    user = SimpleNamespace(id=1, role="superadmin")
    db = _VlanDb()
    vlan, job_id = await vlan_service.create_vlan(
        db, VlanCreate(vlan_id=100, name="VLAN?100"), user)
    assert job_id is None
    assert vlan.name == "VLAN?100"


async def test_update_vlan_tanda_tanya_422(monkeypatch):
    from app.schemas.vlan import VlanUpdate
    from app.services import vlan_service

    vlan = SimpleNamespace(id=5, olt_id=1, name="VLAN100", type="internet",
                           description=None)

    async def fake_get_scoped(_db, _vid, _user, **_kw):
        return vlan

    monkeypatch.setattr(vlan_service, "_get_scoped", fake_get_scoped)
    user = SimpleNamespace(id=1, role="admin")
    db = _VlanDb()
    db.vlan = vlan
    with pytest.raises(ValidationAppError):
        await vlan_service.update_vlan(
            db, 5, VlanUpdate(description="baru?"), user)
    assert vlan.description is None


# --- A4: SSID/password WiFi OMCI menolak karakter kontrol -------------------


def test_wifi_ssid_karakter_kontrol_ditolak():
    from app.drivers import zte_onu_actions as za
    from app.drivers.errors import CommandValidationError

    with pytest.raises(CommandValidationError):
        za.build_wifi_port(1, 1, 1, wifi_port=1, enabled=True, mode="lan",
                           vlan_id=15, allowed_vlans=None,
                           ssid="wifi\x03rumah", auth_mode="wpa2",
                           password="rahasia123", dhcp="none")


def test_wifi_password_karakter_kontrol_ditolak():
    from app.drivers import zte_onu_actions as za
    from app.drivers.errors import CommandValidationError

    for password in ("rahasia\x07x", "rahasia\x1bx", "rahasia\x7fx"):
        with pytest.raises(CommandValidationError):
            za.build_wifi_port(1, 1, 1, wifi_port=1, enabled=True,
                               mode="lan", vlan_id=15, allowed_vlans=None,
                               ssid="Rumah", auth_mode="wpa2",
                               password=password, dhcp="none")


# --- A5: onu-mode TR-069 tidak membuang akses jarak jauh diam diam ------------


async def _run_tr069_onu_mode(monkeypatch, body, *, current_remote=False):
    from app.services import onu_action_service, tr069_service

    onu = SimpleNamespace(id=3, config_method="tr069",
                          wan_remote_access=current_remote)
    captured = {}

    async def fake_onu_and_pon(_db, _oid, _user):
        return onu, SimpleNamespace(slot=1, port=1)

    async def fake_enqueue(_db, onu_id, kind, payload, _user, **_kw):
        captured.update(onu_id=onu_id, kind=kind, payload=payload)
        return 77

    monkeypatch.setattr(onu_action_service, "_onu_and_pon",
                        fake_onu_and_pon)
    monkeypatch.setattr(tr069_service, "enqueue_action", fake_enqueue)
    user = SimpleNamespace(id=1, role="admin")
    out = await onu_action_service.run_action(
        SimpleNamespace(), 3, "onu-mode", body, user)
    return out, captured


async def test_onu_mode_tr069_remote_berubah_ditolak_jujur(monkeypatch):
    body = {"onu_mode": "routing", "wan_mode": "dhcp", "wan_vlan": 100,
            "config_method": "tr069", "wan_remote_access": "any",
            "confirm": True}
    with pytest.raises(ValidationAppError):
        await _run_tr069_onu_mode(monkeypatch, body,
                                  current_remote=False)


async def test_onu_mode_tr069_remote_tidak_berubah_lolos(monkeypatch):
    body = {"onu_mode": "routing", "wan_mode": "dhcp", "wan_vlan": 100,
            "config_method": "tr069", "wan_remote_access": "disabled",
            "confirm": True}
    out, captured = await _run_tr069_onu_mode(
        monkeypatch, body, current_remote=False)
    assert out["job_id"] == 77
    assert captured["payload"]["section"] == "wan_mode"


async def test_onu_mode_tr069_remote_tidak_dikenal_422(monkeypatch):
    body = {"onu_mode": "routing", "wan_mode": "dhcp", "wan_vlan": 100,
            "config_method": "tr069", "wan_remote_access": "acl",
            "confirm": True}
    with pytest.raises(ValidationAppError):
        await _run_tr069_onu_mode(monkeypatch, body,
                                  current_remote=False)


# --- A6: kredensial PPPoE authorize sama ketatnya dengan penerapan ------------


async def _check_authorize_pppoe(monkeypatch, **overrides):
    from app.schemas.onu import AuthorizeBody
    from app.services import onu_service

    async def fake_exists_active(_db, _olt_id, _scope):
        return True

    async def fake_pending(_db, _olt_id, _serial):
        return SimpleNamespace(pon_port_id=1)

    async def fake_false(*_args, **_kwargs):
        return False

    async def fake_try_lock(_db, _olt_id, timeout_ms=None, **_kw):
        return SimpleNamespace(id=1, is_active=True, deleted_at=None,
                               max_onu_per_port=128), True

    monkeypatch.setattr(onu_service.olt_repo, "exists_active",
                        fake_exists_active)
    # Putaran 298: authorize menilai ulang scope terkunci.
    monkeypatch.setattr(onu_service.olt_repo, "exists_active_share",
                        fake_exists_active)
    monkeypatch.setattr(onu_service.olt_repo, "try_lock_olt",
                        fake_try_lock)
    monkeypatch.setattr(onu_service.onu_repo, "get_pending", fake_pending)
    monkeypatch.setattr(onu_service, "_serial_taken", fake_false)
    monkeypatch.setattr(onu_service.onu_repo, "exists_customer_id",
                        fake_false)
    values = {
        "olt_id": 1, "serial_number": "HWTC00000001",
        "customer_id": "CUST1", "customer_name": "Customer",
        "onu_mode": "routing", "wan_mode": "pppoe",
        "pppoe_username": "user@isp", "pppoe_password": "rahasia123",
    }
    values.update(overrides)
    body = AuthorizeBody(**values)
    user = SimpleNamespace(id=1, role="superadmin")
    # scalar PON-lock authorize (putaran 181) menjawab None:
    # gerbang penuh dilewati, penilaian PPPoE yang diuji tetap jalan.
    db = SimpleNamespace(scalar=AsyncMock(return_value=None),
                         get=AsyncMock(return_value=None))
    return await onu_service._check_authorize(db, body, user)


async def test_authorize_pppoe_sah_lolos(monkeypatch):
    pending = await _check_authorize_pppoe(monkeypatch)
    assert pending.pon_port_id == 1


async def test_authorize_pppoe_username_panjang_ditolak(monkeypatch):
    with pytest.raises(ValidationAppError):
        await _check_authorize_pppoe(monkeypatch,
                                     pppoe_username="u" * 65)


async def test_authorize_pppoe_password_spasi_ditolak(monkeypatch):
    with pytest.raises(ValidationAppError):
        await _check_authorize_pppoe(monkeypatch,
                                     pppoe_password="ada spasi?")


async def test_authorize_pppoe_tanpa_password_ditolak(monkeypatch):
    with pytest.raises(ValidationAppError):
        await _check_authorize_pppoe(monkeypatch, pppoe_password=None)


async def test_authorize_bridging_pppoe_ditolak(monkeypatch):
    with pytest.raises(ValidationAppError):
        await _check_authorize_pppoe(monkeypatch, onu_mode="bridging")


def test_pppoe_validator_bersama():
    from app.core.pppoe import validate_pppoe_credentials

    validate_pppoe_credentials("user@isp", "rahasia123")
    for user, password in (("u" * 65, "rahasia123"),
                           ("user#isp", "rahasia123"),
                           ("user@isp", "ada spasi"),
                           ("user@isp", ""),
                           ("", "rahasia123")):
        with pytest.raises(ValueError):
            validate_pppoe_credentials(user, password)


# --- B5: verifikasi serial posisi pada LIVE/sampel traffic ---------------------


async def test_sampel_trafik_serial_posisi_beda_ditolak(monkeypatch):
    from app.core.exceptions import DriverError
    from app.services import onu_traffic_service as traffic_svc
    from fakes_onu_traffic import Counter64, _patch, _row, _rows, _test_user

    db = _patch(monkeypatch, row=_row(), rows=_rows(
        up=Counter64(1_000), down=Counter64(9_000),
        serial="HWTC99999999"))
    with pytest.raises(DriverError, match="differs"):
        await traffic_svc.read_sample(db, "TEST0001", user=_test_user())


async def test_sampel_trafik_serial_tidak_terbaca_ditolak(monkeypatch):
    from app.core.exceptions import DriverError
    from app.services import onu_traffic_service as traffic_svc
    from fakes_onu_traffic import Counter64, _patch, _row, _rows, _test_user

    db = _patch(monkeypatch, row=_row(), rows=_rows(
        up=Counter64(1_000), down=Counter64(9_000),
        serial="not serial!!"))
    with pytest.raises(DriverError, match="not verified"):
        await traffic_svc.read_sample(db, "TEST0001", user=_test_user())


async def test_live_serial_posisi_beda_ditolak(monkeypatch):
    from app.core.exceptions import DriverError
    from app.services import onu_traffic_service as traffic_svc
    from fakes_onu_traffic import Counter64, _patch, _row, _rows, _test_user

    db = _patch(monkeypatch, row=_row(), rows=_rows(
        up=Counter64(1_000), down=Counter64(9_000),
        serial="HWTC99999999"))
    with pytest.raises(DriverError, match="differs"):
        await traffic_svc.read_live(db, "TEST0001", user=_test_user())


async def test_live_serial_cocok_lolos(monkeypatch):
    from app.services import onu_traffic_service as traffic_svc
    from fakes_onu_traffic import Counter64, _patch, _row, _rows, _test_user

    monkeypatch.setattr(traffic_svc, "LIVE_COLD_READ_GAP_S", 0.01)
    db = _patch(monkeypatch, row=_row(), rows=_rows(
        up=Counter64(1_000), down=Counter64(9_000)))
    sample = await traffic_svc.read_live(db, "TEST0001", user=_test_user())
    assert sample.serial_number == "TEST0001"
    assert sample.in_octets == "9000"


# --- Paku tiga bug 2026-12-02 --------------------------------------------------


def test_status_perhatian_nilai_enum_sah():
    from app.models.onu import OnuStatus
    from app.repositories.onu_repo import ATTENTION_DOWN_STATUSES

    sah = set(OnuStatus.enums)
    assert set(ATTENTION_DOWN_STATUSES) <= sah


def test_rx_power_dbm_respons_angka():
    from decimal import Decimal

    from app.schemas.onu import OnuRow

    field = OnuRow.model_fields["rx_power_dbm"]
    assert field.annotation in (float | None, "float | None")
    base = {name: None for name in OnuRow.model_fields}
    base.update({
        "id": 1, "serial_number": "HWTC00000001", "olt_id": 1,
        "olt_name": "OLT", "slot": 1, "port": 1, "status": "online",
        "config_state": "configured",
        "rx_power_dbm": Decimal("-24.70"),
    })
    dumped = OnuRow.model_validate(base).model_dump(mode="json")
    assert dumped["rx_power_dbm"] == -24.7
    assert isinstance(dumped["rx_power_dbm"], float)


def test_interval_date_bin_timedelta():
    assert isinstance(graph_data_service.ROLLUP_BUCKET, timedelta)
