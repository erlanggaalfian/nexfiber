import { ArrowLeft, Compass, Globe, GlobeX, LinkBreak, Plug, Power, Prohibit, Question, Warning } from "@phosphor-icons/react";
import type { Icon } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { Link, useNavigate } from "react-router";
import { Card } from "./ui/Card";
import { IconTile } from "./ui/KpiCard";
import { Button, buttonClass } from "./ui/button";

/** Satu-satunya peta status -> ikon/warna/label untuk seluruh aplikasi (AGENTS "DRY").
 *  Kunci = nilai enum backend: onus.status (online/offline/los/dying_gasp/power_off/
 *  unknown), onus.admin_state "disabled", dan olts.status (online/offline/unreachable).
 *  Warna BUKAN satu-satunya pembeda: bentuk ikon berbeda per status DAN label teks
 *  tampil di samping ikon secara default (withLabel=true) — title/sr-only hanya
 *  pelengkap, bukan satu-satunya pembawa label. Pasangan yang dulu duplikat ikon
 *  kini dibedakan: offline GlobeX vs unreachable Warning, dying_gasp Plug vs
 *  power_off Power (Power dari paket @phosphor-icons/react yang sama, bukan
 *  dependensi baru; ikon lain di peta ini sudah dipakai proyek). */
const ONU_STATUS: Record<string, [label: string, icon: Icon, color: string]> = {
  online: ["Online", Globe, "text-up"],
  offline: ["Offline", GlobeX, "text-offline"],
  los: ["LOS · fiber cable cut", LinkBreak, "text-down"],
  dying_gasp: ["Dying Gasp · customer power out", Plug, "text-down"],
  power_off: ["Power Off", Power, "text-down"],
  disabled: ["Disabled by operator", Prohibit, "text-idle"],
  unknown: ["Unknown", Question, "text-idle"],
  unreachable: ["Unreachable", Warning, "text-down"],
};

/** Kunci status tampilan satu ONU: admin_state disabled selalu menang
 *  atas status device, supaya ONU yang dinonaktifkan admin terbaca
 *  Nonaktif di semua permukaan (Configured, Detail ONU, tab OLT,
 *  Graph Data, Dashboard), bukan berlabel status device di sebagian
 *  tempat. Satu-satunya sumber aturan ini. */
export function onuStatusKey(o: { status: string; admin_state?: string | null }): string {
  /* Dinilai hasil trim tanpa peka huruf (putaran 662): admin_state
     " Disabled " lama lolos sehingga ONU nonaktif terbaca status
     device, dan status mentah diteruskan ke badge/RxBox. */
  return o.admin_state?.trim().toLowerCase() === "disabled" ? "disabled" : o.status.trim().toLowerCase();
}

/** Warna teks kanonik satu status (satu-satunya sumber; dipakai StatusBadge
 *  di sini dan kapsul `ui/StatusBadge`, supaya tint latar kapsul selalu
 *  mengikuti peta ONU_STATUS ini, bukan salinan kedua). */
export function statusTone(status: string): string {
  return ONU_STATUS[status.trim().toLowerCase()]?.[2] ?? "text-idle";
}

/** Label teks kanonik satu status (Quick Search): dari peta yang sama
 *  dengan badge, bukan salinan label kedua. Nilai dinilai hasil
 *  trim tanpa peka huruf (putaran 661): status bertepi spasi atau
 *  berhuruf besar lama mengaku Unknown/idle melewati petanya. */
export function statusLabel(status: string): string {
  return ONU_STATUS[status.trim().toLowerCase()]?.[0] ?? "Unknown";
}

/** Hitungan berkunci status/sinyal/jenis dari API (onu_by_status,
 *  onu_by_signal, attention_by_kind) dinilai hasil trim tanpa peka
 *  huruf dan varian kunci yang sama dijumlahkan (putaran 666):
 *  kunci warisan " LOS " atau "Online" lama tidak terhitung di KPI,
 *  strip kesehatan OLT, dan rincian status, padahal totalnya ikut
 *  terhitung sehingga angka tidak online dan segmennya bertabrakan.
 *  Kunci kosong berarti status tidak terbaca, jadi masuk unknown
 *  seperti statusLabel; kunci asing dipertahankan hasil trim tanpa
 *  peka huruf supaya total tetap jujur. Satu-satunya sumber aturan
 *  ini untuk semua pembaca hitungan berkunci. */
export function normalizedCounts(r: Record<string, number> | null | undefined): Record<string, number> {
  const out: Record<string, number> = {};
  for (const [k, v] of Object.entries(r ?? {})) {
    const key = k.trim().toLowerCase() || "unknown";
    out[key] = (out[key] ?? 0) + v;
  }
  return out;
}

/** Jenis master dari API (tipe VLAN, arah speed profile, jenis pool
 *  IP) dinilai hasil trim tanpa peka huruf (putaran 667): nilai
 *  warisan " Management " atau "DOWNLOAD" lama lolos dari saringan
 *  jenisnya, sehingga VLAN manajemen ditawarkan sebagai VLAN WAN
 *  yang bisa dipakai, profil download hilang dari pilihan arahnya,
 *  dan pool IP tidak muncul di modalnya. Nilai kosong atau asing
 *  menjawab false untuk semua jenis yang dikenal, jadi tidak pernah
 *  mengaku manajemen/download/wan tanpa bukti. Satu-satunya sumber
 *  aturan ini untuk semua saringan jenis master. */
export function kindIs(value: string | null | undefined, kind: string): boolean {
  return (value ?? "").trim().toLowerCase() === kind.trim().toLowerCase();
}

/** Peran pengguna dari API dinilai hasil trim tanpa peka huruf
 *  (putaran 668): peran warisan " Superadmin " lama kehilangan
 *  semua gerbang superadmin dan menu pengaturannya, sedangkan
 *  " User " lama lolos sebagai manager karena gerbangnya
 *  berbentuk role !== "user", dan peran kosong atau asing pun
 *  mengaku manager. Manager hanya admin dan superadmin yang
 *  terbukti; nilai lain bukan manager. Satu-satunya sumber
 *  aturan ini untuk gerbang peran, menu, dan label baris
 *  pengguna. Nilai formulir lokal tetap enum persis. */
export function roleIs(role: string | null | undefined, expected: string): boolean {
  return kindIs(role, expected);
}

export function isManagerRole(role: string | null | undefined): boolean {
  return roleIs(role, "admin") || roleIs(role, "superadmin");
}

/** Status OLT dari API dinilai hasil trim tanpa peka huruf
 *  (putaran 669): status warisan " Online " lama terbaca tidak
 *  online di KPI dan daftar perhatian Dashboard, hitungan
 *  terhubung dan suhu OLT Management, pilihan OLT awal dan
 *  banner Graph Data, serta strip kesehatan dan tab Detail
 *  OLT, padahal lencana statusnya sendiri sudah menilai
 *  ter-trim sejak putaran 661 sehingga permukaan yang sama
 *  bertabrakan; " Unreachable " juga jatuh ke chip Offline.
 *  Nilai kosong atau asing menjawab false untuk semua status
 *  yang dikenal, jadi tidak pernah mengaku online tanpa
 *  bukti. Satu-satunya sumber aturan ini untuk penilaian
 *  status OLT. */
export function oltStatusIs(status: string | null | undefined, expected: string): boolean {
  return kindIs(status, expected);
}

/** Status ONU dan admin_state dari API dinilai hasil trim tanpa
 *  peka huruf (putaran 670): nilai warisan " Online " atau
 *  " Disabled " lama terbaca tidak online atau tidak nonaktif
 *  di gerbang Detail ONU, sebab putus Configured dan tab Daftar
 *  ONU, hitungan dan legenda grafik optik, serta klaim traffic
 *  Graph Data, padahal lencana statusnya sudah menilai ter-trim
 *  sejak putaran 661/662 sehingga permukaan yang sama
 *  bertabrakan. Nilai kosong atau asing menjawab false untuk
 *  semua status yang dikenal, jadi tidak pernah mengaku online
 *  atau nonaktif tanpa bukti. Satu-satunya sumber aturan ini
 *  untuk penilaian status ONU; admin_state memakai kindIs. */
export function onuStatusIs(status: string | null | undefined, expected: string): boolean {
  return kindIs(status, expected);
}

/** Keadaan port PON dari API (oper_state up/down dan admin_state
 *  enabled/disabled) dinilai hasil trim tanpa peka huruf
 *  (putaran 673): nilai warisan " Down " lama lolos sebagai
 *  tujuan Move ONU dan tidak terhitung port down di strip
 *  kesehatan, " Up " mengaku status belum diketahui di tabel
 *  PON, dan " Disabled " membuat tombol admin mengaku Disable
 *  lalu konfirmasinya mengirim disable ke port yang sudah
 *  nonaktif, padahal admin_state ONU sudah dinilai ter-trim
 *  sejak putaran 670. Nilai kosong atau asing menjawab false
 *  untuk semua keadaan yang dikenal, jadi tidak pernah mengaku
 *  up, down, enabled, atau disabled tanpa bukti. Satu-satunya
 *  sumber aturan ini untuk penilaian keadaan port PON. */
export function ponStateIs(state: string | null | undefined, expected: string): boolean {
  return kindIs(state, expected);
}

/** Keadaan push VLAN ke OLT dari API (push_state
 *  active/pending/failed) dinilai hasil trim tanpa peka huruf
 *  (putaran 674): nilai warisan " Pending " lama tidak terbaca
 *  pending, lalu cadangan VLAN nonaktif di tab VLAN
 *  mengklaimnya push gagal, menampilkan pill Push failed dan
 *  tombol Resend selagi push masih berjalan, serta memblokir
 *  port dengan sebab yang salah; " Failed " pada baris aktif
 *  juga lolos tanpa pill gagal. Nilai kosong atau asing
 *  menjawab false untuk semua keadaan yang dikenal, jadi
 *  tidak pernah mengaku pending atau failed tanpa bukti.
 *  Satu-satunya sumber aturan ini untuk penilaian push_state. */
export function pushStateIs(state: string | null | undefined, expected: string): boolean {
  return kindIs(state, expected);
}

/** Jenis splitter dari API (odc/odp) dinilai hasil trim tanpa
 *  peka huruf (putaran 676): nilai warisan " ODC " lama tidak
 *  ditawarkan sebagai induk di drawer splitter, induk terpilih
 *  yang sama dituduh bukan ODC, label induk lama ikut mengaku
 *  bukan ODC, dan penjaga ODC ber-turunan yang turun menjadi
 *  ODP tidak menahan simpan, padahal kolom Type-nya sendiri
 *  menampilkan ODC. Nilai kosong atau asing menjawab false
 *  untuk odc dan odp, jadi tidak pernah mengaku ODC tanpa
 *  bukti. Satu-satunya sumber aturan ini untuk penilaian
 *  jenis splitter; nilai formulir lokal tetap enum persis. */
export function splitterTypeIs(type: string | null | undefined, expected: string): boolean {
  return kindIs(type, expected);
}

/** Label jenis splitter dari peta yang sama: odc/odp tampil
 *  ODC/ODP hasil trim tanpa peka huruf, nilai asing tampil
 *  ter-trim apa adanya, dan kosong dinyatakan Unknown, bukan
 *  sel atau segmen kosong polos (putaran 676). */
export function splitterTypeLabel(type: string | null | undefined): string {
  const clean = (type ?? "").trim();
  if (!clean) return "Unknown";
  return splitterTypeIs(clean, "odc") ? "ODC"
    : splitterTypeIs(clean, "odp") ? "ODP"
    : clean;
}

/** Kata sifat keadaan OLT tidak terhubung untuk kalimat banner dan
 *  alasan terhalang: offline dan unreachable adalah dua status enum
 *  olts.status yang dibedakan lencana statusnya sendiri, jadi OLT
 *  offline tidak boleh disebut unreachable (kelas cacat label
 *  Dashboard putaran 264). Nilai di luar keduanya menjawab netral
 *  "not connected", bukan menebak salah satu. Dinilai hasil trim
 *  tanpa peka huruf (putaran 661). */
export function oltDownAdjective(status: string): string {
  const clean = status.trim().toLowerCase();
  return clean === "offline" ? "offline"
    : clean === "unreachable" ? "unreachable"
    : "not connected";
}

/** Nada tampil `last_error` OLT menurut statusnya (putaran 319):
 *  backend menulis last_error bersama status unreachable, tetapi
 *  test_connection parsial (satu protokol hidup, satu gagal)
 *  menjawab status online dengan last_error terisi — OLT-nya
 *  terjangkau dan terdegradasi, bukan down. Nada down untuk
 *  keadaan itu mengaku OLT mati padahal KPI dan lencana status
 *  di halaman yang sama menyebutnya online. Satu pemetaan di
 *  sini untuk strip kesehatan, tab Monitoring, dan tab Detail
 *  OLT supaya ketiganya tidak menilai galat yang sama berbeda. */
export function oltLastErrorTone(status: string): "down" | "warn" {
  return status.trim().toLowerCase() === "online" ? "warn" : "down";
}

/** Kelas aksen tepi kiri kartu mobile per nada status (desain ulang kartu
 *  2026-12-01): garis 3px berwarna status supaya daftar bisa dipindai
 *  sekilas tanpa membaca badge. Satu pemetaan di sini, dipakai kartu
 *  Configured dan Daftar ONU. */
/** Kelas titik status 6px per nada (Quick Search): satu pemetaan dari
 *  nada kanonik yang sama dengan badge, bukan warna kedua. */
export function statusDot(status: string): string {
  const map: Record<string, string> = {
    "text-up": "bg-up",
    "text-down": "bg-down",
    "text-warn": "bg-warn",
    "text-offline": "bg-offline",
    "text-idle": "bg-idle",
  };
  return map[statusTone(status)] ?? "bg-idle";
}

export function statusAccent(status: string): string {
  const map: Record<string, string> = {
    "text-up": "border-l-up",
    "text-down": "border-l-down",
    "text-warn": "border-l-warn",
    "text-offline": "border-l-offline",
    "text-idle": "border-l-idle",
  };
  return `border-l-[3px] ${map[statusTone(status)] ?? "border-l-idle"}`;
}

/** Label Indonesia untuk kode sebab putus mentah device
 *  (`onus.last_down_reason`). Satu sumber: badge status, meta kartu
 *  Configured, dan sebab putus Detail ONU memakai peta ini, bukan
 *  menampilkan kode mentah seperti "dying_gasp" ke operator. */
const REASON_LABEL: Record<string, string> = {
  los: "Fiber cable cut (LOS)",
  dying_gasp: "Dying Gasp",
  power_off: "Power Off",
  offline: "Not responding",
  unknown: "Unknown",
  position_reused_by_new_serial: "Position reused by a new serial number",
  /* Ditulis backend sesudah reboot/reset ACS terkirim (putaran 95):
     label mengikuti istilah tombolnya (Reboot, Reset pabrik),
     bukan teks mentah "factory reset" dari fallback. */
  reboot: "Device reboot",
  factory_reset: "Factory reset",
};

export function reasonLabel(reason: string | null | undefined): string | null {
  const r = (reason ?? "").trim();
  if (!r) return null;
  return REASON_LABEL[r.toLowerCase()] ?? r.replace(/_/g, " ");
}

