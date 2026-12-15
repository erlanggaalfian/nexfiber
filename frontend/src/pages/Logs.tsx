/** Log, PRD 3.4.15 (read-only; retensi otomatis, tanpa tombol hapus). Pola filter+paginasi
 *  sama dengan Configured.tsx: state tersimpan di URL. Klik baris = dialog detail dengan
 *  command/response mentah (password sudah dimask backend sebelum disimpan).
 */
import { ClockCounterClockwise, MagnifyingGlass } from "@phosphor-icons/react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { memo, useCallback, useDeferredValue, useEffect, useId, useState } from "react";
import { useSearchParams } from "react-router";
import { DEFAULT_PAGE_SIZE, FilterStateNote, FooterPager, MetaSegments, MobileCard, MobileCardHead, PAGE_SIZES, SearchField, TableCard, cardMetaFirst, cardMetaNext, cellSub, filterInput, filterLabel, focusFirstVisible, metaLabel, orDashSr, wrapCenterRow, wrapRow, monoNowrap, monoBreak, mutedText, strongBreak, blockBreak, errorText, hoverTransition } from "../components/crud";
import { ModalShell } from "../components/onu/modals/ModalShell";
import { NoticeBanner, PageTitle, PairedTime, fmtAgo, fmtDateTime, fmtDateTimeSec, jakartaDayKey, oltLabelById, oltOptionLabel, retryRestoringFocus, usernameOf, isManagerRole } from "../components/data";
import { Button } from "../components/ui/button";
import { CountPill, InfoTag, TonePill } from "../components/ui/StatusBadge";
import { PageFooter } from "../components/ui/Pagination";
import { MobileFilterHead } from "../components/ui/MobileFilterHead";
import { actionTitle } from "../lib/actionTitles";
import { canonicalIdParam } from "../lib/pagination";
import { ApiError, api, apiList, listTruncation, qs, type LogPage, type LogRow, type Olt, type User } from "../lib/api";
import { useAuth } from "../lib/auth";

export const LOG_CATEGORIES: { value: string; label: string }[] = [
  { value: "", label: "All categories" },
  { value: "authorize", label: "Authorize" },
  { value: "reboot", label: "Reboot" },
  { value: "service", label: "Service and data" },
  { value: "delete", label: "Delete" },
  { value: "olt", label: "OLT" },
  { value: "user", label: "User" },
  { value: "login", label: "Login" },
];
const CATEGORIES = LOG_CATEGORIES;

/* Label kategori satu sumber untuk kolom tabel, segmen kartu
   mobile, dan baris dialog detail (putaran 602): kategori lama
   hanya tampil sebagai pill di tabel desktop, kartu mobile dan
   dialog detail tidak menyebutnya sama sekali sehingga hasil
   saringan kategori di ponsel tidak bisa dibedakan kategorinya
   tanpa menebak dari kode aksi. Nilai tak dikenal tampil apa
   adanya, bukan hilang. */
/* Kategori spasi-saja bukan kategori: pill dan segmen kosong
   lama tidak menyatakan apa pun, padahal kategori tak dikenal
   lain tampil apa adanya. Dinilai hasil trim seperti nilai
   kosong lain (putaran 628), tanpa peka huruf supaya kategori
   warisan berhuruf besar tetap berlabel kanoniknya, bukan
   tampil mentah seperti "SERVICE" melewati "Service and data"
   (putaran 663). */
const categoryLabel = (category: string): string =>
  CATEGORIES.find((c) => c.value === category.trim().toLowerCase())?.label ?? (category.trim() || "No category");

/* Aktor log satu penilaian untuk tabel, kartu, dialog, dan nama
   aksesibel (putaran 628): username null memang aktor sistem,
   tetapi username kosong atau spasi-saja adalah aktor yang
   tidak tercatat, bukan bukti sistem dan bukan sel kosong.
   Username nyata tampil ter-trim sebagai ID mono. */
const actorOf = (l: LogRow): { label: string; mono: boolean } =>
  l.username?.trim()
    ? { label: l.username.trim(), mono: true }
    : { label: l.username == null ? "system" : "unknown user", mono: false };

/* Kode aksi spasi-saja dinyatakan, bukan subbaris dan segmen
   kosong (putaran 628); judulnya lewat actionTitle bersama. */
const actionCodeOf = (l: LogRow): string => l.action.trim() || "no action code";

/** Sanitasi parameter URL: nilai tak sah jatuh ke kosong, bukan dikirim
 *  ke backend menjadi 422 atau filter kosong yang menyesatkan. Tanggal
 *  harus format YYYY-MM-DD dan tanggal nyata (2026-02-31 ditolak). */
const validDateParam = (v: string | null): string => {
  if (!v || !/^\d{4}-\d{2}-\d{2}$/.test(v)) return "";
  const [y, m, d] = v.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d ? v : "";
};
/* Id alamat dinilai kanonis IdInt backend (1..bigint), bukan
   digit polos: "0" dan digit raksasa lama terkirim menjadi
   422 yang mengunci daftar di keadaan galat (putaran 270). */
const digitsParam = canonicalIdParam;

/** Blok teks mentah dialog detail satu sumber (putaran 234):
 *  label metaLabel + pre sunken yang sama untuk Perintah dikirim
 *  dan Respons device, sebelumnya ditulis dua kali di dialog
 *  yang sama. Perintah satu baris panjang dibungkus pada batas
 *  kata, bukan digeser menyamping sampai terpotong di tepi dialog
 *  dan bukan diputus di tengah token (break-all membuat "vlan"
 *  terbaca "vl an"); token yang sendirian melebihi lebar tetap
 *  diputus break-words. Daerah gulir bisa difokus keyboard supaya
 *  teks panjang bisa digulir tanpa mouse; overscroll-x-contain
 *  setoken wilayah gulir lain (penahan hanya sumbu mendatar
 *  supaya gulir tegak tetap merambat ke halaman, keluhan
 *  pemilik 2026-12-09) dan font-mono-num
 *  setoken blok pre lain (putaran 169). */
function RawTextBlock({ label, text }: { label: string; text: string }) {
  return (
    <>
      <p className={`${metaLabel} mb-1.5`}>{label}</p>
      {/* role=region: pre tanpa peran adalah generik dan
          aria-label-nya tidak terekspos sebagian pembaca layar,
          padahal daerah gulir fokusabel ini harus bernama
          (putaran 331, disapu ke semua blok pre). */}
      <pre tabIndex={0} role="region" aria-label={label} className="mb-4 max-h-48 overflow-auto overscroll-x-contain rounded-md bg-sunken p-3.5 font-mono-num text-xs whitespace-pre-wrap break-words">{text}</pre>
    </>
  );
}

/** Judul dialog detail: `action` mentah backend dipetakan ke label Indonesia
 *  yang sama dengan judul modal asalnya, lewat modul bersama
 *  `lib/actionTitles.ts` (dipakai juga dialog status job OnuActionModals). */
