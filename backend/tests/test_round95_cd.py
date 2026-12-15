"""Putaran 95 (C job/worker + D integrasi device).

C1: tahap metrik rantai onboarding menandai success on job
metrik penuh yang fase inventaris CLI-nya gagal (sukses parsial
optik/health). Tahap "Inventaris" belum membaca inventaris,
tetapi rantai berakhir success seolah onboarding tuntas. Kini
satu kali antre ulang, lalu tahap failed dengan sebab
inventarisnya.

C2: reboot/reset pabrik ACS yang terkirim menandai ONU offline
only dengan status + rx=None. Tx/OLT Rx/temperature lama tetap tampil
sebagai bacaan kini, dan sinkron status berikutnya is not melihat
perubahan status sehingga kejadian down is not pernah tercatat
(last_down_at/last_down_reason/history). Penanda kini lengkap
seperti jalur sinkron status: history status_change, penanda
down, seluruh kolom optik dikosongkan (definisi bersama
core.signal.clear_optical).

D1: derive WAN TR-069 mengarang mode dari ketiadaan bukti:
AddressingType absen menjadi dhcp (lalu kredensial PPPoE
tersimpan dibersihkan apply_derived_wan) dan ConnectionType
absen menjadi routing. Mode yang unreadable kini None jujur;
koneksi PPP tetap membuktikan PPPoE.

D2: ringkasan device ACS meledak AttributeError bila node pohon
not dict (balasan NBI rusak/sebagian): _val dan rantai .get
di device_summary/find_wan_instances mengasumsikan dict. Node
not dict kini berarti unreadable (None/kosong), not 500.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.signal import OPTICAL_COLUMNS
from app.models.onu import OnuSignalHistory
from app.services import genieacs_service as acs
from app.services import job_service, olt_onboarding, tr069_service


# --- C1: tahap inventaris onboarding vs inventory_failed -------------------

class _Db:
    """Sesi palsu: get(Job, id) membaca peta job uji."""

    def __init__(self, jobs: dict | None = None):
        self.jobs = jobs or {}

    async def get(self, _model, job_id):
        return self.jobs.get(job_id)

    async def execute(self, stmt, *_a, **_kw):
        # Bacaan kolom Job rantai (putaran 597), bukan db.get.
        job = self.jobs.get(stmt.compile().params.get("id_1"))
        return SimpleNamespace(first=lambda: job)

    async def scalar(self, stmt, *_a, **_kw):
        # _adoptable membaca payload saja (putaran 597).
        job = self.jobs.get(stmt.compile().params.get("id_1"))
        return getattr(job, "payload", None)


def _chain_at_metrics(job_id: int) -> dict:
    record = olt_onboarding._blank(datetime.now(UTC), "uji", None)
    record["state"] = "running"
    record["stages"][0]["status"] = "success"
    record["stages"][1]["status"] = "running"
    record["stages"][1]["job_id"] = job_id
    return record


def _metrics_job(result: dict) -> SimpleNamespace:
    return SimpleNamespace(status="success", result=result,
                           error_message=None,
                           finished_at=datetime.now(UTC))


async def test_tahap_metrik_inventory_failed_antre_ulang_sekali():
    record = _chain_at_metrics(77)
    db = _Db({77: _metrics_job({"inventory_failed": True,
                                "inventory_error": "timeout CLI",
                                "olt_marked_ok": True})})
    changed = await olt_onboarding._advance_one(db, 7, record)
    assert changed is True
    stage = record["stages"][1]
    assert stage["status"] == "pending"
    assert stage["job_id"] is None
    assert stage["inventory_retried"] is True
    assert record["state"] == "running"


async def test_tahap_metrik_inventory_failed_kedua_gagal_jujur():
    record = _chain_at_metrics(78)
    record["stages"][1]["inventory_retried"] = True
    db = _Db({78: _metrics_job({"inventory_failed": True,
                                "inventory_error": "timeout CLI"})})
    changed = await olt_onboarding._advance_one(db, 7, record)
    assert changed is True
    stage = record["stages"][1]
    assert stage["status"] == "failed"
    assert "timeout CLI" in stage["error"]
    assert record["state"] == "failed"


async def test_tahap_metrik_sukses_utuh_tetap_success(monkeypatch):
    """Kontrol sehat: job penuh tanpa inventory_failed tetap
    menandai tahap success dan rantai lanjut ke tahap berikut."""
    record = _chain_at_metrics(79)
    db = _Db({79: _metrics_job({"onus_added": 3, "onus_updated": 1})})
    monkeypatch.setattr(olt_onboarding, "_existing_job_id",
                        AsyncMock(return_value=None))
    monkeypatch.setattr(job_service, "enqueue",
                        AsyncMock(return_value=SimpleNamespace(id=99)))
    changed = await olt_onboarding._advance_one(db, 7, record)
    assert changed is True
    stage = record["stages"][1]
    assert stage["status"] == "success"
    assert stage["count"] == 4
    assert record["stages"][2]["status"] == "running"


# --- C2: penanda offline reboot/reset ACS -----------------------------------

class _AcsDb:
    def __init__(self, onu):
        self.onu = onu
        self.added = []

    async def get(self, _model, _id):
        return self.onu

    def add(self, row):
        self.added.append(row)

    async def commit(self):
        pass


def _online_onu() -> SimpleNamespace:
    return SimpleNamespace(
        id=5, deleted_at=None, config_method="tr069", status="online",
        rx_power_dbm=-22.5, tx_power_dbm=2.1, olt_rx_power_dbm=-24.0,
        temperature_c=41.0, voltage_v=3.3, bias_current_ma=12.0,
        last_down_at=None, last_down_reason=None)


def _acs_job(kind: str) -> SimpleNamespace:
    return SimpleNamespace(id=9, job_type=kind, onu_id=5,
                           created_by=None, payload={})


async def _run_reboot(monkeypatch, onu, *, queued: bool):
    client = SimpleNamespace(
        reboot=AsyncMock(return_value=queued),
        factory_reset=AsyncMock(return_value=queued))
    monkeypatch.setattr(tr069_service, "_resolve_device",
                        AsyncMock(return_value=(client, "DEV-1")))
    monkeypatch.setattr(tr069_service, "_record_acs", AsyncMock())
    db = _AcsDb(onu)
    result = await tr069_service.run_acs_action(db, _acs_job("tr069_reboot"))
    return db, result


async def test_reboot_acs_terkirim_menandai_down_lengkap(monkeypatch):
    onu = _online_onu()
    db, result = await _run_reboot(monkeypatch, onu, queued=False)
    assert result["queued"] is False
    assert onu.status == "offline"
    assert onu.last_down_reason == "reboot"
    assert onu.last_down_at is not None
    for column in OPTICAL_COLUMNS:
        assert getattr(onu, column) is None, column
    history = [r for r in db.added if isinstance(r, OnuSignalHistory)]
    assert len(history) == 1
    assert history[0].status == "offline"
    assert history[0].source == "status_change"
    # Angka terakhir hidup di history, bukan hilang.
    assert float(history[0].rx_power_dbm) == -22.5
    assert float(history[0].olt_rx_power_dbm) == -24.0


async def test_reboot_acs_terantre_tidak_menandai_offline(monkeypatch):
    """Kontrol: task ACS yang baru terantre (device belum
    menerima perintah) is not menulis status apa pun."""
    onu = _online_onu()
    db, result = await _run_reboot(monkeypatch, onu, queued=True)
    assert result["queued"] is True
    assert onu.status == "online"
    assert onu.rx_power_dbm == -22.5
    assert onu.last_down_at is None
    assert db.added == []


async def test_reboot_acs_sudah_offline_tanpa_kejadian_ganda(monkeypatch):
    onu = _online_onu()
    onu.status = "offline"
    onu.last_down_reason = "los"
    down_at = datetime(2026, 12, 1, tzinfo=UTC)
    onu.last_down_at = down_at
    db, _result = await _run_reboot(monkeypatch, onu, queued=False)
    assert onu.last_down_reason == "los"
    assert onu.last_down_at == down_at
    assert db.added == []
    for column in OPTICAL_COLUMNS:
        assert getattr(onu, column) is None, column


# --- D1: derive WAN tidak mengarang mode -------------------------------------

def _leaf(value):
    return {"_value": value}


def _wan_device(kind: str, fields: dict) -> dict:
    conn = {key: _leaf(value) for key, value in fields.items()}
    return {"InternetGatewayDevice": {"WANDevice": {"1": {
        "WANConnectionDevice": {"1": {kind: {"1": conn}}}}}}}


def _ip_device(**overrides) -> dict:
    fields = {"Name": "INTERNET", "Enable": True,
              "ConnectionStatus": "Connected",
              "ConnectionType": "IP_Routed", "AddressingType": "DHCP",
              "ExternalIPAddress": "172.29.1.5", "X_HW_SERVICELIST": "INTERNET"}
    fields.update(overrides)
    return _wan_device("WANIPConnection", fields)


def test_derive_addressing_absen_bukan_dhcp():
    device = _ip_device()
    del device["InternetGatewayDevice"]["WANDevice"]["1"][
        "WANConnectionDevice"]["1"]["WANIPConnection"]["1"]["AddressingType"]
    derived = tr069_service._derive_from_device(device)
    assert derived["wan_mode"] is None
    assert derived["onu_mode"] == "routing"
    assert derived["wan_ip_address"] == "172.29.1.5"


def test_derive_addressing_absen_tidak_membersihkan_pppoe():
    device = _ip_device()
    del device["InternetGatewayDevice"]["WANDevice"]["1"][
        "WANConnectionDevice"]["1"]["WANIPConnection"]["1"]["AddressingType"]
    derived = tr069_service._derive_from_device(device)
    onu = SimpleNamespace(
        onu_mode="routing", wan_mode="pppoe", pppoe_username="pelanggan@isp",
        pppoe_password_enc="ciphertext", wan_ip_address=None, wan_vlan=None,
        ip_address=None, mgmt_ip_mode=None)
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.pppoe_username == "pelanggan@isp"
    assert onu.pppoe_password_enc == "ciphertext"
    assert onu.wan_mode == "pppoe"


def test_derive_dhcp_terbaca_tetap_dhcp():
    derived = tr069_service._derive_from_device(_ip_device())
    assert derived["wan_mode"] == "dhcp"
    assert derived["onu_mode"] == "routing"


def test_derive_connection_type_absen_onu_mode_none():
    device = _ip_device(AddressingType="Static")
    del device["InternetGatewayDevice"]["WANDevice"]["1"][
        "WANConnectionDevice"]["1"]["WANIPConnection"]["1"]["ConnectionType"]
    derived = tr069_service._derive_from_device(device)
    assert derived["onu_mode"] is None
    assert derived["wan_mode"] == "static"


def test_derive_ppp_tanpa_connection_type():
    device = _wan_device("WANPPPConnection", {
        "Name": "INTERNET", "Enable": True,
        "ConnectionStatus": "Connected", "Username": "pelanggan@isp",
        "ExternalIPAddress": "172.29.2.5", "X_HW_SERVICELIST": "INTERNET"})
    derived = tr069_service._derive_from_device(device)
    assert derived["wan_mode"] == "pppoe"
    assert derived["onu_mode"] is None


def test_derive_ppp_bridged_tetap_bridging():
    device = _wan_device("WANPPPConnection", {
        "Name": "INTERNET", "Enable": True,
        "ConnectionStatus": "Connected", "ConnectionType": "PPPoE_Bridged",
        "Username": "pelanggan@isp", "X_HW_SERVICELIST": "INTERNET"})
    derived = tr069_service._derive_from_device(device)
    assert derived["onu_mode"] == "bridging"
    # Putaran 107 D5: PPP bridged bukan WAN PPPoE aktif; wan_mode
    # bridging dan kredensial lama tidak diadopsi lagi.
    assert derived["wan_mode"] == "bridging"
    assert derived["pppoe_username"] is None


# --- D2: ringkasan ACS tahan node bukan dict --------------------------------

def test_val_node_bukan_dict_none():
    assert acs._val("teks", "X") is None
    assert acs._val([1, 2], "X") is None
    assert acs._val(None, "X") is None


def test_device_summary_akar_rusak_tidak_meledak():
    summary = acs.device_summary({"InternetGatewayDevice": "rusak"})
    assert summary["manufacturer"] is None
    assert summary["ppp"] == []
    assert summary["ip"] == []


def test_device_summary_node_rusak_tidak_meledak():
    device = {"InternetGatewayDevice": {
        "DeviceInfo": "rusak",
        "LANDevice": {"1": {"LANHostConfigManagement": "rusak",
                            "WLANConfiguration": "rusak"}},
        "UserInterface": ["rusak"],
        "ManagementServer": 42,
        "Services": {"VoiceService": {"1": "rusak"}},
    }}
    summary = acs.device_summary(device)
    assert summary["manufacturer"] is None
    assert summary["lan_ports"] == []
    assert summary["voice"] == []


def test_find_wan_instances_akar_rusak():
    assert acs.find_wan_instances(
        {"InternetGatewayDevice": [1, 2]}) == {"ppp": [], "ip": []}


def test_device_identity_bukan_dict():
    assert acs.device_identity("rusak") == (None, None)
