/** Drawer tambah/edit Splitter (dipindah utuh dari pages/settings/Splitters.tsx,
 *  Tahap 2C — tanpa perubahan perilaku/tampilan). */
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useForm } from "react-hook-form";
import * as z from "zod";
import { masterName } from "../../../lib/formSchemas";
import { Field, FilterStateNote, formGrid2, input, metaLabel, monoInput, orDashSr, textareaInput, wrapCenterRow, monoRight, mutedText, strongBreak, errorText } from "../../crud";
import { ModalShell } from "../../onu/modals/ModalShell";
import {
  api, qs, type OnuPreset, type OnuRow, type Page, type Splitter, type SplitterDetail, type Zone,
} from "../../../lib/api";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { coord, decNum, decRange, num, refineCoordPair } from "./forms";
import type { OptionsState } from "./types";
import { Button } from "../../ui/button";

const RATIOS = ["1:2", "1:4", "1:8", "1:16", "1:32", "1:64"] as const;
const TYPES = [["odc", "ODC"], ["odp", "ODP"]] as const;

/* Kunci identitas nama splitter backend: huruf kecil dan
   -, _, spasi sama-sama pemisah kata. Nama hanya pemisah
   ("___", "-") berkunci kosong dan ditolak backend, dan nama
   berkunci sama di zone yang sama adalah duplikat
   (putaran 270). */
const splitterNameKey = (v: string) =>
  v.toLowerCase().replace(/[-_\s]+/g, " ").trim();
/* Teks opsional splitter (code, location, notes) dinilai
   _clean_optional_text backend: kontrol ditolak, termasuk
   baris baru Enter pada textarea Note (putaran 270). */
const noControlText = (max: number) =>
  z.string().max(max, `Maximum ${max} characters`)
    .refine((v) => !/[\u0000-\u001f\u007f]/.test(v),
      "Must not contain control characters or line breaks");
/* Kode dikanonikkan backend: bentuk ODP menjadi huruf besar
   ber-dash, kode bebas lain menjadi huruf besar. Kirim
   bentuk kanonisnya supaya nilai terkirim sama dengan yang
   tersimpan (putaran 270). */
const canonicalSplitterCode = (v: string): string | null => {
  const cleaned = v.trim();
  if (!cleaned) return null;
  const m = /^([A-Za-z]{2,5})-?(\d{2}[A-Za-z]\d{3,5})(?![A-Za-z0-9])/.exec(cleaned);
  return m ? `${m[1].toUpperCase()}-${m[2].toUpperCase()}` : cleaned.toUpperCase();
};
/* Label ODP sesudah kode (cermin split_odp_name backend) dan
   kesamaan label berawalan (_same_odp_label): duplikat kode
   dinilai backend atas pasangan kode kanonis + label ini
   dalam ember OLT yang sama (putaran 272). */
const odpLabel = (name: string): string => {
  const m = /^\s*([A-Za-z]{2,5})-?(\d{2}[A-Za-z]\d{3,5})(?![A-Za-z0-9])[\s_\-]*(.*)$/s.exec(name);
  if (!m) return name.replace(/_/g, " ").split(/\s+/).filter(Boolean).join(" ");
  return m[3].replace(/_/g, " ").split(/\s+/).filter(Boolean).join(" ").replace(/^[-\s]+|[-\s]+$/g, "")
    .replace(/\s(?:au|aut|auth|authd)$/i, "");
};
const sameOdpLabel = (a: string, b: string): boolean => {
  const ka = splitterNameKey(a);
  const kb = splitterNameKey(b);
  return ka === kb || ka.startsWith(kb) || kb.startsWith(ka);
};

