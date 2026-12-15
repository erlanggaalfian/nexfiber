"""Putaran 115 area A (API) + B (lapisan data).

A1: byte NUL/kontrol on teks klien is not lagi menjadi 500:
SQLSTATE 22021 (character_not_in_repertoire) dipetakan 422 oleh
handler DataError, dan clean_search_term menolak characters kontrol
sebelum pola LIKE menyentuh DB.
A2: JSONB uplink_ports yang korup (edit manual DB) is not lagi
menjawab 422 on Detail OLT dan daftar VLAN: item not string
dilewati dengan log peringatan, pola _cards_out yang sudah ada.
A3: id filter service dibaca ketat lewat payload_id satu definisi
(require_olt_filter(s), filter job onu_id, detail log): bool/float/
teks/raksasa dijawab 422, not menyamar id 1 or meledak di DB.
A4: jenis/rentang Graph Data tak-terhash (list/dict dari pemanggil
non-router) dijawab 422, not TypeError 500 dari `in` dict.
A5: batas serial Graph Data 32 -> 50 menyelaraskan SerialPath dan
kolom serial_number String(50): serial device 33-50 characters
sebelumnya is not terjangkau seri/hapus per ONU.
A6: profil TR-069 diValue ketat di service (gerbang terakhir):
nama maks 100 tanpa characters kontrol, deskripsi maks 255,
is_active/is_default only bool sungguhan (bool("false") lama
menjadi True).
B1: kunci nama of splitter satu definisi: salinan olt_service tanpa
strip menyimpang dari master_data_service sehingga clone transfer
OLT gagal memakai ulang of splitter seidentitas ("-ODC 1" vs "ODC-1")
dan membuat master duplikat.

Temuan penjelajah audit putaran 115:
S1: nama zone "___" tersimpan sebagai nama kosong (normalisasi
underscore mengosongkan after skema meloloskannya).
S2: merge_profiles peka huruf dan only melepas suffix _DN/_UP:
job sinkron profil gagal permanen menabrak indeks unik, dan
profil -DOWN device menjadi master duplikat ber-device id
karangan.
S3: kode of splitter manual is not dikanonikkan: varian huruf kode
lolos sebagai dua master ODP yang sama.
S4/S5: balapan identitas of splitter (cek-lalu-insert tanpa kunci)
melahirkan master duplikat; kunci advisory per identitas
menyerialkannya.
S6: penjaga fragmen tipe ONU meValue nama after potong 100:
nama sah 101 characters berkarakter ke-100 "-" is rejected selamanya.
S7: guard preset on hapus/ubah VLAN dan speed profile hanya
menghitung preset pemilik OLT, melewatkan preset penerima
akses bersama (olt_access).
S8: balapan buat preset vs ganti nama profile: preset
menggantung ke nama lama (kunci FOR SHARE menutupnya).
S9: PATCH user gabungan pindah induk + aktifkan is rejected keliru
karena induk lama dinilai, not keadaan akhir.
S10: lantai kapasitas PON meValue Value yang is not berubah:
PATCH pengaturan lain ikut terblokir 409.
S11: balapan route VPN: cek overlap tanpa kunci membiarkan dua
tunnel tumpang tindih sama-sama commit.
S14: PATCH TR-069/VPN tanpa perubahan tetap menulis log update
palsu (dan menyentuh efek eksternal VPN).
Tier-3: gerbang service non-router (pool/VoIP/OLT/tipe ONU/
splitter/speed profile/user/settings) menolak Value yang skema
router tolak, not menyimpannya or meledak 500.
A7: route config port uplink menerima nama ber-slash (gei_1/5/1).
A8: skema respons is not mewarisi validator tulis ketat: baris
warisan IPv6 is not menggagalkan daftar pool/ACL/OLT/preset.
A9: teks pelanggan opsional bersih di skema (spasi-saja kosong,
karakter kontrol ditolak); token NTP maks 255; gema filter
multi-id dibatasi; HEAD/OPTIONS path API hantu menjawab 404.
B2: hitungan parsial purge/delete graph yang sudah ter-commit
dilaporkan jujur; heartbeat penanda per batch; penanda purge
ditulis ulang bila hilang.
B3: segmen armada PON deterministik on bucket perpindahan
(penentu seri flag on urutan SQL).
G1: gerbang peran service cermin router (manager/superadmin)
dan payload_id on pintu service ber-id.

Tes berlabel DB nyata butuh PostgreSQL dan dilewati lokal bila
tidak terjangkau; induk menjalankannya di server saat deploy.
"""

import asyncio
import inspect
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import DataError

from app.core.db import SessionLocal, engine
from app.core.exceptions import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    ValidationAppError,
)
from app.core.like import clean_search_term
from app.core.payload_int import BIGINT_MAX
from app.core.rbac import require_olt_filter, require_olt_filters
from app.drivers.types import TrafficProfile
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, OltAccess, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.splitter import Splitter
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.models.vlan import Vlan
from app.models.vpn import VpnTunnel
from app.models.zone import Zone
from app.schemas.graph_data import GraphDeleteRequest
from app.schemas.master_data import (
    OnuPresetCreate,
    OnuPresetOut,
    SplitterCreate,
    ZoneCreate,
    ZoneUpdate,
)
from app.schemas.network_masters import IpPoolOut, RemoteAclOut, VoipProfileOut
from app.schemas.olt import OltOut, OltQuickSearchOut
from app.schemas.onu import AuthorizeBody, OnuInfoBody
from app.schemas.olt_settings import OltSettingsUpdate
from app.schemas.speed_profile import SpeedProfileUpdate
from app.schemas.user import UserUpdate
from app.services import (
    activity_log_service,
    graph_data_service,
    job_service,
    master_data_service,
    network_master_service,
    olt_service,
    onu_service,
    speed_profile_service,
    tr069_service,
    user_service,
    vlan_service,
    vpn_service,
)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _require_db() -> None:
    if not await _db_up():
        pytest.skip("Postgres unreachable")


def _tag() -> str:
    return uuid.uuid4().hex[:8]


async def _purge_logs(db, user_ids=(), olt_ids=()) -> None:
    """Hapus log aktivitas tes sebelum baris user/OLT tes dihapus keras:
    service yang diuji menulis activity_logs yang menunjuk baris itu,
    jadi DELETE user/OLT langsung melanggar FK (bukti server putaran
    115: 5 tes DB gagal di finally padahal asersinya lulus)."""
    conds = []
    if user_ids:
        conds.append(ActivityLog.user_id.in_(list(user_ids)))
    if olt_ids:
        conds.append(ActivityLog.olt_id.in_(list(olt_ids)))
    if conds:
        from sqlalchemy import or_

        await db.execute(delete(ActivityLog).where(or_(*conds)))


class _FakePgError(Exception):
    def __init__(self, sqlstate: str):
        super().__init__("pg error")
        self.sqlstate = sqlstate


def _request():
    return SimpleNamespace(method="GET",
                           url=SimpleNamespace(path="/api/onus"))


# --- A1: byte NUL/kontrol bukan 500 ------------------------------------------


async def test_data_error_22021_dijawab_422():
    from app.main import data_error_handler

    resp = await data_error_handler(
        _request(), DataError("SELECT", {}, _FakePgError("22021")))
    assert resp.status_code == 422
    # Kode nilai-klien lama tetap 422; kode lain tetap 500 tercatat.
    resp = await data_error_handler(
        _request(), DataError("SELECT", {}, _FakePgError("22003")))
    assert resp.status_code == 422
    resp = await data_error_handler(
        _request(), DataError("SELECT", {}, _FakePgError("40001")))
    assert resp.status_code == 500


def test_clean_search_term_menolak_karakter_kontrol():
    assert clean_search_term("  budi ") == "budi"
    assert clean_search_term("   ") is None
    assert clean_search_term(None) is None
    for term in ("budi\x00x", "a\x1fb", "x\x7f", "\x00"):
        with pytest.raises(ValidationAppError):
            clean_search_term(term)


# --- A2: JSONB uplink_ports korup tidak meruntuhkan respons -------------------


