/** Kartu optik Detail ONU (Tahap 2A): section `Traffic & Signal History`
 *  (grafik histori traffic + grafik Rx + pita status history).
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx`. Ambang signal tetap
 *  `RX_BUCKETS` di `components/data.tsx` (tidak pernah dihitung ulang di sini);
 *  grafik hanya menggambar sampel yang benar-benar tersimpan di DB.
 */
import type { UseQueryResult } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { ChartDot, ChartLiveRegion, ChartPopup, useChartHover } from "../../chartHover";
import { BytesText, ChartSkeleton, ErrorState, RX_BUCKETS, StaleBanner, dashSr, dropLabel, dropWhen, fmt1, fmtDateTime, fmtDayMonthMs, fmtTime, formatBytes, nf, pluralUnit, statusLabel, validRxDbm } from "../../data";
import type { SignalPoint, TrafficHistoryPoint } from "../../../lib/api";
import { SectionHeader } from "../../ui/SectionHeader";
import { SegmentedControl } from "../../ui/SegmentedControl";
import { TitleIcon } from "../icons";
import { insetCardShell } from "../../ui/Card";
import {
  ChartLegend, DummyXAxis, HISTORY_GAP_MS, HISTORY_RANGE_MS, HISTORY_RANGES, YAxis, YAxisSpacer, areaPath,
  axisTickLabels, comma, downloadChartPng, downloadCsv,
  dummyXLabels, mbpsId, segPoints, signalDomain, trafficTickLabels,
  type ChartSeg, type HistoryRange,
} from "./shared";
import { onuCardShell } from "./shared";
import { ArrowsOut } from "@phosphor-icons/react";
import { MetaSegments, legendRow, mutedText11, skeletonTitle, touchH, mutedText, mutedTextXs, titleSm } from "../../crud";
import { Button } from "../../ui/button";
import { ModalShell } from "../modals/ModalShell";

/** Rentang histori bersama Detail ONU dan Graph Data (shared.tsx);
 *  nama RangeKey dipertahankan untuk pemanggil halaman Detail ONU. */
export type RangeKey = HistoryRange;

/** Jendela sumbu waktu berakhir di SEKARANG, bukan di sampel last:
 *  ujung di sampel last membuat data lama menempel di tepi kanan dan
 *  terbaca sebagai data kini saat sampler berhenti. Awal jendela mengikuti
 *  rentang terpilih (sampel pertama yang lebih tua tetap masuk). */
function chartWindow(finiteTimes: number[], range: RangeKey): { tStart: number; tEnd: number } {
  const tEnd = Date.now();
  const first = finiteTimes.length ? Math.min(...finiteTimes) : tEnd;
  return { tStart: Math.min(first, tEnd - HISTORY_RANGE_MS[range]), tEnd };
}

/** Sampel last lebih tua dari ambang kesegaran = legenda menulis
 *  "last HH:MM", bukan "now": nilai lama tidak boleh mengaku kini. */
function staleLabel(lastT: number | null, freshMs: number): string | null {
  if (lastT === null || Date.now() - lastT <= freshMs) return null;
  return `last ${fmtTime(new Date(lastT).toISOString())}`;
}


/** Aksi ekspor satu grafik, diisi komponen grafik untuk tombol di kepala kartu. */
type ChartExport = { png: () => void; csv: () => void };
type ChartExportRef = { current: ChartExport | null };

/** Bacaan Rx sah memakai validRxDbm bersama dari data.tsx (-40 s/d di
 *  bawah 0 dBm, sama dengan backend): nilai di luar rentang itu adalah
 *  artefak "not measured yet" dan diperlakukan sebagai celah, bukan
 *  lonjakan ke 0 dBm atau garis di bawah lantai sentinel. */
const validRx = validRxDbm;

/** Ambang celah grafik Rx: sampel optik ditulis tiap siklus 15 menit,
 *  jadi jeda di atas tiga siklus berarti tidak ada yang mengukur (worker
 *  atau OLT mati). Garis diputus di sana, sama seperti grafik traffic:
 *  menyambungnya mengarang Rx stabil selama masa buta. */
/* Ambang celah garis signal dihitung dari irama sampel itu sendiri:
 * sampler optik menulis baris tidak beraturan (sekitar 2 per jam,
 * kadang jeda 1-2 jam saat worker sibuk), jadi ambang tetap 45 menit
 * memutus garis di mana-mana dan grafik terlihat seperti balok.
 * Garis putus hanya pada Rx kosong (offline/LOS) atau jeda di atas
 * 4x interval median, dijepit 1-6 jam. */
function signalGapMs(times: number[]): number {
  const diffs: number[] = [];
  for (let i = 1; i < times.length; i++) {
    const d = times[i] - times[i - 1];
    if (Number.isFinite(d) && d > 0) diffs.push(d);
  }
  if (!diffs.length) return 45 * 60 * 1000;
  diffs.sort((a, b) => a - b);
  const median = diffs[Math.floor(diffs.length / 2)];
  return Math.min(6 * 3600 * 1000, Math.max(3600 * 1000, 4 * median));
}

/** Grafik Rx gaya dummy: area terisi 12%, garis 2px, legenda "current/max",
 *  penanda putus berlabel. Domain tetap dBm bulat (signalDomain) dan garis
 *  ambang tetap digambar: kejujuran ambang tidak dikorbankan demi gaya. */
