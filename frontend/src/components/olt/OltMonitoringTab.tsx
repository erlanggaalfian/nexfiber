import { ArrowClockwise } from "@phosphor-icons/react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { JobTrace } from "../crud";
import { Bar, Panel, fmt1, fmtAgo, fmtDateTime, loadTone, nf, statusDot, statusLabel } from "../data";
import { StatusBadge } from "../ui/StatusBadge";
import { kpiLabel } from "../ui/KpiCard";
import { Button } from "../ui/button";
import { api, type OltDetail as Detail } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { DONE, useJob } from "../../lib/jobs";
import { TabHead } from "./TabHead";
import { fmtUptime, pct } from "./oltFormat";

/** Satu kartu metrik: angka besar + bar, pola kartu KPI halaman ini.
 *  Bantalan, ukuran angka, dan baris bawah menempel dasar mengikuti
 *  KpiCard di kepala Detail OLT (p-5 sm:p-6, text-xl sm:text-kpi,
 *  konteks mt-auto) supaya dua baris kartu metrik di halaman yang sama
 *  terasa satu keluarga. Kartu tanpa bar membawa catatan kecil supaya
 *  tinggi isi sejajar kartu berbar di baris yang sama. */
function Metric({ label, value, fill, note, mono = true }: { label: string; value: string; fill?: number | null; note?: string; mono?: boolean }) {
  const width = fill === null || fill === undefined ? 0 : Math.min(Math.max(fill, 0), 100);
  const tone = loadTone(width);
  return (
    <div className="flex flex-col rounded-card border border-subtle bg-surface p-5 shadow-card sm:p-6">
      <p className={kpiLabel}>{label}</p>
      {/* Nilai panjang (uptime "211 hari 20 jam") memakai ukuran lebih
          kecil supaya tidak membungkus kata per kata di kartu mobile. */}
      <p className={`mt-3 font-semibold text-ink ${mono ? "font-mono-num" : ""} ${value.length > 10 ? "text-xl leading-snug" : "text-xl sm:text-kpi"}`}>{value}</p>
      <div className="mt-auto pt-3">
        {fill !== undefined && fill !== null ? (
          <Bar pct={width} tone={tone} className="w-full" />
        ) : fill === null ? (
          // Tanpa bacaan bar kosong terbaca sebagai 0 persen; keadaan
          // jujurnya catatan seperti kartu Suhu dan Uptime.
          <p className="text-xs text-muted">belum terbaca pada sinkron terakhir</p>
        ) : note ? (
          <p className="text-xs text-muted">{note}</p>
        ) : null}
      </div>
    </div>
  );
}

/** Tab Monitoring Detail OLT: metrik kesehatan, distribusi status ONU,
 *  dan refresh metrik. Tabel port PON kini tabnya sendiri. */
