"""Putaran 146 area C (job/worker) dan D (integrasi device).

C146-1: _count onboarding meneruskan result job apa adanya:
found berstring/bool/float/negatif tersimpan sebagai count tahap
sehingga _load berikutnya menolak seluruh record rantai, field
penjumlahan berstring meledak TypeError, dan result not objek
meledak AttributeError — ketiganya mewedgekan pemajuan rantai
sampai timeout 2 jam. job_id record di luar rentang bigint juga
meledakkan db.get tiap tick dengan cara yang sama.

C146-2: sanitasi result 140 C2 dan sensor payload merekursi
tanpa batas kedalaman: result sirkular/bersarang ribuan tingkat
dari bug handler meledak RecursionError yang lolos penjaga dan
membalik job yang sudah sukses di device menjadi gagal +
retry; payload JSONB bersarang dalam meledakkan jalur baca
redact_job dan mewedgekan scrub housekeeping.

D146-1: build_port_config_commands memanggil .strip() atas
speed/duplex/port apa adanya: payload job lama ber-speed int
meledak AttributeError yang lolos except ValueError worker dan
tercatat kesalahan internal yang di-retry, padahal sebabnya
validasi deterministik permanen.

D146-2: _task_still_pending menjawab False (task tereksekusi)
for balasan NBI yang barisnya is not menunjuk task yang
diminta: query yang diabaikan NBI/proxy rusak menyamar sebagai
bukti perintah terkirim on jalur HTTP 200, padahal fungsi
tetangga (_task_fault, _has_pending_task) sudah menolak balasan
seperti itu sebagai keadaan is not diketahui.

D146-3: UPLINK_PORT_RE memakai \\d (digit Unicode lolos) tanpa
batas komponen: nama gei_١/5/1, gei_1/99999/99999, dan
gei_1/5/0 lolos validator dan terkirim ke CLI, nol di depan
membuat ejaan port yang sama is not cocok dengan daftar uplink
tersimpan, dan not teks meledak AttributeError. Parser status
port dan stanza running-config ikut menerima komponen mustahil.
"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.exceptions import ValidationAppError
from app.drivers import zte_c320 as zc
from app.drivers.errors import CommandValidationError
from app.repositories import job_repo
from app.schemas.vlan import VlanPorts
from app.services import job_service, olt_onboarding, olt_service
from app.services.genieacs_service import AcsError, GenieAcsClient

NOW = datetime(2026, 12, 7, 21, 44, tzinfo=UTC)


# --- C146-1: count rantai onboarding ketat ----------------------------------

@pytest.mark.parametrize("result", [
    {"found": "7"},
    {"found": True},
    {"found": 7.5},
    {"found": -3},
    {"found": 10 ** 12},
    {"found": {"n": 7}},
    {"found": [7]},
    {},
    None,
    ["x"],
    "rusak",
    7,
])
def test_count_unconfigured_korup_tidak_terbaca(result):
    assert olt_onboarding._count("onu_unconfigured", result) is None


def test_count_unconfigured_sah():
    assert olt_onboarding._count("onu_unconfigured", {"found": 7}) == 7
    assert olt_onboarding._count("onu_unconfigured", {"found": 0}) == 0


@pytest.mark.parametrize("result", [
    {"onus_added": "5", "onus_updated": 2},
    {"onus_added": True, "onus_updated": 2},
    {"onus_added": 5, "onus_updated": -1},
    {"onus_added": 5.0, "onus_updated": 2},
])
def test_count_metrics_field_korup_tidak_terbaca(result):
    # Bukan jumlah parsial: field yang ada tetapi korup membuat
    # seluruh hitungan tidak terbaca.
    assert olt_onboarding._count("olt_metrics", result) is None


def test_count_metrics_sah_dan_absen():
    assert olt_onboarding._count(
        "olt_metrics", {"onus_added": 5, "onus_updated": 2}) == 7
    # Field absen/None menyumbang 0 seperti sebelumnya.
    assert olt_onboarding._count("olt_metrics", {"onus_added": 5}) == 5
    assert olt_onboarding._count(
        "onu_status", {"changed": 3, "unchanged_online": None}) == 3


def test_count_speed_profiles_ketat():
    assert olt_onboarding._count("speed_profiles", {"found": True}) is None
    # Field korup dilewati ke cadangan berikutnya (semantik lama).
    assert olt_onboarding._count(
        "speed_profiles", {"found": "x", "added": 4}) == 4
    assert olt_onboarding._count("speed_profiles", {"profiles": 9}) == 9


class _AdvanceDb:
    """db.get(Job) + scalar hitungan metadata for _advance_one."""

    def __init__(self, job):
        self._job = job

    async def get(self, _model, _key):
        return self._job

    async def execute(self, stmt, *_a, **_kw):
        # Bacaan kolom Job rantai (putaran 597), bukan db.get.
        job = self._job
        return SimpleNamespace(first=lambda: job)

    async def scalar(self, _stmt):
        return 3


def _chain_at_unconfigured():
    record = olt_onboarding._blank(NOW, "test", created_by=7)
    record["state"] = "running"
    for stage in record["stages"][:4]:
        stage["status"] = "success"
    stage = record["stages"][4]
    stage["status"] = "running"
    stage["job_id"] = 5
    return record


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [{"found": "7"}, ["x"], {"found": True}])
async def test_advance_rantai_result_korup_tidak_wedge(result):
    record = _chain_at_unconfigured()
    job = SimpleNamespace(status="success", result=result,
                          finished_at=NOW, error_message=None)
    changed = await olt_onboarding._advance_one(_AdvanceDb(job), 1, record)
    assert changed is True
    stage = record["stages"][4]
    assert stage["status"] == "success"
    assert stage["count"] is None  # tidak terbaca, bukan "7"/True
    assert record["state"] == "success"


@pytest.mark.asyncio
async def test_load_rantai_job_id_raksasa_ditolak():
    from app.models.setting import Setting

    record = olt_onboarding._blank(NOW, "test", created_by=7)
    record["state"] = "running"
    record["stages"][0]["job_id"] = 10 ** 30

    class _Db:
        async def get(self, _model, key):
            return Setting(key="olt_sync:1", value=record) \
                if key == "olt_sync:1" else None

    assert await olt_onboarding._load(_Db(), 1) is None


# --- C146-2: rekursi sanitasi/sensor berbatas --------------------------------

class _MarkDb:
    def __init__(self):
        self.values = {}

    async def execute(self, stmt, *_a, **_kw):
        for column, value in stmt._values.items():
            self.values[column.key] = getattr(value, "value", value)
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _mark_job():
    return SimpleNamespace(
        id=146, status="running", started_at=NOW, attempts=1,
        result=None, finished_at=None, duration_ms=None,
        error_message="lama", error_code="Lama", locked_at=None,
        locked_by=None)


def _deep(depth, leaf):
    root = cur = {}
    for _ in range(depth):
        cur["x"] = {}
        cur = cur["x"]
    cur.update(leaf)
    return root


@pytest.mark.asyncio
async def test_mark_success_result_sirkular_disanitasi():
    db = _MarkDb()
    circ = {"a": 1}
    circ["self"] = circ
    assert await job_repo.mark_success(db, _mark_job(), circ) is True
    stored = db.values["result"]
    json.dumps(stored, allow_nan=False)
    assert stored["a"] == 1


@pytest.mark.asyncio
async def test_mark_success_result_dalam_kotor_disanitasi():
    db = _MarkDb()
    result = _deep(3000, {"nan": float("nan"), "ok": 2})
    assert await job_repo.mark_success(db, _mark_job(), result) is True
    json.dumps(db.values["result"], allow_nan=False)


def test_scrub_payload_dalam_tidak_meledak_dan_tidak_bocor():
    payload = _deep(3000, {"password": "rahasia-dalam"})
    out = job_service.scrub_payload_secrets(payload)
    dumped = json.dumps(out)
    assert "rahasia-dalam" not in dumped


def test_scrub_payload_dangkal_tidak_berubah_semantik():
    payload = {"fields": {"password": "x", "ssid": "y"},
               "items": [{"path": "WLAN.WEPKey", "value": "k"}]}
    out = job_service.scrub_payload_secrets(payload)
    assert out["fields"]["password"] is None
    assert out["fields"]["ssid"] == "y"
    assert out["items"][0]["value"] is None


# --- D146-1: tipe payload port config ----------------------------------------

@pytest.mark.parametrize("port,auto_nego,speed,duplex", [
    ("gei_1/5/1", "disable", 1000, "full"),
    ("gei_1/5/1", "disable", "1000", 123),
    ("gei_1/5/1", "disable", True, "full"),
    ("gei_1/5/1", "enable", 1000, None),
    ("gei_1/5/1", "enable", None, ["full"]),
    (123, "disable", "1000", "full"),
    (None, "disable", "1000", "full"),
    (["gei_1/5/1"], "disable", "1000", "full"),
])
def test_build_port_config_tipe_salah_validasi_permanen(
        port, auto_nego, speed, duplex):
    with pytest.raises(CommandValidationError):
        zc.build_port_config_commands(port, auto_nego, speed, duplex)


def test_build_port_config_sah_tetap():
    assert zc.build_port_config_commands(
        "gei-1/5/1", "disable", "1000", "FULL") == [
        "interface gei_1/5/1", "no negotiation auto",
        "speed 1000", "duplex full", "exit"]
    assert zc.build_port_config_commands(
        "xgei_1/19/2", "enable", None, "") == [
        "interface xgei_1/19/2", "negotiation auto", "exit"]


@pytest.mark.asyncio
async def test_push_port_config_speed_int_permanen_tanpa_driver():
    calls = []

    class _Driver:
        async def set_port_config(self, *args):
            calls.append(args)
            raise AssertionError("driver is not boleh dipanggil")

    job = SimpleNamespace(
        id=9, olt_id=1, created_by=1, result=None,
        payload={"port": "gei_1/5/1", "auto_nego": "disable",
                 "speed": 1000, "duplex": "full"})
    with pytest.raises(ValidationAppError):
        await olt_service.push_port_config(SimpleNamespace(), job, _Driver())
    assert calls == []


# --- D146-2: verifikasi identitas task GenieACS ------------------------------

def _acs_client(rows_by_path):
    client = GenieAcsClient.__new__(GenieAcsClient)

    async def _request(method, path, **_kw):
        for prefix, rows in rows_by_path.items():
            if path.startswith(prefix):
                return rows
        raise AssertionError(path)

    client._request = _request
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [
    [{"_id": "task-lain"}],
    [{"device": "dev1"}],
    [{"_id": None}],
])
async def test_task_still_pending_balasan_tak_menunjuk_task(rows):
    client = _acs_client({"/tasks/": rows})
    with pytest.raises(AcsError) as excinfo:
        await client._task_still_pending("task-abc")
    assert excinfo.value.transient is True


@pytest.mark.asyncio
async def test_task_still_pending_kosong_dan_cocok():
    assert await _acs_client({"/tasks/": []})._task_still_pending("t") is False
    client = _acs_client({"/tasks/": [{"_id": "lain"}, {"_id": "t"}]})
    assert await client._task_still_pending("t") is True


@pytest.mark.asyncio
async def test_task_200_balasan_antrean_rusak_bukan_terkirim():
    client = _acs_client({"/faults/": [], "/tasks/": [{"_id": "lain"}]})

    async def _request_status(method, path, body=None, **_kw):
        return 200, {"_id": "task-abc", "name": "reboot",
                     "device": "dev1"}

    client._request_status = _request_status
    with pytest.raises(AcsError) as excinfo:
        await client._task("dev1", {"name": "reboot"})
    assert excinfo.value.transient is True


@pytest.mark.asyncio
async def test_task_200_antrean_kosong_tetap_terkirim():
    client = _acs_client({"/faults/": [], "/tasks/": []})

    async def _request_status(method, path, body=None, **_kw):
        return 200, {"_id": "task-abc", "name": "reboot",
                     "device": "dev1"}

    client._request_status = _request_status
    assert await client._task("dev1", {"name": "reboot"}) is False


# --- D146-3: nama uplink ASCII berbatas kanonik ------------------------------

@pytest.mark.parametrize("bad", [
    "gei_١/5/1",          # digit Arab
    "gei_１/5/1",          # digit fullwidth
    "gei_1/99999/99999",
    "gei_99999/5/1",
    "gei_1/65/1",
    "gei_1/5/65",
    "gei_1/5/0",
    "gei_1/0/1",
    "gei_0/5/1",
    "gei_" + "1" * 50 + "/5/1",
    123,
    None,
    ["gei_1/5/1"],
])
def test_validate_uplink_name_mustahil_ditolak(bad):
    with pytest.raises(CommandValidationError):
        zc.validate_uplink_name(bad)


def test_validate_uplink_name_kanonik():
    assert zc.validate_uplink_name("gei_01/05/01") == "gei_1/5/1"
    assert zc.validate_uplink_name("XGEI-1/19/2") == "xgei_1/19/2"
    assert zc.validate_uplink_name(" gei_1/64/64 ") == "gei_1/64/64"


def test_uplink_batas_slot_per_model():
    # Driver berkonteks model (C300: MAX_SLOT 14) menolak slot di
    # luar sasisnya; pemanggil tanpa konteks memakai batas keluarga.
    with pytest.raises(CommandValidationError):
        zc.validate_uplink_name("gei_1/19/1", max_slot=14)
    with pytest.raises(CommandValidationError):
        zc.build_port_config_commands(
            "gei_1/19/1", "disable", "1000", "full", max_slot=14)
    assert zc.validate_uplink_name("gei_1/14/1", max_slot=14) == "gei_1/14/1"


def test_normalize_uplink_name_kanonik_dan_aman():
    assert zc.normalize_uplink_name("gei-01/05/01") == "gei_1/5/1"
    assert zc.normalize_uplink_name(123) == ""
    assert zc.normalize_uplink_name(None) == ""
    # Bentuk bukan uplink sah dibiarkan (kontrak lama): huruf kecil saja.
    assert zc.normalize_uplink_name("Mng") == "mng"


def test_parse_port_status_baris_mustahil_dilewati():
    out = (
        "gei_1/5/1      optical  1       enable     auto    full  "
        "disable activate   up\n"
        "gei_1/5/65     optical  1       enable     auto    full  "
        "disable activate   up\n"
        "gei_١/5/2      optical  1       enable     auto    full  "
        "disable activate   up\n"
    )
    rows = zc._parse_port_status(out)
    assert [r.name for r in rows] == ["gei_1/5/1"]


def test_parse_uplink_config_stanza_mustahil_dilewati():
    cfg = (
        "interface gei_1/5/1\n"
        " switchport mode trunk\n"
        "exit\n"
        "interface gei_1/5/65\n"
        " switchport mode trunk\n"
        "exit\n"
    )
    parsed = zc.parse_uplink_config(cfg)
    assert list(parsed) == ["gei_1/5/1"]
    assert parsed["gei_1/5/1"]["mode"] == "trunk"


@pytest.mark.parametrize("name", ["gei_١/5/1", "gei_1/99999/1", "gei_1/5/0"])
def test_vlan_ports_schema_menolak_nama_mustahil(name):
    with pytest.raises(ValidationError):
        VlanPorts(ports={name: "tagged"})


def test_vlan_ports_schema_sah_tetap():
    assert VlanPorts(ports={"gei-1/5/1": "tagged"}).ports == {
        "gei-1/5/1": "tagged"}
