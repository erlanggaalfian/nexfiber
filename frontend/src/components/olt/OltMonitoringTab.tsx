import { ArrowClockwise } from "@phosphor-icons/react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { JobTrace } from "../crud";
import { Bar, Panel } from "../data";
import { Button } from "../ui/button";
import { api, type OltDetail as Detail } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { DONE, useJob } from "../../lib/jobs";
import { TabHead } from "./TabHead";
import { OltPonTable } from "./OltPonTable";
import { fmtUptime, pct } from "./oltFormat";

/** Satu angka besar + bar, pola sama dengan sel Dashboard (DESIGN 12.2). */
function Metric({ label, value, fill }: { label: string; value: string; fill?: number | null }) {
  const width = fill === null || fill === undefined ? 0 : Math.min(Math.max(fill, 0), 100);
  const tone = width >= 90 ? "bg-down" : width >= 75 ? "bg-warn" : "bg-fiber";
  return (
    <div className="bg-surface p-4 sm:p-5">
      <p className="text-xxs font-medium uppercase tracking-wider text-muted">{label}</p>
      <p className="font-mono-num text-metric font-semibold">{value}</p>
      {fill !== undefined && (
        <Bar pct={width} tone={tone} className="mt-1 w-full" />
      )}
    </div>
  );
}

/** Tab Monitoring Detail OLT: strip metrik, tabel port PON, refresh metrik. */
export function OltMonitoringTab({ d, oltId }: { d: Detail; oltId: number }) {
  const { isManager } = useAuth();
  const qc = useQueryClient();
  // Pola sama dengan PortsDrawer: simpan job_id, tampilkan JobTrace, dan
  // refresh detail HANYA saat job SELESAI — sebelumnya job_id dibuang di
  // onSuccess dan refresh.error tidak pernah dirender, jadi gagal refresh
  // tidak terlihat di tab ini.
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
  return (
    <>
      <TabHead title="Monitoring" action={isManager ? (
        <Button size="sm" onClick={() => refresh.mutate()} disabled={refresh.isPending}>
          <ArrowClockwise size={14} /> Refresh
        </Button>
      ) : undefined} />
      <div className="stagger mb-3 grid grid-cols-2 gap-px overflow-hidden rounded-2xl border border-subtle bg-line lg:grid-cols-4">
        <Metric label="CPU" value={pct(d.cpu_pct)} fill={d.cpu_pct} />
        <Metric label="RAM" value={pct(d.ram_pct)} fill={d.ram_pct} />
        <Metric
          label="Suhu"
          value={d.temperature_c === null ? "—" : `${Number(d.temperature_c).toFixed(0)}°C`}
        />
        <Metric label="Uptime" value={fmtUptime(d.uptime_seconds)} />
      </div>
      <OltPonTable ports={d.pon_ports} />
      {refresh.isError && (
        <Panel title="Refresh gagal">
          <p className="text-down">{refresh.error.message}</p>
        </Panel>
      )}
      <JobTrace jobId={jobId} />
      {d.last_error && (
        <Panel title="Kesalahan terakhir">
          <p className="text-down">{d.last_error}</p>
        </Panel>
      )}
    </>
  );
}
