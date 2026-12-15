"""Putaran 460 backend A/B: connection_note JSONB dinilai domain tulisnya.

Jalur tulis OLT settings membatasi connection_note maks 255
karakter tanpa NUL (skema OltSettingsUpdate + gerbang service),
tetapi jalur baca _settings_out hanya menyaring isinstance str:
catatan warisan/suntingan manual yang lebih panjang atau ber-NUL
tampil apa adanya, lalu form Settings yang mengisi ulang seluruh
form dan menyimpannya kembali menjawab 422 sehingga perubahan
lain ikut tertahan (kelas yang sama dengan ntp_servers putaran
429). Nilai di luar domain tulis bukan catatan sah: sajikan
None seperti nilai bukan-teks, bukan teks terpotong karangan.
Catatan sah persis batas tetap tampil apa adanya.
"""

from types import SimpleNamespace

from app.services.olt_service import _settings_out


def _olt(note):
    return SimpleNamespace(
        id=1, name="OLT", host="192.0.2.1", vendor="zte", model="C320",
        cli_protocol="ssh", cli_port=22, cli_username="u",
        cli_password_enc="x", cli_enable_password_enc=None,
        snmp_version="2c", snmp_port=161, snmp_community_enc="x",
        snmp_community_rw_enc=None, max_onu_per_port=128,
        software_version=None, firmware_version=None,
        settings={"connection_note": note})


def test_connection_note_di_luar_domain_tulis_tanpa_bacaan():
    assert _settings_out(_olt("x" * 256)).connection_note is None
    assert _settings_out(_olt("catatan\x00rusak")).connection_note is None
    assert _settings_out(_olt("x" * 100_000)).connection_note is None


def test_connection_note_sah_tetap_tampil_apa_adanya():
    assert _settings_out(_olt("x" * 255)).connection_note == "x" * 255
    assert _settings_out(_olt("Ruang server lantai 2")).connection_note == \
        "Ruang server lantai 2"
    # Kosong dikanonisasi menjadi None sejak putaran 499
    # (domain tulis strip-atau-None), bukan nilai ketiga "".
    assert _settings_out(_olt("")).connection_note is None
    assert _settings_out(_olt(None)).connection_note is None
    assert _settings_out(_olt(42)).connection_note is None
