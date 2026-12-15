/** Settings -> TR-069 (GenieACS): status ACS, profil, device, kesalahan.
 *  Aksi per ONU (dorong profil, reboot, ubah parameter) ada di panel
 *  TR-069 Detail ONU sebagai job.
 */
import { Broadcast, Cpu, MagnifyingGlass, Plus, Warning } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { Link, useSearchParams } from "react-router";
import * as z from "zod";
import { CheckField, Confirm, Drawer, Field, InlineSettingCard, MetaSegments, MobileCard, MobileCardHead, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, checkboxClass, dashSr, focusFirstVisible, formGrid2, input, orDashSr, rowActions, monoInput, kpiGrid4, monoNowrap, toolbarRowCenter, monoBreak, monoRight, mutedText } from "../../components/crud";
import { MasterListNote, NoticeBanner, PageTitle, PairedTime, StaleBanner, fmtAgo, fmtDateTime, nf, pluralUnit, serviceUrlValid, configMethodLabel, tr069ProfileNameOf as profileNameOf, roleIs } from "../../components/data";
import { PasswordInput } from "../../components/onu/modals/ModalShell";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { SectionHeader } from "../../components/ui/SectionHeader";
import { StatCard } from "../../components/ui/StatCard";
import { ActivePill, TonePill } from "../../components/ui/StatusBadge";
import {
  api, apiList, type Tr069DeviceRow, type Tr069Fault, type Tr069Profile, type Tr069Status,
} from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { liveRowById, snapshotConflict } from "../../lib/formSchemas";
import { shouldAutoFocus } from "../../lib/desktopFocus";

/* Token ACS backend (_acs_token): username/password/URL
   masuk perintah CLI apa adanya, jadi spasi, karakter
   kontrol, dan tanda tanya ditolak saat profil disimpan.
   Cerminan di skema supaya galatnya menempel ke isian,
   bukan galat umum sesudah kirim (putaran 269). */
const acsToken = (max: number, stored?: string) => z.string()
  /* Panjang dihitung per code point seperti len()
     backend, bukan satuan UTF-16 .length: token emoji
     lama ditolak di sini padahal backend menerimanya
     (putaran 281). */
  .refine((v) => v === stored || [...v.trim()].length <= max, `Maximum ${max} characters`)
  // Spasi tepi pun ditolak: backend men-strip token sebelum
  // menyimpan, jadi password " abc " tersimpan "abc" diam-diam
  // berbeda dari yang diketik operator.
  .refine((v) => v === stored || !/[\s\u0000-\u001f\u007f?]/.test(v), "Must not contain spaces, control characters, or question marks");

/* Nilai tersimpan warisan lewat apa adanya di gerbangnya
   (pola allowStoredFor putaran 276): profil impor lama bisa
   membawa URL/nama/deskripsi/mode yang gerbang kini tolak,
   dan PATCH drawer ini hanya mengirim field yang berubah,
   jadi nilai tak berubah itu tidak pernah dinilai ulang
   backend (update_profile parsial). Tanpa pengecualian ini
   satu nilai warisan mengunci seluruh suntingan profil. */
const makeSchema = (edit: Tr069Profile | null) => z.object({
  // Nama dinilai sesudah strip di backend: nama spasi-saja
  // dan nama berkarakter kontrol lama lolos min(1) mentah
  // menjadi galat umum sesudah kirim (putaran 269).
  name: z.string()
    .refine((v) => v.trim().length >= 1, "Required")
    .refine((v) => v === edit?.name || [...v.trim()].length <= 100, "Maximum 100 characters")
    .refine((v) => v === edit?.name || !/[\u0000-\u001f\u007f]/.test(v), "Must not contain control characters"),
  // URL ACS dinilai backend _validate_service_url dengan
  // loopback ditolak (URL ini dikirim ke ONU): awalan
  // http(s) lama meloloskan port 99999, host kosong,
  // kredensial tertanam, dan 127.0.0.1 (putaran 269).
  acs_url: z.string().min(1, "Required")
    .refine((v) => v === edit?.acs_url || [...v.trim()].length <= 255, "Maximum 255 characters")
    .refine((v) => v === edit?.acs_url || (serviceUrlValid(v, false) && !v.includes("?")),
      "Must be an http(s) URL with a valid host and port, without credentials, query, or loopback host"),
  username: acsToken(100, edit?.username ?? undefined),
  password: acsToken(255),
  /* Nilai numerik tersimpan yang sama secara angka lewat
     apa adanya (putaran 283): backend parsial hanya
     menilai field terkirim. */
  periodic_inform_interval: z.string().min(1, "Required")
    .refine((v) => Number(v) === edit?.periodic_inform_interval
      || (/^\d+$/.test(v.trim()) && Number(v) >= 30 && Number(v) <= 86400),
      "Must be 30 to 86,400 seconds"),
  mgmt_vlan: z.string()
    .refine((v) => (v.trim() === "" ? edit?.mgmt_vlan == null : Number(v) === edit?.mgmt_vlan)
      || v === "" || (/^\d+$/.test(v.trim()) && Number(v) >= 1 && Number(v) <= 4094),
      "Must be 1 to 4,094 or empty"),
  mgmt_priority: z.string()
    .refine((v) => (v.trim() !== "" && Number(v) === edit?.mgmt_priority)
      || (/^\d+$/.test(v.trim()) && Number(v) >= 0 && Number(v) <= 7), "Must be 0 to 7"),
  vlan_mode: z.string()
    .refine((v) => v === edit?.vlan_mode || v === "management" || v === "internet",
      "Select Management or Internet"),
  is_default: z.boolean(),
  is_active: z.boolean(),
  // Deskripsi dinilai backend sesudah strip dengan kontrol
  // ditolak kecuali baris baru/tab (putaran 269).
  description: z.string()
    .refine((v) => v === (edit?.description ?? "") || [...v.trim()].length <= 255, "Maximum 255 characters")
    .refine((v) => v === (edit?.description ?? "") || !/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(v), "Must not contain control characters"),
});
type Form = z.input<ReturnType<typeof makeSchema>>;

const nullable = (v: string) => (v.trim() === "" ? null : v.trim());

/* Nama tautan ONU device berkualifikasi serial (putaran 330,
   pola onuLabelOf Graph Data): nama ONU bisa berulang antar
   OLT, dan serial di kolom/kepala kartu bukan bagian nama
   tautannya, jadi tautan senama tidak terbedakan bagi
   pembaca layar. */
const deviceOnuLabel = (d: Tr069DeviceRow) => {
  const serial = d.serial_number ?? d.device_id;
  const name = d.onu_name?.trim() ? d.onu_name.trim() : `ONU ${d.onu_id}`;
  return name === serial ? name : `${name} (${serial})`;
};

/* Label vlan_mode jujur untuk nilai di luar management/internet
   (baris impor/legacy): bentuk lama `=== "management" ?
   Management : Internet` menampilkan nilai tak dikenal sebagai
   Internet di tabel dan kartu, dan select drawer mengaku
   Management (kelas cacat label kind/purpose putaran 259). */
const vlanModeLabel = (mode: string) => {
  const clean = mode.trim();
  if (!clean) return "Unknown";
  const key = clean.toLowerCase();
  return key === "management" ? "Management" : key === "internet" ? "Internet" : clean;
};

/* Nama profil lewat helper bersama tr069ProfileNameOf
   (components/data, putaran 637 dan 639). */

