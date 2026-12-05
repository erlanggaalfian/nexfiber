/** Pembantu bersama Detail ONU (Tahap 2A).
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx` supaya kelima sub-komponen
 *  di direktori ini memakai SATU definisi Section/Block/DRow, label mode,
 *  dan helper VLAN (DRY): tidak ada salinan kedua di file komponen.
 *  Bukan primitif `components/ui/` (khusus halaman ini: label 140px acuan,
 *  `None` miring, VLAN terpasang, pop up log).
 */
import { ArrowSquareOut, CaretDown, Eye, EyeSlash, Pencil, PlusCircle } from "@phosphor-icons/react";
import type { UseQueryResult } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { Popover } from "radix-ui";
import { fmtDateTime, fmtDayMonthMs, fmtDec, fmtTimeMs, jakartaDayKey, nf, reasonLabel } from "../../data";
import { actionTitle } from "../../../lib/actionTitles";
import { TitleIcon } from "../icons";
import type { OnuDetail as Detail, OnuLog } from "../../../lib/api";
import { SectionHeader } from "../../ui/SectionHeader";

export const dash = (v: unknown) => (v === null || v === undefined || v === "" ? "—" : String(v));
/** Nilai legenda statistik memakai desimal koma seperti gaya pemilik (`5,38 Mbps · 0,28`). */
export const comma = fmtDec;
export const mbpsId = (v: number) => `${comma(v, v < 10 ? 2 : 1)} Mbps`;
export const mbps = mbpsId;

/** Nilai kosong baris spesifikasi koneksi: konvensi `dash()` ("—") yang diredupkan.
 *  Muted, bukan faint: token faint hanya untuk placeholder (DESIGN §3,
 *  kontras 3,91:1), sedangkan penanda kosong adalah keadaan data yang
 *  dibaca operator sehingga wajib lolos AA seperti teks muted. */
export const DASH = <span className="text-muted">—</span>;
export const orDash = (v: unknown) =>
  v === null || v === undefined || v === "" ? DASH : <>{String(v)}</>;

/** Kolom identitas mengikuti acuan: kolom yang memang KOSONG ditulis `None` miring, bukan "—".
 *  Hanya untuk blok identitas — baris spesifikasi koneksi tetap memakai `dash()`/`Inactive`
 *  sesuai aturan pemilik. Tidak pernah mengisi nilai: kosong tetap terlihat kosong. */
export const NONE = <span className="italic text-muted">None</span>;
export const orNone = (v: unknown) =>
  v === null || v === undefined || v === "" ? NONE : <>{String(v)}</>;

/** Mode WAN yang dikenal aplikasi referensi: default `Melalui halaman web ONU`, lalu DHCP /
 *  IP statis / PPPoE untuk ONU yang mendukungnya. Nilai di luar daftar ini DITAMPILKAN APA
 *  ADANYA (bukan error, bukan dipaksa ke salah satu label) supaya mode baru dari perangkat
 *  tetap terbaca operator. Huruf kapital ada di teks label, BUKAN `text-transform` CSS. */
export const WAN_MODE_LABEL: Record<string, string> = {
  webpage: "Melalui halaman web ONU",
  dhcp: "DHCP",
  static: "IP statis",
  pppoe: "PPPoE",
  bridging: "Bridging",
};
/** Mode yang menampilkan IP WAN + baris PPPoE. `webpage` sengaja tidak punya IP. */
export const wanLabel = (mode: string | null) =>
  mode === null || mode === "" ? null : (WAN_MODE_LABEL[mode.toLowerCase()] ?? mode);

/** Mode ONU: huruf kapital ada di teks (`Routing`/`Bridging`), bukan CSS. Nilai di luar
 *  daftar tampil apa adanya. Backend mengirim nilai EFEKTIF (CLI, atau default `routing`
 *  bila tidak terbaca CLI) plus `onu_mode_source`, jadi halaman tidak menebak sendiri. */
export const ONU_MODE_LABEL: Record<string, string> = { routing: "Routing", bridging: "Bridging" };
export const onuLabel = (mode: string | null) =>
  mode === null || mode === "" ? null : (ONU_MODE_LABEL[mode.toLowerCase()] ?? mode);

/** Mode IP manajemen: `Statis` / `DHCP`. Nilai lain tampil apa adanya. */
export const MGMT_MODE_LABEL: Record<string, string> = {
  static: "Statis", dhcp: "DHCP", inactive: "Tidak aktif",
};

/** Interval polling LIVE (`GET /api/onus/{serial}/live`): satu sampel laju
 *  trafik tiap 1 detik (hanya trafik sejak keputusan pemilik 2026-12-03).
 *  Backend mengoalesensi bacaan per ONU dalam jendela 1 detik dan
 *  `sampled_at` menunjukkan umur sampel sebenarnya; sampel yang sama bisa
 *  kembali dua kali dan tidak boleh digambar dua kali. */
export const LIVE_POLL_MS = 1_000;

/** Entri log yang ditampilkan di pop up aksi (histori penuh tetap di halaman Logs). */
export const LOG_POPUP_ROWS = 5;

/** Lebar kolom label = `dl-horizontal` acuan: label 160px + jarak 20px pada basis font
 *  15px. Basis Nexfiber 13px, jadi diskalakan dengan rasio yang sama -> 140px + 18px.
 *  Dipakai Section DAN DRow supaya SELURUH label halaman jatuh pada satu garis vertikal,
 *  sama seperti satu `<dl>` panjang di acuan.
 *
 *  Acuan menumpuk label di atas nilai ketika layar < 1000px (`@media (min-width:1000px)`
 *  pada `.dl-horizontal`); `lg` Tailwind (1024px) adalah ambang terdekat yang sudah ada,
 *  jadi tidak ada breakpoint baru yang ditambahkan. Pengecualian DRow/TRow:
 *  baris label-nilai di dalam kartu Detail ONU sudah dua kolom mulai `sm`,
 *  karena pada tablet (768-1023) kartu selebar layar dengan label bertumpuk
 *  membuat kartu panjang dan berongga, sedangkan kolom nilai di lebar itu
 *  cukup lega untuk label 140px di kiri. */
export const LABEL_W = "lg:w-[140px]";
export const ROW_GAP = "sm:gap-x-[18px]";
/** Tinggi baris acuan: line-height 1.4286 × ukuran font badan (13px) = 19px. */
export const ROW_LH = "leading-[19px]";

/** Satu baris `dt`/`dd` acuan: label kolom kiri **tebal redup rata kiri (mock)**, isi di kanan.
 *  TANPA kartu/rangka — acuan memakai `<dl>` datar di atas latar halaman, bukan panel. */