/** `reason` = sebab putus TERAKHIR dari device (`last_down_reason`).
 *  Saat ONU online sebab itu history, bukan keadaan kini: label tampil
 *  hanya "Online" dan sebabnya pindah ke tooltip ("putus terakhir:…"),
 *  supaya tidak terbaca "Online (dying_gasp)". Status "unknown" sama:
 *  keadaan kini belum terbaca, jadi sebab terakhir tidak boleh tampil
 *  seolah keadaan kini ("Belum diketahui (Cable fiber putus (LOS))"
 *  terbaca serat sedang putus padahal statusnya belum terbaca); sebabnya
 *  cukup di tooltip. Saat status putus pasti, sebab ikut label hanya
 *  bila menambah informasi di luar label statusnya (status dying_gasp
 *  + sebab dying_gasp tidak didobelkan). */
/** Pecahan label status untuk tampilan kapsul: `short` masuk kapsul,
 *  `detail` (sebab pada label seperti "Dying Gasp · listrik pelanggan
 *  mati" dan sebab putus device) tampil sebagai teks redup di luar
 *  kapsul supaya kapsul radius penuh tidak tumbuh jadi balok dua baris
 *  (putaran 20). `full` adalah teks lengkap untuk tooltip/pembaca
 *  layar. Aturan sebab sama seperti sebelumnya: sebab history (online/
 *  unknown) hanya di tooltip, sebab yang mendobel label tidak diulang. */
export function statusParts(status: string, reason?: string | null): { short: string; detail: string | null; full: string } {
  /* Kunci dinilai hasil trim tanpa peka huruf (putaran 662), sama
     seperti statusLabel/statusTone putaran 661: kapsul badge lama
     mengaku Unknown untuk status bertepi spasi/berhuruf besar
     padahal label dan nadanya di permukaan yang sama benar. */
  const key = status.trim().toLowerCase();
  const [label] = ONU_STATUS[key] ?? ["Unknown", Question, "text-idle"];
  const sebab = reasonLabel(reason);
  const sebabRiwayat = key === "online" || key === "unknown" || !(key in ONU_STATUS);
  const showSebab = sebab !== null && !sebabRiwayat
    && (reason ?? "").trim().toLowerCase() !== key && !label.includes(sebab);
  const [short, ...rest] = label.split(" · ");
  const detailParts = [...rest, ...(showSebab && sebab ? [sebab] : [])];
  const detail = detailParts.length > 0 ? detailParts.join(" · ") : null;
  const visible = detail ? `${short} · ${detail}` : short;
  const full = sebab && sebabRiwayat ? `${label} · last drop: ${sebab}` : visible;
  return { short, detail, full };
}

/** Ikon status saja dari peta ONU_STATUS yang sama (kapsul ui).
 *  Bawaan 20px setoken ikon tile KPI 32px (Dashboard) dan ikon
 *  navigasi ikon-saja: 18px lama satu-satunya ikon wadah 32px
 *  di luar pasangan tile 20px, kapsul berlabel memakai 14px
 *  (putaran 231). */
export function StatusGlyph({ status, size = 20 }: { status: string; size?: number }) {
  const [, Ikon] = ONU_STATUS[status.trim().toLowerCase()] ?? ["Unknown", Question, "text-idle"];
  return <Ikon size={size} aria-hidden className="shrink-0" />;
}

/* StatusBadge teks polos lama dihapus putaran 138: semua permukaan
   status (ONU, OLT, port PON) memakai kapsul ui/StatusBadge di atas
   peta ONU_STATUS, statusTone, statusParts, dan StatusGlyph yang
   sama di berkas ini. Bentuk polos membuat status OLT yang sama
   terbaca dua bahasa antara Dashboard dan OLT Management. */

export type RxBucket = "good" | "fair" | "weak" | "critical";

/** Satu-satunya definisi bacaan Rx sah di frontend: -40 s/d di bawah 0 dBm
 *  (sama dengan core.signal.valid_rx_dbm di backend). Dipakai rxBucket,
 *  grafik Rx histori, Graph Data, dan badge optik; jangan menulis ulang
 *  syarat "negatif saja" di tempat lain, karena nilai artefak di bawah
 *  -40 akan digambar grafik tetapi dianggap tanpa bacaan oleh bucket. */
export function validRxDbm(dbm: number | null | undefined): dbm is number {
  return dbm !== null && dbm !== undefined && Number.isFinite(dbm) && dbm >= -40 && dbm < 0;
}

/** PRD 3.4.2 / DESIGN 3 (c3): one bucket rule everywhere. null = LOS / no reading.
 *  Batasnya WAJIB sama dengan rx_bucket() di backend/app/core/signal.py (filter tabel
 *  Configured + export CSV dihitung di server) — kalau salah satu diubah, ubah keduanya. */
export function rxBucket(dbm: number | null): RxBucket | null {
  if (!validRxDbm(dbm)) return null;
  if (dbm > -8 || dbm <= -28) return "critical";
  if (dbm < -27) return "weak";
  if (dbm < -25) return "fair";
  return "good";
}

/** Label dan warna bucket Indonesia satu sumber: dipakai kapsul Rx,
 *  filter Configured, distribusi Dashboard, signal bar, dan legenda
 *  grafik signal. `color` adalah fill (dot/bar/segmen), `text` adalah
 *  warna teks label/angka bucket yang lolos AA. Fair amber dan Weak
 *  oranye dibedakan sejak putaran 17 supaya batas -27 terbaca; jangan
 *  menulis ulang pasangan warna ini di komponen mana pun. */
/* range dan tick hidup di sini bersama ambangnya: salinan
   rentang di Dashboard lama bisa berbohong bila satu ambang
   berubah tanpa yang lain (putaran 272). */
export const RX_BUCKETS: Record<RxBucket, { label: string; color: string; text: string; range: string; tick: string | null; tickOptional: boolean }> = {
  critical: { label: "Critical", color: "bg-signal-critical", text: "text-down", range: "≤ -28 or > -8", tick: null, tickOptional: false },
  weak: { label: "Weak", color: "bg-signal-weak", text: "text-signal-weak-text", range: "-27 to -28", tick: "-28", tickOptional: false },
  fair: { label: "Fair", color: "bg-signal-fair", text: "text-warn", range: "-25 to -27", tick: "-27", tickOptional: true },
  good: { label: "Good", color: "bg-signal-good", text: "text-up", range: "-8 to -25", tick: "-25", tickOptional: false },
};

/** Signal bar 3 segmen (DESIGN §1): motif level signal di bawah angka Rx.
 *  Bucket tetap dari rxBucket bersama; segmen menyala mengikuti bucket:
 *  Baik 3, Cukup 2, Lemah 1, Kritis 1 merah. Tanpa bacaan = semua redup. */
export function SignalSegments({ value }: { value: number | null }) {
  const b = rxBucket(value);
  const lit = b === "good" ? 3 : b === "fair" ? 2 : b ? 1 : 0;
  const tone = b ? RX_BUCKETS[b].color : "bg-signal-critical";
  return (
    <span className="mt-2 flex gap-1" aria-hidden>
      {[0, 1, 2].map((i) => (
        <span key={i}
          className={`h-[5px] flex-1 rounded-full ${i < lit ? tone : "bg-[color-mix(in_srgb,var(--text-muted)_22%,transparent)]"}`} />
      ))}
    </span>
  );
}

/** SATU bar bersama (DRY): dipakai UsageBar (crud.tsx) dan OltSyncProgress.
 *  `pct` = persen 0–100 (dipotong di sini), `tone` = kelas warna isi, `className`
 *  = lebar track (w-12 untuk UsageBar, w-24 untuk sinkron). Transisi lebar 300ms
 *  yang sama di semua pemakai, dimatikan oleh prefers-reduced-motion. */
export function Bar({ pct, tone = "bg-fiber", className = "w-12" }: { pct: number; tone?: string; className?: string }) {
  /* Persen tak hingga bukan bacaan (putaran 397): Math.min/max
     lama meneruskan NaN menjadi width "NaN%" yang tidak sah dan
     Infinity menjadi bar penuh, padahal teks persen di sebelahnya
     (PctValue) sudah jujur strip. Lebar 0 dengan tone netral
     loadTone tidak mengklaim beban apa pun. */
  const clamped = Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : 0;
  return (
    // Track color-mix muted, bukan bg-sunken: di tema gelap sunken
    // (#1e1e1e) nyaris sama dengan permukaan kartu (#141414) sehingga
    // jalur bar hilang dan isian kecil terbaca melayang.
    <span className={`flex h-[7px] overflow-hidden rounded-full ${className} bg-[color-mix(in_srgb,var(--text-muted)_24%,transparent)]`} aria-hidden>
      <span className={`h-full transition-[width] duration-[var(--motion-entrance)] ease-out motion-reduce:transition-none ${tone}`} style={{ width: `${clamped}%` }} />
    </span>
  );
}

/* Header Panel = header sub-panel (uppercase text-xs muted), sengaja BERBEDA dari
 *  header section halaman (Block/Section di OnuDetail, base bold fiber) — dua level
 *  itu punya pekerjaan berbeda, jadi tidak disatukan. Judul kartu tetap uppercase
 *  mikro (DESIGN §8 menang; perubahan judul section text-fiber → text-lg ink
 *  Tahap 2 hanya menyentuh Section di OnuDetail, bukan Panel ini (lihat
 *  laporan Tahap 2). Panel punya padding default p-4 di mobile, p-6 di
 *  sm ke atas (24px, Tahap 2; mobile dipadatkan 2026-12-01);
 *  caller yang memberi className sendiri tetap di-append terakhir. Perhatian
 *  untuk verifikasi visual parent: tidak ada caller Panel yang memberi padding
 *  berbeda, jadi p-6 ini berlaku ke semua Panel termasuk yang di OltDetail yang
 *  isinya sudah px-4 sendiri (Row) — tampilannya perlu dicek, bukan diasumsikan. */
export function Panel({ title, action, children, className = "" }: { title?: ReactNode; action?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <section className={`entrance rounded-card border border-line bg-surface p-5 shadow-card sm:p-6 ${className}`}>
      {title && (
        /* gap-3: jarak judul ke aksi Panel setoken klaster
           judul lain (PageTitle, SectionHead); gap-2 lama
           menempelkan aksi ke judul saat keduanya berdekatan
           di lebar sempit (putaran 220). */
        <header className="flex items-center justify-between gap-3 pb-4">
          <h2 className="text-xs font-medium uppercase tracking-[0.02em] text-muted">{title}</h2>
          {action}
        </header>
      )}
      {children}
    </section>
  );
}

/** DESIGN 11 title row. On mobile the top bar already shows the title, so h1 is visually hidden there.
 *  `meta` (opsional): baris keterangan kecil di bawah judul desktop; di mobile
 *  ia jadi konten kiri yang terlihat (h1 tersembunyi) berdampingan dengan
 *  aksi di kanan — satu baris header ringkas ala aplikasi, bukan tombol
 *  melayang sendirian di atas baris meta terpisah. */
export function PageTitle({ title, icon, meta, actionsClassName = "", children }: { title: string; icon?: ReactNode; meta?: ReactNode; actionsClassName?: string; children?: ReactNode }) {
  // Mobile bertumpuk: meta selebar penuh, aksi di bawahnya. Sebaris
  // membuat meta panjang (host:port VPN) terjepit di samping tombol
  // sampai tertimpa atau patah per huruf.
  return (
    <div className="mb-6 flex min-h-12 flex-wrap items-center justify-between gap-x-4 gap-y-3 max-lg:min-h-0 max-lg:flex-col max-lg:items-stretch">
      <div className="flex min-w-0 flex-1 items-center gap-2.5 max-lg:flex-none">
        {icon && <span className="max-lg:hidden"><IconTile icon={icon} size="sm" /></span>}
        <div className="min-w-0">
          <h1 className="text-xl font-bold text-balance max-lg:sr-only">{title}</h1>
          {/* break-words: token panjang tanpa spasi (host:port di meta VPN)
              meluber menimpa tombol aksi di mobile bila tidak bisa patah. */}
          {meta && <p className="mt-1 text-sm leading-snug break-words text-muted">{meta}</p>}
        </div>
      </div>
      {/* gap-3: klaster aksi judul berjarak 12px seperti bilah alat
          di bawahnya; gap-2 lama menempelkan kapsul hitungan dan
          tombol aksi 4px lebih rapat dari ritme kontrol halaman
          (putaran 138). */}
      {children && <div className={`flex shrink-0 flex-wrap items-center justify-end gap-3 max-lg:justify-start ${actionsClassName}`}>{children}</div>}
    </div>
  );
}

export function Skeleton({ rows = 3, text, tall = false, rowClass, mobileCards = false, mobileCardHeight = 112, mobileCardClass }: {
  rows?: number;
  text: string;
  /** Baris tabel dua baris (identitas + subbaris, pitch 63px:
   *  isi 36px + bantalan sel 26px + garis bawah baris 1px):
   *  bar 59px + celah 4px meniru pitch barisnya, bukan pitch
   *  47px baris satu baris yang membuat kartu menyusut saat
   *  data datang (putaran 156: hitungan lama melupakan garis
   *  bawah 1px sel .tbl sehingga semua pitch meleset 1px). */
  tall?: boolean;
  /** Kelas tinggi bar per tabel bila pitch barisnya bukan 63px:
   *  baris bertombol aksi sm 40px pitch-nya 67px, grid aksi 2x2
   *  Users 111px di bawah 2xl, tautan identitas Configured 71px.
   *  Boolean tall saja meleset 4-48px per baris di tabel itu
   *  (putaran 124, pitch dikoreksi +1px garis baris putaran 156). */
  rowClass?: string;
  /** Daftar berwujud kartu di bawah lg (TableCard berkartu): bar
   *  menjadi setinggi kartu mobile dan rata tepi kolom konten,
   *  bukan baris tabel 42px menjorok 16px di wilayah kartu. */
  mobileCards?: boolean;
  /** Tinggi kartu mobile tabel ini (px, bantalan MobileCard p-5
   *  dan isi kartu aslinya): satu tinggi tetap 112px untuk semua
   *  tabel membuat kartu beraksi (tombol sm 40px, meta bertumpuk)
   *  menyusut ratusan px saat data tiba (putaran 119). Bawaan
   *  112px untuk kartu pendek satu meta tanpa aksi. */
  mobileCardHeight?: number;
  /** Kelas tinggi kartu mobile per rentang lebar bila tinggi kartu
   *  aslinya berubah mengikuti lebar (isi meta membungkus di kolom
   *  sempit): menggantikan tinggi tetap mobileCardHeight di wilayah
   *  kartu, pemanggil menyertakan varian max-lg-nya sendiri
   *  (putaran 543, kartu Unconfigured). */
  mobileCardClass?: string;
}) {
  return (
    <div className={mobileCards ? "p-4 max-lg:p-0" : "p-4"} aria-busy>
      {/* role=status: keadaan memuat terumumkan pembaca layar,
          bukan hanya terbaca bila menjelajah ulang. */}
      {/* text-sm setoken teks status terlihat lain (FilterStateNote,
          nota status Logs): warisan body 14px lama membuat label
          memuat ini satu-satunya teks status yang lebih besar dari
          keluarganya (putaran 222). */}
      <p className="mb-2 text-sm text-muted" role="status">{text}</p>
      {/* Di wilayah kartu, bar tersusun grid yang sama dengan
          daftar aslinya (satu kolom ponsel, dua kolom tablet
          sm sampai lg, celah 16px): bar selebar layar penuh
          lama membuat tablet melompat menyamping saat kartu
          dua kolom menggantikannya (putaran 119). */}
      <div className={mobileCards ? "max-lg:grid max-lg:grid-cols-1 max-lg:gap-4 sm:max-lg:grid-cols-2" : undefined}>
        {Array.from({ length: Math.min(rows, 8) }, (_, i) => (
          /* h-[43px] + celah 4px = pitch 47px baris satu baris asli
             (teks 20px + bantalan 26px + garis 1px, §5/§8) supaya tinggi kartu tidak
             berubah saat data datang. Semua pemakai Skeleton adalah konteks
             tabel/daftar, jadi aman sebagai default global. */
          <div key={i}
               style={mobileCards && !mobileCardClass ? ({ "--skel-card-h": `${mobileCardHeight}px` } as React.CSSProperties) : undefined}
               className={`mb-1 ${rowClass ?? (tall ? "h-[59px]" : "h-[43px]")} rounded-sm bg-sunken ${mobileCards ? `max-lg:mb-0 ${mobileCardClass ?? "max-lg:h-[var(--skel-card-h)]"} max-lg:rounded-xl` : ""}`} />
        ))}
      </div>
    </div>
  );
}

