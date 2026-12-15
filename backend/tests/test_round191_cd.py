"""Putaran 191 rotasi C (job/worker) dan D (integrasi device).

C191-1: gerbang payload enqueue only menolak kunci non-teks pada
tingkat atas. Kunci non-teks bersarang ({"fields": {1: "x"}})
lolos json.dumps (kunci int diubah diam-diam menjadi string) lalu
tersimpan JSONB sebagai string, sehingga handler yang mencari
kunci aslinya is not pernah menemukannya — persis alasan penolakan
tingkat atas putaran 134 yang tertinggal di kedalaman berikutnya.

D191-1: katalog profil SNMP (_snmp_profile_catalog) menimpa
klaim duplikat per indeks profil dengan klaim terakhir: dua baris
berindeks sama bernama berbeda membuat referensi profil ONU
teresolusi ke nama terakhir menang diam-diam, dan dua kbps
berbeda for indeks yang sama membuat master profil berkecepatan
karangan dari salah satu klaim. Pola duplikat bertentangan parser
lain (putaran 68/80/83): klaim bertentangan adalah unreadable.

D191-2: sensor nama rahasia terstruktur dan petunjuk scrub
housekeeping tertinggal dari redaksi teks: "authorization",
"bearer", dan "cookie" dikenali redaksi teks (putaran 149/188)
tetapi is not oleh _is_secret_name, sehingga Value berkunci itu
lolos ke JobOut non-manager; dan payload berkunci "credential",
"authorization", "bearer", "cookie", "pwd", or "otp" saja tidak
memuat satu pun SECRET_HINTS sehingga scrub permanen housekeeping
tidak pernah memprosesnya dan rahasianya bertahan di DB sampai
purge 180 hari.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import ValidationAppError
from app.drivers.zte_c320 import (
    OID_TCONT_PROFILE_MAX_KBPS,
    OID_TCONT_PROFILE_NAME,
    ZteC320Driver,
)
from app.services.housekeeping_service import SECRET_HINTS
from app.services.job_service import (
    _is_secret_name,
    _validate_enqueue,
    scrub_payload_secrets,
)


# --- C191-1 kunci payload non-teks bersarang ditolak -----------------------


@pytest.mark.parametrize("payload", [
    {"fields": {1: "x"}},
    {"items": [{"path": "a", 2: "x"}]},
    {"a": {"b": {"c": {True: "x"}}}},
])
def test_validate_enqueue_kunci_bersarang_bukan_teks_ditolak(payload):
    with pytest.raises(ValidationAppError):
        _validate_enqueue("set_state", 1, 100, 3, payload)


def test_validate_enqueue_kunci_bersarang_teks_lolos():
    assert _validate_enqueue(
        "set_state", 1, 100, 3,
        {"fields": {"mode": "routing"}, "items": [{"path": "a", "value": 1}]},
    ) == 3


# --- D191-1 konflik katalog profil SNMP tidak terbaca ----------------------


def _catalog_driver(name_rows, kbps_rows):
    driver = ZteC320Driver.__new__(ZteC320Driver)

    async def fake_walk(oid):
        return name_rows if oid == OID_TCONT_PROFILE_NAME else kbps_rows

    driver._snmp = SimpleNamespace(bulkwalk=fake_walk)
    return driver


@pytest.mark.asyncio
async def test_katalog_nama_berkonflik_tidak_teresolusi():
    driver = _catalog_driver(
        [(f"{OID_TCONT_PROFILE_NAME}.5", "PAKET20_UP"),
         (f"{OID_TCONT_PROFILE_NAME}.5", "PAKET50_UP"),
         (f"{OID_TCONT_PROFILE_NAME}.7", "PAKET10_UP")],
        [(f"{OID_TCONT_PROFILE_MAX_KBPS}.5", 20000),
         (f"{OID_TCONT_PROFILE_MAX_KBPS}.7", 10000)],
    )
    names, profiles, _invalid_rows = await driver._snmp_profile_catalog(
        OID_TCONT_PROFILE_NAME, OID_TCONT_PROFILE_MAX_KBPS, "upload")
    # Indeks 5 berkonflik: tidak terbaca, bukan nama terakhir menang.
    assert "5" not in names
    assert names == {"7": "PAKET10_UP"}
    assert [p.name for p in profiles] == ["PAKET10_UP"]


@pytest.mark.asyncio
async def test_katalog_kbps_berkonflik_tidak_terbaca():
    driver = _catalog_driver(
        [(f"{OID_TCONT_PROFILE_NAME}.5", "PAKET20_UP")],
        [(f"{OID_TCONT_PROFILE_MAX_KBPS}.5", 20000),
         (f"{OID_TCONT_PROFILE_MAX_KBPS}.5", 50000)],
    )
    names, profiles, _invalid_rows = await driver._snmp_profile_catalog(
        OID_TCONT_PROFILE_NAME, OID_TCONT_PROFILE_MAX_KBPS, "upload")
    assert names == {"5": "PAKET20_UP"}
    # Nama sah, kapasitas berkonflik: kbps tidak terbaca (None),
    # bukan salah satu klaim karangan.
    assert profiles[0].kbps is None


@pytest.mark.asyncio
async def test_katalog_duplikat_identik_tetap_satu_nilai():
    driver = _catalog_driver(
        [(f"{OID_TCONT_PROFILE_NAME}.5", "PAKET20_UP"),
         (f"{OID_TCONT_PROFILE_NAME}.5", "PAKET20_UP")],
        [(f"{OID_TCONT_PROFILE_MAX_KBPS}.5", 20000),
         (f"{OID_TCONT_PROFILE_MAX_KBPS}.5", 20000)],
    )
    names, profiles, _invalid_rows = await driver._snmp_profile_catalog(
        OID_TCONT_PROFILE_NAME, OID_TCONT_PROFILE_MAX_KBPS, "upload")
    assert names == {"5": "PAKET20_UP"}
    assert profiles[0].kbps == 20000


# --- D191-2 sensor terstruktur + petunjuk scrub lengkap --------------------


@pytest.mark.parametrize("name", [
    "authorization", "Authorization", "bearer", "cookie", "set_cookie",
    "X-Authorization",
])
def test_nama_rahasia_teks_juga_rahasia_terstruktur(name):
    assert _is_secret_name(name)


def test_scrub_payload_nilai_authorization_dikosongkan():
    payload = {"headers": {"authorization": "Bearer abc", "cookie": "s=1"},
               "mode": "routing"}
    scrubbed = scrub_payload_secrets(payload)
    assert scrubbed["headers"]["authorization"] is None
    assert scrubbed["headers"]["cookie"] is None
    assert scrubbed["mode"] == "routing"


@pytest.mark.parametrize("key", [
    "credential", "authorization", "bearer", "cookie", "pwd", "otp",
])
def test_petunjuk_scrub_menutupi_kunci_rahasia(key):
    # Saringan teks housekeeping adalah penyempit: payload yang
    # hanya memuat kunci ini wajib lolos saringan supaya scrub
    # permanen memprosesnya.
    assert any(hint in key for hint in SECRET_HINTS)
