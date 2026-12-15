"""Putaran 51 (rotasi E kinerja + F tes, kebenaran lebih dulu).

1. Username VPN case-insensitive: indeks unik fungsional
   lower(username) sudah ada di model+migrasi+produksi; balapan dua
   pembuatan bersamaan yang menabrak indeks itu kini 409, not 500.
2. Karakter kontrol on kredensial PPPoE is rejected di pintu masuk
   (regex enqueue OMCI, skema authorize, validator TR-069 wan_mode),
   not is rejected builder belakangan.
3. mgmt_priority float/bool is rejected di builder CLI, service profil,
   dan skema (sebelumnya "pri True"/"pri 2.5" bisa masuk perintah,
   or terpotong diam-diam oleh int()).
4. Cadangan serial _id GenieACS: kecocokan token persis on segmen
   serial, not substring bebas.
5. float(sample.rx_power_dbm) tanpa penjaga: Value driver menyimpang
   menjadi tanpa bacaan + peringatan log, siklus is not crash.
6. Tes race deaktivasi Admin diperkuat di test_round16_1140_b.py
   (Barrier + penilaian keadaan akhir DB); is not diduplikasi di sini.
"""

import logging
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import ConflictError, ValidationAppError
from app.drivers.errors import CommandValidationError
from app.drivers.types import OpticalSample
from app.drivers.zte_onu_actions import build_tr069
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.models.vpn import VpnTunnel
from app.schemas.onu import AuthorizeBody
from app.schemas.tr069 import Tr069ProfileCreate, Tr069ProfileUpdate
from app.services import sync_service, tr069_service, vpn_service
from app.services.genieacs_service import GenieAcsClient
from app.services.onu_action_service import _PPPOE_PASS_RE, _prepare_onu_mode


# --- 1. VPN: indeks case-insensitive + balapan flush menjadi 409 ------------

def test_vpn_username_functional_unique_index_declared():
    idx = {i.name: i for i in VpnTunnel.__table__.indexes}
    uq = idx["uq_vpn_tunnels_username"]
    assert uq.unique
    assert str(list(uq.expressions)[0]).startswith(
        "translate(username,")  # lipatan ASCII, putaran 670


class _VpnRaceDb:
    """Sesi palsu: cek exists lolos (balapan), flush menabrak indeks."""

    def __init__(self):
        self.added = []
        self.rolled_back = False

    async def scalar(self, stmt):
        return None

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        raise IntegrityError(
            "INSERT INTO vpn_tunnels", {},
            Exception('duplicate key value violates unique constraint '
                      '"uq_vpn_tunnels_username"'))

    async def rollback(self):
        self.rolled_back = True


async def test_vpn_create_race_on_lower_username_index_is_conflict():
    db = _VpnRaceDb()
    with pytest.raises(ConflictError, match="already in use"):
        await vpn_service.create_tunnel(
            db, {"username": "Mikrotik-1", "password": "rahasia1",
                 "routes": []},
            SimpleNamespace(id=7, role="superadmin"))
    assert db.rolled_back


# --- 2. Karakter kontrol PPPoE ditolak di pintu masuk ------------------------

@pytest.mark.parametrize("password", [
    "abc\x00def", "abc\x01def", "abc\x1fdef", "abc\x7fdef",
    "abc\ndef", "abc\tdef", "a b", "a;b", "a?b", "",
])
def test_pppoe_pass_re_rejects_control_and_cli_breakers(password):
    assert not _PPPOE_PASS_RE.match(password)


@pytest.mark.parametrize("password", ["normal-1", "Sandi#Kuat_99", "a" * 64])
def test_pppoe_pass_re_accepts_normal_passwords(password):
    assert _PPPOE_PASS_RE.match(password)


def test_prepare_onu_mode_rejects_control_password_at_enqueue():
    onu = SimpleNamespace(wan_vlan=10)
    body = {"onu_mode": "routing", "wan_mode": "pppoe", "wan_vlan": 10,
            "pppoe_username": "pelanggan1", "pppoe_password": "abc\x01def",
            "wan_remote": False}
    with pytest.raises(ValidationAppError, match="PPPoE Password"):
        _prepare_onu_mode(onu, body)
    body["pppoe_password"] = "sandi-normal"
    payload = _prepare_onu_mode(onu, body)
    assert payload["pppoe_password"] == "sandi-normal"


