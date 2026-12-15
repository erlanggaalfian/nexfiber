/** Panel diagnostik Detail ONU (Tahap 2A): section `Diagnostik` (hasil
 *  diagnostik, running config, panel LIVE) + section `Aksi ONU`.
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx`. `OnuActionsCard` tinggal di
 *  berkas ini karena ia satu kelompok operasi dengan diagnostik (tombol yang
 *  sama-sama membuat job ke device); urutan tampil di halaman tidak berubah
 *  (Aksi tetap section terakhir, setelah Layanan Tambahan). Polling/SSE dan job
 *  tetap seperti semula: komponen ini hanya merender, state job tinggal di halaman.
 */
import { ArrowDown, ArrowUp, Check, Copy, Pause, Play } from "@phosphor-icons/react";
import { useEffect, useRef, useState } from "react";
import type { UseQueryResult } from "@tanstack/react-query";
import { Link } from "react-router";
import { MetaSegments, legendRow, mutedText11, touchH } from "../../crud";
import { Button } from "../../ui/button";
import { insetCardShell } from "../../ui/Card";
import { TonePill } from "../../ui/StatusBadge";
import { ChartDot, ChartLiveRegion, ChartPopup, useChartHover } from "../../chartHover";
import { ModalShell } from "../modals/ModalShell";
import { NoticeBanner, dashSr, fmtMbpsValue, fmtDateTime, kindIs, nf, oltDisplayName, onuStatusIs, pluralUnit } from "../../data";
import { jobStatusIs, jobStatusLabel } from "../../../lib/jobs";
import { copyText } from "../../../lib/clipboard";
import { TitleIcon } from "../icons";
import { SectionHeader } from "../../ui/SectionHeader";
import type { OnuModalState } from "../modals/OnuActionModals";
import { OnuTr069Card } from "./OnuTr069Card";
import type { OnuLog } from "../../../lib/api";
import type { TrafficPoint } from "../../../lib/traffic";
import {
  ChartLegend, YAxis, YAxisSpacer, areaPath, CardHead, downloadChartPng, LastLogPopover, LIVE_POLL_MS,
  mbps, oltInactive, oltInactiveReason, oltUnreachable, onuOnline, Section, segPoints, trafficTickLabels, type ChartSeg,
} from "./shared";
import { blockHeadRow, onuCardShell } from "./shared";
import type { DetailWithVlans } from "./shared";

/** View diagnostik = isi body `POST /api/onus/{sn}/diagnostics` (kontrak backend sibling). */
export type DiagView = "status" | "running" | "software";

export const DIAG_LABEL: Record<DiagView, string> = {
  status: "Get Status",
  running: "View running-config",
  software: "Software info",
};

/** LIVE traffic chart gaya dummy: area terisi 12%, garis 2px, skala puncak
 *  + bantalan 12%, legenda "current/max", sumbu X relatif seconds.
 *  Tidak pernah menggambar nilai karangan — sebelum titik pertama yang
 *  tampil adalah keterangan, bukan garis nol. */
