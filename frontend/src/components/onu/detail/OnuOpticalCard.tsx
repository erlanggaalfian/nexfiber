/** Kartu optik Detail ONU (Tahap 2A): section `Trafik & Riwayat Sinyal`
 *  (grafik histori trafik + grafik Rx + pita status history).
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx`. Ambang sinyal tetap
 *  `RX_BUCKETS` di `components/data.tsx` (tidak pernah dihitung ulang di sini);
 *  grafik hanya menggambar sampel yang benar-benar tersimpan di DB.
 */
import type { UseQueryResult } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { ChartSkeleton, ErrorState, RX_BUCKETS, dropLabel, dropWhen, fmt1, fmtDateTime, nf, statusLabel } from "../../data";
import type { SignalPoint, TrafficHistoryPoint } from "../../../lib/api";
import { SectionHeader } from "../../ui/SectionHeader";
import { SegmentedControl } from "../../ui/SegmentedControl";
import { TitleIcon } from "../icons";
import {
  ChartLegend, DummyXAxis, areaPath, axisTickLabels, comma, downloadChartPng, downloadCsv,
  dummyXLabels, mbpsId, segPoints, signalDomain, type ChartSeg,
} from "./shared";
import { ArrowsOut } from "@phosphor-icons/react";
import { Button } from "../../ui/button";
import { ModalShell } from "../modals/ModalShell";

export type RangeKey = "24h" | "48h" | "7d" | "30d";
const RANGES = [["24h", "1 hari"], ["48h", "2 hari"], ["7d", "1 minggu"], ["30d", "1 bulan"]] as const;


/** Aksi ekspor satu grafik, diisi komponen grafik untuk tombol di kepala kartu. */
type ChartExport = { png: () => void; csv: () => void };
type ChartExportRef = { current: ChartExport | null };

/** Rx sah hanya negatif (daya terima GPON sesudah rugi splitter selalu
 *  di bawah 0 dBm). Nilai >= 0 adalah artefak "belum terukur" pada baris
 *  histori lama: diperlakukan sebagai celah, bukan lonjakan ke 0 dBm.
 *  Backend sudah menull-kan nilai itu di API; penjaga ini menutup data
 *  cache lama. Satu definisi untuk statistik dan grafik di berkas ini. */
const validRx = (v: number | null): v is number => v !== null && v < 0;

/** Ambang celah grafik Rx: sampel optik ditulis tiap siklus 15 menit,
 *  jadi jeda di atas tiga siklus berarti tidak ada yang mengukur (worker
 *  atau OLT mati). Garis diputus di sana, sama seperti grafik trafik:
 *  menyambungnya mengarang Rx stabil selama masa buta. */
const SIGNAL_GAP_MS = 45 * 60 * 1000;

/** Popup hover grafik (permintaan pemilik 2026-12-03, seperti dummy):
 *  pointer di atas area grafik memilih sampel terdekat pada sumbu waktu
 *  nyata, garis penuntun + titik seri digambar di SVG, dan popup HTML
 *  menampilkan waktu serta nilai tiap seri pada sampel itu. Nilai yang
 *  tidak terbaca pada sampel terpilih tampil "—", tidak diinterpolasi. */
function useHoverIdx() {
  const [idx, setIdx] = useState<number | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  return { idx, setIdx, ref };
}

function nearestIdx(times: number[], tStart: number, tEnd: number, frac: number): number | null {
  if (tEnd === tStart) return null;
  const target = tStart + Math.min(1, Math.max(0, frac)) * (tEnd - tStart);
  let best: number | null = null;
  let bestD = Infinity;
  times.forEach((t, i) => {
    if (!Number.isFinite(t)) return;
    const d = Math.abs(t - target);
    if (d < bestD) { bestD = d; best = i; }
  });
  return best;
}

function stepIdx(times: number[], cur: number | null, dir: 1 | -1): number | null {
  const valid = times.map((t, i) => (Number.isFinite(t) ? i : -1)).filter((i) => i >= 0);
  if (valid.length === 0) return null;
  if (cur === null) return dir === 1 ? valid[0] : valid[valid.length - 1];
  const pos = valid.indexOf(cur);
  const next = pos === -1 ? 0 : Math.min(valid.length - 1, Math.max(0, pos + dir));
  return valid[next];
}