/** Skeleton khusus kartu grafik: bentuknya meniru grafik (blok tinggi + baris
 *  sumbu tipis), bukan bar generik — jadi kartu tidak melompat tinggi/bentuk
 *  saat data datang. Tanpa pulse/shimmer (dilarang DESIGN.md). Pemakaian di
 *  kartu grafik OnuDetail bukan file tahap ini, jadi tidak diganti di sini. */
export function ChartSkeleton({ height = "h-36", legendRows = 1, legendWrapMobile = false }: {
  /** Kelas tinggi area grafik aslinya (h-28 grafik kecil Graph
   *  Data, h-36 kartu Detail ONU, h-44 grafik OLT, h-52 sm:h-64
   *  modal perbesar): satu h-36 tetap untuk semua membuat
   *  grafik OLT dan modal melompat saat data tiba
   *  (putaran 119). */
  height?: string;
  /** Baris legenda grafik aslinya: ChartLegend Detail ONU
   *  bertumpuk per seri (traffic 2, signal 1) (putaran 151). */
  legendRows?: number;
  /** Legenda LineChart Graph Data membungkus dua baris di
   *  ponsel bila band signal ikut (putaran 151). */
  legendWrapMobile?: boolean;
}) {
  return (
    <div aria-busy>
      {/* role=status seperti Skeleton daftar di atasnya:
          aria-busy saja tidak mengumumkan keadaan memuat
          (putaran 324, pola F323-3). */}
      <span className="sr-only" role="status">Loading chart</span>
      {/* Latar sunken penuh + garis kisi: versi /20 nyaris tak terlihat di
          mode gelap (sunken #1e1e1e di atas surface #141414) sehingga
          keadaan memuat terbaca sebagai grafik kosong yang rusak.
          Tanpa bantalan sendiri: wadah pemanggil (kartu grafik,
          inset, modal) sudah berbantalan, dan bantalan ganda lama
          menggeser grafik 16px dari tempat aslinya. */}
      <div className={`flex ${height} flex-col justify-between rounded-md border border-line bg-sunken px-3 py-4`} aria-hidden>
        <div className="border-t border-line" />
        <div className="border-t border-line" />
        <div className="border-t border-line" />
        <div className="border-t border-line" />
      </div>
      {/* Bar sumbu waktu dan legenda setinggi aslinya: label
          sumbu text-[11px] tanpa leading eksplisit mewarisi lh
          badan 20px (bar 15px lama membuat setiap skeleton
          grafik 5px lebih pendek dari grafiknya), legenda
          mt-2 text-xs 16px per baris berjarak gap-1 seperti
          ChartLegend: tanpa keduanya kartu menyusut sekitar
          40px saat grafik asli menggantikan skeleton
          (putaran 151). */}
      {/* Bar sumbu selalu mt-1: sumbu waktu Graph Data kini
          berjarak sama dari svg-nya seperti sumbu dummy
          Detail ONU, jadi prop pembeda dummyAxis tidak
          diperlukan lagi (putaran 181). */}
      <div className="mt-1 h-5 rounded-sm bg-line" aria-hidden />
      <div className="mt-2 flex flex-col gap-1" aria-hidden>
        {Array.from({ length: legendRows }, (_, i) => (
          <div key={i} className="h-4 w-44 max-w-full rounded-sm bg-line" />
        ))}
        {legendWrapMobile && <div className="h-4 w-44 max-w-full rounded-sm bg-line lg:hidden" />}
      </div>
    </div>
  );
}

/** Try Again yang berhasil melepas keadaan galat atau banner basi
 *  dari DOM bersama tombol yang terfokus, jadi fokus jatuh ke body
 *  tepat saat bagiannya pulih (kelas cacat putaran 499-517).
 *  Pemulihan bersama untuk permukaan yang wadahnya diketahui:
 *  sesudah retry selesai, ditunda satu frame, dan hanya bila fokus
 *  sungguh sudah di body, fokus pindah ke kontrol aktif pertama
 *  yang terlihat di dalam wadah itu (atau wadahnya sendiri bila
 *  ber-tabindex, mis. popover kosong). Try Again yang gagal lagi
 *  masih tampil dan dipulihkan Button ke tombolnya sendiri,
 *  sehingga tidak diganggu di sini (putaran 515). Helper tinggal
 *  di berkas ini sejak putaran 518: ErrorState dan StaleBanner di
 *  bawah memakainya langsung, dan crud.tsx yang mengimpor dari
 *  sini tidak bisa menjadi sumbernya tanpa siklus impor; crud
 *  meneruskannya lagi untuk pemakai lama. */
export async function retryRestoringFocus(
  retry: () => Promise<unknown> | unknown,
  container: Element | null,
) {
  await retry();
  requestAnimationFrame(() => {
    if (document.activeElement !== document.body || !container?.isConnected) return;
    const els = Array.from(container.querySelectorAll<HTMLElement>(
      'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled])'));
    const visible = els.find((el) => el.offsetParent !== null);
    if (visible) visible.focus();
    else if (container instanceof HTMLElement && container.hasAttribute("tabindex")) container.focus();
  });
}

/** Keadaan gagal satu bentuk dengan EmptyState: ikon peringatan, pesan,
 *  sebab opsional, lalu satu aksi, rata tengah dengan ruang napas lega.
 *  Bentuk lama (teks merah rata kiri sebaris tombol) membuat keadaan
 *  gagal halaman penuh terbaca sebagai teks lepas tanpa bingkai dan
 *  tidak sekeluarga dengan keadaan kosong. `page` membungkusnya dalam
 *  kartu untuk keadaan yang menjadi seluruh isi halaman; tanpa `page`
 *  ia duduk di dalam kartu atau panel pemanggil. */
export function ErrorState({ message, cause, onRetry, retryBusy, retryLabel, action, page = false }: {
  message: string; cause?: string;
  /** Promise retry dikembalikan pemanggil supaya bisa ditunggu
      pemulihan fokus bersama di bawah (putaran 518). */
  onRetry?: () => Promise<unknown> | unknown; retryBusy?: boolean;
  /** Nama tombol Coba lagi untuk pembaca layar; bawaannya menyebut pesannya.
   *  Diawali "Try Again" persis teks terlihatnya (putaran 355, pola
   *  Configured dan Logs): kapital kecil pada kata keduanya lama
   *  tidak sama persis dengan label tombolnya. */
  retryLabel?: string;
  action?: ReactNode; page?: boolean;
}) {
  const body = (
    <div className="flex flex-col items-center gap-3 px-6 py-10 text-center" role="alert">
      <span aria-hidden className="flex h-12 w-12 items-center justify-center rounded-full bg-down/10 text-down">
        <Warning size={24} />
      </span>
      <p className="max-w-md text-sm font-medium text-ink">{message}</p>
      {cause && <p className="max-w-md text-xs text-muted">{cause}</p>}
      {(onRetry || action) && (
        <StateActions>
          {/* Try Again yang berhasil melepas keadaan galat ini
              dari DOM bersama tombol terfokusnya; pemulihan
              terpusat di sini (putaran 518) menutup semua
              pemakai ErrorState sekaligus, termasuk yang
              meneruskan refetch telanjang (tab jaringan OLT,
              TableCard, Authorize), ke kontrol aktif pertama
              yang terlihat di section, form, dialog, atau main
              terdekatnya. Pemanggil yang sudah memulihkan
              fokusnya sendiri tidak diganggu: fokusnya tidak
              lagi di body saat giliran pemulihan ini. */}
          {onRetry && (
            <Button variant="fiber" aria-label={retryLabel ?? `Try Again: ${message}`} busy={retryBusy}
                    onClick={(e) => void retryRestoringFocus(onRetry, e.currentTarget.closest('section, main, form, [role="dialog"]'))}>Try Again</Button>
          )}
          {action}
        </StateActions>
      )}
    </div>
  );
  /* Tanpa margin atas sendiri: semua pemakai page duduk di
     bawah PageTitle ber-mb-6 atau tab ber-mb-6, jadi mt-10 lama
     membuat jarak judul ke kartu galat 64px, jauh di atas ritme
     antar bagian 24px (putaran 124, angka mengikuti putaran 168). */
  return page ? <Card className="mx-auto max-w-xl">{body}</Card> : body;
}

/** Keadaan gagal halaman penuh: judul halaman lalu kartu ErrorState,
 *  sekeluarga NotFoundPage supaya halaman detail yang gagal dimuat
 *  tidak tampil sebagai teks lepas tanpa judul. */
