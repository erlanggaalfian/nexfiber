/** Drawer tambah/edit Zone (dipindah utuh dari pages/settings/Splitters.tsx,
 *  Tahap 2C — tanpa perubahan perilaku/tampilan). */
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import * as z from "zod";
import { masterName } from "../../../lib/formSchemas";
import { Drawer, Field, input } from "../../crud";
import { api, type Zone } from "../../../lib/api";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { coord, decNum, refineCoordPair } from "./forms";

const zoneSchema = z.object({
  name: masterName(),
  external_id: z.string().max(50, "Maksimal 50 karakter"),
  latitude: coord(-90, 90),
  longitude: coord(-180, 180),
}).superRefine(refineCoordPair);
type ZoneForm = z.infer<typeof zoneSchema>;

export function ZoneDrawer({ edit, onClose }: { edit: Zone | null; onClose: () => void }) {
  const qc = useQueryClient();
  const { register, handleSubmit, formState } = useForm<ZoneForm>({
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
      const body = {
        name: f.name, external_id: f.external_id || null,
        latitude: decNum(f.latitude), longitude: decNum(f.longitude),
      };
      return edit
        ? api<Zone>(`/api/zones/${edit.id}`, { method: "PATCH", json: body })
        : api<Zone>("/api/zones", { method: "POST", json: body });
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["zones"] }); onClose(); },
  });

  return (
    <Drawer
      title={edit ? `Ubah ${edit.name}` : "Tambah zona"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={edit ? !formState.isDirty : false}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
      <Field label="Nama" required error={formState.errors.name?.message}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" placeholder="Contoh: Wonogiri" {...register("name")} />
      </Field>
      <Field label="ID eksternal" error={formState.errors.external_id?.message}><input className={input} autoComplete="off" placeholder="Contoh: WNG" {...register("external_id")} /></Field>
      {/* Tahap 3D: satu kolom di bawah sm supaya field lat/long tidak sempit
        di bottom sheet mobile; desktop (viewport >= 640px) tetap 2 kolom. */}
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        <Field label="Lintang" error={formState.errors.latitude?.message}><input className={`${input} font-mono-num`} inputMode="decimal" placeholder="-6.200000" {...register("latitude")} /></Field>
        <Field label="Bujur" error={formState.errors.longitude?.message}><input className={`${input} font-mono-num`} inputMode="decimal" placeholder="106.816660" {...register("longitude")} /></Field>
      </div>
    </Drawer>
  );
}
