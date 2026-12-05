/** Kontrak statis Settings -> Graph Data. */
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const page = await readFile(new URL("../src/pages/settings/GraphData.tsx", import.meta.url), "utf8");
const data = await readFile(new URL("../src/components/data.tsx", import.meta.url), "utf8");
const shared = await readFile(new URL("../src/components/onu/detail/shared.tsx", import.meta.url), "utf8");
const nav = await readFile(new URL("../src/lib/nav.ts", import.meta.url), "utf8");
const routes = await readFile(new URL("../src/main.tsx", import.meta.url), "utf8");
let passed = 0;
const check = (name, fn) => { fn(); passed += 1; console.log(`ok  ${name}`); };

check("route dan nav Graph Data manager tersedia", () => {
  assert.match(nav, /Graph Data.*\/settings\/graph-data.*MANAGERS/);
  // Sejak audit 2026-10-28 route ini dibungkus RequireSettingsRole (manager-only),
  // jadi pola lama tanpa wrapper tidak berlaku lagi.
  assert.match(routes, /path="\/settings\/graph-data" element={<RequireSettingsRole roles={MANAGERS}><GraphData \/><\/RequireSettingsRole>}/);
});
check("dua jenis memakai satu markup kartu", () => {
  assert.match(page, /\(\["traffic", "signal"\] as Kind\[\]\)\.map/);
  assert.match(page, /data-graph-kind={kind}/);
});
check("retensi dan alur pratinjau-konfirmasi-hapus terhubung API", () => {
  for (const endpoint of ["/retention", "/preview-delete", "/delete"]) assert.ok(page.includes(endpoint));
  for (const label of ["Pratinjau", "Hapus data", "Retensi hapus otomatis"]) assert.ok(page.includes(label));
  assert.match(page, /<Confirm/);
});
check("tanggal dibatasi hari WIB dan OLT opsional", () => {
  /* Hari WIB satu sumber di data.tsx (jakartaDayKey) sejak putaran 39;
     halaman memakainya untuk batas tanggal. */
  assert.match(data, /APP_TIME_ZONE = "Asia\/Jakarta"/);
  assert.match(page, /jakartaDayKey\(Date\.now\(\)\)/);
  assert.match(page, /max={today}/);
  assert.match(page, /Semua OLT dalam cakupan/);
});
check("bawaan OLT online pertama, bukan OLT pertama daftar", () => {
  assert.match(page, /olts\.find\(\(o\) => o\.status === "online"\)\?\.id \?\? olts\[0\]\.id/);
});
check("galat histori per ONU jujur: retry 404/403 berhenti dan kartu punya cabang galat", () => {
  assert.match(page, /e\.status === 404 \|\| e\.status === 403/);
  assert.match(page, /traffic\[i\]\?\.isError/);
  assert.match(page, /Riwayat trafik gagal dimuat\./);
  assert.match(page, /traffic\[i\]\?\.refetch\(\)/);
});
check("judul kartu mini jatuh ke nomor seri bila nama kosong", () => {
  // Satu helper bersama onuDisplayName (data.tsx): nama pelanggan,
  // nama perangkat, lalu nomor seri; string kosong/spasi berarti
  // tanpa nama. Kartu mini dan permukaan identitas lain memakainya.
  assert.match(page, /onuDisplayName\(o\)/);
  assert.match(data, /return onuName\(o\) \?\? o\.serial_number/);
  assert.match(data, /o\.customer_name\?\.trim\(\)/);
});
check("OLT belum pernah tersinkron disebut utuh, bukan strip di tengah kalimat", () => {
  assert.match(page, /Belum pernah tersinkron\. Status ONU kini belum diketahui\./);
  assert.ok(!page.includes("sinkron terakhir {fmtDateTime(d.last_sync_at)};"),
            "banner masih menyisipkan strip fmtDateTime(null) ke kalimat");
});
check("cakupan rata-rata sinyal parsial disebut sebagai rentang, field server lama tetap aman", () => {
  assert.match(page, /onu_measured\?: number \| null/);
  assert.match(page, /validRxDbm\(p\.rx_dbm\)/);
  // G13: cakupan disebut sebagai rentang terendah sampai tertinggi pada
  // rentang terpilih, bukan hanya titik terakhir.
  assert.match(page, /Cakupan rata-rata pada rentang ini: terendah/);
  assert.match(page, /signalPartial\.low\.onu_measured/);
  assert.match(page, /signalPartial\.high\.onu_measured/);
});
check("G1 kartu agregat punya cabang galat sendiri dan retry 404/403 berhenti", () => {
  assert.equal((page.match(/retry: retryHistori/g) ?? []).length, 3,
               "histori per ONU, trafik OLT, dan sinyal OLT harus memakai penjaga yang sama");
  assert.match(page, /Riwayat trafik OLT gagal dimuat/);
  assert.match(page, /Riwayat sinyal OLT gagal dimuat/);
  assert.match(page, /oltTraffic\.isError && !oltTraffic\.data/);
  assert.match(page, /oltSignal\.isError && !oltSignal\.data/);
});
check("G2 data lama dipertahankan dengan banner penyegaran gagal", () => {
  assert.match(page, /<StaleBanner/);
  assert.match(page, /oltTraffic\.isError && <StaleBanner/);
});
check("G11 dan G12 sumbu sinyal bersama dan satu sampel digambar titik", () => {
  assert.match(page, /signalDomain\(Math\.min/);
  assert.match(page, /axisTickLabels/);
  assert.match(page, /<ChartDot/);
  // Rx kartu per ONU kini OpticalBadge bersama (validRxDbm di dalamnya),
  // bukan teks polos: tanpa bacaan tampil strip seperti daftar ONU lain.
  assert.match(page, /<OpticalBadge dbm=\{o\.rx_power_dbm\} status=\{onuStatusKey\(o\)\}/);
});
check("G19 opsi retensi dinamis untuk nilai di luar daftar standar", () => {
  assert.match(page, /DAYS\.includes\(retention\[kind\]\)/);
  assert.match(page, /retentionDays\.map/);
});
check("G20 halaman grafik per ONU dijepit ke halaman terakhir", () => {
  assert.match(page, /const page = Math\.min\(onuPage, totalPages\)/);
  assert.match(page, /onuPage > totalPages\) setOnuPage\(totalPages\)/);
  assert.match(page, /<Pagination page=\{page\}/);
});
check("rentang baseline 1 hari, 2 hari, 1 minggu, 1 bulan dengan 48h ke 2d", () => {
  /* Label dan ambang celah satu sumber di shared.tsx sejak putaran 39. */
  for (const label of ['"1 hari"', '"2 hari"', '"1 minggu"', '"1 bulan"']) assert.ok(shared.includes(label), label);
  assert.match(page, /range === "48h" \? "2d"/);
  assert.match(shared, /"48h": 45 \* 60 \* 1000/);
  assert.match(page, /HISTORY_GAP_MS\[range\]/);
});
check("G29 tint KPI Suhu netral, tanpa ambang karangan", () => {
  assert.match(page, /<KpiCard flat label="Suhu"[\s\S]{0,300}?tint="idle"/);
});
check("1910 jendela Graph Data berakhir di sekarang, celah ekor terlihat", () => {
  assert.match(page, /const windowEnd = Math\.max\(\s*Date\.now\(\),/);
});
console.log(`\n${passed} pemeriksaan Graph Data lulus`);
