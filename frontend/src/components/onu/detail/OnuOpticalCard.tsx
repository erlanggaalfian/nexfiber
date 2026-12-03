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
import { TimeAxis, axisTickLabels, comma, mbpsId, niceTop, signalDomain } from "./shared";

export type RangeKey = "24h" | "7d" | "30d";
const RANGES = [["24h", "24 jam"], ["7d", "7 hari"], ["30d", "30 hari"]] as const;
const RANGE_TITLE: Record<RangeKey, string> = {
  "24h": "24 jam terakhir", "7d": "7 hari terakhir", "30d": "30 hari terakhir",
};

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

/** Ringkasan histori satu garis Rx (ONU atau OLT): terendah / rata-rata / tertinggi
 *  + jumlah bacaan tidak online. Dipanggil sekali per garis, field jadi parameter. */
function rxStats(points: SignalPoint[], field: "rx_power_dbm" | "olt_rx_power_dbm") {
  const values = points.map((p) => p[field]).filter(validRx);
  const downs = points.filter((p) => p.status !== "online").length;
  if (values.length === 0) return null;
  return {
    min: Math.min(...values),
    max: Math.max(...values),
    avg: values.reduce((a, b) => a + b, 0) / values.length,
    downs,
    count: values.length,
  };
}

/** Grafik Rx: sparkline SVG dari histori, ambang sebagai garis putus.
 *  ponytail: tanpa library chart — satu polyline sudah menjawab "trennya turun atau tidak".
 *  Popup hover per titik ditambah atas permintaan pemilik 2026-12-03. */
