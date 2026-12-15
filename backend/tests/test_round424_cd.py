"""Putaran 424 D1: nilai rahasia bentuk elemen XML bocor.

redact_secrets mengenal bentuk kata kunci berpemisah spasi/[:=]
(password: x, "password": "x"), tetapi bentuk elemen XML
(<password>x</password>, <cwmp:Password>x</cwmp:Password>,
<wifiKey>x</wifiKey>) tidak punya pemisah itu: ">" sesudah nama
tag bukan pemisah sah pola mana pun, sehingga nilainya lolos utuh
ke raw_command/raw_output, log aktivitas, dan pesan galat ACS.
Bentuk ini muncul pada ekspor konfigurasi XML perangkat dan
teks SOAP TR-069 yang digemakan fault ACS. Nama tag dinilai
sensor terstruktur yang sama (is_secret_key_name): tag sah
berujung key tanpa batas kata (monkey) dan tag biasa (SSID,
ping) tidak ikut tersensor.
"""

import pytest

from app.drivers.errors import redact_secrets

VALUE = "Val424Secret"


@pytest.mark.parametrize("text", [
    f"<password>{VALUE}</password>",
    f"<Password>{VALUE}</Password>",
    f"<cwmp:Password>{VALUE}</cwmp:Password>",
    f"<ConnectionRequestPassword>{VALUE}</ConnectionRequestPassword>",
    f"<wifiKey>{VALUE}</wifiKey>",
    f"<community>{VALUE}</community>",
    f"<token>{VALUE}</token>",
    f"<pin>{VALUE}</pin>",
    f"<sessionId>{VALUE}</sessionId>",
    f"<password type=\"text\">{VALUE}</password>",
    f"<password><![CDATA[{VALUE}]]></password>",
    f"<password>\n  {VALUE}\n</password>",
    # Terpotong cap transport: tag penutup tidak pernah tiba.
    f"<password>{VALUE}",
    f"fault: <Password>{VALUE}</Password> ditolak perangkat",
])
def test_d424_1_elemen_xml_rahasia_teredaksi(text):
    assert VALUE not in redact_secrets(text)


def test_d424_1_elemen_xml_tag_dan_teks_lain_utuh():
    out = redact_secrets(
        f"<config><SSID>Rumah</SSID><password>{VALUE}</password>"
        "<ping>ok</ping><monkey>banana</monkey></config>")
    assert VALUE not in out
    assert "<SSID>Rumah</SSID>" in out
    assert "<ping>ok</ping>" in out
    assert "<monkey>banana</monkey>" in out
    assert "<password><REDACTED></password>" in out
