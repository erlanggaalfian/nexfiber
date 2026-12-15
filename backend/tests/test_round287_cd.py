"""Putaran 287 backend C/D: teks ber-NUL/surogat tunggal ditolak Postgres.

C287-1/D287-1: string berkarakter NUL atau surogat tunggal
U+D800-U+DFFF lolos json.dumps (escape \\u0000/\\ud800) tetapi
ditolak parser JSONB Postgres, dan kolom text tidak menerima
NUL. Teks semacam itu datang dari keluaran perangkat yang
rusak (derau transport CLI, string ACS ber-escape surogat)
dan mengalir ke result job (JSONB), error_message/last_error
(text), raw_command/raw_output activity log (text), dan
entity_id log. Sanitizer lama (_json_safe_result) menjamin
"pasti bisa disimpan JSONB" hanya lewat json.dumps, jadi
mark_success job yang sudah sukses di perangkat gagal flush
dan job di-retry; penanda gagal dan insert log gagal dengan
cara yang sama. Perbaikan: satu pembersih bersama
db_safe_text di semua titik simpan itu plus normalisasi
transport cap_output.
"""

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import db_safe_text
from app.drivers.errors import redacted_error_text
from app.drivers.transport import output as output_mod
from app.drivers.transport.output import cap_output
from app.models.onu import OnuStatus as DbOnuStatus
from app.repositories import activity_log_repo, onu_repo
from app.repositories.job_repo import _bounded_error_text, _json_safe_result

NUL = "\x00"
HIGH = "\ud800"
LOW = "\udc00"
PAIR = "\ud83d\ude00"  # pasangan surogat sah untuk U+1F600


