"""Putaran 558 C/D: definisi prompt konfirmasi transport dan driver
tidak boleh berbeda.

has_confirmation_prompt (penilai driver sesudah perintah kembali)
mengenali bentuk "Continue?:" dan "Continue? :" karena titik dua
penutupnya dikupas, tetapi terminator baca transport
PROMPT_OR_CONFIRM_RE/WRITE_DONE_RE hanya menerima "continue?"
tanpa titik dua. Akibatnya pembacaan prompt-based tidak pernah
berhenti pada prompt yang sedang menunggu jawaban: ia timeout,
sesi diracuni, dan hasil perintah yang sebenarnya jelas (perangkat
menunggu konfirmasi) dilaporkan tidak diketahui/transient lalu
diulang, bukan dibatalkan jujur seperti bentuk (y/n).

Sebaliknya "(y/n)::" dinilai prompt oleh driver (rstrip titik dua
mengupas semuanya) tetapi tidak pernah menghentikan pembacaan
transport. Satu definisi yang sama untuk keduanya: token prompt,
spasi opsional, satu titik dua opsional, spasi opsional.
"""

import re

import pytest

from app.drivers.errors import (
    PROMPT_OR_CONFIRM_RE,
    WRITE_DONE_RE,
    confirmation_answer,
    has_confirmation_prompt,
)

# Bentuk prompt yang sah: penilai driver dan kedua terminator
# transport wajib sepakat, dan jawaban mengikuti bentuknya.
PROMPT_FORMS = [
    ("Are you sure? (y/n)", "n", "y"),
    ("Are you sure? (y/n):", "n", "y"),
    ("Are you sure? (y/n) :", "n", "y"),
    ("Are you sure? [y/n] : ", "n", "y"),
    ("Reboot ONU? (yes/no)", "no", "yes"),
    ("Reboot ONU? [yes/no]:", "no", "yes"),
    ("Reboot ONU? [yes/no] : ", "no", "yes"),
    ("Continue?", "n", "y"),
    ("Continue?:", "n", "y"),
    ("Continue? :", "n", "y"),
    ("Continue? : ", "n", "y"),
]


@pytest.mark.parametrize("line,negative,affirmative", PROMPT_FORMS)
def test_prompt_forms_disepakati_driver_dan_transport(
        line, negative, affirmative):
    # Buffer diawali echo perintah: alternatif konfirmasi transport
    # wajib sesudah baris baru (putaran 86 D2).
    output = f"reboot onu\n{line}"
    assert has_confirmation_prompt(output)
    assert re.search(PROMPT_OR_CONFIRM_RE, output)
    assert re.search(WRITE_DONE_RE, output)
    assert confirmation_answer(output, affirmative=False) == negative
    assert confirmation_answer(output, affirmative=True) == affirmative


@pytest.mark.parametrize("line", [
    "Are you sure? (y/n)::",
    "Continue?::",
    "Are you sure? (y/n) : :",
])
def test_titik_dua_ganda_bukan_prompt(line):
    output = f"reboot onu\n{line}"
    assert not has_confirmation_prompt(output)
    assert re.search(PROMPT_OR_CONFIRM_RE, output) is None
    assert re.search(WRITE_DONE_RE, output) is None


def test_echo_perintah_tidak_menghentikan_pembacaan():
    # Echo sah yang berakhir bentuk prompt baru tidak boleh menjadi
    # terminator: alternatif konfirmasi wajib didahului baris baru.
    assert re.search(PROMPT_OR_CONFIRM_RE, "name Budi continue?:") is None
    assert re.search(WRITE_DONE_RE, "name Budi continue?:") is None


def test_prompt_lama_di_tengah_keluaran_bukan_menunggu():
    # Baris isi terakhir adalah prompt shell: prompt konfirmasi di
    # tengah keluaran bukan perangkat yang menunggu (putaran 430).
    assert not has_confirmation_prompt("Continue?:\nZXAN#")