def test_uplink_ports_out_olt_melewati_item_rusak():
    out = olt_service._uplink_ports_out(
        7, ["gei_1/1/1", 5, None, {"name": "x"}, "gei_1/1/2", ["nested"]])
    assert out == ["gei_1/1/1", "gei_1/1/2"]
    assert olt_service._uplink_ports_out(7, None) == []
    assert olt_service._uplink_ports_out(7, []) == []
    # Bentuk bukan list (mis. dict hasil edit manual) diabaikan utuh.
    assert olt_service._uplink_ports_out(7, {"gei_1/1/1": "tagged"}) == []
    assert olt_service._uplink_ports_out(7, "gei_1/1/1") == []


async def test_get_detail_uplink_ports_korup_tetap_200(monkeypatch):
    olt = SimpleNamespace(
        id=7, name="OLT Uji", host="192.0.2.7", vendor="zte", model="C320",
        firmware_version=None, cli_protocol="ssh", cli_port=22,
        cli_username="x", snmp_port=161, snmp_version="2c",
        pon_port_count=0, max_onu_per_port=128, location=None,
        status="online", last_sync_at=None, health_cli_at=None,
        health_snmp_at=None, last_error=None, is_active=True, owner_id=1,
        cpu_pct=None, ram_pct=None, temperature_c=None,
        uptime_seconds=None, software_version=None, sys_name=None,
        sys_location=None, cards=[], uplink_ports=["gei_1/1/1", 5, None])
    monkeypatch.setattr(
        olt_service.olt_repo, "get_active_with_owner",
        # Daftar akses ikut baris pertama sejak putaran 525.
        AsyncMock(return_value=(olt, "Pemilik", [])))
    monkeypatch.setattr(
        olt_service.olt_repo, "pon_ports_with_status",
        AsyncMock(return_value=([], {"online": 2})))
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    detail = await olt_service.get_detail(SimpleNamespace(), 7, user)
    assert detail.uplink_ports == ["gei_1/1/1"]
    assert detail.onu_count == 2


def test_vlan_out_uplink_ports_korup_tetap_valid():
    vlan = SimpleNamespace(
        id=3, olt_id=7, vlan_id=100, name="internet", type="internet",
        description=None, gemport=None, tag_action="tag", user_vlan=None,
        # Kunci sah memakai bentuk port uplink yang ditulis semua
        # jalur simpan (gei_...); kunci bukan port ikut korup
        # sejak putaran 420.
        uplink_ports={"gei_1/1/1": "tagged", "gei_1/1/2": 5, 9: "untagged"},
        is_active=True)
    item = vlan_service._vlan_out(vlan, set())
    assert item["uplink_ports"] == {"gei_1/1/1": "tagged"}
    assert item["push_state"] == "active"
    # Bentuk bukan dict juga tidak meruntuhkan daftar VLAN.
    vlan.uplink_ports = ["gei_1/1/1"]
    item = vlan_service._vlan_out(vlan, set())
    assert item["uplink_ports"] == {}


# --- A3: id filter service ketat ----------------------------------------------


class _FakeDb:
    def __init__(self, scalar_value=1, scalars_values=()):
        self.scalar_value = scalar_value
        self.scalars_values = list(scalars_values)

    async def scalar(self, stmt):
        return self.scalar_value

    async def scalars(self, stmt):
        return self.scalars_values

    async def execute(self, stmt):
        # Validasi filter job putaran 117 adalah satu execute
        # UNION ALL berlabel; scalar_value lama adalah nilai
        # keberadaan ONU pada fake ini.
        return [("ONU", self.scalar_value)] \
            if self.scalar_value is not None else []


async def test_require_olt_filter_id_ketat():
    db = _FakeDb(scalar_value=5)
    await require_olt_filter(db, 5, None)
    await require_olt_filter(db, "5", None)
    for bad in (True, 1.9, 0, -1, BIGINT_MAX + 1, "abc", "1.9", None, [5]):
        with pytest.raises(ValidationAppError):
            await require_olt_filter(db, bad, None)
    # Id sah yang tidak ada tetap 404, bukan 422.
    with pytest.raises(NotFoundError):
        await require_olt_filter(_FakeDb(scalar_value=None), 999, None)


async def test_require_olt_filters_id_ketat():
    await require_olt_filters(_FakeDb(scalars_values=[3, 9]), [9, 3], None)
    await require_olt_filters(_FakeDb(), [], None)
    for bad in ([True], [1.9], ["abc"], [0], [BIGINT_MAX + 1], [3, None]):
        with pytest.raises(ValidationAppError):
            await require_olt_filters(_FakeDb(scalars_values=[1, 3]), bad, None)
    with pytest.raises(NotFoundError):
        await require_olt_filters(_FakeDb(scalars_values=[3]), [9, 3], None)


async def test_filter_job_onu_id_ketat():
    # Gerbang filter job putaran 543: bentuk onu_id dinilai
    # _job_filter_gates, keberadaannya kolom EXISTS statement
    # halaman; maksud ketatnya sama seperti probe lama.
    class _Db:
        def __init__(self, onu_ok=True):
            self._onu_ok = onu_ok

        async def execute(self, stmt, *args, **kwargs):
            return [(None, 0, True, self._onu_ok)]

    rows, total = await job_service.list_jobs_with_total(
        _Db(), None, onu_id=5)
    assert rows == [] and total == 0
    for bad in (True, 1.9, 0, BIGINT_MAX + 1, "abc"):
        with pytest.raises(ValidationAppError):
            await job_service.list_jobs_with_total(
                _Db(), None, onu_id=bad)
    with pytest.raises(NotFoundError):
        await job_service.list_jobs_with_total(
            _Db(onu_ok=False), None, onu_id=999)


async def test_get_log_id_ketat(monkeypatch):
    get_by_id = AsyncMock(return_value=None)
    monkeypatch.setattr(activity_log_service.activity_log_repo,
                        "get_by_id", get_by_id)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    for bad in (True, 1.9, 0, BIGINT_MAX + 1, "abc"):
        with pytest.raises(ValidationAppError):
            await activity_log_service.get_log(SimpleNamespace(), user, bad)
    # Id sah yang tidak ada tetap 404.
    with pytest.raises(NotFoundError):
        await activity_log_service.get_log(SimpleNamespace(), user, 999)


# --- A4: jenis/rentang Graph Data tak-terhash ---------------------------------


def test_graph_kind_range_takterhash_422():
    graph_data_service._require_kind("traffic")
    graph_data_service._require_range("1d")
    for bad in (["traffic"], {"kind": "traffic"}, None, 5, True):
        with pytest.raises(ValidationAppError):
            graph_data_service._require_kind(bad)
    for bad in (["1d"], {"range": "1d"}, None, 5):
        with pytest.raises(ValidationAppError):
            graph_data_service._require_range(bad)
    with pytest.raises(ValidationAppError):
        graph_data_service._require_kinds([["traffic"]])
    with pytest.raises(ValidationAppError):
        graph_data_service._require_kinds("traffic")


# --- A5: serial Graph Data sampai 50 karakter ---------------------------------


def test_graph_serial_50_karakter():
    body = GraphDeleteRequest(
        kinds=["traffic"], date_from=date(2026, 12, 1),
        date_to=date(2026, 12, 2), onu_serial="A" * 40, confirm=True)
    assert body.onu_serial == "A" * 40
    with pytest.raises(Exception):
        GraphDeleteRequest(
            kinds=["traffic"], date_from=date(2026, 12, 1),
            date_to=date(2026, 12, 2), onu_serial="A" * 51, confirm=True)
    # Parameter Query endpoint seri membawa batas yang sama.
    from app.routers.graph_data import series

    param = inspect.signature(series).parameters["onu_serial"]
    max_len = [m.max_length for m in param.default.metadata
               if hasattr(m, "max_length")]
    assert max_len == [50]


# --- A6: gerbang profil TR-069 di service -------------------------------------


def _profile_body(**over):
    body = {"name": "Profil Uji", "acs_url": "http://192.0.2.1:7547",
            "username": None, "password": None,
            "periodic_inform_interval": 300, "mgmt_vlan": None,
            "mgmt_priority": 2, "vlan_mode": "management",
            "is_active": True, "description": None}
    body.update(over)
    return body


def test_tr069_profile_nama_dan_deskripsi_ketat():
    p = Tr069Profile()
    tr069_service._apply_profile_fields(p, _profile_body(), partial=False)
    assert p.name == "Profil Uji"
    for over in ({"name": "x" * 101}, {"name": "Profil\nUji"},
                 {"name": "Profil\x00Uji"}, {"name": "   "},
                 {"description": "d" * 256},
                 {"description": "teks\x00rusak"}):
        with pytest.raises(ValidationAppError):
            tr069_service._apply_profile_fields(
                Tr069Profile(), _profile_body(**over), partial=False)
    # Tepi sah tetap lolos.
    p = Tr069Profile()
    tr069_service._apply_profile_fields(
        p, _profile_body(name="x" * 100, description="d" * 255),
        partial=False)
    assert p.name == "x" * 100 and p.description == "d" * 255


