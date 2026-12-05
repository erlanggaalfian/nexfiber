/** Panel diagnostik Detail ONU (Tahap 2A): section `Diagnostik` (hasil
 *  diagnostik, running config, panel LIVE) + section `Aksi ONU`.
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx`. `OnuActionsCard` tinggal di
 *  berkas ini karena ia satu kelompok operasi dengan diagnostik (tombol yang
 *  sama-sama membuat job ke perangkat); urutan tampil di halaman tidak berubah
 *  (Aksi tetap section terakhir, setelah Layanan Tambahan). Polling/SSE dan job
 *  tetap seperti semula: komponen ini hanya merender, state job tinggal di halaman.
 */
import { ArrowDown, ArrowUp, Check, Copy, Pause, Play } from "@phosphor-icons/react";
import { useEffect, useRef, useState } from "react";
import type { UseQueryResult } from "@tanstack/react-query";
import { Link } from "react-router";
import { Button } from "../../ui/button";
import { ChartDot, ChartLiveRegion, ChartPopup, useChartHover } from "../../chartHover";
import { ModalShell } from "../modals/ModalShell";
import { fmt2, fmtDateTime, nf } from "../../data";
import { jobStatusLabel } from "../../../lib/jobs";
import { copyText } from "../../../lib/clipboard";
import { TitleIcon } from "../icons";
import type { OnuModalState } from "../modals/OnuActionModals";
import { OnuTr069Card } from "./OnuTr069Card";
import type { OnuLog } from "../../../lib/api";
import type { TrafficPoint } from "../../../lib/traffic";
import {
  ChartLegend, areaPath, CardHead, downloadChartPng, LastLogPopover, LIVE_POLL_MS,
  mbps, oltUnreachable, onuOnline, Section, segPoints, trafficTickLabels, type ChartSeg,
} from "./shared";
import type { DetailWithVlans } from "./shared";

/** View diagnostik = isi body `POST /api/onus/{sn}/diagnostics` (kontrak backend sibling). */
export type DiagView = "status" | "running" | "software";

export const DIAG_LABEL: Record<DiagView, string> = {
  status: "Get Status",
  running: "Lihat running-config",
  software: "Info perangkat lunak",
};

