/** Log, PRD 3.4.15 (read-only; retensi otomatis, tanpa tombol hapus). Pola filter+paginasi
 *  sama dengan Configured.tsx: state tersimpan di URL. Klik baris = dialog detail dengan
 *  command/response mentah (password sudah dimask backend sebelum disimpan).
 */
import { ClockCounterClockwise, MagnifyingGlass } from "@phosphor-icons/react";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { memo, useCallback, useDeferredValue, useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { FilterStateNote, MobileCard, TableCard, filterInput, focusFirstVisible, orDash } from "../components/crud";
import { ModalShell } from "../components/onu/modals/ModalShell";
import { PageTitle, fmtAgo, fmtDateTime, fmtDateTimeSec, nf } from "../components/data";
import { Button } from "../components/ui/button";
import { InfoTag, TonePill } from "../components/ui/StatusBadge";
import { PageFooter, Pagination } from "../components/ui/Pagination";
import { MobileFilterHead } from "../components/ui/MobileFilterHead";
import { actionTitle } from "../lib/actionTitles";
import { api, qs, type LogPage, type LogRow, type Olt, type User } from "../lib/api";

export const LOG_CATEGORIES: { value: string; label: string }[] = [
  { value: "", label: "Semua kategori" },
  { value: "authorize", label: "Otorisasi" },
  { value: "reboot", label: "Reboot" },
  { value: "service", label: "Layanan dan data" },
  { value: "delete", label: "Hapus" },
  { value: "olt", label: "OLT" },
  { value: "user", label: "Pengguna" },
  { value: "login", label: "Login" },
];
const CATEGORIES = LOG_CATEGORIES;
const SIZES = [25, 50, 100, 200];
const DEFAULT_SIZE = 50;

/** Sanitasi parameter URL: nilai tak sah jatuh ke kosong, bukan dikirim
 *  ke backend menjadi 422 atau filter kosong yang menyesatkan. Tanggal
 *  harus format YYYY-MM-DD dan tanggal nyata (2026-02-31 ditolak). */
const validDateParam = (v: string | null): string => {
  if (!v || !/^\d{4}-\d{2}-\d{2}$/.test(v)) return "";
  const [y, m, d] = v.split("-").map(Number);
  const dt = new Date(Date.UTC(y, m - 1, d));
  return dt.getUTCFullYear() === y && dt.getUTCMonth() === m - 1 && dt.getUTCDate() === d ? v : "";
};
const digitsParam = (v: string | null): string => (v && /^\d+$/.test(v) ? v : "");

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
    <ModalShell title={actionTitle(log.action, log.success)} onClose={onClose} closeLabel="Tutup">
      {/* dd dipaksa min-w-0 + break-words: di grid 2 kolom, nilai default
          grid (min-width auto) membuat serial/nama panjang meluber keluar
          dialog di 390px; serial pakai break-all karena tanpa spasi. */}
      <dl className="mb-4 grid grid-cols-2 gap-x-4 gap-y-2 text-sm [&>dd]:min-w-0 [&>dd]:break-words">
        <dt className="text-muted">Waktu</dt><dd className="font-mono-num">{fmtDateTimeSec(log.created_at)}</dd>
        <dt className="text-muted">Pengguna</dt><dd>{log.username ?? "sistem"}</dd>
        <dt className="text-muted">OLT</dt><dd>{orDash(log.olt_name)}</dd>
        <dt className="text-muted">ONU</dt><dd className="break-all font-mono-num">{orDash(log.onu_serial)}</dd>
        <dt className="text-muted">Hasil</dt><dd><ResultPill success={log.success} /></dd>
      </dl>
      {shown.raw_command && (
        <>
          <p className="mb-1 text-xs text-muted">Perintah dikirim</p>
          {/* Perintah satu baris panjang dibungkus pada batas kata, bukan
              digeser menyamping sampai terpotong di tepi dialog dan bukan
              diputus di tengah token (break-all membuat "vlan" terbaca
              "vl an"); token yang sendirian melebihi lebar tetap diputus
              break-words. Sama seperti Respons perangkat di bawahnya. */}
          <pre className="mb-4 max-h-48 overflow-auto rounded-md bg-sunken p-3 font-mono text-xs whitespace-pre-wrap break-words">{shown.raw_command}</pre>
        </>
      )}
      {shown.raw_output && (
        <>
          <p className="mb-1 text-xs text-muted">Respons perangkat</p>
          <pre className="mb-4 max-h-48 overflow-auto rounded-md bg-sunken p-3 font-mono text-xs whitespace-pre-wrap break-words">{shown.raw_output}</pre>
        </>
      )}
      {headOnly && log.raw_truncated && full.isPending && (
        <p className="text-sm text-muted" role="status">Teks di atas terpotong di daftar, memuat teks utuh…</p>
      )}
      {headOnly && log.raw_truncated && full.isError && (
        <p className="flex flex-wrap items-center gap-2 text-sm text-down" role="alert">
          Teks utuh gagal dimuat, yang tampil hanya potongan awal.
          <Button size="sm" variant="quiet" aria-label={`Coba lagi memuat teks utuh log ${actionTitle(log.action, log.success)} ${fmtDateTimeSec(log.created_at)}`} onClick={() => full.refetch()} busy={full.isFetching}>Coba lagi</Button>
        </p>
      )}
      {full.data?.raw_truncated && (
        <p className="text-sm text-muted" role="status">Teks utuh melebihi batas tampil server, ditampilkan sebatas 100.000 karakter pertama.</p>
      )}
      {!log.has_raw && <p className="text-muted">Tidak ada perintah perangkat untuk aksi ini.</p>}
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
  return <TonePill tone={success ? "up" : "down"}>{success ? "Sukses" : "Gagal"}</TonePill>;
}

