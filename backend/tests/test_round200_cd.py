"""Putaran 200 rotasi C (job/worker) dan D (integrasi device).

C200-1: cap masa depan on jangkar penundaan dan progres queue
dipercaya apa adanya oleh _defer_expired: first_claimed_at atau
finished_at progres yang berada di masa depan (jam mundur sesudah
cap ditulis, baris suntingan manual) membuat tenggat 30-minute time limit
tidak pernah tercapai sampai masa depan itu lewat, sehingga job
yang ditunda berputar tanpa penalti jauh melewati batasnya.
Cap masa depan not bukti apa pun: jangkar jatuh kembali ke
created_at, progres masa depan diabaikan, dan cap yang keduanya
masa depan mengedaluarsakan penundaan supaya job gagal jujur
dengan retry biasa, not pending selamanya. Bukti kredensial
_credentials_recently_proven memakai aturan yang sama.

C200-2: watermark scrub housekeeping yang berada di masa depan
membuat jendela scrub melompati semua baris yang selesai sebelum
watermark itu: hasil job sensitif dan payload berrahasia tidak
di-scrub sampai masa depan watermark lewat (bisa bertahun-tahun
for watermark rusak). Watermark masa depan adalah watermark
rusak: pindai penuh, lalu watermark ditulis ulang sah.

C200-3: save_config_due mempercayai created_at job save sukses
yang berada di masa depan: auto-save per jam tertahan selama
selisih masa depannya padahal is not ada bukti save baru saja
berjalan. Cap masa depan berarti jatuh tempo sekarang (satu
write ekstra is not berbahaya; konfigurasi yang is not tersimpan
ke startup berbahaya).

D200-1: parse_pon_admin_stanza meValue seluruh teks tanpa
mengatribusikan stanza ke port yang ditanyakan: stanza port
lain on keluaran bergeser menjadi bukti keadaan admin port
ini, dan set_pon_admin bisa mengaku sukses berdasar stanza
port tetangga (kelas atribusi putaran 194/197 yang menutup
_parse_smartgroup_state dan parse_pon_oper_state tetapi
melewatkan parser stanza ini).

D200-2: probe penemuan uplink (_discover_uplinks) menerima
baris port-status port mana pun dari keluaran probe satu port:
baris port lain on keluaran bergeser membuat port itu
ditemukan tanpa probe-nya sendiri dan kartu asal probe
dianggap kartu uplink. Probe only boleh menjawab port yang
ditanyakan perintahnya (kelanjutan putaran 194 D4/197 D2).

D200-3: _parse_cards dan _parse_processor memeriksa rack == 1
tetapi menerima shelf berapa pun: baris shelf lain (keluaran
bergeser/device lain) menjadi kartu sasis ini, menggerakkan
probe uplink per port karangan dan menempelkan beban CPU/RAM
shelf lain ke slot ini. Sasis C300/C320 satu shelf (shelf 1,
seperti semua transkrip nyata dan nama interface 1/<slot>/<port>).
"""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.drivers import zte_c320 as zc
from app.drivers.zte_c320 import (
    ZteC320Driver,
    _parse_cards,
    _parse_processor,
    parse_pon_admin_stanza,
)
from app.services import housekeeping_service as hk
from app.worker import main as worker_main
from app.worker import schedules

FIXTURES = Path(__file__).parent / "fixtures" / "cli"
NOW = datetime(2026, 12, 9, 1, 0, tzinfo=UTC)


# --- C200-1: cap masa depan pada tenggat penundaan -------------------------

class _Job:
    def __init__(self, created_at, first_claimed_at=None):
        self.id = 1
        self.olt_id = 8
        self.created_at = created_at
        self.first_claimed_at = first_claimed_at


class _NoProgressDb:
    async def scalar(self, _stmt):
        return None


