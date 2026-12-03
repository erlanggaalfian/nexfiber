/** Regresi pembersih nama speed profile:
 *
 *      node frontend/tests/profile-name.check.mjs
 *
 *  Node mengurai `../src/lib/profileName.ts` langsung (type stripping bawaan), jadi yang
 *  diuji adalah fungsi yang dipakai halaman — bukan salinan. Varian nama di bawah diambil
 *  dari OLT yang pernah dikelola SmartOLT; harus sama dengan backend
 *  (`backend/tests/test_profile_name.py`).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { cleanProfileName } from "../src/lib/profileName.ts";

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok  ${name}`);
};

check("token SmartOLT dibuang, pemisah sisa dirapikan", () => {
  assert.equal(cleanProfileName("SMARTOLT-5Mbps"), "5Mbps");
  assert.equal(cleanProfileName("5Mbps_SmartOLT"), "5Mbps");
  assert.equal(cleanProfileName("SmartOLT 10M"), "10M");
  assert.equal(cleanProfileName("smartolt_20Mbps"), "20Mbps");
  assert.equal(cleanProfileName("SMARTOLT-HFA_Lite"), "HFA_Lite");
  assert.equal(cleanProfileName("SMARTOLT-VOIPMNG-10M"), "VOIPMNG-10M");
});

check("bagian lain nama tidak dirusak", () => {
  for (const name of ["KhanzaNet", "PAKET20", "SmartOLTX", "XSmartOLT", "Smart OLT 10M"]) {
    assert.equal(cleanProfileName(name), name);
  }
});

check("hasil kosong jatuh kembali ke nama asli, bukan string kosong", () => {
  assert.equal(cleanProfileName("SMARTOLT"), "SMARTOLT");
  assert.equal(cleanProfileName("-smartolt_"), "-smartolt_");
  assert.equal(cleanProfileName(null), null);
  assert.equal(cleanProfileName(undefined), null);
});

// profileMbps tinggal di data.tsx (berisi JSX, tidak bisa diimpor Node
// polos), jadi ambang Gbps-nya diperiksa sebagai teks seperti pola
// olt-sync.check.mjs untuk komponen.
check("laju profil 1000 Mbps ke atas tampil Gbps di teks berjalan dan tabel", () => {
  const data = readFileSync(new URL("../src/components/data.tsx", import.meta.url), "utf8");
  const fn = data.slice(data.indexOf("export const profileMbps"), data.indexOf("const normSpeedText"));
  assert.equal((fn.match(/kbps >= 1_000_000/g) ?? []).length, 2,
               "kedua varian (teks dan tabel) harus memakai ambang Gbps yang sama");
  assert.match(fn, /fmt1\(gbps\)\} Gbps/);
  assert.match(fn, /fmt1\(kbps \/ 1_000_000\)\} Gbps/);
});

console.log(`\n${passed} pemeriksaan lulus`);
