"""Putaran 322 backend rotasi A (API) + B (lapisan data) + kontrak 321.

Kontrak frontend 321-1: config-options kini berplafon
MASTER_LIST_MAX untuk VLAN dan profil kecepatan dengan penanda
vlans_truncated/speed_profiles_truncated, sama seperti
zone/splitter/tipe sejak putaran 296. Plafon VLAN dinilai atas
nomor efektif (dedup global/OLT), bukan baris mentah, dan
urutan repo menaruh baris OLT sebelum global senomor supaya
potongan plafon tidak menyisakan baris global sebagai baris
efektif.

Kontrak frontend 321-2: OltDetail membawa cards_invalid_count,
jumlah kartu JSONB yang dilewati sanitasi _cards_parsed, supaya
cards kosong tidak dibaca "belum terbaca" padahal kartu terbaca
tetapi tidak valid.

B322-3: _validate_user_vlan_target menerima target translate
berbaris nonaktif. Semua jalur pengikatan VLAN lain menolak
baris nonaktif dan dropdown hanya menawarkan baris aktif,
tetapi API langsung bisa menunjuk target yang dinonaktifkan
operator atau baris OLT yang push-nya belum pernah sukses,
dan baris OLT nonaktif membayangi baris global aktif senomor.
Target kini wajib aktif, dinilai ulang pada baris terkunci.

A322-1: token unduh VPN diturunkan hanya dari username,
sehingga ganti kata sandi tunnel tidak mencabut token lama
dan tunnel buat-ulang berusername sama menghidupkan token
lama. Derivasi kini memuat id tunnel + sidik ciphertext
kata sandi; token cert tunnel terhapus tidak sah lagi.

B322-1: validasi preset master menjalankan satu query
keanggotaan OLT per baris profil/VLAN terkunci (N+1).
Keanggotaan kini dinilai dari satu query IN per validasi.

B322-2: penjaga pindah splitter hanya memeriksa anak
langsung, sehingga rantai A -> B -> C lolos dipindah walau
cucu C terikat OLT lama. Konflik kini dinilai atas seluruh
turunan (CTE rekursif).

D322-1..9 (transport/parser zte_c320): serial unconfigured
terpotong terbaca sah dan scan mengaku utuh; fragmen tipe
baseinfo terbaca tipe utuh bila lanjutan wrap rusak bentuk;
baris smartgroup rusak terbaca bukan-anggota dan inversi
VLAN mengosongkan keanggotaan; indeks tcont/gemport SNMP 0
menang sebagai profil pelanggan; token Type/SIR baris
profil GPON tidak dinilai; baris community SNMP bermode
ganda dipilih diam-diam dan kata kunci struktur terbaca
nama; baris show processor tanpa jangkar akhir; banner
produk ZXA10 terbaca versi; kata protocol security-mgmt
tanpa batas token.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core import pagination
from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.models.olt import Olt
from app.models.user import User
from app.models.vlan import Vlan
from app.repositories import onu_repo
from app.schemas.olt import OltDetail
from app.services import olt_service, onu_action_service, vlan_service


async def _require_db() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres unreachable")


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


# ------------------------------------------------- kontrak 321-1: plafon

class _ConfigDb:
    """FakeDb config_options: egress kosong, daftar lain kosong."""

    async def execute(self, stmt, *_a, **_k):
        return iter([])


def _patch_config(monkeypatch, vlans, profiles):
    onu = SimpleNamespace(id=9, olt_id=3, pon_port_id=5, splitter_id=None)

    async def fake_onu_and_pon(db, onu_id, user):
        return onu, SimpleNamespace(id=5, slot=1, port=1)

    captured = {}

    async def fake_vlans(db, olt_id, scope, **kw):
        captured["vlan_limit"] = kw.get("limit")
        return vlans

    async def fake_profiles(db, olt_id, scope, **kw):
        captured["profile_limit"] = kw.get("limit")
        return profiles

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    monkeypatch.setattr(onu_action_service.onu_repo, "list_vlan_options",
                        fake_vlans)
    monkeypatch.setattr(onu_action_service.onu_repo,
                        "list_speed_profile_options", fake_profiles)
    monkeypatch.setattr(onu_action_service, "scope_olt_ids", lambda user: None)
    monkeypatch.setattr(onu_action_service, "owner_scope_id", lambda user: None)
    return captured


@pytest.mark.asyncio
async def test_contract322_config_options_plafon_dan_penanda(monkeypatch):
    monkeypatch.setattr(pagination, "MASTER_LIST_MAX", 2)
    vlans = [
        (1, 100, "GLOBAL-100", "management", None, {}),
        (2, 100, "OLT-100", "internet", 3, {}),
        (3, 200, "V200", "internet", 3, {}),
        (4, 300, "V300", "internet", None, {}),
    ]
    profiles = [
        (1, "P1", "download", 1000, "d1"),
        (2, "P2", "download", 2000, "d2"),
        (3, "P3", "download", 3000, "d3"),
    ]
    captured = _patch_config(monkeypatch, vlans, profiles)
    out = await onu_action_service.config_options(
        _ConfigDb(), 9, SimpleNamespace())
    # Plafon diteruskan ke repo: VLAN 2*cap baris mentah
    # (cap = MASTER_LIST_MAX + 1), profil cap.
    assert captured["vlan_limit"] == 6
    assert captured["profile_limit"] == 3
    # Tiga nomor efektif > plafon 2: terpotong pada nomor
    # efektif terurut, baris OLT 100 tetap yang efektif.
    assert out["vlans_truncated"] is True
    assert [v["number"] for v in out["vlans"]] == [100, 200]
    assert out["vlans"][0]["name"] == "OLT-100"
    assert out["speed_profiles_truncated"] is True
    assert [p["id"] for p in out["speed_profiles"]] == [1, 2]


@pytest.mark.asyncio
async def test_contract322_config_options_tanpa_potong_penanda_false(monkeypatch):
    monkeypatch.setattr(pagination, "MASTER_LIST_MAX", 5)
    vlans = [
        (1, 100, "GLOBAL-100", "management", None, {}),
        (2, 100, "OLT-100", "internet", 3, {}),
    ]
    captured = _patch_config(monkeypatch, vlans, [])
    out = await onu_action_service.config_options(
        _ConfigDb(), 9, SimpleNamespace())
    assert captured["vlan_limit"] == 12
    # Dua baris mentah satu nomor efektif: tidak terpotong.
    assert out["vlans_truncated"] is False
    assert out["speed_profiles_truncated"] is False
    assert [v["number"] for v in out["vlans"]] == [100]


@pytest.mark.asyncio
async def test_contract322_list_vlan_options_urutan_olt_dulu_dan_limit():
    await _require_db()
    tag = _tag()
    number = 3800 + (int(tag[:3], 16) % 200)
    ids = []
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r322{tag}", full_name=tag, password_hash="x",
                         role="admin", is_active=True)
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"r322-{tag}", host="192.0.2.122", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=admin.id,
                      pon_port_count=16, cli_port=36000 + int(tag[:3], 16) % 5000,
                      is_active=True)
            db.add(olt)
            await db.flush()
            glob = Vlan(olt_id=None, vlan_id=number, name=f"g{tag}",
                        type="internet", is_active=True)
            own = Vlan(olt_id=olt.id, vlan_id=number, name=f"o{tag}",
                       type="internet", is_active=True)
            db.add_all([glob, own])
            await db.flush()
            ids = [glob.id, own.id]
            await db.commit()
            rows = await onu_repo.list_vlan_options(db, olt.id, None)
            mine = [r for r in rows if r[1] == number]
            # Baris OLT mendahului global senomor walau id-nya
            # lebih besar: potongan plafon tidak menyisakan
            # global sebagai baris efektif.
            assert [r[0] for r in mine] == [own.id, glob.id]
            limited = await onu_repo.list_vlan_options(
                db, olt.id, None, limit=1)
            assert len(limited) == 1
            profiles = await onu_repo.list_speed_profile_options(
                db, olt.id, None, limit=1)
            assert len(profiles) <= 1
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Vlan).where(Vlan.id.in_(ids)))
            await db.execute(delete(Olt).where(Olt.name == f"r322-{tag}"))
            await db.execute(delete(User).where(User.username == f"r322{tag}"))
            await db.commit()


# ------------------------------------------------- kontrak 321-2: kartu

def test_contract322_cards_parsed_menghitung_yang_dilewati():
    cards, invalid = olt_service._cards_parsed(7, [
        {"slot": 1, "cfg_type": "ETTO"},
        {"slot": "bukan-int"},
        {"slot": True},
        "bukan-objek",
        {"slot": 2, "cfg_type": "SMXA"},
    ])
    assert [c.slot for c in cards] == [1, 2]
    assert invalid == 3
    # Bentuk lama _cards_out tetap menjawab daftar yang sama.
    assert [c.slot for c in olt_service._cards_out(7, [
        {"slot": 1}, {"slot": "x"}])] == [1]
    assert olt_service._cards_parsed(7, None) == ([], 0)
    assert olt_service._cards_parsed(7, []) == ([], 0)
    # Bentuk bukan list yang berisi: ada data kartu tidak sah.
    assert olt_service._cards_parsed(7, {"slot": 1}) == ([], 1)


def test_contract322_olt_detail_cards_invalid_count_default():
    assert OltDetail.model_fields["cards_invalid_count"].default == 0


# ---------------------------------------------------------------- B322-3

class _ScalarDb:
    def __init__(self, value):
        self.value = value
        self.stmts = []

    async def scalar(self, stmt):
        self.stmts.append(stmt)
        return self.value


@pytest.mark.asyncio
async def test_b322_3_target_nonaktif_ditolak_pada_baris_terkunci(monkeypatch):
    db = _ScalarDb(77)
    monkeypatch.setattr(
        onu_repo, "lock_vlan_share",
        AsyncMock(return_value=SimpleNamespace(id=77, is_active=False)))
    with pytest.raises(ValidationAppError):
        await vlan_service._validate_user_vlan_target(db, 5, 100, 200)
    sql = _sql(db.stmts[0])
    assert "is_active" in sql


@pytest.mark.asyncio
async def test_b322_3_target_aktif_lolos(monkeypatch):
    db = _ScalarDb(77)
    monkeypatch.setattr(
        onu_repo, "lock_vlan_share",
        AsyncMock(return_value=SimpleNamespace(id=77, is_active=True)))
    await vlan_service._validate_user_vlan_target(db, 5, 100, 200)


@pytest.mark.asyncio
async def test_b322_3_db_baris_olt_nonaktif_tidak_membayangi_global():
    await _require_db()
    tag = _tag()
    number = 3600 + (int(tag[:3], 16) % 200)
    ids = []
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r322b{tag}", full_name=tag, password_hash="x",
                         role="admin", is_active=True)
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"r322b-{tag}", host="192.0.2.123", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=admin.id,
                      pon_port_count=16, cli_port=37000 + int(tag[:3], 16) % 5000,
                      is_active=True)
            db.add(olt)
            await db.flush()
            glob = Vlan(olt_id=None, vlan_id=number, name=f"g{tag}",
                        type="internet", is_active=True)
            own = Vlan(olt_id=olt.id, vlan_id=number, name=f"o{tag}",
                       type="internet", is_active=False)
            db.add_all([glob, own])
            await db.flush()
            ids = [glob.id, own.id]
            await db.commit()
            # Baris OLT nonaktif (push belum sukses) tidak
            # membayangi global aktif: target sah lewat global.
            await vlan_service._validate_user_vlan_target(
                db, olt.id, number + 1, number)
            # Global dinonaktifkan juga: tidak ada target aktif.
            glob.is_active = False
            await db.commit()
            with pytest.raises(ValidationAppError):
                await vlan_service._validate_user_vlan_target(
                    db, olt.id, number + 1, number)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Vlan).where(Vlan.id.in_(ids)))
            await db.execute(delete(Olt).where(Olt.name == f"r322b-{tag}"))
            await db.execute(delete(User).where(
                User.username == f"r322b{tag}"))
            await db.commit()


# ---------------------------------------------------------------- A322-1

@pytest.mark.asyncio
async def test_a322_1_token_vpn_berputar_saat_password_berubah(monkeypatch):
    from app.models.vpn import VpnTunnel
    from app.services import vpn_service

    async def fake_api_token(_db, _cfg=None):
        return "token-induk-uji"

    monkeypatch.setattr(vpn_service, "api_token", fake_api_token)
    tunnel = VpnTunnel(id=7, username="mikrotik-7", password_enc=b"cipher-1")
    tok_old = await vpn_service.tunnel_token(None, tunnel)
    # Ganti kata sandi menulis ciphertext Fernet baru: token
    # lama tidak lagi cocok.
    tunnel.password_enc = b"cipher-2"
    tok_new = await vpn_service.tunnel_token(None, tunnel)
    assert tok_new != tok_old
    # Tunnel dibuat ulang berusername sama (id baru, ciphertext
    # sama sekalipun): token lama tidak hidup lagi.
    recreated = VpnTunnel(id=8, username="mikrotik-7",
                          password_enc=b"cipher-1")
    assert await vpn_service.tunnel_token(None, recreated) != tok_old


@pytest.mark.asyncio
async def test_a322_1_token_cert_tunnel_terhapus_tidak_sah(monkeypatch):
    from app.services import vpn_service

    async def fake_api_token(_db, _cfg=None):
        return "token-induk-uji"

    monkeypatch.setattr(vpn_service, "api_token", fake_api_token)

    class _Db:
        async def scalar(self, _stmt):
            return None  # tunnel sudah dihapus

    assert await vpn_service.token_ok_cert(
        _Db(), "mikrotik-7.key", "token-apa-pun") is False


# ---------------------------------------------------------------- B322-1

@pytest.mark.asyncio
async def test_b322_1_live_scoped_olt_ids_satu_query_dan_benar():
    await _require_db()
    from sqlalchemy import event

    from app.core.db import engine as _engine
    from app.services import master_data_service as md

    tag = _tag()
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r322c{tag}", full_name=tag,
                         password_hash="x", role="superadmin",
                         is_active=True)
            db.add(admin)
            await db.flush()
            olts = []
            for i in range(3):
                olt = Olt(name=f"r322c-{tag}-{i}", host=f"192.0.2.{130 + i}",
                          vendor="zte", model="C320", cli_username="x",
                          cli_password_enc=b"x", snmp_community_enc=b"x",
                          owner_id=admin.id, pon_port_count=16,
                          cli_port=38000 + int(tag[:3], 16) % 4000 + i,
                          is_active=True)
                db.add(olt)
                olts.append(olt)
            await db.flush()
            await db.commit()
            ids = [o.id for o in olts]

            count = {"n": 0}

            def _count(*_a):
                count["n"] += 1

            event.listen(_engine.sync_engine, "before_cursor_execute", _count)
            try:
                out = await md._live_scoped_olt_ids(db, ids, None)
            finally:
                event.remove(_engine.sync_engine, "before_cursor_execute",
                             _count)
            assert out == set(ids)
            assert count["n"] == 1
            # Scope mempersempit: hanya OLT di dalam scope.
            out = await md._live_scoped_olt_ids(db, ids, [ids[0]])
            assert out == {ids[0]}
            assert await md._live_scoped_olt_ids(db, [], None) == set()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Olt).where(
                Olt.name.like(f"r322c-{tag}%")))
            await db.execute(delete(User).where(
                User.username == f"r322c{tag}"))
            await db.commit()


# ---------------------------------------------------------------- B322-2

@pytest.mark.asyncio
async def test_b322_2_pindah_induk_ditolak_cucu_terikat_olt_lama():
    await _require_db()
    from app.core.exceptions import ConflictError
    from app.models.splitter import Splitter
    from app.services import master_data_service as md

    tag = _tag()
    try:
        async with SessionLocal() as db:
            admin = User(username=f"r322d{tag}", full_name=tag,
                         password_hash="x", role="superadmin",
                         is_active=True)
            db.add(admin)
            await db.flush()
            olts = []
            for i in range(2):
                olt = Olt(name=f"r322d-{tag}-{i}", host=f"192.0.2.{140 + i}",
                          vendor="zte", model="C320", cli_username="x",
                          cli_password_enc=b"x", snmp_community_enc=b"x",
                          owner_id=admin.id, pon_port_count=16,
                          cli_port=39000 + int(tag[:3], 16) % 4000 + i,
                          is_active=True)
                db.add(olt)
                olts.append(olt)
            await db.flush()
            a = Splitter(name=f"A{tag}", type="odc", olt_id=olts[0].id)
            db.add(a)
            await db.flush()
            b = Splitter(name=f"B{tag}", type="odc", parent_id=a.id)
            db.add(b)
            await db.flush()
            c = Splitter(name=f"C{tag}", type="odp", parent_id=b.id,
                         olt_id=olts[0].id)
            db.add(c)
            await db.flush()
            a_id, olt2_id = a.id, olts[1].id
            await db.commit()
            await db.refresh(a)
            await db.refresh(c)
            # Cucu C terikat OLT lama lewat induk tengah B yang
            # tidak terikat: pindah A ke OLT 2 ditolak.
            actor = SimpleNamespace(id=admin.id, role="superadmin",
                                    admin_id=None)
            with pytest.raises(ConflictError, match="descendants bound"):
                await md._check_refs(
                    db, {"olt_id": olt2_id}, actor, a_id, current=a)
            await db.rollback()
            await db.refresh(a)
            await db.refresh(c)
            # C dilepas ikatannya: pindah yang sama lolos.
            c.olt_id = None
            await db.commit()
            await db.refresh(a)
            await md._check_refs(
                db, {"olt_id": olt2_id}, actor, a_id, current=a)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Splitter).where(
                Splitter.name.like(f"%{tag}")))
            await db.execute(delete(Olt).where(
                Olt.name.like(f"r322d-{tag}%")))
            await db.execute(delete(User).where(
                User.username == f"r322d{tag}"))
            await db.commit()


# ---------------------------------------------------------------- D322-1

def test_d322_1_serial_uncfg_terpotong_tidak_terbaca_sah():
    from app.drivers.zte_c320 import _parse_unconfigured, _uncfg_unresolved

    sah = "gpon-onu_1/2/1:1  FHTTC19C447C  HG8145V5\n"
    rows = _parse_unconfigured(sah)
    assert [r.serial_number for r in rows] == ["FHTTC19C447C"]
    assert _uncfg_unresolved(sah, rows) == 0
    # Serial terpotong dua karakter: bentuk longgar lama
    # menerimanya dan scan mengaku utuh.
    potong = "gpon-onu_1/2/1:1  FHTTC19C44  HG8145V5\n"
    rows = _parse_unconfigured(potong)
    assert rows == []
    assert _uncfg_unresolved(potong, rows) == 1
    # Kolom serial hilang, tipe bergeser ke posisi serial.
    geser = "gpon-onu_1/2/1:1  HG8145V5\n"
    rows = _parse_unconfigured(geser)
    assert rows == []
    assert _uncfg_unresolved(geser, rows) == 1
    # Suffix bukan hex bukan serial GPON.
    nonhex = "gpon-onu_1/2/1:1  ABCDEFGH1234  HG8145V5\n"
    assert _parse_unconfigured(nonhex) == []


# ---------------------------------------------------------------- D322-2

def test_d322_2_lanjutan_wrap_rusak_bentuk_tipe_tidak_terbaca():
    from app.drivers.zte_c320 import _parse_onu_baseinfo

    row = "gpon-onu_1/2/1:1    ONU-type-et sn      SN:FHTTC19C447C"
    col = row.index("ONU-type-et")
    sah = _parse_onu_baseinfo(
        row + "\n" + " " * col + "h-4-pots-2-catv-0\n")
    assert sah[(2, 1, 1)] == (
        "FHTTC19C447C", "ONU-type-eth-4-pots-2-catv-0")
    # Lanjutan sejajar kolom persis tetapi dua token / token
    # berkarakter asing: fragmen induk bukan tipe utuh.
    for lanjutan in ("h-4-pots-2- EXTRA", "h-4-pots-2-!"):
        rusak = _parse_onu_baseinfo(
            row + "\n" + " " * col + lanjutan + "\n")
        assert rusak[(2, 1, 1)] == ("FHTTC19C447C", None), lanjutan
    # Lanjutan bergeser jauh dari kolom Type juga fragmen rusak.
    jauh = _parse_onu_baseinfo(
        row + "\n" + " " * (col + 8) + "h-4-pots-2-catv-0\n")
    assert jauh[(2, 1, 1)] == ("FHTTC19C447C", None)
    # Sampah berindentasi jauh di kiri kolom Type bukan
    # fragmen (D14-13 tetap berlaku): tipe induk utuh.
    kiri = _parse_onu_baseinfo(
        row + "\n" + " " * 10 + "GARBAGE\n")
    assert kiri[(2, 1, 1)] == ("FHTTC19C447C", "ONU-type-et")
    # Baris ONU berikutnya tanpa lanjutan: tipe induk utuh.
    berikut = _parse_onu_baseinfo(
        row + "\n"
        "gpon-onu_1/2/1:2    HG8145V5 sn      SN:FHTTC19C447D\n")
    assert berikut[(2, 1, 1)] == ("FHTTC19C447C", "ONU-type-et")
    assert berikut[(2, 1, 2)] == ("FHTTC19C447D", "HG8145V5")


# ---------------------------------------------------------------- D322-3

def test_d322_3_baris_smartgroup_rusak_inversi_tidak_terbaca():
    from app.drivers.zte_c320 import (
        invert_uplink_stanzas, parse_uplink_config)

    grup = ("interface smartgroup1\n"
            " smartgroup mode 802.3ad\n"
            " switchport vlan 100 tag\n"
            "exit\n")
    sah = ("interface gei_1/3/1\n"
           " smartgroup 1 mode active\n"
           "exit\n") + grup
    hasil = invert_uplink_stanzas(parse_uplink_config(sah))
    assert hasil is not None
    assert hasil[0] == {100: {"gei_1/3/1": "tagged"}}
    for rusak in ("smartgroup 1 mode activ",
                  "smartgroup 1 mode active extra",
                  "smartgroup 1 mode",
                  "smartgroup X mode active"):
        teks = ("interface gei_1/3/1\n"
                f" {rusak}\n"
                "exit\n") + grup
        stanzas = parse_uplink_config(teks)
        assert stanzas["gei_1/3/1"].get("vlan_unknown") is True, rusak
        assert invert_uplink_stanzas(stanzas) is None, rusak


# ---------------------------------------------------------------- D322-4

def test_d322_4_indeks_profil_nol_tidak_menang():
    from app.drivers.zte_c320 import pick_profile

    assert pick_profile(
        {"0": "BOGUS-10M", "1": "REAL-40M", "2": "VOIP-10M"}
    ) == "REAL-40M"
    assert pick_profile({"0": "BOGUS-10M"}) is None
    assert pick_profile({"99999": "BOGUS-10M"}) is None
    assert pick_profile(
        {"2": "VOIP-10M", "1": "REAL-40M"}) == "REAL-40M"


# ---------------------------------------------------------------- D322-5

def test_d322_5_token_domain_baris_profil_gpon_dinilai():
    from app.drivers.zte_c320 import (
        _parse_gpon_tcont_profiles, _parse_gpon_traffic_profiles)

    tcont_sah = ("Profile name :PAKET40-UP\n"
                 " 5 64 64 40000 x y\n")
    assert _parse_gpon_tcont_profiles(tcont_sah)[0].kbps == 40000
    tcont_rusak = ("Profile name :PAKET40-UP\n"
                   " 99 64 64 40000 x y\n")
    assert _parse_gpon_tcont_profiles(tcont_rusak)[0].kbps is None
    traffic_sah = ("Profile name :PAKET40-DN\n"
                   " 1000 40000 x y\n")
    assert _parse_gpon_traffic_profiles(traffic_sah)[0].kbps == 40000
    traffic_rusak = ("Profile name :PAKET40-DN\n"
                     " 50000 40000 x y\n")
    assert _parse_gpon_traffic_profiles(traffic_rusak)[0].kbps is None


# ---------------------------------------------------------------- D322-6

def test_d322_6_community_mode_ganda_dan_kata_kunci_ditolak():
    from app.drivers.zte_c320 import parse_snmp_community_lists

    sah = "snmp-server community SECRETX view allview rw\n"
    assert parse_snmp_community_lists(sah) == ([], ["SECRETX"])
    for rusak in ("snmp-server community SECRETX ro rw\n",
                  "snmp-server community SECRETX rw ro\n",
                  "snmp-server community view allview ro\n",
                  "snmp-server community acl allview ro\n"):
        assert parse_snmp_community_lists(rusak) == ([], []), rusak
    baca = "snmp-server community PUBLIK ro\n"
    assert parse_snmp_community_lists(baca) == (["PUBLIK"], [])


# ---------------------------------------------------------------- D322-7

def test_d322_7_baris_processor_token_rusak_tidak_terbaca():
    from app.drivers.zte_c320 import _parse_processor

    sah = "1 1 3 10% 20% 30% 1024 50%\n"
    assert _parse_processor(sah) == {3: (10.0, 50.0)}
    assert _parse_processor("1 1 3 10% 20% 30% 1024 50%9\n") == {}
    assert _parse_processor("1 1 3 10% 20% 30% 1024 50% EXTRA\n") == {}


# ---------------------------------------------------------------- D322-8

def test_d322_8_banner_zxa10_bukan_versi():
    from app.drivers.zte_c320 import _parse_software_version

    assert _parse_software_version("ZXA10 C320\nOLT#") is None
    assert _parse_software_version(
        "ZXA10 C320 V2.1.0\nOLT#") == "ZXA10 C320 V2.1.0"
    assert _parse_software_version(
        "Software version: V2.1.0\n") == "V2.1.0"


# ---------------------------------------------------------------- D322-9

def test_d322_9_protocol_security_mgmt_menuntut_token():
    from app.drivers.zte_c320 import _parse_onu_wan_remote

    def teks(baris: str) -> str:
        return ("pon-onu-mng gpon-onu_1/2/1:1\n"
                f" {baris}\n"
                "exit\n")

    sah = teks("security-mgmt 1 state enable mode forward protocol web")
    assert _parse_onu_wan_remote(sah) == {(2, 1, 1): True}
    for rusak in ("security-mgmt 1 state enable mode forward protocolx",
                  "security-mgmt 1 state enable mode forward protocol",
                  "security-mgmt 1 state enable mode discard protocol"):
        assert _parse_onu_wan_remote(teks(rusak)) == {}, rusak
