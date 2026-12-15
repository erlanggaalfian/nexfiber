/** Tab Preset: filter + tabel daftar preset ONU (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar); kolom Mode disembunyikan di bawah lg (pola DESIGN §9).
 *  Download/Upload sengaja TIDAK disembunyikan: keduanya data penentu preset
 *  dan tabel sudah muat dari lg ke atas bila Mode disembunyikan; di bawah lg
 *  keduanya tetap ada di kartu mobile. */
import { MagnifyingGlass, SlidersHorizontal } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { FilterStateNote, MetaSegments, retryRestoringFocus, MobileCard, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, cardTitle, cellSub, dashSr, focusFirstVisible, orDashSr, rowActions, monoRight, strongBreak } from "../../crud";
import { MasterListNote, NoticeBanner, ProfileSpeed, nf, pluralUnit, profileSpeedRedundant, splitterLabelOf, zoneLabelOf, kindIs } from "../../data";
import { onuLabel, wanLabel } from "../../onu/detail/shared";
import { PageFooter, Pagination } from "../../ui/Pagination";
import { Button } from "../../ui/button";
import { apiList, type OnuPreset, type OnuType, type SpeedProfile, type Splitter, type Zone } from "../../../lib/api";
import { cleanProfileName } from "../../../lib/profileName";
import { FilterBar } from "./FilterBar";
import type { OptionsState, TableQuery } from "./types";

