/** Regresi modal "Update ONUs mode" — pilihan WAN VLAN:
 *
 *      node frontend/tests/onu-mode.check.mjs
 *
 *  Node mengurai `../src/lib/wanVlan.ts` langsung (type stripping bawaan), jadi yang diuji
 *  adalah fungsi yang dipakai modal — bukan salinan. Nomor VLAN di bawah SINTETIS
 *  (bukan data pelanggan), bentuknya meniru OLT ZTE: 15 services, 100 management.
 */
import assert from "node:assert/strict";
import { wanVlanChoices, wanVlanIsManagement } from "../src/lib/wanVlan.ts";

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok  ${name}`);
};

const master = [
  { number: 15, name: "Service", is_management: false },
  { number: 100, name: "Management", is_management: true },
  { number: 200, name: "Not installed", is_management: false },
];

check("hanya Installed VLANs yang jadi pilihan, bukan seluruh master", () => {
  assert.deepEqual(wanVlanChoices(master, [15], 15), [{ number: 15, name: "Service" }]);
});

check("VLAN management dibuang walau terpasang", () => {
  assert.deepEqual(wanVlanChoices(master, [15, 100], 15), [{ number: 15, name: "Service" }]);
});

check("current yang bertanda management tidak dipertahankan: WAN bukan VLAN management", () => {
  assert.deepEqual(wanVlanChoices(master, [15], 100), [{ number: 15, name: "Service" }]);
  assert.deepEqual(wanVlanChoices(master, [], 100), []);
});

check("VLAN WAN yang sedang berlaku tetap muncul walau bukan attached", () => {
  assert.deepEqual(wanVlanChoices(master, [15], 200), [
    { number: 15, name: "Service" },
    { number: 200, name: "Not installed" },
  ]);
});

check("VLAN devices yang belum ada di master tampil dengan nomor saja", () => {
  assert.deepEqual(wanVlanChoices(master, [3045], 3045), [{ number: 3045, name: null }]);
});

check("tanpa master dan tanpa attached: kosong, bukan daftar karangan", () => {
  assert.deepEqual(wanVlanChoices(undefined, [], null), []);
  assert.deepEqual(wanVlanChoices(master, [], null), []);
});

check("tidak ada duplikat saat VLAN WAN juga attached", () => {
  assert.deepEqual(wanVlanChoices(master, [15, 15], 15), [{ number: 15, name: "Service" }]);
});

check("duplikat global/OLT sepakat layanan menjadi satu pilihan (putaran 273)", () => {
  const dup = [
    { number: 15, name: "Service", is_management: false },
    { number: 15, name: "Service", is_management: false },
  ];
  assert.deepEqual(wanVlanChoices(dup, [15], 15), [{ number: 15, name: "Service" }]);
});

check("baris efektif management tidak ditawarkan (putaran 280)", () => {
  /* Sejak putaran 280 config-options mengirim satu baris efektif
     per nomor (baris OLT menang atas global), jadi is_management
     baris itu adalah putusan backend: nomor layanan yang baris
     efektifnya layanan ditawarkan walau baris global senomor
     management, dan sebaliknya. */
  const effectiveService = [
    { number: 15, name: "Service", is_management: false, has_egress: true },
  ];
  assert.deepEqual(wanVlanChoices(effectiveService, [15], 15), [{ number: 15, name: "Service" }]);
  assert.equal(wanVlanIsManagement(effectiveService, 15), false);
  const effectiveMgmt = [
    { number: 15, name: "Mgmt", is_management: true, has_egress: false },
  ];
  assert.deepEqual(wanVlanChoices(effectiveMgmt, [15], 15), []);
  assert.equal(wanVlanIsManagement(effectiveMgmt, 15), true);
  assert.equal(wanVlanIsManagement(effectiveMgmt, 100), false);
  assert.equal(wanVlanIsManagement(undefined, 15), false);
});

console.log(`\n${passed} pemeriksaan lulus`);
