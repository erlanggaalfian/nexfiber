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
import { Fragment, useState } from "react";
import { Link } from "react-router";
import { Popover } from "radix-ui";
import { Dash as DASH, dashSr, fmtDateTime, fmtDayMonthMs, fmtDec, fmtMbpsValue, fmtTimeMs, jakartaDayKey, kindIs, nf, oltStatusIs, onuStatusIs, orDash, reasonLabel } from "../../data";
import { actionTitle } from "../../../lib/actionTitles";
import { TitleIcon } from "../icons";
import type { OnuDetail as Detail, OnuLog } from "../../../lib/api";
import { sectionTitle } from "../../ui/KpiCard";
import { SectionHeader } from "../../ui/SectionHeader";
import { errorTextXs, retryRestoringFocus, monoRight, mutedText, mutedText11, mutedTextXs, strongInk } from "../../crud";

/* Kosong dinilai hasil trim (putaran 629): string spasi-saja dari
   kolom master/device yang belum terisi lolos gerbang === "" lama
   sehingga baris tampil kosong polos, menyimpang dari orDash
   bersama (blankValue putaran 395). Nilai nyata tampil ter-trim. */
export const dash = (v: unknown) =>
  v === null || v === undefined || (typeof v === "string" && v.trim() === "")
    || (typeof v === "number" && !Number.isFinite(v))
    ? "—" : String(v).trim();
/** Nilai legenda statistik memakai desimal koma seperti gaya pemilik (`5,38 Mbps · 0,28`). */
export const comma = fmtDec;
export const mbpsId = (v: number) => `${fmtMbpsValue(v, v < 10 ? 2 : 1)} Mbps`;
export const mbps = mbpsId;

/** Nilai kosong baris spesifikasi koneksi: konvensi `dash()` ("—") yang diredupkan.
 *  Muted, bukan faint: token faint hanya untuk placeholder (DESIGN §3,
 *  kontras 3,91:1), sedangkan penanda kosong adalah keadaan data yang
 *  dibaca operator sehingga wajib lolos AA seperti teks muted.
 *  Definisi kini satu sumber di data.tsx (Dash/orDash, putaran 165)
 *  dan diteruskan dari sini supaya pemanggil Detail ONU tidak
 *  berubah; salinan identik lama di berkas ini dihapus. */
export { DASH, orDash };

/** Kolom identitas mengikuti acuan: kolom yang memang KOSONG ditulis `None` miring, bukan "—".
 *  Hanya untuk blok identitas — baris spesifikasi koneksi tetap memakai `dash()`/`Inactive`
 *  sesuai aturan pemilik. Tidak pernah mengisi nilai: kosong tetap terlihat kosong. */
export const NONE = <span className="italic text-muted">None</span>;

/** Nilai berunderscore (alamat dan nama hasil parse description,
 *  nama koneksi WAN "2_INTERNET_R_VID_15"): beri kesempatan patah
 *  sesudah tiap garis bawah (<wbr>) supaya baris mobile patah di
 *  batas token ("Apartemen_sanika_…_no_210_" / "polres_wonogiri"),
 *  bukan di tengah token ("…_210_pol" / "res_wonogiri", tangkapan
 *  putaran 107). Garis bawah bukan kesempatan patah bawaan CSS
 *  seperti tanda hubung, jadi overflow-wrap:anywhere saja mematahkan
 *  di huruf mana pun. <wbr> tidak mengubah teks yang disalin atau
 *  dibaca pembaca layar, dan patah tengah token tetap jadi cadangan
 *  bila satu token sendiri lebih lebar dari kolomnya. Satu sumber
 *  di sini: blok identitas (orNone, fromMasterOrDescription) dan
 *  ringkasan nama koneksi panel TR-069 memakai fungsi yang sama. */
export function breakableUnderscore(text: string) {
  const parts = text.split("_");
  if (parts.length < 2) return text;
  return parts.map((part, i) => (
    <Fragment key={i}>{part}{i < parts.length - 1 ? <>_<wbr /></> : null}</Fragment>
  ));
}

export const orNone = (v: unknown) =>
  v === null || v === undefined || String(v).trim() === ""
    ? NONE : <>{breakableUnderscore(String(v).trim())}</>;

/** Mode WAN yang dikenal aplikasi referensi: default `Via the ONU web page`, lalu DHCP /
 *  Static IP / PPPoE untuk ONU yang mendukungnya. Nilai di luar daftar ini DITAMPILKAN APA
 *  ADANYA (bukan error, bukan dipaksa ke salah satu label) supaya mode baru dari device
 *  tetap terbaca operator. Huruf kapital ada di teks label, BUKAN `text-transform` CSS. */
export const WAN_MODE_LABEL: Record<string, string> = {
  webpage: "Via the ONU web page",
  dhcp: "DHCP",
  static: "Static IP",
  pppoe: "PPPoE",
  bridging: "Bridging",
};
/** Mode yang menampilkan IP WAN + baris PPPoE. `webpage` sengaja tidak punya IP. */
export const wanLabel = (mode: string | null) => {
  const m = (mode ?? "").trim();
  return m === "" ? null : (WAN_MODE_LABEL[m.toLowerCase()] ?? m);
};

/** Mode ONU: huruf kapital ada di teks (`Routing`/`Bridging`), bukan CSS. Nilai di luar
 *  daftar tampil apa adanya. Backend mengirim nilai EFEKTIF (CLI, atau default `routing`
 *  bila tidak terbaca CLI) plus `onu_mode_source`, jadi halaman tidak menebak sendiri. */
export const ONU_MODE_LABEL: Record<string, string> = { routing: "Routing", bridging: "Bridging" };
export const onuLabel = (mode: string | null) => {
  const m = (mode ?? "").trim();
  return m === "" ? null : (ONU_MODE_LABEL[m.toLowerCase()] ?? m);
};

/** Mode IP manajemen: `Statis` / `DHCP`. Nilai lain tampil apa adanya. */
export const MGMT_MODE_LABEL: Record<string, string> = {
  static: "Static", dhcp: "DHCP", inactive: "Inactive",
};

/** Interval polling LIVE (`GET /api/onus/{serial}/live`): satu sampel laju
 *  traffic tiap 1 detik (hanya traffic sejak keputusan pemilik 2026-12-03).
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
/** Cangkang kartu Detail ONU (putaran 237): kartu permukaan
 *  bergaris subtle berbantalan 20/24px tanpa shadow (keluarga
 *  Detail ONU memang rata, beda dari kartu Detail OLT
 *  ber-shadow) untuk Section ber kartu, Block, kartu grafik,
 *  dan kartu Status, beserta cermin skeletonnya. Sebelumnya
 *  cangkang yang sama ditulis tangan tujuh kali sehingga
 *  bantalan kartu dan cermin skeletonnya bisa menyimpang
 *  diam-diam. Kartu asli menambah entrance dan scroll-mt-14
 *  di depan token; skeleton tidak beranimasi masuk. */