function RxChart({ points, drop, range, big, exportRef, serial }: {
  points: SignalPoint[]; drop?: DropInfo | null; range: RangeKey; big?: boolean;
  exportRef?: ChartExportRef; serial: string;
}) {
  const SERIES = [
    { field: "rx_power_dbm", label: "ONU Rx 1490 nm", line: "text-fiber", dot: "fill-fiber", swatch: "bg-fiber", colorVar: "--fiber" },
    { field: "olt_rx_power_dbm", label: "OLT Rx 1310 nm", line: "text-chart-up", dot: "fill-chart-up", swatch: "bg-chart-up", colorVar: "--chart-up" },
  ] as const;
  // Sumbu waktu nyata dari sampled_at dihitung sebelum cabang awal
  // supaya hook hover bersama selalu terpanggil dengan urutan sama.
  const times = points.map((p) => Date.parse(p.sampled_at));
  const finiteTimes = times.filter(Number.isFinite);
  const { tStart, tEnd } = chartWindow(finiteTimes, range);
  const gapMs = signalGapMs(times);
  const hover = useChartHover({
    times, tStart, tEnd, gapMs,
    resetKey: `rx:${range}:${points.length}:${points[0]?.sampled_at ?? ""}:${points[points.length - 1]?.sampled_at ?? ""}`,
    label: "Signal history chart",
  });
  // Satu sampel BUKAN "not enough data yet": sampler optik jalan tiap 15 menit, jadi sesaat
  // setelah worker restart memang baru ada 1 titik. Polyline 1 titik tidak tergambar, maka
  // titik tunggal digambar sebagai lingkaran. Pesan kosong hanya untuk 0 readings Rx total.
  const series = SERIES.map((s) => ({
    ...s,
    values: points.map((p) => p[s.field]).filter(validRx),
  }));
  const all = series.flatMap((s) => s.values);
  if (all.length === 0) {
    const lastStatus = points[points.length - 1]?.status;
    return (
      <>
        {/* Tinggi kosong setinggi blok grafik utuh (margin 16 +
            grafik + sumbu 24 + legenda 44 + baris ambang 24)
            supaya kartu tidak menyusut saat rentang berubah ke
            kosong; h-44 lama kurang ±76px (putaran 163). Teks
            kosong text-sm setoken blok kosong grafik Graph Data:
            warisan text-base lama membuat pesan kosong Detail ONU
            satu-satunya teks kosong grafik 14px (putaran 183). */}
        <p className={`flex items-center justify-center px-2 text-center ${mutedText} ${big ? "min-h-[19.75rem] sm:min-h-[22.75rem]" : "min-h-[15.75rem]"}`}>
          {lastStatus && lastStatus !== "online"
            ? "The ONU is not online; no Rx samples in this range yet."
            : "No Rx samples yet. Wait for the next sync."}
        </p>
        <StatusStrip points={points} />
      </>
    );
  }
  const dataMin = Math.min(...all);
  const dataMax = Math.max(...all);
  // Padding sumbu dilonggarkan (Tahap 5) supaya nilai min/maks legenda tidak
  // terpotong di tepi saat dBm ekstrem; data, legenda, dan rentang dipertahankan.
  // Domain lalu dijepit ke dBm bulat (signalDomain) supaya tick sumbu utuh.
  const rawMin = Math.min(dataMin - 2.5, -27.25);
  const rawMax = Math.max(dataMax + 2.5, -24.75);
  const [min, max] = signalDomain(rawMin, rawMax);
  const span = max - min;
  const x = (i: number) =>
    !Number.isFinite(times[i]) || tEnd === tStart ? 50 : ((times[i] - tStart) / (tEnd - tStart)) * 100;
  const y = (v: number) => 100 - ((v - min) / span) * 100;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => max - f * span);
  const segmentsOf = (field: "rx_power_dbm" | "olt_rx_power_dbm"): ChartSeg[] => {
    // Garis diputus di null (LOS/offline) dan di celah waktu di atas
    // ambang adaptif: menyambung masa buta panjang mengarang Rx stabil.
    const segs: ChartSeg[] = [];
    let current: ChartSeg = [];
    let prevValidT: number | null = null;
    points.forEach((p, i) => {
      if (!validRx(p[field])) {
        if (current.length) segs.push(current);
        current = [];
        prevValidT = null;
        return;
      }
      if (prevValidT !== null && Number.isFinite(times[i]) && times[i] - prevValidT > gapMs) {
        if (current.length) segs.push(current);
        current = [];
      }
      current.push({ x: x(i), y: y(p[field] as number) });
      if (Number.isFinite(times[i])) prevValidT = times[i];
    });
    if (current.length) segs.push(current);
    return segs;
  };
  const lastOf = (field: "rx_power_dbm" | "olt_rx_power_dbm") =>
    [...points].reverse().find((p) => validRx(p[field]))?.[field] ?? null;
  const lastTimeOf = (field: "rx_power_dbm" | "olt_rx_power_dbm") => {
    const p = [...points].reverse().find((pt) => validRx(pt[field]));
    const t = p ? Date.parse(p.sampled_at) : NaN;
    return Number.isFinite(t) ? t : null;
  };
  const legendItems = SERIES.map((s) => {
    const vals = series.find((v) => v.field === s.field)?.values ?? [];
    const last = lastOf(s.field);
    const mx = vals.length ? Math.max(...vals) : null;
    const stale = staleLabel(lastTimeOf(s.field), gapMs);
    const nowText = drop
      ? `last ${last !== null ? fmt1(last) : "—"} dBm`
      : stale
        ? `${stale} ${last !== null ? fmt1(last) : "—"} dBm`
        : `now ${last !== null ? fmt1(last) : "—"} dBm`;
    const peakText = drop ? undefined : `highest ${mx !== null ? fmt1(mx) : "—"} dBm`;
    const text = `${s.label} · ${nowText}${peakText ? ` · ${peakText}` : ""}`;
    /* Tampilan legenda: kata sans, angka mono, satuan sans;
       teks ekspor PNG tetap string di atas. Tanpa readings tampil
       strip redup bersalinan sr-only seperti strip Rx lain
       (putaran 215): strip tinta polos di legenda terbaca
       seperti nilai terukur dan tidak terumumkan. */
    const val = last !== null ? <span className="font-mono-num">{fmt1(last)}</span> : dashSr("no reading yet");
    const now = drop
      ? <>last {val} dBm</>
      : stale
        ? <>last <span className="font-mono-num">{stale.replace("last ", "")}</span> {val} dBm</>
        : <>now {val} dBm</>;
    const peak = drop ? undefined : <>highest {mx !== null ? <span className="font-mono-num">{fmt1(mx)}</span> : dashSr("no reading yet")} dBm</>;
    return { swatch: s.swatch, colorVar: s.colorVar, name: s.label, now, peak, text };
  });
  const dropX = drop && drop.t > tStart && drop.t < tEnd ? ((drop.t - tStart) / (tEnd - tStart)) * 100 : null;
  const chartH = big ? "h-52 sm:h-64" : "h-36"; /* big di mobile lebih pendek: sheet 85dvh harus memuat legenda dan cakupan tanpa bar terpotong di lipatan */
  const strokeW = all.length > 160 ? (big ? 1.5 : 1.25) : 2;
  // Perubahan level berkelanjutan pada ONU Rx (mis. attenuation bertambah sesudah
  // pekerjaan serat): median 3 titik sebelum vs sesudah, ambang 1,5 dB.
  // Ditandai supaya langkah pada grafik terbaca sebagai perubahan level,
  // bukan ketidakkonsistenan gambar. Angka label dari data itu sendiri.
  const shift = (() => {
    const vals = points
      .map((p, i) => ({ i, v: validRx(p.rx_power_dbm) ? (p.rx_power_dbm as number) : null }))
      .filter((e): e is { i: number; v: number } => e.v !== null);
    if (vals.length < 8) return null;
    const med = (a: number[]) => [...a].sort((x2, y2) => x2 - y2)[Math.floor(a.length / 2)];
    let best: { idx: number; before: number; after: number } | null = null;
    for (let k = 3; k < vals.length - 2; k++) {
      const before = med(vals.slice(k - 3, k).map((e) => e.v));
      const after = med(vals.slice(k, k + 3).map((e) => e.v));
      if (Math.abs(after - before) >= 1.5 && (!best || Math.abs(after - before) > Math.abs(best.after - best.before))) {
        best = { idx: vals[k].i, before, after };
      }
    }
    if (!best) return null;
    /* Tanggal Asia/Jakarta fmtDayMonthMs seperti sumbu
       (putaran 253): getDate/getMonth zona browser ambigu
       "5/12" dan bisa beda hari dari sumbunya. */
    const label = `Level changed ${fmtDayMonthMs(times[best.idx])} · ${comma(best.before, 1)} → ${comma(best.after, 1)} dBm`;
    return { x: x(best.idx), label, day: fmtDayMonthMs(times[best.idx]), before: comma(best.before, 1), after: comma(best.after, 1) };
  })();
  /* Ringkasan grafik untuk pembaca layar, pola yang sama dengan Graph
     Data (putaran 76): rentang waktu, nilai highest dan terendah
     tiap seri, dan celah garis yang jujur. Penanda putus dan
     perubahan level yang terlihat ikut disebut karena label
     visualnya aria-hidden. */
  const rxBreaks = SERIES.reduce((n, s) => n + Math.max(0, segmentsOf(s.field).length - 1), 0);
  const rxSummary = series.map((s) => s.values.length > 0
    ? `${s.label} highest ${comma(Math.max(...s.values), 1)} dBm, lowest ${comma(Math.min(...s.values), 1)} dBm`
    : `${s.label} without data`).join(", ");
  const rxChartLabel = `ONU and OLT Rx chart, ${fmtDateTime(new Date(tStart).toISOString())} to ${fmtDateTime(new Date(tEnd).toISOString())}, ${rxSummary}, ${nf.format(all.length)} point${all.length === 1 ? "" : "s"}, ${rxBreaks > 0 ? `line broken ${nf.format(rxBreaks)} time${rxBreaks === 1 ? "" : "s"} due to sample gaps` : "without sample gaps"}${shift ? `, ${shift.label}` : ""}${drop ? `, no reading since ${dropWhen(drop.since)}` : ""}`;
  if (exportRef) {
    exportRef.current = {
      png: () => downloadChartPng(`history-signal-${serial}-${range}.png`, {
        title: "Signal and status history",
        unit: "dBm",
        yTicks: ticks.map((t) => ({ y: y(t), label: comma(t, 0) })),
        xLabels: dummyXLabels(tStart, tEnd, range),
        series: SERIES.map((s) => ({ colorVar: s.colorVar, segments: segmentsOf(s.field) })),
        thresholds: [-25, -27, -28].map((t) => ({ y: y(t), label: String(t) })),
        marker: dropX !== null && drop ? { x: dropX, label: `${dropLabel(drop.status)} ${dropWhen(drop.since)}` } : null,
        shiftMarker: shift,
        legend: legendItems.map((l) => ({ colorVar: l.colorVar, text: l.text })),
      }),
      csv: () => downloadCsv(`history-signal-${serial}-${range}.csv`,
        "time,onu_rx_dbm,olt_rx_dbm,status",
        points.map((p) => [
          p.sampled_at,
          validRx(p.rx_power_dbm) ? p.rx_power_dbm.toFixed(2) : "",
          validRx(p.olt_rx_power_dbm) ? p.olt_rx_power_dbm.toFixed(2) : "",
          p.status,
        ].join(","))),
    };
  }
  const hoverPoint = hover.idx !== null ? points[hover.idx] : null;
  const hi = hover.idx;
  const hoverRows = hoverPoint ? [
    { dot: "bg-fiber", label: "ONU Rx", value: validRx(hoverPoint.rx_power_dbm) ? `${comma(hoverPoint.rx_power_dbm, 1)} dBm` : "—" },
    { dot: "bg-chart-up", label: "OLT Rx", value: validRx(hoverPoint.olt_rx_power_dbm) ? `${comma(hoverPoint.olt_rx_power_dbm, 1)} dBm` : "—" },
    ...(hoverPoint.status !== "online"
      ? [{ dot: "bg-down", label: "Status", value: statusLabel(hoverPoint.status) }]
      : []),
  ] : [];
  return (
    <>
    <div className="my-2 flex gap-2.5">
      {/* Label sumbu Y di luar SVG: SVG non-uniform scale, teks di dalamnya ikut melar.
          Satuan di atas tick seperti dummy. */}
      <YAxis unit="dBm" labels={axisTickLabels(ticks)} heightClass={chartH} padded />
      <div className={`flex ${chartH} min-w-0 grow flex-col rounded-lg bg-surface p-1`}>
        <YAxisSpacer unit="dBm" />
        <div {...hover.containerProps} className="relative min-h-0 flex-1 touch-pan-y outline-none focus-visible:ring-2 focus-visible:ring-fiber/50 rounded-md">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="h-full w-full" role="img"
             aria-label={rxChartLabel}>
          {ticks.map((t, i) => (
            <line key={i} x1="0" x2="100" y1={y(t)} y2={y(t)} stroke="currentColor"
                  strokeWidth="0.3" className="text-line-strong" vectorEffect="non-scaling-stroke" />
          ))}
          {[-25, -27, -28].map((t) => (
            <line key={t} x1="0" x2="100" y1={y(t)} y2={y(t)} stroke="currentColor"
                  strokeWidth="0.4" strokeDasharray="2 2" className="text-muted" vectorEffect="non-scaling-stroke" />
          ))}
          {dropX !== null && (
            <line x1={dropX} x2={dropX}
                  y1="0" y2="100" stroke="currentColor" strokeWidth="0.5" strokeDasharray="3 2"
                  className="text-down" vectorEffect="non-scaling-stroke" />
          )}
          {shift && (
            <line x1={shift.x} x2={shift.x}
                  y1="0" y2="100" stroke="currentColor" strokeWidth="0.5" strokeDasharray="3 2"
                  className="text-muted" vectorEffect="non-scaling-stroke" />
          )}
          {SERIES.map((s) => (
            <g key={s.label}>
              {segmentsOf(s.field).filter((seg) => seg.length > 1).map((seg, si) => (
                <g key={si}>
                  <path d={areaPath(seg)} className={s.dot} opacity="0.12" />
                  <polyline points={segPoints(seg)} fill="none" stroke="currentColor" strokeWidth={strokeW}
                            strokeLinejoin="round" className={s.line} vectorEffect="non-scaling-stroke" />
                </g>
              ))}
            </g>
          ))}
          {hi !== null && hoverPoint && (
            <line x1={x(hi)} x2={x(hi)} y1="0" y2="100" stroke="currentColor"
                  strokeWidth="0.4" className="text-line-strong" vectorEffect="non-scaling-stroke" aria-hidden />
          )}
        </svg>
        {/* Titik sampel tunggal dan titik hover sebagai elemen HTML
            bulat: lingkaran SVG preserveAspectRatio none tampil elips. */}
        {SERIES.flatMap((s) => segmentsOf(s.field)
          .filter((seg) => seg.length === 1)
          .map((seg, si) => (
            <ChartDot key={`${s.field}-${si}`} xPct={seg[0].x} yPct={seg[0].y} className={s.swatch} />
          )))}
        {hi !== null && hoverPoint && SERIES.map((s) => validRx(hoverPoint[s.field]) && (
          <ChartDot key={s.label} xPct={x(hi)} yPct={y(hoverPoint[s.field] as number)} className={s.swatch} ring />
        ))}
        {shift && (
          /* Label 11px setoken teks kartu lain; kata sans angka
             mono. Ambang balik 45 persen dan bungkus mobile:
             label utuh ±250px meluber dari plot mobile ±212px
             pada x 40-60 persen (putaran 163). top-5 memberi
             jarak vertikal tetap dari label putus top-0. */
          <span aria-hidden className="pointer-events-none absolute top-5 text-[11px] font-bold whitespace-nowrap text-muted max-sm:max-w-44 max-sm:leading-tight max-sm:whitespace-normal"
                style={{ left: `${shift.x}%`, transform: shift.x > 45 ? "translateX(calc(-100% - 4px))" : "translateX(4px)" }}>
            Level changed <span className="font-mono-num">{shift.day}</span> · <span className="font-mono-num">{shift.before}</span> → <span className="font-mono-num">{shift.after}</span> dBm
          </span>
        )}
        {dropX !== null && drop && (
          <span aria-hidden className="pointer-events-none absolute top-0 text-[11px] font-bold whitespace-nowrap text-down"
                style={{ left: `${dropX}%`, transform: dropX > 60 ? "translateX(calc(-100% - 4px))" : "translateX(4px)" }}>
            {dropLabel(drop.status)} <span className="font-mono-num">{dropWhen(drop.since)}</span>
          </span>
        )}
        {hi !== null && hoverPoint && (
          <>
            <ChartPopup
              xPct={x(hi)}
              title={fmtDateTime(hoverPoint.sampled_at)}
              rows={hoverRows}
            />
            <ChartLiveRegion text={`${fmtDateTime(hoverPoint.sampled_at)}, ${hoverRows.map((r) => `${r.label} ${r.value}`).join(", ")}`} />
          </>
        )}
        </div>
        <DummyXAxis tStart={tStart} tEnd={tEnd} range={range} />
      </div>
    </div>
    <ChartLegend items={legendItems} />
    <p className={`mt-1 px-1 ${mutedText11}`}>
      <MetaSegments segments={[
        <span key="f" className="whitespace-nowrap">Signal thresholds: <span className="font-mono-num">−25</span> {RX_BUCKETS.fair.label.toLowerCase()}</span>,
        <span key="w" className="whitespace-nowrap"><span className="font-mono-num">−27</span> {RX_BUCKETS.weak.label.toLowerCase()}</span>,
        <span key="c" className="whitespace-nowrap"><span className="font-mono-num">−28</span> {RX_BUCKETS.critical.label.toLowerCase()} dBm</span>,
      ]} />
    </p>
    {drop && (
      <p className="px-1 text-[11px] text-down">
        <MetaSegments segments={[
          <span key="d" className="whitespace-nowrap">No reading since <span className="font-mono-num">{dropWhen(drop.since)}</span></span>,
        ]} />
      </p>
    )}
    <div className="mt-auto"><StatusStrip points={points} /></div>
    </>
  );
}

