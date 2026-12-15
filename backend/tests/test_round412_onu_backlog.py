"""Putaran 412: item 27 antrean test ONU + item 6 terbuka lagi.

Item 27: ganti PPPoE via TR-069 job success sesudah antrean ACS
terkuras (inform bergerak, username ACS test2) tetapi Detail
pppoe_username tetap test. Akar: tulis balik _run_wan_mode hanya
jalan bila tidak ada field terantre saat pengiriman; sesudah
perbaikan item 8 pemanggil menunggu antrean terkuras lalu job
success, tetapi tulis balik yang dilewati tidak pernah diterapkan.
Kini _run_wan_mode mengembalikan deferred_writeback dan pemanggil
menerapkannya sesudah drain terbukti.

Item 6: reboot tanpa configure terminal ditolak live di TGR C300
(job 238185); urutannya kini masuk mode config dulu, dibuktikan
tes putaran 384 yang diperbarui.
"""

from types import SimpleNamespace

from app.services import tr069_service as svc


def _onu(**kw):
    base = dict(onu_mode="routing", wan_mode="pppoe",
                pppoe_username="test", pppoe_password_enc="enc-lama",
                wan_ip_address=None, wan_subnet_mask=None,
                wan_gateway=None, wan_dns=None, wan_dns_secondary=None,
                wan_vlan=68)
    base.update(kw)
    return SimpleNamespace(**base)


def test_writeback_pppoe_mengikuti_username_baru():
    onu = _onu()
    svc._apply_wan_mode_writeback(
        onu, "routing", "pppoe",
        {"pppoe_username": "test2", "pppoe_password": "test2"}, 68)
    assert onu.pppoe_username == "test2"
    assert onu.wan_mode == "pppoe" and onu.wan_vlan == 68
    assert onu.pppoe_password_enc != "enc-lama"


def test_writeback_bridging_melepas_kredensial():
    onu = _onu()
    svc._apply_wan_mode_writeback(onu, "bridging", "bridging", {}, 68)
    assert onu.onu_mode == "bridging" and onu.wan_mode == "bridging"
    assert onu.pppoe_username is None and onu.pppoe_password_enc is None


async def test_run_wan_mode_terantre_menunda_writeback(monkeypatch):
    async def fake_wan_instance(client, device_id, kind, *_args):
        return "InternetGatewayDevice.WANDevice.1.WANConnectionDevice.1.WANPPPConnection.1", False

    async def fake_disable(client, device_id, keep_kind, keep_path=None, **_kw):
        return {"sent": [], "failed": [], "failed_transient": [],
                "queued": []}

    async def fake_edit(client, device_id, edit, base):
        return {"sent": [], "failed": [], "failed_transient": [],
                "queued": ["username", "password"]}

    async def fake_reject(db, onu, fields, lock=False):
        return None

    monkeypatch.setattr(svc, "_wan_instance", fake_wan_instance)
    monkeypatch.setattr(svc, "_disable_other_wan", fake_disable)
    monkeypatch.setattr(svc.acs, "edit_ppp_params", fake_edit)
    monkeypatch.setattr(svc, "_reject_duplicate_static_wan_ip", fake_reject)

    onu = _onu()
    res = await svc._run_wan_mode(
        None, onu, object(), "dev-1",
        {"onu_mode": "routing", "wan_mode": "pppoe",
         "pppoe_username": "test2", "pppoe_password": "test2",
         "wan_vlan": 68})
    # Belum terbukti terpasang: DB belum berubah, writeback ditunda.
    assert onu.pppoe_username == "test"
    deferred = res["deferred_writeback"]
    assert deferred is not None
    assert deferred["fields"]["pppoe_username"] == "test2"
    # Pemanggil menerapkannya sesudah antrean terkuras terbukti.
    svc._apply_wan_mode_writeback(
        onu, deferred["onu_mode"], deferred["wan_mode"],
        deferred["fields"], deferred["vlan"])
    assert onu.pppoe_username == "test2"
