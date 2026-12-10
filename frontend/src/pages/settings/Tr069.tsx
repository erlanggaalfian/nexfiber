/** Settings -> TR-069 (GenieACS): status ACS, profil, device, kesalahan.
 *  Aksi per ONU (dorong profil, reboot, ubah parameter) ada di panel
 *  TR-069 Detail ONU sebagai job.
 */
import { Broadcast, Cpu, MagnifyingGlass, Plus, Warning } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { Link } from "react-router";
import * as z from "zod";
import { CheckField, Confirm, Drawer, Field, InlineSettingCard, MetaSegments, MobileCard, MobileCardHead, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, checkboxClass, dashSr, formGrid2, input, orDashSr, rowActions, monoInput, kpiGrid4, monoNowrap, toolbarRowCenter, monoBreak, monoRight, mutedText } from "../../components/crud";
import { NoticeBanner, PageTitle, PairedTime, StaleBanner, fmtAgo, fmtDateTime, nf, pluralUnit, serviceUrlValid } from "../../components/data";
import { PasswordInput } from "../../components/onu/modals/ModalShell";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { SectionHeader } from "../../components/ui/SectionHeader";
import { StatCard } from "../../components/ui/StatCard";
import { ActivePill, TonePill } from "../../components/ui/StatusBadge";
import {
  api, type Tr069DeviceRow, type Tr069Fault, type Tr069Profile, type Tr069Status,
} from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { shouldAutoFocus } from "../../lib/desktopFocus";

/* Token ACS backend (_acs_token): username/password/URL
   masuk perintah CLI apa adanya, jadi spasi, karakter
   kontrol, dan tanda tanya ditolak saat profil disimpan.
   Cerminan di skema supaya galatnya menempel ke isian,
   bukan galat umum sesudah kirim (putaran 269). */
const acsToken = (max: number) => z.string()
  .refine((v) => v.trim().length <= max, `Maximum ${max} characters`)
  // Spasi tepi pun ditolak: backend men-strip token sebelum
  // menyimpan, jadi password " abc " tersimpan "abc" diam-diam
  // berbeda dari yang diketik operator.
  .refine((v) => !/[\s\u0000-\u001f\u007f?]/.test(v), "Must not contain spaces, control characters, or question marks");

const schema = z.object({
  // Nama dinilai sesudah strip di backend: nama spasi-saja
  // dan nama berkarakter kontrol lama lolos min(1) mentah
  // menjadi galat umum sesudah kirim (putaran 269).
  name: z.string()
    .refine((v) => v.trim().length >= 1, "Required")
    .refine((v) => v.trim().length <= 100, "Maximum 100 characters")
    .refine((v) => !/[\u0000-\u001f\u007f]/.test(v), "Must not contain control characters"),
  // URL ACS dinilai backend _validate_service_url dengan
  // loopback ditolak (URL ini dikirim ke ONU): awalan
  // http(s) lama meloloskan port 99999, host kosong,
  // kredensial tertanam, dan 127.0.0.1 (putaran 269).
  acs_url: z.string().min(1, "Required")
    .refine((v) => v.trim().length <= 255, "Maximum 255 characters")
    .refine((v) => serviceUrlValid(v, false) && !v.includes("?"),
      "Must be an http(s) URL with a valid host and port, without credentials, query, or loopback host"),
  username: acsToken(100),
  password: acsToken(255),
  periodic_inform_interval: z.string().min(1, "Required")
    .refine((v) => /^\d+$/.test(v.trim()) && Number(v) >= 30 && Number(v) <= 86400,
      "Must be 30 to 86,400 seconds"),
  mgmt_vlan: z.string()
    .refine((v) => v === "" || (/^\d+$/.test(v.trim()) && Number(v) >= 1 && Number(v) <= 4094),
      "Must be 1 to 4,094 or empty"),
  mgmt_priority: z.string()
    .refine((v) => /^\d+$/.test(v.trim()) && Number(v) >= 0 && Number(v) <= 7, "Must be 0 to 7"),
  vlan_mode: z.enum(["management", "internet"], { message: "Select Management or Internet" }),
  is_default: z.string().default("false"),
  is_active: z.string().default("true"),
  // Deskripsi dinilai backend sesudah strip dengan kontrol
  // ditolak kecuali baris baru/tab (putaran 269).
  description: z.string()
    .refine((v) => v.trim().length <= 255, "Maximum 255 characters")
    .refine((v) => !/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/.test(v), "Must not contain control characters"),
});
type Form = z.input<typeof schema>;

