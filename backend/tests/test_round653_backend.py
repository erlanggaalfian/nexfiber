"""Putaran 653 backend: IP WAN ber-spasi tepi dan hitungan pool.

Baris lama bisa menyimpan wan_ip_address ber-spasi tepi dari jalur
tulis sebelum normalisasi kanonis. Penjaga bentrok IP WAN statis
(static_wan_ip_holder di onu_repo) mengakui bentuk itu sebagai
pemegang IP yang sama lewat btrim(wan_ip_address), jadi IP
tersebut memang terpakai.

Tetapi hitungan pool tidak mengakuinya di dua lapis sekaligus:
saringan rentang SQL _ip_expr menilai regex oktet atas teks mentah
(spasi tepi membuat regex gagal, baris tidak pernah menyeberang),
dan _ip_index mem-parse teks mentah dengan ip_address yang menolak
spasi tepi. Akibatnya used_addresses kurang dan next_free_ip pool
WAN menawarkan alamat yang sudah dipegang ONU ber-IP ber-spasi:
operator yang memasang tawaran itu membuat dua ONU berbagi IP WAN
yang sama, persis bentrok yang dijaga static_wan_ip_holder.

Spasi tepi bukan bagian IP di semua definisi repo (jalur tulis
men-strip, penjaga bentrok btrim), jadi hitungan pool menilai
bentuk ter-trim yang sama di SQL dan Python. Teks sampah ber-spasi
tetap dibuang seperti sebelumnya.
"""

import ipaddress
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.services import network_master_service as svc


def _pool(cidr="10.0.0.0/24", gateway=None):
    return SimpleNamespace(
        id=1, name="Pool WAN", cidr=cidr, kind="wan", olt_id=None,
        gateway=gateway, note=None)


def test_ip_wan_ber_spasi_tepi_terhitung_terpakai():
    used = svc._used_from_rows(_pool(), [(7, " 10.0.0.1 "), (7, "10.0.0.2")])
    assert used == {ipaddress.ip_address("10.0.0.1"),
                    ipaddress.ip_address("10.0.0.2")}


def test_next_free_tidak_menawarkan_ip_wan_ber_spasi_tepi():
    used = svc._used_from_rows(
        _pool(), [(7, "  10.0.0.1"), (7, "10.0.0.2  ")])
    out = svc._pool_out(_pool(), used)
    assert out.used_addresses == 2
    assert out.next_free_ip == "10.0.0.3"


def test_sampah_ber_spasi_tetap_dibuang():
    used = svc._used_from_rows(_pool(), [
        (7, " bukan-ip "),
        (7, " 999.1.1.1 "),
        (7, " 123 "),
        (7, "   "),
        (7, " 10.0.0.9 "),
    ])
    assert used == {ipaddress.ip_address("10.0.0.9")}


class _RowsDb:
    def __init__(self):
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return []


@pytest.mark.asyncio
async def test_saringan_sql_pool_wan_menilai_bentuk_ter_trim():
    # Lapis SQL: baris ber-spasi tepi harus lolos saringan rentang
    # CIDR supaya sampai ke _ip_index; regex/cast atas teks mentah
    # membuangnya sebelum Python sempat menilai.
    db = _RowsDb()
    user = SimpleNamespace(role="superadmin", id=1, admin_id=None)
    await svc._onu_ip_rows(db, "wan", user, pools=[_pool()])
    compiled = db.stmts[0].compile(dialect=postgresql.dialect())
    sql = f"{compiled} || {compiled.params!r}"
    assert "btrim" in sql
    assert "25[0-5]" in sql
