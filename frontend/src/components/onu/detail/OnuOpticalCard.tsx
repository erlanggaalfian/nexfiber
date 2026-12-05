/** Kartu optik Detail ONU (Tahap 2A): section `Trafik & Riwayat Sinyal`
 *  (grafik histori trafik + grafik Rx + pita status history).
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx`. Ambang sinyal tetap
 *  `RX_BUCKETS` di `components/data.tsx` (tidak pernah dihitung ulang di sini);
 *  grafik hanya menggambar sampel yang benar-benar tersimpan di DB.
 */
import type { UseQueryResult } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { ChartDot, ChartLiveRegion, ChartPopup, useChartHover } from "../../chartHover";
import { ChartSkeleton, ErrorState, RX_BUCKETS, StaleBanner, dropLabel, dropWhen, fmt1, fmtDateTime, fmtTime, formatBytes, nf, statusLabel, validRxDbm } from "../../data";
import type { SignalPoint, TrafficHistoryPoint } from "../../../lib/api";
import { SectionHeader } from "../../ui/SectionHeader";
import { SegmentedControl } from "../../ui/SegmentedControl";
import { TitleIcon } from "../icons";
import {
  ChartLegend, DummyXAxis, HISTORY_GAP_MS, HISTORY_RANGE_MS, HISTORY_RANGES, areaPath,
  axisTickLabels, comma, downloadChartPng, downloadCsv,
  dummyXLabels, mbpsId, segPoints, signalDomain, trafficTickLabels,
  type ChartSeg, type HistoryRange,
} from "./shared";
import { ArrowsOut } from "@phosphor-icons/react";
import { Button } from "../../ui/button";
import { ModalShell } from "../modals/ModalShell";

/** Rentang histori bersama Detail ONU dan Graph Data (shared.tsx);
 *  nama RangeKey dipertahankan untuk pemanggil halaman Detail ONU. */
export type RangeKey = HistoryRange;

/** Jendela sumbu waktu berakhir di SEKARANG, bukan di sampel terakhir:
 *  ujung di sampel terakhir membuat data lama menempel di tepi kanan dan
 *  terbaca sebagai data kini saat sampler berhenti. Awal jendela mengikuti
 *  rentang terpilih (sampel pertama yang lebih tua tetap masuk). */
function chartWindow(finiteTimes: number[], range: RangeKey): { tStart: number; tEnd: number } {
  const tEnd = Date.now();
  const first = finiteTimes.length ? Math.min(...finiteTimes) : tEnd;
  return { tStart: Math.min(first, tEnd - HISTORY_RANGE_MS[range]), tEnd };
}

/** Sampel terakhir lebih tua dari ambang kesegaran = legenda menulis
 *  "terakhir HH:MM", bukan "sekarang": nilai lama tidak boleh mengaku kini. */
function staleLabel(lastT: number | null, freshMs: number): string | null {
  if (lastT === null || Date.now() - lastT <= freshMs) return null;
  return `terakhir ${fmtTime(new Date(lastT).toISOString())}`;
}


/** Aksi ekspor satu grafik, diisi komponen grafik untuk tombol di kepala kartu. */
type ChartExport = { png: () => void; csv: () => void };
type ChartExportRef = { current: ChartExport | null };

/** Bacaan Rx sah memakai validRxDbm bersama dari data.tsx (-40 s/d di
 *  bawah 0 dBm, sama dengan backend): nilai di luar rentang itu adalah
 *  artefak "belum terukur" dan diperlakukan sebagai celah, bukan
 *  lonjakan ke 0 dBm atau garis di bawah lantai sentinel. */
const validRx = validRxDbm;

/** Ambang celah grafik Rx: sampel optik ditulis tiap siklus 15 menit,
 *  jadi jeda di atas tiga siklus berarti tidak ada yang mengukur (worker
 *  atau OLT mati). Garis diputus di sana, sama seperti grafik trafik:
 *  menyambungnya mengarang Rx stabil selama masa buta. */
