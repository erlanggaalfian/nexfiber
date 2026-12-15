"""Putaran 88 (rotasi backend A API + B lapisan data).

Temuan utama: field asing/tak relevan on body aksi multi-kind
diabaikan diam-diam di tiga permukaan, sehingga salah ketik field
opsional membuat aksi berjalan dengan Value bawaan/fallback dan API
menjawab sukses seolah Value operator yang dipakai:

- A1 POST /api/onus/{id}/actions/{kind} memakai body bebas per kind
  tanpa daftar kunci sah: `upload_profil` (salah ketik) pada
  speed-profile diabaikan dan only download profile yang berubah;
  kunci internal job (`_mgmt_vlan_number`) dari klien HTTP ikut
  diterima. Kini kunci di luar daftar sah kind-nya is rejected 422
  dengan nama field-nya; jalur worker (via_job) is not dinilai
  karena payload-nya dibangun server. Kind 501 tetap 501.
- A2 BulkActionBody: field aksi lain yang terisi (mis. vlan_id pada
  reboot_onu, reason on set_state) dibuang diam-diam dari payload
  job. Kini is rejected 422; null eksplisit tetap sah.
- A3 Aksi TR-069: field kind lain yang sent (mis. fields pada
  reboot, profile_id on set-params) diabaikan. Kini is rejected 422
  berdasarkan kunci yang benar-benar sent (model_fields_set).
"""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.core.exceptions import NotSupportedError, ValidationAppError
from app.routers import tr069 as tr069_router
from app.schemas.onu import BulkActionBody
from app.schemas.tr069 import Tr069ActionBody
from app.services import onu_action_service as oas

# --- A1: body bebas aksi ONU menolak field asing per kind -------------------


class _FakeOnu:
    id = 7
    olt_id = 3
    serial_number = "ZTEG12345678"
    config_method = "omci"
    config_state = "success"
    onu_index = 5
    pon_port_id = 11
    wan_vlan = 100


class _FakePon:
    slot = 1
    port = 2


def _wire_run_action(monkeypatch):
    """run_action dengan _onu_and_pon palsu dan enqueue tertangkap."""
    onu, pon = _FakeOnu(), _FakePon()
    enqueued: list = []

    async def fake_onu_pon(_db, _id, _user):
        return onu, pon

    async def fake_enqueue(_db, onu_id, job_type, user, payload=None):
        enqueued.append((onu_id, job_type, payload))
        return 4242

    monkeypatch.setattr(oas, "_onu_and_pon", fake_onu_pon)
    monkeypatch.setattr(oas.onu_service, "enqueue_onu_job_by_id", fake_enqueue)
    user = SimpleNamespace(id=1, role="admin")
    return onu, user, enqueued


async def test_reboot_field_asing_ditolak_sebelum_enqueue(monkeypatch):
    onu, user, enqueued = _wire_run_action(monkeypatch)
    with pytest.raises(ValidationAppError) as exc:
        await oas.run_action(
            None, onu.id, "reboot", {"confirm": True, "vlan_id": 100}, user)
    assert "vlan_id" in str(exc.value)
    assert enqueued == []


async def test_speed_profile_salah_ketik_ditolak_bukan_diabaikan(monkeypatch):
    # download_profile sah + upload_profil salah ketik: perilaku lama
    # mengantre job hanya dengan download profile dan menjawab sukses.
    onu, user, enqueued = _wire_run_action(monkeypatch)
    with pytest.raises(ValidationAppError) as exc:
        await oas.run_action(
            None, onu.id, "speed-profile",
            {"confirm": True, "download_profile": 5, "upload_profil": 6},
            user)
    assert "upload_profil" in str(exc.value)
    assert enqueued == []


async def test_mgmt_ip_kunci_internal_dari_klien_ditolak(monkeypatch):
    onu, user, enqueued = _wire_run_action(monkeypatch)
    with pytest.raises(ValidationAppError) as exc:
        await oas.run_action(
            None, onu.id, "mgmt-ip",
            {"confirm": True, "mode": "inactive", "_mgmt_vlan_number": 100},
            user)
    assert "_mgmt_vlan_number" in str(exc.value)
    assert enqueued == []


async def test_delete_salah_ketik_reason_ditolak(monkeypatch):
    onu, user, enqueued = _wire_run_action(monkeypatch)
    with pytest.raises(ValidationAppError):
        await oas.run_action(
            None, onu.id, "delete",
            {"confirm": True, "reason": "duplikat", "reson": "duplikat"},
            user)
    assert enqueued == []


async def test_reboot_body_bersih_tetap_jalan(monkeypatch):
    onu, user, enqueued = _wire_run_action(monkeypatch)
    out = await oas.run_action(None, onu.id, "reboot", {"confirm": True}, user)
    assert out["ok"] is True and out["job_id"] == 4242
    assert enqueued and enqueued[0][1] == "reboot_onu"


async def test_kind_501_tetap_501_bukan_422_field_asing(monkeypatch):
    onu, user, enqueued = _wire_run_action(monkeypatch)
    with pytest.raises(NotSupportedError):
        await oas.run_action(
            None, onu.id, "iptv", {"confirm": True, "enabled": True}, user)
    assert enqueued == []


