"""Putaran 194 rotasi C (job/worker) dan D (integrasi device).

C194-1: penelusuran kunci payload enqueue (putaran 191) memakai
tumpukan tanpa penanda kunjungan, jadi payload sirkular
(dict yang contains dirinya) membuat gerbang berputar selamanya
alih-alih menjawab 422 dari json.dumps seperti sebelum 191.
Payload bersama (subdict yang sama dipakai dua kunci, bukan
sirkular) tetap sah.

D194-1: _parse_port_status dan parse_uplink_config meValue nama
port dengan batas slot keluarga (64), not hook MAX_SLOT model
pemanggil: baris slot 33-64 dari keluaran rusak diterima sebagai
port uplink nyata on C300 (MAX_SLOT 32), tampil di tab Uplink
dan masuk inversi keanggotaan VLAN, padahal jalur tulis
menolaknya sebagai mustahil for sasis itu. Parser kartu dan
prosesor sudah meneruskan max_slot; dua parser ini tertinggal.

D194-2: _parse_smartgroup_state mengambil baris smartgroup
pertama apa pun nomornya: keluaran `show interface smartgroup2`
yang contains baris smartgroup1 (keluaran bergeser) membuktikan
grup 2 ada, dan dua baris bertentangan for grup yang sama
dipilihkan baris pertama diam-diam. Pola parser lain:
atribusi wajib cocok target, konflik adalah unreadable.

D194-3: _actual_speeds_from_snmp menerima speed berapa pun
di atas 0: sentinel agen 2147483647 tampil sebagai speed
terukur 2,1 Tbps dan ikut dijumlahkan speed smartgroup.
Duplikat bertentangan per posisi (oper 1 vs 2, speed
berbeda) dimenangkan baris terakhir. Value ukur lain di driver
ini dibatasi kewajaran dan konfliknya unreadable.

D194-4: _port_status_range menerima baris apa pun dari keluaran
rentang, termasuk port yang is not diminta: baris ekstra itu
masuk daftar uplink akhir sebagai port yang is not pernah
ditemukan/diminta. Bacaan rentang only boleh menjawab port
yang diminta; sisanya jatuh ke bacaan per port seperti port
yang is not terjawab rentang.
"""

import pytest

from app.core.exceptions import ValidationAppError
from app.drivers import zte_c320 as zc
from app.drivers.zte_c300 import ZteC300Driver
from app.services.job_service import _validate_enqueue

BASE = zc.UPLINK_IFINDEX_BASE


def _status_row(name: str, link: str = "up") -> str:
    return (f"{name}      optical  1       enable     auto    full  "
            f"disable activate   {link}\n")


# --- C194-1 payload sirkular ditolak, bukan menggantung -------------------


def test_validate_enqueue_payload_sirkular_ditolak():
    payload: dict = {"fields": {}}
    payload["fields"]["self"] = payload
    with pytest.raises(ValidationAppError):
        _validate_enqueue("set_state", 1, 100, 3, payload)


def test_validate_enqueue_payload_list_sirkular_ditolak():
    items: list = []
    items.append(items)
    with pytest.raises(ValidationAppError):
        _validate_enqueue("set_state", 1, 100, 3, {"items": items})


def test_validate_enqueue_subdict_bersama_bukan_sirkular_lolos():
    shared = {"mode": "routing"}
    assert _validate_enqueue(
        "set_state", 1, 100, 3, {"a": shared, "b": shared}) == 3


def test_validate_enqueue_kunci_non_teks_di_subdict_bersama_ditolak():
    shared = {1: "x"}
    with pytest.raises(ValidationAppError):
        _validate_enqueue("set_state", 1, 100, 3, {"a": shared, "b": shared})


# --- D194-1 parser uplink menghormati MAX_SLOT model ----------------------


def test_parse_port_status_slot_di_atas_batas_model_dilewati():
    out = _status_row("xgei_1/20/1") + _status_row("xgei_1/40/1")
    rows = zc._parse_port_status(out, max_slot=ZteC300Driver.MAX_SLOT)
    assert [r.name for r in rows] == ["xgei_1/20/1"]


def test_parse_port_status_batas_keluarga_tetap_menerima_slot_40():
    rows = zc._parse_port_status(_status_row("xgei_1/40/1"))
    assert [r.name for r in rows] == ["xgei_1/40/1"]


def test_parse_uplink_config_stanza_di_atas_batas_model_dilewati():
    cfg = (
        "interface xgei_1/20/1\n"
        " switchport mode trunk\n"
        "exit\n"
        "interface xgei_1/40/1\n"
        " switchport mode trunk\n"
        "exit\n"
    )
    parsed = zc.parse_uplink_config(cfg, max_slot=ZteC300Driver.MAX_SLOT)
    assert list(parsed) == ["xgei_1/20/1"]


@pytest.mark.asyncio
async def test_port_status_range_c300_menolak_slot_mustahil():
    driver = ZteC300Driver.__new__(ZteC300Driver)

    async def fake_read(cli, command):
        return ""

    async def fake_port_status(cli, name):
        return _status_row(name)

    driver._read = fake_read
    driver._port_status = fake_port_status
    rows = await driver._port_status_range(
        None, ["xgei_1/40/1", "xgei_1/40/2"])
    assert rows == {}