export function Section(
  { label, note, action, card = false, children, className = "", id }:
  { label: string; note?: string; action?: React.ReactNode; card?: boolean; children: React.ReactNode; className?: string; id?: string },
) {
  // Varian kartu (mock Detail ONU pemilik): judul + catatan/aksi di kepala kartu,
  // isi padat di dalam bingkai permukaan. Dipakai blok Profil Kecepatan ke bawah.
  // Precision Utility: padding p-5, radius rounded-xl, header via SectionHeader.
  if (card) {
    return (
      <section id={id} className={`entrance scroll-mt-14 rounded-xl border border-subtle bg-surface p-5 sm:p-6 ${className}`}>
        <SectionHeader icon={<TitleIcon title={label} />} title={label}
          actions={action ?? (note ? <span className="font-mono-num text-xs text-muted">{note}</span> : undefined)}
          className="mb-3 border-b border-line pb-2.5" />
        {children}
      </section>
    );
  }
  return (
    <section id={id} className={`entrance flex scroll-mt-14 flex-col gap-1 lg:flex-row lg:items-start ${ROW_GAP} ${className}`}>
      <div className={`${LABEL_W} lg:shrink-0 lg:text-right`}>
        {/* Judul section jadi jangkar pindai tanpa menambah garis atau panel. */}
        <h2 className="flex items-center gap-2 text-lg font-semibold text-balance text-ink">
          <TitleIcon title={label} />{label}
        </h2>
        {note && <p className="font-mono-num text-xs text-muted">{note}</p>}
      </div>
      <div className="min-w-0 grow">{children}</div>
    </section>
  );
}

/** Blok berjudul bagian atas (Status Perangkat / Identitas / Jaringan & Layanan): kartu
 *  permukaan dengan judul gaya Section, isinya baris label/nilai yang padat.
 *  `badge` = visual status di sisi kiri (di samping judul, mis. badge status ONU);
 *  `action` = grup tombol di sisi kanan judul (mis. `Muat ulang` pada blok Status).
 *  Precision Utility: padding p-5, radius rounded-xl, header via SectionHeader. */
export function Block(
  { title, sub, badge, action, children, className = "", id }:
  { title: string; sub?: string; badge?: React.ReactNode; action?: React.ReactNode; children: React.ReactNode; className?: string; id?: string },
) {
  return (
    <section id={id} className={`entrance scroll-mt-14 rounded-xl border border-subtle bg-surface p-5 sm:p-6 ${className}`}>
      <div className="mb-3 flex flex-wrap items-center gap-x-2 gap-y-2 border-b border-line pb-2.5">
        <SectionHeader icon={<TitleIcon title={title} />} title={title} />
        {sub && <span className="text-xs text-muted">{sub}</span>}
        {/* min-w-0: badge status beralasan panjang (mis. "Offline
            (position_reused_by_new_serial)") menyusut + truncate di mobile,
            bukan mendesak judul/aksi keluar baris. */}
        {badge && <span className="min-w-0">{badge}</span>}
        {action && <div className="ml-auto flex flex-wrap items-center gap-2">{action}</div>}
      </div>
      {children}
    </section>
  );
}

/** Baris label/nilai di dalam blok. Bentuknya sama dengan Section (label tebal redup rata
 *  kiri pada kolom 140px, nilai di kanan) supaya kolom label halaman lurus; menumpuk jadi satu
 *  kolom di bawah `lg` seperti acuan. Ikon pensil = satu-satunya titik buka modal: selalu
 *  terlihat redup (bukan hanya saat hover, supaya affordance edit terbaca di sentuh juga),
 *  target sentuh 44x44 di mobile. `aria-label`-nya label baris itu sendiri. */
export function DRow(
  { label, value, dot, onEdit, linkValue }:
  { label: string; value: React.ReactNode; dot?: "up" | "warn" | "down" | "idle"; onEdit?: () => void; linkValue?: boolean },
) {
  /* Tinggi baris seragam untuk semua baris, berpencil atau tidak: baris
     tanpa pencil yang hanya setinggi satu baris teks membuat ritme kartu
     timpang (rapat di atas, renggang di baris edit). Isi diratakan tengah
     vertikal supaya sejajar dengan tombol pencil yang menempati penuh
     tinggi baris. Desktop 28px (keputusan pemilik 2026-12-05: jarak
     antar baris 36px terlalu lebar); mobile tetap 44px target sentuh. */
  const shape = `relative grid w-full min-h-[44px] sm:grid-cols-[140px_minmax(0,1fr)] sm:items-center lg:min-h-7 ${ROW_GAP}`;
  return (
    <div className={shape}>
      <span className={`text-xs font-semibold ${ROW_LH} text-muted`}>{label}</span>
      {/* [overflow-wrap:anywhere]: nilai token panjang tanpa spasi
          (alamat berunderscore hasil parse description) harus patah
          di tepi kartu; tanpa ini teks meluber keluar kartu di
          mobile karena item flex tidak memecah kata tunggal. Sifat
          ini diwariskan tombol linkValue di dalamnya. */}
      <span className={`flex min-w-0 flex-wrap items-center gap-1.5 [overflow-wrap:anywhere] ${onEdit ? "pr-11 " : ""}${ROW_LH} text-sm text-muted`}>
        {dot && <span aria-hidden className={`h-1.5 w-1.5 shrink-0 rounded-full ${TONE_DOT[dot]}`} />}
        {/* Nilai yang bisa diedit = titik buka popup yang sama dengan pensil.
            Warnanya tinta biasa (bukan cobalt penuh) supaya satu kartu tidak
            penuh teks biru seperti tautan; affordance edit dibaca dari
            pensil yang selalu terlihat + sorot cobalt saat hover/fokus.
            Hanya untuk nilai teks polos: nilai yang sudah memuat tautan/tombol
            sendiri (chip IP, mata kata sandi) tidak dibungkus tombol lain.
            Desktop min-h-10: kotak tombol tepat 40px setoken sm (probe
            putaran 67 mengukur 39px dari leading 19px + padding 20px);
            margin negatif menjaga ritme baris 28px pemilik tidak berubah. */}
        {linkValue && onEdit ? (
          /* Tanpa aria-label: nama tombol dari nilai barisnya; pensil
             di kanan bernama "Ubah <label>" supaya dua kontrol untuk
             aksi yang sama tidak bernama identik. */
          <button type="button" onClick={onEdit}
                  className="-my-2.5 inline-flex min-h-11 min-w-0 items-center py-2.5 text-left font-medium text-ink [overflow-wrap:anywhere] transition-colors duration-150 hover:text-brand-text hover:underline focus-visible:text-brand-text focus-visible:underline lg:min-h-10">
            {value}
          </button>
        ) : value}
      </span>
      {onEdit && (
        <button
          type="button"
          onClick={onEdit}
          aria-label={`Ubah ${label}`}
          className="absolute right-0 top-0 bottom-0 flex w-11 items-center justify-center rounded-sm text-muted transition-colors duration-150 ease-out hover:bg-sunken hover:text-brand-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-fiber"
        >
          <Pencil size={14} aria-hidden />
        </button>
      )}
    </div>
  );
}

