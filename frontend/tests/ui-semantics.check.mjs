/** Regresi semantik tampilan (putaran 54): bar Port PON, kartu status
 *  TR-069, kolom VLAN dinamis, dan isyarat tombol terhalang.
 *
 *      node frontend/tests/ui-semantics.check.mjs
 *
 *  Bagian UI diperiksa sebagai teks karena repo ini tidak punya
 *  renderer DOM (pola sama dengan olt-sync.check.mjs).
 */
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const here = dirname(fileURLToPath(import.meta.url));
const src = (...p) => readFileSync(join(here, "..", "src", ...p), "utf8");
const crud = src("components", "crud.tsx");
const pon = src("components", "olt", "OltPonTable.tsx");
const statCard = src("components", "ui", "StatCard.tsx");
const tr069 = src("pages", "settings", "Tr069.tsx");
const speed = src("pages", "settings", "SpeedProfile.tsx");
const button = src("components", "ui", "button.tsx");
const shared = src("components", "onu", "detail", "shared.tsx");
const kpiCard = src("components", "ui", "KpiCard.tsx");
const graphData = src("pages", "settings", "GraphData.tsx");
const vpn = src("pages", "settings", "VpnTunnels.tsx");
const onuHeader = src("components", "onu", "detail", "OnuHeaderCard.tsx");
const oltMgmt = src("pages", "settings", "OltManagement.tsx");
const vlansTab = src("components", "olt", "OltVlansTab.tsx");
const networkTabs = src("components", "olt", "OltNetworkTabs.tsx");
const auth = src("lib", "auth.tsx");
const authorize = src("pages", "AuthorizeOnu.tsx");
const unconfigured = src("pages", "Unconfigured.tsx");
const data = src("components", "data.tsx");
const users = src("pages", "settings", "UserManagement.tsx");
const tr069Card = src("components", "onu", "detail", "OnuTr069Card.tsx");
const opticalCard = src("components", "onu", "detail", "OnuOpticalCard.tsx");
const daftarOnuTab = src("components", "olt", "OltDaftarOnuTab.tsx");
const oltDetailTab = src("components", "olt", "OltDetailTab.tsx");
const onuTypes = src("pages", "settings", "OnuTypes.tsx");
const segmented = src("components", "ui", "SegmentedControl.tsx");
const hardwareCard = src("components", "onu", "detail", "OnuHardwareCard.tsx");
const serviceCard = src("components", "onu", "detail", "OnuServiceCard.tsx");
const diagnostics = src("components", "onu", "detail", "OnuDiagnosticsPanel.tsx");
const ethPortModal = src("components", "onu", "modals", "EthPortModal.tsx");
const moveModal = src("components", "onu", "modals", "MoveModal.tsx");
const attachedVlans = src("components", "onu", "modals", "AttachedVlansModal.tsx");
const basicModals = src("components", "onu", "modals", "BasicModals.tsx");
const wifiPortModal = src("components", "onu", "modals", "WifiPortModal.tsx");
const oltDetail = src("pages", "OltDetail.tsx");
const uplinkTable = src("components", "olt", "OltUplinkTable.tsx");
const cardsTable = src("components", "olt", "OltCardsTable.tsx");
const layout = src("components", "Layout.tsx");
const modalShell = src("components", "onu", "modals", "ModalShell.tsx");
const configured = src("pages", "Configured.tsx");
const logs = src("pages", "Logs.tsx");
const dashboard = src("pages", "Dashboard.tsx");
const splitterTab = src("components", "settings", "splitters", "SplitterTab.tsx");
const presetTab = src("components", "settings", "splitters", "PresetTab.tsx");
const zoneTab = src("components", "settings", "splitters", "ZoneTab.tsx");
const serviceModals = src("components", "onu", "modals", "ServiceModals.tsx");
const confirmAction = src("components", "onu", "modals", "ConfirmActionModal.tsx");
const onuDetailPage = src("pages", "OnuDetail.tsx");
const interfacesTab = src("components", "olt", "OltInterfacesTab.tsx");
const splittersPage = src("pages", "settings", "Splitters.tsx");
const onuModeModal = src("components", "onu", "modals", "OnuModeModal.tsx");
const onuActionModals = src("components", "onu", "modals", "OnuActionModals.tsx");
const oltSyncProgress = src("components", "OltSyncProgress.tsx");
const splitterDrawer = src("components", "settings", "splitters", "SplitterDrawer.tsx");

let passed = 0;
const check = (name, fn) => {
  fn();
  passed += 1;
  console.log(`ok  ${name}`);
};

check("bar aktif UsageBar memakai penyebut terpasang, bukan kapasitas", () => {
  const i = crud.indexOf("if (active !== undefined)");
  assert.notEqual(i, -1, "cabang active UsageBar hilang");
  const branch = crud.slice(i, i + 900);
  assert.ok(branch.includes("active, 0) / used"), "pangsa aktif harus active/used");
  assert.ok(!branch.includes("/ capacity"), "kapasitas tidak boleh jadi penyebut bar aktif");
});

check("sel Port PON menyebut online dari terpasang dan kapasitas sebagai teks", () => {
  assert.ok(pon.includes("dari ${nf.format(p.onu_count)} online"), "teks online dari terpasang hilang");
  assert.ok(pon.includes("kapasitas {nf.format(p.capacity)}"), "kapasitas sebagai teks hilang");
  assert.ok(!pon.includes("Semua online"), "label lama yang bertentangan dengan bar kembali");
});

check("nilai kata StatCard tidak memakai mono, angka tetap mono", () => {
  assert.ok(statCard.includes("mono = true"), "prop mono StatCard hilang");
  assert.ok(statCard.includes('mono ? "font-mono-num" : ""'), "mono tidak lagi kondisional");
  assert.ok(tr069.includes('mono={false} context="inform ONU ke ACS"'), "kartu CWMP harus nilai kata + konteks");
  assert.ok(tr069.includes('mono={false} context="API server GenieACS"'), "kartu NBI harus nilai kata + konteks");
});

check("kolom VLAN Speed Profile dan profil TR-069 hanya tampil bila terisi", () => {
  assert.ok(speed.includes("p.vlan_id !== null"), "penjaga kolom VLAN Speed Profile hilang");
  assert.ok(speed.includes("{hasVlan && <td"), "sel VLAN Speed Profile tidak kondisional");
  assert.ok(tr069.includes("p.mgmt_vlan !== null"), "penjaga kolom VLAN profil TR-069 hilang");
});

check("aksi teks terhalang bergaris titik supaya terbaca bisa diklik", () => {
  assert.ok(button.includes("decoration-dotted"), "isyarat garis titik tombol terhalang hilang");
  assert.ok(speed.includes('className={p.olt_id ? "font-semibold" : ""}'),
    "Simpan ke OLT yang bisa didorong harus semibold");
});

check("nilai kosong Detail ONU memakai muted dan blok identitas memakai None", () => {
  assert.ok(shared.includes('const DASH = <span className="text-muted">—</span>'), "DASH harus muted");
  assert.ok(shared.includes('const NONE = <span className="italic text-muted">None</span>'), "NONE harus muted");
  const fn = shared.slice(shared.indexOf("function fromMasterOrDescription"));
  assert.ok(fn.slice(0, 900).includes("return NONE"), "blok identitas kosong harus None");
});

check("kartu pipih settings tanpa bantalan di bawah lg (rel kiri sejajar)", () => {
  assert.ok(statCard.includes("max-lg:p-0"), "StatCard mobile harus tanpa bantalan");
  assert.ok(crud.includes("max-lg:p-0"), "InlineSettingCard mobile harus tanpa bantalan");
  assert.ok(tr069.includes("gap-y-6"), "grid KPI TR-069 mobile butuh gap-y dari grid");
  assert.ok(vpn.includes("gap-y-6"), "grid KPI VPN mobile butuh gap-y dari grid");
});

check("chevron kartu Perangkat tidak turun baris sendiri di mobile", () => {
  assert.ok(onuHeader.includes('className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2.5 gap-y-2"'),
    "wadah konten flex-1 kepala Perangkat hilang");
  assert.ok(!onuHeader.includes("ml-auto shrink-0 text-muted transition duration-150 ease-out group-hover:text-brand"),
    "chevron tidak boleh lagi ml-auto di tombol flex-wrap");
});

check("ubin KPI Graph Data rata di dalam kartu OLT", () => {
  assert.ok(kpiCard.includes("flat = false"), "prop flat KpiCard hilang");
  assert.ok(kpiCard.includes('flat ? "" : "shadow-card"'), "flat harus mematikan shadow");
  assert.equal((graphData.match(/<KpiCard flat /g) ?? []).length, 4, "empat KPI Graph Data harus flat");
});

check("meta kartu VPN mobile utuh per segmen", () => {
  assert.ok(vpn.includes('· terakhir <span className="font-mono-num" title={fmtAgo(t.last_seen_at)}>'),
    "segmen terakhir VPN harus utuh satu span nowrap");
  assert.ok(!vpn.includes('{" · terakhir "}'), "pemisah lama VPN kembali");
});

check("petunjuk Field terhubung aria-describedby dan menjelaskan isian mati saat ubah", () => {
  assert.ok(crud.includes("hint ? hintId : undefined"), "hint Field harus masuk aria-describedby");
  assert.ok(crud.includes('hint && <span id={hintId}'), "hint Field harus dirender ber-id");
  assert.ok(oltMgmt.includes("Tipe tidak bisa diubah sesudah OLT dibuat."), "hint tipe OLT hilang");
  assert.ok(vlansTab.includes("Nomor VLAN tidak bisa diubah"), "hint nomor VLAN hilang");
  assert.ok(vpn.includes("tidak bisa diubah; buat tunnel baru"), "hint CN VPN hilang");
});

check("community otomatis tidak menuntut isian manual wajib", () => {
  assert.ok(oltMgmt.includes('communityMode === "auto" ? "Community SNMP (baca) (hasil deteksi)"'),
    "label hasil deteksi mode otomatis hilang");
  assert.ok(oltMgmt.includes('required={!edit && communityMode === "manual"}'),
    "bintang wajib community hanya mode manual buat");
  assert.ok(oltMgmt.includes("Deteksi community dulu untuk cek koneksi"),
    "petunjuk cek koneksi mode otomatis hilang");
  assert.ok(oltMgmt.includes("Simpan tidak mendeteksi ulang"),
    "mode ubah harus jujur Simpan tidak mendeteksi ulang");
});

check("meta kartu OLT mobile memakai pola flex segmen bersama", () => {
  assert.ok(oltMgmt.includes('className="mt-1 flex flex-wrap gap-x-1.5 font-mono-num text-xs text-muted"'),
    "meta OLT mobile harus flex wrap segmen");
  assert.ok(!oltMgmt.includes('{" "}<span className="whitespace-nowrap">· status belum diketahui</span>'),
    "pemisah inline lama OLT mobile kembali");
});

check("sakelar Lanjutan memakai CheckField bersama", () => {
  assert.ok(networkTabs.includes('<CheckField label="Simpan konfigurasi OLT otomatis">'),
    "sakelar simpan otomatis harus CheckField");
  assert.ok(networkTabs.includes('<CheckField label="Hapus otomatis ONU yang hilang dari OLT">'),
    "sakelar hapus otomatis harus CheckField");
});

check("petunjuk kata sandi baru tidak menggandakan petunjuk ulangi", () => {
  assert.ok(!auth.includes("Ulangi kata sandi yang sama di bawah."),
    "petunjuk ganda kata sandi kembali");
  assert.ok(auth.includes('? "Kata sandi baru sama."'), "penanda cocok kata sandi hilang");
});

check("fokus awal Authorize di kontrol pertama, bukan kartu terakhir", () => {
  assert.ok(!authorize.includes('autoFocus={shouldAutoFocus()} autoComplete="off" {...register("customer_name")}'),
    "autoFocus Nama pelanggan menggulir halaman ke tengah saat dibuka");
  assert.ok(authorize.includes('className={input} autoFocus={shouldAutoFocus()}>'),
    "autoFocus harus di select preset, kontrol pertama formulir");
});

check("Bridging tidak menggeser pasangan isian Layanan", () => {
  assert.ok(authorize.includes('onuMode === "routing" ? "" : "sm:col-span-2"'),
    "grup Mode ONU harus melebar saat Bridging supaya pasangan di bawahnya tetap sejajar");
});

check("daftar pilihan wajib kosong di Authorize dinyatakan sebabnya", () => {
  assert.ok(authorize.includes("Belum ada VLAN aktif di OLT ini"), "keadaan VLAN kosong harus dinyatakan");
  assert.ok(authorize.includes("Buka tab VLAN Detail OLT"), "jalan keluar VLAN kosong hilang");
  assert.ok(authorize.includes("Belum ada profil unduh untuk OLT ini"), "keadaan profil unduh kosong harus dinyatakan");
  assert.ok(authorize.includes("Belum ada tipe ONU aktif"), "keadaan tipe kosong harus dinyatakan");
  assert.ok(authorize.includes("error={noVlans ? undefined :"), "galat Pilih VLAN tidak boleh tampil saat daftarnya kosong");
});

check("tipe deteksi unknown tampil sebagai Tidak terdeteksi", () => {
  assert.ok(data.includes('t.trim().toLowerCase() === "unknown" ? "Tidak terdeteksi"'),
    "helper detectedTypeLabel harus memetakan unknown");
  assert.ok(unconfigured.includes("detectedTypeLabel(p.onu_type)"), "Unconfigured harus memakai helper bersama");
  assert.ok(!unconfigured.includes('p.onu_type ?? "—"'), "tipe mentah Unconfigured kembali");
  assert.ok(authorize.includes("Tipe perangkat belum terdeteksi"), "baris tipe terdeteksi Authorize harus jujur");
});