function Detail({ log, oltLabel, onClose }: { log: LogRow; oltLabel: string | null; onClose: () => void }) {
  /* Daftar hanya membawa kepala raw 4.000 karakter (putaran 39): teks
     utuh diambil dari GET /api/logs/{id} saat dialog dibuka. Selama
     memuat, kepala daftar tampil dengan penanda potong yang jujur;
     gagal memuat tidak menyembunyikan kepala, hanya menyatakan teks
     utuh belum terbaca. */
  const full = useQuery({
    queryKey: ["log", log.id],
    queryFn: () => api<LogRow>(`/api/logs/${log.id}`),
    enabled: log.has_raw,
  });
  const shown = full.data ?? log;
  const headOnly = log.has_raw && !full.data;
  /* Teks raw spasi-saja (mis. respons perangkat hanya baris kosong)
     bukan isi: gerbang truthy lama menampilkannya sebagai blok
     "Command sent"/"Device response" kosong dan menekan pernyataan
     jujur tidak ada respons/kosong di bawahnya. Dinilai hasil trim
     seperti nilai kosong lain, kecuali teksnya masih terpotong
     (kepala daftar menunggu teks utuh, atau teks utuh melewati
     batas tampil server): di luar potongan masih mungkin ada isi,
     jadi keadaan belum diketahui dan bloknya tetap tampil bersama
     penanda potongnya (putaran 623). */
  const rawUnknown = (headOnly && log.raw_truncated) || !!full.data?.raw_truncated;
  const commandText = shown.raw_command && (shown.raw_command.trim() || rawUnknown) ? shown.raw_command : null;
  const outputText = shown.raw_output && (shown.raw_output.trim() || rawUnknown) ? shown.raw_output : null;
  return (
    <ModalShell title={actionTitle(log.action, log.success)} onClose={onClose} closeLabel="Close">
      {/* Kolom label seukuran isi + nilai 1fr (pola dl status sistem
          di Layout): grid-cols-2 lama memberi label pendek separuh
          lebar dialog sehingga nilai mulai di tengah dan celah
          besar menganga di antara keduanya (tangkapan putaran 102).
          dd dipaksa min-w-0 + break-words: nilai default grid
          (min-width auto) membuat serial/nama panjang meluber
          keluar dialog di 390px; serial tanpa spasi membungkus
          lewat break-words hanya bila melebihi kolomnya, yang kini
          lebih lebar daripada separuh dialog lama. */}
      {/* gap-y-3 setoken grid dl label/nilai lain (kartu
          Configured/Unconfigured, dl Graph Data): gap-y-2.5
          lama satu-satunya dl beritme baris 10px (putaran 176). */}
      <dl className="mb-4 grid grid-cols-[auto_1fr] gap-x-4 gap-y-3 text-sm [&>dd]:min-w-0 [&>dd]:break-words">
        <dt className="text-muted">Time</dt><dd className="font-mono-num">{fmtDateTimeSec(log.created_at)}</dd>
        <dt className="text-muted">User</dt><dd>{actorOf(log).mono ? <span className="font-mono-num">{actorOf(log).label}</span> : actorOf(log).label}</dd>
        <dt className="text-muted">OLT</dt><dd>{orDashSr(oltLabel, "no OLT target")}</dd>
        <dt className="text-muted">ONU</dt><dd className="break-words font-mono-num">{orDashSr(log.onu_serial, "no ONU target")}</dd>
        {/* Kategori setoken pill kolom Category tabel (putaran
            602): dialog lama melompat dari sasaran ke hasil tanpa
            menyebut kategori yang jadi dasar saringan daftar. */}
        <dt className="text-muted">Category</dt><dd><InfoTag>{categoryLabel(log.category)}</InfoTag></dd>
        <dt className="text-muted">Result</dt><dd><ResultPill success={log.success} /></dd>
        {/* Kode aksi mentah untuk penelusuran: judul dialog adalah
            label manusianya, kartu mobile dan subbaris tabel
            menampilkannya, tetapi dialog ini sebelumnya tidak
            memuatnya sama sekali (putaran 210). */}
        <dt className="text-muted">Action code</dt><dd className="font-mono-num">{actionCodeOf(log)}</dd>
      </dl>
      {commandText && <RawTextBlock label="Command sent" text={commandText} />}
      {outputText ? (
        <RawTextBlock label="Device response" text={outputText} />
      ) : commandText ? (
        <p className={`mb-4 ${mutedText}`}>No device response recorded for this command.</p>
      ) : log.has_raw && !headOnly ? (
        <p className={`mb-4 ${mutedText}`}>The command and device response are empty in this log.</p>
      ) : null}
      {headOnly && log.raw_truncated && full.isPending && (
        <p className={mutedText} role="status">The text above is truncated in the list, loading the full text…</p>
      )}
      {headOnly && log.raw_truncated && full.isError && (
        <p className={`${wrapCenterRow} ${errorText}`} role="alert">
          The full text failed to load, only the initial excerpt is shown.
          {/* Try Again yang berhasil melepas baris galat ini
              bersama tombol yang terfokus, jadi fokus jatuh ke
              body tepat saat teks penuh pulih di dialog yang
              masih terbuka; helper bersama memindahkannya ke
              kontrol aktif pertama dialog hanya bila fokus
              sungguh sudah di body (putaran 522). */}
          <Button size="sm" variant="quiet" aria-label={`Try Again to load the full text of log ${actionTitle(log.action, log.success)} ${fmtDateTimeSec(log.created_at)}`} onClick={(e) => void retryRestoringFocus(() => full.refetch(), e.currentTarget.closest('[role="dialog"]'))} busy={full.isFetching}>Try Again</Button>
        </p>
      )}
      {full.data?.raw_truncated && (
        <p className={mutedText} role="status">The full text exceeds the server display limit, shown up to the first 100,000 characters.</p>
      )}
      {!log.has_raw && <p className={mutedText}>No device command for this action.</p>}
    </ModalShell>
  );
}

type LogRowProps = {
  l: LogRow;
  /* Label OLT baris ini dari daftar OLT halaman (putaran 318):
     nama payload polos tidak membedakan OLT senama. */
  oltLabel: string | null;
  /* Dialog detail baris ini sedang terbuka (putaran 375): boolean
     per baris, bukan id bersama, supaya memo hanya me-render ulang
     baris yang keadaan expanded-nya berubah. */
  detailOpen: boolean;
  onOpen: (l: LogRow) => void;
};

/* Kartu mobile saja: apakah ada baris lain di halaman ini yang
   bersasaran OLT/ONU. Kolom desktop Target OLT/ONU selalu ada
   dengan strip no OLT/ONU target per baris kosong dan dialog
   detail menyatakannya, tetapi segmen kartu lama dilewatkan
   diam-diam sehingga log tanpa sasaran terbaca belum diketahui,
   bukan memang tidak bersasaran, di daftar campuran. Kosongnya
   dinyatakan hanya bila sasaran itu ada di baris lain halaman
   ini, supaya halaman yang semuanya tanpa sasaran (mis. deretan
   User login) tidak ikut menyatakan ketiadaan yang tidak
   membedakan apa pun (putaran 617, pola Parent Admin Users
   putaran 614). */
type LogCardProps = LogRowProps & {
  hasOltTarget: boolean;
  hasOnuTarget: boolean;
};

/** Nama aksesibel pembuka detail satu sumber untuk kartu mobile dan
 *  baris tabel: aksi yang sama berulang dalam menit yang sama (tiga
 *  "User login" 06:58 pada tangkapan putaran 329) membuat label
 *  judul+menit kembar persis, jadi detik, aktor, dan sasaran ikut
 *  disebut seperti segmen terlihat kartu mobile halaman ini. */
