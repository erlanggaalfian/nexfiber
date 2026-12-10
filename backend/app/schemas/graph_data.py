"""Settings -> Graph Data: retensi otomatis + hapus manual data graph per ONU."""
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, Field

from app.schemas.base import FiniteFloat, IdInt, RequestModel, StrictBool, reject_bool_float

# Literal int Pydantic menerima False sebagai 0 dan 30.0 sebagai 30
# (kesetaraan nilai): retensi false yang tidak sengaja terkirim
# menjadi 0 = retensi nonaktif diam-diam. Penjaga tipe yang sama
# dengan StrictInt menolak bool/float sebelum Literal menilai
# (putaran 97).
RetentionDays = Annotated[
    Literal[0, 7, 14, 30, 60, 90, 180], BeforeValidator(reject_bool_float)]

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

    traffic: RetentionDays
    signal: RetentionDays


class GraphDeleteRequest(RequestModel):
    # Hanya dua nilai GraphKind yang sah; daftar lebih panjang
    # pasti duplikat/sampah dan ditolak di pintu masuk (A253-3).
    kinds: list[GraphKind] = Field(min_length=1, max_length=2)
    # Tanggal dibaca zona WIB, inklusif seluruh hari (lihat graph_data_service).
    date_from: date
    date_to: date
    olt_id: IdInt | None = None
    # Cakupan per ONU (prototipe 2026-12-02): serial ONU; bila diisi, hapus
    # hanya histori ONU itu (tetap dibatasi scope OLT pengguna).
    # Batas 50 menyelaraskan SerialPath dan kolom String(50)
    # (putaran 115); batas 32 lama menolak serial perangkat sah.
    onu_serial: str | None = Field(None, max_length=50)
    # Penjaga server untuk hapus sungguhan: POST /delete menolak tanpa
    # confirm=true, jadi panggilan API langsung yang tidak melewati dialog
    # konfirmasi UI tidak menghapus histori diam-diam. Pratinjau
    # (preview-delete) mengabaikan field ini.
    confirm: StrictBool = False


class GraphSeriesPoint(BaseModel):
    sampled_at: datetime
    download_bps: int | None = None
    upload_bps: int | None = None
    rx_dbm: FiniteFloat = None
    olt_rx_dbm: FiniteFloat = None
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
