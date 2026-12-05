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
  los: ["LOS · kabel/serat putus", LinkBreak, "text-down"],
  dying_gasp: ["Dying Gasp · listrik pelanggan mati", Plug, "text-down"],
  power_off: ["Mati listrik", Power, "text-down"],
  disabled: ["Dinonaktifkan operator", Prohibit, "text-idle"],
  unknown: ["Belum diketahui", Question, "text-idle"],
  unreachable: ["Tak terjangkau", Warning, "text-down"],
};

/** Kunci status tampilan satu ONU: admin_state disabled selalu menang
 *  atas status perangkat, supaya ONU yang dinonaktifkan admin terbaca
 *  Nonaktif di semua permukaan (Configured, Detail ONU, tab OLT,
 *  Graph Data, Dashboard), bukan berlabel status perangkat di sebagian
 *  tempat. Satu-satunya sumber aturan ini. */
export function onuStatusKey(o: { status: string; admin_state?: string | null }): string {
  return o.admin_state === "disabled" ? "disabled" : o.status;
}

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
 *  supaya tidak terbaca "Online (dying_gasp)". Status "unknown" sama:
 *  keadaan kini belum terbaca, jadi sebab terakhir tidak boleh tampil
 *  seolah keadaan kini ("Belum diketahui (Kabel fiber putus (LOS))"
 *  terbaca serat sedang putus padahal statusnya belum terbaca); sebabnya
 *  cukup di tooltip. Saat status putus pasti, sebab ikut label hanya
 *  bila menambah informasi di luar label statusnya (status dying_gasp
 *  + sebab dying_gasp tidak didobelkan). */
/** Pecahan label status untuk tampilan kapsul: `short` masuk kapsul,
 *  `detail` (sebab pada label seperti "Dying Gasp · listrik pelanggan
 *  mati" dan sebab putus perangkat) tampil sebagai teks redup di luar
 *  kapsul supaya kapsul radius penuh tidak tumbuh jadi balok dua baris
 *  (putaran 20). `full` adalah teks lengkap untuk tooltip/pembaca
 *  layar. Aturan sebab sama seperti sebelumnya: sebab riwayat (online/
 *  unknown) hanya di tooltip, sebab yang mendobel label tidak diulang. */
export function statusParts(status: string, reason?: string | null): { short: string; detail: string | null; full: string } {
  const [label] = ONU_STATUS[status] ?? ["Belum diketahui", Question, "text-idle"];
  const sebab = reasonLabel(reason);
  const sebabRiwayat = status === "online" || status === "unknown" || !(status in ONU_STATUS);
  const showSebab = sebab !== null && !sebabRiwayat
    && (reason ?? "").trim() !== status && !label.includes(sebab);
  const [short, ...rest] = label.split(" · ");
  const detailParts = [...rest, ...(showSebab && sebab ? [sebab] : [])];
  const detail = detailParts.length > 0 ? detailParts.join(" · ") : null;
  const visible = detail ? `${short} · ${detail}` : short;
  const full = sebab && sebabRiwayat ? `${label} · putus terakhir: ${sebab}` : visible;
  return { short, detail, full };
}

/** Ikon status saja dari peta ONU_STATUS yang sama (kapsul ui). */
export function StatusGlyph({ status, size = 18 }: { status: string; size?: number }) {
  const [, Ikon] = ONU_STATUS[status] ?? ["Belum diketahui", Question, "text-idle"];
  return <Ikon size={size} aria-hidden className="shrink-0" />;
}

export function StatusBadge(
  { status, reason, withLabel = true }:
  { status: string; reason?: string | null; withLabel?: boolean },
) {
  const color = statusTone(status);
  const { short, detail, full } = statusParts(status, reason);
  const visible = detail ? `${short} · ${detail}` : short;
  return (
    <span className={`inline-flex max-w-full min-w-0 items-center gap-1.5 ${color}`} title={full}>
      <StatusGlyph status={status} />
      {/* Label membungkus, tidak terpotong elipsis: "Dying Gasp ·
          listrik pelanggan mati" di kolom Status Daftar ONU dulu
          tampil "listrik pelanggan m..." (putaran 18). Sebab tampil
          redup sesudah label pendeknya (putaran 20). */}
      <span className={withLabel ? "leading-snug" : "sr-only"}>
        {withLabel ? <>{short}{detail && <span className="font-normal opacity-80"> · {detail}</span>}</> : visible}
      </span>
    </span>
  );
}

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
 *  grafik sinyal. `color` adalah fill (dot/bar/segmen), `text` adalah
 *  warna teks label/angka bucket yang lolos AA. Fair amber dan Weak
 *  oranye dibedakan sejak putaran 17 supaya batas -27 terbaca; jangan
 *  menulis ulang pasangan warna ini di komponen mana pun. */
