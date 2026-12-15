"""Item 16 antrean test ONU (2026-12-12): authorize Routing PPPoE
TR-069 mati, rantai onu_mode OMCI gagal terminal (ONT tidak
mendukung PPPoE over OMCI) tetapi config_state tetap success;
lalu push-profile TR-069 dari Detail sukses tetapi WAN PPPoE
tersimpan tidak terpasang ulang otomatis (ACS PPP kosong) sampai
pemulihan manual onu-mode config_method tr069.

Akar terbukti dari kode: penanda config_state failed item 14
hanya menutup job tr069_set_params section wan_mode, bukan job
onu_mode OMCI yang menjadi rantai authorize/resync/replace/move
bila TR-069 mati; dan run_tr069_push selesai sesudah profil +
binding ACS tanpa menilai niat WAN tersimpan terhadap pohon ACS.

Semua fixture sintetis, DB palsu, tidak menyentuh perangkat.
"""
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import (
    CommandRejectedError,
    ConflictError,
    DriverError,
    SessionRefusedError,
)
from app.core.security import encrypt_secret
from app.drivers.types import DriverResult
from app.services import onu_action_service, onu_service, tr069_service


# ---------------------------------------------------------------- A
# Kegagalan terminal job onu_mode (rantai WAN OMCI) menandai
# config_state failed; retry belum terminal dan penolakan sesi
# (ditunda worker tanpa dihitung gagal) tidak menandai;
# keberhasilan onu_mode berikutnya menyembuhkan, delegasi TR-069
# tidak menyembuhkan sebelum anak wan_mode terbukti (item 14).

class _ModeDb:
    def __init__(self, onu):
        self.onu = onu
        self.commits = 0

    async def get(self, model, _pk):
        if model.__name__ == "User":
            return SimpleNamespace(id=1, role="admin")
        return self.onu

    async def execute(self, stmt):
        sql = str(stmt).lower()
        if sql.startswith("update onus"):
            # Penanda terminal menulis config_state lewat UPDATE
            # bersyarat (putaran 594): cerminkan efek DB-nya.
            self.onu.config_state = "failed"
            return SimpleNamespace(rowcount=1, first=lambda: None)
        if "from onus" in sql:
            # Keadaan rantai tiga kolom (putaran 594).
            row = SimpleNamespace(
                id=self.onu.id,
                deleted_at=getattr(self.onu, "deleted_at", None),
                config_state=self.onu.config_state)
            return SimpleNamespace(rowcount=1, first=lambda: row)
        # first(): aktor lima kolom load_actor (putaran 593);
        # rowcount: penanda config_state jalur galat.
        row = (1, "admin", None, None, True)
        return SimpleNamespace(rowcount=1, first=lambda: row)

    async def scalar(self, _stmt):
        # Penyembuhan failed load_only (putaran 594).
        if not hasattr(self.onu, "deleted_at"):
            self.onu.deleted_at = None
        return self.onu

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        pass


def _mode_onu(**kw):
    base = dict(id=7376, config_state="success")
    base.update(kw)
    return SimpleNamespace(**base)


def _mode_job(attempts=1, max_attempts=3):
    return SimpleNamespace(
        id=235727, onu_id=7376, created_by=1,
        started_at=datetime.now(UTC), attempts=attempts,
        max_attempts=max_attempts,
        payload={"onu_mode": "routing", "wan_mode": "pppoe",
                 "wan_vlan": 68, "pppoe_username": "test"})


def _wire_mode(monkeypatch, *, result=None, exc=None):
    async def fake_run_action(_db, _onu_id, _kind, _body, _user,
                              via_job=False, job=None):
        if exc is not None:
            raise exc
        return result

    monkeypatch.setattr(onu_action_service, "run_action",
                        fake_run_action)


@pytest.mark.asyncio
async def test_item16_onu_mode_ditolak_terminal_tandai_failed(
        monkeypatch):
    onu = _mode_onu()
    _wire_mode(monkeypatch, result={
        "ok": False, "executed": True,
        "detail": "ONT tidak mendukung PPPoE over OMCI"})
    with pytest.raises(CommandRejectedError):
        await onu_action_service.run_onu_mode_job(
            _ModeDb(onu), _mode_job(), driver=None)
    assert onu.config_state == "failed"