/** Titik status kecil baris telemetri (mock): `up` = normal, `down` = bermasalah,
 *  `warn` = nilai yang belum dikenal aplikasi, null = kosong (tanpa titik). Hanya peta
 *  tampilan — nilai asli tetap dikirim backend apa adanya. */
export const stateTone = (v: unknown): "up" | "warn" | "down" | null => {
  const s = (v === null || v === undefined ? "" : String(v)).trim().toLowerCase();
  if (s === "") return null;
  if (["match", "matched", "configured", "success", "online", "ok", "up"].includes(s)) return "up";
  if (["mismatch", "unconfigured", "failed", "error", "offline", "los", "down"].includes(s)) return "down";
  return "warn";
};
/** Label tampil nilai status mentah perangkat/backend: nilai dikenal
 *  diterjemahkan, nilai asing tampil apa adanya (jujur, tidak ditebak). */
const MATCH_STATE_LABEL: Record<string, string> = {
  match: "Sesuai", matched: "Sesuai", mismatch: "Tidak sesuai",
};
const CONFIG_STATE_LABEL: Record<string, string> = {
  success: "Berhasil", failed: "Gagal", configuring: "Sedang dikonfigurasi",
  initial: "Belum dikonfigurasi",
};
export const matchStateLabel = (v: string | null | undefined): string | null => {
  const s = (v ?? "").trim();
  return s === "" ? null : MATCH_STATE_LABEL[s.toLowerCase()] ?? s;
};
export const configStateLabel = (v: string | null | undefined): string | null => {
  const s = (v ?? "").trim();
  return s === "" ? null : CONFIG_STATE_LABEL[s.toLowerCase()] ?? s;
};
/** Warna titik status statis (Tailwind perlu literal kelas, bukan string yang disusun saat
 *  jalan). `idle` = abu netral untuk status pasif (mis. TR069 Inactive). */
export const TONE_DOT = { up: "bg-up", warn: "bg-warn", down: "bg-down", idle: "bg-idle" } as const;

/** Baris telemetri blok `Status Perangkat`: grid label 140px yang sama dengan DRow, plus
 *  titik status kecil di depan nilai berstatus. Bukan DRow: baris ini tanpa titik edit
 *  dan labelnya bukan baris identitas/spesifikasi. */
export function TRow(
  { label, dot, children }:
  { label: string; dot?: "up" | "warn" | "down" | null; children: React.ReactNode },
) {
  return (
    <div className={`grid w-full py-1 sm:grid-cols-[140px_1fr] sm:items-baseline ${ROW_GAP} ${ROW_LH}`}>
      <span className={`font-semibold ${ROW_LH} text-muted`}>{label}</span>
      <span className="flex min-w-0 flex-wrap items-center gap-1.5 text-muted">
        {dot && <span aria-hidden className={`h-1.5 w-1.5 shrink-0 rounded-full ${TONE_DOT[dot]}`} />}
        {children}
      </span>
    </div>
  );
}

/** Pop up "Log aksi terakhir": dibuka dari bawah blok aksi, isinya entri log terakhir ONU ini.
 *  Tiap baris = deskripsi aksi (tautan ke `/logs?q=<serial>`) + waktu + hasil. Teks deskripsi
 *  diturunkan dari `action` yang dikirim backend, bukan daftar karangan. */
/** Deskripsi aksi log memakai peta judul Indonesia bersama
 *  (`lib/actionTitles.ts`, sumber yang sama dengan halaman Log), bukan
 *  daftar Inggris terpisah. Aksi tak dikenal jatuh ke bentuk terbaca dari
 *  ekor kodenya, bukan dikarang. */
export const logDesc = (action: string) => {
  const title = actionTitle(action);
  if (title !== action) return title;
  const tail = action.replace(/^onu\.(action\.)?/, "").replace(/[-_]/g, " ");
  return tail === "" ? action : tail.charAt(0).toUpperCase() + tail.slice(1);
};

