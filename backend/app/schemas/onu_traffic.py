"""Schema LIVE traffic per-ONU (Fase 2, pengecualian sempit yang disetujui user).

ARAH TRAFIK — kontrak dengan frontend, dibaca relatif terhadap **ONU**, bukan OLT:

| field | arti relatif ONU | istilah pelanggan | OID ZTE |
|---|---|---|---|
| `in_octets`  | MASUK ke ONU (OLT -> ONU)  | DOWNLOAD | `…4.2.2.2.1.44` (TxOctets) |
| `out_octets` | KELUAR dari ONU (ONU -> OLT) | UPLOAD | `…4.2.2.2.1.1` (RxOctets) |

Tabel `zxAnPonOnuIfCurrPerfTable` menulis Rx/Tx dari **sudut OLT**: "Rx" = yang OLT
terima dari ONU (= upload pelanggan), "Tx" = yang OLT kirim ke ONU (= download
pelanggan). Jadi pemetaannya SENGAJA bertukar nama supaya field API konsisten
"relatif ONU". Aplikasi referensi memakai konvensi yang sama
(`rx_octets` -> upSpeed, `tx_octets` -> downSpeed, `onu-detail.php:1088-1089`).

Nilai adalah **counter kumulatif** sejak OLT boot (bukan speed). Mbps dihitung di
frontend dari 2 sample: `delta_octets * 8 / delta_detik / 1e6`. Sample pertama hanya
baseline. Octet dikirim sebagai **string desimal** karena Counter64 melewati
Number.MAX_SAFE_INTEGER di JavaScript — frontend mem-parse ke BigInt.

`counter_bits` (32 atau 64) dibutuhkan frontend untuk menangani wrap counter:
modulus = 2**counter_bits. Kalau delta negatif -> wrap/reset, jangan gambar angka.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field, field_validator

from app.core.serial import serial_out

from app.schemas.base import FiniteFloat, RequestModel

# Rentang histori trafik: satu definisi dipakai endpoint satuan, batch,
# dan service (kunci RANGES/HISTORY_BUCKETS di
# onu_traffic_history_service harus sama persis dengan nilai ini).
TrafficHistoryRange = Literal["24h", "48h", "7d", "30d"]

# Serial pada badan batch: batas yang sama dengan SerialPath pada path
# endpoint satuan (kolom String(50); lebih panjang tidak mungkin cocok
# dan dijawab 422 di pintu masuk). min_length=1 menggantikan jaminan
# segmen path yang tidak pernah kosong: string kosong di badan bukan
# serial dan ditolak 422, bukan diteruskan jadi titik kosong. String
# yang hanya spasi lolos min_length tetapi kanonisnya kosong, jadi
# ditolak validator yang sama tanpa mengubah ejaan pemanggil
# (pemetaan hasil batch memakai ejaan kemunculan pertama).
def _require_nonblank_serial(value: str) -> str:
    if not value.strip():
        raise ValueError("Serial Number must not be empty")
    return value


BatchSerial = Annotated[
    str, Field(min_length=1, max_length=50),
    AfterValidator(_require_nonblank_serial)]


class OnuTrafficSample(BaseModel):
    serial_number: str
    sampled_at: datetime = Field(description="Time the backend read the counters, ISO-8601 UTC")
    in_octets: str = Field(description="Decimal string; octets INTO the ONU = download")
    out_octets: str = Field(description="Decimal string; octets OUT of the ONU = upload")
    counter_bits: Literal[32, 64] = Field(description="Lebar counter: modulus wrap = 2**bits")
    # Per arah (frontend sudah memakainya bila ada, fallback ke counter_bits).
    in_counter_bits: Literal[32, 64] | None = None
    out_counter_bits: Literal[32, 64] | None = None

    # Serial DB kanonis seperti OnuRow (putaran 566, pola
    # 557/563); di luar domain tulis tampil apa adanya. Item
    # batch histori di bawah sengaja sebagaimana diminta.
    _v_serial_out = field_validator("serial_number", mode="before")(
        serial_out)


class OnuTrafficPoint(BaseModel):
    """Satu titik grafik `Traffic history` (sampel tersimpan, interval ±5 menit).

    Berbeda dari `OnuTrafficSample`: laju sudah DIHITUNG backend dari sampel sebelumnya
    (hanya backend yang menyimpan masa lalu). `null` = laju tidak diketahui (sampel
    pertama, counter wrap, atau sampler sempat berhenti) — frontend harus memutus garis
    di titik itu, bukan menggambar nol.
    """

    sampled_at: datetime
    in_bps: int | None = Field(description="bits/second INTO the ONU = customer download")
    out_bps: int | None = Field(description="bits/second OUT of the ONU = customer upload")


class OnuTrafficHistoryBatchRequest(RequestModel):
    """Badan `POST /api/onus/traffic/history/batch`: histori banyak ONU
    dalam satu request (halaman Graph Data memuat 12 grafik per halaman;
    tanpa batch halaman itu menembak 12 request histori satuan).

    Batas 12 mengikuti ukuran halaman Graph Data, bukan batas teknis
    query: resolusi dan histori batch berjumlah statement konstan
    berapa pun serialnya, jadi batas ini menjaga respons tetap
    sebanding satu halaman grafik."""

    serials: list[BatchSerial] = Field(min_length=1, max_length=12)
    range: TrafficHistoryRange = "24h"


class OnuTrafficHistoryBatchItem(BaseModel):
    """Histori satu serial pada respons batch.

    `serial_number` adalah serial sebagaimana diminta (kemunculan
    pertama bila berduplikat), supaya pemanggil bisa memetakan hasil
    tanpa menebak bentuk kanonisnya. `points` kosong berarti serial
    tidak ter-resolusi dalam scope pemanggil (tidak ditemukan, di luar
    scope OLT, atau ambigu antar-OLT) atau ONU itu memang belum punya
    sampel pada rentang ini: batch tidak membedakan ketiganya dan tidak
    pernah 404 per item, supaya keberadaan ONU Admin lain tidak bocor."""

    serial_number: str
    points: list[OnuTrafficPoint]


class OnuLiveSample(BaseModel):
    """Satu sampel popup LIVE: traffic satu ONU dibaca SNMP (hanya traffic
    sejak keputusan pemilik 2026-12-03; field Rx dipertahankan untuk
    kontrak lama dan selalu `null` dari jalur ini). Laju dihitung backend
    dari sampel LIVE sebelumnya; panggilan pertama tanpa pembanding
    membaca counter dua kali berjarak 1 detik supaya laju langsung ada."""

    serial_number: str
    sampled_at: datetime
    rx_power_dbm: FiniteFloat = Field(description="Rx ONU (1490nm) dBm")
    olt_rx_power_dbm: FiniteFloat = Field(description="Rx di OLT (1310nm) dBm")
    in_octets: str
    out_octets: str
    in_counter_bits: Literal[32, 64]
    out_counter_bits: Literal[32, 64]
    download_bps: int | None = None
    upload_bps: int | None = None

    _v_serial_out = field_validator("serial_number", mode="before")(
        serial_out)
