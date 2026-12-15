"""Putaran 438, antrean test ONU item 28: config_state failed akibat
rantai WAN terminal gagal tidak boleh disembuhkan sinkron inventaris
hanya karena baris ONU terdaftar dan kandidat ip-host dua sisi hadir.

Niat PPPoE operator pada kasus item 28 hanya ada di payload job
tr069_set_params section wan_mode yang terminal failed; write-back
baris hanya sesudah sukses, jadi baris tetap Routing DHCP tanpa
pppoe_username dan penilaian templat putaran 382/383 lolos. Penyembuhan
baru boleh sesudah bukti sukses yang lebih baru (wan_mode/onu_mode/
resync/authorize). Serial sintetis, DB palsu, tanpa perangkat.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.drivers.types import OltInventory, OnuSnapshot
from app.services import sync_service

_T0 = datetime(2026, 12, 13, 1, 0, tzinfo=UTC)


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
    """Session minimal pola test_round382: PON 6/1, master VLAN
    management [100], satu ONU existing, plus baris job relevan
    (onu_id, job_type, status, section, stamp, id) untuk query
    penahan penyembuhan. Query job lain (aktif) menjawab kosong."""

    def __init__(self, existing, jobs=()):
        self.existing = existing
        self.jobs = list(jobs)
        self.added: list = []
        self.job_queries: list[str] = []

    async def execute(self, stmt):
        text = str(stmt)
        if "pon_ports" in text and text.strip().lower().startswith("select"):
            return iter([(6, 1, 9)])
        if "FROM vlans" in text:
            class _Rv(_Result):
                def __iter__(self_inner):
                    return iter([SimpleNamespace(
                        id=1, vlan_id=100, type="management",
                        olt_id=None)])

                def scalars(self_inner):
                    return iter([SimpleNamespace(
                        id=1, vlan_id=100, type="management",
                        olt_id=None)])
            return _Rv()
        if "FROM onus" in text:
            existing = self.existing

            class _Ro(_Result):
                def scalars(self_inner):
                    return iter([existing])
            return _Ro()
        if "FROM jobs" in text:
            self.job_queries.append(text)
            if "payload" in text:
                jobs = self.jobs

                class _Rj(_Result):
                    def __iter__(self_inner):
                        return iter(jobs)
                return _Rj()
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
        id=7, serial_number="TEST43800001", pon_port_id=None,
        onu_index=None, status="dying_gasp", last_sync_at=None,
        last_seen_at=None, onu_type=None, onu_type_id=None,
        admin_state="enabled", name=None, description=None,
        customer_name=None, device_name=None, device_description=None,
        wan_vlan=68, pppoe_username=None, pppoe_password_enc=None,
        wan_mode="dhcp", onu_mode="routing", mgmt_ip_mode="dhcp",
        ip_address="10.111.192.148", wan_ip_address=None, vlan_id=None,
        config_state="failed", config_method="tr069",
        tr069_profile_id=3,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _snap(**kw):
    base = dict(
        slot=6, port=1, onu_id=40, serial_number="TEST43800001",
        status="dying_gasp", service_port_indices=[1, 2],
        mng_read=True,
        management_ips=[(100, "dhcp", None, None, None, None),
                        (68, "dhcp", None, None, None, None)],
        pppoe_username=None, wan_vlan=68)
    base.update(kw)
    return OnuSnapshot(**base)


async def _adopt(existing, jobs=()):
    inv = OltInventory(onus=[_snap()], vlan_ids=[])
    db = _Db(existing, jobs)
    out = await sync_service._adopt_inventory(
        db, _Olt(), _Driver(inv), datetime.now(UTC))
    return out, db


def _job(job_id, job_type, status, section, minutes):
    return (7, job_type, status, section,
            _T0 + timedelta(minutes=minutes), job_id)


async def test_item28_failed_wan_chain_stays_failed():
    """Kasus persis item 28: dying_gasp, baris Routing DHCP
    wan_vlan 68 tanpa pppoe_username, management DHCP, kandidat
    management+WAN hadir, tetapi job wan_mode PPPoE terminal
    failed. Dua siklus sinkron tidak menyembuhkan."""
    existing = _onu()
    jobs = [_job(242501, "tr069_set_params", "failed", "wan_mode", 0)]
    out, db = await _adopt(existing, jobs)
    assert existing.config_state == "failed"
    assert out["config_healed"] == 0
    assert any("payload" in q for q in db.job_queries)

    out, _ = await _adopt(existing, jobs)
    assert existing.config_state == "failed"
    assert out["config_healed"] == 0
    assert existing.wan_mode == "dhcp"
    assert existing.pppoe_username is None


async def test_failed_onu_mode_chain_stays_failed():
    """Rantai WAN OMCI (onu_mode) terminal failed menahan sama."""
    existing = _onu()
    out, _ = await _adopt(
        existing, [_job(11, "onu_mode", "failed", None, 0)])
    assert existing.config_state == "failed"
    assert out["config_healed"] == 0


async def test_newer_success_proof_heals():
    """Bukti sukses sesudah kegagalan rantai WAN membuka
    penyembuhan: wan_mode, onu_mode, resync, authorize."""
    proofs = [
        ("tr069_set_params", "wan_mode"),
        ("onu_mode", None),
        ("resync_onu", None),
        ("authorize_onu", None),
    ]
    for job_type, section in proofs:
        existing = _onu()
        jobs = [
            _job(11, "tr069_set_params", "failed", "wan_mode", 0),
            _job(12, job_type, "success", section, 5),
        ]
        out, _ = await _adopt(existing, jobs)
        assert existing.config_state == "success", job_type
        assert out["config_healed"] == 1, job_type


async def test_older_success_does_not_heal():
    """Sukses yang lebih tua dari kegagalan rantai WAN bukan bukti
    pemulihan sesudahnya."""
    existing = _onu()
    jobs = [
        _job(11, "tr069_set_params", "success", "wan_mode", 0),
        _job(12, "tr069_set_params", "failed", "wan_mode", 5),
    ]
    out, _ = await _adopt(existing, jobs)
    assert existing.config_state == "failed"
    assert out["config_healed"] == 0


async def test_no_failed_wan_job_still_heals():
    """Tanpa job rantai WAN gagal, kandidat dua sisi tetap
    menyembuhkan seperti putaran 383."""
    existing = _onu()
    out, _ = await _adopt(existing, [])
    assert existing.config_state == "success"
    assert out["config_healed"] == 1


async def test_failed_non_wan_job_does_not_block():
    """Kegagalan di luar rantai WAN (section lain, authorize yang
    templatnya kini terbukti) tidak menahan penyembuhan."""
    for job in [
            _job(11, "tr069_set_params", "failed", "wifi", 0),
            _job(11, "authorize_onu", "failed", None, 0)]:
        existing = _onu()
        out, _ = await _adopt(existing, [job])
        assert existing.config_state == "success", job
        assert out["config_healed"] == 1, job
