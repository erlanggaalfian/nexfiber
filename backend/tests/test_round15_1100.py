"""Putaran 15: sisa D14 (atenuasi bersama, label duplikat detail-info,
validasi MAC/VLAN laporan) + kinerja dan fixture CLI.

D14-8/9: satu parser atenuasi di onu_report.parse_attenuation dipakai
refresh detail (_parse_attenuation) dan tabel laporan Status
(optical_block); Tx 1490nm adalah Tx OLT, is not pernah Tx ONU.
D14-12: label duplikat detail-info/equip yang bertentangan membuat
field is not ter-resolve (None), duplikat rusak is not menimpa Value sah.
D14-14: blok tampil MAC/VLAN memvalidasi MAC dan VLAN 1..4094.
"""

from pathlib import Path

from app.drivers import onu_report
from app.drivers.zte_c320 import (
    _parse_attenuation,
    _parse_equip,
    _parse_onu_detail_info,
)

FIXTURES = Path(__file__).parent / "fixtures" / "cli"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


# --- D14-12: label duplikat detail-info -------------------------------------


def test_detail_info_duplicate_garbage_does_not_erase_valid_values():
    detail = _parse_onu_detail_info(
        "Online duration: 01:00:00\n"
        "Online duration: rusak\n"
        "Hardware version: V5.0\n"
        "Hardware version: ???\n"
        "Rx Optical Power: -22.0(dbm)\n"
        "Rx Optical Power: bukan-angka\n"
    )
    # Duplikat rusak sesudah nilai sah tidak menimpa apa pun; dua nilai
    # hardware berbeda = konflik, field tidak ter-resolve.
    assert detail.online_duration_s == 3600
    assert detail.rx_power_dbm == -22.0
    assert detail.hardware_version is None


def test_detail_info_conflicting_duplicates_are_unresolved():
    detail = _parse_onu_detail_info(
        "Rx Optical Power: -22.0(dbm)\n"
        "Rx Optical Power: -30.0(dbm)\n"
        "Tx Optical Power: 2.0(dbm)\n"
        "Tx Optical Power: 2.0(dbm)\n"
        "Phase state: working\n"
        "Phase state: los\n"
    )
    # Nilai sah bertentangan = tidak ter-resolve (pola D14-4), nilai
    # sama dua kali tetap satu sampel.
    assert detail.rx_power_dbm is None
    assert detail.tx_power_dbm == 2.0
    assert detail.phase_state is None


def test_detail_info_phase_label_precedence_over_onu_state():
    detail = _parse_onu_detail_info(
        "ONU state: online\n"
        "Phase state: working\n"
    )
    # Label utama "phase state" menang tanpa peduli urutan baris;
    # kosakata label cadangan tidak mengalahkan label utama.
    assert detail.phase_state == "working"


def test_equip_duplicate_labels_and_software_fallback():
    # Equip tanpa label versi tidak menghapus versi dari detail-info.
    active, standby, hardware = _parse_equip("Model: F660\n", None, "V9.9")
    assert (active, standby, hardware) == ("V9.9", None, "F660")
    # Label aktif spesifik mengalahkan label generik tanpa peduli urutan.
    active, _, _ = _parse_equip(
        "Version: V1.0\nActive version: V2.0\n", None)
    assert active == "V2.0"
    # Standby bertentangan = tidak ter-resolve; hardware label
    # mengalahkan Model walau Model muncul lebih dulu.
    _, standby, hardware = _parse_equip(
        "Standby version: V1.0\nStandby version: V2.0\n"
        "Model: F660\nHardware version: V5.0\n", None)
    assert standby is None
    assert hardware == "V5.0"


# --- D14-8/9: parser atenuasi bersama ---------------------------------------


def test_attenuation_shared_parser_agrees_on_both_paths():
    # Urutan Tx/Rx terbalik dan sufiks "dBm" terpisah: kedua jalur
    # (refresh detail dan tabel laporan) membaca nilai yang sama.
    output = (
        "up Tx: 2.5(dbm) Rx: -24.0(dbm) 26.5(dB)\n"
        "down Rx: -22.0(dbm) Tx: 3.0(dbm) 25.0(dB)\n"
    )
    rx, tx, olt_rx = _parse_attenuation(output, None, None, None)
    assert (rx, tx, olt_rx) == (-22.0, 2.5, -24.0)
    body = onu_report.optical_block(output, None)
    assert body.split("\n") == [
        "Wavelength  OLT                   ONU                  Attenuation",
        "1310nm      Rx :-24.0(dbm)        Tx:2.5(dbm)          26.5(dB)",
        "1490nm      Tx :3.0(dbm)          Rx:-22.0(dbm)        25.0(dB)",
    ]


