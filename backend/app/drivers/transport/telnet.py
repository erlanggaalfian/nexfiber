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
from app.drivers.transport.output import require_prompt_delay as _require_prompt_delay
from app.drivers.transport.output import require_timeout as _require_timeout
from app.drivers.transport.registry import track_transport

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
        # Finalisasi zombie (putaran 245), sama seperti transport
        # SSH: task thread perintah dan disconnect dilacak, objek
        # ber-sesi teracuni didaftarkan dan menerima nilai final
        # disconnect_incomplete di akhir disconnect().
        self._thread_task_set: set = set()
        self._poisoned_objects: list = []
        self.disconnect_incomplete = True
        # Spawn thread disconnect yang gagal (putaran 479):
        # sesi tidak pernah ditutup, jadi finalisasi tidak
        # boleh bersih hanya karena tidak ada thread
        # pending yang tersisa untuk dinilai.
        self._disconnect_spawn_failed = False

    async def connect(self) -> None:
        # shield + callback penutup seperti transport SSH: thread connect
        # yang belakangan berhasil sesudah timeout tidak boleh meninggalkan
        # sesi yatim di OLT.
        # Registrasi eksekusi (putaran 248), sama seperti SSH.
        track_transport(self)
        task = asyncio.ensure_future(asyncio.to_thread(ConnectHandler, **self._params))
        try:
            self._conn = await asyncio.wait_for(
                asyncio.shield(task), timeout=CONNECT_TIMEOUT_S)
            self._broken = False
        except BaseException as exc:
            if task.done() and not task.cancelled()\
                    and task.exception() is not None:
                # ConnectHandler selesai dengan galat: tidak ada
                # sesi dan tidak ada thread perintah (putaran 248,
                # sama seperti SSH).
                self._finalize_disconnect(False)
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

    def _thread_tasks(self) -> set:
        # Lazy: instance __new__ di tes lama tidak melewati __init__.
        tasks = getattr(self, "_thread_task_set", None)
        if tasks is None:
            tasks = set()
            self._thread_task_set = tasks
        return tasks

    def _spawn_thread(self, fn, *args, **kwargs) -> asyncio.Task:
        task = asyncio.ensure_future(asyncio.to_thread(fn, *args, **kwargs))
        tasks = self._thread_tasks()
        tasks.add(task)

        def _done(done_task: asyncio.Task) -> None:
            tasks.discard(done_task)
            # Ambil exception thread yang timeout tanpa await:
            # tanpa ini loop mencatat "exception was never
            # retrieved" untuk thread zombie yang berakhir
            # belakangan. Isinya tidak dicatat (galat perintahnya
            # sudah dibungkus di titik await-nya).
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_done)
        return task

    async def _run_thread(self, fn, *args, timeout: float, **kwargs):
        # shield + task terlacak, sama seperti transport SSH:
        # wait_for yang timeout tidak membatalkan thread netmiko,
        # dan task-nya tetap bisa dinilai disconnect() sebagai
        # bukti thread perintah masih hidup atau sudah berakhir.
        task = self._spawn_thread(fn, *args, **kwargs)
        return await asyncio.wait_for(asyncio.shield(task), timeout=timeout)

    def register_poisoned(self, obj) -> None:
        """Daftarkan galat/hasil ber-sesi teracuni untuk finalisasi.

        Objek menerima disconnect_incomplete final di akhir
        disconnect(): False hanya bila disconnect tuntas dan
        thread perintah berakhir di dalam batas; selain itu True.
        """
        objects = getattr(self, "_poisoned_objects", None)
        if objects is None:
            objects = []
            self._poisoned_objects = objects
        objects.append(obj)

    def _finalize_disconnect(self, incomplete: bool) -> None:
        self.disconnect_incomplete = incomplete
        for obj in getattr(self, "_poisoned_objects", []):
            try:
                obj.disconnect_incomplete = incomplete
            except Exception:
                pass

    def _wrap(self, exc: Exception) -> Exception:
        wrapped = wrap_command_error(exc)
        if getattr(wrapped, "session_poisoned", False):
            self.register_poisoned(wrapped)
        return wrapped

    async def disconnect(self) -> None:
        # Tunggu semua thread sesi ini dalam satu batas
        # DISCONNECT_TIMEOUT_S, sama seperti transport SSH:
        # thread yang masih hidup sesudah batas adalah zombie
        # sungguhan (finalisasi True), semua thread berakhir di
        # dalam batas membuktikan tidak ada zombie (False).
        if self._conn is not None:
            conn, self._conn = self._conn, None
            try:
                self._spawn_thread(conn.disconnect)
            except Exception:
                # Thread penutup tidak pernah jalan: sesi
                # perangkat tidak terbukti tertutup (479).
                self._disconnect_spawn_failed = True
        pending = [t for t in self._thread_tasks() if not t.done()]
        incomplete = bool(pending) or bool(
            getattr(self, "_disconnect_spawn_failed", False))
        if pending:
            try:
                _done, still = await asyncio.wait(
                    pending, timeout=DISCONNECT_TIMEOUT_S)
                incomplete = bool(still) or bool(
                    getattr(self, "_disconnect_spawn_failed", False))
            except asyncio.CancelledError:
                self._finalize_disconnect(True)
                raise
            except Exception:
                incomplete = any(not t.done() for t in pending) or bool(
                    getattr(self, "_disconnect_spawn_failed", False))
        self._finalize_disconnect(incomplete)

    def _poison(self) -> None:
        """Tandai sesi rusak sesudah timeout perintah.

        wait_for membatalkan await, bukan thread netmiko: thread itu
        masih hidup di koneksi yang sama. Perintah berikutnya pada
        koneksi yang sama berjalan konkuren dan keluarannya tercampur,
        parser bisa membaca campuran dua perintah sebagai fakta satu
        perintah. Sesi ditutup di latar dan tidak pernah dipakai lagi;
        pemanggil membuka sesi baru atau job gagal jujur. Thread
        perintah dan thread disconnect sama-sama terlacak supaya
        disconnect() bisa memfinalisasi sinyal zombie-nya.
        """
        conn, self._conn = self._conn, None
        self._broken = True
        if conn is not None:
            try:
                self._poison_task = self._spawn_thread(conn.disconnect)
            except Exception:
                # Sama seperti disconnect(): penutup latar
                # tidak pernah jalan, sesi tidak terbukti
                # tertutup (479).
                self._disconnect_spawn_failed = True

    def _require_conn(self) -> None:
        if getattr(self, "_broken", False):
            err = DriverError(
                "CLI session cannot be reused after the previous command timeout")
            err.session_poisoned = True
            err.disconnect_incomplete = True
            self.register_poisoned(err)
            raise err
        if self._conn is None:
            raise RuntimeError("connect() must be called first")

    async def send_command(self, command: str, expect_prompt_delay: float = 1.0,
                           timeout_s: float = COMMAND_TIMEOUT_S) -> str:
        timeout_s = _require_timeout(timeout_s, "command timeout")
        expect_prompt_delay = _require_prompt_delay(expect_prompt_delay)
        self._require_conn()
        try:
            return _cap_output(await self._run_thread(
                self._conn.send_command_timing,
                command,
                strip_prompt=False,
                strip_command=False,
                delay_factor=expect_prompt_delay,
                timeout=timeout_s,
            ))
        except BaseException as exc:
            # Racuni juga untuk exception dari dalam thread netmiko
            # (ReadTimeout, koneksi putus), bukan hanya timeout
            # wait_for luar: sesi yang setengah membaca tidak boleh
            # dipakai perintah berikutnya (D-P4).
            if isinstance(exc, asyncio.CancelledError)\
                    or is_session_breaking_error(exc):
                self._poison()
            if isinstance(exc, asyncio.CancelledError):
                # Pembatalan ikut didaftarkan: disconnect() di
                # __aexit__ memfinalisasi disconnect_incomplete-nya
                # supaya jalur sinkron tahu thread-nya berakhir
                # atau masih zombie (putaran 245).
                self.register_poisoned(exc)
                raise
            raise self._wrap(exc) from exc

    async def show(self, command: str, read_timeout: float = 60,
                   expect_string: str | None = None) -> str:
        """Perintah baca-saja: menunggu prompt OLT (cepat), bukan jeda tetap.

        Tidak menjawab (y/n) otomatis; jangan dipakai untuk perintah yang mengubah config.
        `expect_string` mengganti penanda selesai prompt bawaan (mis.
        tanda [OK] pada `write`): pembacaan kembali begitu penanda itu
        terlihat, tanpa menunggu siklus deteksi prompt berikutnya.
        """
        read_timeout = _require_timeout(read_timeout, "timeout baca")
        self._require_conn()
        try:
            return _cap_output(await self._run_thread(
                self._conn.send_command, command,
                expect_string=expect_string,
                strip_prompt=False, strip_command=False, read_timeout=read_timeout,
                timeout=read_timeout + 30,
            ))
        except BaseException as exc:
            # Racuni juga untuk exception dari dalam thread netmiko
            # (ReadTimeout, koneksi putus), bukan hanya timeout
            # wait_for luar: sesi yang setengah membaca tidak boleh
            # dipakai perintah berikutnya (D-P4).
            if isinstance(exc, asyncio.CancelledError)\
                    or is_session_breaking_error(exc):
                self._poison()
            if isinstance(exc, asyncio.CancelledError):
                # Pembatalan ikut didaftarkan: disconnect() di
                # __aexit__ memfinalisasi disconnect_incomplete-nya
                # supaya jalur sinkron tahu thread-nya berakhir
                # atau masih zombie (putaran 245).
                self.register_poisoned(exc)
                raise
            raise self._wrap(exc) from exc

    async def send_command_prompt(self, command: str,
                                  read_timeout: float = 30) -> str:
        """Perintah config: kembali begitu prompt device terlihat.

        Pasangan jalur SSH: menunggu prompt ZTE atau prompt konfirmasi
        (y/n) sebagai penanda selesai, bukan jeda sunyi tetap per
        perintah. Prompt konfirmasi tidak dijawab di sini.
        """
        read_timeout = _require_timeout(read_timeout, "timeout baca")
        self._require_conn()
        try:
            return _cap_output(await self._run_thread(
                self._conn.send_command, command,
                expect_string=PROMPT_OR_CONFIRM_RE,
                strip_prompt=False, strip_command=False,
                read_timeout=read_timeout,
                timeout=read_timeout + 30,
            ))
        except BaseException as exc:
            # Racuni juga untuk exception dari dalam thread netmiko
            # (ReadTimeout, koneksi putus), bukan hanya timeout
            # wait_for luar: sesi yang setengah membaca tidak boleh
            # dipakai perintah berikutnya (D-P4).
            if isinstance(exc, asyncio.CancelledError)\
                    or is_session_breaking_error(exc):
                self._poison()
            if isinstance(exc, asyncio.CancelledError):
                # Pembatalan ikut didaftarkan: disconnect() di
                # __aexit__ memfinalisasi disconnect_incomplete-nya
                # supaya jalur sinkron tahu thread-nya berakhir
                # atau masih zombie (putaran 245).
                self.register_poisoned(exc)
                raise
            raise self._wrap(exc) from exc

    async def send_config_set(self, commands: list[str]) -> str:
        self._require_conn()
        try:
            return _cap_output(await self._run_thread(
                self._conn.send_config_set, commands,
                timeout=COMMAND_TIMEOUT_S,
            ))
        except BaseException as exc:
            # Racuni juga untuk exception dari dalam thread netmiko
            # (ReadTimeout, koneksi putus), bukan hanya timeout
            # wait_for luar: sesi yang setengah membaca tidak boleh
            # dipakai perintah berikutnya (D-P4).
            if isinstance(exc, asyncio.CancelledError)\
                    or is_session_breaking_error(exc):
                self._poison()
            if isinstance(exc, asyncio.CancelledError):
                # Pembatalan ikut didaftarkan: disconnect() di
                # __aexit__ memfinalisasi disconnect_incomplete-nya
                # supaya jalur sinkron tahu thread-nya berakhir
                # atau masih zombie (putaran 245).
                self.register_poisoned(exc)
                raise
            raise self._wrap(exc) from exc

    async def __aenter__(self) -> "TelnetTransport":
        await self.connect()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.disconnect()
