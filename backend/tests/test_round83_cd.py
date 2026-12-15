"""Putaran 83 (rotasi C job/worker + D integrasi device).

C1: restore_factory (reset pabrik lewat CLI) adalah aksi destruktif
yang is not idempoten terhadap retry buta, sama seperti
tr069_factory_reset: titik enqueue pusat wajib memaksakan satu
percobaan supaya retry is not menghapus hasil resync manual yang
dipasang after reset pertama. Sintaksnya hari ini masih 501,
tetapi gerbang enqueue adalah penjaga yang tetap berlaku saat
sintaksnya kelak terverifikasi.

C2: priority dan max_attempts enqueue wajib int sejati. bool dan
float yang lolos perbandingan rentang (True == 1, 100.5 di dalam
0..32767) sebelumnya diteruskan ke kolom SmallInteger/Integer dan
baru meledak di flush DB, not is rejected 422 di pintu masuk.

D1: sampler traffic (_walk_table) memilih counter terakhir diam-diam
bila dua pon_ifindex mentah ter-decode ke posisi yang sama dengan
counter berbeda; sampel karangan itu tertulis ke histori dan delta
berikutnya dihitung dari counter yang salah. Posisi berkonflik
wajib dikeluarkan siklus itu, dan posisi hasil decode yang mustahil
(port 0, onu_index di luar 1..256) is not boleh masuk peta.

D2: list_pon_ports mengembalikan baris PON ganda bila ifName/ifDescr
memuat nama PON yang sama dua kali, dan konsumen dict memilih
ifindex terakhir diam-diam. Klaim ifindex yang bertentangan wajib
menjadi unreadable (None), PON-nya tetap satu baris.

D3: DELETE device GenieACS yang menjawab 404 adalah tujuan yang
sudah tercapai (device terhapus di antara verifikasi dan DELETE,
atau DELETE pertama berhasil tetapi responsnya hilang): bukan
kegagalan permanen job hapus device.

D4: decoder integer SNMP menerima bool dan float pecahan lewat
int() polos: True menjadi Rx -30,0 dBm yang kelihatan sah, 5470.9
terpotong menjadi bacaan sah, phase True menjadi status los.
Value semacam itu not bacaan agen, melainkan Value rusak:
tidak terbaca (None/unknown), pola decode_service_port_vlan
putaran 80. Float bulat tetap sah.
"""

import httpx
import pytest

from app.core.exceptions import ValidationAppError
from app.drivers.zte_c320 import (
    OID_IF_NAME,
    OID_ONU_DISTANCE,
    OID_TCONT_PROFILE_MAX_KBPS,
    OID_TCONT_PROFILE_NAME,
    ZteC320Driver,
    _decode_olt_rx_dbm,
    _decode_onu_rx_dbm,
    phase_state_to_status,
)
from app.services import onu_traffic_history_service as hist
from app.services.genieacs_service import AcsError, GenieAcsClient
from app.services.job_service import _validate_enqueue
from app.services.onu_traffic_service import OID_OLT_RX_OCTETS


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol="ssh", cli_port=22, snmp_community="c",
        snmp_port=161,
    )


# --- C1/C2: gerbang enqueue -------------------------------------------------

def test_restore_factory_single_attempt_like_acs_factory_reset():
    assert _validate_enqueue("restore_factory", 1, 100, 3) == 1
    assert _validate_enqueue("tr069_factory_reset", 1, 100, 3) == 1
    assert _validate_enqueue("reboot_onu", 1, 100, 3) == 1
    # Job tulis idempoten tetap memakai percobaan yang diminta.
    assert _validate_enqueue("set_state", 1, 100, 3) == 3


@pytest.mark.parametrize("priority,max_attempts", [
    (True, 3), (100.5, 3), ("100", 3),
    (100, True), (100, 2.5), (100, "3"),
])
def test_enqueue_priority_and_attempts_must_be_real_ints(priority,
                                                         max_attempts):
    with pytest.raises(ValidationAppError):
        _validate_enqueue("set_state", 1, priority, max_attempts)


def test_enqueue_priority_and_attempts_ints_pass():
    assert _validate_enqueue("set_state", 1, 100, 3) == 3
    assert _validate_enqueue("set_state", 1, 0, 1) == 1


# --- D1: sampler traffic -----------------------------------------------------

class _FakeSnmp:
    def __init__(self, rows):
        self._rows = rows

    async def bulkwalk(self, base_oid):
        return self._rows


# ifindex skema 1082 untuk PON 6/1 dan kembarannya yang berbeda
# shelf: keduanya ter-decode ke (6, 1). Kembaran berbit di atas
# penanda skema bukan index sah lagi sejak putaran 491, jadi
# konflik posisi diuji lewat varian dalam domain ini.
_IFX_6_1 = 285279745
_IFX_6_1_TWIN = _IFX_6_1 + (1 << 16)


