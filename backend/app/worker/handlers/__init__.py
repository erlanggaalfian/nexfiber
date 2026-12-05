"""One handler per job_type (PRD 4.2). Signature: (db, job, olt, driver) -> result dict.

Kontrak commit (sebenarnya, diperbarui putaran 44 C-P8): worker
meng-commit pada sukses dan me-rollback pada exception, TETAPI
handler boleh meng-commit fase yang sudah terbukti dari perangkat
di tengah jalan (mis. fase inventaris/optik sync_olt_metrics,
log kegagalan save_olt_config sebelum raise) supaya kegagalan
fase berikutnya tidak membuang bukti yang sudah sah. Commit
dini wajib hanya untuk tulisan yang sudah terbukti, tidak pernah
untuk klaim yang belum terverifikasi perangkat.

Konsekuensinya handler WAJIB idempoten: worker me-retry job yang
gagal sesaat (DriverError) dengan backoff, dan percobaan ulang
menemukan keadaan perangkat/DB hasil percobaan sebelumnya —
handler harus membaca keadaan saat ini dan menerapkan selisihnya
(upsert), bukan mengasumsikan percobaan pertama. Penolakan
deterministik perangkat dilempar sebagai CommandRejectedError
(permanen, tanpa retry).
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import CommandRejectedError
from app.drivers.base import OltDriver
from app.models.job import Job
from app.models.olt import Olt
from app.services import (
    olt_service,
    onu_action_service,
    onu_service,
    onu_traffic_history_service,
    speed_profile_service,
    sync_service,
    tr069_service,
    vlan_service,
)

Handler = Callable[[AsyncSession, Job, Olt, OltDriver], Awaitable[dict]]

class NotImplementedPhase2(Exception):
    """Permanent failure: no retry."""

async def authorize_onu(db, job, olt, driver):
    return await onu_service.authorize_onu(db, job, driver)

async def delete_onu(db, job, olt, driver):
    return await onu_service.delete_onu(db, job, driver)

async def reboot_onu(db, job, olt, driver):
    return await onu_service.reboot_onu(db, job, driver)

async def set_state(db, job, olt, driver):
    return await onu_service.set_state(db, job, driver)

async def apply_speed_profile(db, job, olt, driver):
    return await onu_service.apply_speed_profile(db, job, driver)

async def refresh_onu_detail(db, job, olt, driver):
    return await onu_service.refresh_onu_detail(db, job, driver)

async def resync_onu(db, job, olt, driver):
    return await onu_service.resync_onu(db, job, driver)

async def set_onu_vlan(db, job, olt, driver):
    return await onu_service.set_onu_vlan(db, job, driver)

async def replace_onu(db, job, olt, driver):
    return await onu_service.replace_onu(db, job, driver)

async def move_onu(db, job, olt, driver):
    return await onu_service.move_onu(db, job, driver)


async def restore_factory(db, job, olt, driver):
    return await onu_service.restore_factory(db, job, driver)

async def read_onu_status(db, job, olt, driver):
    return await onu_service.read_onu_status(db, job, driver)

async def read_onu_running_config(db, job, olt, driver):
    return await onu_service.read_onu_running_config(db, job, driver)

async def read_onu_software(db, job, olt, driver):
    return await onu_service.read_onu_software(db, job, driver)

async def create_vlan(db, job, olt, driver):
    return await vlan_service.push_create(db, job, driver)

async def delete_vlan(db, job, olt, driver):
    return await vlan_service.push_delete(db, job, driver)

async def push_speed_profile(db, job, olt, driver):
    return await speed_profile_service.push_to_olt(db, job, driver)

async def sync_speed_profiles(db, job, olt, driver):
    return await speed_profile_service.sync_from_olt(db, job, driver)

async def sync_onu_status(db, job, olt, driver):
    return await sync_service.sync_onu_status(db, olt, driver)


async def sync_onu_metadata(db, job, olt, driver):
    return await sync_service.sync_onu_metadata_snmp(db, olt, driver)

async def sync_onu_optical(db, job, olt, driver):
    return await sync_service.sync_onu_optical(db, olt, driver)

async def sync_olt_metrics(db, job, olt, driver):
    # Mode penuh/ringan (perintah pengguna 2026-12-05): payload
    # full=True (onboarding, sinkron manual) selalu penuh; siklus
    # berkala penuh hanya bila inventaris penuh terakhir belum ada
    # atau berumur lebih dari satu jam, selain itu ringan (SNMP).
    payload = job.payload or {}
    last_full = getattr(olt, "last_full_inventory_at", None)
    now = datetime.now(UTC)
    if last_full is not None and last_full.tzinfo is None:
        # Cap tanpa zona (baris lama/driver DB yang melepas tz):
        # pengurangan aware-naive meledak TypeError dan job metrik
        # gagal tiap siklus. Cap ini selalu ditulis UTC.
        last_full = last_full.replace(tzinfo=UTC)
    full = bool(payload.get("full")) or last_full is None or (
        # Cap di masa depan (skew jam antarproses) tidak boleh
        # menekan rekonsiliasi penuh berjam-jam: siklus penuh
        # berikutnya menulis ulang capnya dengan jam sekarang.
        last_full > now or now - last_full > timedelta(hours=1))
    return await sync_service.sync_olt_metrics(db, olt, driver, full=full)

async def sync_unconfigured(db, job, olt, driver):
    return await sync_service.sync_unconfigured(db, olt, driver)

async def sample_onu_traffic(db, job, olt, driver):
    """Sampler histori trafik: SNMP saja, tidak memakai `driver` (dua bulkwalk per OLT).

    Sampler TIDAK menulis olt.status/last_error (kontrak di
    onu_traffic_history_service.sample_olt): itu kolom kesehatan OLT yang
    ditulis sync/test_connection, bukan bukti dari bulkwalk trafik.
    Handler tidak memulihkan status apa pun sesudah sampler: pemulihan
    dari potret awal handler bisa menimpa penanda kesehatan yang lebih
    segar dari job lain yang berjalan bersamaan.
    """
    return await onu_traffic_history_service.sample_olt(db, olt)

async def backup_olt_config(db, job, olt, driver):
    triggered_by = f"user:{job.created_by}" if job.created_by else "schedule"
    return await sync_service.backup_olt_config(db, olt, driver, triggered_by)

async def save_olt_config(db, job, olt, driver):
    return await sync_service.save_olt_config(db, olt, driver)

async def test_connection(db, job, olt, driver):
    """Dua boolean terpisah dari dua tes sungguhan (DECISIONS "Audit fitur SmartOLT").

    Job gagal hanya kalau KEDUA protokol gagal; satu protokol hidup tetap berarti OLT
    terjangkau, dan hasil per protokol disimpan apa adanya di result job.
    """
    check = await driver.test_connection()
    result = {
        "cli_ok": check.cli_ok,
        "snmp_ok": check.snmp_ok,
        "cli_message": check.cli_message,
        "snmp_message": check.snmp_message,
        "raw_output": check.raw_output[:2000],
    }
    if not (check.cli_ok or check.snmp_ok):
        olt.status = "unreachable"
        olt.last_error = f"CLI: {check.cli_message} | SNMP: {check.snmp_message}"[:500]
        raise CommandRejectedError(olt.last_error)
    olt.status = "online"
    olt.last_sync_at = datetime.now(UTC)
    olt.last_error = None if (check.cli_ok and check.snmp_ok) else (
        f"CLI: {check.cli_message} | SNMP: {check.snmp_message}"[:500]
    )
    return result

async def set_vlan_ports(db, job, olt, driver):
    return await vlan_service.push_ports(db, job, driver)

async def set_port_config(db, job, olt, driver):
    return await olt_service.push_port_config(db, job, driver)

async def tr069_push(db, job, olt, driver):
    return await tr069_service.run_tr069_push(db, job, driver)


async def onu_mgmt_ip(db, job, olt, driver):
    return await onu_action_service.run_mgmt_ip_job(db, job, driver)


async def onu_mode(db, job, olt, driver):
    return await onu_action_service.run_onu_mode_job(db, job, driver)


async def tr069_acs(db, job, olt, driver):
    """Aksi ACS lewat NBI GenieACS (bukan CLI OLT; driver tidak dipakai)."""
    return await tr069_service.run_acs_action(db, job)

HANDLERS: dict[str, Handler] = {
    "authorize_onu": authorize_onu,
    "delete_onu": delete_onu,
    "reboot_onu": reboot_onu,
    "set_state": set_state,
    "apply_speed_profile": apply_speed_profile,
    "refresh_onu_detail": refresh_onu_detail,
    "resync_onu": resync_onu,
    "set_onu_vlan": set_onu_vlan,
    "replace_onu": replace_onu,
    "move_onu": move_onu,
    "restore_factory": restore_factory,
    "read_onu_status": read_onu_status,
    "read_onu_running_config": read_onu_running_config,
    "read_onu_software": read_onu_software,
    "create_vlan": create_vlan,
    "delete_vlan": delete_vlan,
    "push_speed_profile": push_speed_profile,
    "sync_speed_profiles": sync_speed_profiles,
    "sync_onu_status": sync_onu_status,
    "sync_onu_metadata": sync_onu_metadata,
    "sync_onu_optical": sync_onu_optical,
    "sync_olt_metrics": sync_olt_metrics,
    "sync_unconfigured": sync_unconfigured,
    "sample_onu_traffic": sample_onu_traffic,
    "backup_olt_config": backup_olt_config,
    "save_olt_config": save_olt_config,
    "test_connection": test_connection,
    "set_vlan_ports": set_vlan_ports,
    "set_port_config": set_port_config,
    "tr069_push": tr069_push,
    "tr069_reboot": tr069_acs,
    "tr069_factory_reset": tr069_acs,
    "tr069_refresh": tr069_acs,
    "tr069_set_params": tr069_acs,
    "tr069_delete_device": tr069_acs,
    "onu_mgmt_ip": onu_mgmt_ip,
    "onu_mode": onu_mode,
}
