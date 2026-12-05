"""netmiko Telnet transport wrapper. Same interface as SshTransport so drivers pick a
transport based on `olts.cli_protocol` without branching their own command logic.

Prompt konfirmasi ditangani di level driver, bukan di sini (lihat ssh.py dan
`zte_c320._send_config`): tidak ada auto-answer "y" diam-diam.
"""

import asyncio

from netmiko import ConnectHandler

from app.core.exceptions import (
    DriverError,
    is_session_breaking_error,
    wrap_command_error,
    wrap_connect_error,
)
from app.drivers.errors import PROMPT_OR_CONFIRM_RE
from app.drivers.transport.output import cap_output as _cap_output

# Batas keras satu operasi CLI, sama seperti transport SSH (lihat ssh.py):
# pembacaan timing netmiko tanpa batas total bisa menggantung job selamanya.
CONNECT_TIMEOUT_S = 45.0
COMMAND_TIMEOUT_S = 120.0
DISCONNECT_TIMEOUT_S = 10.0

# Normalisasi dan batas ukuran keluaran: app.drivers.transport.output
# (satu definisi untuk SSH dan Telnet).


class TelnetTransport:
    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        port: int = 23,
        secret: str | None = None,
        device_type: str = "generic_termserver_telnet",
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
        self._broken = False
        self._poison_task: asyncio.Task | None = None

    async def connect(self) -> None:
        # shield + callback penutup seperti transport SSH: thread connect
        # yang belakangan berhasil sesudah timeout tidak boleh meninggalkan
        # sesi yatim di OLT.
        task = asyncio.ensure_future(asyncio.to_thread(ConnectHandler, **self._params))
        try:
            self._conn = await asyncio.wait_for(
                asyncio.shield(task), timeout=CONNECT_TIMEOUT_S)
            self._broken = False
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
        # Sesi teracuni: tunggu disconnect latarnya (berbatas) supaya
        # sesi perangkat benar-benar tertutup sebelum kunci sesi CLI
        # dilepas worker, sama seperti transport SSH.
        task, self._poison_task = self._poison_task, None
        if task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(task),
                                       timeout=DISCONNECT_TIMEOUT_S)
            except Exception:
                pass
        if self._conn is not None:
            conn, self._conn = self._conn, None
            try:
                # Sama seperti transport SSH: disconnect tanpa batas
                # menggantung __aexit__ dan job yang sudah selesai.
                await asyncio.wait_for(asyncio.to_thread(conn.disconnect),
                                       timeout=DISCONNECT_TIMEOUT_S)
            except Exception:
                pass


    def _poison(self) -> None:
        """Tandai sesi rusak sesudah timeout perintah.

        wait_for membatalkan await, bukan thread netmiko: thread itu
        masih hidup di koneksi yang sama. Perintah berikutnya pada
        koneksi yang sama berjalan konkuren dan keluarannya tercampur,
        parser bisa membaca campuran dua perintah sebagai fakta satu
        perintah. Sesi ditutup di latar dan tidak pernah dipakai lagi;
        pemanggil membuka sesi baru atau job gagal jujur.
        """
        conn, self._conn = self._conn, None
        self._broken = True
        if conn is not None:
            try:
                self._poison_task = asyncio.get_running_loop().create_task(
                    asyncio.to_thread(conn.disconnect))
            except Exception:
                pass

    def _require_conn(self) -> None:
        if getattr(self, "_broken", False):
            raise DriverError(
                "Sesi CLI tidak bisa dipakai lagi sesudah timeout perintah sebelumnya")
        if self._conn is None:
            raise RuntimeError("connect() must be called first")

    async def send_command(self, command: str, expect_prompt_delay: float = 1.0,
                           timeout_s: float = COMMAND_TIMEOUT_S) -> str:
        self._require_conn()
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
        except BaseException as exc:
            # Racuni juga untuk exception dari dalam thread netmiko
            # (ReadTimeout, koneksi putus), bukan hanya timeout
            # wait_for luar: sesi yang setengah membaca tidak boleh
            # dipakai perintah berikutnya (D-P4).
            if isinstance(exc, asyncio.CancelledError) \
                    or is_session_breaking_error(exc):
                self._poison()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise wrap_command_error(exc) from exc

    async def show(self, command: str, read_timeout: float = 60,
                   expect_string: str | None = None) -> str:
        """Perintah baca-saja: menunggu prompt OLT (cepat), bukan jeda tetap.

        Tidak menjawab (y/n) otomatis; jangan dipakai untuk perintah yang mengubah config.
        `expect_string` mengganti penanda selesai prompt bawaan (mis.
        tanda [OK] pada `write`): pembacaan kembali begitu penanda itu
        terlihat, tanpa menunggu siklus deteksi prompt berikutnya.
        """
        self._require_conn()
        try:
            return _cap_output(await asyncio.wait_for(
                asyncio.to_thread(
                    self._conn.send_command, command,
                    expect_string=expect_string,
                    strip_prompt=False, strip_command=False, read_timeout=read_timeout,
                ),
                timeout=read_timeout + 30,
            ))
        except BaseException as exc:
            # Racuni juga untuk exception dari dalam thread netmiko
            # (ReadTimeout, koneksi putus), bukan hanya timeout
            # wait_for luar: sesi yang setengah membaca tidak boleh
            # dipakai perintah berikutnya (D-P4).
            if isinstance(exc, asyncio.CancelledError) \
                    or is_session_breaking_error(exc):
                self._poison()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise wrap_command_error(exc) from exc

    async def send_command_prompt(self, command: str,
                                  read_timeout: float = 30) -> str:
        """Perintah config: kembali begitu prompt perangkat terlihat.

        Pasangan jalur SSH: menunggu prompt ZTE atau prompt konfirmasi
        (y/n) sebagai penanda selesai, bukan jeda sunyi tetap per
        perintah. Prompt konfirmasi tidak dijawab di sini.
        """
        self._require_conn()
        try:
            return _cap_output(await asyncio.wait_for(
                asyncio.to_thread(
                    self._conn.send_command, command,
                    expect_string=PROMPT_OR_CONFIRM_RE,
                    strip_prompt=False, strip_command=False,
                    read_timeout=read_timeout,
                ),
                timeout=read_timeout + 30,
            ))
        except BaseException as exc:
            # Racuni juga untuk exception dari dalam thread netmiko
            # (ReadTimeout, koneksi putus), bukan hanya timeout
            # wait_for luar: sesi yang setengah membaca tidak boleh
            # dipakai perintah berikutnya (D-P4).
            if isinstance(exc, asyncio.CancelledError) \
                    or is_session_breaking_error(exc):
                self._poison()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise wrap_command_error(exc) from exc

    async def send_config_set(self, commands: list[str]) -> str:
        self._require_conn()
        try:
            return _cap_output(await asyncio.wait_for(
                asyncio.to_thread(self._conn.send_config_set, commands),
                timeout=COMMAND_TIMEOUT_S,
            ))
        except BaseException as exc:
            # Racuni juga untuk exception dari dalam thread netmiko
            # (ReadTimeout, koneksi putus), bukan hanya timeout
            # wait_for luar: sesi yang setengah membaca tidak boleh
            # dipakai perintah berikutnya (D-P4).
            if isinstance(exc, asyncio.CancelledError) \
                    or is_session_breaking_error(exc):
                self._poison()
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise wrap_command_error(exc) from exc

    async def __aenter__(self) -> "TelnetTransport":
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.disconnect()