# Daftar kunci sah tiap kind: kunci sah diterima gerbang, satu kunci
# asing ditolak. Gerbang dinilai langsung supaya semua kind ter-cover
# tanpa menjalankan eksekusi device-nya.
LEGIT_KEYS = {
    "attached-vlans": {"vlans"},
    "onu-mode": {"onu_mode", "wan_mode", "wan_vlan", "wan_remote",
                 "wan_remote_access", "config_method", "pppoe_username",
                 "pppoe_password", "wan_ip", "subnet_mask", "gateway",
                 "dns", "nat"},
    "eth-port": {"port", "enabled", "mode", "vlan_id", "allowed_vlans",
                 "dhcp"},
    "wifi-port": {"port", "enabled", "mode", "vlan_id", "allowed_vlans",
                  "ssid", "auth_mode", "password", "dhcp"},
    "wifi-clear": {"port"},
    "external-id": {"external_id"},
    "onu-type": {"onu_type_id"},
    "speed-profile": {"download_profile", "upload_profile"},
    "move": {"board", "port"},
    "replace-sn": {"new_sn", "onu_type_name"},
    "mgmt-ip": {"mode", "vlan_id", "ip", "netmask", "gateway", "wan_remote"},
    "voip-enable": {"port", "phone_number", "password"},
    "voip-disable": {"port", "phone_number", "password"},
    "reboot": set(),
    "disable": set(),
    "enable": set(),
    "resync-config": set(),
    "delete": {"reason", "details"},
}


@pytest.mark.parametrize("kind,keys", sorted(LEGIT_KEYS.items()))
def test_gerbang_field_asing_per_kind(kind, keys):
    body = {"confirm": True, **{k: None for k in keys}}
    oas._reject_foreign_action_fields(kind, body)  # tidak melempar
    with pytest.raises(ValidationAppError):
        oas._reject_foreign_action_fields(
            kind, {**body, "field_asing_xyz": 1})


def test_gerbang_field_asing_dilewati_jalur_job():
    # Payload worker dibangun server dan memuat kunci internal sah
    # (_mgmt_*, _old_wan_vlan): gerbang klien tidak menilai jalur ini.
    oas._reject_foreign_action_fields(
        "mgmt-ip", {"confirm": True, "mode": "static",
                    "_mgmt_vlan_number": 100, "_mgmt_profile": "mgmt"},
        via_job=True)
    oas._reject_foreign_action_fields(
        "onu-mode", {"confirm": True, "onu_mode": "bridging",
                     "_old_wan_vlan": 100, "config_method": "omci"},
        via_job=True)


# --- A2: BulkActionBody menolak field aksi lain -----------------------------


def test_bulk_reboot_dengan_vlan_id_ditolak():
    with pytest.raises(PydanticValidationError):
        BulkActionBody(serials=["ZTEG12345678"], action="reboot_onu",
                       vlan_id=100)


def test_bulk_set_state_dengan_reason_ditolak():
    with pytest.raises(PydanticValidationError):
        BulkActionBody(serials=["ZTEG12345678"], action="set_state",
                       enabled=True, reason="duplikat")


def test_bulk_apply_profile_dengan_enabled_ditolak():
    with pytest.raises(PydanticValidationError):
        BulkActionBody(serials=["ZTEG12345678"], action="apply_speed_profile",
                       download_speed_profile_id=5, enabled=True)


def test_bulk_field_relevan_dan_null_tetap_sah():
    BulkActionBody(serials=["ZTEG12345678"], action="set_state", enabled=True)
    BulkActionBody(serials=["ZTEG12345678"], action="delete_onu",
                   reason="other", details="rincian")
    BulkActionBody(serials=["ZTEG12345678"], action="apply_speed_profile",
                   download_speed_profile_id=5)
    BulkActionBody(serials=["ZTEG12345678"], action="set_onu_vlan", vlan_id=9)
    # Null eksplisit bukan field terisi: UI yang mengirim null tetap sah.
    BulkActionBody(serials=["ZTEG12345678"], action="reboot_onu", vlan_id=None,
                   enabled=None, reason=None)


# --- A3: aksi TR-069 menolak field kind lain ---------------------------------


def _wire_tr069(monkeypatch):
    enqueued: list = []

    async def fake_enqueue(_db, onu_id, kind, payload, user):
        enqueued.append((onu_id, kind, payload))
        return 777

    monkeypatch.setattr(tr069_router.svc, "enqueue_action", fake_enqueue)
    return enqueued


async def test_tr069_reboot_dengan_fields_ditolak(monkeypatch):
    enqueued = _wire_tr069(monkeypatch)
    body = Tr069ActionBody(fields={"ssid": "x"})
    with pytest.raises(ValidationAppError):
        await tr069_router.onu_tr069_action(7, "reboot", body, None, None)
    assert enqueued == []


async def test_tr069_set_params_dengan_profile_id_ditolak(monkeypatch):
    enqueued = _wire_tr069(monkeypatch)
    body = Tr069ActionBody(section="wlan", fields={"ssid": "x"}, profile_id=3)
    with pytest.raises(ValidationAppError):
        await tr069_router.onu_tr069_action(7, "set-params", body, None, None)
    assert enqueued == []


async def test_tr069_push_profile_dengan_section_ditolak(monkeypatch):
    enqueued = _wire_tr069(monkeypatch)
    body = Tr069ActionBody(profile_id=3, section="wlan")
    with pytest.raises(ValidationAppError):
        await tr069_router.onu_tr069_action(7, "push-profile", body, None, None)
    assert enqueued == []


async def test_tr069_kind_bersih_tetap_jalan(monkeypatch):
    enqueued = _wire_tr069(monkeypatch)
    out = await tr069_router.onu_tr069_action(
        7, "reboot", Tr069ActionBody(), None, None)
    assert out.job_id == 777
    out = await tr069_router.onu_tr069_action(
        7, "refresh", Tr069ActionBody(paths=["InternetGatewayDevice.LANDevice"]),
        None, None)
    assert out.job_id == 777
    out = await tr069_router.onu_tr069_action(
        7, "set-params",
        Tr069ActionBody(section="wlan", fields={"ssid": "x"}, wlan_index=2),
        None, None)
    assert out.job_id == 777
    assert len(enqueued) == 3
