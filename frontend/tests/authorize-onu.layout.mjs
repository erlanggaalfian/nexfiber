/** Pemeriksaan tata letak Form Otorisasi ONU di browser nyata (desktop 1440x900 + mobile 390x844).
 *
 *  Yang diperiksa: Top Bar baru 56px (sticky, AUDIT §4.1), tidak ada overflow
 *  horizontal di kedua viewport, form dua kolom sejajar di desktop dan satu
 *  kolom bertumpuk di mobile (DESIGN §12.4), serta footer aksi sticky di
 *  bawah layar mobile dengan tombol Otorisasi penuh lebar.
 *
 *  Respons API di-stub HANYA untuk render halaman di harness ini — tidak ada data contoh
 *  yang masuk ke kode aplikasi. Halaman ini tidak punya pemicu modal, jadi tidak ada
 *  pemeriksaan backdrop di file ini (backdrop diperiksa di configured.layout.mjs
 *  dan olt-detail.layout.mjs, yang membuka modal/drawer sungguhan).
 *
 *      node frontend/tests/authorize-onu.layout.mjs           # butuh `vite` di 127.0.0.1:5199
 */
import assert from "node:assert/strict";
import { chromium } from "/root/.npm/_npx/e41f203b7505f1fb/node_modules/playwright-core/index.mjs";

const BASE = process.env.BASE ?? "http://127.0.0.1:5199";
const OUT = process.env.OUT ?? "/tmp/authorize-onu";
const SERIAL = "AAAA00000001";

const me = { id: 1, username: "demo", full_name: "Demo", role: "admin", admin_id: null, must_change_password: false };
const systemStatus = { worker_alive: true, worker_heartbeat_at: "2026-11-30T14:00:00Z", jobs_pending: 0, last_poll_at: "2026-11-30T14:00:00Z" };
const pending = [{
  id: 1, olt_id: 10, olt_name: "OLT-UJI", pon_port_id: 3, slot: 1, port: 6,
  serial_number: SERIAL, onu_type: "F670L",
  first_seen_at: "2026-11-30T06:00:00Z", last_seen_at: "2026-11-30T07:00:00Z",
}];
const onuTypes = [{
  id: 7, pon_type: "gpon", name: "F670L", eth_ports: 4, wifi_ssids: 4, voip_ports: 2,
  catv: false, capability: "routing", allow_custom_profiles: true,
}];
const profiles = [
  { id: 1, name: "50M-DN", direction: "download", speed_kbps: 50000, olt_id: 10, device_profile_id: null },
  { id: 2, name: "50M-UP", direction: "upload", speed_kbps: 50000, olt_id: 10, device_profile_id: null },
];
const vlans = [{ id: 1, olt_id: 10, vlan_id: 1020, name: "Internet", type: "internet", description: null, gemport: null, tag_action: "tag", user_vlan: null, uplink_ports: {}, is_active: true }];
const zones = [{ id: 2, owner_id: 1, name: "Zona Uji", external_id: null, latitude: null, longitude: null, splitter_count: 1, onu_count: 0 }];
const splitters = [{
  id: 4, name: "ODP-01", code: null, type: "1:8", ratio: "1:8", capacity: 8, zone_id: 2,
  zone_name: "Zona Uji", parent_id: null, parent_name: null, olt_id: 10, pon_port_id: 3,
  location: null, latitude: null, longitude: null, insertion_loss_db: null, notes: null, onu_count: 0,
}];

const routes = [
  [/\/api\/auth\/me$/, me],
  [/\/api\/system\/status$/, systemStatus],
  [/\/api\/onus\/pending$/, pending],
  [/\/api\/onu-types/, onuTypes],
  [/\/api\/speed-profiles/, profiles],
  [/\/api\/vlans/, vlans],
  [/\/api\/zones$/, zones],
  [/\/api\/splitters$/, splitters],
  [/\/api\/onu-presets$/, []],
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
  await page.goto(`${BASE}/unconfigured/authorize/10/${SERIAL}`, { waitUntil: "networkidle" });
  // Penanda siap-render yang stabil: field wajib pertama di form.
  await page.waitForSelector("text=Nama pelanggan", { timeout: 20_000 });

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

  // Elemen kunci form harus terlihat: identitas SN, field wajib, tombol aksi.
  assert.ok(await page.getByText(SERIAL).first().isVisible(), `${view}: serial ONU tidak terlihat`);
  for (const label of ["Tipe ONU", "Nama pelanggan", "Mode WAN", "VLAN"]) {
    assert.ok(await page.getByText(label, { exact: false }).first().isVisible(),
      `${view}: field "${label}" tidak terlihat`);
  }
  const submit = page.getByRole("button", { name: "Otorisasi", exact: true });
  assert.ok(await submit.isVisible(), `${view}: tombol Otorisasi tidak terlihat`);
  assert.ok(await page.getByRole("button", { name: "Batal" }).isVisible(), `${view}: tombol Batal tidak terlihat`);

  // Dua kolom sejajar di desktop (Layanan kiri, Pelanggan kanan), satu kolom
  // bertumpuk di mobile (DESIGN §12.4).
  const typeBox = await page.getByText("Tipe ONU", { exact: false }).first().boundingBox();
  const nameBox = await page.getByText("Nama pelanggan", { exact: false }).first().boundingBox();
  assert.ok(typeBox && nameBox, `${view}: bounding box field tidak didapat`);
  if (view === "desktop-1440") {
    assert.ok(Math.abs(typeBox.y - nameBox.y) <= 2,
      `${view}: kolom form tidak sejajar (Tipe ONU y=${Math.round(typeBox.y)}, Nama pelanggan y=${Math.round(nameBox.y)})`);
    assert.ok(nameBox.x > typeBox.x + typeBox.width,
      `${view}: kolom Pelanggan tidak di kanan kolom Layanan`);
  } else {
    assert.ok(nameBox.y > typeBox.y,
      `${view}: form tidak bertumpuk di mobile (Tipe ONU y=${Math.round(typeBox.y)}, Nama pelanggan y=${Math.round(nameBox.y)})`);
    // Footer aksi sticky di bawah layar mobile, tombol Otorisasi penuh lebar.
    const foot = await page.evaluate(() => {
      const btn = [...document.querySelectorAll("button")].find((b) => b.textContent.trim() === "Otorisasi");
      if (!btn) return null;
      const wrap = btn.closest("div[class*=sticky]");
      if (!wrap) return { sticky: false };
      const r = wrap.getBoundingClientRect();
      const b = btn.getBoundingClientRect();
      return {
        sticky: true,
        bottom: Math.round(r.bottom),
        vh: document.documentElement.clientHeight,
        btnWidth: Math.round(b.width),
        wrapWidth: Math.round(r.width),
      };
    });
    assert.ok(foot?.sticky, `${view}: footer aksi tidak sticky di mobile`);
    assert.ok(Math.abs(foot.bottom - foot.vh) <= 1,
      `${view}: footer aksi tidak menempel di bawah layar (bottom ${foot.bottom}px, vh ${foot.vh}px)`);
    assert.ok(foot.btnWidth >= foot.wrapWidth * 0.4,
      `${view}: tombol Otorisasi tidak penuh lebar di mobile (${foot.btnWidth}px dari ${foot.wrapWidth}px)`);
  }

  await page.screenshot({ path: `${OUT}-${view}.png`, fullPage: true });
  checks += 1;
  console.log(`ok  ${view}: top bar 56px + form tanpa overflow -> ${OUT}-${view}.png`);
}
await browser.close();
console.log(`\n${checks} pemeriksaan layout Otorisasi ONU lulus`);
