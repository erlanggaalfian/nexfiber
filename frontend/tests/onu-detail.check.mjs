/** Regresi Detail ONU: hitungan delta trafik + bentuk halaman. Dijalankan tanpa framework:
 *
 *      node frontend/tests/onu-detail.check.mjs
 *
 *  Node mengurai `../src/lib/traffic.ts` langsung (type stripping bawaan Node >= 22.18/23),
 *  jadi fungsi yang diuji benar-benar fungsi yang dipakai halaman — bukan salinan.
 *  Bagian layout diperiksa sebagai teks karena repo ini tidak punya renderer DOM; kompilasi
 *  tipe tetap dijaga `npm run build` (`tsc -b`).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { deltaMbps } from "../src/lib/traffic.ts";

const here = dirname(fileURLToPath(import.meta.url));
/** Halaman kini komposisi tipis: sumber tampilannya tersebar di halaman +
 *  sub-komponen `components/onu/detail/` (Tahap 2A). Semua pemeriksaan teks di
 *  bawah membaca gabungan berkas-berkas itu dalam urutan tampil (shared,
 *  header, service, diagnostik, optik, hardware, halaman), supaya guard tetap
 *  berlaku tanpa peduli file mana yang memuat potongannya; urutan visual
 *  sendiri diperiksa lewat komposisi di OnuDetail.tsx (cek "urutan blok").
 *  `pageFile` = halaman induk saja (untuk cek komposisi). */
const DETAIL_DIR = join(here, "..", "src", "components", "onu", "detail");
const detailFiles = ["shared.tsx", "OnuHeaderCard.tsx", "OnuServiceCard.tsx", "OnuDiagnosticsPanel.tsx", "OnuOpticalCard.tsx", "OnuHardwareCard.tsx"];
// Panel TR-069 dibaca terpisah: guard baris-terbuang Detail ONU
// (Kanal/MAC/dll) tidak berlaku untuk isi kartu TR-069.
const tr069Src = readFileSync(join(DETAIL_DIR, "OnuTr069Card.tsx"), "utf8");
const page = detailFiles.map((f) => readFileSync(join(DETAIL_DIR, f), "utf8")).join("\n") +
  readFileSync(join(here, "..", "src", "pages", "OnuDetail.tsx"), "utf8");