function LiveChart({ points, exportRef, serial }: {
  points: TrafficPoint[];
  exportRef?: { current: { png: () => void } | null };
  serial: string;
}) {
  const hover = useChartHover({
    times: points.map((p) => p.t),
    tStart: points[0]?.t ?? 0,
    tEnd: points[points.length - 1]?.t ?? 0,
    gapMs: 3 * LIVE_POLL_MS,
    resetKey: `live:${serial}`,
    label: "LIVE traffic chart",
  });
  if (points.length < 1) {
    // Setinggi grafik aslinya: svg h-40 (160) + sumbu mt-1 lh
    // warisan 20px (24) + ChartLegend mt-2 dua baris (44) =
    // 228px; 207px lama 21px lebih pendek sehingga isi modal
    // tetap melompat saat sampel pertama tiba (putaran 151).
    return (
      <p className="flex min-h-[228px] items-center justify-center px-2 text-center text-sm text-muted" role="status">
        Taking traffic samples from the OLT every {LIVE_POLL_MS / 1000} {pluralUnit("second", LIVE_POLL_MS / 1000)}.
      </p>
    );
  }
  const peak = Math.max(...points.flatMap((p) => [p.inMbps, p.outMbps]));
  const top = peak > 0 ? peak * 1.12 : 1;
  const gbps = top >= 1000;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * top);
  const yLabels = trafficTickLabels(ticks, gbps);
  // Sumbu X waktu nyata: gap >3x interval poll memutus garis.
  const tStart = points[0].t;
  const tEnd = points[points.length - 1].t;
  /* Satu titik adalah sampel "now": tepi kanan sumbu, bukan
     tengah 50% yang terbaca bukan kini (putaran 253). */
  const x = (i: number) =>
    tEnd === tStart ? 100 : ((points[i].t - tStart) / (tEnd - tStart)) * 100;
  const y = (v: number) => 100 - (v / top) * 100;
  const segmentsOf = (pick: (p: TrafficPoint) => number): ChartSeg[] => {
    const segs: ChartSeg[] = [];
    let current: ChartSeg = [];
    points.forEach((p, i) => {
      if (i > 0 && points[i].t - points[i - 1].t > 3 * LIVE_POLL_MS) {
        if (current.length) segs.push(current);
        current = [];
      }
      current.push({ x: x(i), y: y(pick(p)) });
    });
    if (current.length) segs.push(current);
    return segs;
  };
  const SERIES = [
    { key: "down", pick: (p: TrafficPoint) => p.inMbps, line: "text-fiber", dot: "fill-fiber", swatch: "bg-fiber", colorVar: "--fiber", label: "Download" },
    { key: "up", pick: (p: TrafficPoint) => p.outMbps, line: "text-chart-up", dot: "fill-chart-up", swatch: "bg-chart-up", colorVar: "--chart-up", label: "Upload" },
  ] as const;
  const legendItems = SERIES.map((s) => {
    const last = points[points.length - 1];
    const mx = Math.max(...points.map(s.pick));
    const nowText = `now ${fmtMbpsValue(s.pick(last))} Mbps`;
    const peakText = `highest ${fmtMbpsValue(mx)} Mbps`;
    const now = <>now <span className="font-mono-num">{fmtMbpsValue(s.pick(last))}</span> Mbps</>;
    const peak = <>highest <span className="font-mono-num">{fmtMbpsValue(mx)}</span> Mbps</>;
    return { swatch: s.swatch, colorVar: s.colorVar, name: s.label, now, peak, text: `${s.label} · ${nowText} · ${peakText}` };
  });
  /* Ringkasan pembaca layar pola Graph Data dan grafik history:
     rentang waktu nyata, maks tiap seri, celah poll disebut jujur. */
  const liveBreaks = SERIES.reduce((n, s) => n + Math.max(0, segmentsOf(s.pick).length - 1), 0);
  const liveChartLabel = `LIVE traffic chart, ${fmtDateTime(new Date(tStart).toISOString())} to ${fmtDateTime(new Date(tEnd).toISOString())}, Download max ${fmtMbpsValue(Math.max(...points.map((p) => p.inMbps)))} Mbps, Upload max ${fmtMbpsValue(Math.max(...points.map((p) => p.outMbps)))} Mbps, ${nf.format(points.length)} sample${points.length === 1 ? "" : "s"}, ${liveBreaks > 0 ? `line broken ${nf.format(liveBreaks)} time${liveBreaks === 1 ? "" : "s"} due to sample gaps` : "without sample gaps"}`;
  const totalSec = Math.max(0, Math.round((tEnd - tStart) / 1000));
  // Rentang sangat pendek (baru 1-2 sampel) membuat label mentah berulang
  // ("-0 sec" tiga kali). Buang label yang sama dengan label sesudahnya dan
  // jangan tampilkan "-0 sec": sumbu cukup menunjukkan "now".
  const xLabels = [0, 1, 2, 3]
    .map((i) => {
      const secs = Math.round(totalSec * (1 - i / 3));
      return {
        x: (i / 3) * 100,
        /* Rentang melewati dua menit naik ke menit (putaran
           253): "-600 sec" terbaca lambat seperti durasi
           sesi di atasnya. */
        label: i === 3 ? "now" : secs >= 120 ? `-${Math.round(secs / 60)} min` : `-${secs} sec`,
      };
    })
    .filter((l, i, arr) => l.label !== "-0 sec" && arr.findIndex((o) => o.label === l.label) === i);
  if (exportRef) {
    exportRef.current = {
      png: () => downloadChartPng(`traffic-live-${serial}.png`, {
        title: "Realtime traffic",
        unit: gbps ? "Gbps" : "Mbps",
        yTicks: ticks.map((t, i) => ({ y: y(t), label: yLabels[i] })),
        xLabels,
        series: SERIES.map((s) => ({ colorVar: s.colorVar, segments: segmentsOf(s.pick) })),
        legend: legendItems.map((l) => ({ colorVar: l.colorVar, text: l.text })),
      }),
    };
  }
  const hoverPoint = hover.idx !== null ? points[hover.idx] : null;
  const hoverRows = hoverPoint ? [
    { dot: "bg-fiber", label: "Download", value: mbps(hoverPoint.inMbps) },
    { dot: "bg-chart-up", label: "Upload", value: mbps(hoverPoint.outMbps) },
  ] : [];
  return (
    <>
    <div className="flex gap-2.5">
      {/* Label sumbu Y di luar SVG: SVG-nya non-uniform scale, teks di dalamnya ikut melar.
          Satuan di atas tick seperti dummy. */}
      <YAxis unit={gbps ? "Gbps" : "Mbps"} labels={[...yLabels].reverse()} heightClass="h-40" padded />
      <div className="flex h-40 min-w-0 grow flex-col rounded-lg bg-surface p-1">
        <YAxisSpacer unit={gbps ? "Gbps" : "Mbps"} />
        <div {...hover.containerProps} className="relative min-h-0 flex-1 touch-pan-y outline-none focus-visible:ring-2 focus-visible:ring-fiber/50 rounded-md">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="h-full w-full" role="img"
             aria-label={liveChartLabel}>
          {ticks.map((t) => (
            <line key={t} x1="0" x2="100" y1={y(t)} y2={y(t)} stroke="currentColor"
                  strokeWidth="0.3" className="text-line-strong" vectorEffect="non-scaling-stroke" />
          ))}
          {SERIES.map((s) => (
            <g key={s.key}>
              {segmentsOf(s.pick).filter((seg) => seg.length > 1).map((seg, si) => (
                <g key={si}>
                  <path d={areaPath(seg)} className={s.dot} opacity="0.12" />
                  <polyline points={segPoints(seg)} fill="none" stroke="currentColor" strokeWidth="2"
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
            <ChartDot xPct={x(hover.idx)} yPct={y(hoverPoint.inMbps)} className="bg-fiber" ring />
            <ChartDot xPct={x(hover.idx)} yPct={y(hoverPoint.outMbps)} className="bg-chart-up" ring />
            <ChartPopup
              xPct={x(hover.idx)}
              title={fmtDateTime(new Date(hoverPoint.t).toISOString())}
              rows={hoverRows}
            />
            <ChartLiveRegion text={`${fmtDateTime(new Date(hoverPoint.t).toISOString())}, ${hoverRows.map((r) => `${r.label} ${r.value}`).join(", ")}`} />
          </>
        )}
        </div>
        <p className={`relative mt-1 h-5 px-1 ${mutedText11}`} aria-hidden>
          {xLabels.map((l, i) => (
            <span key={i} className={`absolute whitespace-nowrap ${i === 0 ? "" : i === xLabels.length - 1 ? "-translate-x-full" : "-translate-x-1/2"}`} style={{ left: `${l.x}%` }}>
              {l.label === "now" ? "now" : <>-<span className="font-mono-num">{l.label.replace(/^-(\d+) (?:dtk|sec|min)$/, "$1")}</span> {l.label.endsWith("min") ? "min" : "sec"}</>}
            </span>
          ))}
        </p>
      </div>
    </div>
    <ChartLegend items={legendItems} />
    </>
  );
}

/** Popup output CLI satu bingkai untuk Get Status, View running-config, dan
 *  SW info: terminal hitam netral, bar perintah mono dari `raw_command` hasil
 *  job (perintah nyata yang dijalankan backend), tombol Copy menyalin teks
 *  output. Selama job running isi terminal adalah status pembacaan. */
function CliModal(
  { view, jobId, status, secs, running, text, output, command, queueMsg, msg, onClose }:
  {
    view: DiagView; jobId: number | null; status: string | null; secs: number;
    running: boolean; text: string; output: string; command: string;
    queueMsg: string; msg: string; onClose: () => void;
  },
) {
  const [copied, setCopied] = useState(false);
  const [copyFailed, setCopyFailed] = useState(false);
  /* Copy terhalang berpenjelasan seperti tombol terhalang lain:
     bentuk lama disabled + title tidak pernah tampil di sentuh,
     jadi ketukan pada Copy selagi job running tidak memberi
     umpan balik apa pun (putaran 131). */
  const [noOutputNote, setNoOutputNote] = useState(false);
  const copy = () => {
    if (!output) { setNoOutputNote(true); return; }
    setNoOutputNote(false);
    void copyText(output).then((ok) => {
      if (ok) {
        setCopied(true);
        setCopyFailed(false);
        setTimeout(() => setCopied(false), 2000);
      } else {
        setCopyFailed(true);
      }
    });
  };
  return (
    <ModalShell title={DIAG_LABEL[view]} wide onClose={onClose} closeLabel="Close"
                subtitle={jobId !== null ? (
                  <MetaSegments segments={[
                    <span key="j" className="whitespace-nowrap">Job <span className="font-mono-num">#{jobId}</span></span>,
                    ...(status ? [<span key="s" className="whitespace-nowrap">{jobStatusLabel(status)}</span>] : []),
                    ...(running ? [<span key="t" className="whitespace-nowrap"><span className="font-mono-num">{secs}</span> {pluralUnit("second", secs)}</span>] : []),
                  ]} />
                ) : undefined}>
      <p className="mb-4 text-xs text-muted">
        {view === "running"
          ? "Read job to the OLT; managers only and recorded in the log."
          : "Read job to the OLT; results are read directly from the device."}
      </p>
      {/* Pesan yang sama dengan kartu Status memakai banner warn
          yang sama: dua gaya untuk pesan yang sama membuat popup
          terbaca permukaan lain (putaran 115). */}
      {msg && <NoticeBanner tone="warn" role="status" className="mb-4">{msg}</NoticeBanner>}
      {queueMsg && <NoticeBanner tone="warn" role="status" className="mb-4">{queueMsg}</NoticeBanner>}
      <div className="overflow-hidden rounded-lg bg-[#101010]">
        {/* px-4 setoken bantalan pre output di bawahnya (p-4):
            px-3 lama membuat teks perintah dan catatan terminal
            mulai 4px lebih kiri dari baris outputnya, tepi kiri
            terminal tidak segaris (putaran 221). */}
        <div className="flex items-center gap-3 border-b border-[#2a2a2a] px-4 py-2">
          {/* Perintah membungkus dua baris supaya utuh terbaca di sentuh,
              bukan terpotong titik-titik dengan tooltip title saja. */}
          <span className="min-w-0 grow font-mono-num text-xs break-words text-[#a3a3a3]">
            {command || (running ? "Waiting for the job command…" : "No command recorded yet")}
          </span>
          <button type="button" onClick={copy}
                  aria-label={!output ? (running ? "Copy: no output to copy yet" : "Copy: no output to copy") : undefined}
                  className={`inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-[#262626] active:scale-[0.98] lg:min-h-10 ${!output ? "border-[#333333] text-[#a3a3a3]" : "border-[#404040] text-[#e5e5e5]"}`}>
            {/* Ikon 14 setoken pasangan Copy/Copied Users dan
                VPN: 13 lama satu-satunya ikon salin di luar
                keluarga 14. */}
            {copied ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
            {copied ? "Copied" : "Copy"}
          </button>
          {/* Berhasil salin terumumkan: teks tombol yang berganti
              tidak diumumkan pembaca layar dengan sendirinya. */}
          <span className="sr-only" role="status">{copied ? "Output copied" : ""}</span>
        </div>
        {copyFailed && (
          <p className="border-b border-[#2a2a2a] px-4 py-2 text-xs text-[#fca5a5]" role="alert">
            Automatic copy failed in this browser. Select the output text below and copy it manually.
          </p>
        )}
        {noOutputNote && !output && (
          <p className="border-b border-[#2a2a2a] px-4 py-2 text-xs text-[#a3a3a3]" role="status">
            {/* Sesudah job selesai tanpa output, "wait for the
                read job" mengaku penantian yang sudah berakhir
                (putaran 287). */}
            {running ? "No output to copy yet. Wait for the read job to finish." : "No output to copy: the read finished without output."}
          </p>
        )}
        {/* Baris CLI panjang (Description) membungkus turun pada batas kata,
            bukan terpotong di tepi kanan terminal dan bukan diputus di
            tengah token; kolom sejajar yang muat tidak berubah. */}
        {/* tabIndex + aria-label dan overscroll-x-contain setoken
            blok pre lain (Jejak CLI, skrip VPN, dialog Logs):
            output terminal yang bergulir ini terjangkau keyboard,
            geser mendatar mentok tidak merambat, dan badan modal
            tetap tertahan aturan sentral CSS (contain penuh
            menahan gulir tegak, keluhan pemilik 2026-12-09). */}
        <pre tabIndex={0} role="region" aria-label="Output terminal" className="max-h-[50vh] overflow-auto overscroll-x-contain p-4 font-mono-num text-xs leading-relaxed whitespace-pre-wrap break-words text-[#f5f5f5]">
          {text}
        </pre>
      </div>
    </ModalShell>
  );
}

/** Satu baris ringkasan arah (naik/turun) di bawah grafik LIVE, mengikuti acuan:
 *  Speed / Max / Pps / Avg size. `Pps` dan `Avg size` butuh counter PAKET yang BELUM ADA di
 *  kontrak backend (`OnuTrafficSample` hanya mengirim octet) — jadi keduanya "—", bukan angka
 *  hasil pembagian yang tidak punya sumber. */
function LiveRow(
  { dir, label, color, speed, max }:
  { dir: "up" | "down"; label: string; color: string; speed: number | null; max: number | null },
) {
  const Arrow = dir === "up" ? ArrowUp : ArrowDown;
  /* Kata dan satuan sans, angka mono: wadah mono lama memono-kan
     label arah, Maks, dan satuan Mbps (putaran 163). */
  const speedNode = (v: number) => {
    const [n, u] = mbps(v).split(" ");
    return <><span className="font-mono-num">{n}</span> {u}</>;
  };
  const cell = (k: string, v: React.ReactNode) => (
    <span className="flex items-baseline gap-1">
      <span className="text-muted">{k}</span>
      <span className="text-ink">{v}</span>
    </span>
  );
  return (
    <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1.5 border-b py-1.5 text-xs last:border-0">
      {/* gap-1.5 setoken klaster ikon-label (buttonClass,
          tombol Copy terminal di berkas ini, legenda grafik):
          gap-1 lama menempelkan panah arah ke labelnya 2px
          lebih rapat dari keluarga ikon-label (putaran 223). */}
      <span className={`${legendRow} font-semibold ${color}`}>
        <Arrow size={12} aria-hidden />
        {label}
      </span>
      {/* Strip LIVE bersalinan sr-only (putaran 211): speed
          dan maks kosong berarti sampel pertama belum tiba,
          Pps dan ukuran rata-rata memang not available dari
          kontrak counter octet; strip polos ketiganya terbaca
          sama padahal sebabnya beda. */}
      <span className={speed === null ? "font-semibold text-muted" : `font-semibold ${color}`}>{speed === null ? dashSr("no samples yet") : speedNode(speed)}</span>
      {cell("Max", max === null ? dashSr("no samples yet") : speedNode(max))}
      {cell("Pps", dashSr("not available"))}
      {cell("Average size", dashSr("not available"))}
    </div>
  );
}

export function OnuDiagnosticsPanel(
  { d, live, onToggleLive, livePaused, onTogglePause, diagView, diagRunView, diagJobId, diagStatus, diagSecs,
    diagMsg, diagQueueMsg, diagRunning, diagText, diagOutput, diagCommand, diagFailed, isManager, onRunDiag,
    tr069Open, onToggleTr069, tr069JobId,
    trafficPoints, trafficError, latest, liveMax }:
  {
    d: DetailWithVlans;
    live: boolean; onToggleLive: () => void;
    livePaused: boolean; onTogglePause: () => void;
    diagView: DiagView | null; diagRunView: DiagView | null; diagJobId: number | null;
    diagStatus: string | null; diagSecs: number; diagMsg: string; diagQueueMsg: string;
    diagRunning: boolean; diagText: string; diagOutput: string; diagCommand: string; diagFailed: boolean;
    isManager: boolean; onRunDiag: (view: DiagView) => void;
    tr069Open: boolean; onToggleTr069: () => void; tr069JobId?: number | null;
    trafficPoints: TrafficPoint[]; trafficError: string | null;
    latest: TrafficPoint | null; liveMax: { out: number; in: number } | null;
  },
) {
  const [cliOpen, setCliOpen] = useState(false);
  // Catatan sebab tombol terhalang (Firmware, TR-069, ekspor LIVE):
  // klik memunculkan kalimat sebabnya, bukan mati ber-title.
  const [fwNote, setFwNote] = useState(false);
  const [tr069Note, setTr069Note] = useState<string | null>(null);
  const [liveExportNote, setLiveExportNote] = useState(false);
  // Keadaan device menentukan tombol mana yang jujur (prototipe putaran
  // 15): LIVE hanya untuk ONU online; job baca menolak saat OLT tidak
  // terjangkau karena tidak ada device yang menjawab.
  const online = onuOnline(d);
  const oltDown = oltUnreachable(d);
  /* OLT nonaktif menolak job diagnostik dan baca LIVE 409
     (putaran 282), sama seperti OLT tak terjangkau tetapi
     sebabnya dinyatakan apa adanya. */
  const oltOff = oltInactive(d);
  const diagBlocked = oltDown || oltOff;
  const diagCause = oltOff ? "OLT inactive" : "OLT unreachable";
  // Frasa sebab untuk kalimat LIVE: ditulis utuh per status supaya
  // singkatan (LOS, PowerDown) tidak rusak oleh toLowerCase menyeluruh.
  const liveCause = onuStatusIs(d.status, "los")
    ? "cable/fiber cut (LOS)"
    : onuStatusIs(d.status, "dying_gasp")
      ? "customer power outage (Dying Gasp)"
      : onuStatusIs(d.status, "power_off")
        ? "customer power outage (PowerDown)"
        : onuStatusIs(d.status, "unknown")
          ? "its status is unknown"
          : "not responding";
  const liveNote = oltOff
    ? "LIVE is not available yet: OLT inactive."
    : oltDown
      ? "LIVE is not available yet: OLT unreachable."
    : !online
      ? `LIVE is not available yet: ONU ${liveCause}${d.last_down_at ? ` since ${fmtDateTime(d.last_down_at)}` : ""}.`
      : null;
  const run = (view: DiagView) => { setCliOpen(true); onRunDiag(view); };
  const cliView = diagRunView ?? diagView;
  // Counters waktu running popup LIVE (seconds aktif, berhenti saat jeda).
  const [liveSecs, setLiveSecs] = useState(0);
  useEffect(() => { if (live) setLiveSecs(0); }, [live]);
  useEffect(() => {
    if (!live || livePaused) return;
    const id = setInterval(() => setLiveSecs((v) => v + 1), 1000);
    return () => clearInterval(id);
  }, [live, livePaused]);
  const rxTile = (label: string, value: string) => {
    /* Satuan dipisah dari angka metrik: "1.234,56 Mbps" utuh
       28px meluber dari ubin setengah lebar mobile; satuan
       sans 12px redup seperti RxBox (putaran 163). */
    const [num, unit] = value === "—" ? [value, undefined] : value.split(" ");
    return (
      <div className={`min-w-0 ${insetCardShell}`}>
        <p className="text-xs font-medium text-muted">{label}</p>
        <p className={`mt-1 flex items-baseline gap-1 whitespace-nowrap font-mono-num text-metric font-bold ${value === "—" ? "text-muted" : "text-ink"}`}>
          {/* Strip ubin LIVE = sampel pertama belum tiba
              (putaran 211), bukan nol; lewat dashSr bersama
              (putaran 217). */}
          {value === "—" ? dashSr("no samples yet") : <>{num}{unit && <span className="font-sans text-xs font-medium text-muted">{unit}</span>}</>}
        </p>
      </div>
    );
  };
  const liveExport = useRef<{ png: () => void } | null>(null);
  const exportCsv = () => {
    // CSV dari titik nyata sesi LIVE: laju traffic per sampel.
    // Pemisah koma dan desimal titik, sama seperti ekspor CSV backend
    // (csv.writer): satu format mesin untuk semua berkas CSV aplikasi.
    const rows = trafficPoints.map((p) => [
      new Date(p.t).toISOString(),
      p.inMbps.toFixed(3), p.outMbps.toFixed(3),
    ].join(","));
    const blob = new Blob([["time,download_mbps,upload_mbps", ...rows].join("\n")],
      { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "onu-live.csv";
    a.click();
    URL.revokeObjectURL(url);
  };
  return (
      <section id="diagnostik" className={`entrance scroll-mt-14 ${onuCardShell}`}>
        {/* Kepala setoken Block lain (SectionHeader bertile +
            subjudul sebaris): ikon inline tanpa tile lama membuat
            kartu ini satu-satunya blok berjudul tanpa tile di
            Detail ONU (putaran 163). */}
        {/* Celah bungkus gap-x-2.5 gap-y-3 setoken kepala Block
            putaran 195 dan cermin skeletonnya (putaran 201):
            gap-y-2 lama menempelkan subjudul baris penuh mobile
            4px lebih rapat ke baris judul daripada blok lain. */}
        <div className={blockHeadRow}>
          <SectionHeader icon={<TitleIcon title="Status" />} title="Status" />
          <span className="text-xs text-muted max-sm:order-3 max-sm:basis-full max-sm:pl-[34px]">Realtime read and monitoring operations</span>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {/* Celah bungkus kelompok tombol gap-y-2 setoken wadah
              gap-2 di atasnya: gap-1.5 dua sumbu lama membuat
              baris tombol kedua di lebar sm-lg 2px lebih rapat
              dari celah antarkelompoknya (putaran 187); grid
              mobile max-sm:gap-2 tidak berubah. */}
          {/* Mobile: grid dua kolom selebar kartu supaya tombol seragam dan
              tidak ada tombol sendirian membungkus dengan ruang kosong di
              sampingnya; desktop tetap sebaris membungkus. */}
          <div className="flex flex-wrap items-center gap-x-1.5 gap-y-2 max-sm:grid max-sm:w-full max-sm:grid-cols-2 max-sm:gap-2">
            {/* Tombol yang sedang membaca memakai pola busy bersama
                (spinner + aria-busy), bukan hanya label berelipsis
                dengan gaya nonaktif (putaran 71). */}
            {/* Sebab tombol baca mati masuk nama aksesibel dan
                banner OLT tak terjangkau terhubung (putaran 205):
                sebab oltDown sebelumnya hanya title pada tombol
                nonaktif, dan tombol bukan sasaran saat diagnostik
                lain running mati tanpa sebab (kelas F204-1). */}
            <Button className={`${touchH} max-sm:w-full`} size="sm" variant="fiber"
                    onClick={() => run("status")} disabled={diagRunning || diagBlocked}
                    busy={diagRunning && diagRunView === "status"}
                    aria-label={diagBlocked ? `${DIAG_LABEL.status}: ${diagCause}, the read job cannot run` : diagRunning && diagRunView !== "status" ? `${DIAG_LABEL.status}: waiting for another diagnostic to finish` : undefined}
                    aria-describedby={diagBlocked ? "onu-diag-oltdown" : undefined}
                    title={diagBlocked ? `${diagCause}, the read job cannot run` : undefined}>
              {DIAG_LABEL.status}{diagRunning && diagRunView === "status" ? "…" : ""}
            </Button>
            {/* Running-config utuh memuat nilai konfigurasi sensitif: tombolnya hanya dirender
                untuk admin/superadmin, dan backend tetap menolak role lain (403). */}
            {isManager && (
              <Button className={`${touchH} max-sm:w-full`} size="sm" variant="secondary"
                      onClick={() => run("running")} disabled={diagRunning || diagBlocked}
                      busy={diagRunning && diagRunView === "running"}
                      aria-label={diagBlocked ? `${DIAG_LABEL.running}: ${diagCause}, the read job cannot run` : diagRunning && diagRunView !== "running" ? `${DIAG_LABEL.running}: waiting for another diagnostic to finish` : undefined}
                      aria-describedby={diagBlocked ? "onu-diag-oltdown" : undefined}
                      title={diagBlocked ? `${diagCause}, the read job cannot run` : undefined}>
                {DIAG_LABEL.running}{diagRunning && diagRunView === "running" ? "…" : ""}
              </Button>
            )}
            <Button className={`${touchH} max-sm:w-full ${isManager ? "max-sm:col-span-2" : ""}`} size="sm" variant="secondary"
                    onClick={() => run("software")} disabled={diagRunning || diagBlocked}
                    busy={diagRunning && diagRunView === "software"}
                    aria-label={diagBlocked ? `${DIAG_LABEL.software}: ${diagCause}, the read job cannot run` : diagRunning && diagRunView !== "software" ? `${DIAG_LABEL.software}: waiting for another diagnostic to finish` : undefined}
                    aria-describedby={diagBlocked ? "onu-diag-oltdown" : undefined}
                    title={diagBlocked ? `${diagCause}, the read job cannot run` : undefined}>
              {DIAG_LABEL.software}{diagRunning && diagRunView === "software" ? "…" : ""}
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-x-1.5 gap-y-2 max-sm:grid max-sm:w-full max-sm:grid-cols-2 max-sm:gap-2 sm:border-l sm:border-line sm:pl-2.5">
            {/* Firmware belum didukung backend: dirender MATI dengan alasan
                jelas. TR-069 sudah nyata (GenieACS, 2026-12-04): tombolnya
                melompat ke panel TR-069 di halaman ini, khusus manajer
                karena panelnya hanya dirender untuk manajer. */}
            <Button className={`${touchH} max-sm:w-full`} size="sm" variant="secondary" blocked
                    aria-label="Firmware: not supported by the Nexfiber backend yet"
                    onClick={() => setFwNote(true)}>
              Firmware
            </Button>
            {/* Tombol TR-069 hanya membuka panel bila Profil TR-069 ONU
                ini memakai TR-069 dari aplikasi (config_method tr069);
                ONU OMCI memasang profil dulu lewat baris Profil TR-069.
                Saat terhalang kliknya menampilkan sebabnya sebagai
                catatan terlihat, bukan mati ber-title (probe putaran
                67: klik skrip ke tombol nonaktif ini timeout). */}
            {/* Keadaan aktif brandSoft, bukan solid kedua
                bersaing dengan Get Status fiber di baris yang
                sama (putaran 253). */}
            <Button className={`${touchH} max-sm:w-full`} size="sm" variant={tr069Open ? "brandSoft" : "secondary"}
                    blocked={!isManager || !kindIs(d.config_method, "tr069")}
                    aria-pressed={tr069Open}
                    aria-label={!isManager
                      ? "TR-069: the TR-069 panel is for managers only"
                      : !kindIs(d.config_method, "tr069")
                        ? "TR-069: the TR-069 profile is not using TR-069 from the app yet; install one via the TR-069 Profile row"
                        : undefined}
                    title={isManager && kindIs(d.config_method, "tr069") ? (tr069Open ? "Close the TR-069 panel" : "Open the TR-069 panel") : undefined}
                    onClick={() => {
                      if (!isManager) { setTr069Note("The TR-069 panel is for managers only."); return; }
                      if (!kindIs(d.config_method, "tr069")) {
                        setTr069Note("The TR-069 profile is not using TR-069 from the app yet. Install a profile via the TR-069 Profile row, then this panel becomes active.");
                        return;
                      }
                      setTr069Note(null);
                      onToggleTr069();
                    }}>
              TR-069
            </Button>
          </div>
          <div className="ml-auto flex flex-wrap items-center gap-x-1.5 gap-y-2 max-sm:w-full">
            {/* Kegagalan job tetap bisa dibuka lagi sesudah
                modal ditutup (putaran 253): gerbang diagOutput
                saja menghilangkan teks kegagalannya. Sukses
                beroutput kosong ikut dibuka lagi (putaran 287):
                tanpa itu hasil akhirnya tidak punya jalan
                tampil sesudah popup ditutup. */}
            {diagView && (diagOutput || diagFailed || jobStatusIs(diagStatus, "success")) && !cliOpen && (
              <Button className={touchH} size="sm" variant="quiet"
                      onClick={() => setCliOpen(true)}>
                {diagFailed ? "View failure" : "View output"}
              </Button>
            )}
            {/* LIVE netral seperti tombol sekunder lain; titik hijau menjadi
                penanda ketersediaan, tint hijau lembut hanya saat aktif.
                Isi hijau penuh sebelumnya mendominasi kartu dan tidak berubah
                antara keadaan siap dan aktif. */}
            <Button className="min-h-11 min-w-[110px] max-sm:w-full lg:min-h-[42px]" size="sm" variant="secondary"
                    aria-pressed={live} onClick={onToggleLive} disabled={diagBlocked || !online}
                    aria-label={liveNote ? `LIVE: ${liveNote}` : undefined}
                    aria-describedby={diagBlocked ? "onu-diag-oltdown" : liveNote ? "onu-live-note" : undefined}
                    title={liveNote ?? undefined}
                    style={live ? { backgroundColor: "color-mix(in srgb, var(--color-up) 18%, var(--bg-surface))", borderColor: "var(--color-up)" } : undefined}>
              <span aria-hidden className={`size-2 shrink-0 rounded-full ${online ? "bg-up" : "bg-idle"}`} />
              LIVE
            </Button>
          </div>
        </div>
        <p className="mt-2.5 text-xs text-muted">
          {/* Bertumpuk di bawah sm: tiga frasa panjang ini pasti
              membungkus di mobile dan frasa running-config
              terbelah di tengah ("khusus pengelola / dan
              tercatat"); bertumpuk tiap frasa utuh sebaris tanpa
              pemisah (putaran 153). */}
          <MetaSegments stackBelowSm segments={[
            "OLT read job",
            "running-config is managers-only and recorded",
            <span key="live" className="whitespace-nowrap">LIVE checks traffic every <span className="font-mono-num">{LIVE_POLL_MS / 1000}</span> {pluralUnit("second", LIVE_POLL_MS / 1000)}</span>,
          ]} />
        </p>
        {/* Panel TR-069 tinggal di bagian Status ini dan hanya tampil
            sesudah tombol TR-069 diklik (perintah pemilik 2026-12-04). */}
        {tr069Open && isManager && <OnuTr069Card d={d} embedded watchJobId={tr069JobId} />}
        {/* Keadaan menetap yang menjelaskan tombol terhalang memakai
            banner netral seperti nota Daftar ONU tak terjangkau:
            teks muted lepas lama terbaca catatan kaki padahal
            seluruh aksi baca bagian ini mati (putaran 115). Nota
            klik sesaat di bawahnya tetap teks muted pola catatan
            terhalang. */}
        {diagBlocked && (
          <NoticeBanner tone="neutral" role="status" id="onu-diag-oltdown" className="mt-4">
            {oltOff
              ? <>OLT {oltDisplayName(d.olt_name, d.olt_host)} is inactive; read jobs and LIVE cannot run until the OLT is enabled again.{" "}</>
              : <>OLT {oltDisplayName(d.olt_name, d.olt_host)} unreachable; read jobs and LIVE cannot run yet.{" "}</>}
            {/* Area klik diperluas pola tautan DRow (-my-2.5 py-2.5)
                seperti tautan banner Detail ONU: tautan inline polos
                terlalu kecil untuk sentuh (probe putaran 93). */}
            <Link className="-my-2.5 inline-flex min-h-11 items-center py-2.5 font-medium text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] lg:min-h-10" to={`/olt/${d.olt_id}`}>{oltOff ? "Open OLT details" : "Open OLT details to sync"}</Link>
          </NoticeBanner>
        )}
        {/* Nota klik terhalang sebobot banner diagnostik di
            bawahnya: teks muted polos lama bobot ketiga dalam
            satu panel untuk kejadian sekeluarga (putaran 125). */}
        {!diagBlocked && liveNote && <NoticeBanner tone="warn" role="status" id="onu-live-note" className="mt-4">{liveNote}</NoticeBanner>}
        {fwNote && <NoticeBanner tone="warn" role="status" className="mt-4">Firmware is not supported by the Nexfiber backend yet.</NoticeBanner>}
        {tr069Note && <NoticeBanner tone="warn" role="status" className="mt-4">{tr069Note}</NoticeBanner>}
        {/* Hasil aksi diagnostik memakai banner warn keluarga
            StaleBanner: teks warn lepas lama satu-satunya hasil
            aksi di kartu ini tanpa bingkai (putaran 115). */}
        {diagMsg && (
          <NoticeBanner tone="warn" role="status" className="mt-4">{diagMsg}</NoticeBanner>
        )}
        {/* Alasan queue dari backend (mis. sesi CLI OLT sedang dipakai): tampil
            hanya saat job masih pending, supaya penantian ada penjelasannya. */}
        {diagQueueMsg && (
          <NoticeBanner tone="warn" role="status" className="mt-4">{diagQueueMsg}</NoticeBanner>
        )}
        {cliOpen && cliView && (
          <CliModal view={cliView} jobId={diagJobId} status={diagStatus} secs={diagSecs}
                    running={diagRunning} text={diagText} output={diagOutput} command={diagCommand}
                    queueMsg={diagQueueMsg} msg={diagMsg} onClose={() => setCliOpen(false)} />
        )}
        {/* Popup pantau realtime HANYA saat LIVE aktif: traffic nyata saja
            (keputusan pemilik 2026-12-03), grafik bergerak, jeda/lanjut,
            ekspor CSV. Menutup popup menghentikan LIVE (polling berhenti). */}
        {live && (
          <ModalShell title="LIVE · Realtime monitoring" wide onClose={onToggleLive} closeLabel="Close">
            <CardHead title="Realtime summary"
                      note={(
                        <MetaSegments segments={[
                          <span key="n" className="whitespace-nowrap"><span className="font-mono-num">{trafficPoints.length}</span> {pluralUnit("traffic sample", trafficPoints.length)}</span>,
                          <span key="i" className="whitespace-nowrap">every <span className="font-mono-num">{LIVE_POLL_MS / 1000}</span> {pluralUnit("second", LIVE_POLL_MS / 1000)}</span>,
                        ]} />
                      )} />
            <div className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-3">
              {/* Pill status bersama TonePill: hijau hanya saat
                  benar-benar realtime, jeda tampil netral supaya
                  titik hijau tidak mengklaim aliran yang sedang
                  berhenti. Salinan tangan rounded-sm semibold lama
                  menyimpang dari kapsul status bersama
                  (putaran 113). */}
              <TonePill tone={livePaused ? "idle" : "up"}>{livePaused ? "Paused" : "Realtime"}</TonePill>
              {/* Durasi menit dipisah seperti JobLoading: "150 seconds"
                  terbaca lambat pada sesi pantau panjang. */}
              <span className="text-xs text-muted">
                running {liveSecs < 60
                  ? <><span className="font-mono-num">{liveSecs}</span> {pluralUnit("second", liveSecs)}</>
                  : <><span className="font-mono-num">{Math.floor(liveSecs / 60)}</span> {pluralUnit("minute", Math.floor(liveSecs / 60))} <span className="font-mono-num">{liveSecs % 60}</span> {pluralUnit("second", liveSecs % 60)}</>}
              </span>
              <span className="ml-auto flex gap-1.5">
                <Button size="sm" variant="secondary" className={touchH} aria-pressed={livePaused} onClick={onTogglePause}>
                  {/* Ikon 14 setoken ikon Button sm lain
                      (ArrowsOut kartu grafik): 13 lama
                      satu-satunya ikon Button sm di luar
                      keluarga 14. */}
                  {livePaused ? <Play size={14} aria-hidden /> : <Pause size={14} aria-hidden />}
                  {livePaused ? "Continue" : "Pause"}
                </Button>
                {/* Ekspor terhalang berpenjelasan seperti kartu grafik
                    History (putaran 65): klik saat no samples yet
                    memunculkan catatan, bukan mati diam. */}
                <Button size="sm" variant="secondary" className={touchH}
                        blocked={trafficPoints.length === 0}
                        aria-label={trafficPoints.length === 0 ? "PNG: download LIVE traffic chart: no traffic samples to export yet" : "PNG: download LIVE traffic chart"}
                        onClick={() => (trafficPoints.length === 0 ? setLiveExportNote(true) : liveExport.current?.png())}>
                  PNG
                </Button>
                <Button size="sm" variant="secondary" className={touchH}
                        blocked={trafficPoints.length === 0}
                        aria-label={trafficPoints.length === 0 ? "CSV: download LIVE traffic chart: no traffic samples to export yet" : "CSV: download LIVE traffic chart"}
                        onClick={() => (trafficPoints.length === 0 ? setLiveExportNote(true) : exportCsv())}>
                  CSV
                </Button>
              </span>
            </div>
            {liveExportNote && trafficPoints.length === 0 && (
              <p className="mb-4 text-xs text-muted" role="status">No traffic samples to export yet. Wait for the first sample to arrive.</p>
            )}
            {/* Distance ubin 16px setoken pasangan ubin Rx Detail
                ONU dan grid ubin Dashboard: gap-3 lama tertinggal
                dari sapuan token yang sama (putaran 137). */}
            <div className="grid grid-cols-2 gap-4">
              {rxTile("Download", latest ? mbps(latest.inMbps) : "—")}
              {rxTile("Upload", latest ? mbps(latest.outMbps) : "—")}
            </div>
            {/* Bantalan inset grafik p-5 sm:p-6 setoken ChartCard
                Detail ONU dan inset agregat Graph Data (putaran
                135): p-4 sm:p-5 lama satu-satunya inset grafik
                yang 4px lebih sempit dari saudaranya
                (putaran 137). */}
            <div className={`mt-4 ${insetCardShell}`}>
              {/* Tanpa note sampel: hitungan yang sama sudah disebut
                  kepala Realtime summary di atas popup ini. */}
              <CardHead title="Realtime traffic" />
              <LiveChart points={trafficPoints} exportRef={liveExport} serial={d.serial_number} />
              <div className="mt-1.5 flex flex-col">
                <LiveRow dir="down" label="Download speed" color="text-brand-text"
                         speed={latest?.inMbps ?? null} max={liveMax?.in ?? null} />
                {/* out_octets = KELUAR dari ONU = upload pelanggan (schemas/onu_traffic.py). */}
                <LiveRow dir="up" label="Upload speed" color="text-chart-up"
                         speed={latest?.outMbps ?? null} max={liveMax?.out ?? null} />
              </div>
              {trafficError && (
                <NoticeBanner tone="down" className="mt-4">{trafficError}</NoticeBanner>
              )}
              {/* Keterangan Pps cukup sekali di baris ringkasan
                  (sel Pps dan Average size berstrip): catatan
                  kaki lama mengulang hal yang sama (putaran 125). */}
            </div>
          </ModalShell>
        )}
      </section>  );
}

export function OnuActionsCard(
  { d, logs, isManager, onAction }:
  {
    d: DetailWithVlans; logs: UseQueryResult<OnuLog[]>;
    isManager: boolean; onAction: (state: OnuModalState) => void;
  },
) {
  // Aksi yang menulis ke device nonaktif saat OLT unreachable atau
  // status ONU belum diketahui: tidak ada device yang menjawab job-nya.
  // Move PON, Replace ONU, dan Delete tetap jalan karena ketiganya bekerja
  // pada data dan alokasi, bukan perintah hidup ke ONU ini.
  // OLT nonaktif (putaran 282) berbeda: backend menolak SEMUA job
  // 409 termasuk Move/Replace/Delete, jadi ketiganya ikut terhalang.
  const oltOff = oltInactive(d);
  const deviceBlocked = oltOff || oltUnreachable(d) || onuStatusIs(d.status, "unknown");
  const blockedTitle = oltOff
    ? oltInactiveReason(d.olt_name)
    : oltUnreachable(d)
      ? "OLT unreachable"
      : "ONU status unknown";
  return (
      <Section label="Device Actions" card id="aksi-onu" action={<LastLogPopover query={logs} serial={d.serial_number} />}>
        {/* Mobile: grid dua kolom rata supaya tombol sisa tidak meregang
            selebar baris dan terbaca seolah aksi utama; desktop tetap
            sebaris membungkus seperti semula. */}
        <div className="grid grid-cols-2 items-center gap-2 sm:flex sm:flex-wrap">
          <Button className="min-h-11 grow sm:grow-0" size="sm" variant="secondary"
                  disabled={deviceBlocked} title={deviceBlocked ? blockedTitle : undefined}
                  onClick={() => onAction({ kind: "reboot" })}>
            Reboot
          </Button>
          <Button className="min-h-11 grow sm:grow-0" size="sm" variant="secondary"
                  disabled={deviceBlocked} title={deviceBlocked ? blockedTitle : undefined}
                  onClick={() => onAction({ kind: "resync-config" })}>
            Resync
          </Button>
          {isManager && (
            <Button className="min-h-11 grow sm:grow-0" size="sm" variant="secondary"
                    disabled={oltOff} title={oltOff ? blockedTitle : undefined}
                    onClick={() => onAction({ kind: "move" })}>
              Move PON
            </Button>
          )}
          {/* Replace bukan kind manager di backend (PRD 3.7
              memberi replace ke User): tombolnya tidak
              digerbang peran, berbeda dari Move dan Delete
              di kartu ini (putaran 281). */}
          <Button className="min-h-11 grow sm:grow-0" size="sm" variant="secondary"
                  disabled={oltOff} title={oltOff ? blockedTitle : undefined}
                  onClick={() => onAction({ kind: "replace-sn" })}>
            Replace ONU
          </Button>
          <span className="col-span-2 grid grid-cols-2 items-center gap-2 sm:flex sm:flex-wrap sm:border-l sm:border-down/40 sm:pl-3">
            {isManager && (
              <Button className="min-h-11 grow sm:grow-0" size="sm" variant="danger"
                      disabled
                      title="The factory restore syntax is not proven on a test device, so this action is not enabled yet">
                Factory reset
              </Button>
            )}
            <Button className="min-h-11 grow sm:grow-0" size="sm"
                    variant={kindIs(d.admin_state, "disabled") ? "secondary" : "danger"}
                    disabled={deviceBlocked} title={deviceBlocked ? blockedTitle : undefined}
                    onClick={() => onAction({ kind: kindIs(d.admin_state, "disabled") ? "enable" : "disable" })}>
              {kindIs(d.admin_state, "disabled") ? "Enable ONU" : "Disable ONU"}
            </Button>
            {isManager && (
              <Button className="col-span-2 min-h-11 grow sm:col-span-1 sm:grow-0" size="sm" variant="dangerSolid"
                      disabled={oltOff} title={oltOff ? blockedTitle : undefined}
                      onClick={() => onAction({ kind: "delete" })}>
                Delete
              </Button>
            )}
          </span>
        </div>
        <p className="mt-4 text-xs text-muted">
          All actions create a job to the OLT and wait for its result. Delete asks you to type the serial number as confirmation. Factory reset is not enabled yet because the restore syntax is not proven on a test device.
        </p>
        {deviceBlocked && (
          <p className="mt-2 text-sm text-muted">
            {oltOff
              ? `OLT ${d.olt_name} is inactive: device actions cannot run until the OLT is enabled again.`
              : oltUnreachable(d)
              ? `OLT ${d.olt_name} unreachable: Reboot, Resync, and ${kindIs(d.admin_state, "disabled") ? "Enable" : "Disable"} cannot run yet. Move PON, Replace ONU, and Delete remain available.`
              : "ONU status unknown: device actions cannot run until the status is read. Move PON, Replace ONU, and Delete remain available."}
          </p>
        )}
      </Section>  );
}