function ChartPopup({ xPct, title, rows }: {
  xPct: number;
  title: string;
  rows: { dot: string; label: string; value: string }[];
}) {
  const flip = xPct > 55;
  return (
    <div
      className="pointer-events-none absolute top-1 z-10 rounded-lg border border-subtle bg-surface px-2.5 py-2 shadow-lg"
      style={{ left: `${xPct}%`, transform: flip ? "translateX(calc(-100% - 10px))" : "translateX(10px)" }}
    >
      <p className="font-mono-num text-[11px] font-semibold whitespace-nowrap text-ink">{title}</p>
      {rows.map((r) => (
        <p key={r.label} className="mt-0.5 flex items-center gap-1.5 text-[11px] whitespace-nowrap text-muted">
          <span aria-hidden className={`inline-block size-2 shrink-0 rounded-full ${r.dot}`} />
          {r.label}
          <span className="font-mono-num font-medium text-ink">{r.value}</span>
        </p>
      ))}
    </div>
  );
}

/** Grafik Rx gaya dummy: area terisi 12%, garis 2px, legenda "saat ini/maks",
 *  penanda putus berlabel. Domain tetap dBm bulat (signalDomain) dan garis
 *  ambang tetap digambar: kejujuran ambang tidak dikorbankan demi gaya. */
