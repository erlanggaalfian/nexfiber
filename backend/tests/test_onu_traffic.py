"""Unit test LIVE traffic per-ONU (SNMP read-only). TIDAK menyentuh OLT/ONU nyata:
`SnmpTransport.bulkwalk` diganti fungsi palsu, Value counter dari fixture di file ini.

Yang dipaku di sini:
- arah field (in = download ke ONU, out = upload dari ONU) is not boleh tertukar;
- octet dikirim sebagai string desimal, termasuk Value > 2**53 (BigInt frontend);
- counter_bits ikut tipe SNMP nyata (Counter32 vs Counter64);
- error OLT TIDAK pernah jadi angka 0;
- koalesensi 1 set walk per ONU per jendela segar ditegakkan di backend;
- ONU di luar scope -> 404 (lewat scope_olt_ids), not kebocoran data Admin lain.
"""

from pathlib import Path

import pytest

from app.core.exceptions import ConflictError, DriverError, NotFoundError
from app.drivers.zte_c320 import decode_optical_ifindex
from app.models.user import User
from app.schemas.onu_traffic import OnuTrafficSample
from app.services import onu_traffic_service as svc

from fakes_onu_traffic import (  # noqa: E402
    IFINDEX,
    ONU_INDEX,
    RX,
    TX,
    Counter32,
    Counter64,
    _FakeDb,
    _FakeOlt,
    _FakeOnu,
    _fake_walk,
    _patch,
    _row,
    _rows,
    _test_user,
)


# --- index encoder: harus kebalikan persis decoder yang sudah ada di driver ---

@pytest.mark.parametrize(("slot", "port"), [(1, 1), (1, 6), (2, 4), (3, 16), (15, 8)])
def test_encode_perf_ifindex_roundtrips_driver_decoder(slot, port):
    assert decode_optical_ifindex(svc.encode_perf_ifindex(slot, port)) == (slot, port)


def test_encode_perf_ifindex_matches_known_value():
    """PON 1/6/1 = 285279745 (Value nyata yang tercatat di zte_c320.decode_optical_ifindex)."""
    assert svc.encode_perf_ifindex(6, 1) == 285279745
    assert svc.encode_perf_ifindex(2, 4) == 285278724  # dokumen MIB ZTE: 0x11010204


# --- counter_bits ---

def test_counter_bits_from_snmp_type():
    assert svc.counter_bits(Counter64(5)) == 64
    assert svc.counter_bits(Counter32(5)) == 32
    assert svc.counter_bits(Counter32(0)) == 32  # counter kecil tetap 32, tidak ditebak


async def test_read_sample_maps_direction_relative_to_onu(monkeypatch):
    """Kontrak arah: tabel ZTE Rx (sudut OLT) = upload = `out_octets`;
    Tx (sudut OLT) = download = `in_octets`. Kalau tertukar, grafik pelanggan terbalik."""
    db = _patch(monkeypatch, row=_row(),
                rows=_rows(up=Counter64(1_000), down=Counter64(9_000_000)))
    sample = await svc.read_sample(db, "TEST0001", user=_test_user())
    assert isinstance(sample, OnuTrafficSample)
    assert sample.in_octets == "9000000"   # masuk ke ONU = download
    assert sample.out_octets == "1000"     # keluar dari ONU = upload
    assert sample.counter_bits == 64
    assert sample.sampled_at.tzinfo is not None
    assert sample.serial_number == "TEST0001"


async def test_octets_are_decimal_strings_beyond_js_safe_integer(monkeypatch):
    big = 2**63 - 1
    db = _patch(monkeypatch, row=_row(), rows=_rows(up=Counter64(big), down=Counter64(big - 1)))
    sample = await svc.read_sample(db, "TEST0001", user=_test_user())
    assert sample.out_octets == str(big)
    assert sample.in_octets == str(big - 1)
    assert int(sample.out_octets) > 2**53  # frontend wajib BigInt, bukan Number
    assert sample.model_dump()["in_octets"] == str(big - 1)  # tetap string di JSON