/** Panel sisipan di dalam kartu Detail ONU (putaran 239):
 *  sisipan sunken/20 tanpa border sendiri (de-boxing DESIGN
 *  6) untuk kartu port Eth/WiFi dan kartu host TR-069 di
 *  dalam Section berkartu, beserta grid status Layanan
 *  mobile. Sebelumnya kelas yang sama ditulis tangan empat
 *  kali dan berhenti di p-5 rata sehingga bantalan
 *  desktopnya 20px, lebih sempit dari bantalan kartu 24px
 *  DESIGN 5; kini sm:p-6 melonggarkannya di desktop dan
 *  tablet, mobile tetap 20px. Pemanggil grid Layanan
 *  menambah kelas gridnya di depan token. */
export const insetPanel = "min-w-0 rounded-xl bg-sunken/20 p-5 sm:p-6";

export const onuCardShell = "rounded-xl border border-subtle bg-surface p-5 sm:p-6";

/** Baris kepala Block Detail ONU (putaran 237): kepala bertile
 *  ber garis bawah dengan celah bungkus gap-x-2.5 gap-y-3
 *  (putaran 195) untuk Block, kepala Status diagnostik, dan
 *  dua cermin skeletonnya. Sebelumnya baris yang sama ditulis
 *  tangan empat kali sehingga celah bungkus kepala dan
 *  cerminnya bisa menyimpang diam-diam. */
export const blockHeadRow = "mb-3 flex flex-wrap items-center gap-x-2.5 gap-y-3 border-b border-line pb-2.5";

export const LABEL_W = "lg:w-[140px]";
export const ROW_GAP = "sm:gap-x-[18px]";
/** Tinggi baris acuan: line-height 1.4286 × ukuran font badan (13px) = 19px. */
export const ROW_LH = "leading-[19px]";

/** Satu baris `dt`/`dd` acuan: label kolom kiri **tebal redup rata kiri (mock)**, isi di kanan.
 *  TANPA kartu/rangka — acuan memakai `<dl>` datar di atas latar halaman, bukan panel. */
export function Section(
  { label, note, action, card = false, children, className = "", id }:
  { label: string; note?: React.ReactNode; action?: React.ReactNode; card?: boolean; children: React.ReactNode; className?: string; id?: string },
) {
  // Varian kartu (mock Detail ONU pemilik): judul + catatan/aksi di kepala kartu,
  // isi padat di dalam bingkai permukaan. Dipakai blok Speed Profile ke bawah.
  // Precision Utility: padding p-5, radius rounded-xl, header via SectionHeader.
  if (card) {
    return (
      <section id={id} className={`entrance scroll-mt-14 ${onuCardShell} ${className}`}>
        <SectionHeader icon={<TitleIcon title={label} />} title={label}
          actions={action ?? (note ? <span className={mutedTextXs}>{note}</span> : undefined)}
          /* Catatan adalah meta, bukan aksi: di mobile ia
             mengambil baris penuh rata kiri seperti meta
             Distribusi signal Rx (putaran 102), bukan jatuh
             yatim rata kanan di bawah judul (nama tipe panjang
             pada Port Ethernet, putaran 103). Aksi sungguhan
             (LastLogPopover) tetap sebaris judul di kanan. */
          actionsClassName={action ? undefined : "max-sm:basis-full max-sm:ml-0"}
          className="mb-3 border-b border-line pb-2.5" />
        {children}
      </section>
    );
  }
  return (
    <section id={id} className={`entrance flex scroll-mt-14 flex-col gap-1 lg:flex-row lg:items-start ${ROW_GAP} ${className}`}>
      <div className={`${LABEL_W} lg:shrink-0 lg:text-right`}>
        {/* Judul section jadi jangkar pindai tanpa menambah garis atau panel. */}
        {/* gap-2.5 tile ke judul setoken SectionHead berikon
            (gap-x-2.5): gap-2 lama membuat judul Section
            tanpa kartu satu-satunya judul bertile 8px
            (putaran 227). */}
        <h2 className={`flex items-center gap-2.5 ${sectionTitle}`}>
          <TitleIcon title={label} />{label}
        </h2>
        {note && <p className={mutedTextXs}>{note}</p>}
      </div>
      <div className="min-w-0 grow">{children}</div>
    </section>
  );
}

/** Blok berjudul bagian atas (Status Device / Identitas / Network & Layanan): kartu
 *  permukaan dengan judul gaya Section, isinya baris label/nilai yang padat.
 *  `badge` = visual status di sisi kiri (di samping judul, mis. badge status ONU);
 *  `action` = grup tombol di sisi kanan judul (mis. `Refresh` pada blok Status).
 *  Precision Utility: padding p-5, radius rounded-xl, header via SectionHeader. */
