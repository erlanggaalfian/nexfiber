/** Settings -> Speed Profile (PRD 3.4.12). VLAN hanya dibaca untuk dropdown — tidak ada
 *  create/edit VLAN di halaman ini (DECISIONS: UI VLAN penuh nanti di Detail OLT).
 *  Opsi A: satu baris = satu arah. Tab Download/Upload (pola sama dengan Splitter & Zone)
 *  — dua master data terpisah, bukan satu list dengan kolom arah.
 */
import { Gauge, MagnifyingGlass, Plus } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { useSearchParams } from "react-router";
import * as z from "zod";
import { cliTokenName } from "../../lib/formSchemas";
import { CheckField, Confirm, Drawer, Field, FilterStateNote, JobTrace, MetaSegments, MobileCard, MobileCardHead, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, cellSub, checkboxClass, dashSr, filterInput, filterLabel, focusFirstVisible, input, monoInput, orDashSr, rowActions, textareaInput, toolbarRow, monoRight, strongBreak } from "../../components/crud";
import { fieldHint } from "../../components/onu/modals/ModalShell";
import { useJob } from "../../lib/jobs";
import { PageTitle, ProfileSpeed, nf, pluralUnit, profileMbps } from "../../components/data";
import { useToast } from "../../components/ui/Toast";

/** Nilai speed profil: angka mono dengan satuan sans redup lebih
 *  kecil (kata sans, angka mono), satu bentuk untuk kolom tabel dan
 *  kartu mobile supaya laju yang sama tidak tampil 20,0 Mbps di
 *  desktop dan 20 Mbps di kartu. Mono dibawa komponen ini sendiri
 *  supaya pemanggil tidak perlu membungkus seluruh baris meta dengan
 *  mono yang ikut memono-kan nama OLT dan kata VLAN/ONU. Nilai kbps
 *  persisnya tetap di title. */
function SpeedValue({ kbps }: { kbps: number }) {
  return (
    /* Nilai dan satuan satu segmen utuh: bungkus baris tidak boleh
       memisahkan satuan ke baris berikutnya (pola TrafficText
       putaran 51, berlaku kolom tabel dan meta kartu mobile).
       Bentuk angka/satuannya kini ProfileSpeed bersama (putaran
       164), komponen ini tinggal menambah title dan salinan
       sr-only kbps persisnya. */
    <span title={`${nf.format(kbps)} kbps`} className="whitespace-nowrap">
      <ProfileSpeed kbps={kbps} table />
      {/* kbps persisnya hanya di title (tidak terjangkau sentuhan dan
          tidak diumumkan pembaca layar): salinannya sr-only supaya
          nilai persisnya tetap terbaca tanpa memadatkan sel. */}
      <span className="sr-only"> ({nf.format(kbps)} kbps)</span>
    </span>
  );
}
import { Button } from "../../components/ui/button";
import { ActivePill } from "../../components/ui/StatusBadge";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { PillTabs, pillTabId } from "../../components/ui/PillTabs";
import { api, qs, type Olt, type OltRow, type OnuPreset, type SpeedProfileRow, type Vlan } from "../../lib/api";
import type { UserRow } from "./UserManagement";
import { cleanProfileName } from "../../lib/profileName";
import { useAuth } from "../../lib/auth";
import { shouldAutoFocus } from "../../lib/desktopFocus";

const ALL = "";
const PAGE_SIZE = 20;

/* Rujukan preset ter-scope pemilik (cermin _preset_refs
   backend): profil per-OLT hanya diblokir preset pemilik OLT
   dan penerima akses bersamanya, profil global diblokir preset
   mana pun. Hitungan tak ter-scope lama menahan Superadmin
   karena preset Admin lain yang tidak pernah bisa memakai OLT
   profil itu (putaran 272). */
const ownersOfOlt = (rows: OltRow[] | undefined, oltId: number | null): Set<number> | null => {
  if (oltId === null) return null;
  const row = (rows ?? []).find((o) => o.id === oltId);
  return row ? new Set([row.owner_id, ...row.access_user_ids]) : new Set();
};
const scopedPresetRefs = (
  profile: { name: string; direction: string; olt_id: number | null },
  presets: OnuPreset[] | undefined,
  rows: OltRow[] | undefined,
): OnuPreset[] => {
  const owners = ownersOfOlt(rows, profile.olt_id);
  const wanted = (cleanProfileName(profile.name) ?? profile.name).toLowerCase();
  return (presets ?? []).filter((p) => {
    const ref = profile.direction === "download" ? p.download_profile : p.upload_profile;
    return ref !== null
      && (cleanProfileName(ref) ?? ref).toLowerCase() === wanted
      && (owners === null || owners.has(p.owner_id));
  });
};
const nullable = (v: string) => (v === "" ? null : v);

const schema = z.object({
  name: cliTokenName(61),
  // Kosong harus "Required", bukan "Minimum 64 kbps" dari coerce "" -> 0.
  speed_kbps: z.string().min(1, "Required")
    .refine((v) => /^\d+$/.test(v.trim()), "Must be a whole number")
    .refine((v) => Number(v) >= 64, "Minimum 64 kbps")
    .refine((v) => Number(v) <= 10_000_000, "Maximum 10,000,000 kbps"),
  olt_id: z.string(),
  vlan_db_id: z.string(),
  /* Deskripsi textarea: backend menolak karakter kontrol
     termasuk baris baru Enter, jadi keterangan multi-baris
     lama terkirim menjadi 422 umum (putaran 270). */
  description: z.string().max(255, "Maximum 255 characters")
    .refine((v) => !/[\u0000-\u001f\u007f]/.test(v),
      "Must not contain control characters or line breaks"),
  is_active: z.boolean().default(true),
});
type Form = z.input<typeof schema>;

/** Select kosong = NULL di API (olt_id NULL = semua OLT, vlan_db_id NULL = tanpa VLAN).
 *  is_active hanya dikirim saat edit (create tidak punya field itu di backend). */
const toPayload = (f: Form, direction: "download" | "upload", edit: boolean) => {
  const v = schema.parse(f);
  return {
    name: v.name,
    // Arah profil tetap sejak dibuat: skema PATCH tidak menerimanya dan
    // backend kini menolak field asing, jadi hanya kirim saat buat.
    ...(edit ? {} : { direction }),
    speed_kbps: Number(v.speed_kbps),
    olt_id: nullable(v.olt_id) && Number(v.olt_id),
    vlan_db_id: nullable(v.vlan_db_id) && Number(v.vlan_db_id),
    description: nullable(v.description),
    ...(edit ? { is_active: v.is_active } : {}),
  };
};