export function ErrorPage({ title, icon, message, cause, onRetry, retryBusy, action }: {
  title: string; /** Ikon tile judul halaman aslinya bila ada (mis. Otorisasi);
   *  halaman detail berjudul entitas tanpa tile tetap polos. */
  icon?: ReactNode; message: string; cause?: string; onRetry?: () => Promise<unknown> | unknown; retryBusy?: boolean; action?: ReactNode;
}) {
  return (
    <>
      <PageTitle title={title} icon={icon} />
      <ErrorState page message={message} cause={cause} onRetry={onRetry} retryBusy={retryBusy} retryLabel={`Try Again loading ${title}`} action={action} />
    </>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="flex flex-wrap items-center justify-center gap-3 p-6 text-center text-muted">{children}</div>;
}

/** Baris aksi keadaan kosong/gagal satu sumber (putaran 234):
 *  ErrorState di berkas ini dan EmptyState sama-sama menaruh aksi
 *  di bawah pesannya dengan mt-2 + deret tombol rata tengah gap-2;
 *  kelas yang sama sebelumnya ditulis dua kali (komentar EmptyState
 *  bahkan menyebut meniru ErrorState dengan tangan) sehingga jarak
 *  pesan ke tombol kedua keadaan bisa menyimpang diam-diam. */
export function StateActions({ children }: { children: ReactNode }) {
  return <div className="mt-2 flex flex-wrap items-center justify-center gap-2">{children}</div>;
}

/** Banner penyegaran gagal (pola bersama semua permukaan berdata lama):
 *  penyegaran latar yang gagal tidak menghapus data terakhir yang sudah
 *  tampil; banner kecil ini menyatakan data yang tampil adalah data
 *  terakhir dan memberi jalan Coba lagi. ErrorState penuh hanya untuk
 *  keadaan belum pernah ada data. */
/** Banner nota satu bentuk untuk semua permukaan: kotak tinted
 *  semibold (px-4 py-3 sm:px-5) dengan nada warn, down, atau netral
 *  (sunken), varian flex untuk pasangan teks + tombol. Satu sumber
 *  token banner (putaran 232): salinan kelas tulisan tangan di
 *  Dashboard, Authorize, Configured, Unconfigured, Logs, daftar
 *  OLT, Users, Preset, dan kartu pengaturan menduplikasi bentuk ini
 *  persis sehingga bisa menyimpang diam-diam saat token diubah.
 *  Putaran 233 memigrasi sisa salinan di Detail ONU, panel
 *  TR-069, Detail OLT dan tabnya, TR-069, VPN, dan Graph Data. */
export function NoticeBanner({ tone = "warn", role = "alert", id, flex = false, className = "", children }: { tone?: "warn" | "down" | "neutral"; role?: "alert" | "status"; id?: string; flex?: boolean; className?: string; children: ReactNode }) {
  const toneCls = tone === "warn" ? "border-warn/30 bg-warn/10 text-warn" : tone === "down" ? "border-down/30 bg-down/10 text-down" : "border-line bg-sunken";
  return (
    <div id={id} role={role} className={`${className} ${flex ? "flex flex-wrap items-center gap-x-3 gap-y-2 " : ""}rounded-xl border ${toneCls} px-4 py-3 text-sm font-semibold sm:px-5`}>
      {children}
    </div>
  );
}

export function StaleBanner({ onRetry, message, busy, action, className = "mb-4" }: { onRetry?: () => Promise<unknown> | unknown; message?: string; busy?: boolean; action?: ReactNode; className?: string }) {
  return (
    /* Bantalan dan bobot teks satu keluarga banner nota halaman
       lewat NoticeBanner (px-4 py-3 sm:px-5, semibold): bentuk lama
       px-4 polos dan font-medium membuat banner penyegaran ini
       satu-satunya banner yang lebih pucat dari banner peringatan
       di sebelahnya (putaran 111). Margin bawaan mb-4 untuk konteks
       di dalam kartu; pemakai setingkat bagian meneruskan mb-6
       (ritme antar bagian 24px, disapu putaran 167-168), dan
       tumpukan bergap (space-y-6, flex gap-6) meneruskan mb-0
       supaya distance-nya tetap milik tumpukan (flex gap menambah
       margin itemnya bila margin bawaan dibiarkan). */
    <NoticeBanner tone="warn" role="status" flex className={className}>
      <p>
        {message ?? "Refresh failed. The data shown is the latest available."}
      </p>
      {(action || onRetry) && (
        <span className="ml-auto flex flex-wrap items-center gap-2">
          {action}
          {/* Pemulihan fokus terpusat setoken ErrorState di
              atas (putaran 518): banner basi yang berhasil
              disegarkan lepas dari DOM bersama tombol
              terfokusnya di semua pemakai yang meneruskan
              refetch telanjang (tab jaringan dan detail OLT,
              TableCard, VPN, Authorize). */}
          {onRetry && (
            <Button size="sm" variant="secondary" aria-label={message ? `Try Again: ${message}` : "Try Again refreshing the data"} busy={busy}
                    onClick={(e) => void retryRestoringFocus(onRetry, e.currentTarget.closest('section, main, form, [role="dialog"]'))}>Try Again</Button>
          )}
        </span>
      )}
    </NoticeBanner>
  );
}

/** Nota daftar master tidak utuh (putaran 286): daftar master
 *  backend terplafon 5.000 baris dan X-Total-Count menyatakan
 *  total ter-scope sebenarnya. Bila total melebihi baris yang
 *  diterima, daftar yang tampil wajib mengaku terpotong —
 *  menampilkan 5.000 baris pertama seolah daftar lengkap
 *  menyembunyikan baris sisanya dari operator. Satu bentuk
 *  untuk semua halaman Settings dan tab master: banner warn
 *  setingkat bagian, atau baris kecil di bawah kontrol untuk
 *  konteks drawer. Total tidak melebihi baris diterima
 *  berarti tidak ada nota sama sekali. */
export function MasterListNote({ list, noun, hint = "Use search to narrow the list.", variant = "banner", className = "mb-4" }: {
  list: { items: unknown[]; total: number | null } | undefined;
  /** Nama benda jamak untuk kalimatnya, mis. "users". */
  noun: string;
  /** Kalimat lanjutan sesudah angka; null membuangnya. */
  hint?: string | null;
  variant?: "banner" | "inline";
  className?: string;
}) {
  if (!list || list.total === null || list.total <= list.items.length) return null;
  const text = `Showing the first ${nf.format(list.items.length)} of ${nf.format(list.total)} ${noun}.${hint ? ` ${hint}` : ""}`;
  if (variant === "inline") return <p className={`mt-1.5 text-xs text-muted ${className}`} role="status">{text}</p>;
  return <NoticeBanner tone="warn" role="status" className={className}><p>{text}</p></NoticeBanner>;
}

/** Tautan kembali satu bentuk untuk halaman detail: ikon panah + label
 *  daftar tujuan. Kembali lewat history dalam aplikasi (navigate(-1))
 *  supaya filter, halaman, dan posisi gulir daftar asal dipertahankan;
 *  bila halaman dibuka langsung tanpa history aplikasi (history.state
 *  react-router idx 0), jatuh ke rute daftar cadangan. History situs
 *  lain tidak pernah dipakai: idx hanya ada pada entri yang dibuat
 *  router aplikasi ini. */
export function BackLink({ to, label, className = "inline-flex" }: { to: string; label: string; className?: string }) {
  const navigate = useNavigate();
  const goBack = () => {
    const idx = (window.history.state as { idx?: number } | null)?.idx;
    if (typeof idx === "number" && idx > 0) navigate(-1);
    else navigate(to);
  };
  // gap-1.5: jarak ikon panah ke label setoken ikon-label
  // buttonClass; gap-1 lama menempelkan panah 4px ke teksnya,
  // satu-satunya tautan berikon serapat itu (putaran 220).
  // Display tidak dikunci di kelas dasar: pemanggil yang menyembunyikan
  // tautan di mobile (hidden lg:inline-flex, karena top bar mobile sudah
  // punya tombol kembali) akan kalah oleh inline-flex dasar yang
  // sebidang, sehingga tautan tampil dobel. Display jadi nilai bawaan
  // className yang bisa diganti utuh oleh pemanggil.
  return (
    <button type="button" onClick={goBack}
            className={`min-h-11 items-center gap-1.5 text-sm text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] ${className}`}>
      <ArrowLeft size={16} aria-hidden /> {label}
    </button>
  );
}

/** Kartu halaman kosong satu bentuk: ikon, judul, satu kalimat, satu
 *  aksi utama kembali ke Dashboard. Dipakai halaman tidak ditemukan,
 *  halaman belum dibangun, dan gerbang peran supaya tiga layar itu
 *  seragam. Tombol memakai buttonClass (radius-md + hover), bukan pill:
 *  pill hanya untuk badge status (DESIGN §6). Tanpa margin atas sendiri:
 *  semua pemakai duduk di bawah PageTitle ber-mb-6, jadi mt-10 lama
 *  membuat jarak judul ke kartu 64px, jauh di atas ritme antar bagian
 *  24px dan berbeda dari kartu ErrorState sekeluarga yang sudah
 *  melepas marginnya (putaran 124, disapu ke kartu ini putaran 144). */
export function EmptyPageCard({ icon, title, detail, action }: { icon: ReactNode; title: string; detail: string; action?: ReactNode }) {
  return (
    <Card className="mx-auto flex max-w-xl flex-col items-center px-6 py-14 text-center">
      <span aria-hidden className="mb-4 flex h-12 w-12 items-center justify-center rounded-full bg-subtle text-muted">
        {icon}
      </span>
      <h2 className="text-lg font-semibold text-ink">{title}</h2>
      <p className="mt-1.5 max-w-sm text-sm text-muted">{detail}</p>
      {action ?? (
        <Link to="/" className={`${buttonClass("primary", "md")} mt-6`}>
          Back to Dashboard
        </Link>
      )}
    </Card>
  );
}

/** Halaman tidak ditemukan satu bentuk untuk rute tak dikenal dan alamat
 *  detail tak sah (mis. /olt/abc): judul, satu kalimat, satu aksi utama
 *  kembali. Dipakai main.tsx (rute *) dan halaman detail yang id-nya
 *  tidak sah atau datanya 404. Halaman detail meneruskan daftar
 *  induknya (putaran 336): OLT/ONU yang hilang lama hanya menawarkan
 *  Dashboard, padahal langkah berikutnya operator adalah daftar
 *  tempat ia memilih OLT/ONU lain, sama seperti BackLink halaman
 *  detailnya. Rute tak dikenal tetap ke Dashboard. */
export function NotFoundPage({ title = "This address does not exist in Nexfiber", detail = "Check the address again, or go back to the Dashboard.", backTo, backLabel }:
  { title?: string; detail?: string; backTo?: string; backLabel?: string }) {
  return (
    <>
      {/* Ikon tile judul seperti halaman menu lain (putaran 144):
          judul polos lama membuat tepi kiri judul halaman ini
          bergeser 34px dari ritme judul halaman berikon. */}
      <PageTitle title="Page not found" icon={<Compass size={16} aria-hidden />} />
      <EmptyPageCard icon={<Compass size={24} />} title={title} detail={detail}
        action={backTo && backLabel ? (
          <Link to={backTo} className={`${buttonClass("primary", "md")} mt-6`}>
            {backLabel}
          </Link>
        ) : undefined} />
    </>
  );
}

/** Seluruh tampilan waktu aplikasi memakai Asia/Jakarta (keputusan
 *  2026-12-03: aplikasi ISP Indonesia; Graph Data sudah memaksa Jakarta,
 *  halaman lain disamakan supaya jam yang sama tidak tampil berbeda
 *  antar halaman di browser luar WIB). Batas hari filter Log juga
 *  memakai zone ini. */
export const APP_TIME_ZONE = "Asia/Jakarta";

// en-GB gives HH:MM with a colon; id-ID would print 19.15.
const timeFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: APP_TIME_ZONE });
const timeSecFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: APP_TIME_ZONE });
// Tanggal Indonesia dengan nama bulan singkat ("05 Des 26")
// dipasangkan manual dengan jam en-GB bertitik dua: formatter
// gabungan id-ID menulis jam bertitik ("21.03"), sehingga halaman
// yang sama menampilkan dua gaya jam (sumbu grafik dan Dashboard
// "21:33", Log dan sinkron "21.03"). Bentuk angka "05/12/26" lama
// ambigu dibaca gaya Amerika (bulan dulu); nama bulan menghapus
// keraguan itu tanpa melebarkan kolom tanggal secara berarti.
const dateFmt = new Intl.DateTimeFormat("en-GB", {
  day: "2-digit", month: "short", year: "numeric", timeZone: APP_TIME_ZONE,
});
// Hari + bulan singkat tanpa tahun ("05 Des") untuk label ringkas:
// sumbu grafik dan penanda putus. Satu formatter bersama supaya
// permukaan ringkas tidak memformat tanggalnya sendiri-sendiri.
const dayMonthFmt = new Intl.DateTimeFormat("en-GB", {
  day: "2-digit", month: "short", timeZone: APP_TIME_ZONE,
});
const dayKeyFmt = new Intl.DateTimeFormat("en-CA", {
  timeZone: APP_TIME_ZONE, year: "numeric", month: "2-digit", day: "2-digit",
});

/** Urai cap waktu dengan penjaga: string tidak sah tampil strip, tidak
 *  melempar RangeError dari Intl saat render. */
function parseIso(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  return Number.isFinite(d.getTime()) ? d : null;
}

/** Kunci hari Asia/Jakarta (YYYY-MM-DD) satu cap waktu; null bila tidak sah. */
export function jakartaDayKey(ms: number): string | null {
  return Number.isFinite(ms) ? dayKeyFmt.format(new Date(ms)) : null;
}

export const fmtTime = (iso: string | null) => {
  const d = parseIso(iso);
  return d ? timeFmt.format(d) : "—";
};
/** Jam HH:MM dari milidetik epoch (label sumbu grafik): formatter
 *  yang sama dengan fmtTime, bukan salinan Intl per komponen. */
export const fmtTimeMs = (ms: number) =>
  Number.isFinite(ms) ? timeFmt.format(new Date(ms)) : "—";
/** Hari + bulan singkat Indonesia ("05 Des") dari milidetik epoch
 *  untuk label sumbu grafik; kosong bila cap tidak sah supaya sumbu
 *  tidak menggambar label karangan. */
export const fmtDayMonthMs = (ms: number) =>
  Number.isFinite(ms) ? dayMonthFmt.format(new Date(ms)) : "";
export const fmtDateTime = (iso: string | null) => {
  const d = parseIso(iso);
  return d ? `${dateFmt.format(d)}, ${timeFmt.format(d)}` : "—";
};
/** Sama seperti fmtDateTime plus detik, untuk detail yang butuh ketelitian
 *  detik (detail Log): gaya tanggalnya tetap satu, bukan toLocaleString
 *  bawaan yang menulis tahun empat digit tanpa nol di depan. */
export const fmtDateTimeSec = (iso: string | null) => {
  const d = parseIso(iso);
  return d ? `${dateFmt.format(d)}, ${timeSecFmt.format(d)}` : "—";
};

/** Satu formatter ukuran byte untuk seluruh aplikasi (ukuran tabel
 *  Graph Data, traffic tunnel VPN, counter TR-069, perkiraan volume
 *  sampel): basis 1024, satuan B sampai TB, desimal koma. Sebelumnya
 *  empat salinan lokal dengan basis dan presisi berbeda, dan salinan
 *  VPN berhenti di MB sehingga traffic di atas 1 GB tampil ribuan MB.
 *  Nilai tak terbaca (null, bukan angka, negatif) tampil strip,
 *  bukan mengarang nol. */
/* Angka bacaan dari payload tak tentu (putaran 393): hanya
   number dan string angka tak kosong yang bacaan. Number("")
   dan Number(" ") sama-sama 0 dan Number(true) 1, jadi string
   kosong dari kolom Decimal/counter/koordinat yang belum
   terbaca tampil mengarang 0 B, 0°C, 0%, 0 min, bahkan
   koordinat 0.00000, 0.00000, bukan strip belum terbaca.
   Boolean juga bukan bacaan angka. */
const readingNumber = (v: unknown): number =>
  typeof v === "number" ? v
    : typeof v === "string" && v.trim() !== "" ? Number(v)
    : NaN;

export function formatBytes(value: unknown): string {
  const n = readingNumber(value);
  if (!Number.isFinite(n) || n < 0) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let scaled = n;
  let i = 0;
  while (i < units.length - 1 && scaled >= 1024) { scaled /= 1024; i += 1; }
  /* Satu desimal sampai 100 supaya traffic 24,4 MB tidak kehilangan
     presisi; di atas itu bilangan bulat cukup. Nilai yang membulat
     naik ke 1024 satuan ini (1.048.575 byte menjadi "1024 KB")
     naik satu satuan menjadi "1.0 MB": angka 1024 di satuan kecil
     terbaca belum mencapai satuan berikutnya padahal pembulatannya
     sendiri sudah mencapainya (putaran 390). */
  let text = i === 0 ? String(Math.round(scaled)) : scaled.toFixed(scaled >= 100 ? 0 : 1);
  if (Number(text) >= 1024 && i < units.length - 1) { i += 1; text = "1.0"; }
  return `${text} ${units[i]}`;
}

/** Tampilan ukuran byte satu bahasa mono/sans (token satuan
 *  SpeedProfile dan OpticalBadge putaran 162): angka mono tabular,
 *  satuan sans 11px redup, strip tanpa bacaan redup. Bentuk lama
 *  membungkus seluruh formatBytes mono sehingga satuan MB/KB dan
 *  strip tinta tampil mono di sel traffic VPN, counter TR-069, dan
 *  statistik Graph Data (putaran 163). Satu komponen untuk semua
 *  permukaan byte tampil; formatBytes tetap sumber teksnya untuk
 *  aria-label dan title. */
export function BytesText({ value }: { value: unknown }) {
  const text = formatBytes(value);
  if (text === "—") return <span className="text-muted">—<span className="sr-only"> not read yet</span></span>;
  const [num, unit] = text.split(" ");
  return (
    <>
      <span className="font-mono-num">{num}</span>{" "}
      {/* font-normal setoken TempValue/PctValue: satuan tetap
          normal di dalam pembungkus semibold (putaran 165). */}
      <span className="font-sans text-[11px] font-normal text-muted">{unit}</span>
    </>
  );
}

/** Jam saja bila hari ini (Asia/Jakarta), bertanggal bila bukan: waktu
 *  sinkron terakhir kemarin tidak terbaca sebagai hari ini. */
/** Cap sinkron metrik terbaru dari dua sumber kesehatan
 *  (putaran 289): satu sumber untuk Monitoring, KPI, dan tab
 *  Detail supaya kesegaran temperature tidak dinilai dari
 *  last_sync_at kontak mana pun. */
export function healthLatestAt(cli: string | null | undefined, snmp: string | null | undefined): string | null {
  const times = [cli, snmp].filter((t): t is string => !!t);
  if (times.length === 0) return null;
  return times.reduce((a, b) => (new Date(a).getTime() >= new Date(b).getTime() ? a : b));
}

export function fmtTimeDay(iso: string | null): string {
  const d = parseIso(iso);
  if (!d) return "—";
  return jakartaDayKey(d.getTime()) === jakartaDayKey(Date.now())
    ? timeFmt.format(d)
    : `${dateFmt.format(d)}, ${timeFmt.format(d)}`;
}

/** Label PON format penuh rak/slot/port[:indeks] (rak ZTE selalu 1),
 *  sama di semua permukaan (prototipe putaran 14: desktop tidak lagi
 *  membuang rak). Nilai API tetap slot/port terpisah. */
export const ponLabel = (slot: number, port: number, onuIndex?: number | null) =>
  `1/${slot}/${port}${onuIndex === undefined ? "" : `:${onuIndex ?? "—"}`}`;

/** Nama ONU yang layak tampil sebagai judul identitas: nama pelanggan
 *  dulu, lalu nama device. String kosong/berisi spasi berarti tidak
 *  ada nama (sinkron device mengosongkan kolomnya), bukan nama
 *  kosong yang lolos dari `??`. Satu definisi untuk semua permukaan
 *  identitas (kartu/tabel Configured, Daftar ONU, Graph Data, cari
 *  cepat, Perlu perhatian) supaya ONU tanpa nama tidak tampil beda
 *  antarhalaman. Kolom data murni "Nama pelanggan" (mis. drawer
 *  splitter, yang kolom sebelahnya sudah serial number) tetap memakai
 *  strip kosong, bukan helper ini. */