export function PresetTab({ labelOf, query, totalNote, onuTypes, typesState, zones, splitters, zonesTruncated, splittersTruncated, q, serverQ, onQChange, page, onPageChange, isManager, emptyAction, addAction,
  onEdit, onDelete, editingId, deletingId }: {
  /** Label identitas berkualifikasi tipe dari halaman
      (putaran 325): nama preset hanya unik per pemilik. */
  labelOf: (p: OnuPreset) => string;
  query: TableQuery<OnuPreset[]>;
  /** Kualifikasi footer saat daftar sumber terpotong (putaran 300). */
  totalNote?: string;
  onuTypes: OnuType[];
  /** Keadaan daftar tipe: sebelum tiba nama tipe belum diketahui,
   *  dan bila gagal dimuat ia tidak boleh terbaca "Memuat…"
   *  selamanya (putaran 124). */
  typesState: OptionsState;
  /* Daftar penuh zone dan splitter halaman untuk menyebut
     ikatan lokasi preset di daftarnya (putaran 605): preset
     membawa zone_id dan splitter_id yang dipakai Authorize,
     tetapi daftar lama tidak menyebut keduanya di desktop
     maupun mobile, jadi operator harus membuka Edit satu
     per satu untuk tahu preset ini mengarah ke mana. */
  zones: Zone[];
  splitters: Splitter[];
  zonesTruncated?: boolean;
  splittersTruncated?: boolean;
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
  onEdit: (p: OnuPreset) => void;
  onDelete: (p: OnuPreset) => void;
  /** Id baris yang drawer Edit / konfirmasi Delete-nya sedang
      terbuka di halaman, untuk aria-expanded pemicunya
      (putaran 374). */
  editingId: number | null;
  deletingId: number | null;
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
  const searching = serverQ.trim() !== "";
  /* Satu handler Hapus pencarian untuk FilterBar dan keadaan kosong. */
  const clearSearch = () => {
    onQChange("");
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };
  // Label mode dari sumber bersama Detail ONU: nilai mentah routing/webpage
  // tidak tampil apa adanya ke operator.
  // Mode WAN tidak berlaku saat Bridging (Authorize mengirim null),
  // jadi labelnya tidak ikut ditampilkan untuk preset Bridging.
  /* Mode desktop bersegmen seperti kartu mobile: pemisah teks lepas
     lama dibunyikan pembaca layar dan bisa menggantung di ujung
     baris sel sempit (putaran 88). Mode tak dikenal tampil Dash
     redup bersama, bukan strip polos sewarna tinta yang terbaca
     seperti nilai mode terisi (putaran 154). */
  const modeText = (p: OnuPreset) => (
    <MetaSegments segments={[
      onuLabel(p.onu_mode) ?? dashSr("ONU mode not read yet"),
      ...(p.onu_mode === "bridging" ? [] : [wanLabel(p.wan_mode) ?? dashSr("WAN mode not read yet")]),
    ]} />
  );
  const typeName = (p: OnuPreset) =>
    onuTypes.find((t) => t.id === p.onu_type_id)?.name
    ?? (typesState.isPending ? "Loading…" : typesState.error ? "Type not loaded yet" : "—");
  const typeFound = (p: OnuPreset) => onuTypes.some((t) => t.id === p.onu_type_id);
  /* Tipe di luar baris termuat katalog terpotong bukan
     "tidak ditemukan" (putaran 306): stripnya sama, tetapi
     salinan sr-only-nya menyebut sebab yang benar, dan
     nota daftar tidak lengkap di atas tabel menyatakan
     nama di luar baris termuat tidak tampil. */
  const typeCell = (p: OnuPreset) => typeName(p) === "—"
    ? dashSr(typesState.truncated ? "type name beyond the loaded rows" : "type not found")
    : typeFound(p) ? <span className="font-mono-num">{typeName(p)}</span> : typeName(p);
  /* Segmen lokasi preset (putaran 605): label berkualifikasi
     yang sama dengan aria aksi tab Zone dan Splitter, karena
     nama zone hanya unik per pemilik dan nama splitter hanya
     unik per zone. Id yang barisnya di luar daftar termuat
     dinyatakan apa adanya sebagai Zone #id atau Splitter #id,
     bukan disembunyikan seolah preset tidak terikat. Ikatan
     kosong tidak menulis segmen, seperti VLAN kosong di
     kartu mobile. Satu helper untuk kartu mobile dan
     sub-baris nama desktop supaya keduanya tidak menyimpang. */
  const locationSegments = (p: OnuPreset): string[] => {
    const zone = p.zone_id != null ? zones.find((zn) => zn.id === p.zone_id) : undefined;
    const splitter = p.splitter_id != null ? splitters.find((s) => s.id === p.splitter_id) : undefined;
    return [
      ...(p.zone_id != null ? [`Zone ${zone ? zoneLabelOf(zones, zone, !!zonesTruncated) : `#${p.zone_id}`}`] : []),
      ...(p.splitter_id != null ? [`Splitter ${splitter ? splitterLabelOf(splitters, splitter, !!splittersTruncated) : `#${p.splitter_id}`}`] : []),
    ];
  };
  // Speed profil ikut tampil di samping namanya, sama seperti pilihan
  // di drawer preset: nama profil saja tidak menyebut lajunya. Query yang
  // sama dengan drawer (kunci ["speed-profiles", "all"]) supaya tidak ada
  // pengambilan ganda.
  const profiles = useQuery({
    queryKey: ["speed-profiles", "all"],
    queryFn: () => apiList<SpeedProfile>("/api/speed-profiles"),
  });
  const profileText = (name: string | null, direction: "download" | "upload") => {
    if (!name?.trim()) return dashSr("no profile");
    /* Pencocokan lewat nama bersih seperti backend dan drawer:
       nama warisan beda huruf/sufiks lama kehilangan sufiks
       lajunya. Nama bersih yang cocok ke beberapa laju berbeda
       (ember OLT lain) tampil tanpa sufiks: laju pertama belum
       tentu yang cocok saat preset dipakai (putaran 272). */
    const cleaned = (cleanProfileName(name) ?? name).toLowerCase();
    const hits = (profiles.data?.items ?? []).filter((p) => kindIs(p.direction, direction)
      && (cleanProfileName(p.name) ?? p.name).toLowerCase() === cleaned);
    const speeds = new Set(hits.map((p) => p.speed_kbps));
    /* Keunikan laju dari daftar terpotong belum terbukti
       (putaran 306): profil senama berlaju lain bisa ada
       di luar baris termuat, jadi sufiks laju ditahan dan
       nama profil tampil polos seperti keadaan ambigu. */
    const hit = speeds.size === 1 && !profiles.data?.truncated ? hits[0] : undefined;
    /* Nama profil sans, laju ProfileSpeed bersama (angka mono,
       satuan sans; string laju utuh bermono lama ikut memono-kan
       satuan Mbps, putaran 164), pemisah tidak dibunyikan pembaca
       layar (putaran 88). nbsp sebelum titik (putaran 152): spasi
       biasa membiarkan "·" membuka baris bungkus di sel profil
       sempit. */
    return hit && !profileSpeedRedundant(name, hit.speed_kbps)
      ? <>{name}<span className="text-muted"><span aria-hidden>{"\u00A0·"}</span> <ProfileSpeed kbps={hit.speed_kbps} /></span></>
      : name;
  };
  return (
    <>
      <FilterBar addAction={addAction}>
        {/* Lantai min-w-36 di bawah lg seperti tab Splitter:
            tanpa lantai, flex-1 ber-basis 0 menyusutkan isian
            cari sampai placeholder-nya hilang saat tombol Hapus
            pencarian ikut berebut baris (putaran 134). */}
        <SearchField value={q} onChange={onQChange} maxLength={200}
                     placeholder="Search presets…" ariaLabel="Search presets…: Search presets by name"
                     wrapperClassName="relative flex-1 max-lg:min-w-36 sm:max-w-sm" />
        {/* Reset di FilterBar saat pencarian aktif dan hasil tidak
            kosong, pola Configured dan Unconfigured (putaran
            122); di mobile baris sendiri sesudah cari + Tambah
            (order-4) supaya isian cari tidak menyempit.
            Clear ikut tampil selagi muat awal tersaring,
            placeholder kosong berjalan, dan galat awal tanpa
            data (putaran 579, pola tab Splitter 577 dan tab
            Zone): syarat lama hanya menampilkannya sesudah
            baris tiba, jadi baris Clear mobile 44px beserta
            celahnya muncul mendadak dan mendorong kartu
            pertama turun sekitar 60px saat hasil tiba
            (skeleton terukur mulai y302 pada q_preset=a
            390px, sama seperti tab Zone yang kartunya
            terdorong y302 ke y362), sedangkan galat awal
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
      {/* Sufiks laju profil hilang bila daftar profil gagal dimuat:
          nyatakan, jangan biarkan nama profil tampil seolah lengkap. */}
      {/* Daftar tipe terpotong: nama tipe preset di luar baris
          termuat tampil strip, bukan nama lengkap (putaran 286). */}
      {typesState.truncated && (
        <MasterListNote list={{ items: onuTypes, total: typesState.truncated.total }} noun="ONU types" hint="Type names beyond the loaded rows are not shown." className="mb-6" />
      )}
      <MasterListNote list={profiles.data} noun="speed profiles" hint="Speeds beyond the loaded rows are not shown." className="mb-6" />
      {/* Sufiks laju muncul sesudah daftar profil tiba: keadaan
          memuatnya dinyatakan supaya nama profil polos sesaat
          tidak terbaca lengkap (putaran 300). */}
      {profiles.isPending && (
        <div className="mb-6">
          <FilterStateNote loading label="Speed profile" />
        </div>
      )}
      {/* Try Again kedua banner yang berhasil melepas bannernya
          bersama tombol terfokus, fokus jatuh ke body; pulihkan
          ke kontrol pertama section/main lewat helper bersama
          (putaran 521). */}
      {typesState.error && (
        <NoticeBanner tone="down" flex className="mb-6">
          Failed to load the ONU type list, type names in the table are not shown yet.
          <Button size="sm" variant="secondary" aria-label="Try Again loading the ONU type list" onClick={(e) => void retryRestoringFocus(() => typesState.onRetry(), e.currentTarget.closest("section, main"))} busy={typesState.isFetching}>Try Again</Button>
        </NoticeBanner>
      )}
      {profiles.isError && (
        /* Banner galat satu keluarga dengan banner nota rute fokus
           lain (kotak tinted semibold, jarak antar bagian 24px):
           teks merah polos mb-3 lama terbaca catatan kaki dan
           menempel ke kartu tabel, padahal ini alert yang
           menyatakan data di tabel belum lengkap (putaran 110). */
        <NoticeBanner tone="down" flex className="mb-6">
          Failed to load the speed profile list, speeds next to profile names are not shown yet.
          <Button size="sm" variant="secondary" aria-label="Try Again loading the speed profile list" onClick={(e) => void retryRestoringFocus(() => profiles.refetch(), e.currentTarget.closest("section, main"))} busy={profiles.isFetching}>Try Again</Button>
        </NoticeBanner>
      )}
      <TableCard
        caption="Preset list"
        /* Baris bertombol aksi sm 40px hanya untuk manager
           (pitch 67px, bar 63px di semua lebar). Baris
           baca-saja: sel Mode/profil membungkus dua baris di
           bawah 2xl (pitch 67px), tetapi di 2xl kolomnya
           cukup lebar untuk satu baris sehingga pitch-nya
           turun ke dua baris nama+subbaris 63px (bar 59px);
           satu bar 63px lama melebihkan skeleton baca-saja
           4px per baris di 2xl (putaran 177). */
        tallRows
        skeletonRowClass={isManager ? "h-[63px]" : "h-[63px] 2xl:h-[59px]"}
        /* Kartu mobile manager: bantalan 42 + judul 21 + dua
           meta 52 + dua tombol 60 (blok aksi mt-4 putaran 170)
           = 175px; tanpa aksi 115px
           (putaran 156: daftar preset produksi kosong saat
           diukur, jadi tinggi dihitung dari token kartu yang
           sama dengan tab Splitter dan Zone terukur 166px;
           nilai lama 192px tidak punya dasar hitungan). */
        cardSkeletonHeight={isManager ? 175 : 115}
        query={{ ...query, data: pageRows }}
        loadingText="Loading presets…"
        empty={searching ? "No presets match the search." : "No presets yet."}
        emptyIcon={searching ? <MagnifyingGlass size={22} aria-hidden /> : <SlidersHorizontal size={22} aria-hidden />}
        emptyAction={searching
          ? <Button variant="fiber" onClick={clearSearch}>Clear search</Button>
          : emptyAction}
        columns={[
          { label: "Name", className: "w-[16%]" }, { label: "ONU Type", className: "w-[14%]" },
          { label: "VLAN", className: "w-[7%] text-right" }, { label: "Download", className: "w-[16%]" },
          { label: "Upload", className: "w-[16%]" }, { label: "Mode", className: "hidden w-[13%] lg:table-cell" },
          /* Aksi 18% seperti tab Splitter: Ubah + Hapus sebaris. */
          { label: "Actions", className: "w-[18%] text-right" },
        ]}
        card={(p) => (
          <MobileCard key={p.id}>
            <p className={cardTitle}>{p.name.trim() || `Preset #${p.id}`}</p>
            {/* Meta membungkus penuh: di sentuhan tidak ada tooltip
                untuk memulihkan teks yang terpotong elipsis. */}
            <p className={`${cardMetaFirst} break-words`}>
              <MetaSegments segments={[
                /* Nama tipe kode mono seperti kolom desktop; keadaan
                   memuat/kosong kata sans (putaran 88). */
                /* Tipe tidak ditemukan di katalog tampil strip
                   bersalinan sr-only (putaran 210): strip polos
                   lama di kartu ini tidak menyebut sebabnya,
                   sedangkan desktop sudah memakai strip bersama. */
                typeCell(p),
                /* VLAN kosong dinyatakan seperti sel desktop
                   (strip no VLAN yet): segmen yang hilang di
                   kartu terbaca belum diketahui, bukan memang
                   belum ada VLAN (putaran 611). */
                p.vlan != null ? <span className="whitespace-nowrap">VLAN <span className="font-mono-num">{p.vlan}</span></span> : "no VLAN yet",
                ...locationSegments(p),
                ...(p.onu_count > 0 ? [<span className="whitespace-nowrap">ONU <span className="font-mono-num">{nf.format(p.onu_count)}</span></span>] : []),
              ]} />
            </p>
            {/* Segmen profil kosong dilewati: preset tanpa profil
                tidak menulis "— / —" yang terbaca seperti data, dan
                pemisah "/" hanya muncul bila kedua arah terisi.
                Preset tanpa profil dua-duanya dinyatakan "Tanpa
                profil", bukan hanya mode yang menggantung. Profil
                dan mode bersegmen MetaSegments: pemisah tidak
                menggantung dan label mode tidak patah di tengah. */}
            <p className={cardMetaNext}>
              <MetaSegments segments={[
                (p.download_profile?.trim() || p.upload_profile?.trim()) ? (
                  <>
                    {Boolean(p.download_profile?.trim()) && profileText(p.download_profile, "download")}
                    {/* nbsp sebelum garis miring: pemisah tidak membuka baris bungkus segmen (putaran 152) */}
                    {p.download_profile?.trim() && p.upload_profile?.trim() ? "\u00A0/ " : null}
                    {Boolean(p.upload_profile?.trim()) && profileText(p.upload_profile, "upload")}
                  </>
                ) : "No profile",
                onuLabel(p.onu_mode) ?? dashSr("ONU mode not read yet"),
                ...(p.onu_mode === "bridging" ? [] : [wanLabel(p.wan_mode) ?? dashSr("WAN mode not read yet")]),
              ]} />
            </p>
            {isManager && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${labelOf(p)}`} aria-haspopup="dialog" aria-expanded={editingId === p.id} onClick={() => onEdit(p)}>Edit</Button>
                <Button size="sm" variant="danger" className="w-full" blocked={p.onu_count > 0}
                        title={p.onu_count > 0 ? `Used by ${nf.format(p.onu_count)} ${pluralUnit("ONU", p.onu_count)}, cannot be deleted` : undefined}
                        aria-label={p.onu_count > 0 ? `Delete ${labelOf(p)} (used by ${nf.format(p.onu_count)} ${pluralUnit("ONU", p.onu_count)}, cannot be deleted)` : `Delete ${labelOf(p)}`}
                        aria-haspopup="dialog" aria-expanded={deletingId === p.id}
                        onClick={() => onDelete(p)}>Delete</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(p) => (
          <tr key={p.id}>
            <td>
              <span className={`block ${strongBreak}`}>{p.name.trim() || `Preset #${p.id}`}</span>
              {/* Ikatan lokasi sebagai sub-baris nama, bukan kolom
                  baru yang menggeser lebar semua kolom lain
                  (putaran 605): segmen yang sama dengan kartu
                  mobile dari locationSegments. */}
              {locationSegments(p).length > 0 && (
                <span className={`${cellSub} break-words`}><MetaSegments segments={locationSegments(p)} /></span>
              )}
              {p.onu_count > 0 && (
                <span className={`${cellSub} whitespace-nowrap`}>used by <span className="font-mono-num">{nf.format(p.onu_count)}</span> {pluralUnit("ONU", p.onu_count)}</span>
              )}
            </td>
            {/* "Memuat…" kata sans, nama tipe kode mono (putaran 88). */}
            <td className="break-words">{typeCell(p)}</td>
            <td className={monoRight}>{orDashSr(p.vlan, "no VLAN yet")}</td>
            <td className="break-words">{profileText(p.download_profile, "download")}</td>
            <td className="break-words">{profileText(p.upload_profile, "upload")}</td>
            <td className="hidden break-words lg:table-cell">{modeText(p)}</td>
            <td className="text-right">
              {isManager ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Edit ${labelOf(p)}`} aria-haspopup="dialog" aria-expanded={editingId === p.id} onClick={() => onEdit(p)}>Edit</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={p.onu_count > 0}
                          title={p.onu_count > 0 ? `Used by ${nf.format(p.onu_count)} ${pluralUnit("ONU", p.onu_count)}, cannot be deleted` : undefined}
                          aria-label={p.onu_count > 0 ? `Delete ${labelOf(p)} (used by ${nf.format(p.onu_count)} ${pluralUnit("ONU", p.onu_count)}, cannot be deleted)` : `Delete ${labelOf(p)}`}
                          aria-haspopup="dialog" aria-expanded={deletingId === p.id}
                          onClick={() => onDelete(p)}>Delete</Button>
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
      <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={all.length} unit="preset" totalNote={totalNote} busy={query.isPlaceholderData}>
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="Preset list pagination" />}
        </PageFooter>
      )}
    </>
  );
}