function RxChart({ points, drop }: { points: SignalPoint[]; drop?: DropInfo | null }) {
  const hover = useHoverIdx();
  const SERIES = [
    { field: "rx_power_dbm", label: "ONU Rx", line: "text-fiber", dot: "fill-fiber" },
    { field: "olt_rx_power_dbm", label: "OLT Rx", line: "text-ink", dot: "fill-ink" },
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
  // Titik sah terakhir (ONU Rx dulu, fallback OLT Rx) untuk baris "Terakhir".
  const lastRxPoint = [...points].reverse().find((p) => validRx(p.rx_power_dbm) || validRx(p.olt_rx_power_dbm));
  const lastRxValue = lastRxPoint
    ? (validRx(lastRxPoint.rx_power_dbm) ? lastRxPoint.rx_power_dbm : lastRxPoint.olt_rx_power_dbm)
    : null;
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
          Gutter w-10 supaya label 11px ("-32") tidak terpotong di tepi. */}
      <div className="flex h-36 w-10 shrink-0 flex-col justify-between py-1 text-right font-mono-num text-[11px] text-faint">
        {axisTickLabels(ticks).map((label, i) => <span key={i}>{label}</span>)}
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
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="h-36 w-full" role="img"
             aria-label={`Grafik Rx ONU dan OLT, ${nf.format(all.length)} titik, terendah ${comma(dataMin, 1)} dBm`}>
          {ticks.map((t, i) => (
            <line key={i} x1="0" x2="100" y1={y(t)} y2={y(t)} stroke="currentColor"
                  strokeWidth="0.3" className="text-line-strong" vectorEffect="non-scaling-stroke" />
          ))}
          {[-25, -27, -28].map((t) => (
            <line key={t} x1="0" x2="100" y1={y(t)} y2={y(t)} stroke="currentColor"
                  strokeWidth="0.4" strokeDasharray="2 2" className="text-muted" vectorEffect="non-scaling-stroke" />
          ))}
          {drop && drop.t > tStart && drop.t < tEnd && (
            <line x1={((drop.t - tStart) / (tEnd - tStart)) * 100} x2={((drop.t - tStart) / (tEnd - tStart)) * 100}
                  y1="0" y2="100" stroke="currentColor" strokeWidth="0.5" strokeDasharray="3 2"
                  className="text-down" vectorEffect="non-scaling-stroke" />
          )}
          {series.map((s) => {
            // Garis diputus di null (LOS/offline) dan di celah waktu di atas
            // SIGNAL_GAP_MS, seperti grafik trafik — sebelumnya titik null
            // dibuang lalu ujungnya disambung, sehingga LOS tidak terlihat,
            // dan jeda tanpa pengukuran tampil sebagai Rx stabil.
            // Segmen satu titik digambar sebagai lingkaran (polyline 1 titik tak terlihat).
            if (s.values.length === 1) {
              const i = points.findIndex((p) => validRx(p[s.field]));
              return <circle key={s.label} cx={x(i)} cy={y(s.values[0])} r="1.2" className={s.dot} vectorEffect="non-scaling-stroke" />;
            }
            const segments: string[][] = [];
            let current: string[] = [];
            let prevValidT: number | null = null;
            points.forEach((p, i) => {
              if (!validRx(p[s.field])) {
                if (current.length) segments.push(current);
                current = [];
                prevValidT = null;
                return;
              }
              if (prevValidT !== null && Number.isFinite(times[i])
                  && times[i] - prevValidT > SIGNAL_GAP_MS) {
                if (current.length) segments.push(current);
                current = [];
              }
              current.push(`${x(i)},${y(p[s.field] as number)}`);
              if (Number.isFinite(times[i])) prevValidT = times[i];
            });
            if (current.length) segments.push(current);
            return (
              <g key={s.label}>
                {segments.map((seg, si) =>
                  seg.length === 1
                    ? <circle key={si} cx={seg[0].split(",")[0]} cy={seg[0].split(",")[1]} r="1.2" className={s.dot} vectorEffect="non-scaling-stroke" />
                    : <polyline key={si} points={seg.join(" ")} fill="none" stroke="currentColor" strokeWidth="1.2"
                                className={s.line} vectorEffect="non-scaling-stroke" />
                )}
              </g>
            );
          })}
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
        {hi !== null && hoverPoint && (
          <ChartPopup
            xPct={x(hi)}
            title={fmtDateTime(hoverPoint.sampled_at)}
            rows={[
              { dot: "bg-fiber", label: "ONU Rx", value: validRx(hoverPoint.rx_power_dbm) ? `${comma(hoverPoint.rx_power_dbm, 1)} dBm` : "—" },
              { dot: "bg-ink", label: "OLT Rx", value: validRx(hoverPoint.olt_rx_power_dbm) ? `${comma(hoverPoint.olt_rx_power_dbm, 1)} dBm` : "—" },
              ...(hoverPoint.status !== "online"
                ? [{ dot: "bg-down", label: "Status", value: statusLabel(hoverPoint.status) }]
                : []),
            ]}
          />
        )}
        </div>
        <p className="mt-1.5 px-1 font-mono-num text-[11px] text-faint">dBm</p>
        <TimeAxis tStart={tStart} tEnd={tEnd} />
      </div>
    </div>
    {/* Label garis ambang: kolom gutter Y hanya berisi angka tick, jadi labelnya
        ditulis sebagai baris keterangan di bawah grafik (bukan di dalam SVG yang
        non-uniform scale) — tetap text-faint 10px, tanpa tooltip/zoom/library baru. */}
    <p className="px-1 font-mono-num text-[10px] text-faint">Garis putus: −25 {RX_BUCKETS.fair.label} · −27 {RX_BUCKETS.weak.label} · −28 {RX_BUCKETS.critical.label}</p>
    {drop && (
      <p className="px-1 font-mono-num text-[10px] text-down">
        {dropLabel(drop.status)} {dropWhen(drop.since)} · tanpa bacaan sejak itu
      </p>
    )}
    {lastRxPoint && lastRxValue !== null && (
      <p className="px-1 font-mono-num text-[10px] text-faint">Terakhir: {comma(lastRxValue, 1)} dBm · {fmtDateTime(lastRxPoint.sampled_at)}</p>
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

/** Grafik `Traffic history`: dua polyline dari sampel bps yang BENAR-BENAR tersimpan di
 *  DB (sampler worker, ±5 menit sekali). Titik dengan `null` (laju tidak diketahui:
 *  sampel pertama, counter wrap, sampler berhenti) MEMUTUS garis — tidak pernah
 *  digambar sebagai nol.
 *
 *  ponytail: satu SVG polyline seperti RxChart/LiveChart, bukan library chart —
 *  pertanyaan operator ("kapan jenuh / kapan sepi") sudah terjawab garis.
 *  Popup hover per titik ditambah atas permintaan pemilik 2026-12-03. */
/* Ambang celah mengikuti keranjang agregasi server per rentang (24 jam
 * mentah 5 menit, 7 hari 30 menit, 30 hari 2 jam): ambang tetap 15 menit
 * memutus garis rentang panjang di setiap titik. */
const HISTORY_GAP_MS: Record<RangeKey, number> = {
  "24h": 15 * 60 * 1000,
  "7d": 75 * 60 * 1000,
  "30d": 5 * 3600 * 1000,
};

function TrafficHistoryChart({ points, drop, range }: {
  points: TrafficHistoryPoint[]; drop?: DropInfo | null; range: RangeKey;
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
     * sendiri (keadaan yang sama ditangani teks di kartu Graph Data).
     * Keadaan jujurnya teks setinggi area grafik. */
    return (
      <p className="flex h-44 items-center justify-center px-2 text-center text-muted">
        Semua sampel 0 Mbps pada rentang ini.
      </p>
    );
  }
  const top = niceTop(peak);
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * top);
  // Sumbu waktu nyata, seperti RxChart: indeks seragam menyembunyikan celah sampler.
  const times = points.map((p) => Date.parse(p.sampled_at));
  const tStart = Math.min(...times.filter(Number.isFinite));
  const tEnd = Math.max(...times.filter(Number.isFinite));
  const x = (i: number) =>
    !Number.isFinite(times[i]) || tEnd === tStart ? 50 : ((times[i] - tStart) / (tEnd - tStart)) * 100;
  const y = (mbpsValue: number) => 100 - (mbpsValue / top) * 100;
  /** Segmen terpisah per rentetan titik yang lajunya diketahui: jeda sampler = garis
   *  putus. Segmen diputus juga bila selisih waktu antar titik melewati ambang
   *  rentangnya (HISTORY_GAP_MS, 2,5x lebar keranjang server) — menyambung
   *  melintasi celah itu akan mengarang trafik yang tidak pernah diukur.
   *  Titik terisolasi digambar sebagai lingkaran, bukan dibuang. */
  const segments = (pick: (p: TrafficHistoryPoint) => number | null) => {
    const lines: string[] = [];
    const dots: string[] = [];
    let current: string[] = [];
    const flush = () => {
      if (current.length === 1) dots.push(current[0]);
      else if (current.length > 1) lines.push(current.join(" "));
      current = [];
    };
    points.forEach((p, i) => {
      const v = pick(p);
      const gap = i > 0 && Number.isFinite(times[i]) && Number.isFinite(times[i - 1])
        && times[i] - times[i - 1] > HISTORY_GAP_MS[range];
      if (v === null) flush();
      else if (gap) flush();
      if (v !== null) current.push(`${x(i)},${y(v / 1e6)}`);
    });
    flush();
    return { lines, dots };
  };
  // Sampel terakhir yang lajunya diketahui di minimal satu arah.
  const lastTraffic = [...points].reverse().find((p) => p.in_bps !== null || p.out_bps !== null);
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
          Gutter w-10 supaya label 11px tidak terpotong di tepi. */}
      <div className="flex h-36 w-10 shrink-0 flex-col justify-between py-1 text-right font-mono-num text-[11px] text-faint">
        {axisTickLabels([...ticks].reverse()).map((label, i) => <span key={i}>{label}</span>)}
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
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="h-36 w-full" role="img"
             aria-label={`Grafik riwayat trafik, ${nf.format(rated.length)} sampel, puncak ${comma(peak, 2)} Mbps`}>
          {ticks.map((t) => (
            <line key={t} x1="0" x2="100" y1={y(t)} y2={y(t)} stroke="currentColor"
                  strokeWidth="0.3" className="text-line-strong" vectorEffect="non-scaling-stroke" />
          ))}
          {drop && drop.t > tStart && drop.t < tEnd && (
            <line x1={((drop.t - tStart) / (tEnd - tStart)) * 100} x2={((drop.t - tStart) / (tEnd - tStart)) * 100}
                  y1="0" y2="100" stroke="currentColor" strokeWidth="0.5" strokeDasharray="3 2"
                  className="text-down" vectorEffect="non-scaling-stroke" />
          )}
          {segments((p) => p.out_bps).lines.map((pts, i) => (
            <polyline key={`up-${i}`} points={pts} fill="none" stroke="currentColor"
                      strokeWidth="1.2" className="text-ink" vectorEffect="non-scaling-stroke" />
          ))}
          {segments((p) => p.out_bps).dots.map((pt, i) => (
            <circle key={`up-dot-${i}`} cx={pt.split(",")[0]} cy={pt.split(",")[1]} r="1.2"
                    className="fill-ink" vectorEffect="non-scaling-stroke" />
          ))}
          {segments((p) => p.in_bps).lines.map((pts, i) => (
            <polyline key={`down-${i}`} points={pts} fill="none" stroke="currentColor"
                      strokeWidth="1.2" className="text-fiber" vectorEffect="non-scaling-stroke" />
          ))}
          {segments((p) => p.in_bps).dots.map((pt, i) => (
            <circle key={`down-dot-${i}`} cx={pt.split(",")[0]} cy={pt.split(",")[1]} r="1.2"
                    className="fill-fiber" vectorEffect="non-scaling-stroke" />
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
                        className="fill-ink stroke-surface" strokeWidth="0.8" vectorEffect="non-scaling-stroke" />
              )}
            </g>
          )}
        </svg>
        {hover.idx !== null && hoverPoint && (
          <ChartPopup
            xPct={x(hover.idx)}
            title={fmtDateTime(hoverPoint.sampled_at)}
            rows={[
              { dot: "bg-fiber", label: "Download", value: hoverPoint.in_bps !== null ? mbpsId(hoverPoint.in_bps / 1e6) : "—" },
              { dot: "bg-ink", label: "Upload", value: hoverPoint.out_bps !== null ? mbpsId(hoverPoint.out_bps / 1e6) : "—" },
            ]}
          />
        )}
        </div>
        <p className="mt-1.5 px-1 font-mono-num text-[11px] text-faint">Mbps</p>
        <TimeAxis tStart={tStart} tEnd={tEnd} />
      </div>
    </div>
    {lastTraffic && (
      <p className="px-1 font-mono-num text-[10px] text-faint">
        Terakhir: <span className="whitespace-nowrap">Download {lastTraffic.in_bps !== null ? mbpsId(lastTraffic.in_bps / 1e6) : "—"}</span> · <span className="whitespace-nowrap">Upload {lastTraffic.out_bps !== null ? mbpsId(lastTraffic.out_bps / 1e6) : "—"}</span> · <span className="whitespace-nowrap">{fmtDateTime(lastTraffic.sampled_at)}</span>
      </p>
    )}
    {drop && (
      <p className="px-1 font-mono-num text-[10px] text-down">
        {dropLabel(drop.status)} {dropWhen(drop.since)} · trafik kini 0 Mbps, garis putus sejak itu
      </p>
    )}
    </>
  );
}