# --- D194-2 keadaan smartgroup teratribusi dan konflik jujur --------------


def test_parse_smartgroup_state_nomor_tidak_cocok_bukan_bukti():
    out = "smartgroup1 is up,  line protocol is up"
    assert zc._parse_smartgroup_state(out, 2) is None
    assert zc._parse_smartgroup_state(out, 1) == ("up", "up")


def test_parse_smartgroup_state_baris_bertentangan_tidak_terbaca():
    out = ("smartgroup1 is up,  line protocol is up\n"
           "smartgroup1 is down,  line protocol is down\n")
    assert zc._parse_smartgroup_state(out, 1) is None


def test_parse_smartgroup_state_baris_identik_satu_nilai_sah():
    out = ("smartgroup1 is up,  line protocol is down\n"
           "smartgroup1 is up,  line protocol is down\n")
    assert zc._parse_smartgroup_state(out, 1) == ("up", "down")


def test_parse_smartgroup_state_tanpa_gid_perilaku_lama():
    assert zc._parse_smartgroup_state(
        "smartgroup3 is up,  line protocol is down") == ("up", "down")


# --- D194-3 speed terukur terbatas dan konflik tidak terbaca ----------


def _speed_rows(speed, oper_state="1", slot=3, port=2):
    idx = BASE + slot * 256 + port
    high = [(f"1.3.6.1.2.1.31.1.1.1.15.{idx}", str(speed))]
    oper = [(f"1.3.6.1.2.1.2.2.1.8.{idx}", oper_state)]
    return high, oper


def test_actual_speeds_sentinel_agen_ditolak():
    high, oper = _speed_rows(2147483647)
    assert zc._actual_speeds_from_snmp(high, oper) == {}


def test_actual_speeds_kecepatan_sah_diterima():
    high, oper = _speed_rows(100000)
    assert zc._actual_speeds_from_snmp(high, oper) == {(3, 2): 100000}


def test_actual_speeds_duplikat_bertentangan_tidak_terbaca():
    idx = BASE + 3 * 256 + 2
    high = [(f"1.3.6.1.2.1.31.1.1.1.15.{idx}", "10000"),
            (f"1.3.6.1.2.1.31.1.1.1.15.{idx}", "1000")]
    oper = [(f"1.3.6.1.2.1.2.2.1.8.{idx}", "1")]
    assert zc._actual_speeds_from_snmp(high, oper) == {}


def test_actual_speeds_oper_bertentangan_tidak_diperaya():
    idx = BASE + 3 * 256 + 2
    high = [(f"1.3.6.1.2.1.31.1.1.1.15.{idx}", "10000")]
    oper = [(f"1.3.6.1.2.1.2.2.1.8.{idx}", "2"),
            (f"1.3.6.1.2.1.2.2.1.8.{idx}", "1")]
    assert zc._actual_speeds_from_snmp(high, oper) == {}


def test_actual_speeds_duplikat_identik_satu_nilai_sah():
    idx = BASE + 3 * 256 + 2
    high = [(f"1.3.6.1.2.1.31.1.1.1.15.{idx}", "10000"),
            (f"1.3.6.1.2.1.31.1.1.1.15.{idx}", "10000")]
    oper = [(f"1.3.6.1.2.1.2.2.1.8.{idx}", "1"),
            (f"1.3.6.1.2.1.2.2.1.8.{idx}", "1")]
    assert zc._actual_speeds_from_snmp(high, oper) == {(3, 2): 10000}


# --- D194-4 bacaan rentang hanya menjawab port yang diminta ---------------


@pytest.mark.asyncio
async def test_port_status_range_baris_tidak_diminta_dibuang():
    driver = zc.ZteC320Driver.__new__(zc.ZteC320Driver)
    per_port_calls: list[str] = []

    async def fake_read(cli, command):
        return (_status_row("xgei_1/3/1")
                + _status_row("xgei_1/3/2")
                + _status_row("gei_1/3/3"))

    async def fake_port_status(cli, name):
        per_port_calls.append(name)
        return _status_row(name)

    driver._read = fake_read
    driver._port_status = fake_port_status
    rows = await driver._port_status_range(
        None, ["xgei_1/3/1", "xgei_1/3/2"])
    assert sorted(rows) == ["xgei_1/3/1", "xgei_1/3/2"]
    assert per_port_calls == []


@pytest.mark.asyncio
async def test_port_status_range_port_hilang_jatuh_per_port():
    driver = zc.ZteC320Driver.__new__(zc.ZteC320Driver)
    per_port_calls: list[str] = []

    async def fake_read(cli, command):
        return _status_row("xgei_1/3/1")

    async def fake_port_status(cli, name):
        per_port_calls.append(name)
        return _status_row(name)

    driver._read = fake_read
    driver._port_status = fake_port_status
    rows = await driver._port_status_range(
        None, ["xgei_1/3/1", "xgei_1/3/2"])
    assert sorted(rows) == ["xgei_1/3/1", "xgei_1/3/2"]
    assert per_port_calls == ["xgei_1/3/2"]
