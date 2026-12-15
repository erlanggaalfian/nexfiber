"""Respons Dashboard (PRD 3.4.2) — bentuk kawat GET /api/dashboard.

Model ini mengunci kontrak endpoint dashboard (putaran 256,
sisa lama 253): field asing dari service tidak lolos ke kawat,
dan `rx_power_dbm` baris perhatian dinilai domain Rx yang sama
dengan OnuRow (valid_rx_dbm, putaran 624): Decimal sah menjadi
angka JSON, artefak warisan di luar -40 sampai di bawah 0 dBm
dan NaN/Infinity menjadi None (tanpa bacaan), bukan angka
karangan atau token NaN yang membuat JSON tidak sah. Nilai sah
tidak berubah bentuk: hitungan dict yang sama, baris OLT
OltRow yang sama, aktivitas LogRow yang sama, dan
`last_down_at` tetap string ISO dari repo.
"""

from datetime import datetime

from pydantic import BaseModel, field_validator

from app.core.payload_int import safe_float
from app.core.serial import serial_out
from app.core.signal import valid_rx_dbm
from app.schemas.master_data import required_text_out

from app.schemas.activity_log import LogRow
from app.schemas.base import FiniteFloat, bounded_text_or_none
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
    # Kanonis seperti OnuRow (putaran 545): spasi tepi dibuang,
    # spasi-saja/berkontrol menjadi None.
    customer_name: bounded_text_or_none(255) = None
    status: str
    admin_state: str | None
    kind: str
    rx_power_dbm: FiniteFloat
    # Opsional seperti customer_name: strip, spasi-saja/
    # berkontrol menjadi None (putaran 557).
    last_down_reason: bounded_text_or_none(255) = None
    last_down_at: str | None
    # olt_id ikut (putaran 321, kebutuhan frontend 320): nama
    # OLT tidak unik antar-tenant, jadi tautan/label baris
    # perhatian harus menunjuk OLT lewat id, bukan nama.
    olt_id: int
    olt_name: str
    slot: int
    port: int

    # Rx mentah dari query perhatian (putaran 624): artefak
    # warisan >= 0 atau di bawah -40 dBm adalah tanpa bacaan,
    # sama seperti OnuRow/SignalPoint, bukan bacaan nyata di
    # Dashboard sementara Configured menjawab strip untuk ONU
    # yang sama. safe_float dulu supaya bool/teks rusak/int
    # raksasa juga tanpa bacaan, bukan galat perbandingan
    # valid_rx_dbm atas tipe asing.
    @field_validator("rx_power_dbm", mode="before")
    @classmethod
    def _rx_sah(cls, v):
        return valid_rx_dbm(safe_float(v))

    # Identitas kanonis seperti OnuRow/OltOut (putaran 557):
    # serial uppercase tanpa spasi tepi, nama OLT strip maks
    # 100; nilai warisan di luar domain tampil apa adanya.
    _v_serial_out = field_validator("serial_number", mode="before")(
        serial_out)
    _v_olt_name_out = field_validator("olt_name", mode="before")(
        required_text_out(100))


class DashboardOut(BaseModel):
    olt_by_status: dict[str, int]
    onu_by_status: dict[str, int]
    onu_by_signal: dict[str, int]
    unconfigured: int
    last_poll_at: datetime | None
    olts: list[OltRow]
    recent_activity: list[LogRow]
    # Penanda jendela aktivitas terpotong (putaran 323): True
    # berarti ada log ter-scope yang lebih tua di luar 10 baris
    # recent_activity, jadi hitungan kelompok identik di ujung
    # jendela adalah batas bawah, bukan total kelompoknya.
    recent_activity_truncated: bool = False
    attention: list[AttentionRow]
    attention_total: int
    attention_by_kind: dict[str, int]