/** Bagian `Status history` dari kartu yang sama: satu pita blok per readings, hijau = online,
 *  merah = readings status lain (los/dying_gasp/offline). Datanya baris yang SAMA dengan
 *  grafik Rx (`onu_signal_history`, kolom `status`), jadi tidak ada panggilan tambahan.
 *  ponytail: pita proporsional-per-readings, bukan sumbu waktu nyata — jarak antar sampel
 *  seragam (1/15 menit). skipped: skala waktu nyata, tambah kalau operator memintanya. */
function StatusStrip({ points }: { points: SignalPoint[] }) {
  if (points.length === 0) return null;
  const downs = points.filter((p) => p.status !== "online").length;
  // Opsi (b) dari audit: pita tetap per readings (bukan proporsional waktu), tapi
  // ditambah teks downtime terpanjang + merah dipecah: los/dying_gasp = down,
  // offline/power_off/lainnya = warn, supaya "completely dead" tidak sama dengan "putus".
  let longest = { count: 0, start: "", end: "" };
  let run = { count: 0, start: "" };
  points.forEach((p) => {
    if (p.status !== "online") {
      if (run.count === 0) run = { count: 1, start: p.sampled_at };
      else run.count += 1;
      if (run.count > longest.count) longest = { count: run.count, start: run.start, end: p.sampled_at };
    } else run = { count: 0, start: "" };
  });
  // Pita digambar per blok waktu, bukan per readings: 30 hari berarti ±2800
  // readings, dan blok per readings dengan celah 1px membuat pita tampil polos
  // abu (celah mendominasi, blok merah tidak terlihat). Maksimal 120 blok;
  // blok campuran mengambil nada terburuk di dalamnya (putus > tidak
  // merespons > online) dan judul blok menyebut hitungan onlinenya.
  const MAX_BLOCKS = 120;
  const groupSize = Math.max(1, Math.ceil(points.length / MAX_BLOCKS));
  const blocks: { title: string; tone: string }[] = [];
  for (let i = 0; i < points.length; i += groupSize) {
    const chunk = points.slice(i, i + groupSize);
    const on = chunk.filter((p) => p.status === "online").length;
    const worst = chunk.some((p) => p.status === "los" || p.status === "dying_gasp")
      ? "bg-down" : on < chunk.length ? "bg-warn" : "bg-fiber";
    const title = chunk.length === 1
      ? `${fmtDateTime(chunk[0].sampled_at)} · ${chunk[0].status === "online" ? "Online" : (dropLabel(chunk[0].status))}`
      : `${fmtDateTime(chunk[0].sampled_at)} to ${fmtDateTime(chunk[chunk.length - 1].sampled_at)} · ${nf.format(on)} of ${nf.format(chunk.length)} online readings`;
    blocks.push({ title, tone: worst });
  }
  // Durasi dari selisih cap waktu antar sampel berurutan, dipecah sama
  // seperti nada blok pita: online, putus (los/dying_gasp), dan tidak
  // merespons (status lain). Legenda menyebut ketiganya supaya blok
  // kuning tidak tampil tanpa keterangan dan durasi merah tidak
  // mencampur status yang berbeda sebabnya.
  let onlineMs = 0, downMs = 0, warnMs = 0;
  for (let i = 1; i < points.length; i++) {
    const dt = Date.parse(points[i].sampled_at) - Date.parse(points[i - 1].sampled_at);
    if (!Number.isFinite(dt) || dt <= 0) continue;
    const s = points[i - 1].status;
    if (s === "online") onlineMs += dt;
    else if (s === "los" || s === "dying_gasp") downMs += dt;
    else warnMs += dt;
  }
  /* Jamak mengikuti nilai tampil (putaran 253): "1.0 hour"
     salah dan menit membulat 60 tidak boleh tampil "60
     minutes" untuk durasi di bawah sejam. */
  const dur = (ms: number) => {
    const m = Math.round(ms / 60_000);
    const h = m / 60;
    return m >= 60 ? `${fmt1(h)} ${pluralUnit("hour", h)}` : `${m} ${pluralUnit("minute", m)}`;
  };
  return (
    <div className="mt-2">
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <span className="text-xs font-medium">Status history</span>
        <span className={mutedText11}><span className="font-mono-num">{nf.format(points.length)}</span> {pluralUnit("reading", points.length)}, <span className="font-mono-num">{nf.format(downs)}</span> not online</span>
      </div>
      {longest.count > 0 && (
        <p className={`mb-1.5 ${mutedText11}`}>
          {longest.count === 1
            ? <>Longest outage <span className="font-mono-num">1</span> reading at <span className="font-mono-num">{fmtDateTime(longest.start)}</span></>
            : <>Longest outage <span className="font-mono-num">{nf.format(longest.count)}</span> readings, <span className="font-mono-num">{fmtDateTime(longest.start)}</span> to <span className="font-mono-num">{fmtDateTime(longest.end)}</span></>}
        </p>
      )}
      {/* gap-1.5 titik-label setoken legenda grafik lain
          (popup hover grafik dan legenda Graph Data, titik
          size-2 dan teks 11px yang sama): gap-1 lama
          menempelkan titik status ke labelnya 2px lebih
          rapat dari keluarga legenda (putaran 223). */}
      <p className={`mb-1 flex flex-wrap items-center gap-x-3 gap-y-1 ${mutedText11}`}>
        <span className={legendRow}><span aria-hidden className="inline-block size-2 rounded-full bg-fiber" />Online <span className="font-mono-num">{dur(onlineMs).split(" ")[0]}</span> {dur(onlineMs).split(" ")[1]}</span>
        {points.some((p) => p.status === "los" || p.status === "dying_gasp") && (
          <span className={legendRow}><span aria-hidden className="inline-block size-2 rounded-full bg-down" />Outage <span className="font-mono-num">{dur(downMs).split(" ")[0]}</span> {dur(downMs).split(" ")[1]}</span>
        )}
        {points.some((p) => p.status !== "online" && p.status !== "los" && p.status !== "dying_gasp") && (
          <span className={legendRow}><span aria-hidden className="inline-block size-2 rounded-full bg-warn" />Not responding <span className="font-mono-num">{dur(warnMs).split(" ")[0]}</span> {dur(warnMs).split(" ")[1]}</span>
        )}
        {downs === 0 && (
          <span className={legendRow}><span aria-hidden className="inline-block size-2 rounded-full bg-down" />Not online <span className="font-mono-num">{dur(0).split(" ")[0]}</span> {dur(0).split(" ")[1]}</span>
        )}
      </p>
      <div className="flex h-2 w-full overflow-hidden rounded-sm bg-line-strong" role="img"
           aria-label={`ONU status history: ${fmtDateTime(points[0].sampled_at)} to ${fmtDateTime(points[points.length - 1].sampled_at)}, ${nf.format(points.length)} reading${points.length === 1 ? "" : "s"}, ${nf.format(downs)} not online, online ${dur(onlineMs)}${downMs > 0 ? `, outage ${dur(downMs)}` : ""}${warnMs > 0 ? `, not responding ${dur(warnMs)}` : ""}${longest.count > 0 ? `, longest outage ${nf.format(longest.count)} reading${longest.count === 1 ? "" : "s"}` : ""}`}>
        {blocks.map((b, i) => (
          <span key={i} title={b.title} className={`flex-1 ${b.tone}`} />
        ))}
      </div>
      <p className={`mt-1 flex justify-between ${mutedText11}`} aria-hidden>
        <span className="font-mono-num">{fmtDateTime(points[0].sampled_at)}</span>
        <span className="font-mono-num">{fmtDateTime(points[points.length - 1].sampled_at)}</span>
      </p>
    </div>
  );
}

