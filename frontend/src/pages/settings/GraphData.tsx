import { ChartLine } from "@phosphor-icons/react";
import { keepPreviousData, useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { ChartDot, ChartLiveRegion, ChartPopup, useChartHover } from "../../components/chartHover";
import { Confirm, Field, FilterStateNote, MetaItem, MetaSegments, cardGrid2, dashSr, orDashSr, filterInput, focusFirstVisible, formGrid2, input, onuCardNameLink, skeletonField, monoInput, skeletonTitle, blockBreak, errorText, legendRow, mutedText, mutedTextXs, strongInk, titleSm } from "../../components/crud";
import { sectionTitle } from "../../components/ui/KpiCard";
import { BytesText, ChartSkeleton, ErrorState, MasterListNote, NoticeBanner, PageTitle, PairedTime, StaleBanner, confirmedDownStatus, dropLabel, dropWhen, fmt1, fmtMbpsValue, fmtAgo, fmtDateTime, jakartaDayKey, nf, oltDownAdjective, oltLabelById, oltOptionLabel, oltTotalCapacity, onuDisplayName, onuStatusKey, pluralUnit, ponLabel, validRxDbm, vendorLabel, healthLatestAt, kindIs, normalizedCounts, roleIs, oltStatusIs } from "../../components/data";
import { HISTORY_GAP_MS, HISTORY_RANGE_MS, HISTORY_RANGES, TimeAxis, YAxis, YAxisSpacer, areaPath, axisTick, axisTickLabels, niceTop, segPoints, signalDomain, trafficTickLabels, type HistoryRange } from "../../components/onu/detail/shared";
import { Button } from "../../components/ui/button";
import { detailCardShell, insetCardShell } from "../../components/ui/Card";
import { EmptyState } from "../../components/ui/EmptyState";
import { OltKpiRow, OltKpiRowSkeleton } from "../../components/olt/OltKpiRow";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { PillTabs, pillTabId } from "../../components/ui/PillTabs";
import { OpticalBadge } from "../../components/ui/OpticalBadge";
import { StatusBadge } from "../../components/ui/StatusBadge";
import { SectionHeader } from "../../components/ui/SectionHeader";
import { SegmentedControl } from "../../components/ui/SegmentedControl";
import { buttonClass } from "../../components/ui/button";
import {
  ApiError, api, apiList, listTruncation, qs, type Olt, type OltDetail, type OnuRow, type Page,
  type TrafficHistoryPoint,
} from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { withinCodePoints } from "../../lib/formSchemas";
import { canonicalIdParam, canonicalPageParam } from "../../lib/pagination";

type Kind = "traffic" | "signal";
type Retention = { traffic: number; signal: number };
type Stat = { kind: Kind; rows: number; oldest_at: string | null; newest_at: string | null; size_bytes: number | null };
type DeleteByOlt = { olt_id: number; olt_name: string | null; deleted: Record<string, number>; total: number };
type DeleteResult = { deleted: Record<string, number>; total: number; by_olt?: DeleteByOlt[] };
type DeleteForm = { date_from: string; date_to: string; olt_id: string; deleted_olt_id: string; onu_serial: string };
/** Keadaan kartu hapus manual per jenis, diangkat ke halaman
 *  induk: tabpanel kondisional melepas GraphCard saat tab
 *  Charts aktif, jadi state lokal lama membuang tanggal,
 *  lingkup, dan hasil pratinjau yang diketik operator pada
 *  perjalanan Delete → Charts → Delete (putaran 285). */
type DeleteCardState = { form: DeleteForm; preview: DeleteResult | null; deleted: DeleteResult | null };
/* Identitas ONU berkualifikasi serial untuk nama aksesibel
   kartu grafik (putaran 328, pola pickLabelOf Configured):
   nama ONU boleh berulang antar-pelanggan, jadi tautan,
   grafik, dan tombol Coba lagi yang hanya menyebut nama
   tidak bisa dibedakan pembaca layar; serial tampil
   terlihat di subbaris kartu untuk mata. */
const onuLabelOf = (o: OnuRow) =>
  onuDisplayName(o) === o.serial_number ? o.serial_number : `${onuDisplayName(o)} (${o.serial_number})`;

const EMPTY_DELETE_STATE: DeleteCardState = {
  form: { date_from: "", date_to: "", olt_id: "", deleted_olt_id: "", onu_serial: "" },
  preview: null, deleted: null,
};

const DAYS = [0, 7, 14, 30, 60, 90, 180];
const META = {
  traffic: { title: "Traffic history" },
  signal: { title: "Signal history" },
} as const;
/* Format angka dan tanggal memakai nf dan fmtDateTime bersama dari
   components/data, sama seperti seluruh aplikasi. Ukuran byte juga
   bersama: formatBytes di components/data. Hari ini WIB memakai
   jakartaDayKey bersama, bukan format tanggal salinan lokal. */

/* Rentang grafik bersama Detail ONU (shared.tsx): pilihan, lebar
   jendela, dan ambang celah satu sumber. */
type ChartRange = HistoryRange;
type GraphSeries = { kind: string; range: string;
                     points: { sampled_at: string; download_bps: number | null;
                               upload_bps: number | null; rx_dbm: number | null;
                               // Seri signal: berapa ONU yang menyumbang
                               // rata-rata titik ini dari total ONU OLT.
                               // Opsional: server lama belum mengirimnya.
                               onu_measured?: number | null;
                               onu_total?: number | null }[] };
const RANGES = HISTORY_RANGES;
type Pt = { t: number; v: number | null };
type Series = { label: string; line: string; dot: string; swatch: string; points: Pt[] };

/** Grafik garis generik halaman ini: sumbu Y berlabel satuan, sumbu X
 *  waktu nyata (awal dan akhir rentang). Garis putus di nilai kosong dan
 *  di celah sampel yang panjang, tidak pernah digambar sebagai nol.
 *  Skala rapi memakai niceTop/axisTick bersama Detail ONU. Popup hover
 *  memakai hook bersama chartHover: waktu dan nilai tiap seri pada
 *  sampel terpilih, titik HTML bulat, dan pengumuman aria-live. */
function LineChart({ series, unit, lo, hi, gapMs, height = "h-44", fmtY = axisTick, emptyText, nullText, dropT, dropText, loading = false, domain, resetKey, label, band, compactTime = false }: {
  series: Series[]; unit: string; lo: number; hi: number; gapMs: number;
  /** Pita acuan nilai (mis. zone Baik signal -8 s/d -25 dBm dari
   *  bucket DECISIONS.md): digambar di belakang garis dan disebut di
   *  legenda serta nama grafik, supaya ambang baik tidak harus
   *  dihafal dari halaman Detail ONU. */
  band?: { lo: number; hi: number; label: string };
  /** Nama grafik pemiliknya (OLT atau ONU): halaman ini memasang
   *  belasan grafik, nama "Grafik Mbps" yang sama untuk semuanya
   *  membuat pembaca layar tidak bisa membedakan grafik mana yang
   *  sedang difokuskan. */
  label?: string;
  height?: string; fmtY?: (v: number) => string; emptyText: string;
  /** Titik ada di dalam jendela tetapi semua nilainya null
   *  (sampel tersimpan, lajunya belum diketahui: sampel
   *  pertama, counter reset, sampler berhenti): keadaan itu
   *  beda sebab dari belum ada sampel sama sekali, jadi
   *  teksnya beda (putaran 285). */
  nullText?: string;
  /** Cap waktu putus terakhir: garis penanda bertanggal (prototipe 16-17). */
  dropT?: number | null;
  /** Teks penanda putus yang sama dengan catatan di bawah kartu
      pemanggil: masuk ringkasan grafik supaya garis penandanya
      tidak hanya terbaca mata (putaran 209, setoken ringkasan
      grafik traffic Detail ONU). */
  dropText?: string;
  /** Sampel masih dimuat: skeleton berbentuk grafik, bukan teks polos. */
  loading?: boolean;
  /** Jendela waktu bersama rentang terpilih: tanpa ini tiap grafik kecil
   *  menskala sumbunya ke titik pertama-terakhirnya sendiri, sehingga ONU
   *  yang baru terdata 3 hari tampil seolah 30 hari penuh dan tidak bisa
   *  dibandingkan antar kartu. */
  domain?: { start: number; end: number };
  /** Identitas data atau rentang dari pemanggil: berubah berarti
   *  pilihan hover lama dibuang. */
  resetKey?: string;
  /** Grafik kecil per ONU: sumbu waktu compact (tick ganjil
   *  disembunyikan) supaya label bertanggal tidak bertabrakan
   *  di lebar plot kartu (putaran 279). */
  compactTime?: boolean;
}) {
  const unionTimesAll = [...new Set(series.flatMap((s) => s.points.map((p) => p.t)).filter(Number.isFinite))].sort((a, b) => a - b);
  const tStart = domain?.start ?? unionTimesAll[0] ?? 0;
  const tEnd = domain?.end ?? unionTimesAll[unionTimesAll.length - 1] ?? 0;
  const unionTimes = unionTimesAll.filter((t) => t >= tStart && t <= tEnd);
  const all = series.flatMap((s) => s.points.filter((p) => p.v !== null && Number.isFinite(p.t) && p.t >= tStart && p.t <= tEnd));
  const hover = useChartHover({
    times: unionTimes,
    tStart,
    tEnd,
    gapMs,
    resetKey: `${resetKey ?? unit}:${unionTimes.length}:${unionTimes[0] ?? ""}:${unionTimes[unionTimes.length - 1] ?? ""}:${lo}:${hi}`,
    label: label ?? `Chart ${unit}`,
  });
  if (all.length === 0) {
    if (loading) {
      return (
        <div>
          {/* Pengumuman memuatnya milik ChartSkeleton
              (role=status, putaran 324): salinan sr-only
              ganda di sini hanya mengulang teks yang sama. */}
          {/* Legenda signal ber-band membungkus dua baris di
              ponsel: skeletonnya ikut (putaran 151). */}
          <ChartSkeleton height={height} legendWrapMobile={!!band} />
        </div>
      );
    }
    /* Kosong setinggi blok grafik utuh (svg + sumbu + legenda)
       seperti cabang galat inset: py-8 lama (±84px) membuat inset
       agregat menyusut dari 220px dan baris Rx kartu kecil tidak
       sejajar antar kartu sebaris (putaran 125). Legenda signal
       ber-band membungkus dua baris di ponsel (+20px), jadi
       kosongnya ikut lebih tinggi di bawah lg (putaran 151). */
    return (
      <div className={`flex ${height === "h-28" ? "min-h-[9.75rem]" : band ? "min-h-[13.75rem] max-lg:min-h-[15rem]" : "min-h-[13.75rem]"} items-center justify-center px-2 text-center`}>
        <p className={mutedText}>{unionTimes.length > 0 && nullText ? nullText : emptyText}</p>
      </div>
    );
  }
  const span = hi - lo || 1;
  const x = (t: number) => (tEnd === tStart ? 50 : ((t - tStart) / (tEnd - tStart)) * 100);
  const y = (v: number) => 100 - ((v - lo) / span) * 100;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => hi - f * span);
  /* Sumbu traffic satu bahasa dummy Detail ONU: puncak 1000 ke
     atas berlabel Gbps, tick satu desimal (trafficTickLabels
     bersama). Bilangan bulat Mbps lama ("2500") beda bahasa dari
     grafik traffic Detail ONU (putaran 163). Hover dan legenda
     tetap Mbps seperti Detail ONU. */
  const gbps = unit === "Mbps" && hi >= 1000;
  const tickLabels = unit === "Mbps" ? trafficTickLabels(ticks, gbps) : (fmtY === axisTick ? axisTickLabels(ticks) : ticks.map((t) => fmtY(t)));
  /* Ketebalan garis token dummy: 2px, menipis 1,25px saat titik
     padat (>160), sama dengan grafik Detail ONU. Tetap 1,4px
     lama membuat agregat 48 titik lebih tipis dari dummy dan
     grafik kecil 1 bulan lebih tebal dari token padat. */
  const strokeW = Math.max(0, ...series.map((s) => s.points.filter((p) => p.v !== null && p.t >= tStart && p.t <= tEnd).length)) > 160 ? 1.25 : 2;
  const segments = (s: Series) => {
    const lines: { x: number; y: number }[][] = [];
    const dots: { x: number; y: number }[] = [];
    let current: { x: number; y: number }[] = [];
    let prevT: number | null = null;
    const flush = () => {
      if (current.length === 1) dots.push(current[0]);
      else if (current.length > 1) lines.push(current);
      current = [];
    };
    for (const p of s.points) {
      if (!Number.isFinite(p.t) || p.t < tStart || p.t > tEnd) { flush(); prevT = Number.isFinite(p.t) ? p.t : prevT; continue; }
      if (p.v === null || (prevT !== null && p.t - prevT > gapMs)) flush();
      if (p.v !== null) current.push({ x: x(p.t), y: y(p.v) });
      prevT = p.t;
    }
    flush();
    return { lines, dots };
  };
  // Segmen dihitung sekali per seri lalu dipakai garis, area, dan titik
  // tunggal: sebelumnya segments() dipanggil dua kali per seri per render.
  const segs = series.map((s) => segments(s));
  const selectedT = hover.idx !== null ? unionTimes[hover.idx] : null;
  const fmtValue = (v: number) => unit === "dBm"
    ? `${fmt1(v)} dBm`
    : `${fmtMbpsValue(v, v < 1 ? 2 : 1)} ${unit}`;
  const hoverRows = selectedT === null ? [] : series.map((s) => {
    const point = s.points.find((p) => p.t === selectedT);
    return {
      dot: s.swatch,
      label: s.label,
      value: point && point.v !== null ? fmtValue(point.v) : "—",
    };
  });
  const hoverTitle = selectedT === null ? "" : fmtDateTime(new Date(selectedT).toISOString());
  /* Ringkasan grafik untuk pembaca layar: satuan dan jumlah titik saja
     tidak memberi tahu isi grafiknya. Sebut rentang waktunya dan nilai
     terbesar tiap seri, sama seperti legenda dan sumbu yang terlihat. */
  /* Maks ringkasan dan legenda dihitung dari titik yang benar-benar
     digambar (di dalam jendela domain), sama dengan segmen garis:
     titik keranjang yang jatuh tepat sebelum awal jendela tidak
     boleh menaikkan maks legenda melebihi puncak kurva yang
     terlihat (putaran 207). */
  const drawnVals = (s: Series) => s.points
    .filter((p) => p.v !== null && Number.isFinite(p.t) && p.t >= tStart && p.t <= tEnd)
    .map((p) => p.v as number);
  const chartSummary = series.map((s) => {
    const vals = drawnVals(s);
    if (vals.length === 0) return `${s.label} has no data`;
    /* Seri signal menyebut nilai terendahnya juga seperti ringkasan
       grafik Detail ONU: untuk Rx dBm yang menentukan risiko putus
       adalah rata-rata terburuknya, bukan hanya yang tertinggi. */
    return unit === "dBm"
      ? `${s.label} highest ${fmtValue(Math.max(...vals))}, lowest ${fmtValue(Math.min(...vals))}`
      : `${s.label} max ${fmtValue(Math.max(...vals))}`;
  }).join(", ");
  const chartBreaks = segs.reduce((n, s) => n + Math.max(0, s.lines.length + s.dots.length - 1), 0);
  /* Jumlah titik dari unionTimes (cap waktu unik terdraw), bukan
     all yang menjumlahkan titik semua seri: grafik traffic 48
     bucket dua seri terumumkan "96 points" padahal sampelnya 48
     (putaran 253). */
  /* Nama svg ikut menyebut pemilik grafiknya (putaran 330):
     wadah hover memang berlabel pemilik, tetapi svg role=img
     di dalamnya adalah simpul tersendiri di pohon aksesibel,
     dan belasan kartu per ONU semuanya mengumumkan "Chart
     Mbps" yang sama tanpa menyebut ONU mana. */
  const chartLabel = `${label ?? `Chart ${unit}`}, ${fmtDateTime(new Date(tStart).toISOString())} to ${fmtDateTime(new Date(tEnd).toISOString())}, ${chartSummary}, ${nf.format(unionTimes.length)} ${pluralUnit("point", unionTimes.length)}, ${chartBreaks > 0 ? `line broken ${nf.format(chartBreaks)} ${pluralUnit("time", chartBreaks)} due to data gaps` : "no data gaps"}${band ? `, ${band.label} marked with a band on the chart` : ""}${dropText && dropT !== null && dropT !== undefined && dropT > tStart && dropT < tEnd ? `, drop marker: ${dropText}` : ""}`;
  /* Pita dijepit ke domain sumbu: zone Baik -8 s/d -25 pada domain
     -30 s/d -20 hanya sebagian yang terlihat, dan rect di luar
     viewBox tidak boleh menggeser skala. */
  const bandLo = band ? Math.max(lo, band.lo) : 0;
  const bandHi = band ? Math.min(hi, band.hi) : 0;
  const bandVisible = band !== undefined && bandHi > bandLo;
  return (
    <div>
      <div className="flex gap-2.5">
        {/* Satuan di atas tick seperti grafik Detail ONU (gaya dummy):
            sebelumnya satuan berdiri di bawah sumbu waktu sehingga dua
            halaman grafik membaca sumbu dengan urutan berbeda. */}
        <YAxis unit={gbps ? "Gbps" : unit} labels={tickLabels} heightClass={height} />
        <div className="flex min-w-0 grow flex-col">
          <div className={`flex ${height} flex-col`}>
            <YAxisSpacer unit={gbps ? "Gbps" : unit} />
            <div {...hover.containerProps} className="relative min-h-0 flex-1 touch-pan-y rounded-md outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
            <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="block h-full w-full" role="img"
                 aria-label={chartLabel}>
              {bandVisible && (
                <>
                  <rect x="0" y={y(bandHi)} width="100" height={y(bandLo) - y(bandHi)} className="fill-up" opacity="0.07" />
                  <line x1="0" x2="100" y1={y(bandLo)} y2={y(bandLo)} stroke="currentColor"
                        strokeWidth="0.4" strokeDasharray="3 2" className="text-up" opacity="0.55"
                        vectorEffect="non-scaling-stroke" />
                </>
              )}
              {ticks.map((t, i) => (
                <line key={i} x1="0" x2="100" y1={y(t)} y2={y(t)} stroke="currentColor"
                      strokeWidth="0.3" className="text-line-strong" vectorEffect="non-scaling-stroke" />
              ))}
              {dropT !== null && dropT !== undefined && dropT > tStart && dropT < tEnd && (
                <line x1={x(dropT)} x2={x(dropT)} y1="0" y2="100" stroke="currentColor"
                      strokeWidth="0.5" strokeDasharray="3 2" className="text-down"
                      vectorEffect="non-scaling-stroke" />
              )}
              {series.map((s, si) => (
                <g key={s.label}>
                  {/* Area terisi 12% sama seperti grafik Detail ONU dan LIVE:
                      garis polos membuat grafik agregat terasa lebih tipis
                      dan bahasanya beda dari grafik per ONU. */}
                  {segs[si].lines.map((pts, i) => (
                    <path key={`a${i}`} d={areaPath(pts)} className={s.dot} opacity="0.12" />
                  ))}
                  {segs[si].lines.map((pts, i) => (
                    <polyline key={i} points={segPoints(pts)} fill="none" stroke="currentColor" strokeWidth={strokeW}
                              className={s.line} vectorEffect="non-scaling-stroke" />
                  ))}
                </g>
              ))}
              {selectedT !== null && (
                <line x1={x(selectedT)} x2={x(selectedT)} y1="0" y2="100" stroke="currentColor"
                      strokeWidth="0.4" className="text-line-strong" vectorEffect="non-scaling-stroke" aria-hidden />
              )}
            </svg>
            {series.flatMap((s, si) => segs[si].dots.map((pt, i) => (
              <ChartDot key={`${s.label}-${i}`} xPct={pt.x} yPct={pt.y} className={s.swatch} />
            )))}
            {selectedT !== null && series.map((s) => {
              const point = s.points.find((p) => p.t === selectedT);
              return point && point.v !== null ? (
                <ChartDot key={s.label} xPct={x(selectedT)} yPct={y(point.v)} className={s.swatch} ring />
              ) : null;
            })}
            {selectedT !== null && (
              <>
                <ChartPopup xPct={x(selectedT)} title={hoverTitle} rows={hoverRows} />
                <ChartLiveRegion text={`${hoverTitle}, ${hoverRows.map((r) => `${r.label} ${r.value}`).join(", ")}`} />
              </>
            )}
            </div>
          </div>
          <TimeAxis tStart={tStart} tEnd={tEnd} compact={compactTime} />
        </div>
      </div>
      {/* Penanda legenda berupa segmen garis seperti ChartLegend Detail
          ONU, bukan kotak: seri yang digambar garis dibaca dari garis
          yang sama di legenda (putaran 54). */}
      {/* Legenda menyebut maks tiap seri seperti legenda Detail ONU:
          nama seri saja memaksa mata menebak puncak dari sumbu,
          padahal angka persisnya sudah dihitung ringkasan grafik. */}
      {/* Item legenda boleh membungkus di dalam dirinya
          (flex-wrap, putaran 538): span nama dan maks nowrap
          membuat min-content item legenda signal sekitar
          216px, dan inset agregat sebagai item grid tanpa
          min-w-0 menolak menyusut di bawah itu sehingga di
          lebar 390 inset 316px meluber 8px dari isi kartu,
          di 360 meluber 17px keluar kartu, dan di 320
          terpotong 37px di tepi layar. Inset agregat kini
          min-w-0 dan item legenda membungkus, jadi grafik
          menyusut mengikuti kartu di semua lebar ponsel. */}
      {/* Jarak baris legenda 6px setoken ChartLegend Detail ONU:
          4px lama satu-satunya legenda grafik rute fokus di
          bawah ritme saudaranya saat membungkus di ponsel
          (putaran 285). */}
      <div className={`mt-2 flex flex-wrap gap-x-4 gap-y-1.5 ${mutedTextXs}`}>
        {bandVisible && band && (
          <span className="inline-flex flex-wrap items-center gap-1.5">
            <span aria-hidden className="inline-block h-2.5 w-4 shrink-0 rounded-sm border border-up/50 bg-up/10" />
            {/* Kata dan satuan sans, angka mono: label band utuh
                mono lama memono-kan Zone Baik dan s/d (putaran
                163). Nilai dari prop band, bukan string label. */}
            <span className="whitespace-nowrap">Good Zone <span className="font-mono-num">{band.hi}</span> to <span className="font-mono-num">{band.lo}</span> dBm</span>
          </span>
        )}
        {series.map((s) => {
          const vals = drawnVals(s);
          return (
            <span key={s.label} className="inline-flex flex-wrap items-center gap-1.5">
              <span aria-hidden className={`inline-block h-0.5 w-4 shrink-0 rounded ${s.swatch}`} />
              {/* Kerning mati pada nama seri: pasangan gg semibold
                  12px ("Upload") bertabrakan glifnya di tangkapan
                  putaran 173; nama seri juga utuh satu baris seperti
                  segmen maks di sebelahnya. */}
              <span className="font-semibold whitespace-nowrap text-ink [font-kerning:none]">{s.label}</span>
              {vals.length > 0 && (unit === "dBm" ? (
                /* Legenda signal menyebut rentang rata-ratanya: maks
                   saja menyembunyikan seberapa buruk rata-rata Rx
                   pernah turun pada rentang ini. Kata maks/min dan
                   satuan sans, angka mono. */
                <span className="whitespace-nowrap">max <span className="font-mono-num">{fmt1(Math.max(...vals))}</span> · min <span className="font-mono-num">{fmt1(Math.min(...vals))}</span> dBm</span>
              ) : (
                <span className="whitespace-nowrap">max <span className="font-mono-num">{fmtMbpsValue(Math.max(...vals), Math.max(...vals) < 1 ? 2 : 1)}</span> {unit}</span>
              ))}
            </span>
          );
        })}
      </div>
    </div>
  );
}

