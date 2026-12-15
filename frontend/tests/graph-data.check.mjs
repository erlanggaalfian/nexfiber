/** Kontrak statis Settings -> Graph Data. */
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const page = await readFile(new URL("../src/pages/settings/GraphData.tsx", import.meta.url), "utf8");
const data = await readFile(new URL("../src/components/data.tsx", import.meta.url), "utf8");
const shared = await readFile(new URL("../src/components/onu/detail/shared.tsx", import.meta.url), "utf8");
const oltKpiRow = await readFile(new URL("../src/components/olt/OltKpiRow.tsx", import.meta.url), "utf8");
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
  for (const label of ["Preview", "Delete data", "Automatic delete retention"]) assert.ok(page.includes(label));
  assert.match(page, /<Confirm/);
});
check("tanggal dibatasi hari WIB dan OLT opsional", () => {
  /* Hari WIB satu sumber di data.tsx (jakartaDayKey) sejak putaran 39;
     halaman memakainya untuk batas tanggal. */
  assert.match(data, /APP_TIME_ZONE = "Asia\/Jakarta"/);
  assert.match(page, /jakartaDayKey\(Date\.now\(\)\)/);
  assert.match(page, /max={today}/);
  assert.match(page, /All OLTs in scope/);
});
check("bawaan OLT online pertama, bukan OLT pertama daftar", () => {
  /* Bentuk putaran 283: bawaan yang sama dihitung dari
     parameter alamat (olt sah menang, selain itu OLT
     online pertama) karena konteks grafik kini hidup di
     alamat. */
  assert.match(page, /olts\.find\(\(o\) => oltStatusIs\(o\.status, "online"\)\)\?\.id \?\? olts\[0\]\?\.id/);
  /* Parameter alamat di luar baris termuat daftar terpotong
     dipertahankan, bukan dikanonisasi ke OLT lain: vonis
     OLT hilang hanya dari daftar utuh (putaran 323). */
  assert.match(page, /oltParam !== null && \(olts\.some\(\(o\) => o\.id === oltParam\) \|\| oltsTruncated\)/);
});
check("galat histori per ONUs jujur: retry 404/403 berhenti dan kartu punya cabang galat", () => {
  assert.match(page, /e\.status === 404 \|\| e\.status === 403/);
  assert.match(page, /traffic\[i\]\?\.isError/);
  assert.match(page, /Failed to load traffic history\./);
  assert.match(page, /traffic\[i\]\?\.refetch\(\)/);
});
check("judul kartu mini jatuh ke serial number bila nama kosong", () => {
  // Satu helper bersama onuDisplayName (data.tsx): nama pelanggan,
  // nama devices, lalu serial number; string kosong/spasi berarti
  // tanpa nama. Kartu mini dan permukaan identitas lain memakainya.
  assert.match(page, /onuDisplayName\(o\)/);
  assert.match(data, /return onuName\(o\) \?\? o\.serial_number/);
  assert.match(data, /o\.customer_name\?\.trim\(\)/);
});
check("OLT never synced yet disebut utuh, bukan strip di tengah kalimat", () => {
  assert.match(page, /It has never synced\. Current ONU status is not known yet\./);
  assert.ok(!page.includes("sinkron last {fmtDateTime(d.last_sync_at)};"),
            "banner masih menyisipkan strip fmtDateTime(null) ke kalimat");
});
check("cakupan rata-rata signal parsial disebut sebagai rentang, field server lama tetap aman", () => {
  assert.match(page, /onu_measured\?: number \| null/);
  assert.match(page, /validRxDbm\(p\.rx_dbm\)/);
  // G13: cakupan disebut sebagai rentang terendah sampai tertinggi pada
  // rentang terpilih, bukan hanya titik last.
  assert.match(page, /Average coverage in this range: lowest/);
  assert.match(page, /signalPartial\.low\.onu_measured/);
  assert.match(page, /signalPartial\.high\.onu_measured/);
});
check("G1 kartu agregat punya cabang galat sendiri dan retry 404/403 berhenti", () => {
  assert.equal((page.match(/retry: retryHistori/g) ?? []).length, 3,
               "histori per ONUs, traffic OLT, dan signal OLT harus memakai penjaga yang sama");
  assert.match(page, /Failed to load OLT traffic history/);
  assert.match(page, /Failed to load OLT signal history/);
  assert.match(page, /oltTraffic\.isError && !oltTraffic\.data/);
  assert.match(page, /oltSignal\.isError && !oltSignal\.data/);
});
check("G2 data lama dipertahankan dengan banner penyegaran failed", () => {
  assert.match(page, /<StaleBanner/);
  assert.match(page, /oltTraffic\.isError && <StaleBanner/);
});
check("G11 dan G12 sumbu signal bersama dan satu sampel digambar titik", () => {
  assert.match(page, /signalDomain\(Math\.min/);
  assert.match(page, /axisTickLabels/);
  assert.match(page, /<ChartDot/);
  // Rx kartu per ONUs kini OpticalBadge bersama (validRxDbm di dalamnya),
  // bukan teks polos: no reading tampil strip seperti daftar ONUs lain.
  assert.match(page, /<OpticalBadge dbm=\{o\.rx_power_dbm\} status=\{onuStatusKey\(o\)\}/);
});
check("G19 opsi retensi dinamis untuk nilai di luar daftar standar", () => {
  assert.match(page, /DAYS\.includes\(retention\[kind\]\)/);
  assert.match(page, /retentionDays\.map/);
});
check("G20 halaman grafik per ONUs dijepit ke halaman last", () => {
  assert.match(page, /const page = Math\.min\(onuPage, totalPages\)/);
  assert.match(page, /onuPage > totalPages\) setOnuPage\(totalPages\)/);
  assert.match(page, /<Pagination page=\{page\}/);
});
check("rentang baseline 1 day, 2 days, 1 week, 1 month dengan 48h ke 2d", () => {
  /* Label dan ambang celah satu sumber di shared.tsx sejak putaran 39. */
  for (const label of ['"1 day"', '"2 days"', '"1 week"', '"1 month"']) assert.ok(shared.includes(label), label);
  assert.match(page, /range === "48h" \? "2d"/);
  /* Ambang celah 1,5x bucket backend (48h bucket 15 menit):
     satu bucket hilang berjarak dua bucket dan harus
     memutus garis, bukan dijembatani (putaran 285). */
  assert.match(shared, /"48h": 22\.5 \* 60 \* 1000/);
  assert.match(shared, /"30d": 3 \* 3600 \* 1000/);
  assert.match(page, /AGG_BUCKET_MS\[range\] \* 1\.5/);
  assert.ok(!page.includes("AGG_BUCKET_MS[range] * 2.5"), "ambang celah agregat 2,5x bucket menjembatani bucket hilang");
  assert.match(page, /HISTORY_GAP_MS\[range\]/);
});
check("G29 tint KPI Temperature netral, tanpa ambang karangan", () => {
  /* Rows KPI OLT satu sumber di OltKpiRow (putaran 91): halaman
     hanya meneruskan flat, tint dan segmennya tinggal di komponen. */
  assert.ok(page.includes("<OltKpiRow"), "Graph Data harus memakai OltKpiRow bersama");
  assert.match(oltKpiRow, /label="Temperature"[\s\S]{0,1600}?tint="idle"/);
  /* Konteks Temperature bersegmen (putaran 89): cap waktu patah sesudah
     koma seperti PairedTime, nowrap meluber dari kartu KPI ponsel
     (putaran 163). */
  assert.ok(oltKpiRow.includes('<span key="t" className="font-mono-num">{fmtDateTime(healthSyncAt ?? lastSyncAt)}</span>'), "waktu sinkron Temperature harus segmen utuh dari cap kesehatan (putaran 289)");
});
check("1910 jendela Graph Data berakhir di now, celah ekor terlihat", () => {
  assert.match(page, /const windowEnd = Math\.max\(\s*Date\.now\(\),/);
});
console.log(`\n${passed} pemeriksaan Graph Data lulus`);