async def test_counter32_reported_as_32_bits(monkeypatch):
    db = _patch(monkeypatch, row=_row(), rows=_rows(up=Counter32(10), down=Counter32(20)))
    sample = await svc.read_sample(db, "TEST0001", user=_test_user())
    assert sample.counter_bits == 32


async def test_mixed_width_reports_narrowest(monkeypatch):
    """Wrap terjadi on counter tersempit; ambil yang paling kecil supaya frontend aman."""
    db = _patch(monkeypatch, row=_row(), rows=_rows(up=Counter32(10), down=Counter64(20)))
    assert (await svc.read_sample(db, "TEST0001", user=_test_user())).counter_bits == 32


# --- error: tidak ada angka nol palsu ---

async def test_missing_onu_row_raises_not_zero(monkeypatch):
    """ONU is not ada di tabel performance -> error, BUKAN in/out = 0."""
    db = _patch(monkeypatch, row=_row(), rows=_rows(up=Counter64(1), down=Counter64(2),
                                                    onu_index=ONU_INDEX + 1))
    with pytest.raises(DriverError):
        await svc.read_sample(db, "TEST0001", user=_test_user())


async def test_snmp_failure_propagates(monkeypatch):
    async def boom(self, base_oid, stop_oid=None):  # noqa: ANN001
        raise DriverError(f"SNMP walk {base_oid} failed: timeout")

    db = _patch(monkeypatch, row=_row())
    monkeypatch.setattr("app.drivers.transport.snmp.SnmpTransport.bulkwalk", boom)
    with pytest.raises(DriverError):
        await svc.read_sample(db, "TEST0001", user=_test_user())


async def test_non_numeric_counter_raises(monkeypatch):
    db = _patch(monkeypatch, row=_row(), rows=_rows(up="No Such Object", down=Counter64(2)))
    with pytest.raises(DriverError):
        await svc.read_sample(db, "TEST0001", user=_test_user())


async def test_onu_without_index_conflict(monkeypatch):
    # ONU ada dan dalam scope tetapi not provisioned yet:
    # prasyarat keadaan = 409 (putaran 211), bukan 404.
    db = _patch(monkeypatch, row=_row(_FakeOnu(onu_index=None)))
    with pytest.raises(ConflictError):
        await svc.read_sample(db, "TEST0001", user=_test_user())


# --- scope: ONU di luar scope OLT -> 404 ---

async def test_out_of_scope_onu_is_not_found(monkeypatch):
    """Repo mengembalikan None karena query sudah di-scope; service wajib 404, not 403/200."""
    db = _patch(monkeypatch, row=None)
    with pytest.raises(NotFoundError) as exc:
        await svc.read_sample(db, "OTHER-ADMIN-ONU", user=_test_user())
    assert exc.value.status_code == 404


async def test_service_uses_scope_olt_ids(monkeypatch):
    """Scope benar-benar diteruskan ke repo (not None diam-diam for role non-superadmin)."""
    seen = {}

    async def get_traffic_target(_db, serial, scope):
        seen["serial"], seen["scope"] = serial, scope
        return None

    monkeypatch.setattr("app.repositories.onu_repo.get_traffic_target",
                        get_traffic_target)
    monkeypatch.setattr(svc, "scope_olt_ids", lambda _u: "SCOPE-SENTINEL")
    with pytest.raises(NotFoundError):
        await svc.read_sample(_FakeDb(), "TEST0001", user=_test_user())
    assert seen == {"serial": "TEST0001", "scope": "SCOPE-SENTINEL"}


# --- koalesensi: 1 set walk per ONU per jendela segar, ditegakkan backend ---