@pytest.mark.asyncio
async def test_item16_onu_mode_sesaat_masih_retry_tidak_tandai(
        monkeypatch):
    onu = _mode_onu()
    _wire_mode(monkeypatch, exc=DriverError("write timeout"))
    with pytest.raises(DriverError):
        await onu_action_service.run_onu_mode_job(
            _ModeDb(onu), _mode_job(attempts=1), driver=None)
    assert onu.config_state == "success"


@pytest.mark.asyncio
async def test_item16_onu_mode_sesaat_habis_tandai_failed(
        monkeypatch):
    onu = _mode_onu()
    _wire_mode(monkeypatch, exc=DriverError("write timeout"))
    with pytest.raises(DriverError):
        await onu_action_service.run_onu_mode_job(
            _ModeDb(onu), _mode_job(attempts=3), driver=None)
    assert onu.config_state == "failed"


@pytest.mark.asyncio
async def test_item16_onu_mode_penolakan_sesi_tidak_tandai(
        monkeypatch):
    # Penolakan sesi ditunda worker tanpa dihitung gagal
    # (keputusan pemilik 2026-12-02): attempts habis di atas
    # kertas bukan terminal selagi sesi lain yang menahan.
    onu = _mode_onu()
    _wire_mode(monkeypatch,
               exc=SessionRefusedError("sesi lain aktif"))
    with pytest.raises(SessionRefusedError):
        await onu_action_service.run_onu_mode_job(
            _ModeDb(onu), _mode_job(attempts=3), driver=None)
    assert onu.config_state == "success"


@pytest.mark.asyncio
async def test_item16_onu_mode_sukses_sembuhkan_failed(monkeypatch):
    onu = _mode_onu(config_state="failed")
    _wire_mode(monkeypatch, result={
        "ok": True, "executed": True, "detail": "ok"})
    out = await onu_action_service.run_onu_mode_job(
        _ModeDb(onu), _mode_job(), driver=None)
    assert out["ok"] is True
    assert onu.config_state == "success"


@pytest.mark.asyncio
async def test_item16_onu_mode_delegasi_tidak_sembuhkan(monkeypatch):
    # Delegasi TR-069 baru mengantrekan wan_mode; penyembuhan
    # milik keberhasilan anak itu (item 14), bukan induknya.
    onu = _mode_onu(config_state="failed")
    _wire_mode(monkeypatch, result={
        "ok": True, "executed": False, "job_id": 235810,
        "detail": "job tr069_set_params #235810 created"})
    out = await onu_action_service.run_onu_mode_job(
        _ModeDb(onu), _mode_job(), driver=None)
    assert out["delegated"] is True
    assert onu.config_state == "failed"


# ---------------------------------------------------------------- B
# Push-profile sukses merantai pemasangan ulang WAN tersimpan
# yang belum terbukti di pohon ACS; yang sudah terbukti dan yang
# tanpa niat WAN tidak dirantai; kegagalan rantai jujur.

def _v(value):
    return {"_value": value}


def _tree(*, ppp=None):
    wcd = {"1": {"WANIPConnection": {"1": {
        "Name": _v("1_TR069_R_VID_100"),
        "Enable": _v(True),
        "ConnectionStatus": _v("Connected"),
        "ConnectionType": _v("IP_Routed"),
        "AddressingType": _v("DHCP"),
        "ExternalIPAddress": _v("10.111.192.148"),
        "VLANID": _v(100),
    }}}}
    if ppp is not None:
        wcd["2"] = {"WANPPPConnection": {"1": ppp}}
    return {
        "_id": "DEV397",
        "InternetGatewayDevice": {
            "ManagementServer": {
                "ConnectionRequestURL": _v(
                    "http://10.111.192.148:7547/"),
            },
            "WANDevice": {"1": {"WANConnectionDevice": wcd}},
        },
    }


_PPP_PROVEN = {
    "Name": _v("2_INTERNET_R_VID_68"),
    "Enable": _v(True),
    "ConnectionStatus": _v("Connected"),
    "ConnectionType": _v("IP_Routed"),
    "Username": _v("test"),
    "VLANID": _v(68),
}


class _PushDb:
    def __init__(self, onu, profile, active_job=None):
        self.onu = onu
        self.profile = profile
        self.active_job = active_job

    async def scalar(self, _stmt):
        return self.profile

    async def get(self, model, _pk):
        if model.__name__ == "Job":
            return self.active_job
        return self.onu

    async def execute(self, stmt):
        if "from jobs" in str(stmt).lower():
            # Bacaan tipe/payload job aktif (putaran 597).
            active = self.active_job
            return SimpleNamespace(rowcount=1,
                                   first=lambda: active)
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        pass

    async def rollback(self):
        pass