def _jsonb_safe(value) -> bool:
    """dumps lolos DAN tidak ada escape yang ditolak JSONB."""
    try:
        dumped = json.dumps(value, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return False
    if "\\u0000" in dumped:
        return False
    # Surogat tak berpasangan pada hasil dumps ensure_ascii:
    # pasangan sah tampil berurutan high+low.
    i = 0
    while i < len(dumped):
        if dumped[i:i + 2] == "\\u" and i + 6 <= len(dumped):
            try:
                code = int(dumped[i + 2:i + 6], 16)
            except ValueError:
                code = -1
            if 0xD800 <= code <= 0xDBFF:
                nxt = dumped[i + 6:i + 12]
                if nxt[:2] != "\\u":
                    return False
                try:
                    low = int(nxt[2:6], 16)
                except ValueError:
                    return False
                if not 0xDC00 <= low <= 0xDFFF:
                    return False
                i += 12
                continue
            if 0xDC00 <= code <= 0xDFFF:
                return False
            i += 6
            continue
        i += 1
    return True


# --- db_safe_text -------------------------------------------------------------

def test_db_safe_text_bersih_tidak_berubah():
    text = "baris biasa\tbertab\nbaris kedua é"
    assert db_safe_text(text) is text


def test_db_safe_text_nul_menjadi_replacement():
    assert db_safe_text(f"a{NUL}b") == "a\ufffdb"


def test_db_safe_text_surogat_tunggal_menjadi_replacement():
    assert db_safe_text(f"a{HIGH}b") == "a\ufffdb"
    assert db_safe_text(f"a{LOW}b") == "a\ufffdb"
    assert db_safe_text(f"{HIGH}{HIGH}") == "\ufffd\ufffd"


def test_db_safe_text_pasangan_surogat_digabung():
    assert db_safe_text(f"a{PAIR}b") == "a\U0001F600b"


def test_db_safe_text_emoji_dan_kontrol_lain_bertahan():
    text = "ok \U0001F600 \x01\x1b[0m"
    assert db_safe_text(text) == text


def test_db_safe_text_hasil_selalu_bisa_encode_utf8():
    for text in (f"x{NUL}y", HIGH, LOW, f"{PAIR}{NUL}{HIGH}"):
        db_safe_text(text).encode("utf-8")  # tidak meledak


# --- C287-1: result job -------------------------------------------------------

def test_result_nul_tersanitasi():
    result = _json_safe_result({"raw_output": f"ok{NUL}rusak"})
    assert result == {"raw_output": "ok\ufffdrusak"}
    assert _jsonb_safe(result)


def test_result_surogat_tersanitasi():
    result = _json_safe_result({"output": f"a{HIGH}b{LOW}c"})
    assert result == {"output": "a\ufffdb\ufffdc"}
    assert _jsonb_safe(result)


def test_result_kunci_surogat_tersanitasi():
    result = _json_safe_result({f"k{HIGH}": 1, f"n{NUL}": 2})
    assert _jsonb_safe(result)
    assert result == {"k\ufffd": 1, "n\ufffd": 2}


def test_result_bersarang_tersanitasi():
    result = _json_safe_result(
        {"steps": [{"command": f"show{NUL} x"}, [f"y{HIGH}"]]})
    assert _jsonb_safe(result)
    assert result["steps"][0]["command"] == "show\ufffd x"
    assert result["steps"][1] == ["y\ufffd"]


def test_result_pasangan_surogat_digabung_bukan_dibuang():
    result = _json_safe_result({"x": f"a{PAIR}b"})
    assert result == {"x": "a\U0001F600b"}
    assert _jsonb_safe(result)


def test_result_bersih_tidak_berubah():
    clean = {"a": 1, "b": "teks é", "c": [1.5, True, None]}
    assert _json_safe_result(clean) == clean


def test_result_objek_str_ber_nul_tersanitasi():
    class Bad:
        def __str__(self):
            return f"a{NUL}b"

    result = _json_safe_result({"x": Bad()})
    assert result == {"x": "a\ufffdb"}
    assert _jsonb_safe(result)


def test_bounded_error_text_membersihkan_nul_dan_surogat():
    message, code = _bounded_error_text(f"gagal{NUL} {HIGH}", f"E{NUL}1")
    assert message == "gagal\ufffd \ufffd"
    assert code == "E\ufffd1"


def test_bounded_error_text_bersih_tetap_dijepit():
    message, code = _bounded_error_text("x" * 2000, "E" * 80)
    assert len(message) == 1000
    assert len(code) == 50


# --- D287-1: teks galat dan keluaran transport --------------------------------

def test_redacted_error_text_membersihkan_dan_tetap_meredaksi():
    out = redacted_error_text(f"password rahasia{NUL} {HIGH}", limit=300)
    assert "rahasia" not in out
    assert NUL not in out
    assert HIGH not in out
    out.encode("utf-8")


def test_cap_output_bytes_ber_nul_dibersihkan():
    assert cap_output(b"baris\x00rusak\r\nkedua") == \
        "baris\ufffdrusak\nkedua"


def test_cap_output_str_surogat_dibersihkan():
    assert cap_output(f"a{HIGH}b") == "a\ufffdb"


def test_cap_output_pasangan_surogat_di_batas_potong(monkeypatch):
    monkeypatch.setattr(output_mod, "MAX_OUTPUT_CHARS", 3)
    out = cap_output(f"ab{PAIR}cd")
    # Pasangan digabung dulu menjadi satu code point, jadi
    # potongan 3 karakter tidak membelahnya.
    assert out == "ab\U0001F600\n" + output_mod.TRUNCATION_MARKER
    out.encode("utf-8")


def test_cap_output_bersih_tidak_berubah():
    assert cap_output("show version\nok") == "show version\nok"


# --- D287-1: activity log -----------------------------------------------------

def test_entity_id_ber_nul_dibersihkan():
    assert activity_log_repo._bounded_entity_id(f"user{NUL}x") == \
        "user\ufffdx"
    assert activity_log_repo._bounded_entity_id(None) is None


# --- C287-2: gerbang payload enqueue menolak teks yang ditolak JSONB ---------


def test_payload_ber_nul_ditolak_422_di_gerbang():
    from app.core.exceptions import ValidationAppError
    from app.services.job_service import _validate_enqueue

    with pytest.raises(ValidationAppError):
        _validate_enqueue("sync_onu_status", 1, 100, 3,
                          {"note": f"a{NUL}b"})


def test_payload_surogat_bersarang_ditolak_422_di_gerbang():
    from app.core.exceptions import ValidationAppError
    from app.services.job_service import _validate_enqueue

    with pytest.raises(ValidationAppError):
        _validate_enqueue("sync_onu_status", 1, 100, 3,
                          {"fields": [{"value": f"x{HIGH}"}]})
    with pytest.raises(ValidationAppError):
        _validate_enqueue("sync_onu_status", 1, 100, 3,
                          {f"k{LOW}": 1})


def test_payload_bersih_lolos_gerbang():
    from app.services.job_service import _validate_enqueue

    assert _validate_enqueue(
        "sync_onu_status", 1, 100, 3,
        {"note": "teks é \U0001F600"}) == 3


# --- C287-1: timeout pool SQLAlchemy dinormalisasi ke TimeoutError builtin ---


@pytest.mark.asyncio
async def test_timeout_pool_kunci_dinormalisasi(monkeypatch):
    from sqlalchemy.exc import TimeoutError as SqlAlchemyTimeoutError

    from app.core import db as db_mod

    class _PoolHabis:
        async def __aenter__(self):
            raise SqlAlchemyTimeoutError("QueuePool limit reached")

        async def __aexit__(self, *_exc):
            return None

    class _EnginePalsu:
        def connect(self):
            return _PoolHabis()

    monkeypatch.setattr(db_mod, "engine", _EnginePalsu())
    # Cabang penundaan tanpa penalti worker (269 C7) menangkap
    # builtin TimeoutError; tipe SQLAlchemy bukan subclass-nya.
    with pytest.raises(TimeoutError) as caught:
        async with db_mod.onu_write_lock(7):
            pass
    assert not isinstance(caught.value, SqlAlchemyTimeoutError)


# --- C287-2: push_speed_profile multi-sesi -------------------------------------


def test_push_speed_profile_multi_sesi():
    from app.repositories import job_repo

    assert "push_speed_profile" in job_repo.MULTI_SESSION_JOB_TYPES


# --- C287-3: batas kueri verifikasi watcher lebih ketat ------------------------


def test_batas_verifikasi_watcher_lebih_ketat_dari_batas_umum():
    from app.core import db as db_mod

    assert db_mod.LOCK_VERIFY_SQL_TIMEOUT_S < db_mod.ADVISORY_SQL_TIMEOUT_S
    assert db_mod.LOCK_VERIFY_INTERVAL_S + db_mod.LOCK_VERIFY_SQL_TIMEOUT_S \
        <= 7.0


# --- C287-5: _fail_fallback mencap zombie saat klaim berpindah -----------------


@pytest.mark.asyncio
async def test_fail_fallback_klaim_berpindah_mencap_zombie(monkeypatch):
    from types import SimpleNamespace

    from app.core.exceptions import JobTimeoutError
    from app.worker import main as worker_main

    token_lama = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    token_baru = datetime(2026, 12, 10, 12, 5, tzinfo=UTC)
    job = SimpleNamespace(
        id=287, status="running", started_at=token_baru,
        job_type="authorize_onu", olt_id=9)
    olt = SimpleNamespace(host="192.0.2.9", cli_port=23, snmp_port=161)
    stamps = []

    class _Db:
        async def get(self, model, _id, populate_existing=False):
            return job if model.__name__ == "Job" else olt

        async def execute(self, _stmt):
            # Cap zombie membaca tiga kolom identitas saja (586).
            return SimpleNamespace(
                first=lambda: ("192.0.2.9", 23, 161))

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_control_session():
        yield _Db()

    async def fake_stamp(dkey):
        stamps.append(dkey)

    monkeypatch.setattr(worker_main, "_control_session", fake_control_session)
    monkeypatch.setattr(worker_main, "stamp_cli_write_zombie", fake_stamp)
    monkeypatch.setattr(
        worker_main, "_zombie_unresolved", lambda exc: True)

    await worker_main._fail_fallback(
        287, JobTimeoutError("batas keras"), token_lama)
    assert len(stamps) == 1


# --- D287-2: detail fault TR-069 terstruktur tidak membocorkan kredensial -----


@pytest.mark.asyncio
async def test_detail_fault_kunci_rahasia_tersensor(monkeypatch):
    from types import SimpleNamespace

    from app.services import tr069_service

    secret = "s3cret-wifi-value"
    fault = {
        "_id": "f1", "device": "dev-1", "code": "9007",
        "message": "setParameterValues gagal",
        "detail": {
            "Password": secret,
            "parameterValues": [
                ["InternetGatewayDevice.LANDevice.1.WLANConfiguration.1"
                 ".PreSharedKey.1.KeyPassphrase", secret,
                 "xsd:string"],
                ["InternetGatewayDevice.LANDevice.1.WLANConfiguration.1"
                 ".SSID", "NamaWiFi", "xsd:string"],
            ],
            "item": {"path": "Device.WiFi.AccessPoint.1.Security"
                     ".KeyPassphrase", "value": secret},
            "biasa": "tetap tampil",
        },
        "timestamp": "2026-12-10T00:00:00Z", "retries": 1,
    }

    class _Client:
        async def faults(self, limit, device_ids=None):
            return [fault]

    async def fake_client(_db):
        return _Client()

    monkeypatch.setattr(tr069_service, "_client", fake_client)

    class _Db:
        async def commit(self):
            return None

    rows = (await tr069_service.list_faults_page(
        _Db(), SimpleNamespace(role="superadmin"), limit=10))[0]
    detail = rows[0]["detail"]
    assert secret not in str(detail)
    assert detail["Password"] is None
    assert detail["parameterValues"][0][1] is None
    assert detail["parameterValues"][1][1] == "NamaWiFi"
    assert detail["item"]["value"] is None
    assert detail["biasa"] == "tetap tampil"


# --- D287-3: kecepatan smartgroup hanya dari member utuh ----------------------


_SG_PORT_STATUS = (
    "Port hybrid Native Negotiation Speed Duplex Flow- Admin Link\n"
    "{row}\n")

_SG_CARDS = (
    "Rack Shelf Slot CfgType RealType Port  HardVer SoftVer         Status\n"
    "1    1     10   SCXN    SCXN     4     V1.0.0  V2.1.0          STANDBY\n")

_SG_ROWS = {
    "gei_1/10/1": "gei_1/10/1 optical 1 disable 1000 full disable activate up",
    "gei_1/10/2": "gei_1/10/2 optical 1 disable 1000 full disable activate up",
}

_SG_STANZAS = {
    "gei_1/10/1": "interface gei_1/10/1\n  smartgroup 1 mode active\n!\nend",
    "gei_1/10/2": "interface gei_1/10/2\n  smartgroup 1 mode active\n!\nend",
    "smartgroup1": "interface smartgroup1\n  smartgroup mode 802.3ad\n!\nend",
}


def _sg_driver(speeds):
    from app.drivers import zte_c320 as drv

    driver = object.__new__(drv.ZteC320Driver)
    driver._host = "192.0.2.87"
    driver._cli_port = 23
    driver.MAX_SLOT = 64

    class FakeCli:
        async def show(self, command: str) -> str:
            if command == "show card":
                return _SG_CARDS
            if command.startswith("show interface port-status "):
                name = command.rsplit(" ", 1)[-1]
                row = _SG_ROWS.get(name)
                if row is None:
                    return "%Error 20202: Invalid input detected."
                return _SG_PORT_STATUS.format(row=row)
            if command.startswith("show running-config interface "):
                name = command.rsplit(" ", 1)[-1]
                return _SG_STANZAS.get(name, f"interface {name}\n!\nend")
            if command.startswith("show interface smartgroup"):
                gid = int(command.rsplit("smartgroup", 1)[-1])
                if gid == 1:
                    return "smartgroup1 is up,  line protocol is up\n"
                return "%Code 1001: Error, no such an interface exist."
            return "%Error 20202: Invalid input detected."

        async def send_command(self, command: str) -> str:
            return await self.show(command)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    class FakeSnmp:
        async def bulkwalk(self, oid: str):
            base = drv.UPLINK_IFINDEX_BASE
            rows = []
            for (slot, port), speed in speeds.items():
                idx = base + slot * 256 + port
                if oid == drv.OID_IF_HIGH_SPEED:
                    rows.append((f"{oid}.{idx}", str(speed)))
                elif oid == drv.OID_IF_OPER_STATUS:
                    rows.append((f"{oid}.{idx}", "1"))
            return rows

    driver._open_cli = lambda: FakeCli()
    driver._snmp = FakeSnmp()
    drv._UPLINK_NAMES_CACHE.clear()
    drv._UPLINK_STANZA_CACHE.clear()
    return driver


@pytest.mark.asyncio
async def test_kecepatan_smartgroup_member_tak_terbaca_tidak_dijumlah_sebagian():
    # Member gei_1/10/2 up tetapi kecepatannya tidak terbaca
    # SNMP: kecepatan grup tidak diketahui, bukan 1000 dari
    # subset member yang terbaca.
    driver = _sg_driver({(10, 1): 1000})
    rows = await driver.fetch_interfaces()
    by_name = {r.name: r for r in rows}
    assert by_name["gei_1/10/1"].actual_speed_mbps == 1000
    assert by_name["gei_1/10/2"].actual_speed_mbps is None
    group = by_name["smartgroup1"]
    assert group.link == "up"
    assert group.actual_speed_mbps is None


@pytest.mark.asyncio
async def test_kecepatan_smartgroup_semua_member_terbaca_dijumlah():
    driver = _sg_driver({(10, 1): 1000, (10, 2): 1000})
    rows = await driver.fetch_interfaces()
    by_name = {r.name: r for r in rows}
    assert by_name["smartgroup1"].actual_speed_mbps == 2000


# --- D287-4: daftar DNS ACS tidak utuh tidak diklaim terbukti ------------------


def test_dns_list_state_menilai_kelengkapan_dan_token_pertama():
    from app.services.genieacs_service import _dns_list_state

    assert _dns_list_state("8.8.8.8,1.1.1.1") == (True, True)
    assert _dns_list_state("8.8.8.8,999.999.999.999,1.1.1.1") == \
        (False, True)
    assert _dns_list_state("2001:4860:4860::8888,8.8.4.4") == \
        (False, False)
    assert _dns_list_state("0.0.0.0,8.8.8.8") == (False, False)
    assert _dns_list_state("") == (False, False)
    assert _dns_list_state(None) == (False, False)


def _dns_device(dns):
    def _v(value):
        return {"_value": value}

    conn = {
        "Name": _v("2_INTERNET_R_VID_200"),
        "Enable": _v(True),
        "ConnectionStatus": _v("Connected"),
        "ConnectionType": _v("IP_Routed"),
        "AddressingType": _v("Static"),
        "ExternalIPAddress": _v("172.29.97.50"),
        "SubnetMask": _v("255.255.255.0"),
        "DefaultGateway": _v("172.29.97.1"),
        "DNSServers": _v(dns),
        "VLANID": _v(200),
    }
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"2": {"WANIPConnection": {"1": conn}}}}}}}


