/** Log, PRD 3.4.15 (read-only; retensi otomatis, tanpa tombol hapus). Pola filter+paginasi
 *  sama dengan Configured.tsx: state tersimpan di URL. Klik baris = dialog detail dengan
 *  command/response mentah (password sudah dimask backend sebelum disimpan).
 */
import { ClockCounterClockwise } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { memo, useCallback, useDeferredValue, useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { MobileCard, TableCard, filterInput } from "../components/crud";
import { ModalShell } from "../components/onu/modals/ModalShell";
import { PageTitle, fmtAgo, fmtDateTime, nf } from "../components/data";
import { Button } from "../components/ui/button";
import { Pagination } from "../components/ui/Pagination";
import { MobileFilterHead } from "../components/ui/MobileFilterHead";
import { actionTitle } from "../lib/actionTitles";
import { api, qs, type LogPage, type LogRow, type Olt, type User } from "../lib/api";

export const LOG_CATEGORIES: { value: string; label: string }[] = [
  { value: "", label: "Semua kategori" },
  { value: "authorize", label: "Otorisasi" },
  { value: "reboot", label: "Reboot" },
  { value: "service", label: "Ubah layanan" },
  { value: "delete", label: "Hapus" },
  { value: "olt", label: "OLT" },
  { value: "user", label: "User" },
  { value: "login", label: "Login" },
];
const CATEGORIES = LOG_CATEGORIES;
const SIZES = [25, 50, 100, 200];
const DEFAULT_SIZE = 50;

/** Judul dialog detail: `action` mentah backend dipetakan ke label Indonesia
 *  yang sama dengan judul modal asalnya, lewat modul bersama
 *  `lib/actionTitles.ts` (dipakai juga dialog status job OnuActionModals). */
function Detail({ log, onClose }: { log: LogRow; onClose: () => void }) {
  return (
    <ModalShell title={actionTitle(log.action)} onClose={onClose} closeLabel="Tutup">
      {/* dd dipaksa min-w-0 + break-words: di grid 2 kolom, nilai default
          grid (min-width auto) membuat serial/nama panjang meluber keluar
          dialog di 390px; serial pakai break-all karena tanpa spasi. */}
      <dl className="mb-3 grid grid-cols-2 gap-1 text-sm [&>dd]:min-w-0 [&>dd]:break-words">
        <dt className="text-muted">Waktu</dt><dd className="font-mono-num">{new Date(log.created_at).toLocaleString("id-ID")}</dd>
        <dt className="text-muted">User</dt><dd>{log.username ?? "sistem"}</dd>
        <dt className="text-muted">OLT</dt><dd>{log.olt_name ?? "—"}</dd>
        <dt className="text-muted">ONU</dt><dd className="break-all font-mono-num">{log.onu_serial ?? "—"}</dd>
        <dt className="text-muted">Hasil</dt><dd>{log.success ? "Sukses" : "Gagal"}</dd>
      </dl>
      {log.raw_command && (
        <>
          <p className="mb-1 text-xs text-muted">Command dikirim</p>
          <pre className="mb-3 max-h-48 overflow-auto rounded-sm bg-sunken p-2 font-mono text-xs">{log.raw_command}</pre>
        </>
      )}
      {log.raw_output && (
        <>
          <p className="mb-1 text-xs text-muted">Respons perangkat</p>
          <pre className="mb-3 max-h-48 overflow-auto rounded-sm bg-sunken p-2 font-mono text-xs">{log.raw_output}</pre>
        </>
      )}
      {!log.raw_command && !log.raw_output && <p className="text-muted">Tidak ada command perangkat untuk aksi ini.</p>}
    </ModalShell>
  );
}

type LogRowProps = {
  l: LogRow;
  onOpen: (l: LogRow) => void;
};

/** Baris tabel + kartu mobile Logs, di-memo: tiap ketikan di kotak cari
 *  me-render ulang halaman (input controlled terikat URL) — tanpa memo, 2×N
 *  elemen baris dihitung ulang tiap ketikan. Props stabil: `l` dari cache
 *  query, `onOpen` useCallback. Baris hanya me-render ulang bila datanya
 *  berubah atau dialog detail dibuka. */
const LogCardView = memo(function LogCardView({ l, onOpen }: LogRowProps) {
  return (
    <MobileCard onClick={() => onOpen(l)}>
      <div className="flex items-center justify-between gap-2">
        <span className="min-w-0 truncate font-semibold">{l.action}</span>
        <span className="inline-flex shrink-0 items-center gap-1.5 text-xs">
          <span className={`size-1.5 shrink-0 ${l.success ? "bg-up" : "bg-down"}`} aria-hidden />
          {l.success ? "Sukses" : "Gagal"}
        </span>
      </div>
      <p className="mt-1.5 truncate text-xs text-muted">
        {l.username ?? "sistem"}{l.olt_name ? ` · ${l.olt_name}` : ""}
        {l.onu_serial ? ` · ${l.onu_serial}` : ""}
      </p>
      <p className="mt-1 font-mono-num text-xs text-muted">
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
      onClick={() => onOpen(l)}
    >
      {/* Waktu berpasangan (dokumen §5.3, Tahap 3): tanggal-jam absolut mono
          di atas, relatif ("5 mnt lalu") mono muted di bawah — sama seperti
          kartu mobile halaman ini. */}
      <td className="text-right">
        <span className="block font-mono-num whitespace-nowrap">{fmtDateTime(l.created_at)}</span>
        <span className="block font-mono-num text-xs whitespace-nowrap text-muted">{fmtAgo(l.created_at)}</span>
      </td>
      <td>{l.username ?? "sistem"}</td>
      <td>
        <span className="block max-w-40 truncate" title={l.olt_name ?? undefined}>
          {l.olt_name ?? "—"}
        </span>
      </td>
      <td className="font-mono-num">{l.onu_serial ?? "—"}</td>
      <td>
        <span className="inline-flex items-center rounded-sm border border-subtle bg-subtle px-2 py-0.5 text-xs font-medium whitespace-nowrap">
          {CATEGORIES.find((c) => c.value === l.category)?.label ?? l.category}
        </span>
      </td>
      <td>
        <span className="block max-w-64 truncate font-semibold" title={l.action}>{l.action}</span>
      </td>
      <td className="text-center">
        <span className="inline-flex items-center gap-1.5">
          <span className={`size-1.5 shrink-0 ${l.success ? "bg-up" : "bg-down"}`} aria-hidden />
          {l.success ? "Sukses" : "Gagal"}
        </span>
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
  const oltId = params.get("olt_id") ?? "";
  const category = params.get("category") ?? "";
  // Filter yang sudah didukung backend tapi belum diekspos UI: user_id, since,
  // until, size. Param URL lama (tanpa keempatnya) tetap jalan: nilainya kosong
  // dan tidak dikirim. Tanggal di URL memakai format YYYY-MM-DD; ke backend
  // dikirim sebagai rentang hari penuh WIB-agnostik (00:00:00 s.d. 23:59:59).
  const userId = params.get("user_id") ?? "";
  const since = params.get("since") ?? "";
  const until = params.get("until") ?? "";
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

  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts") });
  const users = useQuery({ queryKey: ["users"], queryFn: () => api<User[]>("/api/users") });
  const logs = useQuery({
    queryKey: ["logs", deferredQ, oltId, category, page, userId, since, until, size],
    queryFn: () => api<LogPage>(`/api/logs${qs({
      q: deferredQ, olt_id: oltId, category, page, size,
      user_id: userId,
      since: since ? `${since}T00:00:00` : "",
      until: until ? `${until}T23:59:59` : "",
    })}`),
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
  const hasFilter = q !== "" || oltId !== "" || category !== "" || userId !== "" || since !== "" || until !== "";
  const activeFilterCount = [q, oltId, category, userId, since, until].filter((v) => v !== "").length;
  const clearFilters = () => setParams(new URLSearchParams(), { replace: true });

  /* Kontrol filter dipakai dua cabang (DRY, tanpa salinan logika): desktop
   * di dalam panel "Filter", mobile di dalam MobileFilterHead. Keduanya
   * terikat state URL yang sama sehingga perilaku filter identik. Fungsi
   * render biasa (bukan komponen) supaya tidak me-remount dan input cari
   * tidak kehilangan fokus saat mengetik. */
  const filterControls = () => (
    <>
      <select value={category} onChange={(e) => patch({ category: e.target.value })}
              aria-label="Kategori" className={filterInput}>
        {CATEGORIES.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
      </select>
      <select value={oltId} onChange={(e) => patch({ olt_id: e.target.value })}
              aria-label="OLT" className={filterInput}>
        <option value="">Semua OLT</option>
        {(olts.data ?? []).map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
      </select>
      <input type="search" value={q} onChange={(e) => patch({ q: e.target.value })}
             placeholder="Cari aksi, user, serial ONU" className={`${filterInput} w-full sm:w-64`} />
      <select value={userId} onChange={(e) => patch({ user_id: e.target.value })}
              aria-label="User" className={filterInput}>
        <option value="">Semua user</option>
        {(users.data ?? []).map((u) => <option key={u.id} value={u.id}>{u.username}</option>)}
      </select>
      <label className="flex items-center gap-1 text-xs text-muted">
        Dari
        <input type="date" value={since} onChange={(e) => patch({ since: e.target.value })}
               aria-label="Dari tanggal" className={filterInput} />
      </label>
      <label className="flex items-center gap-1 text-xs text-muted">
        Sampai
        <input type="date" value={until} onChange={(e) => patch({ until: e.target.value })}
               aria-label="Sampai tanggal" className={filterInput} />
      </label>
      <select value={size} onChange={(e) => patch({ size: e.target.value })}
              aria-label="Jumlah per halaman" className={filterInput}>
        {SIZES.map((s) => <option key={s} value={s}>{s}</option>)}
      </select>
    </>
  );

  return (
    <>
      <PageTitle title="Log" icon={<ClockCounterClockwise size={16} />}>
        <span className="text-muted">{nf.format(total)} log</span>
      </PageTitle>

      {/* Desktop (≥768px): ketujuh kontrol filter dalam satu panel
          berbingkai tipis berjudul kecil, pola yang sama dengan panel
          "Filter lainnya" di Configured. */}
      <div className="mb-3 hidden rounded-lg border border-subtle bg-surface p-3 md:block">
        <p className="mb-2 text-xs font-semibold text-muted">Filter</p>
        <div className="flex flex-wrap items-center gap-2">
          {filterControls()}
        </div>
      </div>
      {/* Mobile (<768px): kepala lipat "Filter · N aktif" berisi kontrol
          yang sama persis. */}
      <MobileFilterHead activeCount={activeFilterCount} className="mb-3">
        {filterControls()}
      </MobileFilterHead>

      <TableCard
        query={{ ...logs, data: logs.data?.items }}
        loadingText="Memuat log ..."
        empty="Belum ada log yang cocok dengan filter ini."
        emptyAction={hasFilter ? (
          <Button variant="quiet" onClick={clearFilters}>Hapus filter</Button>
        ) : undefined}
        columns={[{ label: "Waktu", className: "text-right" }, "User", "Target OLT", "Target ONU", "Kategori", "Keterangan", { label: "Hasil", className: "text-center" }]}
        card={(l: LogRow) => (
          <LogCardView key={l.id} l={l} onOpen={openDetail} />
        )}
        row={(l: LogRow) => (
          <LogRowView key={l.id} l={l} onOpen={openDetail} />
        )}
      />

      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-muted">
        <span className="font-mono-num">{total === 0 ? "0" : `${(page - 1) * size + 1}–${Math.min(page * size, total)}`} dari {nf.format(total)}</span>
        <Pagination page={page} pages={pages} onPage={(p) => patch({ page: p })} />
      </div>

      {detail && <Detail log={detail} onClose={() => setDetail(null)} />}
    </>
  );
}