export function onuName(o: { customer_name?: string | null; name?: string | null }): string | null {
  const customer = o.customer_name?.trim();
  if (customer) return customer;
  const device = o.name?.trim();
  return device ? device : null;
}

/** Judul identitas ONU: nama bila ada, serial number bila tidak ada nama
 *  (pola Graph Data dan Perlu perhatian Dashboard). Judul strip "—"
 *  tidak membedakan satu ONU tanpa nama dari ribuan lainnya; nomor
 *  seri membedakannya dan tetap jujur karena memang identitasnya. */
export function onuDisplayName(o: {
  customer_name?: string | null; name?: string | null; serial_number: string;
}): string {
  return onuName(o) ?? o.serial_number;
}

/** Label identitas ONU untuk nama aksesibel kontrol per-ONU (kotak
 *  pilih, chevron panel, tautan kartu): nama tampilan berkualifikasi
 *  serial number, karena nama pelanggan senama di PON berbeda
 *  membuat kontrol berlabel sama persis bagi pembaca layar. ONU
 *  tanpa nama sudah berjudul serialnya, jadi tidak digandakan.
 *  Satu helper untuk kartu Configured dan Daftar ONU Detail OLT
 *  (putaran 329; sebelumnya salinan lokal Configured saja). */
export function onuPickLabel(o: {
  customer_name?: string | null; name?: string | null; serial_number: string;
}): string {
  const display = onuDisplayName(o);
  return display === o.serial_number ? o.serial_number : `${display} (${o.serial_number})`;
}

/** Label tipe ONU hasil deteksi device (queue Unconfigured dan
 *  formulir Otorisasi): sinkronisasi menulis "unknown" bila tipe belum
 *  teridentifikasi, dan kata Inggris mentah itu tidak boleh tampil apa
 *  adanya di UI Indonesia. Kosong dan "unknown" sama-sama berarti
 *  belum terdeteksi; tipe asli tampil apa adanya. */
export const detectedTypeLabel = (t: string | null | undefined) =>
  t == null || t.trim() === "" || t.trim().toLowerCase() === "unknown" ? "Not detected" : t;

/** Waktu relatif Indonesia, pola wireframe Unconfigured ("2 mnt"): menit
 *  "mnt", jam "jam", hari "hari" (bukan "h" yang terbaca jam). Di bawah
 *  satu menit tampil "baru saja", bukan "0 mnt". Dipakai Logs,
 *  Unconfigured, Configured, dan tab Port PON. */
export function fmtAgo(iso: string | null) {
  const d = parseIso(iso);
  if (!d) return "—";
  /* Cap masa depan (jam klien dan server selisih) tidak boleh
     terbaca "just now" berapa pun jauhnya: selisih jam yang
     nyata tersembunyi di subbaris relatif Logs, Unconfigured,
     dan sinkron OLT padahal cap absolut di atasnya sudah
     menunjukkan jam yang belum tiba. Di bawah satu menit ke
     dua arah tetap "just now" (toleransi selisih kecil);
     selebihnya bentuknya simetris "in ..." (putaran 391). */
  const diff = Date.now() - d.getTime();
  const m = Math.floor(Math.abs(diff) / 60000);
  if (m < 1) return "just now";
  const days = Math.floor(m / 1440);
  const magnitude = m < 60 ? `${m} min`
    // Di bawah 3 jam sisa menit ikut disebut: "1 jam" untuk 103 menit
    // menyembunyikan hampir satu jam, padahal log diurutkan per menit.
    : m < 180 ? `${Math.floor(m / 60)} h${m % 60 ? ` ${m % 60} min` : ""}`
    : m < 1440 ? `${Math.floor(m / 60)} h`
    /* Hitungan hari ribuan memakai pemisah nf seperti angka lain
       ("1.083 hari" pada Tanggal otorisasi ONU lama, tangkapan
       putaran 161): "1083 hari" polos terbaca tidak sejajar
       dengan "kapasitas 2.048" di halaman yang sama. */
    : `${nf.format(days)} ${pluralUnit("day", days)}`;
  return diff >= 0 ? `${magnitude} ago` : `in ${magnitude}`;
}

/** Waktu berpasangan satu bahasa untuk sel tabel dan item metadata:
 *  tanggal-jam absolut mono di baris atas, relatif mono kecil muted
 *  terlihat di bawahnya, bukan hanya di title hover (putaran 94-95).
 *  Sebelumnya blok dua span yang sama ditulis ulang di Logs,
 *  Unconfigured, Users, dan tab Port PON. Cap kosong hanya
 *  menampilkan strip absolutnya, tanpa baris relatif strip kedua.
 *  Perataan mengikuti wadahnya (sel text-right, MetaItem rata kiri). */
export function PairedTime({ iso, inline = false }: { iso: string | null; inline?: boolean }) {
  const text = fmtDateTime(iso);
  /* Tanpa cap tampil strip redup seperti Dash bersama: strip
     tinta mono lama terbaca nilai terukur di antara tanggal
     mono tetangganya (putaran 163). Salinan sr-only menyebut
     capnya belum tercatat (login, sinkron, terlihat) supaya
     stripnya tidak terbaca strip polos tanpa makna, pola strip
     TempValue/PctValue (putaran 208). */
  if (text === "—") return <span className="text-muted">—<span className="sr-only"> not recorded yet</span></span>;
  /* Sebaris untuk item metadata berkolom lebar (Last metrics sync
     Detail OLT): absolut dan relatif satu baris ±228px mono 14px
     muat di kolom 242px pada 1600px; di kolom lebih sempit ia
     membungkus sesudah koma seperti bentuk bertumpuk, bukan
     terpotong (putaran 253). Bentuk bertumpuk tetap bawaan sel
     tabel yang kolomnya sempit. */
  if (inline) return (
    <span className="font-mono-num">{text}{iso && <span className="text-muted"> · {fmtAgo(iso)}</span>}</span>
  );
  return (
    <>
      {/* Baris tanggal-jam boleh patah sesudah koma: nowrap lama
          membuat "05 Des 26, 21:03" (17 karakter mono, ±136px)
          meluber dan terpotong di kolom waktu sempit pada lebar
          lg sampai xl (Logs 13%, Unconfigured 15%, Users 12%,
          Sinkron OLT 12-13%). Patah di spasi sesudah koma
          menampilkan tanggal dan jam utuh dua baris, bukan
          teks terpotong tanpa jalan pulih. */}
      <span className="block font-mono-num">{text}</span>
      {/* Subbaris relatif mt-0.5 setoken subbaris sel berpasangan
          lain (nama/SN Configured, SN/tipe Unconfigured, judul/kode
          Logs, putaran 178): rata 0px lama satu-satunya tumpukan
          dua baris tanpa celah mikro 2px aplikasi. Pitch baris
          bertombol 40px dan tautan min-h-11 tidak berubah (isi
          38px di bawah keduanya); pitch Logs naik 63px menjadi
          65px mengikuti (bar skeleton dan estimasi intrinsic-nya
          disesuaikan di Logs). */}
      {iso && <span className="mt-0.5 block font-mono-num text-xs whitespace-nowrap text-muted">{fmtAgo(iso)}</span>}
    </>
  );
}

/** Label peran tampil satu sumber (menu avatar Layout dan halaman
 *  pengguna): peran "user" tampil "Pengguna" di semua permukaan,
 *  bukan "User" di satu tempat dan "Pengguna" di tempat lain. */
export const ROLE_LABEL: Record<string, string> = {
  superadmin: "Superadmin", admin: "Admin", user: "User",
};
/* Label peran dinilai hasil trim tanpa peka huruf (putaran 656,
   pola label mode/DHCP port putaran 654): peran kosong atau
   spasi-saja lama tampil kosong polos di pill Role tabel dan
   segmen kartu mobile User Management, baris peran menu avatar
   Layout, dan kalimat Your role halaman tanpa akses, dan peran
   bertepi spasi atau berhuruf besar lolos mentah melewati peta
   labelnya. Kosong dinyatakan Unknown, peran asing tampil apa
   adanya hasil trim. */
export const roleLabel = (role: string) => {
  const clean = role.trim();
  return ROLE_LABEL[clean.toLowerCase()] ?? (clean || "Unknown");
};

/** Label mode port Ethernet/WiFi satu sumber (popup port dan tabel
 *  port Detail ONU): nilai device tetap Inggris, label tampil
 *  Indonesia mengikuti tab Uplink dan VLAN (Akses, Transparan). */
export const ETH_MODE_LABEL: Record<string, string> = {
  lan: "LAN", access: "Access", hybrid: "Hybrid", trunk: "Trunk", transparent: "Transparent",
};
/* Mode/DHCP dinilai hasil trim tanpa peka huruf (putaran 654,
   pola label ONU Types putaran 650): nilai spasi-saja lama lolos
   penjaga truthy tabel port Detail ONU lalu tampil kosong polos
   menggantikan strip not recorded, dan nilai bertepi spasi atau
   berhuruf besar lolos mentah melewati peta labelnya di tabel
   maupun kalimat Last written by Nexfiber modal port. Kosong
   dinyatakan Unknown, nilai asing tampil apa adanya hasil trim. */
export const ethModeLabel = (mode: string) => {
  const clean = mode.trim();
  return ETH_MODE_LABEL[clean.toLowerCase()] ?? (clean || "Unknown");
};
export const ETH_MODE_OPTIONS = Object.entries(ETH_MODE_LABEL)
  .map(([value, label]) => ({ value, label }));

/** Label kontrol DHCP port Ethernet satu sumber (popup port dan tabel
 *  port Detail ONU): nilai device tetap Inggris (none/isp/onu/
 *  forbidden), label tampil Indonesia. Sebelumnya hanya popup yang
 *  menerjemahkan, tabel menampilkan token mentah "none". */
export const ETH_DHCP_LABEL: Record<string, string> = {
  none: "No control", isp: "From ISP", onu: "From ONU", forbidden: "Forbidden",
};
export const ethDhcpLabel = (dhcp: string) => {
  const clean = dhcp.trim();
  return ETH_DHCP_LABEL[clean.toLowerCase()] ?? (clean || "Unknown");
};
export const ETH_DHCP_OPTIONS = Object.entries(ETH_DHCP_LABEL)
  .map(([value, label]) => ({ value, label }));

/** Bentuk IPv4 untuk validasi klien form network dan TR-069: galat
 *  tampil di bawah isian dengan kalimat Indonesia, bukan sebagai
 *  pesan umum sesudah permintaan terkirim. Backend tetap penegak
 *  terakhir. `ipv4ToNum` membandingkan rentang IP sumber ACL. */
export const ipv4Valid = (v: string) =>
  /^(\d{1,3}\.){3}\d{1,3}$/.test(v) && v.split(".").every((o) => Number(o) <= 255);
export const ipv4ToNum = (v: string) =>
  v.split(".").reduce((acc, o) => acc * 256 + Number(o), 0);

/** IPv4 kanonis untuk rentang ACL (putaran 287): bentuk
 *  sah tanpa nol di depan, termasuk 0.0.0.0 dan alamat
 *  reserved sebagai ujung rentang. Satu sumber menggantikan
 *  dua salinan lokal di kartu Security TR-069. */
export const ipv4Canonical = (v: string) => ipv4Valid(v)
  && v.split(".").every((o) => !(o.length > 1 && o.startsWith("0")));

/** Netmask titik dari CIDR atau null bila prefix tidak sah
 *  (putaran 287): satu sumber untuk modal Mgmt IP dan Mode
 *  ONU; prefix di luar 0-32 tidak lagi menghasilkan mask
 *  salah diam-diam. */
export const cidrNetmask = (cidr?: string | null): string | null => {
  const prefix = Number((cidr ?? "").split("/")[1]);
  if (!Number.isInteger(prefix) || prefix < 0 || prefix > 32) return null;
  const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0;
  return [24, 16, 8, 0].map((s) => (mask >>> s) & 255).join(".");
};

/** IPv4 host kanonis cerminan normalize_ipv4 backend (putaran
 *  267): oktet tanpa nol di depan (nol di depan ditolak parser
 *  backend dan bisa ditafsir oktal perangkat), bukan 0.0.0.0,
 *  bukan multicast/reserved (oktet pertama 224 ke atas).
 *  ipv4Valid polos meloloskan ketiganya menjadi galat umum
 *  sesudah kirim. Loopback sah untuk DNS/host pilihan operator;
 *  alamat interface dan gateway trio statis menolaknya lewat
 *  allowLoopback=false, sama seperti _host_address backend. */
export const ipv4HostValid = (v: string, allowLoopback = true) => {
  const parts = v.trim().split(".");
  if (parts.length !== 4 || !parts.every((p) => /^\d{1,3}$/.test(p)
    && !(p.length > 1 && p.startsWith("0")) && Number(p) <= 255)) return false;
  const first = Number(parts[0]);
  if (v.trim() === "0.0.0.0" || first >= 224) return false;
  return allowLoopback || first !== 127;
};

/** Token host (nama host atau IPv4) cerminan
 *  core.ipv4.normalize_host_token backend (putaran 269):
 *  bentuk menyerupai IPv4 wajib IPv4 unicast kanonis, nama
 *  host dinilai per label (huruf/angka, tanda hubung tidak
 *  di tepi label), dan localhost ditolak untuk host yang
 *  dijangkau device lain. Dipakai host publik VPN, server
 *  SIP, server NTP, dan host URL layanan TR-069: bentuk
 *  longgar lama (hanya menolak spasi) meloloskan
 *  999.999.999.999, a;b, dan 127.0.0.1 menjadi galat umum
 *  sesudah kirim. Bentuk inet_aton semua-label-numerik
 *  (127.1, 2130706433, 0x7f000001, oktal 017700000001)
 *  juga ditolak seperti backend putaran 341: resolver
 *  device menafsirkannya sebagai alamat IP (keempatnya
 *  127.0.0.1), menembus cek loopback di bawah; label
 *  numerik dengan TLD huruf (123.example.id) tetap nama
 *  host sah. Satu titik akar FQDN dilepas sebelum dinilai
 *  seperti backend (sip.example.id. sah dan dikanonisasi
 *  server; localhost. dan 127.1. tetap ditolak). */