/* Ambang celah garis sinyal dihitung dari irama sampel itu sendiri:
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

/** Grafik Rx gaya dummy: area terisi 12%, garis 2px, legenda "saat ini/maks",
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
    label: "Grafik riwayat sinyal",
  });
  // Satu sampel BUKAN "belum cukup data": sampler optik jalan tiap 15 menit, jadi sesaat
  // setelah worker restart memang baru ada 1 titik. Polyline 1 titik tidak tergambar, maka
  // titik tunggal digambar sebagai lingkaran. Pesan kosong hanya untuk 0 bacaan Rx total.
  const series = SERIES.map((s) => ({
    ...s,
    values: points.map((p) => p[s.field]).filter(validRx),
  }));
  const all = series.flatMap((s) => s.values);
  if (all.length === 0) {
    const lastStatus = points[points.length - 1]?.status;
    return (
      <>
        <p className="flex h-44 items-center justify-center px-2 text-center text-muted">
          {lastStatus && lastStatus !== "online"
            ? "ONU tidak online, belum ada sampel Rx pada rentang ini."
            : "Belum ada sampel Rx. Tunggu sinkron berikutnya."}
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
    const now = drop
      ? `terakhir ${last !== null ? comma(last, 2) : "—"} dBm`
      : stale
        ? `${stale} ${last !== null ? comma(last, 2) : "—"} dBm`
        : `sekarang ${last !== null ? comma(last, 2) : "—"} dBm`;
    const peak = drop ? undefined : `tertinggi ${mx !== null ? comma(mx, 2) : "—"} dBm`;
    const text = `${s.label} · ${now}${peak ? ` · ${peak}` : ""}`;
    return { swatch: s.swatch, colorVar: s.colorVar, name: s.label, now, peak, text };
  });
  const dropX = drop && drop.t > tStart && drop.t < tEnd ? ((drop.t - tStart) / (tEnd - tStart)) * 100 : null;
  const chartH = big ? "h-52 sm:h-64" : "h-36"; /* big di mobile lebih pendek: sheet 85dvh harus memuat legenda dan cakupan tanpa bar terpotong di lipatan */
  const strokeW = all.length > 160 ? (big ? 1.5 : 1.25) : 2;
  // Perubahan level berkelanjutan pada ONU Rx (mis. redaman bertambah sesudah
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
    const when = new Date(times[best.idx]);
    const label = `Level berubah ${when.getDate()}/${when.getMonth() + 1} · ${comma(best.before, 1)} → ${comma(best.after, 1)} dBm`;
    return { x: x(best.idx), label };
  })();
  /* Ringkasan grafik untuk pembaca layar, pola yang sama dengan Graph
     Data (putaran 76): rentang waktu, nilai tertinggi dan terendah
     tiap seri, dan celah garis yang jujur. Penanda putus dan
     perubahan level yang terlihat ikut disebut karena label
     visualnya aria-hidden. */
  const rxBreaks = SERIES.reduce((n, s) => n + Math.max(0, segmentsOf(s.field).length - 1), 0);
  const rxSummary = series.map((s) => s.values.length > 0
    ? `${s.label} tertinggi ${comma(Math.max(...s.values), 1)} dBm, terendah ${comma(Math.min(...s.values), 1)} dBm`
    : `${s.label} tanpa data`).join(", ");
  const rxChartLabel = `Grafik Rx ONU dan OLT, ${fmtDateTime(new Date(tStart).toISOString())} sampai ${fmtDateTime(new Date(tEnd).toISOString())}, ${rxSummary}, ${nf.format(all.length)} titik, ${rxBreaks > 0 ? `garis terputus ${nf.format(rxBreaks)} kali karena celah sampel` : "tanpa celah sampel"}${shift ? `, ${shift.label}` : ""}${drop ? `, tanpa bacaan sejak ${dropWhen(drop.since)}` : ""}`;
  if (exportRef) {
    exportRef.current = {
      png: () => downloadChartPng(`riwayat-sinyal-${serial}-${range}.png`, {
        title: "Riwayat sinyal dan status",
        unit: "dBm",
        yTicks: ticks.map((t) => ({ y: y(t), label: comma(t, 0) })),
        xLabels: dummyXLabels(tStart, tEnd, range),
        series: SERIES.map((s) => ({ colorVar: s.colorVar, segments: segmentsOf(s.field) })),
        thresholds: [-25, -27, -28].map((t) => ({ y: y(t), label: String(t) })),
        marker: dropX !== null && drop ? { x: dropX, label: `${dropLabel(drop.status)} ${dropWhen(drop.since)}` } : null,
        shiftMarker: shift,
        legend: legendItems.map((l) => ({ colorVar: l.colorVar, text: l.text })),
      }),
      csv: () => downloadCsv(`riwayat-sinyal-${serial}-${range}.csv`,
        "waktu,onu_rx_dbm,olt_rx_dbm,status",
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
      <div className={`flex ${chartH} w-12 shrink-0 flex-col py-1 text-right font-mono-num text-[11px] text-muted`}>
        <span className="mb-1 font-sans font-bold text-muted">dBm</span>
        <span className="flex flex-1 flex-col justify-between">
          {axisTickLabels(ticks).map((label, i) => <span key={i}>{label}</span>)}
        </span>
      </div>
      <div className="min-w-0 grow rounded-lg bg-surface p-1">
        <div {...hover.containerProps} className="relative touch-pan-y outline-none focus-visible:ring-2 focus-visible:ring-fiber/50 rounded-md">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className={`${chartH} w-full`} role="img"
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
          <span aria-hidden className="pointer-events-none absolute top-3.5 font-mono-num text-[10px] font-bold whitespace-nowrap text-muted"
                style={{ left: `${shift.x}%`, transform: shift.x > 60 ? "translateX(calc(-100% - 4px))" : "translateX(4px)" }}>
            {shift.label}
          </span>
        )}
        {dropX !== null && drop && (
          <span aria-hidden className="pointer-events-none absolute top-0 font-mono-num text-[10px] font-bold whitespace-nowrap text-down"
                style={{ left: `${dropX}%`, transform: dropX > 60 ? "translateX(calc(-100% - 4px))" : "translateX(4px)" }}>
            {dropLabel(drop.status)} {dropWhen(drop.since)}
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
    <p className="mt-1 px-1 text-[11px] text-muted">Ambang sinyal: −25 {RX_BUCKETS.fair.label.toLowerCase()} · −27 {RX_BUCKETS.weak.label.toLowerCase()} · −28 {RX_BUCKETS.critical.label.toLowerCase()} dBm</p>
    {drop && (
      <p className="px-1 font-mono-num text-[10px] text-down">
        Tanpa bacaan sejak {dropWhen(drop.since)}
      </p>
    )}
    <div className="mt-auto"><StatusStrip points={points} /></div>
    </>
  );
}

/** Bagian `Status history` dari kartu yang sama: satu pita blok per bacaan, hijau = online,
 *  merah = bacaan status lain (los/dying_gasp/offline). Datanya baris yang SAMA dengan
 *  grafik Rx (`onu_signal_history`, kolom `status`), jadi tidak ada panggilan tambahan.
 *  ponytail: pita proporsional-per-bacaan, bukan sumbu waktu nyata — jarak antar sampel
 *  seragam (1/15 menit). skipped: skala waktu nyata, tambah kalau operator memintanya. */
function StatusStrip({ points }: { points: SignalPoint[] }) {
  if (points.length === 0) return null;
  const downs = points.filter((p) => p.status !== "online").length;
  // Opsi (b) dari audit: pita tetap per bacaan (bukan proporsional waktu), tapi
  // ditambah teks downtime terpanjang + merah dipecah: los/dying_gasp = down,
  // offline/power_off/lainnya = warn, supaya "mati total" tidak sama dengan "putus".
  let longest = { count: 0, start: "", end: "" };
  let run = { count: 0, start: "" };
  points.forEach((p) => {
    if (p.status !== "online") {
      if (run.count === 0) run = { count: 1, start: p.sampled_at };
      else run.count += 1;
      if (run.count > longest.count) longest = { count: run.count, start: run.start, end: p.sampled_at };
    } else run = { count: 0, start: "" };
  });
  // Pita digambar per blok waktu, bukan per bacaan: 30 hari berarti ±2800
  // bacaan, dan blok per bacaan dengan celah 1px membuat pita tampil polos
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
      : `${fmtDateTime(chunk[0].sampled_at)} sampai ${fmtDateTime(chunk[chunk.length - 1].sampled_at)} · ${nf.format(on)} dari ${nf.format(chunk.length)} bacaan online`;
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
  const dur = (ms: number) => {
    const h = ms / 3600_000;
    return h >= 1 ? `${fmt1(h)} jam` : `${Math.round(ms / 60_000)} menit`;
  };
  return (
    <div className="mt-2">
      <div className="mb-1 flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <span className="text-xs font-medium">Riwayat status</span>
        <span className="text-[11px] text-muted">{nf.format(points.length)} bacaan, {downs} tidak online</span>
      </div>
      {longest.count > 0 && (
        <p className="mb-1 text-[11px] text-muted">
          {longest.count === 1
            ? `Putus terpanjang 1 bacaan pada ${fmtDateTime(longest.start)}`
            : `Putus terpanjang ${nf.format(longest.count)} bacaan, ${fmtDateTime(longest.start)} sampai ${fmtDateTime(longest.end)}`}
        </p>
      )}
      <p className="mb-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted">
        <span className="flex items-center gap-1"><span aria-hidden className="inline-block size-2 rounded-full bg-fiber" />Online {dur(onlineMs)}</span>
        {points.some((p) => p.status === "los" || p.status === "dying_gasp") && (
          <span className="flex items-center gap-1"><span aria-hidden className="inline-block size-2 rounded-full bg-down" />Putus {dur(downMs)}</span>
        )}
        {points.some((p) => p.status !== "online" && p.status !== "los" && p.status !== "dying_gasp") && (
          <span className="flex items-center gap-1"><span aria-hidden className="inline-block size-2 rounded-full bg-warn" />Tidak merespons {dur(warnMs)}</span>
        )}
        {downs === 0 && (
          <span className="flex items-center gap-1"><span aria-hidden className="inline-block size-2 rounded-full bg-down" />Tidak online {dur(0)}</span>
        )}
      </p>
      <div className="flex h-2 w-full overflow-hidden rounded-sm bg-line-strong" role="img"
           aria-label={`Riwayat status ONU: ${fmtDateTime(points[0].sampled_at)} sampai ${fmtDateTime(points[points.length - 1].sampled_at)}, ${nf.format(points.length)} bacaan, ${nf.format(downs)} tidak online, online ${dur(onlineMs)}${downMs > 0 ? `, putus ${dur(downMs)}` : ""}${warnMs > 0 ? `, tidak merespons ${dur(warnMs)}` : ""}${longest.count > 0 ? `, putus terpanjang ${nf.format(longest.count)} bacaan` : ""}`}>
        {blocks.map((b, i) => (
          <span key={i} title={b.title} className={`flex-1 ${b.tone}`} />
        ))}
      </div>
      <p className="mt-1 flex justify-between text-[11px] text-muted" aria-hidden>
        <span>{fmtDateTime(points[0].sampled_at)}</span>
        <span>{fmtDateTime(points[points.length - 1].sampled_at)}</span>
      </p>
    </div>
  );
}

/** Blok bawah kartu trafik, cerminan Riwayat status di kartu sinyal supaya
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
      `${fmtDateTime(p.sampled_at)} · ${isGap ? "tidak ada sampel" : "ada sampel"}`);
  });
  /* Volume perkiraan memakai formatBytes bersama di components/data. */
  return (
    <div className="mt-2">
      <div className="mb-1 flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <span className="text-xs font-medium">Cakupan sampel</span>
        <span className="text-[11px] text-muted">{nf.format(points.length)} titik, {nf.format(gaps)} celah</span>
      </div>
      <p className="mb-1 text-[11px] text-muted">
        Total unduh ±{formatBytes(downBytes)}, unggah ±{formatBytes(upBytes)} (perkiraan dari sampel)
      </p>
      <div className="flex h-2 w-full overflow-hidden rounded-sm bg-line-strong" role="img"
           aria-label={`Cakupan sampel trafik: ${fmtDateTime(points[0].sampled_at)} sampai ${fmtDateTime(points[points.length - 1].sampled_at)}, ${nf.format(points.length)} titik, ${nf.format(gaps)} celah, total unduh sekitar ${formatBytes(downBytes)}, unggah sekitar ${formatBytes(upBytes)}`}>
        {blocks.map((b, i) => (
          <span key={i} title={b.title} className={b.tone} style={{ flexGrow: b.w, flexBasis: 0 }} />
        ))}
      </div>
      <p className="mt-1 flex justify-between text-[11px] text-muted" aria-hidden>
        <span>{fmtDateTime(points[0].sampled_at)}</span>
        <span>{fmtDateTime(points[points.length - 1].sampled_at)}</span>
      </p>
    </div>
  );
}