check("Ringkasan Authorize memisah kecepatan unduh dan unggah", () => {
  assert.ok(authorize.includes('sumRow("Kecepatan unduh"'), "baris unduh Ringkasan hilang");
  assert.ok(authorize.includes('sumRow("Kecepatan unggah"'), "baris unggah Ringkasan hilang");
  assert.ok(!authorize.includes('sumRow("Kecepatan",'), "baris kecepatan gabungan lama kembali");
});

check("dialog hapus OLT menyebut sebab tombol Hapus mati", () => {
  assert.ok(oltMgmt.includes("untuk mengaktifkan tombol Hapus."), "petunjuk ketik nama persis hilang");
  assert.ok(oltMgmt.includes("Nama belum sama persis dengan nama OLT."), "sebab nama belum sama hilang");
});

check("penjaga nonaktif dan hapus pengguna selaras backend", () => {
  assert.ok(users.includes("r.admin_id === id"), "anak per admin_id harus terhitung dari daftar tanpa filter");
  assert.ok(users.includes('r.role === "superadmin" && r.is_active'), "Superadmin aktif terakhir harus terhitung");
  assert.ok(users.includes("Masih punya ${nf.format(kids)} User di bawahnya"), "sebab induk ber-User hilang");
  assert.ok(users.includes("Superadmin aktif terakhir, tidak bisa dinonaktifkan atau dihapus"), "sebab Superadmin terakhir hilang");
  assert.ok(!users.includes('u.role === "admin" && u.olt_count > 0'), "penjaga lama khusus Admin kembali");
  assert.ok(users.includes("Superadmin aktif terakhir tidak bisa didemote"), "penjaga demote Superadmin terakhir hilang");
  assert.ok(users.includes("sebelum peran diturunkan ke User"), "penjaga demote ke User hilang");
});

check("ganti kata sandi memvalidasi saat kirim, bukan tombol mati diam", () => {
  assert.ok(auth.includes('setFieldErrors({ old: "Kata sandi saat ini wajib diisi." })'), "validasi kata sandi saat ini hilang");
  assert.ok(!auth.includes("!canSave"), "tombol simpan mati diam kembali");
  assert.ok(auth.includes("newPw.length >= 8 && classes >= 2 ? 1 : 0"), "meter Cukup harus menuntut dua ragam karakter");
});

check("tanggal tampil nama bulan Indonesia, satu sumber formatter", () => {
  assert.ok(data.includes('day: "2-digit", month: "short", year: "2-digit"'),
    "dateFmt harus nama bulan singkat supaya tidak ambigu gaya Amerika");
  assert.ok(!data.includes('dateStyle: "short"'), "format angka DD/MM/YY ambigu kembali");
  assert.ok(data.includes("export const fmtDayMonthMs"), "helper hari+bulan bersama hilang");
  assert.ok(data.includes("export const fmtTimeMs"), "helper jam milidetik bersama hilang");
  assert.ok(!shared.includes("Intl.DateTimeFormat"),
    "sumbu grafik memformat tanggal sendiri lagi, harus lewat helper data.tsx");
  assert.ok(shared.includes("fmtDayMonthMs"), "sumbu grafik harus memakai fmtDayMonthMs");
  assert.ok(data.includes("dayMonthFmt.format(d)"), "dropWhen harus memakai formatter hari+bulan bersama");
});

check("subteks KPI Tidak online dua baris seimbang tanpa pemisah yatim", () => {
  const dash = src("pages", "Dashboard.tsx");
  assert.ok(dash.includes("notOnlineRows"), "pengelompokan baris segmen KPI hilang");
  assert.ok(dash.includes("Math.ceil(notOnlineSegs.length / 2)"), "baris pertama harus ceil(n/2)");
  assert.ok(!dash.includes('{i > 0 && " · "}'), "pemisah teks lama yang membuka baris bungkus kembali");
});

check("target sentuh centang Configured mencapai patokan 40px", () => {
  const cfg = src("pages", "Configured.tsx");
  assert.ok(cfg.includes('className: "w-[5%] text-center"'), "kolom centang desktop harus 5%");
  assert.ok(cfg.includes("flex size-11 cursor-pointer"), "label centang mobile harus 44px");
  assert.ok(cfg.includes("-my-[0.8125rem]"), "label centang desktop harus memenuhi bantalan sel");
});

check("gulir fokus mobile tidak tertutup bar lengket dan navbar", () => {
  const css = src("styles", "index.css");
  assert.ok(css.includes("scroll-margin-bottom: calc(9rem + env(safe-area-inset-bottom))"),
    "margin gulir fokus bawah hilang");
  assert.ok(authorize.includes("max-lg:bottom-[calc(4rem+env(safe-area-inset-bottom))]"),
    "bar aksi Authorize harus tetap di atas navbar bawah");
});

check("lencana status ikon-saja ber-title dan bernama aksesibel di lingkaran luar", () => {
  const badge = src("components", "ui", "StatusBadge.tsx");
  assert.ok(badge.includes('role="img" aria-label={full} title={full}'),
    "lingkaran ikon-saja harus memegang title dan aria-label lengkap");
  assert.ok(!badge.includes("DataStatusBadge"),
    "teks sr-only di dalam lingkaran ikon-saja kembali (terbaca terpotong tanpa title)");
  assert.ok(badge.includes("<StatusGlyph status={status} />"),
    "ikon-saja harus menggambar glyph langsung dari peta status bersama");
});

check("sel ONU online OLT Management membungkus segmen LOS, bukan meluber", () => {
  assert.ok(oltMgmt.includes("flex flex-wrap items-center justify-end gap-x-2"),
    "sel ONU online harus flex-wrap rata kanan");
  assert.ok(!oltMgmt.includes('className="inline-flex items-center gap-2 font-mono-num whitespace-nowrap"'),
    "sel nowrap lama yang meluber pada hitungan 4 digit kembali");
  assert.ok(oltMgmt.includes('className: isSuper ? "w-[14%] text-right" : "w-[16%] text-right"'),
    "lebar kolom ONU online harus menampung hitungan 4 digit");
  assert.ok(oltMgmt.includes("ONU online${o.onu_count > 0"),
    "title sel harus menyebut persen online");
});

check("kepala kolom Penggunaan Splitters rata kanan seperti nilainya", () => {
  const splitterTab = src("components", "settings", "splitters", "SplitterTab.tsx");
  assert.ok(splitterTab.includes('{ label: "Penggunaan", className: "w-[15%] text-right" }'),
    "kepala Penggunaan harus text-right mengikuti UsageBar alignEnd");
});

check("kolom angka Pool IP cukup lebar untuk hitungan besar", () => {
  assert.ok(networkTabs.includes('className="w-[12%] text-right">Terpakai'),
    "Terpakai harus 12% untuk pasangan terpakai/total besar");
  assert.ok(networkTabs.includes('className="w-[8%] text-right">Bebas'),
    "Bebas harus 8% untuk hitungan 7 digit");
});

check("tombol mata kata sandi ber-aria-label dan title, tanpa span sr-only", () => {
  const shell = src("components", "onu", "modals", "ModalShell.tsx");
  assert.ok(shell.includes('aria-label={shown ? `Sembunyikan ${name_}` : `Tampilkan ${name_}`}'),
    "tombol mata harus memegang nama aksesibelnya sendiri");
  assert.ok(shell.includes('title={shown ? "Sembunyikan" : "Tampilkan"}'),
    "tombol mata harus ber-tooltip seperti tombol mata PPPoE di shared.tsx");
  assert.ok(!shell.includes('<span className="sr-only">{shown ? `Sembunyikan'),
    "span sr-only di dalam tombol mata kembali (terbaca terpotong tanpa title)");
});

check("nama kartu mobile Configured membungkus token panjang dan ber-title", () => {
  const cfg = src("pages", "Configured.tsx");
  assert.ok(cfg.includes('className="line-clamp-3 text-[15px] font-semibold leading-snug break-words text-ink" title={onuDisplayName(o)}'),
    "nama kartu mobile harus break-words + title seperti nama di tabel desktop");
});

check("simpan preset Authorize terhalang berpenjelasan, bukan mati diam", () => {
  assert.ok(authorize.includes('blocked={presetName.trim() === ""}'),
    "tombol preset harus pola blocked saat nama preset kosong");
  assert.ok(!authorize.includes('disabled={presetName.trim() === "" || savePreset.isPending}'),
    "tombol preset mati diam kembali");
  assert.ok(authorize.includes('setPresetNote({ text: "Isi nama preset baru dulu, lalu simpan sebagai preset.", warn: true })'),
    "klik terhalang harus menjelaskan sebabnya di bawah tombol");
  assert.ok(authorize.includes("presetNameRef.current?.focus()"),
    "klik terhalang harus memindahkan fokus ke isian nama preset");
});

check("nilai kosong Ringkasan Authorize tidak mono", () => {
  assert.ok(authorize.includes('sumRow("VLAN", vlan ? <span className="font-mono-num">{vlanText}</span> : EMPTY)'),
    "VLAN kosong harus prosa EMPTY sans, mono hanya nilai terisi");
  assert.ok(authorize.includes('sumRow("Kecepatan unduh", downText === EMPTY ? EMPTY'),
    "kecepatan unduh kosong harus prosa EMPTY sans");
  assert.ok(authorize.includes('sumRow("Kecepatan unggah", upText === EMPTY ? EMPTY'),
    "kecepatan unggah kosong harus prosa EMPTY sans");
});

check("kepala akordeon TR-069 membungkus judul dan ringkasan di mobile", () => {
  assert.ok(tr069Card.includes('className="block text-sm font-semibold break-words text-ink max-sm:line-clamp-2 sm:truncate"'),
    "judul akordeon harus membungkus dua baris di mobile, truncate hanya desktop");
  assert.ok(tr069Card.includes('className="block text-xs break-words text-muted max-sm:line-clamp-2 sm:truncate"'),
    "ringkasan akordeon harus membungkus dua baris di mobile, truncate hanya desktop");
  assert.ok(!tr069Card.includes('className="block truncate text-sm font-semibold text-ink"'),
    "judul akordeon truncate satu baris kembali (nama SSID hilang di sentuhan)");
});

check("baris segmen TR-069 memakai Segs utuh, bukan gabungan pemisah polos", () => {
  assert.ok(tr069Card.includes("function Segs({ parts }"), "komponen Segs bersama hilang");
  assert.ok(tr069Card.includes("<Segs parts={[dash(a.mac), dash(a.ip)"), "baris perangkat terhubung harus Segs");
  assert.ok(tr069Card.includes("<Segs parts={[`kanal ${dash(s.channel)}`"), "baris survei WiFi harus Segs");
  assert.ok(tr069Card.includes("<Segs parts={[dash(h.mac), dash(h.ip), dash(h.interface_type)]} />"), "baris hosts harus Segs");
  assert.ok(!tr069Card.includes("{dash(h.mac)} · {dash(h.ip)}"), "gabungan pemisah polos hosts kembali (pemisah menggantung di ujung baris)");
});

check("perangkat dan kesalahan TR-069 terpaginasi, bukan render tak terbatas", () => {
  assert.ok(tr069.includes("const DEVICES_PER_PAGE = 25"), "perangkat harus 25 per halaman");
  assert.ok(tr069.includes("const FAULTS_PER_PAGE = 10"), "kesalahan harus 10 per halaman");
  assert.ok(tr069.includes("query={devicesPaged}"), "tabel perangkat harus menerima irisan halaman");
  assert.ok(tr069.includes("query={faultsPaged}"), "tabel kesalahan harus menerima irisan halaman");
  assert.ok(tr069.includes('unit="perangkat"') && tr069.includes('unit="kesalahan"'),
    "footer paginasi bersama harus menyebut total kedua daftar");
  assert.ok(tr069.includes("Math.min(devPage, devPages)") && tr069.includes("Math.min(faultPage, faultPages)"),
    "halaman harus dijepit supaya penyegaran tidak menyisakan halaman kosong");
});

check("nama ONU tab OLT membungkus token panjang di desktop dan mobile", () => {
  assert.ok(daftarOnuTab.includes('className="line-clamp-2 break-words">{onuDisplayName(o)}</span>'),
    "nama kartu mobile Daftar ONU harus break-words seperti Configured");
  assert.ok(daftarOnuTab.includes("group-hover:underline line-clamp-2"),
    "nama tabel desktop Daftar ONU harus membungkus dua baris, bukan elipsis");
  assert.ok(oltDetailTab.includes('className="line-clamp-2 break-words">{onuDisplayName(o)}</span>'),
    "nama kartu mobile pratinjau Detail OLT harus break-words");
  assert.ok(oltDetailTab.includes("group-hover:underline line-clamp-2"),
    "nama tabel pratinjau Detail OLT harus membungkus dua baris, bukan elipsis");
  assert.ok(!daftarOnuTab.includes("block truncate text-sm font-semibold text-brand-text"),
    "nama desktop Daftar ONU truncate kembali");
  assert.ok(!oltDetailTab.includes("block truncate text-sm font-semibold text-brand-text"),
    "nama desktop pratinjau Detail OLT truncate kembali");
});

check("ekspor grafik terhalang berpenjelasan, bukan mati diam ber-title", () => {
  assert.ok(opticalCard.includes("blocked={!canExport}"), "tombol ekspor harus pola blocked");
  assert.ok(!opticalCard.includes('title={canExport ? undefined : "Belum ada data grafik untuk diekspor"}'),
    "title pada tombol disabled kembali (tidak pernah tampil, apalagi di sentuh)");
  assert.ok(opticalCard.includes("Belum ada data grafik untuk diekspor pada rentang ini."),
    "klik ekspor terhalang harus memunculkan catatan sebabnya");
  assert.ok(opticalCard.includes("setModalExportNote(true)"), "modal Perbesar harus menjelaskan ekspor terhalang juga");
});

