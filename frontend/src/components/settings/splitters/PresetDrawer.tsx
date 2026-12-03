/** Drawer tambah/edit preset ONU (dipindah utuh dari pages/settings/Splitters.tsx,
 *  Tahap 2C — tanpa perubahan perilaku/tampilan).
 *  Tidak ada halaman preset khusus di router (main.tsx di luar cakupan area
 *  ini), jadi manajemen preset tinggal di tab ketiga halaman ini — preset
 *  terikat zone/splitter, jadi ini tempatnya yang paling masuk akal tanpa
 *  menambah route baru. */
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { useForm, useWatch } from "react-hook-form";
import * as z from "zod";
import { masterName } from "../../../lib/formSchemas";
import { Drawer, Field, input } from "../../crud";
import { profileLabel } from "../../data";
import { Radios } from "../../onu/modals/ModalShell";
import {
  api, type OnuPreset, type OnuType, type SpeedProfile, type Splitter, type Vlan, type Zone,
} from "../../../lib/api";
import { shouldAutoFocus } from "../../../lib/desktopFocus";

const presetSchema = z.object({
  name: masterName(),
  onu_type_id: z.string().min(1, "Pilih tipe ONU"),
  vlan: z.string().refine(
    (v) => v === "" || (/^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 4094),
    "VLAN harus 1 sampai 4094"),
  download_profile: z.string().max(50, "Maksimal 50 karakter"),
  upload_profile: z.string().max(50, "Maksimal 50 karakter"),
  onu_mode: z.enum(["routing", "bridging"]),
  wan_mode: z.enum(["webpage", "dhcp", "static", "pppoe"]),
  zone_id: z.string(),
  splitter_id: z.string(),
});
type PresetForm = z.infer<typeof presetSchema>;

