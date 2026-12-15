"""Putaran 91 rotasi A (API) + B (lapisan data).

- A1: PortConfig auto_nego=enable dengan speed/duplex terisi
  sebelumnya diabaikan diam-diam oleh builder (early-return
  "negotiation auto"): API menjawab 202 dan job sukses seolah
  speed operator diterapkan. Field tak relevan on mode enable
  kini is rejected di builder (satu sumber aturan), sehingga enqueue
  menjawab 422 dan payload worker is not pernah memuatnya.
- A2: OltSettingsUpdate pasangan Value + flag clear_* yang
  kontradiktif (reject_below_dbm, max_igmp_channels,
  cli_enable_password, snmp_community_rw) sebelumnya salah satu
  menang diam-diam tergantung keadaan lama: Value baru bisa
  terhapus flag clear, or flag clear diabaikan karena nilai
  lama kosong. Pasangan kontradiktif kini 422 sebelum tulis apa
  pun. Frontend is not pernah mengirim keduanya (else-if).
- B1: FK onus.tr069_profile_id ON DELETE SET NULL adalah satu-
  satunya penyimpangan dari pola master lain (detach rujukan
  ONU ter-soft-delete + FK 409 jujur): balapan push-profil yang
  baru menempelkan profil di antara cek "masih dipakai" dan
  commit hapus membuat SET NULL melepas profil ONU aktif itu
  diam-diam. FK menjadi NO ACTION (migrasi e2130a000022),
  delete_profile mengosongkan rujukan baris terhapus dan
  memetakan pelanggaran FK/unik ke 409 spesifik; create/update
  profil memetakan nama/default duplikat ke 409 spesifik,
  not 409 generik handler global.
- B2: IP WAN statis duplikat: cek pemegang di worker TR-069 dan
  OMCI adalah cek-lalu-push-tanpa-serialisasi antarjob. Dua job
  set-params TR-069 (tanpa kunci CLI) for dua ONU berbeda
  bisa sama-sama lolos cek sebelum salah satu menulis DB, lalu
  sama-sama memasang IP yang sama. Jalur eksekusi kini memegang
  kunci advisory transaksi per (olt, vlan, ip) sebelum cek
  pemegang sampai commit tulis DB, pola yang sama dengan kunci
  anti-tumpuk job.
"""

import pathlib
import re
import uuid
from unittest.mock import MagicMock

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ValidationAppError
from app.drivers.zte_c320 import build_port_config_commands
from app.drivers.zte_onu_actions import CommandValidationError
from app.models.olt import Olt
from app.models.onu import Onu
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.olt_settings import OltSettingsUpdate
from app.services import olt_service, tr069_service
from app.services.onu_action_service import _reject_duplicate_static_wan_ip

# --------------------------------------------------------------- A1

def test_port_config_enable_dengan_speed_ditolak():
    with pytest.raises(CommandValidationError):
        build_port_config_commands("gei_1/1/1", "enable", "1000", None)


def test_port_config_enable_dengan_duplex_ditolak():
    with pytest.raises(CommandValidationError):
        build_port_config_commands("xgei_1/1/1", "enable", None, "full")


def test_port_config_enable_bersih_tetap_jalan():
    assert build_port_config_commands("gei_1/1/1", "enable", None, None) == [
        "interface gei_1/1/1", "negotiation auto", "exit"]


def test_port_config_disable_tetap_jalan():
    cmds = build_port_config_commands("gei_1/1/1", "disable", "100", "full")
    assert "speed 100" in cmds and "duplex full" in cmds


# --------------------------------------------------------------- A2

class _FakeDb:
    """Sesi palsu update_olt_settings: cukup for jalur tanpa
    perubahan koneksi (tanpa flush/commit sungguhan)."""

    def __init__(self):
        self.commits = 0
        self.rollbacks = 0

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def refresh(self, obj):
        pass

    async def flush(self):
        pass


def _fake_olt(**kw):
    olt = Olt(id=7, name="OLT Uji", host="192.0.2.7", vendor="zte",
              model="C320", cli_protocol="ssh", cli_port=22,
              cli_username="admin", snmp_version="2c", snmp_port=161,
              max_onu_per_port=128, owner_id=1, is_active=True)
    olt.settings = kw.pop("settings", {})
    for key, value in kw.items():
        setattr(olt, key, value)
    return olt


async def _run_settings(monkeypatch, olt, body):
    async def _get_olt(db, olt_id, user):
        return olt

    async def _log(*args, **kwargs):
        pass

    monkeypatch.setattr(olt_service, "get_olt", _get_olt)
    monkeypatch.setattr(olt_service, "log_activity", _log)
    user = User(id=1, username="uji", full_name="Uji",
                password_hash="x", role="superadmin")
    return await olt_service.update_olt_settings(
        _FakeDb(), olt.id, body, user)