/** Ringkasan histori trafik: puncak & rata-rata per arah dari sampel yang lajunya diketahui. */
function trafficStats(points: TrafficHistoryPoint[]) {
  const pick = (f: (p: TrafficHistoryPoint) => number | null) =>
    points.map(f).filter((v): v is number => v !== null);
  const down = pick((p) => p.in_bps);
  const up = pick((p) => p.out_bps);
  if (down.length === 0 && up.length === 0) return null;
  const avg = (a: number[]) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : 0);
  return {
    // Jumlah baris sampel yang punya laju di minimal satu arah (bukan max per arah,
    // yang bukan jumlah baris bila satu arah lebih banyak terbaca).
    count: points.filter((p) => p.in_bps !== null || p.out_bps !== null).length,
    downMax: Math.max(0, ...down) / 1e6, downAvg: avg(down) / 1e6,
    upMax: Math.max(0, ...up) / 1e6, upAvg: avg(up) / 1e6,
  };
}

/** Kartu grafik acuan mock (`.graph-item`): kotak berangka 1px, judul tebal kiri + pemilih
 *  rentang kanan, latar permukaan seperti interior grafik. */
function ChartCard(
  { title, toggle, children, legend, id }:
  { title: string; toggle?: React.ReactNode; children: React.ReactNode; legend?: React.ReactNode; id?: string },
) {
  // De-nesting: kartu grafik tanpa border sendiri di dalam section berborder.
  return (
    <div id={id} className="min-w-0 scroll-mt-14 rounded-xl border border-subtle bg-subtle p-4">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-bold text-ink">{title}</h3>
        {toggle}
      </div>
      {children}
      {legend && <div className="mt-3 grid gap-1.5 border-t pt-2.5 text-xs">{legend}</div>}
    </div>
  );
}