function logDetailLabel(l: LogRow, oltLabel: string | null): string {
  const target = l.onu_serial?.trim() ? `, ONU ${l.onu_serial.trim()}` : oltLabel ? `, OLT ${oltLabel}` : "";
  return `${actionTitle(l.action, l.success)}: log detail ${fmtDateTimeSec(l.created_at)}, ${l.success ? "succeeded" : "failed"}, by ${actorOf(l).label}${target}`;
}

/** Pill hasil satu sumber untuk kartu mobile, baris tabel, dan dialog
 *  detail: TonePill bersama, bukan salinan markup. */
function ResultPill({ success }: { success: boolean }) {
  return <TonePill tone={success ? "up" : "down"}>{success ? "Succeeded" : "Failed"}</TonePill>;
}

/** Baris tabel + kartu mobile Logs, di-memo: tiap ketikan di kotak cari
 *  me-render ulang halaman (input controlled terikat URL) — tanpa memo, 2×N
 *  elemen baris dihitung ulang tiap ketikan. Props stabil: `l` dari cache
 *  query, `onOpen` useCallback. Baris hanya me-render ulang bila datanya
 *  berubah atau dialog detail dibuka. */
const LogCardView = memo(function LogCardView({ l, oltLabel, detailOpen, onOpen, hasOltTarget, hasOnuTarget }: LogCardProps) {
  return (
    <MobileCard onClick={() => onOpen(l)}>
      {/* gap-3: jarak judul ke kapsul Hasil 12px, satu bahasa
          dengan kepala kartu Configured; gap-2 lama menempelkan
          kapsul 4px lebih rapat ke judul dua baris (putaran 136,
          disapu ke semua kepala kartu mobile rute fokus). */}
      {/* Kepala kartu MobileCardHead bersama (putaran 234): judul
          membungkus utuh, bukan terpotong, karena title tidak
          terjangkau sentuhan dan kode mentah sudah tampil di baris
          bawah; 15px semibold satu keluarga judul kartu mobile
          (putaran 108-110). */}
      {/* Judul adalah pembuka asli kartu (putaran 335), pola tombol
          judul baris tabel Logs di bawahnya; bantalan vertikal
          diimbangi margin negatif supaya tinggi kartu tidak berubah. */}
      {/* Dialog detail dibuka manual tanpa Dialog.Trigger Radix:
          pemicu judul menyatakan haspopup dialog dan expanded
          mengikuti barisnya sendiri, pola pemicu bulk Configured
          putaran 373 (putaran 375). */}
      <MobileCardHead title={(
        <button type="button" aria-label={logDetailLabel(l, oltLabel)}
                aria-haspopup="dialog" aria-expanded={detailOpen}
                onClick={(e) => { e.stopPropagation(); onOpen(l); }}
                className={`-my-3 block origin-left py-3 text-left ${hoverTransition} hover:text-brand-text hover:underline motion-reduce:transition-none active:scale-[0.99]`}>
          {actionTitle(l.action, l.success)}
        </button>
      )}>
        <ResultPill success={l.success} />
      </MobileCardHead>
      <p className={`${cardMetaFirst} break-words`}>
        <MetaSegments segments={[
          actorOf(l).mono ? <span className={monoNowrap}>{actorOf(l).label}</span> : actorOf(l).label,
          ...(hasOltTarget ? [oltLabel ?? "no OLT target"] : []),
          ...(hasOnuTarget ? [l.onu_serial?.trim() ? <span className={monoNowrap}>{l.onu_serial.trim()}</span> : "no ONU target"] : []),
          /* Kategori terlihat di kartu seperti kolom Category
             tabel desktop (putaran 602), sebelum kode aksi mentah
             yang jadi rincian teknisnya. */
          categoryLabel(l.category),
          <span className={monoNowrap}>{actionCodeOf(l)}</span>,
        ]} />
      </p>
      <p className={`${cardMetaNext} font-mono-num`}>
        <MetaSegments segments={[
          <span className="whitespace-nowrap">{fmtDateTime(l.created_at)}</span>,
          <span className="whitespace-nowrap">{fmtAgo(l.created_at)}</span>,
        ]} />
      </p>
    </MobileCard>
  );
});

const LogRowView = memo(function LogRowView({ l, oltLabel, detailOpen, onOpen }: LogRowProps) {
  return (
    <tr
      /* content-visibility: baris di luar viewport dilewati rendernya.
       * Estimasi 65px = pitch baris aslinya (isi dua baris 38px:
       * PairedTime 20+2+16 dan judul+kode aksi 20+2+16 sesudah
       * subbarisnya mt-0.5 putaran 178, + bantalan sel 26px +
       * garis bawah 1px, sama dengan pitch skeleton tabel ini;
       * pitch 63px lama terukur putaran 156 sebelum celah mikro
       * itu); estimasi 56px lama membuat thumb scrollbar melompat
       * 7px per baris saat baris pertama tampil. `auto` mengingat
       * tinggi asli setelah pertama tampil (putaran 152). */
      style={{ contentVisibility: "auto", containIntrinsicSize: "auto 65px" }}
      className="cursor-pointer"
      data-kb-row
      onClick={() => onOpen(l)}
    >
      {/* Waktu berpasangan (dokumen §5.3, Tahap 3): tanggal-jam absolut mono
          di atas, relatif ("5 mnt lalu") mono muted di bawah — sama seperti
          kartu mobile halaman ini. */}
      <td className="text-right">
        <PairedTime iso={l.created_at} />
      </td>
      {/* Username adalah ID masuk (kode, mono seperti kartu
          Pengguna putaran 88); "sistem" adalah kata peran aktor,
          tetap sans. break-words: ID panjang membungkus hanya
          bila melebihi sel, bukan patah di sembarang titik. */}
      <td className={actorOf(l).mono ? monoBreak : "break-words"}>{actorOf(l).label}</td>
      {/* Nama OLT membungkus penuh seperti kolom OLT Configured
          dan kapsul Unconfigured: truncate + title menyembunyikan
          nama panjang dari pengguna keyboard dan sentuh pada
          lebar tablet yang masih memakai tabel (putaran 134). */}
      <td className="hidden xl:table-cell">
        <span className={blockBreak}>
          {orDashSr(oltLabel, "no OLT target")}
        </span>
      </td>
      {/* break-words seperti kolom Pengguna: serial panjang tanpa
          spasi tidak boleh meluber keluar sel pada layout tetap. */}
      <td className={monoBreak}>{orDashSr(l.onu_serial, "no ONU target")}</td>
      <td className="text-center">
        <InfoTag>{categoryLabel(l.category)}</InfoTag>
      </td>
      <td>
        {/* Keterangan bahasa operator di atas, kode aksi mentah kecil di
            bawahnya untuk penelusuran, bukan kode mentah sebagai judul. */}
        {/* Judul aksi adalah informasi utama baris: membungkus utuh,
            tidak memaksa hover untuk dibaca (putaran 20; kartu mobile
            halaman ini sudah membungkus dengan alasan yang sama).
            Kode aksi mentah ikut membungkus (putaran 210): truncate
            + title lama menyembunyikan kode utuhnya dari sentuh dan
            keyboard pada lebar tablet, dan dialog detail tidak
            menampilkannya, jadi kode panjang tidak punya jalan
            pulih; kartu mobile halaman ini sudah menampilkannya
            utuh sebagai segmen. */}
        {/* Judul aksi adalah pembuka detail yang fokusabel (putaran 74):
            baris ini satu-satunya tabel fokus tanpa elemen fokusabel di
            dalamnya, jadi detail hanya terjangkau klik mouse dan shortcut
            j/k global. Tombol bernama log-nya, target diperluas -my/py
            seperti tautan nama tabel lain (44px mobile, 40px desktop)
            tanpa mengubah tinggi baris; data-kb-open membuat Enter
            shortcut baris mengklik tombol ini. */}
        <button type="button" data-kb-open onClick={() => onOpen(l)}
                aria-label={logDetailLabel(l, oltLabel)}
                aria-haspopup="dialog" aria-expanded={detailOpen}
                className={`-my-3 block origin-left py-3 text-left ${strongBreak} text-ink ${hoverTransition} hover:text-brand-text hover:underline motion-reduce:transition-none active:scale-[0.99] lg:-my-2.5 lg:py-2.5`}>
          {actionTitle(l.action, l.success)}
        </button>
        <span className={`${cellSub} ${monoBreak}`}>{actionCodeOf(l)}</span>
      </td>
      <td className="text-center">
        <ResultPill success={l.success} />
      </td>
    </tr>
  );
});

