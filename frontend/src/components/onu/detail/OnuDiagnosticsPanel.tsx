/** Panel diagnostik Detail ONU (Tahap 2A): section `Diagnostik` (hasil
 *  diagnostik, running config, panel LIVE) + section `Aksi ONU`.
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx`. `OnuActionsCard` tinggal di
 *  berkas ini karena ia satu kelompok operasi dengan diagnostik (tombol yang
 *  sama-sama membuat job ke perangkat); urutan tampil di halaman tidak berubah
 *  (Aksi tetap section terakhir, setelah Layanan Tambahan). Polling/SSE dan job
 *  tetap seperti semula: komponen ini hanya merender, state job tinggal di halaman.
 */
import { ArrowDown, ArrowUp, Gear } from "@phosphor-icons/react";
import type { UseQueryResult } from "@tanstack/react-query";
import { Button } from "../../ui/button";
import { fmtDateTime } from "../../data";
import { TitleIcon } from "../icons";
import type { OnuModalState } from "../modals/OnuActionModals";
import type { OnuLog } from "../../../lib/api";
import type { TrafficPoint } from "../../../lib/traffic";
import {
  axisTick, CardHead, LastLogPopover, mbps, niceTop, Section, TRAFFIC_MS,
} from "./shared";
import type { DetailWithVlans } from "./shared";

/** View diagnostik = isi body `POST /api/onus/{sn}/diagnostics` (kontrak backend sibling). */
export type DiagView = "status" | "running" | "software";

export const DIAG_LABEL: Record<DiagView, string> = {
  status: "Get Status",
  running: "Show running-config",
  software: "SW info",
};

/** Grafik trafik LIVE: dua polyline dari delta counter nyata, sumbu Y Mbps berskala otomatis
 *  seperti acuan (puncak dibulatkan ke atas ke langkah yang rapi). Tidak pernah menggambar
 *  nilai karangan — selama sampel belum cukup yang tampil adalah keterangan, bukan garis nol. */