export function PresetDrawer({ edit, zones, splitters, types, onClose }: {
  edit: OnuPreset | null; zones: Zone[]; splitters: Splitter[]; types: OnuType[];
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const { register, handleSubmit, formState, control, setValue } = useForm<PresetForm>({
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
  // Pilihan splitter mengikuti zona terpilih: pasangan zona dan splitter
  // yang tidak cocok ditolak backend, jadi pilihan yang pasti ditolak
  // tidak ditawarkan. Splitter tersimpan tetap tampil saat mengubah
  // preset lama yang zonanya belum dipilih.
  const zoneId = useWatch({ control, name: "zone_id" });
  const splitterId = useWatch({ control, name: "splitter_id" });
  const onuMode = useWatch({ control, name: "onu_mode" });
  const vlanValue = useWatch({ control, name: "vlan" });
  const downloadProfile = useWatch({ control, name: "download_profile" });
  const uploadProfile = useWatch({ control, name: "upload_profile" });
  // Profil kecepatan dipilih dari daftar nyata per arah, bukan teks bebas:
  // preset menyimpan nama profil dan Authorize mencocokkannya per nama,
  // jadi salah ketik membuat preset diam-diam tidak mengisi kecepatan.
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
  const vlanOptions = (() => {
    const byNumber = new Map<number, string[]>();
    for (const v of vlans.data ?? []) {
      const names = byNumber.get(v.vlan_id) ?? [];
      if (!names.includes(v.name)) names.push(v.name);
      byNumber.set(v.vlan_id, names);
    }
    return [...byNumber.entries()].sort((a, b) => a[0] - b[0]);
  })();
  const profileOptions = (direction: "download" | "upload", current: string) => {
    const rows = (profiles.data ?? []).filter((p) => p.direction === direction);
    const known = rows.some((p) => p.name === current);
    return (
      <>
        <option value="">Tanpa profil</option>
        {rows.map((p) => (
          <option key={p.id} value={p.name}>{profileLabel(p.name, p.speed_kbps)}</option>
        ))}
        {/* Nama lama yang tidak ada lagi di daftar tetap tampil supaya
            nilai tersimpan tidak hilang diam-diam saat drawer dibuka. */}
        {current && !known && <option value={current}>{current}</option>}
      </>
    );
  };
  const splitterOptions = splitters.filter((sp) =>
    !zoneId || String(sp.zone_id) === zoneId || String(sp.id) === splitterId);
  useEffect(() => {
    if (!zoneId || !splitterId) return;
    const current = splitters.find((sp) => String(sp.id) === splitterId);
    if (current && String(current.zone_id) !== zoneId) {
      setValue("splitter_id", "", { shouldDirty: true });
    }
  }, [zoneId, splitterId, splitters, setValue]);

  const save = useMutation({
    mutationFn: (f: PresetForm) => {
      const body = {
        name: f.name, onu_type_id: Number(f.onu_type_id),
        vlan: f.vlan ? Number(f.vlan) : null,
        download_profile: f.download_profile || null,
        upload_profile: f.upload_profile || null,
        onu_mode: f.onu_mode, wan_mode: f.wan_mode,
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
  return (
    <Drawer
      title={edit ? `Ubah ${edit.name}` : "Tambah preset"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={edit ? !formState.isDirty : false}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
      <Field label="Nama" error={formState.errors.name?.message}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" {...register("name")} />
      </Field>
      <Field label="Tipe ONU" error={formState.errors.onu_type_id?.message}>
        <select className={input} {...register("onu_type_id")}>
          <option value="">Pilih tipe…</option>
          {/* Tipe tersimpan yang belum ada di daftar (daftar masih
              dimuat) tetap tampil supaya select tidak terbaca kosong. */}
          {edit?.onu_type_id != null && !types.some((t) => t.id === edit.onu_type_id) && (
            <option value={edit.onu_type_id}>Tipe tersimpan (id {edit.onu_type_id})</option>
          )}
          {types.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
        </select>
      </Field>
      <Field label="VLAN (opsional)" error={formState.errors.vlan?.message}>
        {/* Terkendali seperti pilihan profil: opsi tiba async, select tak
            terkendali kehilangan nilai tersimpan saat opsi diganti. */}
        <select className={`${input} font-mono-num`} {...register("vlan")} value={vlanValue ?? ""}>
          <option value="">Tanpa VLAN</option>
          {vlanOptions.map(([num, names]) => (
            <option key={num} value={num}>{num} - {names.join(" / ")}</option>
          ))}
          {/* Nomor lama yang tidak ada lagi di master tetap tampil supaya
              nilai tersimpan tidak hilang diam-diam saat drawer dibuka. */}
          {vlanValue && !vlanOptions.some(([num]) => String(num) === vlanValue) && (
            <option value={vlanValue}>{vlanValue}</option>
          )}
        </select>
        {vlans.isPending && <span className="mt-1 block text-xs text-muted">Memuat daftar VLAN…</span>}
        {vlans.isError && <span className="mt-1 block text-xs text-down" role="alert">Daftar VLAN gagal dimuat, pilihan di atas belum lengkap.</span>}
      </Field>
      <Field label="Profil unduh (opsional)" error={formState.errors.download_profile?.message}>
        {/* Terkendali oleh nilai formulir: pilihan tiba async, select
            tak terkendali kehilangan nilai tersimpan saat opsi diganti. */}
        <select className={input} {...register("download_profile")} value={downloadProfile ?? ""}>
          {profileOptions("download", downloadProfile)}
        </select>
        {profiles.isPending && <span className="mt-1 block text-xs text-muted">Memuat profil kecepatan…</span>}
        {profiles.isError && <span className="mt-1 block text-xs text-down" role="alert">Daftar profil gagal dimuat, pilihan di atas belum lengkap.</span>}
      </Field>
      <Field label="Profil unggah (opsional)" error={formState.errors.upload_profile?.message}>
        <select className={input} {...register("upload_profile")} value={uploadProfile ?? ""}>
          {profileOptions("upload", uploadProfile)}
        </select>
      </Field>
      {/* Tahap 3D: satu kolom di bawah sm supaya field tidak sempit di bottom
        sheet mobile; desktop (viewport >= 640px) tetap 2 kolom. */}
      <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
        {/* Mode ONU radio seperti Authorize dan modal Mode ONU, bukan
            select: dua pilihan yang sama di semua permukaan. */}
        <Field label="Mode ONU">
          <Radios name="preset-onu-mode" value={onuMode}
                  options={[{ value: "routing", label: "Routing" }, { value: "bridging", label: "Bridging" }]}
                  onChange={(v) => setValue("onu_mode", v, { shouldDirty: true, shouldValidate: true })} />
        </Field>
        {/* Mode WAN hanya berlaku saat Routing, sama seperti formulir
            Authorize: saat Bridging isian ini disembunyikan supaya tidak
            terbaca seolah ikut diterapkan. */}
        {onuMode === "routing" && (
          <Field label="Mode WAN">
            <select className={input} {...register("wan_mode")}>
              <option value="webpage">Melalui halaman web ONU</option>
              <option value="dhcp">DHCP</option>
              <option value="static">IP statis</option>
              <option value="pppoe">PPPoE</option>
            </select>
          </Field>
        )}
        <Field label="Zona (opsional)">
          <select className={input} {...register("zone_id")}>
            <option value="">Tanpa zona</option>
            {edit?.zone_id != null && !zones.some((zn) => zn.id === edit.zone_id) && (
              <option value={edit.zone_id}>Zona tersimpan (id {edit.zone_id})</option>
            )}
            {zones.map((zn) => <option key={zn.id} value={zn.id}>{zn.name}</option>)}
          </select>
        </Field>
        <Field label="Splitter (opsional)">
          <select className={input} {...register("splitter_id")}>
            <option value="">Tanpa splitter</option>
            {splitterOptions.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
        </Field>
      </div>
      <p className="text-xs text-muted">
        Pilihan splitter mengikuti zona yang dipilih.
      </p>
    </Drawer>
  );
}