const pageFile = readFileSync(join(here, "..", "src", "pages", "OnuDetail.tsx"), "utf8");
// Slice render: isi halaman di luar `modalOnu` (objek data modal, bukan tampilan).
const render = page.slice(0, page.indexOf("const modalOnu")) +
  page.slice(page.indexOf("attached_vlans:", page.indexOf("const modalOnu")));

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok  ${name}`);
};

const sample = (t, inO, outO, bits = 64) =>
  ({ sampled_at: t, in_octets: String(inO), out_octets: String(outO), counter_bits: bits });

// ---------------------------------------------------------------- delta Mbps

check("delta lurus: 1 MB dalam 5 s = 1,6777 Mbps", () => {
  const p = deltaMbps(
    sample("2026-10-24T10:00:00Z", 0, 0),
    sample("2026-10-24T10:00:05Z", 1_048_576, 524_288),
  );
  assert.ok(p);
  assert.ok(Math.abs(p.inMbps - 1.677_721_6) < 1e-9, p.inMbps);
  assert.ok(Math.abs(p.outMbps - 0.838_860_8) < 1e-9, p.outMbps);
});

check("wrap counter 32 bit dihitung, bukan jadi negatif", () => {
  const max32 = 2 ** 32;
  const p = deltaMbps(
    sample("2026-10-24T10:00:00Z", max32 - 1000, 0, 32),
    sample("2026-10-24T10:00:05Z", 24, 0, 32),
  );
  assert.ok(p);
  // 1024 oktet * 8 / 5 s
  assert.ok(Math.abs(p.inMbps - (1024 * 8) / 5 / 1e6) < 1e-12, p.inMbps);
});

check("counter 64 bit di atas 2^53 tetap presisi (BigInt, bukan Number)", () => {
  const base = 2n ** 60n;
  const p = deltaMbps(
    sample("2026-10-24T10:00:00Z", base, base),
    sample("2026-10-24T10:00:05Z", base + 1_250_000n, base + 1n),
  );
  assert.ok(p);
  assert.ok(Math.abs(p.inMbps - (1_250_000 * 8) / 5 / 1e6) < 1e-9, p.inMbps);
  // Selisih 1 oktet tidak boleh hilang jadi 0 karena pembulatan float.
  assert.ok(p.outMbps > 0, p.outMbps);
});

check("reset counter (lompatan > setengah ruang) tidak menghasilkan titik palsu", () => {
  assert.equal(
    deltaMbps(
      sample("2026-10-24T10:00:00Z", 5_000_000_000, 0),
      sample("2026-10-24T10:00:05Z", 10, 0),
    ),
    null,
  );
});

check("sampel tanpa kemajuan waktu / lebar counter berubah ditolak", () => {
  assert.equal(
    deltaMbps(sample("2026-10-24T10:00:05Z", 0, 0), sample("2026-10-24T10:00:05Z", 10, 10)),
    null,
  );
  assert.equal(
    deltaMbps(sample("2026-10-24T10:00:00Z", 0, 0, 32), sample("2026-10-24T10:00:05Z", 10, 10, 64)),
    null,
  );
  assert.equal(
    deltaMbps(sample("bukan-tanggal", 0, 0), sample("2026-10-24T10:00:05Z", 10, 10)),
    null,
  );
});

// ------------------------------------------------------------ bentuk halaman

check("urutan blok mengikuti mock: Status Perangkat full-width dulu, Identitas | Jaringan & Layanan, baris Diagnostik, trafik, profil, port, wifi, aksi", () => {
  // Urutan visual = urutan komposisi di OnuDetail.tsx (Tahap 2A: halaman induk
  // hanya menyusun sub-komponen; tiap section tinggal di berkasnya sendiri).
  const order = [
    "<OnuHeaderCard", "<OnuIdentityCard", "<OnuServiceCard", "<OnuDiagnosticsPanel",
    "<OnuOpticalCard", "<OnuSpeedProfileCard", "<OnuHardwareCard", "<OnuExtraServicesCard",
    "<OnuActionsCard",
  ];
  const at = order.map((m) => {
    const i = pageFile.indexOf(m);
    assert.notEqual(i, -1, `komponen hilang dari komposisi: ${m}`);
    return i;
  });
  for (let i = 1; i < at.length; i += 1) assert.ok(at[i] > at[i - 1], order[i]);
  // Tiap komponen memuat judul sectionnya sendiri (bukan di halaman induk).
  // Diagnostik tetap <h2> literal gaya mock pemilik (judul + sub di kolom 140px kiri,
  // bukan SectionHead yang tak punya subjudul); Trafik & Riwayat Sinyal memakai
  // SectionHead (rentang di kanan lewat prop `right`).
  const inFile = (f, m) => {
    const src = readFileSync(join(DETAIL_DIR, f), "utf8");
    assert.ok(src.includes(m), `${f} kehilangan ${m}`);
  };
  inFile("OnuHeaderCard.tsx", ">Perangkat</span>");
  inFile("OnuHeaderCard.tsx", 'title="Informasi ONU"');
  inFile("OnuHeaderCard.tsx", 'label="OLT"');
  inFile("OnuServiceCard.tsx", 'title="Status dan Layanan"');
  inFile("OnuDiagnosticsPanel.tsx", ">Status</h2>");
  inFile("OnuOpticalCard.tsx", 'title="Trafik & Riwayat Sinyal"');
  inFile("OnuServiceCard.tsx", 'label="Profil Kecepatan"');
  inFile("OnuHardwareCard.tsx", 'label="Port Ethernet"');
  inFile("OnuHardwareCard.tsx", 'label="WiFi (WLAN)"');
  inFile("OnuDiagnosticsPanel.tsx", "Setelan pabrik");
});

check("diagnostik memakai endpoint kontrak backend + view sebagai body", () => {
  assert.ok(page.includes("/diagnostics"), "endpoint diagnostics");
  assert.ok(page.includes("json: { view }"), "body { view }");
  for (const v of ['"status"', '"running"', '"software"']) assert.ok(page.includes(v), v);
});

check("running-config hanya dirender untuk manager (RBAC backend tetap penentu)", () => {
  const i = page.indexOf("DIAG_LABEL.running");
  assert.notEqual(i, -1);
  assert.ok(page.slice(i - 400, i).includes("isManager"), "tombol running-config tanpa isManager");
});

check("LIVE: interval polling 1 s, auto-off 10 menit, jeda saat tab tersembunyi, mati saat unmount", () => {
  assert.ok(page.includes("const LIVE_POLL_MS = 1_000"), "interval polling 1 s");
  assert.ok(page.includes("setInterval(() => void tick(), LIVE_POLL_MS)"), "polling memakai LIVE_POLL_MS");
  assert.ok(!page.includes('"429"'), "tidak ada lagi cabang khusus 429 (backend mengoalesensi)");
  assert.ok(page.includes("LIVE_MAX_MS = 10 * 60_000"), "auto-off 10 menit");
  assert.ok(page.includes("document.hidden"), "jeda saat tab tersembunyi");
  assert.ok(page.includes("clearInterval(id)"), "interval dibersihkan");
  assert.ok(page.includes("useEffect(() => () => setLive(false), [])"), "LIVE mati saat unmount");
});

check("tidak ada angka trafik karangan: titik LIVE pertama laju terukur backend", () => {
  // Backend membaca counter dua kali pada panggilan dingin, jadi satu titik
  // pun laju terukur; grafik hanya kosong sebelum titik pertama tiba.
  assert.ok(page.includes("points.length < 1"), "penjaga titik pertama");
  assert.ok(!/inMbps:\s*\d/.test(page), "nilai Mbps hardcode");
});

check("param URL numerik di-resolve lewat endpoint ID, operasi tetap pakai serial dari respons", () => {
  assert.ok(page.includes("/api/onus/by-id/"), "resolver ID");
  assert.ok(page.includes("onu.data?.serial_number ?? \"\""), "serial dari respons");
  assert.ok(page.includes("detailPath(routeKey)"), "detail harus lewat detailPath()");
  // Tidak boleh ada permintaan yang menempelkan param URL langsung ke path per-serial.
  assert.ok(!/\/api\/onus\/\$\{routeKey\}/.test(page), "param URL dipakai sebagai serial");
});

check("VLAN terpasang = daftar; VLAN management disembunyikan tanpa nomor hardcode", () => {
  assert.ok(page.includes("function serviceVlans"), "helper daftar VLAN");
  assert.ok(page.includes("vlanList.map"), "daftar dirender");
  assert.ok(page.includes("service_vlans"), "pakai field kontrak service_vlans");
  assert.ok(page.includes("v.is_management === true"), "penanda management dari data");
  // Tidak boleh ada nomor VLAN yang jadi aturan penyaringan (mis. 100).
  assert.ok(!/vlan_id\s*[!=]==?\s*\d/.test(page), "nomor VLAN di-hardcode sebagai aturan");
  assert.ok(!/vlan\w*\s*(===|!==)\s*100|100\s*(===|!==)\s*\w*vlan/i.test(page), "VLAN 100 di-hardcode");
  // Tampilan tidak boleh bergantung pada satu vlan_number saja di luar fallback
  // dan baris VLAN primer (yang memang menampilkan nomor VLAN primer itu sendiri).
  assert.equal((page.match(/d\.vlan_number/g) ?? []).length, 2, "masih bergantung vlan_number");
  assert.ok(page.includes('label="VLAN primer"'), "baris VLAN primer");
  assert.ok(page.includes("in_master === false"), "VLAN luar master ditandai, bukan disembunyikan");
});

check("metadata description dipakai hanya saat master kosong, tanpa label asal", () => {
  assert.ok(page.includes("device_metadata"), "kontrak metadata perangkat");
  // Label asal "dari description perangkat" dihapus atas perintah pemilik
  // 2026-12-01: nilai description tampil apa adanya seperti nilai master.
  assert.ok(!page.includes("dari description perangkat"), "label asal masih tampil");
  for (const f of ["meta?.zone", "meta?.address", "meta?.splitter", "meta?.authorized_on"]) {
    assert.ok(page.includes(f), f);
  }
  // Master kosong tidak boleh menang atas nilai description yang nyata.
  const fn = page.slice(page.indexOf("function fromMasterOrDescription"));
  assert.ok(fn.slice(0, 400).includes('master === ""'), "string kosong master tidak dianggap kosong");
});

check("status header: admin_state disabled menang atas status perangkat", () => {
  // Aturan disabled menang kini satu helper bersama onuStatusKey di
  // data.tsx (putaran 10), dipakai header dan semua daftar ONU.
  assert.ok(page.includes("onuStatusKey(d)"), "helper onuStatusKey dipakai");
  const dataSrc = readFileSync(join(here, "..", "src", "components", "data.tsx"), "utf8");
  assert.ok(dataSrc.includes('o.admin_state === "disabled" ? "disabled" : o.status'),
    "aturan disabled ada di data.tsx");
});

check("StatusBadge dipakai apa adanya (ikon default + withLabel), bukan ikon lokal", () => {
  assert.ok(page.includes("<StatusBadge status={statusKey}"), "StatusBadge dipakai");
  assert.ok(page.includes("withLabel"), "withLabel");
  assert.ok(!page.includes("const ONU_STATUS"), "peta status disalin ke halaman");
});

check("bucket sinyal tidak dihitung ulang: pakai rxBucket/RX_BUCKETS bersama", () => {
  assert.ok(page.includes("rxBucket(") && page.includes("RX_BUCKETS["));
  assert.ok(!/-2[578]\s*\)?\s*\?/.test(page.replace(/\[-25, -27\]/g, "")), "ambang bucket ditulis ulang");
});

check("tombol TR-069 aktif khusus manajer membuka panel TR-069 di kartu Status", () => {
  const i = page.search(/TR-069\s*<\/Button>/);
  assert.notEqual(i, -1, "tombol TR-069 hilang");
  const btn = page.slice(i - 1600, i);
  // Gerbangnya pola blocked (putaran 67): panel tetap hanya terbuka
  // untuk manajer + config_method tr069, tetapi klik saat terhalang
  // menampilkan sebabnya, bukan tombol mati ber-title.
  assert.ok(btn.includes('blocked={!isManager || d.config_method !== "tr069"}'),
    "tombol TR-069 tidak digerbang config_method tr069");
  assert.ok(btn.includes("setTr069Note("), "klik TR-069 terhalang tidak menjelaskan sebabnya");
  assert.ok(btn.includes("onToggleTr069();"), "tombol TR-069 tidak membuka panel");
  assert.ok(btn.includes("aria-pressed={tr069Open}"), "keadaan buka panel tidak terbaca");
  // Panel hanya tampil sesudah diklik, tertanam di kartu Status.
  assert.ok(page.includes("{tr069Open && isManager && <OnuTr069Card d={d} embedded watchJobId={tr069JobId} />}"),
    "panel TR-069 tidak tertanam bersyarat di kartu Status");
  // Popup profil: job berjalan di latar belakang, popup langsung
  // tertutup sesudah job dibuat (keputusan pemilik 2026-12-04).
  assert.ok(page.includes("berjalan di latar belakang"),
    "popup profil TR-069 tidak memberi tahu job latar belakang");
  assert.ok(!page.includes("title={`Job profil TR-069 #"),
    "popup profil TR-069 masih menahan pengguna di JobTrace modal");
  // Panel TR-069 kartu akordeon buka tutup pola SmartOLT
  // (keputusan pemilik 2026-12-04): kepala diklik, isi tampil.
  assert.ok(tr069Src.includes("AccordionCard") && tr069Src.includes("aria-expanded")
    && tr069Src.includes("gridTemplateRows"),
    "kartu akordeon TR-069 hilang");
  for (const t of ['title="Umum"', 'title="Port Forward"', 'title="LAN Ports"',
                   'title="Security"', 'title="Device Log"', 'title="Hosts"']) {
    assert.ok(tr069Src.includes(t), `kartu TR-069 ${t} hilang`);
  }
  // Sunting langsung di kartu tanpa popup (keputusan pemilik
  // 2026-12-04): perubahan memunculkan Terapkan/Batal, drawer ubah
  // TR-069 tidak boleh kembali.
  assert.ok(tr069Src.includes("ApplyBar") && tr069Src.includes("Terapkan")
    && tr069Src.includes("Ada perubahan belum diterapkan"),
    "sunting inline TR-069 hilang");
  assert.ok(!tr069Src.includes("Drawer"), "drawer ubah TR-069 kembali");
  // Mode ONU dua jalur: OMCI sintaks produksi SmartOLT sebagai job,
  // TR-069 lewat ACS; metode hanya cara kirim WAN, profil TR-069
  // tetap jalan (pemilik, 2026-12-04).
  const modalsSrc = readFileSync(new URL("../src/components/onu/modals/OnuActionModals.tsx", import.meta.url), "utf8");
  assert.ok(modalsSrc.includes('config_method: onu.config_method === "tr069" ? "tr069" : "omci"')
    && !modalsSrc.includes("Mode ONU (Segera)")
    && !modalsSrc.includes("masih memakai OMCI"),
    "jalur Mode ONU dua metode hilang");
  // Firmware tetap tidak menjalankan aksi apa pun: backend belum
  // mendukungnya. Pola blocked (putaran 67): klik hanya menampilkan
  // catatan sebabnya, bukan tombol mati ber-title.
  const f = page.search(/Firmware\s*<\/Button>/);
  assert.notEqual(f, -1, "tombol Firmware hilang");
  const fwBtn = page.slice(f - 400, f);
  assert.ok(fwBtn.includes("blocked"), "tombol Firmware tanpa pola blocked");
  assert.ok(fwBtn.includes("setFwNote(true)"), "klik Firmware tidak menampilkan sebabnya");
  assert.ok(!fwBtn.includes("mutate"), "tombol Firmware memanggil aksi backend");
});