function LegendRow({ color, label, value }: { color: string; label: string; value: string }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-0.5">
      <span className="flex items-center gap-2 text-muted">
        <span aria-hidden className={`inline-block size-2 shrink-0 rounded-full ${color}`} />
        {label}
      </span>
      {/* Nilai berpasangan ("maks X · rata-rata Y") dibungkus per pasangan
          supaya di mobile turun baris utuh, tidak terputus di tengah angka. */}
      <span className="font-mono-num font-medium text-ink">
        {value.split(" · ").map((seg, i) => (
          <span key={i}>{i > 0 && " · "}<span className="whitespace-nowrap">{seg}</span></span>
        ))}
      </span>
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
  { range, srange, onRange, onSrange, signal, trafficHistory }:
  {
    range: RangeKey; srange: RangeKey;
    onRange: (v: RangeKey) => void; onSrange: (v: RangeKey) => void;
    signal: UseQueryResult<SignalPoint[]>;
    trafficHistory: UseQueryResult<TrafficHistoryPoint[]>;
  },
) {
  const drop = trailingDrop(signal.data ?? []);
  const stats = rxStats(signal.data ?? [], "rx_power_dbm");
  const oltStats = rxStats(signal.data ?? [], "olt_rx_power_dbm");
  const tStats = trafficStats(trafficHistory.data ?? []);
  return (
      <section id="trafik" className="entrance scroll-mt-14 rounded-xl border border-subtle bg-surface p-5 sm:p-6">
        <SectionHeader icon={<TitleIcon title="Trafik & Riwayat Sinyal" />} title="Trafik & Riwayat Sinyal"
          className="mb-3 border-b border-line pb-2.5" />
        <div className="stagger grid gap-5 lg:grid-cols-2">
          <ChartCard title={`Trafik ${RANGE_TITLE[range]}`}
            toggle={<RangeToggle value={range} onChange={onRange} aria="Rentang riwayat trafik" />}
            legend={
              <>
                {/* Semua sampel 0: baris maks dan rata-rata 0,00 hanya
                    mengulang teks jujur di badan grafik, jadi disembunyikan
                    dan legenda cukup menyebut jumlah sampelnya. */}
                {!(tStats && tStats.downMax === 0 && tStats.upMax === 0) && (
                  <>
                    <LegendRow color="bg-fiber" label={`Download (${RANGE_TITLE[range].replace(" terakhir", "")})`}
                      value={tStats ? `maks ${mbpsId(tStats.downMax)} · rata-rata ${mbpsId(tStats.downAvg)}` : "—"} />
                    <LegendRow color="bg-ink" label={`Upload (${RANGE_TITLE[range].replace(" terakhir", "")})`}
                      value={tStats ? `maks ${mbpsId(tStats.upMax)} · rata-rata ${mbpsId(tStats.upAvg)}` : "—"} />
                  </>
                )}
                <LegendRow color="bg-line-strong" label="Sampel dengan laju terbaca"
                  value={tStats ? nf.format(tStats.count) : "0"} />
                {drop && (
                  <LegendRow color="bg-down" label={`Trafik kini (${dropLabel(drop.status)} ${dropWhen(drop.since)})`}
                    value="0 Mbps" />
                )}
              </>
            }>
            {/* Sampel counter dikumpulkan sampler worker (job `sample_onu_traffic`, 5 menit
                sekali, 2 bulkwalk per OLT) dan disimpan di `onu_traffic_history`. Halaman
                ini hanya menggambar sampel yang ADA — pesan kosong hanya muncul kalau
                sampelnya memang belum terkumpul. */}
            {trafficHistory.isPending ? (
              <ChartSkeleton />
            ) : trafficHistory.isError ? (
              <ErrorState message="Riwayat trafik gagal dimuat." onRetry={() => trafficHistory.refetch()} />
            ) : (
              <TrafficHistoryChart points={trafficHistory.data ?? []} drop={drop} range={range} />
            )}
          </ChartCard>
          <ChartCard title={`Sinyal ${RANGE_TITLE[srange]}`} id="sinyal"
            toggle={<RangeToggle value={srange} onChange={onSrange} aria="Rentang riwayat sinyal" />}
            legend={
              <>
                <LegendRow color="bg-fiber" label="ONU Rx 1490nm"
                  value={stats
                    ? `min ${comma(stats.min, 1)} · rata-rata ${comma(stats.avg, 1)} · maks ${comma(stats.max, 1)}`
                    : "—"} />
                <LegendRow color="bg-ink" label="OLT Rx 1310nm"
                  value={oltStats
                    ? `min ${comma(oltStats.min, 1)} · rata-rata ${comma(oltStats.avg, 1)} · maks ${comma(oltStats.max, 1)}`
                    : "—"} />
              </>
            }>
            {signal.isPending ? (
              <ChartSkeleton />
            ) : signal.isError ? (
              <ErrorState message="Riwayat sinyal gagal dimuat." onRetry={() => signal.refetch()} />
            ) : (
              <RxChart points={signal.data ?? []} drop={drop} />
            )}
          </ChartCard>
        </div>
      </section>  );
}
