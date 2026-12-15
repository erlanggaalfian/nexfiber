"""Putaran 166 (Area A API + B lapisan data).

B166-1: serial vendor berdigit (TF2G, 13 ONU live WNG) is rejected dua
penjaga bentuk serial — _decode_onu_serial (vendor.isalpha) dan
_GPON_SERIAL_RE ([A-Z]{4}) — sehingga serial posisi is not pernah
terverifikasi: sinkron status melewati sampelnya tiap siklus
(serial_unverified_skipped 13), status membeku di Value terakhir
(11 online + 2 dying_gasp sejak 2026-12-05), last_seen/optik/
traffic ikut membeku, dan inventaris CLI is not pernah me-resolve
posisinya dari baseinfo. Vendor GPON adalah empat characters
alfanumerik; vendor serba digit tetap ditolak.

B166-2: turunan deskripsi sinkron metadata menetapkan zone dari
token zone deskripsi dan menautkan of splitter dari token ODP secara
independen; pencocokan kode ODP bisa menautkan of splitter yang zone
masternya berbeda, meninggalkan pasangan zone-splitter is not cocok
(9 baris live WNG) yang melanggar invariant update_info/authorize
(filter zone menyimpang, edit info ditolak). Zone kini mengikuti
splitter installed, dan of splitter yang zone masternya milik
pemilik lain is not ditautkan (splitter_owner_skipped).

Tiga bug 2026-12-02 is not disentuh: status perhatian tetap nilai
enum onu_status, rx_power_dbm tetap angka, interval date_bin
tetap timedelta. Kontrak API is not berubah.
"""

from types import SimpleNamespace

from app.drivers.zte_c320 import (
    OID_ONU_SERIAL,
    _decode_onu_serial,
    _parse_onu_baseinfo,
    _serial_by_position,
)
from app.services import onboarding_sync

# --- B166-1: dekode serial vendor berdigit -----------------------------------


def test_decode_serial_vendor_berdigit():
    raw = b"TF2G" + bytes.fromhex("C1019B07")
    assert _decode_onu_serial(raw) == "TF2GC1019B07"
    # Vendor huruf murni tetap ter-decode seperti sebelumnya.
    assert _decode_onu_serial(b"FHTT" + bytes.fromhex("C19C447C")) == "FHTTC19C447C"
    assert _decode_onu_serial(b"ZTEG" + bytes.fromhex("D4B21D34")) == "ZTEGD4B21D34"


def test_decode_serial_vendor_sampah_tetap_ditolak():
    # Vendor serba digit bukan kode vendor.
    assert _decode_onu_serial(b"1234" + bytes.fromhex("C1019B07")) is None
    # Vendor berkarakter non-alfanumerik / non-ASCII tetap tidak terbaca.
    assert _decode_onu_serial(b"TF-G" + bytes.fromhex("C1019B07")) is None
    assert _decode_onu_serial(b"TF G" + bytes.fromhex("C1019B07")) is None
    assert _decode_onu_serial(b"\xffF2G" + bytes.fromhex("C1019B07")) is None
    # Panjang bukan 8 byte tetap tidak terbaca.
    assert _decode_onu_serial(b"TF2G" + bytes.fromhex("C1019B")) is None


def test_serial_by_position_vendor_berdigit_terverifikasi():
    # Suffix walk 28.1.1.5: ifindex PON ter-decode + onu_id.
    # encode: slot 2 port 3 -> ifindex skema 1012.3.28.
    from app.drivers.zte_c320 import encode_pon_ifindex

    ifindex = encode_pon_ifindex(2, 3)
    rows = [(f"{OID_ONU_SERIAL}.{ifindex}.50",
             b"TF2G" + bytes.fromhex("C1019B07"))]
    assert _serial_by_position(rows) == {(2, 3, 50): "TF2GC1019B07"}


def test_baseinfo_serial_vendor_berdigit_ter_resolve():
    text = (
        "gpon-onu_1/2/3:50    TF2G-ONT    sn      SN:TF2GC1019B07         ready\n"
        "gpon-onu_1/2/3:51    HG8145V5    sn      SN:HWTC2FB2BAB2         ready\n"
        "gpon-onu_1/2/3:52    HG8145V5    sn      SN:1234C1019B07         ready\n"
    )
    rows = _parse_onu_baseinfo(text)
    assert rows[(2, 3, 50)][0] == "TF2GC1019B07"
    assert rows[(2, 3, 51)][0] == "HWTC2FB2BAB2"
    # Vendor serba digit tetap tidak ter-resolve.
    assert rows[(2, 3, 52)][0] is None


# --- B166-2: zone mengikuti splitter pada turunan deskripsi ------------------


class _ScalarDb:
    """db.scalar menjawab dari queue Value sesuai urutan panggilan."""

    def __init__(self, values):
        self._values = list(values)
        self.calls = 0

    async def scalar(self, _stmt):
        self.calls += 1
        return self._values.pop(0) if self._values else None


def _onu(**kw):
    base = dict(
        id=7, pon_port_id=2,
        description="zone_WONOGIRI_descr_Alamat Baru_odb_WNG-01B0708",
        zone_id=None, splitter_id=None, splitter_port=None,
        address=None, contact=None, external_id=None,
        registered_at=None)
    base.update(kw)
    return SimpleNamespace(**base)