function ProfileDrawer({ edit, live, editGone, defaultAcsUrl, existingNames, namesIncomplete, onClose }: {
  edit: Tr069Profile | null; defaultAcsUrl: string;
  /** Baris profil hidup dari daftar untuk konflik suntingan
      bersamaan terhadap snapshot edit (putaran 285). */
  live?: Tr069Profile | null;
  /** Baris edit hilang dari daftar penuh selagi drawer
      terbuka (putaran 297, pola drawer Settings putaran
      294): live null saja tidak membedakan hilang dari
      belum termuat, jadi induk yang menilai dari query-nya. */
  editGone?: boolean;
  /** Nama profil lain (huruf kecil) untuk cerminan indeks
      unik lower(name) backend (putaran 269). */
  existingNames: string[];
  /** Daftar profil terpotong: nama di luar baris termuat tidak
      bisa dicek duplikatnya, jadi ganti nama ditahan di isian
      nama (putaran 289, pola VPN). */
  namesIncomplete?: boolean; onClose: () => void;
}) {
  const qc = useQueryClient();
  const { register, handleSubmit, formState, watch, setValue, setFocus, setError } = useForm<Form>({
    resolver: zodResolver(makeSchema(edit)),
    mode: "onTouched",
    defaultValues: {
      name: edit?.name ?? "",
      acs_url: edit?.acs_url ?? defaultAcsUrl,
      username: edit?.username ?? "",
      password: "",
      periodic_inform_interval: String(edit?.periodic_inform_interval ?? 300),
      mgmt_vlan: edit?.mgmt_vlan ? String(edit.mgmt_vlan) : "",
      mgmt_priority: String(edit?.mgmt_priority ?? 2),
      vlan_mode: edit?.vlan_mode ?? "management",
      is_default: edit?.is_default ?? false,
      is_active: edit?.is_active ?? true,
      description: edit?.description ?? "",
    },
  });
  /* Mode buat mengadopsi CWMP URL bawaan yang tiba sesudah
     drawer dibuka (putaran 287): defaultValues lama membekukan
     string kosong saat status belum termuat. Ketikan operator
     pada isian itu tidak ditimpa. */
  useEffect(() => {
    if (!edit && defaultAcsUrl && !formState.dirtyFields.acs_url && watch("acs_url") !== defaultAcsUrl) {
      setValue("acs_url", defaultAcsUrl, { shouldDirty: false });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [edit, defaultAcsUrl]);
  // Mengosongkan password tersimpan adalah jalan keluar pasangan
  // kredensial (backend: password null eksplisit); tanpa sakelar ini
  // operator hanya bisa mengganti password, tidak pernah melepasnya.
  const [clearPassword, setClearPassword] = useState(false);
  const [pairError, setPairError] = useState<string | undefined>(undefined);
  /* Satu pembangun payload efektif untuk dirty dan kirim
     (putaran 283): angka dibandingkan numerik dan teks
     ter-trim, jadi 0300 melawan 300 bukan perubahan. */
  const buildFull = (f: Form) => ({
    name: f.name.trim(),
    acs_url: f.acs_url.trim(),
    username: nullable(f.username),
    periodic_inform_interval: Number(f.periodic_inform_interval),
    mgmt_vlan: f.mgmt_vlan.trim() === "" ? null : Number(f.mgmt_vlan),
    mgmt_priority: Number(f.mgmt_priority),
    vlan_mode: f.vlan_mode,
    is_default: f.is_default,
    is_active: f.is_active,
    description: nullable(f.description),
  });
  const buildPayload = (f: Form) => {
    if (!edit) return {};
    const full = buildFull(f);
    const payload: Record<string, unknown> = {};
    if (full.name !== edit.name) payload.name = full.name;
    if (full.acs_url !== edit.acs_url) payload.acs_url = full.acs_url;
    if (full.username !== edit.username) payload.username = full.username;
    if (clearPassword) payload.password = null;
    else if (f.password) payload.password = f.password;
    if (full.periodic_inform_interval !== edit.periodic_inform_interval) payload.periodic_inform_interval = full.periodic_inform_interval;
    if (full.mgmt_vlan !== edit.mgmt_vlan) payload.mgmt_vlan = full.mgmt_vlan;
    if (full.mgmt_priority !== edit.mgmt_priority) payload.mgmt_priority = full.mgmt_priority;
    if (full.vlan_mode !== edit.vlan_mode) payload.vlan_mode = full.vlan_mode;
    if (full.is_default !== edit.is_default) payload.is_default = full.is_default;
    if (full.is_active !== edit.is_active) payload.is_active = full.is_active;
    if (full.description !== edit.description) payload.description = full.description;
    return payload;
  };
  const save = useMutation({
    mutationFn: (f: Form) => {
      const v = makeSchema(edit).parse(f);
      if (!edit) {
        return api<Tr069Profile>("/api/settings/tr069/profiles", {
          method: "POST",
          json: { ...buildFull(v), ...(v.password ? { password: v.password } : {}) },
        });
      }
      return api<Tr069Profile>(`/api/settings/tr069/profiles/${edit.id}`, { method: "PATCH", json: buildPayload(v) });
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["tr069-profiles"] });
      qc.invalidateQueries({ queryKey: ["tr069-status"] });
      onClose();
    },
  });
  // Galat pasangan kredensial dan galat simpan server tidak boleh
  // menetap selagi isian dikoreksi: galat lama di kaki drawer
  // terbaca sebagai penilaian atas nilai yang baru diketik
  // (putaran 125). Langganan watch membersihkannya pada perubahan
  // isian mana pun; pasangan hanya dibersihkan oleh kedua sisinya.
  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    const sub = watch((_v, { name }) => {
      if (name === "username" || name === "password") setPairError(undefined);
      if (saveRef.current.isError) saveRef.current.reset();
    });
    return () => sub.unsubscribe();
  }, [watch]);

  /* Konflik suntingan bersamaan (putaran 285): field dalam
     payload efektif yang juga berubah di server sejak
     drawer dibuka dinyatakan, bukan ditimpa diam-diam.
     Password write-only tidak dibandingkan. */
  const profStr = (p: Tr069Profile) => ({
    name: p.name, acs_url: p.acs_url, username: p.username ?? "",
    periodic_inform_interval: String(p.periodic_inform_interval),
    mgmt_vlan: p.mgmt_vlan === null ? "" : String(p.mgmt_vlan),
    mgmt_priority: String(p.mgmt_priority), vlan_mode: p.vlan_mode,
    is_default: String(p.is_default), is_active: String(p.is_active),
    description: p.description ?? "",
  });
  const values = watch();
  const payload = edit ? buildPayload(values) : {};
  const payloadKeys = edit ? Object.keys(payload) : [];
  const conflict = edit !== null && snapshotConflict(profStr(edit),
    (() => { const f = buildFull(values); return {
      name: f.name, acs_url: f.acs_url, username: f.username ?? "",
      periodic_inform_interval: String(f.periodic_inform_interval),
      mgmt_vlan: f.mgmt_vlan === null ? "" : String(f.mgmt_vlan),
      mgmt_priority: String(f.mgmt_priority), vlan_mode: f.vlan_mode,
      is_default: String(f.is_default), is_active: String(f.is_active),
      description: f.description ?? "",
    }; })(),
    live ? profStr(live) : null,
    (k) => payloadKeys.includes(k));
  /* Duplikat nama dinilai langsung (putaran 299, pola
     duplicateBlock drawer Settings putaran 298):
     penilaian lama hanya berjalan saat Simpan ditekan,
     jadi profil senama yang dibuat operator lain selagi
     drawer terbuka baru dinyatakan sesudah kirim. Daftar
     terpotong menahan ganti nama dengan sebab belum
     terverifikasi, sama seperti pemeriksaan saat kirim
     di bawah yang tetap menjadi penegak terakhir. */
  const nameChanged = values.name.trim().toLowerCase() !== (edit?.name ?? "").trim().toLowerCase();
  const dupBlock = nameChanged && values.name.trim() !== "" && existingNames.includes(values.name.trim().toLowerCase())
    ? "A TR-069 profile with this name already exists"
    : undefined;
  const incompleteBlock = nameChanged && namesIncomplete
    ? "The profile list is incomplete, so this name cannot be checked for duplicates yet. Keep the current name or try again when the full list loads."
    : undefined;
  const drawerBlock = dupBlock ?? incompleteBlock;
  /* Sebab kaki hanya yang belum tampil (putaran 590, pola
     speed profile putaran 589): duplikat dan daftar
     terpotong tampil sebagai galat isian Profile name dan
     baris hilang sebagai banner, jadi kaki tinggal keadaan
     belum berubah. Penahan Save tetap drawerBlock penuh. */
  const footerBlock = edit && payloadKeys.length === 0 ? "No changes to save yet." : undefined;

  return (
    <Drawer
      title={edit ? `Edit ${profileNameOf(edit)}` : "Add TR-069 profile"}
      onClose={onClose}
      dirty={edit ? payloadKeys.length > 0 : formState.isDirty || clearPassword}
      disabled={editGone || drawerBlock !== undefined || (edit ? payloadKeys.length === 0 : false)}
      disabledReason={footerBlock}
      onSubmit={handleSubmit((f) => {
        if (editGone) return;
        // Nama duplikat (huruf kecil, sesudah strip) ditabrak
        // indeks unik backend menjadi 409 sesudah kirim;
        // tahan di isian namanya dari daftar yang sudah
        // termuat (putaran 269, pola duplikat putaran 268).
        if (namesIncomplete && f.name.trim().toLowerCase() !== (edit?.name ?? "").trim().toLowerCase()) {
          setError("name", { message: "The profile list is incomplete, so this name cannot be checked for duplicates yet. Keep the current name or try again when the full list loads." });
          setFocus("name");
          return;
        }
        if (existingNames.includes(f.name.trim().toLowerCase())) {
          setError("name", { message: "A TR-069 profile with this name already exists" });
          setFocus("name");
          return;
        }
        /* Profil warisan default+nonaktif: backend hanya
           menolak keadaan itu bila simpan ini yang
           menciptakannya; baris yang sudah terlanjur
           default+nonaktif tetap bisa disunting field lain
           (was_default_inactive di update_profile). Tahan di
           isian Active-nya hanya untuk keadaan yang baru
           dibuat simpan ini (putaran 277; bentuk 273 menahan
           semua simpan pada baris warisan itu). */
        const legacyDefaultInactive = !!edit && edit.is_default && !edit.is_active;
        if (f.is_default && !f.is_active && !legacyDefaultInactive) {
          setError("is_active", { message: "The default profile must be active. Enable Active, or make it not the default." });
          setFocus("is_active");
          return;
        }
        // Pasangan kredensial dinilai dari keadaan akhir, sama seperti
        // backend: username tanpa password (atau sebaliknya) tidak
        // pernah menghasilkan klausa validate di device. Profil
        // pincang warisan (impor lama) yang kredensialnya tidak
        // disentuh simpan ini tetap boleh disunting field lain,
        // persis pengecualian backend (putaran 277).
        const hasUser = f.username.trim() !== "";
        const hasPass = clearPassword ? false : f.password ? true : !!edit?.has_password;
        const credentialsTouched = !edit || nullable(f.username) !== edit.username
          || f.password !== "" || clearPassword;
        const pairChanged = hasUser !== !!edit?.username || hasPass !== !!edit?.has_password;
        if (hasUser !== hasPass && (credentialsTouched || pairChanged)) {
          setPairError("The ACS username and password must be paired: fill in both or clear both.");
          // Fokus ke sisi pasangan yang kosong, bukan tertinggal
          // di tombol Simpan.
          if (!hasUser) setFocus("username");
          else document.getElementById("tr069-acs-password")?.focus();
          return;
        }
        setPairError(undefined);
        save.mutate(f);
      })}
      busy={save.isPending}
      error={pairError ?? save.error?.message}
    >
      {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This profile no longer appears in the list. It may have been deleted while you were editing, so it cannot be saved from here. Close this drawer and refresh the list.</NoticeBanner>}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This profile changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
      <Field label="Profile name" required error={formState.errors.name?.message ?? drawerBlock}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: ACS-Primary" {...register("name")} />
      </Field>
      <Field label="ACS URL (CWMP)" required error={formState.errors.acs_url?.message}>
        <input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="url" placeholder="Example: http://acs.example:7547" {...register("acs_url")} />
      </Field>
      <Field label="ACS username" error={formState.errors.username?.message}>
        <input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" {...register("username")} />
      </Field>
      {/* PasswordInput bersama (tombol mata) seperti drawer settings
          lain; shouldDirty wajib supaya Simpan dan guard buang
          perubahan menyala saat password baru diketik. */}
      <Field label={edit?.has_password ? "ACS password (leave empty to keep current)" : "ACS password"} error={formState.errors.password?.message}
             hint={clearPassword ? "The saved password will be cleared when the profile is saved." : undefined}>
        <PasswordInput id="tr069-acs-password" label="ACS password" value={watch("password") ?? ""} disabled={clearPassword}
                       onChange={(v) => setValue("password", v, { shouldValidate: true, shouldDirty: true })} />
      </Field>
      {edit?.has_password && (
        <CheckField label="Clear saved password">
          <input type="checkbox" className={checkboxClass} checked={clearPassword}
                 onChange={(e) => { setClearPassword(e.target.checked); setPairError(undefined); }} />
        </CheckField>
      )}
      <Field label="Periodic inform interval (seconds)" required error={formState.errors.periodic_inform_interval?.message}>
        <input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="numeric" placeholder="Example: 300" {...register("periodic_inform_interval")} />
      </Field>
      {/* Mode tersimpan di luar daftar (baris impor/legacy)
          disebut sejak drawer dibuka (putaran 271): PATCH
          hanya mengirim field berubah, jadi mode warisan itu
          tetap apa adanya sampai operator memilih Management
          atau Internet; disebut sebagai petunjuk, bukan galat
          pengunci suntingan field lain (putaran 277). */}
      <Field label="VLAN mode" error={formState.errors.vlan_mode?.message}
             hint={!["management", "internet"].includes(watch("vlan_mode"))
               ? "The saved VLAN mode is not recognized. It stays unchanged until you select Management or Internet." : undefined}>
        <select className={input} {...register("vlan_mode")}>
          {!(["management", "internet"] as readonly string[]).includes(watch("vlan_mode")) && (
            <option value={watch("vlan_mode")} disabled>{vlanModeLabel(watch("vlan_mode"))} (saved)</option>
          )}
          <option value="management">Management (iphost 2)</option>
          <option value="internet">Internet (iphost 1)</option>
        </select>
      </Field>
      {/* VLAN dan prioritas manajemen hanya dipakai mode Manajemen:
          pada mode Internet keduanya tidak ikut dikirim ke
          device, jadi petunjuknya menyebut itu supaya isian
          yang terisi tidak terbaca berpengaruh (putaran 131).
          Isiannya tetap aktif supaya nilai tersimpan tidak hilang
          bila mode dikembalikan ke Manajemen. */}
      {/* Pasangan isian pendek dua kolom seperti drawer OLT
          (putaran 253): sebelas Field satu kolom membuat
          drawer ini paling panjang digulir. */}
      <div className={formGrid2}>
      <Field label="Management VLAN" error={formState.errors.mgmt_vlan?.message}
             hint={watch("vlan_mode") === "internet" ? "Not used in Internet mode." : "May be left empty."}>
        <input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="numeric" placeholder="Example: 99" {...register("mgmt_vlan")} />
      </Field>
      <Field label="VLAN priority" required error={formState.errors.mgmt_priority?.message}
             hint={watch("vlan_mode") === "internet" ? "Not used in Internet mode." : undefined}>
        <input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="numeric" placeholder="Example: 0" {...register("mgmt_priority")} />
      </Field>
      </div>
      {/* Boolean sebagai kotak centang, sama seperti drawer
          ONU Types, Speed Profile, dan Clear saved password
          di drawer ini sendiri; dua select Yes/No (urutan
          opsinya pun berlawanan) terasa beda keluarga dan
          memakan tinggi label plus isian (putaran 407). */}
      <div className={formGrid2}>
      <CheckField label="Default profile" error={formState.errors.is_default?.message}>
        {/* setValue paksa Active wajib shouldDirty: tanpa
            itu perubahan Active yang terlihat tidak
            terdaftar dirty, Simpan mati dan guard buang
            perubahan tidak menyala (putaran 281). */}
        <input type="checkbox" className={checkboxClass} {...register("is_default", { onChange: (e) => { if (e.target.checked) setValue("is_active", true, { shouldDirty: true, shouldValidate: true }); } })} />
      </CheckField>
      <CheckField label="Active" error={formState.errors.is_active?.message
               ?? (watch("is_default") && !watch("is_active")
                 && !(edit?.is_default && !edit?.is_active)
                 ? "The default profile must be active. Enable Active, or make it not the default." : undefined)}
             hint={edit?.is_default && !edit?.is_active
               ? "Saved as default but inactive. Activate it here, or save other edits as they are."
               : watch("is_default") ? "The default profile must be active." : undefined}>
        {/* Kotak hanya mati pada pasangan sah default+aktif:
            keadaan warisan default+nonaktif harus bisa
            diperbaiki dari isian ini (putaran 273). */}
        <input type="checkbox" className={checkboxClass} disabled={watch("is_default") && watch("is_active")} {...register("is_active")} />
      </CheckField>
      </div>
      <Field label="Description" error={formState.errors.description?.message}>
        <input className={input} autoComplete="off" {...register("description")} />
      </Field>
    </Drawer>
  );
}

