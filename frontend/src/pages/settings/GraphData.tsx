import { Broadcast, ChartLine, Globe, LinkBreak, Thermometer } from "@phosphor-icons/react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { ChartDot, ChartLiveRegion, ChartPopup, useChartHover } from "../../components/chartHover";
import { Confirm, Field, MetaItem, filterInput, input } from "../../components/crud";
import { ChartSkeleton, ErrorState, PageTitle, Skeleton, StaleBanner, dropLabel, dropWhen, fmt1, fmt2, fmtDateTime, fmtTemp, formatBytes, jakartaDayKey, nf, onuDisplayName, onuStatusKey, ponLabel, validRxDbm, vendorLabel } from "../../components/data";
import { HISTORY_GAP_MS, HISTORY_RANGE_MS, HISTORY_RANGES, TimeAxis, areaPath, axisTick, axisTickLabels, niceTop, segPoints, signalDomain, type HistoryRange } from "../../components/onu/detail/shared";
import { Button } from "../../components/ui/button";
import { EmptyState } from "../../components/ui/EmptyState";
import { KpiCard } from "../../components/ui/KpiCard";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { PillTabs, pillTabId } from "../../components/ui/PillTabs";
import { OpticalBadge } from "../../components/ui/OpticalBadge";
import { StatusBadge } from "../../components/ui/StatusBadge";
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
  traffic: { title: "Riwayat trafik" },
  signal: { title: "Riwayat sinyal" },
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
                               // Seri sinyal: berapa ONU yang menyumbang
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
function LineChart({ series, unit, lo, hi, gapMs, height = "h-44", fmtY = axisTick, emptyText, dropT, loading = false, domain, resetKey, label }: {
  series: Series[]; unit: string; lo: number; hi: number; gapMs: number;
  /** Nama grafik pemiliknya (OLT atau ONU): halaman ini memasang
   *  belasan grafik, nama "Grafik Mbps" yang sama untuk semuanya
   *  membuat pembaca layar tidak bisa membedakan grafik mana yang
   *  sedang difokuskan. */
  label?: string;
  height?: string; fmtY?: (v: number) => string; emptyText: string;
  /** Cap waktu putus terakhir: garis penanda bertanggal (prototipe 16-17). */
  dropT?: number | null;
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
    label: label ?? `Grafik ${unit}`,
  });
  if (all.length === 0) {
    if (loading) {
      return (
        <div>
          <span className="sr-only">Memuat grafik</span>
          <ChartSkeleton />
        </div>
      );
    }
    return <p className="py-8 text-center text-sm text-muted">{emptyText}</p>;
  }
  const span = hi - lo || 1;
  const x = (t: number) => (tEnd === tStart ? 50 : ((t - tStart) / (tEnd - tStart)) * 100);
  const y = (v: number) => 100 - ((v - lo) / span) * 100;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => hi - f * span);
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
  const chartSummary = series.map((s) => {
    const vals = s.points.filter((p) => p.v !== null).map((p) => p.v as number);
    return vals.length > 0 ? `${s.label} maks ${fmtValue(Math.max(...vals))}` : `${s.label} tanpa data`;
  }).join(", ");
  const chartBreaks = segs.reduce((n, s) => n + Math.max(0, s.lines.length + s.dots.length - 1), 0);
  const chartLabel = `Grafik ${unit}, ${fmtDateTime(new Date(tStart).toISOString())} sampai ${fmtDateTime(new Date(tEnd).toISOString())}, ${chartSummary}, ${nf.format(all.length)} titik, ${chartBreaks > 0 ? `garis terputus ${nf.format(chartBreaks)} kali karena celah data` : "tanpa celah data"}`;
  return (
    <div>
      <div className="flex gap-2.5">
        {/* Satuan di atas tick seperti grafik Detail ONU (gaya dummy):
            sebelumnya satuan berdiri di bawah sumbu waktu sehingga dua
            halaman grafik membaca sumbu dengan urutan berbeda. */}
        <div className={`flex ${height} w-12 shrink-0 flex-col py-1 text-right font-mono-num text-[11px] text-muted`}>
          <span className="mb-1 font-sans font-bold text-muted">{unit}</span>
          <span className="flex flex-1 flex-col justify-between">
            {(fmtY === axisTick ? axisTickLabels(ticks) : ticks.map((t) => fmtY(t))).map((label, i) => <span key={i}>{label}</span>)}
          </span>
        </div>
        <div className="min-w-0 grow">
          <div {...hover.containerProps} className="relative touch-pan-y rounded-md outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
            <svg viewBox="0 0 100 100" preserveAspectRatio="none" className={`${height} block w-full`} role="img"
                 aria-label={chartLabel}>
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
                    <polyline key={i} points={segPoints(pts)} fill="none" stroke="currentColor" strokeWidth="1.4"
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
          <TimeAxis tStart={tStart} tEnd={tEnd} />
        </div>
      </div>
      {/* Penanda legenda berupa segmen garis seperti ChartLegend Detail
          ONU, bukan kotak: seri yang digambar garis dibaca dari garis
          yang sama di legenda (putaran 54). */}
      {/* Legenda menyebut maks tiap seri seperti legenda Detail ONU:
          nama seri saja memaksa mata menebak puncak dari sumbu,
          padahal angka persisnya sudah dihitung ringkasan grafik. */}
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        {series.map((s) => {
          const vals = s.points.filter((p) => p.v !== null).map((p) => p.v as number);
          return (
            <span key={s.label} className="inline-flex items-center gap-1.5">
              <span aria-hidden className={`inline-block h-0.5 w-4 shrink-0 rounded ${s.swatch}`} />
              <span className="font-semibold text-ink">{s.label}</span>
              {vals.length > 0 && <span className="font-mono-num whitespace-nowrap">maks {fmtValue(Math.max(...vals))}</span>}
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

/* Warna seri sama dengan grafik Detail ONU dan LIVE: Unduh cobalt brand,
   Unggah oranye token chart-up, supaya makna warna tidak berubah antar
   halaman. */
const trafficSeries = (points: TrafficHistoryPoint[]): Series[] => [
  {
    label: "Unduh", line: "text-brand", dot: "fill-brand", swatch: "bg-brand",
    points: points.map((p) => ({ t: Date.parse(p.sampled_at), v: p.in_bps === null ? null : p.in_bps / 1e6 })),
  },
  {
    label: "Unggah", line: "text-chart-up", dot: "fill-chart-up", swatch: "bg-chart-up",
    points: points.map((p) => ({ t: Date.parse(p.sampled_at), v: p.out_bps === null ? null : p.out_bps / 1e6 })),
  },
];

/** Tab Grafik: agregat trafik dan sinyal per OLT dari endpoint
 *  /api/settings/graph-data/series (dihitung server dari seluruh ONU
 *  dalam cakupan), plus grafik kecil per ONU dari endpoint histori. */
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
  // Total menyusut (ONU terhapus) tidak boleh meninggalkan halaman
  // kosong di luar halaman terakhir: jepit ke halaman terakhir dan
  // muat ulang halaman itu.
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
    refetch: trafficBatch.refetch,
  }));
  const seriesRange = range === "24h" ? "1d" : range === "48h" ? "2d" : range === "7d" ? "1w" : "1m";
  const oltTraffic = useQuery({
    queryKey: ["graph-series", "traffic", oltId, seriesRange],
    queryFn: () => api<GraphSeries>(`/api/settings/graph-data/series${qs({ kind: "traffic", range: seriesRange, olt_id: oltId ?? "" })}`),
    enabled: oltId !== null,
    retry: retryHistori,
    staleTime: 300_000,
  });
  const oltSignal = useQuery({
    queryKey: ["graph-series", "signal", oltId, seriesRange],
    queryFn: () => api<GraphSeries>(`/api/settings/graph-data/series${qs({ kind: "signal", range: seriesRange, olt_id: oltId ?? "" })}`),
    enabled: oltId !== null,
    retry: retryHistori,
    staleTime: 300_000,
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
  const trafficPeak = Math.max(0, ...aggTraffic.down.map((p) => p.v ?? 0), ...aggTraffic.up.map((p) => p.v ?? 0));
  // Cakupan rata-rata sinyal pada seluruh rentang terpilih: bila hanya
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
  const signalValues = aggSignal.map((p) => p.v).filter((v): v is number => v !== null);
  const [signalLo, signalHi] = signalValues.length
    ? signalDomain(Math.min(Math.min(...signalValues) - 2.5, -27.25), Math.max(Math.max(...signalValues) + 2.5, -24.75))
    : [-30, -20];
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

  if (olts.length === 0) {
    /* Keadaan kosong setingkat halaman: sebab plus satu aksi menuju
       OLT Management, bentuk EmptyState yang sama dengan tabel lain. */
    return (
      <EmptyState
        icon={<ChartLine size={22} aria-hidden />}
        message="Belum ada OLT, jadi belum ada grafik yang bisa ditampilkan."
        action={<Link to="/settings/olts" className={buttonClass("primary", "md")}>Tambah OLT</Link>}
      />
    );
  }
  return (
    <>
      <div className="mb-5 flex flex-wrap items-center gap-3">
        <select value={oltId ?? ""} onChange={(e) => { setOltId(Number(e.target.value)); setOnuPage(1); }}
                aria-label="Pilih OLT" className={filterInput}>
          {olts.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
        </select>
        <div className="w-full sm:ml-auto sm:w-auto">
          <SegmentedControl label="Rentang grafik" value={range} onChange={setRange} options={RANGES} className="flex w-full justify-between sm:inline-flex sm:w-auto" />
        </div>
      </div>

      {detail.isPending || (onus.isPending && !d) ? (
        <Skeleton text="Memuat grafik…" rows={5} />
      ) : !d ? (
        <ErrorState message={`Gagal memuat grafik: ${detail.error?.message ?? ""}`}
                    onRetry={() => detail.refetch()} retryBusy={detail.isFetching} />
      ) : (
        <>
          {detail.isError && <StaleBanner onRetry={() => detail.refetch()} busy={detail.isFetching} />}
          {d.status !== "online" && (
            <p className="mb-4 rounded-card border border-down/30 bg-down/10 px-4 py-3 text-sm text-down" role="alert">
              OLT {d.name} tidak terjangkau.{" "}
              {d.last_sync_at
                ? `Grafik di bawah adalah riwayat tersimpan sampai sinkron terakhir ${fmtDateTime(d.last_sync_at)}; status ONU kini belum diketahui.`
                : "Belum pernah tersinkron. Status ONU kini belum diketahui."}
            </p>
          )}
          <section className="entrance rounded-card border border-subtle bg-surface p-5 shadow-card sm:p-6">
            <h2 className="mb-4 text-lg font-semibold text-balance text-ink">OLT {d.name} · {vendorLabel(d.vendor)} {d.model}</h2>
            <div className="grid gap-4 lg:grid-cols-2">
              <div className="rounded-xl border border-subtle bg-subtle p-4 sm:p-5">
                <h3 className="mb-2 text-sm font-semibold text-ink">Trafik OLT {d.name}</h3>
                {oltTraffic.isError && !oltTraffic.data ? (
                  <div className="flex min-h-44 flex-col items-center justify-center gap-2 px-2 text-center">
                    <p className="text-sm text-down" role="alert">Riwayat trafik OLT gagal dimuat: {oltTraffic.error.message}</p>
                    <Button size="sm" aria-label={`Coba lagi riwayat trafik OLT ${d.name}`} onClick={() => oltTraffic.refetch()} busy={oltTraffic.isFetching}>Coba lagi</Button>
                  </div>
                ) : (
                  <>
                    {oltTraffic.isError && <StaleBanner onRetry={() => oltTraffic.refetch()} busy={oltTraffic.isFetching} />}
                    <LineChart
                      label={`Grafik trafik OLT ${d.name}`}
                      unit="Mbps" lo={0} hi={niceTop(trafficPeak)} gapMs={AGG_BUCKET_MS[range] * 2.5}
                      loading={oltTraffic.isPending} domain={chartDomain}
                      resetKey={`olt-traffic:${oltId}:${range}`}
                      emptyText="Belum ada sampel trafik. Tunggu sinkron berikutnya."
                      series={[
                        { label: "Unduh", line: "text-brand", dot: "fill-brand", swatch: "bg-brand", points: aggTraffic.down },
                        { label: "Unggah", line: "text-chart-up", dot: "fill-chart-up", swatch: "bg-chart-up", points: aggTraffic.up },
                      ]}
                    />
                  </>
                )}
              </div>
              <div className="rounded-xl border border-subtle bg-subtle p-4 sm:p-5">
                <h3 className="mb-2 text-sm font-semibold text-ink">Sinyal OLT {d.name}</h3>
                {oltSignal.isError && !oltSignal.data ? (
                  <div className="flex min-h-44 flex-col items-center justify-center gap-2 px-2 text-center">
                    <p className="text-sm text-down" role="alert">Riwayat sinyal OLT gagal dimuat: {oltSignal.error.message}</p>
                    <Button size="sm" aria-label={`Coba lagi riwayat sinyal OLT ${d.name}`} onClick={() => oltSignal.refetch()} busy={oltSignal.isFetching}>Coba lagi</Button>
                  </div>
                ) : (
                  <>
                    {oltSignal.isError && <StaleBanner onRetry={() => oltSignal.refetch()} busy={oltSignal.isFetching} />}
                    <LineChart
                      label={`Grafik sinyal OLT ${d.name}`}
                      unit="dBm" lo={signalLo} hi={signalHi} gapMs={AGG_BUCKET_MS[range] * 2.5}
                      loading={oltSignal.isPending} domain={chartDomain}
                      resetKey={`olt-signal:${oltId}:${range}`}
                      emptyText="Belum ada sampel Rx. Tunggu sinkron berikutnya."
                      series={[
                        { label: "Rata-rata ONU Rx", line: "text-brand", dot: "fill-brand", swatch: "bg-brand", points: aggSignal },
                      ]}
                    />
                    {signalPartial && (
                      <p className="mt-2 text-xs text-muted">
                        {signalPartial.low.onu_measured === signalPartial.high.onu_measured && signalPartial.low.onu_total === signalPartial.high.onu_total
                          ? `Rata-rata dari ${nf.format(signalPartial.low.onu_measured as number)} dari ${nf.format(signalPartial.low.onu_total as number)} ONU pada rentang ini.`
                          : `Cakupan rata-rata pada rentang ini: terendah ${nf.format(signalPartial.low.onu_measured as number)} dari ${nf.format(signalPartial.low.onu_total as number)} ONU, tertinggi ${nf.format(signalPartial.high.onu_measured as number)} dari ${nf.format(signalPartial.high.onu_total as number)} ONU.`}
                      </p>
                    )}
                  </>
                )}
              </div>
            </div>
            <p className="mt-3 text-xs text-muted">
              Agregat dihitung server dari seluruh ONU OLT ini: trafik rata-rata laju per keranjang waktu, sinyal rata-rata Rx per keranjang waktu. Grafik kecil di bawah menampilkan seluruh ONU OLT ini per halaman.
            </p>
            <div className="mt-4 grid grid-cols-2 gap-4 lg:grid-cols-4">
              {/* Konteks KPI jujur dan tabular seperti Dashboard: LOS 0
                  bukan "kabel fiber putus", kapasitas nol tampil strip,
                  angka konteks memakai font-mono-num. flat: ubin di
                  dalam kartu OLT tidak membawa shadow sendiri
                  (putaran 57). */}
              <KpiCard flat label="Total ONU" value={nf.format(d.onu_count)} context={d.pon_port_count * d.max_onu_per_port > 0 ? <>kapasitas <span className="font-mono-num">{nf.format(d.pon_port_count * d.max_onu_per_port)}</span></> : "—"} icon={<Broadcast size={16} aria-hidden />} />
              <KpiCard flat label="Online" value={d.status !== "online" ? "—" : nf.format(online)} context={d.status !== "online" ? <><span className="font-mono-num">{nf.format(d.onu_by_status.unknown ?? 0)}</span> belum diketahui</> : d.onu_count > 0 ? <><span className="font-mono-num">{fmt1((online / d.onu_count) * 100)}%</span> dari total</> : "belum ada ONU"} icon={<Globe size={16} aria-hidden />} tint="up" />
              <KpiCard flat label="LOS" value={d.status !== "online" ? "—" : <span className={los > 0 ? "text-down" : undefined}>{nf.format(los)}</span>} context={d.status !== "online" ? "belum diketahui" : los > 0 ? "kabel fiber putus" : "tidak ada LOS"} icon={<LinkBreak size={16} aria-hidden />} tint={d.status === "online" && los > 0 ? "down" : "idle"} />
              <KpiCard flat label="Suhu" value={fmtTemp(d.temperature_c)} context={d.last_sync_at ? <>sinkron <span className="font-mono-num">{fmtDateTime(d.last_sync_at)}</span></> : "belum pernah tersinkron"} icon={<Thermometer size={16} aria-hidden />} tint="idle" />
            </div>
          </section>

          <section className="entrance mt-5">
            <h2 className="mb-1 text-lg font-semibold text-balance text-ink">Grafik per ONU pada OLT {d.name}</h2>
            <p className="mb-4 text-sm text-muted">
              {onus.data ? "Buka Detail ONU untuk riwayat lengkapnya." : "Memuat daftar ONU…"}
            </p>
            {onus.isError && onus.data && <StaleBanner onRetry={() => onus.refetch()} busy={onus.isFetching} />}
            {onus.isError && !onus.data ? (
              <ErrorState message={`Gagal memuat daftar ONU: ${onus.error.message}`} onRetry={() => onus.refetch()} retryBusy={onus.isFetching} />
            ) : onus.isPending ? (
              <Skeleton text="Memuat daftar ONU…" rows={3} />
            ) : rows.length === 0 ? (
              <EmptyState icon={<ChartLine size={22} aria-hidden />} message="Belum ada ONU terdaftar di OLT ini." />
            ) : (
              <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                {rows.map((o, i) => {
                  const pts = traffic[i]?.data ?? [];
                  const peak = Math.max(0, ...pts.flatMap((p) => [(p.in_bps ?? 0) / 1e6, (p.out_bps ?? 0) / 1e6]));
                  const dropped = o.status !== "online" && o.last_down_at;
                  const dropT = dropped ? Date.parse(o.last_down_at as string) : null;
                  return (
                    <article key={o.id} className="rounded-card border border-subtle bg-surface p-5 shadow-card sm:p-6">
                      <div className="mb-3 flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          {/* Nama adalah jalan utama ke Detail ONU: target sentuh
                              44px, bukan baris teks 18px (probe tangkapan 0100). */}
                          <Link to={`/onu/${o.id}`} title={onuDisplayName(o)}
                                className="flex min-h-11 min-w-0 items-center text-sm font-semibold text-brand-text hover:underline">
                            {/* Nama membungkus dua baris, tidak terpotong
                                elipsis: title tidak terjangkau sentuhan
                                (putaran 20, pola kartu Configured). Tanpa
                                nama jatuh ke nomor seri (onuDisplayName). */}
                            <span className="line-clamp-2 break-words">{onuDisplayName(o)}</span>
                          </Link>
                          {/* Serial patah di tepi kartu, bukan elipsis
                              ber-title: sentuhan tidak punya tooltip
                              untuk memulihkan serial yang terpotong. */}
                          <p className="font-mono-num text-xs break-all text-muted">{o.serial_number} · {ponLabel(o.slot, o.port, o.onu_index)}</p>
                        </div>
                        <StatusBadge status={onuStatusKey(o)} reason={o.last_down_reason} withLabel={false} />
                      </div>
                      {traffic[i]?.isError ? (
                        /* Galat histori bukan "belum ada sampel": keadaan
                           jujurnya teks galat + coba lagi (pola kartu
                           optik Detail ONU), setinggi area grafik supaya
                           kartu tetap sejajar. */
                        <div className="flex h-[9.75rem] flex-col items-center justify-center gap-2 px-2 text-center">
                          <p className="text-sm text-down" role="alert">Riwayat trafik gagal dimuat.</p>
                          <Button size="sm" aria-label={`Coba lagi riwayat trafik ${onuDisplayName(o)}`} onClick={() => traffic[i]?.refetch()} busy={traffic[i]?.isFetching}>Coba lagi</Button>
                        </div>
                      ) : pts.length >= 2 && peak === 0 && !(traffic[i]?.isPending ?? false) ? (
                        /* Semua sampel nol: garis rata di dasar sumbu terbaca
                           seperti sumbu itu sendiri. Keadaan jujurnya teks,
                           setinggi area grafik supaya kartu tetap sejajar. */
                        <div className="flex h-[9.75rem] flex-col items-center justify-center gap-2 px-2 text-center">
                          <ChartLine size={22} aria-hidden className="text-faint" />
                          <p className="text-sm text-muted">Semua sampel 0 Mbps pada rentang ini.</p>
                          {/* Garis dasar sumbu: area grafik tetap terbaca
                              sebagai grafik bernilai nol, bukan kartu rusak. */}
                          <div aria-hidden className="mt-1 w-full max-w-56 border-b border-line" />
                        </div>
                      ) : (
                        <LineChart
                          label={`Grafik trafik ${onuDisplayName(o)}`}
                          unit="Mbps" lo={0} hi={niceTop(peak)} gapMs={HISTORY_GAP_MS[range]} height="h-28"
                          loading={traffic[i]?.isPending ?? false}
                          resetKey={`onu-traffic:${o.serial_number}:${range}`}
                          emptyText="Belum ada sampel trafik."
                          series={trafficSeries(pts)} dropT={dropT} domain={chartDomain}
                        />
                      )}
                      {/* Slot catatan putus dicadangkan setinggi satu baris
                          mulai sm supaya baris Rx sejajar antar kartu
                          sebaris; di mobile satu kolom slot kosong itu
                          hanya ruang mati, jadi disembunyikan. */}
                      <p className={`mt-1.5 font-mono-num text-[11px] text-down ${dropped ? "" : "hidden sm:block sm:min-h-[1.125rem]"}`}>
                        {dropped
                          ? `${dropLabel(o.status)} ${dropWhen(o.last_down_at as string)} · trafik kini 0 Mbps`
                          : ""}
                      </p>
                      {/* Satu jalan ke Detail ONU: tautan nama di kepala
                          kartu. Tautan kaki "Buka Detail ONU" dibuang
                          putaran 20 supaya kartu tidak punya dua target
                          untuk aksi yang sama. */}
                      <p className="mt-1.5 flex items-center gap-2 text-xs text-muted">
                        <span className="flex items-center gap-1.5">Rx <OpticalBadge dbm={o.rx_power_dbm} status={onuStatusKey(o)} /></span>
                      </p>
                    </article>
                  );
                })}
              </div>
            )}
            {onus.data && (
              <PageFooter from={rows.length ? (page - 1) * 12 + 1 : 0} to={(page - 1) * 12 + rows.length}
                          total={onus.data.total} unit="ONU">
                {totalPages > 1 && <Pagination page={page} pages={totalPages} onPage={setOnuPage} label="Paginasi grafik per ONU" />}
              </PageFooter>
            )}
          </section>
        </>
      )}
    </>
  );
}

function GraphCard({ kind, stat, retention, olts, isSuperadmin }: {
  kind: Kind; stat: Stat | undefined; retention: Retention; olts: Olt[]; isSuperadmin: boolean;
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
    mutationFn: (days: number) => api<Retention>("/api/settings/graph-data/retention", {
      method: "PUT", json: { ...retention, [kind]: days },
    }),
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
    // "N baris ditemukanM baris dihapus." menempel tanpa pemisah.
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
  };
  // Fokus tujuan klik Pratinjau yang terhalang (tanggal kurang atau
  // rentangnya tidak sah): isian tanggal pertama yang bermasalah.
  const dateFromRef = useRef<HTMLInputElement>(null);
  const dateToRef = useRef<HTMLInputElement>(null);

  // Rentang tidak sah dicegah di klien dengan kalimat yang sama seperti
  // backend: sebelumnya Pratinjau tetap aktif dan galat baru muncul
  // sesudah permintaan terkirim.
  const today = jakartaDayKey(Date.now()) ?? "";
  const dateError = form.date_from && form.date_to && form.date_from > form.date_to
    ? "Tanggal awal tidak boleh setelah tanggal akhir."
    : form.date_to && today && form.date_to > today
      ? "Tanggal akhir tidak boleh di masa depan."
      : "";

  const changeRetention = (days: number) => {
    // Mempersingkat = data lama ikut terhapus: retensi baru > 0 dan lebih
    // ketat dari yang berjalan (termasuk dari nonaktif ke jumlah hari).
    const stricter = days > 0 && (retention[kind] === 0 || days < retention[kind]);
    if (stricter) setRetentionConfirm(days);
    else saveRetention.mutate(days);
  };

  return (
    <section data-graph-kind={kind} className="entrance w-full overflow-hidden rounded-card border border-subtle bg-surface p-5 shadow-card sm:p-6">
      <div className="mb-4 flex items-center gap-2">
        <h2 className="text-lg font-semibold text-balance text-ink">{meta.title}</h2>
      </div>

      <dl className="mb-5 grid grid-cols-2 gap-x-4 gap-y-3">
        <MetaItem label="Baris" mono>{stat ? nf.format(stat.rows) : "—"}</MetaItem>
        {/* Label pendek supaya tidak membungkus dua baris di grid 2 kolom
            mobile dan nilai Ukuran tetap sejajar dengan nilai Baris. */}
        {/* Byte persis ikut terbaca pembaca layar: formatBytes
            membulatkan, dan ukuran persis menentukan keputusan hapus. */}
        <MetaItem label="Ukuran semua OLT" mono>{formatBytes(stat?.size_bytes ?? null)}{stat?.size_bytes != null && <span className="sr-only"> ({nf.format(stat.size_bytes)} byte)</span>}</MetaItem>
        <MetaItem label="Tertua" mono>{fmtDateTime(stat?.oldest_at ?? null)}</MetaItem>
        <MetaItem label="Terbaru" mono>{fmtDateTime(stat?.newest_at ?? null)}</MetaItem>
      </dl>
      {!stat
        ? <p className="mb-5 text-sm text-muted">Statistik jenis ini tidak terbaca dari server.</p>
        : stat.rows === 0 && <p className="mb-5 text-sm text-muted">Belum ada data riwayat.</p>}

      {/* Margin bawah pembungkus Field dinetralkan supaya bantalan kotak
          rata; jarak label ke isian tetap 6px seperti Field lain. */}
      <div className="mb-6 rounded-xl bg-sunken p-4 [&>div]:mb-0">
        <Field label="Retensi hapus otomatis">
          <select
            aria-label={`Retensi ${meta.title}`}
            className={input}
            value={retention[kind]}
            disabled={saveRetention.isPending || !isSuperadmin}
            onChange={(e) => changeRetention(Number(e.target.value))}
          >
            {retentionDays.map((days) => <option key={days} value={days}>{days === 0 ? "Nonaktif" : `${days} hari`}</option>)}
          </select>
        </Field>
        {!isSuperadmin && <p className="mt-2 text-xs text-muted">Retensi berlaku global untuk semua OLT; hanya Superadmin yang bisa mengubahnya.</p>}
        {saveRetention.isSuccess && <p aria-live="polite" className="mt-2 text-xs text-up">Tersimpan</p>}
        {saveRetention.error && <p role="alert" className="mt-2 text-xs text-down">{saveRetention.error.message}</p>}
      </div>

      <h3 className="mb-3 text-sm font-semibold text-ink">Hapus manual</h3>
      {/* Input tanggal native sempit di 2 kolom mobile: tumpuk 1 kolom di
          bawah sm, berdampingan mulai sm. */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <Field label="Dari tanggal" required>
          <input ref={dateFromRef} aria-label={`Dari tanggal ${meta.title}`} className={`${input} font-mono-num`} type="date" lang="id-ID" max={today}
                 value={form.date_from} onChange={(e) => change("date_from", e.target.value)} />
        </Field>
        {/* Galat rentang menempel ke isian Sampai tanggal lewat
            Field (aria-invalid + aria-describedby), bukan paragraf
            lepas yang tidak terhubung ke isian mana pun. */}
        <Field label="Sampai tanggal" required error={dateError || undefined}>
          <input ref={dateToRef} aria-label={`Sampai tanggal ${meta.title}`} className={`${input} font-mono-num`} type="date" lang="id-ID" max={today}
                 value={form.date_to} onChange={(e) => change("date_to", e.target.value)} />
        </Field>
        <div className="sm:col-span-2">
          <Field label="OLT">
            <select aria-label={`OLT ${meta.title}`} className={input} value={form.olt_id}
                    onChange={(e) => change("olt_id", e.target.value)}>
              <option value="">Semua OLT dalam cakupan</option>
              {olts.map((olt) => <option key={olt.id} value={olt.id}>{olt.name}</option>)}
            </select>
          </Field>
        </div>
        <div className="sm:col-span-2">
          <Field label="Nomor seri ONU (hanya ONU ini)">
            <input aria-label={`Nomor seri ONU ${meta.title}`} className={`${input} font-mono-num`}
                   placeholder="Contoh: ZTEGCF02AD72" autoComplete="off"
                   value={form.onu_serial} onChange={(e) => change("onu_serial", e.target.value)} />
          </Field>
        </div>
        {isSuperadmin && (
          <div className="sm:col-span-2">
            <Field label="ID OLT terhapus">
              <input aria-label={`ID OLT terhapus ${meta.title}`} className={`${input} font-mono-num`} inputMode="numeric"
                     value={form.deleted_olt_id}
                     onChange={(e) => change("deleted_olt_id", e.target.value.replace(/\D/g, ""))} />
              <span className="mt-1 block text-xs text-muted">Hanya Superadmin.</span>
            </Field>
          </div>
        )}
      </div>
      <div className="mt-3 flex min-h-8 flex-wrap items-center justify-between gap-3">
        <p aria-live="polite" className="text-sm text-muted">
          {preview && `${nf.format(preview.total)} baris ditemukan.`}
          {deleted && `${nf.format(deleted.total)} baris dihapus.`}
          {!preview && !deleted && (!form.date_from || !form.date_to) && "Isi kedua tanggal untuk pratinjau."}
        </p>
        <div className="flex gap-2">
          {/* md (42px) seperti isian form di atasnya: baris aksi form,
              bukan aksi baris tabel (tangkapan putaran 48).
              Terhalang, bukan mati diam: klik dengan tanggal kurang
              atau rentang tidak sah memindahkan fokus ke isian
              tanggal yang bermasalah; sebabnya sudah terbaca di
              baris status dan galat rentang di atas tombol. */}
          <Button id={`graph-preview-${kind}`} variant="primary" busy={previewDelete.isPending} aria-label={`Pratinjau hapus ${meta.title}`}
                  blocked={!form.date_from || !form.date_to || !!dateError}
                  disabled={previewDelete.isPending}
                  onClick={() => {
                    if (!form.date_from) { dateFromRef.current?.focus(); return; }
                    if (!form.date_to || dateError) { dateToRef.current?.focus(); return; }
                    previewDelete.mutate();
                  }}>Pratinjau</Button>
          {preview && preview.total > 0 && (
            <Button variant="danger" aria-label={`Hapus ${meta.title}`} onClick={() => setConfirm(true)}>Hapus</Button>
          )}
        </div>
      </div>
      {/* Rincian pratinjau: per jenis dari `deleted`, plus per OLT dari `by_olt`
       *  (backend mengelompokkan baris histori lewat ONU -> olt_id, dalam
       *  rentang dan cakupan yang sama). Kartu ini hanya meminta satu jenis,
       *  jadi rincian per jenisnya satu baris; rincian per OLT muncul bila
       *  pratinjau mencakup lebih dari satu OLT. */}
      {preview && Object.entries(preview.deleted).length > 0 && (
        <ul className="mt-2 space-y-1 text-xs text-muted">
          {Object.entries(preview.deleted).map(([k, v]) => (
            <li key={k}>{k === "traffic" ? "Riwayat trafik" : k === "signal" ? "Riwayat sinyal" : k}: {nf.format(v)} baris</li>
          ))}
          {(preview.by_olt ?? []).length > 0 && (
            <li className="pt-1 font-semibold text-ink">Per OLT:</li>
          )}
          {(preview.by_olt ?? []).map((o) => (
            <li key={o.olt_id}>{o.olt_name ?? `OLT #${o.olt_id}`}: {nf.format(o.total)} baris</li>
          ))}
        </ul>
      )}
      {deleted && (deleted.by_olt ?? []).length > 0 && (
        <ul className="mt-2 space-y-1 text-xs text-muted">
          <li className="font-semibold text-ink">Terhapus per OLT:</li>
          {deleted.by_olt!.map((o) => (
            <li key={o.olt_id}>{o.olt_name ?? `OLT #${o.olt_id}`}: {nf.format(o.total)} baris</li>
          ))}
        </ul>
      )}
      {(previewDelete.error || remove.error) && (
        <p role="alert" className="mt-2 text-xs text-down">{(previewDelete.error ?? remove.error)?.message}</p>
      )}

      {retentionConfirm !== null && (
        <Confirm
          title={`Ubah retensi ke ${retentionConfirm} hari?`}
          body="Data lebih lama dari itu akan dihapus."
          action="Simpan"
          /* Simpan BUKAN aksi destruktif: tombol aksi primary cobalt, bukan
             rose (default danger Confirm adalah true untuk Hapus). */
          danger={false}
          busy={saveRetention.isPending}
          error={saveRetention.error?.message}
          onClose={() => setRetentionConfirm(null)}
          onConfirm={() => saveRetention.mutate(retentionConfirm)}
        />
      )}

      {confirm && preview && (
        <Confirm
          title={`Hapus ${meta.title}`}
          body={`${nf.format(preview.total)} baris akan dihapus permanen.`}
          action="Hapus data"
          busy={remove.isPending}
          error={remove.error?.message}
          onClose={() => setConfirm(false)}
          onConfirm={() => remove.mutate()}
        />
      )}
    </section>
  );
}

export function GraphData() {
  const { me } = useAuth();
  const [params, setParams] = useSearchParams();
  const tab = params.get("tab") === "hapus" ? "hapus" : "grafik";
  const setTab = (t: "grafik" | "hapus") => {
    const p = new URLSearchParams(params);
    if (t === "grafik") p.delete("tab"); else p.set("tab", t);
    setParams(p, { replace: true });
  };
  const stats = useQuery({
    queryKey: ["graph-data", "stats"],
    queryFn: () => api<Stat[]>("/api/settings/graph-data/stats"),
    enabled: tab === "hapus",
  });
  const retention = useQuery({
    queryKey: ["graph-data", "retention"],
    queryFn: () => api<Retention>("/api/settings/graph-data/retention"),
    enabled: tab === "hapus",
  });
  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts") });
  const failed = stats.error ?? retention.error ?? olts.error;
  // Galat penyegaran latar tidak menghapus data lama: ErrorState penuh
  // hanya bila query yang gagal belum pernah memberi data.
  const failedWithoutData =
    (stats.isError && !stats.data) || (retention.isError && !retention.data) || (olts.isError && !olts.data);
  const stale = (stats.isError && !!stats.data) || (retention.isError && !!retention.data) || (olts.isError && !!olts.data);

  return (
    <>
      <PageTitle title="Graph Data" icon={<ChartLine size={16} aria-hidden />} />
      <p className="mb-4 text-sm text-secondary">Grafik trafik dan sinyal per OLT beserta ONU di dalamnya, dan hapus data riwayat.</p>
      <div className="mb-4">
        <PillTabs
          label="Tab Graph Data"
          idPrefix="graph-data"
          tabs={[{ value: "grafik", label: "Grafik" }, { value: "hapus", label: "Hapus data riwayat" }] as const}
          value={tab}
          onChange={setTab}
        />
      </div>
      <div role="tabpanel" id={pillTabId("graph-data", tab, "panel")} aria-labelledby={pillTabId("graph-data", tab, "tab")} tabIndex={0} className="outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
      {tab === "grafik" ? (
        olts.isPending ? (
          <Skeleton text="Memuat data grafik…" rows={6} />
        ) : olts.isError && !olts.data ? (
          <ErrorState page message={olts.error.message} onRetry={() => olts.refetch()} retryBusy={olts.isFetching} />
        ) : (
          <>
            {olts.isError && <StaleBanner onRetry={() => olts.refetch()} busy={olts.isFetching} />}
            <GraphCharts olts={olts.data ?? []} />
          </>
        )
      ) : stats.isPending || retention.isPending || olts.isPending ? (
        <Skeleton text="Memuat data grafik…" rows={6} />
      ) : failedWithoutData || !retention.data || !stats.data ? (
        <ErrorState page message={failed?.message ?? "Gagal memuat"} onRetry={() => {
          stats.refetch(); retention.refetch(); olts.refetch();
        }} retryBusy={stats.isFetching || retention.isFetching || olts.isFetching} />
      ) : (
        <>
          {stale && <StaleBanner onRetry={() => { stats.refetch(); retention.refetch(); olts.refetch(); }} busy={stats.isFetching || retention.isFetching || olts.isFetching} />}
          <div data-graph-grid className="grid gap-4 lg:grid-cols-2">
            {(["traffic", "signal"] as Kind[]).map((kind) => (
              <GraphCard key={kind} kind={kind} retention={retention.data}
                         stat={stats.data.find((row) => row.kind === kind)} olts={olts.data ?? []}
                         isSuperadmin={me.role === "superadmin"} />
            ))}
          </div>
        </>
      )}
      </div>
    </>
  );
}
