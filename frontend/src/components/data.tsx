import { Globe, GlobeX, LinkBreak, Plug, Power, Prohibit, Question, Warning } from "@phosphor-icons/react";
import type { Icon } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { IconTile } from "./ui/KpiCard";
import { Button } from "./ui/button";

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
  los: ["LOS · kabel/serat putus", LinkBreak, "text-down"],
  dying_gasp: ["Dying Gasp · listrik pelanggan mati", Plug, "text-down"],
  power_off: ["Mati listrik", Power, "text-down"],
  disabled: ["Dinonaktifkan operator", Prohibit, "text-idle"],
  unknown: ["Belum diketahui", Question, "text-idle"],
  unreachable: ["Tak terjangkau", Warning, "text-down"],
};

/** Warna teks kanonik satu status (satu-satunya sumber; dipakai StatusBadge
 *  di sini dan kapsul `ui/StatusBadge`, supaya tint latar kapsul selalu
 *  mengikuti peta ONU_STATUS ini, bukan salinan kedua). */
export function statusTone(status: string): string {
  return ONU_STATUS[status]?.[2] ?? "text-idle";
}

/** Label teks kanonik satu status (Quick Search): dari peta yang sama
 *  dengan badge, bukan salinan label kedua. */
export function statusLabel(status: string): string {
  return ONU_STATUS[status]?.[0] ?? "Belum diketahui";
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

/** Label Indonesia untuk kode sebab putus mentah perangkat
 *  (`onus.last_down_reason`). Satu sumber: badge status, meta kartu
 *  Configured, dan sebab putus Detail ONU memakai peta ini, bukan
 *  menampilkan kode mentah seperti "dying_gasp" ke operator. */
const REASON_LABEL: Record<string, string> = {
  los: "Kabel fiber putus (LOS)",
  dying_gasp: "Dying Gasp",
  power_off: "Mati listrik",
  offline: "Tidak merespons",
  unknown: "Belum diketahui",
  position_reused_by_new_serial: "Posisi dipakai nomor seri baru",
};

export function reasonLabel(reason: string | null | undefined): string | null {
  const r = (reason ?? "").trim();
  if (!r) return null;
  return REASON_LABEL[r] ?? r.replace(/_/g, " ");
}

/** `reason` = sebab putus TERAKHIR dari perangkat (`last_down_reason`).
 *  Saat ONU online sebab itu riwayat, bukan keadaan kini: label tampil
 *  hanya "Online" dan sebabnya pindah ke tooltip ("putus terakhir:…"),
 *  supaya tidak terbaca "Online (dying_gasp)". Saat tidak online, sebab
 *  ikut label hanya bila menambah informasi di luar label statusnya
 *  (status dying_gasp + sebab dying_gasp tidak didobelkan). */
export function StatusBadge(
  { status, reason, withLabel = true }:
  { status: string; reason?: string | null; withLabel?: boolean },
) {
  const [label, Ikon] = ONU_STATUS[status] ?? ["Belum diketahui", Question, "text-idle"];
  const color = statusTone(status);
  const sebab = reasonLabel(reason);
  const showSebab = sebab !== null && status !== "online"
    && (reason ?? "").trim() !== status && !label.includes(sebab);
  const visible = showSebab ? `${label} (${sebab})` : label;
  const full = sebab && status === "online" ? `${label} · putus terakhir: ${sebab}` : visible;
  return (
    <span className={`inline-flex max-w-full min-w-0 items-center gap-1.5 ${color}`} title={full}>
      <Ikon size={18} aria-hidden className="shrink-0" />
      <span className={withLabel ? "truncate" : "sr-only"}>{visible}</span>
    </span>
  );
}

export type RxBucket = "good" | "fair" | "weak" | "critical";

/** PRD 3.4.2 / DESIGN 3 (c3): one bucket rule everywhere. null = LOS / no reading.
 *  Batasnya WAJIB sama dengan rx_bucket() di backend/app/core/signal.py (filter tabel
 *  Configured + export CSV dihitung di server) — kalau salah satu diubah, ubah keduanya. */
export function rxBucket(dbm: number | null): RxBucket | null {
  // Bacaan sah hanya -40 s/d <0 dBm (core.signal.valid_rx_dbm): nilai
  // >= 0 atau di bawah lantai sentinel adalah artefak tanpa bacaan.
  if (dbm === null || dbm >= 0 || dbm < -40) return null;
  if (dbm > -8 || dbm <= -28) return "critical";
  if (dbm < -27) return "weak";
  if (dbm < -25) return "fair";
  return "good";
}

/** Label bucket Indonesia satu sumber: dipakai kapsul Rx, filter Configured,
 *  distribusi Dashboard, dan legenda grafik sinyal. */
export const RX_BUCKETS: Record<RxBucket, { label: string; color: string }> = {
  critical: { label: "Kritis", color: "bg-signal-critical" },
  weak: { label: "Lemah", color: "bg-signal-weak" },
  fair: { label: "Cukup", color: "bg-signal-fair" },
  good: { label: "Baik", color: "bg-signal-good" },
};

/** SATU bar bersama (DRY): dipakai UsageBar (crud.tsx) dan OltSyncProgress.
 *  `pct` = persen 0–100 (dipotong di sini), `tone` = kelas warna isi, `className`
 *  = lebar track (w-12 untuk UsageBar, w-24 untuk sinkron). Transisi lebar 300ms
 *  yang sama di semua pemakai, dimatikan oleh prefers-reduced-motion. */
export function Bar({ pct, tone = "bg-fiber", className = "w-12" }: { pct: number; tone?: string; className?: string }) {
  const clamped = Math.max(0, Math.min(100, pct));
  return (
    // Track color-mix muted, bukan bg-sunken: di tema gelap sunken
    // (#1e1e1e) nyaris sama dengan permukaan kartu (#141414) sehingga
    // jalur bar hilang dan isian kecil terbaca melayang.
    <span className={`flex h-[7px] overflow-hidden rounded-full ${className} bg-[color-mix(in_srgb,var(--text-muted)_24%,transparent)]`} aria-hidden>
      <span className={`h-full transition-[width] duration-300 ease-out motion-reduce:transition-none ${tone}`} style={{ width: `${clamped}%` }} />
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
        <header className="flex items-center justify-between gap-2 pb-2">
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
  return (
    <div className="mb-5 flex min-h-12 flex-wrap items-center justify-between gap-x-4 gap-y-3 max-lg:min-h-0">
      <div className="flex min-w-0 flex-1 items-center gap-2.5">
        {icon && <span className="max-lg:hidden"><IconTile icon={icon} size="sm" /></span>}
        <div className="min-w-0">
          <h1 className="text-xl font-bold max-lg:sr-only">{title}</h1>
          {meta && <p className="text-sm leading-snug text-muted">{meta}</p>}
        </div>
      </div>
      {children && <div className={`flex min-w-0 flex-wrap items-center justify-end gap-2 ${actionsClassName}`}>{children}</div>}
    </div>
  );
}

export function Skeleton({ rows = 3, text }: { rows?: number; text: string }) {
  return (
    <div className="p-4" aria-busy>
      <p className="mb-2 text-muted">{text}</p>
      {Array.from({ length: Math.min(rows, 8) }, (_, i) => (
        /* h-[42px]: setinggi baris tabel asli (§5/§8) supaya tinggi kartu tidak
           berubah saat data datang. Semua pemakai Skeleton adalah konteks
           tabel/daftar, jadi aman sebagai default global. */
        <div key={i} className="mb-1 h-[42px] rounded-sm bg-sunken" />
      ))}
    </div>
  );
}

/** Skeleton khusus kartu grafik: bentuknya meniru grafik (blok tinggi + baris
 *  sumbu tipis), bukan bar generik — jadi kartu tidak melompat tinggi/bentuk
 *  saat data datang. Tanpa pulse/shimmer (dilarang DESIGN.md). Pemakaian di
 *  kartu grafik OnuDetail bukan file tahap ini, jadi tidak diganti di sini. */
export function ChartSkeleton() {
  return (
    <div className="p-4" aria-busy>
      <span className="sr-only">Memuat grafik</span>
      {/* Latar sunken penuh + garis kisi: versi /20 nyaris tak terlihat di
          mode gelap (sunken #1e1e1e di atas surface #141414) sehingga
          keadaan memuat terbaca sebagai grafik kosong yang rusak. */}
      <div className="flex h-36 flex-col justify-between rounded-md border border-line bg-sunken px-3 py-4" aria-hidden>
        <div className="border-t border-line" />
        <div className="border-t border-line" />
        <div className="border-t border-line" />
        <div className="border-t border-line" />
      </div>
      <div className="mt-2 h-1 rounded-sm bg-line" aria-hidden />
    </div>
  );
}

export function ErrorState({ message, cause, onRetry }: { message: string; cause?: string; onRetry?: () => void }) {
  return (
    <div className="flex flex-wrap items-center gap-3 p-4" role="alert">
      <p className="text-down">{message}</p>
      {onRetry && <Button onClick={onRetry}>Coba lagi</Button>}
      {cause && <p className="w-full text-xs text-muted">{cause}</p>}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="flex flex-wrap items-center justify-center gap-3 p-6 text-center text-muted">{children}</div>;
}

// en-GB gives HH:MM with a colon; id-ID would print 19.15.
const timeFmt = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const dateTimeFmt = new Intl.DateTimeFormat("id-ID", { dateStyle: "short", timeStyle: "short" });

export const fmtTime = (iso: string | null) => (iso ? timeFmt.format(new Date(iso)) : "—");
export const fmtDateTime = (iso: string | null) => (iso ? dateTimeFmt.format(new Date(iso)) : "—");
/** Sama seperti fmtDateTime plus detik, untuk detail yang butuh ketelitian
 *  detik (detail Log): gaya tanggalnya tetap satu, bukan toLocaleString
 *  bawaan yang menulis tahun empat digit tanpa nol di depan. */
const dateTimeSecFmt = new Intl.DateTimeFormat("id-ID", { dateStyle: "short", timeStyle: "medium" });
export const fmtDateTimeSec = (iso: string | null) => (iso ? dateTimeSecFmt.format(new Date(iso)) : "—");

/** Label PON format penuh rak/slot/port[:indeks] (rak ZTE selalu 1),
 *  sama di semua permukaan (prototipe putaran 14: desktop tidak lagi
 *  membuang rak). Nilai API tetap slot/port terpisah. */
export const ponLabel = (slot: number, port: number, onuIndex?: number | null) =>
  `1/${slot}/${port}${onuIndex === undefined ? "" : `:${onuIndex ?? "—"}`}`;

/** Waktu relatif Indonesia, pola wireframe Unconfigured ("2 mnt"): menit
 *  "mnt", jam "jam", hari "hari" (bukan "h" yang terbaca jam). Di bawah
 *  satu menit tampil "baru saja", bukan "0 mnt". Dipakai Logs,
 *  Unconfigured, Configured, dan tab Port PON. */
export function fmtAgo(iso: string | null) {
  if (!iso) return "—";
  const m = Math.floor((Date.now() - new Date(iso).getTime()) / 60000);
  if (m < 1) return "baru saja";
  if (m < 60) return `${m} mnt`;
  // Di bawah 3 jam sisa menit ikut disebut: "1 jam" untuk 103 menit
  // menyembunyikan hampir satu jam, padahal log diurutkan per menit.
  if (m < 180) {
    const h = Math.floor(m / 60);
    const rest = m % 60;
    return rest ? `${h} jam ${rest} mnt` : `${h} jam`;
  }
  if (m < 1440) return `${Math.floor(m / 60)} jam`;
  return `${Math.floor(m / 1440)} hari`;
}

/** Label peran tampil satu sumber (menu avatar Layout dan halaman
 *  pengguna): peran "user" tampil "Pengguna" di semua permukaan,
 *  bukan "User" di satu tempat dan "Pengguna" di tempat lain. */
export const ROLE_LABEL: Record<string, string> = {
  superadmin: "Superadmin", admin: "Admin", user: "Pengguna",
};

/** Label mode port Ethernet/WiFi satu sumber (popup port dan tabel
 *  port Detail ONU): nilai perangkat tetap Inggris, label tampil
 *  Indonesia mengikuti tab Uplink dan VLAN (Akses, Transparan). */
export const ETH_MODE_LABEL: Record<string, string> = {
  lan: "LAN", access: "Akses", hybrid: "Hybrid", trunk: "Trunk", transparent: "Transparan",
};
export const ethModeLabel = (mode: string) => ETH_MODE_LABEL[mode] ?? mode;
export const ETH_MODE_OPTIONS = Object.entries(ETH_MODE_LABEL)
  .map(([value, label]) => ({ value, label }));

export const nf = new Intl.NumberFormat("id-ID");

/** Desimal koma Indonesia untuk nilai ukur tampil (dBm, Mbps, km): satu
 *  sumber supaya pill Rx, angka besar Detail ONU, dan tabel tidak lagi
 *  bercampur titik dan koma. Format mesin (CSV) tidak memakai ini. */
export const fmt1 = (v: number) => v.toFixed(1).replace(".", ",");
export const fmt2 = (v: number) => v.toFixed(2).replace(".", ",");

/** Nama vendor OLT tampil dengan kapital mereknya (data backend huruf
 *  kecil: zte, cdata, ...). Satu sumber untuk kepala Detail OLT, tab
 *  Detail OLT, dan Graph Data supaya tidak tampil "zte C320". */
const VENDOR_LABEL: Record<string, string> = {
  zte: "ZTE", cdata: "CDATA", fiberhome: "FiberHome", huawei: "Huawei", vsol: "VSOL",
};
export const vendorLabel = (v: string) =>
  VENDOR_LABEL[v.toLowerCase()] ?? (v ? v[0].toUpperCase() + v.slice(1) : v);

/** Kecepatan profil dari kbps: desimal koma satu angka bila ada pecahan,
 *  utuh bila bulat (307,2 Mbps, 100 Mbps). Satu sumber untuk halaman
 *  Speed Profile, dropdown Authorize, dan drawer Preset supaya angka
 *  yang sama tidak tampil 307 di satu tempat dan 307,2 di tempat lain.
 *  Laju 1000 Mbps ke atas memakai Gbps (1.024 Mbps terbaca 1,0 Gbps,
 *  bukan deretan digit Mbps yang sulit dibandingkan sekilas). */
export const profileMbps = (kbps: number) => {
  if (kbps >= 1_000_000) {
    const gbps = kbps / 1_000_000;
    return `${Number.isInteger(gbps) ? nf.format(gbps) : fmt1(gbps)} Gbps`;
  }
  const [int, frac] = (kbps / 1000).toFixed(kbps % 1000 ? 1 : 0).split(".");
  const grouped = int.replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  return `${frac ? `${grouped},${frac}` : grouped} Mbps`;
};

/** Varian kolom tabel profileMbps: selalu satu desimal supaya koma
 *  desimal sejajar antar baris (20,0 di atas 307,2), seperti kolom Rx
 *  yang selalu fmt1. Dropdown dan teks berjalan tetap profileMbps.
 *  Ambang Gbps sama dengan profileMbps supaya kolom dan teks berjalan
 *  tidak menyebut satuan berbeda untuk laju yang sama. */
export const profileMbpsTable = (kbps: number) => {
  if (kbps >= 1_000_000) return `${fmt1(kbps / 1_000_000)} Gbps`;
  const [int, frac] = (kbps / 1000).toFixed(1).split(".");
  const grouped = int.replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  return `${grouped},${frac} Mbps`;
};

/** Nama profil yang sudah mengkodekan lajunya sendiri (mis. "20Mbps"
 *  untuk 20000 kbps) tidak perlu diulang sebagai "20Mbps · 20 Mbps".
 *  Perbandingan mengabaikan spasi, titik ribuan, dan koma desimal. */
const normSpeedText = (s: string) =>
  s.toLowerCase().replace(/[\s.]/g, "").replace(",", ".");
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
 *  bernama PowerDown karena menjumlahkan dua status. */
const DROP_LABEL: Record<string, string> = {
  los: "LOS, kabel fiber putus", dying_gasp: "Dying Gasp", power_off: "PowerDown",
  offline: "Tidak merespons", unknown: "Belum diketahui",
};
export const dropLabel = (status: string) => DROP_LABEL[status] ?? status;

/** Label waktu penanda putus: jam saja bila hari yang sama, bertanggal
 *  bila beda hari (prototipe putaran 17). */
export function dropWhen(iso: string): string {
  const d = new Date(iso);
  const now = new Date();
  const sameDay = d.getDate() === now.getDate() && d.getMonth() === now.getMonth() && d.getFullYear() === now.getFullYear();
  const time = d.toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit", hour12: false });
  return sameDay ? time : `${d.getDate()}/${d.getMonth() + 1} ${time}`;
}