def test_coalescing_window_and_per_onu():
    svc._sample_cache.clear()
    sample = OnuTrafficSample(serial_number="TEST0001", sampled_at="2026-12-03T00:00:00Z",
                              in_octets="1", out_octets="2", counter_bits=64,
                              in_counter_bits=64, out_counter_bits=64)
    svc._store(svc._sample_cache, 1, sample, now=100.0)
    assert svc._fresh(svc._sample_cache, 1, svc.MIN_INTERVAL_S, now=100.0 + svc.MIN_INTERVAL_S - 0.1) is sample
    assert svc._fresh(svc._sample_cache, 2, svc.MIN_INTERVAL_S, now=100.0) is None  # ONU lain tidak terkena
    assert svc._fresh(svc._sample_cache, 1, svc.MIN_INTERVAL_S, now=100.0 + svc.MIN_INTERVAL_S) is None  # tepat di batas: walk baru
    assert svc.MIN_INTERVAL_S == 3.0


def test_coalescing_cache_is_bounded():
    svc._sample_cache.clear()
    sample = OnuTrafficSample(serial_number="TEST0001", sampled_at="2026-12-03T00:00:00Z",
                              in_octets="1", out_octets="2", counter_bits=64,
                              in_counter_bits=64, out_counter_bits=64)
    for i in range(svc._MAX_TRACKED + 50):
        svc._store(svc._sample_cache, i, sample, now=float(i))
    assert len(svc._sample_cache) <= svc._MAX_TRACKED
    svc._sample_cache.clear()


async def test_second_read_within_window_reuses_sample_without_new_walk(monkeypatch):
    walks = {"n": 0}
    rows = _rows(up=Counter64(1), down=Counter64(2))

    async def counting_walk(self, base_oid: str, stop_oid=None):
        walks["n"] += 1
        return rows.get(base_oid, [])

    db = _patch(monkeypatch, row=_row(), rows=rows)
    monkeypatch.setattr("app.drivers.transport.snmp.SnmpTransport.bulkwalk", counting_walk)
    first = await svc.read_sample(db, "TEST0001", user=_test_user())
    second = await svc.read_sample(db, "TEST0001", user=_test_user())
    # Operator kedua di jendela yang sama menerima sampel yang sama
    # (sampled_at jujur), bukan 429 dan bukan walk kedua ke OLT.
    assert second is first
    assert walks["n"] == 3  # satu set walk (rx+tx+serial posisi), bukan dua set


async def test_negative_or_oversized_counter_is_honest_error(monkeypatch):
    db = _patch(monkeypatch, row=_row(), rows=_rows(up=Counter64(-5), down=Counter64(2)))
    with pytest.raises(DriverError):
        await svc.read_sample(db, "TEST0001", user=_test_user())
    db = _patch(monkeypatch, row=_row(), rows=_rows(up=Counter32(2 ** 32), down=Counter64(2)))
    with pytest.raises(DriverError):
        await svc.read_sample(db, "TEST0001", user=_test_user())


# --- endpoint terdaftar + no-store (tanpa menyentuh onus.py) ---

def test_endpoint_registered_with_no_store():
    """Diuji di level router module, not `app.main`: file `onus.py` dipegang track lain,
    import app.main bisa gagal karena pekerjaan mereka yang belum selesai, dan itu bukan
    kegagalan track ini. Registrasi di main.py tetap satu baris (lihat `main.py`)."""
    import inspect

    from fastapi.routing import APIRoute

    from app.routers import onu_traffic as router_mod

    paths = {r.path for r in router_mod.router.routes if isinstance(r, APIRoute)}
    assert paths == {"/api/onus/{serial}/traffic",
                     "/api/onus/{serial}/traffic/history",
                     "/api/onus/{serial}/live",
                     "/api/onus/traffic/history/batch"}
    assert "no-store" in inspect.getsource(router_mod)
    main_src = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text()
    assert "onu_traffic" in main_src


# --- LIVE traffic saja (popup LIVE; hanya traffic sejak 2026-12-03) ---

def _live_rows(up, down):
    return _rows(up=up, down=down)