function LiveChart({ points }: { points: TrafficPoint[] }) {
  if (points.length < 2) {
    return (
      <p className="py-10 text-center text-muted">
        Mengambil sampel counter dari OLT setiap {TRAFFIC_MS / 1000} detik. Butuh dua sampel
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
      if (i > 0 && points[i].t - points[i - 1].t > 2 * TRAFFIC_MS) {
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
        {[...ticks].reverse().map((t, i) => <span key={i}>{axisTick(t)}</span>)}
      </div>
      <div className="min-w-0 grow rounded-lg bg-surface p-1">
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="h-40 w-full" role="img"
             aria-label={`Grafik trafik LIVE, ${points.length} sampel, puncak ${peak.toFixed(2)} Mbps`}>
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
        <p className="mt-1.5 flex justify-between px-1 font-mono-num text-[11px] text-faint">
          <span>Mbps</span><span>{range}</span>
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
      {cell("Max", max === null ? "—" : mbps(max))}
      {cell("Pps", "—")}
      {cell("Avg size", "—")}
    </div>
  );
}

export function OnuDiagnosticsPanel(
  { live, onToggleLive, diagView, diagRunView, diagJobId, diagStatus, diagSecs,
    diagMsg, diagQueueMsg, diagRunning, diagText, diagOutput, isManager, onRunDiag,
    trafficPoints, trafficError, latest, liveMax }:
  {
    live: boolean; onToggleLive: () => void;
    diagView: DiagView | null; diagRunView: DiagView | null; diagJobId: number | null;
    diagStatus: string | null; diagSecs: number; diagMsg: string; diagQueueMsg: string;
    diagRunning: boolean; diagText: string; diagOutput: string;
    isManager: boolean; onRunDiag: (view: DiagView) => void;
    trafficPoints: TrafficPoint[]; trafficError: string | null;
    latest: TrafficPoint | null; liveMax: { out: number; in: number } | null;
  },
) {
  // Header Diagnostik sengaja tetap <h2> literal gaya mock pemilik (judul + sub
  // di kolom 140px kiri), bukan SectionHeader/SectionHead yang tak punya
  // subjudul — dijaga tests/onu-detail.check.mjs.
  return (
      <section id="diagnostik" className="entrance scroll-mt-14 rounded-xl border border-subtle bg-surface p-4 sm:p-5">
        <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
          <div className="lg:w-[140px] lg:shrink-0">
            <h2 className="flex items-center gap-1.5 text-lg font-semibold text-ink"><TitleIcon title="Diagnostik" />Diagnostik</h2>
            <p className="mt-0.5 text-xs text-faint">Operasi & status live</p>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-3 grow">
            <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap sm:items-center sm:gap-1.5">
              <div className="grid grid-cols-2 gap-2 [&>*:last-child:nth-child(odd)]:col-span-2 sm:flex sm:flex-wrap sm:gap-1.5">
                <Button className="min-h-11 w-full lg:min-h-0 lg:w-auto" size="sm" variant="fiber"
                        onClick={() => onRunDiag("status")} disabled={diagRunning}>
                  {DIAG_LABEL.status}{diagRunning && diagRunView === "status" ? " ..." : ""}
                </Button>
                {/* Running-config utuh memuat nilai konfigurasi sensitif: tombolnya hanya dirender
                    untuk admin/superadmin, dan backend tetap menolak role lain (403). */}
                {isManager && (
                  <Button className="min-h-11 w-full lg:min-h-0 lg:w-auto" size="sm" variant="secondary"
                          onClick={() => onRunDiag("running")} disabled={diagRunning}>
                    {DIAG_LABEL.running}{diagRunning && diagRunView === "running" ? " ..." : ""}
                  </Button>
                )}
                <Button className="min-h-11 w-full lg:min-h-0 lg:w-auto" size="sm" variant="secondary"
                        onClick={() => onRunDiag("software")} disabled={diagRunning}>
                  {DIAG_LABEL.software}{diagRunning && diagRunView === "software" ? " ..." : ""}
                </Button>
              </div>
              <div className="grid grid-cols-2 gap-2 [&>*:last-child:nth-child(odd)]:col-span-2 sm:ml-auto sm:flex sm:items-center sm:gap-1.5">
                {/* Tombol TR-069 ada di acuan, tapi Nexfiber belum punya ACS internal
                    (DECISIONS.md): dirender MATI dengan alasan yang jelas, bukan tombol yang
                    menembak endpoint karangan. */}
                <Button className="min-h-11 w-full lg:min-h-0 lg:w-auto" size="sm" variant="secondary" disabled
                        title="Butuh profil ACS/TR-069 internal yang belum ada di Nexfiber">
                TR-069
              </Button>
                {diagView && diagOutput && !diagRunning && (
                  <Button className="min-h-11 w-full lg:min-h-0 lg:w-auto" size="sm" variant="quiet"
                          onClick={() => navigator.clipboard?.writeText(diagOutput)}>
                    Salin
                  </Button>
                )}
                <Button className={`min-h-11 w-full lg:min-h-0 lg:w-auto ${live ? "bg-sunken" : ""}`} size="sm"
                        variant="secondary" aria-pressed={live}
                        onClick={onToggleLive}>
                  <Gear size={13} aria-hidden />
                  LIVE
                </Button>
              </div>
            </div>
          </div>
        </div>
            {diagMsg && (
              <p className="mt-2 text-sm text-warn" role="status">{diagMsg}</p>
            )}
            {/* Alasan antrean dari backend (mis. sesi CLI OLT sedang dipakai): tampil
                hanya saat job masih pending, supaya penantian ada penjelasannya. */}
            {diagQueueMsg && (
              <p className="mt-2 text-sm text-warn" role="status">{diagQueueMsg}</p>
            )}
            {/* Panel realtime HANYA saat LIVE aktif (acuan screenshot ke-2): grafik Mbps +
                dua baris ringkasan arah. Saat LIVE mati panel ini TIDAK dirender sama sekali. */}
            {live && (
              <div className="entrance mt-3 rounded-xl border border-subtle bg-subtle p-3">
                <CardHead title="LIVE traffic"
                          note={`${trafficPoints.length} sampel · tiap ${TRAFFIC_MS / 1000}s`} />
                <LiveChart points={trafficPoints} />
                <div className="mt-2 flex flex-wrap items-center gap-3 border-t pt-2 font-mono-num text-xs">
                  <span className="flex items-center gap-1.5">
                    <span aria-hidden className="inline-block h-2.5 w-2.5 rounded-sm bg-ink" />
                    Upload
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span aria-hidden className="inline-block h-2.5 w-2.5 rounded-sm bg-fiber" />
                    Download
                  </span>
                </div>
                <div className="mt-1.5 flex flex-col">
                  {/* out_octets = KELUAR dari ONU = upload pelanggan (schemas/onu_traffic.py). */}
                  <LiveRow dir="up" label="Kecepatan upload" color="text-ink"
                           speed={latest?.outMbps ?? null} max={liveMax?.out ?? null} />
                  <LiveRow dir="down" label="D Speed" color="text-fiber"
                           speed={latest?.inMbps ?? null} max={liveMax?.in ?? null} />
                </div>
                {trafficError && <p className="mt-2 text-xs text-down">{trafficError}</p>}
                <p className="mt-2 text-xs text-faint">
                  Pps dan Avg size butuh counter PAKET per-ONU yang belum ada di kontrak
                  backend (hanya octet yang dikirim), jadi keduanya tampil "—".
                </p>
              </div>
            )}
            {(diagView || diagRunning) && (
              <>
                <p className="mt-2 font-mono-num text-xs text-muted">
                  {DIAG_LABEL[diagRunView ?? diagView ?? "status"]}
                  {diagJobId !== null && ` · job #${diagJobId}`}
                  {diagStatus && ` · ${diagStatus}`}
                  {diagRunning && ` · ${diagSecs}s`}
                </p>
                <pre className="mt-1.5 max-h-[32rem] overflow-auto rounded-sm bg-sunken p-3 font-mono-num text-xs whitespace-pre">
                  {diagText}
                </pre>
              </>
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
  return (
      <Section label="Aksi ONU" card id="aksi-onu" action={<LastLogPopover query={logs} serial={d.serial_number} />}>
        <div className="grid gap-3 lg:grid-cols-2">
          <div className="flex flex-col justify-between rounded-lg bg-sunken/20 p-3.5">
            <div>
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-muted">Aksi Operasional</span>
                <span className="font-mono-num text-xs text-faint">Rutin &amp; sinkronisasi</span>
              </div>
              <p className="mb-3 text-xs text-faint">
                Tindakan pemeliharaan standar tanpa menghapus profil langganan pelanggan.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2 border-t border-line/60 pt-2"
                 aria-label="Aksi operasional">
              {/* Reboot / Resync config = aksi berbahaya: varian destructive (rose),
                  bukan primary — amber bukan lagi warna aksi berbahaya (§15.8,
                  membalik §15.2 #1). */}
              <Button className="min-h-11 grow sm:grow-0" size="sm" variant="destructive"
                      onClick={() => onAction({ kind: "reboot" })}>
                Reboot
              </Button>
              <Button className="min-h-11 grow sm:grow-0" size="sm" variant="destructive"
                      onClick={() => onAction({ kind: "resync-config" })}>
                Resync config
              </Button>
              {isManager && (
                <Button className="min-h-11 grow sm:grow-0" size="sm" variant="secondary"
                        onClick={() => onAction({ kind: "move" })}>
                  Pindah PON
                </Button>
              )}
            </div>
          </div>
          <div className="flex flex-col justify-between rounded-lg border border-down p-3.5">
            <div>
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-down">Aksi Destruktif</span>
                <span className="rounded border border-down px-1.5 py-0.5 text-xs font-semibold text-down">
                  Zona Kritis
                </span>
              </div>
              <p className="mb-3 text-xs text-faint">
                Operasi dapat memutus layanan Internet dan mereset konfigurasi ONU.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2 border-t border-line/60 pt-2"
                 aria-label="Aksi destruktif">
              <Button className="min-h-11 grow sm:grow-0" size="sm"
                      variant={d.admin_state === "disabled" ? "secondary" : "danger"}
                      onClick={() => onAction({ kind: d.admin_state === "disabled" ? "enable" : "disable" })}>
                {d.admin_state === "disabled" ? "Aktifkan ONU" : "Nonaktifkan ONU"}
              </Button>
              {isManager && (
                <Button className="min-h-11 grow sm:grow-0" size="sm" variant="danger"
                        onClick={() => onAction({ kind: "restore-factory" })}>
                  Restore default
                </Button>
              )}
              {isManager && (
                <Button className="min-h-11 grow sm:grow-0" size="sm" variant="danger"
                        onClick={() => onAction({ kind: "delete" })}>
                  Hapus
                </Button>
              )}
            </div>
          </div>
        </div>
      </Section>  );
}
