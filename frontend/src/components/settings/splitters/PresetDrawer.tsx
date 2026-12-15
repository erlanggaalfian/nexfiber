/** Drawer tambah/edit preset ONU (dipindah utuh dari pages/settings/Splitters.tsx,
 *  Tahap 2C — tanpa perubahan perilaku/tampilan).
 *  Tidak ada halaman preset khusus di router (main.tsx di luar cakupan area
 *  ini), jadi manajemen preset tinggal di tab ketiga halaman ini — preset
 *  terikat zone/splitter, jadi ini tempatnya yang paling masuk akal tanpa
 *  menambah route baru. */
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useForm, useWatch, type Resolver } from "react-hook-form";
import * as z from "zod";
import { masterName, snapshotConflict, withinCodePoints } from "../../../lib/formSchemas";
import { cleanProfileName } from "../../../lib/profileName";
import { Drawer, Field, FieldGroup, FilterStateNote, formGrid2, input } from "../../crud";
import { NoticeBanner, nf, onuTypeNameOf, profileLabel, splitterLabelOf, zoneLabelOf, kindIs } from "../../data";
import { Radios } from "../../onu/modals/ModalShell";
import {
  api, apiList, listTruncation, qs, type OnuPreset, type OnuType, type SpeedProfile, type Splitter, type Vlan, type Zone,
} from "../../../lib/api";
import { useServerNameCheck } from "../../../lib/nameCheck";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { useAuth } from "../../../lib/auth";
import type { OptionsState } from "./types";

/* wan_mode dinilai pada nilai efektifnya: preset Bridging
   ber-wan_mode warisan di luar enum lama gagal validasi pada
   isian yang tidak tampil, tanpa galat terlihat, padahal nilai
   terkirimnya webpage (putaran 282). onu_mode tersimpan di
   luar enum lewat apa adanya seperti bypass putaran 282 lain. */
const makePresetSchema = (edit: OnuPreset | null) => z.object({
  name: masterName(),
  onu_type_id: z.string().min(1, "Select an ONU type"),
  vlan: z.string().refine(
    (v) => v === "" || (/^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 4094),
    "VLAN must be 1 to 4094"),
  /* Backend menerima nama profil sampai 100 karakter dan nama
     profil speed sendiri sampai 61: batas 50 lama menolak
     profil sah ber-nama 51-61 karakter yang dipilih dari
     daftarnya sendiri (putaran 270). */
  download_profile: z.string().refine(withinCodePoints(100), "Maximum 100 characters"),
  upload_profile: z.string().refine(withinCodePoints(100), "Maximum 100 characters"),
  onu_mode: z.string().refine((v) => v === edit?.onu_mode || v === "routing" || v === "bridging", "Select a valid ONU mode"),
  wan_mode: z.string(),
  zone_id: z.string(),
  splitter_id: z.string(),
}).superRefine((f, ctx) => {
  if (f.onu_mode === "routing" && !["webpage", "dhcp", "static", "pppoe"].includes(f.wan_mode)) {
    ctx.addIssue({ code: "custom", path: ["wan_mode"], message: "Select a valid WAN mode" });
  }
});
type PresetForm = z.infer<ReturnType<typeof makePresetSchema>>;