@pytest.mark.asyncio
async def test_defer_jangkar_masa_depan_jatuh_ke_created_at():
    # first_claimed_at sehari di masa depan, created_at 31 menit
    # lalu, tanpa progres: tenggat diukur dari created_at dan
    # sudah lewat, bukan ditahan cap masa depan.
    now = datetime.now(UTC)
    job = _Job(now - timedelta(minutes=31),
               first_claimed_at=now + timedelta(days=1))
    assert await worker_main._defer_expired(
        _NoProgressDb(), job, worker_main.WRITE_CLI_JOBS) is True


@pytest.mark.asyncio
async def test_defer_cap_serba_masa_depan_kedaluwarsa():
    # created_at dan first_claimed_at keduanya masa depan: umur
    # penundaan tidak bisa diukur dari cap yang tidak masuk akal,
    # jadi penundaan kedaluwarsa (job gagal jujur dengan retry),
    # bukan pending sampai masa depan itu lewat.
    now = datetime.now(UTC)
    job = _Job(now + timedelta(days=1),
               first_claimed_at=now + timedelta(days=1))
    assert await worker_main._defer_expired(
        _NoProgressDb(), job, worker_main.WRITE_CLI_JOBS) is True


@pytest.mark.asyncio
async def test_defer_progres_masa_depan_diabaikan(monkeypatch):
    # Progres queue ber-finished_at masa depan bukan bukti
    # queue baru saja bergerak: jangkar 31 menit lalu tanpa
    # progres sah tetap kedaluwarsa.
    now = datetime.now(UTC)

    async def fake_progress(*_a, **_kw):
        return now + timedelta(days=1)

    monkeypatch.setattr(worker_main, "_last_progress_at", fake_progress)
    job = _Job(now - timedelta(minutes=31),
               first_claimed_at=now - timedelta(minutes=31))
    assert await worker_main._defer_expired(
        _NoProgressDb(), job, worker_main.WRITE_CLI_JOBS) is True


@pytest.mark.asyncio
async def test_defer_normal_tidak_berubah(monkeypatch):
    # Jangkar dan progres sah di masa lalu berperilaku persis
    # seperti sebelumnya: progres segar menahan tenggat, jangkar
    # muda belum kedaluwarsa.
    now = datetime.now(UTC)

    async def fake_progress(*_a, **_kw):
        return now - timedelta(minutes=5)

    monkeypatch.setattr(worker_main, "_last_progress_at", fake_progress)
    job = _Job(now - timedelta(minutes=31),
               first_claimed_at=now - timedelta(minutes=31))
    assert await worker_main._defer_expired(
        _NoProgressDb(), job, worker_main.WRITE_CLI_JOBS) is False
    muda = _Job(now - timedelta(minutes=5),
                first_claimed_at=now - timedelta(minutes=5))
    assert await worker_main._defer_expired(
        _NoProgressDb(), muda, worker_main.WRITE_CLI_JOBS) is False


@pytest.mark.asyncio
async def test_bukti_kredensial_masa_depan_tidak_terbukti(monkeypatch):
    # Sukses CLI ber-finished_at masa depan bukan bukti login
    # baru saja diterima: penolakan login sesudahnya tetap
    # kegagalan sungguhan, bukan penundaan tanpa penalti.
    now = datetime.now(UTC)

    async def fake_progress(*_a, **_kw):
        return now + timedelta(days=1)

    monkeypatch.setattr(worker_main, "_last_progress_at", fake_progress)
    assert await worker_main._credentials_recently_proven(
        _NoProgressDb(), 8, 1) is False

    async def fake_recent(*_a, **_kw):
        return now - timedelta(minutes=5)

    monkeypatch.setattr(worker_main, "_last_progress_at", fake_recent)
    assert await worker_main._credentials_recently_proven(
        _NoProgressDb(), 8, 1) is True


# --- C200-2: watermark scrub masa depan ------------------------------------

