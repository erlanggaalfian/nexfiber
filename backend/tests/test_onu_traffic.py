"""Unit test LIVE traffic per-ONU (SNMP read-only). TIDAK menyentuh OLT/ONU nyata:
`SnmpTransport.bulkwalk` diganti fungsi palsu, nilai counter dari fixture di file ini.

Yang dipaku di sini:
- arah field (in = download ke ONU, out = upload dari ONU) tidak boleh tertukar;
- octet dikirim sebagai string desimal, termasuk nilai > 2**53 (BigInt frontend);
- counter_bits ikut tipe SNMP nyata (Counter32 vs Counter64);
- error OLT TIDAK pernah jadi angka 0;
- koalesensi 1 set walk per ONU per jendela segar ditegakkan di backend;
- ONU di luar scope -> 404 (lewat scope_olt_ids), bukan kebocoran data Admin lain.
"""

from pathlib import Path

import pytest

from app.core.exceptions import DriverError, NotFoundError
from app.drivers.zte_c320 import decode_optical_ifindex
from app.models.user import User
from app.schemas.onu_traffic import OnuTrafficSample
from app.services import onu_traffic_service as svc

RX = svc.OID_OLT_RX_OCTETS   # OLT terima dari ONU = upload pelanggan
TX = svc.OID_OLT_TX_OCTETS   # OLT kirim ke ONU   = download pelanggan
IFINDEX = svc.encode_perf_ifindex(1, 6)  # PON 1/6
ONU_INDEX = 11


class Counter64(int):
    """Berperan sebagai tipe pysnmp Counter64: deteksi lebar counter lewat nama kelas."""


class Counter32(int):
    pass


def _fake_walk(rows: dict[str, list[tuple[str, object]]]):
    async def walk(self, base_oid: str, stop_oid=None):  # noqa: ANN001
        return rows.get(base_oid, [])

    return walk


def _rows(up: object, down: object, onu_index: int = ONU_INDEX) -> dict:
    return {
        f"{RX}.{IFINDEX}": [(f"{RX}.{IFINDEX}.{onu_index}", up)],
        f"{TX}.{IFINDEX}": [(f"{TX}.{IFINDEX}.{onu_index}", down)],
    }


# --- index encoder: harus kebalikan persis decoder yang sudah ada di driver ---

@pytest.mark.parametrize(("slot", "port"), [(1, 1), (1, 6), (2, 4), (3, 16), (15, 8)])
def test_encode_perf_ifindex_roundtrips_driver_decoder(slot, port):
    assert decode_optical_ifindex(svc.encode_perf_ifindex(slot, port)) == (slot, port)


def test_encode_perf_ifindex_matches_known_value():
    """PON 1/6/1 = 285279745 (nilai nyata yang tercatat di zte_c320.decode_optical_ifindex)."""
    assert svc.encode_perf_ifindex(6, 1) == 285279745
    assert svc.encode_perf_ifindex(2, 4) == 285278724  # dokumen MIB ZTE: 0x11010204


# --- counter_bits ---

def test_counter_bits_from_snmp_type():
    assert svc.counter_bits(Counter64(5)) == 64
    assert svc.counter_bits(Counter32(5)) == 32
    assert svc.counter_bits(Counter32(0)) == 32  # counter kecil tetap 32, tidak ditebak


# --- pembacaan sample lewat service (DB + SNMP dipalsukan) ---

def _test_user(role: str = "admin") -> User:
    """User asli (belum disimpan) supaya rbac.scope_olt_ids benar-benar dijalankan."""
    u = User(username="t_traffic", full_name="t", password_hash="x", role=role)
    u.id = 7
    return u


class _FakeOnu:
    def __init__(self, serial="TEST0001", onu_index=ONU_INDEX, olt_id=1, onu_id=42):
        self.id = onu_id
        self.serial_number = serial
        self.onu_index = onu_index
        self.olt_id = olt_id


class _FakeOlt:
    host = "192.0.2.10"
    snmp_community_enc = b"enc"
    snmp_port = 161
    deleted_at = None
    id = 1


class _FakeDb:
    """Cukup untuk service: `db.get(Olt, id)` saja.

    commit ada sejak putaran 38 (E-02): service mengakhiri transaksi
    resolusi sebelum SNMP, fake memodelkan kontrak sesi itu."""

    def __init__(self, olt=None):
        self._olt = olt
        self.commits = 0

    async def get(self, _model, _pk):
        return self._olt

    async def commit(self):
        self.commits += 1


def _patch(monkeypatch, *, row, rows=None, olt=_FakeOlt()):
    async def get_traffic_target(_db, _serial, _scope):
        if row is None:
            return None
        onu, _name, slot, port = row
        return (onu.id, onu.serial_number, onu.onu_index, onu.olt_id,
                slot, port, olt.host, olt.snmp_port, olt.snmp_community_enc,
                getattr(olt, "is_active", True), olt.deleted_at,
                getattr(olt, "snmp_version", "2c"))

    monkeypatch.setattr("app.repositories.onu_repo.get_traffic_target",
                        get_traffic_target)
    monkeypatch.setattr(svc, "decrypt_credential", lambda _b, _label=None: "public")
    monkeypatch.setattr(
        "app.drivers.transport.snmp.SnmpTransport.bulkwalk", _fake_walk(rows or {})
    )
    # GET daun (putaran 20) menjawab None di fake ini supaya jalur
    # bulkwalk yang dipaku tes-tes ini tetap yang berjalan.
    async def _get_none(_self, _oid):
        return None

    monkeypatch.setattr("app.drivers.transport.snmp.SnmpTransport.get", _get_none)
    svc._sample_cache.clear()
    svc._sample_locks.clear()
    svc._live_cache.clear()
    svc._live_locks.clear()
    svc._live_prev.clear()
    svc._leaf_unsupported.clear()
    return _FakeDb(olt)


