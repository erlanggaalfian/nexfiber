/** Tab Splitter: filter + tabel daftar splitter (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar), kolom sekunder disembunyikan di bawah breakpoint
 *  (pola DESIGN §9 / Configured), dan kartu mobile memuat semua data. */
import { MagnifyingGlass, ShareNetwork } from "@phosphor-icons/react";
import { useEffect, useState, type ReactNode } from "react";
import { FilterStateNote, MetaSegments, MobileCard, SearchField, TableCard, UsageBar, cardActions, cardMetaFirst, cardMetaNext, cardTitle, cellSub, dashSr, filterInput, filterLabel, focusFirstVisible, orDashSr, rowActions, monoBreak, monoRight, mutedText, strongBreak } from "../../crud";
import { CoordPair, coordText, fmt1 } from "../../data";
import { PageFooter, Pagination } from "../../ui/Pagination";
import { Button } from "../../ui/button";
import type { Splitter, Zone } from "../../../lib/api";
import { FilterBar } from "./FilterBar";
import type { OptionsState, TableQuery } from "./types";

export function SplitterTab({ query, zones, zonesState, q, onQChange, zoneId, onZoneIdChange,
  isManager, emptyAction, addAction, onEdit, onDelete, deleteBlock }: {
  query: TableQuery<Splitter[]>;
  zones: Zone[];
  /** Sebab hapus terhalang per splitter (ONU, turunan, preset),
      dihitung halaman dari daftar penuh (putaran 268). */
  deleteBlock: (s: Splitter) => string | undefined;
  /** Keadaan daftar zone: select yang hanya berisi All zones
   *  selama memuat atau gagal tidak boleh terbaca sebagai memang
   *  tidak ada zone (putaran 264, pola select filter Logs). */
  zonesState: OptionsState;
  q: string; onQChange: (v: string) => void;
  zoneId: string; onZoneIdChange: (v: string) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  addAction?: ReactNode;
  onEdit: (s: Splitter) => void;
  onDelete: (s: Splitter) => void;
}) {
  // Daftar splitter bisa puluhan baris: terpaginasi 20 per halaman,
  // halaman kembali ke 1 setiap filter berubah.
  const PAGE_SIZE = 20;
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [q, zoneId]);
  const all = query.data ?? [];
  const pages = Math.max(1, Math.ceil(all.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = all.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  const anyNoCapacity = all.some((s) => s.capacity === null);
  const filtering = q.trim() !== "" || zoneId !== "";
  /* Satu handler Reset filter untuk FilterBar dan keadaan kosong. */
  const resetFilters = () => {
    onQChange(""); onZoneIdChange("");
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };
  return (
    <>
      <FilterBar addAction={addAction}>
        {/* Tanpa min-w-52 bawaan: di FilterBar mobile isian cari
            berbagi baris dengan tombol Tambah, lebar minimum itu
            mendorong tombolnya ke baris kedua. min-w-36 di bawah lg
            adalah lantai lebarnya: flex-1 ber-basis 0 tanpa lantai
            membuat isian cari menyusut sampai hanya ikonnya yang
            terlihat saat select zone ikut berebut baris yang sama
            (tangkapan putaran 134: kotak cari ±64px, placeholder
            hilang, label select terpotong "Semua :"). */}
        {/* Batas q backend /splitters 200 karakter (putaran 272). */}
        <SearchField value={q} onChange={onQChange} maxLength={200}
                     placeholder="Search splitters…" ariaLabel="Search splitters"
                     wrapperClassName="relative flex-1 max-lg:min-w-36 sm:max-w-sm" />
        {/* Di mobile select zone dan Reset berbagi baris kedua
            bilah lengket (select flex-1, Reset sesudahnya dalam
            DOM): Reset baris sendiri lama membuat bilah lengket
            tiga baris sekitar 172px menutupi seperlima viewport
            ponsel (putaran 124). basis-40 memberi select lebar
            hipotetis 160px sehingga ia benar-benar membungkus ke
            baris kedua: flex-1 ber-basis 0 tidak pernah membungkus
            dan order-3 saja tidak cukup memindahkannya. */}
        {/* Label terlihat di atas select (putaran 140): select
            ber-aria-label saja tampil anonim sesudah zone dipilih
            ("Boyolali" tanpa nama kontrolnya), pola yang sama
            dengan select bilah alat Logs, Users, ONU Types, dan
            Unconfigured. Kelas order dan basis mobile pindah ke
            label pembungkusnya; select selebar pembungkusnya
            supaya lebar hipotetis 160px tetap memindahkannya ke
            baris kedua bilah lengket. */}
        {/* Pembungkus kolom setoken select OLT Unconfigured: nota
            keadaan daftar zone tinggal di bawah select-nya dan
            terhubung aria-describedby, kelas order/basis mobile
            pindah ke pembungkusnya (putaran 264). */}
        <span className="inline-flex flex-col max-lg:order-3 max-lg:min-w-0 max-lg:flex-1 max-lg:basis-40">
          <label className={filterLabel}>
            Zone
            <select value={zoneId} onChange={(e) => onZoneIdChange(e.target.value)}
                    aria-label="Zone filter" aria-describedby={zonesState.isPending || zonesState.error ? "splitter-zone-note" : undefined} className={`${filterInput} w-full`}>
              <option value="">All zones</option>
              {/* Zone terpilih yang hilang dari daftar (terhapus
                  lewat tab Zone selagi filter aktif) tetap tampil
                  sebagai opsi cadangan: tanpa ini select mengaku
                  "All zones" padahal daftar di bawahnya masih
                  tersaring zone itu (pola opsi cadangan filter
                  Logs putaran 128). Labelnya menyebut keadaan
                  memuatnya selama daftar belum tiba (putaran 264). */}
              {zoneId !== "" && !zones.some((zn) => String(zn.id) === zoneId) && (
                <option value={zoneId}>{zonesState.isPending ? `Loading zone (id ${zoneId})` : `Saved zone (id ${zoneId})`}</option>
              )}
              {zones.map((zn) => <option key={zn.id} value={zn.id}>{zn.name}</option>)}
            </select>
          </label>
          <FilterStateNote id="splitter-zone-note" loading={zonesState.isPending} error={zonesState.error} onRetry={zonesState.onRetry} retryBusy={zonesState.isFetching} label="zone" />
        </span>
        {filtering && all.length > 0 && (
          <Button variant="quiet" className="max-lg:order-3 max-lg:shrink-0" onClick={resetFilters}>Reset filters</Button>
        )}
      </FilterBar>
      {anyNoCapacity && (
        /* mb-6: ritme antar bagian 24px seperti banner dan nota
           rute fokus lain; mb-3 lama menempelkan catatan ini
           8px lebih rapat ke kartu tabel (putaran 122, angka
           putaran 168). */
        <p className={`mb-6 ${mutedText}`}>
          Some splitters do not have capacity yet. Set the ratio via Edit so the usage bar is shown.
        </p>
      )}
      <TableCard
        caption="Splitter list"
        /* Baris bertombol aksi sm 40px hanya untuk manager
           (pitch 67px). Baris baca-saja tipikalnya satu baris
           teks (pitch 47px): subbaris attenuation hanya tampil
           bila insertion_loss_db terisi, dan tangkapan
           sebelum putaran 160 menunjukkan 0 dari 12 baris
           memilikinya, jadi bar 63px lama melebihkan
           skeleton baca-saja 20px per baris. Diikat peran
           seperti tab Zone (putaran 160; satu bar 63px
           putaran 116/148 mengasumsikan subbaris attenuation
           selalu ada). */
        tallRows={isManager}
        skeletonRowClass={isManager ? "h-[63px]" : "h-[43px]"}
        /* Kartu mobile manager terukur 172px (putaran 156,
           penggunaan leading-relaxed dan blok aksi mt-4
           putaran 170):
           bantalan 42 + judul 21 + meta 28 + penggunaan 21 +
           dua tombol 60; tanpa aksi 112px. Nilai lama 200px
           membuat daftar menyusut 34px per kartu saat data
           tiba. */
        cardSkeletonHeight={isManager ? 172 : 112}
        query={{ ...query, data: pageRows }}
        loadingText="Loading splitters…"
        empty={filtering ? "No splitters match these filters." : "No splitters yet."}
        emptyIcon={filtering ? <MagnifyingGlass size={22} aria-hidden /> : <ShareNetwork size={22} aria-hidden />}
        emptyAction={filtering
          ? <Button variant="fiber" onClick={resetFilters}>Reset filters</Button>
          : emptyAction}
        columns={[
          /* Nama 22% di 2xl (putaran 104): nama splitter panjang
             ("NGD-01C1208-Barat Lapangan Voly") membungkus dua baris
             di 18% layar lebar dan meninggikan barisnya; ruangnya
             dari Aksi di bawah, pola penyeimbangan 2xl yang sama
             dengan User Management dan Speed Profile. */
          { label: "Name", className: "w-[18%] 2xl:w-[22%]" },
          { label: "External ID", className: "hidden w-[10%] xl:table-cell" },
          { label: "Type", className: "w-[7%]" },
          { label: "Parent", className: "hidden w-[7%] xl:table-cell" },
          /* Koordinat 14%: pasangan lintang/bujur lima desimal muat
             satu baris di desktop, tidak pecah dua/tiga baris. */
          { label: "Coordinates", className: "hidden w-[14%] text-right lg:table-cell" },
          /* Penggunaan rata kanan seperti nilainya (UsageBar alignEnd):
             kepala rata kiri membuat angka "1 ONU" menggantung jauh
             dari judul kolomnya (tangkapan putaran 63). */
          { label: "Usage", className: "w-[15%] text-right" }, { label: "Zone", className: "w-[11%]" },
          /* Aksi 18%: Ubah + Hapus sebaris butuh sekitar 155px; 11% lama
             membuat keduanya bertumpuk dan baris setinggi 110px.
             Di 2xl 14% (±190px) tetap menampung 155px itu. */
          { label: "Actions", className: "w-[18%] text-right 2xl:w-[14%]" },
        ]}
        card={(s: Splitter) => (
          <MobileCard key={s.id}>
            {/* Judul kartu satu keluarga dengan kartu mobile lain
                (Configured, Unconfigured): 15px semibold, seberat
                sel utama tabel desktop halaman ini; font-medium
                14px lama membuat hierarki judul kartu Settings
                lebih lemah dari semua kartu mobile lain (putaran
                108). */}
            <p className={cardTitle}>{s.name}</p>
            {/* Meta membungkus penuh: di sentuhan tidak ada tooltip
                untuk memulihkan teks yang terpotong elipsis. */}
            {/* Zone kosong dinyatakan "tanpa zone" seperti kolom Zone
                desktop yang menampilkan strip: segmen yang hilang
                terbaca belum diketahui. */}
            {/* Kode mono, nama dan kata sans per segmen: pembungkus
                mono lama ikut memono-kan nama zone dan frasa tanpa
                ID eksternal/tanpa zone (putaran 88). */}
            <p className={`${cardMetaFirst} break-words`}>
              <MetaSegments segments={[
                s.code ? <span className="font-mono-num">{s.code}</span> : "no external ID",
                <span className="font-mono-num">{s.type.toUpperCase()}</span>,
                /* Nama zone berlabel seperti segmen Parent di
                   kartu yang sama: nama tempat polos sesudah
                   kode tipe terbaca keterangan lokasi judul
                   splitter, bukan zone induknya. */
                s.zone_name ? `Zone ${s.zone_name}` : "no zone",
                /* Satuan dB sans di luar span mono, satu bahasa
                   dengan dBm OpticalBadge (putaran 164). */
                ...(s.insertion_loss_db != null ? [<span className="whitespace-nowrap">attenuation <span className="font-mono-num">{fmt1(s.insertion_loss_db)}</span> dB</span>] : []),
              ]} />
            </p>
            <p className={cardMetaNext}>
              <UsageBar used={s.onu_count} capacity={s.capacity} />
            </p>
            {/* Baris ke-4 (di luar maks 3 baris DESIGN §12.10): Induk +
              Koordinat tidak punya halaman detail baca-saja di halaman ini
              (drawer edit hanya untuk manager), jadi kartu adalah satu-satunya
              jalan bagi peran baca-saja untuk mencapai kedua data itu.
              Baris hanya tampil bila salah satunya terisi: "Induk — · —"
              berulang di semua kartu hanya menambah keramaian. Nama
              induk sans seperti kolom Induk desktop, hanya koordinat
              mono (putaran 88). */}
            {(s.parent_name || (s.latitude != null && s.longitude != null)) && (
              <p className={`${cardMetaNext} break-words`}>
                <MetaSegments segments={[
                  ...(s.parent_name ? [`Parent ${s.parent_name}`] : []),
                  ...(s.latitude != null && s.longitude != null ? [<span className="font-mono-num"><CoordPair lat={s.latitude} lng={s.longitude} /></span>] : []),
                ]} />
              </p>
            )}
            {isManager && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${s.name}`} onClick={() => onEdit(s)}>Edit</Button>
                <Button size="sm" variant="danger" className="w-full" blocked={!!deleteBlock(s)}
                        title={deleteBlock(s)}
                        aria-label={deleteBlock(s) ? `Delete ${s.name} (${deleteBlock(s)})` : `Delete ${s.name}`}
                        onClick={() => onDelete(s)}>Delete</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(s: Splitter) => (
          <tr key={s.id}>
            <td>
              <span className={`block ${strongBreak}`}>{s.name}</span>
              {s.insertion_loss_db != null && (
                <span className={`${cellSub} whitespace-nowrap`}>attenuation <span className="font-mono-num">{fmt1(s.insertion_loss_db)}</span> dB</span>
              )}
            </td>
            <td className={`hidden ${monoBreak} xl:table-cell`}>{orDashSr(s.code, "code not recorded yet")}</td>
            {/* Kode tipe mono seperti segmen kartu mobile halaman ini
                (putaran 100): sans desktop membuat ODP/ODC terbaca
                kata, padahal ia kode jenis splitter. */}
            <td className="font-mono-num">{s.type.toUpperCase()}</td>
            <td className="hidden break-words xl:table-cell">{orDashSr(s.parent_name, "no parent")}</td>
            <td className={`hidden ${monoRight} lg:table-cell`}>
              {coordText(s.latitude, s.longitude) ? <CoordPair lat={s.latitude} lng={s.longitude} /> : dashSr("coordinates not recorded yet")}
            </td>
            <td>
              <UsageBar used={s.onu_count} capacity={s.capacity} alignEnd />
            </td>
            <td className="break-words">{orDashSr(s.zone_name, "no zone")}</td>
            <td className="text-right">
              {isManager ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Edit ${s.name}`} onClick={() => onEdit(s)}>Edit</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={!!deleteBlock(s)}
                          title={deleteBlock(s)}
                          aria-label={deleteBlock(s) ? `Delete ${s.name} (${deleteBlock(s)})` : `Delete ${s.name}`}
                          onClick={() => onDelete(s)}>Delete</Button>
                </div>
              ) : dashSr("no actions")}
            </td>
          </tr>
        )}
      />
      {/* Footer hitungan tampil juga untuk satu halaman: pencarian
          satu halaman tetap mengumumkan jumlah hasilnya. */}
      {query.data !== undefined && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={all.length} unit="splitter">
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="Splitter list pagination" />}
        </PageFooter>
      )}
    </>
  );
}