/* Lebar keranjang agregat server per rentang (RANGES backend
 * graph_data_service: 1d 30 menit, 2d 60 menit, 1w 240 menit, 1m 720
 * menit). Ambang celah garis harus mengikuti lebar itu; ambang tetap
 * 5/15 menit membuat garis 1 bulan putus di setiap titik menjadi
 * deretan titik. Pengali 1,5 (putaran 285): bucket selaras epoch
 * berjarak persis satu bucket, jadi satu bucket hilang berjarak
 * dua bucket dan harus memutus garis; pengali 2,5 lama
 * menjembataninya diam-diam. */
const AGG_BUCKET_MS: Record<ChartRange, number> = {
  "24h": 30 * 60 * 1000,
  "48h": 60 * 60 * 1000,
  "7d": 240 * 60 * 1000,
  "30d": 720 * 60 * 1000,
};

/* Ambang celah grafik kecil per ONU (HISTORY_GAP_MS) tinggal di
 * shared.tsx, dipakai bersama Detail ONU. */

/* Warna seri sama dengan grafik Detail ONU dan LIVE: Download cobalt brand,
   Upload oranye token chart-up, supaya makna warna tidak berubah antar
   halaman. */
const trafficSeries = (points: TrafficHistoryPoint[]): Series[] => [
  {
    label: "Download", line: "text-brand", dot: "fill-brand", swatch: "bg-brand",
    points: points.map((p) => ({ t: Date.parse(p.sampled_at), v: p.in_bps === null ? null : p.in_bps / 1e6 })),
  },
  {
    label: "Upload", line: "text-chart-up", dot: "fill-chart-up", swatch: "bg-chart-up",
    points: points.map((p) => ({ t: Date.parse(p.sampled_at), v: p.out_bps === null ? null : p.out_bps / 1e6 })),
  },
];

/** Tab Grafik: agregat traffic dan signal per OLT dari endpoint
 *  /api/settings/graph-data/series (dihitung server dari seluruh ONU
 *  dalam cakupan), plus grafik kecil per ONU dari endpoint histori. */
/* Skeleton tab Grafik mencerminkan tata letak aslinya (bilah alat
   pemilih OLT dan rentang, kartu OLT berisi dua grafik inset,
   kepala bagian per ONU, grid kartu ONU): baris generik lama
   membuat seluruh halaman melompat saat data tiba, pola cermin
   yang sama dengan skeleton Dashboard putaran 110 (putaran 111). */
function GraphTabSkeleton({ withToolbar = true }: { withToolbar?: boolean }) {
  return (
    <div aria-busy>
      {/* Status memuat hanya untuk pembaca layar (pola skeleton
          Dashboard putaran 124): baris terlihat + mb-5 lama
          menyusutkan halaman ±44px saat data tiba (putaran 125). */}
      <p className="sr-only" role="status">Loading chart data…</p>
      {withToolbar && (
        /* gap-x-3 gap-y-4 mencerminkan bilah alat aslinya
           (putaran 193): celah baris bungkus 16px, bukan 12px
           yang membuat skeleton 4px lebih pendek dari bilah
           alat asli saat pemilih rentang membungkus. */
        <div className="mb-5 flex flex-wrap items-end gap-x-3 gap-y-4" aria-hidden>
          <div className="w-full sm:w-56">
            {/* Label setinggi baris label Field (18px) dan isian
                44px di bawah lg seperti filterInput aslinya
                (putaran 139). */}
            <div className="mb-1.5 h-[18px] w-10 bg-sunken" />
            <div className={skeletonField} />
          </div>
          {/* SegmentedControl nyata 48px di bawah lg (tombol
              min-h-11 + bantalan dan bingkai wadah), 44px di lg. */}
          <div className="h-12 w-full rounded-full bg-sunken sm:ml-auto sm:w-72 lg:h-11" />
        </div>
      )}
      <div className={detailCardShell} aria-hidden>
        {/* Bar judul setinggi baris teksnya: h2 text-lg 22px,
            h3 inset text-sm 18px (putaran 139). */}
        <div className="mb-4 h-[22px] w-52 bg-sunken" />
        <div className={cardGrid2}>
          {Array.from({ length: 2 }, (_, i) => (
            <div key={i} className={insetCardShell}>
              {/* mb-3 mengikuti h3 inset asli (putaran 169). */}
              <div className="mb-3 h-[18px] w-32 bg-sunken" />
              {/* Inset signal (i=1) ber-band: legendanya
                  membungkus dua baris di ponsel (putaran 151). */}
              <ChartSkeleton height="h-44" legendWrapMobile={i === 1} />
            </div>
          ))}
        </div>
        {/* Catatan kaki dan baris KPI kartu OLT ikut dicerminkan:
            tanpa keduanya kartu melompat turun sekitar 150px
            saat data tiba (putaran 119). */}
        <div className="mt-4">
          <div className="h-4 w-full max-w-2xl bg-sunken" />
          <div className="mt-1 h-4 w-64 max-w-full bg-sunken" />
          {/* Catatan kaki asli ±5 baris di mobile: dua bar lama
              membuat kartu melompat turun di ponsel (putaran 125). */}
          <div className="mt-1 h-4 w-full bg-sunken sm:hidden" />
          <div className="mt-1 h-4 w-full bg-sunken sm:hidden" />
          <div className="mt-1 h-4 w-40 bg-sunken sm:hidden" />
        </div>
        <OltKpiRowSkeleton flat className="mt-4" />
      </div>
      <div className="mt-6" aria-hidden>
        <div className="h-[22px] w-64 bg-sunken" />
        <div className="mt-1 h-[18px] w-72 bg-sunken" />
      </div>
      <div className="mt-4">
        <OnuGridSkeleton />
      </div>
    </div>
  );
}

/* Grid kartu ONU versi skeleton: bantalan dan tinggi area grafik
   sama dengan kartu aslinya (p-5 sm:p-6, grafik h-28) supaya baris
   kartu tidak bergeser saat sampel tiba. Kepala mencerminkan
   tautan nama 44px dan meta seri 16px, dan di bawah grafik ada
   slot catatan putus (sm ke atas) serta baris Rx: tanpa
   ketiganya kartu skeleton 120px lebih pendek dari aslinya
   (putaran 119). */
function OnuGridSkeleton() {
  return (
    <div className="grid gap-6 sm:grid-cols-2 xl:grid-cols-3" aria-hidden>
      {Array.from({ length: 3 }, (_, i) => (
        <div key={i} className={detailCardShell}>
          {/* mb-4 mencerminkan kepala kartu asli (mb-4): mb-3 lama
              membuat kartu skeleton 4px lebih pendek sehingga grid
              bergeser naik saat sampel tiba (putaran 305). */}
          <div className="mb-4">
            <div className="flex min-h-11 items-center">
              <div className={skeletonTitle} />
            </div>
            <div className="mt-0.5 h-4 w-48 bg-sunken" />
          </div>
          <ChartSkeleton height="h-28" />
          <div className="mt-2.5 hidden h-5 w-56 max-w-full bg-sunken sm:block" />
          {/* Baris Rx asli berpill OpticalBadge 22px: bar h-4
              lama membuat kartu 6px lebih pendek (putaran 151). */}
          <div className="mt-2.5 h-[22px] w-24 rounded-full bg-sunken" />
        </div>
      ))}
    </div>
  );
}

