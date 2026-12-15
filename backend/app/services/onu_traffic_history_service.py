"""Sampler + histori traffic per ONU (SNMP read-only, satu job per OLT).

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

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.payload_int import safe_float
from app.core.rbac import scope_olt_ids
from app.core.security import decrypt_credential
from app.core.serial import normalize_serial, require_serial
from app.drivers.transport.snmp import SnmpTransport, gather_cancel_on_error
from app.drivers.zte_c320 import (
    OID_ONU_SERIAL,
    _oid_suffix_ints,
    _serial_by_position,
    _snmp_int,
    _valid_position,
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


# Interval sampler efektif proses worker ini (putaran 305 C3):
# jadwal sampler dipasang sekali dari pengaturan boot sampai
# worker restart, tetapi batas delta sampler membaca
# pengaturan segar tiap siklus. Operator menurunkan interval
# 60 ke 1 menit membuat jendela _previous menyusut menjadi
# 240 detik selagi scheduler tetap menyampel tiap 60 menit:
# sampel sebelumnya tidak pernah ditemukan dan bps null pada
# semua sampel sampai restart. Satu potret boot untuk kedua
# pembaca; restart worker adalah titik berlakunya interval
# baru untuk jadwal dan delta sekaligus.
_boot_interval_minutes: int | None = None


def set_boot_traffic_interval(adv: dict) -> int:
    """Pasang interval boot dari pengaturan yang sama dengan
    jadwal sampler; dipanggil start_scheduler."""
    global _boot_interval_minutes
    _boot_interval_minutes = traffic_interval_minutes(adv)
    return _boot_interval_minutes


def effective_traffic_interval_minutes(adv: dict) -> int:
    """Interval yang benar-benar menjadwalkan sampler proses
    ini: potret boot bila sudah dipasang, parse segar hanya
    sebagai cadangan jalur tanpa scheduler (tes/panggilan
    langsung)."""
    if _boot_interval_minutes is not None:
        return _boot_interval_minutes
    return traffic_interval_minutes(adv)


async def _sample_max_delta_s(db: AsyncSession) -> int:
    """Batas jeda delta sampler siklus ini.

    Potret boot selalu menang atas pengaturan segar
    (effective_traffic_interval_minutes), dan worker selalu
    memasangnya lewat start_scheduler: membaca
    get_advanced_settings dari DB pada tiap siklus per OLT
    hanya membuang satu statement scalar yang hasilnya
    dibuang (putaran 318 E). Pengaturan hanya dibaca pada
    jalur cadangan tanpa potret boot."""
    if _boot_interval_minutes is not None:
        return max_delta_s_for(_boot_interval_minutes)
    from app.services.olt_service import get_advanced_settings

    adv = await get_advanced_settings(db)
    return max_delta_s_for(effective_traffic_interval_minutes(adv))


def traffic_interval_minutes(adv: dict) -> int:
    """Interval sampler traffic dari pengaturan lanjutan, satu definisi
    untuk scheduler dan perhitungan delta sampler.

    Nilai tersimpan hanya bisa masuk lewat API berbatas 1-60, tetapi
    baris pengaturan lama/suntingan manual bisa memuat bukan angka:
    int() mentah di sample_olt meledak ValueError dan job sampler
    di-retry sebagai galat internal pada setiap siklus. Nilai tak sah
    jatuh ke default, nilai di luar rentang dijepit ke batas schema,
    sama seperti interval scheduler lain."""
    raw = adv.get("traffic_sample_minutes", SAMPLE_INTERVAL_MINUTES)\
        if isinstance(adv, dict) else SAMPLE_INTERVAL_MINUTES
    value: int | None = None
    if isinstance(raw, bool):
        value = None
    elif isinstance(raw, int):
        value = raw
    elif isinstance(raw, float) and raw.is_integer():
        value = int(raw)
    elif isinstance(raw, str):
        # strict_int, bukan int() mentah (putaran 305 C7,
        # pola 272 C2): int() menerima "1_0" dan digit
        # Unicode sebagai interval sah diam-diam.
        from app.core.payload_int import strict_int

        value = strict_int(raw.strip())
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
    # Bentuk `not (0 < x <= max)`, bukan dua perbandingan terpisah:
    # NaN lolos keduanya (semua perbandingan NaN False) lalu
    # int(NaN) meledak ValueError, padahal dt tak terbaca adalah
    # laju tidak diketahui (putaran 175, paritas _bps LIVE).
    if not (0 < seconds <= max_delta_s):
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
    # Tepat separuh modulus dinilai reset juga (paritas _bps LIVE):
    # wrap sah sebesar itu dalam satu interval sampler tidak
    # kredibel dibanding reset agen.
    if delta >= modulus // 2:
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
    conflicted: set[tuple[int, int, int]] = set()
    for oid, value in await snmp.bulkwalk(base_oid):
        # _oid_suffix_ints menolak digit Unicode non-desimal yang lolos
        # str.isdigit() tetapi meledak di int(): satu suffix aneh tidak
        # boleh menggagalkan sampel seluruh OLT.
        suffix = _oid_suffix_ints(oid, base_oid, 2)
        if suffix is None:
            continue
        slot, port = decode_optical_ifindex(suffix[0])
        if not _valid_position(slot, port, suffix[1]):
            continue  # posisi mustahil hasil decode: bukan sampel ONU mana pun
        # Parse counter memakai disiplin _snmp_int driver, sama
        # dengan jalur LIVE (putaran 301 D7): int(str(value))
        # menerima "1_000", "+7", digit Unicode, dan OctetString
        # berteks digit dari agen rusak sebagai counter karangan,
        # lalu nilai itu tertulis ke histori dan bps dihitung
        # darinya. Sampler terlewat dari perbaikan 301 itu
        # (putaran 314 D314-1). Nilai bukan angka dilewati,
        # bukan menggagalkan seluruh OLT (kontrak fungsi ini).
        octets = _snmp_int(value)
        if octets is None:
            continue
        bits = counter_bits(value)
        if not 0 <= octets < (1 << bits):
            continue  # counter di luar lebarnya = nilai rusak, bukan sampel
        key = (slot, port, suffix[1])
        # Dua pon_ifindex mentah ter-decode ke posisi sama dengan
        # counter berbeda adalah konflik: posisi itu dikeluarkan
        # siklus ini, bukan counter terakhir menang diam-diam lalu
        # tertulis ke histori sebagai sampel karangan (putaran 83,
        # pola fetch_optical). Duplikat identik tetap satu sampel.
        if key in conflicted:
            continue
        if key in out and out[key] != (octets, bits):
            conflicted.add(key)
            out.pop(key, None)
        else:
            out[key] = (octets, bits)
    return out


async def _previous(db: AsyncSession, onu_ids: list[int], *,
                    since: datetime,
                    until: datetime | None = None) -> dict[int, object]:
    """Sampel terakhir per ONU sejak `since`: satu baris terbaru per
    onu_id dalam satu query, bukan N query.

    Batas bawah waktu (putaran 72 E): sampel sebelumnya yang lebih
    tua dari max_delta selalu menghasilkan bps None di delta_bps
    (seconds > max_delta_s), persis sama seperti tidak ada sampel
    sebelumnya, jadi membatasi pindaian ke jendela max_delta tidak
    mengubah hasil satu pun sambil membatasi pemilihan ke
    segelintir sampel per ONU alih-alih seluruh retensi histori.

    Batas atas until (putaran 204 E): pemilihan sampel terbaru
    membuat satu sampel ber-cap masa depan (jam miring)
    memenangkan pemilihan atas sampel sah terakhir dan membuat
    seconds negatif -> bps None pada tiap siklus sampai waktu
    nyata melewati cap itu. Sampel "sebelumnya" wajib mendahului
    sampel yang sedang ditulis, jadi until=now siklus ini
    membuang cap masa depan dari pemilihan tanpa mengubah
    pilihan di antara sampel sah. until=None mempertahankan
    bentuk lama untuk pemanggil/tes lama.

    Bentuk Postgres adalah probe lateral per ONU (putaran 228 E,
    pola probe lateral Graph Data putaran 147): DISTINCT ON atas
    ANY(armada) tidak berhenti pada baris pertama per ONU —
    Postgres memindai SELURUH sampel jendela lalu mengurutkan dan
    meng-Unique, jadi biayanya tumbuh mengikuti jumlah sampel
    jendela (interval sampler 60 menit = jendela 4 jam = belasan
    sampel per ONU). Terukur produksi 2026-12-09 pada TGR (2.092
    ONU): jendela 20 menit DISTINCT ON 183 ms (5.784 baris
    dipindai + Sort) melawan probe lateral 23-44 ms; jendela
    4 jam DISTINCT ON 190 ms (83.791 baris, sort tumpah ke disk)
    melawan lateral 24 ms. Probe lateral membaca tepat satu
    entri indeks (onu_id, sampled_at) mundur per ONU, jadi
    biayanya sebanding jumlah ONU, bukan jumlah sampel jendela.
    Hasilnya baris yang sama persis: sampel ber-sampled_at
    terbesar dalam [since, until) per ONU; seri sampled_at yang
    sama tidak terdefinisi urutannya pada kedua bentuk (sampler
    menulis satu baris per ONU per siklus). Sesi non-Postgres
    (fake tes) mempertahankan bentuk DISTINCT ON lama.

    Hanya kolom yang dibaca perhitungan delta: entitas penuh ikut
    menarik id per ONU tanpa dibaca. Baris hasil mendukung akses
    atribut per nama kolom seperti entitasnya."""
    if not onu_ids:
        return {}
    cols = (OnuTrafficHistory.onu_id, OnuTrafficHistory.sampled_at,
            OnuTrafficHistory.in_octets, OnuTrafficHistory.out_octets,
            OnuTrafficHistory.serial_number, OnuTrafficHistory.slot,
            OnuTrafficHistory.port, OnuTrafficHistory.onu_index)
    # ANY(array) satu bind parameter (core.db.id_in, putaran
    # 123): daftarnya seluruh ONU satu OLT pada tiap siklus
    # sampler 5 menit, dan bentuk IN-nya di-parse ulang serta
    # tidak pernah mengenai cache statement yang sama. Probe
    # lateral memakai bind array yang sama lewat unnest.
    from app.core.db import id_in, is_postgres_session

    if is_postgres_session(db):
        from sqlalchemy import BigInteger, bindparam, true
        from sqlalchemy.dialects.postgresql import ARRAY

        cand = select(func.unnest(bindparam(
            "prev_onu_ids", value=list(onu_ids),
            type_=ARRAY(BigInteger))).label("onu_id")).subquery()
        probe_stmt = select(*cols).where(
            OnuTrafficHistory.onu_id == cand.c.onu_id,
            OnuTrafficHistory.sampled_at >= since)
        if until is not None:
            probe_stmt = probe_stmt.where(
                OnuTrafficHistory.sampled_at < until)
        # Tiebreaker id (putaran 288): dua sampel satu ONU bisa
        # berbagi sampled_at (siklus sampler bertumpuk, diakui
        # _points_by_onu), dan tanpa penentu seri baseline delta
        # bisa memilih baris yang salah. Baris ber-id terbesar
        # adalah tulisan terakhir pada cap yang sama.
        probe = (probe_stmt
                 .order_by(OnuTrafficHistory.sampled_at.desc(),
                           OnuTrafficHistory.id.desc())
                 .limit(1).lateral("prev_probe"))
        stmt = (select(probe.c.onu_id, probe.c.sampled_at,
                       probe.c.in_octets, probe.c.out_octets,
                       probe.c.serial_number, probe.c.slot,
                       probe.c.port, probe.c.onu_index)
                .select_from(cand.join(probe, true())))
        return {row.onu_id: row for row in await db.execute(stmt)}
    stmt = (
        select(*cols)
        .where(id_in(db, OnuTrafficHistory.onu_id, onu_ids, "prev_onu_ids"),
               OnuTrafficHistory.sampled_at >= since)
        .order_by(OnuTrafficHistory.onu_id, OnuTrafficHistory.sampled_at.desc(),
                  OnuTrafficHistory.id.desc())
        .distinct(OnuTrafficHistory.onu_id)
    )
    if until is not None:
        stmt = stmt.where(OnuTrafficHistory.sampled_at < until)
    return {row.onu_id: row for row in await db.execute(stmt)}


async def sample_olt(db: AsyncSession, olt: Olt) -> dict:
    """Satu siklus sampler untuk satu OLT. Dipanggil handler job `sample_onu_traffic`."""
    snmp = SnmpTransport(str(olt.host), decrypt_credential(olt.snmp_community_enc, "Komunitas SNMP OLT"), olt.snmp_port, olt.snmp_version)
    # Walk sejajar (putaran 21, pola sama dengan LIVE): engine SNMP
    # dibuat per walk, jadi latensi siklus menjadi walk terlama
    # (terukur 0,7-0,9 detik per walk di WNG). Walk serial ikut
    # sejajar (putaran 66): posisi yang serial perangkatnya bukan
    # baris DB posisi itu (pertukaran/pindah belum teradopsi
    # metadata) dilewati, supaya histori dan baseline delta tidak
    # tertulis ke ONU pasangan yang salah.
    upload, download, serial_rows = await gather_cancel_on_error(
        _walk_table(snmp, OID_OLT_RX_OCTETS),   # OLT terima <- ONU = upload
        _walk_table(snmp, OID_OLT_TX_OCTETS),   # OLT kirim -> ONU = download
        snmp.bulkwalk(OID_ONU_SERIAL),
    )
    # Cap waktu diambil SESUDAH counter terbaca (putaran 314
    # D314-2, pola jalur LIVE putaran 21): cap sebelum walk
    # membuat sampled_at mengaku counter dibaca lebih awal
    # dari kenyataannya dan latensi walk (0,7-0,9 detik
    # terukur, bisa sampai batas walk pada agen lambat) ikut
    # terhitung ke jeda delta antar siklus, sehingga bps
    # bergeser mengikuti latensi yang berubah-ubah.
    now = datetime.now(UTC)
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
    max_delta = await _sample_max_delta_s(db)
    previous = await _previous(
        db, [onu.id for onu in onus.values()],
        since=now - timedelta(seconds=max_delta), until=now)

    # ONU yang hanya muncul di satu tabel (RX saja atau TX saja) sebelumnya dibuang
    # diam-diam: tidak ada baris, tidak ada jejak. Baris null sengaja TIDAK ditulis
    # (akan jadi "sampel sebelumnya" dan merusak delta berikutnya); sebagai gantinya
    # kasusnya dicatat di log worker supaya bisa dibedakan dari sampler yang berhenti.
    partial = sorted(
        (set(upload) | set(download)) & set(onus) - (set(upload) & set(download)))
    if partial:
        logger.warning(
            "sample_onu_traffic OLT %s: %d ONU hanya di satu tabel traffic: %s",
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
        if not device_serial or normalize_serial(device_serial)\
                != normalize_serial(onu.serial_number or ""):
            serial_skipped += 1
            continue
        out_octets, out_bits = upload[key]
        in_octets, in_bits = download[key]
        prev = previous.get(onu.id)
        in_bps = out_bps = None
        # Baseline hanya sah untuk identitas serial-posisi yang sama
        # (putaran 90): counter mengikuti entri posisi perangkat,
        # jadi sampel sebelum replace-sn/move adalah counter ONU
        # fisik atau posisi lain. Identitas berbeda atau tidak
        # diketahui (baris lama ber-NULL) memulai baseline baru:
        # bps jujur None pada sampel pertama identitas ini, bukan
        # lonjakan karangan dari delta lintas identitas.
        same_identity = prev is not None and (
            normalize_serial(getattr(prev, "serial_number", None))
            == normalize_serial(onu.serial_number or "")
            and getattr(prev, "slot", None) == key[0]
            and getattr(prev, "port", None) == key[1]
            and getattr(prev, "onu_index", None) == key[2])
        if same_identity:
            seconds = (now - prev.sampled_at).total_seconds()
            in_bps = delta_bps(int(prev.in_octets), in_octets, seconds, in_bits,
                               max_delta_s=max_delta)
            out_bps = delta_bps(int(prev.out_octets), out_octets, seconds, out_bits,
                                max_delta_s=max_delta)
        db.add(OnuTrafficHistory(
            onu_id=onu.id, in_octets=in_octets, out_octets=out_octets,
            in_bps=in_bps, out_bps=out_bps, sampled_at=now,
            serial_number=normalize_serial(onu.serial_number or ""),
            slot=key[0], port=key[1], onu_index=key[2],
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


def _safe_bps(value) -> int | None:
    """Bps bulat dari agregat tersimpan, atau None bila tidak
    terbaca (putaran 211, pola graph_data_service._safe_bps):
    rata-rata/jumlah NaN atau raksasa dari baris warisan
    membuat int(round(float(...))) melempar dan histori
    menjawab 500; nilai non-finite adalah celah jujur.
    Negatif dan di atas batas fisik satu ONU juga bukan
    pengukuran (putaran 271): sampler tidak pernah menulis
    laju di atas MAX_PLAUSIBLE_BPS, jadi agregat seperti itu
    hanya bisa baris warisan/suntingan manual dan titiknya
    celah, bukan lonjakan grafik palsu."""
    number = safe_float(value)
    if number is None or number < 0 or number > MAX_PLAUSIBLE_BPS:
        return None
    return int(round(number))


def _safe_bps_ratio(total, count) -> int | None:
    numerator = safe_float(total)
    denominator = safe_float(count)
    if numerator is None or not denominator or denominator < 0:
        return None
    return _safe_bps(numerator / denominator)


async def _points_raw_bucketed(db: AsyncSession, onu_ids: list[int],
                               since: datetime,
                               bucket: timedelta,
                               end: datetime | None = None) -> dict[int, list[OnuTrafficPoint]]:
    """Titik per ONU dari agregasi sampel mentah per keranjang.

    Jalur asal _points_by_onu, kini juga cadangan bila rollup
    tidak boleh melayani rentang (putaran 180 E).

    Batas atas [since, end) sama dengan jalur rollup dan seri
    Graph Data (_range_filter, putaran 204 E): tanpa batas atas,
    sampel ber-cap masa depan (jam device/sampler miring)
    muncul sebagai titik sesudah "sekarang" hanya pada jalur
    mentah, jadi titik yang sama bisa tampil atau hilang
    tergantung gerbang rollup, dan agregasi membaca sampel di
    luar rentang yang diminta. end=None mempertahankan bentuk
    lama untuk pemanggil/tes lama."""
    bin_ = func.date_bin(bucket, OnuTrafficHistory.sampled_at, EPOCH)
    # Tanpa ORDER BY di SQL (putaran 129 E): urutan (onu_id, bin)
    # memaksa Postgres mengurutkan seluruh sampel mentah rentang
    # (12 ONU 30 hari = 101.828 baris, external merge spill 4,2 MB)
    # sebelum GroupAggregate bisa berhenti, padahal yang perlu
    # terurut hanyalah titik hasil per ONU (<= 360 titik). Tanpa
    # ORDER BY planner memakai HashAggregate atas indeks
    # (onu_id, sampled_at) dan titiknya diurutkan di Python per
    # ONU: terukur produksi 2026-12-07, 30d/2h 186,2 -> 69,4 ms
    # dan 7d/30m 34,1 -> 25,8 ms, baris hasil identik (EXCEPT 0).
    # Plausibilitas per baris sebelum dirata-rata (putaran 288):
    # avg mentah atas campuran satu baris warisan 50 Gbps dan
    # sebelas sampel sah 10 Mbps menjawab sekitar 4 Gbps, dan
    # _safe_bps sesudah agregasi tidak menangkapnya karena hasil
    # campuran itu di bawah batas. Baris tak plausibel menjadi
    # NULL sebelum avg, cermin _value_exprs Graph Data.
    _in_ok = case(((OnuTrafficHistory.in_bps >= 0)
                     & (OnuTrafficHistory.in_bps <= MAX_PLAUSIBLE_BPS),
                    OnuTrafficHistory.in_bps))
    _out_ok = case(((OnuTrafficHistory.out_bps >= 0)
                      & (OnuTrafficHistory.out_bps <= MAX_PLAUSIBLE_BPS),
                     OnuTrafficHistory.out_bps))
    stmt = (
        select(OnuTrafficHistory.onu_id, bin_.label("bucket"),
               func.avg(_in_ok),
               func.avg(_out_ok))
        .where(OnuTrafficHistory.onu_id.in_(onu_ids),
               OnuTrafficHistory.sampled_at >= since)
        .group_by(OnuTrafficHistory.onu_id, bin_)
    )
    if end is not None:
        stmt = stmt.where(OnuTrafficHistory.sampled_at < end)
    points: dict[int, list[OnuTrafficPoint]] = {}
    for onu_id, at, in_avg, out_avg in await db.execute(stmt):
        points.setdefault(onu_id, []).append(OnuTrafficPoint(
            sampled_at=at,
            in_bps=_safe_bps(in_avg),
            out_bps=_safe_bps(out_avg)))
    return points


async def _points_via_rollup(db: AsyncSession, onu_ids: list[int],
                             since: datetime, end: datetime,
                             bucket_min: int) -> dict[int, list[OnuTrafficPoint]] | None:
    """Titik per ONU dari rollup 30 menit Graph Data (putaran 180 E).

    Bentuk mentah mengagregasi seluruh sampel rentang: batch 12 ONU
    30 hari membaca 102.300 baris indeks (terukur produksi
    2026-12-08: 393 ms dingin) padahal rollup menyimpan jumlah dan
    hitungan per bucket 30 menit yang sama persis (recompute memakai
    ekspresi nilai yang sama), jadi rata-rata per bucket tinggal
    jumlah dibagi hitungan atas baris rollup yang jauh lebih
    sedikit (17.280 baris, 114 ms bentuk heap; indeks penutup
    migrasi e2130a000032 membuatnya index-only).

    Kesetaraan dengan bentuk mentah dijaga tiga potong mentah
    terbatas, pola hibrida seri Graph Data (putaran 117 E):
    kepala [since, ceil_bucket(since)) mentah supaya sampel tepi
    awal rentang tidak hilang seperti pada seri armada, ekor
    [hi, end) mentah supaya bucket berjalan yang rollupnya belum
    segar tetap memuat sampel terbaru, dan ONU tak tercakup
    mentah penuh pada jendela rollup. Ketiga potong dan bagian
    rollup saling lepas pada (bucket, ONU) kecuali tepi bucket
    besar (2 jam) yang memang dijumlahkan kembali di tingkat
    luar dari jumlah/hitungan, jadi hasilnya identik dengan
    agregasi mentah penuh: bucket tanpa sampel tetap absen,
    bucket yang semua sampelnya tanpa laju tetap titik null.

    None berarti rollup tidak boleh melayani rentang ini
    (gerbang kotor/backfill, probe kosong, cakupan melewati
    plafon, atau hasil kosong yang tidak bisa dibedakan dari
    celah palsu): pemanggil jatuh ke agregasi mentah lama."""
    from sqlalchemy import union_all

    from app.services import graph_data_service as gd

    if not gd._is_postgres(db):
        return None
    if not await gd._rollup_gates(db, "traffic", since, end, onu_ids):
        return None
    uncovered = await gd._uncovered_onu_ids(db, "traffic", since, end,
                                            onu_ids)
    if uncovered is None:
        return None
    _lo, hi, _raw_min = await gd._rollup_probe(db, "traffic")
    ceil_start = gd._ceil_bucket(since)
    if hi is None or hi <= ceil_start:
        return None
    # Bucket rollup terakhir (hi) bisa parsial (sampel sesudah
    # refresh terakhir belum ter-rollup): rollup melayani sampai
    # hi, ekor mentah mengambil alih dari hi. hi >= end tidak
    # terjadi pada end=sekarang; bila terjadi, bucket berjalan
    # ikut rollup karena tidak ada sampel sesudah end.
    rollup_end = hi if hi < end else gd._ceil_bucket(end)
    parts = [gd._rollup_inner_stmt(db, "traffic", since, rollup_end,
                                   onu_ids, bucket_min,
                                   exclude_onu_ids=uncovered)]
    if ceil_start > since:
        parts.append(gd._raw_inner_stmt(db, "traffic", since, ceil_start,
                                        onu_ids, bucket_min))
    if uncovered:
        parts.append(gd._raw_inner_stmt(db, "traffic", ceil_start,
                                        rollup_end, uncovered, bucket_min))
    if hi < end:
        parts.append(gd._raw_inner_stmt(db, "traffic", hi, end,
                                        onu_ids, bucket_min))
    inner = union_all(*parts).subquery()
    stmt = (
        select(inner.c.onu_id, inner.c.bucket,
               func.sum(inner.c.sum_a), func.sum(inner.c.n_a),
               func.sum(inner.c.sum_b), func.sum(inner.c.n_b))
        .group_by(inner.c.onu_id, inner.c.bucket)
    )
    points: dict[int, list[OnuTrafficPoint]] = {}
    for onu_id, at, sum_a, n_a, sum_b, n_b in await db.execute(stmt):
        # sum(n) atas union kembali sebagai Decimal (sum bigint
        # Postgres adalah numeric): float() kedua sisi sebelum
        # dibagi, bukan hanya pembilangnya.
        points.setdefault(onu_id, []).append(OnuTrafficPoint(
            sampled_at=at,
            in_bps=_safe_bps_ratio(sum_a, n_a),
            out_bps=_safe_bps_ratio(sum_b, n_b)))
    # Hasil kosong dari rollup tidak bisa dibedakan dari celah
    # palsu (cakupan baru sebelum refresh berikutnya): jawab dari
    # mentah, pola _series_rows_with_source.
    return points or None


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
    end = datetime.now(UTC)
    since = end - RANGES[range_]
    bucket = HISTORY_BUCKETS[range_]
    points: dict[int, list[OnuTrafficPoint]] = {}
    if bucket is None:
        # Hanya kolom yang ditampilkan titik grafik (+ onu_id untuk
        # pengelompokan): entitas penuh ikut menarik counter octet
        # mentah per sampel tanpa dibaca.
        # Batas atas end yang sama dengan jalur berbucket/rollup
        # (putaran 204 E): rentang mentah tanpa batas atas ikut
        # mengembalikan sampel ber-cap masa depan sebagai titik
        # sesudah akhir rentang yang diminta.
        stmt = (
            select(OnuTrafficHistory.onu_id, OnuTrafficHistory.sampled_at,
                   OnuTrafficHistory.in_bps, OnuTrafficHistory.out_bps)
            .where(OnuTrafficHistory.onu_id.in_(onu_ids),
                   OnuTrafficHistory.sampled_at >= since,
                   OnuTrafficHistory.sampled_at < end)
            # Tiebreaker id: dua sampel satu ONU bisa berbagi
            # sampled_at (siklus sampler bertumpuk), dan tanpa
            # penentu seri urutan titik ber-cap sama bisa berganti
            # antar muat (pola signal_history repo).
            .order_by(OnuTrafficHistory.onu_id, OnuTrafficHistory.sampled_at,
                      OnuTrafficHistory.id)
        )
        for onu_id, at, in_bps, out_bps in await db.execute(stmt):
            # Titik mentah melewati _safe_bps yang sama dengan
            # jalur berbucket (putaran 288): baris warisan di atas
            # batas plausibel tampil sebagai celah, bukan lonjakan
            # mentah apa adanya.
            points.setdefault(onu_id, []).append(
                OnuTrafficPoint(sampled_at=at, in_bps=_safe_bps(in_bps),
                                out_bps=_safe_bps(out_bps)))
        return points
    bucket_min = int(bucket.total_seconds() // 60)
    bucketed: dict[int, list[OnuTrafficPoint]] | None = None
    if bucket_min >= 30 and bucket_min % 30 == 0:
        # Bucket kelipatan granularitas rollup (7d=30m, 30d=2h):
        # rollup melayani bila gerbangnya lolos, mentah bila tidak
        # (putaran 180 E). Bucket 48h=15m lebih halus dari rollup
        # dan tetap mentah.
        bucketed = await _points_via_rollup(db, onu_ids, since, end,
                                            bucket_min)
    if bucketed is None:
        bucketed = await _points_raw_bucketed(db, onu_ids, since, bucket,
                                              end=end)
    points = bucketed
    # Label bucket pertama dijepit ke awal rentang, sama seperti
    # seri agregat Graph Data (_clamp_first_bucket): bucket date_bin
    # pertama bisa berlabel sebelum `since` walau hanya berisi
    # sampel sejak `since`, dan sumbu grafik tidak boleh mengklaim
    # data sebelum rentang yang diminta (putaran 97). Nilai bucket
    # tidak berubah, hanya label waktunya. Urutan titik per ONU
    # ditegakkan di sini (SQL tidak lagi mengurutkan): jepitan
    # membaca titik pertama, jadi pengurutan mendahuluinya.
    for onu_points in points.values():
        onu_points.sort(key=lambda p: p.sampled_at)
        if onu_points and onu_points[0].sampled_at < since:
            onu_points[0] = onu_points[0].model_copy(
                update={"sampled_at": since})
    return points


def _require_range(range_: str) -> None:
    """Rentang di luar Literal router dijawab 422, bukan KeyError
    500 dari RANGES[range_] di _points_by_onu (pemanggil non-router).
    Nilai tak-terhash diperiksa tipenya dulu (`in` pada dict
    melempar TypeError) dan gema nilai dibatasi short_repr
    (putaran 142)."""
    if not isinstance(range_, str) or range_ not in RANGES:
        from app.core.exceptions import ValidationAppError, short_repr

        raise ValidationAppError(
            f"Unknown traffic history range: {short_repr(range_)}")


async def history(db: AsyncSession, serial: str, range_: TrafficHistoryRange,
                  user: User) -> list:
    """Titik grafik untuk satu ONU. Scope OLT ditegakkan lewat repo yang sama dengan
    endpoint ONU lain: ONU milik Admin lain -> 404."""
    from app.core.exceptions import NotFoundError

    _require_range(range_)
    canonical = require_serial(serial)

    # Hanya id yang dibutuhkan: resolusi ramping satu kolom, bukan
    # baris detail sembilan join (semantik serial sama).
    onu_id = await onu_repo.get_onu_id_by_serial(db, canonical, scope_olt_ids(user))
    if onu_id is None:
        raise NotFoundError(f"ONU {serial} not found")
    return (await _points_by_onu(db, [onu_id], range_)).get(onu_id, [])


async def history_batch(db: AsyncSession, serials: list[str],
                        range_: TrafficHistoryRange,
                        user: User) -> list[OnuTrafficHistoryBatchItem]:
    """Histori banyak ONU tanpa query per serial: satu resolusi
    multi-serial ter-scope (`get_onu_ids_by_serials`) dan satu
    pembacaan histori untuk semua onu_id ter-resolusi
    (`_points_by_onu`), berapa pun serialnya (1 sampai 12).
    Rentang bucket kelipatan 30 menit membaca rollup Graph Data
    bila gerbangnya lolos (probe dan anti-join cakupan ter-cache
    di graph_data_service), selain itu satu agregasi mentah.
    Bila tidak ada serial yang ter-resolusi, pembacaan histori
    dilewati.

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

    if not isinstance(serials, (list, tuple))\
            or not 1 <= len(serials) <= 12:
        raise ValidationAppError(
            "Batch serial number list must contain 1..12 serials")
    for serial in serials:
        if not isinstance(serial, str) or not 1 <= len(serial) <= 50\
                or not serial.strip()\
                or any(ord(c) < 32 or ord(c) == 127 for c in serial):
            raise ValidationAppError(
                "Batch Serial Number must be text of 1..50 characters and "
                "must not be empty")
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