@pytest.mark.parametrize("body", [
    OltSettingsUpdate(reject_below_dbm=-30.0, clear_reject_below=True),
    OltSettingsUpdate(max_igmp_channels=10, clear_max_igmp_channels=True),
    OltSettingsUpdate(cli_enable_password="baru",
                      clear_cli_enable_password=True),
    OltSettingsUpdate(snmp_community_rw="rwbaru",
                      clear_snmp_community_rw=True),
])
async def test_settings_nilai_dan_clear_kontradiktif_ditolak(
        monkeypatch, body):
    olt = _fake_olt(settings={"reject_below_dbm": -28.0,
                              "max_igmp_channels": 5})
    with pytest.raises(ValidationAppError):
        await _run_settings(monkeypatch, olt, body)
    # Tidak ada yang berubah: penolakan terjadi sebelum tulis apa pun.
    assert olt.settings == {"reject_below_dbm": -28.0,
                            "max_igmp_channels": 5}


async def test_settings_clear_saja_tetap_jalan(monkeypatch):
    olt = _fake_olt(settings={"reject_below_dbm": -28.0})
    out = await _run_settings(
        monkeypatch, olt, OltSettingsUpdate(clear_reject_below=True))
    assert out.reject_below_dbm is None


async def test_settings_nilai_saja_tetap_jalan(monkeypatch):
    olt = _fake_olt(settings={})
    out = await _run_settings(
        monkeypatch, olt, OltSettingsUpdate(reject_below_dbm=-30.0))
    assert out.reject_below_dbm == -30.0


# --------------------------------------------------------------- B2

class _PgFakeDb:
    """Sesi Postgres palsu: mencatat urutan kunci advisory dan
    query pemegang IP."""

    def __init__(self, holder=None):
        self.bind = MagicMock()
        self.bind.dialect.name = "postgresql"
        self.holder = holder
        self.events = []

    async def execute(self, stmt, params=None):
        self.events.append(("execute", str(stmt), params))
        return MagicMock()

    async def scalar(self, stmt, *args, **kwargs):
        self.events.append(("scalar", str(stmt), None))
        return self.holder


def _onu_stub():
    onu = Onu(id=11, olt_id=7, serial_number="ZTEG00000011")
    onu.wan_vlan = 100
    return onu


async def test_lock_static_wan_ip_mengunci_per_olt_vlan_ip():
    db = _PgFakeDb()
    await onu_repo.lock_static_wan_ip(db, 7, 100, "198.51.100.10")
    locks = [e for e in db.events if "pg_advisory_xact_lock" in e[1]]
    assert len(locks) == 1
    # Kunci per (olt, ip) sejak putaran 265: cek VLAN tak dikenal
    # wajib terserialkan dengan cek ber-VLAN eksplisit.
    assert locks[0][2]["key"] == \
        "nexfiber:static-wan-ip:7:198.51.100.10"


async def test_lock_static_wan_ip_non_postgres_dilewati():
    db = _PgFakeDb()
    db.bind.dialect.name = "sqlite"
    await onu_repo.lock_static_wan_ip(db, 7, 100, "198.51.100.10")
    assert db.events == []


async def test_reject_duplikat_jalur_eksekusi_mengunci_dulu():
    """Jalur eksekusi (lock=True): kunci advisory diambil SEBELUM
    query pemegang, supaya cek+push+tulis terserialisasi."""
    db = _PgFakeDb(holder=None)
    await _reject_duplicate_static_wan_ip(
        db, _onu_stub(),
        {"wan_mode": "static", "wan_ip": "198.51.100.10",
         "wan_vlan": 100},
        lock=True)
    kinds = [e[0] for e in db.events]
    assert kinds[0] == "execute" and "pg_advisory_xact_lock" in db.events[0][1]
    assert kinds[1] == "scalar"


async def test_reject_duplikat_tr069_jalur_eksekusi_mengunci_dulu():
    db = _PgFakeDb(holder=None)
    await tr069_service._reject_duplicate_static_wan_ip(
        db, _onu_stub(),
        {"wan_mode": "static", "wan_ip": "198.51.100.10",
         "wan_vlan": 100},
        lock=True)
    kinds = [e[0] for e in db.events]
    assert kinds[0] == "execute" and "pg_advisory_xact_lock" in db.events[0][1]
    assert kinds[1] == "scalar"


async def test_reject_duplikat_enqueue_tidak_mengunci():
    """Jalur enqueue (lock=False): tanpa kunci, cek cepat saja."""
    db = _PgFakeDb(holder="ZTEG00000099")
    with pytest.raises(Exception) as excinfo:
        await _reject_duplicate_static_wan_ip(
            db, _onu_stub(),
            {"wan_mode": "static", "wan_ip": "198.51.100.10",
             "wan_vlan": 100})
    assert "ZTEG00000099" in str(excinfo.value)
    assert all("pg_advisory_xact_lock" not in e[1] for e in db.events)