def _patch_masters(monkeypatch, *, zone_id=11, splitter):
    async def fake_zone(db, owner_id, name, *, create=True):
        return SimpleNamespace(id=zone_id)

    async def fake_splitter(db, name, *, zone_id, olt_id, create=True):
        return splitter

    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "get_or_create_zone", fake_zone)
    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "get_or_create_splitter", fake_splitter)
    # Pra-resolusi massal putaran 267 kosong: fallback
    # get_or_create di atas dan scalar antrean _ScalarDb yang
    # melayani, sama seperti jalur sebelum putaran 267.
    async def fake_zones_bulk(db, owner_id, names):
        return {}

    async def fake_splitters_bulk(db, *, olt_id, requests, existing_ids=()):
        return {}, set(), {}, set()

    async def fake_owners_bulk(db, zone_ids):
        return {}

    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "find_zones_bulk", fake_zones_bulk)
    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "find_splitters_bulk", fake_splitters_bulk)
    monkeypatch.setattr(onboarding_sync.master_data_service,
                        "zone_owners_bulk", fake_owners_bulk)


async def test_zona_mengikuti_splitter_saat_taut_baru(monkeypatch):
    # Token zone deskripsi -> zone 11; splitter master berzona 12
    # (pemilik sama). Zone akhir mengikuti splitter.
    _patch_masters(monkeypatch, splitter=SimpleNamespace(
        id=22, pon_port_id=2, zone_id=12))
    db = _ScalarDb([9])  # pemilik zone 12 = pemilik OLT
    onu = _onu()
    stats = await onboarding_sync._metadata_from_description(
        db, SimpleNamespace(id=1, owner_id=9), [onu], create_master=True)
    assert onu.splitter_id == 22
    assert onu.zone_id == 12
    assert stats["splitter_owner_skipped"] == 0


async def test_ketidakcocokan_lama_sembuh_tanpa_perubahan_deskripsi(monkeypatch):
    # Keadaan 9 baris live: zone dan splitter sudah terpasang tetapi
    # tidak cocok, deskripsi tidak berubah siklus ini.
    _patch_masters(monkeypatch, splitter=SimpleNamespace(
        id=22, pon_port_id=2, zone_id=12))
    db = _ScalarDb([12])  # zone splitter terpasang
    onu = _onu(zone_id=11, splitter_id=22, splitter_port=3)
    stats = await onboarding_sync._metadata_from_description(
        db, SimpleNamespace(id=1, owner_id=9), [onu], create_master=True)
    assert onu.zone_id == 12
    assert onu.splitter_id == 22
    assert onu.splitter_port == 3
    assert stats["filled_zone"] == 1


async def test_splitter_pemilik_lain_tidak_ditautkan(monkeypatch):
    _patch_masters(monkeypatch, splitter=SimpleNamespace(
        id=22, pon_port_id=2, zone_id=12))
    db = _ScalarDb([99])  # zone 12 milik pemilik lain
    onu = _onu()
    stats = await onboarding_sync._metadata_from_description(
        db, SimpleNamespace(id=1, owner_id=9), [onu], create_master=True)
    assert onu.splitter_id is None
    assert onu.zone_id == 11  # zone token deskripsi tetap berlaku
    assert stats["splitter_owner_skipped"] == 1
    assert stats["filled_splitter"] == 0


async def test_splitter_pemilik_lain_melepas_tautan_saat_deskripsi_berubah(monkeypatch):
    _patch_masters(monkeypatch, splitter=SimpleNamespace(
        id=22, pon_port_id=2, zone_id=12))
    db = _ScalarDb([99])
    onu = _onu(zone_id=11, splitter_id=22, splitter_port=3)
    stats = await onboarding_sync._metadata_from_description(
        db, SimpleNamespace(id=1, owner_id=9), [onu],
        create_master=True, description_changed_ids={7})
    assert onu.splitter_id is None
    assert onu.splitter_port is None
    assert stats["splitter_owner_skipped"] == 1


async def test_splitter_tanpa_zona_zona_token_tetap(monkeypatch):
    _patch_masters(monkeypatch, splitter=SimpleNamespace(
        id=22, pon_port_id=2, zone_id=None))
    db = _ScalarDb([])
    onu = _onu()
    stats = await onboarding_sync._metadata_from_description(
        db, SimpleNamespace(id=1, owner_id=9), [onu], create_master=True)
    assert onu.splitter_id == 22
    assert onu.zone_id == 11
    assert db.calls == 0  # tanpa zone kandidat tidak ada probe pemilik
    assert stats["splitter_owner_skipped"] == 0


async def test_zona_cocok_tidak_dihitung_ulang(monkeypatch):
    _patch_masters(monkeypatch, splitter=SimpleNamespace(
        id=22, pon_port_id=2, zone_id=11))
    db = _ScalarDb([9])
    onu = _onu()
    stats = await onboarding_sync._metadata_from_description(
        db, SimpleNamespace(id=1, owner_id=9), [onu], create_master=True)
    assert onu.zone_id == 11
    assert stats["filled_zone"] == 1  # hanya pengisian dari token
