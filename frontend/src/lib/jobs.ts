import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, getToken, type Job } from "./api";
import { jobToastTracker } from "./jobToast";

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

/** Job yang mengubah interface/VLAN OLT (enum backend app/models/job.py):
 *  hanya job ini yang boleh menginvalidasi query interfaces, karena
 *  query itu membaca live lewat sesi CLI. Job sinkron metrik berkala
 *  dan job lain tidak mengubah konfigurasi interface, jadi tidak
 *  boleh memicu baca CLI interfaces. */
const INTERFACE_JOBS = new Set(["create_vlan", "delete_vlan", "set_vlan_ports", "set_port_config"]);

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
    // Semua query ["olts", ...] (daftar, detail, vlans, sync-status)
    // diinvalidasi seperti dulu, kecuali interfaces: kunci itu hanya
    // untuk job pengubah interface/VLAN OLT ini (INTERFACE_JOBS),
    // karena membacanya membuka sesi CLI live ke perangkat.
    qc.invalidateQueries({
      predicate: (q) => {
        const k = q.queryKey;
        if (k[0] !== "olts") return false;
        if (k[2] === "interfaces") {
          return k[1] === job.olt_id && INTERFACE_JOBS.has(job.job_type);
        }
        return true;
      },
    });
    qc.invalidateQueries({ queryKey: ["pon-ports", job.olt_id] });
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
export function useJobStream(onJobDone?: (job: Job) => void) {
  const qc = useQueryClient();
  const [disconnected, setDisconnected] = useState(false);
  // Callback disimpan di ref supaya koneksi SSE tidak dibuat ulang tiap
  // render pemanggil; yang dipakai selalu callback terbaru.
  const onJobDoneRef = useRef(onJobDone);
  onJobDoneRef.current = onJobDone;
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
      es.addEventListener("job", (e) => {
        const job = JSON.parse((e as MessageEvent).data) as Job;
        invalidateFor(qc, job);
        // Toast hasil job diputuskan pemanggil (Layout, di dalam
        // ToastProvider) lewat pelacak jobToast: hanya job yang pernah
        // ditonton dan penontonnya sudah pergi yang jadi toast.
        if (DONE.has(job.status)) onJobDoneRef.current?.(job);
      });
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
  // Penonton job untuk pelacak toast: selama komponen ini terpasang,
  // hasil job tampil di tempatnya; sesudah dilepas, penyelesaian job
  // yang sama dilaporkan lewat toast oleh jembatan stream Layout.
  useEffect(() => {
    if (id === null) return;
    jobToastTracker.watch(id);
    return () => jobToastTracker.unwatch(id);
  }, [id]);
  const q = useQuery({
    queryKey: ["jobs", id],
    queryFn: () => api<Job>(`/api/jobs/${id}`),
    enabled: id !== null,
    retry: false,
    refetchInterval: (q) =>
      q.state.error || (q.state.data && DONE.has(q.state.data.status)) ? false : 3000,
  });
  // Selesai yang diketahui lewat polling selagi penonton terpasang
  // ditandai selesai di pelacak, supaya laporan stream yang tiba
  // sesudah penonton pergi tidak mengulanginya sebagai toast.
  const status = q.data?.status;
  useEffect(() => {
    if (q.data && status && DONE.has(status)) jobToastTracker.onJob(q.data);
  }, [q.data, status]);
  return q;
}