def test_authorize_schema_rejects_control_pppoe_password():
    base = {"olt_id": 1, "serial_number": "HWTC12345678",
            "customer_id": "C1", "customer_name": "Customer"}
    with pytest.raises(Exception) as excinfo:
        AuthorizeBody(**base, pppoe_password="ab\x01cd")
    assert "pppoe_password" in str(excinfo.value)
    ok = AuthorizeBody(**base, pppoe_password="sandi-normal",
                       pppoe_username="pelanggan1")
    assert ok.pppoe_password == "sandi-normal"


def test_tr069_wan_mode_rejects_control_pppoe_credentials():
    fields = {"onu_mode": "routing", "wan_mode": "pppoe", "wan_vlan": 10,
              "pppoe_username": "pelanggan1", "pppoe_password": "abc\x7fdef"}
    with pytest.raises(ValidationAppError, match="control characters"):
        tr069_service._validate_wan_mode_fields(fields)
    fields["pppoe_password"] = "sandi-normal"
    fields["pppoe_username"] = "pel\x02anggan"
    with pytest.raises(ValidationAppError, match="control characters"):
        tr069_service._validate_wan_mode_fields(fields)
    fields["pppoe_username"] = "pelanggan1"
    tr069_service._validate_wan_mode_fields(fields)  # sah: tanpa galat


# --- 3. mgmt_priority: float/bool ditolak di semua lapisan -------------------

@pytest.mark.parametrize("value", [2.5, 2.0, True, False, "2", None, 8, -1])
def test_build_tr069_rejects_non_int_or_out_of_range_priority(value):
    with pytest.raises(CommandValidationError, match="0..7"):
        build_tr069(1, 1, 1, acs_url="http://acs", mgmt_vlan=100,
                    mgmt_priority=value)


@pytest.mark.parametrize("value", [0, 2, 7])
def test_build_tr069_accepts_int_priority(value):
    cmds = build_tr069(1, 1, 1, acs_url="http://acs", mgmt_vlan=100,
                       mgmt_priority=value)
    assert f"tr069-mgmt 1 tag pri {value} vlan 100" in cmds


@pytest.mark.parametrize("value", [2.5, 2.0, True, False])
def test_tr069_profile_schema_rejects_float_bool_priority(value):
    with pytest.raises(Exception):
        Tr069ProfileCreate(name="x", acs_url="http://acs", mgmt_priority=value)
    with pytest.raises(Exception):
        Tr069ProfileUpdate(mgmt_priority=value)


def test_tr069_profile_schema_accepts_int_priority():
    m = Tr069ProfileCreate(name="x", acs_url="http://acs", mgmt_priority=5)
    assert m.mgmt_priority == 5


@pytest.mark.parametrize("body", [
    {"mgmt_priority": 2.5}, {"mgmt_priority": True}, {"mgmt_priority": "abc"},
    {"mgmt_vlan": 100.5}, {"mgmt_vlan": False},
    {"periodic_inform_interval": 300.5}, {"periodic_inform_interval": "abc"},
])
def test_apply_profile_fields_rejects_non_int_numbers(body):
    p = Tr069Profile()
    with pytest.raises(ValidationAppError):
        tr069_service._apply_profile_fields(p, body, partial=True)


def test_apply_profile_fields_accepts_int_numbers():
    p = Tr069Profile()
    tr069_service._apply_profile_fields(
        p, {"mgmt_priority": 3, "mgmt_vlan": 100,
            "periodic_inform_interval": 600}, partial=True)
    assert (p.mgmt_priority, p.mgmt_vlan, p.periodic_inform_interval) == (3, 100, 600)


# --- 4. Serial _id GenieACS: token persis, bukan substring -------------------

def _client():
    return object.__new__(GenieAcsClient)


def test_serial_matches_id_segment_exact():
    c = _client()
    raw = {"_id": "D476EA-F660-ZTENQCPG2G19054"}
    assert c.serial_matches("ZTENQCPG2G19054", raw)
    assert c.serial_matches("ztenqcpG2g19054", raw)  # huruf tidak peka