function ProfileDrawer({ edit, direction, olts, oltsState, onClose }: {
  edit: SpeedProfileRow | null; direction: "download" | "upload";
  olts: Olt[];
  /** Keadaan daftar OLT: select yang hanya berisi Semua OLT
   *  selama memuat atau gagal tidak boleh terbaca sebagai memang
   *  tidak ada OLT lain (putaran 124). */
  oltsState: { isPending: boolean; error: string | null; isFetching: boolean; onRetry: () => void };
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const { register, handleSubmit, watch, setValue, formState } = useForm<Form>({
    resolver: zodResolver(schema),
    mode: "onTouched",
    defaultValues: {
      name: edit?.name ?? "",
      speed_kbps: String(edit?.speed_kbps ?? 20000),
      olt_id: edit?.olt_id ? String(edit.olt_id) : ALL,
      vlan_db_id: edit?.vlan_db_id ? String(edit.vlan_db_id) : ALL,
      description: edit?.description ?? "",
      is_active: edit ? edit.is_active : true,
    },
  });
  // VLAN difilter OLT yang dipilih DI DRAWER ini, bukan filter halaman — kalau
  // tidak, ganti OLT di drawer tidak mengubah opsi VLAN.
  const watchedOlt = watch("olt_id");
  /* VLAN pilihan milik OLT sebelumnya tidak boleh ikut terkirim
     sesudah OLT diganti: kosongkan pilihan VLAN pada perubahan OLT
     sesudah mount awal (nilai edit tersimpan tidak disentuh). */
  const prevOlt = useRef<string | null>(null);
  useEffect(() => {
    if (prevOlt.current === null) { prevOlt.current = watchedOlt; return; }
    if (prevOlt.current !== watchedOlt) {
      prevOlt.current = watchedOlt;
      setValue("vlan_db_id", ALL, { shouldDirty: true });
    }
  }, [watchedOlt, setValue]);
  const vlans = useQuery({
    queryKey: ["vlans", watchedOlt],
    queryFn: () => api<Vlan[]>(`/api/vlans${qs({ olt_id: watchedOlt })}`),
  });
  const vlanRows = vlans.data ?? [];
  /* Opsi fallback dari nilai terkini formulir: nilai terpilih
     yang tidak ada di daftar (OLT/VLAN terhapus dari scope
     selagi drawer terbuka, daftar gagal dimuat) tetap
     ditampilkan, supaya select tidak mengaku All OLTs/No VLAN
     padahal id itu yang terkirim dan simpan tidak diam-diam
     men-null-kan. Cadangan dari nilai edit saja meninggalkan
     pilihan operator yang hilang tanpa opsi (putaran 258,
     pola nilai terkini Authorize). */
  const watchedVlan = watch("vlan_db_id");
  const oltFallback = watchedOlt !== ALL && !olts.some((o) => String(o.id) === watchedOlt);
  const vlanFallback = watchedVlan !== ALL && !vlanRows.some((v) => String(v.id) === watchedVlan);
  /* Profil yang masih dipakai ONU: backend menolak perubahan field
     perangkat (nama, kecepatan, OLT, VLAN) supaya basis data dan
     device tidak menyimpang; deskripsi dan Active tetap sah. Simpan
     lama mengirim perubahan itu menjadi konflik umum di kaki drawer
     (putaran 266). */
  const deviceChanged = !!edit && (
    watch("name").trim() !== edit.name
    || Number(watch("speed_kbps")) !== edit.speed_kbps
    || watchedOlt !== (edit.olt_id ? String(edit.olt_id) : ALL)
    || watchedVlan !== (edit.vlan_db_id ? String(edit.vlan_db_id) : ALL));
  const inUseBlock = edit && edit.onu_count > 0 && deviceChanged
    ? `This profile is used by ${nf.format(edit.onu_count)} ${pluralUnit("ONU", edit.onu_count)}, so its name, speed, OLT, and VLAN cannot be changed. Only the description and Active setting can change. Create a new profile for a different speed.`
    : undefined;
  /* Referensi yang backend _check_refs pasti tolak: OLT nonaktif
     selalu ditolak (exists_active, termasuk edit field lain pada
     profil warisan), dan VLAN milik OLT yang belum aktif ditolak
     bila baru ditunjuk (VLAN global dan VLAN tersimpan yang tidak
     berubah tetap sah). Opsi nonaktif mati berlabel dan pilihan
     tersimpan tak sah menahan Simpan, bukan galat umum sesudah
     kirim (putaran 268). */
  const selectedOlt = olts.find((o) => String(o.id) === watchedOlt);
  const oltBlock = watchedOlt !== ALL && selectedOlt && !selectedOlt.is_active
    ? "The selected OLT is inactive. Select an active OLT or All OLTs."
    : undefined;
  const selectedVlan = vlanRows.find((v) => String(v.id) === watchedVlan);
  const vlanChanged = watchedVlan !== (edit?.vlan_db_id ? String(edit.vlan_db_id) : ALL);
  /* VLAN milik OLT lain (termasuk profil global) ditolak
     _check_refs pada setiap simpan: saat All OLTs query VLAN
     tanpa olt_id mengembalikan VLAN semua OLT, dan pilihan
     yang pasti ditolak itu lama ditawarkan apa adanya
     (putaran 272). */
  const vlanOwnerMismatch = selectedVlan && selectedVlan.olt_id !== null && String(selectedVlan.olt_id) !== watchedOlt;
  const vlanBlock = vlanOwnerMismatch
    ? watchedOlt === ALL
      ? "This VLAN belongs to a specific OLT, so a global (All OLTs) profile cannot use it. Select a global VLAN or No VLAN."
      : "This VLAN belongs to another OLT. Select a VLAN of the selected OLT, a global VLAN, or No VLAN."
    : selectedVlan && selectedVlan.olt_id !== null && !selectedVlan.is_active && vlanChanged
      ? "This VLAN is not active on the device yet; wait for the VLAN push to succeed first, or select another VLAN."
      : selectedVlan && selectedVlan.type === "management" && vlanChanged
        ? "This is a management VLAN; a speed profile must reference a service VLAN. Select a service VLAN or No VLAN."
        : undefined;
  const refBlock = oltBlock ?? vlanBlock;
  const { me } = useAuth();
  const isSuper = me.role === "superadmin";
  /* Profil global (All OLTs) hanya ditulis Superadmin
     (_require_global_write): Admin lama ditawari opsi All
     OLTs dan Simpan pada profil global lalu ditolak 403
     umum. Opsi global mati berlabel untuk Admin dan pilihan
     global yang tetap terpilih menahan Simpan (putaran 270). */
  const globalBlock = !isSuper && watchedOlt === ALL
    ? "Only a Superadmin can create or change a global (All OLTs) profile. Select an OLT."
    : undefined;
  /* Duplikat (nama bersih, arah, ember OLT) ditolak backend:
     daftar profil semua ember terbaca dari daftar
     include_inactive tanpa filter OLT, jadi duplikatnya
     tertahan di isian nama (putaran 270). */
  const allProfiles = useQuery({
    queryKey: ["speed-profiles", "all-buckets"],
    queryFn: () => api<SpeedProfileRow[]>(`/api/speed-profiles${qs({ include_inactive: "true" })}`),
  });
  const watchedName = watch("name");
  const duplicateBlock = allProfiles.isSuccess && watchedName.trim() !== ""
    && (allProfiles.data ?? []).some((p) => p.id !== edit?.id
      && p.direction === direction
      && (p.olt_id === null ? ALL : String(p.olt_id)) === watchedOlt
      && (cleanProfileName(p.name) ?? p.name).toLowerCase()
        === (cleanProfileName(watchedName.trim()) ?? watchedName.trim()).toLowerCase())
    ? "A speed profile with this name already exists for this OLT. Choose another name."
    : undefined;
  /* Menonaktifkan profil yang dirujuk preset ditolak backend
     sejajar hapus: preset menunjuk profil nonaktif tidak akan
     pernah cocok di Authorize. Rujukan preset terlihat
     (nama bersih + arah) menahan pelepasan centang Active;
     preset di luar daftar terlihat tetap dijaga backend
     (putaran 270). */
  const presets = useQuery({
    queryKey: ["onu-presets"],
    queryFn: () => api<OnuPreset[]>("/api/onu-presets"),
    enabled: !!edit,
  });
  /* Pemilik + akses per OLT dari baris OLT (cache bersama
     OltManagement) dan id Superadmin untuk pengecualian
     rujukan terdampar/ambigu backend (putaran 272). */
  const oltRows = useQuery({
    queryKey: ["olts", "rows", ""],
    queryFn: () => api<OltRow[]>("/api/olts/rows"),
    enabled: !!edit,
  });
  const superadmins = useQuery({
    queryKey: ["users", "superadmin"],
    queryFn: () => api<UserRow[]>("/api/users?role=superadmin"),
    enabled: !!edit,
  });
  const superIds = new Set((superadmins.data ?? []).map((u) => u.id));
  const scopedRefs = edit
    ? scopedPresetRefs({ name: edit.name, direction, olt_id: edit.olt_id }, presets.data, oltRows.data)
    : [];
  const presetRefCount = scopedRefs.length;
  const deactivateBlock = edit && edit.is_active && !watch("is_active") && presetRefCount > 0
    ? `This profile is still used by ${nf.format(presetRefCount)} ONU ${pluralUnit("preset", presetRefCount)}; change the presets first before disabling this profile.`
    : undefined;
  /* Ganti nama ambigu ditolak backend: nama lama yang juga
     cocok ke profil aktif senama di ember lain dalam cakupan
     pemilik preset rujukan membuat penerusan nama tidak
     punya satu jawaban benar. Pindah OLT yang mendamparkan
     preset (pemilik di luar pemilik/akses tujuan, Superadmin
     dikecualikan) juga ditolak; keduanya lama lolos menjadi
     409 umum (putaran 272). */
  const cleanEditName = edit ? (cleanProfileName(edit.name) ?? edit.name).toLowerCase() : "";
  const nameChanged = !!edit
    && (cleanProfileName(watchedName.trim()) ?? watchedName.trim()).toLowerCase() !== cleanEditName;
  const ambiguousRefs = edit && edit.olt_id !== null && nameChanged
    ? scopedRefs.filter((p) => superIds.has(p.owner_id)
        || (allProfiles.data ?? []).some((o) => o.id !== edit.id && o.is_active
          && o.direction === direction
          && (cleanProfileName(o.name) ?? o.name).toLowerCase() === cleanEditName
          && (o.olt_id === null || (ownersOfOlt(oltRows.data, o.olt_id)?.has(p.owner_id) ?? false))))
    : [];
  const renameBlock = ambiguousRefs.length > 0
    ? `This profile name is still used by ${nf.format(ambiguousRefs.length)} ONU ${pluralUnit("preset", ambiguousRefs.length)} that also match a same-named profile on another OLT. Change the presets first or rename that same-named profile before renaming this profile.`
    : undefined;
  const destOltId = watchedOlt === ALL ? null : Number(watchedOlt);
  const strandedRefs = edit && destOltId !== edit.olt_id && destOltId !== null
    ? scopedRefs.filter((p) => !superIds.has(p.owner_id)
        && !(ownersOfOlt(oltRows.data, destOltId)?.has(p.owner_id) ?? false))
    : [];
  const moveBlock = strandedRefs.length > 0
    ? `This profile is still used by ${nf.format(strandedRefs.length)} ONU ${pluralUnit("preset", strandedRefs.length)} whose owners cannot use the destination OLT. Change the presets first or grant access to the destination OLT before moving this profile.`
    : undefined;
  /* Query penjaga yang gagal tidak boleh terbaca nol rujukan:
     nonaktifkan, ganti nama, dan pindah OLT tertahan sampai
     rujukannya terverifikasi (putaran 272). */
  const guardUnverified = edit && (presets.isError || oltRows.isError)
    && (!watch("is_active") !== !edit.is_active || nameChanged || destOltId !== edit.olt_id)
    ? "Preset usage could not be verified because the preset list failed to load. Retry loading it before disabling, renaming, or moving this profile."
    : undefined;
  const drawerBlock = inUseBlock ?? refBlock ?? globalBlock ?? duplicateBlock ?? deactivateBlock ?? renameBlock ?? moveBlock ?? guardUnverified;
  const save = useMutation({
    mutationFn: (f: Form) =>
      edit
        ? api<SpeedProfileRow>(`/api/speed-profiles/${edit.id}`, { method: "PATCH", json: toPayload(f, direction, true) })
        : api<SpeedProfileRow>("/api/speed-profiles", { method: "POST", json: toPayload(f, direction, false) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["speed-profiles"] }); onClose(); },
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
      title={edit ? `Edit ${edit.name}` : `Add ${direction === "download" ? "download" : "upload"} profile`}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={(edit ? !formState.isDirty : false) || !!drawerBlock}
      disabledReason={drawerBlock}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
      <Field label="Profile Name" required error={formState.errors.name?.message ?? duplicateBlock ?? renameBlock}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} placeholder={direction === "download" ? "Example: 50M-DOWN" : "Example: 50M-UP"} {...register("name")} />
      </Field>
      {/* Padanan Mbps lewat petunjuk Field supaya terhubung
          aria-describedby ke isiannya, sama dengan petunjuk isian
          lain; padanan yang sama dengan tabel profil, supaya 20000
          kbps tidak perlu dihitung manual. Di bawah 1000 kbps
          padanannya 0,0 Mbps, jadi petunjuk disembunyikan. */}
      <Field label="Speed (kbps)" required error={formState.errors.speed_kbps?.message}
             hint={Number(watch("speed_kbps")) >= 1000 ? `Equivalent to ${profileMbps(Number(watch("speed_kbps")))}` : undefined}>
        <input className={monoInput} type="number" min={64} inputMode="numeric" {...register("speed_kbps")} />
      </Field>
      <Field label="OLT" error={oltBlock ?? globalBlock ?? moveBlock}>
        {/* Nota keadaan daftar terhubung ke select-nya
            (putaran 204). */}
        <select className={input} aria-describedby={oltsState.isPending || oltsState.error ? "sp-drawer-olt-note" : undefined} {...register("olt_id")}>
          <option value={ALL} disabled={!isSuper}>All OLTs{isSuper ? "" : " (Superadmin only)"}</option>
          {/* Selama daftar OLT dimuat, nilai tersimpan belum bisa
              dinyatakan tidak tersedia: labelnya menyebut keadaan
              memuatnya (putaran 126). */}
          {oltFallback && <option value={watchedOlt}>{oltsState.isPending ? `Loading OLT (id ${watchedOlt})` : `OLT unavailable (id ${watchedOlt})`}</option>}
          {olts.map((o) => <option key={o.id} value={o.id} disabled={!o.is_active}>{o.name}{o.is_active ? "" : " (inactive)"}</option>)}
        </select>
        <FilterStateNote id="sp-drawer-olt-note" loading={oltsState.isPending} error={oltsState.error} onRetry={oltsState.onRetry} retryBusy={oltsState.isFetching} label="OLT" />
      </Field>
      <Field label="VLAN" error={vlanBlock}>
        <select className={input} aria-describedby={vlans.isPending || vlans.isError ? "sp-drawer-vlan-note" : undefined} {...register("vlan_db_id")}>
          <option value={ALL}>No VLAN</option>
          {vlanFallback && <option value={watchedVlan}>{vlans.isPending ? `Loading VLAN (id ${watchedVlan})` : `VLAN unavailable (id ${watchedVlan})`}</option>}
          {vlanRows.map((v) => {
            const unusable = v.olt_id !== null && !v.is_active;
            /* VLAN milik OLT lain mati berlabel pemiliknya:
               backend menolaknya untuk profil ini
               (putaran 272). */
            const wrongOwner = v.olt_id !== null && String(v.olt_id) !== watchedOlt;
            const ownerName = wrongOwner ? olts.find((o) => o.id === v.olt_id)?.name : undefined;
            return <option key={v.id} value={v.id} disabled={unusable || wrongOwner}>{v.vlan_id} · {v.name}{unusable ? " (not active yet)" : ""}{wrongOwner ? ` (${ownerName ?? "another OLT"})` : ""}</option>;
          })}
        </select>
        {/* Daftar VLAN tiba async: pilihan kosong saat memuat atau gagal
            tidak boleh terbaca sebagai memang tidak ada VLAN.
            FilterStateNote yang sama dengan isian OLT di atasnya,
            bukan salinan tangan text-xs (putaran 128). */}
        <FilterStateNote id="sp-drawer-vlan-note" loading={vlans.isPending} error={vlans.isError ? vlans.error.message : undefined}
                         onRetry={() => vlans.refetch()} retryBusy={vlans.isFetching} label="VLAN" />
      </Field>
      <Field label="Description" error={formState.errors.description?.message}>
        {/* Placeholder contoh seperti isian teks drawer lain:
            tanpa petunjuk isi, keterangan profil kosong
            terbaca isian yang tidak penting (putaran 160).
            Textarea tiga baris setoken textareaInput: keterangan
            sampai 255 karakter tampil membungkus di daftar
            (putaran 248), isian satu baris lama menggulirnya di
            dalam kotak (putaran 254). */}
        <textarea className={textareaInput} rows={3} maxLength={255} autoComplete="off" placeholder="Example: 50 Mbps home package" {...register("description")} />
      </Field>
      {edit && (
        /* Aktif sebagai kotak centang, sama seperti drawer ONU Types
           dan OLT Management; select dua pilihan terasa beda keluarga. */
        <CheckField label="Active">
          <input type="checkbox" className={checkboxClass} {...register("is_active")} />
        </CheckField>
      )}
    </Drawer>
  );
}