check("tombol sm mencapai target 40px di desktop, 44px di sentuh", () => {
  assert.ok(button.includes('sm: "h-10 px-3 max-lg:min-h-11"'),
    "sm harus h-10 (40px) dengan min-h-11 di bawah lg");
  assert.ok(!button.includes('sm: "h-9'), "sm 36px lama kembali");
});

check("kolom tanggal Users menampung tanggal mono pada layout tetap", () => {
  assert.ok(users.includes('{ label: "Login terakhir", className: "w-[12%] text-right" }'),
    "Login terakhir harus 12% seperti Sinkron terakhir OLT Management");
  assert.ok(users.includes('{ label: "Dibuat", className: "hidden w-[12%] text-right 2xl:table-cell" }'),
    "Dibuat harus 12% di 2xl, bukan 10% yang lebih sempit dari isi selnya");
  assert.ok(users.includes('title={fmtAgo(u.last_login_at)}') && users.includes('title={fmtAgo(u.created_at)}'),
    "sel tanggal harus ber-title relatif seperti tabel kesalahan TR-069");
});

check("Kemampuan ONU Types membungkus di bawah xl, satu baris mulai xl", () => {
  assert.ok(onuTypes.includes('{ label: "Kemampuan", className: "w-[13%] xl:w-[14%]" }'),
    "Kemampuan harus 14% mulai xl supaya Bridging + Routing muat satu baris");
  assert.ok(onuTypes.includes('className="xl:whitespace-nowrap"'),
    "nowrap Kemampuan hanya mulai xl");
  assert.ok(!onuTypes.includes('className="whitespace-nowrap">{label(CAPABILITIES'),
    "nowrap Kemampuan di semua lebar kembali (meluber ke sel Status di lg)");
});

check("segmen rentang dan kontrol Detail ONU mencapai 40px desktop", () => {
  assert.ok(segmented.includes("lg:min-h-10"), "segmen rentang harus 40px setoken sm");
  assert.ok(!segmented.includes("lg:min-h-9"), "segmen 36px lama kembali (probe putaran 67)");
  assert.ok(segmented.includes("p-[1px]"), "wadah segmented harus 44px sejajar PillTabs");
  assert.ok(shared.includes("lg:min-h-10 lg:min-w-0 lg:px-0"), "ConfigureLink harus 40px desktop");
  assert.ok(shared.includes("lg:min-h-10 lg:min-w-10"), "tombol mata PPPoE harus 40px desktop");
  assert.ok(shared.includes("hover:bg-surface lg:min-h-10 lg:px-1.5"), "chip IP harus 40px desktop");
  assert.ok(shared.includes("focus-visible:underline lg:min-h-10"), "tombol nilai DRow harus tepat 40px, bukan 39px");
});

check("tautan breadcrumb Detail ONU dan tautan ONU TR-069 tepat 40px (putaran 69)", () => {
  assert.ok(onuHeader.includes('hover:underline lg:min-h-10" to={`/olt/${d.olt_id}`}'),
    "tautan OLT Detail ONU harus 40px desktop");
  assert.ok(onuHeader.includes('hover:underline lg:min-h-10" to={`/configured?olt_id=${d.olt_id}`}'),
    "tautan ONU Detail ONU harus 40px desktop");
  assert.ok(!onuHeader.includes("lg:min-h-0"), "tautan breadcrumb 39px lama kembali");
  assert.ok(tr069.includes("min-h-10 items-center py-2.5 break-words"),
    "tautan ONU tabel perangkat TR-069 harus 40px");
});

check("Simpan pengaturan sebaris dan tab Lanjutan menyebut sebab matinya (putaran 69)", () => {
  assert.ok(crud.includes("saveReason"), "InlineSettingCard harus menerima sebab Simpan mati");
  assert.ok(crud.includes("aria-describedby={showReason ? reasonId : undefined}"),
    "sebab Simpan mati harus terhubung ke tombolnya");
  assert.ok(tr069.includes("saveReason={"), "kartu ACS TR-069 harus meneruskan sebab Simpan mati");
  assert.ok(vpn.includes("saveReason={"), "kartu host VPN harus meneruskan sebab Simpan mati");
  assert.ok(networkTabs.includes("isSuperadmin && !dirty"),
    "tab Lanjutan harus menyebut belum ada perubahan saat Simpan mati");
});

check("waktu inform TR-069 dan terakhir terlihat VPN persis terlihat (putaran 69)", () => {
  assert.ok(tr069.includes("title={fmtAgo(d.last_inform)}>{fmtDateTime(d.last_inform)}"),
    "inform terakhir harus waktu persis terlihat, relatif di title");
  assert.ok(!tr069.includes("title={fmtDateTime(d.last_inform)}>{fmtAgo(d.last_inform)}"),
    "inform relatif saja kembali");
  assert.ok(vpn.includes("title={fmtAgo(t.last_seen_at)}>{fmtDateTime(t.last_seen_at)}"),
    "terakhir terlihat VPN harus waktu persis terlihat");
  assert.ok(hardwareCard.includes('title={`eth_0/${i + 1}`}'),
    "label eth terpotong harus ber-title");
});

check("waktu terlihat Dashboard, Unconfigured, Configured persis terlihat (putaran 70)", () => {
  assert.ok(dashboard.includes("{fmtTimeDay(l.created_at)}") && dashboard.includes("{fmtAgo(l.created_at)}"),
    "aktivitas Dashboard harus waktu persis + relatif terlihat");
  assert.ok(!dashboard.includes('<span className="shrink-0 font-mono-num text-xs text-muted">{fmtAgo(l.created_at)}</span>'),
    "aktivitas relatif saja kembali");
  assert.ok(unconfigured.includes("title={fmtAgo(p.last_seen_at)}>{fmtDateTime(p.last_seen_at)}"),
    "terakhir terlihat tabel Unconfigured harus waktu persis terlihat");
  assert.ok(!unconfigured.includes("title={fmtDateTime(p.last_seen_at)}>{fmtAgo(p.last_seen_at)}"),
    "terakhir terlihat relatif saja kembali");
  assert.ok(unconfigured.includes("{fmtDateTime(p.first_seen_at)}") && unconfigured.includes("{fmtAgo(p.first_seen_at)}"),
    "kartu Unconfigured harus waktu persis + relatif terlihat");
  assert.ok(configured.includes("{fmtDateTime(o.last_seen_at)}") && configured.includes("{fmtAgo(o.last_seen_at)}"),
    "Terlihat kartu Configured harus waktu persis + relatif terlihat");
  assert.ok(dashboard.includes('className="-my-3 block py-3 font-semibold break-words text-ink hover:text-brand-text hover:underline lg:-my-2.5 lg:py-2.5"'),
    "judul Perlu perhatian harus 44px mobile dan 40px desktop");
});

check("tombol sibuk ber-spinner pada baris yang bekerja (putaran 70)", () => {
  assert.ok(dashboard.includes("busy={q.isFetching}"), "Perbarui Dashboard harus busy saat memuat");
  assert.ok(unconfigured.includes("busy={rescan.isPending}"), "Pindai ulang harus busy");
  assert.ok(configured.includes("busy={exportCsv.isPending}"), "Ekspor CSV harus busy");
  assert.ok(authorize.includes("busy={jobBusy}"), "kirim otorisasi harus busy selama job berjalan");
  assert.ok(authorize.includes("busy={resync.isPending}"), "sinkron ulang otorisasi harus busy");
  assert.ok(speed.includes("busy={pushTarget === p.id && push.isPending}"),
    "Simpan ke OLT harus busy hanya pada profil yang didorong");
  assert.ok(users.includes("busy={setActive.isPending && setActive.variables?.u.id === u.id}"),
    "Aktifkan harus busy hanya pada pengguna yang diubah");
});

check("aksi tab Splitters bernama barisnya seperti settings lain (putaran 70)", () => {
  assert.ok(splitterTab.includes("aria-label={`Ubah ${s.name}`}"), "Ubah splitter harus bernama splitter-nya");
  assert.ok(splitterTab.includes(": `Hapus ${s.name}`"), "Hapus splitter tanpa halangan harus tetap bernama");
  assert.ok(presetTab.includes("aria-label={`Ubah ${p.name}`}"), "Ubah preset harus bernama preset-nya");
  assert.ok(presetTab.includes(": `Hapus ${p.name}`"), "Hapus preset tanpa halangan harus tetap bernama");
  assert.ok(zoneTab.includes("aria-label={`Ubah ${zn.name}`}"), "Ubah zona harus bernama zonanya");
  assert.ok(zoneTab.includes(": `Hapus ${zn.name}`"), "Hapus zona tanpa halangan harus tetap bernama");
});

check("DHCP port memakai label bersama, bukan token mentah", () => {
  assert.ok(data.includes("ETH_DHCP_LABEL"), "peta label DHCP bersama hilang");
  assert.ok(data.includes('none: "Tanpa kontrol"'), "label none harus Tanpa kontrol");
  assert.ok(hardwareCard.includes("ethDhcpLabel(cfg.dhcp)"), "tabel port harus memakai label DHCP bersama");
  assert.ok(!hardwareCard.includes("cfg.dhcp ? cfg.dhcp"), "token DHCP mentah kembali di tabel port");
  assert.ok(ethPortModal.includes("ETH_DHCP_OPTIONS"), "popup port harus memakai opsi DHCP bersama");
  assert.ok(!ethPortModal.includes("const DHCP = ["), "daftar DHCP lokal popup port kembali");
});

check("Atur port terhalang menyebut sebabnya terlihat dan di aria-label", () => {
  assert.ok(shared.includes("disabledReason"), "ConfigureLink harus menerima sebab terhalang");
  assert.ok(hardwareCard.includes("OLT tidak terjangkau: konfigurasi port belum dapat diubah."),
    "catatan sebab OLT tidak terjangkau hilang");
  assert.ok(hardwareCard.includes("Status ONU belum diketahui: konfigurasi port belum dapat diubah"),
    "catatan sebab status belum diketahui hilang");
  assert.ok(hardwareCard.includes("disabledReason={cfgBlocked ? cfgReason : undefined}"),
    "ConfigureLink port harus meneruskan sebabnya");
});

check("Reboot Port PON terhalang berpenjelasan dan kartu mobile terpaginasi", () => {
  assert.ok(pon.includes("blocked={p.online_count === 0}"), "Reboot tanpa ONU online harus pola blocked");
  assert.ok(!pon.includes("disabled={p.online_count === 0}"), "Reboot mati ber-title kembali");
  assert.ok(pon.includes('disabledReason={rebootFor.online_count === 0 ? "Tidak ada ONU online di port ini"'),
    "dialog Reboot harus menyebut sebab aksinya mati");
  assert.ok(pon.includes("cardPageSize={12}"), "kartu Port PON mobile harus 12 per halaman");
  assert.ok(crud.includes("cardPageSize"), "TableCard harus mendukung paginasi kartu");
  assert.ok(crud.includes("Math.min(cardPage, cardPages)"), "halaman kartu harus dijepit ke rentang sah");
});

check("tombol Port VLAN terhalang membuka dialog sebabnya", () => {
  assert.ok(vlansTab.includes("const portBlockReason"), "sumber sebab Port bersama hilang");
  assert.ok(vlansTab.includes("blocked={portBlockReason(v) !== null}"), "tombol Port harus pola blocked");
  assert.ok(!vlansTab.includes("disabled={v.olt_id === null || pushFailed(v) || pushPending(v)}"),
    "tombol Port mati ber-title kembali");
  assert.ok(vlansTab.includes("Kirim ulang dulu lewat tombol Kirim ulang"), "sebab push gagal harus menunjuk jalan keluarnya");
});

check("Simpan konfigurasi OLT berumpan balik dan terhalang berpenjelasan", () => {
  assert.ok(oltDetail.includes('toast.success("Job simpan konfigurasi diantrekan")'),
    "sukses simpan konfigurasi tidak boleh diam");
  assert.ok(oltDetail.includes("blocked={unreachable}"), "Simpan saat OLT tidak terjangkau harus pola blocked");
  assert.ok(oltDetail.includes("Coba sinkronkan dulu sampai OLT menjawab."), "catatan sebab simpan terhalang hilang");
});

check("pengaturan tambahan Detail OLT menyatakan keadaan memuatnya", () => {
  assert.ok(oltDetailTab.includes("Memuat pengaturan tambahan…"), "keadaan memuat pengaturan tambahan hilang");
  assert.ok(oltDetailTab.includes('settingsQ.isPending && ('), "catatan memuat harus terikat query pengaturan");
});

check("modal Pindah PON tidak menampilkan select kosong saat memuat atau gagal", () => {
  assert.ok(moveModal.includes("ponPorts.isPending ? ("), "keadaan memuat harus menggantikan select");
  assert.ok(moveModal.includes("ponPorts.isError ? ("), "keadaan gagal harus menggantikan select");
  assert.ok(moveModal.includes("Daftar PON gagal dimuat."), "pesan gagal daftar PON hilang");
});

check("VLAN terpasang kosong menyebut sebabnya walau belum ada VLAN awal", () => {
  assert.ok(attachedVlans.includes("empty && shown.length > 0"), "galat kosong harus tampil selama ada pilihan");
  assert.ok(!attachedVlans.includes("empty && current.length > 0"), "syarat lama yang menyembunyikan sebab kembali");
});

