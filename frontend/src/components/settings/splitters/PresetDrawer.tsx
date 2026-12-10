/** Drawer tambah/edit preset ONU (dipindah utuh dari pages/settings/Splitters.tsx,
 *  Tahap 2C — tanpa perubahan perilaku/tampilan).
 *  Tidak ada halaman preset khusus di router (main.tsx di luar cakupan area
 *  ini), jadi manajemen preset tinggal di tab ketiga halaman ini — preset
 *  terikat zone/splitter, jadi ini tempatnya yang paling masuk akal tanpa
 *  menambah route baru. */
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useForm, useWatch } from "react-hook-form";
import * as z from "zod";
import { masterName } from "../../../lib/formSchemas";
import { cleanProfileName } from "../../../lib/profileName";
import { Drawer, Field, FieldGroup, FilterStateNote, formGrid2, input } from "../../crud";
import { profileLabel } from "../../data";
import { Radios } from "../../onu/modals/ModalShell";
import {
  api, type OnuPreset, type OnuType, type SpeedProfile, type Splitter, type Vlan, type Zone,
} from "../../../lib/api";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { useAuth } from "../../../lib/auth";
import type { OptionsState } from "./types";

const presetSchema = z.object({
  name: masterName(),
  onu_type_id: z.string().min(1, "Select an ONU type"),
  vlan: z.string().refine(
    (v) => v === "" || (/^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 4094),
    "VLAN must be 1 to 4094"),
  /* Backend menerima nama profil sampai 100 karakter dan nama
     profil speed sendiri sampai 61: batas 50 lama menolak
     profil sah ber-nama 51-61 karakter yang dipilih dari
     daftarnya sendiri (putaran 270). */
  download_profile: z.string().max(100, "Maximum 100 characters"),
  upload_profile: z.string().max(100, "Maximum 100 characters"),
  onu_mode: z.enum(["routing", "bridging"]),
  wan_mode: z.enum(["webpage", "dhcp", "static", "pppoe"]),
  zone_id: z.string(),
  splitter_id: z.string(),
});
type PresetForm = z.infer<typeof presetSchema>;