def test_tr069_profile_is_active_bool_ketat():
    for bad in ("false", "true", 1, 0, None, []):
        with pytest.raises(ValidationAppError):
            tr069_service._apply_profile_fields(
                Tr069Profile(), _profile_body(is_active=bad), partial=False)
    p = Tr069Profile()
    tr069_service._apply_profile_fields(
        p, _profile_body(is_active=False), partial=False)
    assert p.is_active is False


async def test_tr069_create_profile_is_default_bool_ketat(monkeypatch):
    monkeypatch.setattr(tr069_service, "_clear_default", AsyncMock())
    monkeypatch.setattr(tr069_service, "log_activity", AsyncMock())
    db = SimpleNamespace(add=lambda obj: None, flush=AsyncMock(),
                         commit=AsyncMock(), rollback=AsyncMock())
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await tr069_service.create_profile(
            db, _profile_body(is_default="false"), user)
    out = await tr069_service.create_profile(
        db, _profile_body(is_default=True), user)
    assert out["is_default"] is True


# --- B1: kunci nama splitter satu definisi ------------------------------------


def test_splitter_name_key_satu_definisi():
    assert olt_service._splitter_name_key is \
        master_data_service._splitter_name_key
    key = master_data_service._splitter_name_key
    assert key("-ODC 1") == key("ODC-1") == key("odc_1") == "odc 1"


class _Scalars:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


class _CloneDb:
    def __init__(self, existing):
        self.existing = existing
        self.added = []

    async def execute(self, stmt):
        rows = self.existing
        if "onus" in str(stmt).lower():
            # Kueri port ONU pindahan (putaran 178): tidak ada ONU.
            class _Empty:
                def __iter__(self):
                    return iter([])

                def scalars(self):
                    return _Scalars([])
            return _Empty()
        return SimpleNamespace(scalars=lambda: _Scalars(rows))

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        for i, obj in enumerate(self.added, start=500):
            obj.id = i


async def test_clone_splitter_pakai_ulang_varian_strip_tepi():
    shared_sp = Splitter(id=10, name="-ODC 1", code=None, zone_id=3,
                         olt_id=None, pon_port_id=None, parent_id=None,
                         type="odp", ratio="1:16", capacity=16)
    existing = Splitter(id=99, name="ODC-1", code=None, zone_id=3,
                        olt_id=None, pon_port_id=None, parent_id=None,
                        type="odp", ratio="1:16", capacity=16)
    db = _CloneDb([existing])
    targets = await olt_service._clone_shared_splitters(
        db, {10: shared_sp}, {10}, {}, olt_id=7)
    # Splitter seidentitas di pemilik baru dipakai ulang, bukan
    # digandakan menjadi master duplikat.
    assert targets == {10: (99, 3)}
    assert db.added == []


# --- S1: nama zone kosong sesudah normalisasi ---------------------------------


async def test_create_zone_nama_pemisah_saja_ditolak(monkeypatch):
    taken = AsyncMock(return_value=False)
    monkeypatch.setattr(master_data_service.repo, "zone_name_taken", taken)
    monkeypatch.setattr(master_data_service, "_save", AsyncMock())
    user = SimpleNamespace(id=1, role="admin", admin_id=None)
    for bad in ("___", "_ _", "_"):
        with pytest.raises(ValidationAppError):
            await master_data_service.create_zone(
                SimpleNamespace(), ZoneCreate(name=bad), user)
    taken.assert_not_called()


async def test_update_zone_nama_pemisah_saja_ditolak(monkeypatch):
    zone = SimpleNamespace(id=5, owner_id=1, name="Lama",
                           latitude=None, longitude=None)
    monkeypatch.setattr(master_data_service, "_zone_for_write",
                        AsyncMock(return_value=zone))
    user = SimpleNamespace(id=1, role="admin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await master_data_service.update_zone(
            SimpleNamespace(), 5, ZoneUpdate(name="_ _"), user)
    assert zone.name == "Lama"


class _GetOrCreateDb:
    def __init__(self):
        self.added = []
        self.scalar_calls = 0

    async def scalar(self, stmt):
        self.scalar_calls += 1
        return None

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        for i, obj in enumerate(self.added, start=900):
            obj.id = i

    @asynccontextmanager
    async def begin_nested(self):
        yield


async def test_get_or_create_zone_nama_pemisah_saja_none():
    db = _GetOrCreateDb()
    assert await master_data_service.get_or_create_zone(db, 1, "___") is None
    assert db.added == []


# --- S6: fragmen tipe ONU dinilai pada nama utuh ------------------------------


async def test_get_or_create_onu_type_potongan_strip_bukan_fragmen():
    db = _GetOrCreateDb()
    created = await master_data_service.get_or_create_onu_type(
        db, "A" * 99 + "-B")
    assert created is not None
    assert created.name == "A" * 99
    # Fragmen utuh tetap ditolak tanpa menyentuh DB.
    db2 = _GetOrCreateDb()
    assert await master_data_service.get_or_create_onu_type(
        db2, "FIBERHOME-") is None
    assert db2.scalar_calls == 0 and db2.added == []


# --- S2: merge_profiles peka huruf/suffix nyata --------------------------------


def test_merge_profiles_kasus_dan_suffix_nyata():
    existing = [SpeedProfile(name="Paket20", direction="download",
                             speed_kbps=20000)]
    assert speed_profile_service.merge_profiles(
        existing, [TrafficProfile("PAKET20_DN", "download", 20000)]) == []
    assert speed_profile_service.merge_profiles(
        existing, [TrafficProfile("paket20_dn", "download", 20000)]) == []
    # Suffix -DOWN device nyata: cocok dengan baris yang sudah ada.
    existing = [SpeedProfile(name="HFA_Lite", direction="download",
                             speed_kbps=25600,
                             device_profile_id="SMARTOLT-HFA_Lite_DN")]
    assert speed_profile_service.merge_profiles(
        existing,
        [TrafficProfile("SMARTOLT-HFA_Lite-DOWN", "download", 25600)]) == []
    # Belum ada: nama device utuh yang dikembalikan untuk
    # device_profile_id, bukan susunan suffix karangan.
    assert speed_profile_service.merge_profiles(
        [], [TrafficProfile("SMARTOLT-HFA_Lite-DOWN", "download", 25600)]) == [
        ("SMARTOLT-HFA_Lite-DOWN", "download", 25600)]


# --- S3: kanonisasi + unik kode splitter --------------------------------------


def test_canonical_splitter_code():
    canon = master_data_service._canonical_splitter_code
    assert canon("wng01b0101") == "WNG-01B0101"
    assert canon("WNG-01B0101") == "WNG-01B0101"
    assert canon("  wng-01b0101 ") == "WNG-01B0101"
    assert canon("odp-1") == "ODP-1"
    assert canon(None) is None
    assert canon("   ") is None
    with pytest.raises(ValidationAppError):
        canon(5)


async def test_check_splitter_code_unique_ember_olt():
    rows = [("ODC-1", None)]
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        all=lambda: rows)))
    with pytest.raises(ConflictError):
        await master_data_service._check_splitter_code_unique(
            db, "WNG-01B0101", "-ODC 1", None, None)
    # Ember OLT berbeda adalah identitas berbeda (preferensi _find).
    await master_data_service._check_splitter_code_unique(
        db, "WNG-01B0101", "-ODC 1", 7, None)


# --- S14: log update palsu -----------------------------------------------------


