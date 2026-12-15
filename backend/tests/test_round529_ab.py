"""Putaran 529 A/B: description master dikanonisasi saat dibaca.

Jalur tulis VLAN, speed profile, dan profil TR-069 sama-sama
mengkanonisasi description (spasi tepi dibuang, kosong menjadi
None, kontrol dan panjang di atas kolom 255 ditolak; profil
TR-069 mengizinkan newline/tab di dalam teks). Konstruktor
respons meneruskan nilai tersimpan apa adanya, jadi baris
warisan/suntingan manual ber-spasi tepi, spasi-saja, atau
berkontrol tampil sebagai nilai yang tidak pernah dihasilkan
jalur tulis: form yang menyimpannya kembali ditolak 422
(kontrol) atau memicu perubahan palsu (strip). Pola yang sama
dengan note master network putaran 514 dan teks opsional
zone/splitter putaran 508.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

from app.services import speed_profile_service, tr069_service, vlan_service


def _vlan(description):
    return SimpleNamespace(
        id=1, olt_id=None, vlan_id=100, name="Internet",
        type="internet", description=description, gemport=None,
        tag_action="tag", user_vlan=None, uplink_ports=None,
        is_active=True)


def _speed(description):
    return SimpleNamespace(
        id=1, name="HFA_Lite", direction="download", speed_kbps=10240,
        olt_id=None, vlan_db_id=None, device_profile_id=None,
        description=description, is_active=True)


def _tr069(description):
    now = datetime.now(UTC)
    return SimpleNamespace(
        id=1, name="Default", acs_url="http://acs.example:7547",
        username=None, password_enc=None, periodic_inform_interval=300,
        mgmt_vlan=100, mgmt_priority=2, vlan_mode="management",
        is_default=True, is_active=True, description=description,
        created_at=now, updated_at=now)


def test_vlan_description_kanonis_saat_dibaca():
    out = vlan_service._vlan_out
    assert out(_vlan("  Paket rumahan  "), set())["description"] == \
        "Paket rumahan"
    assert out(_vlan("   "), set())["description"] is None
    assert out(_vlan("baris\nbaru"), set())["description"] is None
    assert out(_vlan("x" * 256), set())["description"] is None
    assert out(_vlan("Sah"), set())["description"] == "Sah"
    assert out(_vlan(None), set())["description"] is None


def test_speed_profile_description_kanonis_saat_dibaca():
    row = speed_profile_service._row
    assert row(_speed("  10 Mbps  "), None, None, None, 0).description == \
        "10 Mbps"
    assert row(_speed("   "), None, None, None, 0).description is None
    assert row(_speed("a\x01b"), None, None, None, 0).description is None
    assert row(_speed("x" * 256), None, None, None, 0).description is None
    assert row(_speed("Sah"), None, None, None, 0).description == "Sah"
    assert row(_speed(None), None, None, None, 0).description is None


def test_tr069_description_kanonis_saat_dibaca():
    out = tr069_service._profile_out
    assert out(_tr069("  Profil utama  "))["description"] == "Profil utama"
    assert out(_tr069("   "))["description"] is None
    assert out(_tr069("a\x01b"))["description"] is None
    assert out(_tr069("x" * 256))["description"] is None
    # Newline/tab di dalam teks sah pada domain tulis profil TR-069.
    assert out(_tr069("baris satu\nbaris dua"))["description"] == \
        "baris satu\nbaris dua"
    assert out(_tr069(None))["description"] is None
