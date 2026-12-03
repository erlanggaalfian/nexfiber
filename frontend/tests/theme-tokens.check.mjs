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

check("G23 kontras --faint teks kecil minimal 4,5:1 di semua permukaan tema", () => {
  const faints = [...css.matchAll(/--faint: (#[0-9a-f]{6});/g)].map((m) => m[1]);
  assert.equal(faints.length, 2, "token --faint terang dan gelap harus ada");
  const lum = (hex) => {
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
      .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const ratio = (a, b) => {
    const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };
  const surfaces = [
    ["#ffffff", "#f5f8fc", "#edf2f9"],
    ["#141414", "#0a0a0a", "#1e1e1e"],
  ];
  faints.forEach((faint, i) => {
    for (const bg of surfaces[i]) {
      assert.ok(ratio(faint, bg) >= 4.5, `${faint} di ${bg} hanya ${ratio(faint, bg).toFixed(2)}:1`);
    }
  });
});

console.log(`\n${passed} pemeriksaan lulus`);
