/** Pemeriksaan tata letak Dashboard di browser nyata (desktop 1440x900 + mobile 390x844).
 *
 *  Yang diperiksa: Top Bar baru 56px (sticky, AUDIT §4.1), tidak ada overflow
 *  horizontal di kedua viewport, 4 kartu KPI sejajar di desktop dan bertumpuk
 *  di mobile, kartu Distribusi sinyal Rx + Daftar OLT ter-render tanpa elemen terpotong.
 *
 *  Respons API di-stub HANYA untuk render halaman di harness ini — tidak ada data contoh
 *  yang masuk ke kode aplikasi. Dashboard tidak punya pemicu modal, jadi tidak ada
 *  pemeriksaan backdrop di file ini (backdrop diperiksa di configured.layout.mjs
 *  dan olt-detail.layout.mjs, yang membuka modal/drawer sungguhan).
 *
 *      node frontend/tests/dashboard.layout.mjs           # butuh `vite` di 127.0.0.1:5199
 */
import assert from "node:assert/strict";
import { chromium } from "/root/.npm/_npx/e41f203b7505f1fb/node_modules/playwright-core/index.mjs";

const BASE = process.env.BASE ?? "http://127.0.0.1:5199";
const OUT = process.env.OUT ?? "/tmp/dashboard";

const me = { id: 1, username: "demo", full_name: "Demo", role: "admin", admin_id: null, must_change_password: false };
const systemStatus = { worker_alive: true, worker_heartbeat_at: "2026-11-30T14:00:00Z", jobs_pending: 0, last_poll_at: "2026-11-30T14:00:00Z" };
const dashboard = {
  olt_by_status: { online: 1 },
  onu_by_status: { online: 2, offline: 1 },
  onu_by_signal: { good: 2, fair: 0, weak: 0, critical: 0, los: 1 },
  unconfigured: 1,
  last_poll_at: "2026-11-30T14:00:00Z",
  olts: [{
    id: 10, name: "OLT-UJI", host: "192.0.2.1", vendor: "zte", model: "C320",
    firmware_version: "V1.0", cli_protocol: "ssh", cli_port: 22, cli_username: "admin",
    snmp_port: 161, pon_port_count: 4, max_onu_per_port: 64, location: null,
    status: "online", last_sync_at: "2026-11-30T14:00:00Z", last_error: null, is_active: true,
    owner_id: 1, owner_name: "demo", access_user_ids: [], onu_count: 3, onu_online: 2, onu_los: 0,
    cpu_pct: 12, ram_pct: 41, temperature_c: 44,
  }],
  recent_activity: [{
    id: 1, created_at: "2026-11-30T14:01:00Z", username: "demo", action: "onu.authorize",
    category: "authorize", olt_id: 10, olt_name: "OLT-UJI", onu_id: 91, onu_serial: "AAAA00000001",
    entity_type: "onu", entity_id: "AAAA00000001", success: true, raw_command: null, raw_output: null,
  }],
  attention: [],
};

const routes = [
  [/\/api\/auth\/me$/, me],
  [/\/api\/system\/status$/, systemStatus],
  [/\/api\/onus\/pending$/, []],
  [/\/api\/dashboard$/, dashboard],
];

const browser = await chromium.launch({
  executablePath: "/root/.cache/ms-playwright/chromium-1234/chrome-linux64/chrome",
  args: ["--no-sandbox"],
});
const ctx = await browser.newContext();
await ctx.addInitScript(() => localStorage.setItem("token", "harness"));
await ctx.route("**/api/**", async (route) => {
  const url = route.request().url();
  for (const [re, body] of routes) {
    if (re.test(url)) return route.fulfill({ json: body });
  }
  return route.fulfill({ status: 404, json: { detail: "tidak distub" } });
});