export function PresetDrawer({ edit, zones, splitters, types, typesState, zonesState, splittersState, onClose }: {
  edit: OnuPreset | null; zones: Zone[]; splitters: Splitter[]; types: OnuType[];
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
    resolver: zodResolver(presetSchema),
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
  const profiles = useQuery({
    queryKey: ["speed-profiles", "all"],
    queryFn: () => api<SpeedProfile[]>("/api/speed-profiles"),
  });
  // VLAN dipilih dari nomor yang benar-benar ada di master, bukan teks
  // bebas: preset menyimpan nomornya dan Authorize mencocokkannya ke
  // daftar VLAN OLT tujuan, jadi nomor karangan membuat preset diam-diam
  // tidak mengisi VLAN. Nomor sama di beberapa OLT digabung satu pilihan.
  const vlans = useQuery({
    queryKey: ["vlans", "all"],
    queryFn: () => api<Vlan[]>("/api/vlans"),
  });
  /* Nomor yang di semua OLT dalam scope hanya ada sebagai VLAN
     management ditolak backend sebagai VLAN utama preset
     (putaran 266): opsinya mati berlabel, bukan ditawarkan apa
     adanya lalu ditolak sesudah kirim. */
  const vlanOptions = (() => {
    const byNumber = new Map<number, { names: string[]; usable: boolean }>();
    for (const v of vlans.data ?? []) {
      const entry = byNumber.get(v.vlan_id) ?? { names: [], usable: false };
      if (!entry.names.includes(v.name)) entry.names.push(v.name);
      if (v.type !== "management") entry.usable = true;
      byNumber.set(v.vlan_id, entry);
    }
    return [...byNumber.entries()].sort((a, b) => a[0] - b[0]);
  })();
  const profileOptions = (direction: "download" | "upload", current: string) => {
    const rows = (profiles.data ?? []).filter((p) => p.direction === direction);
    const known = rows.some((p) => p.name === current);
    return (
      <>
        <option value="">No profile</option>
        {rows.map((p) => (
          <option key={p.id} value={p.name}>{profileLabel(p.name, p.speed_kbps)}</option>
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
    ? !selectedType ? "The selected ONU type is no longer available. Select another type."
      : !selectedType.is_active ? "The selected ONU type is inactive. Select an active type."
        : undefined
    : undefined;
  const selectedVlan = vlanOptions.find(([num]) => String(num) === vlanValue);
  const vlanError = vlanValue && vlans.isSuccess
    ? !selectedVlan ? "This VLAN number is no longer in the master VLANs. Select another VLAN."
      : !selectedVlan[1].usable ? "This VLAN is a management VLAN and cannot be the preset's primary VLAN. Select another VLAN."
        : undefined
    : undefined;
  const profileError = (direction: "download" | "upload", current: string) => {
    if (!current || !profiles.isSuccess) return undefined;
    const cleaned = (cleanProfileName(current) ?? current).toLowerCase();
    const known = (profiles.data ?? []).some((p) => p.direction === direction
      && (cleanProfileName(p.name) ?? p.name).toLowerCase() === cleaned);
    return known ? undefined
      : `This ${direction} profile is no longer available. Select another profile or No profile.`;
  };
  const downError = profileError("download", downloadProfile);
  const upError = profileError("upload", uploadProfile);
  const zoneError = zoneId && !zonesState.isPending && !zonesState.error
    && !zones.some((zn) => String(zn.id) === zoneId)
    ? "The selected zone is no longer available. Select another zone or No zone."
    : undefined;
  const selectedSplitter = splitters.find((sp) => String(sp.id) === splitterId);
  const splitterError = splitterId && !splittersState.isPending && !splittersState.error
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
  const presetList = useQuery({
    queryKey: ["onu-presets"],
    queryFn: () => api<OnuPreset[]>("/api/onu-presets"),
  });
  const watchedName = watch("name");
  const nameOwner = edit ? edit.owner_id : me.id;
  const nameError = presetList.isSuccess && watchedName.trim() !== ""
    && (presetList.data ?? []).some((p) => p.id !== edit?.id
      && p.owner_id === nameOwner
      && p.name.toLowerCase() === watchedName.trim().toLowerCase())
    ? "A preset with this name already exists. Choose another name."
    : undefined;
  const presetBlocked = nameError ?? typeError ?? vlanError ?? downError ?? upError ?? zoneError ?? splitterError;

  const save = useMutation({
    mutationFn: (f: PresetForm) => {
      const body = {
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
  return (
    <Drawer
      title={edit ? `Edit ${edit.name}` : "Add preset"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={(edit ? !formState.isDirty : false) || !!presetBlocked}
      disabledReason={presetBlocked}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
      <Field label="Name" required error={formState.errors.name?.message ?? nameError}>
        {/* Placeholder contoh seperti isian nama drawer lain
            (Splitter, Zone, Tipe ONU, profil): isian nama
            preset ini satu-satunya tanpa petunjuk isi
            (putaran 148). */}
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" placeholder="Example: Standard package" {...register("name")} />
      </Field>
      <Field label="ONU Type" required error={formState.errors.onu_type_id?.message ?? typeError}
             hint={!typesState.isPending && !typesState.error && types.length === 0 ? "No ONU types yet. Create a type in Settings, ONU Types." : undefined}>
        <select className={input} aria-describedby={typesState.isPending || typesState.error ? "preset-type-note" : undefined} {...register("onu_type_id")}>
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
          {types.map((t) => <option key={t.id} value={t.id} disabled={!t.is_active}>{t.name}{t.is_active ? "" : " (inactive)"}</option>)}
        </select>
        <FilterStateNote id="preset-type-note" loading={typesState.isPending} error={typesState.error} onRetry={typesState.onRetry} retryBusy={typesState.isFetching} label="ONU Type" />
      </Field>
      <Field label="VLAN" error={formState.errors.vlan?.message ?? vlanError}>
        {/* Terkendali seperti pilihan profil: opsi tiba async, select tak
            terkendali kehilangan nilai tersimpan saat opsi diganti. */}
        <select className={input} aria-describedby={vlans.isPending || vlans.isError ? "preset-vlan-note" : undefined} {...register("vlan")} value={vlanValue ?? ""}>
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
                         onRetry={() => vlans.refetch()} retryBusy={vlans.isFetching} label="VLAN" />
      </Field>
      <Field label="Download Profile" error={formState.errors.download_profile?.message ?? downError}>
        {/* Terkendali oleh nilai formulir: pilihan tiba async, select
            tak terkendali kehilangan nilai tersimpan saat opsi diganti. */}
        <select className={input} aria-describedby={profiles.isPending || profiles.isError ? "preset-profile-note" : undefined} {...register("download_profile")} value={downloadProfile ?? ""}>
          {profileOptions("download", downloadProfile)}
        </select>
      </Field>
      <Field label="Upload Profile" error={formState.errors.upload_profile?.message ?? upError}>
        <select className={input} aria-describedby={profiles.isPending || profiles.isError ? "preset-profile-note" : undefined} {...register("upload_profile")} value={uploadProfile ?? ""}>
          {profileOptions("upload", uploadProfile)}
        </select>
      </Field>
      {/* Satu catatan bersama sesudah kedua isian profil: catatan
          lama hanya di bawah Download Profile sehingga Upload Profile
          terbaca lengkap padahal daftar yang sama gagal dimuat. */}
      {(profiles.isPending || profiles.isError) && (
        <div className="-mt-2 mb-3.5">
          <FilterStateNote id="preset-profile-note" loading={profiles.isPending} error={profiles.isError ? profiles.error.message : undefined}
                           onRetry={() => profiles.refetch()} retryBusy={profiles.isFetching} label="speed profile" />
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
          <select className={input} aria-describedby={zonesState.isPending || zonesState.error ? "preset-zone-note" : undefined} {...register("zone_id")}>
            <option value="">No zone</option>
            {/* Zone terpilih yang hilang dari daftar tetap tampil
                berlabel keadaannya seperti tipe dan splitter di
                drawer ini, bukan hanya nilai edit awal
                (putaran 258). */}
            {zoneId && !zones.some((zn) => String(zn.id) === zoneId) && (
              <option value={zoneId}>{zonesState.isPending ? `Loading zone (id ${zoneId})` : `Saved zone (id ${zoneId})`}</option>
            )}
            {zones.map((zn) => <option key={zn.id} value={zn.id}>{zn.name}</option>)}
          </select>
          <FilterStateNote id="preset-zone-note" loading={zonesState.isPending} error={zonesState.error} onRetry={zonesState.onRetry} retryBusy={zonesState.isFetching} label="Zone" />
        </Field>
        {/* Petunjuk menempel ke isian yang dijelaskannya: paragraf
            lepas sesudah grid lama rata kiri di bawah kolom Zone,
            jauh dari select Splitter. */}
        <Field label="Splitter" error={splitterError} hint={splitterError ? undefined : "Splitter options follow the selected zone."}>
          <select className={input} aria-describedby={splittersState.isPending || splittersState.error ? "preset-splitter-note" : undefined} {...register("splitter_id")}>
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
            {splitterOptions.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
          <FilterStateNote id="preset-splitter-note" loading={splittersState.isPending} error={splittersState.error} onRetry={splittersState.onRetry} retryBusy={splittersState.isFetching} label="Splitter" />
        </Field>
      </div>
    </Drawer>
  );
}
