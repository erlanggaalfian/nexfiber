"""Settings -> Graph Data: retensi otomatis + hapus manual data graph per ONU."""
from datetime import datetime
from typing import Annotated, Literal

from pydantic import (BaseModel, BeforeValidator, Field, field_validator,
                      model_validator)

from app.schemas.base import (
    FiniteFloat, IdInt, RequestModel, StrictBool, StrictDate,
    reject_bool_float,
)
from app.schemas.master_data import required_text_out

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
    date_from: StrictDate
    date_to: StrictDate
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

    @model_validator(mode="after")
    def _kinds_tanpa_duplikat(self):
        # Duplikat berpanjang dua (["traffic", "traffic"])
        # sebelumnya lolos batas max_length dan didedupe
        # service diam-diam (putaran 294): masukan sampah
        # ditolak di pintu masuk, bukan diterima tanpa sinyal.
        if len(set(self.kinds)) != len(self.kinds):
            raise ValueError("kinds must not contain duplicates")
        return self


class GraphSeriesPoint(BaseModel):
    sampled_at: datetime
    download_bps: int | None = None
    upload_bps: int | None = None
    rx_dbm: FiniteFloat = None
    olt_rx_dbm: FiniteFloat = None
    # Cakupan bucket: cakupan terkecil arah yang tampil pada titik
    # ini (putaran 377; arah di bawah lantai separuh armada menjadi
    # None, bukan rata-rata segelintir ONU), dari armada aktif pada
    # bucket itu. Tanpa ini rata-rata penyintas tampak normal walau
    # sebagian ONU sedang LOS. None = titik lama/tanpa hitungan
    # cakupan.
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

    # Nama OLT hasil join kanonis seperti OltOut/LogRow
    # (putaran 566, pola 541/557); di luar domain tulis apa
    # adanya, None (OLT terhapus) tetap None.
    _v_olt_name_out = field_validator("olt_name", mode="before")(
        required_text_out(100))


class GraphDeleteResult(BaseModel):
    """Jumlah baris per jenis + totalnya (dipakai pratinjau maupun hapus),
    plus rincian per OLT untuk pratinjau "Semua OLT" (dan untuk hapus,
    rincian yang benar-benar terhapus per OLT)."""

    deleted: dict[str, int]
    total: int
    by_olt: list[GraphDeleteByOlt] = []
