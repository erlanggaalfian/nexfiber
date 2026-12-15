"""One handler per job_type (PRD 4.2). Signature: (db, job, olt, driver) -> result dict.

Kontrak commit (sebenarnya, diperbarui putaran 44 C-P8): worker
meng-commit pada sukses dan me-rollback pada exception, TETAPI
handler boleh meng-commit fase yang sudah terbukti dari device
di tengah jalan (mis. fase inventaris/optik sync_olt_metrics,
log kegagalan save_olt_config sebelum raise) supaya kegagalan
fase berikutnya tidak membuang bukti yang sudah sah. Commit
dini wajib hanya untuk tulisan yang sudah terbukti, tidak pernah
untuk klaim yang belum terverifikasi device.

Konsekuensinya handler WAJIB idempoten: worker me-retry job yang
gagal sesaat (DriverError) dengan backoff, dan percobaan ulang
menemukan keadaan device/DB hasil percobaan sebelumnya —
handler harus membaca keadaan saat ini dan menerapkan selisihnya
(upsert), bukan mengasumsikan percobaan pertama. Penolakan
deterministik device dilempar sebagai CommandRejectedError
(permanen, tanpa retry).
"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import CommandRejectedError
from app.core.payload_int import job_payload
from app.drivers.base import OltDriver
from app.drivers.errors import redact_secrets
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

def _claim_of(job):
    """Token fencing fase tulis (putaran 257 C2): (job_id, started_at).

    Baris Job nyata yang ter-klaim selalu membawa keduanya;
    objek tanpa id/token (fake tes) tidak bisa di-fencing
    dan menjawab None seperti pemanggil non-job."""
    job_id = getattr(job, "id", None)
    started_at = getattr(job, "started_at", None)
    if job_id is None or started_at is None:
        return None
    return (job_id, started_at)


async def sync_onu_status(db, job, olt, driver):
    return await sync_service.sync_onu_status(
        db, olt, driver, claim=_claim_of(job))


async def sync_onu_metadata(db, job, olt, driver):
    return await sync_service.sync_onu_metadata_snmp(
        db, olt, driver, claim=_claim_of(job))

async def sync_onu_optical(db, job, olt, driver):
    return await sync_service.sync_onu_optical(
        db, olt, driver, claim=_claim_of(job))

async def sync_olt_metrics(db, job, olt, driver):
    # Mode penuh/ringan (perintah pengguna 2026-12-05): payload
    # full=True (onboarding, sinkron manual) selalu penuh; siklus
    # berkala penuh hanya bila inventaris penuh terakhir belum ada
    # atau berumur lebih dari satu jam, selain itu ringan (SNMP).
    # Payload rusak (bukan objek) adalah kegagalan deterministik,
    # dan `full` hanya True boolean sungguhan: string "false" dari
    # payload korup tidak boleh menyalakan inventaris CLI penuh.
    payload = job_payload(job)
    last_full = getattr(olt, "last_full_inventory_at", None)
    now = datetime.now(UTC)
    if last_full is not None and last_full.tzinfo is None:
        # Cap tanpa zona (baris lama/driver DB yang melepas tz):
        # pengurangan aware-naive meledak TypeError dan job metrik
        # gagal tiap siklus. Cap ini selalu ditulis UTC.
        last_full = last_full.replace(tzinfo=UTC)
    full = payload.get("full") is True or last_full is None or (
        # Cap di masa depan (skew jam antarproses) tidak boleh
        # menekan rekonsiliasi penuh berjam-jam: siklus penuh
        # berikutnya menulis ulang capnya dengan jam sekarang.
        last_full > now or now - last_full > timedelta(hours=1))
    return await sync_service.sync_olt_metrics(
        db, olt, driver, full=full, claim=_claim_of(job))

async def sync_unconfigured(db, job, olt, driver):
    return await sync_service.sync_unconfigured(
        db, olt, driver, claim=_claim_of(job))

async def sample_onu_traffic(db, job, olt, driver):
    """Sampler histori traffic: SNMP saja, tidak memakai `driver` (dua bulkwalk per OLT).

    Sampler TIDAK menulis olt.status/last_error (kontrak di
    onu_traffic_history_service.sample_olt): itu kolom kesehatan OLT yang
    ditulis sync/test_connection, bukan bukti dari bulkwalk traffic.
    Handler tidak memulihkan status apa pun sesudah sampler: pemulihan
    dari potret awal handler bisa menimpa penanda kesehatan yang lebih
    segar dari job lain yang berjalan bersamaan.
    """
    return await onu_traffic_history_service.sample_olt(db, olt)

async def backup_olt_config(db, job, olt, driver):
    triggered_by = f"user:{job.created_by}" if job.created_by else "schedule"
    return await sync_service.backup_olt_config(db, olt, driver, triggered_by)

async def save_olt_config(db, job, olt, driver):
    return await sync_service.save_olt_config(db, olt, driver, job=job)

async def test_connection(db, job, olt, driver):
    """Dua boolean terpisah dari dua tes sungguhan (DECISIONS "Audit fitur SmartOLT").

    Job gagal hanya kalau KEDUA protokol gagal; satu protokol hidup tetap berarti OLT
    terjangkau, dan hasil per protokol disimpan apa adanya di result job.
    """
    check = await driver.test_connection()
    # Result job tersimpan ke job.result dan tampil di UI, jadi
    # pesan dan raw_output diredaksi lagi di titik tulis ini
    # (putaran 564), pola jaring pengaman debug_log: driver ZTE
    # meredaksi raw_output-nya, tetapi pesan galatnya dibangun
    # dari detail DriverError dan driver lain tidak boleh
    # membocorkan rahasia lewat jalur ini. Redaksi mendahului
    # pemotongan raw_output supaya potongan tidak jatuh di
    # tengah frasa rahasia.
    result = {
        "cli_ok": check.cli_ok,
        "snmp_ok": check.snmp_ok,
        "cli_message": redact_secrets(check.cli_message or ""),
        "snmp_message": redact_secrets(check.snmp_message or ""),
        "raw_output": redact_secrets(check.raw_output or "")[:2000],
    }
    # last_error tampil ke semua peran dalam cakupan lewat OltOut:
    # pesan driver memang untuk operator, tetapi redaksi yang sama
    # dengan raw_command/raw_output wajib menutupnya di titik tulis
    # (putaran 124) supaya potongan teks perangkat berrahasia pada
    # pesan galat masa depan tidak ikut tersimpan polos.
    last_error = redact_secrets(
        f"CLI: {check.cli_message} | SNMP: {check.snmp_message}")[:500]
    if not (check.cli_ok or check.snmp_ok):
        olt.status = "unreachable"
        olt.last_error = last_error
        raise CommandRejectedError(olt.last_error)
    olt.status = "online"
    olt.last_sync_at = datetime.now(UTC)
    olt.last_error = None if (check.cli_ok and check.snmp_ok) else last_error
    return result

async def set_vlan_ports(db, job, olt, driver):
    return await vlan_service.push_ports(db, job, driver)

async def set_port_config(db, job, olt, driver):
    return await olt_service.push_port_config(db, job, driver)

async def pon_port_admin(db, job, olt, driver):
    return await olt_service.push_pon_admin(db, job, driver)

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
    "pon_port_admin": pon_port_admin,
    "tr069_push": tr069_push,
    "tr069_reboot": tr069_acs,
    "tr069_factory_reset": tr069_acs,
    "tr069_refresh": tr069_acs,
    "tr069_set_params": tr069_acs,
    "tr069_delete_device": tr069_acs,
    "onu_mgmt_ip": onu_mgmt_ip,
    "onu_mode": onu_mode,
}