def _derive_dns(dns):
    from app.services import tr069_service

    return tr069_service._derive_from_device(_dns_device(dns))


def test_dns_tidak_utuh_token_pertama_sah_hanya_primer():
    # Token tengah rusak: primer terbukti, sekunder hasil
    # saringan (1.1.1.1 bergeser posisi) tidak diklaim.
    derived = _derive_dns("8.8.8.8,999.999.999.999,1.1.1.1")
    assert derived["wan_dns"] == "8.8.8.8"
    assert not derived.get("_wan_dns_list_proven")
    assert "wan_dns_secondary" not in derived


def test_dns_tidak_utuh_token_pertama_rusak_tidak_disimpan():
    derived = _derive_dns("2001:4860:4860::8888,8.8.4.4")
    assert "wan_dns" not in derived
    assert not derived.get("_wan_dns_list_proven")


def test_dns_utuh_tetap_terbukti():
    derived = _derive_dns("8.8.8.8,1.1.1.1")
    assert derived["wan_dns"] == "8.8.8.8"
    assert derived["wan_dns_secondary"] == "1.1.1.1"
    assert derived["_wan_dns_list_proven"] is True


# --- D287-5: sentinel versi perangkat bukan versi ------------------------------


def test_versi_olt_sentinel_bukan_versi():
    from app.drivers.zte_c320 import _parse_software_version

    assert _parse_software_version(
        "No version information available\nOLT#\n") is None
    assert _parse_software_version("Version: N/A\nOLT#\n") is None
    assert _parse_software_version(
        "Software version: V2.1.0\nOLT#\n") == "V2.1.0"


