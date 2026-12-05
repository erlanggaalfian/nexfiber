"""Sampler + histori trafik per ONU (SNMP read-only, satu job per OLT).

Kenapa di worker dan bukan dibaca saat halaman dibuka: grafik 24 jam/7 hari/30 hari butuh
sampel yang dikumpulkan terus-menerus; satu permintaan HTTP tidak bisa mengarang masa lalu.
Panel LIVE (`onu_traffic_service`) tetap jalur terpisah untuk laju detik-demi-detik.

Beban ke OLT: **tiga bulkwalk per OLT per siklus** (tabel RX + TX zxAnPonOnuIfCurrPerf
dan tabel serial untuk verifikasi posisi), bukan per ONU. Terukur di OLT WNG
(247 baris/tabel): 0,7-0,9 detik per bulkwalk.

Aturan:
- bps dihitung dari dua sampel BERURUTAN milik ONU itu. Sampel pertama -> bps NULL
  (baseline), tidak pernah 0 palsu.
- Counter wrap (delta negatif) dikoreksi dengan modulus; lompatan > setengah ruang
  counter dianggap reset agen SNMP -> bps NULL, bukan angka raksasa.
- OLT tak terjangkau = DriverError dari bulkwalk -> job gagal dan dicoba lagi siklus
  berikutnya; tidak ada baris ditulis, tidak ada lock yang dipegang.
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

logger = logging.getLogger(__name__)

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.rbac import scope_olt_ids
from app.core.security import decrypt_credential
from app.core.serial import normalize_serial
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.zte_c320 import (
    OID_ONU_SERIAL,
    _oid_suffix_ints,
    _serial_by_position,
    decode_optical_ifindex,
)
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuTrafficHistory
from app.models.user import User
from app.repositories import onu_repo
from app.schemas.onu_traffic import (
    OnuTrafficHistoryBatchItem,
    OnuTrafficPoint,
    TrafficHistoryRange,
)
from app.services.onu_traffic_service import (
    MAX_PLAUSIBLE_BPS,
    OID_OLT_RX_OCTETS,
    OID_OLT_TX_OCTETS,
    counter_bits,
)

# Interval sampler (schedules.py) — dipakai juga untuk membatasi delta yang masih wajar.
SAMPLE_INTERVAL_MINUTES = 5
# Retensi TIDAK lagi di sini: diatur per jenis data di Settings -> Graph Data
# (`graph_data_service`, job harian `purge_graph_data`), bukan konstanta sampler.
RANGES: dict[str, timedelta] = {
    "24h": timedelta(hours=24), "48h": timedelta(hours=48),
    "7d": timedelta(days=7), "30d": timedelta(days=30),
}
# Lebar keranjang agregasi per rentang: sampel mentah 5 menit membuat
# rentang 30 hari berisi 8.640 titik per ONU — 12 grafik kecil Graph Data
# berarti 100 ribu titik JSON dan grafik agregat kalah antre di belakangnya
# (terukur 2026-12-03: agregat baru tampil sesudah 6 detik). Rata-rata laju
# per keranjang menjaga bentuk grafik tetap jujur pada resolusi yang
# benar-benar bisa dibaca mata; 24 jam tetap mentah.
HISTORY_BUCKETS: dict[str, timedelta | None] = {
    "24h": None, "48h": timedelta(minutes=15),
    "7d": timedelta(minutes=30), "30d": timedelta(hours=2),
}
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# Delta waktu di atas ini (worker mati lama) tetap dihitung? Tidak: rata-rata lintas jam
# menyamarkan puncak dan menipu operator. Lebih jujur mengosongkan laju.
# Batas ini mengikuti interval sampler yang DIKONFIGURASI (traffic_sample_minutes
# 1..60), bukan konstanta 5 menit: interval 21 menit ke atas sebelumnya membuat
# setiap delta melewati batas terpaku 20 menit sehingga bps permanen None dan
# grafik trafik kosong padahal sampler berjalan normal.
MAX_DELTA_S = SAMPLE_INTERVAL_MINUTES * 60 * 4
# Batas laju fisik satu ONU ada di onu_traffic_service (satu definisi untuk
# LIVE dan histori): delta di atasnya adalah counter yang melompat (reset
# agen mendarat di nilai lebih tinggi), bukan trafik. Tanpa batas itu
# lompatan maju pada counter 64-bit lolos uji setengah-modulus dan
# tergambar sebagai lonjakan raksasa.


def max_delta_s_for(interval_minutes: int) -> float:
    """Jeda terbesar yang masih dirata-ratakan untuk interval sampler ini:
    empat siklus, sama longgarnya untuk interval berapa pun."""
    return max(1, int(interval_minutes)) * 60 * 4


def traffic_interval_minutes(adv: dict) -> int:
    """Interval sampler trafik dari pengaturan lanjutan, satu definisi
    untuk scheduler dan perhitungan delta sampler.

    Nilai tersimpan hanya bisa masuk lewat API berbatas 1-60, tetapi
    baris pengaturan lama/suntingan manual bisa memuat bukan angka:
    int() mentah di sample_olt meledak ValueError dan job sampler
    di-retry sebagai galat internal pada setiap siklus. Nilai tak sah
    jatuh ke default, nilai di luar rentang dijepit ke batas schema,
    sama seperti interval scheduler lain."""
    raw = adv.get("traffic_sample_minutes", SAMPLE_INTERVAL_MINUTES) \
        if isinstance(adv, dict) else SAMPLE_INTERVAL_MINUTES
    value: int | None = None
    if isinstance(raw, bool):
        value = None
    elif isinstance(raw, int):
        value = raw
    elif isinstance(raw, float) and raw.is_integer():
        value = int(raw)
    elif isinstance(raw, str):
        try:
            value = int(raw.strip())
        except ValueError:
            value = None
    if value is None:
        logger.warning(
            "pengaturan traffic_sample_minutes tidak sah (%r); "
            "memakai default %s", raw, SAMPLE_INTERVAL_MINUTES)
        return SAMPLE_INTERVAL_MINUTES
    clamped = max(1, min(value, 60))
    if clamped != value:
        logger.warning(
            "pengaturan traffic_sample_minutes=%s di luar rentang 1-60; "
            "dijepit ke %s", value, clamped)
    return clamped


def delta_bps(prev_octets: int, octets: int, seconds: float, bits: int,
              max_delta_s: float = MAX_DELTA_S) -> int | None:
    """Laju bit/detik dari dua bacaan counter. `None` = tidak bisa dipercaya.

    Menangani wrap counter unsigned (delta negatif + modulus) dan membedakannya dari
    reset agen SNMP (lompatan > setengah ruang counter -> tidak diketahui).
    """
    if seconds <= 0 or seconds > max_delta_s:
        return None
    modulus = 1 << bits
    if not (0 <= prev_octets < modulus and 0 <= octets < modulus):
        # Counter di luar lebarnya (lebar counter berganti antar sampel
        # atau nilai rusak tersimpan): delta modulo tidak bermakna dan
        # bisa menghasilkan bps negatif, jadi tidak diketahui.
        return None
    delta = octets - prev_octets
    if delta < 0:
        delta += modulus
    if delta > modulus // 2:
        return None
    bps = int(delta * 8 / seconds)
    if bps > MAX_PLAUSIBLE_BPS:
        return None
    return bps


async def _walk_table(snmp: SnmpTransport, base_oid: str) -> dict[tuple[int, int, int], tuple[int, int]]:
    """Satu bulkwalk seluruh OLT -> {(slot, port, onu_index): (octets, counter_bits)}.

    Baris yang nilainya bukan angka DILEWATI (bukan menggagalkan seluruh OLT): satu ONU
    aneh tidak boleh menghilangkan sampel 246 ONU lainnya.
    """
    out: dict[tuple[int, int, int], tuple[int, int]] = {}
    for oid, value in await snmp.bulkwalk(base_oid):
        # _oid_suffix_ints menolak digit Unicode non-desimal yang lolos
        # str.isdigit() tetapi meledak di int(): satu suffix aneh tidak
        # boleh menggagalkan sampel seluruh OLT.
        suffix = _oid_suffix_ints(oid, base_oid, 2)
        if suffix is None:
            continue
        slot, port = decode_optical_ifindex(suffix[0])
        try:
            octets = int(str(value))
        except (TypeError, ValueError):
            continue
        bits = counter_bits(value)
        if not 0 <= octets < (1 << bits):
            continue  # counter di luar lebarnya = nilai rusak, bukan sampel
        out[(slot, port, suffix[1])] = (octets, bits)
    return out


async def _previous(db: AsyncSession, onu_ids: list[int], *,
                    since: datetime) -> dict[int, object]:
    """Sampel terakhir per ONU sejak `since`. DISTINCT ON = satu baris
    terbaru per onu_id dalam satu query (index (onu_id, sampled_at)
    dipakai), bukan N query.

    Batas bawah waktu (putaran 72 E): sampel sebelumnya yang lebih
    tua dari max_delta selalu menghasilkan bps None di delta_bps
    (seconds > max_delta_s), persis sama seperti tidak ada sampel
    sebelumnya, jadi membatasi pindaian ke jendela max_delta tidak
    mengubah hasil satu pun sambil membatasi DISTINCT ON ke
    segelintir sampel per ONU alih-alih seluruh retensi histori.

    Hanya kolom yang dibaca perhitungan delta: entitas penuh ikut
    menarik id per ONU tanpa dibaca. Baris hasil mendukung akses
    atribut per nama kolom seperti entitasnya."""
    if not onu_ids:
        return {}
    stmt = (
        select(OnuTrafficHistory.onu_id, OnuTrafficHistory.sampled_at,
               OnuTrafficHistory.in_octets, OnuTrafficHistory.out_octets)
        .where(OnuTrafficHistory.onu_id.in_(onu_ids),
               OnuTrafficHistory.sampled_at >= since)
        .order_by(OnuTrafficHistory.onu_id, OnuTrafficHistory.sampled_at.desc())
        .distinct(OnuTrafficHistory.onu_id)
    )
    return {row.onu_id: row for row in await db.execute(stmt)}


async def sample_olt(db: AsyncSession, olt: Olt) -> dict:
    """Satu siklus sampler untuk satu OLT. Dipanggil handler job `sample_onu_traffic`."""
    now = datetime.now(UTC)
    snmp = SnmpTransport(str(olt.host), decrypt_credential(olt.snmp_community_enc, "Komunitas SNMP OLT"), olt.snmp_port, olt.snmp_version)
    # Walk sejajar (putaran 21, pola sama dengan LIVE): engine SNMP
    # dibuat per walk, jadi latensi siklus menjadi walk terlama
    # (terukur 0,7-0,9 detik per walk di WNG). Walk serial ikut
    # sejajar (putaran 66): posisi yang serial perangkatnya bukan
    # baris DB posisi itu (pertukaran/pindah belum teradopsi
    # metadata) dilewati, supaya histori dan baseline delta tidak
    # tertulis ke ONU pasangan yang salah.
    upload, download, serial_rows = await asyncio.gather(
        _walk_table(snmp, OID_OLT_RX_OCTETS),   # OLT terima <- ONU = upload
        _walk_table(snmp, OID_OLT_TX_OCTETS),   # OLT kirim -> ONU = download
        snmp.bulkwalk(OID_ONU_SERIAL),
    )
    serials = _serial_by_position(serial_rows)

    # Hanya id/onu_index/serial yang dibaca siklus ini: entitas Onu
    # penuh ikut menarik bytes kredensial terenkripsi dan JSONB
    # port_configs/service_vlans per ONU pada tiap siklus sampler.
    onus = {
        (slot, port, onu_index): SimpleNamespace(
            id=onu_id, onu_index=onu_index, serial_number=serial)
        for slot, port, onu_id, onu_index, serial in await db.execute(
            select(PonPort.slot, PonPort.port, Onu.id, Onu.onu_index,
                   Onu.serial_number)
            .join(Onu, Onu.pon_port_id == PonPort.id)
            .where(Onu.olt_id == olt.id, Onu.deleted_at.is_(None))
        )
    }
    # Batas jeda mengikuti interval yang dikonfigurasi operator, dibaca dari
    # pengaturan yang sama dengan jadwal sampler (schedules.py). Dibaca
    # sebelum _previous: jendela since-nya adalah max_delta yang sama.
    from app.services.olt_service import get_advanced_settings

    adv = await get_advanced_settings(db)
    max_delta = max_delta_s_for(traffic_interval_minutes(adv))
    previous = await _previous(
        db, [onu.id for onu in onus.values()],
        since=now - timedelta(seconds=max_delta))

    # ONU yang hanya muncul di satu tabel (RX saja atau TX saja) sebelumnya dibuang
    # diam-diam: tidak ada baris, tidak ada jejak. Baris null sengaja TIDAK ditulis
    # (akan jadi "sampel sebelumnya" dan merusak delta berikutnya); sebagai gantinya
    # kasusnya dicatat di log worker supaya bisa dibedakan dari sampler yang berhenti.
    partial = sorted(
        (set(upload) | set(download)) & set(onus) - (set(upload) & set(download)))
    if partial:
        logger.warning(
            "sample_onu_traffic OLT %s: %d ONU hanya di satu tabel trafik: %s",
            olt.id, len(partial), [onus[k].serial_number for k in partial[:10]])

    written = with_rate = serial_skipped = 0
    # Urut posisi: dua proses menulis dalam urutan sama -> tidak ada deadlock.
    for key in sorted(set(upload) & set(download) & set(onus)):
        onu = onus[key]
        # Verifikasi serial posisi: serial perangkat kosong/tidak
        # terbaca atau berbeda dari baris posisi ini berarti sampel
        # counter ini milik ONU lain atau tidak terverifikasi;
        # lewati siklus ini (baseline delta tetap sampel sah
        # terakhir ONU ini, metadata memutar posisi semenit ini).
        device_serial = serials.get(key, "")
        if not device_serial or normalize_serial(device_serial) \
                != normalize_serial(onu.serial_number or ""):
            serial_skipped += 1
            continue
        out_octets, out_bits = upload[key]
        in_octets, in_bits = download[key]
        prev = previous.get(onu.id)
        in_bps = out_bps = None
        if prev is not None:
            seconds = (now - prev.sampled_at).total_seconds()
            in_bps = delta_bps(int(prev.in_octets), in_octets, seconds, in_bits,
                               max_delta_s=max_delta)
            out_bps = delta_bps(int(prev.out_octets), out_octets, seconds, out_bits,
                                max_delta_s=max_delta)
        db.add(OnuTrafficHistory(
            onu_id=onu.id, in_octets=in_octets, out_octets=out_octets,
            in_bps=in_bps, out_bps=out_bps, sampled_at=now,
        ))
        written += 1
        if in_bps is not None or out_bps is not None:
            with_rate += 1

    # Sampler trafik TIDAK menulis olt.status/last_error: itu kolom kesehatan
    # OLT (sync/test_connection), bukan bukti dari bulkwalk trafik. Sebelumnya
    # baris ini menandai OLT "online" dan menghapus last_error hanya karena
    # trafik terbaca, menutupi kegagalan CLI/kesehatan.
    return {"onus_on_device": len(upload), "samples_written": written,
            "samples_with_rate": with_rate, "samples_partial_table": len(partial),
            "samples_serial_skipped": serial_skipped}


async def _points_by_onu(db: AsyncSession, onu_ids: list[int],
                         range_: TrafficHistoryRange) -> dict[int, list[OnuTrafficPoint]]:
    """Titik grafik untuk banyak ONU dalam SATU query histori.

    Satu-satunya tempat rumus titik histori ditulis: endpoint satuan
    dan batch sama-sama lewat sini, jadi titik per serial pada batch
    identik dengan endpoint satuan untuk data yang sama (jendela
    `since` dan keranjang date_bin yang sama, bukan salinan rumus).

    Rentang panjang diagregasi per keranjang waktu (rata-rata laju
    sampel yang lajunya diketahui; keranjang tanpa sampel tidak
    dibuat, keranjang yang semua sampelnya tanpa laju tetap null)
    supaya jumlah titik sebanding resolusi grafik, bukan jumlah
    sampel mentah. ONU tanpa baris pada rentang ini absen dari peta
    (pemanggil membacanya sebagai daftar kosong)."""
    if not onu_ids:
        return {}
    since = datetime.now(UTC) - RANGES[range_]
    bucket = HISTORY_BUCKETS[range_]
    points: dict[int, list[OnuTrafficPoint]] = {}
    if bucket is None:
        # Hanya kolom yang ditampilkan titik grafik (+ onu_id untuk
        # pengelompokan): entitas penuh ikut menarik counter octet
        # mentah per sampel tanpa dibaca.
        stmt = (
            select(OnuTrafficHistory.onu_id, OnuTrafficHistory.sampled_at,
                   OnuTrafficHistory.in_bps, OnuTrafficHistory.out_bps)
            .where(OnuTrafficHistory.onu_id.in_(onu_ids),
                   OnuTrafficHistory.sampled_at >= since)
            .order_by(OnuTrafficHistory.onu_id, OnuTrafficHistory.sampled_at)
        )
        for onu_id, at, in_bps, out_bps in await db.execute(stmt):
            points.setdefault(onu_id, []).append(
                OnuTrafficPoint(sampled_at=at, in_bps=in_bps, out_bps=out_bps))
        return points
    bin_ = func.date_bin(bucket, OnuTrafficHistory.sampled_at, EPOCH)
    stmt = (
        select(OnuTrafficHistory.onu_id, bin_.label("bucket"),
               func.avg(OnuTrafficHistory.in_bps),
               func.avg(OnuTrafficHistory.out_bps))
        .where(OnuTrafficHistory.onu_id.in_(onu_ids),
               OnuTrafficHistory.sampled_at >= since)
        .group_by(OnuTrafficHistory.onu_id, bin_)
        .order_by(OnuTrafficHistory.onu_id, bin_)
    )
    for onu_id, at, in_avg, out_avg in await db.execute(stmt):
        points.setdefault(onu_id, []).append(OnuTrafficPoint(
            sampled_at=at,
            in_bps=None if in_avg is None else int(round(float(in_avg))),
            out_bps=None if out_avg is None else int(round(float(out_avg)))))
    return points


def _require_range(range_: str) -> None:
    """Rentang di luar Literal router dijawab 422, bukan KeyError
    500 dari RANGES[range_] di _points_by_onu (pemanggil non-router)."""
    if range_ not in RANGES:
        from app.core.exceptions import ValidationAppError

        raise ValidationAppError(
            f"Rentang histori trafik tidak dikenal: '{range_}'")


async def history(db: AsyncSession, serial: str, range_: TrafficHistoryRange,
                  user: User) -> list:
    """Titik grafik untuk satu ONU. Scope OLT ditegakkan lewat repo yang sama dengan
    endpoint ONU lain: ONU milik Admin lain -> 404."""
    from app.core.exceptions import NotFoundError

    _require_range(range_)

    # Hanya id yang dibutuhkan: resolusi ramping satu kolom, bukan
    # baris detail sembilan join (semantik serial sama).
    onu_id = await onu_repo.get_onu_id_by_serial(db, serial, scope_olt_ids(user))
    if onu_id is None:
        raise NotFoundError(f"ONU {serial} not found")
    return (await _points_by_onu(db, [onu_id], range_)).get(onu_id, [])


async def history_batch(db: AsyncSession, serials: list[str],
                        range_: TrafficHistoryRange,
                        user: User) -> list[OnuTrafficHistoryBatchItem]:
    """Histori banyak ONU dalam maksimal dua statement: satu resolusi
    multi-serial ter-scope (`get_onu_ids_by_serials`) dan satu query
    histori untuk semua onu_id ter-resolusi (`_points_by_onu`),
    berapa pun serialnya (1 sampai 12). Bila tidak ada serial yang
    ter-resolusi, query histori dilewati dan statementnya satu.

    Hasil berurutan mengikuti serial unik pertama-terlihat; duplikat
    (termasuk varian huruf/spasi tepi yang kanonisnya sama, mengikuti
    semantik serial satuan) hanya muncul sekali dengan ejaan
    kemunculan pertamanya. Serial yang tidak ter-resolusi dalam scope
    pemanggil (tidak ditemukan, milik Admin lain, atau ambigu
    antar-OLT) menjawab titik kosong: batch tidak pernah gagal dan
    tidak membocorkan keberadaan karena satu serial."""
    _require_range(range_)
    # Cermin skema OnuTrafficHistoryBatchRequest (serials 1..12,
    # per item 1..50 karakter dan tidak kosong sesudah strip):
    # tanpa gerbang ini pemanggil non-router bisa mengirim daftar
    # tak terbatas yang menjadi klausa IN dan query histori sebesar
    # daftarnya, serial kosong menjadi titik kosong diam-diam, dan
    # item bukan-teks meledak AttributeError di normalize_serial.
    from app.core.exceptions import ValidationAppError

    if not isinstance(serials, (list, tuple)) \
            or not 1 <= len(serials) <= 12:
        raise ValidationAppError(
            "Daftar nomor seri batch harus berisi 1..12 serial")
    for serial in serials:
        if not isinstance(serial, str) or not 1 <= len(serial) <= 50 \
                or not serial.strip():
            raise ValidationAppError(
                "Nomor seri batch harus teks 1..50 karakter dan "
                "tidak boleh kosong")
    ordered: list[tuple[str, str]] = []
    seen: set[str] = set()
    for serial in serials:
        canonical = normalize_serial(serial)
        if canonical in seen:
            continue
        seen.add(canonical)
        ordered.append((serial, canonical))
    resolved = await onu_repo.get_onu_ids_by_serials(
        db, [canonical for _serial, canonical in ordered], scope_olt_ids(user))
    points = await _points_by_onu(db, list(resolved.values()), range_)
    return [OnuTrafficHistoryBatchItem(
                serial_number=serial,
                points=points.get(resolved[canonical], [])
                if canonical in resolved else [])
            for serial, canonical in ordered]
