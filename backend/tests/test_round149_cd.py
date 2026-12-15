"""Putaran 149 area C/D: cacat kebenaran/keandalan berikutnya.

D149-1: redact_secrets membocorkan Value rahasia on bentuk
berawalan ganda ("community encrypt 7 <hash>": awalan satu token
mengonsumsi "encrypt" lalu meredaksi "7", hash sesudahnya lolos),
bentuk berukuran kunci ("priv aes 128 <kunci>": "128" teredaksi
sebagai nilai), kata kunci menempel beralgoritme ("authkey md5
<nilai>"), bentuk repr Python berkutip tunggal ("'password':
'x'"), bentuk PSK berpemisah ("PSK: <nilai>", "psk=<nilai>"),
dan skema Bearer. redact_secrets adalah satu definisi redaksi
teks for raw_command/raw_output DriverResult, log aktivitas,
error_message job, dan jalur baca redact_job, jadi kebocoran di
sini menyebar ke semua permukaan itu.

D149-2: _parse_vlan_summary meng-clamp rentang korup sebelum
ekspansi, sehingga token rusak "1-99999999" mengarang VLAN
1..4094 seluruhnya. Hasil parser masuk OltInventory.vlan_ids
dan adopsi membuat baris master Vlan for tiap vid: satu baris
keluaran rusak membuat ribuan master VLAN palsu. Pembanding
kejujuran di codebase (onu_report._vlan_list_cell) menolak
rentang di luar 1..4094 sebagai unreadable, not mengarang.

C149-1: _device_write_finished_after only melihat job dan log
aksi baris OLT sendiri. Dua baris OLT bisa menunjuk device
fisik yang sama (host+port sama, pola device_key yang sudah
dipakai probe penundaan dan penolakan sesi worker). Tulis
device lewat baris saudara yang selesai after pra-baca
tidak terdeteksi, sehingga cermin provisioning dari snapshot
pra-tulis memundurkan tautan profil/VLAN DB ke Value pra-tulis:
persis cacat yang fungsi ini ada for mencegah (putaran 110),
only lingkupnya tertinggal satu baris.
"""

import pytest

from app.drivers.errors import redact_secrets
from app.drivers.zte_c320 import _parse_vlan_summary


# --- D149-1: redaksi teks tidak boleh membocorkan nilai rahasia -----------

@pytest.mark.parametrize("text,secret", [
    # Awalan ganda: "encrypt" + tipe enkripsi sebelum hash.
    ("snmp-server community encrypt 7 0822455D0A16", "0822455D0A16"),
    ("password encrypt 7 0822455D0A16", "0822455D0A16"),
    ("key encrypt aes abc12345", "abc12345"),
    # Ukuran kunci sesudah algoritme bukan nilai rahasianya.
    ("snmp-server user u g v3 auth md5 abc123 priv aes 128 xyz789",
     "xyz789"),
    ("snmp-server user u g v3 auth sha abc123 priv aes 256 xyz789",
     "abc123"),
    # Kata kunci menempel beralgoritme.
    ("authkey md5 abc123", "abc123"),
    ("privkey aes 128 xyz789", "xyz789"),
    # Repr Python berkutip tunggal dan JSON ter-escape.
    ("'password': 'rahasia123'", "rahasia123"),
    (r'\"password\": \"frasa rahasia\"', "rahasia"),
    # PSK berpemisah adalah nilai rahasia langsung.
    ("PSK: abc12345", "abc12345"),
    ("psk=abc12345", "abc12345"),
    # Skema Bearer: token sesudahnya rahasia walau nilainya tidak
    # memuat kata "token".
    ("Authorization: Bearer abc123xyz", "abc123xyz"),
])
def test_redaksi_tidak_membocorkan_nilai(text, secret):
    assert secret not in redact_secrets(text)


@pytest.mark.parametrize("text", [
    "monkey business",
    "ping 8.8.8.8",
    # Putaran 233 D5: "password default" bukan lagi teks sah —
    # nilai persis "default" pada slot password adalah kata
    # sandi sungguhan yang mungkin (mis. PPPoE pelanggan);
    # pengecualian "default" kini hanya untuk kata kunci key.
    "key default",
])
def test_redaksi_tidak_menyensor_teks_sah(text):
    assert redact_secrets(text) == text


def test_redaksi_bentuk_lama_tetap_tertutup():
    # Bentuk produksi yang sudah aman sebelum putaran ini tidak
    # boleh terbuka oleh perbaikan awalan/PSK.
    assert "abc12345" not in redact_secrets(
        "wpa2-psk encrypt aes key abc12345")
    assert "abc123" not in redact_secrets(
        "username admin privilege 15 password 7 abc123")
    assert "public" not in redact_secrets("snmp-server community public")
    assert "rahasia" not in redact_secrets('password: "frasa rahasia"')


# --- D149-2: rentang VLAN korup tidak mengarang VLAN -----------------------

@pytest.mark.parametrize("line,expected", [
    ("1-99999999", []),
    ("0-100", []),
    ("4090-4096", []),
    ("5-3", []),
    ("10-12", [10, 11, 12]),
    # Putaran 289 D6: token terparse tetapi mustahil membatalkan
    # seluruh daftar (daftar parsial tidak mengaku lengkap),
    # bukan dilewati diam-diam seperti ekspektasi lama.
    ("10,20-22,1-99999", []),
    ("100", [100]),
    ("5000", []),
    ("1,15,19,68,100,3045", [1, 15, 19, 68, 100, 3045]),
])
def test_parse_vlan_summary_rentang_korup(line, expected):
    assert _parse_vlan_summary(line) == expected


# --- C149-1: probe tulis device melihat baris saudara seperangkat -----

@pytest.mark.asyncio
async def test_device_write_finished_after_lingkup_saudara():
    from datetime import UTC, datetime

    from sqlalchemy.dialects import postgresql

    from app.services import sync_service

    since = datetime(2026, 12, 6, tzinfo=UTC)
    statements = []

    class FakeDb:
        async def scalar(self, stmt):
            statements.append(
                str(stmt.compile(dialect=postgresql.dialect())))
            return None

    result = await sync_service._device_write_finished_after(
        FakeDb(), 3, since, host="192.0.2.10", cli_port=23,
        snmp_port=161)
    assert result is False
    assert len(statements) == 2
    # Kedua probe (job dan log aksi) wajib berlingkup device
    # fisik yang sama: subquery baris OLT sehost+seport, bukan
    # hanya olt_id sendiri.
    for sql in statements:
        assert "olts" in sql
        assert "host" in sql


@pytest.mark.asyncio
async def test_device_write_finished_after_bukti_tetap():
    from datetime import UTC, datetime

    from app.services import sync_service

    since = datetime(2026, 12, 6, tzinfo=UTC)

    class FakeDb:
        def __init__(self, results):
            self.results = list(results)

        async def scalar(self, _stmt):
            return self.results.pop(0)

    assert await sync_service._device_write_finished_after(
        FakeDb([5]), 3, since, host="192.0.2.10", cli_port=23,
        snmp_port=161) is True
    assert await sync_service._device_write_finished_after(
        FakeDb([None, 9]), 3, since, host="192.0.2.10",
        cli_port=23, snmp_port=161) is True
    # Sesi palsu tanpa scalar tetap menjawab False.
    assert await sync_service._device_write_finished_after(
        object(), 3, since, host="192.0.2.10", cli_port=23,
        snmp_port=161) is False
