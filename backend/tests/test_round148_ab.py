"""Putaran 148 (2026-12-07): audit A API + B lapisan data.

Temuan putaran ini adalah sisa celah pola putaran 145 (JSONB korup
meledak di pembaca) dan satu kejujuran dropdown:

- B148-1: `update_olt_settings` membangun `dict(olt.settings or {})`
  tanpa penjaga: settings JSONB not objek (daftar/teks/angka hasil
  suntingan manual DB) melempar ValueError/TypeError sehingga PUT
  settings menjawab 500, padahal jalur baca `_settings_out` sudah
  memperlakukan bentuk itu sebagai settings kosong.
- B148-2: `float()` polos atas int raksasa melempar OverflowError
  (not inf seperti float teks): satu Value JSONB/pohon ACS korup
  berdigit ratusan meledakkan pembaca ambang signal
  (`_coerce_dbm`), epoch revokasi token (tiap request
  terautentikasi), daya optik ACS, gerbang timeout NBI, dan
  validasi ambang/insertion-loss menjadi 500, bukan
  default/422 jujur. Satu helper `safe_float` di payload_int.
- A148-1: `config_options` menawarkan speed profile aktif yang
  has not been pushed to the OLT tanpa penanda, padahal semua jalur apply
  menolaknya ("belum di-push"): dropdown modal is not punya data
  for menandai pilihan yang pasti is rejected itu. Entri kini
  membawa `pushed` aditif.
"""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from app.core.payload_int import safe_float
from app.core.signal import olt_reject_below_dbm, olt_signal_warn_dbm
from app.models.setting import Setting
from app.models.user import User
from app.schemas.olt_settings import OltSettingsUpdate
from app.services import (
    auth_service,
    genieacs_service,
    master_data_service,
    olt_service,
    onu_action_service,
    onu_service,
)

HUGE = 10 ** 400


# --- B148-2: safe_float satu definisi ----------------------------------------

@pytest.mark.parametrize("raw", [HUGE, -(10 ** 400), "abc", "", True, False,
                                 None, [], {}, float("nan"), float("inf"),
                                 float("-inf"), Decimal("NaN"),
                                 Decimal("Infinity"), Decimal("1E+999")])
def test_safe_float_tidak_sah_none(raw):
    assert safe_float(raw) is None


@pytest.mark.parametrize("raw,expected", [
    (5, 5.0), (-25, -25.0), (2.5, 2.5), ("-25.5", -25.5),
    (" 3.25 ", 3.25), (Decimal("-25.5"), -25.5), ("1e2", 100.0),
])
def test_safe_float_sah(raw, expected):
    assert safe_float(raw) == expected


def test_ambang_settings_int_raksasa_jatuh_default():
    # Kode lama: float(10**400) OverflowError -> GET settings 500.
    assert olt_signal_warn_dbm({"signal_warn_dbm": HUGE}) == -30.0
    assert olt_reject_below_dbm({"reject_below_dbm": HUGE}) is None
    assert olt_signal_warn_dbm({"signal_warn_dbm": -25}) == -25.0


def test_optical_power_acs_int_raksasa_none():
    dev = {"VirtualParameters": {"OpticalPower": {"_value": HUGE}}}
    assert genieacs_service._optical_power(dev) is None
    dev_ok = {"VirtualParameters": {"OpticalPower": {"_value": -21.5}}}
    assert genieacs_service._optical_power(dev_ok) == -21.5


async def test_timeout_nbi_int_raksasa_acs_error():
    client = genieacs_service.GenieAcsClient("http://127.0.0.1:7559")
    with pytest.raises(genieacs_service.AcsError):
        await client._request_status("GET", "/devices", timeout=HUGE)


class _SettingDb:
    def __init__(self, row):
        self._row = row

    async def get(self, _model, _key):
        return self._row


async def test_revocation_epoch_int_raksasa_none():
    db = _SettingDb(Setting(
        key=auth_service.REVOKED_BEFORE_KEY, value={"7": HUGE}))
    assert await auth_service.revocation_epoch(db, 7) is None


def test_revocation_from_values_int_raksasa():
    revoked, epoch = auth_service._revocation_from_values(
        {auth_service.REVOKED_BEFORE_KEY: {"7": HUGE}}, 7, None)
    assert revoked is False
    assert epoch is None