# --------------------------------------------------------------- B1

def test_fk_tr069_profile_tanpa_set_null():
    fk = next(iter(Onu.tr069_profile_id.property.columns[0].foreign_keys))
    assert fk.ondelete is None


def test_migrasi_fk_tr069_berantai():
    versions = pathlib.Path("alembic/versions")
    body = (versions / "e2130a000022_tr069_profile_fk.py").read_text()
    assert 'revision: str = "e2130a000022"' in body
    assert 'down_revision: Union[str, None] = "e2130a000021"' in body
    upgrade_body = body.split("def upgrade")[1].split("def downgrade")[0]
    assert "SET NULL" not in upgrade_body
    assert "_replace_fk(\"\")" in upgrade_body
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        text_body = path.read_text()
        rev = re.search(r'^revision(?:: str)? = "([^"]+)"', text_body, re.M)
        down = re.search(
            r'^down_revision(?:: Union\[str, None\])? = "([^"]+)"',
            text_body, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            downs.add(down.group(1))
    assert "e2130a000023" in downs
    assert "e2130a000024" in downs
    assert "e2130a000026" in downs
    assert "e2130a000028" in downs
    assert "e2130a000029" in downs
    assert "e2130a000040" in revisions - downs  # head indeks penutup sampler
    assert "e2130a000021" in downs


class _DupFlushDb:
    """Sesi palsu create_profile: flush meledak pelanggaran unik
    nama profil seperti Postgres."""

    def __init__(self, constraint):
        self.constraint = constraint

    def add(self, obj):
        pass

    async def flush(self):
        orig = MagicMock()
        orig.sqlstate = "23505"
        orig.diag.constraint_name = self.constraint
        raise IntegrityError("INSERT", {}, orig)

    async def rollback(self):
        pass

    async def execute(self, *args, **kwargs):
        return MagicMock()


async def test_create_profile_nama_duplikat_409_spesifik():
    user = User(id=1, username="uji", full_name="Uji",
                password_hash="x", role="superadmin")
    with pytest.raises(ConflictError) as excinfo:
        await tr069_service.create_profile(
            _DupFlushDb("uq_tr069_profiles_name"),
            {"name": "ACS Uji", "acs_url": "http://10.0.0.1:7547"},
            user)
    assert "name" in excinfo.value.message.lower()


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def test_delete_profile_detach_rujukan_onu_terhapus():
    """Profil yang only dirujuk ONU ter-soft-delete bisa dihapus
    dan rujukan baris terhapus dikosongkan dalam transaksi yang
    sama (pola master lain), not menabrak FK."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        admin = User(username=f"r91_{tag}", full_name="Uji",
                     password_hash="x", role="superadmin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"OLT R91 {tag}", host="192.0.2.91", vendor="zte",
                  model="C320", cli_protocol="ssh", cli_port=2291,
                  cli_username="admin", cli_password_enc=b"x",
                  snmp_community_enc=b"x", snmp_version="2c",
                  snmp_port=161, pon_port_count=16, max_onu_per_port=128,
                  owner_id=admin.id)
        db.add(olt)
        await db.flush()
        from app.models.olt import PonPort
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        profile = Tr069Profile(name=f"ACS R91 {tag}",
                               acs_url="http://10.0.0.1:7547")
        db.add(profile)
        await db.flush()
        from datetime import UTC, datetime
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id,
                  serial_number=f"ZTEGR91{tag}"[:16].upper(),
                  status="offline", config_state="success",
                  tr069_profile_id=profile.id,
                  deleted_at=datetime.now(UTC))
        db.add(onu)
        await db.commit()
        ids = (admin.id, olt.id, pon.id, profile.id, onu.id)
        try:
            await tr069_service.delete_profile(db, profile.id, admin)
            await db.refresh(onu)
            assert onu.tr069_profile_id is None
            assert await db.get(Tr069Profile, profile.id) is None
        finally:
            await db.rollback()
            for stmt in (
                    "DELETE FROM activity_logs WHERE user_id = :uid",
                    "DELETE FROM onus WHERE olt_id = :oid",
                    "DELETE FROM pon_ports WHERE olt_id = :oid",
                    "DELETE FROM tr069_profiles WHERE id = :pid",
                    "DELETE FROM olts WHERE id = :oid",
                    "DELETE FROM users WHERE id = :uid"):
                await db.execute(text(stmt), {
                    "uid": ids[0], "oid": ids[1], "pid": ids[3]})
            await db.commit()
