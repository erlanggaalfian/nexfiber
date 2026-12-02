/** Pemeriksaan tata letak Configured di browser nyata (desktop 1440x900 + mobile 390x844).
 *
 *  Yang diperiksa: Top Bar baru 56px (sticky, AUDIT §4.1), tidak ada overflow
 *  horizontal di kedua viewport, tabel responsif (desktop) / daftar kartu
 *  (mobile) tanpa elemen terpotong, serta modal konfirmasi aksi massal:
 *  dialog muncul di atas backdrop lembut terpadu (dokumen §5.5 / DESIGN
 *  §15.8 butir 7, Tahap 5: bg-black/40 blur 2px), lebarnya tidak
 *  melebihi viewport, dan menutup dengan Escape.
 *
 *  Respons API di-stub HANYA untuk render halaman di harness ini — tidak ada data contoh
 *  yang masuk ke kode aplikasi. Nama pelanggan panjang sengaja dipakai supaya
 *  perilaku wrap (bukan truncate) ikut terukur.
 *
 *      node frontend/tests/configured.layout.mjs           # butuh `vite` di 127.0.0.1:5199
 */
import assert from "node:assert/strict";
import { chromium } from "/root/.npm/_npx/e41f203b7505f1fb/node_modules/playwright-core/index.mjs";

const BASE = process.env.BASE ?? "http://127.0.0.1:5199";
const OUT = process.env.OUT ?? "/tmp/configured";

const me = { id: 1, username: "demo", full_name: "Demo", role: "admin", admin_id: null, must_change_password: false };
const systemStatus = { worker_alive: true, worker_heartbeat_at: "2026-11-30T14:00:00Z", jobs_pending: 0, last_poll_at: "2026-11-30T14:00:00Z" };
const olts = [{ id: 10, name: "OLT-UJI", host: "192.0.2.1", vendor: "zte", model: "C320" }];
const onuRow = (id, serial, customer, rx) => ({
  id, serial_number: serial, name: null, customer_name: customer, customer_id: `C-${id}`,
  olt_id: 10, olt_name: "OLT-UJI", slot: 1, port: 6, onu_index: id, onu_type: "F670L",
  status: "online", config_state: "configured", admin_state: "enabled",
  rx_power_dbm: rx, olt_rx_power_dbm: -24.0,
  download_profile_name: "50M-DN", upload_profile_name: "50M-UP",
  vlan_number: 1020, zone_name: "Zona Uji", splitter_name: "ODP-01",
  last_seen_at: "2026-11-30T07:00:00Z", last_down_at: null, last_down_reason: null,
});
const onusPage = {
  items: [
    onuRow(91, "AAAA00000001", "Pelanggan Uji Dengan Nama Yang Sangat Panjang Sekali", -22.1),
    onuRow(92, "BBBB00000002", "Pelanggan Kedua", -26.4),
  ],
  total: 2, page: 1, size: 50,
};
const vlans = [{ id: 1, olt_id: 10, vlan_id: 1020, name: "Internet", type: "internet", description: null, gemport: null, tag_action: "tag", user_vlan: null, uplink_ports: {}, is_active: true }];
const zones = [{ id: 2, owner_id: 1, name: "Zona Uji", external_id: null, latitude: null, longitude: null, splitter_count: 1, onu_count: 2 }];
const splitters = [{
  id: 4, name: "ODP-01", code: null, type: "1:8", ratio: "1:8", capacity: 8, zone_id: 2,
  zone_name: "Zona Uji", parent_id: null, parent_name: null, olt_id: 10, pon_port_id: 3,
  location: null, latitude: null, longitude: null, insertion_loss_db: null, notes: null, onu_count: 2,
}];
const profiles = [
  { id: 1, name: "50M-DN", direction: "download", speed_kbps: 50000, olt_id: null, device_profile_id: null },
  { id: 2, name: "50M-UP", direction: "upload", speed_kbps: 50000, olt_id: null, device_profile_id: null },
];
const onuTypes = [{
  id: 7, pon_type: "gpon", name: "F670L", eth_ports: 4, wifi_ssids: 4, voip_ports: 2,
  catv: false, capability: "routing", allow_custom_profiles: true,
}];