async def test_tr069_update_tanpa_perubahan_tanpa_log(monkeypatch):
    p = Tr069Profile()
    p.id = 3
    p.name = "Profil Uji"
    p.acs_url = "http://192.0.2.1:7547"
    p.username = None
    p.password_enc = None
    p.periodic_inform_interval = 300
    p.mgmt_vlan = None
    p.mgmt_priority = 2
    p.vlan_mode = "management"
    p.is_default = False
    p.is_active = True
    p.description = None
    p.created_at = None
    p.updated_at = None
    log = AsyncMock()
    monkeypatch.setattr(tr069_service, "log_activity", log)
    db = SimpleNamespace(scalar=AsyncMock(return_value=p),
                         commit=AsyncMock(), rollback=AsyncMock(),
                         refresh=AsyncMock())
    out = await tr069_service.update_profile(
        db, 3, {}, SimpleNamespace(id=1, role="superadmin"))
    assert out["name"] == "Profil Uji"
    log.assert_not_called()
    db.commit.assert_not_called()
    # Perubahan nyata tetap menulis log + commit.
    out = await tr069_service.update_profile(
        db, 3, {"name": "Profil Baru"},
        SimpleNamespace(id=1, role="superadmin"))
    assert out["name"] == "Profil Baru"
    log.assert_called_once()
    db.commit.assert_called_once()


async def test_vpn_update_tanpa_perubahan_tanpa_efek(monkeypatch):
    t = VpnTunnel()
    t.id = 1
    t.username = "mikrotik-1"
    t.routes = ["10.0.0.0/24"]
    t.status = "disconnected"
    t.client_ip = None
    t.tunnel_ip = None
    t.last_seen_at = None
    t.cert_issued_at = None
    t.created_at = None
    t.updated_at = None
    monkeypatch.setattr(vpn_service, "_check_route_overlaps", AsyncMock())
    run = AsyncMock()
    monkeypatch.setattr(vpn_service, "_run", run)
    log = AsyncMock()
    monkeypatch.setattr(vpn_service, "log_activity", log)
    db = SimpleNamespace(get=AsyncMock(return_value=t),
                         flush=AsyncMock(), commit=AsyncMock(),
                         rollback=AsyncMock())
    out = await vpn_service.update_tunnel(
        db, 1, {"routes": ["10.0.0.0/24"]},
        SimpleNamespace(id=1, role="superadmin"))
    assert out["routes"] == ["10.0.0.0/24"]
    run.assert_not_called()
    log.assert_not_called()
    db.commit.assert_not_called()


# --- S9: PATCH user pindah induk + aktifkan (DB) -------------------------------


async def test_user_patch_pindah_induk_dan_aktifkan_db():
    await _require_db()
    tag = _tag()
    ids = []
    try:
        async with SessionLocal() as db:
            superadmin = User(username=f"r115s{tag}", full_name=tag,
                              password_hash="x", role="superadmin",
                              is_active=True)
            admin_a = User(username=f"r115a{tag}", full_name=tag,
                           password_hash="x", role="admin", is_active=False)
            admin_b = User(username=f"r115b{tag}", full_name=tag,
                           password_hash="x", role="admin", is_active=True)
            db.add_all([superadmin, admin_a, admin_b])
            await db.flush()
            target = User(username=f"r115u{tag}", full_name=tag,
                          password_hash="x", role="user",
                          admin_id=admin_a.id, is_active=False)
            db.add(target)
            await db.flush()
            ids = [superadmin.id, admin_a.id, admin_b.id, target.id]
            target_id, admin_b_id = target.id, admin_b.id
            actor = SimpleNamespace(id=superadmin.id, role="superadmin",
                                    admin_id=None)
            await db.commit()
        async with SessionLocal() as db:
            out = await user_service.update_user(
                db, target_id,
                UserUpdate(admin_id=admin_b_id, is_active=True), actor)
            assert out.admin_id == admin_b_id
            assert out.is_active is True
    finally:
        async with SessionLocal() as db:
            await _purge_logs(db, user_ids=ids or [0])
            await db.execute(delete(User).where(User.id.in_(ids or [0])))
            await db.commit()


# --- S10: lantai kapasitas PON nilai sama (DB) ---------------------------------


async def test_pon_capacity_floor_nilai_sama_tidak_memblokir_db():
    await _require_db()
    tag = _tag()
    olt_id = pon_id = onu_id = owner_id = None
    try:
        async with SessionLocal() as db:
            owner = User(username=f"r115o{tag}", full_name=tag,
                         password_hash="x", role="admin", is_active=True)
            db.add(owner)
            await db.flush()
            owner_id = owner.id
            olt = Olt(name=f"r115{tag}", host="192.0.2.115", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=owner_id,
                      pon_port_count=1, max_onu_per_port=128,
                      cli_port=20000 + uuid.uuid4().int % 40000)
            db.add(olt)
            await db.flush()
            olt_id = olt.id
            pon = PonPort(olt_id=olt_id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            pon_id = pon.id
            # ONU hasil adopsi device di atas default (index 150).
            onu = Onu(olt_id=olt_id, pon_port_id=pon_id, onu_index=150,
                      serial_number=f"R115{tag}", status="online",
                      config_state="success")
            db.add(onu)
            await db.flush()
            onu_id = onu.id
            actor = SimpleNamespace(id=owner_id, role="admin",
                                    admin_id=None)
            await db.commit()
        async with SessionLocal() as db:
            # Nilai sama + ganti nama: tidak ditolak lantai kapasitas.
            out = await olt_service.update_olt_settings(
                db, olt_id,
                OltSettingsUpdate(name=f"r115-baru{tag}",
                                  max_onu_per_port=128), actor)
            assert out.name == f"r115-baru{tag}"
        async with SessionLocal() as db:
            # Penurunan nyata tetap ditolak.
            with pytest.raises(ConflictError):
                await olt_service.update_olt_settings(
                    db, olt_id, OltSettingsUpdate(max_onu_per_port=100),
                    actor)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id == onu_id))
            await db.execute(delete(PonPort).where(PonPort.id == pon_id))
            await _purge_logs(db, user_ids=[owner_id], olt_ids=[olt_id])
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == owner_id))
            await db.commit()


# --- S7: preset penerima akses bersama memblokir (DB) ---------------------------


async def test_preset_akses_bersama_memblokir_hapus_dan_rename_db():
    await _require_db()
    tag = _tag()
    ids = SimpleNamespace(users=[], olt=None, pon=None, vlan=None,
                          profile=None, preset=None, otype=None)
    try:
        async with SessionLocal() as db:
            admin_a = User(username=f"r115pa{tag}", full_name=tag,
                           password_hash="x", role="admin", is_active=True)
            admin_b = User(username=f"r115pb{tag}", full_name=tag,
                           password_hash="x", role="admin", is_active=True)
            db.add_all([admin_a, admin_b])
            await db.flush()
            ids.users = [admin_a.id, admin_b.id]
            olt = Olt(name=f"r115p{tag}", host="192.0.2.116", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=admin_a.id,
                      pon_port_count=1,
                      cli_port=20000 + uuid.uuid4().int % 40000)
            db.add(olt)
            await db.flush()
            ids.olt = olt.id
            db.add(OltAccess(user_id=admin_b.id, olt_id=olt.id))
            vlan = Vlan(olt_id=olt.id, vlan_id=100, name="internet",
                        type="internet", is_active=True)
            profile = SpeedProfile(name=f"10M{tag}", direction="download",
                                   speed_kbps=10000, olt_id=olt.id,
                                   is_active=True)
            otype = OnuType(name=f"r115t{tag}", eth_ports=4)
            db.add_all([vlan, profile, otype])
            await db.flush()
            ids.vlan, ids.profile, ids.otype = vlan.id, profile.id, otype.id
            # Preset milik B (penerima akses) merujuk VLAN + profile A.
            preset = OnuPreset(owner_id=admin_b.id, name=f"r115pr{tag}",
                               onu_type_id=otype.id, vlan=100,
                               download_profile=f"10M{tag}")
            db.add(preset)
            await db.flush()
            ids.preset = preset.id
            actor_a = SimpleNamespace(id=admin_a.id, role="admin",
                                      admin_id=None)
            await db.commit()
        async with SessionLocal() as db:
            vlan = await db.get(Vlan, ids.vlan)
            with pytest.raises(ConflictError):
                await vlan_service._ensure_unused(db, vlan)
            await db.rollback()
        async with SessionLocal() as db:
            with pytest.raises(ConflictError):
                await speed_profile_service.delete_profile(
                    db, ids.profile, actor_a)
            await db.rollback()
        async with SessionLocal() as db:
            # Ganti nama meneruskan nama baru ke preset B juga.
            await speed_profile_service.update_profile(
                db, ids.profile,
                SpeedProfileUpdate(name=f"20M{tag}"), actor_a)
            preset = await db.get(OnuPreset, ids.preset)
            assert preset.download_profile == f"20M{tag}"
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OnuPreset).where(
                OnuPreset.id == ids.preset))
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.id == ids.profile))
            await db.execute(delete(Vlan).where(Vlan.id == ids.vlan))
            await db.execute(delete(OnuType).where(OnuType.id == ids.otype))
            await db.execute(delete(OltAccess).where(
                OltAccess.olt_id == ids.olt))
            await _purge_logs(db, user_ids=ids.users or [0],
                              olt_ids=[ids.olt])
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(
                User.id.in_(ids.users or [0])))
            await db.commit()