@pytest.mark.parametrize("serial", [
    "TENQCPG2G19054",    # substring ekor serial device
    "ZTENQCPG2G1905",    # awalan serial device
    "ZTENQCPG2G190540",  # serial device adalah awalan serial ini
    "F660",              # token ProductClass, bukan serial
    "D476EA",            # token OUI, bukan serial
])
def test_serial_matches_rejects_substring_and_other_tokens(serial):
    c = _client()
    assert not c.serial_matches(serial, {"_id": "D476EA-F660-ZTENQCPG2G19054"})


def test_serial_matches_rejects_serial_inside_longer_hyphenated_serial():
    c = _client()
    # Serial device "XX-12345678": serial ONU "12345678" adalah token
    # ekornya, tetapi bukan segmen serial utuhnya.
    assert not c.serial_matches("12345678", {"_id": "ABCDEF-PC-XX-12345678"})
    assert c.serial_matches("XX-12345678", {"_id": "ABCDEF-PC-XX-12345678"})


def test_serial_matches_id_without_separators_and_serial_number_priority():
    c = _client()
    assert c.serial_matches("HWTC12345678", {"_id": "HWTC12345678"})
    # SerialNumber terbaca menang atas _id: device lain yang _id-nya
    # kebetulan cocok tidak boleh dipercaya.
    raw = {"_id": "D476EA-F660-ZTENQCPG2G19054",
           "InternetGatewayDevice": {"DeviceInfo": {
               "SerialNumber": {"_value": "SERIAL-LAIN-99"}}}}
    assert not c.serial_matches("ZTENQCPG2G19054", raw)


# --- 5. Sampel optik menyimpang tidak meng-crash siklus ----------------------

class _OpticalDriver:
    def __init__(self, samples):
        self.samples = samples

    async def fetch_optical(self, slot, port):
        return self.samples


async def _db_up() -> bool:
    from app.core.db import engine

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def test_optical_cycle_survives_invalid_driver_samples(caplog):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    from app.core.db import SessionLocal, engine

    tag = uuid.uuid4().hex[:8]
    async with SessionLocal() as db:
        user = User(username=f"r51_{tag}", full_name="r51",
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r51_{tag}", host="192.0.2.51", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=8, cli_port=25000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onus = [
            Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                serial_number=f"R51{tag}{i}", status="online",
                config_state="success", rx_power_dbm=-20.0,
                olt_rx_power_dbm=-21.0)
            for i in (1, 2, 3)
        ]
        db.add_all(onus)
        await db.commit()
        olt_id, user_id = olt.id, user.id
        onu_ids = [o.id for o in onus]
    try:
        samples = [
            # Nilai menyimpang dari kontrak driver: teks, bool, objek.
            OpticalSample(slot=1, port=1, onu_id=1, rx_power_dbm="abc",
                          olt_rx_power_dbm=object()),
            OpticalSample(slot=1, port=1, onu_id=2, rx_power_dbm=True,
                          olt_rx_power_dbm=float("nan")),
            # Sampel sah tetap ditulis.
            OpticalSample(slot=1, port=1, onu_id=3, rx_power_dbm=-22.5,
                          tx_power_dbm=2.0, olt_rx_power_dbm=-23.5),
        ]
        with caplog.at_level(logging.WARNING, logger="nexfiber.sync"):
            async with SessionLocal() as db:
                olt = await db.get(Olt, olt_id)
                out = await sync_service.sync_onu_optical(
                    db, olt, _OpticalDriver(samples))
                await db.commit()
        assert out["updated"] == 3
        assert "Sampel optik tidak sah" in caplog.text
        async with SessionLocal() as db:
            rows = {o.onu_index: o for o in (await db.execute(
                select(Onu).where(Onu.id.in_(onu_ids)))).scalars().all()}
        # Tanpa bacaan siklus ini: nilai lama ONU online dibersihkan
        # sentinel, bukan bertahan basi dan bukan crash.
        assert rows[1].rx_power_dbm is None
        assert rows[1].olt_rx_power_dbm is None
        assert rows[2].rx_power_dbm is None
        assert rows[2].olt_rx_power_dbm is None
        assert float(rows[3].rx_power_dbm) == -22.5
        assert float(rows[3].olt_rx_power_dbm) == -23.5
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OnuSignalHistory).where(
                OnuSignalHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(Onu).where(Onu.olt_id == olt_id))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()
        await engine.dispose()