def test_watermark_scrub_masa_depan_rusak():
    parsed = hk._parse_scrub_watermark(
        {"finished_before": "2999-01-01T00:00:00+00:00"}, now=NOW)
    assert parsed is None


def test_watermark_scrub_masa_lalu_tetap_sah():
    parsed = hk._parse_scrub_watermark(
        {"finished_before": "2026-12-08T12:00:00+00:00"}, now=NOW)
    assert parsed == datetime(2026, 12, 8, 12, 0, tzinfo=UTC)


# --- C200-3: gerbang save berkala ------------------------------------------

def test_save_config_due_cap_masa_depan_jatuh_tempo():
    assert schedules.save_config_due(
        NOW + timedelta(days=1), NOW, 60) is True
    # Perilaku normal tidak berubah.
    assert schedules.save_config_due(
        NOW - timedelta(minutes=59), NOW, 60) is False
    assert schedules.save_config_due(
        NOW - timedelta(minutes=60), NOW, 60) is True
    assert schedules.save_config_due(None, NOW, 60) is True


# --- D200-1: atribusi stanza admin PON -------------------------------------

STANZA_2_10_NONAKTIF = """interface gpon-olt_1/2/10
  shutdown
  linktrap disable
!
end
"""

STANZA_2_9_NONAKTIF = """interface gpon-olt_1/2/9
  shutdown
  linktrap disable
!
end
"""


def test_stanza_admin_port_lain_bukan_bukti():
    # Stanza port 2/9 tidak membuktikan apa pun tentang 2/10.
    assert parse_pon_admin_stanza(
        STANZA_2_9_NONAKTIF, slot=2, port=10) is None
    assert parse_pon_admin_stanza(
        STANZA_2_10_NONAKTIF, slot=2, port=10) is False


def test_stanza_admin_bergeser_dinilai_per_segmen():
    # Keluaran bergeser memuat stanza dua port: hanya segmen
    # port yang ditanyakan yang dinilai, dan klaim port lain
    # tidak mengkonflikkannya.
    campuran = STANZA_2_9_NONAKTIF + (
        "interface gpon-olt_1/2/10\n  no shutdown\n!\nend\n")
    assert parse_pon_admin_stanza(campuran, slot=2, port=10) is True
    assert parse_pon_admin_stanza(campuran, slot=2, port=9) is False


def test_stanza_admin_segmen_sama_bertentangan_tidak_terbaca():
    rusak = STANZA_2_10_NONAKTIF + (
        "interface gpon-olt_1/2/10\n  no shutdown\n!\nend\n")
    assert parse_pon_admin_stanza(rusak, slot=2, port=10) is None


def test_stanza_admin_tanpa_header_tidak_terbaca():
    # Baris shutdown tanpa header interface-nya bukan bukti
    # keadaan port yang ditanyakan.
    assert parse_pon_admin_stanza(
        "  shutdown\n", slot=2, port=10) is None


def test_stanza_admin_tanpa_posisi_perilaku_lama():
    # Pemanggil lama/tes tanpa slot/port menilai seluruh teks
    # dengan aturan konflik yang sama seperti sebelumnya.
    assert parse_pon_admin_stanza(STANZA_2_10_NONAKTIF) is False
    assert parse_pon_admin_stanza(
        "interface gpon-olt_1/2/10\n  shutdown\n  no shutdown\n") is None


@pytest.mark.asyncio
async def test_set_pon_admin_bukti_stanza_port_lain_gagal(monkeypatch):
    # Bacaan ulang stanza sesudah perintah shutdown menjawab
    # stanza port tetangga (keluaran bergeser): keadaan port
    # ini not proven, job gagal jujur, bukan sukses berdasar
    # stanza port lain.
    driver = _driver()
    commands: list[str] = []

    class FakeCli:
        async def show(self, command, read_timeout=60, expect_string=None):
            commands.append(command)
            if command == "write":
                return "Writing configuration into flash....[OK]"
            return STANZA_2_9_NONAKTIF

        async def send_command(self, command):
            commands.append(command)
            return ""

        async def send_command_prompt(self, command, read_timeout=30):
            commands.append(command)
            return ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    monkeypatch.setattr(driver, "_open_cli", lambda: FakeCli())
    result = await driver.set_pon_admin(2, 10, False)
    assert result.success is False
    assert "not proven" in result.message


