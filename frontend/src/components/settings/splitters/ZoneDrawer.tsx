/** Drawer tambah/edit Zone (dipindah utuh dari pages/settings/Splitters.tsx,
 *  Tahap 2C — tanpa perubahan perilaku/tampilan). */
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useForm } from "react-hook-form";
import * as z from "zod";
import { masterName } from "../../../lib/formSchemas";
import { Drawer, Field, formGrid2, input, monoInput } from "../../crud";
import { api, type Zone } from "../../../lib/api";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { useAuth } from "../../../lib/auth";
import { coord, decNum, refineCoordPair } from "./forms";

/* Kunci nama zone backend: "_" dianggap spasi dan spasi
   dirapatkan, jadi nama hanya pemisah ("___") kosong sesudah
   normalisasi dan ditolak, dan "Kecamatan_Selogiri" adalah
   zone yang sama dengan "Kecamatan Selogiri" (putaran 270). */
const zoneNameKey = (v: string) =>
  v.replace(/_/g, " ").split(/\s+/).filter(Boolean).join(" ").toLowerCase();

const zoneSchema = z.object({
  name: masterName()
    .refine((v) => zoneNameKey(v) !== "",
      "Name must contain letters or numbers, not only separators"),
  /* ID eksternal dinilai clean_optional_text backend: kontrol
     ditolak, bukan hanya batas panjang (putaran 270). */
  external_id: z.string().max(50, "Maximum 50 characters")
    .refine((v) => !/[\u0000-\u001f\u007f]/.test(v),
      "Must not contain control characters or line breaks"),
  latitude: coord(-90, 90),
  longitude: coord(-180, 180),
}).superRefine(refineCoordPair);
type ZoneForm = z.infer<typeof zoneSchema>;

export function ZoneDrawer({ edit, onClose }: { edit: Zone | null; onClose: () => void }) {
  const qc = useQueryClient();
  const { register, handleSubmit, watch, formState } = useForm<ZoneForm>({
    resolver: zodResolver(zoneSchema),
    mode: "onTouched",
    defaultValues: {
      name: edit?.name ?? "",
      external_id: edit?.external_id ?? "",
      latitude: edit?.latitude != null ? String(edit.latitude) : "",
      longitude: edit?.longitude != null ? String(edit.longitude) : "",
    },
  });
  const save = useMutation({
    mutationFn: (f: ZoneForm) => {
      /* Nama dikirim dalam bentuk kanonis backend
         (_clean_zone_name: "_" menjadi spasi, spasi
         dirapatkan, huruf besar/kecil dipertahankan) dan ID
         eksternal ter-trim: nilai terkirim sama dengan yang
         tersimpan, bukan berubah diam-diam sesudah simpan
         (putaran 272). */
      const body = {
        name: f.name.replace(/_/g, " ").split(/\s+/).filter(Boolean).join(" "),
        external_id: f.external_id.trim() || null,
        latitude: decNum(f.latitude), longitude: decNum(f.longitude),
      };
      return edit
        ? api<Zone>(`/api/zones/${edit.id}`, { method: "PATCH", json: body })
        : api<Zone>("/api/zones", { method: "POST", json: body });
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["zones"] }); onClose(); },
  });
  /* Galat simpan lama dibersihkan saat isian berubah (pola
     drawer profil TR-069 putaran 125, putaran 128). */
  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    const sub = watch(() => { if (saveRef.current.isError) saveRef.current.reset(); });
    return () => sub.unsubscribe();
  }, [watch]);
  /* Nama zone unik per pemilik sesudah normalisasi kunci di
     atas: duplikat lama terkirim menjadi konflik umum.
     Ember pemiliknya pemilik zone saat ubah dan penulisnya
     sendiri saat buat (putaran 270). */
  const { me } = useAuth();
  const zoneList = useQuery({
    queryKey: ["zones"],
    queryFn: () => api<Zone[]>("/api/zones"),
  });
  const watchedName = watch("name");
  const nameOwner = edit ? edit.owner_id : me.id;
  const nameError = zoneList.isSuccess && zoneNameKey(watchedName) !== ""
    && (zoneList.data ?? []).some((zn) => zn.id !== edit?.id
      && zn.owner_id === nameOwner
      && zoneNameKey(zn.name) === zoneNameKey(watchedName))
    ? "A zone with this name already exists. Choose another name."
    : undefined;

  return (
    <Drawer
      title={edit ? `Edit ${edit.name}` : "Add zone"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={(edit ? !formState.isDirty : false) || !!nameError}
      disabledReason={nameError}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
      <Field label="Name" required error={formState.errors.name?.message ?? nameError}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" placeholder="Example: Wonogiri" {...register("name")} />
      </Field>
      <Field label="External ID" error={formState.errors.external_id?.message}><input className={monoInput} autoComplete="off" spellCheck={false} placeholder="Example: WNG" {...register("external_id")} /></Field>
      {/* Tahap 3D: satu kolom di bawah sm supaya field lat/long tidak sempit
        di bottom sheet mobile; desktop (viewport >= 640px) tetap 2 kolom. */}
      <div className={formGrid2}>
        <Field label="Latitude" error={formState.errors.latitude?.message}><input className={monoInput} inputMode="decimal" placeholder="Example: -6.200000" {...register("latitude")} /></Field>
        <Field label="Longitude" error={formState.errors.longitude?.message}><input className={monoInput} inputMode="decimal" placeholder="Example: 106.816660" {...register("longitude")} /></Field>
      </div>
    </Drawer>
  );
}
