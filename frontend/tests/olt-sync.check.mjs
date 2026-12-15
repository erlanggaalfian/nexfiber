/** Regresi progres sinkron OLT. Tanpa framework:
 *
 *      node frontend/tests/olt-sync.check.mjs
 *
 *  Node mengurai `../src/lib/oltSyncStages.ts` langsung (type stripping bawaan Node >= 22.18),
 *  jadi `syncSummary`/`isSyncActive` yang diuji adalah fungsi yang dipakai komponen.
 *  Bagian UI diperiksa sebagai teks karena repo ini tidak punya renderer DOM.
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { isSyncActive, syncElapsedMs, syncFinishedAt, syncStateIs, syncSummary } from "../src/lib/oltSyncStages.ts";

const here = dirname(fileURLToPath(import.meta.url));
const src = (...p) => readFileSync(join(here, "..", "src", ...p), "utf8");
const hook = src("lib", "oltSync.ts");
const comp = src("components", "OltSyncProgress.tsx");

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok  ${name}`);
};

const stage = (key, status, count = null, error = null) =>
  ({ key, label: key, status, started_at: null, finished_at: null, error, count, job_id: null });
const status = (state, stages) => ({ olt_id: 1, state, trigger: null, updated_at: null, stages });

// ------------------------------------------------------------------ ringkasan

check("ringkasan: tahap completed dihitung, tahap running dan jumlah ONUs diambil", () => {
  const s = syncSummary(status("running", [
    stage("test_connection", "success"),
    stage("olt_metrics", "success"),
    stage("speed_profiles", "skipped"),
    stage("onu_status", "success", 246),
    stage("onu_unconfigured", "running"),
    stage("onu_metadata", "pending"),
  ]));
  assert.equal(s.total, 6);
  assert.equal(s.done, 4, "success + skipped dianggap sudah lewat");
  assert.equal(s.pct, 67);
  assert.equal(s.running.key, "onu_unconfigured");
  assert.equal(s.onu, 246);
  assert.equal(s.failed.length, 0);
});

check("ringkasan: tahap failed terbaca beserta alasannya", () => {
  const s = syncSummary(status("failed", [
    stage("onu_status", "success", 12),
    stage("olt_metrics", "failed", null, "SNMP timeout"),
  ]));
  assert.equal(s.failed.length, 1);
  assert.equal(s.failed[0].error, "SNMP timeout");
  assert.equal(s.done, 2);
});

check("ringkasan: nol tahap tidak membagi nol", () => {
  const s = syncSummary(status("pending", []));
  assert.equal(s.pct, 0);
  assert.equal(s.onu, null);
});

check("ringkasan: rantai pending tanpa tahap mulai terbaca belum started", () => {
  const waiting = syncSummary(status("pending", [
    stage("test_connection", "pending"),
    stage("onu_status", "pending"),
  ]));
  assert.equal(waiting.started, false);
  const begun = syncSummary(status("running", [
    { ...stage("test_connection", "running"), started_at: "2026-12-03T10:00:00Z" },
    stage("onu_status", "pending"),
  ]));
  assert.equal(begun.started, true);
});

check("pita waiting queue menyembunyikan persen dan waktu nol", () => {
  assert.match(comp, /Sync waiting in queue/);
  assert.match(comp, /const waiting = active && !started;/);
  assert.match(comp, /\{!waiting && !staleSuccess && \(/);
});

check("run sukses lama tampil sebagai catatan, bukan bar 100% permanen", () => {
  assert.match(comp, /const staleSuccess = !active && syncStateIs\(s\.state, "success"\)/);
  assert.match(comp, /Last full sync \(onboarding\)/);
  assert.match(comp, /\{!staleSuccess && \(/);
});

check("jumlah ONUs hanya dari tahap onu_status, bukan tahap onu_* lain", () => {
  const s = syncSummary(status("running", [
    stage("onu_unconfigured", "success", 9),
    stage("onu_metadata", "success", 4),
    stage("onu_status", "running", null),
  ]));
  assert.equal(s.onu, null, "hitungan tahap lain tidak boleh dipakai sebagai jumlah ONUs");
});

check("durasi run completed dihitung dari mulai sampai completed, bukan sampai now", () => {
  const timed = (key, status, started_at, finished_at) =>
    ({ key, label: key, status, started_at, finished_at, error: null, count: null, job_id: null });
  const old = status("success", [
    timed("test_connection", "success", "2026-10-24T19:00:54Z", "2026-10-24T19:01:48Z"),
    timed("onu_metadata", "success", null, "2026-10-24T19:05:14Z"),
  ]);
  const now = new Date("2026-12-02T22:00:00Z").getTime();
  assert.equal(syncElapsedMs(old, now), 260_000, "run lama 4 menit 20 detik, bukan ratusan jam");
  assert.equal(syncFinishedAt(old), "2026-10-24T19:05:14Z");
  const running = status("running", [
    timed("test_connection", "running", "2026-12-02T21:59:00Z", null),
  ]);
  assert.equal(syncElapsedMs(running, now), 60_000, "run active dihitung sampai now");
  assert.equal(syncElapsedMs(status("pending", []), now), 0);
});

check("state dan status tahap warisan dinilai ter-trim tanpa peka huruf (675)", () => {
  assert.equal(isSyncActive(status(" Running ", [])), true);
  assert.equal(isSyncActive(status("PENDING", [])), true);
  assert.equal(isSyncActive(status(" Success ", [])), false);
  assert.equal(syncStateIs(" Failed ", "failed"), true);
  assert.equal(syncStateIs("", "failed"), false);
  assert.equal(syncStateIs(null, "success"), false);
  assert.equal(syncStateIs("aneh", "success"), false);
  const s675 = syncSummary(status(" Failed ", [
    stage(" ONU_STATUS ", " Success ", 12),
    stage("olt_metrics", "FAILED", null, "SNMP timeout"),
    stage("speed_profiles", " Skipped "),
    stage("onu_metadata", " Running "),
  ]));
  assert.equal(s675.done, 3, "success + failed + skipped varian tetap terhitung selesai");
  assert.equal(s675.failed.length, 1);
  assert.equal(s675.running.key, "onu_metadata");
  assert.equal(s675.onu, 12);
});

check("state active hanya pending/running", () => {
  for (const state of ["pending", "running"]) {
    assert.equal(isSyncActive(status(state, [])), true, state);
  }
  for (const state of ["success", "failed"]) {
    assert.equal(isSyncActive(status(state, [])), false, state);
  }
});

// ------------------------------------------------------------------- perilaku

check("polling 3 s hanya selama sinkron running, lalu berhenti", () => {
  assert.match(hook, /refetchInterval:\s*\(query\)\s*=>\s*\(query\.state\.data && isSyncActive\(query\.state\.data\) \? 3000 : false\)/);
});

check("completed sinkron mengundang ulang daftar OLT, ONUs, dan dashboard", () => {
  const keys = hook.match(/for \(const key of \[.*?\]\) \{/s)?.[0] ?? "";
  for (const k of ["olts", "onus", "onu", "pending", "dashboard"]) {
    assert.ok(keys.includes(`"${k}"`), `queryKey ${k} tidak diinvalidasi saat sinkron completed`);
  }
});

check("endpoint 404/403 tidak diulang dan tidak jadi data palsu", () => {
  assert.match(hook, /e\.status === 404 \|\| e\.status === 403/);
  assert.match(comp, /Sync progress is not available yet/);
  assert.ok(!/\bMath\.random\b/.test(comp) && !/\bMath\.random\b/.test(hook), "tidak ada angka acak");
});

check("failed menampilkan alasan singkat + tombol Try Again memanggil sync-all", () => {
  assert.match(comp, /Try Again/);
  assert.match(comp, /failed\[0\]\.error/);
  assert.match(hook, /`\/api\/olts\/\$\{id\}\/sync-all`, \{ method: "POST" \}/);
  // Jawaban sync-all adalah OltSyncStatus; dipasang ke cache supaya polling lanjut.
  // Kunci cache dari variabel mutasi (id), bukan closure render:
  // respons yang mendarat sesudah pindah OLT tidak boleh menulis
  // status OLT lama ke kunci OLT baru (putaran 285).
  assert.match(hook, /onSuccess: \(s, id\) => qc\.setQueryData\(key\(id\), s\)/);
});

check("tombol Try Again hanya untuk manager (backend sync-all butuh admin)", () => {
  assert.match(comp, /syncStateIs\(s\.state, "failed"\) && isManager/);
});

check("tidak ada tombol untuk memulai: progres muncul sendiri tanpa klik", () => {
  const buttons = comp.match(/<Button[\s\S]*?<\/Button>/g) ?? [];
  // Dua tombol Try Again: sync-all (manager, state failed) dan baca
  // ulang status saat query galat. None tombol memulai sinkron.
  assert.equal(buttons.length, 2, "hanya dua tombol Try Again yang boleh ada");
  assert.match(comp, /retryRestoringFocus\(\(\) => q\.refetch\(\), e\.currentTarget\.closest/);
  // Try Again sinkron kini lewat helper pemulihan fokus bersama
  // dengan mutateAsync (putaran 523), bukan mutate telanjang.
  assert.match(comp, /retryRestoringFocus\(\(\) => retry\.mutateAsync\(oltId\)\.catch\(\(\) => undefined\), e\.currentTarget\.closest/);
});

check("galat baca status selain 404/403 tampil ringkas, bukan diam", () => {
  assert.match(comp, /if \(q\.isError\) \{[\s\S]*?Failed to read sync progress/);
});

check("baris tabel hilang total saat tidak ada sinkron (tanpa garis pemisah percuma)", () => {
  assert.match(comp, /OltSyncProgressRow[\s\S]*?if \(q\.unavailable\) return null;/);
  assert.match(comp, /if \(!q\.data && !q\.isError\) return null;/);
  assert.match(comp, /if \(syncStateIs\(q\.data\?\.state, "success"\)\) return null;/);
});

check("dipasang di halaman OLT yang ada, bukan halaman baru", () => {
  assert.match(src("pages", "settings", "OltManagement.tsx"), /<OltSyncProgressRow oltId=\{o\.id\} colSpan=\{columns\.length\}/);
  assert.match(src("pages", "OltDetail.tsx"), /<OltSyncProgress oltId=\{oltId\} showIdle/);
});

check("satu markup untuk dua ukuran: pita membungkus, teks panjang terpotong", () => {
  assert.match(comp, /flex-wrap/);
  assert.match(comp, /truncate/);
  assert.match(comp, /shrink-0/);
});

check("tipe mengikuti kontrak backend OltSyncStage/OltSyncStatus apa adanya", () => {
  const schema = readFileSync(join(here, "..", "..", "backend", "app", "schemas", "olt.py"), "utf8");
  const types = src("lib", "oltSyncStages.ts");
  const fields = (cls) =>
    (schema.split(`class ${cls}(BaseModel):`)[1] ?? "").split("\nclass ")[0]
      .split("\n").map((l) => /^ {4}(\w+):/.exec(l.replace(/#.*/, ""))?.[1]).filter(Boolean);
  for (const cls of ["OltSyncStage", "OltSyncStatus"]) {
    const got = fields(cls);
    assert.ok(got.length > 0, `tidak bisa membaca field ${cls} dari schema backend`);
    for (const f of got) {
      assert.match(types, new RegExp(`^\\s{2}${f}:`, "m"), `${cls}.${f} belum ada di tipe frontend`);
    }
  }
});

check("tahap onu_status yang jadi sumber jumlah ONUs benar-benar ada di rantai backend", () => {
  const chain = readFileSync(
    join(here, "..", "..", "backend", "app", "services", "olt_onboarding.py"), "utf8");
  assert.match(chain, /\("onu_status",/, "key onu_status hilang dari STAGES backend");
});

console.log(`\n${passed} pemeriksaan lulus`);