/** Blok bawah kartu traffic, cerminan Status history di kartu signal supaya
 *  kedua kartu sama tinggi dan ritmenya sejajar: cakupan sampel (ada data
 *  atau celah) dan total volume perkiraan dari sampel yang terbaca. */
function TrafficCoverage({ points, range }: { points: TrafficHistoryPoint[]; range: RangeKey }) {
  if (points.length === 0) return null;
  const times = points.map((p) => Date.parse(p.sampled_at));
  const gapMs = HISTORY_GAP_MS[range];
  const diffs: number[] = [];
  for (let i = 1; i < times.length; i++) {
    const d = times[i] - times[i - 1];
    if (Number.isFinite(d) && d > 0) diffs.push(d);
  }
  diffs.sort((a, b) => a - b);
  const median = diffs.length ? diffs[Math.floor(diffs.length / 2)] : gapMs;
  const capMs = Math.min(gapMs, 2 * median);
  let gaps = 0;
  let downBytes = 0;
  let upBytes = 0;
  const blocks: { w: number; tone: string; title: string }[] = [];
  const pushBlock = (w: number, tone: string, title: string) => {
    const last = blocks[blocks.length - 1];
    if (last && last.tone === tone) { last.w += w; return; }
    blocks.push({ w, tone, title });
  };
  points.forEach((p, i) => {
    const dt = i + 1 < times.length ? times[i + 1] - times[i] : median;
    const has = p.in_bps !== null || p.out_bps !== null;
    const isGap = !has || dt > gapMs;
    if (isGap) gaps += 1;
    if (has && Number.isFinite(dt) && dt > 0) {
      const secs = Math.min(dt, capMs) / 1000;
      downBytes += ((p.in_bps ?? 0) / 8) * secs;
      upBytes += ((p.out_bps ?? 0) / 8) * secs;
    }
    pushBlock(Math.max(dt, 1), isGap ? "bg-line-strong" : "bg-fiber",
      `${fmtDateTime(p.sampled_at)} · ${isGap ? "no sample" : "sample present"}`);
  });
  /* Volume perkiraan memakai formatBytes bersama di components/data. */
  return (
    <div className="mt-2">
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <span className="text-xs font-medium">Sample coverage</span>
        <span className={mutedText11}><span className="font-mono-num">{nf.format(points.length)}</span> {pluralUnit("point", points.length)}, <span className="font-mono-num">{nf.format(gaps)}</span> {pluralUnit("gap", gaps)}</span>
      </div>
      <p className={`mb-1.5 ${mutedText11}`}>
        Total download ±<BytesText value={downBytes} />, upload ±<BytesText value={upBytes} /> (estimated from samples)
      </p>
      <div className="flex h-2 w-full overflow-hidden rounded-sm bg-line-strong" role="img"
           aria-label={`Traffic sample coverage: ${fmtDateTime(points[0].sampled_at)} to ${fmtDateTime(points[points.length - 1].sampled_at)}, ${nf.format(points.length)} point${points.length === 1 ? "" : "s"}, ${nf.format(gaps)} gap${gaps === 1 ? "" : "s"}, total download about ${formatBytes(downBytes)}, upload about ${formatBytes(upBytes)}`}>
        {blocks.map((b, i) => (
          <span key={i} title={b.title} className={b.tone} style={{ flexGrow: b.w, flexBasis: 0 }} />
        ))}
      </div>
      <p className={`mt-1 flex justify-between ${mutedText11}`} aria-hidden>
        <span className="font-mono-num">{fmtDateTime(points[0].sampled_at)}</span>
        <span className="font-mono-num">{fmtDateTime(points[points.length - 1].sampled_at)}</span>
      </p>
    </div>
  );
}

