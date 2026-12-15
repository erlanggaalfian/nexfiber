import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, getToken, type Job } from "./api";
import { jobIsDone, jobStatusIs, jobToastTracker } from "./jobToast";

export { jobIsDone, jobStatusIs };

/** Job masih berjalan untuk penontonan UI (putaran 287):
 *  satu definisi menggantikan pola jobId + isError + jobIsDone
 *  yang disalin di drawer dan tab OLT. Galat baca status
 *  melepas sibuk supaya permukaan tidak terkunci selamanya. */
export const isJobActive = (
  jobId: number | null,
  job: { isError: boolean; data?: { status: string } },
) => jobId !== null && !job.isError && !(job.data && jobIsDone(job.data.status));

/** Label Indonesia status job (satu sumber untuk JobTrace dan popup
 *  diagnostik; nilai mentah backend tidak tampil ke operator). */
const JOB_STATUS_LABEL: Record<string, string> = {
  pending: "queued",
  running: "running",
  success: "completed",
  failed: "failed",
  cancelled: "cancelled",
};

export function jobStatusLabel(status: string | null | undefined): string {
  /* Nilai dinilai hasil trim tanpa peka huruf (putaran 658):
     status kosong/spasi-saja lama tampil kosong polos sesudah
     "Job #id:" di JobLoading/JobTrace dan sebagai segmen
     kosong di kepala popup diagnostik, dan status bertepi
     spasi atau berhuruf besar lolos mentah melewati peta
     labelnya. Kosong sama dengan belum ada status: waiting. */
  const clean = (status ?? "").trim();
  if (!clean) return "waiting";
  return JOB_STATUS_LABEL[clean.toLowerCase()] ?? clean;
}

/** Job yang mengubah interface/VLAN OLT (enum backend app/models/job.py):
 *  hanya job ini yang boleh menginvalidasi query interfaces, karena
 *  query itu membaca live lewat sesi CLI. Job sinkron metrik berkala
 *  dan job lain tidak mengubah konfigurasi interface, jadi tidak
 *  boleh memicu baca CLI interfaces. */
const INTERFACE_JOBS = new Set(["create_vlan", "delete_vlan", "set_vlan_ports", "set_port_config"]);

/** Invalidasi digabung per jendela 700 ms (putaran 411): stream SSE
 *  me-replay ratusan job lama tiap koneksi dibuka, dan invalidasi per
 *  event membuat ratusan refetch dashboard/pending dalam hitungan
 *  detik sampai ERR_INSUFFICIENT_RESOURCES. Event selesai dikumpulkan,
 *  lalu kunci yang sama diinvalidasi sekali per jendela; data job per
 *  id tetap ditulis seketika supaya penonton job tidak tertunda. */
