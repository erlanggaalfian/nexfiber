/** Tab Zone: filter + tabel daftar zone (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar), Koordinat disembunyikan di bawah lg (pola DESIGN §9),
 *  dan kartu mobile memuat koordinat sebagai baris ke-3. */
import { MagnifyingGlass, MapPin } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { MetaSegments, MobileCard, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, cardTitle, dashSr, focusFirstVisible, orDashSr, rowActions, monoBreak, monoRight, strongBreak } from "../../crud";
import { PageFooter, Pagination } from "../../ui/Pagination";
import { Button } from "../../ui/button";
import type { Zone } from "../../../lib/api";
import { CoordPair, coordText, nf } from "../../data";
import { FilterBar } from "./FilterBar";
import type { TableQuery } from "./types";

export function ZoneTab({ labelOf, query, totalNote, q, serverQ, onQChange, page, onPageChange, isManager, emptyAction, addAction, onEdit, onDelete, deleteBlock, editingId, deletingId }: {
  /** Label identitas berkualifikasi external ID dari
      halaman (putaran 325): nama zone hanya unik per
      pemilik. */
  labelOf: (zn: Zone) => string;
  query: TableQuery<Zone[]>;
  /** Kualifikasi footer saat daftar sumber terpotong (putaran 300). */
  totalNote?: string;
  q: string; onQChange: (v: string) => void;
  /** Istilah yang dijawab server (q berdebounce di alamat):
      vonis tersaring dinilai darinya, bukan ketikan mentah q,
      supaya jendela debounce tidak mengaku daftar kosong
      sungguhan (putaran 308, pola F307-1). */
  serverQ: string;
  /* Halaman hidup di alamat halaman Splitters (putaran 284). */
  page: number; onPageChange: (v: number) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  addAction?: ReactNode;
  onEdit: (zn: Zone) => void;
  onDelete: (zn: Zone) => void;
  /** Id baris yang drawer Edit / konfirmasi Delete-nya sedang
      terbuka di halaman, untuk aria-expanded pemicunya
      (putaran 374). */
  editingId: number | null;
  deletingId: number | null;
  /** Sebab hapus terhalang per zone (splitter, ONU, preset),
      dihitung halaman dari daftar penuh (putaran 268). */
  deleteBlock: (zn: Zone) => string | undefined;
}) {
  // Pola pagination yang sama dengan tab Splitter: 20 per halaman,
  // halaman kembali ke 1 setiap pencarian berubah.
  const PAGE_SIZE = 20;
  /* Halaman dari alamat: ganti pencarian membuang parameter
     page di halaman, jadi tidak ada reset lokal. */
  const setPage = onPageChange;
  const all = query.data ?? [];
  const pages = Math.max(1, Math.ceil(all.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = all.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  /* Koordinat yang ada di halaman ini, untuk baris kartu mobile
     (putaran 618): dinilai dari baris termuat yang sama dengan
     yang dirender kartu dan tabel. */
  const hasCoordinates = pageRows.some((zn) => coordText(zn.latitude, zn.longitude));
  const searching = serverQ.trim() !== "";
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
        <SearchField value={q} onChange={onQChange} maxLength={200}
                     placeholder="Search zones…" ariaLabel="Search zones…: Search zones by name or external ID"
                     wrapperClassName="relative flex-1 max-lg:min-w-36 sm:max-w-sm" />
        {/* Reset di FilterBar saat pencarian aktif dan hasil tidak
            kosong, pola Configured dan Unconfigured (putaran
            122); di mobile baris sendiri sesudah cari + Tambah
            (order-4) supaya isian cari tidak menyempit.
            Clear ikut tampil selagi muat awal tersaring,
            placeholder kosong berjalan, dan galat awal tanpa
            data (putaran 579, pola tab Splitter 577): syarat
            lama hanya menampilkannya sesudah baris tiba, jadi
            di mobile skeleton kartu mulai y302 lalu kartu
            pertama terdorong mendadak ke y362 begitu baris
            Clear 105x44px muncul di y289 saat data tiba
            (terukur q_zone=a 390px), sedangkan galat awal
            tersaring hanya memegang Try Again tanpa jalan
            keluar satu klik dari pencarian aktif. Hasil
            kosong yang sudah tiba tetap hanya Clear empty
            state, tanpa duplikasi. */}
        {searching && (all.length > 0 || query.isPending
          || (query.isPlaceholderData && !query.isError && all.length === 0)
          || (query.isError && !query.data)) && (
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
        /* Kartu mobile manager terukur live 150,1px di semua
           lebar 320-1023px (19 dari 20 zone halaman pertama,
           putaran 560): bantalan+border 42 + judul 20,6 +
           mt-2 + meta satu baris 19,5 + blok aksi 60;
           baca-saja tanpa aksi 90,1px. Nilai lama 170/110px
           mengasumsikan meta membungkus dua baris, padahal
           meta zone (ID, Splitter, ONU) tetap satu baris
           bahkan pada kartu tersempit 280px, jadi empat kartu
           skeleton ponsel menyusut sekitar 80px saat data
           tiba. Satu zone berkoordinat 173,6px (baris
           koordinat mt-1 + 19,5px) adalah pengecualian. */
        cardSkeletonHeight={isManager ? 150 : 90}
        query={{ ...query, data: pageRows }}
        loadingText="Loading zones…"
        empty={searching ? "No zones match the search." : "No zones yet."}
        emptyIcon={searching ? <MagnifyingGlass size={22} aria-hidden /> : <MapPin size={22} aria-hidden />}
        emptyAction={searching
          ? <Button variant="fiber" onClick={clearSearch}>Clear search</Button>
          : emptyAction}
        columns={[
          { label: "Name", className: "w-[25%]" }, { label: "External ID", className: "w-[17%]" },
          { label: "Splitter", className: "w-[10%] text-right" }, { label: "ONU", className: "w-[10%] text-right" },
          /* Koordinat 20% dari Name (putaran 300): pasangan
             lintang/bujur 19 karakter mono butuh sekitar 152px
             teks + bantalan sel; 16% di lg membungkusnya. */
          { label: "Coordinates", className: "hidden w-[20%] text-right lg:table-cell" },
          /* Aksi 18% seperti tab Splitter: Ubah + Hapus sebaris. */
          { label: "Actions", className: "w-[18%] text-right" },
        ]}
        card={(zn: Zone) => (
          <MobileCard key={zn.id}>
            <p className={cardTitle}>{zn.name.trim() || `Zone #${zn.id}`}</p>
            {/* Meta membungkus penuh: di sentuhan tidak ada tooltip
                untuk memulihkan teks yang terpotong elipsis. */}
            {/* ID eksternal mono, kata sans per segmen (putaran 88). */}
            <p className={`${cardMetaFirst} break-words`}>
              <MetaSegments segments={[
                zn.external_id?.trim() ? <span className="font-mono-num">{zn.external_id}</span> : "no external ID",
                <span className="whitespace-nowrap">Splitter <span className="font-mono-num">{nf.format(zn.splitter_count)}</span></span>,
                <span className="whitespace-nowrap">ONU <span className="font-mono-num">{nf.format(zn.onu_count)}</span></span>,
              ]} />
            </p>
            {/* Koordinat kosong dinyatakan "no coordinates" seperti
                kolom Coordinates desktop yang strip coordinates not
                recorded yet per baris kosong: baris lama hanya
                tampil bila terisi sehingga zone tanpa koordinat
                terbaca belum diketahui, bukan memang belum
                tercatat, di daftar campuran (1 dari 20 zone halaman
                pertama berkoordinat, putaran 560). Kosongnya
                dinyatakan hanya bila ada zone lain di halaman ini
                yang berkoordinat, supaya halaman yang semuanya
                tanpa koordinat tidak ikut menyatakan ketiadaan yang
                tidak membedakan apa pun (putaran 618, pola sasaran
                Logs putaran 617). */}
            {hasCoordinates && (coordText(zn.latitude, zn.longitude) ? (
              <p className={`${cardMetaNext} font-mono-num`}>
                <CoordPair lat={zn.latitude} lng={zn.longitude} />
              </p>
            ) : (
              <p className={cardMetaNext}>no coordinates</p>
            ))}
            {isManager && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${labelOf(zn)}`} aria-haspopup="dialog" aria-expanded={editingId === zn.id} onClick={() => onEdit(zn)}>Edit</Button>
                <Button size="sm" variant="danger" className="w-full" blocked={!!deleteBlock(zn)}
                        title={deleteBlock(zn)}
                        aria-label={deleteBlock(zn) ? `Delete ${labelOf(zn)} (${deleteBlock(zn)})` : `Delete ${labelOf(zn)}`}
                        aria-haspopup="dialog" aria-expanded={deletingId === zn.id}
                        onClick={() => onDelete(zn)}>Delete</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(zn: Zone) => (
          <tr key={zn.id}>
            <td className={strongBreak}>{zn.name.trim() || `Zone #${zn.id}`}</td>
            <td className={monoBreak}>{orDashSr(zn.external_id, "external ID not recorded yet")}</td>
            <td className={monoRight}>{nf.format(zn.splitter_count)}</td>
            <td className={monoRight}>{nf.format(zn.onu_count)}</td>
            <td className={`hidden ${monoRight} lg:table-cell`}>
              {coordText(zn.latitude, zn.longitude) ? <CoordPair lat={zn.latitude} lng={zn.longitude} /> : dashSr("coordinates not recorded yet")}
            </td>
            <td className="text-right">
              {isManager ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Edit ${labelOf(zn)}`} aria-haspopup="dialog" aria-expanded={editingId === zn.id} onClick={() => onEdit(zn)}>Edit</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={!!deleteBlock(zn)}
                          title={deleteBlock(zn)}
                          aria-label={deleteBlock(zn) ? `Delete ${labelOf(zn)} (${deleteBlock(zn)})` : `Delete ${labelOf(zn)}`}
                          aria-haspopup="dialog" aria-expanded={deletingId === zn.id}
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
      /* Footer ikut teredup selagi placeholder (putaran 318):
         hitungannya milik filter sebelumnya. */
      <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={all.length} unit="zone" totalNote={totalNote} busy={query.isPlaceholderData}>
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="Zone list pagination" />}
        </PageFooter>
      )}
    </>
  );
}
