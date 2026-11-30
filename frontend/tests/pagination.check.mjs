/** Regresi jendela nomor halaman Pagination bersama:
 *
 *      node frontend/tests/pagination.check.mjs
 *
 *  Node mengurai `../src/lib/pagination.ts` langsung (type stripping bawaan), jadi yang
 *  diuji adalah fungsi yang dipakai komponen — bukan salinan. Pola yang diuji adalah
 *  pola yang diminta pemilik (2026-11-17): jendela geser 5 nomor, halaman aktif
 *  menggeser jendela (awal menempel di 1, tengah di tengah, akhir menempel di akhir).
 */
import assert from "node:assert/strict";
import { pageWindow } from "../src/lib/pagination.ts";

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok  ${name}`);
};

check("awal: jendela menempel di 1 (pola N N+1 N+2 N+3 N+4)", () => {
  assert.deepEqual(pageWindow(1, 10), [1, 2, 3, 4, 5]);
  assert.deepEqual(pageWindow(2, 10), [1, 2, 3, 4, 5]);
});

check("tengah: halaman aktif di tengah jendela (pola N-2 N-1 N N+1 N+2)", () => {
  assert.deepEqual(pageWindow(3, 10), [1, 2, 3, 4, 5]);
  assert.deepEqual(pageWindow(5, 10), [3, 4, 5, 6, 7]);
  assert.deepEqual(pageWindow(10, 20), [8, 9, 10, 11, 12]);
});

check("akhir: jendela menempel di halaman terakhir", () => {
  assert.deepEqual(pageWindow(9, 10), [6, 7, 8, 9, 10]);
  assert.deepEqual(pageWindow(10, 10), [6, 7, 8, 9, 10]);
  assert.deepEqual(pageWindow(20, 20), [16, 17, 18, 19, 20]);
});

check("total halaman kurang dari jendela: semua nomor tampil", () => {
  assert.deepEqual(pageWindow(1, 1), [1]);
  assert.deepEqual(pageWindow(1, 3), [1, 2, 3]);
  assert.deepEqual(pageWindow(2, 3), [1, 2, 3]);
  assert.deepEqual(pageWindow(4, 4), [1, 2, 3, 4]);
});

check("page di luar rentang dijepit ke 1..pages", () => {
  assert.deepEqual(pageWindow(0, 10), [1, 2, 3, 4, 5]);
  assert.deepEqual(pageWindow(-3, 10), [1, 2, 3, 4, 5]);
  assert.deepEqual(pageWindow(99, 10), [6, 7, 8, 9, 10]);
});

console.log(`\n${passed} pemeriksaan lulus`);