def test_attenuation_impossible_db_is_na_not_printed():
    output = (
        "up Rx: -24.0(dbm) Tx: 2.5(dbm) 9999(dB)\n"
        "down Tx: 3.0(dbm) Rx: -22.0(dbm) 25.0(dB)\n"
    )
    body = onu_report.optical_block(output, None)
    assert "9999" not in body
    assert "1310nm      Rx :-24.0(dbm)        Tx:2.5(dbm)          N/A" in body


def test_attenuation_conflicting_direction_lines_are_unresolved():
    output = (
        "up Rx: -24.0(dbm) Tx: 2.5(dbm)\n"
        "up Rx: -30.0(dbm) Tx: 2.5(dbm)\n"
        "down Tx: 3.0(dbm) Rx: -22.0(dbm)\n"
    )
    rx, tx, olt_rx = _parse_attenuation(output, None, None, None)
    assert olt_rx is None  # dua Rx OLT sah berbeda = konflik
    assert (rx, tx) == (-22.0, 2.5)


def test_attenuation_kv_label_fills_invalid_direction_token():
    # Token arah 0.00 = belum terukur; label OltRxOnuTx mengisi selnya.
    output = "up Rx: 0.00(dbm) Tx: 2.5(dbm)\nOltRxOnuTx: -20.5(dbm)\n"
    _, tx, olt_rx = _parse_attenuation(output, None, None, None)
    assert (tx, olt_rx) == (2.5, -20.5)


def test_attenuation_fixture_file_parses_on_both_paths():
    output = _fixture("zte_show_pon_power_attenuation_sintetis.txt")
    rx, tx, olt_rx = _parse_attenuation(output, None, None, None)
    assert (rx, tx, olt_rx) == (-22.5, 2.1, -25.3)
    body = onu_report.optical_block(output, None)
    # Fixture memakai "dBm" terpisah dan urutan Tx dulu: tabel tetap
    # ter-render (sebelumnya jatuh ke teks mentah), atenuasi absen = N/A.
    assert "1310nm      Rx :-25.30(dbm)       Tx:2.10(dbm)         N/A" in body
    assert "1490nm      Tx :3.40(dbm)         Rx:-22.50(dbm)       N/A" in body


# --- D14-14: validasi MAC/VLAN laporan ---------------------------------------


def test_mac_block_rejects_colon_garbage_and_impossible_vlan():
    garbage = "::::::::::::::::: 99999 dynamic gpon-onu_1/1/1:1 vport 1\n"
    body = onu_report.mac_block(garbage)
    # Bukan baris MAC sah: jatuh ke teks device, bukan tabel ter-parse.
    assert "Mac address" not in body
    valid = "ec6c.b532.be20 99999 dynamic gpon-onu_1/1/1:1 vport 1\n"
    body = onu_report.mac_block(valid)
    assert "ec:6c:b5:32:be:20   --    dynamic" in body
    assert "99999" not in body


def test_vlan_block_validates_vlan_id_and_list():
    body = onu_report.vlan_block("eth_0/1 tag 99999 0 100,99999\n")
    assert "99999" not in body
    assert "eth_0/1       tag         --         0           100,--" in body


def test_wan_block_omits_invalid_mac():
    ip_host = (
        "Host ID: 1\n"
        "Current IP address: 172.29.74.88\n"
        "MAC address: BUKAN-MAC!!\n"
        "Current mask: 255.255.255.255\n"
    )
    body = onu_report.wan_block(ip_host)
    assert "172.29.74.88" in body
    assert "BUKAN-MAC" not in body
    assert "MAC address" not in body


# --- Fixture berkas sepuluh perintah CLI (PRD Bagian 5) -----------------------
# Perintah yang sebelumnya hanya dites string inline kini punya fixture
# berkas sintetis tersanitasi di tests/fixtures/cli/.


