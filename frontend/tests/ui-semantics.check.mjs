/** Regresi semantik tampilan (putaran 54): bar Port PON, kartu status
 *  TR-069, kolom VLAN dinamis, dan isyarat tombol terhalang.
 *
 *      node frontend/tests/ui-semantics.check.mjs
 *
 *  Bagian UI diperiksa sebagai teks karena repo ini tidak punya
 *  renderer DOM (pola sama dengan olt-sync.check.mjs).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const src = (...p) => readFileSync(join(here, "..", "src", ...p), "utf8");
const crud = src("components", "crud.tsx");
const pon = src("components", "olt", "OltPonTable.tsx");
const statCard = src("components", "ui", "StatCard.tsx");
const tr069 = src("pages", "settings", "Tr069.tsx");
const speed = src("pages", "settings", "SpeedProfile.tsx");
const button = src("components", "ui", "button.tsx");
const shared = src("components", "onu", "detail", "shared.tsx");

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok  ${name}`);
};

check("bar aktif UsageBar memakai penyebut terpasang, bukan kapasitas", () => {
  const i = crud.indexOf("if (active !== undefined)");
  assert.notEqual(i, -1, "cabang active UsageBar hilang");
  const branch = crud.slice(i, i + 900);
  assert.ok(branch.includes("active, 0) / used"), "pangsa aktif harus active/used");
  assert.ok(!branch.includes("/ capacity"), "kapasitas tidak boleh jadi penyebut bar aktif");
});

check("sel Port PON menyebut online dari terpasang dan kapasitas sebagai teks", () => {
  assert.ok(pon.includes("dari ${p.onu_count} online"), "teks online dari terpasang hilang");
  assert.ok(pon.includes("kapasitas {p.capacity}"), "kapasitas sebagai teks hilang");
  assert.ok(!pon.includes("Semua online"), "label lama yang bertentangan dengan bar kembali");
});

check("nilai kata StatCard tidak memakai mono, angka tetap mono", () => {
  assert.ok(statCard.includes("mono = true"), "prop mono StatCard hilang");
  assert.ok(statCard.includes('mono ? "font-mono-num" : ""'), "mono tidak lagi kondisional");
  assert.ok(tr069.includes('mono={false} context="inform ONU ke ACS"'), "kartu CWMP harus nilai kata + konteks");
  assert.ok(tr069.includes('mono={false} context="API server GenieACS"'), "kartu NBI harus nilai kata + konteks");
});

check("kolom VLAN Speed Profile dan profil TR-069 hanya tampil bila terisi", () => {
  assert.ok(speed.includes("p.vlan_id !== null"), "penjaga kolom VLAN Speed Profile hilang");
  assert.ok(speed.includes("{hasVlan && <td"), "sel VLAN Speed Profile tidak kondisional");
  assert.ok(tr069.includes("p.mgmt_vlan !== null"), "penjaga kolom VLAN profil TR-069 hilang");
});

check("aksi teks terhalang bergaris titik supaya terbaca bisa diklik", () => {
  assert.ok(button.includes("decoration-dotted"), "isyarat garis titik tombol terhalang hilang");
  assert.ok(speed.includes('className={p.olt_id ? "font-semibold" : ""}'),
    "Simpan ke OLT yang bisa didorong harus semibold");
});

check("nilai kosong Detail ONU memakai muted dan blok identitas memakai None", () => {
  assert.ok(shared.includes('const DASH = <span className="text-muted">—</span>'), "DASH harus muted");
  assert.ok(shared.includes('const NONE = <span className="italic text-muted">None</span>'), "NONE harus muted");
  const fn = shared.slice(shared.indexOf("function fromMasterOrDescription"));
  assert.ok(fn.slice(0, 900).includes("return NONE"), "blok identitas kosong harus None");
});

console.log(`\n${passed} pemeriksaan lulus`);