export const hostTokenValid = (v: string, allowLoopback = true) => {
  const trimmed = v.trim();
  const host = trimmed.endsWith(".") ? trimmed.slice(0, -1) : trimmed;
  if (!host) return false;
  if (/^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$/.test(host)) return ipv4HostValid(host, allowLoopback);
  if (host.split(".").every((part) => /^(0[xX][0-9a-fA-F]+|[0-9]+)$/.test(part))) return false;
  if (!/^(?=.{1,253}$)([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)(\.[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$/.test(host)) return false;
  if (!allowLoopback && (host.toLowerCase() === "localhost" || host.toLowerCase().endsWith(".localhost"))) return false;
  return true;
};

/** URL layanan cerminan _validate_service_url backend
 *  (putaran 269): skema http/https, host terisi dan sah,
 *  port 1-65535 bila ditulis, tanpa kredensial tertanam,
 *  tanpa query/fragment, tanpa spasi/karakter kontrol.
 *  allowLoopback=false untuk URL ACS profil yang dikirim
 *  ke ONU (loopback/link-local menunjuk ONU itu sendiri);
 *  URL pengaturan CWMP tetap menerima loopback. Cek awalan
 *  lama meloloskan http://:99999 dan URL berkredensial
 *  menjadi galat umum sesudah kirim. */
export const serviceUrlValid = (v: string, allowLoopback = true) => {
  const url = v.trim();
  if (!url || /[\s\u0000-\u001f\u007f]/.test(url)) return false;
  let u: URL;
  try { u = new URL(url); } catch { return false; }
  if (u.protocol !== "http:" && u.protocol !== "https:") return false;
  if (!u.hostname || u.username || u.password || u.search || u.hash) return false;
  if (u.port !== "" && (Number(u.port) < 1 || Number(u.port) > 65535)) return false;
  /* Host dinilai dari authority mentah, bukan u.hostname:
     parser URL menormalkan 010.0.0.1 menjadi 8.0.0.1,
     %61cs menjadi acs, dan IDN menjadi punycode, padahal
     backend menilai teks mentah dan menolak ketiganya
     (putaran 273). */
  const authority = url.slice(url.indexOf("://") + 3).split(/[/?#]/, 1)[0];
  const hostPort = authority.slice(authority.lastIndexOf("@") + 1);
  const rawHost = hostPort.startsWith("[")
    ? hostPort.slice(1, hostPort.indexOf("]"))
    : hostPort.split(":", 1)[0];
  if (!rawHost || rawHost.includes("%") || /[^\x00-\x7f]/.test(rawHost)) return false;
  const host = rawHost;
  if (host.includes(":")) {
    // Host IPv6: URL parser sudah menilai sintaksnya; yang
    // ditolak backend adalah unspecified, multicast, dan
    // (tanpa loopback) loopback/link-local.
    const h = host.toLowerCase();
    if (h === "::" || h.startsWith("ff")) return false;
    if (!allowLoopback && (h === "::1" || /^fe[89ab]/.test(h))) return false;
    return true;
  }
  return hostTokenValid(host, allowLoopback);
};

/** Rentang CIDR IPv4 strict (host bits wajib nol, oktet
 *  kanonis tanpa nol di depan, tepat satu garis miring)
 *  atau null: cerminan ip_network(strict=True) backend.
 *  Bentuk longgar lama meloloskan 192.168.1.5/24 dan
 *  10.0.0.0/24/5 menjadi galat umum sesudah kirim
 *  (putaran 269). */
export const cidrRange = (v: string): { start: number; end: number; prefix: number } | null => {
  const parts = v.trim().split("/");
  if (parts.length !== 2) return null;
  const [ip, prefix] = parts;
  if (!/^\d+$/.test(prefix)) return null;
  const octets = ip.split(".");
  if (octets.length !== 4 || !octets.every((p) => /^\d{1,3}$/.test(p)
    && !(p.length > 1 && p.startsWith("0")) && Number(p) <= 255)) return null;
  const plen = Number(prefix);
  if (plen > 32) return null;
  const start = octets.reduce((a, o) => a * 256 + Number(o), 0);
  const size = 2 ** (32 - plen);
  if (start % size !== 0) return null;
  return { start, end: start + size - 1, prefix: plen };
};

/** CIDR network unicast utuh cerminan
 *  normalize_ipv4_network backend: kedua ujung network
 *  bukan unspecified/multicast/reserved/loopback. Pool
 *  224.0.0.0/24 dan 0.0.0.0/0 menawarkan alamat yang tidak
 *  pernah bisa dipasang ke ONU (putaran 269). */
export const unicastCidrValid = (v: string) => {
  const r = cidrRange(v);
  if (!r) return false;
  const nonUnicast = (n: number) => n === 0 || Math.floor(n / 16777216) === 127 || Math.floor(n / 16777216) >= 224;
  return !nonUnicast(r.start) && !nonUnicast(r.end);
};

/** Panjang prefix dari netmask titik kontigu, atau null bila
 *  bukan mask sah: cerminan normalize_netmask backend (mask
 *  tidak kontigu dan /0 ditolak). allowPrefixDigits untuk
 *  isian yang backendnya menerima prefix digit (IP
 *  Manajemen mengubahnya ke bentuk titik sebelum menilai). */
export const netmaskPrefix = (v: string, allowPrefixDigits = false): number | null => {
  const t = v.trim();
  if (allowPrefixDigits && /^\d{1,2}$/.test(t)) {
    const n = Number(t);
    return n >= 1 && n <= 32 ? n : null;
  }
  if (!ipv4Valid(t) || t.split(".").some((p) => p.length > 1 && p.startsWith("0"))) return null;
  const num = ipv4ToNum(t);
  const inv = (~num) >>> 0;
  if (num === 0 || (inv & (inv + 1)) !== 0) return null;
  return 32 - Math.round(Math.log2(inv + 1));
};

/** Trio statis (IP, mask, gateway) dinilai sebagai kesatuan,
 *  cerminan normalize_static_ipv4 backend (putaran 267):
 *  per-field saja meloloskan gateway di luar subnet, IP sama
 *  gateway, dan IP jaringan/broadcast menjadi galat umum
 *  sesudah kirim. Galat dikembalikan per isian penyebabnya
 *  supaya menempel ke isian itu. gateway kosong berarti tanpa
 *  gateway hanya bila gatewayRequired=false; gateway
 *  undefined berarti tidak dinilai (suntingan parsial). */
export const staticTrioErrors = (
  ip: string, mask: string, gateway: string | undefined,
  opts: { ipLabel?: string; gatewayRequired?: boolean; allowPrefixDigits?: boolean } = {},
): { ip?: string; subnet?: string; gateway?: string } => {
  const ipLabel = opts.ipLabel ?? "IP address";
  const errors: { ip?: string; subnet?: string; gateway?: string } = {};
  const ipT = ip.trim();
  const gwT = gateway?.trim();
  const ipShape = /^(\d{1,3}\.){3}\d{1,3}$/.test(ipT)
    && ipT.split(".").every((o) => !(o.length > 1 && o.startsWith("0")) && Number(o) <= 255);
  if (!ipShape) errors.ip = `${ipLabel} must be a valid IPv4 address.`;
  else if (!ipv4HostValid(ipT, false)) {
    errors.ip = Number(ipT.split(".")[0]) === 127
      ? `${ipLabel} must not be a loopback address.`
      : `${ipLabel} must be a valid unicast IPv4 host address.`;
  }
  const prefix = netmaskPrefix(mask, opts.allowPrefixDigits ?? false);
  if (prefix === null) {
    errors.subnet = mask.trim() === "0.0.0.0" || mask.trim() === "0"
      ? "Invalid subnet mask: 0.0.0.0 is not an interface mask."
      : "Invalid subnet mask: must be contiguous (e.g. 255.255.255.0).";
  }
  if (gateway !== undefined) {
    if (gwT === "" || gwT === "0.0.0.0") {
      if (opts.gatewayRequired) errors.gateway = "Gateway is required for static mode.";
    } else if (!ipv4HostValid(gwT ?? "", false)) {
      errors.gateway = gwT !== undefined && Number(gwT.split(".")[0]) === 127 && ipv4Valid(gwT)
        ? "Gateway must not be a loopback address."
        : "Gateway must be a valid unicast IPv4 host address.";
    }
  }
  if (errors.ip || prefix === null) return errors;
  const ipNum = ipv4ToNum(ipT);
  const size = 2 ** (32 - prefix);
  const network = Math.floor(ipNum / size) * size;
  const broadcast = network + size - 1;
  if (prefix < 31) {
    if (ipNum === network) errors.ip = "IP address must not be the subnet network address.";
    else if (ipNum === broadcast) errors.ip = "IP address must not be the subnet broadcast address.";
  }
  if (!errors.gateway && gwT && gwT !== "0.0.0.0") {
    const gwNum = ipv4ToNum(gwT);
    if (gwNum === ipNum) errors.gateway = "Gateway must not be the same as the IP address.";
    else if (prefix < 32 && (gwNum < network || gwNum > broadcast)) {
      errors.gateway = "Gateway must be in the same subnet as the IP address.";
    } else if (prefix < 31 && gwNum === network) {
      errors.gateway = "Gateway must not be the subnet network address.";
    } else if (prefix < 31 && gwNum === broadcast) {
      errors.gateway = "Gateway must not be the subnet broadcast address.";
    }
  }
  return errors;
};

export const nf = new Intl.NumberFormat("en-US");

/** Satuan hitungan Inggris mengikuti angkanya (putaran 250):
 *  pemanggil boleh menyerahkan bentuk tunggal ("ONU", "log",
 *  "preset") atau jamak ("users", "ONU types", "devices");
 *  hasil tunggal untuk tepat 1, jamak untuk selainnya
 *  (termasuk 0). Sebelumnya tiap pemanggil menulis kondisional
 *  sendiri atau tidak sama sekali, sehingga kapsul dan footer
 *  rute fokus terbaca "2,604 ONU", "3 OLT", dan "3,594 log".
 *  Hanya untuk satuan beraturan akhiran s; satuan tak beraturan
 *  tetap ditulis kondisional oleh pemanggilnya. */
export const pluralUnit = (unit: string, count: number) =>
  count === 1
    ? (unit.endsWith("s") && !unit.endsWith("ss") ? unit.slice(0, -1) : unit)
    : (unit.endsWith("s") ? unit : `${unit}s`);

/** Frasa hitungan gabungan satu sumber (putaran 254): bagian
 *  berhitungan nol dilewati, jadi zone ber-0 splitter dan 2 ONU
 *  terbaca "2 ONUs", bukan "0 splitters and 2 ONUs". Dipakai
 *  judul/aria Delete Zone dan dialognya supaya ketiganya tidak
 *  menulis ulang gabungan yang sama. */
export const countPhrase = (parts: { count: number; unit: string }[]) =>
  parts.filter((p) => p.count > 0)
    .map((p) => `${nf.format(p.count)} ${pluralUnit(p.unit, p.count)}`)
    .join(" and ");

/** Kata tunjuk gabungan pasangan countPhrase: hanya bagian
 *  berhitungan positif yang disebut ("that splitter",
 *  "those ONUs"), sejalan demonstratif dialog Delete putaran 252. */
export const movePhrase = (parts: { count: number; unit: string }[]) =>
  parts.filter((p) => p.count > 0)
    .map((p) => `${p.count === 1 ? "that" : "those"} ${pluralUnit(p.unit, p.count)}`)
    .join(" and ");

/** Desimal koma Indonesia untuk nilai ukur tampil (dBm, Mbps, km): satu
 *  sumber supaya pill Rx, angka besar Detail ONU, dan tabel tidak lagi
 *  bercampur titik dan koma. Format mesin (CSV) tidak memakai ini. */
/* Angka tak hingga bukan bacaan (putaran 396): fmtTemp, fmtPct,
   dan formatBytes sudah menjawab strip, tetapi formatter desimal
   ini mengembalikan teks "NaN"/"Infinity" apa adanya, misalnya
   bias_current_ma dan optical_power TR-069 yang di-Number() dari
   string tak terbaca di Detail ONU. Strip yang sama di sini
   menyelaraskan semua permukaan desimal; nilai hingga termasuk
   0 dan negatif sah (Rx) tidak berubah. */
export const fmt1 = (v: number) => Number.isFinite(v) ? v.toFixed(1) : "—";
export const fmt2 = (v: number) => Number.isFinite(v) ? v.toFixed(2) : "—";
export const fmtDec = (v: number, digits: number) =>
  Number.isFinite(v) ? v.toFixed(digits) : "—";

/** Nilai traffic Mbps tampil satu sumber (Graph Data, legenda dan
 *  hover histori/LIVE Detail ONU): desimal dasar pemanggil
 *  dipertahankan, tetapi nilai positif sangat kecil menambah
 *  desimal secukupnya (maksimal enam, setara 1 bps) supaya tidak
 *  membulat menjadi "0.00 Mbps" padahal kurva dan sumbunya
 *  menunjukkan traffic bukan nol (tangkapan Graph Data putaran
 *  388: sumbu 0.0050, legenda max 0.00). Nol tetap nol. */
export const fmtMbpsValue = (v: number, decimals = 2) => {
  if (!Number.isFinite(v)) return "—";
  if (!(v > 0)) return v.toFixed(decimals);
  const needed = Math.min(6, Math.max(decimals, Math.ceil(-Math.log10(v)) + 1));
  return v.toFixed(needed);
};

/** Temperature device satu sumber untuk semua permukaan (kartu OLT
 *  Dashboard, Detail OLT, tabel PON, OLT Management, Graph Data):
 *  nilai tak terbaca tampil strip, bukan 0°C atau NaN°C. Menerima
 *  string karena sebagian respons membawa Decimal sebagai string. */
export const fmtTemp = (v: number | string | null | undefined) => {
  const n = readingNumber(v);
  return Number.isFinite(n) ? `${n.toFixed(0)}°C` : "—";
};

/** Persen beban satu sumber (CPU/RAM OLT dan kartu, progres sinkron):
 *  nilai tak terbaca tampil strip. */
export const fmtPct = (v: number | string | null | undefined) => {
  const n = readingNumber(v);
  return Number.isFinite(n) ? `${n.toFixed(0)}%` : "—";
};

/** Strip nilai kosong bersama: satu-satunya definisi untuk crud,
 *  Detail ONU (DASH), dan permukaan lain. Tinggal di data.tsx
 *  karena crud dan shared Detail ONU sama-sama mengimpor data,
 *  sedangkan crud mengimpor shared lewat ModalShell sehingga
 *  definisi di crud tidak bisa diimpor shared tanpa siklus
 *  (putaran 165: dua salinan identik disatukan ke sini). */
export const Dash = <span className="text-muted">—</span>;
/* Kosong berarti belum ada nilai (putaran 395): string berisi
   spasi saja dari kolom device/TR-069 yang belum terbaca lolos
   dari pemeriksaan === "" lama sehingga selnya tampil kosong
   polos tanpa strip, menyimpang dari onuName/detectedTypeLabel
   yang sudah menganggap spasi saja tidak ada nama/tipe. Angka
   tak hingga (NaN/Infinity dari counter yang gagal diurai)
   juga bukan bacaan dan tidak boleh tampil sebagai teks
   "NaN"/"Infinity". Nilai sah termasuk 0 dan string bertepi
   spasi yang isinya nyata tampil apa adanya. */
const blankValue = (v: unknown) =>
  v === null || v === undefined
  || (typeof v === "string" && v.trim() === "")
  || (typeof v === "number" && !Number.isFinite(v));
export const orDash = (v: unknown) =>
  blankValue(v) ? Dash : <>{String(v)}</>;

/** Strip kosong bersalinan sr-only sebabnya (putaran 212, pola
 *  putaran 211): strip polos menyamakan "tidak ada", "belum
 *  tercatat", dan "belum terbaca", dan pembaca layar tidak
 *  membunyikannya sama sekali. dashSr untuk strip yang memang
 *  selalu kosong, orDashSr untuk nilai yang mungkin terisi. */
export const dashSr = (sr: string) => (
  <span className="text-muted">—<span className="sr-only"> {sr}</span></span>
);
export const orDashSr = (v: unknown, sr: string) =>
  blankValue(v) ? dashSr(sr) : <>{String(v)}</>;

/** Temperature dan persen tampil satu bahasa mono/sans (angka mono, satuan
 *  sans 11px, pola tabel PON Detail OLT): string fmtTemp/fmtPct utuh
 *  di dalam span mono ikut memono-kan satuan °C dan %, menyimpang
 *  dari satuan dBm/Mbps yang sudah sans (putaran 164: Daftar OLT
 *  Dashboard dan daftar OLT Management). Nilai tak terbaca tampil
 *  strip redup + sr-only "belum terbaca" seperti readOrUnknown
 *  Dashboard, supaya pembaca layar tidak mendengar strip polos.
 *  Varian `kpi` untuk angka besar kartu KPI/Metric: satuan
 *  proporsional 0,55em semibold redup (token keluarga KPI Temperature
 *  putaran 163), bukan 11px yang tenggelam di samping angka 30px.
 *  PctValue `decimals` untuk persen satu desimal (konteks KPI
 *  Online Dashboard dan OltKpiRow): pemisahan inline fmt1 lama
 *  menyalin token satuan ini di dua tempat (putaran 165). */
export function TempValue({ value, kpi = false }: { value: unknown; kpi?: boolean }) {
  const text = fmtTemp(typeof value === "number" || typeof value === "string" ? value : null);
  if (text === "—") return <span className="text-muted">—<span className="sr-only"> not read yet</span></span>;
  return (
    <span className="whitespace-nowrap">
      <span className="font-mono-num">{text.replace("°C", "")}</span>{" "}
      <span className={kpi ? "font-sans text-[0.55em] font-semibold text-muted" : "font-sans text-[11px] font-normal text-muted"}>°C</span>
    </span>
  );
}

export function PctValue({ value, decimals = 0, kpi = false }: { value: unknown; decimals?: number; kpi?: boolean }) {
  const n = readingNumber(value);
  if (!Number.isFinite(n)) return <span className="text-muted">—<span className="sr-only"> not read yet</span></span>;
  return (
    <span className="whitespace-nowrap">
      <span className="font-mono-num">{fmtDec(n, decimals)}</span>
      <span className={kpi ? "font-sans text-[0.55em] font-semibold text-muted" : "font-sans text-[11px] font-normal text-muted"}>%</span>
    </span>
  );
}

/** Uptime tampil satu bahasa mono/sans: angka mono, kata
 *  hari/jam/mnt sans, tak terbaca strip redup + sr-only. Satu
 *  sumber untuk Informasi OLT, Metric Monitoring, dan baris
 *  Uptime panel TR-069: pemisahan token fmtUptime lama ditulis
 *  tiga kali dengan regex berbeda (putaran 165). Token berdigit
 *  termasuk ribuan bergrup nf.format ("1.024") ikut mono utuh. */
export function UptimeValue({ value }: { value: unknown }) {
  const t = fmtUptime(value);
  if (t === "—") return <span className="text-muted">—<span className="sr-only"> not read yet</span></span>;
  return <>{t.split(" ").map((tok, i) => (
    <span key={i}>{i > 0 ? " " : ""}{/^<?[\d.,]+$/.test(tok) ? <span className="font-mono-num">{tok}</span> : tok}</span>
  ))}</>;
}

/** Ambang beban CPU/RAM satu sumber untuk bar metrik Monitoring, sel
 *  persen kartu OLT, dan strip kesehatan: >= 90 kritis, >= 75 tinggi.
 *  Sebelumnya tiga salinan angka yang sama di tiga berkas tab OLT. */
export const LOAD_WARN_PCT = 75;
export const LOAD_DOWN_PCT = 90;
/* Beban tak terbaca atau negatif mustahil bukan beban sehat
   (putaran 397): perbandingan lama menjatuhkan NaN dan nilai
   negatif ke bg-brand yang sama dengan CPU rendah, dan Infinity
   ke bg-down penuh, di sel persen kartu OLT dan kartu metrik
   Monitoring yang teksnya sendiri tampil strip. Tone idle yang
   sama dengan status tak dikenal menyatakan belum terbaca;
   beban hingga di atas 100 tetap kritis. */
export const loadTone = (pct: number) =>
  !Number.isFinite(pct) || pct < 0 ? "bg-idle"
    : pct >= LOAD_DOWN_PCT ? "bg-down" : pct >= LOAD_WARN_PCT ? "bg-warn" : "bg-brand";

/** Klasifikasi status kartu OLT satu sumber (putaran 287):
 *  tabel kartu, strip kesehatan, dan kepala grup PON lama
 *  mengklasifikasikan token mentah `show card` tiga kali
 *  dengan hasil berbeda (strip hanya mengenal offline,
 *  sehingga kartu berstatus tak dikenal ikut mengaku
 *  sehat). Kosakata tak dikenal jujur "unknown", tidak
 *  ditebak sehat atau sakit. */
export type CardStatusKind = "active" | "standby" | "offline" | "unknown";
export function cardStatusKind(status: string | null | undefined): CardStatusKind {
  const s = (status ?? "").toLowerCase();
  if (s.includes("inservice") || s.includes("in service") || s === "online" || s === "normal") return "active";
  if (s.includes("standby")) return "standby";
  if (s.includes("offline")) return "offline";
  return "unknown";
}

/** Kapasitas total OLT satu sumber (putaran 287): jumlah
 *  kapasitas per PON (override max_onus per port menang
 *  atas default OLT); tanpa baris PON jatuh ke perkalian
 *  jumlah port × default. Kepala Detail OLT dan tab
 *  Detail lama menghitung reduce yang sama dua kali. */
export function oltTotalCapacity(d: { pon_ports: { capacity: number }[]; pon_port_count: number; max_onu_per_port: number }): number {
  return d.pon_ports.length > 0
    ? d.pon_ports.reduce((sum, p) => sum + p.capacity, 0)
    : d.pon_port_count * d.max_onu_per_port;
}

/** Bagian label speed Mbps satu sumber (putaran 287):
 *  tab Uplink dan label speed drawer Interfaces lama
 *  memformat Mbps→Gbps dua kali dan membulat berbeda
 *  untuk nilai di luar kelipatan diskret. */
export function mbpsParts(mbps: number): { label: string; unit: string } {
  return mbps >= 1000
    ? { label: (mbps / 1000).toLocaleString("en-US", { maximumFractionDigits: 1 }), unit: "Gbps" }
    : { label: `${mbps}`, unit: "Mbps" };
}

/** Uptime detik satu sumber untuk OLT dan device TR-069. Nilai tak
 *  terbaca (kosong/bukan angka) tampil strip; 0 detik adalah bacaan
 *  sah sesaat sesudah boot dan tampil "0 min", sedangkan 1-59 detik
 *  tampil "<1 min": lantai menit lama menyamakan keduanya menjadi
 *  "0 min", jadi OLT yang baru restart atau sesi PPPoE yang baru
 *  tersambung terbaca belum berjalan sama sekali di Monitoring
 *  Detail OLT dan panel TR-069 Detail ONU (putaran 392). Menit ikut
 *  tampil bila ada supaya uptime 1 hari 2 jam 3 menit tidak
 *  kehilangan menitnya di permukaan mana pun. */
export const fmtUptime = (v: unknown) => {
  const n = readingNumber(v);
  if (!Number.isFinite(n) || n < 0) return "—";
  if (n > 0 && n < 60) return "<1 min";
  const d = Math.floor(n / 86400), h = Math.floor((n % 86400) / 3600), m = Math.floor((n % 3600) / 60);
  if (d > 0) return m > 0 ? `${nf.format(d)} ${pluralUnit("day", d)} ${h} h ${m} min` : `${nf.format(d)} ${pluralUnit("day", d)} ${h} h`;
  return h > 0 ? `${h} h ${m} min` : `${m} min`;
};

/** Pasangan koordinat tampil 5 desimal satu sumber (Detail ONU,
 *  kartu dan tabel Zone/Splitter). Null bila salah satu kosong,
 *  bukan angka, atau di luar rentang bumi yang sama dengan
 *  validasi formnya (lintang -90..90, bujur -180..180), supaya
 *  pemanggil bisa memilih strip atau menyembunyikan barisnya dan
 *  koordinat tersimpan yang mustahil tidak tampil sebagai titik
 *  peta sungguhan; presisi isian form (6 desimal) tidak memakai
 *  helper tampil ini (putaran 394). */
export const coordText = (lat: number | string | null | undefined, lng: number | string | null | undefined): string | null => {
  if (lat === null || lat === undefined || lng === null || lng === undefined) return null;
  const a = readingNumber(lat), b = readingNumber(lng);
  return Number.isFinite(a) && Number.isFinite(b) && a >= -90 && a <= 90 && b >= -180 && b <= 180
    ? `${a.toFixed(5)}, ${b.toFixed(5)}` : null;
};

/** Pasangan koordinat dengan tiap angka utuh sebaris: bungkus baris
 *  hanya boleh jatuh di antara lintang dan bujur, tidak di tengah
 *  angka (kelas cacat nilai patah putaran 86-90). Koma menempel
 *  pada lintang. Pemanggil memeriksa coordText untuk keadaan kosong. */
export function CoordPair({ lat, lng }: { lat: number | string | null | undefined; lng: number | string | null | undefined }) {
  const t = coordText(lat, lng);
  if (!t) return null;
  const [a, b] = t.split(", ");
  return <><span className="whitespace-nowrap">{a},</span> <span className="whitespace-nowrap">{b}</span></>;
}

/** Nama vendor OLT tampil dengan kapital mereknya (data backend huruf
 *  kecil: zte, cdata, ...). Satu sumber untuk kepala Detail OLT, tab
 *  Detail OLT, dan Graph Data supaya tidak tampil "zte C320". */
const VENDOR_LABEL: Record<string, string> = {
  zte: "ZTE", cdata: "CDATA", fiberhome: "FiberHome", huawei: "Huawei", vsol: "VSOL",
};
/* Vendor dinilai hasil trim (putaran 647): vendor spasi-saja lama
   lolos sebagai label spasi dan vendor bertepi spasi (" zte")
   tidak terpetakan ke kapital mereknya. Kosong tetap kosong
   supaya pemanggil yang menyatakan ketiadaan model di sebelahnya
   tidak ikut mengarang vendor. */
export const vendorLabel = (v: string) => {
  const clean = v.trim();
  return VENDOR_LABEL[clean.toLowerCase()] ?? (clean ? clean[0].toUpperCase() + clean.slice(1) : "");
};

/** Label opsi OLT satu sumber (putaran 300): nama OLT boleh
 *  duplikat, jadi host membedakan opsi bernama sama di semua
 *  pemilih OLT (Logs putaran 272, kini Configured dan
 *  Unconfigured juga); akhiran nonaktif ditambah pemanggil
 *  yang memang menandainya. Daftar terpotong plafon master
 *  tidak membuktikan nama ini unik: OLT senama bisa ada di
 *  luar baris termuat, jadi host selalu ikut tampil selagi
 *  daftarnya belum utuh (putaran 312). */
/** Label OLT berhost dari nama + host payload (putaran 321):
 *  Detail ONU menerima `olt_host` langsung dari backend, jadi
 *  label identitasnya berhost tanpa menilai keunikan dari daftar
 *  OLT yang tidak dimuat halaman itu. Host kosong jatuh ke nama
 *  apa adanya; format pemisahnya sama dengan pemilih OLT. */
/* Nama dan host dinilai hasil trim (putaran 632): nama spasi-saja
   lama tampil sebagai kapsul OLT kosong di Unconfigured/Configured
   atau label berawal pemisah yatim " · host" yang Logs terpaksa
   bersihkan sendiri, dan host spasi-saja menyisakan pemisah
   menggantung. Nama kosong jatuh ke hostnya saja, keduanya kosong
   berarti memang tidak ada label. */
export const oltDisplayName = (name: string, host?: string | null) => {
  const cleanName = name.trim();
  const cleanHost = host?.trim();
  return cleanName && cleanHost ? `${cleanName} · ${cleanHost}` : cleanName || cleanHost || "";
};

export const oltOptionLabel = (olts: readonly { name: string; host: string }[], o: { id?: number; name: string; host: string }, truncated = false) => {
  const label = truncated || !o.name.trim() || olts.filter((x) => x.name.trim() === o.name.trim()).length > 1
    ? oltDisplayName(o.name, o.host) : o.name.trim();
  /* Nama dan host sama-sama kosong/spasi-saja (baris warisan):
     label opsi/aria tidak kosong polos, dinyatakan dari id-nya
     (putaran 641, pola oltLabelById putaran 632). */
  return label || (o.id == null ? "" : `OLT #${o.id}`);
};

/** Nama OLT terlihat dinilai hasil trim: nama kosong/spasi-saja
 *  jatuh ke "OLT #id" supaya judul Detail OLT, tautan nama daftar
 *  OLT, dan centang akses OLT di User Management tidak kosong
 *  polos padahal aria-label-nya sudah berlabel host/id
 *  (putaran 641, pola onuTypeNameOf putaran 640). */
export const oltNameOf = (o: { id: number; name: string }) =>
  o.name.trim() || `OLT #${o.id}`;

/** Username dinilai hasil trim: username kosong/spasi-saja
 *  (baris warisan) jatuh ke "User #id" supaya opsi filter User
 *  di Logs tidak kosong polos (putaran 641), dan aria-label
 *  aksi, judul drawer/dialog, serta banner galat User
 *  Management tidak berujung spasi polos (putaran 643). */
export const usernameOf = (u: { id: number; username: string }) =>
  u.username.trim() || `User #${u.id}`;

/** Label OLT permukaan tampil dari id (putaran 318): baris ONU/log
 *  hanya membawa olt_id + olt_name, jadi keunikan namanya dinilai
 *  dari daftar OLT yang sudah dimuat halaman lewat helper yang
 *  sama dengan pemilih. Id di luar baris termuat (daftar terpotong
 *  atau OLT terhapus) jatuh ke nama payload apa adanya: hostnya
 *  memang tidak terbaca dari daftar ini, dan mengarang host dari
 *  OLT senama lain lebih menyesatkan daripada nama polosnya. */
export const oltLabelById = (
  olts: readonly { id: number; name: string; host: string }[],
  id: number | null | undefined,
  fallbackName: string,
  truncated = false,
) => {
  const found = id == null ? undefined : olts.find((o) => o.id === id);
  const label = found ? oltOptionLabel(olts, found, truncated) : fallbackName.trim();
  /* Label kosong padahal id-nya dikenal dinyatakan dari id-nya
     (putaran 632, pola fallback "OLT #id" Graph Data): kapsul dan
     segmen OLT tidak pernah kosong polos. Id tidak dikenal dan
     fallback kosong tetap kosong supaya pemanggil yang menyatakan
     ketiadaan sasaran (Logs) tidak berubah. */
  return label || (id == null ? "" : `OLT #${id}`);
};

/** Label identitas master data berember unik sempit (putaran
 *  325, kandidat tertunda 324): nama splitter hanya unik per
 *  zone (atau per OLT untuk splitter tanpa zone tanpa kode,
 *  backend _check_splitter_name_unique), nama zone dan preset
 *  hanya unik per pemilik, jadi nama polos di aria-label aksi,
 *  opsi select, judul drawer, dan dialog hapus tidak membedakan
 *  baris senama antar-zone atau antar-pemilik. Polanya sama
 *  dengan oltOptionLabel: kualifikasi hanya tampil bila nama
 *  berulang di baris termuat atau daftarnya terpotong, dan
 *  kualifikasinya adalah ember keunikan atau kolom identitas
 *  yang sudah tampil di barisnya. Bila kualifikasi itu sendiri
 *  masih bertabrakan antar baris termuat (kode sama di OLT
 *  lain, external ID sama milik pemilik lain), id ikut tampil
 *  sebagai pembeda terakhir, pola fallback "#id" chip filter
 *  Configured. */
/* Nama master dinilai hasil trim (putaran 634, pola label OLT
   putaran 632): nama kosong/spasi-saja lama jadi label kosong di
   aria aksi, opsi select, judul drawer, dan dialog hapus, dan
   kualifikasinya berawal pemisah yatim (" in zone X", " (code)").
   Nama kosong jatuh ke "Splitter/Zone/Preset #id" supaya barisnya
   tetap teridentifikasi, dan perbandingan senama memakai hasil
   trim supaya " BLOKO" dan "BLOKO " tidak terbaca dua nama. */
const masterNameNeedsQualifier = <T extends { id: number; name: string }>(
  rows: readonly T[], row: T, truncated: boolean,
) => truncated || rows.some((o) => o.id !== row.id && o.name.trim() === row.name.trim());

const splitterQualifiedName = (s: { id: number; name: string; zone_name: string | null; code: string | null }) => {
  const name = s.name.trim() || `Splitter #${s.id}`;
  const zone = s.zone_name?.trim();
  const code = s.code?.trim();
  return zone ? `${name} in zone ${zone}` : code ? `${name} (${code})` : `${name} (no zone)`;
};

export const splitterLabelOf = (
  rows: readonly { id: number; name: string; zone_name: string | null; code: string | null }[],
  s: { id: number; name: string; zone_name: string | null; code: string | null },
  truncated = false,
) => {
  if (!masterNameNeedsQualifier(rows, s, truncated)) return s.name.trim() || `Splitter #${s.id}`;
  const base = splitterQualifiedName(s);
  return rows.some((o) => o.id !== s.id && splitterQualifiedName(o) === base) ? `${base} #${s.id}` : base;
};

const zoneQualifiedName = (zn: { id: number; name: string; external_id: string | null }) => {
  const name = zn.name.trim();
  const externalId = zn.external_id?.trim();
  if (externalId) return `${name || `Zone #${zn.id}`} (external ID ${externalId})`;
  return name ? `${name} #${zn.id}` : `Zone #${zn.id}`;
};

export const zoneLabelOf = (
  rows: readonly { id: number; name: string; external_id: string | null }[],
  zn: { id: number; name: string; external_id: string | null },
  truncated = false,
) => {
  if (!masterNameNeedsQualifier(rows, zn, truncated)) return zn.name.trim() || `Zone #${zn.id}`;
  const base = zoneQualifiedName(zn);
  return rows.some((o) => o.id !== zn.id && zoneQualifiedName(o) === base) ? `${base} #${zn.id}` : base;
};

/** Kualifikasi preset memakai nama tipe ONU-nya (kolom
 *  identitas baris preset) bila tipe itu terbaca dari katalog
 *  termuat; tipe yang belum terbaca jatuh ke id, bukan ke
 *  label keadaan katalog. Nama tipe dinilai per baris lewat
 *  typeNameOf supaya tabrakan kualifikasi (nama dan tipe sama
 *  milik pemilik lain) ikut jatuh ke id. */
export const presetLabelOf = <T extends { id: number; name: string }>(
  rows: readonly T[],
  p: T,
  truncated = false,
  typeNameOf?: (row: T) => string | null | undefined,
) => {
  if (!masterNameNeedsQualifier(rows, p, truncated)) return p.name.trim() || `Preset #${p.id}`;
  const qualified = (row: T) => {
    const t = typeNameOf?.(row)?.trim();
    const name = row.name.trim();
    if (t) return `${name || `Preset #${row.id}`} (${t})`;
    return name ? `${name} #${row.id}` : `Preset #${row.id}`;
  };
  const base = qualified(p);
  return rows.some((o) => o.id !== p.id && qualified(o) === base) ? `${base} #${p.id}` : base;
};

/** Nama profil TR-069 dinilai hasil trim: nama kosong/spasi-saja
 *  (baris impor lama) jatuh ke "TR-069 profile #id" supaya opsi
 *  dropdown Authorize dan judul/label Settings TR-069 tidak
 *  kosong polos. Satu helper bersama untuk kedua tempat
 *  (putaran 637, 639). */
export const tr069ProfileNameOf = (p: { id: number; name: string }) =>
  p.name.trim() || `TR-069 profile #${p.id}`;

/** Label metode konfigurasi ONU dinilai hasil trim: hanya nilai
 *  persis tr069/omci yang mengaku TR-069/OMCI, nilai warisan di
 *  luar keduanya tampil apa adanya, dan kosong/null kembali null
 *  supaya pemanggil menampilkan strip belum diketahui. Bentuk
 *  lama `=== "tr069" ? TR-069 : OMCI` mengaku OMCI untuk nilai
 *  tak dikenal, spasi-saja, bahkan data yang belum terbaca
 *  (putaran 652, pola vlanModeLabel). Perbandingan tanpa peka
 *  huruf (putaran 661): TR069/OMCI berhuruf besar lama lolos
 *  mentah melewati label kanoniknya. */
export const configMethodLabel = (method: string | null | undefined) => {
  const m = method?.trim();
  if (!m) return null;
  const key = m.toLowerCase();
  return key === "tr069" ? "TR-069" : key === "omci" ? "OMCI" : m;
};

/** Nama tipe ONU dinilai hasil trim: nama kosong/spasi-saja
 *  (baris warisan/adopsi) jatuh ke "ONU type #id" supaya opsi
 *  dropdown Authorize, modal Change ONU type, dan drawer
 *  Preset serta judul/label Settings ONU Types tidak kosong
 *  polos. Satu helper bersama untuk semua tempat
 *  (putaran 636, 640). */
export const onuTypeNameOf = (t: { id: number; name: string }) =>
  t.name.trim() || `ONU type #${t.id}`;

/** Nama zone/splitter/profil kecepatan dinilai hasil trim
 *  (putaran 642, pola oltNameOf putaran 641): nama kosong
 *  atau spasi-saja (baris warisan/impor) jatuh ke
 *  "Zone/Splitter/Profile #id" supaya opsi Authorize, modal
 *  Location, induk SplitterDrawer, dan label filter
 *  Configured tidak kosong polos. Permukaan yang memuat
 *  daftarnya tetap memakai zoneLabelOf/splitterLabelOf
 *  untuk kualifikasi nama berulang; helper ini untuk
 *  permukaan yang hanya membawa id + nama. */
export const zoneNameOf = (zn: { id: number; name: string }) =>
  zn.name.trim() || `Zone #${zn.id}`;
export const splitterNameOf = (s: { id: number; name: string }) =>
  s.name.trim() || `Splitter #${s.id}`;
export const speedProfileNameOf = (p: { id: number; name: string }) =>
  p.name.trim() || `Profile #${p.id}`;

/** Label opsi VLAN dari nomor + nama (putaran 642): nama
 *  kosong/spasi-saja lama menyisakan pemisah menggantung
 *  ("15 · " di Authorize/Configured, "15 -    " di modal
 *  port) atau lolos cek kebenaran string spasi. Nama kosong
 *  cukup dinyatakan nomornya, yang memang identitas VLAN
 *  itu; pemisah diseragamkan "·" seperti opsi VLAN lain. */
export const vlanOptionLabel = (number: number, name: string | null | undefined) => {
  const clean = name?.trim();
  return clean ? `${number} · ${clean}` : `${number}`;
};

/** Speed profil dari kbps sebagai pasangan angka + satuan, satu
 *  sumber untuk halaman Speed Profile, dropdown Authorize, dan drawer
 *  Preset supaya angka yang sama tidak tampil berbeda antar tempat.
 *  Satuan mengikuti besar laju: di bawah 1000 kbps tetap kbps (64 kbps
 *  tidak terbaca 0,1 Mbps), 1000 Mbps ke atas memakai Gbps dengan
 *  desimal seperlunya sampai tiga angka supaya 1.024 Mbps tidak
 *  menyusut jadi 1,0 Gbps. Varian tabel selalu menyisakan satu
 *  desimal supaya koma sejajar antar baris (20,0 di atas 307,2),
 *  seperti kolom Rx yang selalu fmt1; teks berjalan membuang desimal
 *  nol (100 Mbps). Ambang satuan sama di kedua varian supaya kolom
 *  dan teks berjalan tidak menyebut satuan berbeda untuk laju sama. */
export function profileSpeedParts(kbps: number, table = false): { value: string; unit: string } {
  /* Laju tak hingga/negatif bukan bacaan (keluarga putaran
     396): NaN lolos kedua ambang di bawah dan tercetak
     "NaN Mbps" di Speed Profile dan ringkasan Authorize. */
  if (!Number.isFinite(kbps) || kbps < 0) return { value: "—", unit: "" };
  if (kbps < 1000) return { value: nf.format(kbps), unit: "kbps" };
  /* Ambang Gbps mulai 999.950 kbps, bukan 1.000.000: laju
     999.950-999.999 kbps membulat menjadi "1000.0 Mbps" pada satu
     desimal, angka yang menurut aturan satuan di atas seharusnya
     sudah Gbps; ia tampil "1.0 Gbps" (putaran 390). */
  if (kbps >= 999_950) {
    const gbps = kbps / 1_000_000;
    const fixed = gbps.toFixed(3).replace(/0+$/, "").replace(/\.$/, table ? ".0" : "");
    return { value: fixed, unit: "Gbps" };
  }
  const [int, frac] = (kbps / 1000).toFixed(table || kbps % 1000 ? 1 : 0).split(".");
  const grouped = int.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return { value: frac ? `${grouped}.${frac}` : grouped, unit: "Mbps" };
}

export const profileMbps = (kbps: number) => {
  const p = profileSpeedParts(kbps);
  return p.unit ? `${p.value} ${p.unit}` : p.value;
};

export const profileMbpsTable = (kbps: number) => {
  const p = profileSpeedParts(kbps, true);
  return p.unit ? `${p.value} ${p.unit}` : p.value;
};

/** Laju profil tampil satu bahasa mono/sans (angka mono, satuan sans
 *  kecil redup, pola OpticalBadge dan SpeedValue Speed Profile):
 *  string profileMbps utuh di dalam span mono ikut memono-kan satuan
 *  Mbps/kbps/Gbps, menyimpang dari semua satuan lain di aplikasi
 *  (putaran 164: segmen laju Preset dan Ringkasan Authorize).
 *  `table` memakai varian desimal tabel profileSpeedParts. */
export function ProfileSpeed({ kbps, table = false }: { kbps: number; table?: boolean }) {
  const p = profileSpeedParts(kbps, table);
  return (
    <span className="whitespace-nowrap">
      <span className="font-mono-num">{p.value}</span>{" "}
      <span className="font-sans text-[11px] font-normal text-muted">{p.unit}</span>
    </span>
  );
}

/** Nama profil yang sudah mengkodekan lajunya sendiri (mis. "20Mbps"
 *  untuk 20000 kbps) tidak perlu diulang sebagai "20Mbps · 20 Mbps".
 *  Perbandingan mengabaikan spasi, titik ribuan, dan koma desimal. */
const normSpeedText = (s: string) =>
  s.toLowerCase().replace(/[\s,]/g, "");
export const profileSpeedRedundant = (name: string, kbps: number | null | undefined) =>
  !!kbps && normSpeedText(name) === normSpeedText(profileMbps(kbps));

/** Label profil "nama · laju" satu sumber untuk dropdown dan daftar;
 *  laju disembunyikan bila nama profil sudah menyebut laju yang sama. */
export const profileLabel = (name: string, kbps: number | null | undefined) =>
  kbps && !profileSpeedRedundant(name, kbps) ? `${name} · ${profileMbps(kbps)}` : name;

/** Label putus per status ONU untuk penanda grafik (Detail ONU dan
 *  Graph Data memakai peta yang sama, bukan dua salinan): dying_gasp
 *  dilabeli Dying Gasp mengikuti pill status di halaman yang sama,
 *  power_off tetap PowerDown; gabungan keduanya di Dashboard tetap
 *  bernama PowerDown karena menjumlahkan dua status. Nilai dinilai
 *  hasil trim tanpa peka huruf (putaran 660, pola label kosong
 *  652-659): status kosong/spasi-saja (baris warisan/impor) lama
 *  tampil kosong polos sebelum waktu putus di penanda grafik dan
 *  segmen Graph Data, dan nilai bertepi spasi atau berhuruf besar
 *  lolos mentah melewati petanya; kini yang kosong dinyatakan
 *  Unknown dan nilai asing tak kosong tampil apa adanya hasil trim. */
const DROP_LABEL: Record<string, string> = {
  los: "LOS, fiber cable cut", dying_gasp: "Dying Gasp", power_off: "PowerDown",
  offline: "Not responding", unknown: "Unknown",
};
export const dropLabel = (status: string) => {
  const clean = status.trim();
  if (!clean) return "Unknown";
  return DROP_LABEL[clean.toLowerCase()] ?? clean;
};

/** Status putus terkonfirmasi perangkat: hanya status ini yang
 *  membuktikan traffic kini 0. Status unknown dan nilai asing
 *  berarti keadaan kini belum terbaca, jadi klaim "current
 *  traffic 0 Mbps" tidak boleh lahir darinya (putaran 315,
 *  menyapu kelas yang sama di Graph Data dan kartu optik
 *  Detail ONU). Dinilai hasil trim tanpa peka huruf (putaran
 *  661): LOS berhuruf besar/bertepi spasi lama tidak terhitung
 *  putus terkonfirmasi. */
export const confirmedDownStatus = (status: string) =>
  ["offline", "los", "dying_gasp", "power_off"].includes(status.trim().toLowerCase());

/** Label waktu penanda putus: jam saja bila hari yang sama, bertanggal
 *  bila beda hari (prototipe putaran 17). Hari dan jam mengikuti
 *  Asia/Jakarta seperti seluruh tampilan waktu; cap tidak sah tampil
 *  strip, tidak melempar galat saat render. */
export function dropWhen(iso: string): string {
  const d = parseIso(iso);
  if (!d) return "—";
  const sameDay = jakartaDayKey(d.getTime()) === jakartaDayKey(Date.now());
  const time = timeFmt.format(d);
  if (sameDay) return time;
  return `${dayMonthFmt.format(d)} ${time}`;
}