export function Logs() {
  const [params, setParams] = useSearchParams();
  const [detail, setDetail] = useState<LogRow | null>(null);
  /* Batas backend Logs: q maksimal 200 karakter, page maksimal
     10000. Di atasnya backend menjawab 422 dan penjepit
     halaman-ke-terakhir tidak pernah jalan karena datanya tidak
     pernah tiba (putaran 268). q berkarakter kontrol ditolak
     clean_search_term backend, jadi q utuh dibuang; batas 200
     per code point (putaran 272, pola Configured). */
  const rawQ = params.get("q") ?? "";
  const q = [...rawQ].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 200).join("");
  /* useDeferredValue: tiap ketikan di kotak cari langsung patch URL (tanpa
   * debounce seperti Configured), jadi tiap ketikan memicu refetch + render
   * ulang daftar. Input tetap terikat `q` (urgent — ketikan tidak boleh
   * tertunda), tapi query memakai `deferredQ`: React menunda refetch +
   * render daftar sampai idle, sehingga mengetik tetap responsif saat daftar
   * ribuan baris. Perilaku akhir sama — hanya urutan prioritas render yang
   * berubah. */
  const deferredQ = useDeferredValue(q);
  const openDetail = useCallback((l: LogRow) => setDetail(l), []);
  const oltId = digitsParam(params.get("olt_id"));
  const rawCategory = params.get("category") ?? "";
  const category = CATEGORIES.some((c) => c.value === rawCategory) ? rawCategory : "";
  const rawResult = params.get("result") ?? "";
  /* Nilai result di alamat Inggris seperti labelnya (Succeeded/Failed);
     nilai lama sukses/gagal tetap diterima dan ditulis ulang ke nilai
     baru oleh normalisasi alamat di bawah, pola tab Graph Data
     putaran 259 (putaran 260). */
  const result = rawResult === "succeeded" || rawResult === "sukses" ? "succeeded"
    : rawResult === "failed" || rawResult === "gagal" ? "failed" : "";
  // Filter yang sudah didukung backend tapi belum diekspos UI: user_id, since,
  // until, size. Param URL lama (tanpa keempatnya) tetap jalan: nilainya kosong
  // dan tidak dikirim. Tanggal di URL memakai format YYYY-MM-DD dan batas
  // harinya Asia/Jakarta seperti seluruh tampilan waktu.
  const userId = digitsParam(params.get("user_id"));
  const since = validDateParam(params.get("since"));
  const until = validDateParam(params.get("until"));
  const rawSize = Number(params.get("size") ?? DEFAULT_PAGE_SIZE);
  const size = PAGE_SIZES.includes(rawSize) ? rawSize : DEFAULT_PAGE_SIZE;
  // Validasi page di frontend: ?page=abc dulu jadi NaN dan dikirim ke backend
  // (422), ?page=0/-1 juga tidak masuk akal. NaN/negatif/nol -> 1.
  const rawPage = Number(params.get("page") ?? 1);
  const page = Number.isFinite(rawPage) && rawPage >= 1 ? Math.min(10000, Math.floor(rawPage)) : 1;
  /* Sub-halaman kartu mobile ikut alamat {cpage}
     (putaran 286): halaman server bertahan di URL tetapi
     potongan kartu 12 reset ke 1 sesudah refresh/kembali.
     Filter dan halaman server berubah meresetnya ke 1
     lewat patch. */
  const rawCpage = Number(params.get("cpage"));
  const cardPage = Number.isFinite(rawCpage) && rawCpage >= 1 ? Math.min(10000, Math.floor(rawCpage)) : 1;

  function patch(next: Record<string, string | number | undefined>) {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(next)) v === undefined || v === "" ? p.delete(k) : p.set(k, String(v));
    /* Patch halaman kartu saja tidak mereset halaman
       server: potongan kartu hidup di dalam halaman
       server yang sedang dibuka (putaran 286). */
    if (!("page" in next) && !("cpage" in next)) p.delete("page");
    /* Halaman kartu hanya bertahan bila patch ini memang
       menulisnya (putaran 286). */
    if (!("cpage" in next)) p.delete("cpage");
    setParams(p, { replace: true });
  }

  /* Parameter tak sah dari tautan dalam dibuang dari alamat, bukan
     hanya disanitasi diam-diam: sanitasi saja menyisakan alamat
     yang mengaku tersaring (category=xyz, size=7, page=abc)
     padahal daftar tampil tanpa filter itu, dan alamat yang
     dibagikan ulang menyesatkan penerima berikutnya (putaran 132).
     Nilai sah yang tersanitasi sama persis tidak disentuh. */
  /* Alamat dibangun ulang dari whitelist kunci yang halaman ini
     kenal dengan nilai tersanitasi satu kemunculan: kunci asing
     dan duplikat ikut dibuang supaya alamat tidak mengaku
     saringan yang tidak diterapkan halaman (putaran 276, pola
     Configured putaran 272 dan Graph Data putaran 275).
     size/page hanya ditulis bila memang ada di alamat supaya
     alamat polos tetap polos. */
  useEffect(() => {
    const clean = new URLSearchParams();
    if (q !== "") clean.set("q", q);
    if (oltId !== "") clean.set("olt_id", oltId);
    if (category !== "") clean.set("category", category);
    if (result !== "") clean.set("result", result);
    if (userId !== "") clean.set("user_id", userId);
    if (since !== "") clean.set("since", since);
    if (until !== "") clean.set("until", until);
    if (params.get("size") !== null) clean.set("size", String(size));
    if (params.get("page") !== null) clean.set("page", String(page));
    if (params.get("cpage") !== null) clean.set("cpage", String(cardPage));
    if (clean.toString() !== params.toString()) setParams(clean, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);

  /* Daftar pilihan filter menyegar semenit (putaran 298):
     nama OLT/pengguna yang berubah lama tetap mengaku nama
     beku di pemilihnya. */
  const olts = useQuery({ queryKey: ["olts"], queryFn: () => apiList<Olt>("/api/olts"), staleTime: 300_000, refetchInterval: 60_000 });
  /* Label OLT baris log dari daftar yang sama dengan pemilihnya
     (putaran 318): nama senama berhost, id di luar baris termuat
     jatuh ke nama payload. */
  /* Nama OLT spasi-saja bukan sasaran OLT (putaran 628), dan
     label berhost dari nama kosong tidak membuka segmen dengan
     pemisah yatim: hostnya saja yang tampil. Nama kosong
     padahal olt_id dikenal tetap sasaran: labelnya jatuh ke
     host atau "OLT #id" lewat oltLabelById (putaran 644, pola
     fallback #id putaran 632), bukan dinyatakan no OLT target
     seolah lognya memang tidak bersasaran. */
  const oltLabelOf = (l: LogRow) => {
    if (l.olt_id == null && !l.olt_name?.trim()) return null;
    const label = oltLabelById(olts.data?.items ?? [], l.olt_id, l.olt_name?.trim() ?? "", !!olts.data?.truncated);
    return label.replace(/^\s*·\s*/, "").trim() || null;
  };
  /* Daftar pengguna hanya untuk manager (GET /api/users
     manager-only): peran User lama selalu menerima 403 dan nota
     Try Again yang tidak akan pernah berhasil di halaman yang sah
     untuknya (putaran 282). Filter per-pengguna disembunyikan
     untuk User; user_id dari alamat tetap menyaring lewat query
     Logs yang menerima parameter itu untuk semua peran. */
  const { me } = useAuth();
  const isManager = isManagerRole(me?.role);
  const users = useQuery({ queryKey: ["users"], queryFn: () => apiList<User>("/api/users"), staleTime: 300_000, refetchInterval: 60_000, enabled: isManager });
  /* Rentang terbalik pasti ditolak backend 422: query-nya
     ditahan dan keadaan kosong khusus rentang terbalik yang
     tampil, bukan ErrorState Try Again yang tidak akan pernah
     berhasil (putaran 272). */
  const dateReversed = since !== "" && until !== "" && since > until;
  const logs = useQuery({
    enabled: !dateReversed,
    queryKey: ["logs", deferredQ, oltId, category, result, page, userId, since, until, size],
    queryFn: () => api<LogPage>(`/api/logs${qs({
      q: deferredQ, olt_id: oltId, category, page, size,
      success: result === "succeeded" ? "true" : result === "failed" ? "false" : "",
      user_id: userId,
      // Batas hari Asia/Jakarta: Jakarta tetap UTC+7 tanpa DST, jadi
      // offset +07:00 pada tanggal terpilih adalah tengah malam Jakarta
      // di browser mana pun, bukan tengah malam zone browser.
      since: since ? `${since}T00:00:00+07:00` : "",
      until: until ? `${until}T23:59:59.999+07:00` : "",
    })}`),
    placeholderData: keepPreviousData,
    /* Daftar menyegar semenit di halaman pertama selagi
       dialog detail tertutup (putaran 300): halaman dalam
       tidak digeser penyegaran, dan pemantauan hasil job
       tidak membeku tanpa penanda basi. */
    refetchInterval: page === 1 && detail === null ? 60_000 : false,
  });

  /* Try Again TableCard (keadaan galat dan banner basi) yang
     berhasil melepas tombol terfokus dari DOM bersama permukaan
     galatnya sehingga fokus jatuh ke body tepat saat daftar
     pulih (terbukti live desktop dan mobile putaran 502 dengan
     respons daftar digagalkan lalu dipulihkan di browser uji,
     tidak mengubah data server: activeElement BODY di
     keduanya). Fokus pindah ke isian cari, kontrol pertama
     halaman yang sama dengan tujuan Reset filters, ditunda
     satu frame; Try Again yang gagal lagi tetap dipulihkan
     Button ke tombolnya sendiri (pola Detail OLT putaran 501). */
  const retryLogs = async () => {
    const r = await logs.refetch();
    if (!r.isError) requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };

  const total = dateReversed ? 0 : logs.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / size));
  /* Sasaran yang ada di halaman ini, untuk segmen kartu mobile
     (putaran 617): dinilai dari baris termuat yang sama dengan
     yang dirender kartu dan tabel. */
  const hasOltTarget = (logs.data?.items ?? []).some((l) => l.olt_id != null || l.olt_name?.trim());
  const hasOnuTarget = (logs.data?.items ?? []).some((l) => l.onu_serial?.trim());
  // Bila page di URL melebihi total (mis. total menyusut setelah URL disimpan),
  // kembalikan ke halaman terakhir, bukan menampilkan footer "451–20 dari 20"
  // dengan tabel kosong.
  useEffect(() => {
    if (logs.data && page > pages) patch({ page: pages });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [logs.data, page, pages]);

  // Filter aktif (tanpa per halaman): dipakai hitungan MobileFilterHead dan
  // penentu tombol "Reset filter" di empty state. Reset lewat setParams
  // kosong juga mengembalikan page ke 1.
  /* q hanya-spasi bukan filter aktif: backend memperlakukannya
     tanpa saringan (putaran 272). Bagian q dinilai dari
     deferredQ yang dijawab query, bukan q seketika: selagi
     React menunda nilai baru, daftar masih menjawab istilah
     lama dan vonis kosongnya tidak boleh mengaku log memang
     belum ada (putaran 308, pola F307-1). */
  const hasFilter = deferredQ.trim() !== "" || oltId !== "" || category !== "" || result !== "" || userId !== "" || since !== "" || until !== "";
  /* Rentang tanggal terbalik (Dari sesudah Sampai) selalu menghasilkan 0 log
   * dari backend; tanpa keterangan, keadaan kosongnya terbaca seperti log
   * memang tidak ada. Peringatkan seketika dan tawarkan tukar tanggal. */
  /* Rentang terbalik terhubung ke kedua isian tanggalnya
     (aria-invalid + aria-describedby ke banner peringatan),
     pola galat tanggal Graph Data: banner role=status saja
     mengumumkan keadaannya, tetapi isian yang difokuskan
     pembaca layar tidak menyebut dirinya tidak sah. Batas
     max hari ini (Asia/Jakarta) setoken isian tanggal Graph
     Data: log masa depan tidak pernah ada. Satu id untuk
     salinan desktop dan mobile secondaryControls karena
     bannernya sendiri hanya dirender sekali. */
  const dateWarnId = useId();
  const today = jakartaDayKey(Date.now()) ?? undefined;
  /* Hitungan kepala lipat mobile adalah jumlah filter aktif
     (kontrak MobileFilterHead), bukan hanya isi panelnya:
     Category dan Result yang selalu terlihat di toolbar ikut
     dihitung, kalau tidak kepala mengaku "0 active" selagi
     Result=Failed menyaring daftar dan Reset filters tampil
     (tangkapan putaran 482). Pencarian tidak dihitung, pola
     Configured: isian cari bukan chip filter. */
  const activeFilterCount = [category, result, oltId, userId, since, until].filter((v) => v !== "").length;
  /* Reset melepas tombolnya sendiri dari DOM: fokus kembali ke
     isian cari, bukan jatuh ke body. */
  const clearFilters = () => {
    setParams(new URLSearchParams(), { replace: true });
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };

  /* Toolbar di luar kartu (arah prototipe): pencarian berikon dan filter
   * kategori selalu terlihat; filter lanjutan (OLT, user, tanggal, jumlah
   * per halaman) sebaris di desktop dan terlipat di MobileFilterHead pada
   * mobile. Keduanya terikat state URL yang sama. Fungsi render biasa
   * (bukan komponen) supaya input cari tidak kehilangan fokus saat mengetik.
   * Filter hasil Sukses/Gagal memakai parameter success GET /api/logs
   * (ditambah 2026-12-02). */
  const primaryControls = () => (
    <>
      {/* Lebar cari dilebarkan (putaran 138): min-w-52 bawaan
          menyusutkan isian ini sampai placeholdernya terpotong
          "Cari aksi, pengguna, n" saat tujuh kontrol berebut satu
          baris desktop. Baris utama kini hanya memuat cari,
          Kategori, dan Hasil, jadi cari boleh tumbuh sampai
          max-w-xl dan placeholdernya tampil utuh. */}
      {/* Placeholder pendek supaya utuh di lebar mobile 390px,
          pola placeholder cari Configured putaran 254: bentuk
          "serial numbers" lama terpotong di tepi kanan isian;
          cakupan utuhnya tetap disebut aria-label. */}
      <SearchField value={q} onChange={(v) => patch({ q: v })} maxLength={200}
                   placeholder="Search actions, users, serials…" ariaLabel="Search actions, users, serials…: Search actions, entity IDs, users, or ONU serial numbers"
                   wrapperClassName="relative min-w-64 flex-1 max-md:basis-full sm:max-w-xl" />
      {/* Label terlihat di atas isian seperti isian tanggal di
          toolbar yang sama: select ber-aria-label saja tampil
          anonim sesudah dipilih (nilai tanpa nama kontrolnya),
          empat select identik tidak bisa dibedakan sekilas
          (putaran 124). Toolbar items-end menjaga isian tetap
          sejajar tepi bawahnya. */}
      {/* max-md:flex-1: pasangan select utama berbagi baris mobile
          sama lebar seperti select tunggal halaman lain yang
          selebar baris; lebar shrink-to-fit lama membuat Kategori
          dan Hasil tidak sama lebar mengikuti teks opsinya dan
          tepi kanannya bergerigi mengikuti lebar layar
          (putaran 146). max-md:min-w-0 ikut dipasang: tanpa itu
          min-width auto item flex menahan label Kategori pada
          lebar isi minimumnya sehingga pasangan ini terukur
          171px vs 167px di 390px, bukan sama lebar (putaran 450).
          min-w-0 saja membuat kedua label bisa menyusut tanpa
          batas sehingga tidak pernah membungkus ke baris kedua:
          cari min-w-64 menahan baris pertama dan pasangan ini
          terperas 48px hanya chevron, labelnya menempel
          (tangkapan sesudah deploy putaran 452). Cari kini
          max-md:basis-full pola Configured, pasangan select
          turun ke baris kedua sama lebar selebar baris. */}
      <label className={`${filterLabel} max-md:min-w-0 max-md:flex-1`}>
        Category
        <select value={category} onChange={(e) => patch({ category: e.target.value })}
                aria-label="Category" className={filterInput}>
          {CATEGORIES.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
        </select>
      </label>
      <label className={`${filterLabel} max-md:min-w-0 max-md:flex-1`}>
        Result
        <select value={result} onChange={(e) => patch({ result: e.target.value })}
                aria-label="Result" className={filterInput}>
          <option value="">All results</option>
          <option value="succeeded">Succeeded</option>
          <option value="failed">Failed</option>
        </select>
      </label>
    </>
  );
  /* Sufiks id nota per cabang (putaran 204): kontrol sekunder
     dirender dua kali (desktop dan panel mobile), id nota yang
     sama akan ganda di DOM dan aria-describedby select menunjuk
     nota cabang lain. */
  const secondaryControls = (idSuffix: string) => (
    <>
      {/* Lebar kolom dikunci sm:w-56 (pola kolom select Speed
          Profile putaran 136): lebar shrink-to-fit lama melebar
          mengikuti nota FilterStateNote di bawah select selagi
          daftar dimuat atau gagal, menggeser isian tanggal di
          sebelahnya. Di mobile kolom selebar baris panelnya.
          Rentang md (768-1023px) keempat kontrol sekunder
          berbagi baris sama lebar (putaran 557): lebar tetap
          224+224+176+176 plus celah 36px butuh 836px, sehingga
          pada 768-899px isian Until yatim di baris ketiga
          sendirian dan kartu pertama mulai 80px lebih rendah
          (y395 berbanding y315 di 900px); flex-1 md memberi
          tiap kontrol 167px di 768px dan 200px di 900px,
          isian tanggal selebar kolomnya, dan lg ke atas
          kembali 224/176px tetap seperti desktop. */}
      {/* Tanpa gap pembungkus: FilterStateNote membawa mt-1.5
          sendiri, jadi gap-1 pembungkus lama menumpuknya menjadi
          10px di bawah select, satu-satunya nota bilah alat yang
          lebih jauh dari kontrolnya daripada nota Field dan
          pemilih OLT Speed Profile (6px, putaran 224). Celah
          label ke select tetap gap-1 di labelnya. */}
      <span className="inline-flex w-full flex-col sm:w-56 md:min-w-0 md:flex-1 lg:w-56 lg:flex-none">
        <label className={filterLabel}>
          OLT
          <select value={oltId} onChange={(e) => patch({ olt_id: e.target.value })}
                  aria-label="OLT" aria-describedby={olts.isPending || olts.isError || olts.data?.truncated ? `logs-olt-note-${idSuffix}` : undefined} className={filterInput}>
            <option value="">All OLTs</option>
            {/* Nilai filter dari alamat yang belum ada di daftar
                (daftar dimuat atau gagal) tetap tampil sebagai
                opsi cadangan: tanpa ini select mengaku "Semua
                OLT" padahal daftar sedang tersaring (putaran 128,
                pola opsi fallback drawer Speed Profile). */}
            {oltId !== "" && !(olts.data?.items ?? []).some((o) => String(o.id) === oltId) && (
              <option value={oltId}>{olts.isPending ? `Loading OLT (id ${oltId})` : `Saved OLT (id ${oltId})`}</option>
            )}
            {/* Nama OLT boleh duplikat: host membedakan opsi
                bernama sama (putaran 272). */}
            {(olts.data?.items ?? []).map((o) => (
              <option key={o.id} value={o.id}>{oltOptionLabel(olts.data?.items ?? [], o, !!olts.data?.truncated)}</option>
            ))}
          </select>
        </label>
        <FilterStateNote id={`logs-olt-note-${idSuffix}`} loading={olts.isPending} error={olts.error?.message ?? null} onRetry={() => olts.refetch()} retryBusy={olts.isFetching} label="OLT" truncated={listTruncation(olts.data)} />
      </span>
      {isManager && (
      <span className="inline-flex w-full flex-col sm:w-56 md:min-w-0 md:flex-1 lg:w-56 lg:flex-none">
        <label className={filterLabel}>
          User
          <select value={userId} onChange={(e) => patch({ user_id: e.target.value })}
                  aria-label="User" aria-describedby={users.isPending || users.isError || users.data?.truncated ? `logs-user-note-${idSuffix}` : undefined} className={filterInput}>
            <option value="">All users</option>
            {userId !== "" && !(users.data?.items ?? []).some((u) => String(u.id) === userId) && (
              <option value={userId}>{users.isPending ? `Loading user (id ${userId})` : `Saved user (id ${userId})`}</option>
            )}
            {(users.data?.items ?? []).map((u) => <option key={u.id} value={u.id}>{usernameOf(u)}</option>)}
          </select>
        </label>
        <FilterStateNote id={`logs-user-note-${idSuffix}`} loading={users.isPending} error={users.error?.message ?? null} onRetry={() => users.refetch()} retryBusy={users.isFetching} label="User" truncated={listTruncation(users.data)} />
      </span>
      )}
      {/* Label tanggal di atas isian di semua lebar (patokan label di
          atas isian): label sebaris desktop lama terbaca sebagai teks
          lepas yang terjepit di antara select, dan toolbar diratakan
          ke tepi bawah supaya isian tanggal sejajar select di
          sebelahnya. Di mobile kedua isian berbagi baris sama lebar. */}
      <label className={`${filterLabel} min-w-36 flex-1 sm:flex-none md:min-w-0 md:flex-1 lg:flex-none`}>
        From
        {/* Tanggal mono setoken isian tanggal Graph Data:
            nilai tanggal adalah angka teknis seperti
            PairedTime di tabel halaman ini (putaran 154). */}
        {/* Batas silang Dari/Sampai pola Graph Data putaran 336:
            pemilih bawaan mengaburkan tanggal yang pasti membuat
            rentang terbalik; rentang terbalik dari alamat tetap
            ditangani banner Swap dates di bawah. */}
        <input type="date" lang="en-GB" value={since} max={until || today} onChange={(e) => patch({ since: e.target.value })}
               aria-label="From date" aria-invalid={dateReversed || undefined}
               aria-describedby={dateReversed ? dateWarnId : undefined}
               className={`${filterInput} w-full font-mono-num sm:w-44 md:w-full lg:w-44`} />
      </label>
      <label className={`${filterLabel} min-w-36 flex-1 sm:flex-none md:min-w-0 md:flex-1 lg:flex-none`}>
        Until
        <input type="date" lang="en-GB" value={until} min={since || undefined} max={today} onChange={(e) => patch({ until: e.target.value })}
               aria-label="Until date" aria-invalid={dateReversed || undefined}
               aria-describedby={dateReversed ? dateWarnId : undefined}
               className={`${filterInput} w-full font-mono-num sm:w-44 md:w-full lg:w-44`} />
      </label>
    </>
  );

  return (
    <>
      <PageTitle title="Logs" icon={<ClockCounterClockwise size={16} />}>
        {/* Hitungan judul satu bentuk dengan Configured: kapsul netral
            mono, bukan teks polos yang di mobile terbaca baris yatim.
            Selagi filter baru dimuat (placeholder) total lama adalah
            total filter sebelumnya, jadi kapsulnya skeleton memuat
            seperti baris tabel yang teredup (putaran 134). */}
        <CountPill count={dateReversed ? 0 : logs.isPlaceholderData ? null : logs.data ? total : null} pending={!dateReversed && (logs.isPending || logs.isPlaceholderData)} unit="logs" />
      </PageTitle>

      {/* Desktop dua baris (putaran 138): tujuh kontrol sebaris
          memaksa isian cari menyusut sampai placeholdernya
          terpotong dan barisnya terasa sesak di lebar lembar
          1440px. Baris pertama cari + Kategori + Hasil + Reset,
          baris kedua OLT + Pengguna + rentang tanggal; keduanya
          items-end seperti bilah alat daftar lain. Celah antar
          baris kontrol 16px (gap-4/gap-y-4, putaran 192): 12px
          lama menempelkan label baris kedua ke isian baris
          pertama sehingga labelnya terbaca milik isian di
          atasnya; 16px setoken ritme judul ke isi kartu membuat
          tiap label jelas milik isiannya sendiri. Mobile tidak
          berubah: baris pertama tetap terlihat dan filter
          lanjutan terlipat di MobileFilterHead di bawah. */}
      <div className="mb-5 flex flex-col gap-4">
        <div className={`${wrapRow} items-end`}>
          {primaryControls()}
          {/* Reset toolbar saat filter aktif dan hasil tidak kosong,
              pola Configured dan Unconfigured (putaran 122): tanpa
              ini filter Logs hanya bisa dilepas satu-satu dari tiap
              kontrolnya, dan Reset di keadaan kosong tidak terjangkau
              selagi hasil masih ada. Saat hasil kosong reset yang
              sama tampil di empty state, tidak dobel. Selagi muat
              awal atau placeholder kosong berjalan Reset ikut tampil
              (putaran 574): di mobile tombol ini menempati baris
              sendiri setinggi 44px plus celah 16px, jadi kemunculannya
              sesudah data tiba menggeser kepala Filter dan kartu
              pertama turun 60px (skeleton y351, kartu asli y411 pada
              category=service 390px); desktop sebaris tidak bergeser.
              Rentang tanggal terbalik dikecualikan: querynya ditahan
              (isPending abadi) dan banner Swap dates sudah memegang
              aksinya, Reset toolbar di sana menduplikasi jalan keluar. */}
          {hasFilter && (total > 0 || logs.isError || (!dateReversed && (logs.isPending || logs.isPlaceholderData))) && (
            /* Mobile Reset turun ke baris sendiri selebar baris
               (putaran 465): sebaris dengan pasangan select
               flex-1 min-w-0, tombol ini memeras keduanya dari
               169px menjadi 112px di 390px sehingga label
               terpilih terpotong ("Service a", "All result"
               pada tangkapan category=service). Basis penuh
               membuat pasangan select tetap sama lebar selebar
               baris dan Reset rata kiri di bawahnya; desktop
               tidak berubah. */
            <Button variant="quiet" className="max-md:basis-full max-md:justify-start max-md:px-0" onClick={clearFilters}>Reset filters</Button>
          )}
        </div>
        <div className={`hidden ${wrapRow} items-end md:flex`}>
          {secondaryControls("desktop")}
        </div>
      </div>
      {/* Mobile (<768px): filter lanjutan terlipat di kepala "Filter · N aktif". */}
      <MobileFilterHead activeCount={activeFilterCount} className="mb-5">
        {secondaryControls("mobile")}
      </MobileFilterHead>

      {dateReversed && (
        <NoticeBanner tone="warn" role="status" id={dateWarnId} flex className="mb-6">
          The From date is later than the Until date, so no logs are shown.
          {/* Peringatan ini lepas sesudah tanggal ditukar, membawa
              tombolnya: fokus kembali ke isian Dari yang terlihat. */}
          <Button variant="secondary" size="sm" onClick={() => { patch({ since: until, until: since }); requestAnimationFrame(() => focusFirstVisible('input[aria-label="From date"]')); }}>
            Swap dates
          </Button>
        </NoticeBanner>
      )}

      {/* Filter id di luar scope/tak dikenal dijawab backend
          404: banner ini menyebut sebabnya dan menawarkan
          Reset, bukan lingkaran Try Again tanpa jalan keluar.
          Id tidak dibuang dari alamat: OLT ter-soft-delete dan
          user historis berlog tetap sah difilter (putaran 272).
          Banner hanya untuk 404: galat lain (500, jaringan) tidak
          boleh mengklaim filternya yang tidak ditemukan
          (putaran 274). */}


      {/* Kartu mobile terpaginasi 12 di dalam halaman server (50
          kartu sekaligus setinggi 7.154px pada probe putaran 68);
          tabel desktop tetap satu halaman server penuh. Kunci
          dari parameter URL mengembalikan halaman kartu ke 1
          setiap halaman/filter server berubah. */}
      <TableCard
        caption="Activity log list"
        resetKey={`${page}-${size}-${deferredQ}-${oltId}-${category}-${result}-${userId}-${since}-${until}`}
        cardPageSize={12}
        cardPage={cardPage}
        onCardPageChange={(cp) => patch({ cpage: cp > 1 ? cp : undefined })}
        tallRows
        /* Pitch baris 65px sesudah subbaris PairedTime dan kode
           aksi mt-0.5 (putaran 178): bar tall bawaan 59px
           (pitch 63px) mengecilkan skeleton 2px per baris. */
        skeletonRowClass="h-[61px]"
        /* Kartu mobile terukur 115px (putaran 156): bantalan 42 +
           judul 22 + meta identitas 27 + meta waktu 24. */
        cardSkeletonHeight={115}
        query={dateReversed
          ? { ...logs, data: [], isPending: false, isPlaceholderData: false, isError: false, error: null, refetch: retryLogs }
          : { ...logs, data: logs.data?.items, refetch: retryLogs }}
        loadingText="Loading logs…"
        /* Satu permukaan galat untuk filter 404 (putaran 300):
           banner terpisah lama bertumpuk di atas ErrorState
           TableCard yang menawarkan Try Again sia-sia. */
        errorRetry={!(logs.error instanceof ApiError && logs.error.status === 404 && (oltId !== "" || userId !== ""))}
        errorAction={logs.error instanceof ApiError && logs.error.status === 404 && (oltId !== "" || userId !== "")
          ? <Button variant="fiber" onClick={clearFilters}>Reset filters</Button> : undefined}
        /* Rentang terbalik sudah dinyatakan banner di atasnya
           beserta tombol Swap dates: teks kosong tidak
           mengulang sebab dan perintah yang sama (putaran 595,
           pola teks kosong Unconfigured). */
        empty={dateReversed ? "No logs shown."
          : hasFilter ? "No logs match these filters." : "No logs yet."}
        /* Ikon kosong tersaring kaca pembesar seperti daftar
           fokus lain; rentang tanggal terbalik tetap ikon jam
           karena masalahnya waktu, bukan hasil pencarian
           (putaran 146). */
        emptyIcon={hasFilter && !dateReversed ? <MagnifyingGlass size={22} aria-hidden /> : <ClockCounterClockwise size={22} aria-hidden />}
        /* Aksi tunggal keadaan kosong memakai tombol isi fiber,
           satu bahasa dengan Configured dan Unconfigured.
           Rentang terbalik tanpa aksi kosong: banner di atasnya
           sudah menawarkan Swap dates yang mempertahankan filter
           lain, dan Reset fiber di sini menjadi aksi paling
           menonjol padahal membuang semua filter, bertentangan
           dengan teks kosongnya yang menyuruh menukar tanggal
           (putaran 437, tangkapan desktop dan mobile). */
        emptyAction={hasFilter && !dateReversed ? (
          <Button variant="fiber" onClick={clearFilters}>Reset filters</Button>
        ) : undefined}
        /* Waktu 19% di lg, 17% di xl, 15% di 2xl (putaran 302,
           cek visual lg sisa putaran 300): di 1024px tabelnya
           ±944px dan kolom Target OLT tersembunyi, jadi 16%
           lama ternormalisasi ±170px, isi ±142px sesudah
           bantalan sel 28px, di bawah tanggal mono Inggris
           18 karakter ±152px sehingga PairedTime patah
           sesudah koma menjadi tiga baris (tanggal, jam,
           relatif). 19% memberi isi ±174px, tanggal utuh
           sebaris. Jumlah kolom tampil tetap 89% di lg dan
           100% mulai xl.
           Di xl tabel ±1200px, 17% memberi isi ±176px; di
           2xl tabel ±1360px, 15% memberi ±176px yang sama. */
        /* Description dilebarkan dari Category dan User
           (putaran 552): judul aksi terpanjang yang lazim
           "Write job failed, ONU state may not match" butuh
           272px, tetapi ruang pakai Description lama hanya
           267px di 1366px sehingga 12 dari 50 baris kategori
           Service meninggi 85px berbanding 65px dan baru
           utuh sebaris mulai sekitar 1440px (284px). Category
           13% tetap memuat pill terpanjang "Service and
           data" 107px (ruang pakai 109px di lg 1024px,
           128px di xl 1280px) dan User 10% memuat nama
           masuk lazim; Description 24/26/28% memberi ruang
           pakai 273px di 1200px, 284px di xl 1280px, dan
           353px di 2xl, cukup untuk judul 272px itu mulai
           xl dan judul 342px di 2xl. Jumlah kolom tampil
           tetap 89% di lg dan 100% mulai xl. */
        columns={[{ label: "Time", className: "w-[19%] text-right xl:w-[17%] 2xl:w-[15%]" }, { label: "User", className: "w-[10%]" },
          { label: "Target OLT", className: "hidden w-[11%] xl:table-cell" }, { label: "Target ONU", className: "w-[12%]" },
          /* Kategori rata tengah setoken pill Hasil di tabel
             yang sama dan nilai kategori CATV ONU Types: chip
             kategori tertutup tidak rata kiri sendirian di
             antara kolom chip lain (putaran 142). */
          { label: "Category", className: "w-[13%] text-center" }, { label: "Description", className: "w-[24%] xl:w-[26%] 2xl:w-[28%]" },
          { label: "Result", className: "w-[11%] text-center" }]}
        card={(l: LogRow) => (
          <LogCardView key={l.id} l={l} oltLabel={oltLabelOf(l)} detailOpen={detail?.id === l.id} onOpen={openDetail} hasOltTarget={hasOltTarget} hasOnuTarget={hasOnuTarget} />
        )}
        row={(l: LogRow) => (
          <LogRowView key={l.id} l={l} oltLabel={oltLabelOf(l)} detailOpen={detail?.id === l.id} onOpen={openDetail} />
        )}
      />

      {/* Footer hanya sesudah data tiba: selama memuat total 0 terbaca
          sebagai log kosong (pola tab Daftar ONU Detail OLT). */}
      {logs.data && (
      /* Rentang dari gema server (page/size data), bukan ukuran
         URL baru: selagi placeholder tampil, footer lama
         mengaku rentang ukuran baru di atas baris lama
         (putaran 292, pola Configured putaran 272). Footer
         ikut teredup setoken TableCard selagi placeholder. */
      <PageFooter from={(logs.data.page - 1) * logs.data.size + 1} to={Math.min(logs.data.page * logs.data.size, total)} total={total} unit="log" busy={logs.isPlaceholderData}>
        {/* FooterPager bersama (putaran 234): pager + pemilih per
            halaman satu sumber dengan Configured. */}
        <FooterPager page={page} pages={pages} onPage={(p) => patch({ page: p })} label="Log list pagination" size={size} onSize={(v) => patch({ size: v })} />
      </PageFooter>
      )}

      {detail && <Detail log={detail} oltLabel={oltLabelOf(detail)} onClose={() => setDetail(null)} />}
    </>
  );
}
