"""Putaran 184 (rotasi A/B).

A184-1: token host server SIP dan server NTP menerima host
mustahil (999.999.999.999, sip;evil, a/b): gerbang lama hanya
menolak spasi/karakter kontrol. Kini diValue definisi bersama
core.ipv4.normalize_host_token (bentuk IPv4 wajib unicast sah,
nama host per label, loopback is rejected karena dihubungi ONU/OLT),
definisi yang sama dengan host publik VPN.

A184-2: host URL layanan TR-069 is not dinilai: urlsplit
menerima 999.999.999.999, 224.0.0.5, 0.0.0.0, a;b, -bad-, dan
a..b sebagai hostname terisi. URL ACS profil dikirim ke ONU,
jadi host mustahil tersimpan lalu push mengirim URL yang tidak
pernah menjawab. Kini host diValue definisi bersama yang sama;
loopback/link-local is rejected for URL ACS profiles but tetap
sah for URL pengaturan NBI/CWMP server-side.

B184-1: check constraint DB (migrasi e2130a000035) menegakkan
rentang yang selama ini only dijaga gerbang tulis aplikasi:
snmp_version, VLAN/gemport, speed profil, jumlah port
katalog, slot/port PON, penghitung percobaan job, koordinat
berpasangan, dan rentang optik ONU + histori signal.
"""

import importlib.util
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.core.ipv4 import StaticIpv4Error, normalize_host_token
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.models.vlan import Vlan
from app.schemas.network_masters import VoipProfileIn
from app.schemas.olt_settings import OltSettingsUpdate
from app.services import tr069_service, vpn_service

_BAD_HOSTS = [
    "999.999.999.999", "224.0.0.5", "0.0.0.0", "255.255.255.255",
    "240.0.0.1", "127.0.0.1", "sip;evil", "a/b", "-bad-", "a..b",
    "a_b.example", "sip server", "host:5060", "http://x.example",
    "a" * 64 + ".example", "",
]
_GOOD_HOSTS = [
    "sip.example.id", "pool.ntp.org", "acs", "10.0.0.50",
    "192.0.2.10", "198.51.100.7", "a-1.example.co.id",
]


# --- A184-1: definisi bersama token host ---------------------------

@pytest.mark.parametrize("host", _BAD_HOSTS)
def test_a184_host_token_mustahil_ditolak(host):
    with pytest.raises(StaticIpv4Error):
        normalize_host_token(host, "Server uji", allow_loopback=False)


@pytest.mark.parametrize("host", _GOOD_HOSTS)
def test_a184_host_token_sah_diterima(host):
    assert normalize_host_token(
        host, "Server uji", allow_loopback=False) == host


def test_a184_host_token_loopback_tergantung_pemanggil():
    assert normalize_host_token(
        "127.0.0.1", "Server uji", allow_loopback=True) == "127.0.0.1"
    assert normalize_host_token(
        "localhost", "Server uji", allow_loopback=True) == "localhost"
    with pytest.raises(StaticIpv4Error):
        normalize_host_token("127.0.0.1", "Server uji",
                             allow_loopback=False)
    with pytest.raises(StaticIpv4Error):
        normalize_host_token("localhost", "Server uji",
                             allow_loopback=False)
    with pytest.raises(StaticIpv4Error):
        normalize_host_token("acs.localhost", "Server uji",
                             allow_loopback=False)


@pytest.mark.parametrize("host", ["999.999.999.999", "sip;evil", "a/b",
                                  "224.0.0.5", "127.0.0.1", "-bad-"])
def test_a184_sip_server_mustahil_ditolak(host):
    with pytest.raises(ValidationError):
        VoipProfileIn(name="V", sip_server=host)


@pytest.mark.parametrize("host", ["sip.example.id", "10.0.0.50",
                                  "192.0.2.10"])
def test_a184_sip_server_sah_diterima(host):
    assert VoipProfileIn(name="V", sip_server=host).sip_server == host


@pytest.mark.parametrize("host", ["999.999.999.999", "a;b", "-x-",
                                  "224.0.0.5", "127.0.0.1", "a..b"])
def test_a184_ntp_server_mustahil_ditolak(host):
    with pytest.raises(ValidationError):
        OltSettingsUpdate(ntp_servers=[host])


def test_a184_ntp_server_sah_diterima_dan_didedup():
    upd = OltSettingsUpdate(
        ntp_servers=[" pool.ntp.org ", "pool.ntp.org", "10.0.0.1"])
    assert upd.ntp_servers == ["pool.ntp.org", "10.0.0.1"]


def test_a184_host_vpn_tetap_dinilai_definisi_bersama():
    base = {"enabled": True, "port": 1194, "subnet": "10.198.198.0/24"}
    with pytest.raises(ValidationAppError):
        vpn_service.validate_settings(
            {**base, "server_host": "999.999.999.999"})
    out = vpn_service.validate_settings(
        {**base, "server_host": "smartolt.netbackup.my.id"})
    assert out["server_host"] == "smartolt.netbackup.my.id"


# --- A184-2: host URL layanan TR-069 -------------------------------

@pytest.mark.parametrize("url", [
    "http://999.999.999.999:7547", "http://224.0.0.5:7547",
    "http://0.0.0.0:7547", "http://a;b:7547", "http://-bad-:7547",
    "http://a..b:7547", "http://a_b:7547", "http://[ff02::1]:7547",
    "http://[::]:7547",
])
def test_a184_url_host_mustahil_ditolak(url):
    with pytest.raises(ValidationAppError):
        tr069_service._validate_service_url(url, "ACS")


