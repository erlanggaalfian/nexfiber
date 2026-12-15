/** Settings -> Splitters & Zone (PRD 3.4.11, DESIGN 12.8: dua tab di bawah judul).
 *  Keduanya milik Admin (owner scope dicek backend); User hanya melihat.
 *
 *  Komposisi tipis (Tahap 2C): drawer CRUD dan tabel tiap tab tinggal di
 *  components/settings/splitters/. Halaman ini hanya memegang state tab,
 *  query, mutasi hapus, dan dialog konfirmasi hapus.
 */
import { Plus, TreeStructure } from "@phosphor-icons/react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import { Confirm, focusFirstVisible } from "../../components/crud";
import { MasterListNote, PageTitle, countPhrase, movePhrase, nf, pluralUnit, presetLabelOf, splitterLabelOf, zoneLabelOf } from "../../components/data";
import { Button } from "../../components/ui/button";
import { PillTabs, pillTabId } from "../../components/ui/PillTabs";
import {
  PresetDrawer, PresetTab, SplitterDrawer, SplitterTab, ZoneDrawer, ZoneTab,
} from "../../components/settings/splitters";
import {
  api, apiList, listTruncation, qs, type OnuPreset, type OnuType, type Splitter, type Zone,
} from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { liveRowById } from "../../lib/formSchemas";