export function OltMonitoringTab({ d, oltId }: { d: Detail; oltId: number }) {
  const { isManager } = useAuth();
  const qc = useQueryClient();
  const [jobId, setJobId] = useState<number | null>(null);
  const refresh = useMutation({
    mutationFn: () => api<{ job_id: number }>(`/api/olts/${oltId}/refresh-metrics`, { method: "POST" }),
    onSuccess: (r) => setJobId(r.job_id),
  });
  const job = useJob(jobId);
  useEffect(() => {
    if (jobId !== null && job.data && DONE.has(job.data.status)) {
      qc.invalidateQueries({ queryKey: ["olts", oltId, "detail"] });
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const statusRows = Object.entries(d.onu_by_status).sort((a, b) => b[1] - a[1]);
  // Pangsa per status dari jumlah baris status itu sendiri, supaya
  // persen selalu menjumlah ke total yang ditampilkan daftar ini.
  const statusTotal = statusRows.reduce((sum, [, count]) => sum + count, 0);
  // Kesegaran metrik per sumber: cap CLI dan SNMP bisa berbeda umur,
  // jadi kartu Sinkron metrik menyebut keduanya, bukan satu waktu
  // gabungan yang menyembunyikan sumber yang tertinggal.
  const healthTimes = [d.health_cli_at, d.health_snmp_at].filter((t): t is string => !!t);
  const healthLatest = healthTimes.length > 0
    ? healthTimes.reduce((a, b) => (new Date(a).getTime() >= new Date(b).getTime() ? a : b))
    : d.last_sync_at;
  const healthNote = d.health_cli_at || d.health_snmp_at
    ? `CLI ${fmtAgo(d.health_cli_at ?? null)} · SNMP ${fmtAgo(d.health_snmp_at ?? null)}`
    : healthLatest ? "sinkron terakhir perangkat" : "belum pernah tersinkron";
  // Tombol mati selama job perbarui berjalan, bukan hanya saat permintaan
  // terkirim: klik berulang tidak menumpuk job yang sama.
  // Status job gagal dibaca tidak boleh membuat tombol Perbarui
  // sibuk selamanya: JobTrace menampilkan galatnya dan tombol
  // hidup lagi untuk coba ulang (pola diagRunning Detail ONU).
  const jobBusy = jobId !== null && !job.isError && !(job.data && DONE.has(job.data.status));
  return (
    <>
      <TabHead title="Monitoring" action={isManager ? (
        <Button onClick={() => refresh.mutate()} disabled={refresh.isPending || jobBusy} busy={refresh.isPending || jobBusy}>
          <ArrowClockwise size={14} aria-hidden /> Perbarui metrik
        </Button>
      ) : undefined} />
      {/* Suhu tidak diulang di sini: kartu KPI Suhu di kepala halaman
          sudah menampilkan nilai dan waktu sinkronnya di semua tab.
          Kartu keempat Monitoring adalah kesegaran metrik per sumber,
          info yang belum tampil di kepala. */}
      <div className="stagger mb-4 grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Metric label="CPU" value={pct(d.cpu_pct)} fill={d.cpu_pct} />
        <Metric label="RAM" value={pct(d.ram_pct)} fill={d.ram_pct} />
        <Metric label="Uptime" value={fmtUptime(d.uptime_seconds)} note={d.uptime_seconds === null ? "belum terbaca pada sinkron terakhir" : "tanpa restart perangkat"} mono={false} />
        {/* Waktu persis terlihat, relatif per sumber di catatan:
            relatif saja menghilangkan jam sinkron terakhir yang
            ditelusuri operator saat metrik terasa basi. */}
        <Metric label="Sinkron metrik" value={healthLatest ? fmtDateTime(healthLatest) : "—"} note={healthNote} />
      </div>
      <Panel title="Status ONU" className="mb-4">
        {statusRows.length === 0 ? (
          <p className="text-sm text-muted">Belum ada ONU terdaftar di OLT ini.</p>
        ) : (
          <>
            {/* Distribusi, bukan pengulangan KPI kepala: bar bertumpuk
                menunjukkan pangsa tiap status, ubin di bawahnya
                menyebut hitungan dan persennya. Nada segmen mengikuti
                peta status kanonik, kecuali keluarga down dibedakan
                intensitasnya: LOS (kabel putus, butuh tindakan lapangan)
                merah penuh, Dying Gasp dan Mati listrik merah setengah.
                Tanpa pembeda ini segmen Dying Gasp dan LOS menyatu jadi
                satu balok merah yang terbaca seolah semua kritis setara
                LOS (tangkapan putaran 47). Ubin di bawah tetap legenda
                hitungannya, urutan segmen sama dengan urutan ubin. */}
            <div className="flex h-[14px] gap-[3px] overflow-hidden rounded-md bg-sunken" role="img"
                 aria-label={`Distribusi status ONU dari ${nf.format(statusTotal)} ONU: ${statusRows.filter(([, c]) => c > 0).map(([s, c]) => `${statusLabel(s)} ${nf.format(c)}${statusTotal > 0 ? ` (${fmt1((c / statusTotal) * 100)}%)` : ""}`).join(", ")}`}>
              {statusRows.filter(([, count]) => count > 0).map(([status, count]) => (
                <div key={status}
                     className={`h-full ${status === "dying_gasp" || status === "power_off" ? "bg-down/50" : statusDot(status)}`}
                     title={`${statusLabel(status)}: ${nf.format(count)} ONU${statusTotal > 0 ? ` (${fmt1((count / statusTotal) * 100)}%)` : ""}`}
                     style={{ width: `${statusTotal > 0 ? (count / statusTotal) * 100 : 0}%`, minWidth: 3 }} />
              ))}
            </div>
            {/* Ubin fleksibel: baris terakhir meregang memenuhi lebar,
                jadi jumlah status berapa pun tidak menyisakan sel
                grid kosong seperti daftar dua kolom sebelumnya. */}
            <ul className="mt-4 flex flex-wrap gap-3">
              {statusRows.map(([status, count]) => (
                <li key={status} className="min-w-[180px] flex-1 rounded-xl bg-sunken px-4 py-4">
                  <StatusBadge status={status} withLabel />
                  <p className="mt-2 font-mono-num text-sm font-semibold whitespace-nowrap text-ink">
                    {nf.format(count)}
                    {statusTotal > 0 && <span className="font-normal text-muted"> · {fmt1((count / statusTotal) * 100)}%</span>}
                  </p>
                </li>
              ))}
            </ul>
          </>
        )}
      </Panel>
      {refresh.isError && (
        <Panel title="Perbarui metrik gagal" className="mb-4" action={isManager ? (
          <Button size="sm" variant="secondary" aria-label="Coba lagi memperbarui metrik" onClick={() => refresh.mutate()} disabled={refresh.isPending || jobBusy} busy={refresh.isPending || jobBusy}>Coba lagi</Button>
        ) : undefined}>
          <p className="text-down" role="alert">{refresh.error.message}</p>
        </Panel>
      )}
      <JobTrace jobId={jobId} />
      {d.last_error && (
        <Panel title="Kesalahan terakhir" className="mt-4">
          <p className="text-down">{d.last_error}</p>
        </Panel>
      )}
    </>
  );
}