def test_fixture_ip_host_and_running_config_pair():
    ip_host = _fixture("zte_show_gpon_remote_onu_ip_host_sintetis.txt")
    running = _fixture("zte_show_onu_running_config_sintetis.txt")
    # Aturan keras DECISIONS: IP management hanya dari VLAN management
    # (100), IP WAN dari VLAN non-management (15) lewat vlan-filter.
    assert onu_report.parse_current_ip(ip_host, running, {100}) == "192.0.2.20"
    assert onu_report.parse_wan_ip(ip_host, running, {100}) == "198.51.100.88"
    assert onu_report._host_vlan_map(running) == {1: 15, 2: 100}
    body = onu_report.wan_block(ip_host, running)
    assert "MAC address:      0055.a1b2.c3d4" in body
    assert "IPv4 address:     198.51.100.88" in body
    assert "Username:         fixture@example.invalid" in body
    assert "SECRET-NOT-REAL" not in body


def test_fixture_running_config_mng_parsers():
    from app.drivers.zte_c320 import (
        _parse_onu_management_ips,
        _parse_onu_pppoe,
        _parse_onu_wan_vlan,
    )

    running = _fixture("zte_show_onu_running_config_sintetis.txt")
    assert onu_report.parse_pppoe(running) == (
        "fixture@example.invalid", "SECRET-NOT-REAL")
    assert onu_report.parse_wan_vlan(running) == 15
    assert onu_report.parse_management_ip(running) == [
        (15, "inactive", None, None, None, None), (100, "dhcp", None, None, None, None)]
    assert _parse_onu_pppoe(running) == {
        (2, 5, 11): ("fixture@example.invalid", "SECRET-NOT-REAL")}
    assert _parse_onu_wan_vlan(running) == {(2, 5, 11): 15, (2, 5, 12): 15}
    assert _parse_onu_management_ips(running) == {
        (2, 5, 11): [(15, "inactive", None, None, None, None), (100, "dhcp", None, None, None, None)],
        (2, 5, 12): [(15, "inactive", None, None, None, None)],
    }


def test_fixture_unconfigured_skips_impossible_rows():
    from app.drivers.zte_c320 import _parse_unconfigured

    onus = _parse_unconfigured(_fixture("zte_show_gpon_onu_uncfg_sintetis.txt"))
    # Slot 99 mustahil dan token serial terpotong (ZTEG12, di bawah
    # pola serial 8-20) tidak menjadi pending palsu.
    assert [(o.slot, o.port, o.serial_number, o.onu_type) for o in onus] == [
        (2, 1, "ZTEGCC929729", "unknown"),
        (2, 3, "ZTEGAABBCCDD", None),
    ]


def test_fixture_interface_eth_blocks():
    eth = _fixture("zte_show_gpon_remote_onu_interface_eth_sintetis.txt")
    assert onu_report._eth_ports(eth) == [
        ("eth_0/1", "auto", "unlock", "1632", "3"),
        ("eth_0/2", "100", "lock", "1518", "1"),
    ]
    body = onu_report.lan_block(eth)
    assert "eth_0/1       auto         unlock    1632       3" in body


def test_fixture_remote_onu_vlan_table_validated():
    body = onu_report.vlan_block(
        _fixture("zte_show_gpon_remote_onu_vlan_sintetis.txt"))
    assert "eth_0/1       tag         100        0           100,200" in body
    assert "99999" not in body
    assert "eth_0/2       tag         --         0           100,--" in body


def test_fixture_mac_table():
    body = onu_report.mac_block(_fixture("zte_show_mac_gpon_onu_sintetis.txt"))
    assert "00:11:22:33:44:55   100   Dynamic" in body
    assert "00:11:22:33:44:66   200   Dynamic" in body


def test_fixture_capability_and_software_regions():
    capability = _fixture("zte_show_gpon_remote_onu_capability_sintetis.txt")
    equip = _fixture("zte_show_gpon_remote_onu_equip.txt")
    report = onu_report.software_report(equip=equip, capability=capability)
    assert "Ethernet UNI number  : 4 (10GE:0 GE:4 FE:0)" in report
    # Equip nyata tidak mengekspos Region 1/2: jujur tidak dilaporkan.
    assert onu_report.software_regions(equip).startswith(onu_report.NOT_REPORTED)
    with_regions = "Region 1: V1.0\nSoftware Region 2 version: V2.0\n"
    assert onu_report.software_regions(with_regions) == (
        "Region 1: V1.0\nSoftware Region 2 version: V2.0")


