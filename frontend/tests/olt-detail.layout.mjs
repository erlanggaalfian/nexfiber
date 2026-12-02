/** Pemeriksaan tata letak Detail OLT di browser nyata (desktop 1440x900 + mobile 390x844).
 *
 *  Yang diperiksa: Top Bar baru 56px (sticky, AUDIT §4.1), tidak ada overflow
 *  horizontal di kedua viewport, strip metrik tab Monitoring + tab bar tanpa elemen
 *  terpotong, serta drawer Tambah VLAN di tab VLAN: drawer muncul di atas
 *  backdrop lembut terpadu (dokumen §5.5 / DESIGN §15.8 butir 7, Tahap 5:
 *  bg-black/40 blur 2px), lebarnya tidak melebihi viewport,
 *  dan menutup dengan Escape.
 *
 *  Respons API di-stub HANYA untuk render halaman di harness ini — tidak ada data contoh
 *  yang masuk ke kode aplikasi.
 *
 *      node frontend/tests/olt-detail.layout.mjs           # butuh `vite` di 127.0.0.1:5199
 */
import assert from "node:assert/strict";
import { chromium } from "/root/.npm/_npx/e41f203b7505f1fb/node_modules/playwright-core/index.mjs";

const BASE = process.env.BASE ?? "http://127.0.0.1:5199";
const OUT = process.env.OUT ?? "/tmp/olt-detail";

const me = { id: 1, username: "demo", full_name: "Demo", role: "admin", admin_id: null, must_change_password: false };
const systemStatus = { worker_alive: true, worker_heartbeat_at: "2026-11-30T14:00:00Z", jobs_pending: 0, last_poll_at: "2026-11-30T14:00:00Z" };
const detail = {
  id: 10, name: "OLT-UJI", host: "192.0.2.1", vendor: "zte", model: "C320",
  firmware_version: "V1.0", cli_protocol: "ssh", cli_port: 22, cli_username: "admin",
  snmp_port: 161, pon_port_count: 4, max_onu_per_port: 64, location: null,
  status: "online", last_sync_at: "2026-11-30T14:00:00Z", last_error: null, is_active: true,
  owner_id: 1, owner_name: "demo", access_user_ids: [], onu_count: 2,
  onu_by_status: { online: 2 },
  cpu_pct: 12, ram_pct: 41, temperature_c: 44, uptime_seconds: 86400,
  software_version: "V1.0", sys_name: null, sys_location: null,
  cards: [{
    slot: 1, cfg_type: "GTGO", real_type: "GTGO", port_count: 4,
    hardware_version: "H1", software_version: "V1.0", status: "active",
    cpu_pct: null, ram_pct: null,
  }],
  pon_ports: [{
    id: 3, slot: 1, port: 1, ifindex: 1, oper_state: "up",
    onu_count: 2, capacity: 64, last_sync_at: "2026-11-30T14:00:00Z",
  }],
  uplink_ports: ["gei_1/1"],
};