/* Ambang celah HISTORY_GAP_MS tinggal di shared.tsx, dipakai bersama
 * Graph Data. */

/** Grafik `Traffic history` gaya dummy: area terisi 12%, garis 2px, skala
 *  puncak + bantalan 12%, legenda "current/max", penanda putus berlabel.
 *  Titik null MEMUTUS garis — tidak pernah digambar sebagai nol.
 *  Popup hover per titik ditambah atas permintaan pemilik 2026-12-03. */
function TrafficHistoryChart({ points, drop, range, big, exportRef, serial }: {
  points: TrafficHistoryPoint[]; drop?: DropInfo | null; range: RangeKey; big?: boolean;
  exportRef?: ChartExportRef; serial: string;
}) {
  const times = points.map((p) => Date.parse(p.sampled_at));
  const finiteTimes = times.filter(Number.isFinite);
  const { tStart, tEnd } = chartWindow(finiteTimes, range);
  const hover = useChartHover({
    times, tStart, tEnd, gapMs: HISTORY_GAP_MS[range],
    resetKey: `traffic:${range}:${points.length}:${points[0]?.sampled_at ?? ""}:${points[points.length - 1]?.sampled_at ?? ""}`,
    label: "Traffic history chart",
  });
  const rated = points.filter((p) => p.in_bps !== null || p.out_bps !== null);
  /* Tinggi kosong setinggi blok grafik utuh termasuk cakupan
     (margin 16 + grafik + sumbu 24 + legenda 44 + titik 24 +
     cakupan 88): h-44 lama membuat kartu menyusut ±164px saat
     rentang berubah ke kosong (putaran 163). */
  const emptyH = big ? "min-h-[25.25rem] sm:min-h-[28.25rem]" : "min-h-[21.25rem]";
  if (rated.length < 2) {
    return (
      <p className={`flex ${emptyH} items-center justify-center px-2 text-center ${mutedText}`}>
        {points.length === 0
          ? "No traffic samples yet. Wait for the next sync."
          : "Not enough traffic samples yet. Wait for the next sync."}
      </p>
    );
  }
  const peak = Math.max(...rated.flatMap((p) => [p.in_bps ?? 0, p.out_bps ?? 0])) / 1e6;
  if (peak === 0) {
    /* Semua sampel nol: garis rata di dasar sumbu terbaca seperti sumbu itu
     * sendiri. Keadaan jujurnya teks setinggi area grafik. */
    return (
      <p className={`flex ${emptyH} items-center justify-center px-2 text-center ${mutedText}`}>
        All samples are 0 Mbps in this range.
      </p>
    );
  }
  // Skala dummy: puncak + bantalan 12%, lima tick lurus dari nol.
  const top = peak * 1.12;
  const gbps = top >= 1000;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * top);
  const yLabels = trafficTickLabels(ticks, gbps);
  const x = (i: number) =>
    !Number.isFinite(times[i]) || tEnd === tStart ? 50 : ((times[i] - tStart) / (tEnd - tStart)) * 100;
  const y = (mbpsValue: number) => 100 - (mbpsValue / top) * 100;
  /** Segmen per rentetan titik yang lajunya diketahui: jeda sampler = garis
   *  putus. Segmen diputus juga bila selisih waktu melewati ambang rentangnya
   *  (HISTORY_GAP_MS) — menyambung melintasi celah mengarang traffic. */
  const segmentsOf = (pick: (p: TrafficHistoryPoint) => number | null): ChartSeg[] => {
    const segs: ChartSeg[] = [];
    let current: ChartSeg = [];
    const flush = () => { if (current.length) segs.push(current); current = []; };
    points.forEach((p, i) => {
      const v = pick(p);
      const gap = i > 0 && Number.isFinite(times[i]) && Number.isFinite(times[i - 1])
        && times[i] - times[i - 1] > HISTORY_GAP_MS[range];
      if (v === null || gap) flush();
      if (v !== null) current.push({ x: x(i), y: y(v / 1e6) });
    });
    flush();
    return segs;
  };
  const SERIES = [
    { key: "down", pick: (p: TrafficHistoryPoint) => p.in_bps, line: "text-fiber", dot: "fill-fiber", swatch: "bg-fiber", colorVar: "--fiber" },
    { key: "up", pick: (p: TrafficHistoryPoint) => p.out_bps, line: "text-chart-up", dot: "fill-chart-up", swatch: "bg-chart-up", colorVar: "--chart-up" },
  ] as const;
  const lastOf = (pick: (p: TrafficHistoryPoint) => number | null) =>
    [...points].reverse().find((p) => pick(p) !== null)?.[pick === SERIES[0].pick ? "in_bps" : "out_bps"] ?? null;
  const maxOf = (pick: (p: TrafficHistoryPoint) => number | null) =>
    Math.max(0, ...points.map((p) => pick(p) ?? 0)) / 1e6;
  const lastRatedT = (() => {
    const p = [...points].reverse().find((pt) => pt.in_bps !== null || pt.out_bps !== null);
    const t = p ? Date.parse(p.sampled_at) : NaN;
    return Number.isFinite(t) ? t : null;
  })();
  const stale = staleLabel(lastRatedT, HISTORY_GAP_MS[range] * 2);
  const legendItems = SERIES.map((s, i) => {
    /* Arah yang tidak pernah terukur dalam rentang ini (semua
       titiknya null selagi arah lain terukur) tidak boleh mengaku
       "now 0" dan "highest 0": nol itu karangan dari ?? 0, bukan
       bacaan (putaran 265). Sesudah putus terkonfirmasi, traffic
       kini memang 0, tetapi puncak sebelum putus tetap tidak
       diketahui untuk arah yang tak pernah terukur. */
    const measured = points.some((p) => s.pick(p) !== null);
    const nowText = drop
      ? "now 0 Mbps"
      : !measured
        ? "not measured yet"
        : stale
          ? `${stale} ${comma((lastOf(s.pick) ?? 0) / 1e6, 2)} Mbps`
          : `now ${comma((lastOf(s.pick) ?? 0) / 1e6, 2)} Mbps`;
    const peakText = !measured
      ? "highest not measured yet"
      : drop
        ? `highest ${comma(maxOf(s.pick), 2)} Mbps before the break`
        : `highest ${comma(maxOf(s.pick), 2)} Mbps`;
    const name = i === 0 ? "Download" : "Upload";
    const now = drop
      ? <>now <span className="font-mono-num">0</span> Mbps</>
      : !measured
        ? <>not measured yet</>
        : stale
          ? <>last <span className="font-mono-num">{stale.replace("last ", "")}</span> <span className="font-mono-num">{comma((lastOf(s.pick) ?? 0) / 1e6, 2)}</span> Mbps</>
          : <>now <span className="font-mono-num">{comma((lastOf(s.pick) ?? 0) / 1e6, 2)}</span> Mbps</>;
    const peak = measured
      ? <>highest <span className="font-mono-num">{comma(maxOf(s.pick), 2)}</span> Mbps{drop ? " before the break" : ""}</>
      : undefined;
    return {
      swatch: i === 0 ? "bg-fiber" : "bg-chart-up",
      colorVar: i === 0 ? "--fiber" : "--chart-up",
      name, now, peak, text: `${name} · ${nowText} · ${peakText}`,
    };
  });
  const dropX = drop && drop.t > tStart && drop.t < tEnd ? ((drop.t - tStart) / (tEnd - tStart)) * 100 : null;
  const chartH = big ? "h-52 sm:h-64" : "h-36";
  const strokeW = points.length > 160 ? (big ? 1.5 : 1.25) : 2;
  /* Ringkasan pembaca layar pola Graph Data: rentang, maks tiap
     seri, dan putusnya garis karena celah disebut apa adanya,
     bukan disambung diam-diam. */
  const trafficBreaks = SERIES.reduce((n, s) => n + Math.max(0, segmentsOf(s.pick).length - 1), 0);
  const seriesMaxText = (pick: (p: TrafficHistoryPoint) => number | null) =>
    points.some((p) => pick(p) !== null) ? `max ${comma(maxOf(pick), 2)} Mbps` : "not measured yet";
  const trafficChartLabel = `Traffic history chart, ${fmtDateTime(new Date(tStart).toISOString())} to ${fmtDateTime(new Date(tEnd).toISOString())}, Download ${seriesMaxText(SERIES[0].pick)}, Upload ${seriesMaxText(SERIES[1].pick)}, ${nf.format(rated.length)} sample${rated.length === 1 ? "" : "s"}, ${trafficBreaks > 0 ? `line broken ${nf.format(trafficBreaks)} time${trafficBreaks === 1 ? "" : "s"} due to sample gaps` : "without sample gaps"}${drop ? `, ${dropLabel(drop.status)} ${dropWhen(drop.since)}` : ""}`;
  if (exportRef) {
    exportRef.current = {
      png: () => downloadChartPng(`history-traffic-${serial}-${range}.png`, {
        title: "Traffic history",
        unit: gbps ? "Gbps" : "Mbps",
        yTicks: ticks.map((t, i) => ({ y: y(t), label: yLabels[i] })),
        xLabels: dummyXLabels(tStart, tEnd, range),
        series: SERIES.map((s) => ({ colorVar: s.colorVar, segments: segmentsOf(s.pick) })),
        marker: dropX !== null && drop ? { x: dropX, label: `${dropLabel(drop.status)} ${dropWhen(drop.since)}` } : null,
        legend: legendItems.map((l) => ({ colorVar: l.colorVar, text: l.text })),
      }),
      csv: () => downloadCsv(`history-traffic-${serial}-${range}.csv`,
        "time,download_mbps,upload_mbps",
        points.map((p) => [
          p.sampled_at,
          p.in_bps !== null ? (p.in_bps / 1e6).toFixed(3) : "",
          p.out_bps !== null ? (p.out_bps / 1e6).toFixed(3) : "",
        ].join(","))),
    };
  }
  const hoverPoint = hover.idx !== null ? points[hover.idx] : null;
  const hoverRows = hoverPoint ? [
    { dot: "bg-fiber", label: "Download", value: hoverPoint.in_bps !== null ? mbpsId(hoverPoint.in_bps / 1e6) : "—" },
    { dot: "bg-chart-up", label: "Upload", value: hoverPoint.out_bps !== null ? mbpsId(hoverPoint.out_bps / 1e6) : "—" },
  ] : [];
  return (
    <>
    <div className="my-2 flex gap-2.5">
      {/* Label sumbu Y di luar SVG: SVG-nya non-uniform scale, teks di dalamnya ikut melar.
          Satuan di atas tick seperti dummy. */}
      <YAxis unit={gbps ? "Gbps" : "Mbps"} labels={[...yLabels].reverse()} heightClass={chartH} padded />
      <div className={`flex ${chartH} min-w-0 grow flex-col rounded-lg bg-surface p-1`}>
        <YAxisSpacer unit={gbps ? "Gbps" : "Mbps"} />
        <div {...hover.containerProps} className="relative min-h-0 flex-1 touch-pan-y outline-none focus-visible:ring-2 focus-visible:ring-fiber/50 rounded-md">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="h-full w-full" role="img"
             aria-label={trafficChartLabel}>
          {ticks.map((t) => (
            <line key={t} x1="0" x2="100" y1={y(t)} y2={y(t)} stroke="currentColor"
                  strokeWidth="0.3" className="text-line-strong" vectorEffect="non-scaling-stroke" />
          ))}
          {dropX !== null && (
            <line x1={dropX} x2={dropX}
                  y1="0" y2="100" stroke="currentColor" strokeWidth="0.5" strokeDasharray="3 2"
                  className="text-down" vectorEffect="non-scaling-stroke" />
          )}
          {SERIES.map((s) => (
            <g key={s.key}>
              {segmentsOf(s.pick).filter((seg) => seg.length > 1).map((seg, si) => (
                <g key={si}>
                  <path d={areaPath(seg)} className={s.dot} opacity="0.12" />
                  <polyline points={segPoints(seg)} fill="none" stroke="currentColor" strokeWidth={strokeW}
                            strokeLinejoin="round" className={s.line} vectorEffect="non-scaling-stroke" />
                </g>
              ))}
            </g>
          ))}
          {hover.idx !== null && hoverPoint && (
            <line x1={x(hover.idx)} x2={x(hover.idx)} y1="0" y2="100" stroke="currentColor"
                  strokeWidth="0.4" className="text-line-strong" vectorEffect="non-scaling-stroke" aria-hidden />
          )}
        </svg>
        {SERIES.flatMap((s) => segmentsOf(s.pick)
          .filter((seg) => seg.length === 1)
          .map((seg, si) => (
            <ChartDot key={`${s.key}-${si}`} xPct={seg[0].x} yPct={seg[0].y} className={s.swatch} />
          )))}
        {hover.idx !== null && hoverPoint && (
          <>
            {hoverPoint.in_bps !== null && (
              <ChartDot xPct={x(hover.idx)} yPct={y(hoverPoint.in_bps / 1e6)} className="bg-fiber" ring />
            )}
            {hoverPoint.out_bps !== null && (
              <ChartDot xPct={x(hover.idx)} yPct={y(hoverPoint.out_bps / 1e6)} className="bg-chart-up" ring />
            )}
          </>
        )}
        {dropX !== null && drop && (
          <span aria-hidden className="pointer-events-none absolute top-0 text-[11px] font-bold whitespace-nowrap text-down"
                style={{ left: `${dropX}%`, transform: dropX > 60 ? "translateX(calc(-100% - 4px))" : "translateX(4px)" }}>
            {dropLabel(drop.status)} <span className="font-mono-num">{dropWhen(drop.since)}</span>
          </span>
        )}
        {hover.idx !== null && hoverPoint && (
          <>
            <ChartPopup
              xPct={x(hover.idx)}
              title={fmtDateTime(hoverPoint.sampled_at)}
              rows={hoverRows}
            />
            <ChartLiveRegion text={`${fmtDateTime(hoverPoint.sampled_at)}, ${hoverRows.map((r) => `${r.label} ${r.value}`).join(", ")}`} />
          </>
        )}
        </div>
        <DummyXAxis tStart={tStart} tEnd={tEnd} range={range} />
      </div>
    </div>
    <ChartLegend items={legendItems} />
    <p className={`mt-1 px-1 ${mutedText11}`}>
      <span className="font-mono-num">{nf.format(rated.length)}</span> data points
    </p>
    {drop && (
      <p className="px-1 text-[11px] text-down">
        <MetaSegments segments={[
          <span key="d" className="whitespace-nowrap">{dropLabel(drop.status)} <span className="font-mono-num">{dropWhen(drop.since)}</span></span>,
          <span key="t" className="whitespace-nowrap">current traffic <span className="font-mono-num">0</span> Mbps, line breaks from there</span>,
        ]} />
      </p>
    )}
    <div className="mt-auto"><TrafficCoverage points={points} range={range} /></div>
    </>
  );
}