export function Block(
  { title, sub, badge, action, children, className = "", id }:
  { title: string; sub?: string; badge?: React.ReactNode; action?: React.ReactNode; children: React.ReactNode; className?: string; id?: string },
) {
  return (
    <section id={id} className={`entrance scroll-mt-14 ${onuCardShell} ${className}`}>
      <div className={blockHeadRow}>
        <SectionHeader icon={<TitleIcon title={title} />} title={title} />
        {/* Mobile: subjudul turun ke baris penuhnya sendiri rata
            kiri sejajar teks judul (pl 34px = tile 24px + gap
            10px, pola description SectionHeader), badge dan aksi
            tetap sebaris judul di kanan. Tanpa urutan ini subjudul
            bertahan di baris judul dan meta aksi (ID ONU) jatuh
            sendirian rata kanan di baris kedua sebagai yatim
            (tangkapan putaran 103). Desktop tidak berubah:
            subjudul tetap sebaris judul. */}
        {sub && <span className={`${mutedTextXs} max-sm:order-3 max-sm:basis-full max-sm:pl-[34px]`}>{sub}</span>}
        {/* min-w-0: badge status beralasan panjang (mis. "Offline
            (position_reused_by_new_serial)") menyusut + truncate di mobile,
            bukan mendesak judul/aksi keluar baris. */}
        {badge && <span className="min-w-0 max-sm:order-2">{badge}</span>}
        {/* gap-3 klaster aksi setoken klaster kanan
            SectionHeader/PageTitle (putaran 220): gap-2 lama
            satu-satunya klaster aksi kepala 8px (putaran 227). */}
        {action && <div className="ml-auto flex flex-wrap items-center gap-3 max-sm:order-2">{action}</div>}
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
  { label, value, dot, onEdit, linkValue, editBlockedReason }:
  { label: string; value: React.ReactNode; dot?: "up" | "warn" | "down" | "idle"; onEdit?: () => void; linkValue?: boolean;
    /** Sebab suntingan terhalang (mis. OLT nonaktif, putaran 282):
     *  pensil dan nilai linkValue mati beralasan ini, bukan membuka
     *  modal yang pasti ditolak backend. */
    editBlockedReason?: string },
) {
  /* Tinggi baris seragam untuk semua baris, berpencil atau tidak: baris
     tanpa pencil yang hanya setinggi satu baris teks membuat ritme kartu
     timpang (rapat di atas, renggang di baris edit). Isi diratakan tengah
     vertikal supaya sejajar dengan tombol pencil yang menempati penuh
     tinggi baris. Desktop 28px (keputusan pemilik 2026-12-05: jarak
     antar baris 36px terlalu lebar); sm sampai lg tetap 44px target
     sentuh dua kolom. Di bawah sm label dan nilai bertumpuk: pitch
     54px (label 19 + celah 4 + nilai 19 + bantalan 12) supaya
     pasangan label-nilai terbaca satu kelompok dan jarak antar
     kelompok lebih lega dari celah di dalam kelompoknya; bentuk lama
     tanpa celah dan bantalan menyisakan ±6px antar kelompok,
     berdesakan melawan bantalan kartu 20px (tangkapan putaran 135). */
  const shape = `relative grid w-full min-h-[44px] gap-y-1 py-1.5 sm:grid-cols-[140px_minmax(0,1fr)] sm:items-center sm:gap-y-0 sm:py-0 lg:min-h-7 ${ROW_GAP}`;
  return (
    <div className={shape}>
      <span className={`text-xs font-semibold ${ROW_LH} text-muted`}>{label}</span>
      {/* [overflow-wrap:anywhere]: nilai token panjang tanpa spasi
          (alamat berunderscore hasil parse description) harus patah
          di tepi kartu; tanpa ini teks meluber keluar kartu di
          mobile karena item flex tidak memecah kata tunggal. Sifat
          ini diwariskan tombol linkValue di dalamnya. */}
      <span className={`flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-2 [overflow-wrap:anywhere] ${onEdit ? "pr-11 " : ""}${ROW_LH} ${mutedText}`}>
        {dot && <span aria-hidden className={`h-1.5 w-1.5 shrink-0 rounded-full ${TONE_DOT[dot]}`} />}
        {/* Nilai yang bisa diedit = titik buka popup yang sama dengan pensil.
            Warnanya tinta biasa (bukan cobalt penuh) supaya satu kartu tidak
            penuh teks biru seperti tautan; affordance edit dibaca dari
            pensil yang selalu terlihat + sorot cobalt saat hover/fokus.
            Hanya untuk nilai teks polos: nilai yang sudah memuat tautan/tombol
            sendiri (chip IP, mata password) tidak dibungkus tombol lain.
            Desktop min-h-10: kotak tombol tepat 40px setoken sm (probe
            putaran 67 mengukur 39px dari leading 19px + padding 20px);
            margin negatif menjaga ritme baris 28px pemilik tidak berubah.
            min-w-11: nilai pendek (None, nomor VLAN 15) terukur hanya
            15-31px lebar di probe putaran 447, di bawah target sentuh
            40px walau tingginya 44px; teks tetap rata kiri, nilai panjang
            tetap mematah lewat overflow-wrap. */}
        {linkValue && onEdit ? (
          /* Tanpa aria-label: nama tombol dari nilai barisnya; pensil
             di kanan bernama "Ubah <label>" supaya dua kontrol untuk
             aksi yang sama tidak bernama identik. */
          <button type="button" onClick={onEdit} disabled={!!editBlockedReason}
                  title={editBlockedReason}
                  aria-label={editBlockedReason ? `${label}: ${editBlockedReason}` : undefined}
                  className="-my-2.5 inline-flex min-h-11 min-w-11 items-center py-2.5 text-left font-medium text-ink [overflow-wrap:anywhere] transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:text-brand-text hover:underline active:scale-[0.98] focus-visible:text-brand-text focus-visible:underline disabled:cursor-not-allowed disabled:text-muted disabled:hover:no-underline lg:min-h-10">
            {value}
          </button>
        ) : value}
      </span>
      {onEdit && (
        /* Desktop kotak pensil 40px setoken tombol sm, terpusat pada
           baris 28px ritme pemilik: tombol absolut, jadi ritme baris
           tidak bergeser dan latar hover 40px hanya meluber 6px ke
           baris tetangga di kolom pensil yang kosong teks (nilai
           ber-pr-11), pola tumpang tindih yang sama dengan tombol
           nilai -my-2.5 di atas. Di bawah lg pensil setinggi barisnya. */
        <button
          type="button"
          onClick={onEdit}
          disabled={!!editBlockedReason}
          title={editBlockedReason}
          aria-label={editBlockedReason ? `Edit ${label}: ${editBlockedReason}` : `Edit ${label}`}
          className="absolute right-0 top-0 bottom-0 flex w-11 items-center justify-center rounded-sm text-muted transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-sunken hover:text-brand-text active:scale-[0.98] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-fiber disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-transparent disabled:hover:text-muted lg:top-1/2 lg:bottom-auto lg:h-10 lg:-translate-y-1/2"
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
/** Label tampil nilai status mentah device/backend: nilai dikenal
 *  diterjemahkan, nilai asing tampil apa adanya (jujur, tidak ditebak). */
const MATCH_STATE_LABEL: Record<string, string> = {
  match: "Match", matched: "Match", mismatch: "Mismatch",
};
const CONFIG_STATE_LABEL: Record<string, string> = {
  success: "Succeeded", failed: "Failed", configuring: "Configuring",
  initial: "Not configured yet",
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

/** Baris telemetri blok `Status Device`: grid label 140px yang sama dengan DRow, plus
 *  titik status kecil di depan nilai berstatus. Bukan DRow: baris ini tanpa titik edit
 *  dan labelnya bukan baris identitas/spesifikasi. */
export function TRow(
  { label, dot, children }:
  { label: string; dot?: "up" | "warn" | "down" | null; children: React.ReactNode },
) {
  return (
    /* Celah label-nilai bertumpuk di bawah sm sama dengan DRow
       (putaran 135): tanpa gap-y label dan nilai menempel,
       sedangkan py-1 hanya memisahkan antar baris. */
    <div className={`grid w-full gap-y-1 py-1.5 sm:grid-cols-[140px_1fr] sm:items-baseline sm:gap-y-0 sm:py-1 ${ROW_GAP} ${ROW_LH}`}>
      <span className={`font-semibold ${ROW_LH} text-muted`}>{label}</span>
      <span className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-2 text-muted">
        {dot && <span aria-hidden className={`h-1.5 w-1.5 shrink-0 rounded-full ${TONE_DOT[dot]}`} />}
        {children}
      </span>
    </div>
  );
}

/** Pop up "Latest action log": dibuka dari bawah blok aksi, isinya entri log terakhir ONU ini.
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
                className="inline-flex items-center gap-1.5 rounded-sm border border-line bg-sunken/40 px-2.5 py-1 text-xs font-medium text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-sunken active:scale-[0.98] min-h-11 lg:min-h-10">
          Latest action log
          <CaretDown size={12} aria-hidden />
        </button>
      </Popover.Trigger>
      <Popover.Portal>
        {/* Satu gaya popover dengan menu lain (Layout overlay: radius-md,
            shadow-overlay) — bukan panel kustom. Target desktop 40px
            setoken tombol sm seperti kontrol Detail ONU lain. */}
        {/* Nama popover sama dengan pemicunya (putaran 199, pola
            popover MultiFilter): tanpa aria-label pembaca layar
            membuka wilayah tanpa nama sesudah tombolnya. */}
        <Popover.Content align="start" sideOffset={4} collisionPadding={8} aria-label="Latest action log"
          className="z-50 w-[min(26rem,calc(100vw-2rem))] rounded-md border bg-surface p-1 shadow-overlay data-[state=open]:animate-[fade-in_var(--motion-hover)_ease-out] motion-reduce:animate-none">
          {query.isPending && <p className="p-2 text-muted" role="status">Loading logs…</p>}
          {/* gap-x-3 gap-y-2 setoken pasangan teks + tombol
              banner (putaran 232-233): gap-3 rata lama membuat
              tombol yang turun baris berjarak 12px dari pesan
              galat popover ini. */}
          {query.isError && (
            <p className="flex flex-wrap items-center gap-x-3 gap-y-2 p-2 text-down" role="alert">
              {query.error?.message}
              <button type="button" aria-label="Try Again loading the latest action log" aria-busy={query.isFetching || undefined}
                      disabled={query.isFetching} onClick={(e) => {
                        const container = e.currentTarget.closest('[aria-label="Latest action log"]');
                        void retryRestoringFocus(() => query.refetch(), container);
                      }}
                      className="inline-flex min-h-11 items-center font-medium text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] disabled:text-muted lg:min-h-10">
                Try Again
              </button>
            </p>
          )}
          {!query.isPending && !query.isError && rows.length === 0 && (
            <p className="p-2 text-muted">No logs for this ONU yet.</p>
          )}
          <ul className="min-w-0">
            {rows.map((l) => (
              <li key={l.id} className="flex min-h-9 flex-wrap items-center gap-x-1.5 gap-y-0.5 border-b px-2 py-1 last:border-0 max-md:min-h-12">
                {/* Nama tautan menyebut aksi, waktu, dan hasilnya:
                    aksi yang sama berulang membuat lima tautan
                    bernama identik tanpa nama itu. */}
                <Link className="inline-flex min-h-11 items-center text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] lg:min-h-10" to={href}
                      aria-label={`${logDesc(l.action)}: log ${fmtDateTime(l.created_at)}${l.success ? "" : ", failed"}`}>{logDesc(l.action)}</Link>
                <span className={mutedTextXs}>{fmtDateTime(l.created_at)}</span>
                {!l.success && <span className={errorTextXs}>failed</span>}
              </li>
            ))}
          </ul>
          {rows.length > 0 && (
            <Link className="inline-flex min-h-11 items-center px-2 py-1 text-xs text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] lg:min-h-10" to={href}
                  aria-label="Open in Log: all logs for this ONU">
              Open in Log
            </Link>
          )}
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

export function ConfigureLink({ label, onClick, disabled = false, disabledReason }: { label: string; onClick: () => void; disabled?: boolean; disabledReason?: string }) {
  // Transisi warna token gerak (putaran 193): Set, Try Again
  // popover log, tautan baris log, dan Open in Log adalah
  // tautan brand terakhir di Detail ONU tanpa transisi,
  // setoken sapuan tautan putaran 188-192.
  /* Nama aksesibel diawali teks terlihat Set (putaran 352):
     label Configure saja tidak memuat Set, perintah suara
     tidak menemukan tombol yang terlihat. */
  // Ambang lg, bukan md: navigasi bawah sentuh berlaku sampai 1024px,
  // jadi target "Set" harus tetap 44px di 768–1023px. Desktop 40px
  // (lg:min-h-10) selaras tombol sm di sel tabel yang sama, bukan teks
  // polos setinggi baris. Saat terhalang, sebabnya ikut di title dan
  // aria-label (pola UserManagement): title saja tidak tampil di
  // sentuh dan tidak dibaca pembaca layar pada tombol nonaktif.
  return (
    <button type="button" onClick={onClick} disabled={disabled}
            aria-label={disabled && disabledReason ? `Set: ${label}: ${disabledReason}` : `Set: ${label}`}
            title={disabled && disabledReason ? disabledReason : label}
            className="inline-flex min-h-11 min-w-11 items-center justify-center gap-1.5 px-2 text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] disabled:cursor-not-allowed disabled:text-muted disabled:no-underline lg:min-h-10 lg:min-w-0 lg:px-0">
      {/* Ikon 14 setoken ikon tombol sm lain (ArrowsOut kartu
          grafik, spinner busy Button): 13 lama satu-satunya
          ikon tombol Detail ONU di luar keluarga 14. */}
      <PlusCircle size={14} aria-hidden />
      Set
    </button>
  );
}

/** ONU benar-benar online (status device online dan tidak dinonaktifkan
 *  admin): satu penentu untuk kejujuran Detail ONU (LIVE, tautan IP,
 *  penanda terakhir online). */
export const onuOnline = (d: { status: string; admin_state: string | null }) =>
  onuStatusIs(d.status, "online") && !kindIs(d.admin_state, "disabled");

/** OLT pemilik ONU tidak terjangkau: aksi device tidak dapat dijalankan. */
export const oltUnreachable = (d: { olt_status?: string }) =>
  !oltStatusIs(d.olt_status ?? "online", "online");

/** OLT pemilik ONU dinonaktifkan operator (putaran 282): backend
 *  menolak aksi perangkat dan job baca 409, jadi aksi tulis
 *  digerbangi di muka beralasan ini, bukan sesudah form diisi. */
export const oltInactive = (d: { olt_is_active?: boolean }) => d.olt_is_active === false;

export const oltInactiveReason = (oltName: string) =>
  `OLT ${oltName} is inactive. Enable the OLT before running device actions.`;

/** Sebab putus terakhir dalam bahasa operator; sebab kosong dari device
 *  berarti ONU berhenti merespons (prototipe putaran 17). */
export function downCauseLabel(d: { status: string; last_down_reason: string | null }): string {
  const sebab = reasonLabel(d.last_down_reason);
  if (sebab) return sebab;
  /* Status dinilai hasil trim tanpa peka huruf (putaran 662). */
  const status = d.status.trim().toLowerCase();
  if (status === "los") return "Cable/fiber cut (LOS)";
  // Cadangan tanpa sebab device memakai label yang sama dengan
  // reasonLabel untuk status itu, supaya ONU yang sama tidak tampil
  // "Dying Gasp" saat sebabnya terbaca dan "PowerDown" saat tidak.
  if (status === "dying_gasp") return "Dying Gasp";
  if (status === "power_off") return "Power outage";
  if (status === "unknown") return "Unknown";
  return "Not responding";
}

/** Chip IP tanpa tautan untuk ONU tidak online: IP lama ditandai terakhir,
 *  bukan tautan hidup ke web ONU yang sedang mati. */
export function IpStatic({ ip, className = "" }: { ip: string; className?: string }) {
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-sm border border-subtle bg-sunken px-1.5 py-0.5 font-mono-num text-[11px] font-semibold text-muted ${className}`}
          title="Last IP read; the ONU is currently offline">
      {ip} <span className="font-sans font-medium">(last)</span>
    </span>
  );
}

/** Judul kecil di dalam kartu grafik / panel LIVE. Acuan tidak memberi judul pada kartu
 *  grafiknya (legendanya yang menamai seri); di sini judul dipertahankan karena kartu
 *  Nexfiber juga memuat pemilih rentang, jadi tanpa judul isinya ambigu. */
/* Celah bungkus kepala kartu gap-y-3 setoken kepala bagian (putaran
   197): catatan yang turun baris tidak menempel 10px ke judul. */
export function CardHead({ title, note, action }: { title: string; note?: React.ReactNode; action?: React.ReactNode }) {
  return (
    <div className="mb-3 flex flex-wrap items-center gap-x-2.5 gap-y-3">
      <h3 className="text-sm font-semibold">{title}</h3>
      {note && <span className={mutedTextXs}>{note}</span>}
      {action && <span className="ml-auto">{action}</span>}
    </div>
  );
}

/** Password PPPoE: selalu MASK default `**********` — nilai asli tidak pernah tampil
 *  begitu halaman termuat; tombol mata membuka/menutupnya (nilai MEMANG dari backend
 *  `d.pppoe_password`, manager-only menurut RBAC backend). Tanpa nilai password tetap
 *  keterangan jujur `Managers only`, tanpa tombol mata — tidak diganti contoh.
 *  Tombol mata -my-2.5 seperti tombol linkValue DRow: kotak sentuh
 *  44/40px dengan margin-box bersih 24/20px, supaya baris PPPoE
 *  tidak menembus ritme 28px desktop dan 59px ponsel baris
 *  tetangganya (putaran 151). */
export function PppoePassword({ password, isManager }: { password: string | null; isManager?: boolean }) {
  const [shown, setShown] = useState(false);
  /* Manager tanpa simpanan (belum terbaca/dekripsi gagal)
     bukan alasan peran (putaran 283). */
  if (!password) return <span className="text-muted">{isManager ? "not read yet" : "Managers only"}</span>;
  return (
    <>
      {/* Bintang samaran aria-hidden + sr-only "tersembunyi"
          (putaran 199): pembaca layar lama mengeja sepuluh
          bintang, dan keadaan tersembunyinya tidak dinyatakan. */}
      <span className={`font-mono-num text-ink ${shown ? "" : "tracking-wider"}`}>
        {shown ? password : <><span aria-hidden>**********</span><span className="sr-only">hidden</span></>}
      </span>
      <button type="button" onClick={() => setShown(!shown)}
              aria-pressed={shown}
              aria-label={shown ? "Hide PPPoE password" : "Show PPPoE password"}
              className="-my-2.5 flex min-h-11 min-w-11 items-center justify-center rounded-sm text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-sunken active:scale-[0.98] lg:min-h-10 lg:min-w-10"
              title={shown ? "Hide" : "Show"}>
        {shown ? <EyeSlash size={14} aria-hidden /> : <Eye size={14} aria-hidden />}
      </button>
    </>
  );
}

/** Username PPPoE: bisa disembunyikan dan ditampilkan dengan tombol
 *  mata, pola yang sama dengan password PPPoE (pemilik, 2026-12-04). */
export function PppoeUsername({ username }: { username: string | null }) {
  const [shown, setShown] = useState(false);
  /* Kosong tampil strip redup bersalinan sr-only sebabnya
     seperti nilai kosong Detail ONU lain (putaran 217):
     DASH polos tidak terumumkan pembaca layar sama sekali. */
  if (!username) return dashSr("username not read yet");
  return (
    <>
      {/* Bintang samaran aria-hidden + sr-only "tersembunyi",
          pola password PPPoE di atas (putaran 199). */}
      <span className={`font-mono-num text-ink ${shown ? "" : "tracking-wider"}`}>
        {shown ? username : <><span aria-hidden>**********</span><span className="sr-only">hidden</span></>}
      </span>
      <button type="button" onClick={() => setShown(!shown)}
              aria-pressed={shown}
              aria-label={shown ? "Hide PPPoE username" : "Show PPPoE username"}
              className="-my-2.5 flex min-h-11 min-w-11 items-center justify-center rounded-sm text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-sunken active:scale-[0.98] lg:min-h-10 lg:min-w-10"
              title={shown ? "Hide" : "Show"}>
        {shown ? <EyeSlash size={14} aria-hidden /> : <Eye size={14} aria-hidden />}
      </button>
    </>
  );
}

/** Tautan ke alamat IP device: tab baru + ikon keluar seperti acuan. Dipakai untuk
 *  IP WAN dan IP manajemen; `http://` karena yang dituju halaman web ONU di LAN.
 *  `title` = tooltip judul tautan (mock). Chip seragam `bg-sunken border border-line
 *  text-brand-text` untuk kedua baris (mock). */
export function IpLink({ ip, title, className = "" }: { ip: string; title?: string; className?: string }) {
  return (
    // Target sentuh mobile 44px adalah chipnya sendiri (min-h-11),
    // bukan pseudo-element: pseudo 44px meluber melewati celah antar
    // baris DRow dan bisa menelan ketukan baris tetangga (putaran 20).
    // Desktop 40px (lg:min-h-10), setoken tombol sm. -my-2 membuat
    // margin-box bersih 28px: baris berchip kembali ke ritme 28px
    // desktop dan 63px ponsel, chip menonjol 8px ke zone glyph
    // tetangga yang kosong (putaran 151).
    <a className={`-my-2 inline-flex min-h-11 items-center gap-1.5 rounded-sm border border-subtle bg-sunken px-2 py-0.5 font-mono-num text-[11px] font-semibold text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-surface active:scale-[0.98] lg:min-h-10 lg:px-1.5 ${className}`}
       href={`http://${ip}`}
       target="_blank" rel="noopener noreferrer" title={title}
       aria-label={title ? `${ip}: ${title} (new tab)` : undefined}>
      {ip}
      <ArrowSquareOut size={12} aria-hidden />
      {/* Tujuan tautan ikut nama aksesibel (putaran 352):
          tujuan Web GUI atau WAN IP lama hanya ada di title
          tooltip, daftar tautan pembaca layar hanya mendengar
          dua alamat IP tanpa beda tujuan. Tab baru dinyatakan
          ke pembaca layar (putaran 199): ikon
          keluar aria-hidden dan title tidak selalu terbaca,
          jadi tanpa ini tautan berpindah tab tanpa peringatan. */}
      <span className="sr-only">(new tab)</span>
    </a>
  );
}

export function fmtDistance(m: number | null) {
  if (m === null) return "—";
  return m >= 1000 ? `${comma(m / 1000, 2)} km` : `${nf.format(m)} m`;
}

/** Batas atas sumbu yang "tidy": 1, 2, 5 × 10^n tepat di atas nilai puncak. */
export function niceTop(peak: number) {
  if (!(peak > 0)) return 1;
  const pow = 10 ** Math.floor(Math.log10(peak));
  for (const m of [1, 2, 5, 10]) if (peak <= m * pow) return m * pow;
  return 10 * pow;
}

// Tick < 1 Mbps dengan 2 desimal (0.05 Mbps sebelumnya tampil "0.0" dan tak
// terbedakan). Desimal titik Inggris seperti fmt1/fmtDec (putaran 253:
// koma desimal Indonesia lama tertinggal di sumbu ini).
export const axisTick = (v: number) =>
  (v === 0 ? "0" : v < 1 ? v.toFixed(2).replace(/0+$/, "").replace(/\.$/, "") : String(Number(v.toFixed(1))));

/** Label satu sumbu utuh dengan jumlah desimal yang sama di semua tick:
 *  axisTick per nilai menghasilkan sumbu campuran ("5, 3.8, 2.5, 1.3, 0")
 *  yang terlihat tidak tidy. Sumbu bilangan bulat tetap tanpa desimal;
 *  sumbu traffic dengan puncak di bawah atau tepat 1 Mbps memakai 2
 *  desimal supaya tick perempat (0.25 dan 0.75) tidak membulat jadi
 *  label yang menyesatkan; selebihnya 1 desimal. */
export function axisTickLabels(ticks: number[]): string[] {
  const hi = Math.max(...ticks.map((t) => Math.abs(t)));
  let decimals = ticks.every((t) => Number.isInteger(t)) ? 0 : hi <= 1 ? 2 : 1;
  /* Label tick yang sama persis untuk dua garis kisi berbeda
     berbohong soal skala (sumbu puncak 0,01 Mbps lama membaca
     "0.01, 0.01, 0.01, 0.00"): naikkan desimal sampai tiap
     label berbeda (putaran 279). */
  let labels = ticks.map((t) => t.toFixed(decimals));
  while (new Set(labels).size !== labels.length && decimals < 4) {
    decimals += 1;
    labels = ticks.map((t) => t.toFixed(decimals));
  }
  return labels;
}

/** Domain sumbu signal dalam dBm bulat: batas dijepit floor/ceil lalu
 *  rentangnya digenapkan ke kelipatan 4, supaya lima tick sumbu jatuh di
 *  bilangan bulat (-20, -23, -26, ...) dan bukan pecahan seperti -20,1.
 *  Dipakai grafik Rx histori dan grafik signal LIVE Detail ONU. */
export function signalDomain(rawMin: number, rawMax: number): [number, number] {
  const lo = Math.floor(rawMin);
  let hi = Math.ceil(rawMax);
  const span = hi - lo;
  if (span % 4 !== 0) hi += 4 - (span % 4);
  return [lo, hi];
}

/** Rentang histori grafik satu sumber untuk Detail ONU dan Graph Data:
 *  pilihan, lebar jendela, dan ambang celah mengikuti keranjang
 *  agregasi server per rentang (1 day mentah 5 menit, 2 days keranjang
 *  15 menit, 1 week keranjang 30 menit, 1 month keranjang 2 jam):
 *  ambang tetap 15 menit memutus garis rentang panjang di setiap titik.
 *  Sebelumnya ketiga tabel ini disalin di kedua halaman. */
export type HistoryRange = "24h" | "48h" | "7d" | "30d";
export const HISTORY_RANGES: { value: HistoryRange; label: string }[] = [
  { value: "24h", label: "1 day" },
  { value: "48h", label: "2 days" },
  { value: "7d", label: "1 week" },
  { value: "30d", label: "1 month" },
];
export const HISTORY_RANGE_MS: Record<HistoryRange, number> = {
  "24h": 24 * 3600e3, "48h": 48 * 3600e3, "7d": 7 * 24 * 3600e3, "30d": 30 * 24 * 3600e3,
};
/* Ambang celah 1,5x lebar bucket backend (48h 15 menit, 7d 30
   menit, 30d 2 jam, selaras epoch lewat date_bin): bucket
   bersebelahan berjarak persis satu bucket, jadi satu bucket
   hilang berjarak dua bucket dan harus memutus garis.
   Ambang 2,5-3x lama menjembatani bucket hilang dengan garis
   lurus karangan (30d: 24 jam lurus) sambil label pembaca
   layar mengaku tidak ada celah (putaran 285). Rentang 24h
   mentah tanpa bucket mempertahankan ambang longgar 15 menit
   untuk jitter sampler. */
export const HISTORY_GAP_MS: Record<HistoryRange, number> = {
  "24h": 15 * 60 * 1000,
  "48h": 22.5 * 60 * 1000,
  "7d": 45 * 60 * 1000,
  "30d": 3 * 3600 * 1000,
};

/** Label tick sumbu traffic gaya dummy satu sumber (grafik histori dan
 *  LIVE): satuan di atas tick, satu desimal, Gbps membagi seribu.
 *  Sumbu bilangan bulat tetap satu desimal ("4,0") seperti dummy,
 *  bukan tanpa desimal. Jumlah desimal mengikuti langkah tick:
 *  aturan lama (dua desimal bila puncak di bawah 1) membuat sumbu
 *  puncak 0,01 Mbps membaca "0.01, 0.01, 0.01, 0.00" — tiga garis
 *  kisi berlabel sama (tangkapan Graph Data putaran 279). Desimal
 *  dipilih sekecil mungkin yang masih membedakan tiap tick:
 *  10^-d tidak lebih dari langkah/2,5. */
export function trafficTickLabels(ticks: number[], gbps: boolean): string[] {
  const vals = ticks.map((t) => (gbps ? t / 1000 : t));
  const step = vals.length > 1 ? Math.abs(vals[0] - vals[1]) : 0;
  const decimals = step > 0
    ? Math.min(4, Math.max(1, Math.ceil(Math.log10(2.5 / step))))
    : 1;
  return vals.map((t) => comma(t, decimals));
}

/** Tengah malam Asia/Jakarta untuk satu cap waktu. Jakarta tetap
 *  UTC+7 tanpa DST, jadi tengah malamnya adalah tanggal Jakarta pada
 *  +07:00; label sumbu tidak mengikuti zone browser. */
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
export function timeTicks(tStart: number, tEnd: number): { x: number; label: string }[] {
  if (!Number.isFinite(tStart) || !Number.isFinite(tEnd) || tEnd <= tStart) return [];
  const span = tEnd - tStart;
  // Rentang sekitar seminggu: satu label per hari supaya label mingguan
  // tidak melompat tak beraturan (prototipe putaran 17).
  if (span > 4 * 24 * 3600_000 && span <= 9 * 24 * 3600_000) {
    const labels: { x: number; label: string }[] = [];
    for (let t = jakartaMidnight(tStart); t <= tEnd && labels.length < 9; t += 24 * 3600_000) {
      if (t >= tStart - 12 * 3600_000) labels.push({ x: Math.min(100, Math.max(0, ((t - tStart) / span) * 100)), label: jakartaDayLabel(t) });
    }
    if (labels.length >= 3) return labels;
  }
  const fmt = (ms: number) => (span <= 48 * 3600_000 ? fmtTimeMs(ms) : fmtDayMonthMs(ms));
  const labels = [0, 0.25, 0.5, 0.75, 1].map((f) => ({ x: f * 100, label: fmt(tStart + f * span) }));
  // Rentang 1 atau 2 days melintasi tengah malam: tick pertama dan
  // terakhir membawa tanggal supaya jam yang sama di dua hari tidak
  // tertukar.
  if (span <= 48 * 3600_000) {
    labels[0] = { ...labels[0], label: `${jakartaDayLabel(tStart)} ${labels[0].label}` };
    labels[labels.length - 1] = { ...labels[labels.length - 1], label: `${jakartaDayLabel(tEnd)} ${labels[labels.length - 1].label}` };
  }
  return labels;
}

/** Baris tick sumbu waktu. Di layar sempit tick ganjil disembunyikan:
 *  lima label jam+tanggal tidak muat di 390px dan teksnya bertumpuk
 *  menjadi rangkaian tak terbaca; tick awal, tengah, dan akhir cukup.
 *  Tick terakhir selalu tampil: pada rentang seminggu (8 label harian)
 *  tick terakhir berindeks ganjil, dan menyembunyikannya membuat sumbu
 *  terbaca berhenti sehari sebelum data terakhir. */
export function TimeAxis({ tStart, tEnd, className = "", compact = false }: { tStart: number; tEnd: number; className?: string; compact?: boolean }) {
  const ticks = timeTicks(tStart, tEnd);
  if (ticks.length === 0) return null;
  return (
    /* Ukuran dan jarak sumbu setoken DummyXAxis Detail ONU
       (text-[11px], mt-1 dari svg): text-[10px] tanpa jarak
       lama membuat sumbu waktu Graph Data satu-satunya label
       sumbu 10px di aplikasi dan menempel ke svg-nya,
       sementara sumbu Y grafik yang sama 11px (putaran 181).
       Tinggi baris tidak berubah: label sumbu mewarisi lh
       badan 20px seperti bar skeletonnya. */
    /* Label absolut pada pecahan tick-nya (putaran 253):
       justify-between lama menggeser label tengah dari titik
       tick-nya, diperparah label pertama bertanggal panjang.
       Label pertama rata kiri dan terakhir rata kanan supaya
       tidak meluber keluar area plot. */
    <p className={`relative mt-1 h-5 px-1 font-mono-num ${mutedText11} ${className}`} aria-hidden>
      {ticks.map((t, i) => (
        /* Grafik kecil (kartu per ONU Graph Data, lebar plot
           ±340px di desktop juga): lima label bertabrakan —
           label pertama bertanggal ("09 Dec 17:25") menimpa
           tick 25% ("23:25") di tangkapan putaran 279. Mode
           compact menyembunyikan tick ganjil di semua lebar,
           seperti max-sm di grafik lebar; tick terakhir
           tetap tampil. Tick tengah ikut disembunyikan di
           bawah 430px (putaran 538): sesudah inset agregat
           boleh menyusut mengikuti kartu, plot di lebar 320
           hanya 138px dan label tengah menimpa label
           bertanggal pertama dan terakhir; awal dan akhir
           rentang tetap terbaca. */
        <span key={i} className={`absolute whitespace-nowrap ${i === 0 ? "" : i === ticks.length - 1 ? "-translate-x-full" : "-translate-x-1/2"} ${i % 2 === 1 && i !== ticks.length - 1 ? (compact ? "hidden" : "max-sm:hidden") : i * 2 === ticks.length - 1 ? "max-[430px]:hidden" : ""}`} style={{ left: `${t.x}%` }}>{t.label}</span>
      ))}
    </p>
  );
}

/** Kolom label sumbu Y: satuan di atas, label tick menempel tepat
 *  pada garis kisinya. Label diposisikan absolut pada pecahan
 *  tick-nya di dalam area plot (di bawah baris satuan), bukan
 *  justify-between di sisa tinggi kolom: bentuk lama menggeser
 *  label sekitar satu baris satuan ke bawah dari garis kisinya,
 *  sehingga puncak kurva 1,4 Mbps terbaca di antara tick 1,5 dan
 *  2,0 padahal legenda menyebut maks 1,4 (tangkapan Graph Data
 *  putaran 207). Area plot kolom ini sejajar area plot svg di
 *  sebelahnya karena sisi svg membawa baris satuan tak terlihat
 *  setinggi yang sama (YAxisSpacer). */
export function YAxis({ unit, labels, heightClass, padded = false }: {
  unit: string; labels: string[]; heightClass: string;
  /** Sisi svg berbingkai p-1 (grafik Detail ONU): kolom label
   *  ikut py-1 supaya area plotnya sejajar kotak svg. */
  padded?: boolean;
}) {
  return (
    <div className={`flex ${heightClass} w-12 shrink-0 flex-col ${monoRight} ${mutedText11} ${padded ? "py-1" : ""}`} aria-hidden>
      <span className="mb-1 font-sans font-bold text-muted">{unit}</span>
      <span className="relative flex-1">
        {labels.map((label, i) => (
          <span key={i} className="absolute right-0 -translate-y-1/2"
                style={{ top: `${labels.length > 1 ? (i / (labels.length - 1)) * 100 : 0}%` }}>{label}</span>
        ))}
      </span>
      {/* Cadangan bawah setinggi baris sumbu X di kolom svg
          (mt-1 + lh 20px, putaran 253): tanpa ini area plot
          kolom label ±24px lebih tinggi dari area plot svg
          dan label bawah meleset ±24px di bawah garis kisi
          terbawahnya di semua grafik ber-YAxis. */}
      <span aria-hidden className="mt-1 block h-5 shrink-0" />
    </div>
  );
}

/** Baris satuan tak terlihat di sisi svg, setinggi baris satuan
 *  YAxis: tanpa ini area plot svg mulai di tepi atas kolomnya
 *  sedangkan label tick mulai di bawah satuan, dan keduanya
 *  bergeser satu baris (putaran 207). */
export function YAxisSpacer({ unit }: { unit: string }) {
  return <span aria-hidden className="invisible mb-1 font-sans text-[11px] font-bold">{unit}</span>;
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
 *  `vlan_number` lama tetap dipakai HANYA oleh dialog "Edit VLAN" (menulis satu VLAN
 *  primer) dan sebagai tampilan sementara selagi `service_vlans` belum dikirim backend —
 *  dengan keterangan eksplisit bahwa daftarnya belum tersedia, bukan daftar karangan.
 *  Semua field dibuat opsional supaya bentuk final kontrak sibling tidak memaksa
 *  perubahan tipe bersama di `lib/api.ts`. */
export type OnuServiceVlan = {
  vlan_id?: number | null;
  name?: string | null;
  is_management?: boolean | null;
  /** `false` = ada di device tapi belum terdaftar di master VLAN; tetap ditampilkan. */
  in_master?: boolean | null;
  /** Indeks service-port ONU tercatat sah dari sinkron perangkat
   *  (satu definisi dengan gerbang pengurangan Attached VLANs
   *  backend, putaran 280): `false` berarti pengurangan VLAN akan
   *  ditolak sampai sinkron berikutnya. Sama di semua baris. */
  index_recorded?: boolean | null;
};

export type DetailWithVlans = Detail & {
  service_vlans?: OnuServiceVlan[] | null;
  /** Hasil parse `description` ONU di device (read-only; belum tentu = kolom operator).
   *  Dipakai hanya sebagai sumber kedua saat kolom master kosong — placeholder master
   *  yang kosong tidak boleh menutupi nilai nyata yang memang ada di description
   *  device. `authorized_on` murni dari penanda `_authd_`: kalau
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
 *  device (token zone_/descr_/odb_ dari aplikasi referensi). `null` di
 *  keduanya = "—". Label penanda asal dihapus atas perintah pemilik
 *  2026-12-01: nilai description tampil apa adanya seperti nilai master. */
export function fromMasterOrDescription(master: unknown, parsed: string | null | undefined) {
  const m = master === null || master === undefined || String(master).trim() === "" ? null : String(master).trim();
  if (m !== null) return <>{breakableUnderscore(m)}</>;
  const p = parsed === null || parsed === undefined || parsed.trim() === "" ? null : parsed.trim();
  /* Pemanggilnya hanya blok identitas Informasi ONU, yang konvensinya
     kolom kosong ditulis None miring (lihat NONE di atas): Alamat,
     Zone, dan Tanggal otorisasi kosong tidak boleh tampil strip
     sementara Preset/Kontak/ID eksternal di kartu yang sama tampil
     None (tangkapan putaran 54). */
  if (p === null) return NONE;
  return <>{breakableUnderscore(p)}</>;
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

/** Nomor VLAN yang BENAR-BENAR terpasang di device — sumber centang awal modal
 *  "Update attached VLANs" dan VLAN WAN "Update ONU mode".
 *
 *  Beda dari `serviceVlans()` yang untuk TAMPILAN: di sini VLAN management TIDAK
 *  disaring. Alasannya keselamatan traffic, bukan kosmetik: `build_attached_vlans` di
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

/** Indeks service-port tercatat menurut Detail ONU (`index_recorded`
 *  backend, putaran 280). `false` hanya bila baris service_vlans ada
 *  dan backend menyatakan indeks belum tercatat: daftar kosong/belum
 *  dikirim berarti tidak ada VLAN yang bisa dikurangi, jadi gerbang
 *  pengurangan modal Attached VLANs tidak perlu menahan apa pun. */
export function serviceIndexRecorded(d: DetailWithVlans): boolean {
  if (!Array.isArray(d.service_vlans) || d.service_vlans.length === 0) return true;
  return d.service_vlans[0].index_recorded !== false;
}

/* --- Grafik gaya dummy (2026-12-03): area terisi, legenda "current/max",
 *     ekspor PNG/CSV nyata. Dipakai grafik traffic, signal, dan LIVE. --- */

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
    <p className={`relative mt-1 h-5 px-1 font-mono-num ${mutedText11}`} aria-hidden>
      {labels.map((l, i) => (
        <span key={i} className={`absolute whitespace-nowrap ${i === 0 ? "" : i === labels.length - 1 ? "-translate-x-full" : "-translate-x-1/2"} ${i % 2 === 1 && i !== labels.length - 1 ? "max-sm:hidden" : ""}`} style={{ left: `${l.x}%` }}>{l.label}</span>
      ))}
    </p>
  );
}

/** Legenda dummy: garis warna + "Download · current X · max Y". */
/** Legenda grafik: nama seri tebal, nilai sekarang jelas, nilai tertinggi
 *  redup. Satu baris per seri supaya kanan dan kiri sejajar. */
export function ChartLegend({ items }: {
  items: { swatch: string; name: string; now: React.ReactNode; peak?: React.ReactNode }[];
}) {
  return (
    <div className="mt-2 flex flex-col gap-1.5 text-xs">
      {items.map((it) => (
        <span key={it.name} className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          {/* Segmen tidak terpotong di tengah frasa ("now 0.00" /
              "Mbps"): bungkus hanya boleh jatuh di antara segmen.
              Kata dan satuan sans, angka mono dari pemanggil:
              string mono utuh lama memono-kan kata sekarang/
              tertinggi dan satuan (putaran 163). */}
          <span className="inline-flex items-baseline gap-x-2 whitespace-nowrap">
            <span aria-hidden className={`inline-block h-0.5 w-4 shrink-0 -translate-y-0.5 rounded ${it.swatch}`} />
            {/* Kerning mati seperti legenda Graph Data: pasangan gg
                semibold 12px ("Upload") bertabrakan glifnya di
                tangkapan putaran 173. */}
            <span className={`${strongInk} [font-kerning:none]`}>{it.name}</span>
          </span>
          <span className="whitespace-nowrap text-ink">{it.now}</span>
          {it.peak && <span className="whitespace-nowrap text-muted">{it.peak}</span>}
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
  /** Penanda netral kedua (perubahan level signal), digambar abu di bawah penanda putus. */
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
