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
import { useEffect, useState } from "react";
import type { UseQueryResult } from "@tanstack/react-query";
import { Link } from "react-router";
import { Button } from "../../ui/button";
import { ModalShell } from "../modals/ModalShell";
import { fmt2, fmtDateTime, nf } from "../../data";
import { jobStatusLabel } from "../../../lib/jobs";
import { TitleIcon } from "../icons";
import type { OnuModalState } from "../modals/OnuActionModals";
import type { OnuLog } from "../../../lib/api";
import type { TrafficPoint } from "../../../lib/traffic";
import {
  axisTickLabels, CardHead, LastLogPopover, LIVE_POLL_MS, mbps, niceTop, oltUnreachable, onuOnline, Section,
  signalDomain,
} from "./shared";
import type { DetailWithVlans } from "./shared";

/** View diagnostik = isi body `POST /api/onus/{sn}/diagnostics` (kontrak backend sibling). */
export type DiagView = "status" | "running" | "software";

export const DIAG_LABEL: Record<DiagView, string> = {
  status: "Get Status",
  running: "Lihat running-config",
  software: "Info perangkat lunak",
};

/** Grafik trafik LIVE: dua polyline dari delta counter nyata, sumbu Y Mbps berskala otomatis
 *  seperti acuan (puncak dibulatkan ke atas ke langkah yang rapi). Tidak pernah menggambar
 *  nilai karangan — selama sampel belum cukup yang tampil adalah keterangan, bukan garis nol. */
function LiveChart({ points }: { points: TrafficPoint[] }) {
  if (points.length < 2) {
    return (
      <p className="py-10 text-center text-muted">
        Mengambil sampel LIVE dari OLT setiap {LIVE_POLL_MS / 1000} detik. Butuh dua sampel
        sebelum laju bisa dihitung.
      </p>
    );
  }
  const peak = Math.max(...points.flatMap((p) => [p.inMbps, p.outMbps]));
  /** Skala sumbu: 5 garis (0 .. top) dengan `top` dibulatkan ke 1/2/5 × 10^n di atas puncak. */
  const top = niceTop(peak);
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => f * top);
  // Sumbu X waktu nyata (bukan indeks sampel): gap >2x interval poll memutus garis,
  // supaya jeda sampling tidak digambar sebagai garis lurus yang menyesatkan.
  const tStart = points[0].t;
  const tEnd = points[points.length - 1].t;
  const x = (i: number) =>
    tEnd === tStart ? 50 : ((points[i].t - tStart) / (tEnd - tStart)) * 100;
  const y = (v: number) => 100 - (v / top) * 100;
  const segments = (pick: (p: TrafficPoint) => number) => {
    const segs: string[][] = [];
    let current: string[] = [];
    points.forEach((p, i) => {
      if (i > 0 && points[i].t - points[i - 1].t > 3 * LIVE_POLL_MS) {
        if (current.length) segs.push(current);
        current = [];
      }
      current.push(`${x(i)},${y(pick(p))}`);
    });
    if (current.length) segs.push(current);
    return segs;
  };
  const range = `${fmtDateTime(new Date(tStart).toISOString())} → ${fmtDateTime(new Date(tEnd).toISOString())}`;
  // Titik terakhir sesi LIVE (t = epoch ms): out = upload, in = download.
  const lastLive = points.at(-1) ?? null;
  return (
    <>
    <div className="flex gap-2">
      {/* Label sumbu Y di luar SVG: SVG-nya non-uniform scale, teks di dalamnya ikut melar. */}
      <div className="flex h-40 w-12 shrink-0 flex-col justify-between py-0.5 text-right font-mono-num text-[11px] text-faint">
        {axisTickLabels([...ticks].reverse()).map((label, i) => <span key={i}>{label}</span>)}
      </div>
      <div className="min-w-0 grow rounded-lg bg-surface p-1">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="h-40 w-full" role="img"
             aria-label={`Grafik trafik LIVE, ${nf.format(points.length)} sampel, puncak ${fmt2(peak)} Mbps`}>
          {ticks.map((t) => (
            <line key={t} x1="0" x2="100" y1={y(t)} y2={y(t)} stroke="currentColor"
                  strokeWidth="0.3" className="text-line-strong" vectorEffect="non-scaling-stroke" />
          ))}
          {([["text-ink", (p: TrafficPoint) => p.outMbps], ["text-fiber", (p: TrafficPoint) => p.inMbps]] as const).map(([cls, pick]) => (
            <g key={cls}>
              {segments(pick).map((seg, si) =>
                seg.length === 1
                  ? <circle key={si} cx={seg[0].split(",")[0]} cy={seg[0].split(",")[1]} r="1.2" className={cls.replace("text-", "fill-")} vectorEffect="non-scaling-stroke" />
                  : <polyline key={si} points={seg.join(" ")} fill="none" stroke="currentColor" strokeWidth="1.5"
                              className={cls} vectorEffect="non-scaling-stroke" />
              )}
            </g>
          ))}
        </svg>
        <p className="mt-1.5 flex flex-wrap justify-between gap-x-2 px-1 font-mono-num text-[11px] text-faint">
          <span>Mbps</span><span>{range}</span>
        </p>
        <p className={`flex px-1 font-mono-num text-[10px] text-faint ${clockTicks(tStart, tEnd).length === 1 ? "justify-center" : "justify-between"}`} aria-hidden>
          {clockTicks(tStart, tEnd).map((t, i) => <span key={i}>{t}</span>)}
        </p>
      </div>
    </div>
    {lastLive && (
      <p className="mt-1 font-mono-num text-[10px] text-faint">
        Terakhir: Download {mbps(lastLive.inMbps)} · Upload {mbps(lastLive.outMbps)} · {fmtDateTime(new Date(lastLive.t).toISOString())}
      </p>
    )}
    </>
  );
}