/** Kartu grafik gaya dummy: judul kiri, pemilih rentang + tombol
 *  Perbesar/PNG/CSV kanan. Klik grafik (mouse) membuka modal besar;
 *  sentuh tetap untuk menggeser popup hover. */
function ChartCard(
  { title, toggle, children, id, exportRef, onOpen, canExport }:
  {
    title: string; toggle?: React.ReactNode; children: React.ReactNode; id?: string;
    exportRef: ChartExportRef; onOpen: () => void; canExport: boolean;
  },
) {
  const touchRef = useRef(false);
  /* Ekspor terhalang menjelaskan sebabnya saat diklik (pola blocked):
     title pada tombol disabled tidak pernah tampil, apalagi di sentuh,
     jadi tombol mati diam terbaca seperti tombol rusak (putaran 65). */
  const [exportNote, setExportNote] = useState(false);
  const doExport = (kind: "png" | "csv") => {
    if (!canExport) { setExportNote(true); return; }
    setExportNote(false);
    if (kind === "png") exportRef.current?.png(); else exportRef.current?.csv();
  };
  return (
    <div id={id} className={`flex h-full min-w-0 scroll-mt-14 flex-col ${insetCardShell}`}>
      {/* Kepala kartu dua baris yang sama di kedua kartu supaya area grafik
          kanan dan kiri mulai di ketinggian yang sama: judul + aksi, lalu rentang. */}
      <div className="mb-3 flex flex-col gap-2.5">
        {/* Mobile: judul dan tombol tidak muat sebaris, jadi judul
            mengambil baris sendiri dan tombol tetap rata kanan di
            baris berikutnya (ml-auto), bukan judul terdesak membungkus
            tiga baris. Desktop tetap sebaris seperti semula. */}
        <div className="flex flex-wrap items-center gap-x-2 gap-y-2">
          <h3 className={`min-w-0 ${titleSm}`}>{title}</h3>
          <span className="ml-auto flex shrink-0 items-center gap-1.5">
            <Button size="sm" variant="secondary" className={touchH} aria-label={`Enlarge ${title}`} onClick={onOpen}>
              <ArrowsOut size={14} aria-hidden /> Enlarge
            </Button>
            {/* Ekspor terhalang berpenjelasan saat belum ada data:
                kliknya memunculkan catatan di bawah kepala kartu.
                Bobot quiet (putaran 20): Perbesar adalah aksi utama
                kartu, ekspor pelengkapnya, kepala kartu mobile tidak
                ramai sebobot. */}
            {/* Sebab ekspor terhalang ikut di nama aksesibel
                (putaran 205, pola tombol Firmware): sebabnya
                sebelumnya hanya muncul sebagai catatan sesudah
                klik, pembaca layar tidak mendengarnya dari
                tombolnya sendiri. */}
            <Button size="sm" variant="quiet" className={touchH} blocked={!canExport}
                    aria-label={canExport ? `Download PNG ${title}` : `Download ${title} PNG: no chart data to export in this range yet`}
                    onClick={() => doExport("png")}>PNG</Button>
            <Button size="sm" variant="quiet" className={touchH} blocked={!canExport}
                    aria-label={canExport ? `Download CSV ${title}` : `Download ${title} CSV: no chart data to export in this range yet`}
                    onClick={() => doExport("csv")}>CSV</Button>
          </span>
        </div>
        {exportNote && !canExport && (
          <p className={mutedTextXs} role="status">No chart data to export in this range yet.</p>
        )}
        {toggle}
      </div>
      <div title="Click to enlarge" className="flex flex-1 cursor-pointer flex-col rounded-lg transition-shadow duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:shadow-[inset_0_0_0_1px_var(--border-subtle)]"
           onPointerDown={(e) => { touchRef.current = e.pointerType === "touch"; }}
           onClick={() => { if (!touchRef.current) onOpen(); }}>
        {children}
      </div>
    </div>
  );
}

