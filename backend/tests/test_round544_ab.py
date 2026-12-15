"""Putaran 544 A/B: identitas profil TR-069 kanonis dan aman saat dibaca.

Jalur tulis profil men-strip name, menolak acs_url berkredensial
tertanam/query/fragment (URL tampil di respons, putaran 97), dan
membatasi username ke token ACS maks 100. _profile_out meneruskan
nilai tersimpan mentah, jadi baris warisan/suntingan manual bisa
membocorkan password tertanam di acs_url ke manager lewat daftar
profil dan detail ONU, serta menampilkan name/username tidak
kanonis yang ditolak 422 saat form menyimpannya kembali.
Description sudah dikanonisasi putaran 529; tiga field ini belum.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

from app.services import tr069_service


def _profile(**over):
    now = datetime.now(UTC)
    base = dict(
        id=1, name="Default", acs_url="http://acs.example:7547",
        username=None, password_enc=None, periodic_inform_interval=300,
        mgmt_vlan=100, mgmt_priority=2, vlan_mode="management",
        is_default=True, is_active=True, description=None,
        created_at=now, updated_at=now)
    base.update(over)
    return SimpleNamespace(**base)


def test_name_dan_username_kanonis_saat_dibaca():
    out = tr069_service._profile_out
    row = out(_profile(name="  Profil utama  ", username="  acsuser  "))
    assert row["name"] == "Profil utama"
    assert row["username"] == "acsuser"
    # Username opsional di luar domain token ACS menjadi None,
    # bukan tampil lalu ditolak 422 saat form disimpan kembali.
    assert out(_profile(username="   "))["username"] is None
    assert out(_profile(username="ada spasi"))["username"] is None
    assert out(_profile(username="a;b"))["username"] is None
    assert out(_profile(username="x" * 101))["username"] is None
    # Name wajib di luar domain tampil apa adanya (tidak dikarang).
    assert out(_profile(name="   "))["name"] == "   "
    assert out(_profile(name="a\x01b"))["name"] == "a\x01b"


def test_acs_url_tidak_membocorkan_kredensial_tertanam():
    out = tr069_service._profile_out
    row = out(_profile(
        acs_url="http://acsuser:rahasia@acs.example:7547/cwmp"))
    assert row["acs_url"] == "http://acs.example:7547/cwmp"
    assert "rahasia" not in row["acs_url"]
    # Query/fragment bisa memuat token: dibuang, origin+path sah tetap.
    row = out(_profile(
        acs_url="https://acs.example:7547/cwmp?token=rahasia#frag"))
    assert row["acs_url"] == "https://acs.example:7547/cwmp"
    # Skema bukan http/https berkredensial tidak diteruskan sama sekali.
    row = out(_profile(acs_url="ftp://acsuser:rahasia@acs.example/cwmp"))
    assert row["acs_url"] == ""
    assert "rahasia" not in row["acs_url"]


def test_acs_url_sah_dan_warisan_tanpa_rahasia_tetap_tampil():
    out = tr069_service._profile_out
    assert out(_profile(
        acs_url="  http://acs.example:7547/cwmp  "))["acs_url"] == \
        "http://acs.example:7547/cwmp"
    # IPv6 tetap berkurung sesudah userinfo dibuang.
    assert out(_profile(
        acs_url="http://u:p@[2001:db8::1]:7547/cwmp"))["acs_url"] == \
        "http://[2001:db8::1]:7547/cwmp"
    # Path berkarakter token terlarang dibuang, origin tetap tampil.
    assert out(_profile(
        acs_url='http://u:p@acs.example:7547/cwmp;param'))["acs_url"] == \
        "http://acs.example:7547"
    # Nilai warisan tanpa rahasia tampil apa adanya sesudah strip,
    # termasuk yang akan ditolak jalur tulis (baris tidak hilang).
    assert out(_profile(acs_url="acs.example:7547"))["acs_url"] == \
        "acs.example:7547"