def test_fixture_processor_and_version_running():
    from app.drivers.zte_c320 import _parse_processor, _parse_software_version

    load = _parse_processor(_fixture("zte_show_processor_sintetis.txt"))
    # Slot 99 di luar jangkauan dilewati; CPU 999% bukan pengukuran.
    assert load == {6: (13.0, 25.0), 10: (12.0, 52.0), 3: (None, 10.0)}
    assert _parse_software_version(
        _fixture("zte_show_version_running_sintetis.txt")) == "V2.1.0"


def test_fixture_detail_info_rich():
    detail_text = _fixture("zte_show_gpon_onu_detail_info_kaya_sintetis.txt")
    detail = _parse_onu_detail_info(detail_text)
    assert detail.phase_state == "working"
    assert detail.rx_power_dbm == -22.5
    assert detail.tx_power_dbm == 2.1
    assert detail.olt_rx_power_dbm == -25.3
    assert detail.distance_m == 1832
    # Durasi bentuk "3h 04m 31s" bukan jam:menit:detik: jujur None.
    assert detail.online_duration_s is None
    equip = _fixture("zte_show_gpon_remote_onu_equip.txt")
    details = onu_report.details_block(detail_text, equip)
    assert "Vendor ID:           TF2G" in details
    # Label Version equip = firmware aktif, bukan HW (260 D5).
    assert "SW Version:          V7.1" in details
    assert "HW Version" not in details
    assert "Detected ONU type:   TF210G" in details
    history = onu_report.history_block(detail_text)
    assert "Optical Interference" in history
    assert "Power Fail" in history
    assert "ONU is currently online" in history


def test_fixture_attenuation_nm_table():
    output = _fixture("zte_show_pon_power_attenuation_nm_sintetis.txt")
    reading = onu_report.parse_attenuation(output)
    assert (reading.rx, reading.tx, reading.olt_rx, reading.olt_tx) == (
        -26.58, 2.25, -18.24, 7.24)
    assert (reading.att_up, reading.att_down) == (20.49, 33.81)
    rx, tx, olt_rx = _parse_attenuation(output, None, None, None)
    assert (rx, tx, olt_rx) == (-26.58, 2.25, -18.24)
    body = onu_report.optical_block(output, None)
    assert "1310nm      Rx :-18.240(dbm)      Tx:2.250(dbm)        20.490(dB)" in body
    assert "1490nm      Tx :7.236(dbm)        Rx:-26.576(dbm)      33.812(dB)" in body


# --- E kinerja: _fleet_by_bucket satu query SQL ------------------------------


async def test_fleet_by_bucket_sql_matches_span_semantics():
    """Agregasi armada per bucket kini SQL (VALUES + LEFT JOIN), bukan
    O(bucket x armada) di Python. Semantiknya must be sama persis:
    created sebelum akhir bucket ikut, terhapus after awal bucket
    masih ikut bucket itu."""
    import uuid
    from datetime import UTC, datetime, timedelta

    import pytest
    from sqlalchemy import delete, select, text

    from app.core.db import SessionLocal, engine
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User
    from app.services import graph_data_service as svc

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres unreachable")

    tag = uuid.uuid4().hex[:6]
    base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(days=2)
    async with SessionLocal() as db:
        admin = User(username=f"r15_{tag}", full_name=tag, password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r15_{tag}", host="192.0.2.21", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=30000 + int(tag, 16) % 20000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        spans = [
            (base - timedelta(hours=2), None),                    # selalu ikut
            (base + timedelta(hours=1, minutes=30), None),        # lahir tengah bucket 2
            (base - timedelta(hours=5), base + timedelta(hours=2, minutes=30)),
            (base + timedelta(hours=10), None),                   # lahir sesudah rentang
        ]
        onus = []
        for idx, (created, deleted) in enumerate(spans, start=1):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                      serial_number=f"R15{tag}{idx}", status="online",
                      created_at=created, deleted_at=deleted)
            db.add(onu)
            onus.append(onu)
        await db.commit()
    try:
        rows = [(base + timedelta(hours=h), 1.0, 2.0, 1, 1) for h in range(4)]
        async with SessionLocal() as db:
            onu_ids = select(Onu.id).where(Onu.olt_id == olt.id)
            fleet, total = await svc._fleet_by_bucket(db, onu_ids, rows)
        assert fleet == {
            base: 2,
            base + timedelta(hours=1): 3,
            base + timedelta(hours=2): 3,
            base + timedelta(hours=3): 2,
        }
        # Putaran 37: total aktif dari pemindaian yang sama (satu
        # span terhapus dari empat).
        assert total == 3
        async with SessionLocal() as db:
            assert await svc._fleet_by_bucket(db, onu_ids, []) == ({}, 3)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.olt_id == olt.id))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt.id))
            await db.execute(delete(Olt).where(Olt.id == olt.id))
            await db.execute(delete(User).where(User.id == admin.id))
            await db.commit()