const routes = [
  [/\/api\/auth\/me$/, me],
  [/\/api\/system\/status$/, systemStatus],
  [/\/api\/onus\/pending$/, []],
  [/\/api\/olts\/10\/detail$/, detail],
  [/\/api\/vlans(\?|$)/, []],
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

/** Pemeriksaan overflow yang sama di tiap viewport/tab: dokumen, elemen meluber, daun terpotong. */
async function assertNoOverflow(page, view, where) {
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
  assert.ok(over.doc <= 1, `${view}/${where}: overflow horizontal ${over.doc}px`);
  assert.deepEqual(over.worst, [], `${view}/${where}: elemen meluber tanpa overflow-x-auto`);
  assert.deepEqual(over.leaves, [], `${view}/${where}: elemen daun terpotong di kanan`);
}

const page = await ctx.newPage();
let checks = 0;
for (const [view, width, height] of [["desktop-1440", 1440, 900], ["mobile-390", 390, 844]]) {
  await page.setViewportSize({ width, height });
  await page.goto(`${BASE}/olt/10`, { waitUntil: "networkidle" });
  // Penanda siap-render yang stabil: label metrik strip Monitoring.
  await page.waitForSelector("text=Uptime", { timeout: 20_000 });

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

  await assertNoOverflow(page, view, "monitoring");

  // Elemen kunci: nama OLT, strip metrik di tab Monitoring, semua tab baru.
  assert.ok(await page.getByText("OLT-UJI").first().isVisible(), `${view}: nama OLT tidak terlihat`);
  await page.getByRole("tab", { name: /^Monitoring/ }).click();
  for (const label of ["CPU", "RAM", "Suhu", "Uptime"]) {
    assert.ok(await page.getByText(label, { exact: true }).first().isVisible(),
      `${view}: metrik "${label}" tidak terlihat`);
  }
  for (const tab of ["Detail OLT", "Kartu OLT", "Port PON", "Uplink", "VLAN", "Daftar ONU", "Pool IP", "ACL Remote", "Profil VoIP", "Monitoring", "Lanjutan"]) {
    assert.ok(await page.getByRole("tab", { name: new RegExp(`^${tab}`) }).isVisible(),
      `${view}: tab "${tab}" tidak terlihat`);
  }
  await page.screenshot({ path: `${OUT}-${view}-monitoring.png`, fullPage: true });

  // Tab VLAN + drawer Tambah VLAN: drawer di atas backdrop lembut terpadu
  // (dokumen §5.5 / DESIGN §15.8 butir 7, Tahap 5: bg-black/40 blur 2px,
  // menggantikan frosted AUDIT §4.2), lebar tidak melebihi viewport, tutup
  // dengan Escape.
  await page.getByRole("tab", { name: /^VLAN$/ }).click();
  await page.waitForSelector("text=Tambah VLAN", { timeout: 5_000 });
  await assertNoOverflow(page, view, "vlans");
  await page.getByRole("button", { name: "Tambah VLAN" }).click();
  const dialog = page.locator("[role=dialog]");
  await dialog.waitFor({ state: "visible", timeout: 5_000 });
  await page.waitForFunction(
    () => document.querySelector("[role=dialog]")?.textContent?.includes("Tambah VLAN") ?? false,
    null, { timeout: 5_000 },
  );
  await page.waitForFunction(() => {
    const d = document.querySelector("[role=dialog]");
    return d !== null && Number(getComputedStyle(d).opacity) > 0.99;
  }, null, { timeout: 5_000 });
  await page.screenshot({ path: `${OUT}-${view}-vlan-drawer.png` });
  const modal = await page.evaluate(() => {
    const dlg = document.querySelector("[role=dialog]");
    const vw = document.documentElement.clientWidth;
    const vh = document.documentElement.clientHeight;
    const box = dlg.getBoundingClientRect();
    const bd = [...document.querySelectorAll("*")].find((e) => e.className.toString().includes("bg-black/40"));
    const br = bd ? bd.getBoundingClientRect() : null;
    const cs = bd ? getComputedStyle(bd) : null;
    return {
      doc: document.documentElement.scrollWidth - vw,
      wide: Math.round(box.width) - vw,
      right: Math.round(box.right) - vw,
      backdrop: bd ? {
        w: Math.round(br.width), h: Math.round(br.height), vw, vh,
        blur: cs.backdropFilter || cs.webkitBackdropFilter || "",
      } : null,
    };
  });
  assert.ok(modal.doc <= 1, `${view}: drawer membuat overflow halaman (${modal.doc}px)`);
  assert.ok(modal.wide <= 0, `${view}: drawer lebih lebar dari viewport (${modal.wide}px)`);
  assert.ok(modal.right <= 1, `${view}: drawer keluar sisi kanan (${modal.right}px)`);
  assert.ok(modal.backdrop, `${view}: backdrop lembut (bg-black/40) tidak ditemukan`);
  assert.ok(modal.backdrop.w >= modal.backdrop.vw - 1 && modal.backdrop.h >= modal.backdrop.vh - 1,
    `${view}: backdrop tidak menutup viewport (${modal.backdrop.w}x${modal.backdrop.h})`);
  assert.ok(modal.backdrop.blur.includes("blur"),
    `${view}: backdrop tanpa blur (${modal.backdrop.blur})`);
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached", timeout: 5_000 });

  checks += 1;
  console.log(`ok  ${view}: top bar 56px + monitoring/vlans + drawer tanpa overflow -> ${OUT}-${view}-monitoring.png`);
}
await browser.close();
console.log(`\n${checks} pemeriksaan layout Detail OLT lulus`);