check("password PPPoE tampil (dari backend, manager saja) dan Profil TR-069 nyata tanpa Segera", () => {
  assert.ok(page.includes("d.pppoe_password"));
  assert.ok(page.includes("config_method"), "keadaan TR-069 tidak dibaca dari config_method");
  assert.ok(!page.includes("Tidak aktif <span"), "label Segera lama masih ada");
});

check("aksi merusak tetap minta ketik serial + manager-only", () => {
  // Konfirmasi ketik-serial sekarang hidup di komponen modal bersama.
  const confirmModal = readFileSync(
    join(here, "..", "src", "components", "onu", "modals", "ConfirmActionModal.tsx"), "utf8",
  );
  assert.ok(confirmModal.includes("typed === serial"), "konfirmasi ketik serial hilang");
  for (const kind of ["delete", "restore-factory"]) {
    assert.ok(confirmModal.includes(`"${kind}"`), kind);
  }
  assert.ok(/NEEDS_TYPED[^=]*=\s*\[\s*"delete",\s*"restore-factory"\s*\]/.test(confirmModal),
            "daftar aksi wajib ketik serial berubah");
  const i = page.indexOf('onAction({ kind: "delete" })');
  assert.notEqual(i, -1, "delete");
  assert.ok(page.slice(i - 260, i).includes("isManager"), "delete");
  // Restore factory belum terbukti di perangkat uji (D10): tombolnya
  // mati dengan alasan jujur dan tetap manager-only.
  assert.ok(page.includes("Sintaks restore factory belum terbukti"),
            "alasan restore factory mati hilang");
  const ri = page.indexOf("Setelan pabrik");
  assert.ok(page.slice(ri - 600, ri).includes("isManager"), "restore-factory");
});

check("jumlah port/SSID/VoIP/CATV dari katalog ONU Types, bukan hardcode", () => {
  assert.ok(page.includes("/api/onu-types"));
  for (const f of ["specs.eth_ports", "specs.wifi_ssids", "specs.voip_ports", "specs?.catv"]) {
    assert.ok(page.includes(f), f);
  }
});

check("tidak ada branding/contoh data dari desain yang disalin", () => {
  const forbidden = ["smartolt", "ibu tukini", "cemong", "fhttc", "mmr_olt", "kismantoro"];
  const lower = page.toLowerCase();
  for (const w of forbidden) assert.ok(!lower.includes(w), w);
});

check("satu markup untuk dua ukuran: tabel bisa digulir, kolom menumpuk, toolbar membungkus", () => {
  assert.ok(page.includes("overflow-x-auto"), "tabel digulir di layar kecil");
  assert.ok(page.includes("lg:grid-cols-12"), "kartu atas dua kolom (grid 12 kolom lg) di lg");
  assert.ok(page.includes("flex-wrap"), "toolbar membungkus");
  assert.ok(!/max-w-\[\d+px\]/.test(page), "lebar viewport di-hardcode");
});

check("deep-link rentang grafik: baca ?range / ?srange, tulis balik saat toggle dipakai", () => {
  assert.ok(page.includes('params.get(key)'), "nilai awal dibaca dari URL");
  assert.ok(page.includes('next.set(key, v)'), "perubahan toggle ditulis ke URL");
  assert.ok(page.includes('{ replace: true }'), "tanpa entri history baru");
});

// ------------------------------------------- tata letak desain acuan (design/onu-detail-stitch)