export function SpeedProfile() {
  const { me } = useAuth();
  const qc = useQueryClient();
  const canWrite = me.role !== "user";
  const [params, setParams] = useSearchParams();
  const tabParam = params.get("tab") as "download" | "upload" | null;
  const direction: "download" | "upload" =
    tabParam !== null && ["download", "upload"].includes(tabParam) ? tabParam : "download";
  /* Tab tak sah dibuang dari alamat, bukan hanya disanitasi
     diam-diam: alamat tab=xyz mengaku arah lain padahal tab
     Download yang tampil (putaran 264, pola Logs putaran 132). */
  useEffect(() => {
    if (tabParam === null || ["download", "upload"].includes(tabParam)) return;
    const p = new URLSearchParams(params);
    p.delete("tab");
    setParams(p, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  const setDirection = (d: "download" | "upload") => {
    const p = new URLSearchParams(params);
    if (d === "download") p.delete("tab"); else p.set("tab", d);
    setParams(p, { replace: true });
    /* Nota hasil aksi menilai tab sebelumnya; jejak jobnya tetap
       tampil karena jobnya nyata, notanya dilepas (putaran 128). */
    setNote(""); setNoteError(false);
  };
  const [oltId, setOltId] = useState(ALL);
  const [q, setQ] = useState("");
  const [drawer, setDrawer] = useState<{ edit: SpeedProfileRow | null } | null>(null);
  const [del, setDel] = useState<SpeedProfileRow | null>(null);
  const [note, setNote] = useState("");
  const [noteError, setNoteError] = useState(false);
  const [pushJob, setPushJob] = useState<number | null>(null);
  const [syncJob, setSyncJob] = useState<number | null>(null);

  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts") });
  const profiles = useQuery({
    // include_inactive: profile nonaktif tetap tampil dengan badge Nonaktif dan
    // bisa diaktifkan lagi lewat drawer; kalau tidak, reaktivasi lewat UI mustahil.
    queryKey: ["speed-profiles", oltId],
    queryFn: () => api<SpeedProfileRow[]>(`/api/speed-profiles${qs({ olt_id: oltId, include_inactive: "true" })}`),
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["speed-profiles"] });
  const remove = useMutation({
    mutationFn: (p: SpeedProfileRow) => api<void>(`/api/speed-profiles/${p.id}`, { method: "DELETE" }),
    onSuccess: () => {
      invalidate(); setDel(null);
      requestAnimationFrame(() => focusFirstVisible("[data-add-speed-profile]"));
    },
  });
  // Baris yang diklik disimpan supaya label tombolnya saja yang berubah
  // menjadi "Mengirim…" — tombol baris lain tetap mati selama mutasi bersama
  // berjalan (mencegah dua push bersamaan), tapi tidak lagi mati tanpa penjelasan.
  // JobTrace di atas halaman tetap ada sebagai pelengkap, bukan satu-satunya umpan balik.
  const [pushTarget, setPushTarget] = useState<number | null>(null);
  const toast = useToast();
  /* Hasil pembuatan job juga menjadi toast: nota dan JobTrace di
     bilah alat atas jauh dari baris pemicu di bawah halaman, dan
     JobTrace yang terpasang membuat pelacak toast menganggap job
     masih ditonton sehingga penyelesaiannya tidak menjadi toast
     (putaran 124). */
  const push = useMutation({
    mutationFn: (p: SpeedProfileRow) =>
      api<{ job_id: number }>(`/api/speed-profiles/${p.id}/push`, { method: "POST" }),
    onSuccess: (r) => { setPushTarget(null); setPushJob(r.job_id); setNote(`Save-to-OLT job #${r.job_id} created.`); setNoteError(false); toast.info(`Save-to-OLT job #${r.job_id} created`); },
    onError: (e: Error) => { setPushTarget(null); setNote(e.message); setNoteError(true); toast.error(e.message); },
  });
  const pushLabel = (p: SpeedProfileRow) =>
    pushTarget === p.id && push.isPending ? "Sending…" : "Save to OLT";
  /* Push profil nonaktif dan push/baca ke OLT nonaktif ditolak
     backend saat antre: tombolnya terhalang beralasan, bukan
     mengirim job yang pasti konflik (putaran 268). */
  const oltInactive = (id: number | null) => id !== null
    && (olts.data ?? []).some((o) => o.id === id && !o.is_active);
  const pushBlock = (p: SpeedProfileRow): string | undefined =>
    !p.olt_id ? "An All OLTs profile is not pushed to a single OLT. Click to edit the profile and select its OLT."
      : !p.is_active ? "This profile is inactive; enable it first before pushing to the OLT."
        : oltInactive(p.olt_id) ? `OLT ${p.olt_name ?? ""} is inactive; enable it first before pushing.`
          : undefined;
  const syncOltInactive = oltId !== "" && oltInactive(Number(oltId));
  /* Hapus ditolak backend bila profil masih dipakai ONU,
     dirujuk preset (nama bersih + arah), atau profil global
     dihapus Admin: ketiganya tertahan dengan sebab yang sama
     di tombol dan dialog (putaran 270). Rujukan preset di
     luar daftar terlihat tetap dijaga backend. */
  const presets = useQuery({
    queryKey: ["onu-presets"],
    queryFn: () => api<OnuPreset[]>("/api/onu-presets"),
    enabled: canWrite,
  });
  /* Baris OLT membawa pemilik + akses untuk scoping rujukan
     preset (putaran 272). */
  const oltRows = useQuery({
    queryKey: ["olts", "rows", ""],
    queryFn: () => api<OltRow[]>("/api/olts/rows"),
    enabled: canWrite,
  });
  const presetRefCountOf = (p: SpeedProfileRow) =>
    scopedPresetRefs(p, presets.data, oltRows.data).length;
  /* Query penjaga gagal tidak terbaca nol rujukan: hapus
     tertahan sampai rujukan preset terverifikasi, bukan
     dialog yang mengaku aman lalu 409 (putaran 272). */
  const guardUnverified = presets.isError || oltRows.isError;
  const deleteBlock = (p: SpeedProfileRow): string | undefined =>
    p.onu_count > 0
      ? `Used by ${nf.format(p.onu_count)} ${pluralUnit("ONU", p.onu_count)}, cannot be deleted`
      : presetRefCountOf(p) > 0
        ? `Used by ${nf.format(presetRefCountOf(p))} ONU ${pluralUnit("preset", presetRefCountOf(p))}, cannot be deleted`
        : guardUnverified
          ? "Preset usage could not be verified; retry loading the preset list first"
          : p.olt_id === null && me.role !== "superadmin"
            ? "Global (All OLTs) profile, only a Superadmin can delete it"
            : undefined;
  const sync = useMutation({
    mutationFn: () => api<{ job_id: number }>(`/api/speed-profiles/sync${qs({ olt_id: oltId })}`, { method: "POST" }),
    onSuccess: (r) => { setSyncJob(r.job_id); setNote(`Read-from-OLT job #${r.job_id} created.`); setNoteError(false); toast.info(`Read-from-OLT job #${r.job_id} created`); },
    onError: (e: Error) => { setNote(e.message); setNoteError(true); toast.error(e.message); },
  });
  /* Job baca ditelusuri seperti job simpan: daftar di-refresh saat
     jobnya selesai, bukan sesudah job dibuat (invalidasi dini
     membaca daftar lama dan hasilnya tidak pernah muncul tanpa
     refresh manual). */
  const syncJobState = useJob(syncJob);
  useEffect(() => {
    if (syncJobState.data?.status === "success") invalidate();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [syncJobState.data?.status]);

  const needle = q.toLowerCase();
  const rows = (profiles.data ?? [])
    .filter((p) => p.direction === direction)
    .filter((p) => !needle || p.name.toLowerCase().includes(needle));
  /* Kolom VLAN hanya tampil bila ada profil arah ini yang mengisinya
     (dinilai sebelum pencarian supaya kolom tidak berkedip saat
     mengetik): VLAN memang bisa diisi lewat drawer profil, jadi
     kolomnya hidup, tetapi kolom strip penuh terbaca belum selesai
     dan memakan ruang napas (pola kolom Tx/Temperature Port PON). */
  const hasVlan = (profiles.data ?? []).some((p) => p.direction === direction && p.vlan_id !== null);
  // Daftar profil bisa puluhan baris: terpaginasi 20 per halaman seperti
  // daftar lain, halaman kembali ke 1 setiap filter berubah.
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [q, direction, oltId]);
  // Fokus tujuan klik Baca dari OLT yang terhalang (belum ada OLT dipilih).
  const oltSelectRef = useRef<HTMLSelectElement>(null);
  /* Petunjuk memilih OLT terhubung aria-describedby ke
     select-nya (putaran 200): span lepas di bawah select
     hanya tampil visual, pembaca layar yang memfokuskan
     pemilihnya tidak mendengar sebab Baca dari OLT
     terhalang. */
  const oltHintId = useId();
  const showOltHint = canWrite && !oltId && !note && !olts.isError && !olts.isPending;
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = rows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

  const addButton = canWrite ? (
    <Button variant="fiber" data-add-speed-profile onClick={() => setDrawer({ edit: null })}>
      <Plus size={14} aria-hidden /> Add {direction === "download" ? "download" : "upload"} profile
    </Button>
  ) : null;
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. */
  /* Filter aktif (pencarian atau pemilih OLT) bukan keadaan kosong
   * sungguhan: teks kosong menyatakan tidak ada yang cocok dan
   * tombol judul tetap tampil. Pemilih OLT ikut dihitung, bukan
   * hanya pencarian, supaya OLT tanpa profil tidak terbaca seolah
   * belum ada profil sama sekali (putaran 88). */
  const searching = needle !== "";
  const filtering = searching || oltId !== ALL;
  const isEmpty = profiles.isSuccess && rows.length === 0 && !filtering;
  /* Satu handler Reset filter untuk toolbar dan keadaan kosong. */
  const resetFilters = () => {
    setQ(""); setOltId(ALL);
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };

  return (
    <>
      <PageTitle title="Speed Profile" icon={<Gauge size={16} aria-hidden />}
                 meta="Download and upload speed profiles that can be pushed to an OLT. Each ONU pairs one download profile with one upload profile.">
        {!isEmpty && addButton}
      </PageTitle>

      {/* Distance tab ke bilah alat 24px (mb-6), ritme antar bagian
          yang sama dengan pembungkus PillTabs Detail OLT, Graph
          Data, dan tab Splitters (putaran 168). */}
      {guardUnverified && canWrite && (
        <div className="mb-6">
          <FilterStateNote error="Preset usage could not be verified, so deleting profiles is paused until the preset list loads."
                           onRetry={() => { presets.refetch(); oltRows.refetch(); }} retryBusy={presets.isFetching || oltRows.isFetching} label="Preset" />
        </div>
      )}

      <div className="mb-6">
        <PillTabs
          label="Speed profile direction"
          tabs={[{ value: "download", label: "Download" }, { value: "upload", label: "Upload" }] as const}
          value={direction}
          onChange={setDirection}
          idPrefix="speed-profile"
        />
      </div>

      {/* Panel tab terhubung ke tabnya (pola GraphData putaran 79):
          tanpa ini tab tidak mengendalikan apa pun bagi pembaca
          layar dan panel tidak bisa difokus dari tab. */}
      <div role="tabpanel" id={pillTabId("speed-profile", direction, "panel")} aria-labelledby={pillTabId("speed-profile", direction, "tab")} tabIndex={0} className="outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
      {/* items-start: petunjuk di bawah pemilih OLT membuat
          pembungkusnya lebih tinggi dari kontrol lain; items-center
          lama menggeser isian cari dan tombol Baca dari OLT turun
          ±9px dari tepi atas select sehingga tiga kontrol sebaris
          tidak sejajar tepinya (tangkapan putaran 134). */}
      {/* Celah baris bungkus 16px (gap-y-4, putaran 192):
          label OLT yang membungkus ke baris sendiri tidak
          menempel ke isian cari di atasnya, setoken bilah
          alat berlabel Logs. */}
      <div className={`${toolbarRow} items-start`}>
        {/* Urutan bilah alat satu bahasa dengan daftar lain
            (Users, Types, Splitters, Logs, Unconfigured): cari
            dulu, lalu saringan, lalu aksi (putaran 104). Urutan
            lama menaruh pemilih OLT sebelum isian cari, satu-
            satunya daftar yang berbeda, termasuk di mobile. */}
        {/* sm:mt-5: pemilih OLT kini berlabel terlihat di atas
            isian (putaran 140), kolomnya 20px lebih tinggi dari
            isian cari; bilah alat tetap items-start karena
            petunjuk di bawah select, jadi kontrol sebarisnya
            digeser turun setinggi baris label supaya tepi atas
            ketiganya sejajar. Di mobile kontrol bertumpuk dan
            geseran tidak dipakai. */}
        <SearchField value={q} onChange={setQ}
                     placeholder="Search profiles…" ariaLabel="Search profiles"
                     wrapperClassName="relative min-w-52 flex-1 sm:mt-5 sm:max-w-sm" />
        {/* Keadaan daftar OLT dinyatakan di pemilihnya (pola
            Unconfigured dan Logs): selama dimuat select hanya
            menunjukkan Semua OLT, dan itu tidak boleh terbaca
            sebagai memang tidak ada OLT lain. Lebar kolom dikunci
            sm:w-64 seperti kolom select Unconfigured: lebar
            shrink-to-fit lama ditentukan teks petunjuk di bawah
            select (sekitar 340px), lebih lebar dari select-nya
            sendiri, sehingga tombol Baca dari OLT terdorong
            menjauh dan tampak melayang terpisah dari kontrol lain
            (tangkapan putaran 136). Petunjuk kini membungkus di
            dalam kolom selebar select-nya. */}
        <span className="w-full sm:w-64">
          {/* Label terlihat di atas select (putaran 140): select
              ber-aria-label saja tampil anonim sesudah OLT dipilih
              ("TGR" tanpa nama kontrolnya), pola select bilah
              alat Logs, Users, ONU Types, dan Unconfigured. */}
          <label className={filterLabel}>
            OLT
            <select ref={oltSelectRef} value={oltId} onChange={(e) => { setOltId(e.target.value); setNote(""); setNoteError(false); }}
                    aria-label="Select OLT" aria-describedby={[showOltHint ? oltHintId : undefined, olts.isPending || olts.isError ? "sp-olt-note" : undefined].filter(Boolean).join(" ") || undefined} className={`${filterInput} w-full`}>
              <option value={ALL}>All OLTs</option>
              {/* OLT terpilih yang hilang dari daftar (terhapus
                  selagi halaman terbuka) tetap tampil sebagai opsi
                  cadangan: tanpa ini select mengaku "All OLTs"
                  padahal daftar di bawahnya masih tersaring OLT
                  itu (pola opsi cadangan filter Logs putaran 128
                  dan Unconfigured putaran 130). */}
              {oltId !== ALL && !(olts.data ?? []).some((o) => String(o.id) === oltId) && (
                <option value={oltId}>{olts.isPending ? `Loading OLT (id ${oltId})` : `Saved OLT (id ${oltId})`}</option>
              )}
              {(olts.data ?? []).map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
            </select>
          </label>
          <FilterStateNote id="sp-olt-note" loading={olts.isPending} error={olts.isError ? olts.error.message : undefined}
                           onRetry={() => olts.refetch()} retryBusy={olts.isFetching} label="OLT" />
          {/* Petunjuk memilih OLT menempel di pemilihnya, bukan
              baris lepas sesudah tombol Baca: di mobile baris
              lepas itu menambah satu baris bilah alat lagi
              (putaran 124). */}
          {showOltHint && (
            /* Satu baris di kolom 256px (putaran 140): kalimat
               lama membungkus dua baris dan membuat tepi bawah
               bilah alat bergerigi terhadap isian cari; tombol
               Baca dari OLT dan nota galat sesudah klik menyebut
               sumber device-nya secara utuh. */
            /* mt-1.5 setoken petunjuk Field di bawah kontrolnya
               (putaran 172). */
            <span id={oltHintId} className={fieldHint}>Select an OLT to read its profiles.</span>
          )}
        </span>
        {/* Reset toolbar saat filter aktif dan hasil tidak kosong,
            pola Configured dan Unconfigured (putaran 122); urutan
            cari, saringan, reset, lalu aksi Baca dari OLT. */}
        {filtering && rows.length > 0 && (
          <Button variant="quiet" className="shrink-0 sm:mt-5" onClick={resetFilters}>Reset filters</Button>
        )}
        {canWrite && (
          /* Terhalang, bukan mati diam: klik tanpa OLT terpilih
             menyatakan sebabnya sebagai catatan galat dan memindahkan
             fokus ke pemilih OLT (pola Simpan sebagai preset
             Authorize); catatan petunjuk di bawah tetap tampil
             sebelum klik pertama. */
          <Button blocked={!oltId || syncOltInactive} disabled={sync.isPending} busy={sync.isPending} className="flex-1 sm:mt-5 sm:flex-none"
                  title={!oltId ? "Select an OLT first to read profiles from the device." : syncOltInactive ? "The selected OLT is inactive; enable it first before reading profiles." : undefined}
                  /* Sebab terhalang masuk nama aksesibel, bukan hanya
                     title (pola aksi massal Configured): pembaca layar
                     yang memfokuskan tombolnya mendengar sebabnya
                     sebelum mengklik, bukan sesudah nota galat tampil
                     (putaran 206). */
                  aria-label={!oltId ? "Read from OLT (select an OLT first to read profiles from the device)" : syncOltInactive ? "Read from OLT (the selected OLT is inactive; enable it first)" : undefined}
                  onClick={() => {
                    if (!oltId || syncOltInactive) {
                      setNote(!oltId ? "Select an OLT first to read profiles from the device." : "The selected OLT is inactive; enable it first before reading profiles.");
                      setNoteError(true);
                      oltSelectRef.current?.focus();
                      return;
                    }
                    sync.mutate();
                  }}>
            {sync.isPending ? "Reading…" : "Read from OLT"}
          </Button>
        )}
        {/* Nota hasil aksi seukuran nota lokal Authorize (text-sm,
            putaran 100): tanpa ukuran ia mewarisi ukuran dasar dan
            melompat lebih besar dari petunjuk text-xs yang
            digantikannya di baris yang sama. */}
        {/* pt-2.5: nota teks sebaris diratakan ke tengah kontrol
            42px di sebelahnya sesudah bilah alat menjadi
            items-start; sm:pt-[30px] menambah baris label
            pemilih OLT (20px, putaran 140) supaya nota tetap
            setengah kontrol yang kini turun sm:mt-5. */}
        {note && <span className={`pt-2.5 text-sm sm:pt-[30px] ${noteError ? "text-down" : "text-muted"}`} role={noteError ? "alert" : "status"}>{note}</span>}
      </div>
      {/* Jejak job dibungkus mb-6 seperti jejak pindai Unconfigured:
          JobTrace hanya membawa mt-3 sendiri, jadi tanpa bungkus
          ini kotak jejak yang aktif menempel langsung ke kartu
          tabel di bawahnya tanpa jarak antar bagian 24px
          (putaran 110, angka putaran 168); mt-3 jejak pertama
          dinetralkan supaya jarak bilah alat ke jejak tetap token
          bilah alat 20px, bukan 32px (putaran 124). */}
      {(pushJob !== null || syncJob !== null) && (
        <div className="mb-6 [&>*:first-child]:mt-0">
          <JobTrace jobId={pushJob} />
          <JobTrace jobId={syncJob} />
        </div>
      )}

      <TableCard
        caption={`List of ${direction === "download" ? "download" : "upload"} speed profiles`}
        /* Baris bertombol aksi sm 40px hanya untuk peran tulis:
           skeleton tall mengikuti tinggi baris aslinya
           (putaran 116). Kelas bar skeleton ikut diikat peran
           yang sama: rowClass tetap 62px lama menimpa tallRows
           kondisionalnya, jadi skeleton peran baca-saja tampil
           20px per baris lebih tinggi dari baris aslinya
           (putaran 148). Pitch baca-saja 49px, bukan 47px: sel
           STATUS berisi TonePill 22px (teks 16 + bantalan 4 +
           border 2) yang lebih tinggi dari teks sel 20px,
           jadi 22 + bantalan sel 26 + garis baris 1 (putaran
           158, setoken bar baca-saja TR-069 45px). */
        tallRows={canWrite}
        /* Kartu mobile terukur 205px peran tulis (putaran 156,
           blok aksi mt-4 putaran 170):
           bantalan 42 + judul 22 + meta 29 + tiga tombol dua
           baris 112; baca-saja 93px. */
        skeletonRowClass={canWrite ? "h-[63px]" : "h-[45px]"}
        cardSkeletonHeight={canWrite ? 205 : 93}
        query={{ ...profiles, data: pageRows }}
        loadingText="Loading speed profiles…"
        empty={filtering ? "No profiles match these filters." : `No ${direction === "download" ? "download" : "upload"} speed profiles yet.`}
        emptyIcon={filtering ? <MagnifyingGlass size={22} aria-hidden /> : <Gauge size={22} aria-hidden />}
        emptyAction={filtering
          ? <Button variant="fiber" onClick={resetFilters}>Reset filters</Button>
          : addButton ?? undefined}
        columns={hasVlan ? [
          /* Aksi 29%: tiga aksi sebaris (Ubah, Simpan ke OLT, Hapus)
             butuh sekitar 270px termasuk bantalan sel; 22% lama masih
             membungkus Hapus ke baris kedua di lebar lg. Ruang diambil
             dari Nama, Speed, OLT, dan Status. Di 2xl Aksi 21%
             (±286px pada tabel 1360px) tetap menampung 270px itu dan
             Status 9% (±122px) tetap menampung pill Nonaktif ±106px
             termasuk bantalan sel: ruang kosong antara pill Status
             yang sudah rata tengah dan aksi menyusut, ruangnya
             pindah ke Nama supaya nama profil panjang lebih jarang
             membungkus (putaran 104 dan 142, pola penyeimbangan 2xl
             User Management). */
          { label: "Name", className: "w-[24%] 2xl:w-[34%]" }, { label: "Speed", className: "w-[12%] text-right" },
          { label: "OLT", className: "w-[10%]" }, { label: "VLAN", className: "w-[7%] text-right" },
          { label: "ONU", className: "w-[7%] text-right" }, { label: "Status", className: "w-[11%] text-center 2xl:w-[9%]" },
          { label: "Actions", className: "w-[29%] text-right 2xl:w-[21%]" },
        ] : [
          /* Tanpa kolom VLAN, ruangnya kembali ke Nama dan Aksi;
             penyeimbangan 2xl yang sama (Aksi 22% ±299px, Status
             9% ±122px pada tabel 1360px, putaran 142). */
          { label: "Name", className: "w-[28%] 2xl:w-[39%]" }, { label: "Speed", className: "w-[12%] text-right" },
          { label: "OLT", className: "w-[11%]" },
          { label: "ONU", className: "w-[7%] text-right" }, { label: "Status", className: "w-[11%] text-center 2xl:w-[9%]" },
          { label: "Actions", className: "w-[31%] text-right 2xl:w-[22%]" },
        ]}
        card={(p: SpeedProfileRow) => (
          <MobileCard key={p.id}>
            {/* gap-3: jarak judul ke kapsul 12px, satu bahasa
                kepala kartu mobile rute fokus (putaran 136). */}
            <MobileCardHead title={p.name}>
              <ActivePill active={p.is_active} />
            </MobileCardHead>
            {/* Segmen meta tidak terpotong di tengah frasa ("ONU" /
                angka, "VLAN" / nomor): MetaSegments bersama membungkus
                hanya di antara segmen, pemisah menempel pada segmen
                berikutnya. Nama OLT boleh membungkus: nama panjang
                tidak terpotong keluar kartu. */}
            {/* Kata sans, angka mono per segmen: pembungkus mono lama
                ikut memono-kan nama OLT dan kata VLAN/ONU, padahal
                kolom OLT desktop sans (putaran 88). */}
            <p className={cardMetaFirst}>
              <MetaSegments segments={[
                <SpeedValue kbps={p.speed_kbps} />,
                p.olt_name ?? "All OLTs",
                ...(p.vlan_id !== null ? [<span className="whitespace-nowrap">VLAN <span className="font-mono-num">{p.vlan_id}</span></span>] : []),
                <span className="whitespace-nowrap">ONU <span className="font-mono-num">{nf.format(p.onu_count)}</span></span>,
              ]} />
            </p>
            {/* Description yang diisi operator di drawer tampil di
                daftar: sebelumnya nilai tersimpan itu tidak pernah
                terlihat di baris maupun kartu sehingga operator
                tidak bisa membedakan profil bernama mirip tanpa
                membuka Ubah satu per satu (putaran 248). Baris
                meta kedua setoken cardMetaNext kartu mobile lain;
                kartu tanpa description tidak berubah, cermin
                skeleton tetap kartu tipikal tanpa description. */}
            {p.description && <p className={`${cardMetaNext} break-words`}>{p.description}</p>}
            {canWrite && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${p.name}`} onClick={() => setDrawer({ edit: p })}>Edit</Button>
                {/* Profil Semua OLT: klik membuka Ubah supaya OLT-nya bisa dipilih
                    (tombol disabled + tooltip tidak menjelaskan apa pun di sentuh). */}
                {/* Push bersama menonaktifkan tombol semua baris:
                    baris bukan sasaran menyebut sebab tunggunya,
                    bukan redup tanpa sebab (putaran 204). */}
                <Button size="sm" variant="secondary" disabled={push.isPending} busy={pushTarget === p.id && push.isPending} className="w-full" blocked={!!pushBlock(p)}
                        title={push.isPending && pushTarget !== p.id ? "Waiting for another profile to finish saving to the OLT." : pushBlock(p) ?? `Push this profile to OLT ${p.olt_name ?? ""}`}
                        aria-label={push.isPending && pushTarget !== p.id ? `Save ${p.name} to OLT (waiting for another profile to finish saving)` : pushBlock(p) ? `Save ${p.name} to OLT (${pushBlock(p)})` : `Save ${p.name} to OLT`}
                        onClick={() => { if (!p.olt_id) { setDrawer({ edit: p }); return; } if (pushBlock(p)) { setNote(pushBlock(p)!); setNoteError(true); return; } setPushTarget(p.id); push.mutate(p); }}>{pushLabel(p)}</Button>
                {/* Tiga aksi dalam grid dua kolom: Hapus melebar penuh di
                    baris kedua supaya tidak jadi tombol yatim setengah lebar. */}
                <Button size="sm" variant="danger" className="col-span-2 w-full" blocked={!!deleteBlock(p)}
                        title={deleteBlock(p)}
                        aria-label={deleteBlock(p) ? `Delete ${p.name} (${deleteBlock(p)})` : `Delete ${p.name}`}
                        onClick={() => setDel(p)}>Delete</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(p: SpeedProfileRow) => (
          <tr key={p.id}>
            {/* Subbaris description setoken subbaris sel lain
                (cellSub): nama tetap semibold satu baris pertama,
                description membungkus utuh di bawahnya; baris
                tanpa description tidak berubah (putaran 248). */}
            <td><span className={strongBreak}>{p.name}</span>{p.description && <span className={cellSub}>{p.description}</span>}</td>
            <td className={monoRight}><SpeedValue kbps={p.speed_kbps} /></td>
            <td className="break-words">{p.olt_name ?? "All OLTs"}</td>
            {hasVlan && <td className={monoRight}>{orDashSr(p.vlan_id, "no VLAN yet")}</td>}
            <td className={monoRight}>{nf.format(p.onu_count)}</td>
            <td className="text-center">
              <ActivePill active={p.is_active} />
            </td>
            <td className="text-right">
              {canWrite ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Edit ${p.name}`} onClick={() => setDrawer({ edit: p })}>Edit</Button>
                  {/* Simpan ke OLT adalah aksi komit baris ini (mendorong
                      profil ke device): semibold supaya hierarkinya di
                      atas Ubah yang rutin, dan tidak terbaca abu seperti
                      nonaktif (tangkapan putaran 54). Keadaan terhalang
                      (Semua OLT) tetap muted bergaris titik dari Button. */}
                  <Button size="sm" variant="quiet" disabled={push.isPending} busy={pushTarget === p.id && push.isPending} blocked={!!pushBlock(p)}
                          className={p.olt_id && !pushBlock(p) ? "font-semibold" : ""}
                          title={push.isPending && pushTarget !== p.id ? "Waiting for another profile to finish saving to the OLT." : pushBlock(p) ?? `Push this profile to OLT ${p.olt_name ?? ""}`}
                          aria-label={push.isPending && pushTarget !== p.id ? `Save ${p.name} to OLT (waiting for another profile to finish saving)` : pushBlock(p) ? `Save ${p.name} to OLT (${pushBlock(p)})` : `Save ${p.name} to OLT`}
                          onClick={() => { if (!p.olt_id) { setDrawer({ edit: p }); return; } if (pushBlock(p)) { setNote(pushBlock(p)!); setNoteError(true); return; } setPushTarget(p.id); push.mutate(p); }}>{pushLabel(p)}</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={!!deleteBlock(p)}
                          title={deleteBlock(p)}
                          aria-label={deleteBlock(p) ? `Delete ${p.name} (${deleteBlock(p)})` : `Delete ${p.name}`}
                          onClick={() => setDel(p)}>Delete</Button>
                </div>
              ) : dashSr("no actions")}
            </td>
          </tr>
        )}
      />
      {/* Footer hitungan tampil juga untuk satu halaman: pencarian
          satu halaman tetap mengumumkan jumlah hasilnya. */}
      {profiles.data && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={rows.length} unit="profiles">
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label={`Pagination for the ${direction === "download" ? "download" : "upload"} profile list`} />}
        </PageFooter>
      )}
      </div>

      {drawer && (
        <ProfileDrawer edit={drawer.edit} direction={direction} olts={olts.data ?? []}
                       oltsState={{ isPending: olts.isPending, error: olts.error?.message ?? null, isFetching: olts.isFetching, onRetry: () => olts.refetch() }}
                       onClose={() => setDrawer(null)} />
      )}
      {del && (
        <Confirm
          title={`Delete ${del.name}?`}
          body={del.onu_count > 0
            ? `This profile is used by ${nf.format(del.onu_count)} ${pluralUnit("ONU", del.onu_count)}. Change ${del.onu_count === 1 ? "that ONU's profile" : "those ONUs' profiles"} first, then this profile can be deleted.`
            : presetRefCountOf(del) > 0
              ? `This profile is used by ${nf.format(presetRefCountOf(del))} ONU ${pluralUnit("preset", presetRefCountOf(del))}. Change ${presetRefCountOf(del) === 1 ? "that preset" : "those presets"} first, then this profile can be deleted.`
              : del.olt_id === null && me.role !== "superadmin"
                ? "This is a global (All OLTs) profile. Only a Superadmin can delete it."
                : "The speed profile will be permanently deleted."}
          action="Delete"
          disabled={!!deleteBlock(del)}
          disabledReason={deleteBlock(del)}
          busy={remove.isPending}
          error={remove.error?.message}
          onConfirm={() => remove.mutate(del)}
          onClose={() => { remove.reset(); setDel(null); }}
        />
      )}
    </>
  );
}