export function PresetDrawer({ edit, editLabel, zones, splitters, types, typesState, zonesState, splittersState, onClose }: {
  edit: OnuPreset | null;
  /** Label judul berkualifikasi tipe dari halaman
      (putaran 325). */
  editLabel?: string;
  zones: Zone[]; splitters: Splitter[]; types: OnuType[];
  /** Keadaan query daftar pilihan: memuat, gagal, dan kosong
   *  sungguhan harus terbaca berbeda di tiap select
   *  (putaran 124). */
  typesState: OptionsState;
  zonesState: OptionsState;
  splittersState: OptionsState;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const { register, handleSubmit, watch, formState, control, setValue } = useForm<PresetForm>({
    resolver: zodResolver(makePresetSchema(edit)) as Resolver<PresetForm>,
    mode: "onTouched",
    defaultValues: {
      name: edit?.name ?? "",
      onu_type_id: edit?.onu_type_id ? String(edit.onu_type_id) : "",
      vlan: edit?.vlan ? String(edit.vlan) : "",
      download_profile: edit?.download_profile ?? "",
      upload_profile: edit?.upload_profile ?? "",
      onu_mode: (edit?.onu_mode ?? "routing") as PresetForm["onu_mode"],
      wan_mode: (edit?.wan_mode ?? "dhcp") as PresetForm["wan_mode"],
      zone_id: edit?.zone_id ? String(edit.zone_id) : "",
      splitter_id: edit?.splitter_id ? String(edit.splitter_id) : "",
    },
  });
  // Pilihan splitter mengikuti zone terpilih: pasangan zone dan splitter
  // yang tidak cocok ditolak backend, jadi pilihan yang pasti ditolak
  // tidak ditawarkan. Splitter tersimpan tetap tampil saat mengubah
  // preset lama yang zone-nya belum dipilih.
  const zoneId = useWatch({ control, name: "zone_id" });
  const splitterId = useWatch({ control, name: "splitter_id" });
  const onuTypeId = useWatch({ control, name: "onu_type_id" });
  const onuMode = useWatch({ control, name: "onu_mode" });
  const wanMode = useWatch({ control, name: "wan_mode" });
  const vlanValue = useWatch({ control, name: "vlan" });
  const downloadProfile = useWatch({ control, name: "download_profile" });
  const uploadProfile = useWatch({ control, name: "upload_profile" });
  // Profil speed dipilih dari daftar nyata per arah, bukan teks bebas:
  // preset menyimpan nama profil dan Authorize mencocokkannya per nama,
  // jadi salah ketik membuat preset diam-diam tidak mengisi speed.
  /* Daftar pilihan menyegar selagi drawer terbuka (putaran
     298): penilaian profil/VLAN terpilih hilang lama membaca
     daftar beku saat drawer dibuka. */
  const profiles = useQuery({
    queryKey: ["speed-profiles", "all"],
    queryFn: () => apiList<SpeedProfile>("/api/speed-profiles"),
    refetchInterval: 15_000,
  });
  // VLAN dipilih dari nomor yang benar-benar ada di master, bukan teks
  // bebas: preset menyimpan nomornya dan Authorize mencocokkannya ke
  // daftar VLAN OLT tujuan, jadi nomor karangan membuat preset diam-diam
  // tidak mengisi VLAN. Nomor sama di beberapa OLT digabung satu pilihan.
  const vlans = useQuery({
    queryKey: ["vlans", "all"],
    queryFn: () => apiList<Vlan>("/api/vlans"),
    refetchInterval: 15_000,
  });
  /* Nomor yang di semua OLT dalam scope hanya ada sebagai VLAN
     management ditolak backend sebagai VLAN utama preset
     (putaran 266): opsinya mati berlabel, bukan ditawarkan apa
     adanya lalu ditolak sesudah kirim. */
  const vlanOptions = (() => {
    const byNumber = new Map<number, { names: string[]; usable: boolean }>();
    for (const v of vlans.data?.items ?? []) {
      const entry = byNumber.get(v.vlan_id) ?? { names: [], usable: false };
      if (!entry.names.includes(v.name)) entry.names.push(v.name);
      if (!kindIs(v.type, "management")) entry.usable = true;
      byNumber.set(v.vlan_id, entry);
    }
    return [...byNumber.entries()].sort((a, b) => a[0] - b[0]);
  })();
  const profileOptions = (direction: "download" | "upload", current: string) => {
    const rows = (profiles.data?.items ?? []).filter((p) => kindIs(p.direction, direction));
    const known = rows.some((p) => p.name === current);
    /* Preset menyimpan nama profil dan backend mencocokkan
       nama bersihnya: nama bersih sama dari ember OLT berbeda
       adalah satu pilihan tersimpan, bukan beberapa pilihan
       berbeda (putaran 300). Laju hanya disebut bila semua
       ember sepakat satu laju; bila tidak, labelnya menyatakan
       pencocokan berbasis nama. */
    const byClean = new Map<string, { name: string; speeds: Set<number> }>();
    for (const p of rows) {
      const cleaned = (cleanProfileName(p.name) ?? p.name).toLowerCase();
      const entry = byClean.get(cleaned) ?? { name: p.name, speeds: new Set<number>() };
      if (p.name === current) entry.name = current;
      entry.speeds.add(p.speed_kbps);
      byClean.set(cleaned, entry);
    }
    const options = [...byClean.values()];
    return (
      <>
        <option value="">No profile</option>
        {options.map((o) => (
          <option key={o.name} value={o.name}>{o.speeds.size === 1 ? profileLabel(o.name, [...o.speeds][0]) : `${o.name} · multiple speeds`}</option>
        ))}
        {/* Nama lama yang tidak ada lagi di daftar tetap tampil supaya
            nilai tersimpan tidak hilang diam-diam saat drawer dibuka,
            berlabel keadaannya seperti cadangan tipe dan zone di
            drawer ini: nama polos lama terbaca pilihan daftar biasa
            padahal profil itu tidak ada di daftar (putaran 260). */}
        {current && !known && <option value={current}>{profiles.isPending ? `${current} (loading)` : `${current} (saved)`}</option>}
      </>
    );
  };
  const splitterOptions = splitters.filter((sp) =>
    !zoneId || String(sp.zone_id) === zoneId || String(sp.id) === splitterId);
  /* Pembersihan splitter hanya sesudah zone berubah dari nilai
     awal: pasangan zone/splitter warisan yang tidak cocok lama
     dibersihkan diam-diam saat drawer dibuka, sehingga simpan
     suntingan lain ikut menghapus rujukan splitter-nya tanpa
     sebab tampil. Pasangan warisan kini ditahan berlabel di
     isian Splitter (splitterError di bawah) sampai operator
     memilih sendiri (putaran 272, pola SplitterDrawer). */
  const initialZone = useRef(edit?.zone_id ? String(edit.zone_id) : "");
  useEffect(() => {
    if (!zoneId || !splitterId || zoneId === initialZone.current) return;
    const current = splitters.find((sp) => String(sp.id) === splitterId);
    if (current && String(current.zone_id) !== zoneId) {
      setValue("splitter_id", "", { shouldDirty: true });
    }
  }, [zoneId, splitterId, splitters, setValue]);
  /* Referensi preset dinilai backend terhadap keadaan akhir
     (_validate_preset_refs): tipe wajib aktif, nomor VLAN wajib ada
     sebagai VLAN aktif non-management, nama profil wajib cocok
     profil aktif (dibersihkan + huruf kecil), zone dan splitter
     wajib ada. Nilai tersimpan yang tidak lagi sah lama tetap
     terkirim menjadi galat umum; kini galatnya di isian dan
     Simpan tertahan (putaran 266). Daftar yang belum termuat atau
     gagal tidak mengarang halangan. */
  const typesLoaded = !typesState.isPending && !typesState.error;
  const selectedType = types.find((t) => String(t.id) === onuTypeId);
  const typeError = onuTypeId && typesLoaded
    ? !selectedType
      ? typesState.truncated ? undefined : "The selected ONU type is no longer available. Select another type."
      : !selectedType.is_active ? "The selected ONU type is inactive. Select an active type."
        : undefined
    : undefined;
  const selectedVlan = vlanOptions.find(([num]) => String(num) === vlanValue);
  const vlanError = vlanValue && vlans.isSuccess
    ? !selectedVlan
      ? vlans.data?.truncated ? undefined : "This VLAN number is no longer in the master VLANs. Select another VLAN."
      : !selectedVlan[1].usable && !vlans.data?.truncated ? "This VLAN is a management VLAN and cannot be the preset's primary VLAN. Select another VLAN."
        : undefined
    : undefined;
  const profileError = (direction: "download" | "upload", current: string) => {
    if (!current || !profiles.isSuccess) return undefined;
    const cleaned = (cleanProfileName(current) ?? current).toLowerCase();
    const known = (profiles.data?.items ?? []).some((p) => kindIs(p.direction, direction)
      && (cleanProfileName(p.name) ?? p.name).toLowerCase() === cleaned);
    return known || profiles.data?.truncated ? undefined
      : `This ${direction} profile is no longer available. Select another profile or No profile.`;
  };
  const downError = profileError("download", downloadProfile);
  const upError = profileError("upload", uploadProfile);
  const zoneError = zoneId && !zonesState.isPending && !zonesState.error && !zonesState.truncated
    && !zones.some((zn) => String(zn.id) === zoneId)
    ? "The selected zone is no longer available. Select another zone or No zone."
    : undefined;
  const selectedSplitter = splitters.find((sp) => String(sp.id) === splitterId);
  const splitterError = splitterId && !splittersState.isPending && !splittersState.error && !splittersState.truncated
    && !selectedSplitter
    ? "The selected splitter is no longer available. Select another splitter or No splitter."
    : selectedSplitter && zoneId && String(selectedSplitter.zone_id) !== zoneId
      ? "The selected splitter is in a different zone. Select a splitter in this zone or No splitter."
      : undefined;
  /* Nama preset unik per pemilik (huruf kecil): duplikat lama
     terkirim menjadi konflik umum di kaki drawer. Ember
     pemiliknya pemilik preset saat ubah, dan penulisnya
     sendiri saat buat (Superadmin menulis atas namanya,
     Admin atas nama pemiliknya sendiri) (putaran 270). */
  const { me } = useAuth();
  /* Daftar preset ini juga sumber baris hidup drawer: konflik
     suntingan bersamaan dinilai dari baris server kini, bukan
     snapshot saat drawer dibuka (putaran 288, pola konflik
     profil TR-069 putaran 285). Penyegaran 15 detik selagi
     drawer edit terbuka supaya baris hidupnya tidak membeku. */
  const presetList = useQuery({
    queryKey: ["onu-presets"],
    queryFn: () => apiList<OnuPreset>("/api/onu-presets"),
    /* Mode buat ikut menyegar (putaran 298): penilaian nama
       duplikat membaca daftar yang sama. */
    refetchInterval: 15_000,
  });
  const live = edit ? (presetList.data?.items ?? []).find((p) => p.id === edit.id) ?? null : null;
  const watchedName = watch("name");
  const nameOwner = edit ? edit.owner_id : me.id;
  /* Keunikan nama dinilai lewat pencarian server q
     (putaran 304, pola F303-3 Authorize): daftar preset
     terplafon MASTER_LIST_MAX, jadi ganti nama lama tertahan
     sebagai belum terverifikasi walau server bisa
     menjawabnya. q ter-scope pemilik yang sama dengan
     keunikannya, jadi kecocokan persis selalu ikut bila
     ada; hasil q yang ikut terpotong tetap belum
     terverifikasi. Duplikat positif dari daftar maupun q
     sama-sama bukti. */
  const nameTrimmed = watchedName.trim();
  const nameChanged = !edit || nameTrimmed.toLowerCase() !== edit.name.toLowerCase();
  const nameCheck = useServerNameCheck<OnuPreset>({
    queryKey: ["onu-presets", "name-check"],
    term: nameTrimmed,
    enabled: nameChanged && !/[\u0000-\u001f\u007f]/.test(nameTrimmed)
      && withinCodePoints(100)(nameTrimmed),
    queryFn: (term) => apiList<OnuPreset>(`/api/onu-presets${qs({ q: term })}`),
    matches: (p) => p.id !== edit?.id && p.owner_id === nameOwner
      && p.name.toLowerCase() === nameTrimmed.toLowerCase(),
  });
  const nameError = nameTrimmed !== ""
    && (nameCheck.taken || (presetList.isSuccess
      && (presetList.data?.items ?? []).some((p) => p.id !== edit?.id
        && p.owner_id === nameOwner
        && p.name.toLowerCase() === nameTrimmed.toLowerCase())))
    ? "A preset with this name already exists. Choose another name."
    : undefined;
  /* Katalog penjaga yang gagal tidak terbaca nol: nama baru
     tertahan sampai keunikannya terverifikasi (putaran 282).
     Daftar utuh tanpa duplikat atau hasil q utuh tanpa
     kecocokan persis sama-sama membuktikan nama bebas
     (putaran 304); daftar yang masih dimuat sekelas gagal
     dimuat selama pemeriksaan q belum menjawab untuk nama
     kini (putaran 292). */
  const nameVerifiedFree = (presetList.isSuccess && !presetList.data?.truncated)
    || nameCheck.verifiedFree;
  const guardBlock = !nameChanged || nameTrimmed === "" || nameError || nameVerifiedFree
    ? undefined
    : nameCheck.isError
      ? "Preset name uniqueness could not be verified. Retry loading it first."
      : nameCheck.truncated
        ? "Preset name uniqueness could not be verified yet: too many presets match this name search."
        : nameCheck.checkable
          ? "Preset name uniqueness is still being checked, so it could not be verified yet."
          : presetList.isPending
            ? "The preset list is still loading, so name uniqueness could not be verified yet."
            : presetList.isError
              ? "The preset list failed to load, so name uniqueness could not be verified. Retry loading it first."
              : presetList.data?.truncated
                ? `The preset list is incomplete (first ${nf.format(presetList.data.items.length)} of ${nf.format(presetList.data.total ?? 0)} loaded), so name uniqueness could not be verified.`
                : undefined;
  /* Baris edit yang hilang dari daftar penuh (dihapus dari
     tempat lain selagi drawer terbuka) dinyatakan dan menahan
     simpan: bentuk lama PATCH baris yang sudah tidak ada dan
     berakhir galat umum di kaki drawer, tanpa banner konflik
     karena baris hidupnya kosong (putaran 294, pola dialog
     hapus putaran 290). Daftar terpotong tidak menilai hilang:
     baris di luar potongan memang tidak terlihat. */
  const editGone = !!edit && presetList.isSuccess && !presetList.data?.truncated && !live;
  const goneBlock = editGone
    ? "This preset no longer appears in the list. Close this drawer and check the list again."
    : undefined;
  const presetBlocked = goneBlock ?? nameError ?? guardBlock ?? typeError ?? vlanError ?? downError ?? upError ?? zoneError ?? splitterError;
  /* Sebab kaki hanya penahan yang belum tampil di mana pun
     (putaran 588, pola ONU type putaran 587): galat isian
     nama/tipe/VLAN/profil/zone/splitter dan banner baris
     hilang sudah menyatakan sebabnya, mengulangnya di kaki
     drawer menduplikasi kalimat yang sama. Penahan Save
     tetap presetBlocked penuh. */
  const footerBlock = guardBlock;

  const buildBody = (f: PresetForm) => {
      const full = {
        name: f.name, onu_type_id: Number(f.onu_type_id),
        vlan: f.vlan ? Number(f.vlan) : null,
        download_profile: f.download_profile || null,
        upload_profile: f.upload_profile || null,
        /* Bridging tidak punya Mode WAN layanan: kirim webpage seperti
           modal Mode ONU, kalau tidak backend menolak 422 (putaran 106). */
        onu_mode: f.onu_mode, wan_mode: f.onu_mode === "routing" ? f.wan_mode : "webpage",
        zone_id: f.zone_id ? Number(f.zone_id) : null,
        splitter_id: f.splitter_id ? Number(f.splitter_id) : null,
      };
      /* PATCH hanya field yang berubah (OnuPresetPatch PatchModel):
         kiriman penuh lama menilai ulang rujukan tersimpan
         (tipe/VLAN/profil yang kini basi) dan menimpa suntingan
         bersamaan; wan_mode efektif bridging dibandingkan apa
         adanya supaya preset bridging warisan ber-wan layanan
         terkoreksi sekali menjadi webpage (putaran 278). */
      const body: Record<string, unknown> = edit ? {} : full;
      if (edit) {
        if (full.name !== edit.name) body.name = full.name;
        if (full.onu_type_id !== edit.onu_type_id) body.onu_type_id = full.onu_type_id;
        if (full.vlan !== (edit.vlan ?? null)) body.vlan = full.vlan;
        if (full.download_profile !== (edit.download_profile ?? null)) body.download_profile = full.download_profile;
        if (full.upload_profile !== (edit.upload_profile ?? null)) body.upload_profile = full.upload_profile;
        if (full.onu_mode !== edit.onu_mode) body.onu_mode = full.onu_mode;
        if (full.wan_mode !== edit.wan_mode) body.wan_mode = full.wan_mode;
        if (full.zone_id !== (edit.zone_id ?? null)) body.zone_id = full.zone_id;
        if (full.splitter_id !== (edit.splitter_id ?? null)) body.splitter_id = full.splitter_id;
      }
      return body;
  };
  const save = useMutation({
    mutationFn: (f: PresetForm) => {
      const body = buildBody(f);
      return edit
        ? api<OnuPreset>(`/api/onu-presets/${edit.id}`, { method: "PATCH", json: body })
        : api<OnuPreset>("/api/onu-presets", { method: "POST", json: body });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["onu-presets"] });
      onClose();
    },
  });
  /* Galat simpan lama dibersihkan saat isian berubah (pola
     drawer profil TR-069 putaran 125, putaran 128). */
  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    const sub = watch(() => { if (saveRef.current.isError) saveRef.current.reset(); });
    return () => sub.unsubscribe();
  }, [watch]);
  /* Dirty dinilai dari body PATCH efektif, bukan teks mentah
     RHF: nilai kanonis-sama (nama ber-spasi tepi, VLAN ber-nol
     depan) lama menyalakan Save untuk simpan tanpa perubahan
     yang tertutup seolah tersimpan (putaran 282, pola F281-22).
     Parse gagal jatuh ke dirty mentah supaya Save tetap bisa
     menampilkan galat isiannya. */
  const effectiveDirty = (() => {
    if (!edit) return formState.isDirty;
    const parsed = makePresetSchema(edit).safeParse(watch());
    return parsed.success ? Object.keys(buildBody(parsed.data)).length > 0 : formState.isDirty;
  })();
  /* Konflik suntingan bersamaan (putaran 288): field dalam
     payload efektif yang juga berubah di server sejak drawer
     dibuka dinyatakan, bukan ditimpa diam-diam. wan_mode
     dinilai pada nilai efektifnya seperti buildBody. */
  const presetStr = (p: OnuPreset) => ({
    name: p.name,
    onu_type_id: p.onu_type_id ? String(p.onu_type_id) : "",
    vlan: p.vlan ? String(p.vlan) : "",
    download_profile: p.download_profile ?? "",
    upload_profile: p.upload_profile ?? "",
    onu_mode: p.onu_mode, wan_mode: p.wan_mode,
    zone_id: p.zone_id ? String(p.zone_id) : "",
    splitter_id: p.splitter_id ? String(p.splitter_id) : "",
  });
  const conflict = (() => {
    if (!edit || !live) return false;
    const parsed = makePresetSchema(edit).safeParse(watch());
    if (!parsed.success) return false;
    const v = parsed.data;
    const payloadKeys = Object.keys(buildBody(v));
    return snapshotConflict(presetStr(edit), {
      name: v.name,
      onu_type_id: v.onu_type_id,
      vlan: v.vlan ? String(Number(v.vlan)) : "",
      download_profile: v.download_profile,
      upload_profile: v.upload_profile,
      onu_mode: v.onu_mode,
      wan_mode: v.onu_mode === "routing" ? v.wan_mode : "webpage",
      zone_id: v.zone_id,
      splitter_id: v.splitter_id,
    }, presetStr(live), (k) => payloadKeys.includes(k));
  })();
  return (
    <Drawer
      title={edit ? `Edit ${editLabel ?? edit.name}` : "Add preset"}
      onClose={onClose}
      dirty={effectiveDirty}
      disabled={(edit ? !effectiveDirty : false) || !!presetBlocked}
      disabledReason={footerBlock}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
      {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This preset no longer appears in the list. It may have been deleted while you were editing; close this drawer and check the list again.</NoticeBanner>}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This preset changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
      <Field label="Name" required error={formState.errors.name?.message ?? nameError}>
        {/* Placeholder contoh seperti isian nama drawer lain
            (Splitter, Zone, Tipe ONU, profil): isian nama
            preset ini satu-satunya tanpa petunjuk isi
            (putaran 148). */}
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" placeholder="Example: Standard package" {...register("name")} />
      </Field>
      <Field label="ONU Type" required error={formState.errors.onu_type_id?.message ?? typeError}
             hint={!typesState.isPending && !typesState.error && types.length === 0 ? "No ONU types yet. Create a type in Settings, ONU Types." : undefined}>
        <select className={input} aria-describedby={typesState.isPending || typesState.error || typesState.truncated ? "preset-type-note" : undefined} {...register("onu_type_id")}>
          <option value="">Select a type…</option>
          {/* Tipe terpilih yang hilang dari daftar (daftar dimuat,
              gagal, atau tipe terhapus selagi drawer terbuka)
              tetap tampil berlabel keadaannya seperti opsi
              cadangan Splitter di drawer yang sama: cadangan dari
              nilai edit saja meninggalkan pilihan operator yang
              hilang tanpa opsi (putaran 258). */}
          {onuTypeId && !types.some((t) => String(t.id) === onuTypeId) && (
            <option value={onuTypeId}>{typesState.isPending ? `Loading type (id ${onuTypeId})` : `Saved type (id ${onuTypeId})`}</option>
          )}
          {types.map((t) => <option key={t.id} value={t.id} disabled={!t.is_active}>{onuTypeNameOf(t)}{t.is_active ? "" : " (inactive)"}</option>)}
        </select>
        <FilterStateNote id="preset-type-note" loading={typesState.isPending} error={typesState.error} onRetry={typesState.onRetry} retryBusy={typesState.isFetching} label="ONU Type" truncated={typesState.truncated} />
      </Field>
      <Field label="VLAN" error={formState.errors.vlan?.message ?? vlanError}>
        {/* Terkendali seperti pilihan profil: opsi tiba async, select tak
            terkendali kehilangan nilai tersimpan saat opsi diganti. */}
        <select className={input} aria-describedby={vlans.isPending || vlans.isError || vlans.data?.truncated ? "preset-vlan-note" : undefined} {...register("vlan")} value={vlanValue ?? ""}>
          <option value="">No VLAN</option>
          {vlanOptions.map(([num, entry]) => (
            <option key={num} value={num} disabled={!entry.usable}>{num} · {entry.names.join(" / ")}{entry.usable ? "" : " (management)"}</option>
          ))}
          {/* Nomor lama yang tidak ada lagi di master tetap tampil supaya
              nilai tersimpan tidak hilang diam-diam saat drawer dibuka,
              berlabel keadaannya seperti cadangan tipe dan zone di
              drawer ini: nomor polos lama terbaca VLAN master biasa
              padahal nomor itu tidak ada di master (putaran 260). */}
          {vlanValue && !vlanOptions.some(([num]) => String(num) === vlanValue) && (
            <option value={vlanValue}>{vlans.isPending ? `${vlanValue} (loading)` : `${vlanValue} (saved)`}</option>
          )}
        </select>
        {/* FilterStateNote yang sama dengan isian Tipe ONU, Zone,
            dan Splitter di drawer ini, bukan salinan tangan
            text-xs (putaran 128). */}
        <FilterStateNote id="preset-vlan-note" loading={vlans.isPending} error={vlans.isError ? vlans.error.message : undefined}
                         onRetry={() => vlans.refetch()} retryBusy={vlans.isFetching} label="VLAN" truncated={listTruncation(vlans.data)} />
      </Field>
      <Field label="Download Profile" error={formState.errors.download_profile?.message ?? downError}>
        {/* Terkendali oleh nilai formulir: pilihan tiba async, select
            tak terkendali kehilangan nilai tersimpan saat opsi diganti. */}
        <select className={input} aria-describedby={profiles.isPending || profiles.isError || profiles.data?.truncated ? "preset-profile-note" : undefined} {...register("download_profile")} value={downloadProfile ?? ""}>
          {profileOptions("download", downloadProfile)}
        </select>
      </Field>
      <Field label="Upload Profile" error={formState.errors.upload_profile?.message ?? upError}>
        <select className={input} aria-describedby={profiles.isPending || profiles.isError || profiles.data?.truncated ? "preset-profile-note" : undefined} {...register("upload_profile")} value={uploadProfile ?? ""}>
          {profileOptions("upload", uploadProfile)}
        </select>
      </Field>
      {/* Satu catatan bersama sesudah kedua isian profil: catatan
          lama hanya di bawah Download Profile sehingga Upload Profile
          terbaca lengkap padahal daftar yang sama gagal dimuat. */}
      {(profiles.isPending || profiles.isError || profiles.data?.truncated) && (
        <div className="-mt-2 mb-3.5">
          <FilterStateNote id="preset-profile-note" loading={profiles.isPending} error={profiles.isError ? profiles.error.message : undefined}
                           onRetry={() => profiles.refetch()} retryBusy={profiles.isFetching} label="speed profile" truncated={listTruncation(profiles.data)} />
        </div>
      )}
      {/* Tahap 3D: satu kolom di bawah sm supaya field tidak sempit di bottom
        sheet mobile; desktop (viewport >= 640px) tetap 2 kolom. */}
      <div className={formGrid2}>
        {/* Mode ONU radio seperti Authorize dan modal Mode ONU, bukan
            select: dua pilihan yang sama di semua permukaan. FieldGroup
            (fieldset/legend), bukan Field: label Field mengikat klik ke
            radio pertama sehingga klik judul "Mode ONU" ikut memilih
            Routing, dan legend menamai grup tanpa pengumuman ganda. */}
        {/* Saat Bridging Mode WAN hilang: Mode ONU selebar baris
            supaya pasangan Zone dan Splitter tetap sebaris,
            pola formulir Authorize yang sama (putaran 124). */}
        <FieldGroup label="ONU Mode" error={formState.errors.onu_mode?.message} className={onuMode === "routing" ? "" : "sm:col-span-2"}>
          <Radios name="preset-onu-mode" value={onuMode}
                  options={[
                    /* Nilai mode tersimpan di luar enum tampil
                       sebagai pilihan cadangan berlabel, bukan
                       mengaku Routing (putaran 272). */
                    ...(onuMode && !["routing", "bridging"].includes(onuMode) ? [{ value: onuMode, label: `${onuMode} (saved)` }] : []),
                    { value: "routing", label: "Routing" }, { value: "bridging", label: "Bridging" },
                  ]}
                  onChange={(v) => setValue("onu_mode", v, { shouldDirty: true, shouldValidate: true })} />
        </FieldGroup>
        {/* Mode WAN hanya berlaku saat Routing, sama seperti formulir
            Authorize: saat Bridging isian ini disembunyikan supaya tidak
            terbaca seolah ikut diterapkan. */}
        {onuMode === "routing" && (
          <Field label="WAN Mode" error={formState.errors.wan_mode?.message}>
            <select className={input} {...register("wan_mode")}>
              {wanMode && !["webpage", "dhcp", "static", "pppoe"].includes(wanMode) && (
                <option value={wanMode}>{wanMode} (saved)</option>
              )}
              <option value="webpage">Via ONU web page</option>
              <option value="dhcp">DHCP</option>
              <option value="static">Static IP</option>
              <option value="pppoe">PPPoE</option>
            </select>
          </Field>
        )}
        <Field label="Zone" error={zoneError}>
          <select className={input} aria-describedby={zonesState.isPending || zonesState.error || zonesState.truncated ? "preset-zone-note" : undefined} {...register("zone_id")}>
            <option value="">No zone</option>
            {/* Zone terpilih yang hilang dari daftar tetap tampil
                berlabel keadaannya seperti tipe dan splitter di
                drawer ini, bukan hanya nilai edit awal
                (putaran 258). */}
            {zoneId && !zones.some((zn) => String(zn.id) === zoneId) && (
              <option value={zoneId}>{zonesState.isPending ? `Loading zone (id ${zoneId})` : `Saved zone (id ${zoneId})`}</option>
            )}
            {/* Opsi zone/splitter berkualifikasi bila namanya
                berulang di luar ember uniknya (putaran 325):
                splitter tanpa zone terpilih menampilkan semua
                splitter, dan nama splitter hanya unik per
                zone. */}
            {zones.map((zn) => <option key={zn.id} value={zn.id}>{zoneLabelOf(zones, zn, !!zonesState.truncated)}</option>)}
          </select>
          <FilterStateNote id="preset-zone-note" loading={zonesState.isPending} error={zonesState.error} onRetry={zonesState.onRetry} retryBusy={zonesState.isFetching} label="Zone" truncated={zonesState.truncated} />
        </Field>
        {/* Petunjuk menempel ke isian yang dijelaskannya: paragraf
            lepas sesudah grid lama rata kiri di bawah kolom Zone,
            jauh dari select Splitter. */}
        <Field label="Splitter" error={splitterError} hint={splitterError ? undefined : "Splitter options follow the selected zone."}>
          <select className={input} aria-describedby={splittersState.isPending || splittersState.error || splittersState.truncated ? "preset-splitter-note" : undefined} {...register("splitter_id")}>
            <option value="">No splitter</option>
            {/* Splitter tersimpan yang hilang dari daftar (terhapus
                atau daftarnya gagal dimuat) tetap tampil sebagai
                opsi cadangan seperti Saved type dan Saved zone di
                drawer yang sama: tanpa ini select mengaku "No
                splitter" padahal id itu yang akan terkirim saat
                simpan. */}
            {splitterId && !splitterOptions.some((s) => String(s.id) === splitterId) && (
              <option value={splitterId}>Saved splitter (id {splitterId})</option>
            )}
            {splitterOptions.map((s) => <option key={s.id} value={s.id}>{splitterLabelOf(splitters, s, !!splittersState.truncated)}</option>)}
          </select>
          <FilterStateNote id="preset-splitter-note" loading={splittersState.isPending} error={splittersState.error} onRetry={splittersState.onRetry} retryBusy={splittersState.isFetching} label="Splitter" truncated={splittersState.truncated} />
        </Field>
      </div>
    </Drawer>
  );
}
