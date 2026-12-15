"""Putaran 209 backend (rotasi C job/worker + D integrasi device).

D209-1: baris phase-state SNMP yang suffix-nya rusak tetapi dua
        komponen pertamanya masih ter-decode ke posisi sah
        (mis. suffix tiga komponen) dilewati diam-diam
        fetch_onu_status: posisi itu hilang dari sampel dan
        sinkron status menandainya absent offline (optik
        dikosongkan, history ditulis) padahal device baru
        saja melaporkannya. Baris rusak yang teratribusi
        posisinya adalah bukti posisi itu terbaca device
        tetapi statusnya unreadable: sampel unknown pola
        ambiguitas putaran 164 D1 dan akuntansi baris rusak
        provisioning putaran 107 D6. Baris sampah yang tidak
        teratribusi (suffix not angka, ifindex di bawah
        basis, onu_id mustahil) tetap dilewati seperti
        sebelumnya.
D209-2: baris berbentuk baris kartu on `show card` yang
        gagal terparse (jumlah port mustahil, token bergeser,
        slot berkonflik) dilewati diam-diam _parse_cards, lalu
        fetch_health mengembalikan daftar kartu parsial dan
        sinkron menimpa daftar kartu baik di DB dengan daftar
        yang kehilangan slot itu. Daftar kartu yang tidak
        terbukti lengkap is not boleh menimpa data baik: kartu
        kosong (DB mempertahankan daftar lama) dan cli_read
        is not maju, pola "show card gagal/kosong" yang sudah
        ada di fetch_health.
D209-3: log status OpenVPN dibaca selagi OpenVPN menulis
        ulang berkasnya: teks terpotong tanpa terminator END
        ter-parse sebagai daftar klien parsial, lalu sinkron
        VPN semenit menandai tunnel yang is not terlihat
        disconnected dan mencabut route-nya. Log status
        version 2 selalu diakhiri baris END; tanpa terminator
        itu bacaan is not utuh dan must be diperlakukan tidak
        terbaca (keadaan terakhir dipertahankan), sama
        seperti berkas hilang.
C209-1: catch-up backup harian dan purge after restart
        meValue "sudah jalan hari ini" dari created_at >=
        awal hari WIB tanpa batas atas: baris ber-cap masa
        depan (suntingan manual/korupsi, jam mundur sesudah
        cap ditulis) memenuhi syarat itu hari ini juga,
        sehingga backup/purge hari ini dilewati diam-diam —
        kelas cap masa depan putaran 200/203/206/207 pada
        situs catch-up yang tertinggal. Cap `now` naif
        pemanggil juga dibaca UTC seperti save_config_due,
        not zone sistem lewat astimezone.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.drivers.zte_c320 import (
    OID_ONU_PHASE_STATE,
    OID_ONU_SERIAL,
    ZteC320Driver,
    encode_pon_ifindex,
)
from app.services import vpn_service
from app.worker import schedules


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.209", cli_username="x", cli_password="y",
        cli_protocol="ssh", cli_port=22, snmp_community="z",
        snmp_port=161)


# --- D209-1: baris phase rusak teratribusi menjadi unknown --------


async def test_phase_suffix_tiga_komponen_teratribusi_unknown(monkeypatch):
    driver = _driver()
    good_ifx = encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_SERIAL:
            return [(f"{OID_ONU_SERIAL}.{good_ifx}.41", "ZTEGC0000041")]
        assert base_oid == OID_ONU_PHASE_STATE
        return [
            (f"{OID_ONU_PHASE_STATE}.{good_ifx}.40", 3),
            # Suffix tiga komponen: dua komponen pertama adalah
            # posisi sah 6/1:41, komponen ketiga membuat baris
            # could not be parsed bentuk persisnya.
            (f"{OID_ONU_PHASE_STATE}.{good_ifx}.41.7", 3),
        ]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_onu_status()
    by_pos = {(s.slot, s.port, s.onu_id): s for s in samples}
    assert by_pos[(6, 1, 40)].status == "online"
    # Posisi 41 dilaporkan device: sampel unknown melindunginya
    # dari penandaan absent sinkron status.
    assert by_pos[(6, 1, 41)].status == "unknown"
    assert by_pos[(6, 1, 41)].serial_number == "ZTEGC0000041"


async def test_phase_baris_rusak_dan_sah_posisi_sama_unknown(monkeypatch):
    driver = _driver()
    good_ifx = encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_SERIAL:
            return []
        return [
            (f"{OID_ONU_PHASE_STATE}.{good_ifx}.40", 3),
            (f"{OID_ONU_PHASE_STATE}.{good_ifx}.40.9", 3),
        ]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_onu_status()
    assert [(s.slot, s.port, s.onu_id, s.status) for s in samples] == [
        (6, 1, 40, "unknown")]


async def test_phase_sampah_tidak_teratribusi_tetap_dilewati(monkeypatch):
    driver = _driver()
    good_ifx = encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_SERIAL:
            return []
        return [
            (f"{OID_ONU_PHASE_STATE}.{good_ifx}.40", 3),
            (f"{OID_ONU_PHASE_STATE}.bukan-angka.41", 3),
            (f"{OID_ONU_PHASE_STATE}.12345.42", 3),
            (f"{OID_ONU_PHASE_STATE}.{good_ifx}.9999", 3),
        ]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_onu_status()
    assert [(s.slot, s.port, s.onu_id, s.status) for s in samples] == [
        (6, 1, 40, "online")]


# --- D209-2: daftar kartu parsial tidak menimpa data baik ---------


def _health_driver(card_out: str) -> ZteC320Driver:
    driver = ZteC320Driver.__new__(ZteC320Driver)

    @asynccontextmanager
    async def fake_open_cli():
        yield object()

    async def fake_read(_cli, command, read_timeout=60):
        if command == "show card":
            return card_out
        if command == "show processor":
            return "1 1 0 5% 6% 7% 1024 40%\n"
        return "1/1/0 firmware MVR V5.10.50.30 2024\n"

    async def fake_temp():
        return 43.0

    async def fake_uptime():
        return 12345

    async def fake_uplinks():
        return ["gei_1/3/1"]

    async def fake_str(_oid):
        return None

    driver._open_cli = fake_open_cli
    driver._read = fake_read
    driver._snmp_temperature_c = fake_temp
    driver._snmp_uptime_seconds = fake_uptime
    driver._list_uplink_ports = fake_uplinks
    driver._snmp_first_str = fake_str
    return driver


_CARD_BERSIH = (
    "Rack Shelf Slot CfgType RealType Port HardVer SoftVer Status\n"
    "1 1 0 SCXN SCXN 2 V1.0 V5.10.50 online\n"
    "1 1 2 GTGH GTGH 16 V1.0 V2.0 INSERVICE\n")


async def test_health_kartu_bersih_lengkap():
    health = await _health_driver(_CARD_BERSIH).fetch_health()
    assert [c.slot for c in health.cards] == [0, 2]
    assert health.cli_read is True


async def test_health_baris_kartu_rusak_daftar_tidak_ditimpa():
    card_out = _CARD_BERSIH + "1 1 3 GTGH GTGH 99999 V1.0 V2.0 INSERVICE\n"
    health = await _health_driver(card_out).fetch_health()
    # Slot 3 berbentuk baris kartu tetapi jumlah portnya mustahil:
    # daftar not proven lengkap, DB mempertahankan daftar lama
    # (sinkron hanya menulis kartu non-kosong) dan cap CLI tidak maju.
    assert health.cards == []
    assert health.cli_read is False
    # Beban CPU/RAM tetap terbaca dari show processor.
    assert health.cpu_pct == 5.0


async def test_health_slot_kartu_berkonflik_daftar_tidak_ditimpa():
    card_out = _CARD_BERSIH + (
        "1 1 3 GTGH GTGH 16 V1.0 V2.0 INSERVICE\n"
        "1 1 3 GTGH GTGH 8 V1.0 V2.0 INSERVICE\n")
    health = await _health_driver(card_out).fetch_health()
    assert health.cards == []
    assert health.cli_read is False


# --- D209-3: log status VPN tanpa terminator END tidak utuh -------


def _status_log_text(end: bool = True) -> str:
    text = (
        "TITLE,OpenVPN 2.6\n"
        "HEADER,CLIENT_LIST,Common Name,Real Address,Virtual Address,"
        "Virtual IPv6 Address,Bytes Received,Bytes Sent,Connected Since,"
        "Connected Since (time_t),Username,Client ID,Peer ID,"
        "Data Channel Cipher\n"
        "CLIENT_LIST,mikrotik-1,203.0.113.10:58028,10.198.198.5,,"
        "238822,4927,2026-12-04 17:27:14,1796380034,UNDEF,1,1,"
        "AES-128-CBC\n"
        "HEADER,ROUTING_TABLE,Virtual Address,Common Name,Real Address,"
        "Last Ref,Last Ref (time_t)\n"
        "ROUTING_TABLE,10.198.198.5,mikrotik-1,203.0.113.10:58028,"
        "2026-12-04 17:27:14,1796380034\n")
    return text + ("END\n" if end else "")


def test_baca_log_status_utuh_berterminator_end(monkeypatch, tmp_path):
    log = tmp_path / "openvpn-status.log"
    log.write_text(_status_log_text(end=True))
    monkeypatch.setattr(vpn_service, "STATUS_LOG", log)
    live = vpn_service._read_live_status_sync()
    assert live["mikrotik-1"]["tunnel_ip"] == "10.198.198.5"


def test_baca_log_status_terpotong_tanpa_end_tidak_terbaca(
        monkeypatch, tmp_path):
    log = tmp_path / "openvpn-status.log"
    # Tertulis ulang OpenVPN di tengah jalan: klien kedua belum
    # tertulis dan terminator END belum ada.
    log.write_text(_status_log_text(end=False))
    monkeypatch.setattr(vpn_service, "STATUS_LOG", log)
    with pytest.raises(OSError):
        vpn_service._read_live_status_sync()


def test_baca_log_status_kosong_tidak_terbaca(monkeypatch, tmp_path):
    log = tmp_path / "openvpn-status.log"
    log.write_text("")
    monkeypatch.setattr(vpn_service, "STATUS_LOG", log)
    with pytest.raises(OSError):
        vpn_service._read_live_status_sync()


async def test_sinkron_vpn_log_terpotong_mempertahankan_keadaan(
        monkeypatch, tmp_path):
    log = tmp_path / "openvpn-status.log"
    log.write_text(_status_log_text(end=False))
    monkeypatch.setattr(vpn_service, "STATUS_LOG", log)
    tunnel = SimpleNamespace(
        username="mikrotik-1", status="connected",
        client_ip="203.0.113.10", tunnel_ip="10.198.198.5",
        last_seen_at=None, routes=[])

    class _Db:
        async def execute(self, _stmt):
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: [tunnel]))

    result = await vpn_service.sync_status(_Db())
    assert result["status_log_readable"] is False
    assert tunnel.status == "connected"


# --- C209-1: catch-up backup/purge berbatas atas ------------------


class _Scalars:
    def __init__(self, ids):
        self._ids = ids

    def all(self):
        return list(self._ids)

    def __iter__(self):
        return iter(self._ids)


class _CaptureSession:
    """Sesi palsu yang menangkap statement catch-up for dinilai
    bentuk predikatnya (pola tes putaran 203)."""

    def __init__(self, olt_ids=(), covered=(), scalar_value=None):
        self._olt_ids = list(olt_ids)
        self._covered = list(covered)
        self._scalar_value = scalar_value
        self.statements = []
        self.scalar_statements = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(stmt)
        ids = self._covered if "FROM jobs" in str(stmt) else self._olt_ids
        return SimpleNamespace(scalars=lambda: _Scalars(ids))

    async def scalar(self, stmt, *_a, **_kw):
        self.scalar_statements.append(stmt)
        return self._scalar_value

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _compiled(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


async def test_catch_up_backup_predikat_berbatas_atas(monkeypatch):
    session = _CaptureSession(olt_ids=[1], covered=[])
    monkeypatch.setattr(schedules, "SessionLocal", lambda: session)

    async def fake_enqueue(_db, _job_type, olt_id=None, priority=100):
        return None

    monkeypatch.setattr(schedules.job_service, "enqueue", fake_enqueue)
    now = datetime(2026, 12, 4, 5, 0, tzinfo=UTC)  # 12:00 WIB
    assert await schedules.enqueue_missed_daily_backup(now) == [1]
    covered_stmt = next(
        s for s in session.statements if "FROM jobs" in str(s))
    sql = _compiled(covered_stmt)
    # Job backup ber-created_at masa depan bukan bukti backup
    # hari ini sudah berjalan.
    assert "jobs.created_at <=" in sql
    assert "2026-12-04 05:00:00" in sql


async def test_catch_up_purge_predikat_berbatas_atas(monkeypatch):
    session = _CaptureSession(scalar_value=77)
    monkeypatch.setattr(schedules, "SessionLocal", lambda: session)
    now = datetime(2026, 12, 4, 3, 0, tzinfo=UTC)  # 10:00 WIB
    assert await schedules.catch_up_purges(now) == []
    assert session.scalar_statements
    for stmt in session.scalar_statements:
        sql = _compiled(stmt)
        assert "activity_logs.created_at <=" in sql
        assert "2026-12-04 03:00:00" in sql


async def test_catch_up_backup_now_naif_dibaca_utc(monkeypatch):
    session = _CaptureSession(olt_ids=[1], covered=[])
    monkeypatch.setattr(schedules, "SessionLocal", lambda: session)
    enqueued = []

    async def fake_enqueue(_db, _job_type, olt_id=None, priority=100):
        enqueued.append(olt_id)

    monkeypatch.setattr(schedules.job_service, "enqueue", fake_enqueue)
    # Naif 05:00 dibaca UTC = 12:00 WIB: sesudah 02:00, catch-up jalan.
    assert await schedules.enqueue_missed_daily_backup(
        datetime(2026, 12, 4, 5, 0)) == [1]
    assert enqueued == [1]