function RxChart({ points, drop, range, big, exportRef, serial }: {
  points: SignalPoint[]; drop?: DropInfo | null; range: RangeKey; big?: boolean;
  exportRef?: ChartExportRef; serial: string;
}) {
  const hover = useHoverIdx();
  const SERIES = [
    { field: "rx_power_dbm", label: "ONU Rx 1490 nm", line: "text-fiber", dot: "fill-fiber", swatch: "bg-fiber", colorVar: "--fiber" },
    { field: "olt_rx_power_dbm", label: "OLT Rx 1310 nm", line: "text-chart-up", dot: "fill-chart-up", swatch: "bg-chart-up", colorVar: "--chart-up" },
  ] as const;
  // Satu sampel BUKAN "belum cukup data": sampler optik jalan tiap 15 menit, jadi sesaat
  // setelah worker restart memang baru ada 1 titik. Polyline 1 titik tidak tergambar, maka
  // titik tunggal digambar sebagai lingkaran. Pesan kosong hanya untuk 0 bacaan Rx total.
  const series = SERIES.map((s) => ({
    ...s,
    values: points.map((p) => p[s.field]).filter(validRx),
  }));
  const all = series.flatMap((s) => s.values);
  if (all.length === 0) {
    return (
      <>
        <p className="py-6 text-center text-muted">
          Belum ada sampel Rx. Tunggu sinkron berikutnya.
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
  // Sumbu waktu nyata dari sampled_at: histori mencampur baris perubahan status (Rx
  // lama) dan baris optik 15 menit (Rx segar), jadi indeks seragam menyesatkan.
  const times = points.map((p) => Date.parse(p.sampled_at));
  const tStart = Math.min(...times.filter(Number.isFinite));
  const tEnd = Math.max(...times.filter(Number.isFinite));
  const x = (i: number) =>
    !Number.isFinite(times[i]) || tEnd === tStart ? 50 : ((times[i] - tStart) / (tEnd - tStart)) * 100;
  const y = (v: number) => 100 - ((v - min) / span) * 100;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => max - f * span);
  const segmentsOf = (field: "rx_power_dbm" | "olt_rx_power_dbm"): ChartSeg[] => {
    // Garis diputus di null (LOS/offline) dan di celah waktu di atas
    // SIGNAL_GAP_MS: menyambungnya mengarang Rx stabil selama masa buta.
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
      if (prevValidT !== null && Number.isFinite(times[i]) && times[i] - prevValidT > SIGNAL_GAP_MS) {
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
  const legendItems = SERIES.map((s) => {
    const vals = series.find((v) => v.field === s.field)?.values ?? [];
    const last = lastOf(s.field);
    const mx = vals.length ? Math.max(...vals) : null;
    const text = drop
      ? `${s.label} · terakhir ${last !== null ? comma(last, 2) : "—"} dBm`
      : `${s.label} · saat ini ${last !== null ? comma(last, 2) : "—"} · maks ${mx !== null ? comma(mx, 2) : "—"}`;
    return { swatch: s.swatch, colorVar: s.colorVar, text };
  });
  const dropX = drop && drop.t > tStart && drop.t < tEnd ? ((drop.t - tStart) / (tEnd - tStart)) * 100 : null;
  const chartH = big ? "h-64" : "h-36";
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
  const onHoverMove = (clientX: number) => {
    const el = hover.ref.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const i = nearestIdx(times, tStart, tEnd, (clientX - r.left) / r.width);
    if (i !== null) hover.setIdx(i);
  };
  const hoverPoint = hover.idx !== null ? points[hover.idx] : null;
  const hi = hover.idx;
  return (
    <>
    <div className="my-2 flex gap-2.5">
      {/* Label sumbu Y di luar SVG: SVG non-uniform scale, teks di dalamnya ikut melar.
          Satuan di atas tick seperti dummy. */}
      <div className={`flex ${chartH} w-10 shrink-0 flex-col py-1 text-right font-mono-num text-[11px] text-faint`}>
        <span className="mb-1 font-sans font-bold text-muted">dBm</span>
        <span className="flex flex-1 flex-col justify-between">
          {axisTickLabels(ticks).map((label, i) => <span key={i}>{label}</span>)}
        </span>
      </div>
      <div className="min-w-0 grow rounded-lg bg-surface p-1">
        <div ref={hover.ref} className="relative touch-pan-y outline-none focus-visible:ring-2 focus-visible:ring-fiber/50 rounded-md"
             tabIndex={0}
             onPointerMove={(e) => onHoverMove(e.clientX)}
             onPointerDown={(e) => onHoverMove(e.clientX)}
             onPointerLeave={() => hover.setIdx(null)}
             onBlur={() => hover.setIdx(null)}
             onFocus={() => hover.setIdx((cur) => cur ?? stepIdx(times, null, -1))}
             onKeyDown={(e) => {
               if (e.key === "ArrowRight") { e.preventDefault(); hover.setIdx((cur) => stepIdx(times, cur, 1)); }
               else if (e.key === "ArrowLeft") { e.preventDefault(); hover.setIdx((cur) => stepIdx(times, cur, -1)); }
               else if (e.key === "Escape") hover.setIdx(null);
             }}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className={`${chartH} w-full`} role="img"
             aria-label={`Grafik Rx ONU dan OLT, ${nf.format(all.length)} titik, terendah ${comma(dataMin, 1)} dBm`}>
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
          {SERIES.map((s) => (
            <g key={s.label}>
              {segmentsOf(s.field).map((seg, si) =>
                seg.length === 1
                  ? <circle key={si} cx={seg[0].x} cy={seg[0].y} r="1.2" className={s.dot} vectorEffect="non-scaling-stroke" />
                  : (
                    <g key={si}>
                      <path d={areaPath(seg)} className={s.dot} opacity="0.12" />
                      <polyline points={segPoints(seg)} fill="none" stroke="currentColor" strokeWidth="2"
                                strokeLinejoin="round" className={s.line} vectorEffect="non-scaling-stroke" />
                    </g>
                  )
              )}
            </g>
          ))}
          {hi !== null && hoverPoint && (
            <g aria-hidden>
              <line x1={x(hi)} x2={x(hi)} y1="0" y2="100" stroke="currentColor"
                    strokeWidth="0.4" className="text-line-strong" vectorEffect="non-scaling-stroke" />
              {SERIES.map((s) => validRx(hoverPoint[s.field]) && (
                <circle key={s.label} cx={x(hi)} cy={y(hoverPoint[s.field] as number)} r="1.8"
                        className={`${s.dot} stroke-surface`} strokeWidth="0.8" vectorEffect="non-scaling-stroke" />
              ))}
            </g>
          )}
        </svg>
        {dropX !== null && drop && (
          <span aria-hidden className="pointer-events-none absolute top-0 font-mono-num text-[10px] font-bold whitespace-nowrap text-down"
                style={{ left: `${dropX}%`, transform: dropX > 60 ? "translateX(calc(-100% - 4px))" : "translateX(4px)" }}>
            {dropLabel(drop.status)} {dropWhen(drop.since)}
          </span>
        )}
        {hi !== null && hoverPoint && (
          <ChartPopup
            xPct={x(hi)}
            title={fmtDateTime(hoverPoint.sampled_at)}
            rows={[
              { dot: "bg-fiber", label: "ONU Rx", value: validRx(hoverPoint.rx_power_dbm) ? `${comma(hoverPoint.rx_power_dbm, 1)} dBm` : "—" },
              { dot: "bg-chart-up", label: "OLT Rx", value: validRx(hoverPoint.olt_rx_power_dbm) ? `${comma(hoverPoint.olt_rx_power_dbm, 1)} dBm` : "—" },
              ...(hoverPoint.status !== "online"
                ? [{ dot: "bg-down", label: "Status", value: statusLabel(hoverPoint.status) }]
                : []),
            ]}
          />
        )}
        </div>
        <DummyXAxis tStart={tStart} tEnd={tEnd} range={range} />
      </div>
    </div>
    <ChartLegend items={legendItems} />
    <p className="mt-1 px-1 font-mono-num text-[10px] text-faint">Garis putus: −25 {RX_BUCKETS.fair.label} · −27 {RX_BUCKETS.weak.label} · −28 {RX_BUCKETS.critical.label}</p>
    {drop && (
      <p className="px-1 font-mono-num text-[10px] text-down">
        Tanpa bacaan sejak {dropWhen(drop.since)}
      </p>
    )}
    <StatusStrip points={points} />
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
  // Durasi dari selisih cap waktu antar sampel berurutan: legenda menyebut
  // berapa lama online dan tidak online dalam rentang ini.
  let onlineMs = 0, downMs = 0;
  for (let i = 1; i < points.length; i++) {
    const dt = Date.parse(points[i].sampled_at) - Date.parse(points[i - 1].sampled_at);
    if (!Number.isFinite(dt) || dt <= 0) continue;
    if (points[i - 1].status === "online") onlineMs += dt; else downMs += dt;
  }
  const dur = (ms: number) => {
    const h = ms / 3600_000;
    return h >= 1 ? `${fmt1(h)} jam` : `${Math.round(ms / 60_000)} menit`;
  };
  return (
    <div className="mt-2">
      <div className="mb-1 flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <span className="text-xs font-medium">Riwayat status</span>
        <span className="font-mono-num text-[10px] text-faint">{nf.format(points.length)} bacaan · {downs} tidak online</span>
      </div>
      {longest.count > 0 && (
        <p className="mb-1 font-mono-num text-[10px] text-faint">
          Putus terpanjang: {nf.format(longest.count)} bacaan · {fmtDateTime(longest.start)} → {fmtDateTime(longest.end)}
        </p>
      )}
      <p className="mb-1 flex flex-wrap items-center gap-x-3 gap-y-1 font-mono-num text-[10px] text-faint">
        <span className="flex items-center gap-1"><span aria-hidden className="inline-block size-2 rounded-full bg-fiber" />Online {dur(onlineMs)}</span>
        <span className="flex items-center gap-1"><span aria-hidden className="inline-block size-2 rounded-full bg-down" />Tidak online {dur(downMs)}</span>
      </p>
      <div className="flex h-2 w-full overflow-hidden rounded-sm bg-line-strong" role="img"
           aria-label={`Riwayat status ONU: ${nf.format(points.length)} bacaan, ${nf.format(downs)} tidak online`}>
        {blocks.map((b, i) => (
          <span key={i} title={b.title} className={`flex-1 ${b.tone}`} />
        ))}
      </div>
      <p className="mt-1 flex justify-between font-mono-num text-[10px] text-faint" aria-hidden>
        <span>{fmtDateTime(points[0].sampled_at)}</span>
        <span>{fmtDateTime(points[points.length - 1].sampled_at)}</span>
      </p>
    </div>
  );
}

/* Ambang celah mengikuti keranjang agregasi server per rentang (24 jam
 * mentah 5 menit, 2 hari 15 menit, 7 hari 30 menit, 30 hari 2 jam):
 * ambang tetap 15 menit memutus garis rentang panjang di setiap titik. */
const HISTORY_GAP_MS: Record<RangeKey, number> = {
  "24h": 15 * 60 * 1000,
  "48h": 45 * 60 * 1000,
  "7d": 75 * 60 * 1000,
  "30d": 5 * 3600 * 1000,
};

/** Grafik `Traffic history` gaya dummy: area terisi 12%, garis 2px, skala
 *  puncak + bantalan 12%, legenda "saat ini/maks", penanda putus berlabel.
 *  Titik null MEMUTUS garis — tidak pernah digambar sebagai nol.
 *  Popup hover per titik ditambah atas permintaan pemilik 2026-12-03. */
function TrafficHistoryChart({ points, drop, range, big, exportRef, serial }: {
  points: TrafficHistoryPoint[]; drop?: DropInfo | null; range: RangeKey; big?: boolean;
  exportRef?: ChartExportRef; serial: string;
}) {
  const hover = useHoverIdx();
  const rated = points.filter((p) => p.in_bps !== null || p.out_bps !== null);
  if (rated.length < 2) {
    return (
      <p className="py-10 text-center text-muted">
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
  const tickLabel = (v: number) => comma(gbps ? v / 1000 : v, 1);
  // Sumbu waktu nyata, seperti RxChart: indeks seragam menyembunyikan celah sampler.
  const times = points.map((p) => Date.parse(p.sampled_at));
  const tStart = Math.min(...times.filter(Number.isFinite));
  const tEnd = Math.max(...times.filter(Number.isFinite));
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
  const legendItems = [
    { swatch: "bg-fiber", colorVar: "--fiber", text: drop
      ? `Unduh · saat ini 0 Mbps · maks ${comma(maxOf(SERIES[0].pick), 2)} sebelum putus`
      : `Unduh · saat ini ${comma((lastOf(SERIES[0].pick) ?? 0) / 1e6, 2)} Mbps · maks ${comma(maxOf(SERIES[0].pick), 2)}` },
    { swatch: "bg-chart-up", colorVar: "--chart-up", text: drop
      ? `Unggah · saat ini 0 Mbps · maks ${comma(maxOf(SERIES[1].pick), 2)} sebelum putus`
      : `Unggah · saat ini ${comma((lastOf(SERIES[1].pick) ?? 0) / 1e6, 2)} Mbps · maks ${comma(maxOf(SERIES[1].pick), 2)}` },
  ];
  const dropX = drop && drop.t > tStart && drop.t < tEnd ? ((drop.t - tStart) / (tEnd - tStart)) * 100 : null;
  const chartH = big ? "h-64" : "h-36";
  if (exportRef) {
    exportRef.current = {
      png: () => downloadChartPng(`riwayat-trafik-${serial}-${range}.png`, {
        title: "Riwayat trafik",
        unit: gbps ? "Gbps" : "Mbps",
        yTicks: ticks.map((t) => ({ y: y(t), label: tickLabel(t) })),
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
  const onHoverMove = (clientX: number) => {
    const el = hover.ref.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    const i = nearestIdx(times, tStart, tEnd, (clientX - r.left) / r.width);
    if (i !== null) hover.setIdx(i);
  };
  const hoverPoint = hover.idx !== null ? points[hover.idx] : null;
  return (
    <>
    <div className="my-2 flex gap-2.5">
      {/* Label sumbu Y di luar SVG: SVG-nya non-uniform scale, teks di dalamnya ikut melar.
          Satuan di atas tick seperti dummy. */}
      <div className={`flex ${chartH} w-10 shrink-0 flex-col py-1 text-right font-mono-num text-[11px] text-faint`}>
        <span className="mb-1 font-sans font-bold text-muted">{gbps ? "Gbps" : "Mbps"}</span>
        <span className="flex flex-1 flex-col justify-between">
          {[...ticks].reverse().map((t, i) => <span key={i}>{tickLabel(t)}</span>)}
        </span>
      </div>
      <div className="min-w-0 grow rounded-lg bg-surface p-1">
        <div ref={hover.ref} className="relative touch-pan-y outline-none focus-visible:ring-2 focus-visible:ring-fiber/50 rounded-md"
             tabIndex={0}
             onPointerMove={(e) => onHoverMove(e.clientX)}
             onPointerDown={(e) => onHoverMove(e.clientX)}
             onPointerLeave={() => hover.setIdx(null)}
             onBlur={() => hover.setIdx(null)}
             onFocus={() => hover.setIdx((cur) => cur ?? stepIdx(times, null, -1))}
             onKeyDown={(e) => {
               if (e.key === "ArrowRight") { e.preventDefault(); hover.setIdx((cur) => stepIdx(times, cur, 1)); }
               else if (e.key === "ArrowLeft") { e.preventDefault(); hover.setIdx((cur) => stepIdx(times, cur, -1)); }
               else if (e.key === "Escape") hover.setIdx(null);
             }}>
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className={`${chartH} w-full`} role="img"
             aria-label={`Grafik riwayat trafik, ${nf.format(rated.length)} sampel, puncak ${comma(peak, 2)} Mbps`}>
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
              {segmentsOf(s.pick).map((seg, si) =>
                seg.length === 1
                  ? <circle key={si} cx={seg[0].x} cy={seg[0].y} r="1.2" className={s.dot} vectorEffect="non-scaling-stroke" />
                  : (
                    <g key={si}>
                      <path d={areaPath(seg)} className={s.dot} opacity="0.12" />
                      <polyline points={segPoints(seg)} fill="none" stroke="currentColor" strokeWidth="2"
                                strokeLinejoin="round" className={s.line} vectorEffect="non-scaling-stroke" />
                    </g>
                  )
              )}
            </g>
          ))}
          {hover.idx !== null && hoverPoint && (
            <g aria-hidden>
              <line x1={x(hover.idx)} x2={x(hover.idx)} y1="0" y2="100" stroke="currentColor"
                    strokeWidth="0.4" className="text-line-strong" vectorEffect="non-scaling-stroke" />
              {hoverPoint.in_bps !== null && (
                <circle cx={x(hover.idx)} cy={y(hoverPoint.in_bps / 1e6)} r="1.8"
                        className="fill-fiber stroke-surface" strokeWidth="0.8" vectorEffect="non-scaling-stroke" />
              )}
              {hoverPoint.out_bps !== null && (
                <circle cx={x(hover.idx)} cy={y(hoverPoint.out_bps / 1e6)} r="1.8"
                        className="fill-chart-up stroke-surface" strokeWidth="0.8" vectorEffect="non-scaling-stroke" />
              )}
            </g>
          )}
        </svg>
        {dropX !== null && drop && (
          <span aria-hidden className="pointer-events-none absolute top-0 font-mono-num text-[10px] font-bold whitespace-nowrap text-down"
                style={{ left: `${dropX}%`, transform: dropX > 60 ? "translateX(calc(-100% - 4px))" : "translateX(4px)" }}>
            {dropLabel(drop.status)} {dropWhen(drop.since)}
          </span>
        )}
        {hover.idx !== null && hoverPoint && (
          <ChartPopup
            xPct={x(hover.idx)}
            title={fmtDateTime(hoverPoint.sampled_at)}
            rows={[
              { dot: "bg-fiber", label: "Download", value: hoverPoint.in_bps !== null ? mbpsId(hoverPoint.in_bps / 1e6) : "—" },
              { dot: "bg-chart-up", label: "Upload", value: hoverPoint.out_bps !== null ? mbpsId(hoverPoint.out_bps / 1e6) : "—" },
            ]}
          />
        )}
        </div>
        <DummyXAxis tStart={tStart} tEnd={tEnd} range={range} />
      </div>
    </div>
    <ChartLegend items={legendItems} />
    <p className="mt-1 px-1 font-mono-num text-[10px] text-faint">
      {nf.format(rated.length)} sampel dengan laju terbaca
    </p>
    {drop && (
      <p className="px-1 font-mono-num text-[10px] text-down">
        {dropLabel(drop.status)} {dropWhen(drop.since)} · trafik kini 0 Mbps, garis putus sejak itu
      </p>
    )}
    </>
  );
}

/** Kartu grafik gaya dummy: judul kiri, pemilih rentang + tombol
 *  Perbesar/PNG/CSV kanan. Klik grafik (mouse) membuka modal besar;
 *  sentuh tetap untuk menggeser popup hover. */
function ChartCard(
  { title, toggle, children, id, exportRef, onOpen }:
  {
    title: string; toggle?: React.ReactNode; children: React.ReactNode; id?: string;
    exportRef: ChartExportRef; onOpen: () => void;
  },
) {
  const touchRef = useRef(false);
  return (
    <div id={id} className="min-w-0 scroll-mt-14 rounded-xl border border-subtle bg-subtle p-4">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-bold text-ink">{title}</h3>
        <span className="flex flex-wrap items-center gap-1.5">
          {toggle}
          <Button size="sm" variant="secondary" className="min-h-10" onClick={onOpen}>
            <ArrowsOut size={13} aria-hidden /> Perbesar
          </Button>
          <Button size="sm" variant="secondary" className="min-h-10" onClick={() => exportRef.current?.png()}>PNG</Button>
          <Button size="sm" variant="secondary" className="min-h-10" onClick={() => exportRef.current?.csv()}>CSV</Button>
        </span>
      </div>
      <div title="Klik untuk memperbesar"
           onPointerDown={(e) => { touchRef.current = e.pointerType === "touch"; }}
           onClick={() => { if (!touchRef.current) onOpen(); }}>
        {children}
      </div>
    </div>
  );
}

/** Toggle rentang 24 jam / 7 hari / 30 hari: segmented control bersama
 *  dengan navigasi panah keyboard (prototipe putaran 13). */
function RangeToggle(
  { value, onChange, aria }: { value: RangeKey; onChange: (v: RangeKey) => void; aria: string },
) {
  return (
    <SegmentedControl
      label={aria}
      value={value}
      onChange={onChange}
      options={RANGES.map(([v, label]) => ({ value: v, label }))}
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
  const trafficChart = (big: boolean) => (
    trafficHistory.isPending ? (
      <ChartSkeleton />
    ) : trafficHistory.isError ? (
      <ErrorState message="Riwayat trafik gagal dimuat." onRetry={() => trafficHistory.refetch()} />
    ) : (
      <TrafficHistoryChart points={trafficHistory.data ?? []} drop={drop} range={range}
        big={big} exportRef={trafficExport} serial={serial} />
    )
  );
  const signalChart = (big: boolean) => (
    signal.isPending ? (
      <ChartSkeleton />
    ) : signal.isError ? (
      <ErrorState message="Riwayat sinyal gagal dimuat." onRetry={() => signal.refetch()} />
    ) : (
      <RxChart points={signal.data ?? []} drop={drop} range={srange}
        big={big} exportRef={signalExport} serial={serial} />
    )
  );
  const modalToolbar = (kind: "traffic" | "signal") => (
    <div className="mb-3 flex flex-wrap items-center gap-1.5">
      {kind === "traffic"
        ? <RangeToggle value={range} onChange={onRange} aria="Rentang riwayat trafik" />
        : <RangeToggle value={srange} onChange={onSrange} aria="Rentang riwayat sinyal" />}
      <Button size="sm" variant="secondary" className="min-h-10"
        onClick={() => (kind === "traffic" ? trafficHistory.refetch() : signal.refetch())}>
        Cek grafik
      </Button>
      <span className="ml-auto flex gap-1.5">
        <Button size="sm" variant="secondary" className="min-h-10"
          onClick={() => (kind === "traffic" ? trafficExport.current?.png() : signalExport.current?.png())}>PNG</Button>
        <Button size="sm" variant="secondary" className="min-h-10"
          onClick={() => (kind === "traffic" ? trafficExport.current?.csv() : signalExport.current?.csv())}>CSV</Button>
      </span>
    </div>
  );
  return (
      <section id="trafik" className="entrance scroll-mt-14 rounded-xl border border-subtle bg-surface p-5 sm:p-6">
        <SectionHeader icon={<TitleIcon title="Trafik & Riwayat Sinyal" />} title="Trafik & Riwayat Sinyal"
          className="mb-3 border-b border-line pb-2.5" />
        <div className="stagger grid gap-5 lg:grid-cols-2">
          <ChartCard title="Riwayat trafik"
            toggle={<RangeToggle value={range} onChange={onRange} aria="Rentang riwayat trafik" />}
            exportRef={trafficExport} onOpen={() => setModal("traffic")}>
            {trafficChart(false)}
          </ChartCard>
          <ChartCard title="Riwayat sinyal dan status" id="sinyal"
            toggle={<RangeToggle value={srange} onChange={onSrange} aria="Rentang riwayat sinyal" />}
            exportRef={signalExport} onOpen={() => setModal("signal")}>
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