/** Toggle rentang 1 hari / 2 hari / 1 minggu / 1 bulan: segmented control bersama
 *  dengan navigasi panah keyboard (prototipe putaran 13). */
function RangeToggle(
  { value, onChange, aria }: { value: RangeKey; onChange: (v: RangeKey) => void; aria: string },
) {
  return (
    <SegmentedControl
      label={aria}
      value={value}
      onChange={onChange}
      options={HISTORY_RANGES}
    />
  );
}

/** Outage last yang masih berjalan: rentetan sampel not online di ekor
 *  histori signal. Penanda bertanggalnya digambar di kedua grafik dan
 *  legendanya menyebut tanpa readings sejak kapan (prototipe putaran 16-17). */
type DropInfo = { t: number; status: string; since: string };
function trailingDrop(points: SignalPoint[]): DropInfo | null {
  let drop: DropInfo | null = null;
  for (let i = points.length - 1; i >= 0; i--) {
    const p = points[i];
    if (p.status === "online") break;
    drop = { t: Date.parse(p.sampled_at), status: p.status, since: p.sampled_at };
  }
  return drop && Number.isFinite(drop.t) ? drop : null;
}

/** VLAN terpasang = DAFTAR, bukan satu nilai. Sumbernya seluruh `service-port` ONU di
 *  running-config (mis. 15 dan 100 sekaligus). Backend mengirimnya sebagai
 *  `service_vlans` pada detail ONU — kontrak milik track metadata ONU
 *  (`ONU-METADATA-VLAN-SOURCE-PROPOSAL.md` §4), bukan tebakan halaman ini.
 *
 *  Baris dengan penanda management DISEMBUNYIKAN. Penandanya `is_management` dari backend
 *  (yang menurunkannya dari `vlans.type == "management"` di master), **tidak pernah** dari
 *  nomor VLAN — tidak ada 100 atau angka lain yang di-hardcode di sini.
 *
 *  Daftar kosong ditampilkan apa adanya ("—"): semua VLAN-nya management atau ONU memang
 *  tidak punya service-port. Tidak ada fallback ke `vlan_number`.
 *
 *  `vlan_number` lama tetap dipakai HANYA oleh dialog "Edit VLAN" (menulis satu VLAN
 *  primer) dan sebagai tampilan sementara selagi `service_vlans` belum dikirim backend —
 *  dengan keterangan eksplisit bahwa daftarnya belum tersedia, bukan daftar karangan.
 *  Semua field dibuat opsional supaya bentuk final kontrak sibling tidak memaksa
 *  perubahan tipe bersama di `lib/api.ts`. */

