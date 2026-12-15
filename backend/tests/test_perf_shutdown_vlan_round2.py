"""Tes putaran kinerja kedua (2026-12-03): idempotensi set_onu_vlan,
shutdown worker berbatas, dashboard tanpa hitungan total log, dan
bentuk query agregasi OLT/PON satu GROUP BY.
"""

import asyncio
import time

from sqlalchemy.dialects import postgresql

from app.drivers.errors import is_absence_output
from app.drivers.zte_c320 import ZteC320Driver
from app.repositories import activity_log_repo, olt_repo
from app.worker import main as worker_main


class FakeCli:
    """send_command per perintah; outputs dipetakan per perintah."""

    def __init__(self, outputs: dict[str, str]):
        self.outputs = outputs
        self.sent: list[str] = []

    async def send_command(self, command: str) -> str:
        self.sent.append(command)
        default = "Writing configuration into flash....[OK]" if command == "write" else ""
        return self.outputs.get(command, default)


class _Ctx:
    def __init__(self, cli: FakeCli):
        self.cli = cli

    async def __aenter__(self):
        return self.cli

    async def __aexit__(self, *_exc):
        return False


def _driver(cli: FakeCli) -> ZteC320Driver:
    driver = ZteC320Driver(host="192.0.2.1", cli_username="u", cli_password="p",
                           cli_protocol="ssh", cli_port=22, snmp_community="c",
                           snmp_port=161)
    driver._open_cli = lambda: _Ctx(cli)  # type: ignore[method-assign]
    return driver


# --- idempotensi set_onu_vlan -------------------------------------------


_RUNNING_VLAN_100 = (
    "interface gpon-onu_1/1/1:1\n"
    "  service-port 1 vport 1 user-vlan 100 vlan 100\n"
    "!\n"
    "pon-onu-mng gpon-onu_1/1/1:1\n"
    "  flow 1 pri 0 vlan 100\n"
    "  vlan-filter iphost 1 pri 0 vlan 100\n"
    "!\n"
)
_RUNNING_VLAN_10 = _RUNNING_VLAN_100.replace("100", "10")


async def test_set_onu_vlan_second_run_same_vlan_skips_flow_churn():
    """Upsert Setup WAN: device sudah persis di VLAN tujuan, jadi
    is not ada perintah config yang dikirim sama sekali, bukan
    bongkar-pasang ulang service-port/flow yang sudah benar."""
    cli = FakeCli({"show onu running config gpon-onu_1/1/1:1": _RUNNING_VLAN_100})
    result = await _driver(cli).set_onu_vlan(1, 1, 1, 100, 100)
    assert result.success is True
    assert "already matches" in result.message
    assert not any("service-port" in c for c in cli.sent), cli.sent
    assert not any("flow" in c for c in cli.sent), cli.sent
    assert not any(c.startswith("pon-onu-mng") for c in cli.sent)


async def test_set_onu_vlan_retry_after_partial_failure_progresses():
    """Kegagalan parsial percobaan pertama meninggalkan service-port
    sudah di VLAN baru tetapi flow/vlan-filter terhapus: upsert retry
    only menambahkan yang hilang, tanpa penghapusan apa pun."""
    cli = FakeCli({
        "show onu running config gpon-onu_1/1/1:1": (
            "interface gpon-onu_1/1/1:1\n"
            "  service-port 1 vport 1 user-vlan 100 vlan 100\n"
            "!\n"
            "pon-onu-mng gpon-onu_1/1/1:1\n"
            "  flow 1 switch switch_0/1\n"
            "!\n"),
    })
    result = await _driver(cli).set_onu_vlan(1, 1, 1, 10, 100)
    assert result.success is True
    assert "flow 1 pri 0 vlan 100" in cli.sent
    assert "vlan-filter iphost 1 pri 0 vlan 100" in cli.sent
    assert not any(c.startswith("no ") for c in cli.sent), cli.sent


async def test_set_onu_vlan_absent_service_port_tolerated():
    """service-port 1 belum ada di device: upsert langsung
    menambahkannya tanpa penghapusan pendahuluan.

    Fixture contains stanza interface tanpa service-port (ONU
    terdaftar selalu punya stanza interface): sejak putaran 44
    D-P1 header interface absen berarti keadaan unreadable dan
    pemanggil jatuh ke urutan penuh, jadi fixture mng-saja tidak
    lagi mewakili keadaan terbaca."""
    cli = FakeCli({
        "show running-config interface gpon-onu_1/1/1:1": (
            "interface gpon-onu_1/1/1:1\n"
            "  tcont 1 profile 50M\n"
            "  gemport 1 tcont 1\n"
            "!\n"),
        "show onu running config gpon-onu_1/1/1:1": (
            "pon-onu-mng gpon-onu_1/1/1:1\n"
            "  flow 1 pri 0 vlan 100\n"
            "  vlan-filter iphost 1 pri 0 vlan 100\n"
            "!\n"),
    })
    result = await _driver(cli).set_onu_vlan(1, 1, 1, 10, 100)
    assert result.success is True
    assert "service-port 1 vport 1 user-vlan 100 vlan 100" in cli.sent
    assert "no service-port 1" not in cli.sent


