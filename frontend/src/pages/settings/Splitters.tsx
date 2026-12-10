/** Settings -> Splitters & Zone (PRD 3.4.11, DESIGN 12.8: dua tab di bawah judul).
 *  Keduanya milik Admin (owner scope dicek backend); User hanya melihat.
 *
 *  Komposisi tipis (Tahap 2C): drawer CRUD dan tabel tiap tab tinggal di
 *  components/settings/splitters/. Halaman ini hanya memegang state tab,
 *  query, mutasi hapus, dan dialog konfirmasi hapus.
 */
import { Plus, TreeStructure } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { Confirm, focusFirstVisible } from "../../components/crud";
import { PageTitle, countPhrase, movePhrase, nf, pluralUnit } from "../../components/data";
import { Button } from "../../components/ui/button";
import { PillTabs, pillTabId } from "../../components/ui/PillTabs";
import {
  PresetDrawer, PresetTab, SplitterDrawer, SplitterTab, ZoneDrawer, ZoneTab,
} from "../../components/settings/splitters";
import {
  api, qs, type OnuPreset, type OnuType, type Splitter, type Zone,
} from "../../lib/api";
import { useAuth } from "../../lib/auth";

const useZones = () => useQuery({ queryKey: ["zones"], queryFn: () => api<Zone[]>("/api/zones") });