const page = await ctx.newPage();
let checks = 0;
for (const [view, width, height] of [["desktop-1440", 1440, 900], ["mobile-390", 390, 844]]) {
  await page.setViewportSize({ width, height });
  await page.goto(`${BASE}/`, { waitUntil: "networkidle" });
  // Penanda siap-render yang stabil: kartu Distribusi sinyal Rx hanya ada setelah
  // Dashboard benar-benar ter-render.
  await page.waitForSelector("text=Distribusi sinyal Rx", { timeout: 20_000 });

  // Top Bar baru (AUDIT §4.1): sticky, 56px (h-14), menempel di atas.
  const bar = await page.evaluate(() => {
    const h = [...document.querySelectorAll("header")].find((e) => e.offsetParent !== null);
    if (!h) return null;
    const r = h.getBoundingClientRect();
    return { height: Math.round(r.height), top: Math.round(r.top), position: getComputedStyle(h).position };
  });
  assert.ok(bar, `${view}: top bar tidak ditemukan`);
  assert.equal(bar.position, "sticky", `${view}: top bar bukan sticky (${bar.position})`);
  assert.ok(Math.abs(bar.height - 56) <= 1, `${view}: tinggi top bar ${bar.height}px, harus 56px`);
  assert.ok(bar.top <= 1, `${view}: top bar tidak menempel di atas (top ${bar.top}px)`);

  const over = await page.evaluate(() => ({
    doc: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    worst: [...document.querySelectorAll("*")]
      .filter((e) => e.scrollWidth - e.clientWidth > 1)
      .filter((e) => {
        const c = e.className.toString();
        return !c.includes("overflow-x-auto") && !c.includes("sr-only");
      })
      .map((e) => `${e.tagName}.${e.className}`.slice(0, 90) + ` ${e.scrollWidth}/${e.clientWidth}`),
    leaves: [...document.querySelectorAll("*")]
      .filter((e) => e.children.length === 0 && e.getBoundingClientRect().right > document.documentElement.clientWidth + 1)
      .map((e) => `${e.tagName}.${e.className}`.slice(0, 70) + ` right=${Math.round(e.getBoundingClientRect().right)}`),
  }));
  assert.ok(over.doc <= 1, `${view}: overflow horizontal ${over.doc}px`);
  assert.deepEqual(over.worst, [], `${view}: elemen meluber tanpa overflow-x-auto`);
  assert.deepEqual(over.leaves, [], `${view}: elemen daun terpotong di kanan`);

  // Elemen kunci halaman harus terlihat.
  for (const label of ["Total ONU", "Online", "LOS", "Tidak online", "Distribusi sinyal Rx", "Perlu perhatian", "Daftar OLT", "Ringkasan jaringan", "Aktivitas terbaru"]) {
    assert.ok(await page.getByText(label, { exact: true }).first().isVisible(),
      `${view}: label "${label}" tidak terlihat`);
  }
  assert.ok(await page.getByText("OLT-UJI").first().isVisible(), `${view}: baris tabel OLT tidak terlihat`);

  // 4 kartu KPI: sejajar satu baris di desktop, bertumpuk di mobile.
  const kpiY = [];
  for (const label of ["Total ONU", "Online", "LOS", "Tidak online"]) {
    const box = await page.getByText(label, { exact: true }).first().boundingBox();
    assert.ok(box, `${view}: kartu KPI "${label}" tanpa bounding box`);
    kpiY.push(Math.round(box.y));
  }
  if (view === "desktop-1440") {
    assert.ok(Math.max(...kpiY) - Math.min(...kpiY) <= 1, `${view}: kartu KPI tidak sejajar (y=${kpiY.join(",")})`);
  } else {
    assert.ok(kpiY[3] > kpiY[0], `${view}: kartu KPI tidak bertumpuk (y=${kpiY.join(",")})`);
  }

  await page.screenshot({ path: `${OUT}-${view}.png`, fullPage: true });
  checks += 1;
  console.log(`ok  ${view}: top bar 56px + KPI + tanpa overflow -> ${OUT}-${view}.png`);
}
await browser.close();
console.log(`\n${checks} pemeriksaan layout Dashboard lulus`);