# --- D14-6: parser kartu real_type dan status --------------------------------


def test_cards_missing_status_column_is_not_fabricated_from_version():
    from app.drivers.zte_c320 import _parse_cards

    cards = _parse_cards("1 1 1 GFBT GFBT 16 V2.1 V5.10.50\n")
    assert len(cards) == 1
    card = cards[0]
    # Token terakhir berdigit adalah SoftVer, bukan status.
    assert card.status is None
    assert (card.hardware_version, card.software_version) == ("V2.1", "V5.10.50")
    assert (card.real_type, card.port_count) == ("GFBT", 16)
    cards = _parse_cards("1 1 1 GFBT 16 V2.1\n")
    assert cards[0].status is None
    assert cards[0].hardware_version is None
    assert cards[0].software_version is None


def test_cards_numeric_cfg_type_and_extra_version_tokens():
    from app.drivers.zte_c320 import _parse_cards

    # CfgType numerik = kolom bergeser, baris ditolak.
    assert _parse_cards("1 1 1 16 16 V2.1 V5.10.50 online\n") == []
    # Tiga token versi: posisi HardVer/SoftVer tidak bisa ditetapkan.
    cards = _parse_cards("1 1 1 GFBT GFBT 16 V1 V2 V3 online\n")
    assert cards[0].status == "online"
    assert cards[0].hardware_version is None
    assert cards[0].software_version is None
    # Status alfabet tak dikenal diteruskan apa adanya (format baru).
    cards = _parse_cards("1 1 1 GFBT GFBT 16 V2.1 V5.10.50 MAINTENANCE\n")
    assert cards[0].status == "maintenance"


# --- D14-13: fragmen baseinfo -------------------------------------------------


def test_baseinfo_fragment_must_align_type_column_and_charset():
    from app.drivers.zte_c320 import _parse_onu_baseinfo

    text = (
        "gpon-onu_1/2/4:21   ZTE-F660V5. sn      SN:ZTEGC70B7894         ready\n"
        "                    0\n"
        "gpon-onu_1/2/4:22   ALL-ONT     sn      SN:ZTEGC70B7895         ready\n"
        "          GARBAGE\n"
        "gpon-onu_1/2/4:23   ALL-ONT     sn      SN:ZTEGC70B7896         ready\n"
        "                    SN:BUKANFRAGMEN\n"
    )
    rows = _parse_onu_baseinfo(text)
    assert rows[(2, 4, 21)] == ("ZTEGC70B7894", "ZTE-F660V5.0")
    # Indentasi 10 bukan kolom Type (20): tidak tergabung.
    assert rows[(2, 4, 22)] == ("ZTEGC70B7895", "ALL-ONT")
    # Fragmen bercharset asing (titik dua) tidak tergabung;
    # sejak putaran 322 D322-2 baris rusak tepat di kolom Type
    # membuat tipe tidak terbaca (bukan tipe induk utuh),
    # karena bentuk itu adalah fragmen wrap yang gagal pola
    # persis. Serial tetap ter-resolve.
    assert rows[(2, 4, 23)] == ("ZTEGC70B7896", None)


def test_baseinfo_overlong_type_and_duplicate_type_conflict():
    from app.drivers.zte_c320 import _parse_onu_baseinfo

    long_type = "ONU-type-eth-4-pots-2-catv-0-wifi-4-usb-1-voice-2-extra"
    assert len(long_type) > 50
    text = (
        f"gpon-onu_1/2/4:21   {long_type} sn      SN:ZTEGC70B7894         ready\n"
        "gpon-onu_1/2/4:22   ALL-ONT     sn      SN:ZTEGC70B7895         ready\n"
        "gpon-onu_1/2/4:22   HG8145V5    sn      SN:ZTEGC70B7895         ready\n"
    )
    rows = _parse_onu_baseinfo(text)
    # Tipe melebihi batas: tipe tidak terbaca, serial tetap ter-resolve.
    assert rows[(2, 4, 21)] == ("ZTEGC70B7894", None)
    # Serial sama tipe berbeda: tipe konflik tidak ter-resolve.
    assert rows[(2, 4, 22)] == ("ZTEGC70B7895", None)


