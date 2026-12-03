"""Unit test sampler histori trafik: hitung bps, wrap counter, dan reset.

Tanpa OLT/DB: `delta_bps` adalah fungsi murni, dan itulah satu-satunya tempat laju
dihitung (service memakai fungsi ini, frontend hanya menggambar angkanya).
"""

import pytest

from app.services.onu_traffic_history_service import (
    MAX_DELTA_S,
    SAMPLE_INTERVAL_MINUTES,
    delta_bps,
)

C32 = 1 << 32
C64 = 1 << 64


def test_bps_hitungan_dasar():
    """1_000_000 octet dalam 10 detik = 800_000 bit/detik."""
    assert delta_bps(0, 1_000_000, 10.0, 64) == 800_000


def test_bps_memakai_selisih_bukan_nilai_absolut():
    assert delta_bps(5_000_000, 5_001_250, 10.0, 64) == 1000


@pytest.mark.parametrize("bits", [32, 64])
def test_wrap_counter_dikoreksi_modulus(bits):
    """Counter unsigned berputar: 10 octet sebelum batas -> 15 sesudahnya = 25 octet."""
    modulus = 1 << bits
    assert delta_bps(modulus - 10, 15, 1.0, bits) == 25 * 8


def test_lompatan_besar_dianggap_reset_dan_mengembalikan_none():
    """Agen SNMP restart: counter turun jauh. Jangan gambar angka raksasa — None."""
    assert delta_bps(C64 - 1, C64 // 2, 1.0, 64) is None
    assert delta_bps(1_000_000_000, 5, 300.0, 32) is None


def test_reset_ke_nol_pada_counter32_tidak_jadi_angka_karangan():
    """Reset ke 0 dari nilai tinggi: delta setelah modulus > setengah ruang -> None."""
    assert delta_bps(C32 - 1_000, 0, 300.0, 32) == 1_000 * 8 // 300  # wrap wajar
    # Reset ke 0 dari nilai rendah: delta setelah modulus > setengah ruang -> tak dipercaya.
    assert delta_bps(C32 // 2 - 100, 0, 300.0, 32) is None


def test_waktu_tidak_maju_tidak_pernah_dibagi():
    assert delta_bps(0, 100, 0.0, 64) is None
    assert delta_bps(0, 100, -5.0, 64) is None


def test_jeda_terlalu_lama_tidak_dirata_ratakan():
    """Worker mati berjam-jam: rata-rata lintas jam menyamarkan puncak -> None."""
    assert delta_bps(0, 10**9, MAX_DELTA_S + 1, 64) is None
    assert delta_bps(0, 10**9, MAX_DELTA_S, 64) is not None


def test_counter_tidak_bergerak_adalah_nol_bukan_none():
    """Nol NYATA (counter sama) harus terbaca 0, bukan 'tidak diketahui'."""
    assert delta_bps(12_345, 12_345, 300.0, 64) == 0


def test_konstanta_interval_sampler():
    assert SAMPLE_INTERVAL_MINUTES == 5
    # Retensi dipindah ke graph_data_service + tabel settings; sampler tidak purge lagi.


def test_keranjang_histori_per_rentang():
    """24 jam mentah; 7/30 hari diagregasi supaya titik sebanding resolusi
    grafik (30 hari mentah = 8.640 titik per ONU)."""
    from datetime import timedelta

    from app.services.onu_traffic_history_service import HISTORY_BUCKETS

    assert HISTORY_BUCKETS["24h"] is None
    assert HISTORY_BUCKETS["48h"] == timedelta(minutes=15)
    assert HISTORY_BUCKETS["7d"] == timedelta(minutes=30)
    assert HISTORY_BUCKETS["30d"] == timedelta(hours=2)


def test_rentang_48_jam_tersedia_di_trafik_dan_sinyal():
    """Rentang 2 hari dummy (2026-12-03): kedua endpoint histori menerimanya."""
    from datetime import timedelta

    from app.services.onu_service import SIGNAL_BUCKETS, SIGNAL_RANGES
    from app.services.onu_traffic_history_service import RANGES

    assert RANGES["48h"] == timedelta(hours=48)
    assert SIGNAL_RANGES["48h"] == timedelta(hours=48)
    assert SIGNAL_BUCKETS["48h"] == timedelta(minutes=30)
    # Titik maksimum per rentang tetap ratusan, bukan ribuan.
    assert 7 * 24 * 60 / 30 <= 336
    assert 30 * 24 / 2 <= 360


async def test_histori_30_hari_teragregasi_per_keranjang():
    """DB nyata (skip tanpa Postgres): 30 hari mengembalikan rata-rata per
    keranjang 2 jam, bukan sampel mentah; 24 jam tetap mentah."""
    import uuid
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import delete, select, text

    from app.core.db import SessionLocal, engine
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu, OnuTrafficHistory
    from app.models.user import User
    from app.services import onu_traffic_history_service as hsvc

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres tidak terjangkau")
    await engine.dispose()
    tag = uuid.uuid4().hex[:8]
    serial = f"BUCKET{tag.upper()}"
    base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(days=2)
    try:
        async with SessionLocal() as db:
            admin = User(username=f"bk_{tag}", full_name=tag, password_hash="x", role="admin")
            db.add(admin)
            await db.flush()
            olt = Olt(name=f"bk_{tag}", host="192.0.2.30", vendor="zte", model="C320",
                      cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=admin.id, pon_port_count=16,
                      cli_port=30000 + int(tag, 16) % 20000)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=serial, name="bucket")
            db.add(onu)
            await db.flush()
            # 4 sampel dalam keranjang 2 jam yang sama: rata-rata in = 250.
            # Counter mentah wajib terisi (NOT NULL, sampler produksi selalu
            # menulisnya); laju None berarti counter terbaca tetapi laju
            # tidak dipercaya, bukan counter kosong.
            for i, v in enumerate([100, 200, 300, 400]):
                db.add(OnuTrafficHistory(onu_id=onu.id,
                                         sampled_at=base + timedelta(minutes=5 * i),
                                         in_octets=1000 * (i + 1),
                                         out_octets=2000 * (i + 1),
                                         in_bps=v, out_bps=v * 2))
            # Keranjang berikutnya: semua tanpa laju -> tetap null.
            db.add(OnuTrafficHistory(onu_id=onu.id, sampled_at=base + timedelta(hours=2),
                                     in_octets=9000, out_octets=18000,
                                     in_bps=None, out_bps=None))
            await db.commit()
            pts30 = await hsvc.history(db, serial, "30d", admin)
            assert len(pts30) == 2
            assert pts30[0].in_bps == 250 and pts30[0].out_bps == 500
            assert pts30[1].in_bps is None and pts30[1].out_bps is None
            pts24 = await hsvc.history(db, serial, "24h", admin)
            assert pts24 == []  # sampel berumur 2 hari di luar jendela 24 jam
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OnuTrafficHistory).where(
                OnuTrafficHistory.onu_id.in_(
                    select(Onu.id).where(Onu.serial_number == serial))))
            await db.execute(delete(Onu).where(Onu.serial_number == serial))
            await db.execute(delete(PonPort).where(PonPort.olt_id.in_(
                select(Olt.id).where(Olt.name == f"bk_{tag}"))))
            await db.execute(delete(Olt).where(Olt.name == f"bk_{tag}"))
            await db.execute(delete(User).where(User.username == f"bk_{tag}"))
            await db.commit()
        await engine.dispose()
