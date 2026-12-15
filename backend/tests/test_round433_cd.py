"""Putaran 433 C/D: profil device senama beda huruf besar/kecil.

Identitas nama profil di aplikasi tidak peka huruf: indeks unik
master lower(name), merge_profiles membandingkan lower(), dan
peta profil device onu_service memakai upper(). Tetapi
_dedupe_profiles mengunci (name, direction) apa adanya, jadi dua
klaim device "PAKET20_UP" 20000 dan "paket20_up" 10000 lolos
sebagai dua profil dan konsumen memilih salah satu diam-diam
(merge_profiles mengambil yang pertama, peta upper() mengambil
yang terakhir) — master/penanda ter-push bisa memakai kbps dari
klaim yang salah. Klaim senama tak peka huruf dengan kbps
bertentangan harus tidak terbaca (kbps None), pola konflik
persis-sama putaran 71; kbps sama adalah satu profil sah.
"""

from app.drivers.types import TrafficProfile
from app.drivers.zte_c320 import _dedupe_profiles


def test_dedupe_profiles_beda_huruf_kbps_bertentangan_tidak_terbaca():
    out = _dedupe_profiles([
        TrafficProfile("PAKET20_UP", "upload", 20000),
        TrafficProfile("paket20_up", "upload", 10000),
    ])
    assert len(out) == 1
    assert out[0].direction == "upload"
    assert out[0].kbps is None


def test_dedupe_profiles_beda_huruf_kbps_sama_satu_profil():
    out = _dedupe_profiles([
        TrafficProfile("PAKET20_UP", "upload", 20000),
        TrafficProfile("paket20_up", "upload", 20000),
    ])
    assert out == [TrafficProfile("PAKET20_UP", "upload", 20000)]


def test_dedupe_profiles_beda_huruf_arah_beda_tetap_dua():
    out = _dedupe_profiles([
        TrafficProfile("PAKET20_UP", "upload", 20000),
        TrafficProfile("paket20_up", "download", 10000),
    ])
    assert out == [
        TrafficProfile("PAKET20_UP", "upload", 20000),
        TrafficProfile("paket20_up", "download", 10000),
    ]