# --- D14-7: stanza terbungkus --------------------------------------------------


def test_metadata_indented_wrap_continuation_is_unreadable():
    from app.drivers.zte_c320 import _parse_onu_metadata

    wrapped = (
        "interface gpon-onu_1/2/5:11\n"
        "  name Rumah A\n"
        "  description zone_Uji_odb_TST-01A01\n"
        "  01_authd_20260101\n"
        "  tcont 1 profile PAKET20_UP\n"
        "!\n"
    )
    # Lanjutan wrap berindentasi: deskripsi terpotong tidak diadopsi,
    # posisi tidak terbaca (sinkron mempertahankan nilai lama).
    assert _parse_onu_metadata(wrapped) == {}
    normal = (
        "interface gpon-onu_1/2/5:11\n"
        "  name Rumah A\n"
        "  description zone_Uji_odb_TST-01A0101_authd_20260101\n"
        "  tcont 1 profile PAKET20_UP\n"
        "!\n"
    )
    assert _parse_onu_metadata(normal) == {
        (2, 5, 11): ("Rumah A", "zone_Uji_odb_TST-01A0101_authd_20260101")}


def test_pppoe_wrap_split_is_unreadable_not_adopted():
    # Wrap di tengah username: pasangan tidak terbaca utuh.
    split_user = (
        "  pppoe 1 nat enable user fixture@exam\n"
        "  ple.invalid password SECRET-NOT-REAL\n"
    )
    assert onu_report.parse_pppoe(split_user) == onu_report.PPPOE_UNREADABLE
    # Wrap sebelum kata user.
    split_before = (
        "  pppoe 1 nat enable\n"
        "  user fixture@example.invalid password SECRET-NOT-REAL\n"
    )
    assert onu_report.parse_pppoe(split_before) == onu_report.PPPOE_UNREADABLE
    # Wrap di tengah password.
    split_password = (
        "  pppoe 1 nat enable user fixture@example.invalid password SEC\n"
        "  RET-NOT-REAL\n"
    )
    assert onu_report.parse_pppoe(split_password) == onu_report.PPPOE_UNREADABLE
    # Baris utuh tetap terbaca; baris legit sesudahnya bukan wrap.
    whole = (
        "  pppoe 1 nat enable user fixture@example.invalid password SECRET-NOT-REAL\n"
        "  wifi-ssid 1 name FIXTURE-SSID\n"
    )
    assert onu_report.parse_pppoe(whole) == (
        "fixture@example.invalid", "SECRET-NOT-REAL")


def test_mng_stanza_wrap_skips_position():
    from app.drivers.zte_c320 import _parse_onu_pppoe

    wrapped = (
        "pon-onu-mng gpon-onu_1/2/5:11\n"
        "  flow 1 pri 0 vlan 15\n"
        "  pppoe 1 nat enable user fixture@exam\n"
        "  ple.invalid password SECRET-NOT-REAL\n"
        "!\n"
    )
    # Stanza berlalu wrap tidak terbaca: kredensial lama bertahan,
    # bukan dikosongkan atau diganti username terpotong.
    assert _parse_onu_pppoe(wrapped) == {}


def test_uplink_wrapped_switchport_vlan_is_unknown_not_partial():
    from app.drivers.zte_c320 import parse_uplink_config

    config = (
        "interface xgei_1/19/1\n"
        " description Uplink ke\n"
        "  core-distribusi\n"
        " mtu 9000\n"
        " switchport mode trunk\n"
        " switchport vlan 100,200\n"
        " switchport vlan 300 untag\n"
        "!\n"
    )
    entry = parse_uplink_config(config)["xgei_1/19/1"]
    # Baris switchport vlan tanpa tag/untag: kedua daftar tidak
    # terbaca, bukan daftar sebagian; deskripsi terpotong kosong.
    assert entry["tagged_vlans"] is None
    assert entry["untagged_vlans"] is None
    assert entry["description"] is None
    assert entry["mtu"] == 9000
    assert entry["mode"] == "trunk"
