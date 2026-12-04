"""netmiko SSH transport wrapper (PRD 4.3): paging/prompt/timeout handled by netmiko.

Koreksi klaim lama: `send_command_timing` TIDAK menjawab prompt (y/n) secara
otomatis — ia hanya menunggu jeda. Prompt konfirmasi ditangani di level driver
(`zte_c320._send_config`): dijawab "n" untuk membatalkan dan dilaporkan gagal,
bukan dilaporkan sukses palsu. Daftar di bawah dipertahankan sebagai penanda
prompt yang dikenali driver, bukan sebagai jawaban otomatis.
"""

import asyncio

from netmiko import ConnectHandler

from app.core.exceptions import wrap_command_error, wrap_connect_error

# Confirmation prompts ZTE CLI issues for destructive commands (e.g. "no onu <id>").
# Lihat app.drivers.errors.CONFIRMATION_PROMPTS — satu definisi yang dipakai driver.
AUTO_ANSWER_PROMPTS = ["(y/n)", "[y/n]", "continue?"]

# Batas keras satu operasi CLI. send_command_timing netmiko tidak punya
# batas total: perangkat yang meneteskan keluaran tanpa henti (atau macet
# di tengah keluaran) membuat pembacaan menggantung selamanya, dan job
# worker ikut menggantung sambil heartbeat-nya terus memperbarui kunci
# job — stale-release tidak pernah menyelamatkannya. Batas ini mengubah
# gantung selamanya menjadi TimeoutError yang tercatat dan bisa di-retry.
# Thread netmiko di belakang asyncio.to_thread tidak bisa dibunuh paksa;
# disconnect di __aexit__ menutup sesi supaya thread itu ikut berakhir.
CONNECT_TIMEOUT_S = 45.0
COMMAND_TIMEOUT_S = 120.0
DISCONNECT_TIMEOUT_S = 10.0

# Batas ukuran keluaran satu perintah (D14): perangkat rusak yang
# meneteskan keluaran tanpa henti tidak boleh menumpuk memori dan
# baris log tak terbatas. Keluaran sah terbesar (running-config OLT
# penuh) berorde beberapa MB; 8 juta karakter margin besar di atasnya.
# Pemotongan ditandai eksplisit supaya parser dan operator tahu
# keluarannya tidak utuh, bukan mengira perangkat menjawab segitu.
MAX_OUTPUT_CHARS = 8_000_000


def _cap_output(output: str) -> str:
    # CRLF dinormalisasi ke LF: parser stanza berbasis \n gagal total
    # pada keluaran CRLF (R6).
    if output is not None:
        output = output.replace("\r\n", "\n")
    if output is None or len(output) <= MAX_OUTPUT_CHARS:
        return output
    return output[:MAX_OUTPUT_CHARS] + "\n[keluaran dipotong: melebihi batas ukuran]"


class SshTransport:
    """One instance = one CLI session to one OLT. Caller (driver) owns connect lifetime;
    worker enforces one session per olt_id via asyncio.Lock (PRD 4.3).
    """

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        port: int = 22,
        secret: str | None = None,
        device_type: str = "generic_termserver",
        timeout: int = 20,
    ) -> None:
        self._params = {
            "device_type": device_type,
            "host": host,
            "username": username,
            "password": password,
            "port": port,
            "secret": secret,
            "timeout": timeout,
            "fast_cli": False,
        }
        self._conn = None

    async def connect(self) -> None:
        # shield: wait_for yang timeout tidak membatalkan thread connect.
        # Tanpa callback penutup, thread yang belakangan berhasil membuat
        # koneksi yatim yang tidak pernah di-disconnect (self._conn tidak
        # pernah terisi): sesi bocor itu menempati slot sesi OLT sampai
        # timeout idle perangkat dan memicu penolakan sesi job berikutnya.
        task = asyncio.ensure_future(asyncio.to_thread(ConnectHandler, **self._params))
        try:
            self._conn = await asyncio.wait_for(
                asyncio.shield(task), timeout=CONNECT_TIMEOUT_S)
        except BaseException as exc:
            # BaseException, bukan Exception: pembatalan (CancelledError
            # dari batas keras job) juga harus mendaftarkan penutup
            # sesi terlambat, kalau tidak sesi yang belakangan berhasil
            # bocor sampai timeout idle perangkat.
            def _close_late(fut: asyncio.Future) -> None:
                if fut.cancelled() or fut.exception() is not None:
                    return
                conn = fut.result()
                try:
                    asyncio.get_running_loop().create_task(
                        asyncio.to_thread(conn.disconnect))
                except Exception:
                    pass
            task.add_done_callback(_close_late)
            if isinstance(exc, asyncio.CancelledError):
                raise
            # Hanya kegagalan membuka sesi yang menjadi penolakan sesi;
            # kegagalan di tengah perintah tidak melewati titik ini.
            raise wrap_connect_error(exc) from exc

    async def disconnect(self) -> None:
        if self._conn is not None:
            conn, self._conn = self._conn, None
            try:
                # Disconnect tanpa batas bisa menggantung __aexit__ dan
                # ikut menggantung job sampai batas keras 30 menit,
                # padahal pekerjaannya sudah selesai. Sesi yang tidak
                # mau tutup ditinggalkan: socket-nya mati bersama
                # thread netmiko pada batas perintahnya sendiri.
                await asyncio.wait_for(asyncio.to_thread(conn.disconnect),
                                       timeout=DISCONNECT_TIMEOUT_S)
            except Exception:
                pass

    async def send_command(self, command: str, expect_prompt_delay: float = 1.0,
                           timeout_s: float = COMMAND_TIMEOUT_S) -> str:
        """Send one command and return raw output.

        Prompt (y/n) TIDAK dijawab otomatis di sini; driver yang
        menanganinya (lihat docstring modul). Melebihi timeout_s ->
        TimeoutError, bukan gantung selamanya.
        """
        if self._conn is None:
            raise RuntimeError("SshTransport.connect() must be called first")
        try:
            return _cap_output(await asyncio.wait_for(
                asyncio.to_thread(
                    self._conn.send_command_timing,
                    command,
                    strip_prompt=False,
                    strip_command=False,
                    delay_factor=expect_prompt_delay,
                ),
                timeout=timeout_s,
            ))
        except Exception as exc:
            raise wrap_command_error(exc) from exc

    async def show(self, command: str, read_timeout: float = 60) -> str:
        """Perintah baca-saja: menunggu prompt OLT (cepat), bukan jeda tetap.

        Tidak menjawab (y/n) otomatis; jangan dipakai untuk perintah yang mengubah config.
        """
        if self._conn is None:
            raise RuntimeError("connect() must be called first")
        try:
            return _cap_output(await asyncio.wait_for(
                asyncio.to_thread(
                    self._conn.send_command, command,
                    strip_prompt=False, strip_command=False, read_timeout=read_timeout,
                ),
                timeout=read_timeout + 30,
            ))
        except Exception as exc:
            raise wrap_command_error(exc) from exc

    async def send_config_set(self, commands: list[str]) -> str:
        if self._conn is None:
            raise RuntimeError("SshTransport.connect() must be called first")
        try:
            return _cap_output(await asyncio.wait_for(
                asyncio.to_thread(self._conn.send_config_set, commands),
                timeout=COMMAND_TIMEOUT_S,
            ))
        except Exception as exc:
            raise wrap_command_error(exc) from exc

    async def __aenter__(self) -> "SshTransport":
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.disconnect()