async def test_set_onu_vlan_real_rejection_on_removal_still_fails():
    """Toleransi only for ketiadaan target: penolakan sungguhan pada
    perintah penghapusan tetap menghentikan urutan."""
    cli = FakeCli({
        "show onu running config gpon-onu_1/1/1:1": _RUNNING_VLAN_10,
        "no flow 1 pri 0 vlan 10": "%Error 20206: Unrecognized command",
    })
    result = await _driver(cli).set_onu_vlan(1, 1, 1, 10, 100)
    assert result.success is False
    assert "flow 1 pri 0 vlan 100" not in cli.sent


def test_absence_markers_cover_repo_texts_only():
    assert is_absence_output("%Code 63953-GPONRM : Flow does not exist.")
    assert is_absence_output("%Code 62310-GPONSRV : No related information to show")
    assert not is_absence_output("%Error 20206: Unrecognized command")
    assert not is_absence_output("")


# --- shutdown worker berbatas -------------------------------------------


async def test_worker_drain_cancels_stuck_tasks_within_bound():
    """Task yang menggantung (job 30-minute time limit) is not menahan shutdown:
    after masa tenggang task dibatalkan dan drain kembali."""
    async def stuck():
        await asyncio.sleep(60)

    async def quick():
        return None

    tasks = {asyncio.create_task(stuck()), asyncio.create_task(quick())}
    started = time.monotonic()
    await worker_main._drain_tasks(tasks, grace_s=0.1, reap_s=0.5)
    elapsed = time.monotonic() - started
    assert elapsed < 5
    assert all(t.done() for t in tasks)


async def test_worker_drain_waits_for_finishing_tasks():
    """Job yang selesai dalam masa tenggang is not dibatalkan."""
    finished = []

    async def job():
        await asyncio.sleep(0.05)
        finished.append(True)

    task = asyncio.create_task(job())
    await worker_main._drain_tasks({task}, grace_s=2.0, reap_s=0.5)
    assert finished == [True]
    assert not task.cancelled()


# --- dashboard tanpa hitungan total log ----------------------------------


class _FakeResult:
    def __iter__(self):
        return iter([])


class _FakeDb:
    """Sesi palsu yang mencatat panggilan scalar (hitungan total)."""

    def __init__(self):
        self.scalar_calls = 0
        self.statements = []

    async def scalar(self, stmt):
        self.scalar_calls += 1
        return 0

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _FakeResult()


async def test_log_search_skips_count_when_not_needed():
    db = _FakeDb()
    rows, total = await activity_log_repo.search(
        db, None, q=None, olt_id=None, user_id=None, count_total=False)
    assert rows == []
    assert total == 0
    assert db.scalar_calls == 0


async def test_log_search_counts_by_default():
    # Putaran 22: total dihitung pada query baris itu sendiri
    # (snapshot yang sama), bukan scalar count terpisah. Putaran
    # 153 mengganti window count dengan CTE halaman+total satu
    # statement (WindowAgg membaca seluruh himpunan terfilter
    # sebelum LIMIT berhenti); halaman kosong tetap membawa
    # total lewat LEFT JOIN CTE total tanpa scalar cadangan.
    db = _FakeDb()
    rows, total = await activity_log_repo.search(db, None, q=None, olt_id=None, user_id=None)
    assert (rows, total) == ([], 0)
    assert db.scalar_calls == 0
    sql = str(db.statements[0].compile(dialect=postgresql.dialect())).lower()
    assert "count(*) over" not in sql
    assert "with total as" in sql
    assert "left outer join page" in sql


# --- bentuk query agregasi OLT/PON ---------------------------------------


class _CapturingDb:
    def __init__(self):
        self.stmt = None

    async def execute(self, stmt):
        self.stmt = stmt
        return _FakeResult()


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True})).lower()


async def test_list_rows_single_group_by_not_correlated_subqueries():
    db = _CapturingDb()
    await olt_repo.list_rows(db, None)
    sql = _sql(db.stmt)
    assert "group by" in sql
    assert "filter (where" in sql
    # Tidak ada subquery skalar berkorelasi (SELECT count ... WHERE olt_id = olts.id).
    assert "(select count" not in sql


async def test_list_pon_ports_single_group_by():
    db = _CapturingDb()
    await olt_repo.list_pon_ports(db, 1)
    sql = _sql(db.stmt)
    assert "group by" in sql
    assert "avg(" in sql
    assert "(select count" not in sql
    assert "(select avg" not in sql