def test_token_revoked_iat_raksasa():
    # iat tak terbaca sebagai angka finite = tidak bisa membuktikan
    # terbit sesudah logout: tercabut, bukan OverflowError 500.
    assert auth_service.token_revoked_by_epoch({"iat": HUGE}, 100.0) is True
    assert auth_service.token_revoked_by_epoch({"iat": 200}, 100.0) is False


def test_insertion_loss_int_raksasa_422():
    with pytest.raises(ValidationAppError):
        master_data_service._validate_splitter_text_values(
            {"insertion_loss_db": HUGE})
    values = {"insertion_loss_db": 3}
    master_data_service._validate_splitter_text_values(values)
    assert values["insertion_loss_db"] == 3.0


# --- B148-1 + B148-2: update_olt_settings ------------------------------------

class _SettingsDb:
    bind = None

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _obj):
        pass

    async def scalar(self, *_a, **_k):
        return None

    async def execute(self, *_a, **_k):
        return SimpleNamespace(rowcount=0)


async def _noop_log(*_args, **_kwargs):
    return None


def _settings_olt(settings):
    return SimpleNamespace(
        id=3, name="WNG", host="10.0.0.3", vendor="zte", model="C320",
        cli_protocol="ssh", cli_port=22, cli_username="admin",
        cli_password_enc=b"enc", cli_enable_password_enc=None,
        snmp_version="2c", snmp_port=161, snmp_community_enc=b"enc",
        snmp_community_rw_enc=None, max_onu_per_port=128,
        software_version="2.1.0", firmware_version="1.0",
        settings=settings, is_active=True)


def _settings_setup(monkeypatch, settings):
    olt = _settings_olt(settings)

    async def fake_get_olt(_db, _olt_id, _user):
        return olt

    async def fake_lock(_db, _olt_id):
        return olt

    monkeypatch.setattr(olt_service, "get_olt", fake_get_olt)
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt", fake_lock)
    monkeypatch.setattr(olt_service, "log_activity", _noop_log)
    return olt


def _actor():
    return User(id=1, username="uji", role="superadmin")


@pytest.mark.parametrize("corrupt", [["x"], "teks", 5, 3.5, True])
async def test_update_settings_jsonb_bukan_objek(monkeypatch, corrupt):
    # Kode lama: dict(["x"]) ValueError, dict(5) TypeError -> 500.
    olt = _settings_setup(monkeypatch, corrupt)
    body = OltSettingsUpdate.model_construct(
        _fields_set={"signal_warn_dbm"}, signal_warn_dbm=-28)
    out = await olt_service.update_olt_settings(
        _SettingsDb(), 3, body, _actor())
    assert out.signal_warn_dbm == -28.0
    assert olt.settings == {"signal_warn_dbm": -28.0}


async def test_update_settings_noop_jsonb_bukan_objek(monkeypatch):
    olt = _settings_setup(monkeypatch, ["x"])
    body = OltSettingsUpdate.model_construct(_fields_set=set())
    out = await olt_service.update_olt_settings(
        _SettingsDb(), 3, body, _actor())
    assert out.signal_warn_dbm == -30.0
    assert olt.settings == ["x"]  # no-op tidak menulis ulang


async def test_update_settings_ambang_int_raksasa_422(monkeypatch):
    _settings_setup(monkeypatch, {})
    body = OltSettingsUpdate.model_construct(
        _fields_set={"signal_warn_dbm"}, signal_warn_dbm=HUGE)
    with pytest.raises(ValidationAppError):
        await olt_service.update_olt_settings(
            _SettingsDb(), 3, body, _actor())


async def test_update_settings_ambang_tersimpan_raksasa(monkeypatch):
    # Ambang tersimpan korup raksasa: PATCH ambang kritis menilai
    # pasangan terhadap keadaan akhir lewat _coerce_dbm; kode lama
    # OverflowError di penilaian itu.
    olt = _settings_setup(monkeypatch, {"signal_warn_dbm": HUGE})
    body = OltSettingsUpdate.model_construct(
        _fields_set={"signal_critical_dbm"}, signal_critical_dbm=-33)
    out = await olt_service.update_olt_settings(
        _SettingsDb(), 3, body, _actor())
    assert out.signal_critical_dbm == -33.0
    assert out.signal_warn_dbm == -30.0
    assert olt.settings["signal_critical_dbm"] == -33.0


