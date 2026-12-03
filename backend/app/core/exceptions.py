class AppError(Exception):
    """Base for all domain errors; mapped to HTTP status in main.py exception handler."""

    status_code = 400

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


class NotFoundError(AppError):
    status_code = 404


class ConflictError(AppError):
    status_code = 409


class UnauthorizedError(AppError):
    """Kredensial salah/gagal login: 401, bukan 422 (422 berarti bentuk
    permintaan tidak valid, bukan identitas ditolak)."""

    status_code = 401


class ForbiddenError(AppError):
    status_code = 403


class ValidationAppError(AppError):
    status_code = 422


class NotSupportedError(AppError):
    """Kemampuan yang perintah perangkatnya belum terverifikasi (PRD 4.3):
    dijawab 501, bukan perintah karangan ke OLT."""

    status_code = 501


class DriverError(AppError):
    """OLT returned an error or operation could not be verified from output (PRD 4.3)."""

    status_code = 502

class CommandRejectedError(DriverError):
    """OLT answered with an error pattern — deterministic, so the worker does not retry it."""


# Nama exception netmiko untuk sesi yang ditolak/ditutup perangkat saat login.
# Dicek lewat nama supaya pemanggil tidak terikat tipe transport tertentu.
SESSION_REFUSAL_EXCEPTION_NAMES = frozenset({
    "NetmikoAuthenticationException", "NetmikoTimeoutException",
})


def is_session_refusal(exc: Exception) -> bool:
    """True bila kegagalan berbentuk penolakan sesi oleh perangkat (koneksi
    ditolak/reset/ditutup, timeout koneksi, login gagal), bukan penolakan
    perintah atau validasi. Satu definisi untuk worker (tunda job baca
    paralel) dan endpoint baca live (jawab 409 yang jelas)."""
    return isinstance(exc, (OSError, EOFError)) or type(exc).__name__ in SESSION_REFUSAL_EXCEPTION_NAMES
