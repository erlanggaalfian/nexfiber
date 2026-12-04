"""Settings -> Graph Data: retensi otomatis + hapus manual data graph per ONU."""
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.base import IdInt, RequestModel

GraphKind = Literal["traffic", "signal"]


class GraphStat(BaseModel):
    kind: GraphKind
    rows: int
    oldest_at: datetime | None
    newest_at: datetime | None
    # Ukuran tabel + indexnya (pg_total_relation_size): selalu seluruh tabel, bukan
    # per cakupan OLT — satu tabel dipakai semua Admin.
    size_bytes: int | None


class GraphRetention(RequestModel):
    """Hari sampel disimpan; 0 = retensi otomatis nonaktif.

    Literal menyelaraskan kontrak pintu masuk dengan ALLOWED_DAYS
    service (penjaga kedua): OpenAPI tidak lagi mengiklankan int bebas
    untuk nilai yang sebenarnya hanya tujuh pilihan."""

    traffic: Literal[0, 7, 14, 30, 60, 90, 180]
    signal: Literal[0, 7, 14, 30, 60, 90, 180]


class GraphDeleteRequest(RequestModel):
    kinds: list[GraphKind] = Field(min_length=1)
    # Tanggal dibaca zona WIB, inklusif seluruh hari (lihat graph_data_service).
    date_from: date
    date_to: date
    olt_id: IdInt | None = None
    # Cakupan per ONU (prototipe 2026-12-02): serial ONU; bila diisi, hapus
    # hanya histori ONU itu (tetap dibatasi scope OLT pengguna).
    onu_serial: str | None = Field(None, max_length=32)
    # Penjaga server untuk hapus sungguhan: POST /delete menolak tanpa
    # confirm=true, jadi panggilan API langsung yang tidak melewati dialog
    # konfirmasi UI tidak menghapus histori diam-diam. Pratinjau
    # (preview-delete) mengabaikan field ini.
    confirm: bool = False


class GraphSeriesPoint(BaseModel):
    sampled_at: datetime
    download_bps: int | None = None
    upload_bps: int | None = None
    rx_dbm: float | None = None
    olt_rx_dbm: float | None = None
    # Cakupan bucket: ONU yang benar-benar terukur (menyumbang nilai sah)
    # dari ONU yang punya baris apa pun di bucket itu. Tanpa ini rata-rata
    # penyintas tampak normal walau sebagian ONU sedang LOS. None =
    # titik lama/tanpa hitungan cakupan.
    onu_measured: int | None = None
    onu_total: int | None = None


class GraphSeries(BaseModel):
    """Seri grafik agregat per OLT atau per ONU, dirata-rata per bucket waktu."""

    kind: GraphKind
    range: str
    points: list[GraphSeriesPoint]


class GraphDeleteByOlt(BaseModel):
    """Satu baris rincian per OLT: nama OLT (None bila OLT sudah terhapus dan
    namanya tidak lagi terbaca) + jumlah per jenis + totalnya."""

    olt_id: int
    olt_name: str | None
    deleted: dict[str, int]
    total: int


class GraphDeleteResult(BaseModel):
    """Jumlah baris per jenis + totalnya (dipakai pratinjau maupun hapus),
    plus rincian per OLT untuk pratinjau "Semua OLT" (dan untuk hapus,
    rincian yang benar-benar terhapus per OLT)."""

    deleted: dict[str, int]
    total: int
    by_olt: list[GraphDeleteByOlt] = []