/** Grafik trafik LIVE gaya dummy: area terisi 12%, garis 2px, skala puncak
 *  + bantalan 12%, legenda "saat ini/maks", sumbu X relatif detik.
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
    label: "Grafik trafik LIVE",
  });
  if (points.length < 1) {
    return (
      <p className="py-10 text-center text-muted">
        Mengambil sampel trafik dari OLT setiap {LIVE_POLL_MS / 1000} detik.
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
  const x = (i: number) =>
    tEnd === tStart ? 50 : ((points[i].t - tStart) / (tEnd - tStart)) * 100;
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
    { key: "down", pick: (p: TrafficPoint) => p.inMbps, line: "text-fiber", dot: "fill-fiber", swatch: "bg-fiber", colorVar: "--fiber", label: "Unduh" },
    { key: "up", pick: (p: TrafficPoint) => p.outMbps, line: "text-chart-up", dot: "fill-chart-up", swatch: "bg-chart-up", colorVar: "--chart-up", label: "Unggah" },
  ] as const;
  const legendItems = SERIES.map((s) => {
    const last = points[points.length - 1];
    const mx = Math.max(...points.map(s.pick));
    const now = `sekarang ${fmt2(s.pick(last))} Mbps`;
    const peak = `tertinggi ${fmt2(mx)} Mbps`;
    return { swatch: s.swatch, colorVar: s.colorVar, name: s.label, now, peak, text: `${s.label} · ${now} · ${peak}` };
  });
  /* Ringkasan pembaca layar pola Graph Data dan grafik riwayat:
     rentang waktu nyata, maks tiap seri, celah poll disebut jujur. */
  const liveBreaks = SERIES.reduce((n, s) => n + Math.max(0, segmentsOf(s.pick).length - 1), 0);
  const liveChartLabel = `Grafik trafik LIVE, ${fmtDateTime(new Date(tStart).toISOString())} sampai ${fmtDateTime(new Date(tEnd).toISOString())}, Unduh maks ${fmt2(Math.max(...points.map((p) => p.inMbps)))} Mbps, Unggah maks ${fmt2(Math.max(...points.map((p) => p.outMbps)))} Mbps, ${nf.format(points.length)} sampel, ${liveBreaks > 0 ? `garis terputus ${nf.format(liveBreaks)} kali karena jeda sampel` : "tanpa jeda sampel"}`;
  const totalSec = Math.max(0, Math.round((tEnd - tStart) / 1000));
  // Rentang sangat pendek (baru 1-2 sampel) membuat label mentah berulang
  // ("-0 dtk" tiga kali). Buang label yang sama dengan label sesudahnya dan
  // jangan tampilkan "-0 dtk": sumbu cukup menunjukkan "sekarang".
  const xLabels = [0, 1, 2, 3]
    .map((i) => ({
      x: (i / 3) * 100,
      label: i === 3 ? "sekarang" : `-${Math.round(totalSec * (1 - i / 3))} dtk`,
    }))
    .filter((l, i, arr) => l.label !== "-0 dtk" && arr.findIndex((o) => o.label === l.label) === i);
  if (exportRef) {
    exportRef.current = {
      png: () => downloadChartPng(`trafik-live-${serial}.png`, {
        title: "Trafik realtime",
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
    { dot: "bg-fiber", label: "Unduh", value: mbps(hoverPoint.inMbps) },
    { dot: "bg-chart-up", label: "Unggah", value: mbps(hoverPoint.outMbps) },
  ] : [];
  return (
    <>
    <div className="flex gap-2">
      {/* Label sumbu Y di luar SVG: SVG-nya non-uniform scale, teks di dalamnya ikut melar.
          Satuan di atas tick seperti dummy. */}
      <div className="flex h-40 w-12 shrink-0 flex-col py-0.5 text-right font-mono-num text-[11px] text-muted">
        <span className="mb-1 font-sans font-bold text-muted">{gbps ? "Gbps" : "Mbps"}</span>
        <span className="flex flex-1 flex-col justify-between">
          {[...yLabels].reverse().map((label, i) => <span key={i}>{label}</span>)}
        </span>
      </div>
      <div className="min-w-0 grow rounded-lg bg-surface p-1">
        <div {...hover.containerProps} className="relative touch-pan-y outline-none focus-visible:ring-2 focus-visible:ring-fiber/50 rounded-md">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="h-40 w-full" role="img"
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
        <p className="mt-1 flex justify-between px-1 font-mono-num text-[11px] text-muted" aria-hidden>
          {xLabels.map((l, i) => (
            <span key={i} className={l.label === "sekarang" ? "ml-auto" : undefined}>{l.label}</span>
          ))}
        </p>
      </div>
    </div>
    <ChartLegend items={legendItems} />
    </>
  );
}

/** Popup output CLI satu bingkai untuk Get Status, Lihat running-config, dan
 *  SW info: terminal hitam netral, bar perintah mono dari `raw_command` hasil
 *  job (perintah nyata yang dijalankan backend), tombol Salin menyalin teks
 *  output. Selama job berjalan isi terminal adalah status pembacaan. */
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
  const copy = () => {
    if (!output) return;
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
    <ModalShell title={DIAG_LABEL[view]} wide onClose={onClose} closeLabel="Tutup"
                subtitle={jobId !== null ? `Job #${jobId}${status ? ` · ${jobStatusLabel(status)}` : ""}${running ? ` · ${secs} detik` : ""}` : undefined}>
      <p className="mb-3 text-xs text-muted">
        {view === "running"
          ? "Job baca ke OLT, khusus pengelola dan tercatat di log."
          : "Job baca ke OLT, hasil dibaca langsung dari perangkat."}
      </p>
      {msg && <p className="mb-2 text-sm text-warn" role="status">{msg}</p>}
      {queueMsg && <p className="mb-2 text-sm text-warn" role="status">{queueMsg}</p>}
      <div className="overflow-hidden rounded-lg bg-[#101010]">
        <div className="flex items-center gap-2 border-b border-[#2a2a2a] px-3 py-2">
          {/* Perintah membungkus dua baris supaya utuh terbaca di sentuh,
              bukan terpotong titik-titik dengan tooltip title saja. */}
          <span className="min-w-0 grow font-mono-num text-xs break-words text-[#a3a3a3]">
            {command || (running ? "Menunggu perintah dari job…" : DIAG_LABEL[view])}
          </span>
          <button type="button" onClick={copy} disabled={!output}
                  title={!output ? "Belum ada output untuk disalin" : undefined}
                  aria-label={!output ? "Salin: belum ada output untuk disalin" : undefined}
                  className="inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-md border border-[#404040] px-2.5 py-1 text-xs font-medium text-[#e5e5e5] transition-colors hover:bg-[#262626] disabled:cursor-not-allowed disabled:border-[#333333] disabled:text-[#a3a3a3] disabled:hover:bg-transparent lg:min-h-10">
            {copied ? <Check size={13} aria-hidden /> : <Copy size={13} aria-hidden />}
            {copied ? "Tersalin" : "Salin"}
          </button>
          {/* Berhasil salin terumumkan: teks tombol yang berganti
              tidak diumumkan pembaca layar dengan sendirinya. */}
          <span className="sr-only" role="status">{copied ? "Output tersalin" : ""}</span>
        </div>
        {copyFailed && (
          <p className="border-b border-[#2a2a2a] px-3 py-2 text-xs text-[#fca5a5]" role="alert">
            Salin otomatis gagal di peramban ini. Blok teks output di bawah lalu salin manual.
          </p>
        )}
        {/* Baris CLI panjang (Description) membungkus turun pada batas kata,
            bukan terpotong di tepi kanan terminal dan bukan diputus di
            tengah token; kolom sejajar yang muat tidak berubah. */}
        <pre className="max-h-[50vh] overflow-auto p-4 font-mono-num text-xs leading-relaxed whitespace-pre-wrap break-words text-[#f5f5f5]">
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
  const cell = (k: string, v: string) => (
    <span className="flex items-baseline gap-1">
      <span className="text-muted">{k}</span>
      <span className="text-ink">{v}</span>
    </span>
  );
  return (
    <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 border-b py-1.5 font-mono-num text-xs last:border-0">
      <span className={`flex items-center gap-1 font-semibold ${color}`}>
        <Arrow size={12} aria-hidden />
        {label}
      </span>
      <span className={`font-semibold ${color}`}>{speed === null ? "—" : mbps(speed)}</span>
      {cell("Maks", max === null ? "—" : mbps(max))}
      {cell("Pps", "—")}
      {cell("Ukuran rata-rata", "—")}
    </div>
  );
}

export function OnuDiagnosticsPanel(
  { d, live, onToggleLive, livePaused, onTogglePause, diagView, diagRunView, diagJobId, diagStatus, diagSecs,
    diagMsg, diagQueueMsg, diagRunning, diagText, diagOutput, diagCommand, isManager, onRunDiag,
    tr069Open, onToggleTr069, tr069JobId,
    trafficPoints, trafficError, latest, liveMax }:
  {
    d: DetailWithVlans;
    live: boolean; onToggleLive: () => void;
    livePaused: boolean; onTogglePause: () => void;
    diagView: DiagView | null; diagRunView: DiagView | null; diagJobId: number | null;
    diagStatus: string | null; diagSecs: number; diagMsg: string; diagQueueMsg: string;
    diagRunning: boolean; diagText: string; diagOutput: string; diagCommand: string;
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
  // Keadaan perangkat menentukan tombol mana yang jujur (prototipe putaran
  // 15): LIVE hanya untuk ONU online; job baca menolak saat OLT tidak
  // terjangkau karena tidak ada perangkat yang menjawab.
  const online = onuOnline(d);
  const oltDown = oltUnreachable(d);
  // Frasa sebab untuk kalimat LIVE: ditulis utuh per status supaya
  // singkatan (LOS, PowerDown) tidak rusak oleh toLowerCase menyeluruh.
  const liveCause = d.status === "los"
    ? "kabel fiber putus (LOS)"
    : d.status === "dying_gasp"
      ? "listrik pelanggan mati (Dying Gasp)"
      : d.status === "power_off"
        ? "listrik pelanggan mati (PowerDown)"
        : d.status === "unknown"
          ? "statusnya belum diketahui"
          : "tidak merespons";
  const liveNote = oltDown
    ? "LIVE belum tersedia: OLT tidak terjangkau."
    : !online
      ? `LIVE belum tersedia: ONU ${liveCause}${d.last_down_at ? ` sejak ${fmtDateTime(d.last_down_at)}` : ""}.`
      : null;
  const run = (view: DiagView) => { setCliOpen(true); onRunDiag(view); };
  const cliView = diagRunView ?? diagView;
  // Penghitung waktu berjalan popup LIVE (detik aktif, berhenti saat jeda).
  const [liveSecs, setLiveSecs] = useState(0);
  useEffect(() => { if (live) setLiveSecs(0); }, [live]);
  useEffect(() => {
    if (!live || livePaused) return;
    const id = setInterval(() => setLiveSecs((v) => v + 1), 1000);
    return () => clearInterval(id);
  }, [live, livePaused]);
  const rxTile = (label: string, value: string) => (
    <div className="rounded-xl border border-subtle bg-subtle p-4">
      <p className="text-xs font-medium text-muted">{label}</p>
      <p className="mt-1 font-mono-num text-lg font-bold text-ink">{value}</p>
    </div>
  );
  const liveExport = useRef<{ png: () => void } | null>(null);
  const exportCsv = () => {
    // CSV dari titik nyata sesi LIVE: laju trafik per sampel.
    // Pemisah koma dan desimal titik, sama seperti ekspor CSV backend
    // (csv.writer): satu format mesin untuk semua berkas CSV aplikasi.
    const rows = trafficPoints.map((p) => [
      new Date(p.t).toISOString(),
      p.inMbps.toFixed(3), p.outMbps.toFixed(3),
    ].join(","));
    const blob = new Blob([["waktu,download_mbps,upload_mbps", ...rows].join("\n")],
      { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "onu-live.csv";
    a.click();
    URL.revokeObjectURL(url);
  };
  return (
      <section id="diagnostik" className="entrance scroll-mt-14 rounded-xl border border-subtle bg-surface p-5 sm:p-6">
        <div className="mb-3 flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-line pb-2.5">
          <h2 className="flex items-center gap-1.5 text-lg font-semibold text-ink"><TitleIcon title="Status" />Status</h2>
          <p className="text-xs text-muted">Operasi baca dan pantau realtime</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {/* Mobile: grid dua kolom selebar kartu supaya tombol seragam dan
              tidak ada tombol sendirian membungkus dengan ruang kosong di
              sampingnya; desktop tetap sebaris membungkus. */}
          <div className="flex flex-wrap items-center gap-1.5 max-sm:grid max-sm:w-full max-sm:grid-cols-2 max-sm:gap-2">
            {/* Tombol yang sedang membaca memakai pola busy bersama
                (spinner + aria-busy), bukan hanya label berelipsis
                dengan gaya nonaktif (putaran 71). */}
            <Button className="min-h-11 max-sm:w-full lg:min-h-[42px]" size="sm" variant="fiber"
                    onClick={() => run("status")} disabled={diagRunning || oltDown}
                    busy={diagRunning && diagRunView === "status"}
                    title={oltDown ? "OLT tidak terjangkau, job baca tidak dapat dijalankan" : undefined}>
              {DIAG_LABEL.status}{diagRunning && diagRunView === "status" ? "…" : ""}
            </Button>
            {/* Running-config utuh memuat nilai konfigurasi sensitif: tombolnya hanya dirender
                untuk admin/superadmin, dan backend tetap menolak role lain (403). */}
            {isManager && (
              <Button className="min-h-11 max-sm:w-full lg:min-h-[42px]" size="sm" variant="secondary"
                      onClick={() => run("running")} disabled={diagRunning || oltDown}
                      busy={diagRunning && diagRunView === "running"}
                      title={oltDown ? "OLT tidak terjangkau, job baca tidak dapat dijalankan" : undefined}>
                {DIAG_LABEL.running}{diagRunning && diagRunView === "running" ? "…" : ""}
              </Button>
            )}
            <Button className={`min-h-11 max-sm:w-full lg:min-h-[42px] ${isManager ? "max-sm:col-span-2" : ""}`} size="sm" variant="secondary"
                    onClick={() => run("software")} disabled={diagRunning || oltDown}
                    busy={diagRunning && diagRunView === "software"}
                    title={oltDown ? "OLT tidak terjangkau, job baca tidak dapat dijalankan" : undefined}>
              {DIAG_LABEL.software}{diagRunning && diagRunView === "software" ? "…" : ""}
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 max-sm:grid max-sm:w-full max-sm:grid-cols-2 max-sm:gap-2 sm:border-l sm:border-line sm:pl-2.5">
            {/* Firmware belum didukung backend: dirender MATI dengan alasan
                jelas. TR-069 sudah nyata (GenieACS, 2026-12-04): tombolnya
                melompat ke panel TR-069 di halaman ini, khusus manajer
                karena panelnya hanya dirender untuk manajer. */}
            <Button className="min-h-11 max-sm:w-full lg:min-h-[42px]" size="sm" variant="secondary" blocked
                    aria-label="Firmware: belum didukung backend Nexfiber"
                    onClick={() => setFwNote(true)}>
              Firmware
            </Button>
            {/* Tombol TR-069 hanya membuka panel bila Profil TR-069 ONU
                ini memakai TR-069 dari aplikasi (config_method tr069);
                ONU OMCI memasang profil dulu lewat baris Profil TR-069.
                Saat terhalang kliknya menampilkan sebabnya sebagai
                catatan terlihat, bukan mati ber-title (probe putaran
                67: klik skrip ke tombol nonaktif ini timeout). */}
            <Button className="min-h-11 max-sm:w-full lg:min-h-[42px]" size="sm" variant={tr069Open ? "primary" : "secondary"}
                    blocked={!isManager || d.config_method !== "tr069"}
                    aria-pressed={tr069Open}
                    aria-label={!isManager
                      ? "TR-069: panel TR-069 khusus manajer"
                      : d.config_method !== "tr069"
                        ? "TR-069: profil TR-069 belum memakai TR-069 dari aplikasi; pasang lewat baris Profil TR-069"
                        : undefined}
                    title={isManager && d.config_method === "tr069" ? (tr069Open ? "Tutup panel TR-069" : "Buka panel TR-069") : undefined}
                    onClick={() => {
                      if (!isManager) { setTr069Note("Panel TR-069 khusus manajer."); return; }
                      if (d.config_method !== "tr069") {
                        setTr069Note("Profil TR-069 belum memakai TR-069 dari aplikasi. Pasang profil lewat baris Profil TR-069, lalu panel ini aktif.");
                        return;
                      }
                      setTr069Note(null);
                      onToggleTr069();
                    }}>
              TR-069
            </Button>
          </div>
          <div className="ml-auto flex flex-wrap items-center gap-1.5 max-sm:w-full">
            {diagView && diagOutput && !cliOpen && (
              <Button className="min-h-11 lg:min-h-[42px]" size="sm" variant="quiet"
                      onClick={() => setCliOpen(true)}>
                Lihat output
              </Button>
            )}
            {/* LIVE netral seperti tombol sekunder lain; titik hijau menjadi
                penanda ketersediaan, tint hijau lembut hanya saat aktif.
                Isi hijau penuh sebelumnya mendominasi kartu dan tidak berubah
                antara keadaan siap dan aktif. */}
            <Button className="min-h-11 min-w-[110px] max-sm:w-full lg:min-h-[42px]" size="sm" variant="secondary"
                    aria-pressed={live} onClick={onToggleLive} disabled={!online}
                    title={liveNote ?? undefined}
                    style={live ? { backgroundColor: "color-mix(in srgb, var(--color-up) 18%, var(--bg-surface))", borderColor: "var(--color-up)" } : undefined}>
              <span aria-hidden className={`size-2 shrink-0 rounded-full ${online ? "bg-up" : "bg-idle"}`} />
              LIVE
            </Button>
          </div>
        </div>
        <p className="mt-2.5 text-xs text-muted">
          Job baca ke OLT · running-config khusus pengelola dan tercatat · LIVE memeriksa trafik tiap {LIVE_POLL_MS / 1000} detik
        </p>
        {/* Panel TR-069 tinggal di bagian Status ini dan hanya tampil
            sesudah tombol TR-069 diklik (perintah pemilik 2026-12-04). */}
        {tr069Open && isManager && <OnuTr069Card d={d} embedded watchJobId={tr069JobId} />}
        {oltDown && (
          <p className="mt-2 text-sm text-muted">
            OLT {d.olt_name} tidak terjangkau, job baca dan LIVE belum dapat dijalankan.{" "}
            <Link className="font-medium text-brand-text hover:underline" to={`/olt/${d.olt_id}`}>Buka Detail OLT untuk sinkron</Link>
          </p>
        )}
        {!oltDown && liveNote && <p className="mt-2 text-sm text-muted">{liveNote}</p>}
        {fwNote && <p className="mt-2 text-sm text-muted" role="status">Firmware belum didukung backend Nexfiber.</p>}
        {tr069Note && <p className="mt-2 text-sm text-muted" role="status">{tr069Note}</p>}
        {diagMsg && (
          <p className="mt-2 text-sm text-warn" role="status">{diagMsg}</p>
        )}
        {/* Alasan antrean dari backend (mis. sesi CLI OLT sedang dipakai): tampil
            hanya saat job masih pending, supaya penantian ada penjelasannya. */}
        {diagQueueMsg && (
          <p className="mt-2 text-sm text-warn" role="status">{diagQueueMsg}</p>
        )}
        {cliOpen && cliView && (
          <CliModal view={cliView} jobId={diagJobId} status={diagStatus} secs={diagSecs}
                    running={diagRunning} text={diagText} output={diagOutput} command={diagCommand}
                    queueMsg={diagQueueMsg} msg={diagMsg} onClose={() => setCliOpen(false)} />
        )}
        {/* Popup pantau realtime HANYA saat LIVE aktif: trafik nyata saja
            (keputusan pemilik 2026-12-03), grafik bergerak, jeda/lanjut,
            ekspor CSV. Menutup popup menghentikan LIVE (polling berhenti). */}
        {live && (
          <ModalShell title="LIVE · Pantau realtime" wide onClose={onToggleLive} closeLabel="Tutup">
            <CardHead title="Ringkasan realtime"
                      note={`${trafficPoints.length} sampel trafik · tiap ${LIVE_POLL_MS / 1000} detik`} />
            <div className="mb-3 flex flex-wrap items-center gap-2">
              {/* Warna penanda mengikuti keadaan: hijau hanya saat
                  benar-benar realtime, jeda tampil netral supaya titik
                  hijau tidak mengklaim aliran yang sedang berhenti. */}
              <span className={`inline-flex items-center gap-1.5 rounded-sm border border-subtle bg-subtle px-2 py-1 text-xs font-semibold ${livePaused ? "text-muted" : "text-up"}`}>
                <span aria-hidden className={`h-2 w-2 rounded-full ${livePaused ? "bg-idle" : "bg-up"}`} />
                {livePaused ? "Jeda" : "Realtime"}
              </span>
              {/* Durasi menit dipisah seperti JobLoading: "150 detik"
                  terbaca lambat pada sesi pantau panjang. */}
              <span className="font-mono-num text-xs text-muted">
                berjalan {liveSecs < 60 ? `${liveSecs} detik` : `${Math.floor(liveSecs / 60)} mnt ${liveSecs % 60} dtk`}
              </span>
              <span className="ml-auto flex gap-1.5">
                <Button size="sm" variant="secondary" className="min-h-11 lg:min-h-[42px]" aria-pressed={livePaused} onClick={onTogglePause}>
                  {livePaused ? <Play size={13} aria-hidden /> : <Pause size={13} aria-hidden />}
                  {livePaused ? "Lanjut" : "Jeda"}
                </Button>
                {/* Ekspor terhalang berpenjelasan seperti kartu grafik
                    Riwayat (putaran 65): klik saat belum ada sampel
                    memunculkan catatan, bukan mati diam. */}
                <Button size="sm" variant="secondary" className="min-h-11 lg:min-h-[42px]"
                        blocked={trafficPoints.length === 0}
                        aria-label="Unduh PNG grafik trafik LIVE"
                        onClick={() => (trafficPoints.length === 0 ? setLiveExportNote(true) : liveExport.current?.png())}>
                  PNG
                </Button>
                <Button size="sm" variant="secondary" className="min-h-11 lg:min-h-[42px]"
                        blocked={trafficPoints.length === 0}
                        aria-label="Unduh CSV grafik trafik LIVE"
                        onClick={() => (trafficPoints.length === 0 ? setLiveExportNote(true) : exportCsv())}>
                  CSV
                </Button>
              </span>
            </div>
            {liveExportNote && trafficPoints.length === 0 && (
              <p className="mb-3 text-xs text-muted" role="status">Belum ada sampel trafik untuk diekspor. Tunggu sampel pertama masuk.</p>
            )}
            <div className="grid grid-cols-2 gap-3">
              {rxTile("Unduh", latest ? mbps(latest.inMbps) : "—")}
              {rxTile("Unggah", latest ? mbps(latest.outMbps) : "—")}
            </div>
            <div className="mt-4 rounded-xl border border-subtle bg-subtle p-4 sm:p-5">
              {/* Tanpa note sampel: hitungan yang sama sudah disebut
                  kepala Ringkasan realtime di atas popup ini. */}
              <CardHead title="Trafik realtime" />
              <LiveChart points={trafficPoints} exportRef={liveExport} serial={d.serial_number} />
              <div className="mt-1.5 flex flex-col">
                <LiveRow dir="down" label="Kecepatan unduh" color="text-brand-text"
                         speed={latest?.inMbps ?? null} max={liveMax?.in ?? null} />
                {/* out_octets = KELUAR dari ONU = upload pelanggan (schemas/onu_traffic.py). */}
                <LiveRow dir="up" label="Kecepatan unggah" color="text-ink"
                         speed={latest?.outMbps ?? null} max={liveMax?.out ?? null} />
              </div>
              {trafficError && (
                <p className="mt-2 text-xs text-down" role="alert">{trafficError}</p>
              )}
              <p className="mt-2 text-xs text-muted">
                Pps dan ukuran rata-rata belum tersedia dari counter OLT.
              </p>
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
  // Aksi yang menulis ke perangkat nonaktif saat OLT tidak terjangkau atau
  // status ONU belum diketahui: tidak ada perangkat yang menjawab job-nya.
  // Pindah PON, Ganti ONU, dan Hapus tetap jalan karena ketiganya bekerja
  // pada data dan alokasi, bukan perintah hidup ke ONU ini.
  const deviceBlocked = oltUnreachable(d) || d.status === "unknown";
  const blockedTitle = oltUnreachable(d)
    ? "OLT tidak terjangkau"
    : "Status ONU belum diketahui";
  return (
      <Section label="Aksi perangkat" card id="aksi-onu" action={<LastLogPopover query={logs} serial={d.serial_number} />}>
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
            Sinkron ulang
          </Button>
          {isManager && (
            <Button className="min-h-11 grow sm:grow-0" size="sm" variant="secondary"
                    onClick={() => onAction({ kind: "move" })}>
              Pindah PON
            </Button>
          )}
          {isManager && (
            <Button className="min-h-11 grow sm:grow-0" size="sm" variant="secondary"
                    onClick={() => onAction({ kind: "replace-sn" })}>
              Ganti ONU
            </Button>
          )}
          <span className="col-span-2 grid grid-cols-2 items-center gap-2 sm:flex sm:flex-wrap sm:border-l sm:border-down/40 sm:pl-3">
            {isManager && (
              <Button className="min-h-11 grow sm:grow-0" size="sm" variant="danger"
                      disabled
                      title="Sintaks restore factory belum terbukti di perangkat uji, jadi aksi ini belum dibuka">
                Setelan pabrik
              </Button>
            )}
            <Button className="min-h-11 grow sm:grow-0" size="sm"
                    variant={d.admin_state === "disabled" ? "secondary" : "danger"}
                    disabled={deviceBlocked} title={deviceBlocked ? blockedTitle : undefined}
                    onClick={() => onAction({ kind: d.admin_state === "disabled" ? "enable" : "disable" })}>
              {d.admin_state === "disabled" ? "Aktifkan ONU" : "Nonaktifkan ONU"}
            </Button>
            {isManager && (
              <Button className="col-span-2 min-h-11 grow sm:col-span-1 sm:grow-0" size="sm" variant="dangerSolid"
                      onClick={() => onAction({ kind: "delete" })}>
                Hapus
              </Button>
            )}
          </span>
        </div>
        <p className="mt-3 text-xs text-muted">
          Semua aksi membuat job ke OLT dan menunggu hasilnya. Hapus meminta ketik nomor seri sebagai konfirmasi. Setelan pabrik belum dibuka karena sintaks restore belum terbukti di perangkat uji.
        </p>
        {deviceBlocked && (
          <p className="mt-2 text-sm text-muted">
            {oltUnreachable(d)
              ? `OLT ${d.olt_name} tidak terjangkau: Reboot, Sinkron ulang, dan ${d.admin_state === "disabled" ? "Aktifkan" : "Nonaktifkan"} belum dapat dijalankan. Pindah PON, Ganti ONU, dan Hapus tetap tersedia.`
              : "Status ONU belum diketahui: aksi perangkat belum dapat dijalankan sampai status terbaca. Pindah PON, Ganti ONU, dan Hapus tetap tersedia."}
          </p>
        )}
      </Section>  );
}
