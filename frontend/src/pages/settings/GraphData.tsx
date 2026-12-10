import { ChartLine } from "@phosphor-icons/react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { ChartDot, ChartLiveRegion, ChartPopup, useChartHover } from "../../components/chartHover";
import { Confirm, Field, FilterStateNote, MetaItem, MetaSegments, cardGrid2, dashSr, filterInput, formGrid2, input, onuCardNameLink, skeletonField, monoInput, skeletonTitle, blockBreak, errorText, legendRow, mutedText, mutedTextXs, strongInk, titleSm } from "../../components/crud";
import { sectionTitle } from "../../components/ui/KpiCard";
import { BytesText, ChartSkeleton, ErrorState, NoticeBanner, PageTitle, PairedTime, StaleBanner, dropLabel, dropWhen, fmt1, fmt2, fmtAgo, fmtDateTime, jakartaDayKey, nf, oltDownAdjective, onuDisplayName, onuStatusKey, pluralUnit, ponLabel, validRxDbm, vendorLabel } from "../../components/data";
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
  ApiError, api, qs, type Olt, type OltDetail, type OnuRow, type Page,
  type TrafficHistoryPoint,
} from "../../lib/api";
import { useAuth } from "../../lib/auth";

type Kind = "traffic" | "signal";
type Retention = { traffic: number; signal: number };
type Stat = { kind: Kind; rows: number; oldest_at: string | null; newest_at: string | null; size_bytes: number | null };
type DeleteByOlt = { olt_id: number; olt_name: string | null; deleted: Record<string, number>; total: number };
type DeleteResult = { deleted: Record<string, number>; total: number; by_olt?: DeleteByOlt[] };
type DeleteForm = { date_from: string; date_to: string; olt_id: string; deleted_olt_id: string; onu_serial: string };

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
function LineChart({ series, unit, lo, hi, gapMs, height = "h-44", fmtY = axisTick, emptyText, dropT, dropText, loading = false, domain, resetKey, label, band }: {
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
          <span className="sr-only">Loading chart</span>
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
        <p className={mutedText}>{emptyText}</p>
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
    : `${v < 1 ? fmt2(v) : fmt1(v)} ${unit}`;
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
  const chartLabel = `Chart ${unit}, ${fmtDateTime(new Date(tStart).toISOString())} to ${fmtDateTime(new Date(tEnd).toISOString())}, ${chartSummary}, ${nf.format(unionTimes.length)} ${pluralUnit("point", unionTimes.length)}, ${chartBreaks > 0 ? `line broken ${nf.format(chartBreaks)} ${pluralUnit("time", chartBreaks)} due to data gaps` : "no data gaps"}${band ? `, ${band.label} marked with a band on the chart` : ""}${dropText && dropT !== null && dropT !== undefined && dropT > tStart && dropT < tEnd ? `, drop marker: ${dropText}` : ""}`;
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
          <TimeAxis tStart={tStart} tEnd={tEnd} />
        </div>
      </div>
      {/* Penanda legenda berupa segmen garis seperti ChartLegend Detail
          ONU, bukan kotak: seri yang digambar garis dibaca dari garis
          yang sama di legenda (putaran 54). */}
      {/* Legenda menyebut maks tiap seri seperti legenda Detail ONU:
          nama seri saja memaksa mata menebak puncak dari sumbu,
          padahal angka persisnya sudah dihitung ringkasan grafik. */}
      <div className={`mt-2 flex flex-wrap gap-x-4 gap-y-1 ${mutedTextXs}`}>
        {bandVisible && band && (
          <span className="inline-flex items-center gap-1.5">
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
            <span key={s.label} className="inline-flex items-center gap-1.5">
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
                <span className="whitespace-nowrap">max <span className="font-mono-num">{Math.max(...vals) < 1 ? fmt2(Math.max(...vals)) : fmt1(Math.max(...vals))}</span> {unit}</span>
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
 * deretan titik. */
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
          <div className="mb-3">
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
                (putaran 169): mt-3 lama 4px lebih rapat. */}
            <div className={`mt-4 ${formGrid2}`}>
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

function GraphCharts({ olts }: { olts: Olt[] }) {
  const [oltId, setOltId] = useState<number | null>(null);
  const [range, setRange] = useState<ChartRange>("24h");
  const [onuPage, setOnuPage] = useState(1);
  useEffect(() => {
    // Bawaan OLT online pertama: membuka OLT tak terjangkau (urutan nama
    // menempatkannya pertama) menyambut operator dengan banner galat dan
    // grafik kosong padahal OLT sehat ada di daftar yang sama.
    if (oltId === null && olts.length > 0) {
      setOltId(olts.find((o) => o.status === "online")?.id ?? olts[0].id);
    }
  }, [olts, oltId]);

  const detail = useQuery({
    queryKey: ["olts", oltId, "detail"],
    queryFn: () => api<OltDetail>(`/api/olts/${oltId}/detail`),
    enabled: oltId !== null,
  });
  const onus = useQuery({
    queryKey: ["onus", { olt_id: oltId, graph: true, page: onuPage }],
    queryFn: () => api<Page<OnuRow>>(`/api/onus${qs({ olt_id: oltId ?? "", page: onuPage, size: 12 })}`),
    enabled: oltId !== null,
    placeholderData: keepPreviousData,
  });
  const rows = onus.data?.items ?? [];
  /* Halaman lama yang kosong selagi OLT atau halaman baru dimuat
     tidak boleh tampil sebagai OLT tanpa ONU: gridnya tetap
     skeleton sampai data barunya tiba (pola TableCard
     putaran 133). */
  const onusPendingEmpty = onus.isPlaceholderData && rows.length === 0 && !onus.isError;
  // Total menyusut (ONU terhapus) tidak boleh meninggalkan halaman
  // kosong di luar halaman terakhir: jepit ke halaman terakhir dan
  // refresh halaman itu.
  const totalPages = Math.max(1, Math.ceil((onus.data?.total ?? 0) / 12));
  const page = Math.min(onuPage, totalPages);
  useEffect(() => {
    if (onus.data && onuPage > totalPages) setOnuPage(totalPages);
  }, [onus.data, onuPage, totalPages]);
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
    // Histori tersimpan berubah paling cepat per sampel berkala:
    // 5 menit segar supaya pindah halaman/rentang tidak membaca
    // ulang histori yang sama.
    staleTime: 300_000,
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
    staleTime: 300_000,
    placeholderData: keepPreviousData,
  });
  const oltSignal = useQuery({
    queryKey: ["graph-series", "signal", oltId, seriesRange],
    queryFn: () => api<GraphSeries>(`/api/settings/graph-data/series${qs({ kind: "signal", range: seriesRange, olt_id: oltId ?? "" })}`),
    enabled: oltId !== null,
    retry: retryHistori,
    staleTime: 300_000,
    placeholderData: keepPreviousData,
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
  // Cakupan rata-rata signal pada seluruh rentang terpilih: bila hanya
  // sebagian ONU yang terbaca, rata-ratanya tidak mewakili seluruh OLT
  // dan rentang cakupannya disebut apa adanya. Server lama tanpa field
  // ini tidak menampilkan apa pun (undefined bukan angka).
  const coveragePoints = (oltSignal.data?.points ?? []).filter((p) =>
    validRxDbm(p.rx_dbm)
    && typeof p.onu_measured === "number"
    && typeof p.onu_total === "number"
    && p.onu_total > 0);
  const partialCoverage = coveragePoints.filter((p) => (p.onu_measured as number) < (p.onu_total as number));
  const signalPartial = partialCoverage.length
    ? {
        low: partialCoverage.reduce((a, p) => ((p.onu_measured as number) < (a.onu_measured as number) ? p : a)),
        high: partialCoverage.reduce((a, p) => ((p.onu_measured as number) > (a.onu_measured as number) ? p : a)),
      }
    : null;
  const d = detail.data;
  const online = d?.onu_by_status.online ?? 0;
  const los = d?.onu_by_status.los ?? 0;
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
            <select value={oltId ?? ""} onChange={(e) => { setOltId(Number(e.target.value)); setOnuPage(1); }}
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
              {olts.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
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
                    onRetry={() => detail.refetch()} retryBusy={detail.isFetching} />
      ) : (
        <>
          {/* Banner setingkat bagian berjarak 24px (mb-6, ritme
              putaran 167) ke kartu OLT di bawahnya, dan banner
              tak terjangkau memakai
              keluarga banner bersama (rounded-xl, semibold,
              sm:px-5): bentuk lama mb-4 tanpa semibold terbaca
              catatan kaki di atas kartu grafik (putaran 111). */}
          {detail.isError && <StaleBanner className="mb-6" onRetry={() => detail.refetch()} busy={detail.isFetching} />}
          {d.status !== "online" && (
            <NoticeBanner tone="down" className="mb-6">
              OLT {d.name} is {oltDownAdjective(d.status)}.{" "}
              {d.last_sync_at
                ? `The charts below show stored history up to the last sync ${fmtDateTime(d.last_sync_at)} (${fmtAgo(d.last_sync_at)}); current ONU status is not known yet.`
                : "It has never synced. Current ONU status is not known yet."}
            </NoticeBanner>
          )}
          <section className={`entrance ${detailCardShell}`}>
            <h2 className={`mb-4 ${sectionTitle}`}>
              <MetaSegments segments={[
                <span key="n" className="break-words">OLT {d.name}</span>,
                <span key="v" className="whitespace-nowrap">{vendorLabel(d.vendor)} <span className="font-mono-num">{d.model}</span></span>,
              ]} />
            </h2>
            {/* Bantalan inset grafik p-5 sm:p-6 setoken ChartCard
                Detail ONU: inset p-4 sm:p-5 lama satu-satunya
                inset grafik yang 4px lebih sempit dari saudaranya
                di kedalaman sarang yang sama (putaran 135). */}
            <div className={cardGrid2}>
              <div className={insetCardShell}>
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
                    <Button size="sm" aria-label={`Try Again loading OLT traffic history for ${d.name}`} onClick={() => oltTraffic.refetch()} busy={oltTraffic.isFetching}>Try Again</Button>
                  </div>
                ) : (
                  <>
                    {oltTraffic.isError && <StaleBanner onRetry={() => oltTraffic.refetch()} busy={oltTraffic.isFetching} />}
                    {/* Data rentang lama selagi rentang baru dimuat
                        meredup seperti data lama TableCard: tanpa
                        penanda, garis lama terbaca sebagai rentang
                        yang baru dipilih (putaran 125). */}
                    <div aria-busy={oltTraffic.isPlaceholderData || undefined}
                         className={oltTraffic.isPlaceholderData ? "opacity-60 transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none" : "transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none"}>
                      {oltTraffic.isPlaceholderData && <span className="sr-only" role="status">Loading latest data…</span>}
                      {trafficPeak === 0 && (aggTraffic.down.some((p) => p.v !== null && inDomain(p.t)) || aggTraffic.up.some((p) => p.v !== null && inDomain(p.t))) ? (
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
                          label={`OLT traffic chart for ${d.name}`}
                          unit="Mbps" lo={0} hi={niceTop(trafficPeak)} gapMs={AGG_BUCKET_MS[range] * 2.5}
                          loading={oltTraffic.isPending || oltTraffic.isPlaceholderData} domain={chartDomain}
                          resetKey={`olt-traffic:${oltId}:${range}`}
                          emptyText="No traffic samples yet. Wait for the next sync."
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
              <div className={insetCardShell}>
                <h3 className={`mb-3 ${titleSm}`}>Signal</h3>
                {oltSignal.isError && !oltSignal.data ? (
                  /* Setinggi blok grafik signal utuh: legenda
                     ber-band membungkus dua baris di ponsel
                     (+20px) (putaran 151). */
                  <div className="flex min-h-[13.75rem] flex-col items-center justify-center gap-3 px-2 text-center max-lg:min-h-[15rem]">
                    <p className={errorText} role="alert">Failed to load OLT signal history: {oltSignal.error.message}</p>
                    <Button size="sm" aria-label={`Try Again loading OLT signal history for ${d.name}`} onClick={() => oltSignal.refetch()} busy={oltSignal.isFetching}>Try Again</Button>
                  </div>
                ) : (
                  <>
                    {oltSignal.isError && <StaleBanner onRetry={() => oltSignal.refetch()} busy={oltSignal.isFetching} />}
                    <div aria-busy={oltSignal.isPlaceholderData || undefined}
                         className={oltSignal.isPlaceholderData ? "opacity-60 transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none" : "transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none"}>
                      {oltSignal.isPlaceholderData && <span className="sr-only" role="status">Loading latest data…</span>}
                      <LineChart
                        label={`OLT signal chart for ${d.name}`}
                        band={{ lo: -25, hi: -8, label: "Good Zone -8 to -25 dBm" }}
                        unit="dBm" lo={signalLo} hi={signalHi} gapMs={AGG_BUCKET_MS[range] * 2.5}
                        loading={oltSignal.isPending || oltSignal.isPlaceholderData} domain={chartDomain}
                        resetKey={`olt-signal:${oltId}:${range}`}
                        emptyText="No Rx samples yet. Wait for the next sync."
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
              {signalPartial && (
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
                tidak membawa shadow sendiri (putaran 57). */}
            <OltKpiRow
              className="mt-4"
              flat
              onuCount={d.onu_count}
              capacity={d.pon_port_count * d.max_onu_per_port}
              online={online}
              los={los}
              unknown={d.onu_by_status.unknown ?? 0}
              statusOnline={d.status === "online"}
              temperatureC={d.temperature_c}
              lastSyncAt={d.last_sync_at}
            />
          </section>

          <section className="entrance mt-6">
            {/* Kepala bagian memakai SectionHeader bersama dengan
                description satu baris: pasangan h2 + p tulisan tangan
                lama adalah satu-satunya kepala bagian di rute fokus
                yang tidak memakai komponen itu (putaran 111).
                Distance ke grid 16px (mb-4) setoken kepala bagian
                lain sejak putaran 167. */}
            <SectionHeader title={`Charts per ONU on OLT ${d.name}`} className="mb-4"
                           description={onus.data && !onusPendingEmpty ? "Open ONU Detail for its full history." : "Loading ONU list…"} />
            {onus.isError && onus.data && <StaleBanner className="mb-6" onRetry={() => onus.refetch()} busy={onus.isFetching} />}
            {onus.isError && !onus.data ? (
              <ErrorState message={`Failed to load ONU list: ${onus.error.message}`} onRetry={() => onus.refetch()} retryBusy={onus.isFetching} />
            ) : onus.isPending || onusPendingEmpty ? (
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
                  const dropped = o.status !== "online" && o.last_down_at;
                  const dropT = dropped ? Date.parse(o.last_down_at as string) : null;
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
                          <Link to={`/onu/${o.id}`}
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
                      {traffic[i]?.isError ? (
                        /* Galat histori bukan "belum ada sampel": keadaan
                           jujurnya teks galat + coba lagi (pola kartu
                           optik Detail ONU), setinggi area grafik supaya
                           kartu tetap sejajar. */
                        <div className="flex h-[9.75rem] flex-col items-center justify-center gap-3 px-2 text-center">
                          <p className={errorText} role="alert">Failed to load traffic history.</p>
                          <Button size="sm" aria-label={`Try Again loading traffic history for ${onuDisplayName(o)}`} onClick={() => traffic[i]?.refetch()} busy={traffic[i]?.isFetching}>Try Again</Button>
                        </div>
                      ) : peak === 0 && !chartLoading && pts.some((p) => (p.in_bps !== null || p.out_bps !== null) && inDomain(Date.parse(p.sampled_at))) ? (
                        /* Semua sampel nol: garis rata di dasar sumbu terbaca
                           seperti sumbu itu sendiri. Keadaan jujurnya teks,
                           setinggi area grafik supaya kartu tetap sejajar. */
                        <div aria-busy={chartStale || undefined} className={`flex h-[9.75rem] flex-col items-center justify-center gap-3 px-2 text-center ${chartStale ? "opacity-60" : ""}`}>
                          <ChartLine size={22} aria-hidden className="text-faint" />
                          <p className={mutedText}>All samples are 0 Mbps in this range.</p>
                          {/* Garis dasar sumbu: area grafik tetap terbaca
                              sebagai grafik bernilai nol, bukan kartu rusak. */}
                          <div aria-hidden className="mt-1 w-full max-w-56 border-b border-line" />
                        </div>
                      ) : (
                        <div aria-busy={chartStale || undefined}
                             className={chartStale ? "opacity-60 transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none" : "transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none"}>
                          {chartStale && <span className="sr-only" role="status">Loading latest data…</span>}
                          <LineChart
                            label={`Traffic chart for ${onuDisplayName(o)}`}
                            unit="Mbps" lo={0} hi={niceTop(peak)} gapMs={HISTORY_GAP_MS[range]} height="h-28"
                            loading={chartLoading}
                            resetKey={`onu-traffic:${o.serial_number}:${range}`}
                            emptyText="No traffic samples yet."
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
                            /* Status unknown berarti keadaan kini
                               belum diketahui: klaim traffic kini
                               0 Mbps hanya untuk putus terkonfirmasi
                               (putaran 253). */
                            ...(o.status !== "unknown" ? [<span key="t" className="whitespace-nowrap">current traffic <span className="font-mono-num">0</span> Mbps</span>] : []),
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
            {onus.data && (
              /* Hitungan mengikuti halaman yang sedang tampil:
                 selagi halaman baru dimuat grid masih baris
                 halaman lama, jadi from/to memakai halaman
                 placeholder, bukan halaman tujuan (putaran 125). */
              <PageFooter from={rows.length ? ((onus.isPlaceholderData ? onus.data.page : page) - 1) * 12 + 1 : 0}
                          to={((onus.isPlaceholderData ? onus.data.page : page) - 1) * 12 + rows.length}
                          total={onus.data.total} unit="ONU">
                {totalPages > 1 && <Pagination page={page} pages={totalPages} onPage={setOnuPage} label="Per-ONU chart pagination" />}
              </PageFooter>
            )}
          </section>
        </>
      )}
    </>
  );
}

function GraphCard({ kind, stat, retention, olts, oltsError, onRetryOlts, oltsFetching, isSuperadmin }: {
  kind: Kind; stat: Stat | undefined; retention: Retention; olts: Olt[]; isSuperadmin: boolean;
  /** Daftar OLT gagal dimuat tanpa data: select OLT terdegradasi,
   *  kartu tetap bisa dipakai (hapus per tanggal/serial), pola
   *  FilterStateNote putaran 124 (putaran 125). */
  oltsError?: string | null; onRetryOlts?: () => void; oltsFetching?: boolean;
}) {
  const qc = useQueryClient();
  const [form, setForm] = useState<DeleteForm>({ date_from: "", date_to: "", olt_id: "", deleted_olt_id: "", onu_serial: "" });
  const [preview, setPreview] = useState<DeleteResult | null>(null);
  const [deleted, setDeleted] = useState<DeleteResult | null>(null);
  const [confirm, setConfirm] = useState(false);
  // Retensi yang dipersingkat menunggu konfirmasi (DESIGN 13: aksi destruktif
  // wajib konfirmasi) sebelum disimpan; 0 = nonaktif, bukan pemersingkat.
  const [retentionConfirm, setRetentionConfirm] = useState<number | null>(null);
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
  const payload = {
    kinds: [kind], date_from: form.date_from, date_to: form.date_to,
    olt_id: form.deleted_olt_id ? Number(form.deleted_olt_id)
      : form.olt_id ? Number(form.olt_id) : null,
    onu_serial: form.onu_serial.trim() || null,
  };
  const saveRetention = useMutation({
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
      // Dialog konfirmasi retensi menutup sesudah simpan sukses, sama
      // seperti Confirm lain; selama berjalan busy dan galat tampil di
      // dalam dialog.
      setRetentionConfirm(null);
    },
  });
  const previewDelete = useMutation({
    mutationFn: () => api<DeleteResult>("/api/settings/graph-data/preview-delete", {
      method: "POST", json: payload,
    }),
    // Hasil hapus lama dikosongkan: kalau tidak, baris status menampilkan
    // "N baris ditemukanM rows deleted." menempel tanpa pemisah.
    onSuccess: (result) => { setPreview(result); setDeleted(null); },
  });
  const remove = useMutation({
    // confirm=true wajib di server: mutation ini hanya jalan dari dialog
    // konfirmasi sesudah pratinjau, jadi konfirmasinya eksplisit di sini.
    mutationFn: () => api<DeleteResult>("/api/settings/graph-data/delete", {
      method: "POST", json: { ...payload, confirm: true },
    }),
    onSuccess: (result) => {
      setConfirm(false);
      // Pratinjau dikosongkan dan angka HASIL tampil: kalau pratinjau lama
      // dipertahankan, halaman terlihat seperti data masih ada (dan tombol Hapus
      // masih aktif padahal data sudah terhapus).
      setPreview(null);
      setDeleted(result);
      qc.invalidateQueries({ queryKey: ["graph-data", "stats"] });
      // Tombol Hapus ikut hilang bersama pratinjau yang dikosongkan:
      // tanpa ini pemulihan fokus dialog menunjuk tombol yang sudah
      // tidak ada dan fokus jatuh ke body. Pratinjau tetap ada.
      requestAnimationFrame(() => document.getElementById(`graph-preview-${kind}`)?.focus());
    },
  });
  const change = (key: keyof DeleteForm, value: string) => {
    setForm((old) => ({ ...old, [key]: value }));
    setPreview(null);
    setDeleted(null);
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
    : form.onu_serial.trim().length > 50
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
  const staleOlt = !isSuperadmin && !oltsError && form.deleted_olt_id === "" && form.olt_id !== ""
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
    // Mempersingkat = data lama ikut terhapus: retensi baru > 0 dan lebih
    // ketat dari yang berjalan (termasuk dari nonaktif ke jumlah hari).
    const stricter = days > 0 && (retention[kind] === 0 || days < retention[kind]);
    if (stricter) setRetentionConfirm(days);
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
            aria-label={`${meta.title} retention`}
            className={input}
            value={retention[kind]}
            disabled={saveRetention.isPending || !isSuperadmin || legacyOther !== null}
            onChange={(e) => changeRetention(Number(e.target.value))}
          >
            {retentionDays.map((days) => <option key={days} value={days}>{days === 0 ? "Inactive" : `${days} ${pluralUnit("day", days)}`}</option>)}
          </select>
        </Field>
        {saveRetention.isSuccess && <p aria-live="polite" className="mt-1.5 text-xs text-up">Saved</p>}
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
          <input ref={dateFromRef} aria-label={`From date for ${meta.title}`} className={monoInput} type="date" lang="en-GB" max={today}
                 value={form.date_from} onChange={(e) => change("date_from", e.target.value)} />
        </Field>
        {/* Galat rentang menempel ke isian Sampai tanggal lewat
            Field (aria-invalid + aria-describedby), bukan paragraf
            lepas yang tidak terhubung ke isian mana pun. */}
        <Field label="To date" required error={dateError || undefined}>
          <input ref={dateToRef} aria-label={`To date for ${meta.title}`} className={monoInput} type="date" lang="en-GB" max={today}
                 value={form.date_to} onChange={(e) => change("date_to", e.target.value)} />
        </Field>
        <div className="sm:col-span-2">
          <Field label="OLT" error={staleOltError || undefined} hint={!staleOltError && form.deleted_olt_id !== "" ? "Ignored while Deleted OLT ID is filled." : undefined}>
            <select id={`graph-olt-${kind}`} aria-label={`OLT ${meta.title}`} className={input} value={form.olt_id}
                    disabled={!!oltsError} aria-describedby={oltsError ? `graph-olt-note-${kind}` : undefined}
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
              {olts.map((olt) => <option key={olt.id} value={olt.id}>{olt.name}</option>)}
            </select>
          </Field>
          <FilterStateNote id={`graph-olt-note-${kind}`} error={oltsError} onRetry={onRetryOlts} retryBusy={oltsFetching} label="OLT" />
        </div>
        <div className="sm:col-span-2">
          <Field label="ONU Serial Number (this ONU only)" error={serialError || undefined}>
            <input id={`graph-serial-${kind}`} aria-label={`Serial Number ONU ${meta.title}`} className={monoInput}
                   placeholder="Example: ZTEGCF02AD72" autoComplete="off" spellCheck={false}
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
          <Button id={`graph-preview-${kind}`} variant="primary" busy={previewDelete.isPending} aria-label={`Preview delete for ${meta.title}`}
                  blocked={!form.date_from || !form.date_to || !!dateError || !!deletedOltError || !!serialError || staleOlt}
                  aria-describedby={!preview && !deleted && (!form.date_from || !form.date_to) ? `graph-preview-hint-${kind}` : undefined}
                  disabled={previewDelete.isPending}
                  onClick={() => {
                    if (!form.date_from) { dateFromRef.current?.focus(); return; }
                    if (!form.date_to || dateError) { dateToRef.current?.focus(); return; }
                    if (staleOlt) { document.getElementById(`graph-olt-${kind}`)?.focus(); return; }
                    if (deletedOltError) { document.getElementById(`graph-deleted-olt-${kind}`)?.focus(); return; }
                    if (serialError) { document.getElementById(`graph-serial-${kind}`)?.focus(); return; }
                    previewDelete.mutate();
                  }}>Preview</Button>
          {preview && preview.total > 0 && (
            <Button variant="danger" aria-label={`Delete ${meta.title}`} onClick={() => setConfirm(true)}>Delete</Button>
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
            <li key={o.olt_id}>{o.olt_name ?? <>OLT #<span className="font-mono-num">{o.olt_id}</span></>}: <span className="font-mono-num">{nf.format(o.total)}</span> {pluralUnit("row", o.total)}</li>
          ))}
        </ul>
      )}
      {deleted && (deleted.by_olt ?? []).length > 0 && (
        <ul className={`mt-4 space-y-1.5 ${mutedTextXs}`}>
          <li className={strongInk}>Deleted by OLT:</li>
          {deleted.by_olt!.map((o) => (
            <li key={o.olt_id}>{o.olt_name ?? <>OLT #<span className="font-mono-num">{o.olt_id}</span></>}: <span className="font-mono-num">{nf.format(o.total)}</span> {pluralUnit("row", o.total)}</li>
          ))}
        </ul>
      )}
      {(previewDelete.error || remove.error) && (
        <NoticeBanner tone="down" className="mt-4">{(previewDelete.error ?? remove.error)?.message}</NoticeBanner>
      )}

      {retentionConfirm !== null && (
        <Confirm
          title={`Change retention to ${retentionConfirm} ${pluralUnit("day", retentionConfirm)}?`}
          body="Data older than that will be deleted."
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
          body={`The preview found ${nf.format(preview.total)} ${pluralUnit("row", preview.total)}. Deleting permanently removes the rows in this range; the final count can differ if new rows arrive or rows are deleted before you confirm.`}
          action="Delete data"
          busy={remove.isPending}
          error={remove.error?.message}
          onClose={() => { setConfirm(false); remove.reset(); }}
          onConfirm={() => remove.mutate()}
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
    const p = new URLSearchParams(params);
    if (t === "charts") p.delete("tab"); else p.set("tab", t);
    setParams(p, { replace: true });
  };
  /* Nilai tab lama "hapus" dan nilai tak dikenal
     dikanonisasi ke bentuk yang tampil (delete / tanpa
     parameter): alamat tidak boleh mengaku tab lain dari
     yang dibuka (putaran 271). */
  useEffect(() => {
    const canonical = tab === "delete" ? "delete" : null;
    if (tabParam !== canonical) {
      const p = new URLSearchParams(params);
      if (canonical === null) p.delete("tab"); else p.set("tab", canonical);
      setParams(p, { replace: true });
    }
  }, [params, tab, tabParam, setParams]);
  const stats = useQuery({
    queryKey: ["graph-data", "stats"],
    queryFn: () => api<Stat[]>("/api/settings/graph-data/stats"),
    enabled: tab === "delete",
  });
  const retention = useQuery({
    queryKey: ["graph-data", "retention"],
    queryFn: () => api<Retention>("/api/settings/graph-data/retention"),
    enabled: tab === "delete",
  });
  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts") });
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
          <ErrorState page message={olts.error.message} onRetry={() => olts.refetch()} retryBusy={olts.isFetching} />
        ) : (
          <>
            {olts.isError && <StaleBanner className="mb-6" onRetry={() => olts.refetch()} busy={olts.isFetching} />}
            <GraphCharts olts={olts.data ?? []} />
          </>
        )
      ) : stats.isPending || retention.isPending || olts.isPending ? (
        <DeleteTabSkeleton isSuperadmin={me.role === "superadmin"} />
      ) : failedWithoutData || !retention.data || !stats.data ? (
        <ErrorState page message={failed?.message ?? "Failed to load"} onRetry={() => {
          stats.refetch(); retention.refetch(); olts.refetch();
        }} retryBusy={stats.isFetching || retention.isFetching || olts.isFetching} />
      ) : (
        <>
          {stale && <StaleBanner className="mb-6" onRetry={() => { stats.refetch(); retention.refetch(); olts.refetch(); }} busy={stats.isFetching || retention.isFetching || olts.isFetching} />}
          <div data-graph-grid className={cardGrid2}>
            {(["traffic", "signal"] as Kind[]).map((kind) => (
              <GraphCard key={kind} kind={kind} retention={retention.data}
                         stat={stats.data.find((row) => row.kind === kind)} olts={olts.data ?? []}
                         oltsError={olts.isError && !olts.data ? olts.error.message : null}
                         onRetryOlts={() => olts.refetch()} oltsFetching={olts.isFetching}
                         isSuperadmin={me.role === "superadmin"} />
            ))}
          </div>
        </>
      )}
      </div>
    </>
  );
}
