/** Regresi pengurai desimal bersama (koordinat + attenuation):
 *
 *      node frontend/tests/decimal.check.mjs
 *
 *  Node mengurai `../src/lib/decimal.ts` langsung (type stripping
 *  bawaan), jadi yang diuji adalah fungsi yang dipakai formulir.
 *  Cacat yang ditutup: koordinat menolak desimal koma "-7,123456"
 *  padahal attenuation menerima "3,5".
 */
import assert from "node:assert/strict";
import { decimalInRange, parseDecimal } from "../src/lib/decimal.ts";

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok  ${name}`);
};

check("koma dan titik sama-sama pemisah desimal", () => {
  assert.equal(parseDecimal("-7,123456"), -7.123456);
  assert.equal(parseDecimal("106.816660"), 106.81666);
  assert.equal(parseDecimal("3,5"), 3.5);
  assert.equal(parseDecimal(" 3.5 "), 3.5);
});

check("titik ribuan + koma desimal", () => {
  assert.equal(parseDecimal("1.234,5"), 1234.5);
});

check("koma ribuan + titik desimal (gaya Inggris)", () => {
  assert.equal(parseDecimal("1,234.5"), 1234.5);
  assert.equal(parseDecimal("1,234"), 1234);
});

check("kosong null, rusak NaN (bukan null diam-diam)", () => {
  assert.equal(parseDecimal(""), null);
  assert.equal(parseDecimal("   "), null);
  assert.ok(Number.isNaN(parseDecimal("abc")));
  assert.ok(Number.isNaN(parseDecimal("3,5,2")));
});

check("rentang koordinat", () => {
  assert.ok(decimalInRange("-7,123456", -90, 90));
  assert.ok(decimalInRange("106,816660", -180, 180));
  assert.ok(decimalInRange("", -90, 90));
  assert.ok(!decimalInRange("-91,0", -90, 90));
  assert.ok(!decimalInRange("abc", -90, 90));
});

console.log(`${passed} check lulus`);
