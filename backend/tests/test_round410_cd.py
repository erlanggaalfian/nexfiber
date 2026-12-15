"""Putaran 410 backend (rotasi C/D job/worker + integrasi device).

D410-1: regex baris unconfigured (_UNCFG_ROW_RE dan
        _UNCFG_SHAPED_RE) tidak berjangkar dan komponen
        posisinya \\d+ tanpa batas, sehingga pencarian di
        dalam satu rentetan digit raksasa (keluaran device
        rusak, mis. baris 30 ribu digit tanpa pemisah)
        backtracking kuadratik: tiap posisi awal di dalam
        rentetan mengulang pemindaian \\d+ sampai ujungnya.
        Terukur sebelum perbaikan: baris 50 ribu digit
        menghabiskan sekitar 6 detik di _parse_unconfigured
        dan 15 detik di _uncfg_unresolved; keluaran perintah
        dibatasi cap transport 8 juta karakter, jadi satu
        baris digit rusak bisa memegang CPU worker sampai
        batas keras job 30 menit dan job sinkron
        unconfigured berikutnya tertahan anti-tumpuk.
        Posisi baris sah selalu diawali awal rentetan
        digitnya (digit yang menempel di depannya adalah
        bagian komponen rack itu sendiri), jadi pencarian
        tidak perlu mulai di tengah rentetan.
"""

import time

from app.drivers.zte_c320 import _parse_unconfigured, _uncfg_unresolved


def test_d410_baris_digit_raksasa_tidak_kuadratik():
    output = "9" * 30_000 + "\n"
    started = time.monotonic()
    rows = _parse_unconfigured(output)
    unresolved = _uncfg_unresolved(output, rows)
    elapsed = time.monotonic() - started
    assert rows == []
    assert unresolved == 0
    # Sesudah perbaikan kedua parser selesai dalam hitungan
    # milidetik; sebelum perbaikan gabungannya belasan detik.
    assert elapsed < 2.0


def test_d410_baris_digit_unicode_raksasa_tidak_kuadratik():
    # \\d pada str menerima digit desimal Unicode, jadi
    # rentetan digit Arab-Indic mengalami backtracking yang
    # sama persis dengan digit ASCII.
    output = "٩" * 30_000 + "\n"
    started = time.monotonic()
    rows = _parse_unconfigured(output)
    unresolved = _uncfg_unresolved(output, rows)
    elapsed = time.monotonic() - started
    assert rows == []
    assert unresolved == 0
    assert elapsed < 2.0


def test_d410_semantik_baris_uncfg_tetap():
    sah = (
        "gpon-onu_1/2/1:1      ZTEG12345678      HG8145V5\n"
        "OLT# gpon-onu_1/2/3:5      ZTEGAABBCCDD      HG8145V5\n"
    )
    rows = _parse_unconfigured(sah)
    assert [(r.slot, r.port, r.serial_number) for r in rows] == [
        (2, 1, "ZTEG12345678"), (2, 3, "ZTEGAABBCCDD")]
    assert _uncfg_unresolved(sah, rows) == 0

    # Posisi mustahil berdigit raksasa tetap baris berbentuk
    # uncfg yang tidak ter-resolve (akuntansi kelengkapan
    # putaran 206): scan parsial tidak boleh terbaca utuh
    # hanya karena komponen posisinya panjang.
    raksasa = "gpon-onu_1/99999999999/1:1 ZTEG12345678 HG8145V5\n"
    rows = _parse_unconfigured(raksasa)
    assert rows == []
    assert _uncfg_unresolved(raksasa, rows) == 1

    # Baris terpotong sesudah posisi tetap tidak ter-resolve.
    terpotong = "gpon-onu_1/2/1:1\n"
    assert _uncfg_unresolved(terpotong, []) == 1
