/** Regresi judul aksi Logs (putaran 60): setiap aksi yang dicatat backend
 *  ke activity_logs wajib punya judul Indonesia di lib/actionTitles.ts.
 *
 *      node frontend/tests/action-titles.check.mjs
 *
 *  Latar: aksi baru backend `olt.probe_snmp_community` (putaran 58)
 *  tampil sebagai kode mentah di halaman Logs dan aktivitas Dashboard
 *  karena peta judul frontend tidak ikut diperbarui dan tidak ada
 *  pemeriksaan yang menangkap selisihnya. Pemeriksaan ini memindai
 *  backend/app (literal `action="..."`, argumen aksi posisional
 *  `_record`/`_record_acs`, dan ekspansi f-string `onu.action.{kind}`,
 *  `onu.read_{view}`, `onu.{kind}` ACS) lalu mengfailedkan check bila
 *  ada aksi backend yang belum terpetakan. Judul ekstra di frontend
 *  (kind modal yang dijawab 501) tidak difailedkan: peta yang sama
 *  melayani judul dialog status job.
 */
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const backendApp = join(here, "..", "..", "backend", "app");
const titlesText = readFileSync(join(here, "..", "src", "lib", "actionTitles.ts"), "utf8");

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok  ${name}`);
};

/** Semua berkas .py di backend/app, tanpa __pycache__. */
function pyFiles(dir) {
  const out = [];
  for (const e of readdirSync(dir, { withFileTypes: true })) {
    if (e.name === "__pycache__") continue;
    const p = join(dir, e.name);
    if (e.isDirectory()) out.push(...pyFiles(p));
    else if (e.name.endsWith(".py")) out.push(p);
  }
  return out;
}

const backend = new Map(); // aksi -> berkas pertama yang menyebutnya
const note = (action, file) => {
  if (!backend.has(action)) backend.set(action, file);
};

for (const file of pyFiles(backendApp)) {
  const text = readFileSync(file, "utf8");
  // Literal action="..." pada log_activity/_save (bukan ==, bukan SQL
  // berpetik tunggal di models/activity_log.py).
  for (const m of text.matchAll(/action\s*=(?!=)\s*"([a-z0-9_.]+)"/g)) note(m[1], file);
  // Argumen aksi posisional _record(db, job, onu|vlan, "aksi", ...).
  for (const m of text.matchAll(/_record(?:_acs)?\(\s*db,\s*job,\s*(?:onu|vlan),\s*"([a-z0-9_.]+)"/g)) {
    note(m[1], file);
  }
}

// Ekspansi f-string onu.action.{kind}: kind dari daftar putih driver
// (SUPPORTED_KINDS) plus kind 501 (UNSUPPORTED_KINDS) yang judulnya
// dipakai dialog modal.
const zteActions = readFileSync(join(backendApp, "drivers", "zte_onu_actions.py"), "utf8");
const kindKeys = (slice) => [...slice.matchAll(/"([a-z][a-z-]*)":\s*\(/g)].map((m) => m[1]);
const supportedAt = zteActions.indexOf("SUPPORTED_KINDS");
const unsupportedAt = zteActions.indexOf("UNSUPPORTED_KINDS");
const kinds = [
  ...kindKeys(zteActions.slice(supportedAt, unsupportedAt)),
  ...kindKeys(zteActions.slice(unsupportedAt)),
];
for (const k of kinds) note(`onu.action.${k}`, "drivers/zte_onu_actions.py (ekspansi kind)");

// Ekspansi f-string onu.read_{view}: view dari dict fetch diagnostik.
const onuService = readFileSync(join(backendApp, "services", "onu_service.py"), "utf8");
const views = [...onuService.matchAll(/"(\w+)":\s*driver\.fetch_onu_/g)].map((m) => m[1]);
for (const v of views) note(`onu.read_${v}`, "services/onu_service.py (ekspansi view)");

// Ekspansi f-string onu.{kind} ACS: kind job dari tuple run_acs_job
// plus tr069_delete_devices yang dicabang terpisah.
const tr069Service = readFileSync(join(backendApp, "services", "tr069_service.py"), "utf8");
const acsTuple = tr069Service.match(/if kind in \(([\s\S]*?tr069_reboot[\s\S]*?)\)/);
const acsKinds = acsTuple ? [...acsTuple[1].matchAll(/"(tr069_[a-z_]+)"/g)].map((m) => m[1]) : [];
const acsDelete = tr069Service.match(/kind == "(tr069_delete_devices)"/);
if (acsDelete) acsKinds.push(acsDelete[1]);
for (const k of acsKinds) note(`onu.${k}`, "services/tr069_service.py (ekspansi kind ACS)");

const titles = new Set([...titlesText.matchAll(/"([a-z0-9_.-]+)":\s*"/g)].map((m) => m[1]));

check("pemindaian backend menemukan himpunan aksi yang masuk akal", () => {
  assert.ok(backend.size >= 80, `hanya ${backend.size} aksi backend terdeteksi, pola pindai mungkin rusak`);
  assert.ok(kinds.length >= 18, `ekspansi kind ONUs hanya ${kinds.length}`);
  assert.deepEqual([...views].sort(), ["running", "software", "status"], "ekspansi view diagnostik berubah");
  assert.ok(acsKinds.length >= 5, `ekspansi kind ACS hanya ${acsKinds.length}`);
});

check("semua aksi backend punya judul Indonesia di actionTitles.ts", () => {
  const missing = [...backend.entries()]
    .filter(([action]) => !titles.has(action))
    .map(([action, file]) => `${action} (${file.replace(backendApp, "backend/app")})`);
  assert.deepEqual(missing, [], `aksi backend belum terpetakan:\n  ${missing.join("\n  ")}`);
});

check("baris niat .intent tetap diturunkan dari judul aksi dasar", () => {
  assert.ok(titlesText.includes('key.endsWith(".intent")'), "penanganan .intent hilang dari actionTitle");
});

console.log(`\n${passed} pemeriksaan judul aksi lulus (${backend.size} aksi backend terpetakan)`);
