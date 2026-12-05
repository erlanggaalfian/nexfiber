/** Settings -> Splitters & Zone (PRD 3.4.11, DESIGN 12.8: dua tab di bawah judul).
 *  Keduanya milik Admin (owner scope dicek backend); User hanya melihat.
 *
 *  Komposisi tipis (Tahap 2C): drawer CRUD dan tabel tiap tab tinggal di
 *  components/settings/splitters/. Halaman ini hanya memegang state tab,
 *  query, mutasi hapus, dan dialog konfirmasi hapus.
 */
import { Plus, TreeStructure } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useSearchParams } from "react-router";
import { Confirm, focusFirstVisible } from "../../components/crud";
import { PageTitle, nf } from "../../components/data";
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
  // tersaring pencarian dan filter zona tab itu, sehingga pilihan splitter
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

  const addButton = isManager ? (
    tab === "splitter"
      ? <Button variant="fiber" data-add-splitter onClick={() => setSplitterDrawer({ edit: null })}><Plus size={14} aria-hidden /> Tambah splitter</Button>
      : tab === "zone"
        ? <Button variant="fiber" data-add-zone onClick={() => setZoneDrawer({ edit: null })}><Plus size={14} aria-hidden /> Tambah zona</Button>
        : <Button variant="fiber" data-add-preset onClick={() => setPresetDrawer({ edit: null })}><Plus size={14} aria-hidden /> Tambah preset</Button>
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
      <PageTitle title="Splitters & Zone" icon={<TreeStructure size={16} aria-hidden />}>
        <span className="max-lg:hidden">{!isEmpty && addButton}</span>
      </PageTitle>
      <p className="mb-4 text-sm text-secondary">Splitter, zona, dan preset ONU untuk pemetaan jaringan distribusi.</p>

      <div className="mb-4">
        <PillTabs
          label="Tab Splitters dan Zone"
          tabs={[{ value: "splitter", label: "Splitter" }, { value: "zone", label: "Zona" }, { value: "preset", label: "Preset" }] as const}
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
          typesReady={onuTypes.data !== undefined}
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
          q={q} onQChange={setQ}
          zoneId={zoneId} onZoneIdChange={setZoneId}
          isManager={isManager}
          emptyAction={addButton ?? undefined}
          addAction={stickyAdd}
          onEdit={(s) => setSplitterDrawer({ edit: s })}
          onDelete={setDelSplitter}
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
        />
      )}
      </div>

      {splitterDrawer && (
        <SplitterDrawer edit={splitterDrawer.edit} zones={zones.data ?? []}
                        onClose={() => setSplitterDrawer(null)} />
      )}
      {zoneDrawer && <ZoneDrawer edit={zoneDrawer.edit} onClose={() => setZoneDrawer(null)} />}
      {presetDrawer && (
        <PresetDrawer edit={presetDrawer.edit} zones={zones.data ?? []}
                      splitters={allSplitters.data ?? []} types={onuTypes.data ?? []}
                      onClose={() => setPresetDrawer(null)} />
      )}
      {delPreset && (
        <Confirm
          title={`Hapus ${delPreset.name}?`}
          body={delPreset.onu_count > 0
            ? `Preset ini dipakai ${nf.format(delPreset.onu_count)} ONU. Lepaskan preset dari ONU itu dulu, baru preset ini bisa dihapus.`
            : "Preset dihapus permanen."}
          action="Hapus"
          disabled={delPreset.onu_count > 0}
          disabledReason={delPreset.onu_count > 0 ? `Dipakai ${nf.format(delPreset.onu_count)} ONU, tidak bisa dihapus` : undefined}
          busy={removePreset.isPending}
          error={removePreset.error?.message}
          onConfirm={() => removePreset.mutate(delPreset)}
          onClose={() => { removePreset.reset(); setDelPreset(null); }}
        />
      )}
      {delSplitter && (
        <Confirm
          title={`Hapus ${delSplitter.name}?`}
          body={delSplitter.onu_count > 0
            ? `Splitter ini dipakai ${nf.format(delSplitter.onu_count)} ONU. Pindahkan ONU itu ke splitter lain dulu, baru splitter ini bisa dihapus.`
            : "Splitter dihapus permanen. Penghapusan juga ditolak bila splitter masih dipakai preset atau masih punya splitter turunan."}
          action="Hapus"
          disabled={delSplitter.onu_count > 0}
          disabledReason={delSplitter.onu_count > 0 ? `Dipakai ${nf.format(delSplitter.onu_count)} ONU, tidak bisa dihapus` : undefined}
          busy={removeSplitter.isPending}
          error={removeSplitter.error?.message}
          onConfirm={() => removeSplitter.mutate(delSplitter)}
          onClose={() => { removeSplitter.reset(); setDelSplitter(null); }}
        />
      )}
      {delZone && (
        <Confirm
          title={`Hapus ${delZone.name}?`}
          body={delZone.splitter_count + delZone.onu_count > 0
            ? `Zona ini dipakai ${nf.format(delZone.splitter_count)} splitter dan ${nf.format(delZone.onu_count)} ONU. Pindahkan splitter dan ONU itu dulu, baru zona ini bisa dihapus.`
            : "Zona dihapus permanen. Penghapusan juga ditolak bila zona masih dipakai preset."}
          action="Hapus"
          disabled={delZone.splitter_count + delZone.onu_count > 0}
          disabledReason={delZone.splitter_count + delZone.onu_count > 0 ? `Dipakai ${nf.format(delZone.splitter_count)} splitter dan ${nf.format(delZone.onu_count)} ONU, tidak bisa dihapus` : undefined}
          busy={removeZone.isPending}
          error={removeZone.error?.message}
          onConfirm={() => removeZone.mutate(delZone)}
          onClose={() => { removeZone.reset(); setDelZone(null); }}
        />
      )}
    </>
  );
}
