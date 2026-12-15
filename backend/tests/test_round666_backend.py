"""Putaran 666 backend: lipat huruf serial non-ASCII tersisa.

Dua jalur identitas serial masih memakai str.upper() di Python,
yang memetakan karakter non-ASCII menjadi huruf ASCII
(ß -> SS, ﬀ -> FF, ſ -> S, ı -> I):

- sync_onu_metadata_snmp membandingkan serial sampel SNMP dengan
  baris DB posisi itu memakai upper() dua sisi. Sampel ber-serial
  ßHT12345678 terlipat menjadi SSHT12345678, cocok dengan baris
  pelanggan lain, lalu nama/deskripsi/tipe perangkat asing
  diadopsi ke baris itu dan serial barisnya ditulis ulang ke
  bentuk non-ASCII sampel. Arah sebaliknya sama untuk baris
  warisan non-ASCII.
- GenieAcsClient.serial_matches cadangan segmen _id melipat _id
  device dengan upper(): device ACS ber-segmen serial ßHT12345678
  terverifikasi sebagai milik ONU SSHT12345678 walau
  DeviceInfo.SerialNumber belum terisi, dan id itu dipakai aksi
  tulis TR-069.

Keluarga putaran 654, 660, 662-665 yang belum sampai ke dua
jalur ini. Lipat huruf wajib ASCII saja (normalize_serial /
ascii_upper bersama); serial ASCII huruf kecil tetap cocok.
"""

from types import SimpleNamespace

import pytest

from app.drivers.types import OnuMetadataSample
from app.services import genieacs_service as acs
from app.services import sync_service

_PAIRS = [
    ("ßHT12345678", "SSHT12345678"),   # ß -> SS
    ("ﬀHT12345678", "FFHT12345678"),   # ﬀ -> FF
    ("ſHTT12345678", "SHTT12345678"),   # ſ -> S
    ("ıHTT12345678", "IHTT12345678"),   # ı -> I
]


class _Result:
    def __init__(self, rows=()):
        self._rows = list(rows)
        self.rowcount = 0

    def __iter__(self):
        return iter(self._rows)

    def all(self):
        return list(self._rows)

    def scalars(self):
        rows = self._rows
        return SimpleNamespace(all=lambda: list(rows))

    def scalar_one_or_none(self):
        return None


class _FakeDb:
    """execute pertama = peta posisi, berikutnya kosong (query
    bentrok/PON/swap tidak menemukan apa pun)."""

    def __init__(self, onu):
        self._onu = onu
        self.calls = 0
        self.bind = None

    async def execute(self, _stmt):
        self.calls += 1
        if self.calls == 1:
            return _Result(rows=[(1, 1, self._onu)])
        return _Result()

    def add(self, _obj):
        pass


def _setup(db_serial, sample_serial, same_metadata=False):
    onu = SimpleNamespace(
        id=5, onu_index=1, serial_number=db_serial, name="Budi",
        customer_name="Budi", device_name="Budi",
        description="zone_A", device_description="zone_A",
        onu_type="F670L", onu_type_id=3)
    sample = OnuMetadataSample(
        slot=1, port=1, onu_id=1,
        name="Budi" if same_metadata else "Orang Lain",
        description="zone_A" if same_metadata else "zone_B",
        onu_type="F670L",
        serial_number=sample_serial)

    class _Driver:
        async def fetch_onu_metadata(self):
            return [sample]

    return _FakeDb(onu), SimpleNamespace(id=9), _Driver(), onu


@pytest.mark.asyncio
@pytest.mark.parametrize("sample_serial,db_serial", _PAIRS)
async def test_sampel_snmp_non_ascii_tidak_diadosi_ke_baris_lain(
        sample_serial, db_serial, monkeypatch):
    async def fake_lock(*_a, **_k):
        return SimpleNamespace(deleted_at=None, is_active=True)

    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", fake_lock)
    db, olt, driver, onu = _setup(db_serial, sample_serial)
    out = await sync_service.sync_onu_metadata_snmp(db, olt, driver)
    assert out["matched"] == 0
    assert out["serial_mismatch_skipped"] == 1
    assert onu.serial_number == db_serial
    assert onu.name == "Budi"
    assert onu.description == "zone_A"


@pytest.mark.asyncio
@pytest.mark.parametrize("db_serial,sample_serial", _PAIRS)
async def test_baris_warisan_non_ascii_tidak_mengklaim_sampel_lain(
        db_serial, sample_serial, monkeypatch):
    async def fake_lock(*_a, **_k):
        return SimpleNamespace(deleted_at=None, is_active=True)

    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", fake_lock)
    db, olt, driver, onu = _setup(db_serial, sample_serial)
    out = await sync_service.sync_onu_metadata_snmp(db, olt, driver)
    assert out["matched"] == 0
    assert out["serial_mismatch_skipped"] == 1
    assert onu.serial_number == db_serial
    assert onu.name == "Budi"


@pytest.mark.asyncio
async def test_sampel_ascii_huruf_kecil_tetap_cocok(monkeypatch):
    async def fake_lock(*_a, **_k):
        return SimpleNamespace(deleted_at=None, is_active=True)

    monkeypatch.setattr(
        sync_service.olt_repo, "lock_olt_for_write_phase", fake_lock)
    db, olt, driver, onu = _setup("FHTTC19C447C", "fhttc19c447c", same_metadata=True)
    out = await sync_service.sync_onu_metadata_snmp(db, olt, driver)
    assert out["matched"] == 1
    assert onu.serial_number == "FHTTC19C447C"


@pytest.mark.parametrize("acs_serial,onu_serial", _PAIRS)
def test_cadangan_id_acs_non_ascii_tidak_terverifikasi(
        acs_serial, onu_serial):
    client = acs.GenieAcsClient("http://nbi.test")
    raw = {"_id": f"000AC2-HG6045F3-{acs_serial}"}
    assert client.serial_matches(onu_serial, raw) is False


def test_cadangan_id_acs_ascii_huruf_kecil_tetap_terverifikasi():
    client = acs.GenieAcsClient("http://nbi.test")
    raw = {"_id": "000AC2-HG6045F3-fhttc19c447c"}
    assert client.serial_matches("FHTTC19C447C", raw) is True