export const RX_BUCKETS: Record<RxBucket, { label: string; color: string; text: string }> = {
  critical: { label: "Kritis", color: "bg-signal-critical", text: "text-down" },
  weak: { label: "Lemah", color: "bg-signal-weak", text: "text-signal-weak-text" },
  fair: { label: "Cukup", color: "bg-signal-fair", text: "text-warn" },
  good: { label: "Baik", color: "bg-signal-good", text: "text-up" },
};

/** Signal bar 3 segmen (DESIGN §1): motif level sinyal di bawah angka Rx.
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
        <header className="flex items-center justify-between gap-2 pb-4">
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
    <div className="mb-5 flex min-h-12 flex-wrap items-center justify-between gap-x-4 gap-y-3 max-lg:min-h-0 max-lg:flex-col max-lg:items-stretch">
      <div className="flex min-w-0 flex-1 items-center gap-2.5 max-lg:flex-none">
        {icon && <span className="max-lg:hidden"><IconTile icon={icon} size="sm" /></span>}
        <div className="min-w-0">
          <h1 className="text-xl font-bold text-balance max-lg:sr-only">{title}</h1>
          {/* break-words: token panjang tanpa spasi (host:port di meta VPN)
              meluber menimpa tombol aksi di mobile bila tidak bisa patah. */}
          {meta && <p className="mt-1 text-sm leading-snug break-words text-muted">{meta}</p>}
        </div>
      </div>
      {children && <div className={`flex shrink-0 flex-wrap items-center justify-end gap-2 max-lg:justify-start ${actionsClassName}`}>{children}</div>}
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

/** Keadaan gagal satu bentuk dengan EmptyState: ikon peringatan, pesan,
 *  sebab opsional, lalu satu aksi, rata tengah dengan ruang napas lega.
 *  Bentuk lama (teks merah rata kiri sebaris tombol) membuat keadaan
 *  gagal halaman penuh terbaca sebagai teks lepas tanpa bingkai dan
 *  tidak sekeluarga dengan keadaan kosong. `page` membungkusnya dalam
 *  kartu untuk keadaan yang menjadi seluruh isi halaman; tanpa `page`
 *  ia duduk di dalam kartu atau panel pemanggil. */
export function ErrorState({ message, cause, onRetry, retryBusy, retryLabel, action, page = false }: {
  message: string; cause?: string; onRetry?: () => void; retryBusy?: boolean;
  /** Nama tombol Coba lagi untuk pembaca layar; bawaannya menyebut pesannya. */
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
        <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
          {onRetry && <Button variant="fiber" aria-label={retryLabel ?? `Coba lagi: ${message}`} onClick={onRetry} busy={retryBusy}>Coba lagi</Button>}
          {action}
        </div>
      )}
    </div>
  );
  return page ? <Card className="mx-auto mt-10 max-w-xl">{body}</Card> : body;
}

/** Keadaan gagal halaman penuh: judul halaman lalu kartu ErrorState,
 *  sekeluarga NotFoundPage supaya halaman detail yang gagal dimuat
 *  tidak tampil sebagai teks lepas tanpa judul. */