/** Baris tabel + kartu mobile Logs, di-memo: tiap ketikan di kotak cari
 *  me-render ulang halaman (input controlled terikat URL) — tanpa memo, 2×N
 *  elemen baris dihitung ulang tiap ketikan. Props stabil: `l` dari cache
 *  query, `onOpen` useCallback. Baris hanya me-render ulang bila datanya
 *  berubah atau dialog detail dibuka. */
const LogCardView = memo(function LogCardView({ l, onOpen }: LogRowProps) {
  return (
    <MobileCard onClick={() => onOpen(l)} ariaLabel={`Detail log ${actionTitle(l.action, l.success)} ${fmtDateTime(l.created_at)}, ${l.success ? "sukses" : "gagal"}`}>
      <div className="flex items-start justify-between gap-2">
        {/* Judul membungkus, bukan terpotong: title tidak terjangkau
            sentuhan, dan kode mentah sudah tampil di baris bawah. */}
        <span className="min-w-0 font-semibold break-words">{actionTitle(l.action, l.success)}</span>
        <ResultPill success={l.success} />
      </div>
      <p className="mt-2 text-xs leading-relaxed break-words text-muted">
        {l.username ?? "sistem"}{l.olt_name ? ` · ${l.olt_name}` : ""}
        {l.onu_serial ? <> · <span className="font-mono-num">{l.onu_serial}</span></> : ""}
        {" · "}<span className="font-mono-num">{l.action}</span>
      </p>
      <p className="mt-1 font-mono-num text-xs leading-relaxed text-muted">
        {fmtDateTime(l.created_at)} · {fmtAgo(l.created_at)}
      </p>
    </MobileCard>
  );
});