def test_versi_onu_sentinel_tidak_tersimpan():
    from app.drivers.zte_c320 import _parse_equip, _parse_onu_detail_info

    detail = _parse_onu_detail_info(
        "Software version : N/A\nHardware version : --\n")
    assert detail.software_version is None
    assert detail.hardware_version is None
    detail = _parse_onu_detail_info(
        "Software version : V1.2.3\nHardware version : Rev B\n")
    assert detail.software_version == "V1.2.3"
    assert detail.hardware_version == "Rev B"

    active, _standby, _hw = _parse_equip(
        "Version : N/A\nModel : HG8145V5\n", None, "V9.9.9")
    # Sentinel equip tidak menimpa versi detail-info.
    assert active == "V9.9.9"


# --- Pin tiga bug 2026-12-02 ---------------------------------------------------


def test_pin_status_perhatian_enum_sah():
    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(DbOnuStatus.enums)


def test_pin_rx_power_dbm_angka_bukan_string_decimal():
    from app.schemas.onu import OnuRow

    row = OnuRow(
        id=1, serial_number="ABC123", name=None, customer_name=None,
        customer_id=None, olt_id=1, olt_name="OLT", slot=1, port=1,
        onu_index=1, onu_type=None, status="online",
        config_state="success", admin_state="enabled",
        rx_power_dbm=Decimal("-20.50"), olt_rx_power_dbm=None,
        download_profile_name=None, upload_profile_name=None,
        vlan_number=None, zone_name=None, splitter_name=None,
        last_seen_at=None, last_down_at=None, last_down_reason=None)
    assert isinstance(row.rx_power_dbm, float)
    assert '"rx_power_dbm":-20.5' in row.model_dump_json()


@pytest.mark.asyncio
async def test_pin_date_bin_interval_timedelta():
    captured = {}

    class _Db:
        async def execute(self, stmt):
            captured["stmt"] = stmt
            return iter([])

    await onu_repo.signal_history_bucketed(
        _Db(), 1, datetime(2026, 12, 9, tzinfo=UTC),
        timedelta(minutes=30),
        until=datetime(2026, 12, 10, tzinfo=UTC))
    compiled = captured["stmt"].compile(dialect=postgresql.dialect())
    assert "date_bin" in str(compiled)
    assert timedelta(minutes=30) in compiled.params.values()