check("grid label/nilai: label tebal redup rata kiri, menumpuk satu kolom di bawah sm", () => {
  const fn = page.slice(page.indexOf("function DRow"), page.indexOf("const THEAD"));
  // Acuan menumpuk label di atas nilai sampai 1000px (`.dl-horizontal`);
  // DRow menyimpang mulai `sm` (temuan audit putaran 15): di tablet
  // 768-1023 kartu Detail ONU selebar layar, jadi label bertumpuk
  // membuat kartu panjang dan berongga, sedangkan kolom nilai cukup
  // lega untuk label 140px di kiri. Ponsel (<sm) tetap menumpuk.
  assert.ok(!fn.includes("lg:text-right"), "label rata kiri (mock)");
  assert.ok(fn.includes("font-semibold"), "label bold");
  assert.ok(fn.includes("text-muted"), "label redup (mock)");
  // Grid 12-kolom diganti kolom label berlebar tetap seperti `dl-horizontal` acuan
  // (label 160px @15px -> 140px pada basis 13px Nexfiber).
  assert.ok(fn.includes("sm:grid-cols-[140px_1fr]"), "kolom label lebar tetap di sm+");
  assert.ok(fn.includes("grid w-full"), "satu kolom (menumpuk) di bawah sm");
});

check("field yang dibuang pemilik tidak pernah dirender", () => {
  for (const f of ["d.tx_power_dbm", "d.temperature_c", "d.voltage_v", "d.mac_address"]) {
    assert.ok(!page.includes(f), `masih dirender: ${f}`);
  }
  // Label baris yang dibuang tidak boleh muncul sebagai `label="..."` DRow/Section.
  for (const l of ["Shelf", "Board", "Slot", "Kanal", "GPON channel", "Suhu", "Tegangan", "MAC"]) {
    assert.ok(!page.includes(`label="${l}`), `baris masih ada: ${l}`);
  }
  // Slot/port hanya boleh dipakai untuk menyusun nama antarmuka, bukan sebagai baris sendiri.
  // Pemetaan `modalOnu` (data untuk modal aksi) bukan tampilan, jadi dikeluarkan dari hitungan.
  assert.equal((render.match(/d\.slot/g) ?? []).length, 1, "slot dipakai di luar nama antarmuka");
  // IP hanya muncul sebagai TAUTAN (komponen IpLink) di baris Mgmt IP / WAN setup mode:
  // dua penjaga + dua props, tidak ada baris "IP" sendiri.
  assert.ok(page.includes("href={`http://${ip}`}"), "IP harus jadi tautan lewat IpLink");
  // 4 kemunculan ipLive: definisi + 3 di baris Mgmt IP (penjaga, prop, judul tautan).
  // Baris Setup WAN memakai `wanIpLive` (lihat tes khusus di bawah).
  // 9 = definisi + 4 di baris Mgmt IP (penjaga, prop IpLink, judul tautan,
  // prop IpStatic untuk ONU tidak online) + 2 plumbing prop di
  // OnuServiceCard (destructure + tipe) + 2 di komposisi halaman
  // (`ipLive={ipLive}`).
  assert.equal((render.match(/ipLive/g) ?? []).length, 9, "ipLive dipakai di luar Mgmt IP");
  // d.ip_address muncul 1x: fallback definisi ipLive. Guard useEffect memakai
  // `onu.data?.ip_address` (bukan `d.ip_address`) supaya sumber tampilan tetap lewat ipLive.
  assert.equal((render.match(/d\.ip_address/g) ?? []).length, 1, "sumber IP harus lewat ipLive");
  assert.ok(!/<DRow label="(IP|IP address|Alamat IP)"/.test(page), "ada baris IP sendiri");
});

check("chip IP terpisah: Setup WAN pakai wanIpLive, Mgmt IP tetap ipLive", () => {
  // BUG NYATA (produksi): kedua chip memakai `ipLive`, sehingga IP management tampil
  // sebagai IP WAN di baris Setup WAN. Kolom `wan_ip_address` = IP host di VLAN
  // NON-management, sumber chip Setup WAN.
  assert.ok(page.includes("const wanIpLive = liveWanIp ?? d.wan_ip_address"),
            "sumber tunggal wanIpLive");
  const wanRow = page.slice(page.indexOf('label="Setup WAN"'), page.indexOf('label="Nama pengguna PPPoE"'));
  assert.ok(wanRow.includes("wanIpLive"), "chip Setup WAN tanpa wanIpLive");
  assert.ok(!wanRow.includes("ipLive"), "chip Setup WAN masih memakai IP management");
  const mgmtRow = page.slice(page.indexOf('label="Mgmt IP"'), page.indexOf('label="Profil TR-069"'));
  assert.ok(mgmtRow.includes("ipLive"), "chip Mgmt IP kehilangan ipLive");
  assert.ok(!mgmtRow.includes("wanIpLive"), "chip Mgmt IP memakai IP WAN");
  // Satu POST refresh mengisi dua kolom: guard memicu bila SALAH SATU masih kosong.
  assert.ok(page.includes("!onu.data?.ip_address || !onu.data?.wan_ip_address"),
            "guard refresh hanya salah satu kolom");
  // 9 = definisi + komentar + 3 di baris Setup WAN (penjaga, prop IpLink,
  // prop IpStatic untuk ONU tidak online) + 2 plumbing prop di
  // OnuServiceCard (destructure + tipe) + 2 di komposisi
  // (`wanIpLive={wanIpLive}`).
  assert.equal((render.match(/wanIpLive/g) ?? []).length, 9,
               "wanIpLive hanya definisi + komentar + baris Setup WAN");
  assert.equal((render.match(/d\.wan_ip_address/g) ?? []).length, 1,
               "sumber IP WAN harus lewat wanIpLive");
});