async def test_read_live_cold_start_returns_rate_immediately(monkeypatch):
    """Popup baru dibuka: counter dibaca dua kali berjarak pendek supaya
    respons pertama sudah membawa laju, not null menunggu polling kedua.
    Rx is not lagi dibaca jalur LIVE (only traffic)."""
    monkeypatch.setattr(svc, "LIVE_COLD_READ_GAP_S", 0.05)
    reads = {"n": 0}

    def rows_for(call: int):
        # Bacaan 1: down 8_000_000 up 2_000; bacaan 2: down +125_000, up +62_500.
        if call <= 2:
            return _rows(up=Counter64(2_000), down=Counter64(8_000_000))
        return _rows(up=Counter64(64_500), down=Counter64(8_125_000))

    async def fake_walk(_self, base_oid, stop_oid=None):
        # Walk serial posisi (putaran 103) tidak memajukan fase
        # counter: fase hanya dihitung dari walk rx/tx.
        if base_oid.startswith(svc.OID_ONU_SERIAL):
            return rows_for(1).get(base_oid, [])
        reads["n"] += 1
        return rows_for(reads["n"]).get(base_oid, [])

    db = _patch(monkeypatch, row=_row(), rows={})
    monkeypatch.setattr("app.drivers.transport.snmp.SnmpTransport.bulkwalk", fake_walk)
    sample = await svc.read_live(db, "TEST0001", user=_test_user())
    assert sample.rx_power_dbm is None
    assert sample.olt_rx_power_dbm is None
    assert sample.in_octets == "8125000"
    assert sample.out_octets == "64500"
    assert sample.download_bps is not None and sample.download_bps > 0
    assert sample.upload_bps is not None and sample.upload_bps > 0


async def test_read_live_computes_bps_from_previous(monkeypatch):
    db = _patch(monkeypatch, row=_row(), rows=_live_rows(Counter64(2_000), Counter64(8_000_000)))
    await svc.read_live(db, "TEST0001", user=_test_user())
    # Sampel kedua 2 detik kemudian: download +250_000 octet, upload +125_000.
    # Baseline berkunci identitas serial-posisi (putaran 90), bukan id baris.
    live_key = next(iter(svc._live_prev))
    prev_ts = svc._live_prev[live_key][0] - 2.0
    db2 = _patch(monkeypatch, row=_row(), rows=_live_rows(Counter64(127_000), Counter64(8_250_000)))
    svc._live_prev[live_key] = (prev_ts, 8_000_000, 2_000, 64, 64)
    sample = await svc.read_live(db2, "TEST0001", user=_test_user())
    # dt persis yang dipakai service terbaca dari cap yang
    # disimpannya sesudah hitungan (putaran 222 F): pita tetap
    # 990k-1000k sebelumnya menuntut jeda antar panggilan tes
    # di bawah 20 ms, sehingga suite penuh di bawah beban
    # gagal sesekali padahal rumusnya benar. Kesetaraan dengan
    # _bps atas dt tersimpan memaku rumus + arah field tanpa
    # bergantung jam dinding.
    dt = svc._live_prev[live_key][0] - prev_ts
    assert sample.download_bps == svc._bps(8_000_000, 8_250_000, 64, dt)
    assert sample.upload_bps == svc._bps(2_000, 127_000, 64, dt)
    assert sample.download_bps is not None and sample.download_bps > 900_000
    assert sample.upload_bps is not None and sample.upload_bps > 450_000


async def test_read_live_second_poll_within_window_reuses_sample(monkeypatch):
    db = _patch(monkeypatch, row=_row(), rows=_live_rows(Counter64(1), Counter64(2)))
    first = await svc.read_live(db, "TEST0001", user=_test_user())
    second = await svc.read_live(db, "TEST0001", user=_test_user())
    assert second is first  # koalesensi, bukan 429 di batas polling 2 detik


async def test_read_live_missing_counter_raises(monkeypatch):
    """Counter is not dilaporkan OLT: error jujur, not laju nol karangan."""
    db = _patch(monkeypatch, row=_row(), rows={})
    with pytest.raises(DriverError):
        await svc.read_live(db, "TEST0001", user=_test_user())