# --- D200-2: atribusi probe penemuan uplink --------------------------------

def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.8", cli_username="x", cli_password="y",
        cli_protocol="ssh", cli_port=22, snmp_community="z",
        snmp_port=161)


@pytest.mark.asyncio
async def test_probe_uplink_baris_port_lain_diabaikan(monkeypatch):
    # Probe xgei_1/6/1 (kartu PON) menjawab keluaran bergeser
    # berisi baris xgei_1/19/1: baris itu bukan bukti port 6/1
    # adalah uplink dan bukan penemuan port 19/1. Kartu 6
    # dilewati sesudah port 1, port 19 ditemukan probe-nya
    # sendiri.
    driver = _driver()
    status = (FIXTURES / "zte_show_interface_port_status.txt").read_text()
    row_19_1 = status.split("show interface port-status xgei_1/19/2")[0]
    cards = (
        "Rack Shelf Slot CfgType RealType Port  HardVer SoftVer         Status\n"
        "1    1     6    GTGO    GTGOG    8     V1.0.0  V2.1.0          INSERVICE\n"
        "1    1     19   HUVQ    HUVQ     2     V1.0.0  V2.1.0          INSERVICE\n"
    )
    seen: list[str] = []

    async def fake_bulkwalk(_base_oid):
        return []

    class FakeCli:
        async def send_command(self, command: str) -> str:
            seen.append(command)
            if command == "show card":
                return cards
            if command.endswith("xgei_1/6/1"):
                return row_19_1  # keluaran bergeser: baris port lain
            if command.endswith("xgei_1/19/1"):
                return row_19_1
            if command.endswith("xgei_1/19/2"):
                return status
            return "%Error 20202: Invalid input detected at '^' marker."

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    monkeypatch.setattr(driver, "_open_cli", lambda: FakeCli())
    zc._UPLINK_NAMES_CACHE.clear()
    try:
        names, _groups, found = await driver._discover_uplinks()
    finally:
        zc._UPLINK_NAMES_CACHE.clear()
    assert names == ["xgei_1/19/1", "xgei_1/19/2"]
    assert set(found) == {"xgei_1/19/1", "xgei_1/19/2"}
    # Keluaran bergeser di port 1 kartu 6 adalah bacaan tidak
    # terbaca, bukan penolakan tidak-ada: port 2 diprobe sebagai
    # saksi kedua (putaran 263 D6) dan penolakan tidak-ada di
    # sana yang menyimpulkan kartu PON. Baris port lain tetap
    # tidak membuat port 6/2..6/8 diprobe lebih jauh.
    assert "show interface port-status xgei_1/6/2" in seen
    assert "show interface port-status xgei_1/6/3" not in seen
    assert seen.count("show interface port-status xgei_1/19/1") == 1


# --- D200-3: shelf sasis pada kartu dan processor --------------------------

def test_parse_cards_shelf_lain_dilewati():
    text = (
        "Rack Shelf Slot CfgType RealType Port HardVer SoftVer Status\n"
        "1 1 2 GFBT GFBT 16 V2.1 V5.10 online\n"
        "1 2 3 GFBT GFBT 16 V2.1 V5.10 online\n"
    )
    cards = _parse_cards(text)
    assert [c.slot for c in cards] == [2]


def test_parse_processor_shelf_lain_dilewati():
    text = (
        "1 1 6 13% 13% 13% 512 25%\n"
        "1 2 6 99% 99% 99% 512 99%\n"
    )
    load = _parse_processor(text)
    assert load == {6: (13.0, 25.0)}
