/** Tab Splitter: filter + tabel daftar splitter (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar), kolom sekunder disembunyikan di bawah breakpoint
 *  (pola DESIGN §9 / Configured), dan kartu mobile memuat semua data. */
import { MagnifyingGlass, ShareNetwork } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { FilterStateNote, MetaSegments, MobileCard, SearchField, TableCard, UsageBar, cardActions, cardMetaFirst, cardMetaNext, cardTitle, cellSub, dashSr, filterInput, filterLabel, focusFirstVisible, orDashSr, rowActions, monoBreak, monoRight, mutedText, strongBreak } from "../../crud";
import { CoordPair, coordText, fmt1, splitterLabelOf, splitterTypeLabel, zoneLabelOf } from "../../data";
import { PageFooter, Pagination } from "../../ui/Pagination";
import { Button } from "../../ui/button";
import type { Splitter, Zone } from "../../../lib/api";
import { FilterBar } from "./FilterBar";
import type { OptionsState, TableQuery } from "./types";

export function SplitterTab({ labelOf, query, totalNote, zones, zonesState, q, serverQ, onQChange, zoneId, onZoneIdChange,
  page, onPageChange, isManager, emptyAction, addAction, onEdit, onDelete, deleteBlock, editingId, deletingId }: {
  /** Label identitas berkualifikasi zone dari halaman
      (putaran 325): nama splitter hanya unik per zone. */
  labelOf: (s: Splitter) => string;
  query: TableQuery<Splitter[]>;
  /** Kualifikasi footer saat daftar sumber terpotong (putaran 300). */
  totalNote?: string;
  zones: Zone[];
  /** Sebab hapus terhalang per splitter (ONU, turunan, preset),
      dihitung halaman dari daftar penuh (putaran 268). */
  deleteBlock: (s: Splitter) => string | undefined;
  /** Keadaan daftar zone: select yang hanya berisi All zones
   *  selama memuat atau gagal tidak boleh terbaca sebagai memang
   *  tidak ada zone (putaran 264, pola select filter Logs). */
  zonesState: OptionsState;
  q: string; onQChange: (v: string) => void;
  /** Istilah yang dijawab server (q berdebounce di alamat):
      vonis tersaring dinilai darinya, bukan ketikan mentah q,
      supaya jendela debounce tidak mengaku daftar kosong
      sungguhan (putaran 308, pola F307-1). */
  serverQ: string;
  zoneId: string; onZoneIdChange: (v: string) => void;
  /* Halaman hidup di alamat halaman Splitters (putaran 284). */
  page: number; onPageChange: (v: number) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  addAction?: ReactNode;
  onEdit: (s: Splitter) => void;
  onDelete: (s: Splitter) => void;
  /** Id baris yang drawer Edit / konfirmasi Delete-nya sedang
      terbuka di halaman, untuk aria-expanded pemicunya
      (putaran 374). */
  editingId: number | null;
  deletingId: number | null;
}) {
  // Daftar splitter bisa puluhan baris: terpaginasi 20 per halaman,
  // halaman kembali ke 1 setiap filter berubah.
  const PAGE_SIZE = 20;
  /* Halaman dari alamat: ganti saringan membuang parameter
     page di halaman, jadi tidak ada reset lokal. */
  const setPage = onPageChange;
  const all = query.data ?? [];
  const pages = Math.max(1, Math.ceil(all.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = all.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  /* Nota kapasitas ditahan selagi baris placeholder saringan
     sebelumnya tampil (putaran 322): tabel dan footernya sudah
     teredup busy, nota di atas tabel yang dinilai dari baris
     lama mengaku keadaan saringan baru. Daftar terpotong
     plafon tidak mengarang nota sebaliknya: nota hanya lahir
     dari baris termuat yang memang tanpa kapasitas. */
  const anyNoCapacity = !query.isPlaceholderData && all.some((s) => s.capacity === null);
  /* Nama zone dan induk yang tampil berkualifikasi bila
     senama (putaran 328, pola kolom OLT Speed Profile
     putaran 318): kolom Zone adalah pembeda visual baris
     splitter, tetapi dua zone senama milik pemilik berbeda
     tampil identik di kolom itu dan di segmen kartu.
     Zone di luar baris termuat daftar terpotong jatuh ke
     id-nya; induk dinilai dari baris termuat tab ini. */
  /* Nama zone/induk spasi-saja dinyatakan kosong (putaran 622):
     gerbang truthy lama menulis segmen "Zone"/"Parent" kosong
     di kartu mobile dan baris meta induk yatim, padahal kolom
     desktop lewat orDashSr sudah menilainya kosong. */
  /* Zone/induk ber-id tetapi namanya kosong dan barisnya di
     luar daftar termuat dinyatakan dari id-nya (putaran 648,
     pola PresetTab): null lama terbaca "no zone"/"no parent"
     padahal rujukannya ada. Nama payload ditampilkan hasil
     trim seperti label master lain. */
  const zoneDisplayOf = (s: Splitter): string | null => {
    if (s.zone_id === null) return s.zone_name?.trim() || null;
    const found = zones.find((zn) => zn.id === s.zone_id);
    if (found) return zoneLabelOf(zones, found, !!zonesState.truncated);
    const name = s.zone_name?.trim();
    return name ? (zonesState.truncated ? `${name} #${s.zone_id}` : name) : `Zone #${s.zone_id}`;
  };
  const parentDisplayOf = (s: Splitter): string | null => {
    if (s.parent_id === null) return s.parent_name?.trim() || null;
    const found = all.find((o) => o.id === s.parent_id);
    if (found) return splitterLabelOf(all, found);
    return s.parent_name?.trim() || `Splitter #${s.parent_id}`;
  };
  /* Induk dan koordinat yang ada di halaman ini, untuk baris
     kartu mobile (putaran 626, pola tab Zone putaran 618):
     dinilai per kolom dari baris termuat yang sama dengan yang
     dirender kartu dan tabel. */
  const hasParent = pageRows.some((s) => parentDisplayOf(s));
  const hasCoordinates = pageRows.some((s) => coordText(s.latitude, s.longitude));
  const filtering = serverQ.trim() !== "" || zoneId !== "";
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
                     placeholder="Search splitters…" ariaLabel="Search splitters…: Search splitters by name or external ID"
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
        {/* Plafon select 224px di sm sampai lg (putaran 536):
            flex-1 tanpa plafon mengambil 283px di lebar 640
            dan menyusutkan isian cari ke lantai min-w-36
            144px sampai placeholder-nya terpotong "Search :",
            padahal select-nya hanya berisi "All zones" dan
            nama zone pendek. Dengan plafon ini isian cari
            sekitar 203px di 640 dan 331px di 768; di bawah sm
            select tetap selebar baris kedua dan desktop lg ke
            atas tidak berubah. */}
        <span className="inline-flex flex-col max-lg:order-3 max-lg:min-w-0 max-lg:flex-1 max-lg:basis-40 sm:max-lg:max-w-56">
          <label className={filterLabel}>
            Zone
            <select value={zoneId} onChange={(e) => onZoneIdChange(e.target.value)}
                    aria-label="Zone filter" aria-describedby={zonesState.isPending || zonesState.error || zonesState.truncated ? "splitter-zone-note" : undefined} className={`${filterInput} w-full`}>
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
              {/* Opsi zone berkualifikasi external ID bila
                  namanya berulang antar-pemilik (putaran
                  325): dua opsi bernama sama tidak bisa
                  dibedakan saat memilih saringan. */}
              {zones.map((zn) => <option key={zn.id} value={zn.id}>{zoneLabelOf(zones, zn, !!zonesState.truncated)}</option>)}
            </select>
          </label>
          <FilterStateNote id="splitter-zone-note" loading={zonesState.isPending} error={zonesState.error} onRetry={zonesState.onRetry} retryBusy={zonesState.isFetching} label="zone" truncated={zonesState.truncated} />
        </span>
        {/* Reset ikut tampil selagi muat awal atau placeholder
            kosong berjalan dan pada galat muat awal tanpa data
            (putaran 577, pola ONU Types putaran 576): syarat
            lama hanya menampilkannya sesudah baris tiba, jadi
            di mobile select Zone selebar baris kedua 350px
            saat skeleton menyusut mendadak ke 236px begitu
            Reset 102px muncul di baris yang sama saat data
            tiba (terukur q=a 390px, keduanya y309), sedangkan
            galat awal tersaring hanya memegang Try Again
            tanpa jalan keluar satu klik dari filter aktif.
            Hasil kosong yang sudah tiba tetap hanya Reset
            empty state, tanpa duplikasi. */}
        {filtering && (all.length > 0 || query.isPending
          || (query.isPlaceholderData && !query.isError && all.length === 0)
          || (query.isError && !query.data)) && (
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
          { label: "Name", className: "w-[18%] xl:w-[16%] 2xl:w-[22%]" },
          { label: "External ID", className: "hidden w-[10%] xl:table-cell" },
          { label: "Type", className: "w-[7%]" },
          { label: "Parent", className: "hidden w-[7%] xl:table-cell" },
          /* Koordinat mulai xl 17% (putaran 300): pasangan
             19 karakter mono membungkus di 14% lg/xl; ruangnya
             dari Name dan Actions di xl, 2xl kembali 14% karena
             tabelnya cukup lebar. Di bawah xl koordinat tetap
             ada di kartu mobile. */
          { label: "Coordinates", className: "hidden w-[17%] text-right xl:table-cell 2xl:w-[14%]" },
          /* Penggunaan rata kanan seperti nilainya (UsageBar alignEnd):
             kepala rata kiri membuat angka "1 ONU" menggantung jauh
             dari judul kolomnya (tangkapan putaran 63). */
          /* Zone 14% di 2xl (13% xl) dari Usage: label zone
             berkualifikasi ("Kismantoro01 #146", putaran 328)
             turun baris di 11% desktop 1600px dan meninggikan
             barisnya, sedangkan Usage 15% longgar karena isinya
             bar min-w-28 plus hitungan pendek (putaran 440). */
          { label: "Usage", className: "w-[15%] text-right xl:w-[13%] 2xl:w-[12%]" }, { label: "Zone", className: "w-[11%] xl:w-[13%] 2xl:w-[14%]" },
          /* Aksi 18%: Ubah + Hapus sebaris butuh sekitar 155px; 11% lama
             membuat keduanya bertumpuk dan baris setinggi 110px.
             Di 2xl 14% (±190px) tetap menampung 155px itu. */
          { label: "Actions", className: "w-[18%] text-right xl:w-[17%] 2xl:w-[14%]" },
        ]}
        card={(s: Splitter) => (
          <MobileCard key={s.id}>
            {/* Judul kartu satu keluarga dengan kartu mobile lain
                (Configured, Unconfigured): 15px semibold, seberat
                sel utama tabel desktop halaman ini; font-medium
                14px lama membuat hierarki judul kartu Settings
                lebih lemah dari semua kartu mobile lain (putaran
                108). */}
            <p className={cardTitle}>{s.name.trim() || `Splitter #${s.id}`}</p>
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
                s.code?.trim() ? <span className="font-mono-num">{s.code}</span> : "no external ID",
                <span className="font-mono-num">{splitterTypeLabel(s.type)}</span>,
                /* Nama zone berlabel seperti segmen Parent di
                   kartu yang sama: nama tempat polos sesudah
                   kode tipe terbaca keterangan lokasi judul
                   splitter, bukan zone induknya. */
                zoneDisplayOf(s) ? `Zone ${zoneDisplayOf(s)}` : "no zone",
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
              Nama induk sans seperti kolom Induk desktop, hanya koordinat
              mono (putaran 88). Kosongnya dinyatakan per kolom hanya
              bila ada splitter lain di halaman ini yang terisi kolom
              itu (putaran 626, pola tab Zone putaran 618): kolom
              Parent dan Coordinates desktop selalu ada dengan strip
              per baris kosong, tetapi baris kartu lama hanya tampil
              bila salah satunya terisi sehingga splitter tanpa induk
              atau koordinat di daftar campuran terbaca belum
              diketahui, bukan memang belum tercatat. Halaman yang
              semuanya tanpa induk dan koordinat tidak ikut
              menyatakan ketiadaan yang tidak membedakan apa pun. */}
            {(hasParent || hasCoordinates) && (
              <p className={`${cardMetaNext} break-words`}>
                <MetaSegments segments={[
                  ...(hasParent ? [parentDisplayOf(s) ? `Parent ${parentDisplayOf(s)}` : "no parent"] : []),
                  ...(hasCoordinates ? [coordText(s.latitude, s.longitude) ? <span className="font-mono-num"><CoordPair lat={s.latitude} lng={s.longitude} /></span> : "no coordinates"] : []),
                ]} />
              </p>
            )}
            {isManager && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${labelOf(s)}`} aria-haspopup="dialog" aria-expanded={editingId === s.id} onClick={() => onEdit(s)}>Edit</Button>
                <Button size="sm" variant="danger" className="w-full" blocked={!!deleteBlock(s)}
                        title={deleteBlock(s)}
                        aria-label={deleteBlock(s) ? `Delete ${labelOf(s)} (${deleteBlock(s)})` : `Delete ${labelOf(s)}`}
                        aria-haspopup="dialog" aria-expanded={deletingId === s.id}
                        onClick={() => onDelete(s)}>Delete</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(s: Splitter) => (
          <tr key={s.id}>
            <td>
              <span className={`block ${strongBreak}`}>{s.name.trim() || `Splitter #${s.id}`}</span>
              {s.insertion_loss_db != null && (
                <span className={`${cellSub} whitespace-nowrap`}>attenuation <span className="font-mono-num">{fmt1(s.insertion_loss_db)}</span> dB</span>
              )}
            </td>
            <td className={`hidden ${monoBreak} xl:table-cell`}>{orDashSr(s.code, "code not recorded yet")}</td>
            {/* Kode tipe mono seperti segmen kartu mobile halaman ini
                (putaran 100): sans desktop membuat ODP/ODC terbaca
                kata, padahal ia kode jenis splitter. */}
            <td className="font-mono-num">{splitterTypeLabel(s.type)}</td>
            <td className="hidden break-words xl:table-cell">{orDashSr(parentDisplayOf(s), "no parent")}</td>
            <td className={`hidden ${monoRight} xl:table-cell`}>
              {coordText(s.latitude, s.longitude) ? <CoordPair lat={s.latitude} lng={s.longitude} /> : dashSr("coordinates not recorded yet")}
            </td>
            <td>
              <UsageBar used={s.onu_count} capacity={s.capacity} alignEnd />
            </td>
            <td className="break-words">{orDashSr(zoneDisplayOf(s), "no zone")}</td>
            <td className="text-right">
              {isManager ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Edit ${labelOf(s)}`} aria-haspopup="dialog" aria-expanded={editingId === s.id} onClick={() => onEdit(s)}>Edit</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={!!deleteBlock(s)}
                          title={deleteBlock(s)}
                          aria-label={deleteBlock(s) ? `Delete ${labelOf(s)} (${deleteBlock(s)})` : `Delete ${labelOf(s)}`}
                          aria-haspopup="dialog" aria-expanded={deletingId === s.id}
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
      /* Footer ikut teredup selagi placeholder (putaran 318):
         hitungannya milik filter sebelumnya. */
      <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={all.length} unit="splitter" totalNote={totalNote} busy={query.isPlaceholderData}>
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="Splitter list pagination" />}
        </PageFooter>
      )}
    </>
  );
}