export function ErrorPage({ title, message, cause, onRetry, retryBusy, action }: {
  title: string; message: string; cause?: string; onRetry?: () => void; retryBusy?: boolean; action?: ReactNode;
}) {
  return (
    <>
      <PageTitle title={title} />
      <ErrorState page message={message} cause={cause} onRetry={onRetry} retryBusy={retryBusy} retryLabel={`Coba lagi memuat ${title}`} action={action} />
    </>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="flex flex-wrap items-center justify-center gap-3 p-6 text-center text-muted">{children}</div>;
}

/** Banner penyegaran gagal (pola bersama semua permukaan berdata lama):
 *  penyegaran latar yang gagal tidak menghapus data terakhir yang sudah
 *  tampil; banner kecil ini menyatakan data yang tampil adalah data
 *  terakhir dan memberi jalan Coba lagi. ErrorState penuh hanya untuk
 *  keadaan belum pernah ada data. */
export function StaleBanner({ onRetry, message, busy }: { onRetry?: () => void; message?: string; busy?: boolean }) {
  return (
    <div role="status" className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-warn/30 bg-warn/10 px-4 py-3">
      <p className="text-sm font-medium text-warn">
        {message ?? "Penyegaran gagal. Data yang tampil adalah data terakhir."}
      </p>
      {onRetry && (
        <Button size="sm" variant="secondary" className="ml-auto" aria-label={message ? `Coba lagi: ${message}` : "Coba lagi menyegarkan data"} onClick={onRetry} busy={busy}>Coba lagi</Button>
      )}
    </div>
  );
}

/** Tautan kembali satu bentuk untuk halaman detail: ikon panah + label
 *  daftar tujuan. Kembali lewat riwayat dalam aplikasi (navigate(-1))
 *  supaya filter, halaman, dan posisi gulir daftar asal dipertahankan;
 *  bila halaman dibuka langsung tanpa riwayat aplikasi (history.state
 *  react-router idx 0), jatuh ke rute daftar cadangan. Riwayat situs
 *  lain tidak pernah dipakai: idx hanya ada pada entri yang dibuat
 *  router aplikasi ini. */
export function BackLink({ to, label, className = "inline-flex" }: { to: string; label: string; className?: string }) {
  const navigate = useNavigate();
  const goBack = () => {
    const idx = (window.history.state as { idx?: number } | null)?.idx;
    if (typeof idx === "number" && idx > 0) navigate(-1);
    else navigate(to);
  };
  // Display tidak dikunci di kelas dasar: pemanggil yang menyembunyikan
  // tautan di mobile (hidden lg:inline-flex, karena top bar mobile sudah
  // punya tombol kembali) akan kalah oleh inline-flex dasar yang
  // sebidang, sehingga tautan tampil dobel. Display jadi nilai bawaan
  // className yang bisa diganti utuh oleh pemanggil.
  return (
    <button type="button" onClick={goBack}
            className={`min-h-11 items-center gap-1 text-sm text-brand-text hover:underline ${className}`}>
      <ArrowLeft size={16} aria-hidden /> {label}
    </button>
  );
}

/** Kartu halaman kosong satu bentuk: ikon, judul, satu kalimat, satu
 *  aksi utama kembali ke Dashboard. Dipakai halaman tidak ditemukan,
 *  halaman belum dibangun, dan gerbang peran supaya tiga layar itu
 *  seragam. Tombol memakai buttonClass (radius-md + hover), bukan pill:
 *  pill hanya untuk badge status (DESIGN §6). */
export function EmptyPageCard({ icon, title, detail, action }: { icon: ReactNode; title: string; detail: string; action?: ReactNode }) {
  return (
    <Card className="mx-auto mt-10 flex max-w-xl flex-col items-center px-6 py-14 text-center">
      <span aria-hidden className="mb-4 flex h-12 w-12 items-center justify-center rounded-full bg-subtle text-muted">
        {icon}
      </span>
      <h2 className="text-lg font-semibold text-ink">{title}</h2>
      <p className="mt-1.5 max-w-sm text-sm text-muted">{detail}</p>
      {action ?? (
        <Link to="/" className={`${buttonClass("primary", "md")} mt-6`}>
          Kembali ke Dashboard
        </Link>
      )}
    </Card>
  );
}

/** Halaman tidak ditemukan satu bentuk untuk rute tak dikenal dan alamat
 *  detail tak sah (mis. /olt/abc): judul, satu kalimat, satu aksi utama
 *  kembali ke Dashboard. Dipakai main.tsx (rute *) dan halaman detail
 *  yang id-nya tidak sah atau datanya 404. */
export function NotFoundPage({ title = "Alamat ini tidak ada di Nexfiber", detail = "Periksa kembali alamatnya, atau kembali ke Dashboard." }:
  { title?: string; detail?: string }) {
  return (
    <>
      <PageTitle title="Halaman tidak ditemukan" />
      <EmptyPageCard icon={<Compass size={24} />} title={title} detail={detail} />
    </>
  );
}

/** Seluruh tampilan waktu aplikasi memakai Asia/Jakarta (keputusan
 *  2026-12-03: aplikasi ISP Indonesia; Graph Data sudah memaksa Jakarta,
 *  halaman lain disamakan supaya jam yang sama tidak tampil berbeda
 *  antar halaman di browser luar WIB). Batas hari filter Log juga
 *  memakai zona ini. */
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
const dateFmt = new Intl.DateTimeFormat("id-ID", {
  day: "2-digit", month: "short", year: "2-digit", timeZone: APP_TIME_ZONE,
});
// Hari + bulan singkat tanpa tahun ("05 Des") untuk label ringkas:
// sumbu grafik dan penanda putus. Satu formatter bersama supaya
// permukaan ringkas tidak memformat tanggalnya sendiri-sendiri.
const dayMonthFmt = new Intl.DateTimeFormat("id-ID", {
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
 *  Graph Data, trafik tunnel VPN, counter TR-069, perkiraan volume
 *  sampel): basis 1024, satuan B sampai TB, desimal koma. Sebelumnya
 *  empat salinan lokal dengan basis dan presisi berbeda, dan salinan
 *  VPN berhenti di MB sehingga trafik di atas 1 GB tampil ribuan MB.
 *  Nilai tak terbaca (null, bukan angka, negatif) tampil strip,
 *  bukan mengarang nol. */
export function formatBytes(value: unknown): string {
  const n = typeof value === "number" ? value : Number(value);
  if (value == null || !Number.isFinite(n) || n < 0) return "—";
  if (n < 1024) return `${Math.round(n)} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let scaled = n / 1024;
  let unit = units[0];
  for (let i = 1; i < units.length && scaled >= 1024; i += 1) { scaled /= 1024; unit = units[i]; }
  /* Satu desimal sampai 100 supaya trafik 24,4 MB tidak kehilangan
     presisi; di atas itu bilangan bulat cukup. */
  return `${scaled.toFixed(scaled >= 100 ? 0 : 1).replace(".", ",")} ${unit}`;
}

/** Jam saja bila hari ini (Asia/Jakarta), bertanggal bila bukan: waktu
 *  sinkron terakhir kemarin tidak terbaca sebagai hari ini. */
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
 *  dulu, lalu nama perangkat. String kosong/berisi spasi berarti tidak
 *  ada nama (sinkron perangkat mengosongkan kolomnya), bukan nama
 *  kosong yang lolos dari `??`. Satu definisi untuk semua permukaan
 *  identitas (kartu/tabel Configured, Daftar ONU, Graph Data, cari
 *  cepat, Perlu perhatian) supaya ONU tanpa nama tidak tampil beda
 *  antarhalaman. Kolom data murni "Nama pelanggan" (mis. drawer
 *  splitter, yang kolom sebelahnya sudah nomor seri) tetap memakai
 *  strip kosong, bukan helper ini. */
export function onuName(o: { customer_name?: string | null; name?: string | null }): string | null {
  const customer = o.customer_name?.trim();
  if (customer) return customer;
  const device = o.name?.trim();
  return device ? device : null;
}

/** Judul identitas ONU: nama bila ada, nomor seri bila tidak ada nama
 *  (pola Graph Data dan Perlu perhatian Dashboard). Judul strip "—"
 *  tidak membedakan satu ONU tanpa nama dari ribuan lainnya; nomor
 *  seri membedakannya dan tetap jujur karena memang identitasnya. */
export function onuDisplayName(o: {
  customer_name?: string | null; name?: string | null; serial_number: string;
}): string {
  return onuName(o) ?? o.serial_number;
}

/** Label tipe ONU hasil deteksi perangkat (antrean Unconfigured dan
 *  formulir Otorisasi): sinkronisasi menulis "unknown" bila tipe belum
 *  teridentifikasi, dan kata Inggris mentah itu tidak boleh tampil apa
 *  adanya di UI Indonesia. Kosong dan "unknown" sama-sama berarti
 *  belum terdeteksi; tipe asli tampil apa adanya. */
export const detectedTypeLabel = (t: string | null | undefined) =>
  t == null || t.trim() === "" || t.trim().toLowerCase() === "unknown" ? "Tidak terdeteksi" : t;

/** Waktu relatif Indonesia, pola wireframe Unconfigured ("2 mnt"): menit
 *  "mnt", jam "jam", hari "hari" (bukan "h" yang terbaca jam). Di bawah
 *  satu menit tampil "baru saja", bukan "0 mnt". Dipakai Logs,
 *  Unconfigured, Configured, dan tab Port PON. */
export function fmtAgo(iso: string | null) {
  const d = parseIso(iso);
  if (!d) return "—";
  const m = Math.floor((Date.now() - d.getTime()) / 60000);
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
/** Label peran dengan cadangan: peran di luar daftar tampil apa
 *  adanya, tidak pernah kosong diam-diam di menu atau tabel. */
export const roleLabel = (role: string) => ROLE_LABEL[role] ?? role;

/** Label mode port Ethernet/WiFi satu sumber (popup port dan tabel
 *  port Detail ONU): nilai perangkat tetap Inggris, label tampil
 *  Indonesia mengikuti tab Uplink dan VLAN (Akses, Transparan). */
export const ETH_MODE_LABEL: Record<string, string> = {
  lan: "LAN", access: "Akses", hybrid: "Hybrid", trunk: "Trunk", transparent: "Transparan",
};
export const ethModeLabel = (mode: string) => ETH_MODE_LABEL[mode] ?? mode;
export const ETH_MODE_OPTIONS = Object.entries(ETH_MODE_LABEL)
  .map(([value, label]) => ({ value, label }));

/** Label kontrol DHCP port Ethernet satu sumber (popup port dan tabel
 *  port Detail ONU): nilai perangkat tetap Inggris (none/isp/onu/
 *  forbidden), label tampil Indonesia. Sebelumnya hanya popup yang
 *  menerjemahkan, tabel menampilkan token mentah "none". */
export const ETH_DHCP_LABEL: Record<string, string> = {
  none: "Tanpa kontrol", isp: "Dari ISP", onu: "Dari ONU", forbidden: "Dilarang",
};
export const ethDhcpLabel = (dhcp: string) => ETH_DHCP_LABEL[dhcp] ?? dhcp;
export const ETH_DHCP_OPTIONS = Object.entries(ETH_DHCP_LABEL)
  .map(([value, label]) => ({ value, label }));

/** Bentuk IPv4 untuk validasi klien form jaringan dan TR-069: galat
 *  tampil di bawah isian dengan kalimat Indonesia, bukan sebagai
 *  pesan umum sesudah permintaan terkirim. Backend tetap penegak
 *  terakhir. `ipv4ToNum` membandingkan rentang IP sumber ACL. */
export const ipv4Valid = (v: string) =>
  /^(\d{1,3}\.){3}\d{1,3}$/.test(v) && v.split(".").every((o) => Number(o) <= 255);
export const ipv4ToNum = (v: string) =>
  v.split(".").reduce((acc, o) => acc * 256 + Number(o), 0);

export const nf = new Intl.NumberFormat("id-ID");

/** Desimal koma Indonesia untuk nilai ukur tampil (dBm, Mbps, km): satu
 *  sumber supaya pill Rx, angka besar Detail ONU, dan tabel tidak lagi
 *  bercampur titik dan koma. Format mesin (CSV) tidak memakai ini. */
export const fmt1 = (v: number) => v.toFixed(1).replace(".", ",");
export const fmt2 = (v: number) => v.toFixed(2).replace(".", ",");
export const fmtDec = (v: number, digits: number) => v.toFixed(digits).replace(".", ",");

/** Suhu perangkat satu sumber untuk semua permukaan (kartu OLT
 *  Dashboard, Detail OLT, tabel PON, OLT Management, Graph Data):
 *  nilai tak terbaca tampil strip, bukan 0°C atau NaN°C. Menerima
 *  string karena sebagian respons membawa Decimal sebagai string. */
export const fmtTemp = (v: number | string | null | undefined) => {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? `${n.toFixed(0)}°C` : "—";
};

/** Persen beban satu sumber (CPU/RAM OLT dan kartu, progres sinkron):
 *  nilai tak terbaca tampil strip. */
export const fmtPct = (v: number | string | null | undefined) => {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  return Number.isFinite(n) ? `${n.toFixed(0)}%` : "—";
};

/** Ambang beban CPU/RAM satu sumber untuk bar metrik Monitoring, sel
 *  persen kartu OLT, dan strip kesehatan: >= 90 kritis, >= 75 tinggi.
 *  Sebelumnya tiga salinan angka yang sama di tiga berkas tab OLT. */
export const LOAD_WARN_PCT = 75;
export const LOAD_DOWN_PCT = 90;
export const loadTone = (pct: number) =>
  pct >= LOAD_DOWN_PCT ? "bg-down" : pct >= LOAD_WARN_PCT ? "bg-warn" : "bg-brand";

/** Uptime detik satu sumber untuk OLT dan perangkat TR-069. Nilai tak
 *  terbaca (kosong/bukan angka) tampil strip; 0 detik adalah bacaan
 *  sah sesaat sesudah boot dan tampil "0 menit". Menit ikut tampil
 *  bila ada supaya uptime 1 hari 2 jam 3 menit tidak kehilangan
 *  menitnya di permukaan mana pun. */
export const fmtUptime = (v: unknown) => {
  if (v === null || v === undefined) return "—";
  const n = Number(v);
  if (!Number.isFinite(n) || n < 0) return "—";
  const d = Math.floor(n / 86400), h = Math.floor((n % 86400) / 3600), m = Math.floor((n % 3600) / 60);
  if (d > 0) return m > 0 ? `${d} hari ${h} jam ${m} mnt` : `${d} hari ${h} jam`;
  return h > 0 ? `${h} jam ${m} mnt` : `${m} menit`;
};

/** Pasangan koordinat tampil 5 desimal satu sumber (Detail ONU,
 *  kartu dan tabel Zone/Splitter). Null bila salah satu kosong atau
 *  bukan angka, supaya pemanggil bisa memilih strip atau
 *  menyembunyikan barisnya; presisi isian form (6 desimal) tidak
 *  memakai helper tampil ini. */
export const coordText = (lat: number | string | null | undefined, lng: number | string | null | undefined): string | null => {
  if (lat === null || lat === undefined || lng === null || lng === undefined) return null;
  const a = Number(lat), b = Number(lng);
  return Number.isFinite(a) && Number.isFinite(b) ? `${a.toFixed(5)}, ${b.toFixed(5)}` : null;
};

/** Nama vendor OLT tampil dengan kapital mereknya (data backend huruf
 *  kecil: zte, cdata, ...). Satu sumber untuk kepala Detail OLT, tab
 *  Detail OLT, dan Graph Data supaya tidak tampil "zte C320". */
const VENDOR_LABEL: Record<string, string> = {
  zte: "ZTE", cdata: "CDATA", fiberhome: "FiberHome", huawei: "Huawei", vsol: "VSOL",
};
export const vendorLabel = (v: string) =>
  VENDOR_LABEL[v.toLowerCase()] ?? (v ? v[0].toUpperCase() + v.slice(1) : v);

/** Kecepatan profil dari kbps sebagai pasangan angka + satuan, satu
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
  if (kbps < 1000) return { value: nf.format(kbps), unit: "kbps" };
  if (kbps >= 1_000_000) {
    const gbps = kbps / 1_000_000;
    const fixed = gbps.toFixed(3).replace(/0+$/, "").replace(/\.$/, table ? ".0" : "");
    return { value: fixed.replace(".", ","), unit: "Gbps" };
  }
  const [int, frac] = (kbps / 1000).toFixed(table || kbps % 1000 ? 1 : 0).split(".");
  const grouped = int.replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  return { value: frac ? `${grouped},${frac}` : grouped, unit: "Mbps" };
}

export const profileMbps = (kbps: number) => {
  const p = profileSpeedParts(kbps);
  return `${p.value} ${p.unit}`;
};

export const profileMbpsTable = (kbps: number) => {
  const p = profileSpeedParts(kbps, true);
  return `${p.value} ${p.unit}`;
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