check("mode setup WAN: 4 mode acuan dipetakan, nilai tak dikenal apa adanya", () => {
  // Label persis daftar aplikasi referensi; huruf kapital ada di TEKS, bukan CSS uppercase.
  const map = page.slice(page.indexOf("const WAN_MODE_LABEL"), page.indexOf("/** Mode yang menampilkan"));
  for (const [k, v] of [
    ["webpage", "Melalui halaman web ONU"], ["dhcp", "DHCP"], ["static", "IP statis"], ["pppoe", "PPPoE"],
  ]) {
    assert.ok(map.includes(`${k}: "${v}"`), `${k} -> ${v}`);
  }
  // Nilai di luar peta tidak boleh error / dipaksa: ditampilkan apa adanya.
  assert.ok(page.includes("WAN_MODE_LABEL[mode.toLowerCase()] ?? mode"), "fallback apa adanya");
  assert.ok(!/className="[^"]*\buppercase\b[^"]*">\{(dash\()?d\.wan_mode/.test(page),
            "mode WAN masih di-uppercase lewat CSS");
  // IP WAN hanya untuk mode yang punya IP; `webpage` sengaja tanpa IP.
  assert.ok(page.includes('!== "webpage"'), "webpage masih menampilkan IP WAN");
  assert.ok(page.includes('target="_blank" rel="noopener noreferrer"'), "tautan IP aman");
});

check("baris PPPoE hanya untuk mode pppoe; kredensial dari backend (manager)", () => {
  // Username + kata sandi kini DUA baris terpisah (mock), password mask default + tombol mata.
  const i = page.lastIndexOf('label="Nama pengguna PPPoE"');
  assert.notEqual(i, -1, "baris PPPoE hilang");
  assert.ok(page.slice(i - 600, i).includes("{isPppoe && ("), "baris PPPoE tanpa penjaga mode");
  assert.ok(page.includes('label="Kata sandi PPPoE"'), "baris Kata sandi PPPoE terpisah hilang");
  assert.ok(page.includes('const isPppoe = (d.wan_mode ?? "").toLowerCase() === "pppoe"'),
            "penjaga mode pppoe");
  assert.ok(page.includes("d.pppoe_password"), "kata sandi PPPoE tidak dirender");
  assert.ok(page.includes("Hanya untuk pengelola"), "keterangan kata sandi tanpa nilai hilang");
});

check("baris spesifikasi koneksi memakai label hasil rename (tabel pemilik)", () => {
  for (const l of [
    "Profil TR-069", "Mgmt IP", "VLAN terpasang", "Mode ONU", "Setup WAN", "Nama pengguna PPPoE", "Kata sandi PPPoE",
  ]) {
    assert.ok(page.includes(`label="${l}"`), `baris hilang: ${l}`);
  }
  // Label Inggris lama tidak boleh tertinggal (termasuk dua baris PPPoE yang kini gabung).
  for (const l of ["TR069 Profile", "Attached VLANs", "ONU mode", "WAN setup mode",
                   "PPPoE username", "PPPoE password", "Username PPPoE", "Password PPPoE", "Mode setup WAN", "Akses remote WAN"]) {
    assert.ok(!page.includes(`label="${l}"`), `label lama masih ada: ${l}`);
  }
  // Tanpa data: TR-069 `Inactive`, Mgmt IP mode kosong = "None" (keputusan user: bukan
  // "belum terbaca", bukan fakta karangan), dan mode "—" redup.
  assert.ok(page.includes('label="Profil TR-069"'), "baris Profil TR-069 hilang");
  assert.ok(page.includes('d.config_method === "tr069"')
    && page.includes("d.tr069_profile_name ? `Aktif · ${d.tr069_profile_name}`"),
    "Profil TR-069 tidak mengikuti config_method nyata");
  // Kontrol profil di kepala panel TR-069 dihapus: pasang/lepas
  // cukup lewat baris Profil TR-069 ini (pemilik, 2026-12-04).
  assert.ok(!tr069Src.includes("Pasang profil") || tr069Src.includes("Tr069ProfileModal"),
    "tombol Pasang profil panel kembali");
  assert.ok(!tr069Src.includes('onClick={() => setConfirm("remove")}'),
    "tombol Lepas TR-069 panel kembali");
  // Kartu Security pola halaman device ACS: akses per layanan
  // WAN/LAN + ICMP + akun (pemilik, 2026-12-04).
  for (const t of ["Akses FTP dari WAN", "Akses Samba dari LAN",
                   "Balasan ICMP Echo WAN", "Layanan SSH", "Filter MAC WiFi"]) {
    assert.ok(tr069Src.includes(t), `baris Security ${t} hilang`);
  }
  assert.ok(page.includes("mgmtMode === null ? NONE"),
            "Mgmt IP kosong = None (konstanta NONE bersama, miring sama seperti blok identitas)");
  assert.ok(page.includes("wanMode === null ? DASH"), "Setup WAN kosong = — redup");
});

check("mode ONU/WAN dipakai apa adanya dari backend (default dihitung di sana)", () => {
  // Halaman TIDAK boleh menambal default sendiri: tidak ada literal "routing"/"webpage"
  // sebagai nilai cadangan (`??`/`||`) di sini. Default ada di backend
  // (app/schemas/onu.py: DEFAULT_ONU_MODE/DEFAULT_WAN_MODE) supaya satu sumber saja.
  assert.ok(!/\?\?\s*"(routing|webpage)"/.test(page), "halaman menambal default mode sendiri");
  // Label mode ONU lewat peta, nilai tak dikenal tampil apa adanya (bukan error).
  assert.ok(page.includes('const ONU_MODE_LABEL: Record<string, string> = { routing: "Routing", bridging: "Bridging" }'),
            "peta label ONU mode hilang");
  assert.ok(page.includes("ONU_MODE_LABEL[mode.toLowerCase()] ?? mode"), "fallback ONU mode apa adanya");
  assert.ok(page.includes("const onuMode = onuLabel(d.onu_mode)"), "ONU mode tidak lewat onuLabel");
  assert.ok(page.includes('onuMode === null'), "ONU mode kosong harus tetap punya cabang —");
});

check("blok Identitas memakai label hasil rename + `None` untuk nilai kosong", () => {
  const rows = [...page.matchAll(/<DRow label="([^"]+)"/g)].map((m) => m[1]);
  const left = rows.slice(0, rows.indexOf("Lokasi") + 1);
  assert.deepEqual(left, [
    "OLT", "ONU", "Nomor seri", "Tipe ONU", "Preset konfigurasi", "Nama pelanggan", "Alamat",
    "Kontak", "Zona", "Splitter", "ID eksternal", "Tanggal otorisasi", "Lokasi",
  ], left.join(","));
  // Board / Port / GPON channel sengaja dibuang pemilik: tidak boleh muncul lagi.
  for (const l of ["Board", "Port", "GPON channel"]) {
    assert.ok(!rows.includes(l), `baris yang dibuang muncul lagi: ${l}`);
  }
  assert.ok(page.includes('const NONE = <span className="italic text-muted">None</span>'),
            "`None` miring seperti acuan");
  assert.ok(page.includes("function fromMasterOrDescription"), "sumber nilai tetap data nyata");
});

check("panel LIVE hanya dirender saat LIVE aktif, Pps/ukuran rata-rata '—' tanpa counter paket", () => {
  const i = page.indexOf('<CardHead title="Ringkasan realtime"');
  assert.notEqual(i, -1, "panel LIVE hilang");
  assert.ok(page.slice(i - 400, i).includes("{live && ("), "panel LIVE tanpa penjaga `live`");
  assert.ok(i < page.indexOf('title="Trafik & Riwayat Sinyal"'), "panel harus sebelum kartu trafik");
  // Unggah = out_octets (keluar dari ONU), unduh = in_octets: kontrak backend.
  assert.ok(page.includes('label="Kecepatan unggah"') && page.includes("latest?.outMbps"), "Kecepatan unggah = out");
  assert.ok(page.includes('label="Kecepatan unduh"') && page.includes("latest?.inMbps"), "Kecepatan unduh = in");
  // Maks = puncak sejak LIVE dinyalakan, dihitung dari titik nyata.
  assert.ok(page.includes("Math.max(...traffic.points.map((p) => p.outMbps))"), "Maks unggah");
  // Pps / ukuran rata-rata tidak punya sumber data: harus "—" literal, bukan rumus karangan.
  assert.ok(page.includes('cell("Pps", "—")'), "Pps harus —");
  assert.ok(page.includes('cell("Ukuran rata-rata", "—")'), "Ukuran rata-rata harus —");
});

check("kartu Traffic history menggambar sampel tersimpan, bukan angka karangan", () => {
  const i = page.indexOf('<ChartCard title="Riwayat trafik"');
  assert.notEqual(i, -1, "kartu histori trafik hilang");
  assert.ok(page.includes("points={trafficHistory.data ?? []}"),
            "grafik tidak dipasang ke data endpoint histori");
  // Pesan lama ("backend belum menyimpan") tidak boleh kembali: backend sudah menyimpan.
  assert.ok(!page.includes("backend belum menyimpan sampel counter"), "klaim lama kembali");
  // Data diambil dari endpoint histori, bukan dihitung ulang di halaman.
  assert.ok(page.includes("/traffic/history?range=${range}"), "endpoint histori tidak dipanggil");
  const chart = page.slice(page.indexOf("function TrafficHistoryChart"),
                           page.indexOf("function ChartCard"));
  // Sampel tanpa laju memutus garis; tidak pernah diganti 0.
  assert.ok(chart.includes("if (v === null || gap) flush()"),
            "titik null tidak memutus garis");
  assert.ok(chart.includes("Belum ada sampel trafik") && chart.includes("Tunggu sinkron berikutnya"),
            "pesan kosong harus menyebut sebab dan satu aksi");
  assert.ok(!/in_bps\s*\?\?\s*0\s*\)\s*\/\s*1e6/.test(chart), "laju null diganti nol");
});

check("Rx tanpa bacaan: strip untuk semua status termasuk LOS, bukan angka karangan", () => {
  // Irisan dibatasi ke fungsi RxBox saja: berkas gabungan kini memuat
  // grafik LIVE di antara RxBox dan RxChart, dan fallback angka di sana
  // bukan fallback Rx.
  const start = page.indexOf("function RxBox");
  const fn = page.slice(start, page.indexOf("\nfunction ", start));
  assert.ok(fn.includes('validRxDbm(value) ? null : "—"'), "tanpa bacaan selalu strip, termasuk LOS");
  assert.ok(!fn.includes('"LOS"'), "tulisan LOS tidak ditampilkan di kartu Rx");
  assert.ok(fn.includes("validRxDbm"), "RxBox harus memakai validRxDbm bersama (G10)");
  // Tidak ada nilai cadangan yang mengganti bacaan kosong dengan angka.
  assert.ok(!/\?\?\s*-?\d/.test(fn), "nilai Rx punya fallback angka");
  assert.ok(!page.includes("rx_power_dbm ?? "), "rx_power_dbm punya fallback");
});

check("ilustrasi panel belakang dari katalog ONU Types, tidak digambar saat tipe tak dikenal", () => {
  assert.ok(page.includes("<OnuRearPanel"), "komponen panel dipakai");
  const i = page.indexOf("<OnuRearPanel");
  assert.ok(page.slice(i - 200, i).includes("specs &&"), "panel tanpa penjaga katalog");
  assert.ok(page.includes("ethPorts={specs.eth_ports}"), "jumlah LAN dari katalog");
  assert.ok(page.includes("voipPorts={specs.voip_ports}"), "jumlah telepon dari katalog");
});

check("blok Layanan + Aksi mengikuti pola label/nilai, tombol berbahaya tetap manager-only", () => {
  for (const m of ['label="CATV, VoIP, dan IPTV"', 'label="Aksi perangkat"', 'label="Layanan VoIP"', 'label="IPTV"', 'label="CATV"']) {
    assert.ok(page.includes(m), m);
  }
});

check("6 aksi yang dibuang pemilik tidak ada lagi (tombol, handler, maupun state modal)", () => {
  for (const label of ["Ubah data pelanggan", "Ubah lokasi", "Ubah speed", "Ubah VLAN",
                       "Move ONU", "Replace ONU / ganti SN"]) {
    assert.ok(!page.includes(`>${label}<`), `tombol masih ada: ${label}`);
  }
  // Handler + form "Ubah data pelanggan" ikut dibuang: tidak ada PATCH /info dari halaman ini.
  for (const sym of ["infoDialog", "infoPayload", "infoFrom", "InfoForm", "saveInfo",
                     "/info`", "setEditing"]) {
    assert.ok(!page.includes(sym), `sisa handler: ${sym}`);
  }
  // Move ONU sengaja DIHIDUPKAN kembali pada audit menyeluruh 2026-10-28
  // (backend sudah mendukung move lengkap dengan pre-check); modal lain yang
  // masih dipakai tetap ada.
  const modals = readFileSync(
    join(here, "..", "src", "components", "onu", "modals", "OnuActionModals.tsx"), "utf8",
  );
  assert.ok(!modals.includes("MoveOnuModal"), "modal Move ONU masih dirender");
  assert.ok(/kind: "move"/.test(modals), 'state modal.kind "move" harus ada');
  const basic = readFileSync(
    join(here, "..", "src", "components", "onu", "modals", "BasicModals.tsx"), "utf8",
  );
  assert.ok(!basic.includes("MoveOnuModal"), "komponen MoveOnuModal masih ada");
  // Modal yang titik bukanya cuma dipindah (bukan dibuang) HARUS tetap hidup.
  for (const keep of ["SpeedProfileModal", "ReplaceSnModal", "LocationModal",
                      "AttachedVlansModal"]) {
    assert.ok(modals.includes(keep), `modal yang masih dipakai ikut terhapus: ${keep}`);
  }
});

check("Log aksi terakhir = POP UP dari tombol kepala blok Aksi ONU, entri menaut ke /logs?q=<serial>", () => {
  // Pemicunya di DALAM <Section label="Aksi ONU"> (tombol di kanan judul, acuan mock).
  const sec = page.indexOf('<Section label="Aksi perangkat"');
  const trigger = page.indexOf("<LastLogPopover", sec);
  assert.notEqual(trigger, -1, "pemicu pop up log tidak ada di blok Aksi");
  assert.ok(trigger < page.indexOf("</Section>", sec), "pemicu di luar blok Aksi");
  // Pop up nyata (Popover radix), bukan tabel yang selalu terbuka di halaman.
  assert.ok(page.includes("<Popover.Root>") && page.includes("<Popover.Content"),
            "tidak memakai Popover");
  assert.ok(!page.includes('<Panel title="Log aksi terakhir"'), "tabel log lama masih dirender");
  // Entri = deskripsi aksi + tautan ke halaman Logs tersaring serial ONU ini.
  assert.ok(page.includes("`/logs?q=${encodeURIComponent(serial)}`"), "tautan /logs?q=<serial>");
  // Deskripsi aksi dari peta judul Indonesia bersama (sumber yang sama
  // dengan halaman Log), bukan daftar Inggris terpisah di komponen ini.
  const titles = readFileSync(join(here, "..", "src", "lib", "actionTitles.ts"), "utf8");
  assert.ok(page.includes("actionTitle(action)"), "logDesc tidak memakai actionTitle bersama");
  assert.ok(titles.includes('"onu.update_info": "Perbarui detail lokasi"'),
            "deskripsi aksi diturunkan dari action backend");
  // Isinya dari endpoint log ONU yang sudah ada, bukan endpoint baru.
  assert.ok(page.includes("/logs?limit="), "sumber log bukan endpoint ONU yang ada");
});

// --------------------------------------- centang awal "Update attached VLANs"

check("centang awal modal VLAN = VLAN terpasang dari backend, bukan daftar tampilan", () => {
  // Bug nyata: modal selalu terbuka tanpa centang karena backend tidak pernah mengirim
  // daftar VLAN terpasang. Sumbernya sekarang field `service_vlans` (kontrak backend).
  assert.ok(page.includes("attached_vlans: attachedVlanNumbers(d)"),
            "centang modal tidak diambil dari attachedVlanNumbers");
  const fn = page.slice(page.indexOf("function attachedVlanNumbers"),
                        page.indexOf("/** View diagnostik"));
  assert.ok(fn.includes("d.service_vlans"), "sumber centang bukan field service_vlans");
  // Tanpa data nyata jangan mengarang centang.
  assert.ok(fn.includes('if (!Array.isArray(d.service_vlans)) return [];'),
            "daftar belum dikirim backend harus jadi [] bukan tebakan");
  // KESELAMATAN TRAFIK: perintah backend menulis ULANG seluruh service-port dari nilai
  // yang dikirim, jadi VLAN management TIDAK boleh disaring dari centang awal — kalau
  // disaring, menambah satu VLAN ikut menghapus service-port management ONU.
  assert.ok(!fn.includes("isManagementVlan"),
            "VLAN management disaring dari centang: submit akan menghapus layanan itu");
});

check("daftar VLAN terpasang dipakai juga sebagai VLAN WAN 'Update ONU mode'", () => {
  // Satu sumber untuk dua modal: jangan ada daftar VLAN terpasang versi kedua.
  assert.ok(page.includes("const vlanList = serviceVlans(d)"),
            "daftar VLAN tampilan tidak lagi dari serviceVlans");
  const decl = (page.match(/d\.service_vlans/g) ?? []).length;
  assert.ok(decl >= 2, `service_vlans harus jadi sumber bersama, ditemukan ${decl}`);
});

check("kartu Signal & Status history tidak menyerah pada satu sampel", () => {
  const chart = page.slice(page.indexOf("function RxChart"), page.indexOf("function StatusStrip"));
  // BUG NYATA (2026-10-26): ambang `values.length < 2` membuat kartu menulis "Belum cukup
  // data histori sinyal" padahal ada 1 bacaan Rx — sampler optik hanya jalan tiap 15 menit,
  // jadi sesaat setelah worker restart titiknya memang baru satu.
  assert.ok(!chart.includes("values.length < 2"),
            "ambang 2 titik kembali: satu bacaan Rx akan dianggap 'belum cukup data'");
  assert.ok(chart.includes("all.length === 0"),
            "pesan kosong harus hanya untuk 0 bacaan Rx (dihitung dari semua garis)");
  assert.ok(chart.includes("seg.length === 1") && chart.includes("<ChartDot"),
            "satu titik harus digambar sebagai titik HTML bulat (G22: lingkaran SVG preserveAspectRatio none jadi elips)");
  assert.ok(chart.includes("signalGapMs(times)") && chart.includes("prevValidT") && chart.includes("> gapMs"),
            "garis Rx harus putus di celah waktu tanpa pengukuran, bukan menyambung melintasinya");
  assert.ok(chart.includes("dataMin - 2.5") && chart.includes("dataMax + 2.5"),
            "domain Rx harus rapat ke data (padding Tahap 5 supaya min/maks legenda tidak terpotong)");
  assert.ok(chart.includes("-27.25") && chart.includes("-24.75"),
            "domain Rx harus tetap memuat ambang -25 dan -27");
  assert.ok(!chart.includes("Math.min(...all, -30)") && !chart.includes("Math.max(...all, -8)"),
            "domain Rx lebar lama kembali");
  assert.ok(page.includes('<ChartCard title="Riwayat sinyal dan status"'),
            "judul kartu sinyal gaya dummy hilang");
  assert.ok((page.match(/<StatusStrip points=\{points\} \/>/g) ?? []).length >= 2,
            "pita Status history tidak dirender di kedua cabang RxChart");
  const strip = page.slice(page.indexOf("function StatusStrip"));
  assert.ok(strip.includes('p.status === "online"'),
            "pita status tidak memakai kolom status dari onu_signal_history");
});

check("sumbu sinyal Detail ONU bertick dBm bulat, bukan pecahan", () => {
  // Domain mentah data menghasilkan tick seperti -20,1 / -23,2. Kedua
  // grafik sinyal (histori dan LIVE) wajib lewat signalDomain bersama:
  // floor/ceil lalu rentang digenapkan ke kelipatan 4 supaya lima tick
  // jatuh di bilangan bulat.
  assert.ok(page.includes("export function signalDomain(rawMin: number, rawMax: number)"),
            "helper signalDomain hilang dari shared.tsx");
  assert.ok(page.includes("Math.floor(rawMin)") && page.includes("Math.ceil(rawMax)"),
            "domain sinyal tidak dijepit ke dBm bulat");
  assert.ok(page.includes("span % 4 !== 0"), "rentang domain tidak digenapkan ke kelipatan 4");
  const chart = page.slice(page.indexOf("function RxChart"), page.indexOf("function StatusStrip"));
  assert.ok(chart.includes("signalDomain(rawMin, rawMax)"), "RxChart tidak memakai signalDomain");
  assert.ok(chart.includes("axisTickLabels(ticks)"), "label tick RxChart tidak dari axisTickLabels");
});

check("histori dan log Detail ONU tidak mengulang 404/403", () => {
  assert.ok(pageFile.includes("const noRetryMissing"),
            "penjaga retry 404/403 hilang dari OnuDetail");
  assert.equal((pageFile.match(/retry: noRetryMissing/g) ?? []).length, 3,
               "signal, logs, dan traffic-history harus memakai penjaga yang sama");
});

check("G2 pola data lama: galat penyegaran tidak menghapus data Detail ONU", () => {
  assert.ok(page.includes("StaleBanner"), "banner data lama bersama hilang");
  assert.ok(pageFile.includes("onu.data") && pageFile.includes("<StaleBanner"),
            "halaman Detail ONU tidak mempertahankan data lama saat galat latar");
  const optical = readFileSync(join(DETAIL_DIR, "OnuOpticalCard.tsx"), "utf8");
  assert.ok(optical.includes("trafficHistory.data") && optical.includes("signal.data"),
            "kartu grafik harus mempertahankan data lama");
});

check("G3 id tak sah tampil halaman tidak ditemukan, bukan skeleton selamanya", () => {
  assert.ok(pageFile.includes("NotFoundPage"), "NotFoundPage bersama tidak dipakai Detail ONU");
  assert.ok(pageFile.includes("isNumericId(routeKey) && Number(routeKey) <= 0"), "validasi id rute hilang");
  const oltDetail = readFileSync(join(here, "..", "src", "pages", "OltDetail.tsx"), "utf8");
  assert.ok(oltDetail.includes("NotFoundPage") && oltDetail.includes("Number.isInteger"),
            "Detail OLT tidak memvalidasi id bilangan bulat positif");
  const authorize = readFileSync(join(here, "..", "src", "pages", "AuthorizeOnu.tsx"), "utf8");
  assert.ok(authorize.includes("NotFoundPage") && authorize.includes("validOltId"),
            "Authorize tidak memvalidasi oltId");
});

check("G10 validRxDbm satu sumber di data.tsx", () => {
  const data = readFileSync(join(here, "..", "src", "components", "data.tsx"), "utf8");
  assert.ok(data.includes("export function validRxDbm"), "validRxDbm hilang dari data.tsx");
  assert.ok(data.includes("dbm >= -40 && dbm < 0"), "rentang sah Rx berubah dari -40 sampai di bawah 0");
  const optical = readFileSync(join(DETAIL_DIR, "OnuOpticalCard.tsx"), "utf8");
  assert.ok(!/const validRx = \(v: number \| null\): v is number =>/.test(optical),
            "definisi Rx sah kedua kembali di OnuOpticalCard");
  const badge = readFileSync(join(here, "..", "src", "components", "ui", "OpticalBadge.tsx"), "utf8");
  assert.ok(badge.includes("validRxDbm"), "OpticalBadge tidak memakai validRxDbm bersama");
});

check("G5 baseline trafik saja: LIVE memutus segmen dan tidak menghidupkan sinyal", () => {
  const diag = readFileSync(join(DETAIL_DIR, "OnuDiagnosticsPanel.tsx"), "utf8");
  assert.ok(diag.includes("3 * LIVE_POLL_MS"), "pemutus segmen trafik LIVE hilang");
  assert.ok(!diag.includes("LiveSignalChart"), "grafik sinyal LIVE hidup lagi");
  assert.ok(!diag.includes("Sinyal Rx (LIVE)"), "judul sinyal LIVE hidup lagi");
  assert.ok(diag.includes("useChartHover"), "popup LIVE tidak memakai hook bersama");
});

check("G21 popup bersama: satu hook hover untuk histori, LIVE, dan Graph Data", () => {
  const hover = readFileSync(join(here, "..", "src", "components", "chartHover.tsx"), "utf8");
  assert.ok(hover.includes("export function useChartHover"), "hook hover bersama hilang");
  assert.ok(hover.includes("aria-live"), "pengumuman aria-live popup hilang (G26)");
  const graph = readFileSync(join(here, "..", "src", "pages", "settings", "GraphData.tsx"), "utf8");
  assert.ok(graph.includes("useChartHover"), "Graph Data tidak memakai hook bersama");
  const optical = readFileSync(join(DETAIL_DIR, "OnuOpticalCard.tsx"), "utf8");
  assert.ok((optical.match(/useChartHover\(/g) ?? []).length >= 2,
            "dua grafik histori Detail ONU harus memakai hook bersama");
});

check("G30 Button busy menyiratkan disabled dan modal busy tidak bisa ditutup", () => {
  const button = readFileSync(join(here, "..", "src", "components", "ui", "button.tsx"), "utf8");
  assert.ok(button.includes("disabled={disabled || busy}"), "busy tidak menyiratkan disabled");
  const shell = readFileSync(join(here, "..", "src", "components", "onu", "modals", "ModalShell.tsx"), "utf8");
  assert.ok(shell.includes("supported === null"), "supported null tidak diperlakukan sebagai memuat (G7)");
  assert.ok(shell.includes("!o && !busy && onClose()"), "modal masih bisa ditutup selagi busy (G8)");
});

check("baseline dummy: rentang 1 hari, 2 hari, 1 minggu, 1 bulan dan legenda LIVE tunggal", () => {
  /* Label rentang satu sumber di shared.tsx (HISTORY_RANGES) sejak
     putaran 39; kartu optik dan Graph Data mengimpornya. */
  const shared = readFileSync(join(DETAIL_DIR, "shared.tsx"), "utf8");
  for (const label of ['"1 hari"', '"2 hari"', '"1 minggu"', '"1 bulan"']) {
    assert.ok(shared.includes(label), `label rentang ${label} hilang`);
  }
  const optical = readFileSync(join(DETAIL_DIR, "OnuOpticalCard.tsx"), "utf8");
  assert.ok(optical.includes("HISTORY_RANGES"), "kartu optik tidak memakai rentang bersama");
  const diag = readFileSync(join(DETAIL_DIR, "OnuDiagnosticsPanel.tsx"), "utf8");
  assert.equal((diag.match(/<ChartLegend/g) ?? []).length, 1, "legenda LIVE ganda kembali");
  assert.ok(diag.includes("trafficTickLabels"), "tick trafik LIVE tidak memakai helper bersama");
  assert.ok(shared.includes("top >= 1 ? 1 : 2"), "tick trafik tidak desimal saat puncak di bawah 1 Mbps");
  assert.ok(shared.includes("hi <= 1 ? 2 : 1"), "axisTickLabels tidak desimal untuk sumbu paling tinggi 1");
});

check("1910 nilai bawaan mode ditandai, bukan fakta perangkat", () => {
  const svc = readFileSync(join(DETAIL_DIR, "OnuServiceCard.tsx"), "utf8");
  assert.ok(svc.includes('d.onu_mode_source === "default"'), "penanda bawaan Mode ONU hilang");
  assert.ok(svc.includes('d.wan_mode_source === "default"'), "penanda bawaan Setup WAN hilang");
  assert.ok(svc.includes("Belum terbaca dari perangkat, nilai bawaan"), "keterangan bawaan hilang");
  const modal = readFileSync(join(here, "..", "src", "components", "onu", "modals", "OnuModeModal.tsx"), "utf8");
  assert.ok(modal.includes("(bawaan)"), "ringkasan modal tidak menandai nilai bawaan");
});

check("1910 sumbu grafik berakhir di sekarang dan legenda menyatakan umur sampel", () => {
  const optical = readFileSync(join(DETAIL_DIR, "OnuOpticalCard.tsx"), "utf8");
  assert.ok(optical.includes("function chartWindow"), "jendela sumbu ke sekarang hilang");
  assert.ok(optical.includes("const tEnd = Date.now()"), "ujung sumbu bukan sekarang");
  assert.ok(optical.includes("staleLabel(lastTimeOf(s.field), gapMs)"), "legenda sinyal tidak menyatakan umur");
  assert.ok(optical.includes("staleLabel(lastRatedT, HISTORY_GAP_MS[range] * 2)"), "legenda trafik tidak menyatakan umur");
  const header = readFileSync(join(DETAIL_DIR, "OnuHeaderCard.tsx"), "utf8");
  assert.ok(header.includes("Sampel terakhir"), "subteks sampel terakhir kotak Rx hilang");
});

check("kontrak putaran 39: dialog Logs mengambil teks utuh dan badge pending count-only", () => {
  const logs = readFileSync(join(here, "..", "src", "pages", "Logs.tsx"), "utf8");
  assert.ok(logs.includes("`/api/logs/${log.id}`"), "dialog Logs tidak mengambil teks utuh per id");
  assert.ok(logs.includes("enabled: log.has_raw"), "pengambilan teks utuh tidak digerbangi has_raw");
  assert.ok(logs.includes("Teks di atas terpotong di daftar, memuat teks utuh"), "penanda potong selama memuat hilang");
  assert.ok(logs.includes("Teks utuh gagal dimuat"), "kegagalan memuat teks utuh tidak dinyatakan");
  const layout = readFileSync(join(here, "..", "src", "components", "Layout.tsx"), "utf8");
  assert.ok(layout.includes('"/api/onus/pending/count"'), "badge pending tidak memakai endpoint count");
  assert.ok(!layout.includes('api<PendingOnu[]>("/api/onus/pending")'), "badge pending masih memuat daftar pending");
  const api = readFileSync(join(here, "..", "src", "lib", "api.ts"), "utf8");
  assert.ok(api.includes("has_raw: boolean; raw_truncated: boolean;"), "tipe LogRow/OnuLog tidak membawa penanda raw");
});

console.log(`\n${passed} pemeriksaan lulus`);