# --- S3: varian huruf kode splitter ditolak (DB) --------------------------------


async def test_splitter_kode_varian_huruf_ditolak_db():
    await _require_db()
    tag = _tag()
    ids = SimpleNamespace(users=[], zones=[], splitters=[])
    try:
        async with SessionLocal() as db:
            owner = User(username=f"r115c{tag}", full_name=tag,
                         password_hash="x", role="admin", is_active=True)
            db.add(owner)
            await db.flush()
            ids.users = [owner.id]
            actor = SimpleNamespace(id=owner.id, role="admin",
                                    admin_id=None)
            zone_a = Zone(owner_id=owner.id, name=f"za115{tag}")
            zone_b = Zone(owner_id=owner.id, name=f"zb115{tag}")
            db.add_all([zone_a, zone_b])
            await db.flush()
            ids.zones = [zone_a.id, zone_b.id]
            await db.commit()
        async with SessionLocal() as db:
            first = await master_data_service.create_splitter(
                db, SplitterCreate(name=f"ODC {tag}", zone_id=ids.zones[0],
                                   code="wng-01b0101"), actor)
            ids.splitters.append(first.id)
            assert first.code == "WNG-01B0101"
        async with SessionLocal() as db:
            with pytest.raises(ConflictError):
                await master_data_service.create_splitter(
                    db, SplitterCreate(name=f"ODC {tag}",
                                       zone_id=ids.zones[1],
                                       code="WNG01B0101"), actor)
            await db.rollback()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Splitter).where(
                Splitter.zone_id.in_(ids.zones or [0])))
            await db.execute(delete(Zone).where(
                Zone.id.in_(ids.zones or [0])))
            await _purge_logs(db, user_ids=ids.users or [0])
            await db.execute(delete(User).where(
                User.id.in_(ids.users or [0])))
            await db.commit()


# --- S5: balapan get_or_create_splitter varian label (DB) -----------------------


async def test_get_or_create_splitter_balapan_label_satu_baris_db():
    await _require_db()
    tag = _tag()
    owner_id = zone_id = None
    code = f"WNG-01B{uuid.uuid4().int % 9000 + 1000}"
    try:
        async with SessionLocal() as db:
            owner = User(username=f"r115g{tag}", full_name=tag,
                         password_hash="x", role="admin", is_active=True)
            db.add(owner)
            await db.flush()
            owner_id = owner.id
            zone = Zone(owner_id=owner_id, name=f"zg115{tag}")
            db.add(zone)
            await db.flush()
            zone_id = zone.id
            await db.commit()
        db1 = SessionLocal()
        db2 = SessionLocal()
        try:
            first = await master_data_service.get_or_create_splitter(
                db1, f"{code}-Barat{tag}", zone_id=zone_id, olt_id=None)
            assert first is not None

            async def _second():
                got = await master_data_service.get_or_create_splitter(
                    db2, f"{code}-Barat{tag} PDAM", zone_id=zone_id,
                    olt_id=None)
                await db2.commit()
                return got

            task = asyncio.create_task(_second())
            await asyncio.sleep(0.5)
            # Transaksi kedua tertahan kunci identitas sampai yang
            # pertama commit; tanpa kunci ia insert baris kedua.
            await db1.commit()
            second = await asyncio.wait_for(task, timeout=10)
            assert second is not None and second.id == first.id
        finally:
            await db1.close()
            await db2.close()
        async with SessionLocal() as db:
            rows = (await db.execute(
                select(Splitter).where(Splitter.code == code))).scalars().all()
            assert len(rows) == 1
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Splitter).where(
                Splitter.zone_id == zone_id))
            await db.execute(delete(Zone).where(Zone.id == zone_id))
            await _purge_logs(db, user_ids=[owner_id])
            await db.execute(delete(User).where(User.id == owner_id))
            await db.commit()


# --- S11: balapan route VPN (DB) -------------------------------------------------


async def test_vpn_route_overlap_balapan_db():
    await _require_db()
    tag = _tag()
    db1 = SessionLocal()
    db2 = SessionLocal()
    try:
        await vpn_service._check_route_overlaps(db1, ["10.115.0.0/24"])
        db1.add(VpnTunnel(username=f"r115v{tag}a", password_enc=b"x",
                          routes=["10.115.0.0/24"]))
        await db1.flush()

        async def _second():
            await vpn_service._check_route_overlaps(
                db2, ["10.115.0.128/25"])

        task = asyncio.create_task(_second())
        await asyncio.sleep(0.5)
        await db1.commit()
        with pytest.raises(ConflictError):
            await asyncio.wait_for(task, timeout=10)
    finally:
        await db1.close()
        await db2.close()
        async with SessionLocal() as db:
            await db.execute(delete(VpnTunnel).where(
                VpnTunnel.username.like(f"r115v{tag}%")))
            await db.commit()


# --- S8: balapan preset vs ganti nama profile (DB) -------------------------------


async def test_preset_balapan_ganti_nama_profile_db():
    await _require_db()
    tag = _tag()
    ids = SimpleNamespace(users=[], profile=None, preset=None, otype=None)
    try:
        async with SessionLocal() as db:
            superadmin = User(username=f"r115s8{tag}", full_name=tag,
                              password_hash="x", role="superadmin",
                              is_active=True)
            db.add(superadmin)
            await db.flush()
            ids.users = [superadmin.id]
            profile = SpeedProfile(name=f"10M{tag}", direction="download",
                                   speed_kbps=10000, olt_id=None,
                                   is_active=True)
            otype = OnuType(name=f"r115t8{tag}", eth_ports=4)
            db.add_all([profile, otype])
            await db.flush()
            ids.profile, ids.otype = profile.id, otype.id
            actor = SimpleNamespace(id=superadmin.id, role="superadmin",
                                    admin_id=None)
            await db.commit()
        db1 = SessionLocal()
        db2 = SessionLocal()
        try:
            body = OnuPresetCreate(name=f"r115pr8{tag}",
                                   onu_type_id=ids.otype,
                                   download_profile=f"10M{tag}")
            await master_data_service._validate_preset_refs(db1, body, actor)
            preset = OnuPreset(owner_id=actor.id, name=body.name,
                               onu_type_id=ids.otype,
                               download_profile=f"10M{tag}")
            db1.add(preset)
            await db1.flush()
            ids.preset = preset.id

            async def _rename():
                return await speed_profile_service.update_profile(
                    db2, ids.profile,
                    SpeedProfileUpdate(name=f"20M{tag}"), actor)

            task = asyncio.create_task(_rename())
            await asyncio.sleep(0.5)
            await db1.commit()
            await asyncio.wait_for(task, timeout=10)
        finally:
            await db1.close()
            await db2.close()
        async with SessionLocal() as db:
            preset = await db.get(OnuPreset, ids.preset)
            # Nama baru diteruskan ke preset yang commit lebih dulu.
            assert preset.download_profile == f"20M{tag}"
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OnuPreset).where(
                OnuPreset.id == ids.preset))
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.id == ids.profile))
            await db.execute(delete(OnuType).where(OnuType.id == ids.otype))
            await _purge_logs(db, user_ids=ids.users or [0])
            await db.execute(delete(User).where(
                User.id.in_(ids.users or [0])))
            await db.commit()


# --- Tier-3: gerbang service non-router ---------------------------------------


def test_tier3_network_pool_values_ketat():
    ok = {"name": " Pool WAN ", "cidr": "192.0.2.0/24",
          "gateway": "192.0.2.1", "kind": "wan"}
    network_master_service._validate_pool_values(ok)
    assert ok["name"] == "Pool WAN"
    for bad in ({"cidr": "2001:db8::/32"}, {"cidr": 5},
                {"gateway": "2001:db8::1"}, {"gateway": 5},
                {"kind": "iptv"}, {"purpose": "iptv"},
                {"name": "   "}, {"name": "Pool\nWAN"}):
        with pytest.raises(ValidationAppError):
            network_master_service._validate_pool_values(dict(bad))