check("galat nomor seri baru terhubung ke input lewat Row", () => {
  assert.ok(basicModals.includes('error={sn !== "" && !ok'), "galat nomor seri harus lewat prop error Row");
  assert.ok(!basicModals.includes('className="mt-1.5 block text-xs text-down"'),
    "span galat kustom yang memutus aria-describedby kembali");
});

check("hapus setelan WiFi terhalang menjelaskan sebabnya di dialog", () => {
  assert.ok(wifiPortModal.includes("blocked={clearSupported !== true && !busy}"),
    "tombol hapus WiFi harus pola blocked saat dukungan belum terbukti");
  assert.ok(wifiPortModal.includes("sintaks hapusnya belum terverifikasi di perangkat"),
    "dialog harus menyebut sebab dukungan belum terbukti");
  assert.ok(wifiPortModal.includes("disabledReason={clearSupported === null"),
    "aksi dialog harus beralasan saat dukungan masih dimuat");
});

check("panel Status menjelaskan Firmware, TR-069, dan ekspor LIVE yang terhalang", () => {
  assert.ok(diagnostics.includes("Firmware belum didukung backend Nexfiber."), "catatan Firmware hilang");
  assert.ok(diagnostics.includes("blocked={!isManager || d.config_method !== \"tr069\"}"),
    "tombol TR-069 terhalang harus bisa diklik untuk penjelasan");
  assert.ok(diagnostics.includes("Pasang profil lewat baris Profil TR-069"), "sebab TR-069 OMCI harus menunjuk jalan keluarnya");
  assert.ok(diagnostics.includes("blocked={trafficPoints.length === 0}"), "ekspor LIVE harus pola blocked");
  assert.ok(diagnostics.includes("Belum ada sampel trafik untuk diekspor."), "catatan ekspor LIVE hilang");
  assert.ok(!diagnostics.includes("disabled={trafficPoints.length === 0}"), "ekspor LIVE mati diam kembali");
});

check("panel TR-069: sebab tombol aksi terbaca pembaca layar", () => {
  assert.ok(tr069Card.includes("Refresh interfaces: pasang profil TR-069 dari aplikasi dulu"),
    "aria-label Refresh harus menyebut sebabnya");
  assert.ok(tr069Card.includes("Hapus dari ACS: pasang profil TR-069 dari aplikasi dulu"),
    "aria-label Hapus dari ACS harus menyebut sebabnya");
});

check("tabel ACL FiberHome sebahasa tabel lain dan kartu di mobile", () => {
  assert.ok(tr069Card.includes('<table className="tbl">'), "tabel ACL harus memakai .tbl terpusat");
  assert.ok(!tr069Card.includes("min-w-[520px]"), "tabel ACL gulir menyamping lama kembali");
  assert.ok(tr069Card.includes('variant="dangerQuiet" disabled={dis || editing !== null} aria-label={`Hapus aturan ${r.index}`} onClick={() => setConfirmDelete(r.index)}'),
    "Hapus aturan ACL harus dangerQuiet seperti tabel lain");
  assert.ok(tr069Card.includes("IP sumber awal tidak boleh lebih besar dari IP sumber akhir."),
    "validasi rentang IP ACL hilang");
});

check("port forward memvalidasi port dan IP internal di klien", () => {
  assert.ok(tr069Card.includes("Port eksternal harus angka 1 sampai 65535."), "validasi port eksternal hilang");
  assert.ok(tr069Card.includes("IP internal harus bentuk IPv4 yang sah."), "validasi IP internal hilang");
  assert.ok(tr069Card.includes('variant="dangerQuiet" disabled={dis}\n                    aria-label={`Hapus port forward ${dash(m.protocol)}'),
    "Hapus port forward harus dangerQuiet");
});

check("modal Profil TR-069 gagal muat menggantikan select dengan Coba lagi", () => {
  assert.ok(tr069Card.includes("profiles.isError || tr069.isError ? ("), "keadaan galat harus menggantikan select profil");
  assert.ok(tr069Card.includes("profiles.refetch(); tr069.refetch();"), "Coba lagi harus memuat ulang kedua query");
  assert.ok(!tr069Card.includes("{profiles.error && <p"), "paragraf galat lama di bawah select kembali");
});

check("nilai kartu mobile tidak meluber keluar selnya", () => {
  assert.ok(uplinkTable.includes('className="min-w-0 break-words"'), "nilai kartu uplink harus patah di tepi sel");
  assert.ok(cardsTable.includes("font-mono-num text-xs break-words text-muted"), "baris versi kartu OLT harus break-words");
  assert.ok(!serviceCard.includes('className="truncate font-mono-num text-xs text-muted"'),
    "kecepatan profil mobile truncate tanpa title kembali");
});

check("kepala desktop: tautan merek dan item menu mencapai patokan 40px", () => {
  assert.ok(layout.includes('className="-mx-2 flex h-12 shrink-0 items-center gap-2 rounded-sm px-2'),
    "tautan merek harus setinggi item nav h-12");
  assert.ok(!layout.includes('items-center gap-2 py-2 text-[15px]'), "tautan merek 36px lama kembali");
  assert.ok(layout.includes('"flex h-10 cursor-pointer items-center gap-2 rounded-sm px-2'),
    "item menu dropdown desktop harus 40px");
  assert.ok(!layout.includes('"flex h-9 cursor-pointer'), "item menu 36px lama kembali");
});

check("Simpan drawer bersih menyatakan sebabnya di kaki dialog", () => {
  /* Putaran 72: DrawerShell disamakan ke ModalShell, sebab eksplisit
     pemanggil menang dan keadaan bersih menjadi cadangan; maksud
     pemeriksaan lama (drawer bersih tidak diam) tetap sama. */
  assert.ok(modalShell.includes("disabledReason ?? (dirty === false ? \"Belum ada perubahan untuk disimpan.\" : undefined)"),
    "sebab eksplisit harus menang, formulir bersih menyatakan belum ada perubahan");
  assert.ok(modalShell.includes("Belum ada perubahan untuk disimpan."),
    "catatan belum ada perubahan hilang");
  assert.ok(modalShell.includes('aria-describedby={footerReason ? "drawer-disabled-reason" : undefined}'),
    "tombol Simpan harus terhubung ke catatan sebabnya");
});

check("dialog Nonaktifkan dan Hapus pengguna menyebut sebab terhalangnya", () => {
  assert.ok(users.includes("disabledReason={offBlock ?"), "Nonaktifkan harus meneruskan sebabnya");
  assert.ok(users.includes("disabledReason={delBlock ?"), "Hapus harus meneruskan sebabnya");
});

check("Baca dari OLT terhalang berpenjelasan dan memfokuskan pemilih OLT", () => {
  assert.ok(speed.includes("blocked={!oltId}"), "Baca dari OLT tanpa OLT harus pola blocked");
  assert.ok(!speed.includes("disabled={!oltId || sync.isPending}"), "Baca dari OLT mati diam kembali");
  assert.ok(speed.includes("oltSelectRef.current?.focus()"), "klik terhalang harus memfokuskan pemilih OLT");
  assert.ok(speed.includes('setNote("Pilih satu OLT dulu untuk membaca profil dari perangkat.")'),
    "klik terhalang harus menyatakan sebabnya");
});

check("Deteksi dan Cek koneksi OLT terhalang menandai isian yang kurang", () => {
  assert.ok(oltMgmt.includes('blocked={!watch("host") || !watch("cli_username") || !watch("cli_password")}'),
    "Deteksi dengan isian kurang harus pola blocked");
  assert.ok(oltMgmt.includes('setError(k, { message: "Wajib diisi untuk deteksi" })'),
    "Deteksi harus menandai isian yang kurang");
  assert.ok(oltMgmt.includes('blocked={!watch("snmp_community")}'), "Cek koneksi tanpa community harus pola blocked");
  assert.ok(oltMgmt.includes('setError("snmp_community", { message: communityMode === "auto"'),
    "Cek koneksi harus menandai isian community");
  assert.ok(!oltMgmt.includes("disabled={probe.isPending || !watch"), "Deteksi mati diam kembali");
  assert.ok(!oltMgmt.includes("disabled={test.isPending || !watch"), "Cek koneksi mati diam kembali");
});

check("Pratinjau hapus Graph Data terhalang memfokuskan tanggal bermasalah", () => {
  assert.ok(graphData.includes("blocked={!form.date_from || !form.date_to || !!dateError}"),
    "Pratinjau dengan tanggal kurang harus pola blocked");
  assert.ok(graphData.includes("dateFromRef.current?.focus()"), "klik terhalang harus memfokuskan tanggal awal");
  assert.ok(graphData.includes("dateToRef.current?.focus()"), "klik terhalang harus memfokuskan tanggal akhir");
  assert.ok(!graphData.includes("disabled={!form.date_from || !form.date_to || !!dateError || previewDelete.isPending}"),
    "Pratinjau mati diam kembali");
});

check("daftar settings terpaginasi 20 dan pencarian server ter-debounce", () => {
  assert.ok(onuTypes.includes("const PAGE_SIZE = 20;"), "ONU Types harus terpaginasi 20");
  assert.ok(onuTypes.includes("data: pageRows"), "ONU Types harus menampilkan halaman ini saja");
  assert.ok(onuTypes.includes('unit="tipe ONU"'), "footer ONU Types hilang");
  assert.ok(onuTypes.includes("setTimeout(() => setQ(searchText), 300)"), "pencarian ONU Types harus ter-debounce");
  assert.ok(users.includes("const PAGE_SIZE = 20;"), "User Management harus terpaginasi 20");
  assert.ok(users.includes('unit="pengguna"'), "footer pengguna hilang");
  assert.ok(oltMgmt.includes("const PAGE_SIZE = 20;"), "OLT Management harus terpaginasi 20");
  assert.ok(oltMgmt.includes('unit="OLT"'), "footer OLT hilang");
  assert.ok(oltMgmt.includes("setTimeout(() => setQ(searchText), 300)"), "pencarian OLT harus ter-debounce");
});

check("kartu mobile daftar panjang terpaginasi 12 di dalam halaman server", () => {
  assert.ok(configured.includes("cardPageSize={12}"), "kartu Configured mobile harus 12 per halaman");
  assert.ok(configured.includes("key={params.toString()}"), "halaman kartu Configured harus kembali ke 1 saat parameter berubah");
  assert.ok(logs.includes("cardPageSize={12}"), "kartu Logs mobile harus 12 per halaman");
  assert.ok(logs.includes("key={params.toString()}"), "halaman kartu Logs harus kembali ke 1 saat parameter berubah");
  assert.ok(unconfigured.includes("cardPageSize={12}"), "kartu Unconfigured mobile harus 12 per halaman");
});

check("tautan jalan keluar VLAN Authorize mencapai target sentuh", () => {
  assert.ok(authorize.includes('className="inline-flex min-h-11 items-center font-medium text-brand-text hover:underline"'),
    "tautan tab VLAN harus target sentuh 44px");
});

check("kartu mobile Daftar ONU, perangkat TR-069, dan VLAN terpaginasi 12 (putaran 71)", () => {
  assert.ok(daftarOnuTab.includes("cardPageSize={12}"), "kartu Daftar ONU mobile harus 12 per halaman");
  assert.ok(daftarOnuTab.includes("key={`${page}-${debouncedTerm}`}"),
    "halaman kartu Daftar ONU harus kembali ke 1 saat halaman server atau pencarian berubah");
  assert.ok(tr069.includes("cardPageSize={12}"), "kartu perangkat TR-069 mobile harus 12 per halaman");
  assert.ok(tr069.includes("key={devPageNow}"), "halaman kartu TR-069 harus kembali ke 1 saat halaman berubah");
  assert.ok(vlansTab.includes("cardPageSize={12}"), "kartu VLAN mobile harus 12 per halaman");
  assert.ok(vlansTab.includes("key={`${safePage}-${needle}`}"),
    "halaman kartu VLAN harus kembali ke 1 saat halaman atau pencarian berubah");
});

check("tombol aksi ModalShell mati menyebut sebabnya di kaki dialog (putaran 71)", () => {
  assert.ok(modalShell.includes("disabledReason?: string"), "ModalShell harus menerima sebab tombol mati");
  assert.ok(modalShell.includes('dirty === false ? "Belum ada perubahan untuk disimpan."'),
    "modal bersih harus menyatakan belum ada perubahan");
  assert.ok(modalShell.includes('aria-describedby={footerReason ? "modal-disabled-reason" : undefined}'),
    "sebab mati harus terhubung ke tombol aksinya");
  assert.ok(moveModal.includes('"Pilih PON tujuan dulu."'), "Pindah PON harus menyebut pilihan yang kurang");
  assert.ok(attachedVlans.includes('"Belum ada VLAN layanan untuk dipilih."'),
    "VLAN terpasang tanpa pilihan harus menyebut sebabnya");
  assert.ok(onuDetailPage.includes('"Pilih VLAN dulu."'), "VLAN primer harus menyebut pilihan yang kurang");
  assert.ok(confirmAction.includes('"Ketik nomor seri ONU persis untuk mengonfirmasi."'),
    "konfirmasi ketik serial harus menyebut sebab matinya");
});

check("IP Manajemen static kosong bergalat dan tombol diagnostik sibuk berpola busy (putaran 71)", () => {
  assert.ok(serviceModals.includes('"Alamat IP wajib diisi."'), "IP static kosong harus bergalat wajib");
  assert.ok(serviceModals.includes('"Pilih VLAN manajemen dulu."'), "Mgmt IP harus menyebut VLAN yang kurang");
  assert.ok(diagnostics.includes('busy={diagRunning && diagRunView === "status"}'),
    "tombol diagnostik yang berjalan harus berpola busy");
  assert.ok(diagnostics.includes('busy={diagRunning && diagRunView === "running"}'),
    "tombol running-config yang berjalan harus berpola busy");
  assert.ok(diagnostics.includes('title={!output ? "Belum ada output untuk disalin" : undefined}'),
    "tombol Salin mati harus menyebut sebabnya");
});

