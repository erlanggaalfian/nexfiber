from datetime import datetime

from pydantic import BaseModel


class JobOut(BaseModel):
    id: int
    job_type: str
    status: str
    priority: int
    payload: dict
    result: dict | None
    olt_id: int | None
    onu_id: int | None
    created_by: int | None
    attempts: int
    max_attempts: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    duration_ms: int | None
    error_message: str | None
    error_code: str | None

    model_config = {"from_attributes": True}


class JobSummaryOut(BaseModel):
    """Baris daftar job (GET /api/jobs) tanpa payload dan result.

    Daftar hanya menampilkan status dan metadata job; payload dan
    result (yang bisa memuat keluaran device) dibaca per job
    lewat GET /api/jobs/{id} dan stream SSE yang tetap memakai
    JobOut penuh. Tanpa kedua kolom JSONB itu, halaman daftar
    tidak membayar detoast, sanitasi, dan serialisasi JSONB per
    baris, dan isi result tidak ikut tersebar ke setiap pembaca
    daftar (putaran 162 E).
    """

    id: int
    job_type: str
    status: str
    priority: int
    olt_id: int | None
    onu_id: int | None
    created_by: int | None
    attempts: int
    max_attempts: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    duration_ms: int | None
    error_message: str | None
    error_code: str | None

    model_config = {"from_attributes": True}