def test_tier3_voip_values_ketat():
    ok = {"name": "VoIP", "sip_server": "192.0.2.10", "sip_port": 5060,
          "codecs": ["G.711", "G.711"], "is_default": True}
    network_master_service._validate_voip_values(ok)
    assert ok["codecs"] == ["G.711"]
    for bad in ({"sip_port": True}, {"sip_port": 70000},
                {"sip_port": "5060"}, {"codecs": ["G.999"]},
                {"codecs": "G.711"}, {"is_default": "false"},
                {"sip_server": "sip server"}, {"name": " "}):
        with pytest.raises(ValidationAppError):
            network_master_service._validate_voip_values(dict(bad))


def test_tier3_coordinate_pair_ketat():
    from app.schemas.base import check_coordinate_pair

    check_coordinate_pair(None, None)
    check_coordinate_pair(-7.8, 110.4)
    for lat, lon in ((999, 0), (0, 999), (float("nan"), 0),
                     (float("inf"), 0), (True, 0), (0, False),
                     (1, None), (None, 1), ("x", 0)):
        with pytest.raises(ValueError):
            check_coordinate_pair(lat, lon)


def test_tier3_olt_conn_values():
    values = {"name": " OLT Uji ", "model": "C320",
              "cli_username": "admin", "host": "192.0.2.9",
              "cli_protocol": "ssh", "snmp_version": "2c",
              "cli_port": 22, "snmp_port": 161, "max_onu_per_port": 128,
              "cli_password": "rahasia", "snmp_community": " public "}
    olt_service._validate_olt_conn_values(values, create=True)
    assert values["name"] == "OLT Uji"
    assert values["snmp_community"] == "public"
    for bad in ({"cli_password": ""}, {"snmp_community": "  "},
                {"host": "999.1.1.1"}, {"host": "2001:db8::1"},
                {"cli_port": True}, {"cli_port": 70000},
                {"max_onu_per_port": 999}, {"name": "  "},
                {"cli_protocol": "ftp"}, {"snmp_version": "3"}):
        merged = dict(values)
        merged.update(bad)
        with pytest.raises(ValidationAppError):
            olt_service._validate_olt_conn_values(merged, create=True)
    # Update: secret kosong berarti pertahankan, bukan galat.
    olt_service._validate_olt_conn_values(
        {"cli_password": "", "snmp_community": ""}, create=False)


def test_tier3_onu_type_values():
    values = {"name": " F609 ", "pon_type": "gpon",
              "capability": "bridging_routing", "eth_ports": 4,
              "catv": True}
    master_data_service._validate_onu_type_values(values)
    assert values["name"] == "F609"
    for bad in ({"name": "   "}, {"name": "F 609"}, {"name": "x" * 51},
                {"pon_type": "dsl"}, {"capability": "routing"},
                {"eth_ports": 999}, {"eth_ports": True},
                {"wifi_ssids": -1}, {"catv": "false"},
                {"is_active": 1}):
        with pytest.raises(ValidationAppError):
            master_data_service._validate_onu_type_values(dict(bad))


def test_tier3_splitter_name_dan_ratio():
    assert master_data_service._require_splitter_name(" ODC 1 ") == "ODC 1"
    for bad in ("___", "-", "   ", "", 5, None, "ODC\n1", "x" * 101):
        with pytest.raises(ValidationAppError):
            master_data_service._require_splitter_name(bad)
    assert master_data_service._ratio_capacity("1:16") == 16
    for bad in ("1:3", "16", 16, None):
        with pytest.raises(ValidationAppError):
            master_data_service._ratio_capacity(bad)