def _row(onu=None, slot=1, port=6):
    return (onu or _FakeOnu(), "OLT8", slot, port)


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
    """Wrap terjadi pada counter tersempit; ambil yang paling kecil supaya frontend aman."""
    db = _patch(monkeypatch, row=_row(), rows=_rows(up=Counter32(10), down=Counter64(20)))
    assert (await svc.read_sample(db, "TEST0001", user=_test_user())).counter_bits == 32


# --- error: tidak ada angka nol palsu ---

async def test_missing_onu_row_raises_not_zero(monkeypatch):
    """ONU tidak ada di tabel performance -> error, BUKAN in/out = 0."""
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


async def test_onu_without_index_not_found(monkeypatch):
    db = _patch(monkeypatch, row=_row(_FakeOnu(onu_index=None)))
    with pytest.raises(NotFoundError):
        await svc.read_sample(db, "TEST0001", user=_test_user())


# --- scope: ONU di luar scope OLT -> 404 ---

async def test_out_of_scope_onu_is_not_found(monkeypatch):
    """Repo mengembalikan None karena query sudah di-scope; service wajib 404, bukan 403/200."""
    db = _patch(monkeypatch, row=None)
    with pytest.raises(NotFoundError) as exc:
        await svc.read_sample(db, "OTHER-ADMIN-ONU", user=_test_user())
    assert exc.value.status_code == 404


async def test_service_uses_scope_olt_ids(monkeypatch):
    """Scope benar-benar diteruskan ke repo (bukan None diam-diam untuk role non-superadmin)."""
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
    assert walks["n"] == 2  # satu set walk (rx+tx), bukan dua set


async def test_negative_or_oversized_counter_is_honest_error(monkeypatch):
    db = _patch(monkeypatch, row=_row(), rows=_rows(up=Counter64(-5), down=Counter64(2)))
    with pytest.raises(DriverError):
        await svc.read_sample(db, "TEST0001", user=_test_user())
    db = _patch(monkeypatch, row=_row(), rows=_rows(up=Counter32(2 ** 32), down=Counter64(2)))
    with pytest.raises(DriverError):
        await svc.read_sample(db, "TEST0001", user=_test_user())


# --- endpoint terdaftar + no-store (tanpa menyentuh onus.py) ---

def test_endpoint_registered_with_no_store():
    """Diuji di level router module, bukan `app.main`: file `onus.py` dipegang track lain,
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


# --- LIVE trafik saja (popup LIVE; hanya trafik sejak 2026-12-03) ---

def _live_rows(up, down):
    return _rows(up=up, down=down)


async def test_read_live_cold_start_returns_rate_immediately(monkeypatch):
    """Popup baru dibuka: counter dibaca dua kali berjarak pendek supaya
    respons pertama sudah membawa laju, bukan null menunggu polling kedua.
    Rx tidak lagi dibaca jalur LIVE (hanya trafik)."""
    monkeypatch.setattr(svc, "LIVE_COLD_READ_GAP_S", 0.05)
    reads = {"n": 0}

    def rows_for(call: int):
        # Bacaan 1: down 8_000_000 up 2_000; bacaan 2: down +125_000, up +62_500.
        if call <= 2:
            return _rows(up=Counter64(2_000), down=Counter64(8_000_000))
        return _rows(up=Counter64(64_500), down=Counter64(8_125_000))

    async def fake_walk(_self, base_oid, stop_oid=None):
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
    prev_ts = svc._live_prev[42][0] - 2.0
    db2 = _patch(monkeypatch, row=_row(), rows=_live_rows(Counter64(127_000), Counter64(8_250_000)))
    svc._live_prev[42] = (prev_ts, 8_000_000, 2_000, 64, 64)
    sample = await svc.read_live(db2, "TEST0001", user=_test_user())
    assert sample.download_bps is not None and 990_000 < sample.download_bps <= 1_000_000
    assert sample.upload_bps is not None and 495_000 < sample.upload_bps <= 500_000


async def test_read_live_second_poll_within_window_reuses_sample(monkeypatch):
    db = _patch(monkeypatch, row=_row(), rows=_live_rows(Counter64(1), Counter64(2)))
    first = await svc.read_live(db, "TEST0001", user=_test_user())
    second = await svc.read_live(db, "TEST0001", user=_test_user())
    assert second is first  # koalesensi, bukan 429 di batas polling 2 detik


async def test_read_live_missing_counter_raises(monkeypatch):
    """Counter tidak dilaporkan OLT: error jujur, bukan laju nol karangan."""
    db = _patch(monkeypatch, row=_row(), rows={})
    with pytest.raises(DriverError):
        await svc.read_live(db, "TEST0001", user=_test_user())