function createInvalidator(qc: QueryClient) {
  let pending: Job[] = [];
  let timer: ReturnType<typeof setTimeout> | null = null;
  const flush = () => {
    timer = null;
    const jobs = pending;
    pending = [];
    if (jobs.length === 0) return;
    qc.invalidateQueries({ queryKey: ["jobs"], exact: true });
    qc.invalidateQueries({ queryKey: ["dashboard"] });
    // Halaman Logs memakai queryKey ["logs", ...], jadi invalidate di sini supaya
    // log job yang selesai tidak menunggu refetch manual.
    qc.invalidateQueries({ queryKey: ["logs"] });
    if (jobs.some((job) => job.onu_id !== null || job.job_type.includes("onu")
        || job.job_type === "sync_unconfigured" || job.job_type === "sync_olt_metrics")) {
      qc.invalidateQueries({ queryKey: ["onus"] });
      qc.invalidateQueries({ queryKey: ["onu"] });
      qc.invalidateQueries({ queryKey: ["pending"] });
    }
    if (jobs.some((job) => job.job_type.includes("vlan"))) {
      qc.invalidateQueries({ queryKey: ["vlans"] });
    }
    if (jobs.some((job) => job.job_type.includes("speed_profile"))) {
      qc.invalidateQueries({ queryKey: ["speed-profiles"] });
    }
    const oltIds = new Set(jobs.map((job) => job.olt_id).filter((id) => id !== null));
    if (oltIds.size > 0) {
      const interfaceOltIds = new Set(
        jobs.filter((job) => INTERFACE_JOBS.has(job.job_type)).map((job) => job.olt_id));
      // Semua query ["olts", ...] (daftar, detail, vlans, sync-status)
      // diinvalidasi seperti dulu, kecuali interfaces: kunci itu hanya
      // untuk job pengubah interface/VLAN OLT ini (INTERFACE_JOBS),
      // karena membacanya membuka sesi CLI live ke device.
      qc.invalidateQueries({
        predicate: (q) => {
          const k = q.queryKey;
          if (k[0] !== "olts") return false;
          if (k[2] === "interfaces") return interfaceOltIds.has(k[1] as number);
          return true;
        },
      });
      for (const oltId of oltIds) {
        qc.invalidateQueries({ queryKey: ["pon-ports", oltId] });
      }
    }
  };
  return {
    push(job: Job) {
      qc.setQueryData(["jobs", job.id], job);
      if (!jobIsDone(job.status)) return;
      pending.push(job);
      if (timer === null) timer = setTimeout(flush, 700);
    },
    dispose() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending = [];
    },
  };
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
    const invalidator = createInvalidator(qc);
    const connect = async () => {
      if (stopped || !getToken()) return;
      let sse: string;
      try {
        ({ token: sse } = await api<{ token: string }>("/api/stream/jobs/token", { method: "POST" }));
      } catch {
        // 401 ditangani api() (redirect login); network gagal = coba lagi 3 detik.
        if (!stopped && getToken()) timer = setTimeout(connect, 3000);
        return;
      }
      if (stopped || !getToken()) return;
      es = new EventSource(`/api/stream/jobs?token=${encodeURIComponent(sse)}`);
      es.addEventListener("job", (e) => {
        const job = JSON.parse((e as MessageEvent).data) as Job;
        invalidator.push(job);
        // Toast hasil job diputuskan pemanggil (Layout, di dalam
        // ToastProvider) lewat pelacak jobToast: hanya job yang pernah
        // ditonton dan penontonnya sudah pergi yang jadi toast.
        if (jobIsDone(job.status)) onJobDoneRef.current?.(job);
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
      invalidator.dispose();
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
      q.state.error || (q.state.data && jobIsDone(q.state.data.status)) ? false : 3000,
  });
  // Selesai yang diketahui lewat polling selagi penonton terpasang
  // ditandai selesai di pelacak, supaya laporan stream yang tiba
  // sesudah penonton pergi tidak mengulanginya sebagai toast.
  const status = q.data?.status;
  useEffect(() => {
    if (q.data && status && jobIsDone(status)) jobToastTracker.onJob(q.data);
  }, [q.data, status]);
  return q;
}

/** Job "Save configuration" OLT ditonton sampai selesai
 *  (putaran 283): tombol pemicu tetap sibuk selama job
 *  perangkat berjalan, dan 409 ber-active_job_id mengadopsi
 *  job aktif itu alih-alih mengaku gagal. Satu hook untuk
 *  kepala Detail OLT dan tab Advanced. */
export function useSaveOltConfig(oltId: number, onQueued?: () => void) {
  /* Job ditandai OLT pemiliknya: halaman Detail OLT tidak
     dipasang ulang saat id rute berubah, jadi jobId polos lama
     membuat tombol OLT berikutnya sibuk dan banner gagal job
     OLT sebelumnya tampil di OLT yang salah (putaran 285).
     Mutasi membawa oltId sebagai variabel supaya hasil yang
     mendarat sesudah pindah OLT tidak menempel ke OLT baru. */
  const [watched, setWatched] = useState<{ oltId: number; jobId: number } | null>(null);
  const m = useMutation({
    mutationFn: (id: number) => api<{ job_id: number }>(`/api/olts/${id}/save-config`, { method: "POST" }),
    onSuccess: (r, id) => { setWatched({ oltId: id, jobId: r.job_id }); onQueued?.(); },
    onError: (e, id) => {
      if (e instanceof ApiError && e.activeJobId !== undefined) setWatched({ oltId: id, jobId: e.activeJobId });
    },
  });
  const jobId = watched?.oltId === oltId ? watched.jobId : null;
  const job = useJob(jobId);
  const jobActive = isJobActive(jobId, job);
  const mine = m.variables === oltId;
  const adopted = mine && m.isError && m.error instanceof ApiError && m.error.activeJobId !== undefined;
  const errorText = jobStatusIs(job.data?.status, "failed")
    ? (job.data!.error_message ?? "the save job failed")
    : mine && m.isError && !adopted ? m.error.message
      : job.isError ? job.error.message : null;
  return {
    start: () => m.mutate(oltId),
    busy: (mine && m.isPending) || jobActive,
    errorText,
    reset: () => { setWatched(null); m.reset(); },
  };
}