const splitterSchema = z.object({
  name: masterName()
    .refine((v) => splitterNameKey(v) !== "",
      "Name must contain letters or numbers, not only separators"),
  type: z.enum(["odc", "odp"]),
  /* Ratio boleh kosong hanya untuk splitter lama yang ratio-nya
     memang belum terisi (kolom nullable, splitter hasil adopsi
     device): memaksanya enum membuat nilai awal diam-diam 1:8
     dan simpan suntingan lain ikut menetapkan ratio itu.
     Kosong berarti ratio tidak dikirim saat simpan (putaran 258). */
  ratio: z.enum(RATIOS).or(z.literal("")),
  zone_id: z.string().min(1, "Select a zone"),
  parent_id: z.string(),
  code: noControlText(50),
  location: noControlText(255),
  latitude: coord(-90, 90),
  longitude: coord(-180, 180),
  insertion_loss_db: decRange(0, 99),
  notes: noControlText(500),
}).superRefine(refineCoordPair);
type SplitterForm = z.infer<typeof splitterSchema>;

export function SplitterDrawer({ edit, zones, zonesState, onClose }: {
  edit: Splitter | null; zones: Zone[];
  /** Keadaan query zone: memuat, gagal, dan kosong sungguhan
   *  harus terbaca berbeda, bukan sama-sama select kosong
   *  (putaran 124). */
  zonesState: OptionsState;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const detail = useQuery({
    queryKey: ["splitter", edit?.id],
    queryFn: () => api<SplitterDetail>(`/api/splitters/${edit!.id}`),
    enabled: !!edit,
  });
  const siblings = useQuery({
    queryKey: ["splitters", "all"],
    queryFn: () => api<Splitter[]>("/api/splitters"),
  });
  const { register, handleSubmit, watch, setValue, formState } = useForm<SplitterForm>({
    resolver: zodResolver(splitterSchema),
    mode: "onTouched",
    defaultValues: {
      name: edit?.name ?? "",
      type: (edit?.type ?? "odp") as SplitterForm["type"],
      /* Ratio kosong tetap kosong saat edit: "1:8" bawaan lama
         terbaca ratio tersimpan padahal splitter adopsi belum
         punya ratio, dan simpan apa pun ikut menetapkannya.
         Splitter baru tetap mulai 1:8 sebagai pilihan terlihat
         (putaran 258). */
      ratio: edit ? ((edit.ratio ?? "") as SplitterForm["ratio"]) : "1:8",
      zone_id: edit?.zone_id ? String(edit.zone_id) : "",
      parent_id: edit?.parent_id ? String(edit.parent_id) : "",
      code: edit?.code ?? "",
      location: edit?.location ?? "",
      latitude: edit?.latitude != null ? String(edit.latitude) : "",
      longitude: edit?.longitude != null ? String(edit.longitude) : "",
      insertion_loss_db: edit?.insertion_loss_db != null ? String(edit.insertion_loss_db).replace(".", ",") : "",
      notes: edit?.notes ?? "",
    },
  });
  const save = useMutation({
    mutationFn: (f: SplitterForm) => {
      const body = {
        name: f.name, type: f.type, zone_id: Number(f.zone_id),
        /* Teks opsional dikirim ter-trim seperti _clean_optional_text
           backend menyimpan: nilai terkirim sama dengan tersimpan,
           dan isian hanya-spasi menjadi kosong (putaran 272). */
        parent_id: num(f.parent_id), code: canonicalSplitterCode(f.code), location: f.location.trim() || null,
        latitude: decNum(f.latitude), longitude: decNum(f.longitude),
        insertion_loss_db: decNum(f.insertion_loss_db), notes: f.notes.trim() || null,
        /* Ratio kosong tidak dikirim: PATCH tanpa ratio membiarkan
           ratio lama (termasuk belum terisi) apa adanya, bukan
           menetapkan 1:8 diam-diam (putaran 258). */
        ...(f.ratio ? { ratio: f.ratio } : {}),
      };
      return edit
        ? api<SplitterDetail>(`/api/splitters/${edit.id}`, { method: "PATCH", json: body })
        : api<SplitterDetail>("/api/splitters", { method: "POST", json: body });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["splitters"] });
      qc.invalidateQueries({ queryKey: ["zones"] });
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
  // Induk hanya ODC dan satu zone dengan splitter ini (invariant produk, juga
  // divalidasi backend). Induk lama yang tidak lolos filter tetap ditampilkan
  // sebagai opsi fallback supaya baris legacy tetap bisa disimpan tanpa diubah.
  const watchedZone = watch("zone_id");
  const watchedParent = watch("parent_id");
  const watchedRatio = watch("ratio");
  const allSiblings = siblings.data ?? [];
  /* Turunan splitter yang diubah tidak boleh menjadi induknya:
     backend menolak siklus induk, dan daftar saudara di drawer
     ini cukup untuk menghitung himpunan turunannya, jadi opsi
     turunan tidak ditawarkan (putaran 268). */
  const descendantIds = new Set<number>();
  if (edit) {
    const queue = [edit.id];
    while (queue.length) {
      const cur = queue.pop()!;
      for (const s of allSiblings) {
        if (s.parent_id === cur && !descendantIds.has(s.id)) {
          descendantIds.add(s.id);
          queue.push(s.id);
        }
      }
    }
  }
  const parents = allSiblings.filter((s) =>
    s.id !== edit?.id && !descendantIds.has(s.id) && s.type === "odc" && String(s.zone_id) === watchedZone);
  /* Induk terpilih milik zone sebelumnya tidak boleh ikut terkirim
     sesudah zone diganti. Induk lama legacy pada zone awal edit
     tetap dipertahankan (opsi fallback di bawah); pembersihan
     hanya berjalan sesudah zone berubah dari nilai awal. */
  const initialZone = useRef(edit?.zone_id ? String(edit.zone_id) : "");
  useEffect(() => {
    if (!siblings.data || watchedZone === initialZone.current) return;
    if (watchedParent && !parents.some((s) => String(s.id) === watchedParent)) {
      setValue("parent_id", "", { shouldDirty: true });
    }
  }, [watchedZone, watchedParent, siblings.data, parents, setValue]);
  const parentFallback = edit?.parent_id != null
    && !parents.some((s) => s.id === edit.parent_id)
    ? allSiblings.find((s) => s.id === edit.parent_id) : undefined;
  /* Dua penjaga backend yang datanya sudah ada di drawer ini:
     ratio tidak boleh turun di bawah jumlah ONU terpasang atau
     port tertinggi yang terpakai, dan ODC yang masih punya turunan
     tidak boleh turun menjadi ODP. Simpan lama mengirim keduanya
     menjadi konflik umum di kaki drawer (putaran 266). */
  const watchedType = watch("type");
  const children = edit ? allSiblings.filter((s) => s.parent_id === edit.id) : [];
  const typeError = edit?.type === "odc" && watchedType === "odp" && siblings.isSuccess && children.length > 0
    ? `This splitter still has ${children.length} descendant ${children.length === 1 ? "splitter" : "splitters"}; move its descendants first before changing the type to ODP.`
    : undefined;
  const capacity = watchedRatio ? Number(watchedRatio.split(":")[1]) : null;
  const attachedCount = detail.isSuccess ? (detail.data?.onus.length ?? 0) : (edit?.onu_count ?? 0);
  const maxPort = detail.isSuccess
    ? Math.max(0, ...(detail.data?.onus ?? []).map((o) => o.splitter_port ?? 0)) : 0;
  const ratioError = edit && capacity !== null && capacity < attachedCount
    ? `Ratio ${watchedRatio} (capacity ${capacity}) is smaller than ${attachedCount} ONUs attached to this splitter.`
    : edit && capacity !== null && capacity < maxPort
      ? `Ratio ${watchedRatio} (capacity ${capacity}) is smaller than splitter port ${maxPort} currently used by an ONU.`
      : undefined;
  /* Pindah zone ditolak backend bila turunan masih di zone lama
     atau preset merujuk pasangan zone lama: kedua hitungannya
     terbaca dari daftar saudara dan preset di drawer ini, jadi
     pindahnya tertahan dengan sebabnya (putaran 268). Anak yang
     zone-nya sudah zone tujuan tidak menghalangi, cerminan
     backend. */
  const presets = useQuery({
    queryKey: ["onu-presets"],
    queryFn: () => api<OnuPreset[]>("/api/onu-presets"),
    enabled: !!edit,
  });
  const zoneMoved = !!edit && watchedZone !== "" && watchedZone !== initialZone.current;
  const childZoneConflict = zoneMoved
    ? children.filter((s) => s.zone_id !== null && String(s.zone_id) !== watchedZone).length : 0;
  const presetZoneConflict = zoneMoved
    ? (presets.data ?? []).filter((p) => p.splitter_id === edit!.id && p.zone_id !== null && String(p.zone_id) !== watchedZone).length : 0;
  /* Pindah zone ditolak backend hanya untuk ONU terpasang yang
     zone-nya terisi dan berbeda dari zone tujuan: ONU tanpa zone
     dan ONU yang sudah di zone tujuan tidak menghalangi
     (invariant ONU terpasang di master_data_service). Hitungan
     proksi "semua ONU terpasang" lama menahan pindah yang sah
     dengan sebab yang salah, jadi zone tiap ONU dibaca dari
     daftar ONU berfilter splitter ini (payload detail splitter
     tidak membawa zone_id per ONU). Hitungan hanya dipercaya
     bila daftarnya utuh dan sama dengan hitungan detail; selain
     itu pindahnya tertahan dengan sebab belum terverifikasi,
     bukan klaim jumlah yang belum terbukti (putaran 274). */
  /* Baris daftar ONU tidak membawa zone_id, jadi hitungan tepatnya
     dari total filter yang sama dengan predikat backend: semua
     terpasang dikurangi yang sudah di zone tujuan dan yang tanpa
     zone (filter zone_id=none berarti zone_id kosong). */
  const attachedOnus = useQuery({
    queryKey: ["onus", "splitter-zone-check", edit?.id, watchedZone],
    queryFn: async () => {
      const base = { splitter_id: edit!.id, size: 1 };
      const [all, inTarget, noZone] = await Promise.all([
        api<Page<OnuRow>>(`/api/onus${qs(base)}`),
        api<Page<OnuRow>>(`/api/onus${qs({ ...base, zone_id: watchedZone })}`),
        api<Page<OnuRow>>(`/api/onus${qs({ ...base, zone_id: "none" })}`),
      ]);
      return { total: all.total, mismatch: all.total - inTarget.total - noZone.total };
    },
    enabled: zoneMoved,
  });
  const zoneCheckComplete = attachedOnus.isSuccess
    && attachedOnus.data.mismatch >= 0
    && detail.isSuccess
    && attachedOnus.data.total === (detail.data?.onus.length ?? -1);
  const zoneMismatch = zoneCheckComplete ? attachedOnus.data.mismatch : null;
  const zoneError = childZoneConflict > 0
    ? `This splitter still has ${childZoneConflict} descendant ${childZoneConflict === 1 ? "splitter" : "splitters"} in the old zone; move its descendants first before moving the parent zone.`
    : presetZoneConflict > 0
      ? `This splitter is still referenced by ${presetZoneConflict} ${presetZoneConflict === 1 ? "preset" : "presets"} with the old zone; adjust the preset first before moving the zone.`
      : zoneMoved && zoneMismatch !== null && zoneMismatch > 0
        ? `This splitter still has ${zoneMismatch} ${zoneMismatch === 1 ? "ONU" : "ONUs"} in another zone; move ${zoneMismatch === 1 ? "it" : "them"} first before moving the zone.`
        : zoneMoved && attachedCount > 0 && zoneMismatch === null
          ? "The zones of the attached ONUs could not be verified yet, so the zone move is held. Try again in a moment."
          : undefined;
  /* Induk tersimpan yang ternyata turunan sendiri (data lama):
     backend menilai siklus setiap simpan yang membawa parent_id,
     jadi pilihan itu tertahan sampai induknya diganti. Induk
     warisan bukan ODC atau beda zone juga ditegakkan backend
     pada setiap simpan yang membawa parent_id (drawer ini
     selalu mengirimnya), jadi sebabnya dinyatakan di isian
     Parent, bukan galat umum (putaran 272). */
  const selectedParent = watchedParent !== ""
    ? allSiblings.find((s) => String(s.id) === watchedParent) : undefined;
  const parentError = watchedParent !== "" && descendantIds.has(Number(watchedParent))
    ? "The selected parent is a descendant of this splitter, which would form a cycle. Select another parent."
    : selectedParent && selectedParent.type !== "odc"
      ? "The selected parent is not an ODC. Select an ODC parent or No parent."
      : selectedParent && watchedZone !== "" && String(selectedParent.zone_id) !== watchedZone
        ? "The selected parent is in a different zone. Select a parent in this zone or No parent."
        : undefined;
  /* Nama berkunci sama di zone terpilih adalah duplikat
     backend (_check_splitter_name_unique): daftar saudara
     drawer ini cukup untuk menahannya di isian nama
     (putaran 270). */
  const watchedName = watch("name");
  const nameError = siblings.isSuccess && watchedZone !== ""
    && splitterNameKey(watchedName) !== ""
    && allSiblings.some((s) => s.id !== edit?.id
      && String(s.zone_id) === watchedZone
      && splitterNameKey(s.name) === splitterNameKey(watchedName))
    ? "A splitter with this name already exists in this zone. Choose another name."
    : undefined;
  /* Duplikat kode kanonis dalam ember OLT yang sama dengan
     label nama sama/berawalan ditolak backend
     (_check_splitter_code_unique): daftar saudara drawer ini
     cukup untuk menahannya di isian External ID. Ember drawer
     adalah olt_id tersimpan (drawer tidak mengirim olt_id)
     (putaran 272). */
  const watchedCode = watch("code");
  const canonCode = canonicalSplitterCode(watchedCode);
  const codeError = siblings.isSuccess && canonCode !== null
    && allSiblings.some((s) => s.id !== edit?.id
      && (s.code ?? "").toUpperCase() === canonCode
      && (s.olt_id ?? null) === (edit?.olt_id ?? null)
      && sameOdpLabel(odpLabel(s.name), odpLabel(watchedName)))
    ? `A splitter with code '${canonCode}' and a matching name already exists. Choose another External ID or name.`
    : undefined;
  const splitterBlocked = ratioError ?? typeError ?? zoneError ?? parentError ?? nameError ?? codeError;

  return (
    // Drawer edit Splitter memakai ModalShell `wide` (760px, sama seperti
    // EthPortModal) supaya tabel ONU terpasang muat; drawer lain tetap 600px.
    <ModalShell
      title={edit ? `Edit ${edit.name}` : "Add splitter"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={(edit ? !formState.isDirty : false) || !!splitterBlocked}
      disabledReason={splitterBlocked}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      busyLabel="Saving…"
      error={save.error?.message}
      wide
    >
      <Field label="Name" required error={formState.errors.name?.message ?? nameError}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} placeholder="Example: WNG-01B0102-Front SMP" {...register("name")} />
      </Field>
      <Field label="External ID" error={formState.errors.code?.message ?? codeError}><input className={monoInput} autoComplete="off" spellCheck={false} placeholder="Example: WNG-01B0102" {...register("code")} /></Field>
      {/* Tahap 3D: satu kolom di bawah sm supaya field tidak sempit di bottom
        sheet mobile; desktop (viewport >= 640px) tetap 2 kolom. */}
      <div className={formGrid2}>
        <Field label="Type" error={formState.errors.type?.message ?? typeError}>
          <select className={input} {...register("type")}>
            {/* Nilai tipe tersimpan di luar enum tampil sebagai
                opsi cadangan: tanpa ini select mengaku ODC
                padahal nilai formulirnya lain (putaran 272). */}
            {watchedType && !TYPES.some(([v]) => v === watchedType) && (
              <option value={watchedType}>{watchedType} (saved)</option>
            )}
            {TYPES.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
          </select>
        </Field>
        <Field label="Ratio" error={formState.errors.ratio?.message ?? ratioError}
               hint={!ratioError && watchedRatio === "" ? "No ratio yet. Capacity stays unknown until a ratio is set." : undefined}>
          <select className={monoInput} {...register("ratio")}>
            {/* Opsi kosong hanya untuk splitter lama yang ratio-nya
                belum terisi: tanpa ini select mengaku 1:8 padahal
                belum ada ratio tersimpan (putaran 258). */}
            {watchedRatio === "" && <option value="">Not set yet</option>}
            {watchedRatio !== "" && !RATIOS.includes(watchedRatio as typeof RATIOS[number]) && (
              <option value={watchedRatio}>{watchedRatio} (saved)</option>
            )}
            {RATIOS.map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
        </Field>
      </div>
      <Field label="Zone" required error={formState.errors.zone_id?.message ?? zoneError}
             hint={!zonesState.isPending && !zonesState.error && zones.length === 0 ? "No zones yet. Create a zone in the Zone tab first." : undefined}>
        <select className={input} aria-describedby={zonesState.isPending || zonesState.error ? "splitter-zone-note" : undefined} {...register("zone_id")}>
          <option value="">Select a zone…</option>
          {/* Zone terpilih yang hilang dari daftar (daftar dimuat,
              gagal, atau zone terhapus selagi drawer terbuka)
              tetap tampil berlabel keadaannya: opsi cadangan dari
              nilai edit saja meninggalkan nilai pilihan operator
              yang hilang tanpa opsi, select mengaku "Select a
              zone…" padahal id itu yang terkirim (putaran 258,
              pola nilai terkini Authorize). */}
          {watchedZone && !zones.some((zn) => String(zn.id) === watchedZone) && (
            <option value={watchedZone}>{zonesState.isPending ? `Loading zone (id ${watchedZone})` : `Saved zone (id ${watchedZone})`}</option>
          )}
          {zones.map((zn) => <option key={zn.id} value={zn.id}>{zn.name}</option>)}
        </select>
        <FilterStateNote id="splitter-zone-note" loading={zonesState.isPending} error={zonesState.error} onRetry={zonesState.onRetry} retryBusy={zonesState.isFetching} label="Zone" />
      </Field>
      <Field label="Parent (ODC)" error={parentError}
             hint={!watchedZone
               ? "Select a zone first to see ODC parents."
               : siblings.data && parents.length === 0 && !parentFallback
                 ? "No ODC in this zone yet."
                 : undefined}>
        <select className={input} aria-describedby={siblings.isPending || siblings.isError ? "splitter-parent-note" : undefined} {...register("parent_id")}>
          <option value="">No parent</option>
          {parentFallback && (
            <option value={parentFallback.id}>{parentFallback.name} (previous parent{parentFallback.type !== "odc" ? ", not an ODC" : String(parentFallback.zone_id) !== watchedZone ? ", different zone" : ""})</option>
          )}
          {/* Induk terpilih yang tidak ada di daftar induk maupun
              cadangan induk lama (daftar saudara masih dimuat atau
              gagal, induk terhapus) tetap tampil berlabel
              keadaannya: tanpa ini select mengaku "No parent"
              padahal id induk itu yang terkirim saat simpan
              (putaran 258). Penjaganya kesamaan id dengan cadangan
              induk lama, bukan keberadaan cadangan itu: induk
              pilihan operator yang hilang sesudah diganti dari
              induk lama tetap butuh opsi cadangannya sendiri
              walau opsi "(previous parent)" ikut tampil
              (putaran 260). */}
          {watchedParent && !parents.some((s) => String(s.id) === watchedParent) && String(parentFallback?.id) !== watchedParent && (
            <option value={watchedParent}>{siblings.isPending ? `Loading parent (id ${watchedParent})` : `Saved parent (id ${watchedParent})`}</option>
          )}
          {parents.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
        <FilterStateNote id="splitter-parent-note" loading={siblings.isPending} error={siblings.error?.message ?? null} onRetry={() => siblings.refetch()} retryBusy={siblings.isFetching} label="Parent" />
      </Field>
      <Field label="Location" error={formState.errors.location?.message}><input className={input} autoComplete="off" placeholder="Example: In front of SMP N 2" {...register("location")} /></Field>
      <div className={formGrid2}>
        <Field label="Latitude" error={formState.errors.latitude?.message}><input className={monoInput} inputMode="decimal" placeholder="Example: -6.200000" {...register("latitude")} /></Field>
        <Field label="Longitude" error={formState.errors.longitude?.message}><input className={monoInput} inputMode="decimal" placeholder="Example: 106.816660" {...register("longitude")} /></Field>
      </div>
      <div className={formGrid2}>
        <Field label="Insertion attenuation (dB)" error={formState.errors.insertion_loss_db?.message}><input className={monoInput} inputMode="decimal" placeholder="Example: 3.5" {...register("insertion_loss_db")} /></Field>
      </div>
      {/* Note sampai 500 karakter: isian satu baris setengah lebar
          lama menggulir isinya di dalam kotak sempit sehingga
          catatan panjang tidak terbaca utuh saat diperiksa.
          Textarea tiga baris selebar drawer setoken
          textareaInput, pola Address Authorize (putaran 254);
          placeholder contoh seperti isian teks drawer lain
          (putaran 160). */}
      <Field label="Note" error={formState.errors.notes?.message}><textarea className={textareaInput} rows={3} maxLength={500} autoComplete="off" placeholder="Example: Installed on the pole in front of the village hall" {...register("notes")} /></Field>

      {edit && (
        /* Tanpa mt ekstra: isian terakhir sudah membawa mb-3.5
           ritme antarblok drawer 14px (blok berlabel Community
           SNMP dan Pemilik utama drawer OLT berjarak sama);
           mt-2 lama menjadikannya 22px, pola yang sama dengan
           grup Koordinat Authorize yang diluruskan putaran 172
           (putaran 176). */
        <div>
          {/* Label bagian kecil memakai metaLabel bersama (11px
              medium uppercase tracking-wide): salinan tangan
              text-xs tracking-[0.02em] lama adalah satu-satunya
              label kecil di rute fokus yang tidak memakai token
              bersama itu (putaran 110). */}
          <p className={`${metaLabel} mb-1.5`}>Installed ONUs</p>
          {detail.isPending ? (
            <p className={mutedText} role="status">Loading ONUs…</p>
          ) : detail.isError ? (
            <p className={`${wrapCenterRow} ${errorText}`} role="alert">
              Failed to load the installed ONU list.
              <Button size="sm" variant="quiet" aria-label="Try again loading the installed ONU list" onClick={() => detail.refetch()} busy={detail.isFetching}>Try Again</Button>
            </p>
          ) : detail.data?.onus.length ? (
            /* overscroll-x-contain setoken pembungkus tabel
               TableCard: geser mendatar yang mentok tidak
               merambat menjadi navigasi peramban, badan dialog
               tetap tertahan aturan sentral CSS
               .overflow-y-auto (contain penuh menahan gulir
               tegak, keluhan pemilik 2026-12-09). */
            <div className="overflow-x-auto overscroll-x-contain">
              <table className="tbl tbl--flush">
                <caption className="sr-only">List of ONUs installed on the splitter</caption>
                <thead>
                  <tr><th scope="col" className="text-right">Port</th><th scope="col">Serial Number</th><th scope="col">Customer Name</th></tr>
                </thead>
                <tbody>
                  {detail.data.onus.map((o) => (
                    <tr key={o.id}>
                      <td className={monoRight}>{orDashSr(o.splitter_port, "port not recorded yet")}</td>
                      <td className="font-mono-num">{o.serial_number}</td>
                      <td className={strongBreak}>{orDashSr(o.customer_name ?? o.name, "name not read yet")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <p className={mutedText}>No ONUs yet.</p>}
        </div>
      )}
    </ModalShell>
  );
}