async def test_tier3_create_zone_koordinat_rusak_ditolak(monkeypatch):
    taken = AsyncMock(return_value=False)
    monkeypatch.setattr(master_data_service.repo, "zone_name_taken", taken)
    body = ZoneCreate.model_construct(
        name="Zone Uji", external_id=None, latitude=999.0, longitude=0.0)
    user = SimpleNamespace(id=1, role="admin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await master_data_service.create_zone(SimpleNamespace(), body, user)
    taken.assert_not_called()


async def test_tier3_create_splitter_nama_pemisah_ditolak(monkeypatch):
    refs = AsyncMock()
    monkeypatch.setattr(master_data_service, "_check_refs", refs)
    user = SimpleNamespace(id=1, role="admin", admin_id=None)
    with pytest.raises(ValidationAppError):
        await master_data_service.create_splitter(
            SimpleNamespace(),
            SplitterCreate(name="___", zone_id=1), user)
    refs.assert_not_called()


def test_tier3_speed_profile_values():
    values = {"name": " Paket20 ", "direction": "download",
              "speed_kbps": 20000, "description": None, "is_active": True}
    speed_profile_service._validate_profile_values(values)
    assert values["name"] == "Paket20"
    for bad in ({"name": "Paket 20"}, {"name": "x" * 62},
                {"direction": "down"}, {"speed_kbps": 63},
                {"speed_kbps": True}, {"speed_kbps": 10_000_001},
                {"description": "d" * 256}, {"is_active": "false"}):
        with pytest.raises(ValidationAppError):
            speed_profile_service._validate_profile_values(dict(bad))


def test_tier3_user_fields():
    values = {"username": " Budi.01 ", "full_name": " Budi ",
              "password": "rahasia123", "role": "admin",
              "is_active": True}
    user_service._validate_user_fields(values)
    assert values["username"] == "budi.01"
    assert values["full_name"] == "Budi"
    for bad in ({"username": "ab"}, {"username": "budi!"},
                {"username": "   "}, {"full_name": " "},
                {"password": ""}, {"password": "x" * 129},
                {"role": "root"}, {"is_active": "false"}):
        with pytest.raises(ValidationAppError):
            user_service._validate_user_fields(dict(bad))


async def test_tier3_tr069_settings_enabled_ketat(monkeypatch):
    monkeypatch.setattr(tr069_service.setting_repo, "lock_setting",
                        AsyncMock())
    monkeypatch.setattr(
        tr069_service, "get_settings",
        AsyncMock(return_value={"enabled": True,
                                "nbi_url": "http://127.0.0.1:7559",
                                "cwmp_url": "http://192.0.2.1:7547"}))
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(ValidationAppError):
        await tr069_service.update_settings(
            SimpleNamespace(), {"enabled": "false"}, user)
    with pytest.raises(ValidationAppError):
        await tr069_service.update_settings(
            SimpleNamespace(), {"nbi_url": 5}, user)


def test_tier3_vpn_settings_routes_password():
    cfg = vpn_service.validate_settings(
        {"enabled": True, "server_host": "", "port": "1194",
         "subnet": "10.198.198.0/24"})
    assert cfg["port"] == 1194
    for bad in ({"port": "banana"}, {"port": 70000}, {"port": True},
                {"enabled": "false"}):
        merged = {"enabled": True, "server_host": "", "port": 1194,
                  "subnet": "10.198.198.0/24"}
        merged.update(bad)
        with pytest.raises(ValidationAppError):
            vpn_service.validate_settings(merged)
    assert vpn_service._validate_routes(["10.0.0.0/24"]) == ["10.0.0.0/24"]
    for bad in (5, "10.0.0.0/24", {"route": "10.0.0.0/24"}):
        with pytest.raises(ValidationAppError):
            vpn_service._validate_routes(bad)
    with pytest.raises(ValidationAppError):
        vpn_service._validate_username(5)
    assert vpn_service._validate_vpn_password("rahasia1") == "rahasia1"
    for bad in ("x" * 129, "abc def", "abc\x00def", 123456, None):
        with pytest.raises(ValidationAppError):
            vpn_service._validate_vpn_password(bad)


# --- A7-A9: temuan penjelajah router/skema ------------------------------------


def test_a_route_port_uplink_ber_slash():
    from starlette.routing import Match

    from app.main import app

    route = next(r for r in app.routes
                 if getattr(r, "name", None) == "set_port_config")
    assert "{port:path}" in route.path
    match, scope = route.matches(
        {"type": "http", "method": "POST",
         "path": "/api/olts/1/interfaces/gei_1/5/1/config",
         "headers": []})
    assert match == Match.FULL
    assert scope["path_params"]["port"] == "gei_1/5/1"


def test_a_skema_respons_toleran_baris_warisan():
    import ipaddress

    pool = IpPoolOut(id=1, name="Pool Lama", cidr="2001:db8::/32",
                     kind="wan", olt_id=None, gateway="2001:db8::1",
                     note=None, total_addresses=0, used_addresses=0,
                     free_addresses=0, next_free_ip=None)
    assert pool.cidr == "2001:db8::/32"
    acl = RemoteAclOut(id=1, name="ACL Lama", cidr="2001:db8::/32",
                       purpose="wan", olt_id=None, note=None)
    assert acl.cidr == "2001:db8::/32"
    voip = VoipProfileOut(id=1, name="VoIP Lama",
                          sip_server="sip lama", sip_port=5060,
                          codecs=["G.999"], olt_id=None,
                          is_default=False, note=None)
    assert voip.codecs == ["G.999"]
    preset = OnuPresetOut(id=1, owner_id=1, name="Preset Lama",
                          onu_type_id=1, vlan=100,
                          download_profile=None, upload_profile=None,
                          onu_mode="aneh", wan_mode="dhcp",
                          zone_id=None, splitter_id=None)
    assert preset.onu_mode == "aneh"
    olt = OltOut.model_validate(SimpleNamespace(
        id=1, name="OLT Lama", host=ipaddress.IPv6Address("2001:db8::1"),
        vendor="zte", model="C320", firmware_version=None,
        cli_protocol="ssh", cli_port=22, cli_username="x",
        snmp_port=161, snmp_version="2c", pon_port_count=0,
        max_onu_per_port=128, location=None, status="online",
        last_sync_at=None, health_cli_at=None, health_snmp_at=None,
        last_error=None, is_active=True, owner_id=1))
    assert olt.host == "2001:db8::1"
    assert olt.cli_username == "********"
    quick = OltQuickSearchOut(
        id=1, name="OLT Lama", host=ipaddress.IPv6Address("2001:db8::1"),
        model="C320", status="online")
    assert quick.host == "2001:db8::1"


def test_a_pool_ipv6_warisan_tidak_meledak():
    import ipaddress

    pool = SimpleNamespace(id=1, name="Pool Lama", cidr="2001:db8::/32",
                           kind="wan", olt_id=None, gateway=None,
                           note=None)
    used = network_master_service._used_from_index(
        pool, {}, [ipaddress.IPv4Address("192.0.2.1")])
    assert used == set()
    out = network_master_service._pool_out(pool, used)
    assert out.cidr == "2001:db8::/32"
    assert out.next_free_ip is None
    assert out.total_addresses == 2 ** 96


def test_a_onu_teks_opsional_bersih_di_skema():
    from pydantic import ValidationError

    body = OnuInfoBody(address=" ", phone=" ", contact="  Budi ",
                       external_id=" ")
    assert body.address is None
    assert body.phone is None
    assert body.contact == "Budi"
    assert body.external_id is None
    with pytest.raises(ValidationError):
        OnuInfoBody(customer_id="a\nb")
    with pytest.raises(ValidationError):
        OnuInfoBody(customer_id="   ")
    auth = AuthorizeBody(
        olt_id=1, serial_number="ZTEG12345678", customer_id="CUST-1",
        customer_name="Budi", address=" ", phone=" ")
    assert auth.address is None and auth.phone is None
    with pytest.raises(ValidationError):
        AuthorizeBody(
            olt_id=1, serial_number="ZTEG12345678",
            customer_id="a\nb", customer_name="Budi")


def test_a_ntp_token_maks_255():
    from pydantic import ValidationError

    assert OltSettingsUpdate(ntp_servers=["pool.ntp.org"]).ntp_servers == [
        "pool.ntp.org"]
    with pytest.raises(ValidationError):
        OltSettingsUpdate(ntp_servers=["x" * 256])


def test_a_filter_multi_id_gema_terbatas():
    with pytest.raises(ValidationAppError) as excinfo:
        onu_service._validate_search_filters(
            sort="serial", signal=None, vlan_ids=["x" * 5000])
    message = str(excinfo.value)
    assert len(message) < 200
    assert "x" * 100 not in message
    with pytest.raises(ValidationAppError) as excinfo:
        onu_service._validate_search_filters(
            sort="serial", signal=None, olt_id="y" * 5000)
    assert "y" * 100 not in str(excinfo.value)


def test_a_catchall_head_options_404():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/api/tidak-ada").status_code == 404
    assert client.head("/api/tidak-ada").status_code == 404
    assert client.options("/api/tidak-ada").status_code == 404


# --- B2/B3: hitungan parsial, heartbeat, segmen PON ----------------------------


async def test_b_delete_batched_progress_dan_heartbeat(monkeypatch):
    monkeypatch.setattr(graph_data_service, "BATCH", 2)
    calls = {"n": 0}

    async def _execute(stmt):
        calls["n"] += 1
        if calls["n"] == 1:
            # SELECT kunci batch pertama (kursor B325-2).
            return SimpleNamespace(all=lambda: [
                (1, datetime.now(UTC), 10),
                (2, datetime.now(UTC), 10)])
        if calls["n"] == 2:
            return SimpleNamespace(rowcount=2)
        raise RuntimeError("batch gagal")

    db = SimpleNamespace(execute=_execute, commit=AsyncMock())
    progress = {"total": 0}
    heartbeat = AsyncMock()
    with pytest.raises(RuntimeError):
        await graph_data_service._delete_batched(
            db, graph_data_service.MODELS["traffic"], [],
            progress=progress, heartbeat=heartbeat)
    assert progress["total"] == 2
    assert db.commit.await_count == 1
    heartbeat.assert_awaited_once()


async def test_b_delete_batched_by_olt_progress_parsial(monkeypatch):
    monkeypatch.setattr(graph_data_service, "BATCH", 2)
    calls = {"n": 0}

    async def _execute(stmt):
        calls["n"] += 1
        if calls["n"] == 1:
            # SELECT kunci batch pertama (kursor B325-2).
            return SimpleNamespace(all=lambda: [
                (1, datetime.now(UTC), 10),
                (2, datetime.now(UTC), 10)])
        if calls["n"] == 2:
            return [(7, 2)]
        raise RuntimeError("batch gagal")

    db = SimpleNamespace(execute=_execute, commit=AsyncMock())
    progress = {"total": 0, "per_olt": {}}
    with pytest.raises(RuntimeError):
        await graph_data_service._delete_batched_by_olt(
            db, graph_data_service.MODELS["traffic"], [],
            progress=progress)
    assert progress == {"total": 2, "per_olt": {7: 2}}


async def test_b_purge_melaporkan_hitungan_parsial(monkeypatch):
    retention = SimpleNamespace(
        **{kind: (1 if kind == "traffic" else 0)
           for kind in graph_data_service.MODELS})
    monkeypatch.setattr(graph_data_service, "get_retention",
                        AsyncMock(return_value=retention))
    monkeypatch.setattr(graph_data_service, "_write_dirty_marker",
                        AsyncMock(return_value="kunci"))
    invalidate = {"n": 0}
    monkeypatch.setattr(
        graph_data_service, "_invalidate_stats_counts",
        lambda: invalidate.__setitem__("n", invalidate["n"] + 1))

    async def _fake_delete(db, model, conds, progress=None, heartbeat=None):
        progress["total"] = 5
        raise RuntimeError("batch gagal")

    monkeypatch.setattr(graph_data_service, "_delete_batched", _fake_delete)
    db = SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())
    purged = await graph_data_service.purge_expired(db)
    assert purged["traffic"] == 5
    assert invalidate["n"] == 1


async def test_b_delete_range_log_parsial_memuat_kind_gagal(monkeypatch):
    monkeypatch.setattr(graph_data_service, "_write_dirty_marker",
                        AsyncMock(return_value="kunci"))
    monkeypatch.setattr(graph_data_service, "_onu_ids",
                        AsyncMock(return_value=None))
    monkeypatch.setattr(graph_data_service, "_materialize_onu_ids",
                        AsyncMock(return_value=None))
    log = AsyncMock()
    monkeypatch.setattr(graph_data_service.activity_log_repo,
                        "log_activity", log)

    async def _fake_delete(db, model, conds, progress=None, heartbeat=None):
        progress["total"] = 3
        progress["per_olt"] = {7: 3}
        raise RuntimeError("batch gagal")

    monkeypatch.setattr(graph_data_service, "_delete_batched_by_olt",
                        _fake_delete)
    body = SimpleNamespace(
        kinds=["traffic"], confirm=True, date_from=date(2026, 12, 1),
        date_to=date(2026, 12, 2), olt_id=None, onu_serial=None)
    db = SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())
    user = SimpleNamespace(id=1, role="superadmin")
    with pytest.raises(RuntimeError):
        await graph_data_service.delete_range(db, body, user)
    after = log.call_args.kwargs["after"]
    assert after["deleted"] == {"traffic": 3}
    assert after["total"] == 3
    assert after["partial"] is True


