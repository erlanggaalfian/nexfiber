/** Tab Zone: filter + tabel daftar zone (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar), Koordinat disembunyikan di bawah lg (pola DESIGN §9),
 *  dan kartu mobile memuat koordinat sebagai baris ke-3. */
import { MagnifyingGlass, MapPin } from "@phosphor-icons/react";
import { useEffect, useState, type ReactNode } from "react";
import { MobileCard, TableCard, cardActions, filterInput, focusFirstVisible, orDash, rowActions } from "../../crud";
import { PageFooter, Pagination } from "../../ui/Pagination";
import { Button } from "../../ui/button";
import type { Zone } from "../../../lib/api";
import { coordText, nf } from "../../data";
import { FilterBar } from "./FilterBar";
import type { TableQuery } from "./types";

export function ZoneTab({ query, q, onQChange, isManager, emptyAction, addAction, onEdit, onDelete }: {
  query: TableQuery<Zone[]>;
  q: string; onQChange: (v: string) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  addAction?: ReactNode;
  onEdit: (zn: Zone) => void;
  onDelete: (zn: Zone) => void;
}) {
  // Pola pagination yang sama dengan tab Splitter: 20 per halaman,
  // halaman kembali ke 1 setiap pencarian berubah.
  const PAGE_SIZE = 20;
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [q]);
  const all = query.data ?? [];
  const pages = Math.max(1, Math.ceil(all.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = all.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  return (
    <>
      <FilterBar addAction={addAction}>
        <span className="relative w-72 max-lg:w-auto max-lg:flex-1">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input type="search" value={q} onChange={(e) => onQChange(e.target.value)}
                 placeholder="Cari zona…" aria-label="Cari zona" className={`${filterInput} w-full pl-9`} />
        </span>
      </FilterBar>
      <TableCard
        caption="Daftar zona"
        query={{ ...query, data: pageRows }}
        loadingText="Memuat zona…"
        empty={q.trim() !== "" ? "Tidak ada zona yang cocok dengan pencarian." : "Belum ada zona."}
        emptyIcon={q.trim() !== "" ? <MagnifyingGlass size={22} aria-hidden /> : <MapPin size={22} aria-hidden />}
        emptyAction={q.trim() !== ""
          ? <Button size="sm" onClick={() => { onQChange(""); requestAnimationFrame(() => focusFirstVisible('main input[type="search"]')); }}>Hapus pencarian</Button>
          : emptyAction}
        columns={[
          { label: "Nama", className: "w-[29%]" }, { label: "ID eksternal", className: "w-[17%]" },
          { label: "Splitter", className: "w-[10%] text-right" }, { label: "ONU", className: "w-[10%] text-right" },
          /* Koordinat 16%: pasangan lintang/bujur 5 desimal muat satu
             baris di desktop, tidak lagi patah dua baris seperti 13%. */
          { label: "Koordinat", className: "hidden w-[16%] text-right lg:table-cell" },
          /* Aksi 18% seperti tab Splitter: Ubah + Hapus sebaris. */
          { label: "Aksi", className: "w-[18%] text-right" },
        ]}
        card={(zn: Zone) => (
          <MobileCard key={zn.id}>
            <p className="font-medium leading-snug break-words">{zn.name}</p>
            {/* Meta membungkus penuh: di sentuhan tidak ada tooltip
                untuk memulihkan teks yang terpotong elipsis. */}
            <p className="mt-1 font-mono-num text-xs break-words text-muted"
               title={[zn.external_id, `Splitter ${nf.format(zn.splitter_count)}`, `ONU ${nf.format(zn.onu_count)}`].filter(Boolean).join(" · ")}>
              {[zn.external_id, `Splitter ${nf.format(zn.splitter_count)}`, `ONU ${nf.format(zn.onu_count)}`].filter(Boolean).join(" · ")}
            </p>
            {zn.latitude != null && zn.longitude != null && (
              <p className="mt-0.5 font-mono-num text-xs break-words text-muted">
                {coordText(zn.latitude, zn.longitude)}
              </p>
            )}
            {isManager && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah ${zn.name}`} onClick={() => onEdit(zn)}>Ubah</Button>
                <Button size="sm" variant="danger" className="w-full" blocked={zn.splitter_count + zn.onu_count > 0}
                        title={zn.splitter_count + zn.onu_count > 0 ? `Dipakai ${nf.format(zn.splitter_count)} splitter dan ${nf.format(zn.onu_count)} ONU, tidak bisa dihapus` : undefined}
                        aria-label={zn.splitter_count + zn.onu_count > 0 ? `Hapus ${zn.name} (dipakai ${nf.format(zn.splitter_count)} splitter dan ${nf.format(zn.onu_count)} ONU, tidak bisa dihapus)` : `Hapus ${zn.name}`}
                        onClick={() => onDelete(zn)}>Hapus</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(zn: Zone) => (
          <tr key={zn.id}>
            <td className="font-semibold break-words">{zn.name}</td>
            <td className="font-mono-num break-all">{orDash(zn.external_id)}</td>
            <td className="font-mono-num text-right">{nf.format(zn.splitter_count)}</td>
            <td className="font-mono-num text-right">{nf.format(zn.onu_count)}</td>
            <td className="hidden font-mono-num text-right lg:table-cell">
              {orDash(coordText(zn.latitude, zn.longitude))}
            </td>
            <td className="text-right">
              {isManager ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Ubah ${zn.name}`} onClick={() => onEdit(zn)}>Ubah</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={zn.splitter_count + zn.onu_count > 0}
                          title={zn.splitter_count + zn.onu_count > 0 ? `Dipakai ${nf.format(zn.splitter_count)} splitter dan ${nf.format(zn.onu_count)} ONU, tidak bisa dihapus` : undefined}
                          aria-label={zn.splitter_count + zn.onu_count > 0 ? `Hapus ${zn.name} (dipakai ${nf.format(zn.splitter_count)} splitter dan ${nf.format(zn.onu_count)} ONU, tidak bisa dihapus)` : `Hapus ${zn.name}`}
                          onClick={() => onDelete(zn)}>Hapus</Button>
                </div>
              ) : "—"}
            </td>
          </tr>
        )}
      />
      {pages > 1 && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={all.length} unit="zona">
          <Pagination page={safePage} pages={pages} onPage={setPage} label="Paginasi daftar zona" />
        </PageFooter>
      )}
    </>
  );
}