export function Tr069() {
  const { me } = useAuth();
  // Pengaturan dan profil adalah baris global: tulis hanya Superadmin
  // (backend menolak Admin 403, putaran 25). Aksi per ONU di Detail
  // ONU tetap untuk manager.
  const canWrite = roleIs(me.role, "superadmin");
  const qc = useQueryClient();
  const [drawer, setDrawer] = useState<{ edit: Tr069Profile | null } | null>(null);
  const [del, setDel] = useState<Tr069Profile | null>(null);
  const [cwmpUrl, setCwmpUrl] = useState<string | null>(null);
  const [savedCwmpUrl, setSavedCwmpUrl] = useState<string | null>(null);
  /* Nilai server saat suntingan dimulai: perubahan CWMP
     URL oleh operator lain selagi isian disunting lama
     tertimpa diam-diam oleh Simpan (putaran 293, pola
     banner konflik drawer). */
  const [cwmpBase, setCwmpBase] = useState<string | null>(null);

  const status = useQuery({
    queryKey: ["tr069-status"],
    queryFn: () => api<Tr069Status>("/api/settings/tr069/status"),
    refetchInterval: 60_000,
  });
  /* Try Again status ACS yang berhasil melepas banner galat
     atau banner basi dari DOM bersama tombol yang terfokus,
     jadi fokus jatuh ke body tepat saat kartu ACS pulih
     (pola status setup putaran 509). Pindah ke isian aktif
     pertama halaman, isian CWMP URL bagi Superadmin,
     ditunda satu frame; peran baca-saja yang isiannya mati
     mendarat di isian aktif berikutnya, dan tanpa isian
     aktif sama sekali tombol atau tautan pertama jadi
     tujuan (pola sesi putaran 508). Try Again yang gagal
     lagi tetap dipulihkan Button ke tombolnya sendiri
     (putaran 510). */
  const retryStatus = async () => {
    const r = await status.refetch();
    if (!r.isError) requestAnimationFrame(() => {
      focusFirstVisible("main input:not([disabled])");
      if (document.activeElement === document.body) focusFirstVisible("main button, main a[href]");
    });
  };
  const profiles = useQuery({
    queryKey: ["tr069-profiles"],
    queryFn: () => apiList<Tr069Profile>("/api/settings/tr069/profiles"),
    /* Banner konflik drawer menilai baris hidup (putaran
       287): tanpa penyegaran selagi drawer terbuka, prop
       live membeku dan konflik praktis tidak pernah menyala.
       Dialog hapus menilai baris hidup yang sama
       (putaran 291). */
    refetchInterval: drawer || del ? 15_000 : false,
  });
  /* Add profile menilai nama duplikat dari daftar termuat:
     selama daftar belum tiba atau gagal tanpa data, Add
     terhalang berpenjelasan, bukan membuka drawer yang
     gerbangnya menilai daftar kosong (pola guardListReason
     tab OLT, putaran 285). */
  const [addProfileNote, setAddProfileNote] = useState(false);
  const addProfileReason = profiles.isPending
    ? "The TR-069 profile list is still loading. Wait until it arrives, then add."
    : profiles.isError && !profiles.data
      ? "The TR-069 profile list failed to load, so duplicate profile names cannot be checked yet. Try again first."
      : profiles.data?.truncated
        ? `The TR-069 profile list is incomplete (first ${nf.format(profiles.data.items.length)} of ${nf.format(profiles.data.total ?? 0)} loaded), so duplicate profile names cannot be checked yet.`
        : null;
  const devices = useQuery({
    queryKey: ["tr069-devices"],
    queryFn: () => apiList<Tr069DeviceRow>("/api/settings/tr069/devices"),
    refetchInterval: 60_000,
  });
  const faults = useQuery({
    queryKey: ["tr069-faults"],
    queryFn: () => api<Tr069Fault[]>("/api/settings/tr069/faults?limit=50"),
    refetchInterval: 60_000,
  });

  /* Device dan kesalahan terpaginasi di sisi klien (pola Daftar ONU
     dan Graph Data): endpoint mengembalikan daftar penuh (88 device
     dan 49 kesalahan pada tangkapan putaran 65) dan merender semuanya
     membuat halaman setinggi 7.500px desktop sehingga tabel kesalahan
     terkubur di bawah daftar device. Halaman dijepit ke rentang sah
     supaya penyegaran berkala yang menyusutkan daftar tidak menyisakan
     halaman kosong. */
  const DEVICES_PER_PAGE = 25;
  const FAULTS_PER_PAGE = 10;
  /* Pencarian dan halaman device hidup di alamat
     (whitelist {q, page}, pola daftar OLT putaran 282):
     baris device menaut ke Detail ONU, jadi kembali dari
     sana dan refresh lama membuang pencarian dan halaman
     (putaran 283). q disanitasi seperti q Settings lain:
     kontrol dibuang, jepit 200 code point. */
  const [params, setParams] = useSearchParams();
  const rawQ = params.get("q") ?? "";
  const qParam = [...rawQ].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 200).join("");
  const rawPage = Number(params.get("page"));
  const devPage = Number.isFinite(rawPage) && rawPage >= 1 ? Math.min(10000, Math.floor(rawPage)) : 1;
  const rawFpage = Number(params.get("fpage"));
  const faultPage = Number.isFinite(rawFpage) && rawFpage >= 1 ? Math.min(10000, Math.floor(rawFpage)) : 1;
  /* Sub-halaman kartu mobile device ikut alamat {cpage}
     (putaran 285); pencarian/halaman berubah meresetnya. */
  const rawCpage = Number(params.get("cpage"));
  const devCardPage = Number.isFinite(rawCpage) && rawCpage >= 1 ? Math.min(10000, Math.floor(rawCpage)) : 1;
  const setDevPage = (v: number) => {
    const p = new URLSearchParams();
    if (qParam !== "") p.set("q", qParam);
    if (v > 1) p.set("page", String(v));
    if (faultPage > 1) p.set("fpage", String(faultPage));
    setParams(p, { replace: true });
  };
  const setQ = (v: string) => {
    const p = new URLSearchParams();
    if (v !== "") p.set("q", v);
    if (faultPage > 1) p.set("fpage", String(faultPage));
    setParams(p, { replace: true });
  };
  const setFaultPage = (v: number) => {
    const p = new URLSearchParams();
    if (qParam !== "") p.set("q", qParam);
    if (devPage > 1) p.set("page", String(devPage));
    if (v > 1) p.set("fpage", String(v));
    if (devCardPage > 1) p.set("cpage", String(devCardPage));
    setParams(p, { replace: true });
  };
  const setDevCardPage = (v: number) => {
    const p = new URLSearchParams();
    if (qParam !== "") p.set("q", qParam);
    if (devPage > 1) p.set("page", String(devPage));
    if (faultPage > 1) p.set("fpage", String(faultPage));
    if (v > 1) p.set("cpage", String(v));
    setParams(p, { replace: true });
  };
  /* Alamat dibangun ulang dari whitelist {q, page} saja:
     kunci asing dan duplikat ikut dibuang supaya alamat
     tidak mengaku saringan yang tidak diterapkan halaman
     (putaran 276, pola Graph Data putaran 275). */
  useEffect(() => {
    const clean = new URLSearchParams();
    if (qParam !== "") clean.set("q", qParam);
    if (params.get("page") !== null) clean.set("page", String(devPage));
    if (params.get("fpage") !== null) clean.set("fpage", String(faultPage));
    if (params.get("cpage") !== null) clean.set("cpage", String(devCardPage));
    if (clean.toString() !== params.toString()) setParams(clean, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  /* Pencarian device di sisi klien atas daftar penuh yang sudah
     dimuat (pola pencarian Daftar ONU): 88 device terpaginasi 25
     tanpa pencarian memaksa operator membalik halaman untuk satu
     serial number. Saring serial number, id device, model, pabrikan, dan
     nama ONU; kata kunci berubah kembali ke halaman 1. Isian
     menyaring seketika; alamat menyusul lewat debounce 300 ms
     seperti pencarian Settings lain (putaran 283). */
  const [devQuery, setDevQuery] = useState(qParam);
  useEffect(() => { setDevQuery(qParam); }, [qParam]);
  useEffect(() => {
    if (devQuery === qParam) return;
    const t = setTimeout(() => setQ(devQuery), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [devQuery]);
  const devSearchRef = useRef<HTMLInputElement>(null);
  const devTerm = devQuery.trim().toLowerCase();
  const devicesFiltered = (devices.data?.items ?? []).filter((d) => devTerm === ""
    || [d.serial_number, d.device_id, d.model, d.manufacturer, d.onu_name]
      .some((v) => (v ?? "").toLowerCase().includes(devTerm)));
  const devTotal = devicesFiltered.length;
  /* Satu handler Hapus pencarian untuk toolbar dan keadaan kosong
     (putaran 123): fokus kembali ke isian karena tombolnya melepas
     dirinya sendiri. */
  const clearDevSearch = () => { setDevQuery(""); setQ(""); devSearchRef.current?.focus(); };
  const devPages = Math.max(1, Math.ceil(devTotal / DEVICES_PER_PAGE));
  const devPageNow = Math.min(devPage, devPages);
  /* State halaman ikut dijepit (pola TableCard putaran
     282): render saja yang dijepit lama membuat halaman
     lama hidup lagi saat baris menyusut lalu membesar
     (putaran 283). */
  useEffect(() => { if (devPage > devPages) setDevPage(devPages); }, [devPage, devPages]);
  const devicesPaged = {
    ...devices,
    data: devices.data ? devicesFiltered.slice((devPageNow - 1) * DEVICES_PER_PAGE, devPageNow * DEVICES_PER_PAGE) : devices.data,
  };
  const faultTotal = faults.data?.length ?? 0;
  const faultPages = Math.max(1, Math.ceil(faultTotal / FAULTS_PER_PAGE));
  const faultPageNow = Math.min(faultPage, faultPages);
  useEffect(() => { if (faultPage > faultPages) setFaultPage(faultPages); }, [faultPage, faultPages]);
  const faultsPaged = {
    ...faults,
    data: faults.data ? faults.data.slice((faultPageNow - 1) * FAULTS_PER_PAGE, faultPageNow * FAULTS_PER_PAGE) : faults.data,
  };

  const delMut = useMutation({
    mutationFn: (id: number) => api(`/api/settings/tr069/profiles/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["tr069-profiles"] });
      setDel(null);
      // Baris terhapus membawa tombol Hapusnya: fokus ke Tambah
      // profil yang selalu ada.
      requestAnimationFrame(() => document.querySelector<HTMLElement>("[data-add-profile]")?.focus());
    },
  });
  const saveSettings = useMutation({
    mutationFn: (url: string) => api<{ cwmp_url: string }>("/api/settings/tr069/settings", {
      method: "PUT", json: { cwmp_url: url },
    }),
    onSuccess: (data, url) => {
      // Respons PUT adalah nilai tersimpan: gabungkan ke cache
      // status sebelum isian kembali mengikuti status, supaya
      // isian tidak mengedipkan URL lama selagi refetch berjalan
      // (pola saveHost VPN, putaran 125).
      qc.setQueryData<Tr069Status>(["tr069-status"], (old) =>
        old ? { ...old, cwmp_url: data.cwmp_url } : old);
      qc.invalidateQueries({ queryKey: ["tr069-status"] });
      /* Isian hanya kembali mengikuti status bila isinya masih
         nilai yang baru disimpan: ketikan yang dibuat selagi PUT
         berjalan lama terhapus diam-diam oleh setCwmpUrl(null)
         (putaran 285). */
      setSavedCwmpUrl(data.cwmp_url);
      setCwmpBase(data.cwmp_url);
      setCwmpUrl((cur) => (cur !== null && cur.trim() === url ? null : cur));
    },
  });

  const s = status.data;
  const cwmpConflict = cwmpUrl !== null && cwmpBase !== null && !!s
    && s.cwmp_url !== cwmpBase && s.cwmp_url !== cwmpUrl.trim();
  /* Nada NBI mengikuti sumber nilai kartunya (nbi_ok = hasil probe
     NBI server), bukan status proses services.nbi: keduanya bisa
     berbeda dan titik hijau di samping "Mati" berbohong. */
  /* Status layanan di luar kosakata running/down (atau
     entri layanan absen) bukan "Off": nada idle dan nilai
     Unknown/strip di kartunya, selaras pill Unknown
     (putaran 317). */
  const svcTone = (key: string): "up" | "down" | "idle" =>
    !s ? "idle"
      : key === "nbi" ? (s.nbi_ok ? "up" : "down")
      : s.services[key]?.status === "running" ? "up"
      : s.services[key]?.status === "down" ? "down" : "idle";
  /* Kolom dan segmen VLAN manajemen hanya ada bila ada profil
     yang mengisinya, satu penjaga untuk tabel dan kartu mobile
     supaya keduanya tidak menyimpang (putaran 613). */
  const hasMgmtVlan = (profiles.data?.items ?? []).some((p) => p.mgmt_vlan !== null);
  const cwmpStatus = s?.services.cwmp?.status;
  const cwmpValue = !s ? "—"
    : cwmpStatus === "running" ? "Active"
    : cwmpStatus === "down" ? "Off"
    : cwmpStatus ? "Unknown" : "—";

  return (
    <div>
      <PageTitle title="TR-069" icon={<Broadcast size={16} aria-hidden />}
                 meta="GenieACS: profiles, registered devices, and faults.">
        {/* Daftar kosong: tombol Tambah di keadaan kosong tabel
            adalah satu-satunya tombol utama; tombol judul yang
            sama tampil bersamaan membuat dua aksi utama untuk
            pekerjaan yang sama (pola SpeedProfile, putaran 125). */}
        {/* Drawer Add/Edit dan konfirmasi Delete profil dibuka
            manual dari keadaan halaman ini, bukan Dialog.Trigger
            Radix, jadi pemicunya menyatakan haspopup dan
            expanded dialognya sendiri seperti pemicu VPN
            (putaran 372, pola putaran 370). Add yang terhalang
            hanya memunculkan nota sebab, bukan dialog, jadi ia
            tidak mengklaim haspopup. */}
        {canWrite && !(profiles.isSuccess && (profiles.data?.items.length ?? 0) === 0) && (
          <Button variant="primary" data-add-profile blocked={addProfileReason !== null}
                  aria-label={addProfileReason ? `Add profile: ${addProfileReason}` : undefined}
                  aria-haspopup={addProfileReason ? undefined : "dialog"}
                  aria-expanded={addProfileReason ? undefined : drawer !== null && drawer.edit === null}
                  onClick={() => (addProfileReason ? setAddProfileNote(true) : setDrawer({ edit: null }))}>
            <Plus size={14} /> Add profile
          </Button>
        )}
      </PageTitle>
      {addProfileNote && addProfileReason && (
        <NoticeBanner tone="neutral" role="status" className="mb-6">{addProfileReason}</NoticeBanner>
      )}

      {/* gap-y lebih lega di mobile: StatCard pipih tanpa bantalan
          (putaran 57), jadi jarak antar baris KPI datang dari grid. */}
      <div className={kpiGrid4}>
        {/* Nilai kata tanpa mono (mono hanya angka/identifier) dan
            konteks pendek di dasar kartu: tanpa konteks, dua kartu
            status menyisakan ruang kosong menggantung di bawah
            nilainya sementara kartu angka sebelahnya berkonteks
            (tangkapan putaran 54). */}
        <StatCard label="CWMP · 7547" value={cwmpValue} emptyReason="service status not read yet" tone={svcTone("cwmp")} mono={false} loading={status.isPending} context="ONU informs to the ACS" />
        <StatCard label="NBI · 7559" value={s ? (s.nbi_ok ? "Active" : "Off") : "—"} emptyReason="service status not read yet" tone={svcTone("nbi")} mono={false} loading={status.isPending} context="GenieACS server API" />
        {/* Kesalahan ACS adalah hitungan seluruh device ACS, jadi
            konteksnya di kartu Device ACS, bukan di kartu ONU
            TR-069: di sana ia terbaca sebagai kesalahan 10 ONU itu
            (tangkapan putaran 91). */}
        <StatCard label="ACS Devices" value={s?.nbi_ok ? nf.format(s.device_count) : "—"} emptyReason={s && !s.nbi_ok ? "NBI is off, so ACS counts cannot be read" : "count not read yet"} loading={status.isPending}
                  context={s?.nbi_ok ? (
                    /* Bertumpuk di bawah sm: sebaris berpemisah membuka
                       baris kedua mobile dengan pemisah yatim
                       (tangkapan putaran 95). Tinggi dua baris
                       bertumpuk dicadangkan juga selama memuat
                       supaya baris KPI tidak melompat saat konteks
                       tiba (putaran 119). */
                    <span className="block max-sm:min-h-[2.125rem]">
                      <MetaSegments stackBelowSm segments={[
                        <span key="a"><span className="font-mono-num">{nf.format(s.online_24h)}</span> active in the last 24 hours</span>,
                        <span key="f"><span className="font-mono-num">{nf.format(s.faults_count)}</span> {pluralUnit("fault", s.faults_count)} recorded</span>,
                      ]} />
                    </span>
                  ) : status.isPending ? (
                    <span aria-hidden className="block max-sm:min-h-[2.125rem]">
                      <span className="block h-4 w-28 rounded-sm bg-sunken" />
                    </span>
                  ) : "devices registered in the ACS"} />
        <StatCard label="TR-069 ONUs" value={s ? nf.format(s.tr069_onu_count) : "—"} emptyReason="count not read yet" loading={status.isPending}
                  context={s ? "Nexfiber ONUs using the TR-069 method" : status.isPending ? <span aria-hidden className="block h-4 w-24 rounded-sm bg-sunken" /> : "Nexfiber ONUs using the TR-069 method"} />
      </div>

      {/* Status ACS gagal dimuat tidak boleh terbaca sebagai ACS kosong:
          isian mati sampai status terbaca dan galatnya dinyatakan.
          Penyegaran gagal dengan data lama tampil sebagai banner basi,
          bukan diam-diam memakai angka lama. */}
      <InlineSettingCard
        title="ACS Settings"
        label="CWMP URL for ONUs"
        value={cwmpUrl ?? s?.cwmp_url ?? ""}
        onChange={(v) => { if (cwmpUrl === null) setCwmpBase(s?.cwmp_url ?? ""); setCwmpUrl(v); if (saveSettings.isError) saveSettings.reset(); }}
        saved={saveSettings.isSuccess && cwmpUrl === null && savedCwmpUrl !== null && s?.cwmp_url === savedCwmpUrl}
        placeholder="Example: http://acs.example:7547"
        disabled={!canWrite || !s}
        canWrite={canWrite}
        /* Perbandingan berubah dan validitas menilai nilai
           terkirim (ter-trim), bukan mentah: spasi tepi
           lama menyalakan Simpan untuk PUT yang identik
           (putaran 281). */
        saveDisabled={!s || cwmpUrl === null || cwmpUrl.trim() === "" || cwmpUrl.trim() === s?.cwmp_url
          || !serviceUrlValid((cwmpUrl ?? "").trim()) || [...(cwmpUrl ?? "").trim()].length > 255}
        saveReason={!s ? "ACS status has not been read yet, so settings cannot be saved yet."
          : cwmpUrl !== null && cwmpUrl.trim() === "" ? "The CWMP URL must not be empty."
          : cwmpUrl !== null && cwmpUrl.trim() !== s?.cwmp_url && !serviceUrlValid(cwmpUrl.trim()) ? "The CWMP URL must be an http(s) URL with a valid host and port, without credentials or query."
          : cwmpUrl !== null && [...cwmpUrl.trim()].length > 255 ? "The CWMP URL must be at most 255 characters."
          : "No changes to save yet."}
        busy={saveSettings.isPending}
        onSave={() => cwmpUrl && saveSettings.mutate(cwmpUrl.trim())}
        error={saveSettings.error?.message ?? null}
        banner={status.isError && !s ? (
          /* Banner galat satu keluarga dengan banner nota lain
             (kotak tinted semibold sm:px-5) dan berjarak mb-4
             seperti cabang StaleBanner di slot yang sama: teks
             merah polos mb-3 lama terbaca catatan kaki padahal
             isian di bawahnya mati karena status belum terbaca,
             dan dua cabang slot yang sama berjarak beda
             (putaran 111). */
          /* gap-y-2 setoken StaleBanner di cabang slot yang sama:
             gap-y-1 lama menempelkan tombol Coba lagi ke teks
             saat banner membungkus di ponsel (putaran 179). */
          <NoticeBanner tone="down" flex className="mb-4">
            Failed to load ACS status: {status.error.message}
            {/* Tombol di banner berwarna secondary seperti StaleBanner
                di cabang slot yang sama: quiet cobalt tenggelam di
                latar banner dan dua cabang slot ini beda bobot
                tombolnya (putaran 113, aturan putaran 112). */}
            <Button size="sm" variant="secondary" className="ml-auto" aria-label="Try Again to load ACS status" onClick={() => void retryStatus()} busy={status.isFetching}>Try Again</Button>
          </NoticeBanner>
        ) : status.isError && s ? (
          <StaleBanner onRetry={retryStatus} busy={status.isFetching} />
        ) : cwmpConflict ? (
          <NoticeBanner tone="warn" role="status" className="mb-4">
            The CWMP URL changed on the server while you were editing (now <span className="font-mono-num">{s?.cwmp_url}</span>). Saving overwrites it; review before saving.
          </NoticeBanner>
        ) : undefined}
        note={(
          <p className={`mt-2 ${mutedText}`}>
            The NBI is accessed by the server only ({s ? <span className="font-mono-num">{s.nbi_url}</span> : dashSr("URL not read yet")}); the NBI URL is never sent to the browser.
            {!canWrite && " Global TR-069 settings and profiles can only be changed by a Superadmin."}
          </p>
        )}
      />

      <SectionHeader title="TR-069 Profiles" className="mb-4" />
      <MasterListNote list={profiles.data} noun="TR-069 profiles" hint={null} />
      <TableCard
        caption="TR-069 profile list"
        query={{ ...profiles, data: profiles.data?.items }}
        /* Tombol aksi sm 40px hanya untuk peran tulis membuat
           pitch baris 67px (40 + bantalan td 26 + garis 1px,
           bar 63px); peran baca-saja berpitch 49px dari pill
           Status 22px (bar 45px): bar tall lama meleset untuk
           kedua peran (putaran 151, garis sel putaran 156). */
        skeletonRowClass={canWrite ? "h-[63px]" : "h-[45px]"}
        /* Kartu mobile peran tulis membawa dua tombol sm
           (176px: bantalan 42 + judul 22 + URL 28 + meta 24 +
           aksi 60 sesudah blok aksi mt-4 putaran 170); tanpa
           aksi kartunya 116px, jadi tinggi
           skeleton diikat peran yang sama (putaran 119, 151,
           169: URL dan meta kini leading-relaxed). */
        cardSkeletonHeight={canWrite ? 176 : 116}
        /* Kolom VLAN hanya tampil bila ada profil yang mengisinya:
           kolom strip penuh terbaca belum selesai dan memakan ruang
           napas (pola kolom Tx/Temperature Port PON). VLAN tetap bisa diisi
           lewat drawer Ubah/Tambah profil. */
        /* Lebar per breakpoint (pola OnuTypes): Aksi 12 persen
           lama hanya menyisakan 85px isi di lg untuk Ubah+Hapus
           sebaris ±119px sehingga tombol meluber ke kolom
           Status; URL ACS membungkus aman (break-words) jadi
           ruangnya mendanai Aksi di lg-xl dan kembali lebar di
           2xl (putaran 125). Kolom pill (Status di sini, Metode
           di tabel device) rata tengah setoken kolom status
           tabel lain (putaran 141). */
        columns={hasMgmtVlan ? [
          { label: "Name", className: "w-[20%] xl:w-[18%]" },
          { label: "ACS URL", className: "w-[25%] xl:w-[30%] 2xl:w-[34%]" },
          { label: "VLAN", className: "w-[9%] text-right xl:w-[10%]" },
          { label: "Mode", className: "w-[12%] xl:w-[13%]" },
          { label: "Status", className: "w-[13%] text-center xl:w-[12%]" },
          { label: "Actions", className: "w-[21%] text-right xl:w-[17%] 2xl:w-[13%]" },
        ] : [
          { label: "Name", className: "w-[24%] xl:w-[22%]" },
          { label: "ACS URL", className: "w-[30%] xl:w-[36%] 2xl:w-[39%]" },
          { label: "Mode", className: "w-[13%] xl:w-[14%]" },
          { label: "Status", className: "w-[13%] text-center" },
          { label: "Actions", className: "w-[20%] text-right xl:w-[15%] 2xl:w-[12%]" },
        ]}
        empty="No TR-069 profiles yet."
        /* Ikon kosong per bagian seperti tabel Settings lain:
           tiga tabel halaman ini satu-satunya TableCard tanpa
           ikon kosong, jadi kosongnya terbaca lebih polos dari
           kosong tabel sebelahnya (putaran 147). */
        emptyIcon={<Broadcast size={22} aria-hidden />}
        emptyAction={canWrite ? <Button variant="primary" data-add-profile aria-haspopup="dialog" aria-expanded={drawer !== null && drawer.edit === null} onClick={() => setDrawer({ edit: null })}><Plus size={14} /> Add profile</Button> : undefined}
        loadingText="Loading TR-069 profiles"
        row={(p: Tr069Profile) => (
          <tr key={p.id}>
            <td className="font-medium break-words">{profileNameOf(p)}{p.is_default && <TonePill tone="brand" dot={false} className="ml-2 align-middle">Default</TonePill>}</td>
            <td className="font-mono-num text-sm break-words">{p.acs_url}</td>
            {hasMgmtVlan && (
              <td className={monoRight}>{orDashSr(p.mgmt_vlan, "management VLAN not recorded yet")}</td>
            )}
            <td>{vlanModeLabel(p.vlan_mode)}</td>
            <td className="text-center"><ActivePill active={p.is_active} /></td>
            <td className="text-right">
              {canWrite ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Edit ${profileNameOf(p)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === p.id} onClick={() => setDrawer({ edit: p })}>Edit</Button>
                  <Button size="sm" variant="dangerQuiet" aria-label={`Delete ${profileNameOf(p)}`} aria-haspopup="dialog" aria-expanded={del?.id === p.id} onClick={() => setDel(p)}>Delete</Button>
                </div>
              ) : dashSr("no actions")}
            </td>
          </tr>
        )}
        card={(p: Tr069Profile) => (
          <MobileCard key={p.id}>
            {/* Kepala kartu MobileCardHead bersama (putaran 235). */}
            <MobileCardHead title={profileNameOf(p)}>
              {p.is_default && <TonePill tone="brand" dot={false}>Default</TonePill>}
              <ActivePill active={p.is_active} />
            </MobileCardHead>
            {/* Judul ke meta 8px + leading-relaxed setoken kartu
                Device di halaman ini dan kartu VPN/OLT
                Management: mt-1 tanpa leading-relaxed lama
                menempelkan URL dan meta ke nama profil
                (putaran 169). */}
            <p className={`${cardMetaFirst} ${monoBreak}`}>{p.acs_url}</p>
            {/* Meta bersegmen seperti kartu settings lain (putaran
                84): pemisah tidak menggantung di ujung baris. */}
            <MetaSegments className={cardMetaNext} segments={[
              /* VLAN manajemen kosong dinyatakan seperti sel
                 desktopnya saat kolomnya ada: segmen yang hilang
                 diam-diam terbaca belum diketahui, bukan memang
                 belum tercatat (putaran 613, pola 611). */
              ...(hasMgmtVlan ? [p.mgmt_vlan !== null ? <span key="vlan" className="whitespace-nowrap">VLAN <span className="font-mono-num">{p.mgmt_vlan}</span></span> : "no management VLAN yet"] : []),
              vlanModeLabel(p.vlan_mode),
            ]} />
            {canWrite && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${profileNameOf(p)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === p.id} onClick={() => setDrawer({ edit: p })}>Edit</Button>
                <Button size="sm" variant="danger" className="w-full" aria-label={`Delete ${profileNameOf(p)}`} aria-haspopup="dialog" aria-expanded={del?.id === p.id} onClick={() => setDel(p)}>Delete</Button>
              </div>
            )}
          </MobileCard>
        )}
      />

      {/* Distance antar bagian 24px (mt-6, ritme putaran 167)
          seperti bagian Profil di atasnya yang datang dari
          mb-6 kartu ACS. Bilah cari tetap berjarak 20px ke
          tabelnya (mb-5) setoken bilah alat Configured dan
          Daftar ONU Detail OLT. */}
      <SectionHeader title="Devices in GenieACS" className="mt-6 mb-4" />
      {/* gap-x-3 gap-y-4 setoken bilah alat membungkus lain
          (Configured, Graph Data, Users, putaran 226-230):
          gap-3 rata lama membuat tombol Hapus pencarian yang
          turun baris di mobile berjarak 12px dari isian cari,
          di bawah ritme bungkus kontrol 16px (putaran 231). */}
      <div className={toolbarRowCenter}>
        {/* SearchField bersama (putaran 101), pola blok yang sama
            dengan tab Daftar ONU: selebar baris di mobile, maks
            384px di desktop. Placeholder menyebut tiga dari lima
            medan yang dicari filter (seri, model, nama) dalam bentuk
            ringkas: bentuk panjang lama terpotong di tengah kata
            pada lebar mobile ("…atau nama O", putaran 107); cakupan
            utuhnya (termasuk device ID dan manufacturer) disebut
            nama aksesibelnya (putaran 346). */}
        <SearchField value={devQuery} onChange={(v) => { setDevQuery(v); setDevPage(1); }} maxLength={200}
                     placeholder="Search serial, model, or ONU name…" ariaLabel="Search serial, model, or ONU name…: Search GenieACS devices by serial number, device ID, model, manufacturer, or ONU name"
                     inputRef={devSearchRef}
                     wrapperClassName="relative block w-full sm:max-w-sm" />
        {/* Hapus pencarian toolbar saat pencarian aktif dan hasil
            tidak kosong, pola daftar OLT putaran 122: tanpa ini
            pencarian hanya bisa dilepas dengan menghapus teks isian
            manual, dan Hapus pencarian di keadaan kosong tidak
            terjangkau selagi hasil ada (putaran 123). */}
        {/* Selagi muat awal berjalan atau galat awal tanpa
            data, Clear ikut tampil (putaran 583, pola tab
            ONU List 582): di mobile tombol ini membungkus
            ke baris sendiri di bawah isian cari 44px plus
            celah 16px, jadi kemunculannya sesudah data
            tiba menggeser isi halaman turun 60px (terukur
            live q=FHTT 390px: isian y1145 tanpa Clear
            selagi skeleton, Clear x20 y1205 sesudah tiba);
            galat awal tersaring juga memegang Clear
            toolbar. Hasil kosong yang sudah tiba tetap
            hanya Clear empty state. Pencarian lokal, jadi
            tidak ada placeholder antar kata kunci. */}
        {devTerm !== "" && (devTotal > 0 || devices.isPending
          || (devices.isError && !devices.data)) && (
          <Button variant="quiet" onClick={clearDevSearch}>Clear search</Button>
        )}
      </div>
      {/* Kartu mobile terpaginasi 12 di dalam halaman 25: 25 kartu
          device membuat halaman mobile setinggi 6.416px (probe
          putaran 71) dan mengubur tabel Kesalahan di bawahnya. Tabel
          desktop tetap 25 per halaman. resetKey memuat kata kunci
          supaya halaman kartu kembali ke 1 saat pencarian berubah
          tanpa remount yang memutar ulang animasi entrance tiap
          ketikan (putaran 125, pola putaran 124). */}
      <MasterListNote list={devices.data} noun="devices" hint={devices.data?.truncated ? null : undefined} />
      <TableCard
        caption="List of devices in GenieACS"
        resetKey={`${devPageNow}-${devTerm}`}
        cardPageSize={12}
        cardPage={devCardPage}
        onCardPageChange={setDevCardPage}
        query={devicesPaged}
        /* PairedTime dua baris dan tautan ONU 44/40px membuat
           pitch barisnya setinggi baris dua baris; skeleton
           satu baris lama membuat tabel melompat turun saat
           data datang (putaran 117). */
        tallRows
        /* Kartu mobile: bantalan 42 + judul 22 + meta bertumpuk
           dua baris 49 (mt-2 + 2×19,5 + celah 2) + tautan ONU
           48 = 161px (putaran 119, 159). */
        cardSkeletonHeight={161}
        columns={[
          { label: "Serial Number", className: "w-[20%]" },
          { label: "Model", className: "w-[18%]" },
          { label: "Last inform", className: "w-[18%] text-right" },
          { label: "Nexfiber ONU", className: "w-[26%]" },
          { label: "Method", className: "w-[18%] text-center" },
        ]}
        empty={devTerm !== "" ? (devices.data?.truncated ? "No loaded devices match the search. The device list is incomplete, so the device may exist beyond the loaded rows." : "No devices match the search.") : "No devices in GenieACS yet."}
        emptyIcon={devTerm !== "" ? <MagnifyingGlass size={22} aria-hidden /> : <Cpu size={22} aria-hidden />}
        emptyAction={devTerm !== "" ? (
          /* Aksi tunggal keadaan kosong fiber ukuran md seperti
              Hapus pencarian/Reset filter halaman Settings lain:
              sm secondary lama tenggelam di tengah kartu kosong
              (putaran 113). */
          <Button variant="fiber" onClick={clearDevSearch}>Clear search</Button>
        ) : undefined}
        loadingText="Loading GenieACS devices"
        row={(d: Tr069DeviceRow) => (
          <tr key={d.device_id}>
            <td className={monoBreak}>{d.serial_number ?? d.device_id}</td>
            {/* Model kode mono seperti tipe ONU; cadangan
                produsen adalah nama, tetap sans (putaran 149). */}
            {/* Model dan produsen sama-sama kosong = model belum
                terbaca dari ACS: stripnya menyebut itu untuk
                pembaca layar (putaran 211). */}
            <td>{d.model ? <span className="font-mono-num">{d.model}</span> : d.manufacturer ? d.manufacturer : dashSr("model not read yet")}</td>
            {/* Waktu berpasangan seperti tabel Log dan Kesalahan di
                bawah: absolut mono di atas, relatif mono muted
                terlihat di bawahnya, bukan hanya title hover
                (putaran 95). Relatif saja menyembunyikan jam inform
                terakhir dari operator yang menelusuri ONU yang
                berhenti inform, jadi keduanya tampil. */}
            <td className="text-right">
              <PairedTime iso={d.last_inform} />
            </td>
            <td>
              {/* Area klik tautan diperluas pola DRow (-my-2.5 py-2.5):
                  tautan teks polos hanya setinggi baris teks. 44px di
                  bawah lg (tabel tampil mulai tablet sentuh) dan 40px
                  setoken sm di desktop seperti tautan DRow Detail ONU:
                  min-h-10 rata lama menyisakan target 40px di tablet
                  (putaran 113). */}
              {d.onu_id ? (
                <Link className="-my-2.5 inline-flex min-h-11 items-center py-2.5 break-words text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] lg:min-h-10" to={`/onu/${d.onu_id}`} aria-label={`${deviceOnuLabel(d)}: ONU details`}>
                  {d.onu_name?.trim() ? d.onu_name : `ONU ${d.onu_id}`}
                </Link>
              ) : <span className="text-muted">Not assigned</span>}
            </td>
            <td className="text-center">{configMethodLabel(d.config_method) ? <TonePill tone={d.config_method?.trim().toLowerCase() === "tr069" ? "brand" : "idle"}>{configMethodLabel(d.config_method)}</TonePill> : dashSr("method not known yet")}</td>
          </tr>
        )}
        card={(d: Tr069DeviceRow) => (
          <MobileCard key={d.device_id}>
            {/* Kepala kartu MobileCardHead bersama (putaran 235). */}
            <MobileCardHead title={d.serial_number ?? d.device_id} mono>
              {configMethodLabel(d.config_method) ? <TonePill tone={d.config_method?.trim().toLowerCase() === "tr069" ? "brand" : "idle"}>{configMethodLabel(d.config_method)}</TonePill> : dashSr("method not known yet")}
            </MobileCardHead>
            {/* Ritme meta pola putaran 92 (judul ke meta 8px,
                leading-relaxed, meta text-xs seperti kartu lain).
                Waktu inform persis dan relatifnya sepasang segmen
                MetaSegments bersarang seperti kartu Logs: relatif
                di title saja tidak terjangkau sentuhan (putaran 93),
                dan sebagai segmen luar terpisah ia turun jadi baris
                yatim sendiri ("3 mnt" sebaris, tangkapan putaran
                107) karena stackBelowSm menumpuk tiap segmen luar.
                Pemisah inline lama di dalam satu segmen bisa
                membuka baris bungkus sebagai yatim; MetaSegments
                bersarang menempelkan pemisah di akhir segmen
                tanggalnya, jadi bungkus hanya jatuh di antara
                tanggal dan relatifnya (putaran 153). */}
            <MetaSegments stackBelowSm className={cardMetaFirst} segments={[
              /* Segmen model mono sama dengan kolom Model
                  tabel desktopnya (putaran 149). */
              /* Segmen model tanpa label di kartu mobile: strip
                 kosongnya menyebut model belum terbaca
                 (putaran 211), pola sel desktopnya. */
              d.model ? <span key="model" className="font-mono-num">{d.model}</span> : d.manufacturer ?? <span key="model">{dashSr("model not read yet")}</span>,
              <span key="inform"><MetaSegments segments={[
                <span key="at" className="whitespace-nowrap">inform <span className="font-mono-num">{fmtDateTime(d.last_inform)}</span></span>,
                ...(d.last_inform ? [<span key="ago" className={monoNowrap}>{fmtAgo(d.last_inform)}</span>] : []),
              ]} /></span>,
            ]} />
            {d.onu_id ? (
              /* Target sentuh 44px seperti tautan nama kartu Graph
                 Data, bukan baris teks 20px (probe 1810). */
              <Link className="mt-1 inline-flex min-h-11 items-center break-words text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98]" to={`/onu/${d.onu_id}`} aria-label={`${deviceOnuLabel(d)}: ONU details`}>
                {d.onu_name?.trim() ? d.onu_name : `ONU ${d.onu_id}`}
              </Link>
            ) : (
              /* Keadaan tidak terpasang disebut seperti di tabel
                 desktop: kartu mobile tanpa baris ini terbaca
                 seolah device-nya terpasang tanpa nama. Kotak
                 44px setinggi tautan di atasnya supaya kartu
                 terpasang dan tidak terpasang beritme sama. */
              <p className={`mt-1 flex min-h-11 items-center ${mutedText}`}>Not assigned</p>
            )}
          </MobileCard>
        )}
      />

      {/* Footer hitungan tampil juga saat hasil saring kosong seperti
          footer Kesalahan di bawahnya dan footer Settings lain:
          hitungan 0 terumumkan, pager saja yang menunggu halaman
          kedua (putaran 113). */}
      {devices.data && (
        /* Total footer adalah hasil saring klien: nota daftar
           terpotong menyebut cakupan saring selagi pencarian
           aktif, bukan mengaku totalnya jumlah termuat
           (putaran 323, pola tab VLAN dan tunnel VPN). */
        <PageFooter from={devTotal === 0 ? 0 : (devPageNow - 1) * DEVICES_PER_PAGE + 1}
                    to={Math.min(devPageNow * DEVICES_PER_PAGE, devTotal)} total={devTotal} unit="device"
                    totalNote={devices.data.truncated ? `${devTerm !== "" ? "matching the search in the loaded list" : "loaded"} (list incomplete: first ${nf.format(devices.data.items.length)} of ${nf.format(devices.data.total ?? 0)}).` : undefined}>
          {devPages > 1 && <Pagination page={devPageNow} pages={devPages} onPage={setDevPage} label="GenieACS device pagination" />}
        </PageFooter>
      )}

      <SectionHeader title="Latest faults" className="mt-6 mb-4" />
      <TableCard
        caption="List of latest faults"
        query={faultsPaged}
        /* PairedTime dua baris: skeleton tall mencerminkan
           pitch barisnya (putaran 117). */
        tallRows
        /* Kartu mobile: bantalan 42 + kepala berwaktu 34 +
           pesan 26 + device 24 = 126px (putaran 119, 151). */
        cardSkeletonHeight={126}
        columns={[
          { label: "Code", className: "w-[14%]" },
          { label: "Message", className: "w-[38%]" },
          { label: "Device", className: "w-[28%]" },
          { label: "Time", className: "w-[20%] text-right" },
        ]}
        empty="No faults recorded yet."
        emptyIcon={<Warning size={22} aria-hidden />}
        loadingText="Loading faults"
        row={(f: Tr069Fault) => (
          <tr key={f.id ?? `${f.device_id}-${f.timestamp}`}>
            <td className="font-mono-num">{orDashSr(f.code, "code not read yet")}</td>
            <td className="break-words">{orDashSr(f.message, "no message")}</td>
            <td className="font-mono-num text-sm break-words">{orDashSr(f.device_id, "device not read yet")}</td>
            {/* Waktu berpasangan seperti tabel device di atas:
                "3 hari" saja menghilangkan jam kejadiannya, absolut
                saja memaksa operator menghitung umurnya (putaran 95). */}
            <td className="text-right">
              <PairedTime iso={f.timestamp} />
            </td>
          </tr>
        )}
        card={(f: Tr069Fault) => (
          <MobileCard key={f.id ?? `${f.device_id}-${f.timestamp}`}>
            {/* Kepala kartu MobileCardHead bersama (putaran 235):
                judul kode mono di kiri, tumpukan waktu di kanan. */}
            <MobileCardHead title={orDashSr(f.code, "code not read yet")} mono>
              {/* Waktu persis dan relatifnya berpasangan seperti
                  kartu Logs: relatif di title saja tidak terjangkau
                  sentuhan (putaran 93). */}
              <span className="flex flex-col items-end">
                <span className="font-mono-num text-sm whitespace-nowrap text-muted">{fmtDateTime(f.timestamp)}</span>
                <span className="font-mono-num text-xs whitespace-nowrap text-muted">{fmtAgo(f.timestamp)}</span>
              </span>
            </MobileCardHead>
            {/* Ritme meta pola putaran 92: judul ke isi 8px, antar
                meta 4px, meta text-xs leading-relaxed. */}
            {/* leading-relaxed: pesan fault panjang membungkus
                beberapa baris di kartu mobile; tanpa itu barisnya
                20px rapat, satu-satunya teks isi kartu di halaman
                ini yang tidak ber-leading-relaxed seperti meta di
                bawahnya. */}
            <p className="mt-2 text-sm leading-relaxed break-words">{orDashSr(f.message, "no message")}</p>
            <p className={`${cardMetaNext} ${monoBreak}`}>{orDashSr(f.device_id, "device not read yet")}</p>
          </MobileCard>
        )}
      />
      {faults.data && (
        <PageFooter from={faultTotal === 0 ? 0 : (faultPageNow - 1) * FAULTS_PER_PAGE + 1}
                    to={Math.min(faultPageNow * FAULTS_PER_PAGE, faultTotal)} total={faultTotal} unit="fault">
          {faultPages > 1 && <Pagination page={faultPageNow} pages={faultPages} onPage={setFaultPage} label="Fault pagination" />}
        </PageFooter>
      )}
      {/* Daftar kesalahan diminta dengan batas 50: bila ACS mencatat
          lebih dari itu, total footer adalah jumlah yang bisa
          ditelusuri di daftar ini, bukan seluruh kesalahan. Sebut
          pemotongannya apa adanya supaya dua angka di halaman yang
          sama tidak terbaca bertentangan. */}
      {s && faults.data && s.faults_count > faultTotal ? (
        <p className={`mt-4 ${mutedText}`}>
          This list shows the latest <span className="font-mono-num">{nf.format(faultTotal)}</span> {pluralUnit("fault", faultTotal)} out of <span className="font-mono-num">{nf.format(s.faults_count)}</span> recorded in the ACS.
        </p>
      ) : faults.data && faultTotal >= 50 ? (
        <p className={`mt-4 ${mutedText}`}>
          This list shows the latest <span className="font-mono-num">{nf.format(faultTotal)}</span> {pluralUnit("fault", faultTotal)} loaded from the ACS; older faults may exist beyond this list.
        </p>
      ) : null}

      {drawer && (
        <ProfileDrawer
          edit={drawer.edit}
          live={drawer.edit ? (profiles.data?.items ?? []).find((p) => p.id === drawer.edit!.id) ?? null : null}
          editGone={!!drawer.edit && profiles.isSuccess && !profiles.data?.truncated && !(profiles.data?.items ?? []).some((p) => p.id === drawer.edit!.id)}
          defaultAcsUrl={s?.cwmp_url ?? ""}
          existingNames={(profiles.data?.items ?? []).filter((p) => p.id !== drawer.edit?.id).map((p) => p.name.trim().toLowerCase())}
          namesIncomplete={!!profiles.data?.truncated}
          onClose={() => setDrawer(null)}
        />
      )}
      {del && (() => {
        /* Dialog hapus menilai baris hidup (putaran 291,
           pola Settings putaran 290): nama dari baris kini,
           baris hilang dinyatakan dan aksinya tertahan. */
        const liveDel = liveRowById(profiles.data?.items, del.id);
        const delGone = !!profiles.data && !profiles.data.truncated && liveDel === undefined;
        const delShown = liveDel ?? del;
        return (
        <Confirm
          title={`Delete profile ${profileNameOf(delShown)}?`}
          body={delGone ? "This profile no longer appears in the list, so it cannot be deleted from here. Close this dialog and refresh the list." : "A profile still used by an active ONU cannot be deleted."}
          action="Delete profile"
          /* Baris hilang sudah kalimat badan, sebab kaki yang
             sama dibuang (putaran 594). */
          disabled={delGone}
          onConfirm={() => delMut.mutate(delShown.id)}
          onClose={() => { setDel(null); delMut.reset(); }}
          busy={delMut.isPending}
          error={delMut.error?.message}
        />
        );
      })()}
    </div>
  );
}
