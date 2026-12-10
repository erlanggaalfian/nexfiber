"""Respons Dashboard (PRD 3.4.2) — bentuk kawat GET /api/dashboard.

Model ini mengunci kontrak endpoint dashboard (putaran 256,
sisa lama 253): field asing dari service tidak lolos ke kawat,
dan `rx_power_dbm` baris perhatian terkoersi FiniteFloat —
Decimal menjadi angka JSON, NaN/Infinity baris warisan menjadi
None (tanpa bacaan), bukan token NaN yang membuat JSON tidak
sah. Nilai sah tidak berubah bentuk: hitungan dict yang sama,
baris OLT OltRow yang sama, aktivitas LogRow yang sama, dan
`last_down_at` tetap string ISO dari repo.
"""

from datetime import datetime

from pydantic import BaseModel

from app.schemas.activity_log import LogRow
from app.schemas.base import FiniteFloat
from app.schemas.olt import OltRow


class SystemStatusOut(BaseModel):
    """Kontrak GET /api/system/status (indikator header PRD 3.3).

    Endpoint JSON terakhir tanpa response_model (putaran 262):
    field asing dari handler tidak lagi lolos ke kawat tanpa
    penyaringan skema, pola yang sama dengan DashboardOut.
    Bentuk nilai sah tidak berubah.
    """

    worker_alive: bool
    worker_heartbeat_at: datetime | None
    jobs_pending: int
    jobs_stalled: int
    last_poll_at: datetime | None


class AttentionRow(BaseModel):
    onu_id: int
    serial_number: str
    customer_name: str | None
    status: str
    admin_state: str | None
    kind: str
    rx_power_dbm: FiniteFloat
    last_down_reason: str | None
    last_down_at: str | None
    olt_name: str
    slot: int
    port: int


class DashboardOut(BaseModel):
    olt_by_status: dict[str, int]
    onu_by_status: dict[str, int]
    onu_by_signal: dict[str, int]
    unconfigured: int
    last_poll_at: datetime | None
    olts: list[OltRow]
    recent_activity: list[LogRow]
    attention: list[AttentionRow]
    attention_total: int
    attention_by_kind: dict[str, int]