const useZones = (watch = false) => useQuery({
  queryKey: ["zones"], queryFn: () => apiList<Zone>("/api/zones"),
  /* Dialog hapus menilai baris hidup (putaran 290). */
  refetchInterval: watch ? 15_000 : false,
});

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
  /* q dan zone_id saringan server tab Splitter hidup di
     alamat: refresh dan deep-link lama membuangnya
     (putaran 282). Sanitasi cermin backend: q bebas kontrol
     jepit 200 code point, zone_id id kanonis digit. */
  const cleanClientQ = (raw: string) => [...raw].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 200).join("");
  const q = cleanClientQ(params.get("q") ?? "");
  /* Pencarian tab Zone dan Preset hidup di alamat seperti q
     tab Splitter (putaran 300): state lokal lama hilang saat
     refresh dan tab-nya mengabaikan q alamat. Saringannya
     kini server sejak putaran 302. */
  const qZone = cleanClientQ(params.get("q_zone") ?? "");
  const qPreset = cleanClientQ(params.get("q_preset") ?? "");
  const rawZoneId = params.get("zone_id") ?? "";
  const zoneId = /^\d+$/.test(rawZoneId) && Number(rawZoneId) >= 1 ? String(Number(rawZoneId)) : "";
  /* Halaman tab aktif ikut hidup di alamat {tab, q, zone_id,
     page} seperti daftar OLT (putaran 282): refresh lama
     mengembalikan tiap tab ke halaman 1 walau saringannya
     bertahan (putaran 284). Ganti tab atau saringan membuang
     parameter page. */
  const rawPage = Number(params.get("page"));
  const page = Number.isFinite(rawPage) && rawPage >= 1 ? Math.min(10000, Math.floor(rawPage)) : 1;
  /* Alamat dibangun ulang dari whitelist {tab, q, q_zone,
     q_preset, zone_id, page} saja: kunci asing dan duplikat
     ikut dibuang (putaran 276, pola Graph Data putaran 275). */
  const paramsRef = useRef(params);
  paramsRef.current = params;
  useEffect(() => {
    const clean = new URLSearchParams();
    if (tab !== "splitter") clean.set("tab", tab);
    if (q !== "") clean.set("q", q);
    if (qZone !== "") clean.set("q_zone", qZone);
    if (qPreset !== "") clean.set("q_preset", qPreset);
    if (zoneId !== "") clean.set("zone_id", zoneId);
    if (params.get("page") !== null) clean.set("page", String(page));
    if (clean.toString() !== params.toString()) setParams(clean, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  const setTab = (t: "splitter" | "zone" | "preset") => {
    const p = new URLSearchParams(paramsRef.current);
    if (t !== "splitter") p.set("tab", t); else p.delete("tab");
    p.delete("page");
    setParams(p, { replace: true });
  };
  const setQ = (v: string) => {
    const p = new URLSearchParams(paramsRef.current);
    if (v) p.set("q", v); else p.delete("q");
    p.delete("page");
    setParams(p, { replace: true });
  };
  const setZoneId = (v: string) => {
    const p = new URLSearchParams(paramsRef.current);
    if (v) p.set("zone_id", v); else p.delete("zone_id");
    p.delete("page");
    setParams(p, { replace: true });
  };
  const setQZone = (v: string) => {
    const p = new URLSearchParams(paramsRef.current);
    if (v) p.set("q_zone", v); else p.delete("q_zone");
    p.delete("page");
    setParams(p, { replace: true });
  };
  const setQPreset = (v: string) => {
    const p = new URLSearchParams(paramsRef.current);
    if (v) p.set("q_preset", v); else p.delete("q_preset");
    p.delete("page");
    setParams(p, { replace: true });
  };
  const setPage = (v: number) => {
    const p = new URLSearchParams(paramsRef.current);
    if (v > 1) p.set("page", String(v)); else p.delete("page");
    setParams(p, { replace: true });
  };
  /* Kotak cari terkontrol + debounce 300 ms: q lama diteruskan
     langsung ke query server, tiap ketikan satu permintaan dan
     skeleton berkedip (putaran 282). */
  const [searchText, setSearchText] = useState(q);
  useEffect(() => { setSearchText(q); }, [q]);
  useEffect(() => {
    if (searchText === q) return;
    const t = setTimeout(() => setQ(searchText), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchText]);
  /* Kotak cari tab Zone dan Preset terkontrol + debounce
     300ms seperti tab Splitter: pencarian kedua tab kini
     menyaring di server (putaran 302), jadi tiap ketikan
     tanpa debounce adalah satu permintaan API. */
  const [zoneSearchText, setZoneSearchText] = useState(qZone);
  useEffect(() => { setZoneSearchText(qZone); }, [qZone]);
  useEffect(() => {
    if (zoneSearchText === qZone) return;
    const t = setTimeout(() => setQZone(zoneSearchText), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [zoneSearchText]);
  const [presetSearchText, setPresetSearchText] = useState(qPreset);
  useEffect(() => { setPresetSearchText(qPreset); }, [qPreset]);
  useEffect(() => {
    if (presetSearchText === qPreset) return;
    const t = setTimeout(() => setQPreset(presetSearchText), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [presetSearchText]);
  const [splitterDrawer, setSplitterDrawer] = useState<{ edit: Splitter | null } | null>(null);
  const [zoneDrawer, setZoneDrawer] = useState<{ edit: Zone | null } | null>(null);
  const [presetDrawer, setPresetDrawer] = useState<{ edit: OnuPreset | null } | null>(null);
  const [delSplitter, setDelSplitter] = useState<Splitter | null>(null);
  const [delZone, setDelZone] = useState<Zone | null>(null);
  const [delPreset, setDelPreset] = useState<OnuPreset | null>(null);

  const anyDel = delSplitter !== null || delZone !== null || delPreset !== null;
  /* Daftar pilihan drawer menyegar selagi drawer-nya terbuka
     (putaran 298): zone/splitter/tipe yang terhapus operator
     lain lama tetap tampak bisa dipilih dari props beku. */
  const anyDrawer = splitterDrawer !== null || zoneDrawer !== null || presetDrawer !== null;
  const zones = useZones(anyDel || anyDrawer);
  const splitters = useQuery({
    placeholderData: keepPreviousData,
    queryKey: ["splitters", q, zoneId],
    queryFn: () => apiList<Splitter>(`/api/splitters${qs({ q, zone_id: zoneId })}`),
  });
  // Drawer preset butuh daftar splitter PENUH: daftar tab Splitter di atas
  // tersaring pencarian dan filter zone tab itu, sehingga pilihan splitter
  // preset ikut menyempit tanpa alasan.
  const allSplitters = useQuery({
    queryKey: ["splitters", "all"],
    queryFn: () => apiList<Splitter>("/api/splitters"),
    refetchInterval: anyDel || anyDrawer ? 15_000 : false,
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
    queryFn: () => apiList<OnuPreset>("/api/onu-presets"),
    refetchInterval: anyDel || anyDrawer ? 15_000 : false,
  });
  /* Daftar tab Zone dan Preset tersaring server (putaran
     302): q zone menilai nama ATAU external_id dan q preset
     menilai nama di backend, jadi baris di luar plafon
     daftar penuh tetap ketemu dan totalnya menilai himpunan
     tersaring. Daftar penuh zones dan presets di atas tetap
     sumber penjaga hapus, baris hidup dialog, dan pilihan
     drawer. */
  const zoneTab = useQuery({
    placeholderData: keepPreviousData,
    queryKey: ["zones", "tab", qZone],
    queryFn: () => apiList<Zone>(`/api/zones${qs({ q: qZone })}`),
    refetchInterval: anyDel || anyDrawer ? 15_000 : false,
  });
  const presetTab = useQuery({
    placeholderData: keepPreviousData,
    queryKey: ["onu-presets", "tab", qPreset],
    queryFn: () => apiList<OnuPreset>(`/api/onu-presets${qs({ q: qPreset })}`),
    refetchInterval: anyDel || anyDrawer ? 15_000 : false,
  });
  const onuTypes = useQuery({
    queryKey: ["onu-types"],
    queryFn: () => apiList<OnuType>("/api/onu-types"),
    refetchInterval: anyDrawer ? 15_000 : false,
  });
  /* Keadaan query daftar pilihan diteruskan ke tab dan drawer
     lewat stateOf di bawah: kosong, memuat, dan gagal tidak
     boleh terbaca sama (putaran 124). */
  /* Keadaan query daftar pilihan untuk tab dan drawer: kosong,
     memuat, dan gagal harus terbaca berbeda di permukaan yang
     hanya menerima array-nya (putaran 124). */
  const stateOf = (q: { isPending: boolean; error: Error | null; isFetching: boolean; refetch: () => void; data?: { items: unknown[]; total: number | null; truncated: boolean } }) => ({
    isPending: q.isPending,
    error: q.error?.message ?? null,
    isFetching: q.isFetching,
    onRetry: () => q.refetch(),
    truncated: listTruncation(q.data),
  });
  const removePreset = useMutation({
    mutationFn: (p: OnuPreset) => api<void>(`/api/onu-presets/${p.id}`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["onu-presets"] });
      setDelPreset(null);
      requestAnimationFrame(() => focusFirstVisible("[data-add-preset]"));
    },
  });

  /* Try Again TableCard ketiga tab yang berhasil melepas
     keadaan galat atau banner basi dari DOM bersama tombol
     yang terfokus, jadi fokus jatuh ke body tepat saat daftar
     pulih; pindah ke isian cari tab aktif, kontrol pertama
     yang sama dengan tujuan Reset filters tiap tab, ditunda
     satu frame; Try Again yang gagal lagi tetap dipulihkan
     Button ke tombolnya sendiri (pola ONU Types putaran 504). */
  const retryTab = async (refetch: () => Promise<{ isError: boolean }>) => {
    const r = await refetch();
    if (!r.isError) requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };

  /* Baris tab Zone dan Preset adalah hasil pencarian server
     (putaran 302): saringan klien lama di atas daftar
     terplafon membuang baris di luar baris termuat. */
  const zoneRows = zoneTab.data?.items ?? [];
  const presetRows = presetTab.data?.items ?? [];

  /* Alamat disamakan ke halaman tampil tab aktif (putaran
     485, pola ONU Types putaran 484): tautan page=99 lama
     menampilkan halaman terakhir ketiga tab (safePage di
     tiap tab) tetapi alamatnya tetap mengaku halaman 99,
     dan sesudah baris terakhir halaman akhir terhapus
     alamatnya ikut basi. Placeholder adalah baris saringan
     sebelumnya, jadi vonis halamannya tidak menilai daftar
     kini. PAGE_SIZE 20 sama di ketiga tab. */
  const activeList = tab === "splitter" ? splitters : tab === "zone" ? zoneTab : presetTab;
  const activeRowCount = tab === "splitter" ? splitters.data?.items.length : tab === "zone" ? zoneRows.length : presetRows.length;
  const activePages = Math.max(1, Math.ceil((activeRowCount ?? 0) / 20));
  useEffect(() => {
    if (activeList.isSuccess && !activeList.isPlaceholderData && page > activePages) setPage(activePages);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, activeList.isSuccess, activeList.isPlaceholderData, page, activePages]);

  /* Penjaga hapus backend menilai ONU, turunan, dan preset untuk
     splitter serta splitter, ONU, dan preset untuk zone. Hitungan
     turunan dan preset terbaca dari daftar penuh halaman ini,
     jadi tombol Hapus dan dialognya terhalang beralasan untuk
     ketiganya, bukan hanya ONU (putaran 268). */
  /* Query penjaga yang gagal tidak terbaca nol pemakaian:
     hapus tertahan sampai turunan dan rujukan preset
     terverifikasi (putaran 272). */
  /* Daftar terpotong plafon master (putaran 286) sekelas gagal
     dimuat untuk penjaga: turunan dan rujukan preset di luar
     baris termuat tidak terlihat, jadi hapus tertahan sampai
     pemakaian terverifikasi dari daftar utuh. */
  const guardUnverified = allSplitters.isError || presets.isError || allSplitters.isPending || presets.isPending
    || !!allSplitters.data?.truncated || !!presets.data?.truncated;
  /* Hitungan turunan/preset dari daftar terpotong adalah
     batas bawah, bukan angka persis (putaran 314): vonis
     terhalangnya sah, angkanya belum tentu total. Satu sumber
     untuk sebab tombol dan badan dialog hapus (putaran 597). */
  const splitterCounts = (s: Splitter) => ({
    children: (allSplitters.data?.items ?? []).filter((x) => x.parent_id === s.id).length,
    presetRefs: (presets.data?.items ?? []).filter((p) => p.splitter_id === s.id).length,
  });
  const splitterDeleteBlock = (s: Splitter): string | undefined => {
    if (s.onu_count > 0) return `Used by ${nf.format(s.onu_count)} ${pluralUnit("ONU", s.onu_count)}, cannot be deleted`;
    const { children, presetRefs } = splitterCounts(s);
    if (children > 0) return `Still has ${allSplitters.data?.truncated ? `at least ${nf.format(children)}` : nf.format(children)} descendant ${pluralUnit("splitter", children)}, cannot be deleted`;
    if (presetRefs > 0) return `Used by ${presets.data?.truncated ? `at least ${nf.format(presetRefs)}` : nf.format(presetRefs)} ${pluralUnit("preset", presetRefs)}, cannot be deleted`;
    if (guardUnverified) return "Usage could not be verified; retry loading the splitter and preset lists first";
    return undefined;
  };
  const zonePresetCount = (zoneId: number) =>
    (presets.data?.items ?? []).filter((p) => p.zone_id === zoneId).length;
  const zoneDeleteBlock = (zn: Zone): string | undefined => {
    const parts = [
      { count: zn.splitter_count, unit: "splitter" },
      { count: zn.onu_count, unit: "ONU" },
      { count: zonePresetCount(zn.id), unit: "preset" },
    ];
    /* Bagian preset countPhrase berasal dari baris termuat:
       daftar preset terpotong membuat angkanya batas bawah,
       dinyatakan apa adanya (putaran 314). */
    if (parts.some((p) => p.count > 0)) return `Used by ${countPhrase(parts)}${presets.data?.truncated && zonePresetCount(zn.id) > 0 ? " (preset count from loaded rows; the preset list is incomplete)" : ""}, cannot be deleted`;
    if (presets.isError || presets.isPending || presets.data?.truncated) return "Preset usage could not be verified yet; wait for the full preset list to load first";
    return undefined;
  };

  /* Baris hidup dialog hapus (putaran 290): penjaga di atas
     membaca daftar penuh yang segar, tetapi hitungan pada
     baris snapshot klik (onu_count splitter/preset, hitungan
     zone) bisa basi selagi dialog terbuka. Baris hilang dari
     daftar utuh berarti sudah tidak ada di daftar. */
  const delSplitterLive = delSplitter ? liveRowById(allSplitters.data?.items, delSplitter.id) : undefined;
  const delSplitterGone = !!delSplitter && allSplitters.isSuccess && !allSplitters.data?.truncated && !delSplitterLive;
  const delSplitterShown = delSplitterLive ?? delSplitter;
  const delZoneLive = delZone ? liveRowById(zones.data?.items, delZone.id) : undefined;
  const delZoneGone = !!delZone && zones.isSuccess && !zones.data?.truncated && !delZoneLive;
  const delZoneShown = delZoneLive ?? delZone;
  const delPresetLive = delPreset ? liveRowById(presets.data?.items, delPreset.id) : undefined;
  const delPresetGone = !!delPreset && presets.isSuccess && !presets.data?.truncated && !delPresetLive;
  const delPresetShown = delPresetLive ?? delPreset;

  /* Label identitas berkualifikasi (putaran 325): nama
     splitter unik per zone dan nama zone/preset unik per
     pemilik, jadi aria aksi tab, judul drawer, dan judul
     dialog hapus memakai label ini, dinilai dari daftar
     penuh halaman (bukan hasil saring tab) supaya baris
     senama di luar saringan tetap membedakan baris yang
     tampil. Teks nama terlihat tetap polos karena kolom
     Zone/External ID/Tipe di sebelahnya sudah membedakan
     secara visual. */
  const splitterLabel = (s: Splitter) =>
    splitterLabelOf(allSplitters.data?.items ?? [], s, !!allSplitters.data?.truncated);
  const zoneLabel = (zn: Zone) =>
    zoneLabelOf(zones.data?.items ?? [], zn, !!zones.data?.truncated);
  const presetLabel = (p: OnuPreset) =>
    presetLabelOf(presets.data?.items ?? [], p, !!presets.data?.truncated,
      (row) => (onuTypes.data?.items ?? []).find((t) => t.id === row.onu_type_id)?.name);

  /* Drawer Add/Edit dan konfirmasi Delete ketiga tab dibuka
     manual dari keadaan halaman ini, bukan Dialog.Trigger
     Radix, jadi pemicunya menyatakan haspopup dan expanded
     dialognya sendiri seperti pemicu profil TR-069 (putaran
     374, pola putaran 372). Node Add yang sama dipakai judul,
     baris filter mobile, dan keadaan kosong, jadi satu
     penanda di sini menutup ketiganya. Delete terhalang tetap
     membuka konfirmasi yang menyebut sebabnya, jadi
     haspopup-nya tidak bersyarat (pola bulk putaran 373). */
  const addButton = isManager ? (
    tab === "splitter"
      ? <Button variant="fiber" data-add-splitter aria-haspopup="dialog" aria-expanded={splitterDrawer !== null && splitterDrawer.edit === null} onClick={() => setSplitterDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add splitter</Button>
      : tab === "zone"
        ? <Button variant="fiber" data-add-zone aria-haspopup="dialog" aria-expanded={zoneDrawer !== null && zoneDrawer.edit === null} onClick={() => setZoneDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add zone</Button>
        : <Button variant="fiber" data-add-preset aria-haspopup="dialog" aria-expanded={presetDrawer !== null && presetDrawer.edit === null} onClick={() => setPresetDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add preset</Button>
  ) : null;
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. Kondisi mengikuti tab
   * aktif dan data TANPA filter: pencarian/filter aktif bukan keadaan
   * kosong sungguhan, tombol tambah tetap tampil di judul/baris filter
   * dan teks kosong tab menyatakan tidak ada yang cocok. */
  const isEmpty =
    tab === "splitter"
      ? splitters.isSuccess && !splitters.isPlaceholderData && (splitters.data?.items ?? []).length === 0 && q.trim() === "" && zoneId === ""
      : tab === "zone"
        ? zones.isSuccess && (zones.data?.items ?? []).length === 0
        : presets.isSuccess && (presets.data?.items ?? []).length === 0;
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
        <>
        <MasterListNote list={presetTab.data} noun="presets" hint="Use search to narrow the list." className="mb-6" />
        <PresetTab
          labelOf={presetLabel}
          query={{ ...presetTab, data: presetTab.data ? presetRows : undefined, refetch: () => retryTab(presetTab.refetch) }}
          totalNote={presetTab.data?.truncated ? `counted from loaded rows (list incomplete: first ${nf.format(presetTab.data.items.length)} of ${nf.format(presetTab.data.total ?? 0)} matching presets).` : undefined}
          onuTypes={onuTypes.data?.items ?? []}
          typesState={stateOf(onuTypes)}
          zones={zones.data?.items ?? []}
          splitters={allSplitters.data?.items ?? []}
          zonesTruncated={!!zones.data?.truncated}
          splittersTruncated={!!allSplitters.data?.truncated}
          q={presetSearchText} serverQ={qPreset} onQChange={setPresetSearchText}
          page={page} onPageChange={setPage}
          isManager={isManager}
          emptyAction={addButton ?? undefined}
          addAction={stickyAdd}
          onEdit={(p) => setPresetDrawer({ edit: p })}
          onDelete={setDelPreset}
          editingId={presetDrawer?.edit?.id ?? null}
          deletingId={delPreset?.id ?? null}
        />
        </>
      ) : tab === "splitter" ? (
        <>
        <MasterListNote list={splitters.data} noun="splitters" hint="Use search or the zone filter to narrow the list." className="mb-6" />
        <SplitterTab
          labelOf={splitterLabel}
          query={{ ...splitters, data: splitters.data?.items, refetch: () => retryTab(splitters.refetch) }}
          totalNote={splitters.data?.truncated ? `counted from loaded rows (list incomplete: first ${nf.format(splitters.data.items.length)} of ${nf.format(splitters.data.total ?? 0)} matching splitters).` : undefined}
          zones={zones.data?.items ?? []}
          zonesState={stateOf(zones)}
          q={searchText} serverQ={q} onQChange={setSearchText}
          zoneId={zoneId} onZoneIdChange={setZoneId}
          page={page} onPageChange={setPage}
          isManager={isManager}
          emptyAction={addButton ?? undefined}
          addAction={stickyAdd}
          onEdit={(s) => setSplitterDrawer({ edit: s })}
          onDelete={setDelSplitter}
          editingId={splitterDrawer?.edit?.id ?? null}
          deletingId={delSplitter?.id ?? null}
          deleteBlock={splitterDeleteBlock}
        />
        </>
      ) : (
        <>
        <MasterListNote list={zoneTab.data} noun="zones" hint="Use search to narrow the list." className="mb-6" />
        <ZoneTab
          labelOf={zoneLabel}
          query={{ ...zoneTab, data: zoneTab.data ? zoneRows : undefined, refetch: () => retryTab(zoneTab.refetch) }}
          totalNote={zoneTab.data?.truncated ? `counted from loaded rows (list incomplete: first ${nf.format(zoneTab.data.items.length)} of ${nf.format(zoneTab.data.total ?? 0)} matching zones).` : undefined}
          q={zoneSearchText} serverQ={qZone} onQChange={setZoneSearchText}
          page={page} onPageChange={setPage}
          isManager={isManager}
          emptyAction={addButton ?? undefined}
          addAction={stickyAdd}
          onEdit={(zn) => setZoneDrawer({ edit: zn })}
          onDelete={setDelZone}
          editingId={zoneDrawer?.edit?.id ?? null}
          deletingId={delZone?.id ?? null}
          deleteBlock={zoneDeleteBlock}
        />
        </>
      )}
      </div>

      {splitterDrawer && (
        <SplitterDrawer edit={splitterDrawer.edit} editLabel={splitterDrawer.edit ? splitterLabel(splitterDrawer.edit) : undefined} zones={zones.data?.items ?? []} zonesState={stateOf(zones)}
                        onClose={() => setSplitterDrawer(null)} />
      )}
      {zoneDrawer && <ZoneDrawer edit={zoneDrawer.edit} editLabel={zoneDrawer.edit ? zoneLabel(zoneDrawer.edit) : undefined} onClose={() => setZoneDrawer(null)} />}
      {presetDrawer && (
        <PresetDrawer edit={presetDrawer.edit} editLabel={presetDrawer.edit ? presetLabel(presetDrawer.edit) : undefined} zones={zones.data?.items ?? []} zonesState={stateOf(zones)}
                      splitters={allSplitters.data?.items ?? []} splittersState={stateOf(allSplitters)} types={onuTypes.data?.items ?? []} typesState={stateOf(onuTypes)}
                      onClose={() => setPresetDrawer(null)} />
      )}
      {delPreset && delPresetShown && (
        <Confirm
          title={`Delete ${presetLabel(delPresetShown)}?`}
          body={delPresetGone
            ? "This preset no longer appears in the list. Close this dialog and check the list again."
            : delPresetShown.onu_count > 0
            ? `This preset is used by ${nf.format(delPresetShown.onu_count)} ${pluralUnit("ONU", delPresetShown.onu_count)}. Remove the preset from ${delPresetShown.onu_count === 1 ? "that ONU" : "those ONUs"} first, then this preset can be deleted.`
            : "The preset will be permanently deleted."}
          action="Delete"
          /* Baris hilang dan pemakaian sudah kalimat badan,
             sebab kaki yang sama dibuang (putaran 594). */
          disabled={delPresetGone || delPresetShown.onu_count > 0}
          busy={removePreset.isPending}
          error={removePreset.error?.message}
          onConfirm={() => removePreset.mutate(delPresetShown)}
          onClose={() => { removePreset.reset(); setDelPreset(null); }}
        />
      )}
      {delSplitter && delSplitterShown && (
        <Confirm
          title={`Delete ${splitterLabel(delSplitterShown)}?`}
          /* Badan bercabang per sebab seperti zone dan speed
             profile (putaran 597): sebab belum terverifikasi
             lama ikut disuruh memindahkan pemakai yang belum
             tentu ada, dan sebab pemakaian dinyatakan dua kali
             (cannot be deleted yet lalu can be deleted). */
          body={delSplitterGone
            ? "This splitter no longer appears in the list. Close this dialog and check the list again."
            : delSplitterShown.onu_count > 0
            ? `This splitter is used by ${nf.format(delSplitterShown.onu_count)} ${pluralUnit("ONU", delSplitterShown.onu_count)}. Move or update ${delSplitterShown.onu_count === 1 ? "that ONU" : "those ONUs"} first, then this splitter can be deleted.`
            : splitterCounts(delSplitterShown).children > 0
              ? `This splitter still has ${allSplitters.data?.truncated ? `at least ${nf.format(splitterCounts(delSplitterShown).children)}` : nf.format(splitterCounts(delSplitterShown).children)} descendant ${pluralUnit("splitter", splitterCounts(delSplitterShown).children)}. Move or update them first, then this splitter can be deleted.`
              : splitterCounts(delSplitterShown).presetRefs > 0
                ? `This splitter is used by ${presets.data?.truncated ? `at least ${nf.format(splitterCounts(delSplitterShown).presetRefs)}` : nf.format(splitterCounts(delSplitterShown).presetRefs)} ${pluralUnit("preset", splitterCounts(delSplitterShown).presetRefs)}. Change ${splitterCounts(delSplitterShown).presetRefs === 1 ? "that preset" : "those presets"} first, then this splitter can be deleted.`
                : guardUnverified
                  ? "Splitter usage could not be verified yet. Retry loading the splitter and preset lists, then try again."
                  : "The splitter will be permanently deleted."}
          action="Delete"
          disabled={delSplitterGone || !!splitterDeleteBlock(delSplitterShown)}
          busy={removeSplitter.isPending}
          error={removeSplitter.error?.message}
          onConfirm={() => removeSplitter.mutate(delSplitterShown)}
          onClose={() => { removeSplitter.reset(); setDelSplitter(null); }}
        />
      )}
      {delZone && delZoneShown && (
        <Confirm
          title={`Delete ${zoneLabel(delZoneShown)}?`}
          body={delZoneGone
            ? "This zone no longer appears in the list. Close this dialog and check the list again."
            : zoneDeleteBlock(delZoneShown) && (delZoneShown.splitter_count > 0 || delZoneShown.onu_count > 0 || zonePresetCount(delZoneShown.id) > 0)
            ? `This zone is used by ${countPhrase([{ count: delZoneShown.splitter_count, unit: "splitter" }, { count: delZoneShown.onu_count, unit: "ONU" }, { count: zonePresetCount(delZoneShown.id), unit: "preset" }])}${presets.data?.truncated && zonePresetCount(delZoneShown.id) > 0 ? " (preset count from loaded rows; the preset list is incomplete)" : ""}. Move or update ${movePhrase([{ count: delZoneShown.splitter_count, unit: "splitter" }, { count: delZoneShown.onu_count, unit: "ONU" }, { count: zonePresetCount(delZoneShown.id), unit: "preset" }])} first, then this zone can be deleted.`
            : zoneDeleteBlock(delZoneShown)
              ? "Preset usage could not be verified yet. Wait for the full preset list to load, then try again."
              : "The zone will be permanently deleted."}
          action="Delete"
          disabled={delZoneGone || !!zoneDeleteBlock(delZoneShown)}
          busy={removeZone.isPending}
          error={removeZone.error?.message}
          onConfirm={() => removeZone.mutate(delZoneShown)}
          onClose={() => { removeZone.reset(); setDelZone(null); }}
        />
      )}
    </>
  );
}