check("sebab Simpan mati DrawerShell diteruskan pemanggil rute genap (putaran 72)", () => {
  assert.ok(crud.includes("disabledReason={disabledReason}"), "Drawer crud harus meneruskan sebab mati ke DrawerShell");
  assert.ok(users.includes("disabledReason={demoteBlock"), "drawer pengguna terhalang demote harus menyebut sebabnya di kaki dialog");
  assert.ok(users.includes("Akses OLT pengguna ini gagal dimuat, Simpan mati"), "drawer pengguna gagal muat akses harus menyebut sebabnya");
  assert.ok(networkTabs.includes('disabledReason="Memuat pengaturan…"'), "drawer pengaturan memuat harus menyebut sebabnya");
  assert.ok(networkTabs.includes('disabledReason="Pengaturan gagal dimuat."'), "drawer pengaturan gagal harus menyebut sebabnya");
  assert.ok(pon.includes('"Pilih zona tujuan dulu."'), "drawer zona PON tanpa pilihan harus menyebut pilihan yang kurang, bukan belum ada perubahan");
  assert.ok(oltMgmt.includes("untuk mengaktifkan tombol Hapus."), "hapus OLT ketik-nama harus menyebut sebab matinya");
});

check("aksi Otorisasi Unconfigured bernama nomor serinya (putaran 72)", () => {
  const hits = unconfigured.split("aria-label={`Otorisasi ${p.serial_number}`}").length - 1;
  assert.equal(hits, 2, "kartu dan baris Unconfigured harus sama-sama bernama serial");
});

check("Cek koneksi OLT sibuk hanya pada barisnya (putaran 72)", () => {
  const hits = oltMgmt.split("busy={recheck.isPending && recheckTarget === o.id}").length - 1;
  assert.equal(hits, 2, "kartu dan tabel OLT harus sama-sama busy per baris");
});


check("Coba lagi StaleBanner dan TableCard berpola busy (putaran 73)", () => {
  assert.ok(data.includes("busy?: boolean"), "StaleBanner harus menerima busy");
  assert.ok(data.includes('onClick={onRetry} busy={busy}>Coba lagi'), "tombol StaleBanner harus meneruskan busy");
  assert.ok(crud.includes("isFetching?: boolean"), "tipe query TableCard harus menerima isFetching");
  assert.ok(crud.includes("busy={query.isFetching}"), "StaleBanner TableCard harus busy saat query fetching");
  assert.ok(crud.includes("retryBusy={query.isFetching}"), "ErrorState TableCard harus retryBusy saat query fetching");
  assert.ok(graphData.includes("retryBusy={detail.isFetching}"), "grafik gagal harus retryBusy dari detail");
  assert.ok(graphData.includes("busy={traffic[i]?.isFetching}"), "kartu ONU GraphData harus busy dari batch trafik");
  assert.ok(graphData.includes("isFetching: trafficBatch.isFetching"), "batch trafik harus meneruskan isFetching ke kartu");
  assert.ok(tr069Card.includes("retryBusy={tr069.isFetching}"), "TR-069 gagal harus retryBusy");
  assert.ok(opticalCard.includes("trafficHistory.isFetching : signal.isFetching"), "Cek grafik harus busy saat memuat grafik");
});

check("tombol sinkron dan baca ulang berpola busy (putaran 73)", () => {
  assert.ok(oltDetail.includes("busy={syncing}"), "Coba sinkronkan tab tak terjangkau harus busy");
  assert.ok(oltDetail.includes("busy={saveConfig.isPending}"), "Simpan konfigurasi harus busy");
  assert.ok(oltDetail.includes("busy={syncAll.isPending}"), "Sinkronkan harus busy");
  assert.ok(onuDetailPage.includes("busy={onu.isFetching}"), "Muat ulang dari OLT harus busy");
  assert.ok(onuDetailPage.includes("retryBusy={onu.isFetching}"), "Detail ONU gagal harus retryBusy");
  assert.ok(interfacesTab.includes("busy={q.isFetching}"), "Baca ulang Uplink harus busy");
  assert.ok(!interfacesTab.includes('className={q.isFetching ? "animate-spin"'), "spin manual Baca ulang harus diganti spinner Button");
  const hits = vlansTab.split("busy={pushBusyFor(v)}").length - 1;
  assert.equal(hits, 2, "Kirim ulang kartu dan baris VLAN harus sama-sama busy per baris");
});

check("VLAN gagal dimuat disebut sebelum pilihan kosong (putaran 73)", () => {
  const mgmt = serviceModals.slice(serviceModals.indexOf("disabledReason={mode"));
  assert.ok(mgmt.indexOf('"Daftar VLAN gagal dimuat."') < mgmt.indexOf('"Belum ada VLAN bertipe management'),
    "Mgmt IP harus menyebut galat muat VLAN sebelum daftar kosong");
  const prim = onuDetailPage.slice(onuDetailPage.indexOf('disabledReason={vlans.isPending'));
  assert.ok(prim.indexOf('"Daftar VLAN gagal dimuat."') < prim.indexOf('"Pilih VLAN dulu."'),
    "VLAN primer harus menyebut galat muat sebelum pilihan kosong");
});

check("isian wajib kosong modal ONU menyebut sebab mati (putaran 73)", () => {
  assert.ok(wifiPortModal.includes('changed && pass.trim() === "" ? "Kata sandi wajib diisi untuk WPA2/Otomatis."'),
    "sandi WiFi kosong sesudah berubah harus bergalat wajib");
  assert.ok(basicModals.includes('disabledReason={id === "" ? "Pilih tipe ONU dulu."'), "tipe ONU kosong harus menyebut sebabnya");
  assert.ok(basicModals.includes('disabledReason={dn === "" && up === "" ? "Pilih minimal satu profil dulu."'),
    "profil kecepatan kosong dua arah harus menyebut sebabnya");
  assert.ok(basicModals.includes('disabledReason={sn === "" ? "Isi nomor seri baru dulu."'), "serial pengganti kosong harus menyebut sebabnya");
  assert.ok(modalShell.includes("disabledReason ?? (dirty === false"), "sebab eksplisit harus menang atas catatan bersih");
});

check("hapus VLAN, Atur PON, dan drawer port jujur saat sibuk dan tidak sah (putaran 73)", () => {
  assert.ok(vlansTab.includes("busy={del.isPending || delJobRunning}"), "konfirmasi Hapus VLAN harus sibuk selama job hapus berjalan");
  assert.ok(pon.includes('"Maks ONU per port harus 1 sampai 256, atau kosong."'), "Maks ONU tidak sah harus bergalat per isian");
  assert.ok(pon.includes("disabledReason={maxOnusError}"), "Atur PON tidak sah harus menyebut sebab mati di kaki drawer");
  assert.ok(pon.includes("|| !maxOnusValid"), "Atur PON tidak sah harus menonaktifkan Simpan");
  assert.ok(interfacesTab.includes('disabledReason={!canSave ? "Status live port ini tidak diketahui'),
    "drawer port status tak diketahui harus menyebut sebabnya lewat disabledReason");
  assert.ok(!interfacesTab.includes('error={!canSave ?'), "sebab status tak diketahui tidak boleh dobel lewat error");
});

check("gutter sumbu Y seragam dan sumbu X dummy ramah mobile (putaran 73)", () => {
  assert.ok(!opticalCard.includes("w-10 shrink-0 flex-col py-1 text-right"), "gutter optik lama w-10 harus hilang");
  assert.ok(opticalCard.includes("w-12 shrink-0 flex-col py-1 text-right"), "gutter optik harus w-12");
  assert.ok(graphData.includes("w-12 shrink-0 flex-col py-1 text-right"), "gutter GraphData harus w-12");
  assert.ok(diagnostics.includes("w-12 shrink-0 flex-col py-0.5 text-right"), "gutter diagnostik harus w-12");
  assert.ok(shared.includes('i !== labels.length - 1 ? "max-sm:hidden"'), "DummyXAxis harus menyembunyikan tick ganjil di mobile, tick terakhir tetap tampil");
  assert.ok(serviceCard.includes("profileMbps(d.download_profile_kbps)"), "title profil unduh harus menyertakan kecepatan");
  assert.ok(serviceCard.includes("profileMbps(d.upload_profile_kbps)"), "title profil unggah harus menyertakan kecepatan");
});

check("baris Logs punya pembuka fokusabel dan kartu klik bernama barisnya (putaran 74)", () => {
  assert.ok(logs.includes("data-kb-open"), "judul aksi Logs harus jadi pembuka keyboard barisnya");
  assert.ok(logs.includes("aria-label={`Detail log ${actionTitle(l.action, l.success)} ${fmtDateTime(l.created_at)}, ${l.success ? \"sukses\" : \"gagal\"}`}"),
    "pembuka detail Logs harus bernama log-nya");
  assert.ok(crud.includes("ariaLabel?: string"), "MobileCard harus menerima ariaLabel");
  assert.ok(crud.includes('role="button" tabIndex={0} aria-label={ariaLabel}'), "kartu klik harus meneruskan ariaLabel ke role button");
  assert.ok(logs.includes("ariaLabel={`Detail log ${actionTitle(l.action, l.success)} ${fmtDateTime(l.created_at)}, ${l.success ? \"sukses\" : \"gagal\"}`}"), "kartu Logs harus bernama log-nya");
  assert.ok(configured.includes("ariaLabel={`Detail ONU ${onuDisplayName(o)}`}"), "kartu Configured harus bernama ONU-nya");
  assert.ok(oltMgmt.includes("ariaLabel={`Detail OLT ${o.name}`}"), "kartu OLT harus bernama OLT-nya");
});

check("tombol generik berulang rute genap bernama sasarannya (putaran 74)", () => {
  assert.ok(dashboard.includes('aria-label={`${x.action} ${x.title}`}'), "aksi Perlu perhatian harus bernama barisnya");
  assert.ok(dashboard.includes('aria-label="Lihat semua ONU di Configured"'), "Lihat semua Perlu perhatian harus menyebut tujuannya");
  assert.ok(dashboard.includes('aria-label="Lihat semua aktivitas di Logs"'), "Lihat semua Aktivitas terbaru harus menyebut tujuannya");
  assert.ok(graphData.includes("aria-label={`Coba lagi riwayat trafik OLT ${d.name}`}"), "Coba lagi trafik OLT harus bernama OLT-nya");
  assert.ok(graphData.includes("aria-label={`Coba lagi riwayat sinyal OLT ${d.name}`}"), "Coba lagi sinyal OLT harus bernama OLT-nya");
  assert.ok(graphData.includes("aria-label={`Coba lagi riwayat trafik ${onuDisplayName(o)}`}"), "Coba lagi kartu ONU harus bernama ONU-nya");
  assert.ok(graphData.includes("aria-label={`Pratinjau hapus ${meta.title}`}"), "Pratinjau dua kartu Graph Data harus bernama jenisnya");
  assert.ok(graphData.includes("aria-label={`Hapus ${meta.title}`}"), "Hapus dua kartu Graph Data harus bernama jenisnya");
  assert.ok(configured.includes("aria-label={`Reboot ${nf.format(picked.length)} ONU terpilih`}"), "aksi massal harus menyebut jumlah terpilih");
  assert.ok(configured.includes("aria-label={`Hapus ${nf.format(picked.length)} ONU terpilih`}"), "Hapus massal harus menyebut jumlah terpilih");
});

check("angka hitungan rute genap berformat ribuan nf (putaran 74)", () => {
  const raw = /\$\{(o|p|t|s|zn|u|del|delPreset|delSplitter|delZone|olt|edit)\.(onu_count|onu_online|onu_los|splitter_count|olt_count)\}|\{(o|p|t|zn|u)\.(onu_count|onu_online|onu_los|splitter_count|olt_count)\}/;
  for (const [name, text] of [["Dashboard", dashboard], ["Configured", configured], ["OLT Management", oltMgmt],
    ["Speed Profile", speed], ["ONU Types", onuTypes], ["Splitters", splittersPage],
    ["PresetTab", presetTab], ["SplitterTab", splitterTab], ["ZoneTab", zoneTab], ["Users", users]]) {
    assert.ok(!raw.test(text), `${name} tidak boleh menampilkan hitungan mentah tanpa nf.format`);
  }
  assert.ok(crud.includes("{nf.format(used)}/{nf.format(capacity)}"), "UsageBar harus memformat hitungannya");
  assert.ok(dashboard.includes("{nf.format(o.onu_online)}/{nf.format(o.onu_count)}"), "rasio OLT Dashboard harus berformat ribuan");
});

check("Coba lagi modal dan tab Detail ONU/OLT berpola busy (putaran 75)", () => {
  assert.ok(onuModeModal.includes("busy={pools.isFetching}"), "Coba lagi pool Mode ONU harus busy");
  assert.ok(moveModal.includes("busy={ponPorts.isFetching}"), "Coba lagi daftar PON Pindah harus busy");
  assert.ok(serviceModals.includes("busy={vlans.isFetching}"), "Coba lagi VLAN Mgmt IP harus busy");
  assert.ok(serviceModals.includes("busy={pools.isFetching}"), "Coba lagi pool manajemen harus busy");
  assert.ok(tr069Card.includes("busy={profiles.isFetching || tr069.isFetching}"), "Coba lagi profil TR-069 harus busy");
  assert.ok(oltDetailTab.includes("busy={settingsQ.isFetching}"), "Coba lagi pengaturan tambahan OLT harus busy");
  assert.ok(vlansTab.includes("busy={live.isFetching}"), "Coba lagi port uplink harus busy");
  assert.ok(modalShell.includes("supportRetryBusy"), "ModalShell harus menerima supportRetryBusy");
  assert.ok(modalShell.includes("busy={supportRetryBusy}"), "Coba lagi dukungan ModalShell harus busy");
  assert.ok(onuActionModals.includes("supportRetryBusy={actions.isFetching || options.isFetching}"), "pemanggil ModalShell harus meneruskan busy dukungan");
});