export function LastLogPopover(
  { query, serial }: { query: UseQueryResult<OnuLog[]>; serial: string },
) {
  const rows = (query.data ?? []).slice(0, LOG_POPUP_ROWS);
  const href = `/logs?q=${encodeURIComponent(serial)}`;
  return (
    <Popover.Root>
      <Popover.Trigger asChild>
        <button type="button"
                className="inline-flex items-center gap-1.5 rounded-sm border border-line bg-sunken/40 px-2.5 py-1 text-xs font-medium text-brand-text transition-colors hover:bg-sunken min-h-11 lg:min-h-10">
          Log aksi terakhir
          <CaretDown size={12} aria-hidden />
        </button>
      </Popover.Trigger>
      <Popover.Portal>
        {/* Satu gaya popover dengan menu lain (Layout overlay: radius-md,
            shadow-overlay) — bukan panel kustom. Target desktop 40px
            setoken tombol sm seperti kontrol Detail ONU lain. */}
        <Popover.Content align="start" sideOffset={4} collisionPadding={8}
          className="z-50 w-[min(26rem,calc(100vw-2rem))] rounded-md border bg-surface p-1 shadow-overlay data-[state=open]:animate-[fade-in_150ms_ease-out]">
          {query.isPending && <p className="p-2 text-muted" role="status">Memuat log…</p>}
          {query.isError && (
            <p className="flex flex-wrap items-center gap-2 p-2 text-down" role="alert">
              {query.error?.message}
              <button type="button" aria-label="Coba lagi memuat log aksi terakhir" aria-busy={query.isFetching || undefined}
                      disabled={query.isFetching} onClick={() => query.refetch()}
                      className="inline-flex min-h-11 items-center font-medium text-brand-text hover:underline disabled:text-muted lg:min-h-10">
                Coba lagi
              </button>
            </p>
          )}
          {!query.isPending && !query.isError && rows.length === 0 && (
            <p className="p-2 text-muted">Belum ada log untuk ONU ini.</p>
          )}
          <ul className="min-w-0">
            {rows.map((l) => (
              <li key={l.id} className="flex min-h-9 flex-wrap items-center gap-x-1.5 border-b px-2 py-1 last:border-0 max-md:min-h-12">
                {/* Nama tautan menyebut aksi, waktu, dan hasilnya:
                    aksi yang sama berulang membuat lima tautan
                    bernama identik tanpa nama itu. */}
                <Link className="inline-flex min-h-11 items-center text-brand-text hover:underline lg:min-h-10" to={href}
                      aria-label={`Log ${logDesc(l.action)} ${fmtDateTime(l.created_at)}${l.success ? "" : ", gagal"}`}>{logDesc(l.action)}</Link>
                <span className="text-xs text-muted">{fmtDateTime(l.created_at)}</span>
                {!l.success && <span className="text-xs text-down">gagal</span>}
              </li>
            ))}
          </ul>
          {rows.length > 0 && (
            <Link className="inline-flex min-h-11 items-center px-2 py-1 text-xs text-brand-text hover:underline lg:min-h-10" to={href}
                  aria-label="Buka semua log ONU ini di halaman Log">
              Buka di Log
            </Link>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

export function ConfigureLink({ label, onClick, disabled = false, disabledReason }: { label: string; onClick: () => void; disabled?: boolean; disabledReason?: string }) {
  // Ambang lg, bukan md: navigasi bawah sentuh berlaku sampai 1024px,
  // jadi target "Atur" harus tetap 44px di 768–1023px. Desktop 40px
  // (lg:min-h-10) selaras tombol sm di sel tabel yang sama, bukan teks
  // polos setinggi baris. Saat terhalang, sebabnya ikut di title dan
  // aria-label (pola UserManagement): title saja tidak tampil di
  // sentuh dan tidak dibaca pembaca layar pada tombol nonaktif.
  return (
    <button type="button" onClick={onClick} disabled={disabled}
            aria-label={disabled && disabledReason ? `${label}: ${disabledReason}` : label}
            title={disabled && disabledReason ? disabledReason : label}
            className="inline-flex min-h-11 min-w-11 items-center justify-center gap-1 px-2 text-brand-text hover:underline disabled:cursor-not-allowed disabled:text-muted disabled:no-underline lg:min-h-10 lg:min-w-0 lg:px-0">
      <PlusCircle size={13} aria-hidden />
      Atur
    </button>
  );
}

/** ONU benar-benar online (status perangkat online dan tidak dinonaktifkan
 *  admin): satu penentu untuk kejujuran Detail ONU (LIVE, tautan IP,
 *  penanda terakhir online). */
export const onuOnline = (d: { status: string; admin_state: string | null }) =>
  d.status === "online" && d.admin_state !== "disabled";

/** OLT pemilik ONU tidak terjangkau: aksi perangkat tidak dapat dijalankan. */
export const oltUnreachable = (d: { olt_status?: string }) =>
  (d.olt_status ?? "online") !== "online";

/** Sebab putus terakhir dalam bahasa operator; sebab kosong dari perangkat
 *  berarti ONU berhenti merespons (prototipe putaran 17). */
export function downCauseLabel(d: { status: string; last_down_reason: string | null }): string {
  const sebab = reasonLabel(d.last_down_reason);
  if (sebab) return sebab;
  if (d.status === "los") return "Kabel fiber putus (LOS)";
  // Cadangan tanpa sebab perangkat memakai label yang sama dengan
  // reasonLabel untuk status itu, supaya ONU yang sama tidak tampil
  // "Dying Gasp" saat sebabnya terbaca dan "PowerDown" saat tidak.
  if (d.status === "dying_gasp") return "Dying Gasp";
  if (d.status === "power_off") return "Mati listrik";
  if (d.status === "unknown") return "Belum diketahui";
  return "Tidak merespons";
}

/** Chip IP tanpa tautan untuk ONU tidak online: IP lama ditandai terakhir,
 *  bukan tautan hidup ke web ONU yang sedang mati. */
export function IpStatic({ ip }: { ip: string }) {
  return (
    <span className="inline-flex items-center gap-1 rounded-sm border border-subtle bg-sunken px-1.5 py-0.5 font-mono-num text-[11px] font-semibold text-muted"
          title="IP terakhir terbaca, ONU sedang tidak online">
      {ip} <span className="font-sans font-medium">(terakhir)</span>
    </span>
  );
}

/** Judul kecil di dalam kartu grafik / panel LIVE. Acuan tidak memberi judul pada kartu
 *  grafiknya (legendanya yang menamai seri); di sini judul dipertahankan karena kartu
 *  Nexfiber juga memuat pemilih rentang, jadi tanpa judul isinya ambigu. */
export function CardHead({ title, note, action }: { title: string; note?: string; action?: React.ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-center gap-2.5">
      <h3 className="text-sm font-semibold">{title}</h3>
      {note && <span className="text-xs text-muted">{note}</span>}
      {action && <span className="ml-auto">{action}</span>}
    </div>
  );
}

/** Kata sandi PPPoE: selalu MASK default `**********` — nilai asli tidak pernah tampil
 *  begitu halaman termuat; tombol mata membuka/menutupnya (nilai MEMANG dari backend
 *  `d.pppoe_password`, manager-only menurut RBAC backend). Tanpa nilai kata sandi tetap
 *  keterangan jujur `Hanya untuk manager`, tanpa tombol mata — tidak diganti contoh. */
export function PppoePassword({ password }: { password: string | null }) {
  const [shown, setShown] = useState(false);
  if (!password) return <span className="text-muted">Hanya untuk pengelola</span>;
  return (
    <>
      <span className={`font-mono-num text-ink ${shown ? "" : "tracking-wider"}`}>
        {shown ? password : "**********"}
      </span>
      <button type="button" onClick={() => setShown(!shown)}
              aria-pressed={shown}
              aria-label={shown ? "Sembunyikan kata sandi PPPoE" : "Tampilkan kata sandi PPPoE"}
              className="flex min-h-11 min-w-11 items-center justify-center rounded-sm text-brand-text transition-colors duration-150 ease-out motion-reduce:transition-none hover:bg-sunken lg:min-h-10 lg:min-w-10"
              title={shown ? "Sembunyikan" : "Tampilkan"}>
        {shown ? <EyeSlash size={14} aria-hidden /> : <Eye size={14} aria-hidden />}
      </button>
    </>
  );
}

/** Nama pengguna PPPoE: bisa disembunyikan dan ditampilkan dengan tombol
 *  mata, pola yang sama dengan kata sandi PPPoE (pemilik, 2026-12-04). */
export function PppoeUsername({ username }: { username: string | null }) {
  const [shown, setShown] = useState(false);
  if (!username) return <>—</>;
  return (
    <>
      <span className={`font-mono-num text-ink ${shown ? "" : "tracking-wider"}`}>
        {shown ? username : "**********"}
      </span>
      <button type="button" onClick={() => setShown(!shown)}
              aria-pressed={shown}
              aria-label={shown ? "Sembunyikan nama pengguna PPPoE" : "Tampilkan nama pengguna PPPoE"}
              className="flex min-h-11 min-w-11 items-center justify-center rounded-sm text-brand-text transition-colors duration-150 ease-out motion-reduce:transition-none hover:bg-sunken lg:min-h-10 lg:min-w-10"
              title={shown ? "Sembunyikan" : "Tampilkan"}>
        {shown ? <EyeSlash size={14} aria-hidden /> : <Eye size={14} aria-hidden />}
      </button>
    </>
  );
}

/** Tautan ke alamat IP perangkat: tab baru + ikon keluar seperti acuan. Dipakai untuk
 *  IP WAN dan IP manajemen; `http://` karena yang dituju halaman web ONU di LAN.
 *  `title` = tooltip judul tautan (mock). Chip seragam `bg-sunken border border-line
 *  text-brand-text` untuk kedua baris (mock). */
export function IpLink({ ip, title }: { ip: string; title?: string }) {
  return (
    // Target sentuh mobile 44px adalah chipnya sendiri (min-h-11),
    // bukan pseudo-element: pseudo 44px meluber melewati celah antar
    // baris DRow dan bisa menelan ketukan baris tetangga (putaran 20).
    // Desktop 40px (lg:min-h-10), setoken tombol sm.
    <a className="inline-flex min-h-11 items-center gap-1 rounded-sm border border-subtle bg-sunken px-2 py-0.5 font-mono-num text-[11px] font-semibold text-brand-text hover:bg-surface lg:min-h-10 lg:px-1.5"
       href={`http://${ip}`}
       target="_blank" rel="noopener noreferrer" title={title}>
      {ip}
      <ArrowSquareOut size={12} aria-hidden />
    </a>
  );
}

export function fmtDistance(m: number | null) {
  if (m === null) return "—";
  return m >= 1000 ? `${comma(m / 1000, 2)} km` : `${nf.format(m)} m`;
}

/** Batas atas sumbu yang "rapi": 1, 2, 5 × 10^n tepat di atas nilai puncak. */
export function niceTop(peak: number) {
  if (!(peak > 0)) return 1;
  const pow = 10 ** Math.floor(Math.log10(peak));
  for (const m of [1, 2, 5, 10]) if (peak <= m * pow) return m * pow;
  return 10 * pow;
}

// Tick < 1 Mbps dengan 2 desimal (0,05 Mbps sebelumnya tampil "0,0" dan tak
// terbedakan). Desimal koma seperti seluruh angka lain di aplikasi.
export const axisTick = (v: number) =>
  (v === 0 ? "0" : v < 1 ? v.toFixed(2).replace(/0+$/, "").replace(/\.$/, "") : String(Number(v.toFixed(1)))).replace(".", ",");

/** Label satu sumbu utuh dengan jumlah desimal yang sama di semua tick:
 *  axisTick per nilai menghasilkan sumbu campuran ("5, 3,8, 2,5, 1,3, 0")
 *  yang terlihat tidak rapi. Sumbu bilangan bulat tetap tanpa desimal;
 *  sumbu trafik dengan puncak di bawah atau tepat 1 Mbps memakai 2
 *  desimal supaya tick perempat (0,25 dan 0,75) tidak membulat jadi
 *  label yang menyesatkan; selebihnya 1 desimal. */
export function axisTickLabels(ticks: number[]): string[] {
  const hi = Math.max(...ticks.map((t) => Math.abs(t)));
  const decimals = ticks.every((t) => Number.isInteger(t)) ? 0 : hi <= 1 ? 2 : 1;
  return ticks.map((t) => t.toFixed(decimals).replace(".", ","));
}

/** Domain sumbu sinyal dalam dBm bulat: batas dijepit floor/ceil lalu
 *  rentangnya digenapkan ke kelipatan 4, supaya lima tick sumbu jatuh di
 *  bilangan bulat (-20, -23, -26, ...) dan bukan pecahan seperti -20,1.
 *  Dipakai grafik Rx histori dan grafik sinyal LIVE Detail ONU. */
export function signalDomain(rawMin: number, rawMax: number): [number, number] {
  const lo = Math.floor(rawMin);
  let hi = Math.ceil(rawMax);
  const span = hi - lo;
  if (span % 4 !== 0) hi += 4 - (span % 4);
  return [lo, hi];
}

/** Rentang histori grafik satu sumber untuk Detail ONU dan Graph Data:
 *  pilihan, lebar jendela, dan ambang celah mengikuti keranjang
 *  agregasi server per rentang (1 hari mentah 5 menit, 2 hari keranjang
 *  15 menit, 1 minggu keranjang 30 menit, 1 bulan keranjang 2 jam):
 *  ambang tetap 15 menit memutus garis rentang panjang di setiap titik.
 *  Sebelumnya ketiga tabel ini disalin di kedua halaman. */
export type HistoryRange = "24h" | "48h" | "7d" | "30d";
export const HISTORY_RANGES: { value: HistoryRange; label: string }[] = [
  { value: "24h", label: "1 hari" },
  { value: "48h", label: "2 hari" },
  { value: "7d", label: "1 minggu" },
  { value: "30d", label: "1 bulan" },
];
export const HISTORY_RANGE_MS: Record<HistoryRange, number> = {
  "24h": 24 * 3600e3, "48h": 48 * 3600e3, "7d": 7 * 24 * 3600e3, "30d": 30 * 24 * 3600e3,
};
export const HISTORY_GAP_MS: Record<HistoryRange, number> = {
  "24h": 15 * 60 * 1000,
  "48h": 45 * 60 * 1000,
  "7d": 75 * 60 * 1000,
  "30d": 5 * 3600 * 1000,
};

/** Label tick sumbu trafik gaya dummy satu sumber (grafik histori dan
 *  LIVE): satuan di atas tick, satu desimal, dua desimal bila puncak
 *  di bawah 1, Gbps membagi seribu. Sumbu bilangan bulat tetap satu
 *  desimal ("4,0") seperti dummy, bukan tanpa desimal. */
export function trafficTickLabels(ticks: number[], gbps: boolean): string[] {
  const top = Math.max(...ticks.map((t) => Math.abs(t)));
  return ticks.map((t) => comma(gbps ? t / 1000 : t, top >= 1 ? 1 : 2));
}

/** Tengah malam Asia/Jakarta untuk satu cap waktu. Jakarta tetap
 *  UTC+7 tanpa DST, jadi tengah malamnya adalah tanggal Jakarta pada
 *  +07:00; label sumbu tidak mengikuti zona browser. */
const jakartaMidnight = (ms: number): number => {
  const key = jakartaDayKey(ms);
  return key ? Date.parse(`${key}T00:00:00+07:00`) : ms;
};
/* Label hari sumbu memakai formatter bersama data.tsx ("05 Des"):
   bentuk angka "5/12" lama ambigu dan berbeda gaya dari tanggal
   penuh di kartu yang sama. */
const jakartaDayLabel = fmtDayMonthMs;

/** Label sumbu waktu grafik histori: lima titik merata dari awal sampai akhir
 *  rentang. Rentang pendek memakai jam, rentang panjang memakai tanggal.
 *  Semua label Asia/Jakarta seperti tampilan waktu lain. Satu sumber
 *  untuk Detail ONU dan Graph Data (sebelumnya dua salinan). */
export function timeTicks(tStart: number, tEnd: number): string[] {
  if (!Number.isFinite(tStart) || !Number.isFinite(tEnd) || tEnd <= tStart) return [];
  const span = tEnd - tStart;
  // Rentang sekitar seminggu: satu label per hari supaya label mingguan
  // tidak melompat tak beraturan (prototipe putaran 17).
  if (span > 4 * 24 * 3600_000 && span <= 9 * 24 * 3600_000) {
    const labels: string[] = [];
    for (let t = jakartaMidnight(tStart); t <= tEnd && labels.length < 9; t += 24 * 3600_000) {
      if (t >= tStart - 12 * 3600_000) labels.push(jakartaDayLabel(t));
    }
    if (labels.length >= 3) return labels;
  }
  const fmt = (ms: number) => (span <= 48 * 3600_000 ? fmtTimeMs(ms) : fmtDayMonthMs(ms));
  const labels = [0, 0.25, 0.5, 0.75, 1].map((f) => fmt(tStart + f * span));
  // Rentang 1 atau 2 hari melintasi tengah malam: tick pertama dan
  // terakhir membawa tanggal supaya jam yang sama di dua hari tidak
  // tertukar.
  if (span <= 48 * 3600_000) {
    labels[0] = `${jakartaDayLabel(tStart)} ${labels[0]}`;
    labels[labels.length - 1] = `${jakartaDayLabel(tEnd)} ${labels[labels.length - 1]}`;
  }
  return labels;
}

/** Baris tick sumbu waktu. Di layar sempit tick ganjil disembunyikan:
 *  lima label jam+tanggal tidak muat di 390px dan teksnya bertumpuk
 *  menjadi rangkaian tak terbaca; tick awal, tengah, dan akhir cukup.
 *  Tick terakhir selalu tampil: pada rentang seminggu (8 label harian)
 *  tick terakhir berindeks ganjil, dan menyembunyikannya membuat sumbu
 *  terbaca berhenti sehari sebelum data terakhir. */
export function TimeAxis({ tStart, tEnd, className = "" }: { tStart: number; tEnd: number; className?: string }) {
  const ticks = timeTicks(tStart, tEnd);
  if (ticks.length === 0) return null;
  return (
    <p className={`flex justify-between px-1 font-mono-num text-[10px] text-muted ${className}`} aria-hidden>
      {ticks.map((t, i) => (
        <span key={i} className={`whitespace-nowrap ${i % 2 === 1 && i !== ticks.length - 1 ? "max-sm:hidden" : ""}`}>{t}</span>
      ))}
    </p>
  );
}

/** VLAN terpasang = DAFTAR, bukan satu nilai. Sumbernya seluruh `service-port` ONU di
 *  running-config (mis. 15 dan 100 sekaligus). Backend mengirimnya sebagai
 *  `service_vlans` pada detail ONU — kontrak milik track metadata ONU
 *  (`ONU-METADATA-VLAN-SOURCE-PROPOSAL.md` §4), bukan tebakan halaman ini.
 *
 *  Baris dengan penanda management DISEMBUNYIKAN. Penandanya `is_management` dari backend
 *  (yang menurunkannya dari `vlans.type == "management"` di master), **tidak pernah** dari
 *  nomor VLAN — tidak ada 100 atau angka lain yang di-hardcode di sini.
 *
 *  Daftar kosong ditampilkan apa adanya ("—"): semua VLAN-nya management atau ONU memang
 *  tidak punya service-port. Tidak ada fallback ke `vlan_number`.
 *
 *  `vlan_number` lama tetap dipakai HANYA oleh dialog "Ubah VLAN" (menulis satu VLAN
 *  primer) dan sebagai tampilan sementara selagi `service_vlans` belum dikirim backend —
 *  dengan keterangan eksplisit bahwa daftarnya belum tersedia, bukan daftar karangan.
 *  Semua field dibuat opsional supaya bentuk final kontrak sibling tidak memaksa
 *  perubahan tipe bersama di `lib/api.ts`. */
export type OnuServiceVlan = {
  vlan_id?: number | null;
  name?: string | null;
  is_management?: boolean | null;
  /** `false` = ada di perangkat tapi belum terdaftar di master VLAN; tetap ditampilkan. */
  in_master?: boolean | null;
};

export type DetailWithVlans = Detail & {
  service_vlans?: OnuServiceVlan[] | null;
  /** Hasil parse `description` ONU di perangkat (read-only; belum tentu = kolom operator).
   *  Dipakai hanya sebagai sumber kedua saat kolom master kosong — placeholder master
   *  yang kosong tidak boleh menutupi nilai nyata yang memang ada di description
   *  perangkat. `authorized_on` murni dari penanda `_authd_`: kalau
   *  backend mengirim null, barisnya "—" dan TIDAK diturunkan dari registered_at. */
  device_metadata?: {
    zone?: string | null;
    address?: string | null;
    splitter?: string | null;
    authorized_on?: string | null;
    structured?: boolean | null;
  } | null;
};

/** Nilai dari kolom master dulu; kalau kosong pakai hasil parse `description`
 *  perangkat (token zone_/descr_/odb_ dari aplikasi referensi). `null` di
 *  keduanya = "—". Label penanda asal dihapus atas perintah pemilik
 *  2026-12-01: nilai description tampil apa adanya seperti nilai master. */
export function fromMasterOrDescription(master: unknown, parsed: string | null | undefined) {
  const m = master === null || master === undefined || master === "" ? null : String(master);
  if (m !== null) return <>{m}</>;
  const p = parsed === null || parsed === undefined || parsed === "" ? null : parsed;
  /* Pemanggilnya hanya blok identitas Informasi ONU, yang konvensinya
     kolom kosong ditulis None miring (lihat NONE di atas): Alamat,
     Zona, dan Tanggal otorisasi kosong tidak boleh tampil strip
     sementara Preset/Kontak/ID eksternal di kartu yang sama tampil
     None (tangkapan putaran 54). */
  if (p === null) return NONE;
  return <>{p}</>;
}

export const isManagementVlan = (v: OnuServiceVlan) => v.is_management === true;

/** VLAN layanan yang boleh tampil: punya nomor, bukan VLAN management, tanpa duplikat.
 *  `null` = backend belum mengirim `service_vlans` (beda dari daftar kosong yang nyata). */
export function serviceVlans(d: DetailWithVlans): OnuServiceVlan[] | null {
  if (!Array.isArray(d.service_vlans)) return null;
  const rows = d.service_vlans;
  const seen = new Set<number>();
  return rows.filter((v) => {
    if (typeof v.vlan_id !== "number" || isManagementVlan(v)) return false;
    if (seen.has(v.vlan_id)) return false;
    seen.add(v.vlan_id);
    return true;
  });
}

/** Nomor VLAN yang BENAR-BENAR terpasang di perangkat — sumber centang awal modal
 *  "Update attached VLANs" dan VLAN WAN "Update ONU mode".
 *
 *  Beda dari `serviceVlans()` yang untuk TAMPILAN: di sini VLAN management TIDAK
 *  disaring. Alasannya keselamatan trafik, bukan kosmetik: `build_attached_vlans` di
 *  backend menulis ulang SELURUH daftar `service-port` ONU dari nilai yang dikirim.
 *  Kalau VLAN management dibuang dari centang awal, operator yang hanya menambah satu
 *  VLAN akan ikut MENGHAPUS service-port management ONU tanpa pernah melihatnya di
 *  dialog. Nomornya tetap tidak tampil sebagai pilihan (opsi modal disaring
 *  `serviceVlanOptions`), jadi tidak bisa di-uncheck — hanya ikut terkirim utuh.
 *
 *  `[]` saat backend belum mengirim daftar: tanpa data nyata jangan mengarang centang. */
export function attachedVlanNumbers(d: DetailWithVlans): number[] {
  if (!Array.isArray(d.service_vlans)) return [];
  const seen = new Set<number>();
  for (const v of d.service_vlans) {
    if (typeof v.vlan_id === "number") seen.add(v.vlan_id);
  }
  return [...seen].sort((a, b) => a - b);
}

/* --- Grafik gaya dummy (2026-12-03): area terisi, legenda "saat ini/maks",
 *     ekspor PNG/CSV nyata. Dipakai grafik trafik, sinyal, dan LIVE. --- */

/** Satu segmen garis grafik dalam koordinat viewBox 0..100. */
export type ChartSeg = { x: number; y: number }[];

/** Path area di bawah segmen (isi 12% seperti dummy), baseline = dasar grafik. */
export const areaPath = (seg: ChartSeg): string =>
  seg.length > 1
    ? `M${seg.map((p) => `${p.x},${p.y}`).join(" L")} L${seg[seg.length - 1].x},100 L${seg[0].x},100 Z`
    : "";

export const segPoints = (seg: ChartSeg): string => seg.map((p) => `${p.x},${p.y}`).join(" ");

/* Jam dan tanggal sumbu memakai formatter bersama data.tsx
 * (fmtTimeMs/fmtDayMonthMs): pemisah jam titik dua dan nama bulan
 * singkat seperti seluruh tampilan waktu aplikasi. */
const fmtJam = fmtTimeMs;
const fmtTgl = jakartaDayLabel;

/** Label sumbu X gaya dummy dari rentang waktu nyata data: 24/48 jam = 5
 *  label (pertama tanggal + jam), 7 hari = 8 label tanggal, 30 hari = 5. */
export function dummyXLabels(tStart: number, tEnd: number, range: string): { x: number; label: string }[] {
  if (!Number.isFinite(tStart) || !Number.isFinite(tEnd) || tEnd <= tStart) return [];
  const steps = range === "7d" ? 8 : 5;
  return Array.from({ length: steps }, (_, i) => {
    const t = tStart + ((tEnd - tStart) * i) / (steps - 1);
    const label = range === "24h" || range === "48h"
      ? (i === 0 ? `${fmtTgl(t)} ${fmtJam(t)}` : fmtJam(t))
      : fmtTgl(t);
    return { x: (i / (steps - 1)) * 100, label };
  });
}

export function DummyXAxis({ tStart, tEnd, range }: { tStart: number; tEnd: number; range: string }) {
  const labels = dummyXLabels(tStart, tEnd, range);
  if (labels.length === 0) return null;
  return (
    <p className="mt-1 flex justify-between px-1 font-mono-num text-[11px] text-muted" aria-hidden>
      {labels.map((l, i) => (
        <span key={i} className={`whitespace-nowrap ${i % 2 === 1 && i !== labels.length - 1 ? "max-sm:hidden" : ""}`}>{l.label}</span>
      ))}
    </p>
  );
}

/** Legenda dummy: garis warna + "Unduh · saat ini X · maks Y". */
/** Legenda grafik: nama seri tebal, nilai sekarang jelas, nilai tertinggi
 *  redup. Satu baris per seri supaya kanan dan kiri sejajar. */
export function ChartLegend({ items }: {
  items: { swatch: string; name: string; now: string; peak?: string }[];
}) {
  return (
    <div className="mt-2 flex flex-col gap-1 text-xs">
      {items.map((it) => (
        <span key={it.name} className="flex flex-wrap items-baseline gap-x-2">
          {/* Segmen tidak terpotong di tengah frasa ("sekarang 0,00" /
              "Mbps"): bungkus hanya boleh jatuh di antara segmen. */}
          <span className="inline-flex items-baseline gap-x-2 whitespace-nowrap">
            <span aria-hidden className={`inline-block h-0.5 w-4 shrink-0 -translate-y-0.5 rounded ${it.swatch}`} />
            <span className="font-semibold text-ink">{it.name}</span>
          </span>
          <span className="font-mono-num whitespace-nowrap text-ink">{it.now}</span>
          {it.peak && <span className="font-mono-num whitespace-nowrap text-muted">{it.peak}</span>}
        </span>
      ))}
    </div>
  );
}

export function downloadCsv(filename: string, header: string, rows: string[]): void {
  const blob = new Blob([[header, ...rows].join("\n")], { type: "text/csv" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

export type ChartExportSpec = {
  title: string;
  unit: string;
  yTicks: { y: number; label: string }[];
  xLabels: { x: number; label: string }[];
  series: { colorVar: string; segments: ChartSeg[] }[];
  thresholds?: { y: number; label: string }[];
  marker?: { x: number; label: string } | null;
  /** Penanda netral kedua (perubahan level sinyal), digambar abu di bawah penanda putus. */
  shiftMarker?: { x: number; label: string } | null;
  legend: { colorVar: string; text: string }[];
};

const cssVar = (name: string, fallback: string): string => {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
};

/** Ekspor PNG nyata: SVG mandiri dibangun dari geometri grafik yang sama
 *  (sumbu, area, garis, legenda), lalu dirasterisasi ke canvas. Warna
 *  diambil dari token tema aktif supaya PNG sama dengan layar. */
export function downloadChartPng(filename: string, spec: ChartExportSpec): void {
  const W = 1280, H = 640, L = 120, R = 40, T = 90, B = 120;
  const pw = W - L - R, ph = H - T - B;
  const X = (x: number) => L + (x / 100) * pw;
  const Y = (y: number) => T + (y / 100) * ph;
  const bg = cssVar("--bg-surface", "#ffffff");
  const ink = cssVar("--text", "#111827");
  const muted = cssVar("--text-muted", "#6b7280");
  const grid = cssVar("--border-strong", "#e5e7eb");
  const down = cssVar("--st-down", "#dc2626");
  const esc = (t: string) => t.replace(/&/g, "&amp;").replace(/</g, "&lt;");
  const font = "font-family=\"'IBM Plex Sans',sans-serif\"";
  const mono = "font-family=\"'IBM Plex Mono',monospace\"";
  const parts: string[] = [];
  parts.push(`<rect width="${W}" height="${H}" fill="${bg}"/>`);
  parts.push(`<text x="${L}" y="44" font-size="26" font-weight="700" fill="${ink}" ${font}>${esc(spec.title)}</text>`);
  parts.push(`<text x="${L - 12}" y="${T - 14}" font-size="20" font-weight="700" fill="${ink}" text-anchor="end" ${font}>${esc(spec.unit)}</text>`);
  for (const t of spec.yTicks) {
    parts.push(`<line x1="${L}" x2="${W - R}" y1="${Y(t.y)}" y2="${Y(t.y)}" stroke="${grid}" stroke-width="1"/>`);
    parts.push(`<text x="${L - 12}" y="${Y(t.y) + 7}" font-size="19" fill="${muted}" text-anchor="end" ${mono}>${esc(t.label)}</text>`);
  }
  for (const th of spec.thresholds ?? []) {
    parts.push(`<line x1="${L}" x2="${W - R}" y1="${Y(th.y)}" y2="${Y(th.y)}" stroke="${muted}" stroke-width="1" stroke-dasharray="6 5"/>`);
    parts.push(`<text x="${W - R - 4}" y="${Y(th.y) - 6}" font-size="17" fill="${muted}" text-anchor="end" ${mono}>${esc(th.label)}</text>`);
  }
  for (const s of spec.series) {
    const col = cssVar(s.colorVar, "#2563eb");
    for (const seg of s.segments) {
      if (seg.length === 1) {
        parts.push(`<circle cx="${X(seg[0].x)}" cy="${Y(seg[0].y)}" r="5" fill="${col}"/>`);
      } else if (seg.length > 1) {
        const d = seg.map((p, i) => `${i ? "L" : "M"}${X(p.x).toFixed(1)} ${Y(p.y).toFixed(1)}`).join(" ");
        parts.push(`<path d="${d} L${X(seg[seg.length - 1].x).toFixed(1)} ${Y(100)} L${X(seg[0].x).toFixed(1)} ${Y(100)} Z" fill="${col}" opacity="0.12"/>`);
        parts.push(`<path d="${d}" fill="none" stroke="${col}" stroke-width="3" stroke-linejoin="round"/>`);
      }
    }
  }
  if (spec.shiftMarker) {
    const mx = X(spec.shiftMarker.x);
    const anchorEnd = spec.shiftMarker.x > 60;
    parts.push(`<line x1="${mx}" y1="${T}" x2="${mx}" y2="${T + ph}" stroke="${muted}" stroke-width="2" stroke-dasharray="7 5"/>`);
    parts.push(`<text x="${anchorEnd ? mx - 8 : mx + 8}" y="${T + 26}" font-size="19" font-weight="700" fill="${muted}" text-anchor="${anchorEnd ? "end" : "start"}" ${mono}>${esc(spec.shiftMarker.label)}</text>`);
  }
  if (spec.marker) {
    const mx = X(spec.marker.x);
    const anchorEnd = mx > W - 320;
    parts.push(`<line x1="${mx}" x2="${mx}" y1="${T}" y2="${Y(100)}" stroke="${down}" stroke-width="2" stroke-dasharray="7 5"/>`);
    parts.push(`<text x="${anchorEnd ? mx - 8 : mx + 8}" y="${T + 4}" font-size="19" font-weight="700" fill="${down}" text-anchor="${anchorEnd ? "end" : "start"}" ${mono}>${esc(spec.marker.label)}</text>`);
  }
  for (const l of spec.xLabels) {
    const anchor = l.x === 0 ? "start" : l.x === 100 ? "end" : "middle";
    parts.push(`<text x="${X(l.x)}" y="${Y(100) + 32}" font-size="19" fill="${muted}" text-anchor="${anchor}" ${mono}>${esc(l.label)}</text>`);
  }
  let lx = L;
  for (const item of spec.legend) {
    const col = cssVar(item.colorVar, "#2563eb");
    parts.push(`<rect x="${lx}" y="${H - 52}" width="30" height="5" rx="2" fill="${col}"/>`);
    parts.push(`<text x="${lx + 40}" y="${H - 44}" font-size="19" fill="${muted}" ${mono}>${esc(item.text)}</text>`);
    lx += 40 + item.text.length * 11.5 + 36;
  }
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}">${parts.join("")}</svg>`;
  const img = new Image();
  img.onload = () => {
    const canvas = document.createElement("canvas");
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(img, 0, 0);
    canvas.toBlob((blob) => {
      if (!blob) return;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
    }, "image/png");
  };
  img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}
