/** Drawer tambah/edit Splitter (dipindah utuh dari pages/settings/Splitters.tsx,
 *  Tahap 2C — tanpa perubahan perilaku/tampilan). */
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import * as z from "zod";
import { masterName } from "../../../lib/formSchemas";
import { Field, input, orDash } from "../../crud";
import { ModalShell } from "../../onu/modals/ModalShell";
import {
  api, type Splitter, type SplitterDetail, type Zone,
} from "../../../lib/api";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { coord, decNum, decRange, num, refineCoordPair } from "./forms";
import { Button } from "../../ui/button";

const RATIOS = ["1:2", "1:4", "1:8", "1:16", "1:32", "1:64"] as const;
const TYPES = [["odc", "ODC"], ["odp", "ODP"]] as const;

const splitterSchema = z.object({
  name: masterName(),
  type: z.enum(["odc", "odp"]),
  ratio: z.enum(RATIOS),
  zone_id: z.string().min(1, "Pilih zona"),
  parent_id: z.string(),
  code: z.string().max(50, "Maksimal 50 karakter"),
  location: z.string().max(255, "Maksimal 255 karakter"),
  latitude: coord(-90, 90),
  longitude: coord(-180, 180),
  insertion_loss_db: decRange(0, 99),
  notes: z.string().max(500, "Maksimal 500 karakter"),
}).superRefine(refineCoordPair);
type SplitterForm = z.infer<typeof splitterSchema>;

export function SplitterDrawer({ edit, zones, onClose }: {
  edit: Splitter | null; zones: Zone[]; onClose: () => void;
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
  const { register, handleSubmit, watch, formState } = useForm<SplitterForm>({
    resolver: zodResolver(splitterSchema),
    mode: "onTouched",
    defaultValues: {
      name: edit?.name ?? "",
      type: (edit?.type ?? "odp") as SplitterForm["type"],
      ratio: (edit?.ratio ?? "1:8") as SplitterForm["ratio"],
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
        name: f.name, type: f.type, ratio: f.ratio, zone_id: Number(f.zone_id),
        parent_id: num(f.parent_id), code: f.code || null, location: f.location || null,
        latitude: decNum(f.latitude), longitude: decNum(f.longitude),
        insertion_loss_db: decNum(f.insertion_loss_db), notes: f.notes || null,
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
  // Induk hanya ODC dan satu zone dengan splitter ini (invariant produk, juga
  // divalidasi backend). Induk lama yang tidak lolos filter tetap ditampilkan
  // sebagai opsi fallback supaya baris legacy tetap bisa disimpan tanpa diubah.
  const watchedZone = watch("zone_id");
  const allSiblings = siblings.data ?? [];
  const parents = allSiblings.filter((s) =>
    s.id !== edit?.id && s.type === "odc" && String(s.zone_id) === watchedZone);
  const parentFallback = edit?.parent_id != null
    && !parents.some((s) => s.id === edit.parent_id)
    ? allSiblings.find((s) => s.id === edit.parent_id) : undefined;

  return (
    // Drawer edit Splitter memakai ModalShell `wide` (760px, sama seperti
    // EthPortModal) supaya tabel ONU terpasang muat; drawer lain tetap 600px.
    <ModalShell
      title={edit ? `Ubah ${edit.name}` : "Tambah splitter"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={edit ? !formState.isDirty : false}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      busyLabel="Menyimpan…"
      error={save.error?.message}
      wide
    >
      <Field label="Nama" required error={formState.errors.name?.message}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" placeholder="Contoh: WNG-01B0102-Depan SMP" {...register("name")} />
      </Field>
      <Field label="ID eksternal" error={formState.errors.code?.message}><input className={input} autoComplete="off" placeholder="Contoh: WNG-01B0102" {...register("code")} /></Field>
      {/* Tahap 3D: satu kolom di bawah sm supaya field tidak sempit di bottom
        sheet mobile; desktop (viewport >= 640px) tetap 2 kolom. */}
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        <Field label="Tipe">
          <select className={input} {...register("type")}>
            {TYPES.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
          </select>
        </Field>
        <Field label="Rasio">
          <select className={`${input} font-mono-num`} {...register("ratio")}>
            {RATIOS.map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
        </Field>
      </div>
      <Field label="Zona" required error={formState.errors.zone_id?.message}>
        <select className={input} {...register("zone_id")}>
          <option value="">Pilih zona…</option>
          {/* Zona tersimpan yang belum ada di daftar (daftar masih
              dimuat) tetap tampil supaya select tidak terbaca kosong. */}
          {edit?.zone_id != null && !zones.some((zn) => zn.id === edit.zone_id) && (
            <option value={edit.zone_id}>Zona tersimpan (id {edit.zone_id})</option>
          )}
          {zones.map((zn) => <option key={zn.id} value={zn.id}>{zn.name}</option>)}
        </select>
      </Field>
      <Field label="Induk (ODC)">
        <select className={input} {...register("parent_id")}>
          <option value="">Tanpa induk</option>
          {parentFallback && (
            <option value={parentFallback.id}>{parentFallback.name} (induk lama)</option>
          )}
          {parents.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
        </select>
      </Field>
      <Field label="Lokasi" error={formState.errors.location?.message}><input className={input} autoComplete="off" placeholder="Contoh: Depan SMP N 2" {...register("location")} /></Field>
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        <Field label="Lintang" error={formState.errors.latitude?.message}><input className={`${input} font-mono-num`} inputMode="decimal" placeholder="-6.200000" {...register("latitude")} /></Field>
        <Field label="Bujur" error={formState.errors.longitude?.message}><input className={`${input} font-mono-num`} inputMode="decimal" placeholder="106.816660" {...register("longitude")} /></Field>
      </div>
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        <Field label="Redaman sisipan (dB)" error={formState.errors.insertion_loss_db?.message}><input className={`${input} font-mono-num`} inputMode="decimal" placeholder="Contoh: 3,5" {...register("insertion_loss_db")} /></Field>
        <Field label="Catatan" error={formState.errors.notes?.message}><input className={input} {...register("notes")} /></Field>
      </div>

      {edit && (
        <div className="mt-2">
          <p className="mb-1 text-xs uppercase tracking-[0.02em] text-muted">ONU terpasang</p>
          {detail.isPending ? (
            <p className="text-muted">Memuat ONU…</p>
          ) : detail.isError ? (
            <p className="flex flex-wrap items-center gap-2 text-sm text-down" role="alert">
              Daftar ONU terpasang gagal dimuat.
              <Button size="sm" variant="quiet" aria-label="Coba lagi memuat daftar ONU terpasang" onClick={() => detail.refetch()} busy={detail.isFetching}>Coba lagi</Button>
            </p>
          ) : detail.data?.onus.length ? (
            <div className="overflow-x-auto">
              <table className="tbl tbl--flush">
                <caption className="sr-only">Daftar ONU terpasang pada splitter</caption>
                <thead>
                  <tr><th scope="col" className="text-right">Port</th><th scope="col">Nomor seri</th><th scope="col">Nama pelanggan</th></tr>
                </thead>
                <tbody>
                  {detail.data.onus.map((o) => (
                    <tr key={o.id}>
                      <td className="font-mono-num text-right">{orDash(o.splitter_port)}</td>
                      <td className="font-mono-num">{o.serial_number}</td>
                      <td className="font-semibold">{orDash(o.customer_name ?? o.name)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <p className="text-muted">Belum ada ONU.</p>}
        </div>
      )}
    </ModalShell>
  );
}