/** Jam dinding HH:mm:ss untuk label sumbu waktu grafik realtime. */
const fmtClock = (ms: number) =>
  new Date(ms).toLocaleTimeString("id-ID", { hour12: false });

/** Label waktu awal, tengah, akhir sumbu realtime. Sampel tunggal membuat
 *  ketiganya sama persis: label dobel dibuang supaya sumbu tidak menulis
 *  jam yang sama tiga kali. Rentang di bawah semenit (dua sampel pertama
 *  bisa berjarak sedetik) cukup satu label waktu sampel terakhir, bukan
 *  tiga label yang hanya beda sedetik. */
const clockTicks = (tStart: number, tEnd: number): string[] =>
  tEnd - tStart < 60_000
    ? [fmtClock(tEnd)]
    : [fmtClock(tStart), fmtClock((tStart + tEnd) / 2), fmtClock(tEnd)]
        .filter((t, i, all) => i === 0 || t !== all[i - 1]);

/** Satu sampel Rx realtime dari sampel LIVE gabungan (`/live`, kadens
 *  LIVE_POLL_MS): Rx ONU dan Rx OLT terbaca dalam set walk SNMP yang sama
 *  dengan counter trafik, bukan dari muat ulang detail ONU. */
export type RxLivePoint = { t: number; rx: number | null; oltRx: number | null };

/** Grafik sinyal realtime di popup LIVE: dua garis dBm dari sampel Rx nyata,
 *  sumbu satuan dBm di kiri dan label waktu di bawah. */
