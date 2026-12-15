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

check("item 24 kontras teks destruktif minimal 4,5:1 dan teks putih tombol solid tetap lolos", () => {
  const texts = [...css.matchAll(/--destructive-text: (#[0-9a-f]{6});/g)].map((m) => m[1]);
  assert.equal(texts.length, 2, "token --destructive-text terang dan gelap harus ada");
  assert.ok(css.includes("--color-destructive-text: var(--destructive-text);"),
    "--color-destructive-text hilang dari @theme");
  const fills = [...css.matchAll(/--destructive: (#[0-9a-f]{6});/g)].map((m) => m[1]);
  assert.equal(fills.length, 2, "token --destructive terang dan gelap harus ada");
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
    ["#ffffff", "#e8eef6", "#dde7f4"],
    ["#141414", "#0a0a0a", "#1e1e1e"],
  ];
  texts.forEach((fg, i) => {
    for (const bg of surfaces[i]) {
      assert.ok(ratio(fg, bg) >= 4.5, `${fg} di ${bg} hanya ${ratio(fg, bg).toFixed(2)}:1`);
    }
    assert.ok(ratio("#ffffff", fills[i]) >= 4.5,
      `putih di fill ${fills[i]} hanya ${ratio("#ffffff", fills[i]).toFixed(2)}:1`);
  });
  const button = sources.find(([p]) => p.endsWith("components/ui/button.tsx"))[1];
  assert.ok(button.includes("text-destructive-text"), "varian danger harus memakai text-destructive-text");
  assert.ok(!/danger: "[^"]*text-destructive[ "]/.test(button),
    "varian danger tidak boleh kembali ke text-destructive (fill)");
});

check("putaran 406 kontras teks status up/warn/down minimal 4,5:1 di permukaan dan tint chip", () => {
  const lumRgb = ([r, g, b]) => {
    const [lr, lg, lb] = [r, g, b].map((v) => v / 255)
      .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * lr + 0.7152 * lg + 0.0722 * lb;
  };
  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const ratioRgb = (a, b) => {
    const [hi, lo] = [lumRgb(a), lumRgb(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };
  const surfaces = [
    ["#ffffff", "#e8eef6", "#dde7f4"],
    ["#141414", "#0a0a0a", "#1e1e1e"],
  ];
  for (const name of ["up", "warn", "down"]) {
    const values = [...css.matchAll(new RegExp(`--st-${name}: (#[0-9a-f]{6});`, "g"))].map((m) => m[1]);
    assert.equal(values.length, 2, `token --st-${name} terang dan gelap harus ada`);
    values.forEach((fg, i) => {
      for (const bg of surfaces[i]) {
        assert.ok(ratioRgb(rgb(fg), rgb(bg)) >= 4.5,
          `--st-${name} ${fg} di ${bg} hanya ${ratioRgb(rgb(fg), rgb(bg)).toFixed(2)}:1`);
      }
      const tint = rgb(fg).map((v, k) => Math.round(v * 0.1 + rgb(surfaces[i][0])[k] * 0.9));
      assert.ok(ratioRgb(rgb(fg), tint) >= 4.5,
        `--st-${name} ${fg} di tint chip hanya ${ratioRgb(rgb(fg), tint).toFixed(2)}:1`);
    });
  }
});

check("komentar CSS tidak memuat penutup komentar dari utility opacity", () => {
  assert.ok(!/-\*\/\d/.test(css),
    "pola utility opacity di dalam komentar CSS menutup komentar lebih awal dan merusak token sesudahnya");
});

console.log(`\n${passed} pemeriksaan lulus`);