const LogRowView = memo(function LogRowView({ l, onOpen }: LogRowProps) {
  return (
    <tr
      /* content-visibility: baris di luar viewport dilewati rendernya.
       * Estimasi 56px = tinggi baris 2-baris waktu (absolut + relatif,
       * Tahap 3); `auto` mengingat tinggi asli setelah pertama tampil. */
      style={{ contentVisibility: "auto", containIntrinsicSize: "auto 56px" }}
      className="cursor-pointer"
      data-kb-row
      onClick={() => onOpen(l)}
    >
      {/* Waktu berpasangan (dokumen §5.3, Tahap 3): tanggal-jam absolut mono
          di atas, relatif ("5 mnt lalu") mono muted di bawah — sama seperti
          kartu mobile halaman ini. */}
      <td className="text-right">
        <span className="block font-mono-num whitespace-nowrap">{fmtDateTime(l.created_at)}</span>
        <span className="block font-mono-num text-xs whitespace-nowrap text-muted">{fmtAgo(l.created_at)}</span>
      </td>
      <td className="break-all">{l.username ?? "sistem"}</td>
      <td className="hidden xl:table-cell">
        <span className="block max-w-40 truncate" title={l.olt_name ?? undefined}>
          {orDash(l.olt_name)}
        </span>
      </td>
      {/* break-all seperti kolom Pengguna: serial panjang tanpa spasi
          tidak boleh meluber keluar sel pada layout tetap. */}
      <td className="font-mono-num break-all">{orDash(l.onu_serial)}</td>
      <td>
        <InfoTag>{CATEGORIES.find((c) => c.value === l.category)?.label ?? l.category}</InfoTag>
      </td>
      <td>
        {/* Keterangan bahasa operator di atas, kode aksi mentah kecil di
            bawahnya untuk penelusuran, bukan kode mentah sebagai judul. */}
        {/* Judul aksi adalah informasi utama baris: membungkus utuh,
            tidak memaksa hover untuk dibaca (putaran 20; kartu mobile
            halaman ini sudah membungkus dengan alasan yang sama).
            Kode aksi mentah tetap terpotong dengan title karena ia
            pelengkap penelusuran, bukan judul. */}
        {/* Judul aksi adalah pembuka detail yang fokusabel (putaran 74):
            baris ini satu-satunya tabel fokus tanpa elemen fokusabel di
            dalamnya, jadi detail hanya terjangkau klik mouse dan shortcut
            j/k global. Tombol bernama log-nya, target diperluas -my/py
            seperti tautan nama tabel lain (44px mobile, 40px desktop)
            tanpa mengubah tinggi baris; data-kb-open membuat Enter
            shortcut baris mengklik tombol ini. */}
        <button type="button" data-kb-open onClick={() => onOpen(l)}
                aria-label={`Detail log ${actionTitle(l.action, l.success)} ${fmtDateTime(l.created_at)}, ${l.success ? "sukses" : "gagal"}`}
                className="-my-3 block py-3 text-left font-semibold break-words text-ink hover:text-brand-text hover:underline lg:-my-2.5 lg:py-2.5">
          {actionTitle(l.action, l.success)}
        </button>
        <span className="block truncate font-mono-num text-xs text-muted" title={l.action}>{l.action}</span>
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
  const q = params.get("q") ?? "";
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
  const result = rawResult === "sukses" || rawResult === "gagal" ? rawResult : "";
  // Filter yang sudah didukung backend tapi belum diekspos UI: user_id, since,
  // until, size. Param URL lama (tanpa keempatnya) tetap jalan: nilainya kosong
  // dan tidak dikirim. Tanggal di URL memakai format YYYY-MM-DD dan batas
  // harinya Asia/Jakarta seperti seluruh tampilan waktu.
  const userId = digitsParam(params.get("user_id"));
  const since = validDateParam(params.get("since"));
  const until = validDateParam(params.get("until"));
  const rawSize = Number(params.get("size") ?? DEFAULT_SIZE);
  const size = SIZES.includes(rawSize) ? rawSize : DEFAULT_SIZE;
  // Validasi page di frontend: ?page=abc dulu jadi NaN dan dikirim ke backend
  // (422), ?page=0/-1 juga tidak masuk akal. NaN/negatif/nol -> 1.
  const rawPage = Number(params.get("page") ?? 1);
  const page = Number.isFinite(rawPage) && rawPage >= 1 ? Math.floor(rawPage) : 1;

  function patch(next: Record<string, string | number | undefined>) {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(next)) v === undefined || v === "" ? p.delete(k) : p.set(k, String(v));
    if (!("page" in next)) p.delete("page");
    setParams(p, { replace: true });
  }

  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts"), staleTime: 300_000 });
  const users = useQuery({ queryKey: ["users"], queryFn: () => api<User[]>("/api/users"), staleTime: 300_000 });
  const logs = useQuery({
    queryKey: ["logs", deferredQ, oltId, category, result, page, userId, since, until, size],
    queryFn: () => api<LogPage>(`/api/logs${qs({
      q: deferredQ, olt_id: oltId, category, page, size,
      success: result === "sukses" ? "true" : result === "gagal" ? "false" : "",
      user_id: userId,
      // Batas hari Asia/Jakarta: Jakarta tetap UTC+7 tanpa DST, jadi
      // offset +07:00 pada tanggal terpilih adalah tengah malam Jakarta
      // di browser mana pun, bukan tengah malam zona browser.
      since: since ? `${since}T00:00:00+07:00` : "",
      until: until ? `${until}T23:59:59.999+07:00` : "",
    })}`),
    placeholderData: keepPreviousData,
  });

  const total = logs.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / size));
  // Bila page di URL melebihi total (mis. total menyusut setelah URL disimpan),
  // kembalikan ke halaman terakhir, bukan menampilkan footer "451–20 dari 20"
  // dengan tabel kosong.
  useEffect(() => {
    if (logs.data && page > pages) patch({ page: pages });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [logs.data, page, pages]);

  // Filter aktif (tanpa per halaman): dipakai hitungan MobileFilterHead dan
  // penentu tombol "Hapus filter" di empty state. Reset lewat setParams
  // kosong juga mengembalikan page ke 1.
  const hasFilter = q !== "" || oltId !== "" || category !== "" || result !== "" || userId !== "" || since !== "" || until !== "";
  /* Rentang tanggal terbalik (Dari sesudah Sampai) selalu menghasilkan 0 log
   * dari backend; tanpa keterangan, keadaan kosongnya terbaca seperti log
   * memang tidak ada. Peringatkan seketika dan tawarkan tukar tanggal. */
  const dateReversed = since !== "" && until !== "" && since > until;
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
      <span className="relative min-w-52 flex-1 sm:max-w-sm">
        <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
        <input type="search" value={q} onChange={(e) => patch({ q: e.target.value })}
               placeholder="Cari aksi, pengguna, nomor seri…" aria-label="Cari aksi, pengguna, nomor seri ONU"
               className={`${filterInput} w-full pl-9`} />
      </span>
      <select value={category} onChange={(e) => patch({ category: e.target.value })}
              aria-label="Kategori" className={filterInput}>
        {CATEGORIES.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
      </select>
      <select value={result} onChange={(e) => patch({ result: e.target.value })}
              aria-label="Hasil" className={filterInput}>
        <option value="">Semua hasil</option>
        <option value="sukses">Sukses</option>
        <option value="gagal">Gagal</option>
      </select>
    </>
  );
  const secondaryControls = () => (
    <>
      <span className="inline-flex flex-col gap-1">
        <select value={oltId} onChange={(e) => patch({ olt_id: e.target.value })}
                aria-label="OLT" className={filterInput}>
          <option value="">Semua OLT</option>
          {(olts.data ?? []).map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
        </select>
        <FilterStateNote loading={olts.isPending} error={olts.error?.message ?? null} onRetry={() => olts.refetch()} retryBusy={olts.isFetching} label="OLT" />
      </span>
      <span className="inline-flex flex-col gap-1">
        <select value={userId} onChange={(e) => patch({ user_id: e.target.value })}
                aria-label="Pengguna" className={filterInput}>
          <option value="">Semua pengguna</option>
          {(users.data ?? []).map((u) => <option key={u.id} value={u.id}>{u.username}</option>)}
        </select>
        <FilterStateNote loading={users.isPending} error={users.error?.message ?? null} onRetry={() => users.refetch()} retryBusy={users.isFetching} label="Pengguna" />
      </span>
      {/* Label tanggal di atas isian di semua lebar (patokan label di
          atas isian): label sebaris desktop lama terbaca sebagai teks
          lepas yang terjepit di antara select, dan toolbar diratakan
          ke tepi bawah supaya isian tanggal sejajar select di
          sebelahnya. Di mobile kedua isian berbagi baris sama lebar. */}
      <label className="flex min-w-36 flex-1 flex-col gap-1 text-xs font-medium text-muted sm:flex-none">
        Dari
        <input type="date" lang="id-ID" value={since} onChange={(e) => patch({ since: e.target.value })}
               aria-label="Dari tanggal" className={`${filterInput} w-full sm:w-44`} />
      </label>
      <label className="flex min-w-36 flex-1 flex-col gap-1 text-xs font-medium text-muted sm:flex-none">
        Sampai
        <input type="date" lang="id-ID" value={until} onChange={(e) => patch({ until: e.target.value })}
               aria-label="Sampai tanggal" className={`${filterInput} w-full sm:w-44`} />
      </label>
    </>
  );

  return (
    <>
      <PageTitle title="Log" icon={<ClockCounterClockwise size={16} />}>
        {/* Hitungan judul satu bentuk dengan Configured: kapsul netral
            mono, bukan teks polos yang di mobile terbaca baris yatim. */}
        <TonePill tone="idle" dot={false} className="font-mono-num font-semibold">{logs.data ? `${nf.format(total)} log` : "— log"}</TonePill>
      </PageTitle>

      <div className="mb-5 flex flex-wrap items-end gap-3">
        {primaryControls()}
        <span className="max-md:hidden md:contents">{secondaryControls()}</span>
      </div>
      {/* Mobile (<768px): filter lanjutan terlipat di kepala "Filter · N aktif". */}
      <MobileFilterHead activeCount={activeFilterCount} className="mb-5">
        {secondaryControls()}
      </MobileFilterHead>

      {dateReversed && (
        <p role="status" className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-warn/30 bg-warn/10 px-4 py-3 text-sm font-semibold text-warn">
          Tanggal Dari lebih akhir dari tanggal Sampai, jadi tidak ada log yang ditampilkan.
          <Button variant="quiet" size="sm" onClick={() => patch({ since: until, until: since })}>
            Tukar tanggal
          </Button>
        </p>
      )}

      {/* Kartu mobile terpaginasi 12 di dalam halaman server (50
          kartu sekaligus setinggi 7.154px pada probe putaran 68);
          tabel desktop tetap satu halaman server penuh. Kunci
          dari parameter URL mengembalikan halaman kartu ke 1
          setiap halaman/filter server berubah. */}
      <TableCard
        caption="Daftar log aktivitas"
        key={params.toString()}
        cardPageSize={12}
        query={{ ...logs, data: logs.data?.items }}
        loadingText="Memuat log…"
        empty={dateReversed ? "Rentang tanggal terbalik. Tukar tanggalnya untuk melihat log."
          : hasFilter ? "Tidak ada log yang cocok dengan filter ini." : "Belum ada log."}
        emptyIcon={<ClockCounterClockwise size={22} aria-hidden />}
        emptyAction={hasFilter ? (
          <Button variant="quiet" onClick={clearFilters}>Reset filter</Button>
        ) : undefined}
        columns={[{ label: "Waktu", className: "w-[13%] text-right" }, { label: "Pengguna", className: "w-[11%]" },
          { label: "Target OLT", className: "hidden w-[11%] xl:table-cell" }, { label: "Target ONU", className: "w-[12%]" },
          { label: "Kategori", className: "w-[13%]" }, { label: "Keterangan", className: "w-[29%]" },
          { label: "Hasil", className: "w-[11%] text-center" }]}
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
        <div className="flex flex-col items-center gap-3 sm:flex-row">
          <Pagination page={page} pages={pages} onPage={(p) => patch({ page: p })} label="Paginasi daftar log" />
          <label className="flex items-center gap-2 text-sm text-muted">
            <select value={size} onChange={(e) => patch({ size: e.target.value })}
                    aria-label="Jumlah per halaman" className={filterInput}>
              {SIZES.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            per halaman
          </label>
        </div>
      </PageFooter>
      )}

      {detail && <Detail log={detail} onClose={() => setDetail(null)} />}
    </>
  );
}
