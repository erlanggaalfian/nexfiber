/** Tab Zone: filter + tabel daftar zone (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar), Koordinat disembunyikan di bawah lg (pola DESIGN §9),
 *  dan kartu mobile memuat koordinat sebagai baris ke-3. */
import { MagnifyingGlass, MapPin } from "@phosphor-icons/react";
import { useEffect, useState, type ReactNode } from "react";
import { MetaSegments, MobileCard, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, cardTitle, dashSr, focusFirstVisible, orDashSr, rowActions, monoBreak, monoRight, strongBreak } from "../../crud";
import { PageFooter, Pagination } from "../../ui/Pagination";
import { Button } from "../../ui/button";
import type { Zone } from "../../../lib/api";
import { CoordPair, coordText, nf } from "../../data";
import { FilterBar } from "./FilterBar";
import type { TableQuery } from "./types";

export function ZoneTab({ query, q, onQChange, isManager, emptyAction, addAction, onEdit, onDelete, deleteBlock }: {
  query: TableQuery<Zone[]>;
  q: string; onQChange: (v: string) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  addAction?: ReactNode;
  onEdit: (zn: Zone) => void;
  onDelete: (zn: Zone) => void;
  /** Sebab hapus terhalang per zone (splitter, ONU, preset),
      dihitung halaman dari daftar penuh (putaran 268). */
  deleteBlock: (zn: Zone) => string | undefined;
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
  /* Satu handler Hapus pencarian untuk FilterBar dan keadaan kosong. */
  const clearSearch = () => {
    onQChange("");
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };
  return (
    <>
      <FilterBar addAction={addAction}>
        {/* Lantai min-w-36 di bawah lg seperti tab Splitter:
            tanpa lantai, flex-1 ber-basis 0 menyusutkan isian
            cari sampai placeholder-nya hilang saat tombol Hapus
            pencarian ikut berebut baris (putaran 134). */}
        <SearchField value={q} onChange={onQChange}
                     placeholder="Search zones…" ariaLabel="Search zones"
                     wrapperClassName="relative flex-1 max-lg:min-w-36 sm:max-w-sm" />
        {/* Reset di FilterBar saat pencarian aktif dan hasil tidak
            kosong, pola Configured dan Unconfigured (putaran
            122); di mobile baris sendiri sesudah cari + Tambah
            (order-4) supaya isian cari tidak menyempit. */}
        {q.trim() !== "" && all.length > 0 && (
          <Button variant="quiet" className="max-lg:order-4" onClick={clearSearch}>Clear search</Button>
        )}
      </FilterBar>
      <TableCard
        caption="Zone list"
        /* Baris bertombol aksi sm 40px hanya untuk manager:
           skeleton tall mengikuti tinggi baris aslinya, diikat
           peran yang sama seperti ONU Types dan Speed Profile
           (putaran 116, pengikatan peran putaran 126). Baris
           zone baca-saja satu baris teks, bukan 62px. Kelas
           bar skeleton ikut diikat peran yang sama: rowClass
           tetap 62px lama menimpa tallRows kondisionalnya,
           jadi pengikatan peran itu tidak pernah berlaku di
           wilayah tabel (putaran 148). */
        tallRows={isManager}
        skeletonRowClass={isManager ? "h-[63px]" : "h-[43px]"}
        /* Kartu mobile manager terukur 170px (putaran 156,
           blok aksi mt-4 putaran 170):
           bantalan 42 + judul 21 + meta dua baris 47 (meta
           zone membungkus dua baris pada lebar kartu) + dua
           tombol 60; baca-saja 110px. Zone berkoordinat
           193px (baris koordinat leading-relaxed putaran 170). */
        cardSkeletonHeight={isManager ? 170 : 110}
        query={{ ...query, data: pageRows }}
        loadingText="Loading zones…"
        empty={q.trim() !== "" ? "No zones match the search." : "No zones yet."}
        emptyIcon={q.trim() !== "" ? <MagnifyingGlass size={22} aria-hidden /> : <MapPin size={22} aria-hidden />}
        emptyAction={q.trim() !== ""
          ? <Button variant="fiber" onClick={clearSearch}>Clear search</Button>
          : emptyAction}
        columns={[
          { label: "Name", className: "w-[29%]" }, { label: "External ID", className: "w-[17%]" },
          { label: "Splitter", className: "w-[10%] text-right" }, { label: "ONU", className: "w-[10%] text-right" },
          /* Koordinat 16%: pasangan lintang/bujur 5 desimal muat satu
             baris di desktop, tidak lagi patah dua baris seperti 13%. */
          { label: "Coordinates", className: "hidden w-[16%] text-right lg:table-cell" },
          /* Aksi 18% seperti tab Splitter: Ubah + Hapus sebaris. */
          { label: "Actions", className: "w-[18%] text-right" },
        ]}
        card={(zn: Zone) => (
          <MobileCard key={zn.id}>
            <p className={cardTitle}>{zn.name}</p>
            {/* Meta membungkus penuh: di sentuhan tidak ada tooltip
                untuk memulihkan teks yang terpotong elipsis. */}
            {/* ID eksternal mono, kata sans per segmen (putaran 88). */}
            <p className={`${cardMetaFirst} break-words`}>
              <MetaSegments segments={[
                zn.external_id ? <span className="font-mono-num">{zn.external_id}</span> : "no external ID",
                <span className="whitespace-nowrap">Splitter <span className="font-mono-num">{nf.format(zn.splitter_count)}</span></span>,
                <span className="whitespace-nowrap">ONU <span className="font-mono-num">{nf.format(zn.onu_count)}</span></span>,
              ]} />
            </p>
            {zn.latitude != null && zn.longitude != null && (
              <p className={`${cardMetaNext} font-mono-num`}>
                <CoordPair lat={zn.latitude} lng={zn.longitude} />
              </p>
            )}
            {isManager && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${zn.name}`} onClick={() => onEdit(zn)}>Edit</Button>
                <Button size="sm" variant="danger" className="w-full" blocked={!!deleteBlock(zn)}
                        title={deleteBlock(zn)}
                        aria-label={deleteBlock(zn) ? `Delete ${zn.name} (${deleteBlock(zn)})` : `Delete ${zn.name}`}
                        onClick={() => onDelete(zn)}>Delete</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(zn: Zone) => (
          <tr key={zn.id}>
            <td className={strongBreak}>{zn.name}</td>
            <td className={monoBreak}>{orDashSr(zn.external_id, "external ID not recorded yet")}</td>
            <td className={monoRight}>{nf.format(zn.splitter_count)}</td>
            <td className={monoRight}>{nf.format(zn.onu_count)}</td>
            <td className={`hidden ${monoRight} lg:table-cell`}>
              {coordText(zn.latitude, zn.longitude) ? <CoordPair lat={zn.latitude} lng={zn.longitude} /> : dashSr("coordinates not recorded yet")}
            </td>
            <td className="text-right">
              {isManager ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Edit ${zn.name}`} onClick={() => onEdit(zn)}>Edit</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={!!deleteBlock(zn)}
                          title={deleteBlock(zn)}
                          aria-label={deleteBlock(zn) ? `Delete ${zn.name} (${deleteBlock(zn)})` : `Delete ${zn.name}`}
                          onClick={() => onDelete(zn)}>Delete</Button>
                </div>
              ) : dashSr("no actions")}
            </td>
          </tr>
        )}
      />
      {/* Footer hitungan tampil juga untuk satu halaman: pencarian
          satu halaman tetap mengumumkan jumlah hasilnya. */}
      {query.data !== undefined && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={all.length} unit="zone">
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="Zone list pagination" />}
        </PageFooter>
      )}
    </>
  );
}