async def test_b_pon_segments_urutan_sql_deterministik():
    import re
    from datetime import UTC, datetime, timedelta

    from sqlalchemy.dialects import postgresql

    start = datetime(2026, 12, 7, tzinfo=UTC)
    end = start + timedelta(hours=2)
    statements = []
    # Urutan statement putaran 147: penyumbang pernah, probe
    # keadaan awal lateral, batas. Hasil execute mendukung
    # iterasi baris dan scalars().all() penyumbang.
    results = [[1], [(1, start - timedelta(minutes=30), 0)], []]

    class _Rows:
        def __init__(self, rows):
            self._rows = list(rows)

        def __iter__(self):
            return iter(self._rows)

        def scalars(self):
            rows = self._rows
            return SimpleNamespace(all=lambda: list(rows))

        def all(self):
            return list(self._rows)

    async def _execute(stmt):
        statements.append(stmt)
        return _Rows(results.pop(0))

    db = SimpleNamespace(execute=_execute)
    segments = await graph_data_service._pon_segments(
        db, "raw", (1, 1, []), [1], start, end, contributors=[1])
    assert segments == {}
    initial_sql = str(statements[1].compile(dialect=postgresql.dialect()))
    boundary_sql = str(statements[2].compile(dialect=postgresql.dialect()))
    # ts DESC + penanda DESC pada keadaan awal (probe lateral
    # putaran 147 tetap penentu seri yang sama).
    assert initial_sql.count("DESC") >= 2
    assert "LATERAL" in initial_sql
    # lag dan batas akhir mengurutkan (ts, flag): 0 sebelum 1.
    assert len(re.findall(r"\.ts, \w+\.flag", boundary_sql)) >= 2


# --- G1: gerbang peran + payload_id pintu service ------------------------------


async def test_g1_user_create_role_user_ditolak():
    from app.schemas.user import UserCreate

    actor = SimpleNamespace(id=9, role="user", admin_id=1)
    with pytest.raises(ForbiddenError):
        await user_service.create_user(
            SimpleNamespace(),
            UserCreate(username="budi01", full_name="Budi",
                       password="rahasia123", role="admin"),
            actor)


async def test_g1_olt_create_role_user_ditolak():
    from app.schemas.olt import OltCreate

    user = SimpleNamespace(id=9, role="user", admin_id=1)
    with pytest.raises(ForbiddenError):
        await olt_service.create_olt(
            SimpleNamespace(),
            OltCreate(name="OLT Uji", host="192.0.2.1",
                      cli_username="x", cli_password="y",
                      snmp_community="public"),
            user)


async def test_g1_tr069_vpn_superadmin_saja(monkeypatch):
    admin = SimpleNamespace(id=2, role="admin", admin_id=None)
    with pytest.raises(ForbiddenError):
        await tr069_service.create_profile(
            SimpleNamespace(), _profile_body(), admin)
    with pytest.raises(ForbiddenError):
        await tr069_service.update_settings(
            SimpleNamespace(), {"enabled": True}, admin)
    with pytest.raises(ForbiddenError):
        await vpn_service.create_tunnel(
            SimpleNamespace(),
            {"username": "mikrotik-9", "password": "rahasia1",
             "routes": []},
            admin)
    # Aktor lima kolom load_actor (putaran 593).
    db = SimpleNamespace(execute=AsyncMock(return_value=SimpleNamespace(
        first=lambda: (2, "admin", None, None, True))))
    with pytest.raises(ForbiddenError):
        await vpn_service.update_settings(db, {"port": 1195}, 2)


async def test_g1_onu_type_dan_master_manager_saja():
    from app.schemas.master_data import OnuTypeCreate

    admin = SimpleNamespace(id=2, role="admin", admin_id=None)
    with pytest.raises(ForbiddenError):
        await master_data_service.create_onu_type(
            SimpleNamespace(), OnuTypeCreate(name="F609"), admin)
    user = SimpleNamespace(id=9, role="user", admin_id=1)
    with pytest.raises(ForbiddenError):
        await vlan_service.create_vlan(SimpleNamespace(), object(), user)
    with pytest.raises(ForbiddenError):
        await speed_profile_service.create_profile(
            SimpleNamespace(), object(), user)
    with pytest.raises(ForbiddenError):
        await network_master_service.create_ip_pool(
            SimpleNamespace(), object(), user)


async def test_g1_payload_id_pintu_service():
    manager = SimpleNamespace(id=1, role="admin", admin_id=None)
    superadmin = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    db = SimpleNamespace(get=AsyncMock(return_value=None),
                         scalar=AsyncMock(return_value=None))
    with pytest.raises(ValidationAppError):
        await olt_service.get_olt(db, True, manager)
    with pytest.raises(ValidationAppError):
        await user_service.get_user(db, True, manager)
    with pytest.raises(ValidationAppError):
        await tr069_service.update_profile(db, True, {}, superadmin)
    with pytest.raises(ValidationAppError):
        await vpn_service.update_tunnel(db, True, {}, superadmin)
    with pytest.raises(ValidationAppError):
        await master_data_service.get_onu_type(db, True)
    with pytest.raises(ValidationAppError):
        await vlan_service._get_scoped(db, True, manager)
    with pytest.raises(ValidationAppError):
        await speed_profile_service._get(db, True, manager)
    with pytest.raises(ValidationAppError):
        await network_master_service.update_ip_pool(
            db, True, object(), manager)
    db.get.assert_not_called()
    db.scalar.assert_not_called()


# --- Perbaikan temuan tes DB server putaran 115 ---------------------------------
# Dua cacat hanya terlihat di jalur DB nyata (tes unit memakai fake):
# with_for_share() tidak ada di SQLAlchemy 2 (FOR SHARE = with_for_update
# (read=True)) dan select belum diimpor di _check_pon_capacity_floor.
# Tes unit ini memaku bentuk pernyataan terkunci supaya regresi tertangkap
# tanpa Postgres.


async def test_s8_kunci_preset_terkompilasi_for_share():
    from sqlalchemy.dialects import postgresql

    captured = []
    # Putaran 320 A1: baris terkunci membawa olt_id untuk
    # penilaian ulang keanggotaan scope; None = profil global.
    results = [[(1, "20M")], [("20M", True, None)],
               [(7, "service")], [("service", True, None)]]

    async def fake_execute(stmt):
        captured.append(stmt)
        return results.pop(0)

    db = SimpleNamespace(
        get=AsyncMock(return_value=SimpleNamespace(is_active=True)),
        # Putaran 274: baris tipe ONU dibaca terkunci FOR SHARE
        # lewat scalar, bukan db.get lagi.
        scalar=AsyncMock(return_value=SimpleNamespace(is_active=True)),
        execute=fake_execute)
    body = SimpleNamespace(
        onu_mode="routing", wan_mode="dhcp", onu_type_id=1,
        zone_id=None, splitter_id=None, download_profile="20M",
        upload_profile=None, vlan=100)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    await master_data_service._validate_preset_refs(db, body, user)
    assert len(captured) == 4
    for lock_stmt in (captured[1], captured[3]):
        sql = str(lock_stmt.compile(dialect=postgresql.dialect()))
        assert "FOR SHARE" in sql


async def test_s10_lantai_kapasitas_default_mengunci_pon_for_update(monkeypatch):
    from sqlalchemy.dialects import postgresql

    captured = []

    async def fake_execute(stmt):
        captured.append(stmt)
        return []

    monkeypatch.setattr(olt_service.olt_repo, "pon_capacity_rows",
                        AsyncMock(return_value=[]))
    db = SimpleNamespace(execute=fake_execute)
    await olt_service._check_pon_capacity_floor(
        db, SimpleNamespace(id=5), new_default=64)
    assert len(captured) == 1
    sql = str(captured[0].compile(dialect=postgresql.dialect()))
    assert "FOR UPDATE" in sql
