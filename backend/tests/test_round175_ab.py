"""Putaran 175 area A (API) + B (lapisan data).

A175-1: host OLT 0.0.0.0/multicast/reserved lolos skema dan gerbang
service: OLT tersimpan menunjuk alamat yang is not pernah menjadi
device, dan uji koneksi/probe ke 0.0.0.0 di Linux menyambung ke
localhost server sendiri dengan kredensial operator. Host wajib
alamat host IPv4 unicast yang sah (definisi core.ipv4 yang sama
dengan trio statis; loopback tetap diizinkan for lab).

A175-2: cli_username ber-spasi di tengah lolos clean_name: username
CLI adalah token tanpa spasi, Value seperti "ad min" tersimpan lalu
setiap login CLI failed dengan sebab autentikasi yang menyesatkan.

B175-1: delta_bps (sampler histori) dan _bps (LIVE) meledak
ValueError on dt NaN: penjaga `dt <= 0 or dt > max` tidak
menangkap NaN (kedua perbandingan False), lalu int(NaN) meledak.
Kontrak kedua fungsi adalah None for laju yang is not bisa
dipercaya, not galat.

B175-2: _worst_signal_status Python mengembalikan status tak
terpetakan apa adanya ("aneh"), sedangkan jalur SQL
(signal_status_rank_case + SIGNAL_RANK_STATUS) mengkanonisasikannya
menjadi "unknown". aggregate_signal_points adalah rujukan semantik
jalur SQL; status titiknya wajib sama persis.
"""

import math
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.exceptions import ValidationAppError
from app.schemas.olt import OltCreate, OltTestRequest, OltUpdate
from app.services import olt_service
from app.services.onu_service import _worst_signal_status
from app.services.onu_traffic_history_service import delta_bps
from app.services.onu_traffic_service import _bps


def _olt_create(**kw):
    base = dict(name="OLT Uji", host="10.0.0.2", cli_username="admin",
                cli_password="rahasia", snmp_community="public")
    base.update(kw)
    return OltCreate(**base)


# ---------------------------------------------------------------- A175-1

@pytest.mark.parametrize("host", ["0.0.0.0", "224.0.0.5", "240.0.0.1",
                                  "255.255.255.255"])
def test_host_olt_bukan_unicast_ditolak_skema(host):
    with pytest.raises(ValidationError):
        _olt_create(host=host)


@pytest.mark.parametrize("host", ["0.0.0.0", "224.0.0.5", "255.255.255.255"])
def test_host_olt_bukan_unicast_ditolak_patch_dan_uji(host):
    with pytest.raises(ValidationError):
        OltUpdate(host=host)
    with pytest.raises(ValidationError):
        OltTestRequest(host=host, snmp_community="public")


def test_host_olt_sah_dan_loopback_lab_tetap_lolos():
    assert str(_olt_create(host="10.0.0.2").host) == "10.0.0.2"
    assert str(_olt_create(host="127.0.0.1").host) == "127.0.0.1"


@pytest.mark.parametrize("host", ["0.0.0.0", "224.0.0.5", "240.0.0.1",
                                  "255.255.255.255"])
def test_host_olt_bukan_unicast_ditolak_service(host):
    values = {"host": host}
    with pytest.raises(ValidationAppError, match="OLT host"):
        olt_service._validate_olt_conn_values(values, create=False)


def test_host_olt_service_kanonis():
    from ipaddress import IPv4Address

    values = {"host": IPv4Address("10.0.0.2")}
    olt_service._validate_olt_conn_values(values, create=False)
    assert values["host"] == "10.0.0.2"


# ---------------------------------------------------------------- A175-2

@pytest.mark.parametrize("username", ["ad min", "admin\t", "a b c"])
def test_cli_username_ber_spasi_ditolak_skema(username):
    with pytest.raises(ValidationError):
        _olt_create(cli_username=username)


def test_cli_username_ber_spasi_ditolak_service():
    values = {"cli_username": "ad min"}
    with pytest.raises(ValidationAppError, match="cli_username"):
        olt_service._validate_olt_conn_values(values, create=False)


def test_cli_username_sah_tetap_lolos():
    assert _olt_create(cli_username="noc.admin-1").cli_username == "noc.admin-1"
    values = {"cli_username": " noc.admin-1 "}
    olt_service._validate_olt_conn_values(values, create=False)
    assert values["cli_username"] == "noc.admin-1"


# ---------------------------------------------------------------- B175-1

def test_delta_bps_dt_nan_none():
    assert delta_bps(100, 200, math.nan, 32) is None


def test_bps_live_dt_nan_none():
    assert _bps(100, 200, 32, math.nan) is None


def test_delta_bps_dt_inf_dan_nol_tetap_none():
    assert delta_bps(100, 200, math.inf, 32) is None
    assert delta_bps(100, 200, 0.0, 32) is None
    assert _bps(100, 200, 32, math.inf) is None


def test_delta_bps_normal_tidak_berubah():
    assert delta_bps(0, 375_000, 300.0, 32) == 10_000
    # _bps LIVE membatasi dt 120 detik: 375000*8/60 = 50000.
    assert _bps(0, 375_000, 32, 60.0) == 50_000


# ---------------------------------------------------------------- B175-2

def test_worst_signal_status_tak_terpetakan_unknown():
    assert _worst_signal_status(["online", "aneh"]) == "unknown"
    assert _worst_signal_status(["aneh", "online"]) == "unknown"
    assert _worst_signal_status(["aneh"]) == "unknown"


def test_worst_signal_status_terpetakan_tidak_berubah():
    assert _worst_signal_status(["online", "los"]) == "los"
    assert _worst_signal_status(["online", "offline"]) == "offline"
    assert _worst_signal_status(["dying_gasp", "power_off"]) == "dying_gasp"
    assert _worst_signal_status(["online"]) == "online"