async def test_walk_table_conflicting_position_excluded():
    rows = [
        (f"{OID_OLT_RX_OCTETS}.{_IFX_6_1}.1", 1000),
        (f"{OID_OLT_RX_OCTETS}.{_IFX_6_1_TWIN}.1", 2000),  # konflik posisi sama
        (f"{OID_OLT_RX_OCTETS}.{_IFX_6_1}.2", 3000),
        (f"{OID_OLT_RX_OCTETS}.{_IFX_6_1_TWIN}.2", 3000),  # duplikat identik
    ]
    out = await hist._walk_table(_FakeSnmp(rows), OID_OLT_RX_OCTETS)
    assert (6, 1, 1) not in out
    assert out[(6, 1, 2)] == (3000, 32)


async def test_walk_table_impossible_positions_skipped():
    rows = [
        (f"{OID_OLT_RX_OCTETS}.256.1", 1000),       # port hasil decode 0
        (f"{OID_OLT_RX_OCTETS}.{_IFX_6_1}.0", 1000),   # onu_index 0
        (f"{OID_OLT_RX_OCTETS}.{_IFX_6_1}.300", 1000),  # onu_index > 256
        (f"{OID_OLT_RX_OCTETS}.{_IFX_6_1}.5", 1000),
    ]
    out = await hist._walk_table(_FakeSnmp(rows), OID_OLT_RX_OCTETS)
    assert list(out) == [(6, 1, 5)]


# --- D2: daftar PON ----------------------------------------------------------

async def test_list_pon_ports_conflicting_ifindex_unreadable(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_IF_NAME:
            return [
                (f"{OID_IF_NAME}.268501248", "gpon_1/1/1"),
                (f"{OID_IF_NAME}.268501999", "gpon_1/1/1"),  # ifindex konflik
                (f"{OID_IF_NAME}.268501504", "gpon_1/1/2"),
                (f"{OID_IF_NAME}.268501504", "gpon_1/1/2"),  # duplikat identik
            ]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    ports = await driver.list_pon_ports()
    assert [(p.slot, p.port, p.ifindex) for p in ports] == [
        (1, 1, None), (1, 2, 268501504)]


# --- D3: hapus device ACS idempoten -----------------------------------------

def _acs_client(status: int) -> GenieAcsClient:
    return GenieAcsClient(
        "http://127.0.0.1:7559",
        transport=httpx.MockTransport(
            lambda _req: httpx.Response(status, json={})))


async def test_delete_device_404_is_goal_reached():
    # Tidak melempar dan menjawab string kosong tujuan tercapai
    # (putaran 331 F: nilai balik dipin, bukan hanya ketiadaan
    # galat).
    assert await _acs_client(404).delete_device("device-1") == ""


async def test_delete_device_500_still_transient_error():
    with pytest.raises(AcsError) as excinfo:
        await _acs_client(500).delete_device("device-1")
    assert excinfo.value.transient is True


async def test_delete_device_200_ok():
    # Badan JSON respons diteruskan apa adanya (mock: {}).
    assert await _acs_client(200).delete_device("device-1") == {}


# --- D4: decoder integer SNMP ------------------------------------------------

def test_onu_rx_decoder_rejects_bool_and_fractional_float():
    assert _decode_onu_rx_dbm(True) is None
    assert _decode_onu_rx_dbm(False) is None
    assert _decode_onu_rx_dbm(5470.9) is None
    assert _decode_onu_rx_dbm(5470.0) == -19.06
    assert _decode_onu_rx_dbm(5470) == -19.06


def test_olt_rx_decoder_rejects_bool_and_fractional_float():
    assert _decode_olt_rx_dbm(True) is None
    assert _decode_olt_rx_dbm(-23768.9) is None
    assert _decode_olt_rx_dbm(-23768.0) == -23.77
    assert _decode_olt_rx_dbm(-23768) == -23.77


def test_phase_state_rejects_bool_and_fractional_float():
    assert phase_state_to_status(True) == "unknown"
    assert phase_state_to_status(3.9) == "unknown"
    assert phase_state_to_status(3.0) == "online"
    assert phase_state_to_status(3) == "online"
    assert phase_state_to_status(1) == "los"


async def test_profile_catalog_kbps_fractional_float_unreadable(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_TCONT_PROFILE_NAME:
            return [(f"{OID_TCONT_PROFILE_NAME}.1", "PAKET-10M")]
        if base_oid == OID_TCONT_PROFILE_MAX_KBPS:
            return [(f"{OID_TCONT_PROFILE_MAX_KBPS}.1", 100000.9)]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    _names, profiles, _invalid_rows = await driver._snmp_profile_catalog(
        OID_TCONT_PROFILE_NAME, OID_TCONT_PROFILE_MAX_KBPS, "upload")
    assert [(p.name, p.kbps) for p in profiles] == [("PAKET-10M", None)]


async def test_distance_bool_and_fractional_float_unreadable(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_DISTANCE:
            return [
                (f"{OID_ONU_DISTANCE}.{_IFX_6_1}.1", True),
                (f"{OID_ONU_DISTANCE}.{_IFX_6_1}.2", 1500.9),
                (f"{OID_ONU_DISTANCE}.{_IFX_6_1}.3", 2000),
            ]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    provisioning = await driver.fetch_provisioning()
    by_id = {o.onu_id: o.distance_m for o in provisioning.onus}
    assert by_id == {1: None, 2: None, 3: 2000}