@pytest.mark.parametrize("url", [
    "http://10.198.198.1:7547", "http://acs.mamura.net.id:9090",
    "https://acs.example.com:7547", "http://[2001:db8::1]:7547",
])
def test_a184_url_acs_profil_sah_diterima(url):
    tr069_service._validate_service_url(url, "ACS", allow_loopback=False)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:7547", "http://[::1]:7547",
    "http://[fe80::1]:7547",
])
def test_a184_url_acs_loopback_linklocal_ditolak(url):
    with pytest.raises(ValidationAppError):
        tr069_service._validate_service_url(
            url, "ACS", allow_loopback=False)


def test_a184_url_pengaturan_loopback_tetap_sah():
    # NBI server-side dan CWMP bawaan adalah loopback sah.
    tr069_service._validate_service_url("http://127.0.0.1:7559", "NBI")
    tr069_service._validate_service_url("http://127.0.0.1:7547", "CWMP")
    tr069_service._validate_service_url("http://[::1]:7559", "NBI")


# --- B184-1: constraint model = migrasi, satu head -----------------

def _migration_checks():
    # Paket lokal alembic/ menutupi paket alembic terpasang saat
    # tes jalan dari backend/, jadi `from alembic import op` di
    # berkas migrasi tidak bisa diimpor langsung: pasang stub op
    # sebelum exec (pola tes lama membaca revisi via regex).
    import sys
    import types

    path = (Path(__file__).resolve().parent.parent / "alembic" /
            "versions" / "e2130a000035_check_constraints_ranges_coords.py")
    stub = types.ModuleType("alembic")
    stub.op = SimpleNamespace()
    saved = sys.modules.get("alembic")
    sys.modules["alembic"] = stub
    try:
        spec = importlib.util.spec_from_file_location("mig035", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        if saved is not None:
            sys.modules["alembic"] = saved
        else:
            del sys.modules["alembic"]
    return {(table, name): " ".join(cond.split())
            for table, name, cond in module._CHECKS}


def test_b184_model_memuat_semua_constraint_migrasi():
    from app.core.db import Base
    import app.models  # noqa: F401  (memuat semua tabel)

    expected = _migration_checks()
    assert len(expected) == 22
    found = {}
    for table in Base.metadata.tables.values():
        for constraint in table.constraints:
            key = (table.name, constraint.name)
            if key in expected:
                found[key] = " ".join(str(constraint.sqltext).split())
    assert found == expected


def test_b184_satu_head_alembic():
    # Pola tes lama: revisi dibaca via regex karena paket lokal
    # alembic/ menutupi paket alembic terpasang.
    import re

    versions = (Path(__file__).resolve().parent.parent /
                "alembic" / "versions")
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        text_src = path.read_text()
        m = re.search(r'^revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            revisions.add(m.group(1))
        m = re.search(r'^down_revision[^\n=]*=\s*"([^"]+)"', text_src, re.M)
        if m:
            downs.add(m.group(1))
    assert revisions - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676


# --- B184-1: DB menolak nilai di luar rentang ----------------------

async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


async def _fixture(tag):
    async with SessionLocal() as db:
        user = User(username=f"t184_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"t184_{tag}", host="192.0.2.62", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  cli_port=27000 + int(tag, 16) % 8000,
                  pon_port_count=1, max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        ids = SimpleNamespace(user=user.id, olt=olt.id, pon=pon.id)
        await db.commit()
        return ids


async def _cleanup(ids):
    async with SessionLocal() as db:
        await db.execute(delete(Job).where(Job.olt_id == ids.olt))
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt))
        await db.execute(delete(Olt).where(Olt.id == ids.olt))
        await db.execute(delete(User).where(User.id == ids.user))
        await db.commit()


async def _expect_rejected(make_row):
    async with SessionLocal() as db:
        db.add(make_row())
        with pytest.raises(IntegrityError):
            await db.flush()
        await db.rollback()


@pytest.mark.asyncio
async def test_b184_db_menolak_nilai_di_luar_rentang():
    await _require_db()
    tag = _tag()
    ids = await _fixture(tag)
    try:
        await _expect_rejected(
            lambda: Vlan(vlan_id=5000, name=f"t184_{tag}"))
        await _expect_rejected(
            lambda: SpeedProfile(name=f"t184_{tag}", direction="download",
                                 speed_kbps=10))
        await _expect_rejected(
            lambda: OnuType(name=f"t184_{tag}", eth_ports=99))
        await _expect_rejected(
            lambda: PonPort(olt_id=ids.olt, slot=0, port=1))
        await _expect_rejected(
            lambda: Onu(olt_id=ids.olt, pon_port_id=ids.pon,
                        serial_number=f"T184{tag}TP",
                        temperature_c=999.0))
        # Optical Power artefak warisan tetap bisa tersimpan:
        # jalur baca menoleransinya (keputusan B184-1).
        async with SessionLocal() as db:
            db.add(Onu(olt_id=ids.olt, pon_port_id=ids.pon,
                       serial_number=f"T184{tag}RX", rx_power_dbm=5.0))
            await db.commit()
        await _expect_rejected(
            lambda: Onu(olt_id=ids.olt, pon_port_id=ids.pon,
                        serial_number=f"T184{tag}LL", latitude=-7.5))
        # Nilai sah tetap diterima.
        async with SessionLocal() as db:
            db.add(Onu(olt_id=ids.olt, pon_port_id=ids.pon,
                       serial_number=f"T184{tag}OK", rx_power_dbm=-22.5,
                       tx_power_dbm=2.0, latitude=-7.5, longitude=110.8))
            await db.commit()
        async with SessionLocal() as db:
            row = await db.scalar(select(Onu).where(
                Onu.serial_number == f"T184{tag}OK"))
            assert row is not None
    finally:
        await _cleanup(ids)
