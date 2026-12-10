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
import { NoticeBanner, PageTitle, PairedTime, fmtAgo, fmtDateTime, fmtDateTimeSec, jakartaDayKey } from "../components/data";
import { Button } from "../components/ui/button";
import { CountPill, InfoTag, TonePill } from "../components/ui/StatusBadge";
import { PageFooter } from "../components/ui/Pagination";
import { MobileFilterHead } from "../components/ui/MobileFilterHead";
import { actionTitle } from "../lib/actionTitles";
import { canonicalIdParam } from "../lib/pagination";
import { ApiError, api, qs, type LogPage, type LogRow, type Olt, type User } from "../lib/api";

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
      <pre tabIndex={0} aria-label={label} className="mb-4 max-h-48 overflow-auto overscroll-x-contain rounded-md bg-sunken p-3.5 font-mono-num text-xs whitespace-pre-wrap break-words">{text}</pre>
    </>
  );
}

/** Judul dialog detail: `action` mentah backend dipetakan ke label Indonesia
 *  yang sama dengan judul modal asalnya, lewat modul bersama
 *  `lib/actionTitles.ts` (dipakai juga dialog status job OnuActionModals). */
function Detail({ log, onClose }: { log: LogRow; onClose: () => void }) {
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
        <dt className="text-muted">User</dt><dd>{log.username ? <span className="font-mono-num">{log.username}</span> : "system"}</dd>
        <dt className="text-muted">OLT</dt><dd>{orDashSr(log.olt_name, "no OLT target")}</dd>
        <dt className="text-muted">ONU</dt><dd className="break-words font-mono-num">{orDashSr(log.onu_serial, "no ONU target")}</dd>
        <dt className="text-muted">Result</dt><dd><ResultPill success={log.success} /></dd>
        {/* Kode aksi mentah untuk penelusuran: judul dialog adalah
            label manusianya, kartu mobile dan subbaris tabel
            menampilkannya, tetapi dialog ini sebelumnya tidak
            memuatnya sama sekali (putaran 210). */}
        <dt className="text-muted">Action code</dt><dd className="font-mono-num">{log.action}</dd>
      </dl>
      {shown.raw_command && <RawTextBlock label="Command sent" text={shown.raw_command} />}
      {shown.raw_output ? (
        <RawTextBlock label="Device response" text={shown.raw_output} />
      ) : shown.raw_command ? (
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
          <Button size="sm" variant="quiet" aria-label={`Try Again to load the full text of log ${actionTitle(log.action, log.success)} ${fmtDateTimeSec(log.created_at)}`} onClick={() => full.refetch()} busy={full.isFetching}>Try Again</Button>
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
  onOpen: (l: LogRow) => void;
};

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
const LogCardView = memo(function LogCardView({ l, onOpen }: LogRowProps) {
  return (
    <MobileCard onClick={() => onOpen(l)} ariaLabel={`Log detail ${actionTitle(l.action, l.success)} ${fmtDateTime(l.created_at)}, ${l.success ? "succeeded" : "failed"}`}>
      {/* gap-3: jarak judul ke kapsul Hasil 12px, satu bahasa
          dengan kepala kartu Configured; gap-2 lama menempelkan
          kapsul 4px lebih rapat ke judul dua baris (putaran 136,
          disapu ke semua kepala kartu mobile rute fokus). */}
      {/* Kepala kartu MobileCardHead bersama (putaran 234): judul
          membungkus utuh, bukan terpotong, karena title tidak
          terjangkau sentuhan dan kode mentah sudah tampil di baris
          bawah; 15px semibold satu keluarga judul kartu mobile
          (putaran 108-110). */}
      <MobileCardHead title={actionTitle(l.action, l.success)}>
        <ResultPill success={l.success} />
      </MobileCardHead>
      <p className={`${cardMetaFirst} break-words`}>
        <MetaSegments segments={[
          l.username ? <span className={monoNowrap}>{l.username}</span> : "system",
          ...(l.olt_name ? [l.olt_name] : []),
          ...(l.onu_serial ? [<span className={monoNowrap}>{l.onu_serial}</span>] : []),
          <span className={monoNowrap}>{l.action}</span>,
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

const LogRowView = memo(function LogRowView({ l, onOpen }: LogRowProps) {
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
      <td className={l.username ? monoBreak : "break-words"}>{l.username ?? "system"}</td>
      {/* Nama OLT membungkus penuh seperti kolom OLT Configured
          dan kapsul Unconfigured: truncate + title menyembunyikan
          nama panjang dari pengguna keyboard dan sentuh pada
          lebar tablet yang masih memakai tabel (putaran 134). */}
      <td className="hidden xl:table-cell">
        <span className={blockBreak}>
          {orDashSr(l.olt_name, "no OLT target")}
        </span>
      </td>
      {/* break-words seperti kolom Pengguna: serial panjang tanpa
          spasi tidak boleh meluber keluar sel pada layout tetap. */}
      <td className={monoBreak}>{orDashSr(l.onu_serial, "no ONU target")}</td>
      <td className="text-center">
        <InfoTag>{CATEGORIES.find((c) => c.value === l.category)?.label ?? l.category}</InfoTag>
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
                aria-label={`Log detail ${actionTitle(l.action, l.success)} ${fmtDateTime(l.created_at)}, ${l.success ? "succeeded" : "failed"}`}
                className={`-my-3 block origin-left py-3 text-left ${strongBreak} text-ink ${hoverTransition} hover:text-brand-text hover:underline motion-reduce:transition-none active:scale-[0.99] lg:-my-2.5 lg:py-2.5`}>
          {actionTitle(l.action, l.success)}
        </button>
        <span className={`${cellSub} ${monoBreak}`}>{l.action}</span>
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

  function patch(next: Record<string, string | number | undefined>) {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(next)) v === undefined || v === "" ? p.delete(k) : p.set(k, String(v));
    if (!("page" in next)) p.delete("page");
    setParams(p, { replace: true });
  }

  /* Parameter tak sah dari tautan dalam dibuang dari alamat, bukan
     hanya disanitasi diam-diam: sanitasi saja menyisakan alamat
     yang mengaku tersaring (category=xyz, size=7, page=abc)
     padahal daftar tampil tanpa filter itu, dan alamat yang
     dibagikan ulang menyesatkan penerima berikutnya (putaran 132).
     Nilai sah yang tersanitasi sama persis tidak disentuh. */
  useEffect(() => {
    const raw: Record<string, string | null> = {
      q: params.get("q"),
      olt_id: params.get("olt_id"), category: params.get("category"), result: params.get("result"),
      user_id: params.get("user_id"), since: params.get("since"), until: params.get("until"),
      size: params.get("size"), page: params.get("page"),
    };
    const clean: Record<string, string> = {
      q, olt_id: oltId, category, result, user_id: userId, since, until,
      size: raw.size === null ? "" : String(size), page: raw.page === null ? "" : String(page),
    };
    const dirty = Object.keys(raw).some((k) => raw[k] !== null && raw[k] !== clean[k]);
    if (!dirty) return;
    const p = new URLSearchParams(params);
    for (const k of Object.keys(raw)) {
      if (raw[k] === null || raw[k] === clean[k]) continue;
      if (clean[k] === "") p.delete(k); else p.set(k, clean[k]);
    }
    setParams(p, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);

  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts"), staleTime: 300_000 });
  const users = useQuery({ queryKey: ["users"], queryFn: () => api<User[]>("/api/users"), staleTime: 300_000 });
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
  });

  const total = dateReversed ? 0 : logs.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / size));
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
     tanpa saringan (putaran 272). */
  const hasFilter = q.trim() !== "" || oltId !== "" || category !== "" || result !== "" || userId !== "" || since !== "" || until !== "";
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
  // Hitungan kepala lipat mobile hanya filter lanjutan di dalamnya;
  // pencarian dan kategori selalu terlihat di toolbar.
  const activeFilterCount = [oltId, userId, since, until].filter((v) => v !== "").length;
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
                   placeholder="Search actions, users, serials…" ariaLabel="Search actions, users, ONU serial numbers"
                   wrapperClassName="relative min-w-64 flex-1 sm:max-w-xl" />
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
          (putaran 146). */}
      <label className={`${filterLabel} max-md:flex-1`}>
        Category
        <select value={category} onChange={(e) => patch({ category: e.target.value })}
                aria-label="Category" className={filterInput}>
          {CATEGORIES.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
        </select>
      </label>
      <label className={`${filterLabel} max-md:flex-1`}>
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
          sebelahnya. Di mobile kolom selebar baris panelnya. */}
      {/* Tanpa gap pembungkus: FilterStateNote membawa mt-1.5
          sendiri, jadi gap-1 pembungkus lama menumpuknya menjadi
          10px di bawah select, satu-satunya nota bilah alat yang
          lebih jauh dari kontrolnya daripada nota Field dan
          pemilih OLT Speed Profile (6px, putaran 224). Celah
          label ke select tetap gap-1 di labelnya. */}
      <span className="inline-flex w-full flex-col sm:w-56">
        <label className={filterLabel}>
          OLT
          <select value={oltId} onChange={(e) => patch({ olt_id: e.target.value })}
                  aria-label="OLT" aria-describedby={olts.isPending || olts.isError ? `logs-olt-note-${idSuffix}` : undefined} className={filterInput}>
            <option value="">All OLTs</option>
            {/* Nilai filter dari alamat yang belum ada di daftar
                (daftar dimuat atau gagal) tetap tampil sebagai
                opsi cadangan: tanpa ini select mengaku "Semua
                OLT" padahal daftar sedang tersaring (putaran 128,
                pola opsi fallback drawer Speed Profile). */}
            {oltId !== "" && !(olts.data ?? []).some((o) => String(o.id) === oltId) && (
              <option value={oltId}>{olts.isPending ? `Loading OLT (id ${oltId})` : `Saved OLT (id ${oltId})`}</option>
            )}
            {/* Nama OLT boleh duplikat: host membedakan opsi
                bernama sama (putaran 272). */}
            {(olts.data ?? []).map((o) => (
              <option key={o.id} value={o.id}>{(olts.data ?? []).filter((x) => x.name === o.name).length > 1 ? `${o.name} · ${o.host}` : o.name}</option>
            ))}
          </select>
        </label>
        <FilterStateNote id={`logs-olt-note-${idSuffix}`} loading={olts.isPending} error={olts.error?.message ?? null} onRetry={() => olts.refetch()} retryBusy={olts.isFetching} label="OLT" />
      </span>
      <span className="inline-flex w-full flex-col sm:w-56">
        <label className={filterLabel}>
          User
          <select value={userId} onChange={(e) => patch({ user_id: e.target.value })}
                  aria-label="User" aria-describedby={users.isPending || users.isError ? `logs-user-note-${idSuffix}` : undefined} className={filterInput}>
            <option value="">All users</option>
            {userId !== "" && !(users.data ?? []).some((u) => String(u.id) === userId) && (
              <option value={userId}>{users.isPending ? `Loading user (id ${userId})` : `Saved user (id ${userId})`}</option>
            )}
            {(users.data ?? []).map((u) => <option key={u.id} value={u.id}>{u.username}</option>)}
          </select>
        </label>
        <FilterStateNote id={`logs-user-note-${idSuffix}`} loading={users.isPending} error={users.error?.message ?? null} onRetry={() => users.refetch()} retryBusy={users.isFetching} label="User" />
      </span>
      {/* Label tanggal di atas isian di semua lebar (patokan label di
          atas isian): label sebaris desktop lama terbaca sebagai teks
          lepas yang terjepit di antara select, dan toolbar diratakan
          ke tepi bawah supaya isian tanggal sejajar select di
          sebelahnya. Di mobile kedua isian berbagi baris sama lebar. */}
      <label className={`${filterLabel} min-w-36 flex-1 sm:flex-none`}>
        From
        {/* Tanggal mono setoken isian tanggal Graph Data:
            nilai tanggal adalah angka teknis seperti
            PairedTime di tabel halaman ini (putaran 154). */}
        <input type="date" lang="en-GB" value={since} max={today} onChange={(e) => patch({ since: e.target.value })}
               aria-label="From date" aria-invalid={dateReversed || undefined}
               aria-describedby={dateReversed ? dateWarnId : undefined}
               className={`${filterInput} w-full font-mono-num sm:w-44`} />
      </label>
      <label className={`${filterLabel} min-w-36 flex-1 sm:flex-none`}>
        Until
        <input type="date" lang="en-GB" value={until} max={today} onChange={(e) => patch({ until: e.target.value })}
               aria-label="Until date" aria-invalid={dateReversed || undefined}
               aria-describedby={dateReversed ? dateWarnId : undefined}
               className={`${filterInput} w-full font-mono-num sm:w-44`} />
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
              sama tampil di empty state, tidak dobel. */}
          {hasFilter && (total > 0 || logs.isError) && (
            <Button variant="quiet" onClick={clearFilters}>Reset filters</Button>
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
      {logs.error instanceof ApiError && logs.error.status === 404 && (oltId !== "" || userId !== "") && (
        <NoticeBanner tone="warn" role="alert" flex className="mb-6">
          The selected {oltId !== "" && userId !== "" ? "OLT and user filters were" : oltId !== "" ? "OLT filter was" : "user filter was"} not found, so no logs can be loaded.
          <Button variant="secondary" size="sm" onClick={clearFilters}>Reset filters</Button>
        </NoticeBanner>
      )}

      {/* Kartu mobile terpaginasi 12 di dalam halaman server (50
          kartu sekaligus setinggi 7.154px pada probe putaran 68);
          tabel desktop tetap satu halaman server penuh. Kunci
          dari parameter URL mengembalikan halaman kartu ke 1
          setiap halaman/filter server berubah. */}
      <TableCard
        caption="Activity log list"
        resetKey={params.toString()}
        cardPageSize={12}
        tallRows
        /* Pitch baris 65px sesudah subbaris PairedTime dan kode
           aksi mt-0.5 (putaran 178): bar tall bawaan 59px
           (pitch 63px) mengecilkan skeleton 2px per baris. */
        skeletonRowClass="h-[61px]"
        /* Kartu mobile terukur 115px (putaran 156): bantalan 42 +
           judul 22 + meta identitas 27 + meta waktu 24. */
        cardSkeletonHeight={115}
        query={dateReversed
          ? { ...logs, data: [], isPending: false, isPlaceholderData: false, isError: false, error: null }
          : { ...logs, data: logs.data?.items }}
        loadingText="Loading logs…"
        empty={dateReversed ? "The date range is reversed. Swap the dates to view logs."
          : hasFilter ? "No logs match these filters." : "No logs yet."}
        /* Ikon kosong tersaring kaca pembesar seperti daftar
           fokus lain; rentang tanggal terbalik tetap ikon jam
           karena masalahnya waktu, bukan hasil pencarian
           (putaran 146). */
        emptyIcon={hasFilter && !dateReversed ? <MagnifyingGlass size={22} aria-hidden /> : <ClockCounterClockwise size={22} aria-hidden />}
        /* Aksi tunggal keadaan kosong memakai tombol isi fiber,
           satu bahasa dengan Configured dan Unconfigured. */
        emptyAction={hasFilter ? (
          <Button variant="fiber" onClick={clearFilters}>Reset filters</Button>
        ) : undefined}
        /* Waktu 16% dan Kategori 15% (putaran 124): 13% lama
           memberi ruang isi ±95px di lebar 1024 untuk tanggal
           mono ±136px sehingga waktu meluber terpotong, dan tag
           "Layanan dan data" membungkus dua baris; ruangnya dari
           Keterangan yang isinya memang membungkus. */
        columns={[{ label: "Time", className: "w-[16%] text-right" }, { label: "User", className: "w-[11%]" },
          { label: "Target OLT", className: "hidden w-[11%] xl:table-cell" }, { label: "Target ONU", className: "w-[12%]" },
          /* Kategori rata tengah setoken pill Hasil di tabel
             yang sama dan nilai kategori CATV ONU Types: chip
             kategori tertutup tidak rata kiri sendirian di
             antara kolom chip lain (putaran 142). */
          { label: "Category", className: "w-[15%] text-center" }, { label: "Description", className: "w-[24%]" },
          { label: "Result", className: "w-[11%] text-center" }]}
        card={(l: LogRow) => (
          <LogCardView key={l.id} l={l} onOpen={openDetail} />
        )}
        row={(l: LogRow) => (
          <LogRowView key={l.id} l={l} onOpen={openDetail} />
        )}
      />

      {/* Footer hanya sesudah data tiba: selama memuat total 0 terbaca
          sebagai log kosong (pola tab Daftar ONU Detail OLT). */}
      {logs.data && (
      <PageFooter from={((logs.data?.page ?? page) - 1) * size + 1} to={Math.min((logs.data?.page ?? page) * size, total)} total={total} unit="log">
        {/* FooterPager bersama (putaran 234): pager + pemilih per
            halaman satu sumber dengan Configured. */}
        <FooterPager page={page} pages={pages} onPage={(p) => patch({ page: p })} label="Log list pagination" size={size} onSize={(v) => patch({ size: v })} />
      </PageFooter>
      )}

      {detail && <Detail log={detail} onClose={() => setDetail(null)} />}
    </>
  );
}