const nullable = (v: string) => (v.trim() === "" ? null : v.trim());

/* Label vlan_mode jujur untuk nilai di luar management/internet
   (baris impor/legacy): bentuk lama `=== "management" ?
   Management : Internet` menampilkan nilai tak dikenal sebagai
   Internet di tabel dan kartu, dan select drawer mengaku
   Management (kelas cacat label kind/purpose putaran 259). */
const vlanModeLabel = (mode: string) => (mode === "management" ? "Management" : mode === "internet" ? "Internet" : mode);

function ProfileDrawer({ edit, defaultAcsUrl, existingNames, onClose }: {
  edit: Tr069Profile | null; defaultAcsUrl: string;
  /** Nama profil lain (huruf kecil) untuk cerminan indeks
      unik lower(name) backend (putaran 269). */
  existingNames: string[]; onClose: () => void;
}) {
  const qc = useQueryClient();
  const { register, handleSubmit, formState, watch, setValue, setFocus, setError } = useForm<Form>({
    resolver: zodResolver(schema),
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
      is_default: edit ? String(edit.is_default) : "false",
      is_active: edit ? String(edit.is_active) : "true",
      description: edit?.description ?? "",
    },
  });
  // Mengosongkan password tersimpan adalah jalan keluar pasangan
  // kredensial (backend: password null eksplisit); tanpa sakelar ini
  // operator hanya bisa mengganti password, tidak pernah melepasnya.
  const [clearPassword, setClearPassword] = useState(false);
  const [pairError, setPairError] = useState<string | undefined>(undefined);
  const save = useMutation({
    mutationFn: (f: Form) => {
      const v = schema.parse(f);
      const payload = {
        name: v.name.trim(),
        acs_url: v.acs_url.trim(),
        username: nullable(v.username),
        ...(clearPassword ? { password: null } : v.password ? { password: v.password } : {}),
        periodic_inform_interval: Number(v.periodic_inform_interval),
        mgmt_vlan: v.mgmt_vlan.trim() === "" ? null : Number(v.mgmt_vlan),
        mgmt_priority: Number(v.mgmt_priority),
        vlan_mode: v.vlan_mode,
        is_default: v.is_default === "true",
        is_active: v.is_active === "true",
        description: nullable(v.description),
      };
      return edit
        ? api<Tr069Profile>(`/api/settings/tr069/profiles/${edit.id}`, { method: "PATCH", json: payload })
        : api<Tr069Profile>("/api/settings/tr069/profiles", { method: "POST", json: payload });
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

  return (
    <Drawer
      title={edit ? `Edit ${edit.name}` : "Add TR-069 profile"}
      onClose={onClose}
      dirty={formState.isDirty || clearPassword}
      disabled={edit ? !formState.isDirty && !clearPassword : false}
      onSubmit={handleSubmit((f) => {
        // Nama duplikat (huruf kecil, sesudah strip) ditabrak
        // indeks unik backend menjadi 409 sesudah kirim;
        // tahan di isian namanya dari daftar yang sudah
        // termuat (putaran 269, pola duplikat putaran 268).
        if (existingNames.includes(f.name.trim().toLowerCase())) {
          setError("name", { message: "A TR-069 profile with this name already exists" });
          setFocus("name");
          return;
        }
        /* Profil warisan default+nonaktif: backend menolak
           keadaan akhir itu 422 karena body selalu membawa
           is_default, jadi tahan di isian Active-nya
           (putaran 273). */
        if (f.is_default === "true" && f.is_active === "false") {
          setError("is_active", { message: "The default profile must be active. Select Yes, or make it not the default." });
          setFocus("is_active");
          return;
        }
        // Pasangan kredensial dinilai dari keadaan akhir, sama seperti
        // backend: username tanpa password (atau sebaliknya) tidak
        // pernah menghasilkan klausa validate di device.
        const hasUser = f.username.trim() !== "";
        const hasPass = clearPassword ? false : f.password ? true : !!edit?.has_password;
        if (hasUser !== hasPass) {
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
      <Field label="Profile name" required error={formState.errors.name?.message}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} placeholder="Example: ACS-Primary" {...register("name")} />
      </Field>
      <Field label="ACS URL (CWMP)" required error={formState.errors.acs_url?.message}>
        <input className={monoInput} autoComplete="off" spellCheck={false} inputMode="url" placeholder="Example: http://acs.example:7547" {...register("acs_url")} />
      </Field>
      <Field label="ACS username" error={formState.errors.username?.message}>
        <input className={monoInput} autoComplete="off" spellCheck={false} {...register("username")} />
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
        <input className={monoInput} inputMode="numeric" placeholder="Example: 300" {...register("periodic_inform_interval")} />
      </Field>
      {/* Mode tersimpan di luar daftar (baris impor/legacy)
          disebut sejak drawer dibuka, bukan baru sesudah
          Simpan diklik: backend Literal menolaknya 422
          (putaran 271). */}
      <Field label="VLAN mode" error={formState.errors.vlan_mode?.message
        ?? (!["management", "internet"].includes(watch("vlan_mode"))
          ? "The saved VLAN mode is not recognized. Select Management or Internet." : undefined)}>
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
        <input className={monoInput} inputMode="numeric" placeholder="Example: 99" {...register("mgmt_vlan")} />
      </Field>
      <Field label="VLAN priority" required error={formState.errors.mgmt_priority?.message}
             hint={watch("vlan_mode") === "internet" ? "Not used in Internet mode." : undefined}>
        <input className={monoInput} inputMode="numeric" placeholder="Example: 0" {...register("mgmt_priority")} />
      </Field>
      </div>
      <div className={formGrid2}>
      <Field label="Default profile" error={formState.errors.is_default?.message}>
        <select className={input} {...register("is_default", { onChange: (e) => { if (e.target.value === "true") setValue("is_active", "true"); } })}>
          <option value="false">No</option>
          <option value="true">Yes</option>
        </select>
      </Field>
      <Field label="Active" error={formState.errors.is_active?.message
               ?? (watch("is_default") === "true" && watch("is_active") === "false"
                 ? "The default profile must be active. Select Yes, or make it not the default." : undefined)}
             hint={watch("is_default") === "true" ? "The default profile must be active." : undefined}>
        {/* Select hanya mati pada pasangan sah default+aktif:
            keadaan warisan default+nonaktif harus bisa
            diperbaiki dari isian ini (putaran 273). */}
        <select className={input} disabled={watch("is_default") === "true" && watch("is_active") === "true"} {...register("is_active")}>
          <option value="true">Yes</option>
          <option value="false">No</option>
        </select>
      </Field>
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
  const canWrite = me.role === "superadmin";
  const qc = useQueryClient();
  const [drawer, setDrawer] = useState<{ edit: Tr069Profile | null } | null>(null);
  const [del, setDel] = useState<Tr069Profile | null>(null);
  const [cwmpUrl, setCwmpUrl] = useState<string | null>(null);

  const status = useQuery({
    queryKey: ["tr069-status"],
    queryFn: () => api<Tr069Status>("/api/settings/tr069/status"),
    refetchInterval: 60_000,
  });
  const profiles = useQuery({
    queryKey: ["tr069-profiles"],
    queryFn: () => api<Tr069Profile[]>("/api/settings/tr069/profiles"),
  });
  const devices = useQuery({
    queryKey: ["tr069-devices"],
    queryFn: () => api<Tr069DeviceRow[]>("/api/settings/tr069/devices"),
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
  const [devPage, setDevPage] = useState(1);
  const [faultPage, setFaultPage] = useState(1);
  /* Pencarian device di sisi klien atas daftar penuh yang sudah
     dimuat (pola pencarian Daftar ONU): 88 device terpaginasi 25
     tanpa pencarian memaksa operator membalik halaman untuk satu
     serial number. Saring serial number, id device, model, pabrikan, dan
     nama ONU; kata kunci berubah kembali ke halaman 1. */
  const [devQuery, setDevQuery] = useState("");
  const devSearchRef = useRef<HTMLInputElement>(null);
  const devTerm = devQuery.trim().toLowerCase();
  const devicesFiltered = (devices.data ?? []).filter((d) => devTerm === ""
    || [d.serial_number, d.device_id, d.model, d.manufacturer, d.onu_name]
      .some((v) => (v ?? "").toLowerCase().includes(devTerm)));
  const devTotal = devicesFiltered.length;
  /* Satu handler Hapus pencarian untuk toolbar dan keadaan kosong
     (putaran 123): fokus kembali ke isian karena tombolnya melepas
     dirinya sendiri. */
  const clearDevSearch = () => { setDevQuery(""); setDevPage(1); devSearchRef.current?.focus(); };
  const devPages = Math.max(1, Math.ceil(devTotal / DEVICES_PER_PAGE));
  const devPageNow = Math.min(devPage, devPages);
  const devicesPaged = {
    ...devices,
    data: devices.data ? devicesFiltered.slice((devPageNow - 1) * DEVICES_PER_PAGE, devPageNow * DEVICES_PER_PAGE) : devices.data,
  };
  const faultTotal = faults.data?.length ?? 0;
  const faultPages = Math.max(1, Math.ceil(faultTotal / FAULTS_PER_PAGE));
  const faultPageNow = Math.min(faultPage, faultPages);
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
    onSuccess: (data) => {
      // Respons PUT adalah nilai tersimpan: gabungkan ke cache
      // status sebelum isian kembali mengikuti status, supaya
      // isian tidak mengedipkan URL lama selagi refetch berjalan
      // (pola saveHost VPN, putaran 125).
      qc.setQueryData<Tr069Status>(["tr069-status"], (old) =>
        old ? { ...old, cwmp_url: data.cwmp_url } : old);
      qc.invalidateQueries({ queryKey: ["tr069-status"] });
      setCwmpUrl(null);
    },
  });

  const s = status.data;
  /* Nada NBI mengikuti sumber nilai kartunya (nbi_ok = hasil probe
     NBI server), bukan status proses services.nbi: keduanya bisa
     berbeda dan titik hijau di samping "Mati" berbohong. */
  const svcTone = (key: string): "up" | "down" | "idle" =>
    !s ? "idle"
      : key === "nbi" ? (s.nbi_ok ? "up" : "down")
      : s.services[key]?.status === "running" ? "up" : "down";

  return (
    <div>
      <PageTitle title="TR-069" icon={<Broadcast size={16} aria-hidden />}
                 meta="GenieACS: profiles, registered devices, and faults.">
        {/* Daftar kosong: tombol Tambah di keadaan kosong tabel
            adalah satu-satunya tombol utama; tombol judul yang
            sama tampil bersamaan membuat dua aksi utama untuk
            pekerjaan yang sama (pola SpeedProfile, putaran 125). */}
        {canWrite && !(profiles.isSuccess && (profiles.data?.length ?? 0) === 0) && (
          <Button variant="primary" data-add-profile onClick={() => setDrawer({ edit: null })}>
            <Plus size={14} /> Add profile
          </Button>
        )}
      </PageTitle>

      {/* gap-y lebih lega di mobile: StatCard pipih tanpa bantalan
          (putaran 57), jadi jarak antar baris KPI datang dari grid. */}
      <div className={kpiGrid4}>
        {/* Nilai kata tanpa mono (mono hanya angka/identifier) dan
            konteks pendek di dasar kartu: tanpa konteks, dua kartu
            status menyisakan ruang kosong menggantung di bawah
            nilainya sementara kartu angka sebelahnya berkonteks
            (tangkapan putaran 54). */}
        <StatCard label="CWMP · 7547" value={s ? (s.services.cwmp?.status === "running" ? "Active" : "Off") : "—"} emptyReason="service status not read yet" tone={svcTone("cwmp")} mono={false} loading={status.isPending} context="ONU informs to the ACS" />
        <StatCard label="NBI · 7559" value={s ? (s.nbi_ok ? "Active" : "Off") : "—"} emptyReason="service status not read yet" tone={svcTone("nbi")} mono={false} loading={status.isPending} context="GenieACS server API" />
        {/* Kesalahan ACS adalah hitungan seluruh device ACS, jadi
            konteksnya di kartu Device ACS, bukan di kartu ONU
            TR-069: di sana ia terbaca sebagai kesalahan 10 ONU itu
            (tangkapan putaran 91). */}
        <StatCard label="ACS Devices" value={s ? nf.format(s.device_count) : "—"} emptyReason="count not read yet" loading={status.isPending}
                  context={s ? (
                    /* Bertumpuk di bawah sm: sebaris berpemisah membuka
                       baris kedua mobile dengan pemisah yatim
                       (tangkapan putaran 95). Tinggi dua baris
                       bertumpuk dicadangkan juga selama memuat
                       supaya baris KPI tidak melompat saat konteks
                       tiba (putaran 119). */
                    <span className="block max-sm:min-h-[2.125rem]">
                      <MetaSegments stackBelowSm segments={[
                        <span key="a" className="whitespace-nowrap"><span className="font-mono-num">{nf.format(s.online_24h)}</span> active in the last 24 hours</span>,
                        <span key="f" className="whitespace-nowrap"><span className="font-mono-num">{nf.format(s.faults_count)}</span> {pluralUnit("fault", s.faults_count)} recorded</span>,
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
        onChange={(v) => { setCwmpUrl(v); if (saveSettings.isError) saveSettings.reset(); }}
        saved={saveSettings.isSuccess && cwmpUrl === null}
        placeholder="Example: http://acs.example:7547"
        disabled={!canWrite || !s}
        canWrite={canWrite}
        saveDisabled={!s || cwmpUrl === null || cwmpUrl.trim() === "" || cwmpUrl === s?.cwmp_url
          || !serviceUrlValid(cwmpUrl ?? "") || (cwmpUrl ?? "").trim().length > 255}
        saveReason={!s ? "ACS status has not been read yet, so settings cannot be saved yet."
          : cwmpUrl !== null && cwmpUrl.trim() === "" ? "The CWMP URL must not be empty."
          : cwmpUrl !== null && cwmpUrl !== s?.cwmp_url && !serviceUrlValid(cwmpUrl) ? "The CWMP URL must be an http(s) URL with a valid host and port, without credentials or query."
          : cwmpUrl !== null && cwmpUrl.trim().length > 255 ? "The CWMP URL must be at most 255 characters."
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
            <Button size="sm" variant="secondary" className="ml-auto" aria-label="Try again to load ACS status" onClick={() => status.refetch()} busy={status.isFetching}>Try Again</Button>
          </NoticeBanner>
        ) : status.isError && s ? (
          <StaleBanner onRetry={() => status.refetch()} busy={status.isFetching} />
        ) : undefined}
        note={(
          <p className={`mt-2 ${mutedText}`}>
            The NBI is accessed by the server only ({s ? <span className="font-mono-num">{s.nbi_url}</span> : dashSr("URL not read yet")}); the NBI URL is never sent to the browser.
            {!canWrite && " Global TR-069 settings and profiles can only be changed by a Superadmin."}
          </p>
        )}
      />

      <SectionHeader title="TR-069 Profiles" className="mb-4" />
      <TableCard
        caption="TR-069 profile list"
        query={profiles}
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
        columns={(profiles.data ?? []).some((p) => p.mgmt_vlan !== null) ? [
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
        emptyAction={canWrite ? <Button variant="primary" data-add-profile onClick={() => setDrawer({ edit: null })}><Plus size={14} /> Add profile</Button> : undefined}
        loadingText="Loading TR-069 profiles"
        row={(p: Tr069Profile) => (
          <tr key={p.id}>
            <td className="font-medium">{p.name}{p.is_default && <TonePill tone="brand" dot={false} className="ml-2 align-middle">Default</TonePill>}</td>
            <td className="font-mono-num text-sm break-words">{p.acs_url}</td>
            {(profiles.data ?? []).some((x) => x.mgmt_vlan !== null) && (
              <td className={monoRight}>{orDashSr(p.mgmt_vlan, "management VLAN not recorded yet")}</td>
            )}
            <td>{vlanModeLabel(p.vlan_mode)}</td>
            <td className="text-center"><ActivePill active={p.is_active} /></td>
            <td className="text-right">
              {canWrite ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Edit ${p.name}`} onClick={() => setDrawer({ edit: p })}>Edit</Button>
                  <Button size="sm" variant="dangerQuiet" aria-label={`Delete ${p.name}`} onClick={() => setDel(p)}>Delete</Button>
                </div>
              ) : dashSr("no actions")}
            </td>
          </tr>
        )}
        card={(p: Tr069Profile) => (
          <MobileCard key={p.id}>
            {/* Kepala kartu MobileCardHead bersama (putaran 235). */}
            <MobileCardHead title={p.name}>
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
              ...(p.mgmt_vlan !== null ? [<span key="vlan" className="whitespace-nowrap">VLAN <span className="font-mono-num">{p.mgmt_vlan}</span></span>] : []),
              vlanModeLabel(p.vlan_mode),
            ]} />
            {canWrite && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${p.name}`} onClick={() => setDrawer({ edit: p })}>Edit</Button>
                <Button size="sm" variant="danger" className="w-full" aria-label={`Delete ${p.name}`} onClick={() => setDel(p)}>Delete</Button>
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
            384px di desktop. Placeholder menyebut ketiga medan
            yang dicari filter (seri, model, nama) dalam bentuk
            ringkas: bentuk panjang lama terpotong di tengah kata
            pada lebar mobile ("…atau nama O", putaran 107). */}
        <SearchField value={devQuery} onChange={(v) => { setDevQuery(v); setDevPage(1); }}
                     placeholder="Search serial, model, or ONU name…" ariaLabel="Search GenieACS devices"
                     inputRef={devSearchRef}
                     wrapperClassName="relative block w-full sm:max-w-sm" />
        {/* Hapus pencarian toolbar saat pencarian aktif dan hasil
            tidak kosong, pola daftar OLT putaran 122: tanpa ini
            pencarian hanya bisa dilepas dengan menghapus teks isian
            manual, dan Hapus pencarian di keadaan kosong tidak
            terjangkau selagi hasil ada (putaran 123). */}
        {devTerm !== "" && devTotal > 0 && (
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
      <TableCard
        caption="List of devices in GenieACS"
        resetKey={`${devPageNow}-${devTerm}`}
        cardPageSize={12}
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
        empty={devTerm !== "" ? "No devices match the search." : "No devices in GenieACS yet."}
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
                <Link className="-my-2.5 inline-flex min-h-11 items-center py-2.5 break-words text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] lg:min-h-10" to={`/onu/${d.onu_id}`}>
                  {d.onu_name?.trim() ? d.onu_name : `ONU ${d.onu_id}`}
                </Link>
              ) : <span className="text-muted">Not assigned</span>}
            </td>
            <td className="text-center">{d.config_method ? <TonePill tone={d.config_method === "tr069" ? "brand" : "idle"}>{d.config_method === "tr069" ? "TR-069" : "OMCI"}</TonePill> : dashSr("method not known yet")}</td>
          </tr>
        )}
        card={(d: Tr069DeviceRow) => (
          <MobileCard key={d.device_id}>
            {/* Kepala kartu MobileCardHead bersama (putaran 235). */}
            <MobileCardHead title={d.serial_number ?? d.device_id} mono>
              {d.config_method && <TonePill tone={d.config_method === "tr069" ? "brand" : "idle"}>{d.config_method === "tr069" ? "TR-069" : "OMCI"}</TonePill>}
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
              <Link className="mt-1 inline-flex min-h-11 items-center break-words text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98]" to={`/onu/${d.onu_id}`}>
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
        <PageFooter from={devTotal === 0 ? 0 : (devPageNow - 1) * DEVICES_PER_PAGE + 1}
                    to={Math.min(devPageNow * DEVICES_PER_PAGE, devTotal)} total={devTotal} unit="device">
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
      {s && faults.data && s.faults_count > faultTotal && (
        <p className={`mt-4 ${mutedText}`}>
          This list shows the latest <span className="font-mono-num">{nf.format(faultTotal)}</span> {pluralUnit("fault", faultTotal)} out of <span className="font-mono-num">{nf.format(s.faults_count)}</span> recorded in the ACS.
        </p>
      )}

      {drawer && (
        <ProfileDrawer
          edit={drawer.edit}
          defaultAcsUrl={s?.cwmp_url ?? ""}
          existingNames={(profiles.data ?? []).filter((p) => p.id !== drawer.edit?.id).map((p) => p.name.trim().toLowerCase())}
          onClose={() => setDrawer(null)}
        />
      )}
      {del && (
        <Confirm
          title={`Delete profile ${del.name}?`}
          body="A profile still used by an active ONU cannot be deleted."
          action="Delete profile"
          onConfirm={() => delMut.mutate(del.id)}
          onClose={() => { setDel(null); delMut.reset(); }}
          busy={delMut.isPending}
          error={delMut.error?.message}
        />
      )}
    </div>
  );
}