export function OnuOpticalCard(
  { range, srange, onRange, onSrange, signal, trafficHistory, serial }:
  {
    range: RangeKey; srange: RangeKey;
    onRange: (v: RangeKey) => void; onSrange: (v: RangeKey) => void;
    signal: UseQueryResult<SignalPoint[]>;
    trafficHistory: UseQueryResult<TrafficHistoryPoint[]>;
    serial: string;
  },
) {
  const drop = trailingDrop(signal.data ?? []);
  const [modal, setModal] = useState<"traffic" | "signal" | null>(null);
  const trafficExport = useRef<ChartExport | null>(null);
  const signalExport = useRef<ChartExport | null>(null);
  // Galat penyegaran latar tidak menghapus grafik lama: data last
  // tetap tampil dengan banner penyegaran gagal. ErrorState penuh
  // hanya bila belum pernah ada data.
  // Data rentang lama selagi rentang baru dimuat (placeholderData
  // halaman): grafik lama meredup dan terumumkan sedang dimuat,
  // bukan berkedip ke skeleton dan bukan terbaca sebagai rentang
  // baru (pola data lama TableCard putaran 124, putaran 125).
  const trafficStale = trafficHistory.isPlaceholderData && !!trafficHistory.data;
  const signalStale = signal.isPlaceholderData && !!signal.data;
  /* Rentang lama tanpa satu pun titik tergambar selagi rentang baru
     dimuat: teks kosong grafiknya menilai rentang baru padahal
     datanya belum tiba, jadi keadaannya skeleton seperti muatan
     pertama (pola TableCard putaran 133). */
  const trafficDrawable = (trafficHistory.data ?? []).some((p) => p.in_bps !== null || p.out_bps !== null);
  const signalDrawable = (signal.data ?? []).some((p) => validRxDbm(p.rx_power_dbm) || validRxDbm(p.olt_rx_power_dbm));
  const trafficPendingEmpty = trafficHistory.isPlaceholderData && !trafficDrawable;
  const signalPendingEmpty = signal.isPlaceholderData && !signalDrawable;
  const trafficChart = (big: boolean) => (
    trafficHistory.isPending || trafficPendingEmpty ? (
      <>
        {/* Legenda traffic ChartLegend dua baris dan sumbu
            dummy mt-1 (putaran 151). */}
        <ChartSkeleton height={big ? "h-52 sm:h-64" : "h-36"} legendRows={2} />
        {/* Baris titik data dan strip cakupan di bawah grafik
            asli ikut dicerminkan: skeleton lama berhenti di
            legenda sehingga kartu tumbuh saat data tiba
            (putaran 125). */}
        <div aria-hidden className="mt-1 h-5 w-28 rounded-sm bg-line" />
        {/* Strip cakupan nyata 88px (mt-2 + kepala 20 + legenda
            20 + pita 8 + tanggal 20): cermin 42px lama membuat
            kartu tumbuh saat data tiba (putaran 163). */}
        <div aria-hidden className="mt-auto">
          <div className="mt-2">
            <div className={skeletonTitle} />
            <div className="mt-1 h-5 w-56 max-w-full bg-sunken" />
            <div className="mt-1 h-2 rounded-full bg-sunken" />
            <div className="mt-1 h-5 w-32 max-w-full bg-sunken" />
          </div>
        </div>
      </>
    ) : trafficHistory.isError && !trafficHistory.data ? (
      <ErrorState message="Failed to load traffic history." onRetry={() => trafficHistory.refetch()} retryBusy={trafficHistory.isFetching} />
    ) : (
      <>
        {trafficHistory.isError && <StaleBanner onRetry={() => trafficHistory.refetch()} busy={trafficHistory.isFetching} />}
        <div aria-busy={trafficStale || undefined}
             className={`flex flex-1 flex-col ${trafficStale ? "opacity-60 transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none" : "transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none"}`}>
          {trafficStale && <span className="sr-only" role="status">Loading the latest data…</span>}
          <TrafficHistoryChart points={trafficHistory.data ?? []} drop={drop} range={range}
            big={big} exportRef={trafficExport} serial={serial} />
        </div>
      </>
    )
  );
  const signalChart = (big: boolean) => (
    signal.isPending || signalPendingEmpty ? (
      <>
        {/* Legenda signal satu baris, sumbu dummy mt-1
            (putaran 151). */}
        <ChartSkeleton height={big ? "h-52 sm:h-64" : "h-36"} />
        {/* Baris ambang signal dan strip status di bawah grafik
            asli ikut dicerminkan (putaran 125). */}
        <div aria-hidden className="mt-1 h-5 w-64 max-w-full rounded-sm bg-line" />
        {/* Strip status nyata 88px (mt-2 + kepala 20 + legenda
            20 + pita 8 + tanggal 20): cermin 42px lama membuat
            kartu tumbuh saat data tiba (putaran 163). */}
        <div aria-hidden className="mt-auto">
          <div className="mt-2">
            <div className={skeletonTitle} />
            <div className="mt-1 h-5 w-56 max-w-full bg-sunken" />
            <div className="mt-1 h-2 rounded-full bg-sunken" />
            <div className="mt-1 h-5 w-32 max-w-full bg-sunken" />
          </div>
        </div>
      </>
    ) : signal.isError && !signal.data ? (
      <ErrorState message="Failed to load signal history." onRetry={() => signal.refetch()} retryBusy={signal.isFetching} />
    ) : (
      <>
        {signal.isError && <StaleBanner onRetry={() => signal.refetch()} busy={signal.isFetching} />}
        <div aria-busy={signalStale || undefined}
             className={`flex flex-1 flex-col ${signalStale ? "opacity-60 transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none" : "transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none"}`}>
          {signalStale && <span className="sr-only" role="status">Loading the latest data…</span>}
          <RxChart points={signal.data ?? []} drop={drop} range={srange}
            big={big} exportRef={signalExport} serial={serial} />
        </div>
      </>
    )
  );
  /* Ekspor hanya hidup bila ada readings nyata yang tergambar: baris
     histori yang seluruhnya kosong (traffic tanpa laju, signal tanpa
     Rx sah) tidak menghasilkan grafik, dan exportRef grafik kosong
     tidak pernah diisi ulang, jadi tombol aktifnya akan mengekspor
     grafik rentang sebelumnya. */
  // Ekspor juga mati selagi data masih rentang lama: geometri
  // yang diekspor akan memakai titik lama di domain rentang baru.
  const trafficCanExport = !trafficStale && trafficDrawable;
  const signalCanExport = !signalStale && signalDrawable;
  /* Ekspor modal terhalang berpenjelasan seperti kartu grafiknya:
     klik saat belum ada data memunculkan catatan, bukan mati diam. */
  const [modalExportNote, setModalExportNote] = useState(false);
  const modalToolbar = (kind: "traffic" | "signal") => {
    const canExport = kind === "traffic" ? trafficCanExport : signalCanExport;
    const doExport = (fmt: "png" | "csv") => {
      if (!canExport) { setModalExportNote(true); return; }
      setModalExportNote(false);
      const ref = kind === "traffic" ? trafficExport : signalExport;
      if (fmt === "png") ref.current?.png(); else ref.current?.csv();
    };
    return (
    <div className="mb-3">
    {/* Celah bungkus gap-y-2 setoken kepala kartu grafiknya
        (gap-x-2 gap-y-2) dan baris bungkus bertombol lain:
        gap-1.5 dua sumbu lama menempelkan baris tombol kedua
        modal ke pemilih rentang 6px di mobile (putaran 187);
        gap-x-1.5 dipertahankan setoken kelompok tombolnya. */}
    <div className="flex flex-wrap items-center gap-x-1.5 gap-y-2">
      {kind === "traffic"
        ? <RangeToggle value={range} onChange={onRange} aria="Traffic history range" />
        : <RangeToggle value={srange} onChange={onSrange} aria="Signal history range" />}
      <Button size="sm" variant="secondary" className={touchH}
        busy={kind === "traffic" ? trafficHistory.isFetching : signal.isFetching}
        aria-label={kind === "traffic" ? "Check the traffic history chart" : "Check the signal and status history chart"}
        onClick={() => (kind === "traffic" ? trafficHistory.refetch() : signal.refetch())}>
        Check chart
      </Button>
      <span className="ml-auto flex gap-1.5">
        <Button size="sm" variant="secondary" className={touchH}
          blocked={!canExport}
          aria-label={`${kind === "traffic" ? "Download traffic history PNG" : "Download signal and status history PNG"}${canExport ? "" : ": no chart data to export in this range yet"}`}
          onClick={() => doExport("png")}>PNG</Button>
        <Button size="sm" variant="secondary" className={touchH}
          blocked={!canExport}
          aria-label={`${kind === "traffic" ? "Download traffic history CSV" : "Download signal and status history CSV"}${canExport ? "" : ": no chart data to export in this range yet"}`}
          onClick={() => doExport("csv")}>CSV</Button>
      </span>
    </div>
    {/* Sebab ekspor terhalang: mt-1.5 setoken petunjuk Field
        (putaran 173). */}
    {modalExportNote && !canExport && (
      <p className={`mt-1.5 ${mutedTextXs}`} role="status">No chart data to export in this range yet.</p>
    )}
    </div>
    );
  };
  return (
      <section id="traffic" className={`entrance scroll-mt-14 ${onuCardShell}`}>
        <SectionHeader icon={<TitleIcon title="Traffic & Signal History" />} title="Traffic & Signal History"
          className="mb-3 border-b border-line pb-2.5" />
        <div className="stagger grid gap-6 lg:grid-cols-2">
          <ChartCard title="Traffic history"
            toggle={<RangeToggle value={range} onChange={onRange} aria="Traffic history range" />}
            exportRef={trafficExport} canExport={trafficCanExport} onOpen={() => setModal("traffic")}>
            {trafficChart(false)}
          </ChartCard>
          <ChartCard title="Signal and status history" id="signal"
            toggle={<RangeToggle value={srange} onChange={onSrange} aria="Signal history range" />}
            exportRef={signalExport} canExport={signalCanExport} onOpen={() => setModal("signal")}>
            {signalChart(false)}
          </ChartCard>
        </div>
        {modal && (
          <ModalShell title={modal === "traffic" ? "Traffic history" : "Signal and status history"}
            wide onClose={() => setModal(null)} closeLabel="Close">
            {modalToolbar(modal)}
            {modal === "traffic" ? trafficChart(true) : signalChart(true)}
          </ModalShell>
        )}
      </section>  );
}
