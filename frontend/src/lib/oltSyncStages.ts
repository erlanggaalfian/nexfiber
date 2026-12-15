/** Bentuk data + hitungan progres sinkron OLT, tanpa import apa pun supaya bisa
 *  diuji langsung oleh `node frontend/tests/olt-sync.check.mjs`. Hook React-nya di oltSync.ts.
 *
 *  Mengikuti kontrak backend `OltSyncStatus`/`OltSyncStage` (backend/app/schemas/olt.py)
 *  dan rantai tahap `olt_onboarding.STAGES`.
 */
export type SyncStageStatus = "pending" | "running" | "success" | "failed" | "skipped";
export type SyncState = "pending" | "running" | "success" | "failed";

export type OltSyncStage = {
  key: string;
  label: string;
  status: SyncStageStatus;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  count: number | null;
  job_id: number | null;
};

export type OltSyncStatus = {
  olt_id: number;
  state: SyncState;
  trigger: string | null;
  updated_at: string | null;
  stages: OltSyncStage[];
};

// Jumlah ONU yang dicari user = hasil tahap "Status ONU"; tahap onu_* lain
// (belum terdaftar, metadata) menghitung hal lain dan tidak boleh menggantikannya.
const ONU_COUNT_KEY = "onu_status";

/** State sinkron dan status tahapnya dari API dinilai hasil trim tanpa
 *  peka huruf (putaran 675): nilai warisan " Running " lama tidak
 *  terbaca aktif sehingga polling 3 detik berhenti di tengah sinkron
 *  dan daftar tidak di-refresh saat selesai, " Success " membuat pita
 *  progres sukses lama tidak disembunyikan, dan " Failed " kehilangan
 *  label gagal, nada merah, dan tombol Try Again, padahal status job
 *  sudah dinilai ter-trim sejak putaran 671. Nilai kosong atau asing
 *  menjawab false untuk semua state yang dikenal, jadi tidak pernah
 *  mengaku aktif, sukses, atau gagal tanpa bukti. Modul murni ini
 *  sumbernya, pola jobStatusIs di jobToast.ts, supaya hook dan
 *  komponen berbagi satu definisi tanpa impor melingkar ke data.tsx. */
export function syncStateIs(state: string | null | undefined, expected: string): boolean {
  return (state ?? "").trim().toLowerCase() === expected.trim().toLowerCase();
}

export const isSyncActiveState = (state: string | null | undefined) =>
  syncStateIs(state, "pending") || syncStateIs(state, "running");

export const isSyncActive = (s: OltSyncStatus) => isSyncActiveState(s.state);

/** Waktu selesai tahap terakhir run ini (ISO), atau null bila belum ada
 *  tahap yang selesai. */
export function syncFinishedAt(s: OltSyncStatus): string | null {
  const done = s.stages.map((st) => st.finished_at).filter((t): t is string => t !== null).sort();
  return done.length > 0 ? done[done.length - 1] : null;
}

/** Durasi run sinkron dalam ms. Run aktif: sekarang dikurangi tahap
 *  pertama mulai. Run selesai/gagal: tahap terakhir selesai dikurangi
 *  tahap pertama mulai, BUKAN sekarang dikurangi mulai — run lama yang
 *  catatannya masih tersimpan (mis. onboarding) tidak boleh tampil
 *  berjalan ratusan jam. */
export function syncElapsedMs(s: OltSyncStatus, nowMs: number): number {
  const starts = s.stages.map((st) => st.started_at).filter((t): t is string => t !== null).sort();
  if (starts.length === 0) return 0;
  const start = new Date(starts[0]).getTime();
  if (isSyncActive(s)) return Math.max(0, nowMs - start);
  const finished = syncFinishedAt(s);
  return finished === null ? 0 : Math.max(0, new Date(finished).getTime() - start);
}

/** Ringkasan satu baris: "Sinkron 3/6: Status ONU — ONU 246".
 *  `started` false pada run aktif berarti rantai masih menunggu queue
 *  (belum ada tahap yang mulai): persen dan waktu berjalan belum bermakna. */
export function syncSummary(s: OltSyncStatus) {
  const done = s.stages.filter((st) => syncStateIs(st.status, "success")
    || syncStateIs(st.status, "failed") || syncStateIs(st.status, "skipped")).length;
  const running = s.stages.find((st) => syncStateIs(st.status, "running"));
  const failed = s.stages.filter((st) => syncStateIs(st.status, "failed"));
  const onu = s.stages.find((st) => syncStateIs(st.key, ONU_COUNT_KEY) && st.count !== null)?.count ?? null;
  return {
    done,
    total: s.stages.length,
    pct: s.stages.length === 0 ? 0 : Math.round((done / s.stages.length) * 100),
    running,
    failed,
    onu,
    started: s.stages.some((st) => st.started_at !== null),
  };
}
