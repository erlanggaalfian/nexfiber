/** Regresi toast hasil job (DESIGN §13): toast hanya untuk job yang
 *  selesai saat pengguna sudah pindah dari tempat job itu ditonton.
 *
 *      node frontend/tests/job-toast.check.mjs
 *
 *  Node mengurai `../src/lib/jobToast.ts` langsung (type stripping
 *  bawaan), jadi yang diuji adalah pelacak yang dipakai Layout dan
 *  useJob, bukan salinan. Job di bawah SINTETIS (bentuk meniru jawaban
 *  stream backend), bukan data pelanggan.
 */
import assert from "node:assert/strict";
import { createJobToastTracker, jobTypeLabel } from "../src/lib/jobToast.ts";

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

check("job selesai sesudah penonton pergi menjadi toast sukses berlabel aksi", () => {
  const t = createJobToastTracker();
  t.watch(1);
  t.unwatch(1);
  assert.deepEqual(t.onJob(job()), {
    kind: "success", message: "Restart ONU selesai", detail: null,
  });
});

check("job selesai selagi masih ditonton tidak menjadi toast", () => {
  const t = createJobToastTracker();
  t.watch(1);
  assert.equal(t.onJob(job()), null);
});

check("job terjadwal yang tidak pernah ditonton tidak menjadi toast", () => {
  const t = createJobToastTracker();
  assert.equal(t.onJob(job({ id: 9, job_type: "sync_olt_metrics" })), null);
  assert.equal(t.onJob(job({ id: 10, job_type: "save_olt_config" })), null);
});

check("job belum selesai tidak diputuskan, lalu selesai tetap satu toast", () => {
  const t = createJobToastTracker();
  t.watch(1);
  t.unwatch(1);
  assert.equal(t.onJob(job({ status: "running" })), null);
  assert.equal(t.onJob(job({ status: "pending" })), null);
  assert.equal(t.onJob(job())?.kind, "success");
});

check("keputusan hanya sekali: laporan selesai berulang tidak mengulang toast", () => {
  const t = createJobToastTracker();
  t.watch(1);
  t.unwatch(1);
  assert.equal(t.onJob(job())?.kind, "success");
  assert.equal(t.onJob(job()), null);
});

check("selesai yang terlihat penonton (polling) tidak jadi toast sesudah penonton pergi", () => {
  const t = createJobToastTracker();
  t.watch(1);
  assert.equal(t.onJob(job()), null);
  t.unwatch(1);
  assert.equal(t.onJob(job()), null);
});

check("job gagal menjadi toast error berlabel aksi dengan pesan mentah sebagai detail", () => {
  const t = createJobToastTracker();
  t.watch(2);
  t.unwatch(2);
  const d = t.onJob(job({ id: 2, job_type: "authorize_onu", status: "failed", error_message: "Timed out menunggu prompt OLT" }));
  // Jembatan Layout menyusun pesan tampil: label ini + ringkasan
  // formatJobError(detail); detail mentah jadi tooltip toast.
  assert.equal(d.kind, "error");
  assert.equal(d.message, "Otorisasi ONU gagal");
  assert.equal(d.detail, "Timed out menunggu prompt OLT");
});

check("job dibatalkan menjadi toast info", () => {
  const t = createJobToastTracker();
  t.watch(3);
  t.unwatch(3);
  assert.deepEqual(t.onJob(job({ id: 3, job_type: "resync_onu", status: "cancelled", error_message: "dibatalkan operator" })), {
    kind: "info", message: "Sinkron ulang konfigurasi dibatalkan", detail: "dibatalkan operator",
  });
});

check("set_state dibedakan Aktifkan dan Nonaktifkan dari payload", () => {
  assert.equal(jobTypeLabel(job({ job_type: "set_state", payload: { enabled: true } })), "Aktifkan ONU");
  assert.equal(jobTypeLabel(job({ job_type: "set_state", payload: { enabled: false } })), "Nonaktifkan ONU");
});

check("job_type tak dikenal jatuh ke label Job, bukan nilai mentah", () => {
  assert.equal(jobTypeLabel(job({ job_type: "jenis_baru" })), "Job");
});

check("dua penonton: toast hanya sesudah penonton terakhir pergi", () => {
  const t = createJobToastTracker();
  t.watch(1);
  t.watch(1);
  t.unwatch(1);
  assert.equal(t.onJob(job()), null);
});

console.log(`\n${passed} pemeriksaan lulus`);
