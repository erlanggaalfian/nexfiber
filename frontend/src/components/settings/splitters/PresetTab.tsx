/** Tab Preset: filter + tabel daftar preset ONU (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar); kolom Mode disembunyikan di bawah lg (pola DESIGN §9).
 *  Download/Upload sengaja TIDAK disembunyikan: keduanya data penentu preset
 *  dan tabel sudah muat dari lg ke atas bila Mode disembunyikan; di bawah lg
 *  keduanya tetap ada di kartu mobile. */
import { MagnifyingGlass, SlidersHorizontal } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState, type ReactNode } from "react";
import { MobileCard, TableCard, cardActions, filterInput, focusFirstVisible, orDash, rowActions } from "../../crud";
import { nf, profileMbps, profileSpeedRedundant } from "../../data";
import { onuLabel, wanLabel } from "../../onu/detail/shared";
import { PageFooter, Pagination } from "../../ui/Pagination";
import { Button } from "../../ui/button";
import { api, type OnuPreset, type OnuType, type SpeedProfile } from "../../../lib/api";
import { FilterBar } from "./FilterBar";
import type { TableQuery } from "./types";

export function PresetTab({ query, onuTypes, typesReady, q, onQChange, isManager, emptyAction, addAction,
  onEdit, onDelete }: {
  query: TableQuery<OnuPreset[]>;
  onuTypes: OnuType[];
  /** Daftar tipe sudah tiba: sebelum itu nama tipe belum diketahui,
   *  bukan kosong. */
  typesReady: boolean;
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
  // Label mode dari sumber bersama Detail ONU: nilai mentah routing/webpage
  // tidak tampil apa adanya ke operator.
  // Mode WAN tidak berlaku saat Bridging (Authorize mengirim null),
  // jadi labelnya tidak ikut ditampilkan untuk preset Bridging.
  const modeText = (p: OnuPreset) => p.onu_mode === "bridging"
    ? (onuLabel(p.onu_mode) ?? "—")
    : `${onuLabel(p.onu_mode) ?? "—"} · ${wanLabel(p.wan_mode) ?? "—"}`;
  const typeName = (p: OnuPreset) =>
    onuTypes.find((t) => t.id === p.onu_type_id)?.name ?? (typesReady ? "—" : "Memuat…");
  // Kecepatan profil ikut tampil di samping namanya, sama seperti pilihan
  // di drawer preset: nama profil saja tidak menyebut lajunya. Query yang
  // sama dengan drawer (kunci ["speed-profiles", "all"]) supaya tidak ada
  // pengambilan ganda.
  const profiles = useQuery({
    queryKey: ["speed-profiles", "all"],
    queryFn: () => api<SpeedProfile[]>("/api/speed-profiles"),
  });
  const profileText = (name: string | null, direction: "download" | "upload") => {
    if (!name) return orDash(null);
    const hit = (profiles.data ?? []).find((p) => p.direction === direction && p.name === name);
    return hit && !profileSpeedRedundant(name, hit.speed_kbps) ? <>{name} <span className="text-muted">· {profileMbps(hit.speed_kbps)}</span></> : name;
  };
  return (
    <>
      <FilterBar addAction={addAction}>
        <span className="relative w-72 max-lg:w-auto max-lg:flex-1">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input type="search" value={q} onChange={(e) => onQChange(e.target.value)}
                 placeholder="Cari preset…" aria-label="Cari preset" className={`${filterInput} w-full pl-9`} />
        </span>
      </FilterBar>
      {/* Sufiks laju profil hilang bila daftar profil gagal dimuat:
          nyatakan, jangan biarkan nama profil tampil seolah lengkap. */}
      {profiles.isError && (
        <p className="mb-3 flex flex-wrap items-center gap-2 text-sm text-down" role="alert">
          Daftar profil kecepatan gagal dimuat, laju di samping nama profil belum tampil.
          <Button size="sm" variant="quiet" aria-label="Coba lagi memuat daftar profil kecepatan" onClick={() => profiles.refetch()} busy={profiles.isFetching}>Coba lagi</Button>
        </p>
      )}
      <TableCard
        caption="Daftar preset"
        query={{ ...query, data: pageRows }}
        loadingText="Memuat preset…"
        empty={q.trim() !== "" ? "Tidak ada preset yang cocok dengan pencarian." : "Belum ada preset."}
        emptyIcon={q.trim() !== "" ? <MagnifyingGlass size={22} aria-hidden /> : <SlidersHorizontal size={22} aria-hidden />}
        emptyAction={q.trim() !== ""
          ? <Button size="sm" onClick={() => { onQChange(""); requestAnimationFrame(() => focusFirstVisible('main input[type="search"]')); }}>Hapus pencarian</Button>
          : emptyAction}
        columns={[
          { label: "Nama", className: "w-[16%]" }, { label: "Tipe ONU", className: "w-[14%]" },
          { label: "VLAN", className: "w-[7%] text-right" }, { label: "Unduh", className: "w-[16%]" },
          { label: "Unggah", className: "w-[16%]" }, { label: "Mode", className: "hidden w-[13%] lg:table-cell" },
          /* Aksi 18% seperti tab Splitter: Ubah + Hapus sebaris. */
          { label: "Aksi", className: "w-[18%] text-right" },
        ]}
        card={(p) => (
          <MobileCard key={p.id}>
            <p className="font-medium leading-snug break-words">{p.name}</p>
            {/* Meta membungkus penuh: di sentuhan tidak ada tooltip
                untuk memulihkan teks yang terpotong elipsis. */}
            <p className="mt-1 text-xs break-words text-muted"
               title={`${typeName(p)}${p.vlan != null ? ` · VLAN ${p.vlan}` : ""}${p.onu_count > 0 ? ` · ONU ${nf.format(p.onu_count)}` : ""}`}>
              {typeName(p)}
              {p.vlan != null ? ` · VLAN ${p.vlan}` : ""}
              {p.onu_count > 0 ? ` · ONU ${nf.format(p.onu_count)}` : ""}
            </p>
            {/* Segmen profil kosong dilewati: preset tanpa profil
                tidak menulis "— / —" yang terbaca seperti data, dan
                pemisah "/" hanya muncul bila kedua arah terisi. */}
            <p className="mt-0.5 text-xs leading-relaxed text-muted">
              {p.download_profile && profileText(p.download_profile, "download")}
              {p.download_profile && p.upload_profile && " / "}
              {p.upload_profile && profileText(p.upload_profile, "upload")}
              {(p.download_profile || p.upload_profile) && " · "}
              {modeText(p)}
            </p>
            {isManager && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah ${p.name}`} onClick={() => onEdit(p)}>Ubah</Button>
                <Button size="sm" variant="danger" className="w-full" blocked={p.onu_count > 0}
                        title={p.onu_count > 0 ? `Dipakai ${nf.format(p.onu_count)} ONU, tidak bisa dihapus` : undefined}
                        aria-label={p.onu_count > 0 ? `Hapus ${p.name} (dipakai ${nf.format(p.onu_count)} ONU, tidak bisa dihapus)` : `Hapus ${p.name}`}
                        onClick={() => onDelete(p)}>Hapus</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(p) => (
          <tr key={p.id}>
            <td>
              <span className="block font-semibold break-words">{p.name}</span>
              {p.onu_count > 0 && (
                <span className="block font-mono-num text-xs text-muted">dipakai {nf.format(p.onu_count)} ONU</span>
              )}
            </td>
            <td className="font-mono-num break-words">{typeName(p) === "—" ? orDash(null) : typeName(p)}</td>
            <td className="font-mono-num text-right">{orDash(p.vlan)}</td>
            <td className="break-words">{profileText(p.download_profile, "download")}</td>
            <td className="break-words">{profileText(p.upload_profile, "upload")}</td>
            <td className="hidden break-words lg:table-cell">{modeText(p)}</td>
            <td className="text-right">
              {isManager ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Ubah ${p.name}`} onClick={() => onEdit(p)}>Ubah</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={p.onu_count > 0}
                          title={p.onu_count > 0 ? `Dipakai ${nf.format(p.onu_count)} ONU, tidak bisa dihapus` : undefined}
                          aria-label={p.onu_count > 0 ? `Hapus ${p.name} (dipakai ${nf.format(p.onu_count)} ONU, tidak bisa dihapus)` : `Hapus ${p.name}`}
                          onClick={() => onDelete(p)}>Hapus</Button>
                </div>
              ) : "—"}
            </td>
          </tr>
        )}
      />
      {pages > 1 && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={all.length} unit="preset">
          <Pagination page={safePage} pages={pages} onPage={setPage} label="Paginasi daftar preset" />
        </PageFooter>
      )}
    </>
  );
}
