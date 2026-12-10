/** Tab Preset: filter + tabel daftar preset ONU (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar); kolom Mode disembunyikan di bawah lg (pola DESIGN §9).
 *  Download/Upload sengaja TIDAK disembunyikan: keduanya data penentu preset
 *  dan tabel sudah muat dari lg ke atas bila Mode disembunyikan; di bawah lg
 *  keduanya tetap ada di kartu mobile. */
import { MagnifyingGlass, SlidersHorizontal } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { MetaSegments, MobileCard, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, cardTitle, cellSub, dashSr, focusFirstVisible, orDashSr, rowActions, monoRight, strongBreak } from "../../crud";
import { NoticeBanner, ProfileSpeed, nf, pluralUnit, profileSpeedRedundant } from "../../data";
import { onuLabel, wanLabel } from "../../onu/detail/shared";
import { PageFooter, Pagination } from "../../ui/Pagination";
import { Button } from "../../ui/button";
import { api, type OnuPreset, type OnuType, type SpeedProfile } from "../../../lib/api";
import { cleanProfileName } from "../../../lib/profileName";
import { FilterBar } from "./FilterBar";
import type { OptionsState, TableQuery } from "./types";

export function PresetTab({ query, onuTypes, typesState, q, onQChange, isManager, emptyAction, addAction,
  onEdit, onDelete }: {
  query: TableQuery<OnuPreset[]>;
  onuTypes: OnuType[];
  /** Keadaan daftar tipe: sebelum tiba nama tipe belum diketahui,
   *  dan bila gagal dimuat ia tidak boleh terbaca "Memuat…"
   *  selamanya (putaran 124). */
  typesState: OptionsState;
  q: string; onQChange: (v: string) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  addAction?: ReactNode;
  onEdit: (p: OnuPreset) => void;
  onDelete: (p: OnuPreset) => void;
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
  // Speed profil ikut tampil di samping namanya, sama seperti pilihan
  // di drawer preset: nama profil saja tidak menyebut lajunya. Query yang
  // sama dengan drawer (kunci ["speed-profiles", "all"]) supaya tidak ada
  // pengambilan ganda.
  const profiles = useQuery({
    queryKey: ["speed-profiles", "all"],
    queryFn: () => api<SpeedProfile[]>("/api/speed-profiles"),
  });
  const profileText = (name: string | null, direction: "download" | "upload") => {
    if (!name) return dashSr("no profile");
    /* Pencocokan lewat nama bersih seperti backend dan drawer:
       nama warisan beda huruf/sufiks lama kehilangan sufiks
       lajunya. Nama bersih yang cocok ke beberapa laju berbeda
       (ember OLT lain) tampil tanpa sufiks: laju pertama belum
       tentu yang cocok saat preset dipakai (putaran 272). */
    const cleaned = (cleanProfileName(name) ?? name).toLowerCase();
    const hits = (profiles.data ?? []).filter((p) => p.direction === direction
      && (cleanProfileName(p.name) ?? p.name).toLowerCase() === cleaned);
    const speeds = new Set(hits.map((p) => p.speed_kbps));
    const hit = speeds.size === 1 ? hits[0] : undefined;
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
        <SearchField value={q} onChange={onQChange}
                     placeholder="Search presets…" ariaLabel="Search presets"
                     wrapperClassName="relative flex-1 max-lg:min-w-36 sm:max-w-sm" />
        {/* Reset di FilterBar saat pencarian aktif dan hasil tidak
            kosong, pola Configured dan Unconfigured (putaran
            122); di mobile baris sendiri sesudah cari + Tambah
            (order-4) supaya isian cari tidak menyempit. */}
        {q.trim() !== "" && all.length > 0 && (
          <Button variant="quiet" className="max-lg:order-4" onClick={clearSearch}>Clear search</Button>
        )}
      </FilterBar>
      {/* Sufiks laju profil hilang bila daftar profil gagal dimuat:
          nyatakan, jangan biarkan nama profil tampil seolah lengkap. */}
      {typesState.error && (
        <NoticeBanner tone="down" flex className="mb-6">
          Failed to load the ONU type list, type names in the table are not shown yet.
          <Button size="sm" variant="secondary" aria-label="Try again loading the ONU type list" onClick={typesState.onRetry} busy={typesState.isFetching}>Try Again</Button>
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
          <Button size="sm" variant="secondary" aria-label="Try again loading the speed profile list" onClick={() => profiles.refetch()} busy={profiles.isFetching}>Try Again</Button>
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
        empty={q.trim() !== "" ? "No presets match the search." : "No presets yet."}
        emptyIcon={q.trim() !== "" ? <MagnifyingGlass size={22} aria-hidden /> : <SlidersHorizontal size={22} aria-hidden />}
        emptyAction={q.trim() !== ""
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
            <p className={cardTitle}>{p.name}</p>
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
                typeName(p) === "—" ? dashSr("type not found") : typeFound(p) ? <span className="font-mono-num">{typeName(p)}</span> : typeName(p),
                ...(p.vlan != null ? [<span className="whitespace-nowrap">VLAN <span className="font-mono-num">{p.vlan}</span></span>] : []),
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
                (p.download_profile || p.upload_profile) ? (
                  <>
                    {p.download_profile && profileText(p.download_profile, "download")}
                    {/* nbsp sebelum garis miring: pemisah tidak membuka baris bungkus segmen (putaran 152) */}
                    {p.download_profile && p.upload_profile && "\u00A0/ "}
                    {p.upload_profile && profileText(p.upload_profile, "upload")}
                  </>
                ) : "No profile",
                onuLabel(p.onu_mode) ?? dashSr("ONU mode not read yet"),
                ...(p.onu_mode === "bridging" ? [] : [wanLabel(p.wan_mode) ?? dashSr("WAN mode not read yet")]),
              ]} />
            </p>
            {isManager && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${p.name}`} onClick={() => onEdit(p)}>Edit</Button>
                <Button size="sm" variant="danger" className="w-full" blocked={p.onu_count > 0}
                        title={p.onu_count > 0 ? `Used by ${nf.format(p.onu_count)} ${pluralUnit("ONU", p.onu_count)}, cannot be deleted` : undefined}
                        aria-label={p.onu_count > 0 ? `Delete ${p.name} (used by ${nf.format(p.onu_count)} ${pluralUnit("ONU", p.onu_count)}, cannot be deleted)` : `Delete ${p.name}`}
                        onClick={() => onDelete(p)}>Delete</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(p) => (
          <tr key={p.id}>
            <td>
              <span className={`block ${strongBreak}`}>{p.name}</span>
              {p.onu_count > 0 && (
                <span className={`${cellSub} whitespace-nowrap`}>used by <span className="font-mono-num">{nf.format(p.onu_count)}</span> {pluralUnit("ONU", p.onu_count)}</span>
              )}
            </td>
            {/* "Memuat…" kata sans, nama tipe kode mono (putaran 88). */}
            <td className="break-words">{typeName(p) === "—" ? dashSr("type not found") : typeFound(p) ? <span className="font-mono-num">{typeName(p)}</span> : typeName(p)}</td>
            <td className={monoRight}>{orDashSr(p.vlan, "no VLAN yet")}</td>
            <td className="break-words">{profileText(p.download_profile, "download")}</td>
            <td className="break-words">{profileText(p.upload_profile, "upload")}</td>
            <td className="hidden break-words lg:table-cell">{modeText(p)}</td>
            <td className="text-right">
              {isManager ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Edit ${p.name}`} onClick={() => onEdit(p)}>Edit</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={p.onu_count > 0}
                          title={p.onu_count > 0 ? `Used by ${nf.format(p.onu_count)} ${pluralUnit("ONU", p.onu_count)}, cannot be deleted` : undefined}
                          aria-label={p.onu_count > 0 ? `Delete ${p.name} (used by ${nf.format(p.onu_count)} ${pluralUnit("ONU", p.onu_count)}, cannot be deleted)` : `Delete ${p.name}`}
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
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={all.length} unit="preset">
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="Preset list pagination" />}
        </PageFooter>
      )}
    </>
  );
}