export function Splitters() {
  const { isManager } = useAuth();
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const tabParam = params.get("tab") as "splitter" | "zone" | "preset" | null;
  const tab: "splitter" | "zone" | "preset" =
    tabParam !== null && ["splitter", "zone", "preset"].includes(tabParam) ? tabParam : "splitter";
  /* Tab tak sah dibuang dari alamat, bukan hanya disanitasi
     diam-diam: alamat tab=xyz mengaku tab lain padahal tab
     Splitter yang tampil (putaran 264, pola Logs putaran 132). */
  useEffect(() => {
    if (tabParam === null || ["splitter", "zone", "preset"].includes(tabParam)) return;
    const p = new URLSearchParams(params);
    p.delete("tab");
    setParams(p, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  const setTab = (t: "splitter" | "zone" | "preset") => {
    const p = new URLSearchParams(params);
    if (t === "splitter") p.delete("tab"); else p.set("tab", t);
    setParams(p, { replace: true });
  };
  const [q, setQ] = useState("");
  const [qZone, setQZone] = useState("");
  const [qPreset, setQPreset] = useState("");
  const [zoneId, setZoneId] = useState("");
  const [splitterDrawer, setSplitterDrawer] = useState<{ edit: Splitter | null } | null>(null);
  const [zoneDrawer, setZoneDrawer] = useState<{ edit: Zone | null } | null>(null);
  const [presetDrawer, setPresetDrawer] = useState<{ edit: OnuPreset | null } | null>(null);
  const [delSplitter, setDelSplitter] = useState<Splitter | null>(null);
  const [delZone, setDelZone] = useState<Zone | null>(null);
  const [delPreset, setDelPreset] = useState<OnuPreset | null>(null);

  const zones = useZones();
  const splitters = useQuery({
    queryKey: ["splitters", q, zoneId],
    queryFn: () => api<Splitter[]>(`/api/splitters${qs({ q, zone_id: zoneId })}`),
  });
  // Drawer preset butuh daftar splitter PENUH: daftar tab Splitter di atas
  // tersaring pencarian dan filter zone tab itu, sehingga pilihan splitter
  // preset ikut menyempit tanpa alasan.
  const allSplitters = useQuery({
    queryKey: ["splitters", "all"],
    queryFn: () => api<Splitter[]>("/api/splitters"),
  });
  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["splitters"] });
    qc.invalidateQueries({ queryKey: ["zones"] });
  };
  const removeSplitter = useMutation({
    mutationFn: (s: Splitter) => api<void>(`/api/splitters/${s.id}`, { method: "DELETE" }),
    onSuccess: () => {
      invalidate(); setDelSplitter(null);
      requestAnimationFrame(() => focusFirstVisible("[data-add-splitter]"));
    },
  });
  const removeZone = useMutation({
    mutationFn: (zn: Zone) => api<void>(`/api/zones/${zn.id}`, { method: "DELETE" }),
    onSuccess: () => {
      invalidate(); setDelZone(null);
      requestAnimationFrame(() => focusFirstVisible("[data-add-zone]"));
    },
  });
  const presets = useQuery({
    queryKey: ["onu-presets"],
    queryFn: () => api<OnuPreset[]>("/api/onu-presets"),
  });
  const onuTypes = useQuery({
    queryKey: ["onu-types"],
    queryFn: () => api<OnuType[]>("/api/onu-types"),
  });
  /* Keadaan query daftar pilihan diteruskan ke tab dan drawer
     lewat stateOf di bawah: kosong, memuat, dan gagal tidak
     boleh terbaca sama (putaran 124). */
  /* Keadaan query daftar pilihan untuk tab dan drawer: kosong,
     memuat, dan gagal harus terbaca berbeda di permukaan yang
     hanya menerima array-nya (putaran 124). */
  const stateOf = (q: { isPending: boolean; error: Error | null; isFetching: boolean; refetch: () => void }) => ({
    isPending: q.isPending,
    error: q.error?.message ?? null,
    isFetching: q.isFetching,
    onRetry: () => q.refetch(),
  });
  const removePreset = useMutation({
    mutationFn: (p: OnuPreset) => api<void>(`/api/onu-presets/${p.id}`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["onu-presets"] });
      setDelPreset(null);
      requestAnimationFrame(() => focusFirstVisible("[data-add-preset]"));
    },
  });

  // Cari tab Zone/Preset menyaring di sisi klien (daftar sudah dimuat penuh),
  // pola kontrol yang sama seperti tab Splitter.
  const zoneNeedle = qZone.trim().toLowerCase();
  const zoneRows = (zones.data ?? []).filter((zn) =>
    !zoneNeedle || zn.name.toLowerCase().includes(zoneNeedle)
    || (zn.external_id ?? "").toLowerCase().includes(zoneNeedle));
  const presetNeedle = qPreset.trim().toLowerCase();
  const presetRows = (presets.data ?? []).filter((p) =>
    !presetNeedle || p.name.toLowerCase().includes(presetNeedle));

  /* Penjaga hapus backend menilai ONU, turunan, dan preset untuk
     splitter serta splitter, ONU, dan preset untuk zone. Hitungan
     turunan dan preset terbaca dari daftar penuh halaman ini,
     jadi tombol Hapus dan dialognya terhalang beralasan untuk
     ketiganya, bukan hanya ONU (putaran 268). */
  /* Query penjaga yang gagal tidak terbaca nol pemakaian:
     hapus tertahan sampai turunan dan rujukan preset
     terverifikasi (putaran 272). */
  const guardUnverified = allSplitters.isError || presets.isError;
  const splitterDeleteBlock = (s: Splitter): string | undefined => {
    if (s.onu_count > 0) return `Used by ${nf.format(s.onu_count)} ${pluralUnit("ONU", s.onu_count)}, cannot be deleted`;
    const children = (allSplitters.data ?? []).filter((x) => x.parent_id === s.id).length;
    if (children > 0) return `Still has ${nf.format(children)} descendant ${pluralUnit("splitter", children)}, cannot be deleted`;
    const presetRefs = (presets.data ?? []).filter((p) => p.splitter_id === s.id).length;
    if (presetRefs > 0) return `Used by ${nf.format(presetRefs)} ${pluralUnit("preset", presetRefs)}, cannot be deleted`;
    if (guardUnverified) return "Usage could not be verified; retry loading the splitter and preset lists first";
    return undefined;
  };
  const zonePresetCount = (zoneId: number) =>
    (presets.data ?? []).filter((p) => p.zone_id === zoneId).length;
  const zoneDeleteBlock = (zn: Zone): string | undefined => {
    const parts = [
      { count: zn.splitter_count, unit: "splitter" },
      { count: zn.onu_count, unit: "ONU" },
      { count: zonePresetCount(zn.id), unit: "preset" },
    ];
    if (parts.some((p) => p.count > 0)) return `Used by ${countPhrase(parts)}, cannot be deleted`;
    if (presets.isError) return "Preset usage could not be verified; retry loading the preset list first";
    return undefined;
  };

  const addButton = isManager ? (
    tab === "splitter"
      ? <Button variant="fiber" data-add-splitter onClick={() => setSplitterDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add splitter</Button>
      : tab === "zone"
        ? <Button variant="fiber" data-add-zone onClick={() => setZoneDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add zone</Button>
        : <Button variant="fiber" data-add-preset onClick={() => setPresetDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add preset</Button>
  ) : null;
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. Kondisi mengikuti tab
   * aktif dan data TANPA filter: pencarian/filter aktif bukan keadaan
   * kosong sungguhan, tombol tambah tetap tampil di judul/baris filter
   * dan teks kosong tab menyatakan tidak ada yang cocok. */
  const isEmpty =
    tab === "splitter"
      ? splitters.isSuccess && (splitters.data ?? []).length === 0 && q.trim() === "" && zoneId === ""
      : tab === "zone"
        ? zones.isSuccess && (zones.data ?? []).length === 0
        : presets.isSuccess && (presets.data ?? []).length === 0;
  /* Tombol tambah di baris filter sticky mobile (Tahap 3D): node yang sama
   * dengan tombol judul, tapi hanya bila daftar tidak kosong — aturan dedup
   * yang sama seperti tombol judul (saat kosong tombolnya ada di emptyAction
   * TableCard). Di bawah lg tombol judul disembunyikan (span max-lg:hidden
   * di PageTitle) supaya tombol tambah hanya ada satu: yang di baris sticky. */
  const stickyAdd = !isEmpty ? addButton ?? undefined : undefined;

  return (
    <>
      {/* Aksi judul disembunyikan di mobile lewat actionsClassName
          dan anak kondisional: span display-none lama tetap
          merender div aksi kosong beserta celah gap-y-3 judulnya
          di mobile (putaran 124). */}
      <PageTitle title="Splitters & Zone" icon={<TreeStructure size={16} aria-hidden />}
                 actionsClassName="max-lg:hidden"
                 meta="Splitters, zones, and ONU presets for distribution network mapping.">
        {!isEmpty && addButton}
      </PageTitle>

      {/* Distance tab ke bilah alat 24px (mb-6), ritme antar bagian
          yang sama dengan pembungkus PillTabs Detail OLT dan
          Graph Data: mb-5 lama tertinggal 4px dari ritme antar
          bagian 24px sesudah sapuan putaran 167 (putaran 168). */}
      <div className="mb-6">
        <PillTabs
          label="Splitters and Zone tabs"
          tabs={[{ value: "splitter", label: "Splitter" }, { value: "zone", label: "Zone" }, { value: "preset", label: "Preset" }] as const}
          value={tab}
          onChange={setTab}
          idPrefix="splitters"
        />
      </div>

      {/* Panel tab terhubung ke tabnya (pola GraphData putaran 79). */}
      <div role="tabpanel" id={pillTabId("splitters", tab, "panel")} aria-labelledby={pillTabId("splitters", tab, "tab")} tabIndex={0} className="outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
      {tab === "preset" ? (
        <PresetTab
          query={{ ...presets, data: presetRows }}
          onuTypes={onuTypes.data ?? []}
          typesState={stateOf(onuTypes)}
          q={qPreset} onQChange={setQPreset}
          isManager={isManager}
          emptyAction={addButton ?? undefined}
          addAction={stickyAdd}
          onEdit={(p) => setPresetDrawer({ edit: p })}
          onDelete={setDelPreset}
        />
      ) : tab === "splitter" ? (
        <SplitterTab
          query={splitters}
          zones={zones.data ?? []}
          zonesState={stateOf(zones)}
          q={q} onQChange={setQ}
          zoneId={zoneId} onZoneIdChange={setZoneId}
          isManager={isManager}
          emptyAction={addButton ?? undefined}
          addAction={stickyAdd}
          onEdit={(s) => setSplitterDrawer({ edit: s })}
          onDelete={setDelSplitter}
          deleteBlock={splitterDeleteBlock}
        />
      ) : (
        <ZoneTab
          query={{ ...zones, data: zoneRows }}
          q={qZone} onQChange={setQZone}
          isManager={isManager}
          emptyAction={addButton ?? undefined}
          addAction={stickyAdd}
          onEdit={(zn) => setZoneDrawer({ edit: zn })}
          onDelete={setDelZone}
          deleteBlock={zoneDeleteBlock}
        />
      )}
      </div>

      {splitterDrawer && (
        <SplitterDrawer edit={splitterDrawer.edit} zones={zones.data ?? []} zonesState={stateOf(zones)}
                        onClose={() => setSplitterDrawer(null)} />
      )}
      {zoneDrawer && <ZoneDrawer edit={zoneDrawer.edit} onClose={() => setZoneDrawer(null)} />}
      {presetDrawer && (
        <PresetDrawer edit={presetDrawer.edit} zones={zones.data ?? []} zonesState={stateOf(zones)}
                      splitters={allSplitters.data ?? []} splittersState={stateOf(allSplitters)} types={onuTypes.data ?? []} typesState={stateOf(onuTypes)}
                      onClose={() => setPresetDrawer(null)} />
      )}
      {delPreset && (
        <Confirm
          title={`Delete ${delPreset.name}?`}
          body={delPreset.onu_count > 0
            ? `This preset is used by ${nf.format(delPreset.onu_count)} ${pluralUnit("ONU", delPreset.onu_count)}. Remove the preset from ${delPreset.onu_count === 1 ? "that ONU" : "those ONUs"} first, then this preset can be deleted.`
            : "The preset will be permanently deleted."}
          action="Delete"
          disabled={delPreset.onu_count > 0}
          disabledReason={delPreset.onu_count > 0 ? `Used by ${nf.format(delPreset.onu_count)} ${pluralUnit("ONU", delPreset.onu_count)}, cannot be deleted` : undefined}
          busy={removePreset.isPending}
          error={removePreset.error?.message}
          onConfirm={() => removePreset.mutate(delPreset)}
          onClose={() => { removePreset.reset(); setDelPreset(null); }}
        />
      )}
      {delSplitter && (
        <Confirm
          title={`Delete ${delSplitter.name}?`}
          body={splitterDeleteBlock(delSplitter)
            ? `This splitter cannot be deleted yet: ${splitterDeleteBlock(delSplitter)!.replace(", cannot be deleted", "")}. Move or update them first, then this splitter can be deleted.`
            : "The splitter will be permanently deleted."}
          action="Delete"
          disabled={!!splitterDeleteBlock(delSplitter)}
          disabledReason={splitterDeleteBlock(delSplitter)}
          busy={removeSplitter.isPending}
          error={removeSplitter.error?.message}
          onConfirm={() => removeSplitter.mutate(delSplitter)}
          onClose={() => { removeSplitter.reset(); setDelSplitter(null); }}
        />
      )}
      {delZone && (
        <Confirm
          title={`Delete ${delZone.name}?`}
          body={zoneDeleteBlock(delZone)
            ? `This zone is used by ${countPhrase([{ count: delZone.splitter_count, unit: "splitter" }, { count: delZone.onu_count, unit: "ONU" }, { count: zonePresetCount(delZone.id), unit: "preset" }])}. Move or update ${movePhrase([{ count: delZone.splitter_count, unit: "splitter" }, { count: delZone.onu_count, unit: "ONU" }, { count: zonePresetCount(delZone.id), unit: "preset" }])} first, then this zone can be deleted.`
            : "The zone will be permanently deleted."}
          action="Delete"
          disabled={!!zoneDeleteBlock(delZone)}
          disabledReason={zoneDeleteBlock(delZone)}
          busy={removeZone.isPending}
          error={removeZone.error?.message}
          onConfirm={() => removeZone.mutate(delZone)}
          onClose={() => { removeZone.reset(); setDelZone(null); }}
        />
      )}
    </>
  );
}