class _PushDriver:
    async def set_tr069_profile(self, *_a, **_kw):
        return DriverResult(success=True, raw_command="acs ...",
                            raw_output="ok")


def _push_onu(**kw):
    base = dict(
        id=7376, olt_id=31, onu_index=106,
        serial_number="TEST00000397", config_state="success",
        config_method="omci", tr069_profile_id=None,
        genieacs_device_id=None, vlan_id=70,
        onu_mode="routing", wan_mode="pppoe", wan_vlan=68,
        pppoe_username="test",
        pppoe_password_enc=encrypt_secret("test"),
        wan_ip_address=None, wan_subnet_mask=None,
        wan_gateway=None, wan_dns=None, wan_dns_secondary=None,
        wan_remote_access=False, ip_address=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _wire_push(monkeypatch, *, tree, enqueue_exc=None):
    enqueued = []

    async def fake_enqueue(_db, job_type, **kw):
        if enqueue_exc is not None:
            raise enqueue_exc
        enqueued.append((job_type, kw))
        return SimpleNamespace(id=235900)

    class _Client:
        async def get_device(self, _device_id, **_kw):
            return tree

    async def fake_none(*_a, **_kw):
        return None

    async def fake_true(*_a, **_kw):
        return True

    async def fake_load(_db, _job):
        return _wire_push.onu, SimpleNamespace(slot=2, port=6)

    async def fake_mgmt_vlan(_db, _onu, _profile):
        return 100

    async def fake_client(_db):
        return _Client()

    async def fake_registered(*_a, **_kw):
        return "DEV397"

    monkeypatch.setattr(tr069_service, "_load_onu_pon", fake_load)
    monkeypatch.setattr(
        tr069_service, "_validate_tr069_push_path", fake_none)
    monkeypatch.setattr(
        tr069_service, "_resolve_mgmt_vlan", fake_mgmt_vlan)
    monkeypatch.setattr(
        onu_service, "_require_position_serial", fake_none)
    monkeypatch.setattr(tr069_service, "_client", fake_client)
    monkeypatch.setattr(tr069_service, "_onu_mgmt_ip", fake_none)
    monkeypatch.setattr(
        tr069_service, "_await_registration", fake_registered)
    monkeypatch.setattr(tr069_service, "log_activity", fake_none)
    monkeypatch.setattr(tr069_service, "lock_acs_device", fake_true)
    monkeypatch.setattr(
        tr069_service, "_active_genieacs_holder", fake_none)
    monkeypatch.setattr(
        tr069_service, "_enqueue_displaced_cleanup", fake_none)
    monkeypatch.setattr(
        tr069_service, "_open_fh_wan_default", fake_none)
    monkeypatch.setattr(
        tr069_service, "_reject_duplicate_static_wan_ip", fake_none)
    monkeypatch.setattr(tr069_service, "enqueue", fake_enqueue)
    return enqueued


async def _run_push(monkeypatch, onu, *, tree, enqueue_exc=None,
                    active_job=None):
    _wire_push.onu = onu
    enqueued = _wire_push(monkeypatch, tree=tree,
                          enqueue_exc=enqueue_exc)
    profile = SimpleNamespace(
        id=1, name="ACS-Smartolt", is_active=True,
        acs_url="http://acs.example:7547/", username=None,
        password_enc=None, vlan_mode="management", mgmt_vlan=100,
        mgmt_priority=2)
    job = SimpleNamespace(
        id=235755, onu_id=onu.id, created_by=1,
        started_at=datetime.now(UTC), attempts=1, max_attempts=3,
        payload={"profile_id": 1, "vlan_mode": "management"})
    out = await tr069_service.run_tr069_push(
        _PushDb(onu, profile, active_job), job, _PushDriver())
    return out, enqueued


@pytest.mark.asyncio
async def test_item16_push_rantai_pppoe_tersimpan_belum_terbukti(
        monkeypatch):
    # Pohon ACS hanya koneksi manajemen: PPP kosong persis
    # kenyataan item 16 sesudah push-profile sukses.
    onu = _push_onu()
    out, enqueued = await _run_push(monkeypatch, onu, tree=_tree())
    assert onu.config_method == "tr069"
    assert out["chained_job_id"] == 235900
    assert "235900" in out["message"]
    assert len(enqueued) == 1
    job_type, kw = enqueued[0]
    assert job_type == "tr069_set_params"
    assert kw["onu_id"] == onu.id
    payload = kw["payload"]
    assert payload["section"] == "wan_mode"
    fields = payload["fields"]
    assert fields["onu_mode"] == "routing"
    assert fields["wan_mode"] == "pppoe"
    assert fields["wan_vlan"] == 68
    assert fields["pppoe_username"] == "test"
    # Password tidak ikut payload rantai: worker wan_mode
    # meresolusinya dari simpanan terenkripsi baris ONU.
    assert fields.get("pppoe_password") is None


@pytest.mark.asyncio
async def test_item16_push_pppoe_terbukti_tidak_rantai(monkeypatch):
    onu = _push_onu(config_state="failed")
    out, enqueued = await _run_push(
        monkeypatch, onu, tree=_tree(ppp=dict(_PPP_PROVEN)))
    assert enqueued == []
    assert out.get("chained_job_id") is None
    assert onu.config_state == "success"


@pytest.mark.asyncio
async def test_item16_push_tanpa_wan_tersimpan_tidak_rantai(
        monkeypatch):
    onu = _push_onu(onu_mode=None, wan_mode=None, wan_vlan=None,
                    pppoe_username=None, pppoe_password_enc=None)
    out, enqueued = await _run_push(monkeypatch, onu, tree=_tree())
    assert enqueued == []
    assert out.get("chained_job_id") is None


@pytest.mark.asyncio
async def test_item16_push_rantai_bridging_tersimpan(monkeypatch):
    onu = _push_onu(onu_mode="bridging", wan_mode="bridging",
                    pppoe_username=None, pppoe_password_enc=None)
    out, enqueued = await _run_push(monkeypatch, onu, tree=_tree())
    assert out["chained_job_id"] == 235900
    fields = enqueued[0][1]["payload"]["fields"]
    assert fields["onu_mode"] == "bridging"
    assert fields["wan_vlan"] == 68


@pytest.mark.asyncio
async def test_item16_push_wan_tidak_lengkap_jujur_failed(
        monkeypatch):
    # Niat static tersimpan tanpa trio: rantai tidak bisa
    # dibangun, push profil tetap terbukti tetapi keadaan WAN
    # dinyatakan failed, bukan success diam.
    onu = _push_onu(wan_mode="static", wan_ip_address="192.0.2.17",
                    pppoe_username=None, pppoe_password_enc=None)
    out, enqueued = await _run_push(monkeypatch, onu, tree=_tree())
    assert enqueued == []
    assert out.get("chained_job_id") is None
    assert out.get("chained_error")
    assert onu.config_state == "failed"
    assert onu.config_method == "tr069"


@pytest.mark.asyncio
async def test_item16_push_konflik_rantai_sama_di_adopsi(monkeypatch):
    # Retry push sesudah rantai terantre: job wan_mode aktif yang
    # isinya sama adalah rantai itu, id-nya dikembalikan.
    onu = _push_onu()
    active = SimpleNamespace(
        id=235901, job_type="tr069_set_params",
        payload={"section": "wan_mode", "fields": {
            "onu_mode": "routing", "wan_mode": "pppoe",
            "wan_vlan": 68, "pppoe_username": "test",
            "pppoe_password": None}})
    exc = ConflictError("still pending/running",
                        extra={"active_job_id": 235901})
    out, _enqueued = await _run_push(
        monkeypatch, onu, tree=_tree(), enqueue_exc=exc,
        active_job=active)
    assert out["chained_job_id"] == 235901
    assert onu.config_state == "success"


@pytest.mark.asyncio
async def test_item16_push_konflik_lain_jujur_failed(monkeypatch):
    # Job set-params aktif bagian lain bukan rantai WAN:
    # mengadopsinya mengklaim WAN akan terpasang padahal tidak.
    onu = _push_onu()
    active = SimpleNamespace(
        id=235902, job_type="tr069_set_params",
        payload={"section": "wlan", "fields": {"ssid": "Baru"}})
    exc = ConflictError("still pending/running",
                        extra={"active_job_id": 235902})
    out, _enqueued = await _run_push(
        monkeypatch, onu, tree=_tree(), enqueue_exc=exc,
        active_job=active)
    assert out.get("chained_job_id") is None
    assert out.get("chained_error")
    assert onu.config_state == "failed"
