"""Putaran 358 E/F: memo fungsi murni berulang di jalur panas.

E358-1: is_secret_key_name dinilai per kunci pada setiap scrub
payload/result job (daftar job, tiap frame SSE, redaksi result
jalur tulis, scrub TR-069). Kunci yang sama (onu_id,
serial_number, path TR-069) dinilai ulang terus: terukur lokal
sekitar 3,2 us per kunci pendek bukan rahasia dan 9,8 us per
path TR-069 panjang, karena 38 substring _SECRET_KEY_PARTS
diperiksa lalu segmen path dinilai satu per satu. Hasilnya
fungsi murni dari nama, jadi di-memo terbatas (1024 entri,
nama > 256 karakter tidak disimpan supaya kunci korup raksasa
tidak menahan memori).

E358-2: clean_profile_name dipanggil dua kali per baris
Configured (download + upload, halaman sampai 200 baris) dan
berulang dalam perbandingan nama master, padahal nama profil
yang berbeda hanya segelintir. Terukur lokal sekitar
0,68-1,0 us per panggilan (dua regex sub + strip). Di-memo
terbatas yang sama (512 entri, nama > 128 karakter tidak
disimpan); ekspor CSV yang sudah memo per potong tidak berubah
hasilnya.
"""

from app.core import profile_name
from app.core.profile_name import clean_profile_name
from app.drivers import errors
from app.drivers.errors import is_secret_key_name


class _CountingParts:
    def __init__(self, items, counter):
        self._items = items
        self._counter = counter

    def __iter__(self):
        self._counter[0] += 1
        return iter(self._items)


def test_is_secret_key_name_kunci_sama_hanya_dinilai_sekali(monkeypatch):
    counter = [0]
    monkeypatch.setattr(
        errors, "_SECRET_KEY_PARTS",
        _CountingParts(errors._SECRET_KEY_PARTS, counter))
    # Nama unik putaran ini: belum pernah masuk memo proses ini.
    assert is_secret_key_name("onu_id_round358") is False
    assert counter[0] == 1
    for _ in range(10):
        assert is_secret_key_name("onu_id_round358") is False
    assert counter[0] == 1


def test_is_secret_key_name_hasil_tidak_berubah():
    for name in ("password", "pppoe_password", "wifi_key", "WEPKey",
                 "session_id", "sessionId", "otp_code", "user_pwd",
                 "securityname", "community", "apiToken", "pin",
                 "InternetGatewayDevice.LANDevice.1.WLANConfiguration"
                 ".1.PreSharedKey.1.KeyPassphrase"):
        assert is_secret_key_name(name) is True, name
    for name in ("onu_id", "serial_number", "monkey", "ping",
                 "hotspot", "session", "sessions", "ssid", "",
                 "InternetGatewayDevice.LANDevice.1.WLANConfiguration"
                 ".1.SSID"):
        assert is_secret_key_name(name) is False, name
    # Bukan teks: perilaku lama str(name or "") dipertahankan,
    # termasuk kunci list korup yang tidak hashable.
    assert is_secret_key_name(None) is False
    assert is_secret_key_name(0) is False
    assert is_secret_key_name(12345) is False
    assert is_secret_key_name(["password"]) is True
    # Nama panjang di atas batas memo tetap dinilai benar.
    assert is_secret_key_name("x" * 300 + "_password") is True
    assert is_secret_key_name("onu_" + "x" * 300) is False


def test_is_secret_key_name_memo_terbatas():
    info = errors._is_secret_key_name_cached.cache_info()
    assert info.maxsize == 1024


class _CountingPattern:
    def __init__(self, real, counter):
        self._real = real
        self._counter = counter

    def sub(self, repl, text):
        self._counter[0] += 1
        return self._real.sub(repl, text)


def test_clean_profile_name_nama_sama_hanya_dihitung_sekali(monkeypatch):
    counter = [0]
    for attr in ("_SMARTOLT", "_DOUBLE_SEP"):
        monkeypatch.setattr(
            profile_name, attr,
            _CountingPattern(getattr(profile_name, attr), counter))
    # Nama unik putaran ini: belum pernah masuk memo proses ini.
    assert clean_profile_name("Profil358-10Mbps") == "Profil358-10Mbps"
    first = counter[0]
    assert first > 0
    for _ in range(10):
        assert clean_profile_name("Profil358-10Mbps") == "Profil358-10Mbps"
    assert counter[0] == first


def test_clean_profile_name_hasil_tidak_berubah():
    assert clean_profile_name("SMARTOLT-5Mbps") == "5Mbps"
    assert clean_profile_name("5Mbps_SmartOLT") == "5Mbps"
    assert clean_profile_name("SmartOLT 10M") == "10M"
    assert clean_profile_name("SMARTOLT") == "SMARTOLT"
    assert clean_profile_name("KhanzaNet") == "KhanzaNet"
    assert clean_profile_name("A--B") == "A-B"
    assert clean_profile_name("  Padded  ") == "Padded"
    assert clean_profile_name("") == ""
    assert clean_profile_name(None) is None
    # Nama panjang di atas batas memo tetap dibersihkan benar.
    long_name = "SMARTOLT-" + "P" * 200
    assert clean_profile_name(long_name) == "P" * 200


def test_clean_profile_name_memo_terbatas():
    info = profile_name._clean_profile_name_cached.cache_info()
    assert info.maxsize == 512
