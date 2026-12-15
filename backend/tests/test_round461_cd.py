"""Putaran 461 C/D: sinyal sesi teracuni pada penolakan deterministik.

_send_config bisa menghasilkan DriverResult gagal non-transient
(perintah ditolak device) yang tetap session_poisoned=True: sesudah
penolakan, _leave_config mengirim exit penutup dan exit itu timeout
sehingga transport teracuni (_broken) dan thread-nya belum terbukti
berakhir. _done membaca _broken itu ke session_poisoned hasil.

result_error (dan pasangan dict-nya _raise_for_failed_result) hanya
meneruskan sinyal itu pada cabang transient; cabang penolakan
membuat CommandRejectedError polos ber-session_poisoned=False.
Worker menilai cap zombie dari _zombie_unresolved(exc), jadi cap
per perangkat tidak pernah ditulis dan job tulis berikutnya boleh
membuka sesi config kedua selagi thread exit zombie masih hidup.
Penolakan tetap permanen; yang wajib ikut adalah sinyal zombienya.
"""
import pytest

from app.core.exceptions import CommandRejectedError, DriverError
from app.drivers.errors import result_error
from app.drivers.types import DriverResult
from app.services.onu_action_service import _raise_for_failed_result
from app.worker.main import _zombie_unresolved


def test_result_error_penolakan_teracuni_meneruskan_sinyal():
    result = DriverResult(
        success=False, raw_command="name x", raw_output="",
        message="ditolak device", transient=False,
        session_poisoned=True, disconnect_incomplete=True)
    err = result_error(result)
    assert isinstance(err, CommandRejectedError)
    assert err.session_poisoned is True
    assert err.disconnect_incomplete is True
    assert _zombie_unresolved(err) is True


def test_result_error_penolakan_teracuni_disconnect_tuntas():
    result = DriverResult(
        success=False, raw_command="name x", raw_output="",
        message="ditolak device", transient=False,
        session_poisoned=True, disconnect_incomplete=False)
    err = result_error(result)
    assert isinstance(err, CommandRejectedError)
    assert err.session_poisoned is True
    assert err.disconnect_incomplete is False
    assert _zombie_unresolved(err) is False


def test_result_error_penolakan_bersih_tetap_tanpa_sinyal():
    result = DriverResult(
        success=False, raw_command="name x", raw_output="",
        message="ditolak device")
    err = result_error(result)
    assert isinstance(err, CommandRejectedError)
    assert err.session_poisoned is False
    assert _zombie_unresolved(err) is False


def test_raise_for_failed_result_penolakan_teracuni_meneruskan_sinyal():
    with pytest.raises(CommandRejectedError) as caught:
        _raise_for_failed_result(
            {"detail": "ditolak device", "transient": False,
             "session_poisoned": True, "disconnect_incomplete": True},
            "fallback")
    err = caught.value
    assert err.session_poisoned is True
    assert err.disconnect_incomplete is True
    assert _zombie_unresolved(err) is True


def test_raise_for_failed_result_transient_tetap_driver_error():
    with pytest.raises(DriverError) as caught:
        _raise_for_failed_result(
            {"detail": "transport gagal", "transient": True,
             "session_poisoned": True, "disconnect_incomplete": False},
            "fallback")
    err = caught.value
    assert not isinstance(err, CommandRejectedError)
    assert err.session_poisoned is True
    assert err.disconnect_incomplete is False