check("Coba lagi bersama dan Settings berpola busy (putaran 75)", () => {
  assert.ok(crud.includes("busy={isFetching}"), "Coba lagi JobTrace harus busy");
  assert.ok(crud.includes("retryBusy?: boolean"), "FilterStateNote harus menerima retryBusy");
  assert.ok(crud.includes("busy={retryBusy}"), "Coba lagi FilterStateNote harus busy");
  assert.ok(pon.includes("retryBusy={zones.isFetching}"), "drawer zona PON harus retryBusy");
  assert.ok(configured.includes("retryBusy={olts.isFetching}"), "filter OLT Configured harus retryBusy");
  assert.ok(tr069.includes("busy={status.isFetching}"), "Coba lagi status ACS harus busy");
  assert.ok(oltSyncProgress.includes("busy={q.isFetching}"), "Coba lagi progres sinkron harus busy");
  assert.ok(oltSyncProgress.includes("busy={retry.isPending}"), "Coba lagi sync-all harus busy, bukan disabled saja");
  assert.ok(presetTab.includes("busy={profiles.isFetching}"), "Coba lagi profil Preset harus busy");
  assert.ok(splitterDrawer.includes("busy={detail.isFetching}"), "Coba lagi ONU terpasang splitter harus busy");
  assert.ok(!splitterDrawer.includes('className="inline-flex min-h-11 items-center font-medium text-brand-text hover:underline">Coba lagi'), "Coba lagi splitter tidak boleh tombol polos lagi");
});

check("Coba lagi Authorize, Logs, dan sesi berpola busy (putaran 75)", () => {
  assert.ok(authorize.includes("busy={failed.some(([, q]) => q.isFetching)}"), "Coba lagi pilihan Authorize harus busy");
  assert.ok(authorize.includes("busy={splitterDetail.isFetching}"), "Coba lagi port splitter Authorize harus busy");
  assert.ok(logs.includes("busy={full.isFetching}"), "Coba lagi teks utuh Logs harus busy");
  assert.ok(auth.includes("busy={q.isFetching}"), "Coba lagi sesi harus busy");
  assert.ok(unconfigured.includes("retryBusy={olts.isFetching}"), "filter OLT Unconfigured harus retryBusy");
  assert.ok(users.includes("retryBusy={admins.isFetching}"), "daftar Admin Users harus retryBusy");
});

check("toggle disclosure ber-aria-controls dan chevron kartu bernama tindakannya (putaran 76)", () => {
  assert.ok(configured.includes('aria-label={`${open ? "Sembunyikan" : "Tampilkan"} detail ${onuDisplayName(o)}`}'), "chevron kartu Configured harus bernama tindakannya, bukan Detail X");
  assert.ok(configured.includes("aria-controls={panelId}"), "chevron kartu Configured harus menunjuk panelnya");
  assert.ok(configured.includes('aria-controls="configured-filter-lainnya"'), "tombol Filter lainnya harus menunjuk panelnya");
  assert.ok(daftarOnuTab.includes('aria-label={`${open ? "Sembunyikan" : "Tampilkan"} detail ${onuDisplayName(o)}`}'), "chevron kartu Daftar ONU harus bernama tindakannya");
  assert.ok(daftarOnuTab.includes("aria-controls={panelId}"), "chevron kartu Daftar ONU harus menunjuk panelnya");
  const mobileFilterHead = src("components", "ui", "MobileFilterHead.tsx");
  assert.ok(mobileFilterHead.includes("aria-controls={panelId}"), "kepala filter mobile harus menunjuk panelnya");
  assert.ok(tr069Card.includes("aria-controls={panelId}"), "akordeon TR-069 harus menunjuk panelnya");
  assert.ok(onuHeader.includes("aria-controls={panelId}"), "toggle Perangkat harus menunjuk panelnya");
});

check("semua Coba lagi bernama sasarannya (putaran 76)", () => {
  assert.ok(data.includes("retryLabel ?? `Coba lagi: ${message}`"), "Coba lagi ErrorState harus bernama pesannya");
  assert.ok(data.includes('retryLabel={`Coba lagi memuat ${title}`}'), "Coba lagi ErrorPage harus bernama halamannya");
  assert.ok(data.includes('"Coba lagi menyegarkan data"'), "Coba lagi StaleBanner harus bernama");
  assert.ok(crud.includes("aria-label={`Coba lagi membaca status job #${jobId}`}"), "Coba lagi JobTrace harus bernama job-nya");
  assert.ok(crud.includes("`Coba lagi memuat pilihan ${label}`"), "Coba lagi FilterStateNote harus bernama pilihannya");
  assert.ok(logs.includes("Coba lagi memuat teks utuh log"), "Coba lagi teks utuh Logs harus bernama log-nya");
  assert.ok(logs.includes('retryBusy={users.isFetching} label="Pengguna"'), "filter Pengguna Logs harus retryBusy dan bernama");
  assert.ok(authorize.includes("Coba lagi memuat pilihan"), "Coba lagi pilihan Authorize harus bernama");
  assert.ok(authorize.includes('aria-label="Coba lagi memuat daftar port splitter"'), "Coba lagi port splitter Authorize harus bernama");
  assert.ok(layout.includes('aria-label="Coba lagi mencari ONU"'), "Coba lagi pencarian ONU harus bernama");
  assert.ok(layout.includes('aria-label="Coba lagi mencari OLT"'), "Coba lagi pencarian OLT harus bernama");
  assert.ok(modalShell.includes('aria-label="Coba lagi memuat data aksi"'), "Coba lagi dukungan ModalShell harus bernama");
  assert.ok(tr069.includes('aria-label="Coba lagi memuat status ACS"'), "Coba lagi status ACS harus bernama");
});

check("grafik Graph Data beringkas dan nilai persis tidak hanya di title (putaran 76)", () => {
  assert.ok(graphData.includes("maks ${fmtValue(Math.max(...vals))}"), "ringkasan grafik harus menyebut nilai terbesar tiap seri");
  assert.ok(graphData.includes("aria-label={chartLabel}"), "svg grafik harus memakai ringkasannya");
  assert.ok(speed.includes('className="sr-only"> ({nf.format(kbps)} kbps)</span>'), "kbps persis Speed Profile harus terbaca pembaca layar");
  assert.ok(oltMgmt.includes('className="sr-only">{fmt1((o.onu_online / o.onu_count) * 100)}% online</span>'), "persen online OLT harus terbaca pembaca layar");
  assert.ok(dashboard.includes("×{nf.format(count)}"), "pengali aktivitas Dashboard harus berformat ribuan");
  assert.ok(layout.includes("{nf.format(onus.data?.total ?? 0)}"), "total hasil pencarian cepat harus berformat ribuan");
});

check("grafik Detail ONU beringkas rentang, maks per seri, dan celah jujur (putaran 77)", () => {
  assert.ok(opticalCard.includes("const rxChartLabel"), "grafik Rx harus punya ringkasan pembaca layar");
  assert.ok(opticalCard.includes("tertinggi ${comma(Math.max(...s.values), 1)} dBm"), "ringkasan Rx harus menyebut tertinggi tiap seri");
  assert.ok(opticalCard.includes("garis terputus ${nf.format(rxBreaks)} kali karena celah sampel"), "ringkasan Rx harus menyebut celahnya");
  assert.ok(opticalCard.includes("aria-label={rxChartLabel}"), "svg Rx harus memakai ringkasannya");
  assert.ok(opticalCard.includes("Unduh maks ${comma(maxOf(SERIES[0].pick), 2)} Mbps"), "ringkasan trafik harus menyebut maks Unduh");
  assert.ok(opticalCard.includes("Unggah maks ${comma(maxOf(SERIES[1].pick), 2)} Mbps"), "ringkasan trafik harus menyebut maks Unggah");
  assert.ok(opticalCard.includes("aria-label={trafficChartLabel}"), "svg trafik harus memakai ringkasannya");
  assert.ok(opticalCard.includes("putus terpanjang ${nf.format(longest.count)} bacaan"), "pita status harus menyebut putus terpanjangnya");
  assert.ok(opticalCard.includes("total unduh sekitar ${formatBytes(downBytes)}"), "pita cakupan harus menyebut total volumenya");
  assert.ok(diagnostics.includes("const liveChartLabel"), "grafik LIVE harus punya ringkasan pembaca layar");
  assert.ok(diagnostics.includes("aria-label={liveChartLabel}"), "svg LIVE harus memakai ringkasannya");
  assert.ok(graphData.includes("garis terputus ${nf.format(chartBreaks)} kali karena celah data"), "ringkasan Graph Data harus menyebut celahnya");
});

check("tombol grafik Detail ONU bernama grafiknya (putaran 77)", () => {
  assert.ok(opticalCard.includes("aria-label={`Perbesar ${title}`}"), "Perbesar harus bernama grafiknya");
  assert.ok(opticalCard.includes("aria-label={`Unduh PNG ${title}`}"), "PNG kartu harus bernama grafiknya");
  assert.ok(opticalCard.includes("aria-label={`Unduh CSV ${title}`}"), "CSV kartu harus bernama grafiknya");
  assert.ok(opticalCard.includes('"Cek grafik riwayat sinyal dan status"'), "Cek grafik modal harus bernama grafiknya");
  assert.ok(diagnostics.includes('aria-label="Unduh PNG grafik trafik LIVE"'), "PNG LIVE harus bernama grafiknya");
  assert.ok(diagnostics.includes('aria-label="Unduh CSV grafik trafik LIVE"'), "CSV LIVE harus bernama grafiknya");
});

check("tombol berulang Detail OLT dan TR-069 bernama sasarannya (putaran 77)", () => {
  assert.ok(pon.includes("aria-label={`Atur PON ${ponLabel(p.slot, p.port)}`}"), "Atur PON harus bernama portnya");
  assert.ok(pon.includes("aria-label={`Ubah zona PON ${ponLabel(p.slot, p.port)}`}"), "Ubah zona harus bernama portnya");
  assert.ok(pon.includes("`Reboot ONU di PON ${ponLabel(p.slot, p.port)}`"), "Reboot ONU harus bernama portnya juga saat aktif");
  assert.ok(vlansTab.includes("aria-label={`Kirim ulang VLAN ${v.name}`}"), "Kirim ulang harus bernama VLAN-nya");
  assert.ok(tr069Card.includes("aria-label={`Terapkan perubahan ${label}`}"), "Terapkan TR-069 harus bernama kartunya");
  assert.ok(tr069Card.includes("aria-label={`Batal perubahan ${label}`}"), "Batal TR-069 harus bernama kartunya");
  assert.ok(tr069Card.includes("aria-label={`Ubah aturan ${r.index}`}"), "Ubah aturan ACL harus bernama aturannya");
  assert.ok(tr069Card.includes("aria-label={`Hapus aturan ${r.index}`}"), "Hapus aturan ACL harus bernama aturannya");
  assert.ok(tr069Card.includes("Hapus port forward ${dash(m.protocol)}"), "Hapus port forward harus bernama aturannya");
  const monitoring = src("components", "olt", "OltMonitoringTab.tsx");
  assert.ok(monitoring.includes("Distribusi status ONU dari ${nf.format(statusTotal)} ONU"), "bar status Monitoring harus menyebut totalnya");
});

check("fokus kembali sesudah dialog dan chip filter tutup (putaran 78)", () => {
  assert.ok(modalShell.includes("const [restoreEl]"), "ModalFrame harus mencatat elemen terfokus sebelum dialog terbuka");
  assert.ok(modalShell.includes("if (restoreEl && document.contains(restoreEl)) restoreEl.focus()"), "ModalFrame harus memulihkan fokus saat dialog lepas");
  assert.ok(layout.includes("onCloseAutoFocus"), "sheet Pengaturan mobile harus memulihkan fokus saat tutup");
  assert.ok(layout.includes("data-settings-trigger"), "tombol tab Lainnya harus menjadi sasaran pemulihan fokus sheet");
  assert.ok(crud.includes("const handleRemove"), "FilterChip harus memindahkan fokus sesudah chip dihapus");
  assert.ok(crud.includes("focusFirstVisible('main input[type=\"search\"]')"), "chip terakhir yang dihapus harus memindahkan fokus ke isian cari yang terlihat");
});

