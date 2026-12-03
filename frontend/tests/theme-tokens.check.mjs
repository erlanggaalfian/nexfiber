/** Regresi token tema: utility yang dipakai komponen harus benar-benar
 *  ter-generate Tailwind. Tema mereset skala warna/radius bawaan
 *  (--color-*: initial, --radius-*: initial), jadi kelas seperti
 *  bg-black/40, border-strong, rounded-2xl, dan `rounded` polos menjadi
 *  no-op diam-diam bila tokennya tidak didefinisikan (ditemukan jalan
 *  desain 2026-12-03 0850: latar popup tidak menggelap, strip kesehatan
 *  OLT bersudut kotak).
 *
 *      node frontend/tests/theme-tokens.check.mjs
 */
import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

const root = new URL("../src/", import.meta.url).pathname;
const css = readFileSync(join(root, "styles/index.css"), "utf8");

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok  ${name}`);
};

const sources = [];
const walk = (dir) => {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p);
    else if (/\.(tsx|ts)$/.test(name)) sources.push([p, readFileSync(p, "utf8")]);
  }
};
walk(root);

check("token warna untuk utility yang dipakai komponen terdefinisi", () => {
  for (const token of ["--color-black:", "--color-strong:", "--color-white:"]) {
    assert.ok(css.includes(token), `${token} hilang dari @theme`);
  }
});

check("tidak ada kelas radius di luar skala tema", () => {
  for (const [p, s] of sources) {
    assert.ok(!/rounded-2xl/.test(s), `${p}: rounded-2xl tidak ada di tema, pakai rounded-card`);
    assert.ok(!/className="[^"]*\brounded\b(?!-)/.test(s), `${p}: rounded polos tidak ter-generate, pakai rounded-sm`);
  }
});

check("tidak ada modifier opasitas pada @utility border-subtle", () => {
  for (const [p, s] of sources) {
    assert.ok(!/border-subtle\//.test(s), `${p}: border-subtle/NN tidak ter-generate, pakai border-subtle`);
  }
});

check("tidak ada token kelas menempel ke interpolasi template", () => {
  for (const [p, s] of sources) {
    for (const m of s.matchAll(/className=\{`([^`]*)`\}/g)) {
      assert.ok(!/[a-z0-9]\$\{/.test(m[1]), `${p}: token kelas menempel ke \${} tidak ter-generate Tailwind`);
    }
  }
});

console.log(`\n${passed} pemeriksaan lulus`);