async def test_update_settings_sah_tetap(monkeypatch):
    olt = _settings_setup(monkeypatch, {"signal_warn_dbm": -28.0})
    body = OltSettingsUpdate.model_construct(
        _fields_set={"signal_warn_dbm"}, signal_warn_dbm=-28)
    out = await olt_service.update_olt_settings(
        _SettingsDb(), 3, body, _actor())
    assert out.signal_warn_dbm == -28.0
    assert olt.settings == {"signal_warn_dbm": -28.0}


# --- B148-2: refresh detail nilai driver raksasa ------------------------------

async def test_refresh_detail_nilai_raksasa_tanpa_bacaan(monkeypatch):
    onu = SimpleNamespace(
        id=9, olt_id=3, pon_port_id=4, onu_index=2,
        serial_number="BDCMB1E3C830", rx_power_dbm=-24.0,
        tx_power_dbm=2.0, olt_rx_power_dbm=-26.0, temperature_c=40.0,
        voltage_v=3.3, bias_current_ma=10.0, distance_m=500,
        software_version="1.0", hardware_version="1.0",
        last_sync_at=None)
    pon = SimpleNamespace(slot=1, port=2)
    detail = SimpleNamespace(
        serial_number="BDCMB1E3C830", phase_state="working",
        rx_power_dbm=HUGE, tx_power_dbm=HUGE, olt_rx_power_dbm=-25.0,
        temperature_c=HUGE, voltage_v=3.2, bias_current_ma=None,
        distance_m=HUGE, software_version="2.0",
        software_version_standby=None, hardware_version="1.1",
        raw_command="show", running_config="cfg", online_duration_s=60)

    async def fake_load(_db, _job):
        return onu, pon

    async def fake_unchanged(_db, _onu, _identity):
        return True

    class _Driver:
        async def fetch_onu_detail(self, *_a):
            return detail

    monkeypatch.setattr(onu_service, "_load_positioned", fake_load)
    monkeypatch.setattr(onu_service, "_identity_unchanged", fake_unchanged)
    monkeypatch.setattr(onu_service, "log_activity", _noop_log)
    job = SimpleNamespace(id=5, created_by=1)
    out = await onu_service.refresh_onu_detail(_SettingsDb(), job, _Driver())
    # Nilai raksasa = tanpa bacaan: kolom lama dipertahankan (ONU
    # online), nilai sah tetap tertulis.
    assert onu.rx_power_dbm == -24.0
    assert onu.tx_power_dbm == 2.0
    assert onu.olt_rx_power_dbm == -25.0
    assert onu.temperature_c == 40.0
    assert onu.voltage_v == 3.2
    assert onu.distance_m == 500
    assert out["phase_state"] == "working"


# --- A148-1: config_options penanda pushed ------------------------------------

async def test_config_options_speed_profile_pushed(monkeypatch):
    onu = SimpleNamespace(id=9, olt_id=3, pon_port_id=4, splitter_id=None)
    pon = SimpleNamespace(slot=1, port=2)
    profiles = [
        SimpleNamespace(id=1, name="SMARTOLT-20M", direction="download",
                        speed_kbps=20480, device_profile_id="20M"),
        SimpleNamespace(id=2, name="50M", direction="download",
                        speed_kbps=51200, device_profile_id=None),
    ]

    async def fake_onu_and_pon(_db, _onu_id, _user):
        return onu, pon

    async def fake_vlans(_db, _olt_id, _scope, **_kw):
        return []

    async def fake_profiles(_db, _olt_id, _scope, **_kw):
        # Putaran 159: config_options membaca proyeksi kolom.
        return [(p.id, p.name, p.direction, p.speed_kbps,
                 p.device_profile_id) for p in profiles]

    class _Empty:
        def __iter__(self):
            return iter([])

        def scalars(self):
            return SimpleNamespace(all=lambda: [])

    class _Db:
        async def execute(self, *_a, **_k):
            return _Empty()

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", fake_onu_and_pon)
    monkeypatch.setattr(onu_action_service.onu_repo, "list_vlan_options", fake_vlans)
    monkeypatch.setattr(
        onu_action_service.onu_repo, "list_speed_profile_options", fake_profiles)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    out = await onu_action_service.config_options(_Db(), 9, user)
    by_id = {p["id"]: p for p in out["speed_profiles"]}
    assert by_id[1]["pushed"] is True
    assert by_id[2]["pushed"] is False
    assert by_id[1]["name"] == "20M"