check("semua tabel bernama caption untuk pembaca layar (putaran 78)", () => {
  assert.ok(crud.includes('<caption className="sr-only">{caption}</caption>'), "TableCard harus merender caption sr-only");
  assert.ok(crud.includes("caption: string;"), "caption TableCard harus wajib supaya pemanggil baru tidak lupa");
  const callerFiles = [
    ["pages", "Configured.tsx"], ["pages", "Unconfigured.tsx"], ["pages", "Logs.tsx"],
    ["pages", "settings", "OltManagement.tsx"], ["pages", "settings", "OnuTypes.tsx"],
    ["pages", "settings", "SpeedProfile.tsx"], ["pages", "settings", "UserManagement.tsx"],
    ["pages", "settings", "Tr069.tsx"], ["pages", "settings", "VpnTunnels.tsx"],
    ["components", "settings", "splitters", "PresetTab.tsx"],
    ["components", "settings", "splitters", "SplitterTab.tsx"],
    ["components", "settings", "splitters", "ZoneTab.tsx"],
    ["components", "olt", "OltCardsTable.tsx"], ["components", "olt", "OltUplinkTable.tsx"],
    ["components", "olt", "OltDetailTab.tsx"], ["components", "olt", "OltDaftarOnuTab.tsx"],
    ["components", "olt", "OltPonTable.tsx"], ["components", "olt", "OltVlansTab.tsx"],
  ];
  for (const f of callerFiles) {
    const body = src(...f);
    const tables = (body.match(/<TableCard/g) ?? []).length;
    const captions = (body.match(/caption="/g) ?? []).length;
    assert.equal(captions, tables, `${f.join("/")} harus memberi caption ke tiap TableCard`);
  }
  assert.ok(src("components", "settings", "splitters", "SplitterDrawer.tsx").includes("Daftar ONU terpasang pada splitter"), "tabel SplitterDrawer harus bernama");
  assert.ok(src("components", "onu", "detail", "OnuServiceCard.tsx").includes("Daftar layanan ONU"), "tabel layanan ONU harus bernama");
  assert.ok(tr069Card.includes("Daftar aturan ACL FiberHome"), "tabel ACL harus bernama");
  assert.ok(src("components", "olt", "OltNetworkTabs.tsx").includes("Daftar profil VoIP"), "tabel jaringan OLT harus bernama");
});

check("galat auth per isian berfokus dan selesai job terumumkan (putaran 78)", () => {
  const login = src("pages", "Login.tsx");
  assert.ok(login.includes('aria-invalid={error ? true : undefined}'), "Field auth harus menandai aria-invalid saat galat");
  assert.ok(login.includes('focusField("login-username")'), "Login harus memfokuskan isian yang galat");
  assert.ok(login.includes('focusField("login-password")'), "Login harus memfokuskan kata sandi yang galat");
  const setup = src("pages", "Setup.tsx");
  assert.ok(setup.includes('focusField("setup-username")'), "Setup harus memfokuskan isian yang galat");
  assert.ok(setup.includes('focusField("setup-confirm")'), "Setup harus memfokuskan ulangi kata sandi yang galat");
  const auth = src("lib", "auth.tsx");
  assert.ok(auth.includes('document.getElementById("pw-old")?.focus()'), "Ubah kata sandi harus memfokuskan isian yang galat");
  assert.ok(auth.includes('document.getElementById("pw-confirm")?.focus()'), "Ubah kata sandi harus memfokuskan ulangi yang galat");
  assert.ok(modalShell.includes("id?: string;"), "PasswordField harus menerima id tetap untuk pemindahan fokus");
  assert.ok(crud.includes('role={failed ? "alert" : "status"}'), "selesainya job di JobTrace harus terumumkan");
  assert.ok(crud.includes('id={errorId} className="mt-1.5 block text-xs text-down" role="alert"'), "galat Field harus role=alert seperti PasswordField");
});

check("tab Detail OLT dan Graph Data menunjuk tabpanelnya dan fokus pulih sesudah ganti tab terprogram (putaran 79)", () => {
  const pillTabs = src("components", "ui", "PillTabs.tsx");
  assert.ok(pillTabs.includes("export const pillTabId"), "sumber id tab/panel bersama hilang");
  assert.ok(pillTabs.includes("aria-controls={idPrefix ? pillTabId(idPrefix, value, \"panel\") : undefined}"), "tab harus menunjuk panel bersama yang benar-benar dirender (putaran 81)");
  assert.ok(pillTabs.includes("if (!active || active === document.body) activeRef.current?.focus()"), "fokus hilang sesudah ganti tab terprogram harus pulih ke tab aktif");
  assert.ok(oltDetail.includes('role="tabpanel" id={pillTabId("olt-detail", tab, "panel")}'), "isi Detail OLT harus tabpanel");
  assert.ok(graphData.includes('role="tabpanel" id={pillTabId("graph-data", tab, "panel")}'), "isi Graph Data harus tabpanel");
});

check("pager ganda bernama daftarnya dan hitungan footer terumumkan (putaran 79)", () => {
  const pagination = src("components", "ui", "Pagination.tsx");
  assert.ok(pagination.includes("aria-label={`Halaman ${n}${context}`}"), "tombol halaman harus menyebut konteks daftarnya");
  assert.ok(pagination.includes('aria-live="polite"'), "hitungan PageFooter harus terumumkan saat halaman berubah");
  assert.ok(crud.includes('label={`Paginasi kartu ${caption}`}'), "pager kartu mobile harus bernama tabelnya");
  assert.ok(crud.includes("nf.format((safeCardPage - 1) * cardPageSize + 1)"), "hitungan pager kartu harus berformat ribuan");
  assert.ok(tr069.includes('label="Paginasi perangkat GenieACS"') && tr069.includes('label="Paginasi kesalahan"'), "dua pager TR-069 harus bernama beda");
  assert.ok(daftarOnuTab.includes('label="Paginasi Daftar ONU"'), "pager Daftar ONU harus bernama");
  assert.ok(vlansTab.includes('label="Paginasi VLAN"'), "pager VLAN harus bernama");
  assert.ok(graphData.includes('label="Paginasi grafik per ONU"'), "pager Graph Data harus bernama");
});

check("caption tabel jaringan OLT satu per tabel dan Coba lagi-nya busy (putaran 79)", () => {
  assert.equal((networkTabs.match(/<caption/g) ?? []).length, 3, "tiga tabel jaringan harus tepat satu caption tiap tabel");
  assert.ok(networkTabs.indexOf('>Daftar pool IP</caption>') < networkTabs.indexOf('>Daftar ACL remote</caption>'), "caption pool harus di tabel pool");
  assert.ok(networkTabs.indexOf('>Daftar ACL remote</caption>') < networkTabs.indexOf('>Daftar profil VoIP</caption>'), "caption VoIP harus di tabel VoIP, bukan pool");
  assert.equal((networkTabs.match(/retryBusy=\{q\.isFetching\}/g) ?? []).length, 5, "lima Coba lagi tab jaringan harus busy");
  assert.ok(networkTabs.includes("focusFirstInvalid(); return;"), "kirim tidak sah harus memfokuskan isian pertama yang salah");
  assert.ok(networkTabs.includes('focusAddButton("olt-pool-add")') && networkTabs.includes('focusAddButton("olt-acl-add")') && networkTabs.includes('focusAddButton("olt-voip-add")'), "hapus baris jaringan harus memulihkan fokus ke Tambah");
});

check("fokus sesudah hapus baris dan hapus data pulih ke tombol yang tetap ada (putaran 79)", () => {
  assert.ok(tr069.includes('document.querySelector<HTMLElement>("[data-add-profile]")?.focus()'), "hapus profil TR-069 harus memulihkan fokus");
  assert.ok(vpn.includes('document.querySelector<HTMLElement>("[data-add-tunnel]")?.focus()'), "hapus tunnel VPN harus memulihkan fokus");
  assert.ok(vlansTab.includes('document.getElementById("olt-vlan-add")?.focus()'), "hapus VLAN harus memulihkan fokus");
  assert.ok(graphData.includes('document.getElementById(`graph-preview-${kind}`)?.focus()'), "hapus data Graph Data harus memulihkan fokus ke Pratinjau");
  assert.ok(tr069Card.includes('button[data-card-title="Port Forward"]'), "hapus port forward harus memulihkan fokus ke kepala kartu yang selalu aktif (putaran 81)");
  assert.ok(daftarOnuTab.includes("searchRef.current?.focus()"), "Hapus pencarian Daftar ONU harus mengembalikan fokus ke isian cari");
  assert.ok(vlansTab.includes("searchRef.current?.focus()"), "Hapus pencarian VLAN harus mengembalikan fokus ke isian cari");
});

check("galat form Settings dan TR-069 menempel ke isiannya dan memfokuskan yang salah (putaran 79)", () => {
  assert.ok(tr069.includes('setFocus("username")'), "pasangan kredensial kosong harus memfokuskan nama pengguna");
  assert.ok(tr069.includes('document.getElementById("tr069-acs-password")?.focus()'), "pasangan kredensial kosong harus memfokuskan kata sandi");
  assert.ok(vpn.includes('setError("password", { message: "Kata sandi minimal 6 karakter" })'), "kata sandi VPN pendek harus galat isian");
  assert.ok(vpn.includes('setError("routes"'), "rute VPN bukan CIDR harus galat isian");
  assert.ok(vpn.includes('setFocus("routes")'), "rute tidak sah harus memfokuskan isian rute");
  assert.ok(graphData.includes('error={dateError || undefined}'), "galat rentang tanggal harus menempel ke isian Sampai tanggal");
  assert.ok(tr069Card.includes("function ERow({ label, error, children }"), "ERow TR-069 harus menerima galat per isian");
  assert.ok(tr069Card.includes('error={fieldErrors.external_port}'), "galat port eksternal harus menempel ke isiannya");
  assert.ok(tr069Card.includes('error={startError}') && tr069Card.includes('error={endError}'), "galat IP ACL harus menempel ke isiannya");
});

check("form ACL FiberHome mengelola fokus buka, tutup, dan konfirmasi sebaris (putaran 79)", () => {
  assert.ok(tr069Card.includes("data-fh-rule-form"), "form aturan ACL harus bisa difokuskan isiannya");
  assert.ok(tr069Card.includes("focusFormFirst()"), "buka form aturan harus memfokuskan isian pertama");
  assert.ok(tr069Card.includes("onClick={closeEditing}"), "Batal form aturan harus mengembalikan fokus ke pemicunya");
  assert.ok(tr069Card.includes('aria-label={`Batal hapus aturan ${r.index}`}'), "konfirmasi hapus sebaris harus ada");
  assert.ok(tr069Card.includes("autoFocus aria-label={`Batal hapus aturan"), "konfirmasi hapus harus memfokuskan Batal yang aman");
  assert.ok(tr069Card.includes('role="status">Ada perubahan belum diterapkan'), "ApplyBar harus mengumumkan perubahan belum diterapkan");
});

check("waktu persis Monitoring, strip kesehatan, dan inform TR-069 terlihat (putaran 79)", () => {
  const monitoring = src("components", "olt", "OltMonitoringTab.tsx");
  assert.ok(monitoring.includes("value={healthLatest ? fmtDateTime(healthLatest) : \"—\"}"), "Sinkron metrik harus waktu persis terlihat");
  assert.ok(monitoring.includes('role="alert">{refresh.error.message}'), "galat Perbarui metrik harus terumumkan");
  const health = src("components", "olt", "OltHealthStrip.tsx");
  assert.ok(health.includes("terakhir terbaca ${fmtDateTime(d.health_cli_at ?? null)}"), "metrik CLI lama harus menyebut waktu persisnya");
  assert.ok(tr069Card.includes("fmtDateTime(dev.last_inform)"), "inform terakhir panel TR-069 harus waktu persis terlihat");
  assert.ok(pon.includes("nf.format(p.online_count)"), "hitungan PON harus berformat ribuan");
});

check("salin, sinkron VPN, dan popover log jujur dan terumumkan (putaran 79)", () => {
  assert.ok(vpn.includes("Sinkronkan status gagal:"), "galat sinkron VPN tidak boleh diam");
  assert.ok(vpn.includes("isFetching: list.isFetching"), "tabel VPN harus meneruskan isFetching ke TableCard");
  assert.ok(vpn.includes('role="status">{copied ? "Skrip tersalin" : ""}'), "salin skrip berhasil harus terumumkan");
  assert.ok(vpn.includes("blocked={!script.data}"), "Salin skrip belum termuat harus pola blocked berpenjelasan");
  assert.ok(vpn.includes('aria-label="Coba lagi memuat skrip"'), "skrip gagal harus bisa dicoba lagi");
  assert.ok(shared.includes('aria-label="Coba lagi memuat log aksi terakhir"'), "popover log gagal harus bisa dicoba lagi");
  assert.ok(shared.includes("Log ${logDesc(l.action)} ${fmtDateTime(l.created_at)}"), "tautan log harus bernama aksi dan waktunya");
  assert.ok(shared.includes("min-h-11 lg:min-h-10"), "kontrol popover log harus 40px desktop");
  assert.ok(diagnostics.includes('role="status">{copied ? "Output tersalin" : ""}'), "salin output diagnostik harus terumumkan");
  assert.ok(opticalCard.includes("retryBusy={trafficHistory.isFetching}"), "Coba lagi grafik trafik harus busy");
  assert.ok(opticalCard.includes("busy={signal.isFetching}"), "StaleBanner grafik sinyal harus busy");
  assert.ok(tr069.includes("busy={status.isFetching}"), "StaleBanner status ACS harus busy");
});

check("region akordeon bernama kepalanya dan nilai persis grafik terlihat (putaran 79)", () => {
  assert.ok(tr069Card.includes('role="region" aria-labelledby={headId}'), "panel akordeon TR-069 harus region bernama");
  assert.ok(onuHeader.includes('role="region" aria-labelledby={headId}'), "panel Perangkat harus region bernama");
  assert.ok(daftarOnuTab.includes('role="region" aria-labelledby={headId}'), "panel kartu Daftar ONU harus region bernama");
  assert.ok(graphData.includes("maks {fmtValue(Math.max(...vals))}"), "legenda Graph Data harus menyebut maks tiap seri");
  assert.ok(graphData.includes("nf.format(stat.size_bytes)"), "ukuran persis Graph Data harus terbaca pembaca layar");
  assert.ok(vpn.includes("nf.format(t.bytes_in)"), "byte persis trafik VPN harus terbaca pembaca layar");
  assert.ok(tr069.includes("Tidak terpasang"), "kartu perangkat mobile harus menyebut tidak terpasang seperti desktop");
});

check("fokus pemulihan memakai elemen terlihat dan pager rute genap bernama daftarnya (putaran 80)", () => {
  assert.ok(crud.includes("export function focusFirstVisible(selector: string)"), "crud harus menyediakan fokus ke elemen terlihat pertama");
  assert.ok(crud.includes("el.offsetParent !== null"), "fokus pemulihan harus melewati salinan display:none");
  assert.ok(configured.includes('label="Paginasi daftar ONU terkonfigurasi"'), "pager Configured harus bernama daftarnya");
  assert.ok(logs.includes('label="Paginasi daftar log"'), "pager Logs harus bernama daftarnya");
  assert.ok(oltMgmt.includes('label="Paginasi daftar OLT"'), "pager OLT harus bernama daftarnya");
  assert.ok(users.includes('label="Paginasi daftar pengguna"'), "pager pengguna harus bernama daftarnya");
  assert.ok(onuTypes.includes('label="Paginasi daftar tipe ONU"'), "pager tipe ONU harus bernama daftarnya");
  assert.ok(speed.includes("label={`Paginasi daftar profil ${direction === \"download\" ? \"unduh\" : \"unggah\"}`}"), "pager Speed Profile harus mengikuti arah tab");
  assert.ok(splitterTab.includes('label="Paginasi daftar splitter"'), "pager splitter harus bernama daftarnya");
  assert.ok(zoneTab.includes('label="Paginasi daftar zona"'), "pager zona harus bernama daftarnya");
  assert.ok(presetTab.includes('label="Paginasi daftar preset"'), "pager preset harus bernama daftarnya");
});

check("hapus baris dan reset filter rute genap memulihkan fokus (putaran 80)", () => {
  assert.ok(users.includes('focusFirstVisible("[data-add-user]")'), "hapus pengguna harus memfokuskan Tambah pengguna");
  assert.ok(onuTypes.includes('focusFirstVisible("[data-add-onu-type]")'), "hapus tipe ONU harus memfokuskan Tambah tipe");
  assert.ok(speed.includes('focusFirstVisible("[data-add-speed-profile]")'), "hapus profil harus memfokuskan Tambah profil");
  assert.ok(oltMgmt.includes('focusFirstVisible("[data-add-olt]")'), "hapus OLT harus memfokuskan Tambah OLT");
  assert.ok(splittersPage.includes('focusFirstVisible("[data-add-splitter]")'), "hapus splitter harus memfokuskan Tambah splitter");
  assert.ok(splittersPage.includes('focusFirstVisible("[data-add-zone]")'), "hapus zona harus memfokuskan Tambah zona");
  assert.ok(splittersPage.includes('focusFirstVisible("[data-add-preset]")'), "hapus preset harus memfokuskan Tambah preset");
  assert.ok(configured.includes("requestAnimationFrame(() => focusFirstVisible('main input[type=\"search\"]'))"), "reset filter Configured harus memfokuskan isian cari");
  assert.ok(unconfigured.includes("const doReset"), "reset Unconfigured harus satu jalur fokus");
  assert.ok(logs.includes("requestAnimationFrame(() => focusFirstVisible('main input[type=\"search\"]'))"), "reset filter Logs harus memfokuskan isian cari");
});

check("nota kegagalan rute genap adalah alert dan status terumumkan (putaran 80)", () => {
  assert.ok(unconfigured.includes('role={note.warn ? "alert" : "status"}'), "nota pindai gagal Unconfigured harus alert");
  assert.ok(configured.includes('role={(note?.warn || downloadError) ? "alert" : "status"}'), "nota gagal Configured harus alert");
  assert.ok(crud.includes('role="status">Memuat pilihan…</p>'), "keadaan memuat pilihan filter harus status");
  assert.ok(crud.includes('role="alert">{error}</p>'), "galat simpan kartu pengaturan harus alert");
  assert.ok(configured.includes('role="status">{nf.format(picked.length)} dipilih</span>'), "hitungan pilihan massal harus terumumkan");
  assert.ok(oltMgmt.includes('role="alert">Cek koneksi gagal:'), "galat cek koneksi OLT harus alert");
  assert.ok(oltMgmt.includes('role={test.data.success ? "status" : "alert"}'), "hasil cek koneksi drawer harus terumumkan menurut hasil");
  assert.ok(speed.includes('role="status">Memuat daftar VLAN…</span>'), "daftar VLAN yang memuat harus status");
});

check("status dan angka Dashboard terbaca tanpa warna dan tanpa animasi (putaran 80)", () => {
  assert.ok(dashboard.includes('<span className="sr-only">{l.success ? "Berhasil: " : "Gagal: "}</span>'), "hasil aktivitas harus terbaca teks, bukan warna titik saja");
  assert.ok(dashboard.includes('<span aria-hidden>{nf.format(display)}</span>'), "angka animasi KPI harus tersembunyi dari pembaca layar");
  assert.ok(dashboard.includes('<span className="sr-only">{nf.format(value)}</span>'), "nilai akhir KPI harus terbaca persis");
  assert.ok(dashboard.includes("Sinyal ${b.label} (${b.range})"), "tautan bucket sinyal harus menyebut rentangnya");
  assert.ok(dashboard.includes("retryBusy={q.isFetching}"), "Coba lagi Dashboard harus busy");
  assert.ok(dashboard.includes("busy={q.isFetching}"), "StaleBanner Dashboard harus busy");
});

check("tab Speed Profile dan Splitters terhubung ke panelnya (putaran 80)", () => {
  assert.ok(speed.includes('idPrefix="speed-profile"'), "tab arah Speed Profile harus ber-id");
  assert.ok(speed.includes('pillTabId("speed-profile", direction, "panel")'), "panel Speed Profile harus terhubung ke tab");
  assert.ok(splittersPage.includes('idPrefix="splitters"'), "tab Splitters harus ber-id");
  assert.ok(splittersPage.includes('pillTabId("splitters", tab, "panel")'), "panel Splitters harus terhubung ke tab");
});

check("Authorize mengumumkan preset, GPS, dan job berjalan (putaran 80)", () => {
  assert.ok(authorize.includes('setPresetNote({ text: `Preset "${p.name}" diterapkan ke formulir.`, warn: false })'), "penerapan preset harus terumumkan");
  assert.ok(authorize.includes('setGpsNote({ text: "Koordinat terisi dari GPS perangkat ini.", warn: false })'), "keberhasilan GPS harus terumumkan");
  assert.ok(authorize.includes("berjalan di OLT. Halaman berpindah ke Detail ONU"), "job otorisasi berjalan harus dinyatakan");
  assert.ok(authorize.includes('<FieldGroup label="Mode ONU" required'), "Mode ONU harus memakai FieldGroup bersama");
  assert.ok(!authorize.includes('role="radiogroup"'), "Mode ONU tidak boleh radiogroup bersarang di fieldset");
});

check("pencarian cepat adalah combobox listbox yang sah (putaran 80)", () => {
  assert.ok(layout.includes('role="listbox" aria-label="Hasil pencarian"'), "hasil pencarian cepat harus listbox bernama");
  assert.ok(layout.includes('role="group" aria-labelledby="quick-search-onu-judul"'), "grup ONU pencarian harus bernama judulnya");
  assert.ok(layout.includes('role="group" aria-labelledby="quick-search-olt-judul"'), "grup OLT pencarian harus bernama judulnya");
  assert.ok(layout.includes('aria-live="polite"'), "jumlah hasil pencarian harus terumumkan");
  assert.ok(layout.includes('onClick={() => { setQ(""); inputRef.current?.focus(); }}'), "Bersihkan pencarian harus mengembalikan fokus ke isian");
  assert.ok(!layout.includes('id="quick-search-results" role="listbox"'), "wadah gulir pencarian tidak boleh listbox");
});

check("auth mengumumkan kecocokan positif dan memfokuskan isian sesudah ditolak (putaran 80)", () => {
  const login = src("pages", "Login.tsx");
  const setup = src("pages", "Setup.tsx");
  const auth = src("lib", "auth.tsx");
  assert.ok(login.includes('focusField("login-password")'), "login ditolak harus memfokuskan kata sandi");
  assert.ok(setup.includes('hint={match ? "Kata sandi sama."'), "Setup harus menyatakan kecocokan positif");
  assert.ok(!setup.includes("mismatch ?"), "Setup tidak boleh menggalatkan ketidakcocokan saat mengetik");
  assert.ok(auth.includes('document.getElementById("pw-old")?.focus()'), "ganti kata sandi ditolak harus memfokuskan kata sandi saat ini");
  assert.ok(auth.includes("busy={q.isFetching}"), "StaleBanner penyegaran sesi harus busy");
});

check("data kosong rute genap dinyatakan eksplisit di kartu mobile (putaran 80)", () => {
  assert.ok(onuTypes.includes('" · tanpa CATV"'), "kartu tipe ONU harus menyatakan tanpa CATV");
  assert.ok(splitterTab.includes('s.zone_name ?? "tanpa zona"'), "kartu splitter harus menyatakan tanpa zona");
  assert.ok(speed.includes("{orDash(p.vlan_id)}"), "sel VLAN kosong harus strip redup bersama");
  assert.ok(presetTab.includes("if (!name) return orDash(null);"), "profil preset kosong harus strip redup bersama");
  assert.ok(configured.includes('"Belum ada ONU terkonfigurasi."'), "daftar Configured kosong tanpa filter harus jujur");
  assert.ok(users.includes('title={`Kata sandi sementara ${temp.username}`}'), "dialog kata sandi sementara harus menyebut penggunanya");
  assert.ok(users.includes('"Kata sandi tersalin"'), "salin kata sandi sementara harus terumumkan");
  assert.ok(oltMgmt.includes("nf.format(connected)"), "ringkasan OLT harus berformat ribuan");
  assert.ok(oltMgmt.includes("const focusFirstInvalid"), "drawer OLT harus memfokuskan isian galat manual");
});

check("caption tabel port Detail ONU satu per tabel dan benar pemiliknya (putaran 81)", () => {
  assert.equal((hardwareCard.match(/<caption/g) ?? []).length, 2, "dua tabel port harus tepat satu caption tiap tabel");
  assert.ok(hardwareCard.indexOf(">Daftar port LAN</caption>") < hardwareCard.indexOf(">Daftar SSID wireless</caption>"), "caption LAN harus di tabel LAN, SSID di tabel WiFi");
});

check("status job gagal dibaca tidak mengunci sibuk selamanya di tab OLT dan panel TR-069 (putaran 81)", () => {
  assert.ok(interfacesTab.includes("!job.isError && !(job.data && DONE.has(job.data.status))"), "drawer uplink harus lepas sibuk saat status job gagal dibaca");
  const monitoringTab = src("components", "olt", "OltMonitoringTab.tsx");
  assert.ok(monitoringTab.includes("!job.isError && !(job.data && DONE.has(job.data.status))"), "Perbarui metrik harus hidup lagi saat status job gagal dibaca");
  assert.equal((vlansTab.match(/!job\.isError/g) ?? []).length, 2, "dua drawer VLAN harus lepas sibuk saat status job gagal dibaca");
  assert.ok(vlansTab.includes("!delJobData.isError") && vlansTab.includes("!pushJob.isError"), "job hapus dan push VLAN harus lepas sibuk saat statusnya gagal dibaca");
  assert.ok(tr069Card.includes("jobId !== null && !job.isError && !jobDone"), "panel TR-069 harus lepas sibuk saat status job gagal dibaca");
});

check("akordeon TR-069 tertutup inert dan fokus pulih sesudah Terapkan atau Batal (putaran 81)", () => {
  assert.ok(tr069Card.includes("el.inert = !open"), "panel akordeon tertutup harus inert supaya isinya tidak bisa difokus");
  assert.ok(tr069Card.includes('closest("[data-tr069-card]")'), "ApplyBar harus mencatat kepala kartu pemiliknya");
  assert.ok(tr069Card.includes("if (document.activeElement === document.body) headRef.current?.focus()"), "fokus hilang sesudah bilah lepas harus pulih ke kepala kartu");
  assert.ok(tr069Card.includes('button[data-card-title="Port Forward"]'), "hapus port forward harus memfokuskan kepala kartu, bukan tombol Tambah yang mati");
});

check("grafik Graph Data bernama pemiliknya dan pager memulihkan fokus (putaran 81)", () => {
  assert.ok(graphData.includes("label={`Grafik trafik OLT ${d.name}`}"), "grafik agregat trafik harus bernama OLT-nya");
  assert.ok(graphData.includes("label={`Grafik sinyal OLT ${d.name}`}"), "grafik agregat sinyal harus bernama OLT-nya");
  assert.ok(graphData.includes("label={`Grafik trafik ${onuDisplayName(o)}`}"), "grafik per ONU harus bernama ONU-nya");
  const chartHover = src("components", "chartHover.tsx");
  assert.ok(chartHover.includes('e.key === "Home"') && chartHover.includes('e.key === "End"'), "grafik harus bisa melompat ke sampel ujung dengan Home dan End");
  const pagination = src("components", "ui", "Pagination.tsx");
  assert.ok(pagination.includes("'[aria-current=\"page\"]'"), "pager harus memulihkan fokus ke halaman aktif bila tombol terfokus lepas atau mati");
  assert.ok(uplinkTable.includes("break-words text-muted\">{`VLAN bertag"), "daftar VLAN bertag uplink harus patah di tepi sel");
});

console.log(`\n${passed} pemeriksaan lulus`);