function RxLiveChart({ points }: { points: RxLivePoint[] }) {
  const values = points.flatMap((p) => [p.rx, p.oltRx]).filter((v): v is number => v !== null);
  if (values.length < 2) {
    return (
      <p className="py-8 text-center text-muted">
        Mengambil sampel Rx dari OLT setiap {LIVE_POLL_MS / 1000} detik. Butuh dua sampel sebelum garis bisa digambar.
      </p>
    );
  }
  const dataMin = Math.min(...values);
  const dataMax = Math.max(...values);
  // Domain dBm bulat seperti grafik Rx histori: tick utuh, bukan pecahan.
  const [min, max] = signalDomain(dataMin - 1, dataMax + 1);
  const span = max - min;
  const tStart = points[0].t;
  const tEnd = points[points.length - 1].t;
  const x = (i: number) => (tEnd === tStart ? 50 : ((points[i].t - tStart) / (tEnd - tStart)) * 100);
  const y = (v: number) => 100 - ((v - min) / span) * 100;
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => max - f * span);
  const segments = (pick: (p: RxLivePoint) => number | null) => {
    const segs: string[][] = [];
    let current: string[] = [];
    points.forEach((p, i) => {
      const v = pick(p);
      if (v === null) { if (current.length) segs.push(current); current = []; }
      else current.push(`${x(i)},${y(v)}`);
    });
    if (current.length) segs.push(current);
    return segs;
  };
  return (
    <div className="flex gap-2">
      <div className="flex h-32 w-12 shrink-0 flex-col justify-between py-0.5 text-right font-mono-num text-[11px] text-faint">
        {axisTickLabels(ticks).map((label, i) => <span key={i}>{label}</span>)}
      </div>
      <div className="min-w-0 grow rounded-lg bg-surface p-1">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="h-32 w-full" role="img"
             aria-label={`Grafik sinyal realtime, ${nf.format(values.length)} bacaan Rx`}>
          {ticks.map((t, i) => (
            <line key={i} x1="0" x2="100" y1={y(t)} y2={y(t)} stroke="currentColor"
                  strokeWidth="0.3" className="text-line-strong" vectorEffect="non-scaling-stroke" />
          ))}
          {([["text-fiber", (p: RxLivePoint) => p.rx], ["text-ink", (p: RxLivePoint) => p.oltRx]] as const).map(([cls, pick]) => (
            <g key={cls}>
              {segments(pick).map((seg, si) =>
                seg.length === 1
                  ? <circle key={si} cx={seg[0].split(",")[0]} cy={seg[0].split(",")[1]} r="1.2" className={cls.replace("text-", "fill-")} vectorEffect="non-scaling-stroke" />
                  : <polyline key={si} points={seg.join(" ")} fill="none" stroke="currentColor" strokeWidth="1.5"
                              className={cls} vectorEffect="non-scaling-stroke" />
              )}
            </g>
          ))}
        </svg>
        <p className="mt-1.5 flex flex-wrap justify-between gap-x-2 px-1 font-mono-num text-[11px] text-faint">
          <span>dBm</span>{clockTicks(tStart, tEnd).map((t, i) => <span key={i}>{t}</span>)}
        </p>
      </div>
    </div>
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
  const copy = () => {
    if (!output) return;
    void navigator.clipboard?.writeText(output).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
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
          <span className="min-w-0 grow truncate font-mono-num text-xs text-[#a3a3a3]" title={command || undefined}>
            {command || (running ? "Menunggu perintah dari job…" : DIAG_LABEL[view])}
          </span>
          <button type="button" onClick={copy} disabled={!output}
                  className="inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-md border border-[#404040] px-2.5 py-1 text-xs font-medium text-[#e5e5e5] transition-colors hover:bg-[#262626] disabled:opacity-40 lg:min-h-0">
            {copied ? <Check size={13} aria-hidden /> : <Copy size={13} aria-hidden />}
            {copied ? "Tersalin" : "Salin"}
          </button>
        </div>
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
      <span className="text-faint">{k}</span>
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
    trafficPoints, trafficError, latest, liveMax, rxPoints }:
  {
    d: DetailWithVlans;
    live: boolean; onToggleLive: () => void;
    livePaused: boolean; onTogglePause: () => void;
    diagView: DiagView | null; diagRunView: DiagView | null; diagJobId: number | null;
    diagStatus: string | null; diagSecs: number; diagMsg: string; diagQueueMsg: string;
    diagRunning: boolean; diagText: string; diagOutput: string; diagCommand: string;
    isManager: boolean; onRunDiag: (view: DiagView) => void;
    trafficPoints: TrafficPoint[]; trafficError: string | null;
    latest: TrafficPoint | null; liveMax: { out: number; in: number } | null;
    rxPoints: RxLivePoint[];
  },
) {
  const [cliOpen, setCliOpen] = useState(false);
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
  const lastRx = rxPoints.at(-1) ?? null;
  const rxTile = (label: string, value: string) => (
    <div className="rounded-xl border border-subtle bg-subtle p-3">
      <p className="text-xs font-medium text-muted">{label}</p>
      <p className="mt-1 font-mono-num text-lg font-bold text-ink">{value}</p>
    </div>
  );
  const exportCsv = () => {
    // CSV dari titik nyata sesi LIVE: laju trafik per sampel, Rx dari sampel
    // LIVE terakhir pada atau sebelum waktu titik itu (satu sampel gabungan,
    // nilai tidak diinterpolasi).
    // Pemisah koma dan desimal titik, sama seperti ekspor CSV backend
    // (csv.writer): satu format mesin untuk semua berkas CSV aplikasi.
    const rows = trafficPoints.map((p) => {
      const rx = [...rxPoints].reverse().find((r) => r.t <= p.t) ?? null;
      return [
        new Date(p.t).toISOString(),
        p.inMbps.toFixed(3), p.outMbps.toFixed(3),
        rx?.rx === null || rx?.rx === undefined ? "" : rx.rx.toFixed(2),
        rx?.oltRx === null || rx?.oltRx === undefined ? "" : rx.oltRx.toFixed(2),
      ].join(",");
    });
    const blob = new Blob([["waktu,download_mbps,upload_mbps,onu_rx_dbm,olt_rx_dbm", ...rows].join("\n")],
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
          <p className="text-xs text-faint">Operasi baca dan pantau realtime</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {/* Mobile: grid dua kolom selebar kartu supaya tombol seragam dan
              tidak ada tombol sendirian membungkus dengan ruang kosong di
              sampingnya; desktop tetap sebaris membungkus. */}
          <div className="flex flex-wrap items-center gap-1.5 max-sm:grid max-sm:w-full max-sm:grid-cols-2 max-sm:gap-2">
            <Button className="min-h-11 max-sm:w-full lg:min-h-0" size="sm" variant="fiber"
                    onClick={() => run("status")} disabled={diagRunning || oltDown}
                    title={oltDown ? "OLT tidak terjangkau, job baca tidak dapat dijalankan" : undefined}>
              {DIAG_LABEL.status}{diagRunning && diagRunView === "status" ? "…" : ""}
            </Button>
            {/* Running-config utuh memuat nilai konfigurasi sensitif: tombolnya hanya dirender
                untuk admin/superadmin, dan backend tetap menolak role lain (403). */}
            {isManager && (
              <Button className="min-h-11 max-sm:w-full lg:min-h-0" size="sm" variant="secondary"
                      onClick={() => run("running")} disabled={diagRunning || oltDown}>
                {DIAG_LABEL.running}{diagRunning && diagRunView === "running" ? "…" : ""}
              </Button>
            )}
            <Button className={`min-h-11 max-sm:w-full lg:min-h-0 ${isManager ? "max-sm:col-span-2" : ""}`} size="sm" variant="secondary"
                    onClick={() => run("software")} disabled={diagRunning || oltDown}>
              {DIAG_LABEL.software}{diagRunning && diagRunView === "software" ? "…" : ""}
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 max-sm:grid max-sm:w-full max-sm:grid-cols-2 max-sm:gap-2 sm:border-l sm:border-line sm:pl-2.5">
            {/* Firmware dan TR-069 ada di acuan, tapi backend Nexfiber belum
                mendukung keduanya: dirender MATI dengan alasan yang jelas,
                bukan tombol yang menembak endpoint karangan. */}
            <Button className="min-h-11 max-sm:w-full lg:min-h-0" size="sm" variant="secondary" disabled
                    title="Belum didukung backend Nexfiber">
              Firmware
            </Button>
            <Button className="min-h-11 max-sm:w-full lg:min-h-0" size="sm" variant="secondary" disabled
                    title="Butuh profil ACS/TR-069 internal yang belum ada di Nexfiber">
              TR-069
            </Button>
          </div>
          <div className="ml-auto flex flex-wrap items-center gap-1.5 max-sm:w-full">
            {diagView && diagOutput && !cliOpen && (
              <Button className="min-h-11 lg:min-h-0" size="sm" variant="quiet"
                      onClick={() => setCliOpen(true)}>
                Lihat output
              </Button>
            )}
            {/* LIVE netral seperti tombol sekunder lain; titik hijau menjadi
                penanda ketersediaan, tint hijau lembut hanya saat aktif.
                Isi hijau penuh sebelumnya mendominasi kartu dan tidak berubah
                antara keadaan siap dan aktif. */}
            <Button className="min-h-11 min-w-[110px] max-sm:w-full lg:min-h-0" size="sm" variant="secondary"
                    aria-pressed={live} onClick={onToggleLive} disabled={!online}
                    title={liveNote ?? undefined}
                    style={live ? { backgroundColor: "color-mix(in srgb, var(--color-up) 18%, var(--bg-surface))", borderColor: "var(--color-up)" } : undefined}>
              <span aria-hidden className={`size-2 shrink-0 rounded-full ${online ? "bg-up" : "bg-idle"}`} />
              LIVE
            </Button>
          </div>
        </div>
        <p className="mt-2.5 text-xs text-faint">
          Job baca ke OLT · running-config khusus pengelola dan tercatat · LIVE memeriksa trafik dan Rx tiap {LIVE_POLL_MS / 1000} detik
        </p>
        {oltDown && (
          <p className="mt-2 text-sm text-muted">
            OLT {d.olt_name} tidak terjangkau, job baca dan LIVE belum dapat dijalankan.{" "}
            <Link className="font-medium text-fiber hover:underline" to={`/olt/${d.olt_id}`}>Buka Detail OLT untuk sinkron</Link>
          </p>
        )}
        {!oltDown && liveNote && <p className="mt-2 text-sm text-muted">{liveNote}</p>}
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
        {/* Popup pantau realtime HANYA saat LIVE aktif: nilai Rx + trafik nyata,
            grafik Signal dan Traffic bergerak, jeda/lanjut, ekspor CSV.
            Menutup popup menghentikan LIVE (polling berhenti). */}
        {live && (
          <ModalShell title="LIVE · Pantau realtime" wide onClose={onToggleLive} closeLabel="Tutup">
            <CardHead title="Ringkasan realtime"
                      note={`${trafficPoints.length} sampel trafik · tiap ${LIVE_POLL_MS / 1000} detik`} />
            <div className="mb-3 flex flex-wrap items-center gap-2">
              <span className="inline-flex items-center gap-1.5 rounded-sm border border-subtle bg-subtle px-2 py-1 text-xs font-semibold text-up">
                <span aria-hidden className="h-2 w-2 rounded-full bg-up" />
                {livePaused ? "Jeda" : "Realtime"}
              </span>
              <span className="font-mono-num text-xs text-muted">berjalan {liveSecs} detik</span>
              <span className="ml-auto flex gap-1.5">
                <Button size="sm" variant="secondary" className="min-h-10" onClick={onTogglePause}>
                  {livePaused ? <Play size={13} aria-hidden /> : <Pause size={13} aria-hidden />}
                  {livePaused ? "Lanjut" : "Jeda"}
                </Button>
                <Button size="sm" variant="secondary" className="min-h-10" onClick={exportCsv} disabled={trafficPoints.length === 0}>
                  CSV
                </Button>
              </span>
            </div>
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
              {rxTile("ONU Rx 1490 nm", lastRx?.rx === null || lastRx?.rx === undefined ? "—" : `${fmt2(lastRx.rx)} dBm`)}
              {rxTile("OLT Rx 1310 nm", lastRx?.oltRx === null || lastRx?.oltRx === undefined ? "—" : `${fmt2(lastRx.oltRx)} dBm`)}
              {rxTile("Download", latest ? mbps(latest.inMbps) : "—")}
              {rxTile("Upload", latest ? mbps(latest.outMbps) : "—")}
            </div>
            <div className="mt-4 rounded-xl border border-subtle bg-subtle p-3">
              <CardHead title="Sinyal realtime" note={`${rxPoints.length} sampel · tiap ${LIVE_POLL_MS / 1000} detik`} />
              <RxLiveChart points={rxPoints} />
              <div className="mt-2 flex flex-wrap items-center gap-3 border-t pt-2 font-mono-num text-xs">
                <span className="flex items-center gap-1.5">
                  <span aria-hidden className="inline-block h-2.5 w-2.5 rounded-sm bg-fiber" />
                  ONU Rx
                </span>
                <span className="flex items-center gap-1.5">
                  <span aria-hidden className="inline-block h-2.5 w-2.5 rounded-sm bg-ink" />
                  OLT Rx
                </span>
              </div>
            </div>
            <div className="mt-3 rounded-xl border border-subtle bg-subtle p-3">
              <CardHead title="Trafik realtime" note={`${trafficPoints.length} sampel · tiap ${LIVE_POLL_MS / 1000} detik`} />
              <LiveChart points={trafficPoints} />
              {/* Urutan legenda dan baris mengikuti tile ringkasan dan
                  legenda grafik histori: download (cobalt) dulu, lalu upload. */}
              <div className="mt-2 flex flex-wrap items-center gap-3 border-t pt-2 font-mono-num text-xs">
                <span className="flex items-center gap-1.5">
                  <span aria-hidden className="inline-block h-2.5 w-2.5 rounded-sm bg-fiber" />
                  Download
                </span>
                <span className="flex items-center gap-1.5">
                  <span aria-hidden className="inline-block h-2.5 w-2.5 rounded-sm bg-ink" />
                  Upload
                </span>
              </div>
              <div className="mt-1.5 flex flex-col">
                <LiveRow dir="down" label="Kecepatan unduh" color="text-fiber"
                         speed={latest?.inMbps ?? null} max={liveMax?.in ?? null} />
                {/* out_octets = KELUAR dari ONU = upload pelanggan (schemas/onu_traffic.py). */}
                <LiveRow dir="up" label="Kecepatan unggah" color="text-ink"
                         speed={latest?.outMbps ?? null} max={liveMax?.out ?? null} />
              </div>
              {trafficError && (
                <p className="mt-2 text-xs text-down" role="alert">{trafficError}</p>
              )}
              <p className="mt-2 text-xs text-faint">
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
                      disabled={deviceBlocked} title={deviceBlocked ? blockedTitle : undefined}
                      onClick={() => onAction({ kind: "restore-factory" })}>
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
        <p className="mt-3 text-xs text-faint">
          Semua aksi membuat job ke OLT dan menunggu hasilnya. Setelan pabrik dan Hapus meminta ketik nomor seri sebagai konfirmasi.
        </p>
        {deviceBlocked && (
          <p className="mt-2 text-sm text-muted">
            {oltUnreachable(d)
              ? `OLT ${d.olt_name} tidak terjangkau: Reboot, Sinkron ulang, Setelan pabrik, dan Nonaktifkan belum dapat dijalankan. Pindah PON, Ganti ONU, dan Hapus tetap tersedia.`
              : "Status ONU belum diketahui: aksi perangkat belum dapat dijalankan sampai status terbaca. Pindah PON, Ganti ONU, dan Hapus tetap tersedia."}
          </p>
        )}
      </Section>  );
}
