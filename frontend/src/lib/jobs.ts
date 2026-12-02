import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, getToken, type Job } from "./api";

export const DONE = new Set(["success", "failed", "cancelled"]);

/** Label Indonesia status job (satu sumber untuk JobTrace dan popup
 *  diagnostik; nilai mentah backend tidak tampil ke operator). */
const JOB_STATUS_LABEL: Record<string, string> = {
  pending: "mengantre",
  running: "berjalan",
  success: "selesai",
  failed: "gagal",
  cancelled: "dibatalkan",
};

export function jobStatusLabel(status: string | null | undefined): string {
  if (!status) return "menunggu";
  return JOB_STATUS_LABEL[status] ?? status;
}

function invalidateFor(qc: QueryClient, job: Job) {
  qc.setQueryData(["jobs", job.id], job);
  if (!DONE.has(job.status)) return;
  qc.invalidateQueries({ queryKey: ["jobs"], exact: true });
  qc.invalidateQueries({ queryKey: ["dashboard"] });
  // Halaman Logs memakai queryKey ["logs", ...], jadi invalidate di sini supaya
  // log job yang selesai tidak menunggu refetch manual.
  qc.invalidateQueries({ queryKey: ["logs"] });
  if (job.onu_id !== null || job.job_type.includes("onu") || job.job_type === "sync_unconfigured"
      || job.job_type === "sync_olt_metrics") {
    qc.invalidateQueries({ queryKey: ["onus"] });
    qc.invalidateQueries({ queryKey: ["onu"] });
    qc.invalidateQueries({ queryKey: ["pending"] });
  }
  if (job.job_type.includes("vlan")) qc.invalidateQueries({ queryKey: ["vlans"] });
  if (job.job_type.includes("speed_profile")) qc.invalidateQueries({ queryKey: ["speed-profiles"] });
  if (job.olt_id !== null) {
    qc.invalidateQueries({ queryKey: ["olts"] });
    qc.invalidateQueries({ queryKey: ["pon-ports", job.olt_id] });
    // Kunci query OltDetail: ["olts", id, "interfaces"] dan ["olts", id, "vlans"].
    // Sebelumnya job VLAN/port selesai tidak me-refresh kedua tab itu.
    qc.invalidateQueries({ queryKey: ["olts", job.olt_id, "interfaces"] });
    qc.invalidateQueries({ queryKey: ["olts", job.olt_id, "vlans"] });
  }
}

/** One SSE connection for the whole app; finished jobs invalidate only related query keys.
 *  Mengembalikan `disconnected` supaya Layout bisa menampilkan indikator putus.
 *  Stream HANYA menerima token SSE sekali pakai (backend: POST /api/stream/jobs/token,
 *  berlaku 120 detik, satu koneksi): EventSource tidak bisa mengirim header, jadi
 *  token itu yang lewat query string — BUKAN token akses 8 jam. Karena token
 *  sekali pakai hangus saat dipakai, reconnect TIDAK boleh memakai ulang token
 *  lama (EventSource bawaan akan gagal 401): koneksi dikelola manual — tiap
 *  (re)koneksi meminta token baru dulu, lalu membuka EventSource baru. Bila
 *  token akses hilang (logout/401), koneksi berhenti. */
export function useJobStream() {
  const qc = useQueryClient();
  const [disconnected, setDisconnected] = useState(false);
  useEffect(() => {
    let stopped = false;
    let es: EventSource | null = null;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const connect = async () => {
      if (stopped || !getToken()) return;
      let sse: string;
      try {
        ({ token: sse } = await api<{ token: string }>("/api/stream/jobs/token", { method: "POST" }));
      } catch {
        // 401 ditangani api() (redirect login); jaringan gagal = coba lagi 3 detik.
        if (!stopped && getToken()) timer = setTimeout(connect, 3000);
        return;
      }
      if (stopped || !getToken()) return;
      es = new EventSource(`/api/stream/jobs?token=${encodeURIComponent(sse)}`);
      es.addEventListener("job", (e) => invalidateFor(qc, JSON.parse((e as MessageEvent).data)));
      es.onopen = () => setDisconnected(false);
      es.onerror = () => {
        es?.close();
        es = null;
        if (stopped || !getToken()) return;
        setDisconnected(true);
        timer = setTimeout(connect, 3000);
      };
    };
    void connect();
    return () => {
      stopped = true;
      if (timer) clearTimeout(timer);
      es?.close();
    };
  }, [qc]);
  return { disconnected };
}

/** Tracks one job until it finishes. SSE updates the cache; polling every 3s is the fallback.
 *  Polling BERHENTI bila query error (mis. 404/403): sebelumnya polling jalan selamanya
 *  dan menampilkan "menunggu" padahal job tidak akan pernah selesai. */
export function useJob(id: number | null) {
  return useQuery({
    queryKey: ["jobs", id],
    queryFn: () => api<Job>(`/api/jobs/${id}`),
    enabled: id !== null,
    retry: false,
    refetchInterval: (q) =>
      q.state.error || (q.state.data && DONE.has(q.state.data.status)) ? false : 3000,
  });
}
