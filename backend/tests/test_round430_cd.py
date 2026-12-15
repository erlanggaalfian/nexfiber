"""Putaran 430 (audit C/D): prompt konfirmasi hanya prompt yang
menutup keluaran.

has_confirmation_prompt menilai SEMUA baris keluaran: baris
berakhir "(y/n)"/"[yes/no]"/"continue?" di tengah keluaran yang
diikuti prompt shell perangkat (echo perintah yang ter-wrap
terminal sehingga penghapusan echo persis di _send_config tidak
mengenainya, atau keluaran telat perintah sebelumnya) dibaca
sebagai perangkat menunggu konfirmasi. Driver lalu mengirim
"n"/"no" sebagai perintah config dan menggagalkan seluruh
urutan, padahal perangkat sudah kembali ke prompt dan perintah
itu teraplikasi. Penanda baca transport (PROMPT_OR_CONFIRM_RE)
sudah menjangkarkan prompt konfirmasi ke akhir buffer sejak
putaran 86; penilaian sesudah baca wajib konsisten: yang
menunggu jawaban hanya prompt pada baris isi terakhir.

confirmation_answer bentuk yang sama: "yes/no" di baris lama
keluaran memilih jawaban yes/no untuk prompt "(y/n)" sungguhan
di akhir, dan jawaban bentuk salah bisa tidak membatalkan
prompt perangkat (kelas putaran 384).
"""

from app.drivers.errors import confirmation_answer, has_confirmation_prompt
from app.drivers.zte_c320 import ZteC320Driver


def test_baris_konfirmasi_di_tengah_bukan_prompt_menunggu():
    # Echo ter-wrap / keluaran telat berakhir bentuk prompt,
    # lalu prompt shell: perangkat tidak menunggu jawaban.
    assert has_confirmation_prompt(
        "description pelanggan cabang (y/n)\r\nOLT(config)#") is False
    assert has_confirmation_prompt(
        "Are you sure? [yes/no]:\r\nOperation cancelled\r\nOLT#") is False
    assert has_confirmation_prompt(
        "continue?\r\nOLT(gpon-onu-mng 1/2/3:46)#") is False


def test_prompt_konfirmasi_penutup_tetap_terdeteksi():
    assert has_confirmation_prompt("no onu 3\r\nAre you sure? (y/n)")
    assert has_confirmation_prompt("Are you sure? [yes/no]:\r\n")
    assert has_confirmation_prompt("write\r\nContinue? ")


def test_jawaban_mengikuti_bentuk_prompt_penutup():
    # "yes/no" lama di keluaran tidak boleh memilih bentuk
    # jawaban untuk prompt "(y/n)" yang sungguhan menunggu.
    out = "mode [yes/no] tercatat\r\nAre you sure? (y/n)"
    assert confirmation_answer(out, affirmative=False) == "n"
    assert confirmation_answer(out, affirmative=True) == "y"
    out2 = "pilihan (y/n) lama\r\nAre you sure? [yes/no]:"
    assert confirmation_answer(out2, affirmative=False) == "no"
    assert confirmation_answer(out2, affirmative=True) == "yes"


class FakeCli:
    """Transport palsu prompt-based, catat urutan terkirim."""

    def __init__(self, outputs):
        self.outputs = outputs
        self.sent: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def send_command_prompt(self, cmd: str, read_timeout: float = 30) -> str:
        self.sent.append(cmd)
        return self.outputs.get(cmd, f"{cmd}\r\nOLT(config)#")

    async def send_command(self, cmd: str) -> str:
        self.sent.append(cmd)
        return self.outputs.get(cmd, f"{cmd}\r\nOLT#")


def _driver(cli: FakeCli) -> ZteC320Driver:
    driver = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="x",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161)
    driver._open_cli = lambda: cli  # type: ignore[method-assign]
    return driver


async def test_echo_terwrap_berakhir_y_n_tidak_membatalkan_urutan():
    # Nama sah berakhir "(y/n)"; echo perangkat ter-wrap terminal
    # sehingga baris echo kedua berakhir bentuk prompt dan
    # penghapusan echo persis perintah tidak mengenainya.
    # Prompt shell sesudahnya membuktikan perangkat tidak
    # menunggu konfirmasi: urutan wajib lanjut tanpa "n".
    cli = FakeCli({
        "name Pelanggan Cabang Panjang Sekali (y/n)":
            "name Pelanggan Cabang Panjang Sekali\r\n(y/n)\r\n"
            "OLT(config-if)#",
    })
    result = await _driver(cli)._send_config(
        cli,
        ["interface gpon-onu_1/2/3:46",
         "name Pelanggan Cabang Panjang Sekali (y/n)", "exit"],
        persist=False)
    assert result.success is True
    assert "n" not in cli.sent and "no" not in cli.sent