const routes = [
  [/\/api\/auth\/me$/, me],
  [/\/api\/system\/status$/, systemStatus],
  [/\/api\/onus\/pending$/, []],
  [/\/api\/onus(\?|$)/, onusPage],
  [/\/api\/olts$/, olts],
  [/\/api\/vlans$/, vlans],
  [/\/api\/zones$/, zones],
  [/\/api\/splitters$/, splitters],
  [/\/api\/speed-profiles$/, profiles],
  [/\/api\/onu-types$/, onuTypes],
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
  await page.goto(`${BASE}/configured`, { waitUntil: "networkidle" });
  // Penanda siap-render yang stabil: nama pelanggan baris pertama.
  await page.waitForSelector("text=Pelanggan Uji Dengan Nama Yang Sangat Panjang Sekali >> visible=true", { timeout: 20_000 });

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

  // Elemen kunci halaman: baris data + kontrol halaman terlihat.
  assert.ok(await page.getByText("Pelanggan Kedua").first().isVisible(), `${view}: baris kedua tidak terlihat`);
  assert.ok(await page.getByLabel("Cari ONU").isVisible(), `${view}: kotak cari tidak terlihat`);
  assert.ok(await page.getByRole("button", { name: "Export CSV" }).isVisible(), `${view}: tombol Export CSV tidak terlihat`);
  if (view === "desktop-1440") {
    assert.ok(await page.getByText("Nama pelanggan", { exact: true }).first().isVisible(),
      `${view}: header kolom "Nama pelanggan" tidak terlihat`);
    // Tahap 3 Precision Utility: kolom "Serial number" dilebur ke kolom Nama
    // pelanggan (SN mono-num di bawah nama) — headernya tidak ada lagi, tapi
    // SN baris pertama tetap harus tampil di sel identitas yang sama.
    // Dibatasi ke tbody: kartu mobile (tersembunyi di desktop) juga memuat
    // SN yang sama dan mendahului tabel di DOM.
    assert.ok(await page.locator("table tbody").getByText("AAAA00000001").first().isVisible(),
      `${view}: SN baris pertama tidak terlihat di kolom Nama pelanggan`);
  }

  // Modal konfirmasi aksi massal: pilih satu baris, buka Reboot, periksa dialog
  // + backdrop lembut terpadu (dokumen §5.5 / DESIGN §15.8 butir 7, Tahap 5:
  // bg-black/40 blur 2px, menggantikan frosted AUDIT §4.2), lalu tutup
  // dengan Escape.
  await page.getByLabel("Pilih AAAA00000001").click();
  await page.waitForSelector("text=1 dipilih", { timeout: 5_000 });
  await page.getByRole("button", { name: "Reboot" }).click();
  const dialog = page.locator("[role=dialog]");
  await dialog.waitFor({ state: "visible", timeout: 5_000 });
  await page.waitForFunction(
    () => document.querySelector("[role=dialog]")?.textContent?.includes("Reboot 1 ONU?") ?? false,
    null, { timeout: 5_000 },
  );
  await page.waitForFunction(() => {
    const d = document.querySelector("[role=dialog]");
    return d !== null && Number(getComputedStyle(d).opacity) > 0.99;
  }, null, { timeout: 5_000 });
  await page.screenshot({ path: `${OUT}-${view}-bulk-confirm.png` });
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
  assert.ok(modal.doc <= 1, `${view}: modal membuat overflow halaman (${modal.doc}px)`);
  assert.ok(modal.wide <= 0, `${view}: modal lebih lebar dari viewport (${modal.wide}px)`);
  assert.ok(modal.right <= 1, `${view}: modal keluar sisi kanan (${modal.right}px)`);
  assert.ok(modal.backdrop, `${view}: backdrop lembut (bg-black/40) tidak ditemukan`);
  assert.ok(modal.backdrop.w >= modal.backdrop.vw - 1 && modal.backdrop.h >= modal.backdrop.vh - 1,
    `${view}: backdrop tidak menutup viewport (${modal.backdrop.w}x${modal.backdrop.h})`);
  assert.ok(modal.backdrop.blur.includes("blur"),
    `${view}: backdrop tanpa blur (${modal.backdrop.blur})`);
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "detached", timeout: 5_000 });

  await page.screenshot({ path: `${OUT}-${view}.png`, fullPage: true });
  checks += 1;
  console.log(`ok  ${view}: top bar 56px + tabel/kartu + modal bulk tanpa overflow -> ${OUT}-${view}.png`);
}
await browser.close();
console.log(`\n${checks} pemeriksaan layout Configured lulus`);