/* Ambang celah HISTORY_GAP_MS tinggal di shared.tsx, dipakai bersama
 * Graph Data. */

/** Grafik `Traffic history` gaya dummy: area terisi 12%, garis 2px, skala
 *  puncak + bantalan 12%, legenda "saat ini/maks", penanda putus berlabel.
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
    label: "Grafik riwayat trafik",
  });
  const rated = points.filter((p) => p.in_bps !== null || p.out_bps !== null);
  if (rated.length < 2) {
    return (
      <p className="flex h-44 items-center justify-center px-2 text-center text-muted">
        {points.length === 0
          ? "Belum ada sampel trafik. Tunggu sinkron berikutnya."
          : "Sampel trafik belum cukup. Tunggu sinkron berikutnya."}
      </p>
    );
  }
  const peak = Math.max(...rated.flatMap((p) => [p.in_bps ?? 0, p.out_bps ?? 0])) / 1e6;
  if (peak === 0) {
    /* Semua sampel nol: garis rata di dasar sumbu terbaca seperti sumbu itu
     * sendiri. Keadaan jujurnya teks setinggi area grafik. */
    return (
      <p className="flex h-44 items-center justify-center px-2 text-center text-muted">
        Semua sampel 0 Mbps pada rentang ini.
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
   *  (HISTORY_GAP_MS) — menyambung melintasi celah mengarang trafik. */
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
    const now = drop
      ? "sekarang 0 Mbps"
      : stale
        ? `${stale} ${comma((lastOf(s.pick) ?? 0) / 1e6, 2)} Mbps`
        : `sekarang ${comma((lastOf(s.pick) ?? 0) / 1e6, 2)} Mbps`;
    const peak = drop
      ? `tertinggi ${comma(maxOf(s.pick), 2)} Mbps sebelum putus`
      : `tertinggi ${comma(maxOf(s.pick), 2)} Mbps`;
    const name = i === 0 ? "Unduh" : "Unggah";
    return {
      swatch: i === 0 ? "bg-fiber" : "bg-chart-up",
      colorVar: i === 0 ? "--fiber" : "--chart-up",
      name, now, peak, text: `${name} · ${now} · ${peak}`,
    };
  });
  const dropX = drop && drop.t > tStart && drop.t < tEnd ? ((drop.t - tStart) / (tEnd - tStart)) * 100 : null;
  const chartH = big ? "h-52 sm:h-64" : "h-36";
  const strokeW = points.length > 160 ? (big ? 1.5 : 1.25) : 2;
  /* Ringkasan pembaca layar pola Graph Data: rentang, maks tiap
     seri, dan putusnya garis karena celah disebut apa adanya,
     bukan disambung diam-diam. */
  const trafficBreaks = SERIES.reduce((n, s) => n + Math.max(0, segmentsOf(s.pick).length - 1), 0);
  const trafficChartLabel = `Grafik riwayat trafik, ${fmtDateTime(new Date(tStart).toISOString())} sampai ${fmtDateTime(new Date(tEnd).toISOString())}, Unduh maks ${comma(maxOf(SERIES[0].pick), 2)} Mbps, Unggah maks ${comma(maxOf(SERIES[1].pick), 2)} Mbps, ${nf.format(rated.length)} sampel, ${trafficBreaks > 0 ? `garis terputus ${nf.format(trafficBreaks)} kali karena celah sampel` : "tanpa celah sampel"}${drop ? `, ${dropLabel(drop.status)} ${dropWhen(drop.since)}` : ""}`;
  if (exportRef) {
    exportRef.current = {
      png: () => downloadChartPng(`riwayat-trafik-${serial}-${range}.png`, {
        title: "Riwayat trafik",
        unit: gbps ? "Gbps" : "Mbps",
        yTicks: ticks.map((t, i) => ({ y: y(t), label: yLabels[i] })),
        xLabels: dummyXLabels(tStart, tEnd, range),
        series: SERIES.map((s) => ({ colorVar: s.colorVar, segments: segmentsOf(s.pick) })),
        marker: dropX !== null && drop ? { x: dropX, label: `${dropLabel(drop.status)} ${dropWhen(drop.since)}` } : null,
        legend: legendItems.map((l) => ({ colorVar: l.colorVar, text: l.text })),
      }),
      csv: () => downloadCsv(`riwayat-trafik-${serial}-${range}.csv`,
        "waktu,download_mbps,upload_mbps",
        points.map((p) => [
          p.sampled_at,
          p.in_bps !== null ? (p.in_bps / 1e6).toFixed(3) : "",
          p.out_bps !== null ? (p.out_bps / 1e6).toFixed(3) : "",
        ].join(","))),
    };
  }
  const hoverPoint = hover.idx !== null ? points[hover.idx] : null;
  const hoverRows = hoverPoint ? [
    { dot: "bg-fiber", label: "Unduh", value: hoverPoint.in_bps !== null ? mbpsId(hoverPoint.in_bps / 1e6) : "—" },
    { dot: "bg-chart-up", label: "Unggah", value: hoverPoint.out_bps !== null ? mbpsId(hoverPoint.out_bps / 1e6) : "—" },
  ] : [];
  return (
    <>
    <div className="my-2 flex gap-2.5">
      {/* Label sumbu Y di luar SVG: SVG-nya non-uniform scale, teks di dalamnya ikut melar.
          Satuan di atas tick seperti dummy. */}
      <div className={`flex ${chartH} w-12 shrink-0 flex-col py-1 text-right font-mono-num text-[11px] text-muted`}>
        <span className="mb-1 font-sans font-bold text-muted">{gbps ? "Gbps" : "Mbps"}</span>
        <span className="flex flex-1 flex-col justify-between">
          {[...yLabels].reverse().map((label, i) => <span key={i}>{label}</span>)}
        </span>
      </div>
      <div className="min-w-0 grow rounded-lg bg-surface p-1">
        <div {...hover.containerProps} className="relative touch-pan-y outline-none focus-visible:ring-2 focus-visible:ring-fiber/50 rounded-md">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className={`${chartH} w-full`} role="img"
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
          <span aria-hidden className="pointer-events-none absolute top-0 font-mono-num text-[10px] font-bold whitespace-nowrap text-down"
                style={{ left: `${dropX}%`, transform: dropX > 60 ? "translateX(calc(-100% - 4px))" : "translateX(4px)" }}>
            {dropLabel(drop.status)} {dropWhen(drop.since)}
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
    <p className="mt-1 px-1 text-[11px] text-muted">
      {nf.format(rated.length)} titik data
    </p>
    {drop && (
      <p className="px-1 text-[11px] text-down">
        {dropLabel(drop.status)} {dropWhen(drop.since)} · trafik kini 0 Mbps, garis putus sejak itu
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
    <div id={id} className="flex h-full min-w-0 scroll-mt-14 flex-col rounded-xl border border-subtle bg-subtle p-5 sm:p-6">
      {/* Kepala kartu dua baris yang sama di kedua kartu supaya area grafik
          kanan dan kiri mulai di ketinggian yang sama: judul + aksi, lalu rentang. */}
      <div className="mb-3 flex flex-col gap-2.5">
        {/* Mobile: judul dan tombol tidak muat sebaris, jadi judul
            mengambil baris sendiri dan tombol tetap rata kanan di
            baris berikutnya (ml-auto), bukan judul terdesak membungkus
            tiga baris. Desktop tetap sebaris seperti semula. */}
        <div className="flex flex-wrap items-center gap-x-2 gap-y-2">
          <h3 className="min-w-0 text-sm font-bold text-ink">{title}</h3>
          <span className="ml-auto flex shrink-0 items-center gap-1.5">
            <Button size="sm" variant="secondary" className="min-h-11 lg:min-h-[42px]" aria-label={`Perbesar ${title}`} onClick={onOpen}>
              <ArrowsOut size={13} aria-hidden /> Perbesar
            </Button>
            {/* Ekspor terhalang berpenjelasan saat belum ada data:
                kliknya memunculkan catatan di bawah kepala kartu.
                Bobot quiet (putaran 20): Perbesar adalah aksi utama
                kartu, ekspor pelengkapnya, kepala kartu mobile tidak
                ramai sebobot. */}
            <Button size="sm" variant="quiet" className="min-h-11 lg:min-h-[42px]" blocked={!canExport}
                    aria-label={`Unduh PNG ${title}`}
                    onClick={() => doExport("png")}>PNG</Button>
            <Button size="sm" variant="quiet" className="min-h-11 lg:min-h-[42px]" blocked={!canExport}
                    aria-label={`Unduh CSV ${title}`}
                    onClick={() => doExport("csv")}>CSV</Button>
          </span>
        </div>
        {exportNote && !canExport && (
          <p className="text-xs text-muted" role="status">Belum ada data grafik untuk diekspor pada rentang ini.</p>
        )}
        {toggle}
      </div>
      <div title="Klik untuk memperbesar" className="flex flex-1 cursor-pointer flex-col rounded-lg transition-shadow duration-150 ease-out motion-reduce:transition-none hover:shadow-[inset_0_0_0_1px_var(--border-subtle)]"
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

/** Putus terakhir yang masih berjalan: rentetan sampel tidak online di ekor
 *  histori sinyal. Penanda bertanggalnya digambar di kedua grafik dan
 *  legendanya menyebut tanpa bacaan sejak kapan (prototipe putaran 16-17). */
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
 *  `vlan_number` lama tetap dipakai HANYA oleh dialog "Ubah VLAN" (menulis satu VLAN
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
  // Galat penyegaran latar tidak menghapus grafik lama: data terakhir
  // tetap tampil dengan banner penyegaran gagal. ErrorState penuh
  // hanya bila belum pernah ada data.
  const trafficChart = (big: boolean) => (
    trafficHistory.isPending ? (
      <ChartSkeleton />
    ) : trafficHistory.isError && !trafficHistory.data ? (
      <ErrorState message="Riwayat trafik gagal dimuat." onRetry={() => trafficHistory.refetch()} retryBusy={trafficHistory.isFetching} />
    ) : (
      <>
        {trafficHistory.isError && <StaleBanner onRetry={() => trafficHistory.refetch()} busy={trafficHistory.isFetching} />}
        <TrafficHistoryChart points={trafficHistory.data ?? []} drop={drop} range={range}
          big={big} exportRef={trafficExport} serial={serial} />
      </>
    )
  );
  const signalChart = (big: boolean) => (
    signal.isPending ? (
      <ChartSkeleton />
    ) : signal.isError && !signal.data ? (
      <ErrorState message="Riwayat sinyal gagal dimuat." onRetry={() => signal.refetch()} retryBusy={signal.isFetching} />
    ) : (
      <>
        {signal.isError && <StaleBanner onRetry={() => signal.refetch()} busy={signal.isFetching} />}
        <RxChart points={signal.data ?? []} drop={drop} range={srange}
          big={big} exportRef={signalExport} serial={serial} />
      </>
    )
  );
  /* Ekspor hanya hidup bila ada bacaan nyata yang tergambar: baris
     histori yang seluruhnya kosong (trafik tanpa laju, sinyal tanpa
     Rx sah) tidak menghasilkan grafik, dan exportRef grafik kosong
     tidak pernah diisi ulang, jadi tombol aktifnya akan mengekspor
     grafik rentang sebelumnya. */
  const trafficCanExport = (trafficHistory.data ?? []).some((p) => p.in_bps !== null || p.out_bps !== null);
  const signalCanExport = (signal.data ?? []).some((p) => validRxDbm(p.rx_power_dbm) || validRxDbm(p.olt_rx_power_dbm));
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
    <div className="flex flex-wrap items-center gap-1.5">
      {kind === "traffic"
        ? <RangeToggle value={range} onChange={onRange} aria="Rentang riwayat trafik" />
        : <RangeToggle value={srange} onChange={onSrange} aria="Rentang riwayat sinyal" />}
      <Button size="sm" variant="secondary" className="min-h-11 lg:min-h-[42px]"
        busy={kind === "traffic" ? trafficHistory.isFetching : signal.isFetching}
        aria-label={kind === "traffic" ? "Cek grafik riwayat trafik" : "Cek grafik riwayat sinyal dan status"}
        onClick={() => (kind === "traffic" ? trafficHistory.refetch() : signal.refetch())}>
        Cek grafik
      </Button>
      <span className="ml-auto flex gap-1.5">
        <Button size="sm" variant="secondary" className="min-h-11 lg:min-h-[42px]"
          blocked={!canExport}
          aria-label={kind === "traffic" ? "Unduh PNG riwayat trafik" : "Unduh PNG riwayat sinyal dan status"}
          onClick={() => doExport("png")}>PNG</Button>
        <Button size="sm" variant="secondary" className="min-h-11 lg:min-h-[42px]"
          blocked={!canExport}
          aria-label={kind === "traffic" ? "Unduh CSV riwayat trafik" : "Unduh CSV riwayat sinyal dan status"}
          onClick={() => doExport("csv")}>CSV</Button>
      </span>
    </div>
    {modalExportNote && !canExport && (
      <p className="mt-2 text-xs text-muted" role="status">Belum ada data grafik untuk diekspor pada rentang ini.</p>
    )}
    </div>
    );
  };
  return (
      <section id="trafik" className="entrance scroll-mt-14 rounded-xl border border-subtle bg-surface p-5 sm:p-6">
        <SectionHeader icon={<TitleIcon title="Trafik & Riwayat Sinyal" />} title="Trafik & Riwayat Sinyal"
          className="mb-3 border-b border-line pb-2.5" />
        <div className="stagger grid gap-5 lg:grid-cols-2">
          <ChartCard title="Riwayat trafik"
            toggle={<RangeToggle value={range} onChange={onRange} aria="Rentang riwayat trafik" />}
            exportRef={trafficExport} canExport={trafficCanExport} onOpen={() => setModal("traffic")}>
            {trafficChart(false)}
          </ChartCard>
          <ChartCard title="Riwayat sinyal dan status" id="sinyal"
            toggle={<RangeToggle value={srange} onChange={onSrange} aria="Rentang riwayat sinyal" />}
            exportRef={signalExport} canExport={signalCanExport} onOpen={() => setModal("signal")}>
            {signalChart(false)}
          </ChartCard>
        </div>
        {modal && (
          <ModalShell title={modal === "traffic" ? "Riwayat trafik" : "Riwayat sinyal dan status"}
            wide onClose={() => setModal(null)} closeLabel="Tutup">
            {modalToolbar(modal)}
            {modal === "traffic" ? trafficChart(true) : signalChart(true)}
          </ModalShell>
        )}
      </section>  );
}