/* Skeleton tab Hapus mencerminkan dua kartu GraphCard (judul,
   grid meta, kotak retensi, form hapus manual). */
function DeleteTabSkeleton({ isSuperadmin }: { isSuperadmin: boolean }) {
  return (
    <div aria-busy>
      <p className="sr-only" role="status">Loading chart data…</p>
      <div className={cardGrid2} aria-hidden>
        {Array.from({ length: 2 }, (_, i) => (
          <div key={i} className={detailCardShell}>
            <div className="mb-4 h-[22px] w-36 bg-sunken" />
            {/* Butir MetaItem asli: label lh warisan 20px +
                mt-0.5 + nilai lh18 = 40px; Tertua/Terbaru
                ber-PairedTime 56px. Bar label h-3 + nilai h-5
                lama membuat grid 24px lebih pendek
                (putaran 151). */}
            <div className="mb-4 grid grid-cols-2 gap-x-4 gap-y-3">
              {Array.from({ length: 4 }, (_, j) => (
                <div key={j}>
                  <div className="h-5 w-20 bg-sunken" />
                  {j >= 2 ? (
                    <>
                      <div className="mt-0.5 h-[18px] w-28 bg-sunken" />
                      <div className="mt-0.5 h-4 w-20 bg-sunken" />
                    </>
                  ) : (
                    <div className="mt-0.5 h-[18px] w-24 bg-sunken" />
                  )}
                </div>
              ))}
            </div>
            {/* Kotak retensi asli: bantalan p-5 (40) + label 18 +
                mb-1.5 6 + isian 42 = 106px, isian mobile 44px
                menjadi 108px (putaran 139, 151). Peran
                non-Superadmin menambah nota mt-2 + baris text-xs
                (satu baris desktop, dua di mobile): bar tunggal
                lama membuat kartu Admin melompat (putaran 163). */}
            <div className="mb-4 rounded-xl bg-sunken p-5">
              <div className="mb-1.5 h-[18px] w-40 max-w-full rounded-sm bg-line" />
              <div className="h-[42px] rounded-md bg-line max-lg:h-11" />
              {!isSuperadmin && (
                <>
                  <div className="mt-2 h-4 w-3/4 rounded-sm bg-line" />
                  <div className="h-4 w-1/2 rounded-sm bg-line sm:hidden" />
                </>
              )}
            </div>
            <div className="h-[18px] w-28 bg-sunken" />
            {/* Form hapus manual utuh: dua tanggal berdampingan,
                lalu OLT, serial number, dan ID OLT terhapus selebar
                kartu, ditutup baris status + tombol Pratinjau.
                Cermin dua isian lama membuat kartu melompat
                ±300px saat form asli tiba (putaran 125). */}
            {/* Ritme antar-Field asli mb-3.5 (14px): mt-3 lama
                2px lebih pendek per baris isian (putaran 151).
                Isian ID OLT terhapus berpetunjuk "Hanya
                Superadmin." (mt-1.5 + 16px) ikut dicerminkan. */}
            {/* mt-4 mengikuti h3 "Hapus manual" mb-4 aslinya
                (putaran 169): mt-3 lama 4px lebih rapat.
                pb-3.5 mencerminkan margin bawah Field
                terakhir form asli (setiap Field mb-3.5,
                termasuk isian penutup): tanpa itu baris
                status skeleton hanya berjarak mt-4 dari
                isian terakhir, sedangkan aslinya 14 + 16px,
                jadi kartu skeleton 14px lebih pendek dan
                melompat turun saat data tiba di desktop
                maupun mobile (putaran 562). Bantalan,
                bukan margin: mb-3.5 di sini menyatu dengan
                mt-4 baris status di bawahnya (margin
                collapse) menjadi 16px saja, jadi kartu
                skeleton tetap 14px lebih pendek dari
                aslinya, terukur live putaran 584 desktop
                756 lawan 770px dan mobile 842 lawan
                856px, baris status y939 lawan y953 dan
                y998 lawan y1012. */}
            <div className={`mt-4 pb-3.5 ${formGrid2}`}>
              {Array.from({ length: 2 }, (_, j) => (
                <div key={j} className="max-sm:mt-3.5 first:max-sm:mt-0">
                  <div className="mb-1.5 h-[18px] w-24 bg-sunken" />
                  <div className={skeletonField} />
                </div>
              ))}
              {/* Isian ketiga (ID OLT terhapus) hanya Superadmin:
                  cermin tiga isian untuk Admin 102px terlalu
                  tinggi (putaran 163). */}
              {Array.from({ length: isSuperadmin ? 3 : 2 }, (_, j) => (
                <div key={j} className="mt-3.5 sm:col-span-2">
                  <div className="mb-1.5 h-[18px] w-32 bg-sunken" />
                  <div className={skeletonField} />
                  {j === 2 && <div className="mt-1.5 h-4 w-28 bg-sunken" />}
                </div>
              ))}
            </div>
            <div className="mt-4 flex min-h-8 items-center justify-between gap-3">
              <div className="h-4 w-48 max-w-full bg-sunken" />
              {/* Tombol Pratinjau ukuran md (42px, 44px mobile):
                  bar h-10 lama 2px lebih pendek (putaran 139). */}
              <div className="h-[42px] w-24 shrink-0 rounded-md bg-sunken max-lg:h-11" />
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function GraphCharts({ olts, oltsTruncated }: { olts: Olt[]; oltsTruncated: boolean }) {
  /* OLT, rentang, dan halaman hidup di alamat (whitelist
     {tab, olt, range, page} di induk): state lokal lama
     hilang pada refresh dan pulang dari tab Delete
     karena komponen ini terlepas pasang (putaran 283).
     Bawaan tetap OLT online pertama dan rentang 24h
     tanpa parameter. */
  const [params, setParams] = useSearchParams();
  const oltParamRaw = canonicalIdParam(params.get("olt"));
  const oltParam = oltParamRaw === "" ? null : Number(oltParamRaw);
  const rangeParam = params.get("range");
  const range: ChartRange = RANGES.some((r) => r.value === rangeParam) ? (rangeParam as ChartRange) : "24h";
  const rawPage = Number(params.get("page"));
  const onuPage = Number.isFinite(rawPage) && rawPage >= 1 ? Math.min(10000, Math.floor(rawPage)) : 1;
  /* Alamat dibangun dari whitelist {tab, olt, range,
     page} saja, bukan salinan parameter mentah: kunci
     asing tidak ikut terbawa penulisan berikutnya
     (putaran 283, semangat whitelist putaran 275). */
  const writeParams = (mutate: (p: URLSearchParams) => void) => {
    const p = new URLSearchParams();
    const tabRaw = params.get("tab");
    if (tabRaw === "delete" || tabRaw === "hapus") p.set("tab", "delete");
    if (oltParamRaw !== "") p.set("olt", oltParamRaw);
    if (range !== "24h") p.set("range", range);
    if (onuPage > 1) p.set("page", String(onuPage));
    mutate(p);
    setParams(p, { replace: true });
  };
  const setOltId = (v: number) => writeParams((p) => { p.set("olt", String(v)); p.delete("page"); });
  const setRange = (v: ChartRange) => writeParams((p) => { if (v === "24h") p.delete("range"); else p.set("range", v); });
  const setOnuPage = (v: number) => writeParams((p) => { if (v > 1) p.set("page", String(v)); else p.delete("page"); });
  // Bawaan OLT online pertama: membuka OLT tak terjangkau (urutan nama
  // menempatkannya pertama) menyambut operator dengan banner galat dan
  // grafik kosong padahal OLT sehat ada di daftar yang sama.
  /* OLT alamat di luar baris termuat daftar terpotong belum
     tentu hilang: vonisnya hanya dari daftar utuh (pola
     staleOlt tab Delete putaran 286). Daftar terpotong
     mempertahankan parameter alamatnya dan opsi cadangan
     select di bawah menampilkannya; OLT yang sungguh
     terhapus atau keluar cakupan dijawab galat jujur
     query detail, bukan diganti diam-diam ke OLT lain
     (putaran 323). */
  const oltId = oltParam !== null && (olts.some((o) => o.id === oltParam) || oltsTruncated)
    ? oltParam
    : olts.find((o) => oltStatusIs(o.status, "online"))?.id ?? olts[0]?.id ?? null;
  /* OLT di alamat yang tak lagi ada di daftar (terhapus
     atau cakupan dicabut) dikanonisasi ke OLT yang
     benar-benar tampil: alamat tidak boleh mengaku OLT
     lain dari grafiknya (putaran 283). */
  useEffect(() => {
    if (olts.length > 0 && oltParam !== null && oltId !== null && oltParam !== oltId) {
      writeParams((p) => { p.set("olt", String(oltId)); p.delete("page"); });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [olts, oltParam, oltId]);

  /* Tab Charts menyegar berkala semenit seperti halaman
     VPN dan TR-069: tanpa ini halaman NOC yang dibiarkan
     terbuka membekukan KPI, status ONU, dan ujung jendela
     grafik sehingga celah ekor sampler berhenti tidak
     pernah muncul (putaran 281). */
  const detail = useQuery({
    queryKey: ["olts", oltId, "detail"],
    queryFn: () => api<OltDetail>(`/api/olts/${oltId}/detail`),
    enabled: oltId !== null,
    refetchInterval: 60_000,
  });
  const onus = useQuery({
    queryKey: ["onus", { olt_id: oltId, graph: true, page: onuPage }],
    queryFn: () => api<Page<OnuRow>>(`/api/onus${qs({ olt_id: oltId ?? "", page: onuPage, size: 12 })}`),
    enabled: oltId !== null,
    /* Placeholder hanya dari OLT yang sama: daftar ONU OLT lama
       tidak boleh tampil di bawah judul OLT baru (putaran 289,
       pola F287-5). Ganti halaman dalam OLT sama tetap mulus. */
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] as { olt_id?: number | null } | undefined)?.olt_id === oltId ? prev : undefined,
    refetchInterval: 60_000,
  });
  const rows = onus.data?.items ?? [];
  /* Halaman lama yang kosong selagi OLT atau halaman baru dimuat
     tidak boleh tampil sebagai OLT tanpa ONU: gridnya tetap
     skeleton sampai data barunya tiba (pola TableCard
     putaran 133). */
  const onusPendingEmpty = onus.isPlaceholderData && rows.length === 0 && !onus.isError;
  /* Halaman di luar jangkauan (deep-link ?page=9999 atau total
     menyusut saat refetch) menjawab baris kosong ber-total >0:
     itu bukan OLT tanpa ONU. Selagi efek jepit di bawah
     memindahkan halaman, gridnya skeleton dan footer ditahan
     supaya tidak mengaku "Showing 0 to 24 of 30"
     (putaran 285). */
  const onusOutOfRange = rows.length === 0 && (onus.data?.total ?? 0) > 0 && !onus.isError;
  const onusLoading = onus.isPending || onusPendingEmpty || onusOutOfRange;
  // Total menyusut (ONU terhapus) tidak boleh meninggalkan halaman
  // kosong di luar halaman terakhir: jepit ke halaman terakhir dan
  // refresh halaman itu.
  const totalPages = Math.max(1, Math.ceil((onus.data?.total ?? 0) / 12));
  const page = Math.min(onuPage, totalPages);
  /* Placeholder adalah halaman sebelumnya pada OLT yang sama:
     totalnya bisa lebih kecil dari total kini (ONU baru
     terdaftar), jadi vonis jepit halaman tidak boleh menilai
     daftar basi itu, pola Speed Profile putaran 486. Tanpa
     penjaga ini tautan halaman terakhir yang sah dijepit
     mundur sebelum data kini tiba. */
  useEffect(() => {
    if (onus.data && !onus.isPlaceholderData && onuPage > totalPages) setOnuPage(totalPages);
  }, [onus.data, onus.isPlaceholderData, onuPage, totalPages]);
  // 404/403 tidak akan berubah dengan pengulangan (pola oltSync.ts):
  // retry global hanya memperpanjang skeleton dan memperbanyak 404.
  // Satu penjaga untuk histori per ONU dan seri agregat.
  const retryHistori = (count: number, e: Error) =>
    !(e instanceof ApiError && (e.status === 404 || e.status === 403)) && count < 2;
  // Satu request batch untuk 12 histori halaman ini (putaran 45
  // E-16): sebelumnya 12 request satuan membayar autentikasi dan
  // resolusi serial berulang. Bentuk per baris dipertahankan supaya
  // pemakai di bawah tidak berubah.
  const serials = rows.map((o) => o.serial_number);
  const trafficBatch = useQuery({
    queryKey: ["onu-traffic-history-batch", serials.join(","), range],
    queryFn: () => api<{ serial_number: string; points: TrafficHistoryPoint[] }[]>(
      "/api/onus/traffic/history/batch",
      { method: "POST", json: { serials, range } },
    ),
    enabled: serials.length > 0,
    retry: retryHistori,
    placeholderData: keepPreviousData,
    // Segar semenit seirama penyegaran berkala tab ini:
    // pindah halaman/rentang di dalam menit yang sama
    // tetap memakai cache (putaran 281).
    staleTime: 60_000,
    refetchInterval: 60_000,
  });
  const traffic = rows.map((o) => ({
    data: trafficBatch.data?.find((x) => x.serial_number === o.serial_number)?.points,
    isError: trafficBatch.isError,
    isFetching: trafficBatch.isFetching,
    isPending: trafficBatch.isPending,
    isPlaceholderData: trafficBatch.isPlaceholderData,
    refetch: trafficBatch.refetch,
  }));
  const seriesRange = range === "24h" ? "1d" : range === "48h" ? "2d" : range === "7d" ? "1w" : "1m";
  const oltTraffic = useQuery({
    queryKey: ["graph-series", "traffic", oltId, seriesRange],
    queryFn: () => api<GraphSeries>(`/api/settings/graph-data/series${qs({ kind: "traffic", range: seriesRange, olt_id: oltId ?? "" })}`),
    enabled: oltId !== null,
    retry: retryHistori,
    staleTime: 60_000,
    refetchInterval: 60_000,
    /* Seri agregat OLT lama tidak menjadi placeholder kartu
       berjudul OLT baru (putaran 289). */
    placeholderData: (prev, prevQuery) => prevQuery?.queryKey[2] === oltId ? prev : undefined,
  });
  const oltSignal = useQuery({
    queryKey: ["graph-series", "signal", oltId, seriesRange],
    queryFn: () => api<GraphSeries>(`/api/settings/graph-data/series${qs({ kind: "signal", range: seriesRange, olt_id: oltId ?? "" })}`),
    enabled: oltId !== null,
    retry: retryHistori,
    staleTime: 60_000,
    refetchInterval: 60_000,
    placeholderData: (prev, prevQuery) => prevQuery?.queryKey[2] === oltId ? prev : undefined,
  });
  const aggTraffic = useMemo(() => ({
    down: (oltTraffic.data?.points ?? []).map((p) => ({ t: Date.parse(p.sampled_at), v: p.download_bps === null ? null : p.download_bps / 1e6 })),
    up: (oltTraffic.data?.points ?? []).map((p) => ({ t: Date.parse(p.sampled_at), v: p.upload_bps === null ? null : p.upload_bps / 1e6 })),
  }), [oltTraffic.data]);
  const aggSignal = useMemo(
    // Bacaan Rx sah memakai validRxDbm bersama: rata-rata di luar
    // rentang sah dari backend lama jadi celah, bukan garis.
    () => (oltSignal.data?.points ?? []).map((p) => ({ t: Date.parse(p.sampled_at), v: validRxDbm(p.rx_dbm) ? p.rx_dbm : null })),
    [oltSignal.data],
  );
  /* Puncak skala dihitung sesudah jendela waktu di bawah, dari
     titik di dalam jendela itu saja (putaran 207). */
  const d = detail.data;
  /* Label tampil OLT berhost bila senama (putaran 319,
     kelas F318-1): pemilih di atas sudah membedakan OLT
     senama lewat oltOptionLabel, tetapi banner, judul
     kartu, dan label grafik di bawahnya lama memakai
     nama polos sehingga dua OLT senama tidak bisa
     dibedakan sesudah dipilih. */
  const oltDisplay = d ? oltLabelById(olts, d.id, d.name, oltsTruncated) : "";
  const onuCounts = normalizedCounts(d?.onu_by_status);
  const online = onuCounts.online ?? 0;
  const los = onuCounts.los ?? 0;
  // Jendela waktu bersama: ujungnya SEKARANG (atau titik terakhir bila jam
  // klien tertinggal), awalnya ujung dikurangi rentang terpilih. Ujung di
  // titik terakhir membuat data lama menempel di tepi kanan dan terbaca
  // sebagai data kini saat sampler berhenti; celah ekor harus terlihat.
  const RANGE_MS = HISTORY_RANGE_MS;
  const windowEnd = Math.max(
    Date.now(),
    ...aggTraffic.down.map((p) => p.t), ...aggSignal.map((p) => p.t),
    ...traffic.flatMap((q) => (q.data ?? []).map((p) => Date.parse(p.sampled_at))),
  );
  const chartDomain = windowEnd > 0 ? { start: windowEnd - RANGE_MS[range], end: windowEnd } : undefined;
  /* Skala sumbu dari titik yang digambar saja: titik keranjang
     tepat sebelum awal jendela tidak ikut menentukan puncak
     sumbu, sama seperti maks legenda (putaran 207). */
  const inDomain = (t: number) => !chartDomain || (t >= chartDomain.start && t <= chartDomain.end);
  // Cakupan rata-rata signal pada seluruh rentang terpilih: bila hanya
  // sebagian ONU yang terbaca, rata-ratanya tidak mewakili seluruh OLT
  // dan rentang cakupannya disebut apa adanya. Server lama tanpa field
  // ini tidak menampilkan apa pun (undefined bukan angka).
  /* Ekstrem cakupan hanya dari bucket di dalam jendela terdraw,
     sama seperti puncak dan domain (putaran 289): bucket tepat
     sebelum awal jendela tidak ikut menentukan catatan kaki. */
  const coveragePoints = (oltSignal.data?.points ?? []).filter((p) =>
    inDomain(Date.parse(p.sampled_at))
    && validRxDbm(p.rx_dbm)
    && typeof p.onu_measured === "number"
    && typeof p.onu_total === "number"
    && p.onu_total > 0);
  const partialCoverage = coveragePoints.filter((p) => (p.onu_measured as number) < (p.onu_total as number));
  /* Ekstrem cakupan dinilai dari rasio terukur/total,
     bukan jumlah mutlak: penyebut berubah antar-bucket
     (armada masa bucket), jadi 9 dari 10 adalah cakupan
     lebih tinggi dari 50 dari 100. Tertinggi dihitung
     dari seluruh titik termasuk bucket penuh, terendah
     dari bucket parsial (putaran 281). */
  const coverageRatio = (p: (typeof coveragePoints)[number]) => (p.onu_measured as number) / (p.onu_total as number);
  const signalPartial = partialCoverage.length
    ? {
        low: partialCoverage.reduce((a, p) => (coverageRatio(p) < coverageRatio(a) ? p : a)),
        high: coveragePoints.reduce((a, p) => (coverageRatio(p) > coverageRatio(a) ? p : a)),
      }
    : null;
  const trafficPeak = Math.max(0,
    ...aggTraffic.down.filter((p) => inDomain(p.t)).map((p) => p.v ?? 0),
    ...aggTraffic.up.filter((p) => inDomain(p.t)).map((p) => p.v ?? 0));
  /* Domain sumbu signal juga hanya dari bucket terdraw
     (putaran 253): satu bucket di luar jendela lama memperlebar
     domain dBm, memampatkan kurva terlihat dan menggeser pita
     Good Zone, kelas cacat yang sama dengan puncak traffic
     putaran 207. */
  const signalValues = aggSignal.filter((p) => inDomain(p.t)).map((p) => p.v).filter((v): v is number => v !== null);
  const [signalLo, signalHi] = signalValues.length
    ? signalDomain(Math.min(Math.min(...signalValues) - 2.5, -27.25), Math.max(Math.max(...signalValues) + 2.5, -24.75))
    : [-30, -20];
  /* Try Again bagian dalam tab Charts yang berhasil melepas
     keadaan galat atau banner basi dari DOM bersama tombol
     yang terfokus, jadi fokus jatuh ke body tepat saat
     bagiannya pulih (kelas cacat tab Charts putaran 507 dan
     tab Hapus putaran 512); pindah ke kontrol aktif pertama
     yang masuk akal di bagian itu, ditunda satu frame, dan
     hanya bila fokus sungguh sudah di body: Try Again yang
     gagal lagi masih tampil dan dipulihkan Button ke
     tombolnya sendiri sehingga tidak diganggu di sini.
     Bagian grafik agregat tidak punya kontrol sendiri
     sesudah pulih, jadi tujuannya pemilih OLT; bagian per
     ONU tujuannya tautan nama ONU pertama (atau ONU itu
     sendiri dari kartunya), dengan pemilih OLT sebagai
     cadangan bila gridnya kosong sesudah pulih
     (putaran 513). */
  const retryChartsSection = async (refetch: () => Promise<unknown>, selector: string) => {
    await refetch();
    requestAnimationFrame(() => {
      if (document.activeElement === document.body) {
        focusFirstVisible(selector);
        if (document.activeElement === document.body) focusFirstVisible("main select");
      }
    });
  };
  const retryDetail = () => retryChartsSection(() => detail.refetch(), "main select");
  const retryOltTraffic = () => retryChartsSection(() => oltTraffic.refetch(), "main select");
  const retryOltSignal = () => retryChartsSection(() => oltSignal.refetch(), "main select");
  const retryOnus = () => retryChartsSection(() => onus.refetch(), 'main article a[href^="/onu/"]');
  const retryTrafficBatch = () => retryChartsSection(() => trafficBatch.refetch(), 'main article a[href^="/onu/"]');

  if (olts.length === 0) {
    /* Keadaan kosong setingkat halaman: sebab plus satu aksi menuju
       OLT Management, bentuk EmptyState yang sama dengan tabel lain. */
    return (
      <EmptyState
        icon={<ChartLine size={22} aria-hidden />}
        message="No OLTs registered yet, so there are no charts to display."
        action={<Link to="/settings/olts" className={buttonClass("primary", "md")}>Add OLT</Link>}
      />
    );
  }
  return (
    <>
      {/* Pemilih OLT berlabel terlihat di atas isian seperti form
          hapus di tab sebelah: sebelumnya hanya aria-label, dan di
          mobile kotaknya menyusut mengikuti nama OLT terpendek
          sementara pemilih rentang di bawahnya selebar layar.
          items-end menyelaraskan dasar pemilih rentang dengan dasar
          select; margin bawah Field dinetralkan supaya sejajar.
          Celah baris bungkus 16px (gap-y-4, putaran 193)
          setoken bilah alat berlabel putaran 192: bilah ini
          berlabel (Field OLT di atas select), dan pemilih
          rentang yang membungkus ke baris sendiri di ponsel
          berjarak 12px lama menempel ke select di atasnya
          (tangkapan m-graph-data putaran 193). */}
      <div className="mb-5 flex flex-wrap items-end gap-x-3 gap-y-4">
        <div className="w-full sm:w-auto [&>div]:mb-0">
          <Field label="OLT">
            <select value={oltId ?? ""} onChange={(e) => setOltId(Number(e.target.value))}
                    className={`${filterInput} w-full sm:min-w-56`}>
              {/* OLT terpilih yang hilang dari daftar (terhapus atau
                  cakupan berubah selagi halaman terbuka) tampil
                  sebagai opsi cadangan: tanpa itu select mengaku
                  OLT pertama padahal grafik di bawahnya milik OLT
                  terpilih (pola opsi cadangan retensi di berkas
                  ini, putaran 129). */}
              {oltId !== null && !olts.some((o) => o.id === oltId) && (
                <option value={oltId}>OLT #{oltId}</option>
              )}
              {/* Label senama berhost seperti pemilih OLT lain
                  (putaran 312): nama polos lama membuat dua OLT
                  senama tidak bisa dibedakan di pemilih grafik
                  ini, dan daftar terpotong tidak bisa membuktikan
                  nama unik (putaran 313). */}
              {olts.map((o) => <option key={o.id} value={o.id}>{oltOptionLabel(olts, o, oltsTruncated)}</option>)}
            </select>
          </Field>
        </div>
        <div className="w-full sm:ml-auto sm:w-auto">
          <SegmentedControl label="Chart range" value={range} onChange={setRange} options={RANGES} className="flex w-full justify-between sm:inline-flex sm:w-auto" />
        </div>
      </div>

      {detail.isPending || (onus.isPending && !d) ? (
        <GraphTabSkeleton withToolbar={false} />
      ) : !d ? (
        <ErrorState message={`Failed to load charts: ${detail.error?.message ?? ""}`}
                    onRetry={retryDetail} retryBusy={detail.isFetching} />
      ) : (
        <>
          {/* Banner setingkat bagian berjarak 24px (mb-6, ritme
              putaran 167) ke kartu OLT di bawahnya, dan banner
              tak terjangkau memakai
              keluarga banner bersama (rounded-xl, semibold,
              sm:px-5): bentuk lama mb-4 tanpa semibold terbaca
              catatan kaki di atas kartu grafik (putaran 111). */}
          {detail.isError && <StaleBanner className="mb-6" onRetry={retryDetail} busy={detail.isFetching} />}
          {/* OLT nonaktif: status online-nya beku pada bacaan
              terakhir, bukan sambungan kini (putaran 315, pola
              Detail OLT putaran 272-273). Banner dan KPI di
              bawah menilai keadaan kini dari statusCurrent,
              bukan status beku itu. */}
          {!d.is_active ? (
            <NoticeBanner tone="neutral" role="status" className="mb-6">
              OLT {oltDisplay} is inactive.{" "}
              {d.last_sync_at
                ? `The charts below show stored history up to the last sync ${fmtDateTime(d.last_sync_at)} (${fmtAgo(d.last_sync_at)}); current ONU status is not known yet.`
                : "It has never synced. Current ONU status is not known yet."}
            </NoticeBanner>
          ) : !oltStatusIs(d.status, "online") && (
            <NoticeBanner tone="down" className="mb-6">
              OLT {oltDisplay} is {oltDownAdjective(d.status)}.{" "}
              {d.last_sync_at
                ? `The charts below show stored history up to the last sync ${fmtDateTime(d.last_sync_at)} (${fmtAgo(d.last_sync_at)}); current ONU status is not known yet.`
                : "It has never synced. Current ONU status is not known yet."}
            </NoticeBanner>
          )}
          <section className={`entrance ${detailCardShell}`}>
            <h2 className={`mb-4 ${sectionTitle}`}>
              <MetaSegments segments={[
                <span key="n" className="break-words">OLT {oltDisplay}</span>,
                /* Model kosong/spasi-saja dinyatakan strip
                   bersalinan sr-only seperti Dashboard dan OLT
                   Management, bukan segmen vendor berujung ruang
                   kosong (putaran 647). */
                <span key="v" className="whitespace-nowrap">{vendorLabel(d.vendor)} <span className="font-mono-num">{orDashSr(d.model, "model not read yet")}</span></span>,
              ]} />
            </h2>
            {/* Bantalan inset grafik p-5 sm:p-6 setoken ChartCard
                Detail ONU: inset p-4 sm:p-5 lama satu-satunya
                inset grafik yang 4px lebih sempit dari saudaranya
                di kedalaman sarang yang sama (putaran 135). */}
            <div className={cardGrid2}>
              <div className={`${insetCardShell} min-w-0`}>
                {/* Nama OLT sudah di h2 kartu dan aria-label grafik:
                    h3 inset cukup "Traffic" supaya nama yang sama
                    tidak berulang empat kali di satu kartu
                    (putaran 125). */}
                {/* mb-3 setoken kepala kartu grafik lain (CardHead,
                    ChartCard Detail ONU, kartu per ONU di bawah):
                    mb-2 lama 4px lebih rapat (putaran 169). */}
                <h3 className={`mb-3 ${titleSm}`}>Traffic</h3>
                {oltTraffic.isError && !oltTraffic.data ? (
                  /* Setinggi blok grafik utuh (svg h-44 + sumbu +
                     legenda 220px), bukan svg-nya saja: min-h-44
                     lama membuat inset menyusut 44px saat galat
                     menggantikan grafik (putaran 119). Distance isi
                     gap-3 setoken Empty/ErrorState bersama, bukan
                     gap-2 yang menempelkan tombol ke pesan; tinggi
                     blok tetap min-h, jadi tidak ada lompatan
                     (putaran 179, berlaku semua blok keadaan
                     grafik di halaman ini). */
                  <div className="flex min-h-[13.75rem] flex-col items-center justify-center gap-3 px-2 text-center">
                    <p className={errorText} role="alert">Failed to load OLT traffic history: {oltTraffic.error.message}</p>
                    <Button size="sm" aria-label={`Try Again loading OLT traffic history for ${oltDisplay}`} onClick={() => void retryOltTraffic()} busy={oltTraffic.isFetching}>Try Again</Button>
                  </div>
                ) : (
                  <>
                    {oltTraffic.isError && <StaleBanner onRetry={retryOltTraffic} busy={oltTraffic.isFetching} />}
                    {/* Data rentang lama selagi rentang baru dimuat
                        meredup seperti data lama TableCard: tanpa
                        penanda, garis lama terbaca sebagai rentang
                        yang baru dipilih (putaran 125). */}
                    <div aria-busy={oltTraffic.isPlaceholderData || undefined}
                         className={oltTraffic.isPlaceholderData ? "opacity-60 transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none" : "transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none"}>
                      {oltTraffic.isPlaceholderData && <span className="sr-only" role="status">Loading latest data…</span>}
                      {trafficPeak === 0 && !oltTraffic.isPlaceholderData && (aggTraffic.down.some((p) => p.v !== null && inDomain(p.t)) || aggTraffic.up.some((p) => p.v !== null && inDomain(p.t))) ? (
                        /* Semua sampel nol: garis rata menyatu sumbu
                           terbaca sebagai sumbu itu sendiri; keadaan
                           eksplisit yang sama dengan grafik kecil
                           per ONU (putaran 125). Penjaga some ikut
                           inDomain (putaran 253): sampel bukan-null
                           hanya di luar jendela berarti jendela ini
                           kosong, bukan "semua sampel 0". */
                        <div className="flex min-h-[13.75rem] flex-col items-center justify-center gap-3 px-2 text-center">
                          <ChartLine size={22} aria-hidden className="text-faint" />
                          <p className={mutedText}>All samples are 0 Mbps in this range.</p>
                          <div aria-hidden className="mt-1 w-full max-w-56 border-b border-line" />
                        </div>
                      ) : (
                        /* loading ikut placeholder: LineChart hanya
                           memakainya saat seri kosong, jadi rentang
                           lama tanpa sampel tampil skeleton, bukan
                           teks kosong yang menilai rentang baru
                           (putaran 133). */
                        <LineChart
                          label={`OLT traffic chart for ${oltDisplay}`}
                          unit="Mbps" lo={0} hi={niceTop(trafficPeak)} gapMs={AGG_BUCKET_MS[range] * 1.5}
                          loading={oltTraffic.isPending || oltTraffic.isPlaceholderData} domain={chartDomain}
                          resetKey={`olt-traffic:${oltId}:${range}`}
                          emptyText="No traffic samples yet. Wait for the next sync."
                          nullText="Traffic samples are stored but their rates are not known yet in this range."
                          series={[
                            { label: "Download", line: "text-brand", dot: "fill-brand", swatch: "bg-brand", points: aggTraffic.down },
                            { label: "Upload", line: "text-chart-up", dot: "fill-chart-up", swatch: "bg-chart-up", points: aggTraffic.up },
                          ]}
                        />
                      )}
                    </div>
                  </>
                )}
              </div>
              <div className={`${insetCardShell} min-w-0`}>
                <h3 className={`mb-3 ${titleSm}`}>Signal</h3>
                {oltSignal.isError && !oltSignal.data ? (
                  /* Setinggi blok grafik signal utuh: legenda
                     ber-band membungkus dua baris di ponsel
                     (+20px) (putaran 151). */
                  <div className="flex min-h-[13.75rem] flex-col items-center justify-center gap-3 px-2 text-center max-lg:min-h-[15rem]">
                    <p className={errorText} role="alert">Failed to load OLT signal history: {oltSignal.error.message}</p>
                    <Button size="sm" aria-label={`Try Again loading OLT signal history for ${oltDisplay}`} onClick={() => void retryOltSignal()} busy={oltSignal.isFetching}>Try Again</Button>
                  </div>
                ) : (
                  <>
                    {oltSignal.isError && <StaleBanner onRetry={retryOltSignal} busy={oltSignal.isFetching} />}
                    <div aria-busy={oltSignal.isPlaceholderData || undefined}
                         className={oltSignal.isPlaceholderData ? "opacity-60 transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none" : "transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none"}>
                      {oltSignal.isPlaceholderData && <span className="sr-only" role="status">Loading latest data…</span>}
                      <LineChart
                        label={`OLT signal chart for ${oltDisplay}`}
                        band={{ lo: -25, hi: -8, label: "Good Zone -8 to -25 dBm" }}
                        unit="dBm" lo={signalLo} hi={signalHi} gapMs={AGG_BUCKET_MS[range] * 1.5}
                        loading={oltSignal.isPending || oltSignal.isPlaceholderData} domain={chartDomain}
                        resetKey={`olt-signal:${oltId}:${range}`}
                        emptyText="No Rx samples yet. Wait for the next sync."
                        nullText="Rx samples are stored but no value is known yet in this range."
                        series={[
                          { label: "Average ONU Rx", line: "text-brand", dot: "fill-brand", swatch: "bg-brand", points: aggSignal },
                        ]}
                      />
                      {/* Catatan cakupan signal tinggal di catatan
                          kaki bawah grid (putaran 253): di dalam
                          inset signal ia membuat inset itu lebih
                          tinggi dari inset traffic sebaris dan
                          menyisakan ruang kosong menggantung di
                          bawah legenda traffic. */}
                    </div>
                  </>
                )}
              </div>
            </div>
            <p className={`mt-4 ${mutedTextXs}`}>
              The aggregate is calculated by the server from all ONUs on this OLT: traffic is the average rate per time bucket, and signal is the average Rx per time bucket. The small charts below show all ONUs on this OLT per page.
              {/* Penyebut onu_total adalah armada ONU terdaftar pada masa bucket itu (backend _fleet_by_bucket: dibuat sebelum akhir bucket dan belum terhapus pada awal bucket), bukan total aktif hari ini di ubin TOTAL ONU: GBB terbaca 269 melawan ubin 264 karena ONU yang terhapus sesudah bucket itu tetap terhitung di masanya. Keterangan "registered at the time" menyebut makna itu apa adanya tanpa mengubah angka backend (putaran 251). */}
              {/* Cakupan dari data placeholder adalah cakupan
                  rentang lama: catatan kaki ini di luar wadah
                  redup inset, jadi ia ditahan selagi rentang
                  baru belum tiba (putaran 285). */}
              {signalPartial && !oltSignal.isPlaceholderData && (
                <>
                  {" "}
                  {signalPartial.low.onu_measured === signalPartial.high.onu_measured && signalPartial.low.onu_total === signalPartial.high.onu_total
                    ? <>Average from <span className="font-mono-num">{nf.format(signalPartial.low.onu_measured as number)}</span> of <span className="font-mono-num">{nf.format(signalPartial.low.onu_total as number)}</span> {pluralUnit("ONU", signalPartial.low.onu_total as number)} registered at the time in this range.</>
                    : <>Average coverage in this range: lowest <span className="font-mono-num">{nf.format(signalPartial.low.onu_measured as number)}</span> of <span className="font-mono-num">{nf.format(signalPartial.low.onu_total as number)}</span> {pluralUnit("ONU", signalPartial.low.onu_total as number)} registered at the time, highest <span className="font-mono-num">{nf.format(signalPartial.high.onu_measured as number)}</span> of <span className="font-mono-num">{nf.format(signalPartial.high.onu_total as number)}</span> {pluralUnit("ONU", signalPartial.high.onu_total as number)} registered at the time.</>}
                </>
              )}
            </p>
            {/* Baris KPI OLT bersama Detail OLT (OltKpiRow): konteks
                jujur satu bahasa, flat karena ubin di dalam kartu OLT
                tidak membawa shadow sendiri (putaran 57). Kapasitas
                satu sumber oltTotalCapacity seperti Detail OLT
                (putaran 287): perkalian port kali default lama
                mengabaikan override max_onus per PON sehingga
                angka kapasitas di sini berbeda dari Detail OLT
                untuk OLT yang sama (putaran 311). */}
            <OltKpiRow
              className="mt-4"
              flat
              onuCount={d.onu_count}
              capacity={oltTotalCapacity(d)}
              online={online}
              los={los}
              unknown={normalizedCounts(d.onu_by_status).unknown ?? 0}
              statusOnline={d.is_active && oltStatusIs(d.status, "online")}
              temperatureC={d.temperature_c}
              lastSyncAt={d.last_sync_at}
              healthSyncAt={healthLatestAt(d.health_cli_at, d.health_snmp_at)}
            />
          </section>

          <section className="entrance mt-6">
            {/* Kepala bagian memakai SectionHeader bersama dengan
                description satu baris: pasangan h2 + p tulisan tangan
                lama adalah satu-satunya kepala bagian di rute fokus
                yang tidak memakai komponen itu (putaran 111).
                Distance ke grid 16px (mb-4) setoken kepala bagian
                lain sejak putaran 167. */}
            <SectionHeader title={`Charts per ONU on OLT ${oltDisplay}`} className="mb-4"
                           description={onus.isError && !onus.data ? "ONU list could not be loaded." : onus.data && !onusLoading ? "Open ONU Detail for its full history." : "Loading ONU list…"} />
            {onus.isError && onus.data && <StaleBanner className="mb-6" onRetry={retryOnus} busy={onus.isFetching} />}
            {/* Batch histori gagal menyegarkan tetapi data lama
                masih ada: satu banner basi di atas grid, grafik
                per ONU tetap tampil seperti grafik agregat.
                Bentuk lama mengganti 12 grafik dengan galat
                penuh pada kegagalan refetch sesaat
                (putaran 283). */}
            {trafficBatch.isError && trafficBatch.data && <StaleBanner className="mb-6" message="Traffic history refresh failed. The charts shown are the latest available." onRetry={retryTrafficBatch} busy={trafficBatch.isFetching} />}
            {onus.isError && !onus.data ? (
              <ErrorState message={`Failed to load ONU list: ${onus.error.message}`} onRetry={retryOnus} retryBusy={onus.isFetching} />
            ) : onusLoading ? (
              <>
                {/* Keterangan kepala bagian di atas sudah berbunyi
                    "Loading ONU list…" selama pending, jadi status
                    di sini cukup untuk pembaca layar dan grid
                    skeleton langsung menempati tempat grid aslinya. */}
                <p className="sr-only" role="status">Loading ONU list…</p>
                <OnuGridSkeleton />
              </>
            ) : rows.length === 0 ? (
              <EmptyState icon={<ChartLine size={22} aria-hidden />} message="No ONUs registered on this OLT yet." />
            ) : (
              /* Halaman lama selagi halaman baru dimuat meredup
                 seperti data lama TableCard: tanpa penanda, grid
                 halaman sebelumnya terbaca sebagai halaman yang
                 baru dipilih (putaran 125). */
              <div aria-busy={onus.isPlaceholderData || undefined}
                   className={`grid gap-6 sm:grid-cols-2 xl:grid-cols-3 ${onus.isPlaceholderData ? "opacity-60 transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none" : "transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none"}`}>
                {onus.isPlaceholderData && <p className="sr-only" role="status">Loading latest data…</p>}
                {rows.map((o, i) => {
                  const pts = traffic[i]?.data ?? [];
                  /* Puncak sumbu hanya dari titik terdraw
                     (putaran 253): titik keranjang sebelum awal
                     jendela lama menaikkan niceTop sehingga
                     kurva gepeng dan tidak cocok maks legenda
                     in-domain, kelas cacat traffic agregat
                     putaran 207. */
                  const peak = Math.max(0, ...pts.filter((p) => inDomain(Date.parse(p.sampled_at))).flatMap((p) => [(p.in_bps ?? 0) / 1e6, (p.out_bps ?? 0) / 1e6]));
                  const chartStale = !!traffic[i]?.isPlaceholderData && !!traffic[i]?.data;
                  /* Placeholder dengan titik lama yang seluruhnya
                     tanpa laju juga loading: teks kosongnya menilai
                     rentang baru padahal datanya belum tiba
                     (putaran 133). */
                  const chartLoading = !!traffic[i]?.isPending || (!!traffic[i]?.isPlaceholderData && !pts.some((p) => p.in_bps !== null || p.out_bps !== null));
                  /* Penanda putus hanya untuk putus terkonfirmasi
                     (putaran 317): status unknown/asing dengan
                     last_down_at lama bukan bukti ONU kini
                     putus sejak cap itu, jadi penanda dan
                     catatan merahnya tidak lahir darinya. */
                  const dropped = confirmedDownStatus(o.status) && o.last_down_at ? o.last_down_at : null;
                  const dropT = dropped ? Date.parse(dropped) : null;
                  return (
                    <article key={o.id} className={detailCardShell}>
                      {/* mb-4: kepala kartu ke isi 16px setoken
                          antar-blok kartu di berkas ini (dl mb-4,
                          kepala kartu retensi mb-4); mb-3 lama
                          satu-satunya kepala kartu 12px sehingga
                          grafik menempel 4px lebih rapat ke nama
                          ONU daripada blok lain di kartu yang
                          sama. */}
                      <div className="mb-4 flex items-start justify-between gap-3">
                        <div className="min-w-0">
                          {/* Nama adalah jalan utama ke Detail ONU: target sentuh
                              44px, bukan baris teks 18px (probe tangkapan 0100). */}
                          {/* Judul kartu 15px semibold satu keluarga
                              dengan judul kartu ONU Daftar ONU dan
                              pratinjau Detail OLT (putaran 109):
                              text-sm lama membuat nama ONU di kartu
                              grafik ini satu-satunya judul kartu ONU
                              yang 14px (putaran 111). */}
                          <Link to={`/onu/${o.id}`} aria-label={`${onuLabelOf(o)}: ONU details`}
                                className={onuCardNameLink}>
                            {/* Nama membungkus utuh, tidak terpotong
                                elipsis: clamp dua baris + title lama
                                menyembunyikan ekor nama sangat panjang
                                dari sentuh dan keyboard (putaran 213,
                                pola Configured putaran 212). Tanpa nama
                                jatuh ke serial number (onuDisplayName). */}
                            <span className={blockBreak}>{onuDisplayName(o)}</span>
                          </Link>
                          {/* Serial patah di tepi kartu, bukan elipsis
                              ber-title: sentuhan tidak punya tooltip
                              untuk memulihkan serial yang terpotong.
                              Segmen terpisah: label PON utuh dan
                              pemisah tidak ikut terpotong serial. */}
                          {/* Subbaris seri mt-0.5 setoken subbaris
                              seri kartu ONU lain (putaran 183);
                              bar seri skeleton grid ikut mt-0.5. */}
                          <MetaSegments className={`mt-0.5 font-mono-num ${mutedTextXs}`} segments={[
                            <span key="serial" className="break-words">{o.serial_number}</span>,
                            <span key="pon" className="whitespace-nowrap">{ponLabel(o.slot, o.port, o.onu_index)}</span>,
                          ]} />
                        </div>
                        <StatusBadge status={onuStatusKey(o)} reason={o.last_down_reason} withLabel={false} />
                      </div>
                      {traffic[i]?.isError && !traffic[i]?.data ? (
                        /* Galat histori tanpa data bukan "belum ada
                           sampel": keadaan jujurnya teks galat + coba
                           lagi (pola kartu optik Detail ONU), setinggi
                           area grafik supaya kartu tetap sejajar.
                           Galat dengan data lama tampil sebagai
                           grafik + banner basi di atas grid
                           (putaran 283). */
                        <div className="flex h-[9.75rem] flex-col items-center justify-center gap-3 px-2 text-center">
                          <p className={errorText} role="alert">Failed to load traffic history.</p>
                          <Button size="sm" aria-label={`Try Again loading traffic history for ${onuLabelOf(o)}`} onClick={() => void retryChartsSection(() => traffic[i]?.refetch() ?? Promise.resolve(), `main article a[href="/onu/${o.id}"]`)} busy={traffic[i]?.isFetching}>Try Again</Button>
                        </div>
                      ) : peak === 0 && !chartLoading && !chartStale && pts.some((p) => (p.in_bps !== null || p.out_bps !== null) && inDomain(Date.parse(p.sampled_at))) ? (
                        /* Semua sampel nol: garis rata di dasar sumbu terbaca
                           seperti sumbu itu sendiri. Keadaan jujurnya teks,
                           setinggi area grafik supaya kartu tetap sejajar. */
                        <div aria-busy={chartStale || undefined} className={`relative flex h-[9.75rem] flex-col items-center justify-center gap-3 px-2 text-center ${chartStale ? "opacity-60" : ""}`}>
                          <ChartLine size={22} aria-hidden className="text-faint" />
                          <p className={mutedText}>All samples are 0 Mbps in this range.</p>
                          {/* Garis dasar sumbu: area grafik tetap terbaca
                              sebagai grafik bernilai nol, bukan kartu rusak.
                              Dipaku ke dasar area grafik seperti sumbu X
                              kartu bergrafik (putaran 470): sebagai baris
                              tengah kelompok terpusat ia mengambang dan
                              menyisakan ±43px ruang mati di bawahnya
                              sebelum catatan putus, terbaca isi hilang
                              di tangkapan mobile. */}
                          <div aria-hidden className="absolute bottom-0 left-1/2 w-full max-w-56 -translate-x-1/2 border-b border-line" />
                        </div>
                      ) : (
                        <div aria-busy={chartStale || undefined}
                             className={chartStale ? "opacity-60 transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none" : "transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none"}>
                          {chartStale && <span className="sr-only" role="status">Loading latest data…</span>}
                          <LineChart
                            label={`Traffic chart for ${onuLabelOf(o)}`}
                            unit="Mbps" lo={0} hi={niceTop(peak)} gapMs={HISTORY_GAP_MS[range]} height="h-28" compactTime
                            loading={chartLoading}
                            resetKey={`onu-traffic:${o.serial_number}:${range}`}
                            emptyText="No traffic samples yet."
                            nullText="Samples are stored but their rates are not known yet."
                            series={trafficSeries(pts)} dropT={dropT} dropText={dropped ? `${dropLabel(o.status)} ${dropWhen(o.last_down_at as string)}` : undefined} domain={chartDomain}
                          />
                        </div>
                      )}
                      {/* Slot catatan putus dicadangkan setinggi satu baris
                          mulai sm supaya baris Rx sejajar antar kartu
                          sebaris; di mobile satu kolom slot kosong itu
                          hanya ruang mati, jadi disembunyikan. */}
                      {/* mt-2.5: gugus bawah kartu (legenda, catatan
                          putus, Rx) berjarak 6-8px lama terbaca
                          menempel melawan ritme antarblok 16px
                          kartu yang sama (putaran 253). */}
                      <p className={`mt-2.5 text-[11px] text-down ${dropped ? "" : "hidden sm:block sm:min-h-5"}`}>
                        {dropped ? (
                          <MetaSegments segments={[
                            <span key="d" className="whitespace-nowrap">{dropLabel(o.status)} <span className="font-mono-num">{dropWhen(o.last_down_at as string)}</span></span>,
                            /* Status unknown dan nilai asing berarti
                               keadaan kini belum diketahui: klaim
                               traffic kini 0 Mbps hanya untuk putus
                               terkonfirmasi atau ONU yang
                               dinonaktifkan operator (putaran 253,
                               disapu ke confirmedDownStatus bersama
                               putaran 315). */
                            ...(confirmedDownStatus(o.status) || kindIs(o.admin_state, "disabled") ? [<span key="t" className="whitespace-nowrap">current traffic <span className="font-mono-num">0</span> Mbps</span>] : []),
                          ]} />
                        ) : ""}
                      </p>
                      {/* Satu jalan ke Detail ONU: tautan nama di kepala
                          kartu. Tautan kaki "Buka Detail ONU" dibuang
                          putaran 20 supaya kartu tidak punya dua target
                          untuk aksi yang sama. */}
                      <p className={`mt-2.5 flex items-center gap-2 ${mutedTextXs}`}>
                        <span className={legendRow}>Rx <OpticalBadge dbm={o.rx_power_dbm} status={onuStatusKey(o)} /></span>
                      </p>
                    </article>
                  );
                })}
              </div>
            )}
            {onus.data && !onusOutOfRange && (
              /* Hitungan mengikuti halaman yang sedang tampil:
                 selagi halaman baru dimuat grid masih baris
                 halaman lama, jadi from/to memakai halaman
                 placeholder, bukan halaman tujuan (putaran 125).
                 Halaman di luar jangkauan tidak punya baris
                 tampil, jadi hitungannya mustahil dan footer
                 ditahan sampai jepitan mendarat (putaran 285).
                 Footer ikut meredup selagi halaman baru dimuat
                 (putaran 319): grid di atasnya sudah ber-aria-busy,
                 hitungan placeholder di sini lama mengaku hasil
                 halaman tujuan. */
              <PageFooter from={rows.length ? ((onus.isPlaceholderData ? onus.data.page : page) - 1) * 12 + 1 : 0}
                          to={((onus.isPlaceholderData ? onus.data.page : page) - 1) * 12 + rows.length}
                          total={onus.data.total} unit="ONU" busy={onus.isPlaceholderData}>
                {totalPages > 1 && <Pagination page={page} pages={totalPages} onPage={setOnuPage} label="Per-ONU chart pagination" />}
              </PageFooter>
            )}
          </section>
        </>
      )}
    </>
  );
}

function GraphCard({ kind, stat, retention, olts, oltsError, onRetryOlts, oltsFetching, oltsTruncated, isSuperadmin, state, setState }: {
  kind: Kind; stat: Stat | undefined; retention: Retention; olts: Olt[]; isSuperadmin: boolean;
  state: DeleteCardState;
  setState: (fn: (s: DeleteCardState) => DeleteCardState) => void;
  /** Daftar OLT gagal dimuat tanpa data: select OLT terdegradasi,
   *  kartu tetap bisa dipakai (hapus per tanggal/serial), pola
   *  FilterStateNote putaran 124 (putaran 125). */
  oltsError?: string | null; onRetryOlts?: () => void; oltsFetching?: boolean;
  /** Daftar OLT terpotong plafon master (putaran 286). */
  oltsTruncated?: { shown: number; total: number } | null;
}) {
  const qc = useQueryClient();
  const { form, preview, deleted } = state;
  const setPreview = (v: DeleteResult | null) => setState((s) => ({ ...s, preview: v }));
  const setDeleted = (v: DeleteResult | null) => setState((s) => ({ ...s, deleted: v }));
  const [confirm, setConfirm] = useState(false);
  // Retensi yang dipersingkat menunggu konfirmasi (DESIGN 13: aksi destruktif
  // wajib konfirmasi) sebelum disimpan; 0 = nonaktif, bukan pemersingkat.
  const [retentionConfirm, setRetentionConfirm] = useState<number | null>(null);
  /* Nilai retensi saat dialog konfirmasi dibuka (putaran
     291): dialog menilai perubahan bersamaan dari nilai
     server kini, bukan membisu menimpa nilai yang baru
     dipasang operator lain. */
  const [retentionBase, setRetentionBase] = useState<number | null>(null);
  /* Selagi dialog konfirmasi retensi terbuka, nilai retensi
     server disegar 15 detik: penilaian konflik dialog
     terhadap nilai 60 detik lama bisa melewatkan perubahan
     operator lain yang baru mendarat (putaran 295). */
  useEffect(() => {
    if (retentionConfirm === null) return;
    const iv = setInterval(() => { void qc.invalidateQueries({ queryKey: ["graph-data", "retention"] }); }, 15_000);
    return () => clearInterval(iv);
  }, [retentionConfirm, qc]);
  const [savedRetentionDays, setSavedRetentionDays] = useState<number | null>(null);
  const meta = META[kind];
  // Nilai retensi berjalan dari server bisa di luar daftar DAYS (mis.
  // diatur lewat API): opsi dinamis supaya select tidak tampil seolah
  // Nonaktif padahal retensi sebenarnya berjalan.
  const retentionDays = DAYS.includes(retention[kind])
    ? DAYS
    : [...DAYS, retention[kind]].sort((a, b) => a - b);
  // ID OLT terhapus (Superadmin) mengalahkan dropdown: dropdown tidak pernah
  // menampilkan OLT yang sudah dihapus, jadi tanpa ini historinya tidak bisa
  // dibersihkan manual.
  /* Lingkup hapus dalam kata untuk dialog konfirmasi
     (putaran 325): badan dialog lama hanya menyebut jumlah
     pratinjau, jadi lingkup yang akan terhapus (rentang
     tanggal, OLT atau semua OLT, serial ONU bila diisi)
     hanya terbaca dari form di belakang dialog. Nama OLT
     berkualifikasi host bila senama, pola label grafik tab
     sebelahnya; ID OLT terhapus disebut sebagai ID karena
     OLT-nya sudah tidak ada di daftar. */
  const deleteScope = `${form.date_from} to ${form.date_to}, ${
    form.deleted_olt_id
      ? `deleted OLT ID ${form.deleted_olt_id}`
      : form.olt_id
        /* Fallback cukup #id: awalan OLT di luar sudah ada,
           fallback OLT #id lama terbaca OLT OLT #id saat OLT
           terpilih di luar daftar termuat (putaran 647). */
        ? `OLT ${oltLabelById(olts, Number(form.olt_id), `#${form.olt_id}`, !!oltsTruncated)}`
        : "all OLTs in scope"
  }${form.onu_serial.trim() ? `, ONU serial ${form.onu_serial.trim()}` : ""}`;
  const payload = {
    kinds: [kind], date_from: form.date_from, date_to: form.date_to,
    olt_id: form.deleted_olt_id ? Number(form.deleted_olt_id)
      : form.olt_id ? Number(form.olt_id) : null,
    onu_serial: form.onu_serial.trim() || null,
  };
  /* Kedua kartu retensi berbagi satu kunci mutasi:
     selagi satu jenis menyimpan, select jenis lain ikut
     mati supaya PUT gabungannya tidak menimpa perubahan
     yang baru mendarat (putaran 281). */
  const retentionSaving = useIsMutating({ mutationKey: ["graph-retention"] }) > 0;
  const saveRetention = useMutation({
    mutationKey: ["graph-retention"],
    /* Baca ulang tepat sebelum PUT lalu gabungkan jenis ini
       ke nilai segar: potret render lama menimpa perubahan
       jenis lain dari tab lain diam-diam (putaran 273). */
    mutationFn: async (days: number) => {
      const fresh = await api<Retention>("/api/settings/graph-data/retention");
      return api<Retention>("/api/settings/graph-data/retention", {
        method: "PUT", json: { ...fresh, [kind]: days },
      });
    },
    onSuccess: (data) => {
      qc.setQueryData(["graph-data", "retention"], data);
      /* Penanda Saved hanya untuk nilai yang benar-benar hasil
         simpan ini (putaran 289, pola savedHost VPN putaran 287):
         perubahan dari tab lain sesudahnya tidak ikut mengaku. */
      setSavedRetentionDays(data[kind]);
      // Dialog konfirmasi retensi menutup sesudah simpan sukses, sama
      // seperti Confirm lain; selama berjalan busy dan galat tampil di
      // dalam dialog.
      setRetentionConfirm(null);
    },
  });
  /* Payload berjalan untuk penjaga hasil basi: isian form tetap
     bisa diubah selagi pratinjau berjalan, dan reset() pada
     change() tidak menghentikan onSuccess mutasi yang sedang
     terbang (Mutation.execute tetap memanggilnya sesudah
     retryer selesai). Tanpa penjaga ini pratinjau lingkup lama
     mendarat di form lingkup baru: tombol Hapus aktif dengan
     jumlah lama sementara eksekusinya menghapus lingkup baru
     (putaran 285). */
  const payloadRef = useRef(payload);
  payloadRef.current = payload;
  const samePayload = (a: typeof payload, b: typeof payload) =>
    a.date_from === b.date_from && a.date_to === b.date_to
    && a.olt_id === b.olt_id && a.onu_serial === b.onu_serial;
  const previewDelete = useMutation({
    mutationFn: (p: typeof payload) => api<DeleteResult>("/api/settings/graph-data/preview-delete", {
      method: "POST", json: p,
    }),
    // Hasil hapus lama dikosongkan: kalau tidak, baris status menampilkan
    // "N baris ditemukanM rows deleted." menempel tanpa pemisah.
    // Hasil pratinjau yang payload-nya sudah bukan payload form
    // sekarang dibuang: ia menilai lingkup yang sudah ditinggalkan.
    onSuccess: (result, p) => {
      if (!samePayload(p, payloadRef.current)) return;
      setPreview(result); setDeleted(null);
    },
  });
  const remove = useMutation({
    // confirm=true wajib di server: mutation ini hanya jalan dari dialog
    // konfirmasi sesudah pratinjau, jadi konfirmasinya eksplisit di sini.
    // Payload dikirim sebagai variabel mutasi (potret saat konfirmasi
    // ditekan), bukan closure render, supaya eksekusi selalu sama
    // persis dengan lingkup yang dipratinjau (putaran 285).
    mutationFn: (p: typeof payload) => api<DeleteResult>("/api/settings/graph-data/delete", {
      method: "POST", json: { ...p, confirm: true },
    }),
    onSuccess: (result) => {
      setConfirm(false);
      // Pratinjau dikosongkan dan angka HASIL tampil: kalau pratinjau lama
      // dipertahankan, halaman terlihat seperti data masih ada (dan tombol Hapus
      // masih aktif padahal data sudah terhapus).
      setPreview(null);
      setDeleted(result);
      qc.invalidateQueries({ queryKey: ["graph-data", "stats"] });
      /* Grafik tab Charts ikut dibatalkan: seri agregat
         dan batch histori yang masih segar di cache lama
         menampilkan sampel yang baru dihapus seolah
         masih ada (putaran 281). */
      qc.invalidateQueries({ queryKey: ["graph-series"] });
      qc.invalidateQueries({ queryKey: ["onu-traffic-history-batch"] });
      // Tombol Hapus ikut hilang bersama pratinjau yang dikosongkan:
      // tanpa ini pemulihan fokus dialog menunjuk tombol yang sudah
      // tidak ada dan fokus jatuh ke body. Pratinjau tetap ada.
      requestAnimationFrame(() => document.getElementById(`graph-preview-${kind}`)?.focus());
    },
  });
  const change = (key: keyof DeleteForm, value: string) => {
    setState((s) => ({ form: { ...s.form, [key]: value }, preview: null, deleted: null }));
    // Banner galat pratinjau/hapus lama tidak boleh menetap
    // selagi form dikoreksi: ia terbaca sebagai penilaian atas
    // nilai yang baru diubah (putaran 125).
    previewDelete.reset();
    remove.reset();
  };
  // Fokus tujuan klik Pratinjau yang terhalang (tanggal kurang atau
  // rentangnya tidak sah): isian tanggal pertama yang bermasalah.
  const dateFromRef = useRef<HTMLInputElement>(null);
  const dateToRef = useRef<HTMLInputElement>(null);

  // Rentang tidak sah dicegah di klien dengan kalimat yang sama seperti
  // backend: sebelumnya Pratinjau tetap aktif dan galat baru muncul
  // sesudah permintaan terkirim.
  const today = jakartaDayKey(Date.now()) ?? "";
  /* Backend membatasi rentang hapus 366 hari inklusif per
     panggilan (MAX_DELETE_DAYS): rentang lebih panjang lama
     lolos ke pratinjau lalu ditolak galat umum sesudah
     kirim (putaran 269). */
  const spanDays = form.date_from && form.date_to && form.date_from <= form.date_to
    ? Math.round((Date.parse(`${form.date_to}T00:00:00Z`) - Date.parse(`${form.date_from}T00:00:00Z`)) / 86400000) + 1
    : 0;
  const dateError = form.date_from && form.date_to && form.date_from > form.date_to
    ? "The start date must not be after the end date."
    : form.date_to && today && form.date_to > today
      ? "The end date must not be in the future."
      : spanDays > 366
        ? "The delete range is at most 366 days per call. Split longer ranges per year."
        : "";
  /* ID OLT terhapus mengalahkan select OLT di payload: tanpa
     pernyataan itu select mengaku lingkup OLT terpilih padahal
     pratinjau berjalan untuk ID terhapus, dan ID 0 terkirim
     menjadi galat umum backend (putaran 265). */
  /* Batas bigint backend (IdInt): ID digit raksasa lama
     lolos cek < 1 lalu ditolak 422 umum; Number-nya bahkan
     kehilangan presisi (putaran 267). */
  /* Batas aman Number, bukan bigint penuh: payload mengirim
     Number(id), jadi id di atas 2^53 kehilangan presisi dan
     terkirim sebagai angka lain yang ditolak backend
     (putaran 273). */
  const deletedOltError = form.deleted_olt_id !== ""
    && (BigInt(form.deleted_olt_id) < 1n || BigInt(form.deleted_olt_id) > 9007199254740991n)
    ? "Deleted OLT ID must be 1 or greater and not too large."
    : "";
  /* Serial cerminan require_serial backend jalur baca:
     maks 50 karakter dan tanpa kontrol (pola serial
     perangkat sengaja tidak ditegakkan backend di jalur
     baca, jadi tidak ditegakkan di sini). Serial berisi
     spasi saja lama menjadi null diam-diam sehingga
     pratinjau mengaku lingkup satu ONU padahal berjalan
     untuk semua ONU dalam cakupan (putaran 267). */
  const serialError = form.onu_serial !== "" && form.onu_serial.trim() === ""
    ? "Enter a Serial Number or clear the field: spaces alone do not limit the delete to one ONU."
    : !withinCodePoints(50)(form.onu_serial.trim())
      ? "Serial Number must be at most 50 characters."
      : /[\u0000-\u001f\u007f]/.test(form.onu_serial)
        ? "Serial Number must not contain control characters."
        : "";
  /* OLT terpilih yang hilang dari daftar termuat (terhapus
     atau cakupan Admin dicabut selagi form terbuka) pasti
     dijawab 404 backend untuk Admin: tahan pratinjau di
     isiannya. Superadmin tetap boleh menyentuh histori OLT
     terhapus lewat id itu, dan Deleted OLT ID mengalahkan
     select ini (putaran 273). */
  /* OLT di luar baris termuat daftar terpotong belum tentu
     basi (putaran 286): vonisnya hanya dari daftar utuh. */
  const staleOlt = !isSuperadmin && !oltsError && !oltsTruncated && form.deleted_olt_id === "" && form.olt_id !== ""
    && !olts.some((olt) => String(olt.id) === form.olt_id);
  const staleOltError = staleOlt
    ? "This OLT is no longer available. Select another OLT or All OLTs in scope."
    : "";

  /* PUT retensi mengirim kedua jenis sekaligus dan backend
     hanya menerima daftar hari tetap: nilai jenis lain di
     luar daftar (warisan API lama) membuat simpan apa pun
     ditolak 422 umum. Tahan select-nya dengan sebab
     terlihat; jenis ini sendiri yang di luar daftar tetap
     bisa diperbaiki dari sini (putaran 269). */
  const otherKind: Kind = kind === "traffic" ? "signal" : "traffic";
  const legacyOther = !DAYS.includes(retention[otherKind]) ? retention[otherKind] : null;

  const changeRetention = (days: number) => {
    if (legacyOther !== null) return;
    // Penanda "Tersimpan" dan galat simpan lama dibersihkan
    // sebelum pilihan baru dinilai: penanda lama di samping
    // dialog konfirmasi terbaca seolah pilihan baru sudah
    // tersimpan (putaran 125).
    saveRetention.reset();
    setSavedRetentionDays(null);
    // Mempersingkat = data lama ikut terhapus: retensi baru > 0 dan lebih
    // ketat dari yang berjalan (termasuk dari nonaktif ke jumlah hari).
    const stricter = days > 0 && (retention[kind] === 0 || days < retention[kind]);
    if (stricter) { setRetentionBase(retention[kind]); setRetentionConfirm(days); }
    else saveRetention.mutate(days);
  };

  return (
    <section data-graph-kind={kind} className={`entrance w-full overflow-hidden ${detailCardShell}`}>
      <div className="mb-4 flex items-center gap-3">
        <h2 className={sectionTitle}>{meta.title}</h2>
      </div>

      {/* Antar-blok dalam kartu 16px (mb-4) setoken KPI kartu OLT
          di tab sebelahnya: mb-5 lama 20px satu-satunya di kartu
          fokus (putaran 169). */}
      <dl className="mb-4 grid grid-cols-2 gap-x-4 gap-y-3">
        <MetaItem label="Rows" mono>{stat ? nf.format(stat.rows) : dashSr("row count not read yet")}</MetaItem>
        {/* Label pendek supaya tidak membungkus dua baris di grid 2 kolom
            mobile dan nilai Ukuran tetap sejajar dengan nilai Baris. */}
        {/* Byte persis ikut terbaca pembaca layar: formatBytes
            membulatkan, dan ukuran persis menentukan keputusan hapus. */}
        {/* Byte persis di title untuk hover desktop, satu bentuk
            dengan traffic VPN: salinan sr-only saja tidak terjangkau
            mata (putaran 93). */}
        {/* BytesText membawa mono angka dan sans satuan sendiri;
            prop mono lama memono-kan satuan dan strip tinta. */}
        <MetaItem label="Total size" title={stat?.size_bytes != null ? `${nf.format(stat.size_bytes)} ${pluralUnit("byte", stat.size_bytes)}` : undefined}><BytesText value={stat?.size_bytes ?? null} />{stat?.size_bytes != null && <span className="sr-only"> ({nf.format(stat.size_bytes)} {pluralUnit("byte", stat.size_bytes)})</span>}</MetaItem>
        {/* Waktu berpasangan seperti Informasi OLT (putaran 95):
            umur data tertua dan kesegaran data terbaru terbaca
            tanpa menghitung dari tanggalnya. */}
        <MetaItem label="Oldest" mono><PairedTime iso={stat?.oldest_at ?? null} /></MetaItem>
        <MetaItem label="Newest" mono><PairedTime iso={stat?.newest_at ?? null} /></MetaItem>
      </dl>
      {!stat
        ? <p className={`mb-4 ${mutedText}`}>Statistics of this type could not be read from the server.</p>
        : stat.rows === 0 && <p className={`mb-4 ${mutedText}`}>No history data yet.</p>}

      {/* Margin bawah pembungkus Field dinetralkan supaya bantalan kotak
          rata; jarak label ke isian tetap 6px seperti Field lain. */}
      {/* Bantalan inset p-5 setoken inset lain (kartu sakelar
          Lanjutan, Panel Port Fisik): p-4 lama membuat kotak
          retensi yang tersempit di antara inset selebar kartu
          (putaran 137). */}
      <div className="mb-4 rounded-xl bg-sunken p-5 [&>div]:mb-0">
        {/* Sebab select mati untuk bukan Superadmin lewat prop hint
            Field yang terhubung aria-describedby (putaran 201):
            paragraf lepas lama hanya tampil visual, setoken
            petunjuk interval Lanjutan putaran 199. Kelas span hint
            Field sama persis (mt-1.5 text-xs), tampilan tidak
            berubah. */}
        <Field label="Automatic delete retention"
               hint={!isSuperadmin ? "Retention applies globally to all OLTs; only a Superadmin can change it."
                 : legacyOther !== null ? `${META[otherKind].title} retention is set to ${legacyOther} ${pluralUnit("day", legacyOther)}, outside the supported list, so retention cannot be saved here until that value is corrected.`
                 : undefined}>
          <select
            aria-label={`Automatic delete retention for ${meta.title}`}
            className={input}
            value={retention[kind]}
            /* Select mati selagi simpan retensi berjalan
               menyebut keadaan sibuknya (putaran 328): mati
               tanpa penanda terbaca terkunci permanen seperti
               cabang bukan-Superadmin di hint-nya. */
            aria-busy={retentionSaving || undefined}
            disabled={retentionSaving || !isSuperadmin || legacyOther !== null}
            onChange={(e) => changeRetention(Number(e.target.value))}
          >
            {retentionDays.map((days) => <option key={days} value={days}>{days === 0 ? "Inactive" : `${days} ${pluralUnit("day", days)}`}</option>)}
          </select>
        </Field>
        {savedRetentionDays !== null && savedRetentionDays === retention[kind] && <p className="mt-1.5 text-xs text-up">Saved</p>}
        {/* Wilayah status selalu ter-render kosong lalu terisi,
            pola status salin dan InlineSettingCard (putaran
            332): aria-live yang disisipkan bersama isinya
            tidak selalu diumumkan pembaca layar. */}
        <span className="sr-only" role="status">{savedRetentionDays !== null && savedRetentionDays === retention[kind] ? "Saved" : ""}</span>
        {/* Galat simpan memakai keluarga banner yang sama: text-xs
            lama seukuran galat isian padahal seluruh simpanan
            retensi gagal (putaran 115). */}
        {saveRetention.error && <NoticeBanner tone="down" className="mt-4">{saveRetention.error.message}</NoticeBanner>}
      </div>

      {/* Judul sub-bagian ke isinya 16px setoken kepala kartu di
          atasnya: mb-3 lama satu-satunya judul sub-bagian fokus
          di bawah 16px (putaran 169). */}
      <h3 className={`mb-4 ${titleSm}`}>Manual delete</h3>
      {/* Input tanggal native sempit di 2 kolom mobile: tumpuk 1 kolom di
          bawah sm, berdampingan mulai sm. gap-x-4 seperti grid form
          lain: gap-3 lama menambah 12px di atas margin Field 14px
          sehingga ritme vertikal mobile menjadi 26px (putaran 109,
          kelas cacat yang sama dengan drawer ONU Types putaran 108). */}
      <div className={formGrid2}>
        <Field label="From date" required>
          {/* Batas silang pemilih tanggal (putaran 336): Dari
              tidak melewati Sampai dan Sampai tidak mendahului
              Dari, jadi rentang terbalik tidak bisa dipilih dari
              kalender native; galat rentang tetap menjaga ketikan
              manual yang melewati batas itu. */}
          <input ref={dateFromRef} aria-label={`From date for ${meta.title}`} className={monoInput} type="date" lang="en-GB" max={form.date_to || today}
                 value={form.date_from} onChange={(e) => change("date_from", e.target.value)} />
        </Field>
        {/* Galat rentang menempel ke isian Sampai tanggal lewat
            Field (aria-invalid + aria-describedby), bukan paragraf
            lepas yang tidak terhubung ke isian mana pun. */}
        <Field label="To date" required error={dateError || undefined}>
          <input ref={dateToRef} aria-label={`To date for ${meta.title}`} className={monoInput} type="date" lang="en-GB" min={form.date_from || undefined} max={today}
                 value={form.date_to} onChange={(e) => change("date_to", e.target.value)} />
        </Field>
        <div className="sm:col-span-2">
          <Field label="OLT" error={staleOltError || undefined} hint={!staleOltError && form.deleted_olt_id !== "" ? "Ignored while Deleted OLT ID is filled." : undefined}>
            <select id={`graph-olt-${kind}`} aria-label={`OLT ${meta.title}`} className={input} value={form.olt_id}
                    disabled={!!oltsError} aria-describedby={oltsError || oltsTruncated ? `graph-olt-note-${kind}` : undefined}
                    onChange={(e) => change("olt_id", e.target.value)}>
              <option value="">All OLTs in scope</option>
              {/* Nilai terpilih yang tidak ada di daftar (OLT
                  terhapus selagi form terbuka) tetap tampil:
                  tanpa opsi cadangan select mengaku "Semua OLT"
                  padahal pratinjau menghapus lingkup OLT itu
                  (putaran 129). Untuk Admin opsi itu ditandai
                  basi dan pratinjau tertahan (putaran 273). */}
              {form.olt_id !== "" && !olts.some((olt) => String(olt.id) === form.olt_id) && (
                <option value={form.olt_id} disabled={staleOlt}>OLT #{form.olt_id}{staleOlt ? " (no longer available)" : ""}</option>
              )}
              {/* Label senama berhost seperti pemilih OLT lain
                  (putaran 312/313): lingkup hapus manual tidak
                  boleh salah OLT karena dua nama yang sama. */}
              {olts.map((olt) => <option key={olt.id} value={olt.id}>{oltOptionLabel(olts, olt, !!oltsTruncated)}</option>)}
            </select>
          </Field>
          <FilterStateNote id={`graph-olt-note-${kind}`} error={oltsError} onRetry={onRetryOlts} retryBusy={oltsFetching} label="OLT" truncated={oltsTruncated} />
        </div>
        <div className="sm:col-span-2">
          <Field label="ONU Serial Number (this ONU only)" error={serialError || undefined}>
            <input id={`graph-serial-${kind}`} aria-label={`ONU Serial Number (this ONU only) for ${meta.title}`} className={monoInput}
                   placeholder="Example: ZTEGCF02AD72" autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off"
                   value={form.onu_serial} onChange={(e) => change("onu_serial", e.target.value)} />
          </Field>
        </div>
        {isSuperadmin && (
          <div className="sm:col-span-2">
            <Field label="Deleted OLT ID" error={deletedOltError || undefined} hint={deletedOltError ? undefined : "Superadmin only. Overrides the OLT selection above."}>
              <input id={`graph-deleted-olt-${kind}`} aria-label={`Deleted OLT ID for ${meta.title}`} className={monoInput} inputMode="numeric" placeholder="Example: 1160" autoComplete="off"
                     value={form.deleted_olt_id}
                     onChange={(e) => change("deleted_olt_id", e.target.value.replace(/\D/g, ""))} />
            </Field>
          </div>
        )}
      </div>
      <div className="mt-4 flex min-h-8 flex-wrap items-center justify-between gap-3">
        <p id={`graph-preview-hint-${kind}`} aria-live="polite" className={mutedText}>
          {preview && <><span className="font-mono-num">{nf.format(preview.total)}</span> {pluralUnit("row", preview.total)} found.</>}
          {deleted && <><span className="font-mono-num">{nf.format(deleted.total)}</span> {pluralUnit("row", deleted.total)} deleted.</>}
          {!preview && !deleted && (!form.date_from || !form.date_to) && "Enter both dates to preview."}
        </p>
        <div className="flex gap-2">
          {/* md (42px) seperti isian form di atasnya: baris aksi form,
              bukan aksi baris tabel (tangkapan putaran 48).
              Terhalang, bukan mati diam: klik dengan tanggal kurang
              atau rentang tidak sah memindahkan fokus ke isian
              tanggal yang bermasalah; sebabnya sudah terbaca di
              baris status dan galat rentang di atas tombol. */}
          {/* Sebab terhalang tanggal kosong terhubung ke tombol
              lewat aria-describedby (putaran 205, pola F203-4):
              baris status di sampingnya sebelumnya paragraf
              lepas; sebab rentang tidak sah sudah terhubung ke
              isian Sampai tanggal. */}
          {/* Sesudah pratinjau menemukan baris, aksi komit kartu
              ini Delete di sebelahnya: Preview cobalt penuh lama
              tetap paling menonjol dan mengundang klik ulang
              pratinjau, bersaing dengan Delete bergaris merah.
              Preview turun ke secondary hanya selama pratinjau
              berbaris itu tampil; mengubah isian membuang
              pratinjau (change) dan Preview kembali primary
              (putaran 442). */}
          <Button id={`graph-preview-${kind}`} variant={preview && preview.total > 0 ? "secondary" : "primary"} busy={previewDelete.isPending} aria-label={`Preview delete for ${meta.title}`}
                  blocked={!form.date_from || !form.date_to || !!dateError || !!deletedOltError || !!serialError || staleOlt}
                  aria-describedby={!preview && !deleted && (!form.date_from || !form.date_to) ? `graph-preview-hint-${kind}` : undefined}
                  disabled={previewDelete.isPending}
                  onClick={() => {
                    if (!form.date_from) { dateFromRef.current?.focus(); return; }
                    if (!form.date_to || dateError) { dateToRef.current?.focus(); return; }
                    if (staleOlt) { document.getElementById(`graph-olt-${kind}`)?.focus(); return; }
                    if (deletedOltError) { document.getElementById(`graph-deleted-olt-${kind}`)?.focus(); return; }
                    if (serialError) { document.getElementById(`graph-serial-${kind}`)?.focus(); return; }
                    previewDelete.mutate(payload);
                  }}>Preview</Button>
          {preview && preview.total > 0 && (
            <Button variant="danger" aria-label={`Delete ${meta.title}`} aria-haspopup="dialog" aria-expanded={confirm} onClick={() => setConfirm(true)}>Delete</Button>
          )}
        </div>
      </div>
      {/* Rincian pratinjau: per jenis dari `deleted`, plus per OLT dari `by_olt`
       *  (backend mengelompokkan baris histori lewat ONU -> olt_id, dalam
       *  rentang dan cakupan yang sama). Kartu ini hanya meminta satu jenis,
       *  jadi rincian per jenisnya satu baris; rincian per OLT muncul bila
       *  pratinjau mencakup lebih dari satu OLT. */}
      {preview && Object.entries(preview.deleted).length > 0 && (
        /* mt-4 + space-y-1.5: rincian pratinjau adalah blok
           kartu sendiri mengikuti ritme antar-blok 16px kartu
           ini (dl mb-4, baris aksi mt-4, galat mt-4); mt-2
           lama satu-satunya jarak blok 8px di kartu retensi
           dan baris rinciannya berimpit 4px (putaran 221). */
        <ul className={`mt-4 space-y-1.5 ${mutedTextXs}`}>
          {Object.entries(preview.deleted).map(([k, v]) => (
            <li key={k}>{k === "traffic" ? META.traffic.title : k === "signal" ? META.signal.title : k}: <span className="font-mono-num">{nf.format(v)}</span> {pluralUnit("row", v)}</li>
          ))}
          {(preview.by_olt ?? []).length > 0 && (
            <li className={`pt-1 ${strongInk}`}>Per OLT:</li>
          )}
          {(preview.by_olt ?? []).map((o) => (
            <li key={o.olt_id}>{o.olt_name ? oltLabelById(olts, o.olt_id, o.olt_name, !!oltsTruncated) : <>OLT #<span className="font-mono-num">{o.olt_id}</span></>}: <span className="font-mono-num">{nf.format(o.total)}</span> {pluralUnit("row", o.total)}</li>
          ))}
        </ul>
      )}
      {deleted && (deleted.by_olt ?? []).length > 0 && (
        <ul className={`mt-4 space-y-1.5 ${mutedTextXs}`}>
          <li className={strongInk}>Deleted by OLT:</li>
          {deleted.by_olt!.map((o) => (
            <li key={o.olt_id}>{o.olt_name ? oltLabelById(olts, o.olt_id, o.olt_name, !!oltsTruncated) : <>OLT #<span className="font-mono-num">{o.olt_id}</span></>}: <span className="font-mono-num">{nf.format(o.total)}</span> {pluralUnit("row", o.total)}</li>
          ))}
        </ul>
      )}
      {(previewDelete.error || remove.error) && (
        <NoticeBanner tone="down" className="mt-4">{(previewDelete.error ?? remove.error)?.message}</NoticeBanner>
      )}

      {retentionConfirm !== null && (
        <Confirm
          title={`Change retention to ${retentionConfirm} ${pluralUnit("day", retentionConfirm)}?`}
          body={retentionBase !== null && retention[kind] !== retentionBase && retention[kind] !== retentionConfirm
            ? `Retention changed on the server while this dialog was open (now ${retention[kind] === 0 ? "Inactive" : `${retention[kind]} ${pluralUnit("day", retention[kind])}`}). Saving overwrites it. Data older than ${retentionConfirm} ${pluralUnit("day", retentionConfirm)} will be deleted.`
            : "Data older than that will be deleted."}
          action="Save"
          /* Simpan BUKAN aksi destruktif: tombol aksi primary cobalt, bukan
             rose (default danger Confirm adalah true untuk Hapus). */
          danger={false}
          busy={saveRetention.isPending}
          error={saveRetention.error?.message}
          onClose={() => { setRetentionConfirm(null); saveRetention.reset(); }}
          onConfirm={() => saveRetention.mutate(retentionConfirm)}
        />
      )}

      {confirm && preview && (
        <Confirm
          title={`Delete ${meta.title}`}
          /* Jumlah pratinjau bukan janji jumlah terhapus:
             backend menghitung ulang saat eksekusi dan baris
             bisa bertambah atau berkurang di antaranya
             (putaran 273). */
          body={staleOlt
            ? "The selected OLT is no longer available, so this delete cannot run from here. Close this dialog and select another OLT or All OLTs in scope."
            : `The preview found ${nf.format(preview.total)} ${pluralUnit("row", preview.total)} for ${deleteScope}. Deleting permanently removes the rows in this scope; the final count can differ if new rows arrive or rows are deleted before you confirm.`}
          action="Delete data"
          busy={remove.isPending}
          /* OLT hilang sudah kalimat badan di atas, sebab kaki
             yang sama dibuang (putaran 594). */
          disabled={staleOlt}
          error={remove.error?.message}
          onClose={() => { setConfirm(false); remove.reset(); }}
          onConfirm={() => { if (!staleOlt) remove.mutate(payload); }}
        />
      )}
    </section>
  );
}

export function GraphData() {
  const { me } = useAuth();
  const [params, setParams] = useSearchParams();
  /* Nilai tab di alamat Inggris seperti labelnya (keputusan
     bahasa Inggris penuh 2026-12-09): "hapus"/"grafik" lama
     adalah satu-satunya nilai parameter URL berbahasa Indonesia
     yang terlihat operator. Tautan lama ?tab=hapus tetap
     membuka tab hapus; penulisan baru memakai "delete". */
  const tabParam = params.get("tab");
  const tab = tabParam === "delete" || tabParam === "hapus" ? "delete" : "charts";
  const setTab = (t: "charts" | "delete") => {
    /* Konteks grafik (olt/range/page) ikut terbawa
       menyeberangi tab: pulang dari tab Delete lama
       mereset OLT, rentang, dan halaman (putaran 283).
       Alamat dibangun dari whitelist yang sama dengan
       efek kanonis di bawah. */
    const p = new URLSearchParams();
    if (t !== "charts") p.set("tab", t);
    const oltCanon = canonicalIdParam(params.get("olt"));
    if (oltCanon !== "") p.set("olt", oltCanon);
    const rangeRaw = params.get("range");
    if (rangeRaw !== null && rangeRaw !== "24h" && RANGES.some((r) => r.value === rangeRaw)) p.set("range", rangeRaw);
    /* Halaman 1 ditulis sebagai ketiadaan parameter, satu
       bentuk kanonis dengan setOnuPage: page=1 eksplisit lama
       hidup berdampingan dengan bentuk tanpa parameter untuk
       keadaan yang sama (putaran 285). */
    const canonPage = canonicalPageParam(params.get("page"));
    if (canonPage > 1) p.set("page", String(canonPage));
    setParams(p, { replace: true });
  };
  /* Nilai tab lama "hapus" dan nilai tak dikenal
     dikanonisasi ke bentuk yang tampil (delete / tanpa
     parameter): alamat tidak boleh mengaku tab lain dari
     yang dibuka (putaran 271). Kunci asing ikut dibuang
     (whitelist seperti Detail OLT putaran 273).
     Whitelist kini {tab, olt, range, page}: konteks
     grafik hidup di alamat supaya refresh dan pulang
     dari tab Delete tidak membuangnya (putaran 283,
     memperluas putaran 275 yang hanya mematok tab).
     olt dinilai bentuk kanonis id, range anggota
     HISTORY_RANGES (24h = tanpa parameter), page
     1..10000 seperti daftar OLT. */
  useEffect(() => {
    const canonical = tab === "delete" ? "delete" : null;
    const p = new URLSearchParams();
    if (canonical !== null) p.set("tab", canonical);
    const oltCanon = canonicalIdParam(params.get("olt"));
    if (oltCanon !== "") p.set("olt", oltCanon);
    const rangeRaw = params.get("range");
    if (rangeRaw !== null && rangeRaw !== "24h" && RANGES.some((r) => r.value === rangeRaw)) p.set("range", rangeRaw);
    const canonPage = canonicalPageParam(params.get("page"));
    if (canonPage > 1) p.set("page", String(canonPage));
    if (params.toString() !== p.toString()) {
      setParams(p, { replace: true });
    }
  }, [params, tab, tabParam, setParams]);
  /* Keadaan form hapus manual hidup di halaman, bukan di
     GraphCard: pindah tab tidak lagi membuangnya
     (putaran 285). */
  const [deleteStates, setDeleteStates] = useState<Record<Kind, DeleteCardState>>({
    traffic: EMPTY_DELETE_STATE, signal: EMPTY_DELETE_STATE,
  });
  const stats = useQuery({
    queryKey: ["graph-data", "stats"],
    queryFn: () => api<Stat[]>("/api/settings/graph-data/stats"),
    enabled: tab === "delete",
    /* Statistik dan retensi menyegar semenit seperti tab
       Charts (putaran 291): angka baris dan nilai retensi
       yang membeku terbaca sebagai keadaan kini padahal
       sampler dan operator lain terus mengubahnya. */
    refetchInterval: 60_000,
  });
  const retention = useQuery({
    queryKey: ["graph-data", "retention"],
    queryFn: () => api<Retention>("/api/settings/graph-data/retention"),
    enabled: tab === "delete",
    refetchInterval: 60_000,
  });
  /* Daftar OLT menyegar semenit seperti statistik dan
     retensi (putaran 297): penilaian OLT basi di kartu
     hapus dan pilihan select-nya lama membeku selagi tab
     Hapus terbuka, jadi OLT yang terhapus operator lain
     tetap tampil sebagai pilihan kini. */
  const olts = useQuery({ queryKey: ["olts"], queryFn: () => apiList<Olt>("/api/olts"), refetchInterval: 60_000 });
  const failed = stats.error ?? retention.error ?? olts.error;
  // Galat penyegaran latar tidak menghapus data lama: ErrorState penuh
  // hanya bila query inti yang gagal belum pernah memberi data.
  // Daftar OLT hanya mengisi satu select di tab Hapus: kegagalannya
  // tanpa data tidak menjatuhkan seluruh tab selagi statistik dan
  // retensi sehat, select-nya terdegradasi dengan FilterStateNote
  // (pola putaran 124, putaran 125).
  const failedWithoutData =
    (stats.isError && !stats.data) || (retention.isError && !retention.data);
  const stale = (stats.isError && !!stats.data) || (retention.isError && !!retention.data) || (olts.isError && !!olts.data);
  /* Try Again daftar OLT tab Charts yang berhasil melepas
     keadaan galat atau banner basi dari DOM bersama tombol
     yang terfokus, jadi fokus jatuh ke body tepat saat
     grafik pulih; pindah ke select OLT, kontrol pertama
     tab Charts, ditunda satu frame; Try Again yang gagal
     lagi tetap dipulihkan Button ke tombolnya sendiri
     (pola Speed Profile putaran 506, putaran 507). */
  const retryOlts = async () => {
    const r = await olts.refetch();
    if (!r.isError) requestAnimationFrame(() => focusFirstVisible("main select"));
  };
  /* Try Again tab Hapus yang berhasil melepas keadaan galat
     atau banner basi dari DOM bersama tombol yang terfokus,
     jadi fokus jatuh ke body tepat saat kartu pulih; pindah
     ke kontrol aktif pertama tab Hapus (select retensi bagi
     Superadmin, isian tanggal pertama bila select itu mati
     untuk peran lain), ditunda satu frame. Tiga query dinilai
     bersama: pemulihan sebagian yang melepas tombolnya
     (statistik dan retensi pulih, daftar OLT masih gagal)
     tetap memindahkan fokus, sedangkan Try Again yang masih
     tampil dipulihkan Button ke tombolnya sendiri sehingga
     fokus tidak lagi di body dan tidak diganggu di sini
     (pola tab Charts putaran 507, putaran 512). */
  const retryDeleteTab = async () => {
    await Promise.all([stats.refetch(), retention.refetch(), olts.refetch()]);
    requestAnimationFrame(() => {
      if (document.activeElement === document.body) {
        focusFirstVisible("main select:not([disabled]), main input:not([disabled])");
      }
    });
  };
  /* Try Again catatan pilihan OLT di kartu hapus yang
     berhasil melepas catatan itu dari DOM bersama tombol
     yang terfokus, kelas cacat yang sama; tujuannya kontrol
     aktif pertama tab Hapus seperti retryDeleteTab, dan
     Try Again yang gagal lagi tidak diganggu (putaran 513). */
  const retryDeleteOlts = async () => {
    await olts.refetch();
    requestAnimationFrame(() => {
      if (document.activeElement === document.body) {
        focusFirstVisible("main select:not([disabled]), main input:not([disabled])");
      }
    });
  };

  return (
    <>
      <PageTitle title="Graph Data" icon={<ChartLine size={16} aria-hidden />}
                 meta="Traffic and signal charts per OLT and the ONUs on it, and history data deletion." />
      {/* Distance tab ke isi panel 24px (mb-6, ritme antar bagian
          putaran 167): pembungkus PillTabs Splitters dan Speed
          Profile masih 20px sampai giliran rute itu. */}
      <div className="mb-6">
        <PillTabs
          label="Graph Data tabs"
          idPrefix="graph-data"
          tabs={[{ value: "charts", label: "Charts" }, { value: "delete", label: "Delete history data" }] as const}
          value={tab}
          onChange={setTab}
        />
      </div>
      <div role="tabpanel" id={pillTabId("graph-data", tab, "panel")} aria-labelledby={pillTabId("graph-data", tab, "tab")} tabIndex={0} className="outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
      {tab === "charts" ? (
        olts.isPending ? (
          <GraphTabSkeleton />
        ) : olts.isError && !olts.data ? (
          <ErrorState page message={olts.error.message} onRetry={retryOlts} retryBusy={olts.isFetching} />
        ) : (
          <>
            {olts.isError && <StaleBanner className="mb-6" onRetry={retryOlts} busy={olts.isFetching} />}
            <MasterListNote list={olts.data} noun="OLTs" hint={null} className="mb-6" />
            <GraphCharts olts={olts.data?.items ?? []} oltsTruncated={!!olts.data?.truncated} />
          </>
        )
      ) : stats.isPending || retention.isPending || olts.isPending ? (
        <DeleteTabSkeleton isSuperadmin={roleIs(me.role, "superadmin")} />
      ) : failedWithoutData || !retention.data || !stats.data ? (
        <ErrorState page message={failed?.message ?? "Failed to load"} onRetry={retryDeleteTab} retryBusy={stats.isFetching || retention.isFetching || olts.isFetching} />
      ) : (
        <>
          {stale && <StaleBanner className="mb-6" onRetry={retryDeleteTab} busy={stats.isFetching || retention.isFetching || olts.isFetching} />}
          <div data-graph-grid className={cardGrid2}>
            {(["traffic", "signal"] as Kind[]).map((kind) => (
              <GraphCard key={kind} kind={kind} retention={retention.data}
                         state={deleteStates[kind]}
                         setState={(fn) => setDeleteStates((all) => ({ ...all, [kind]: fn(all[kind]) }))}
                         stat={stats.data.find((row) => row.kind === kind)} olts={olts.data?.items ?? []}
                         oltsError={olts.isError && !olts.data ? olts.error.message : null}
                         onRetryOlts={retryDeleteOlts} oltsFetching={olts.isFetching} oltsTruncated={listTruncation(olts.data)}
                         isSuperadmin={roleIs(me.role, "superadmin")} />
            ))}
          </div>
        </>
      )}
      </div>
    </>
  );
}
