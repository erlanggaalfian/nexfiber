/** Regresi toast hasil job (DESIGN §13): toast hanya untuk job yang
 *  completed saat users sudah pindah dari tempat job itu ditonton.
 *
 *      node frontend/tests/job-toast.check.mjs
 *
 *  Node mengurai `../src/lib/jobToast.ts` langsung (type stripping
 *  bawaan), jadi yang diuji adalah pelacak yang dipakai Layout dan
 *  useJob, bukan salinan. Job di bawah SINTETIS (bentuk meniru jawaban
 *  stream backend), bukan data pelanggan.
 */
import assert from "node:assert/strict";
import { createJobToastTracker, jobIsDone, jobStatusIs, jobTypeLabel } from "../src/lib/jobToast.ts";

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok  ${name}`);
};

const job = (over = {}) => ({
  id: 1, job_type: "reboot_onu", status: "success", priority: 0,
  payload: {}, olt_id: 158, onu_id: 702, created_by: 1, attempts: 1,
  max_attempts: 3, created_at: "2026-12-03T00:00:00Z", started_at: null,
  finished_at: null, duration_ms: null, error_message: null,
  error_code: null, result: null, ...over,
});

check("job completed sesudah penonton pergi menjadi toast sukses berlabel aksi", () => {
  const t = createJobToastTracker();
  t.watch(1);
  t.unwatch(1);
  assert.deepEqual(t.onJob(job()), {
    kind: "success", message: "Restart ONU completed", detail: null,
  });
});

check("job completed selagi masih ditonton tidak menjadi toast", () => {
  const t = createJobToastTracker();
  t.watch(1);
  assert.equal(t.onJob(job()), null);
});

check("job terjadwal yang tidak pernah ditonton tidak menjadi toast", () => {
  const t = createJobToastTracker();
  assert.equal(t.onJob(job({ id: 9, job_type: "sync_olt_metrics" })), null);
  assert.equal(t.onJob(job({ id: 10, job_type: "save_olt_config" })), null);
});

check("job belum completed tidak diputuskan, lalu completed tetap satu toast", () => {
  const t = createJobToastTracker();
  t.watch(1);
  t.unwatch(1);
  assert.equal(t.onJob(job({ status: "running" })), null);
  assert.equal(t.onJob(job({ status: "pending" })), null);
  assert.equal(t.onJob(job())?.kind, "success");
});

check("keputusan hanya sekali: laporan completed berulang tidak mengulang toast", () => {
  const t = createJobToastTracker();
  t.watch(1);
  t.unwatch(1);
  assert.equal(t.onJob(job())?.kind, "success");
  assert.equal(t.onJob(job()), null);
});

check("completed yang terlihat penonton (polling) tidak jadi toast sesudah penonton pergi", () => {
  const t = createJobToastTracker();
  t.watch(1);
  assert.equal(t.onJob(job()), null);
  t.unwatch(1);
  assert.equal(t.onJob(job()), null);
});

check("job failed menjadi toast error berlabel aksi dengan pesan mentah sebagai detail", () => {
  const t = createJobToastTracker();
  t.watch(2);
  t.unwatch(2);
  const d = t.onJob(job({ id: 2, job_type: "authorize_onu", status: "failed", error_message: "Timed out waiting prompt OLT" }));
  // Jembatan Layout menyusun pesan tampil: label ini + ringkasan
  // formatJobError(detail); detail mentah jadi tooltip toast.
  assert.equal(d.kind, "error");
  assert.equal(d.message, "Authorize ONU failed");
  assert.equal(d.detail, "Timed out waiting prompt OLT");
});

check("job cancelled menjadi toast info", () => {
  const t = createJobToastTracker();
  t.watch(3);
  t.unwatch(3);
  assert.deepEqual(t.onJob(job({ id: 3, job_type: "resync_onu", status: "cancelled", error_message: "cancelled operator" })), {
    kind: "info", message: "Resync configuration cancelled", detail: "cancelled operator",
  });
});

check("set_state dibedakan Enable dan Disable dari payload", () => {
  assert.equal(jobTypeLabel(job({ job_type: "set_state", payload: { enabled: true } })), "Enable ONU");
  assert.equal(jobTypeLabel(job({ job_type: "set_state", payload: { enabled: false } })), "Disable ONU");
});

check("job_type tak dikenal jatuh ke label Job, bukan nilai mentah", () => {
  assert.equal(jobTypeLabel(job({ job_type: "jenis_baru" })), "Job");
});

check("job_type ter-trim tanpa peka huruf tetap berlabel kanonik (putaran 663)", () => {
  assert.equal(jobTypeLabel(job({ job_type: " REBOOT_ONU " })), "Restart ONU");
  assert.equal(jobTypeLabel(job({ job_type: "SET_STATE", payload: { enabled: true } })), "Enable ONU");
  assert.equal(jobTypeLabel(job({ job_type: " Set_State ", payload: { enabled: false } })), "Disable ONU");
});

check("dua penonton: toast hanya sesudah penonton last pergi", () => {
  const t = createJobToastTracker();
  t.watch(1);
  t.watch(1);
  t.unwatch(1);
  assert.equal(t.onJob(job()), null);
});


check("status job bertepi spasi dan berhuruf besar tetap terbaca selesai (putaran 671)", () => {
  assert.equal(jobStatusIs(" Success ", "success"), true);
  assert.equal(jobStatusIs("FAILED", "failed"), true);
  assert.equal(jobIsDone(" Cancelled "), true);
  assert.equal(jobIsDone("running"), false);
  assert.equal(jobIsDone(""), false);
  assert.equal(jobIsDone(null), false);
  const t = createJobToastTracker();
  t.watch(1);
  t.unwatch(1);
  assert.deepEqual(t.onJob(job({ status: " Success " })), {
    kind: "success", message: "Restart ONU completed", detail: null,
  });
});

console.log(`\n${passed} pemeriksaan lulus`);
