"""Putaran 437 E/F: pembaca daftar JSONB OLT tidak membanjiri log.

Detail OLT dan Settings OLT membaca daftar JSONB tersimpan
(uplink_ports, cards, ntp_servers) pada tiap permintaan.
Constraint DB tidak membatasi panjang array, jadi baris warisan
atau suntingan manual bisa memuat entri korup/duplikat tanpa
batas. Bentuk lama menulis satu warning per entri yang dilewati
(plus repr entri utuh pada uplink/cards), memeriksa duplikat
uplink dengan `in` atas list (kuadratik), meneruskan duplikat
kartu per slot apa adanya ke respons, dan tetap menilai serta
mencatat seluruh ekor ntp_servers sesudah plafon 8 tercapai
padahal keluaran tidak bisa berubah lagi. Satu GET atas baris
korup raksasa karena itu membanjiri journal dan membakar CPU
sebesar panjang JSONB, berulang pada tiap polling halaman.
"""

import logging

from app.services import olt_service


def _warnings(caplog):
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_uplink_ports_out_duplikat_raksasa_satu_ringkas_log(caplog):
    raw = ["gei_1/1/1"] * 5000 + ["bukan-port"] * 5000
    with caplog.at_level(logging.WARNING, logger="app.services.olt_service"):
        out = olt_service._uplink_ports_out(7, raw)
    assert out == ["gei_1/1/1"]
    assert len(_warnings(caplog)) == 1


def test_cards_parsed_duplikat_slot_didedupe_dan_satu_ringkas_log(caplog):
    card = {"slot": 1, "cfg_type": "GTGO"}
    raw = [dict(card) for _ in range(5000)] + [{"slot": 999}] * 5000
    with caplog.at_level(logging.WARNING, logger="app.services.olt_service"):
        out, invalid = olt_service._cards_parsed(7, raw)
    assert [c.slot for c in out] == [1]
    # Duplikat slot dan kartu tidak sah sama-sama terhitung dilewati.
    assert invalid == 9999
    assert len(_warnings(caplog)) == 1


def test_ntp_servers_out_berhenti_sesudah_plafon(caplog):
    valid = [f"10.0.0.{i}" for i in range(1, 9)]
    raw = valid + ["999.999.999.999"] * 5000
    with caplog.at_level(logging.WARNING, logger="app.services.olt_service"):
        out = olt_service._ntp_servers_out(7, raw)
    assert out == valid
    # Ekor sesudah plafon tidak dinilai satu-satu: paling banyak
    # satu ringkasan, bukan 5000 warning per entri.
    assert len(_warnings(caplog)) <= 1
