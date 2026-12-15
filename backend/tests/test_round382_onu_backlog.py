"""Putaran 382, antrean test ONU item 5: penyembuhan config_state
failed/initial/configuring oleh sinkron inventaris tidak boleh hanya
berdasar baris ONU terdaftar di perangkat bila snapshot membuktikan
templat provisioning operator belum terpasang (service-port/ip-host/
PPPoE kosong terbaca) sementara baris menyimpan niat provisioning.

Pola fake _adopt disalin minimal dari test_device_wins_sync.py.
Serial sintetis, DB palsu, tidak menyentuh perangkat.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

from app.drivers.types import OltInventory, OnuSnapshot
from app.services import sync_service


class _Olt:
    id = 31
    owner_id = 1
    status = None
    last_sync_at = None
    last_error = None


class _Result:
    rowcount = 1

    def scalars(self):
        return iter(())

    def __iter__(self):
        return iter(())


class _Db:
    """Session minimal: PON 6/1 ada, master VLAN management [231],
    satu ONU existing."""

    def __init__(self, existing=None, mgmt_vlan_ids=(231,)):
        self.existing = existing
        self.mgmt_vlan_ids = mgmt_vlan_ids
        self.added: list = []

    async def execute(self, stmt):
        text = str(stmt)
        if "pon_ports" in text and text.strip().lower().startswith("select"):
            return iter([(6, 1, 9)])
        if "FROM vlans" in text:
            class _Rv(_Result):
                def __iter__(self_inner):
                    return iter([SimpleNamespace(
                        id=i, vlan_id=v, type="management", olt_id=None)
                        for i, v in enumerate(self.mgmt_vlan_ids, 1)])

                def scalars(self_inner):
                    return iter([SimpleNamespace(
                        id=i, vlan_id=v, type="management", olt_id=None)
                        for i, v in enumerate(self.mgmt_vlan_ids, 1)])
            return _Rv()
        if self.existing is not None and "FROM onus" in text:
            existing = self.existing

            class _Ro(_Result):
                def scalars(self_inner):
                    return iter([existing])
            return _Ro()
        if "FROM jobs" in text:
            return _Result()
        if "INSERT INTO onus" in text:
            self.added.append(SimpleNamespace(**stmt.compile().params))
        return _Result()

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, stmt):
        return None

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = 500 + len(
                    [o for o in self.added
                     if getattr(o, "id", None) is not None])

    def begin_nested(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def _savepoint():
            yield

        return _savepoint()


class _Driver:
    def __init__(self, inv):
        self.inv = inv

    async def fetch_inventory(self):
        return self.inv


def _onu(**kw):
    base = dict(
        id=7, serial_number="TEST38200001", pon_port_id=None,
        onu_index=None, status="unknown", last_sync_at=None,
        last_seen_at=None, onu_type=None, onu_type_id=None,
        admin_state="enabled", name=None, description=None,
        customer_name=None, device_name=None, device_description=None,
        wan_vlan=None, pppoe_username=None, pppoe_password_enc=None,
        wan_mode=None, onu_mode=None, mgmt_ip_mode=None, ip_address=None,
        wan_ip_address=None, vlan_id=None, config_state="failed",
        config_method="omci", tr069_profile_id=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


async def _adopt(existing, snap, mgmt_vlan_ids=(231,)):
    inv = OltInventory(onus=[snap], vlan_ids=[])
    return await sync_service._adopt_inventory(
        _Db(existing, mgmt_vlan_ids), _Olt(), _Driver(inv),
        datetime.now(UTC))


def _snap(**kw):
    base = dict(slot=6, port=1, onu_id=40,
                serial_number="TEST38200001", status="online")
    base.update(kw)
    return OnuSnapshot(**base)


async def test_failed_with_intent_empty_template_stays_failed():
    """Authorize gagal di tengah templat: baris menyimpan niat PPPoE +
    management dhcp, snapshot terbaca tanpa service-port dan tanpa
    kandidat ip-host. Kehadiran baris di perangkat bukan bukti
    templat terpasang, jadi config_state tetap failed, termasuk pada
    siklus berikutnya (niat tidak boleh terhapus sinkron yang sama
    lalu menyembuhkan siklus sesudahnya)."""
    existing = _onu(wan_mode="pppoe", pppoe_username="testuser",
                    mgmt_ip_mode="dhcp")
    snap = _snap(service_port_indices=[], mng_read=True,
                 management_ips=[])
    out = await _adopt(existing, snap)
    assert existing.config_state == "failed"
    assert out["config_healed"] == 0

    out = await _adopt(existing, snap)
    assert existing.config_state == "failed"
    assert out["config_healed"] == 0


async def test_failed_with_intent_proven_template_heals():
    """Niat yang sama, tetapi snapshot membuktikan templat terpasang:
    service-port ada, kandidat management ada, PPPoE terbaca."""
    existing = _onu(wan_mode="pppoe", pppoe_username="testuser",
                    mgmt_ip_mode="dhcp")
    out = await _adopt(existing, _snap(
        service_port_indices=[1, 2], mng_read=True,
        management_ips=[(231, "dhcp", None, None, None, None)],
        pppoe_username="testuser", wan_vlan=100))
    assert existing.config_state == "success"
    assert out["config_healed"] == 1


async def test_failed_without_intent_empty_snapshot_still_heals():
    """Adopsi warisan tanpa niat provisioning operator: snapshot
    kosong terbaca bukan bukti lawan, penyembuhan lama berlaku."""
    existing = _onu()
    out = await _adopt(existing, _snap(
        service_port_indices=[], mng_read=True, management_ips=[]))
    assert existing.config_state == "success"
    assert out["config_healed"] == 1


async def test_failed_with_intent_unread_snapshot_still_heals():
    """Snapshot tidak terbaca (None semua) bukan bukti templat belum
    terpasang: keputusan 2026-12-03 dipertahankan."""
    existing = _onu(wan_mode="pppoe", pppoe_username="testuser",
                    mgmt_ip_mode="dhcp")
    out = await _adopt(existing, _snap(
        service_port_indices=None, mng_read=False,
        management_ips=None))
    assert existing.config_state == "success"
    assert out["config_healed"] == 1


async def test_failed_pppoe_intent_without_pppoe_stanza_stays_failed():
    """Isolasi aturan PPPoE: service-port dan kandidat management
    ada, tetapi stanza pon-onu-mng terbaca tanpa username PPPoE
    sementara baris menyimpan niat PPPoE."""
    existing = _onu(wan_mode="pppoe", pppoe_username="testuser",
                    mgmt_ip_mode="dhcp")
    out = await _adopt(existing, _snap(
        service_port_indices=[1, 2], mng_read=True,
        management_ips=[(231, "dhcp", None, None, None, None)],
        pppoe_username=None))
    assert existing.config_state == "failed"
    assert out["config_healed"] == 0


async def test_failed_mgmt_intent_without_ip_host_stays_failed():
    """Isolasi aturan ip-host: service-port ada, tetapi stanza
    terbaca tanpa kandidat ip-host sementara baris menyimpan niat
    management dhcp (tanpa niat WAN)."""
    existing = _onu(mgmt_ip_mode="dhcp")
    out = await _adopt(existing, _snap(
        service_port_indices=[1, 2], mng_read=True,
        management_ips=[]))
    assert existing.config_state == "failed"
    assert out["config_healed"] == 0


# --- Putaran 383: klasifikasi kandidat ip-host per sisi ---
# Kandidat management yang hadir tidak membuktikan kandidat WAN
# terpasang (dan sebaliknya): daftar management_ips tidak kosong
# saja tidak cukup menyembuhkan baris failed berniat dhcp/static.


async def test_failed_wan_dhcp_static_intent_only_mgmt_candidate():
    """Niat WAN dhcp/static, stanza terbaca hanya membawa kandidat
    management (231): ip-host WAN terbukti belum terpasang, jadi
    tetap failed dua siklus dan niat WAN tidak terhapus sinkron."""
    for wan_mode in ("dhcp", "static"):
        existing = _onu(wan_mode=wan_mode, onu_mode="routing",
                        mgmt_ip_mode="dhcp")
        snap = _snap(
            service_port_indices=[1, 2], mng_read=True,
            management_ips=[(231, "dhcp", None, None, None, None)])
        out = await _adopt(existing, snap)
        assert existing.config_state == "failed", wan_mode
        assert out["config_healed"] == 0, wan_mode
        out = await _adopt(existing, snap)
        assert existing.config_state == "failed", wan_mode
        assert existing.wan_mode == wan_mode


async def test_failed_mgmt_intent_only_wan_candidate():
    """Cerminannya: niat management dhcp, stanza terbaca hanya
    membawa kandidat WAN (100, di luar master management 231):
    ip-host management terbukti belum terpasang."""
    existing = _onu(mgmt_ip_mode="dhcp")
    out = await _adopt(existing, _snap(
        service_port_indices=[1, 2], mng_read=True,
        management_ips=[(100, "dhcp", None, None, None, None)]))
    assert existing.config_state == "failed"
    assert out["config_healed"] == 0
    assert existing.mgmt_ip_mode == "dhcp"


async def test_failed_wan_dhcp_intent_both_candidates_heals():
    """Kandidat management dan WAN sama-sama hadir: templat
    terbukti terpasang, penyembuhan berlaku."""
    existing = _onu(wan_mode="dhcp", onu_mode="routing",
                    mgmt_ip_mode="dhcp")
    out = await _adopt(existing, _snap(
        service_port_indices=[1, 2], mng_read=True,
        management_ips=[(231, "dhcp", None, None, None, None),
                        (100, "dhcp", None, None, None, None)]))
    assert existing.config_state == "success"
    assert out["config_healed"] == 1


async def test_failed_bridging_with_service_port_heals():
    """Bridging murni tidak memakai ip-host WAN; service-port yang
    hadir adalah bukti L2 yang tersedia di snapshot, jadi tidak
    ditahan (snapshot tidak membawa bukti ethuni/veip untuk
    menahannya tanpa mengunci baris selamanya)."""
    existing = _onu(wan_mode="bridging", onu_mode="bridging",
                    mgmt_ip_mode="dhcp")
    out = await _adopt(existing, _snap(
        service_port_indices=[1, 2], mng_read=True,
        management_ips=[(231, "dhcp", None, None, None, None)]))
    assert existing.config_state == "success"
    assert out["config_healed"] == 1


async def test_failed_mgmt_inactive_no_candidate_heals():
    """Management inactive berarti memang tidak ada ip-host
    management yang diharapkan; ketiadaan kandidat adalah keadaan
    yang benar, bukan bukti templat belum terpasang."""
    existing = _onu(mgmt_ip_mode="inactive")
    out = await _adopt(existing, _snap(
        service_port_indices=[1], mng_read=True, management_ips=[]))
    assert existing.config_state == "success"
    assert out["config_healed"] == 1


async def test_failed_wan_intent_unclassifiable_candidate_heals():
    """Master VLAN management kosong: kandidat yang hadir tidak
    bisa diklasifikasi management/WAN, jadi bukan bukti lawan dan
    penyembuhan lama berlaku."""
    existing = _onu(wan_mode="dhcp", onu_mode="routing",
                    mgmt_ip_mode="dhcp")
    out = await _adopt(existing, _snap(
        service_port_indices=[1, 2], mng_read=True,
        management_ips=[(100, "dhcp", None, None, None, None)]),
        mgmt_vlan_ids=())
    assert existing.config_state == "success"
    assert out["config_healed"] == 1
