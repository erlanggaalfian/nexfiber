import { ArrowClockwise } from "@phosphor-icons/react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { JobTrace } from "../crud";
import { Bar, Panel, fmt1, nf } from "../data";
import { StatusBadge } from "../ui/StatusBadge";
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
  const tone = width >= 90 ? "bg-down" : width >= 75 ? "bg-warn" : "bg-brand";
  return (
    <div className="flex flex-col rounded-card border border-subtle bg-surface p-5 shadow-card sm:p-6">
      <p className="text-xxs font-semibold uppercase tracking-wider text-muted">{label}</p>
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
  // Tombol mati selama job perbarui berjalan, bukan hanya saat permintaan
  // terkirim: klik berulang tidak menumpuk job yang sama.
  const jobBusy = jobId !== null && !(job.data && DONE.has(job.data.status));
  return (
    <>
      <TabHead title="Monitoring" action={isManager ? (
        <Button onClick={() => refresh.mutate()} disabled={refresh.isPending || jobBusy} busy={refresh.isPending || jobBusy}>
          <ArrowClockwise size={14} aria-hidden /> Perbarui metrik
        </Button>
      ) : undefined} />
      <div className="stagger mb-4 grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Metric label="CPU" value={pct(d.cpu_pct)} fill={d.cpu_pct} />
        <Metric label="RAM" value={pct(d.ram_pct)} fill={d.ram_pct} />
        <Metric
          label="Suhu"
          value={d.temperature_c === null ? "—" : `${Number(d.temperature_c).toFixed(0)}°C`}
          note={d.temperature_c === null ? "belum terbaca pada sinkron terakhir" : "suhu perangkat saat sinkron terakhir"}
        />
        <Metric label="Uptime" value={fmtUptime(d.uptime_seconds)} note={d.uptime_seconds === null ? "belum terbaca pada sinkron terakhir" : "tanpa restart perangkat"} mono={false} />
      </div>
      <Panel title="Status ONU" className="mb-4">
        {statusRows.length === 0 ? (
          <p className="text-sm text-muted">Belum ada ONU terdaftar di OLT ini.</p>
        ) : (
          <ul className="grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2">
            {statusRows.map(([status, count], i) => (
              // Garis pemisah mengikuti baris grid, bukan item: satu kolom
              // di mobile (semua kecuali terakhir), dua kolom mulai sm
              // (seluruh baris yang masih punya baris di bawahnya bergaris,
              // baris terakhir tidak). Aturan per item lama membuat garis
              // hanya separuh lebar saat jumlah status ganjil: sel kanan
              // baris pertama kehilangan garisnya. Item terakhir pada
              // jumlah ganjil membentang dua kolom supaya hitungannya
              // sejajar tepi kanan kartu, bukan berhenti di tengah.
              <li key={status} className={`flex items-center justify-between gap-3 border-subtle py-2 ${i === statusRows.length - 1 ? "" : "border-b"} ${i < (Math.ceil(statusRows.length / 2) - 1) * 2 ? "sm:border-b" : "sm:border-b-0"} ${statusRows.length % 2 === 1 && i === statusRows.length - 1 ? "sm:col-span-2" : ""}`}>
                <StatusBadge status={status} withLabel />
                <span className="font-mono-num text-sm font-semibold whitespace-nowrap text-ink">
                  {nf.format(count)}
                  {statusTotal > 0 && <span className="font-normal text-muted"> · {fmt1((count / statusTotal) * 100)}%</span>}
                </span>
              </li>
            ))}
          </ul>
        )}
      </Panel>
      {refresh.isError && (
        <Panel title="Perbarui metrik gagal" className="mb-4" action={isManager ? (
          <Button size="sm" variant="secondary" onClick={() => refresh.mutate()} disabled={refresh.isPending || jobBusy} busy={refresh.isPending || jobBusy}>Coba lagi</Button>
        ) : undefined}>
          <p className="text-down">{refresh.error.message}</p>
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
