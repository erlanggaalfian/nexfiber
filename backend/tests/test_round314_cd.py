"""Putaran 314 (rotasi C job/worker + D integrasi device).

D314-1: sampler histori trafik (_walk_table) mengurai counter
octet dengan int(str(value)). Bentuk itu menerima "1_000",
"+7", digit Unicode (mis. Arab-Indic), dan OctetString berteks
digit dari agen rusak sebagai counter sah, lalu nilai karangan
itu tertulis ke histori dan bps dihitung darinya. Jalur LIVE
sudah diperbaiki putaran 301 D7 memakai disiplin _snmp_int
driver; sampler terlewat dari perbaikan itu. Counter harus
diurai dengan disiplin yang sama: tipe counter pysnmp sungguhan
dan string digit ASCII kanonis tetap sah, bentuk karangan
dilewati (bukan menggagalkan seluruh OLT).

D314-2: cap waktu siklus sampler diambil sebelum tiga bulkwalk
sejajar berjalan, lalu cap itu dipakai sebagai sampled_at,
jendela sampel sebelumnya, dan jeda delta. Latensi walk
(0,7-0,9 detik terukur, bisa sampai batas walk pada agen
lambat) ikut terhitung ke jeda antar siklus dan sampled_at
mengaku counter dibaca lebih awal dari kenyataannya. Cap wajib
diambil sesudah counter terbaca, pola jalur LIVE putaran 21.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from pysnmp.proto.rfc1902 import Counter32, Counter64, Integer32, OctetString

from app.drivers import zte_c320
from app.services import onu_traffic_history_service as hist
from app.services.onu_traffic_service import OID_OLT_RX_OCTETS

# ifindex skema optik 1082 untuk PON 1/1 (pola tes putaran 66).
_IFX_1_1 = (1 << 28) | (1 << 24) | (1 << 16) | (1 << 8) | 1


class _FakeSnmp:
    def __init__(self, rows):
        self._rows = rows

    async def bulkwalk(self, base_oid):
        return self._rows


class _Result:
    def __init__(self, rows=()):
        self._rows = list(rows)

    def __iter__(self):
        return iter(self._rows)


# --- D314-1: parse counter sampler -------------------------------------------

async def test_walk_table_rejects_invented_counter_forms():
    rows = [
        (f"{OID_OLT_RX_OCTETS}.{_IFX_1_1}.1", "1_000"),
        (f"{OID_OLT_RX_OCTETS}.{_IFX_1_1}.2", "+7"),
        (f"{OID_OLT_RX_OCTETS}.{_IFX_1_1}.3", "١٢٣"),
        (f"{OID_OLT_RX_OCTETS}.{_IFX_1_1}.4", OctetString("12345")),
        (f"{OID_OLT_RX_OCTETS}.{_IFX_1_1}.5", OctetString("1_000")),
    ]
    out = await hist._walk_table(_FakeSnmp(rows), OID_OLT_RX_OCTETS)
    assert out == {}


async def test_walk_table_accepts_real_counter_types():
    rows = [
        (f"{OID_OLT_RX_OCTETS}.{_IFX_1_1}.1", Counter32(500)),
        (f"{OID_OLT_RX_OCTETS}.{_IFX_1_1}.2", Counter64(600)),
        (f"{OID_OLT_RX_OCTETS}.{_IFX_1_1}.3", Integer32(700)),
        (f"{OID_OLT_RX_OCTETS}.{_IFX_1_1}.4", 800),
        # String digit ASCII kanonis tetap sah pada disiplin
        # _snmp_int (jalur string-nya), sama seperti jalur LIVE.
        (f"{OID_OLT_RX_OCTETS}.{_IFX_1_1}.5", "900"),
    ]
    out = await hist._walk_table(_FakeSnmp(rows), OID_OLT_RX_OCTETS)
    assert out == {
        (1, 1, 1): (500, 32),
        (1, 1, 2): (600, 64),
        (1, 1, 3): (700, 32),
        (1, 1, 4): (800, 32),
        (1, 1, 5): (900, 32),
    }


def _sampler_db(monkeypatch, transport):
    monkeypatch.setattr(hist, "SnmpTransport", transport)
    monkeypatch.setattr(hist, "decrypt_credential",
                        lambda _b, _label=None: "public")

    async def fake_settings(_db):
        return {}

    monkeypatch.setattr("app.services.olt_service.get_advanced_settings",
                        fake_settings)

    class _Db:
        def __init__(self):
            self.added = []
            self.calls = 0

        async def execute(self, _stmt):
            self.calls += 1
            if self.calls == 1:
                return _Result(rows=[(1, 1, 11, 1, "ZTEGC0000001"),
                                     (1, 1, 22, 2, "ZTEGC0000002")])
            return _Result(rows=[])

        def add(self, obj):
            self.added.append(obj)

    return _Db()


def _olt():
    return SimpleNamespace(id=1, host="192.0.2.1", snmp_port=161,
                           snmp_community_enc=b"x", snmp_version="2c")


async def test_sampler_skips_octetstring_counter_position(monkeypatch):
    pon_ifindex = zte_c320.encode_pon_ifindex(1, 1)

    class _Transport:
        def __init__(self, *_a, **_k):
            pass

        async def bulkwalk(self, oid):
            if oid == zte_c320.OID_ONU_SERIAL:
                return [(f"{oid}.{pon_ifindex}.1", "ZTEGC0000001"),
                        (f"{oid}.{pon_ifindex}.2", "ZTEGC0000002")]
            if oid == OID_OLT_RX_OCTETS:
                # Posisi 1: agen rusak membalas OctetString teks
                # digit sebagai counter. Posisi 2 sehat.
                return [(f"{oid}.{_IFX_1_1}.1", OctetString("1000000")),
                        (f"{oid}.{_IFX_1_1}.2", Counter64(2_000_000))]
            return [(f"{oid}.{_IFX_1_1}.1", Counter64(3_000_000)),
                    (f"{oid}.{_IFX_1_1}.2", Counter64(4_000_000))]

    db = _sampler_db(monkeypatch, _Transport)
    out = await hist.sample_olt(db, _olt())
    # Posisi ber-counter karangan tidak tertulis; posisi sehat
    # tetap tertulis (satu ONU aneh tidak menghilangkan sampel
    # ONU lainnya).
    assert [row.onu_id for row in db.added] == [22]
    assert out["samples_written"] == 1


# --- D314-2: cap waktu sampler sesudah walk -----------------------------------

async def test_sampler_timestamp_taken_after_walks(monkeypatch):
    pon_ifindex = zte_c320.encode_pon_ifindex(1, 1)
    state = {"finished": None}

    class _Transport:
        def __init__(self, *_a, **_k):
            pass

        async def bulkwalk(self, oid):
            await asyncio.sleep(0.25)
            state["finished"] = datetime.now(UTC)
            if oid == zte_c320.OID_ONU_SERIAL:
                return [(f"{oid}.{pon_ifindex}.1", "ZTEGC0000001"),
                        (f"{oid}.{pon_ifindex}.2", "ZTEGC0000002")]
            return [(f"{oid}.{_IFX_1_1}.1", Counter64(1_000_000)),
                    (f"{oid}.{_IFX_1_1}.2", Counter64(2_000_000))]

    db = _sampler_db(monkeypatch, _Transport)
    started = datetime.now(UTC)
    out = await hist.sample_olt(db, _olt())
    assert out["samples_written"] == 2
    sampled_at = db.added[0].sampled_at
    # Cap tidak mendahului selesainya walk yang membaca counter
    # (toleransi kecil untuk granularitas jam), dan benar-benar
    # menunggu walk selesai, bukan cap awal siklus.
    assert sampled_at >= state["finished"] - timedelta(milliseconds=50)
    assert sampled_at - started >= timedelta(milliseconds=200)
