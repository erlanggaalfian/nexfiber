/** Settings -> TR-069 (GenieACS): status ACS, profil, perangkat, kesalahan.
 *  Aksi per ONU (dorong profil, reboot, ubah parameter) ada di panel
 *  TR-069 Detail ONU sebagai job.
 */
import { Broadcast, Plus } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { Link } from "react-router";
import * as z from "zod";
import {
  CheckField, Confirm, Drawer, Field, InlineSettingCard, MobileCard, TableCard, cardActions, input, rowActions,
} from "../../components/crud";
import { PageTitle, StaleBanner, fmtAgo, fmtDateTime, nf } from "../../components/data";
import { PasswordInput } from "../../components/onu/modals/ModalShell";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { SectionHeader } from "../../components/ui/SectionHeader";
import { StatCard } from "../../components/ui/StatCard";
import { TonePill } from "../../components/ui/StatusBadge";
import {
  api, type Tr069DeviceRow, type Tr069Fault, type Tr069Profile, type Tr069Status,
} from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { shouldAutoFocus } from "../../lib/desktopFocus";

const schema = z.object({
  name: z.string().min(1, "Wajib diisi").max(100, "Maksimal 100 karakter"),
  acs_url: z.string().min(1, "Wajib diisi")
    .refine((v) => /^https?:\/\/\S+$/.test(v.trim()), "Harus URL http(s) tanpa spasi"),
  username: z.string().max(100, "Maksimal 100 karakter"),
  password: z.string().max(255, "Maksimal 255 karakter"),
  periodic_inform_interval: z.string().min(1, "Wajib diisi")
    .refine((v) => /^\d+$/.test(v.trim()) && Number(v) >= 30 && Number(v) <= 86400,
      "Harus 30..86400 detik"),
  mgmt_vlan: z.string()
    .refine((v) => v === "" || (/^\d+$/.test(v.trim()) && Number(v) >= 1 && Number(v) <= 4094),
      "Harus 1..4094 atau kosong"),
  mgmt_priority: z.string()
    .refine((v) => /^\d+$/.test(v.trim()) && Number(v) >= 0 && Number(v) <= 7, "Harus 0..7"),
  vlan_mode: z.enum(["management", "internet"]),
  is_default: z.string().default("false"),
  is_active: z.string().default("true"),
  description: z.string().max(255, "Maksimal 255 karakter"),
});
type Form = z.input<typeof schema>;

const nullable = (v: string) => (v.trim() === "" ? null : v.trim());

function ProfileDrawer({ edit, defaultAcsUrl, onClose }: {
  edit: Tr069Profile | null; defaultAcsUrl: string; onClose: () => void;
}) {
  const qc = useQueryClient();
  const { register, handleSubmit, formState, watch, setValue, setFocus } = useForm<Form>({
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
  // Mengosongkan kata sandi tersimpan adalah jalan keluar pasangan
  // kredensial (backend: password null eksplisit); tanpa sakelar ini
  // operator hanya bisa mengganti kata sandi, tidak pernah melepasnya.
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

  return (
    <Drawer
      title={edit ? `Ubah ${edit.name}` : "Tambah profil TR-069"}
      onClose={onClose}
      dirty={formState.isDirty || clearPassword}
      disabled={edit ? !formState.isDirty && !clearPassword : false}
      onSubmit={handleSubmit((f) => {
        // Pasangan kredensial dinilai dari keadaan akhir, sama seperti
        // backend: username tanpa kata sandi (atau sebaliknya) tidak
        // pernah menghasilkan klausa validate di perangkat.
        const hasUser = f.username.trim() !== "";
        const hasPass = clearPassword ? false : f.password ? true : !!edit?.has_password;
        if (hasUser !== hasPass) {
          setPairError("Username dan kata sandi ACS harus berpasangan: isi keduanya atau kosongkan keduanya.");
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
      <Field label="Nama profil" required error={formState.errors.name?.message}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" placeholder="Contoh: ACS-Utama" {...register("name")} />
      </Field>
      <Field label="URL ACS (CWMP)" required error={formState.errors.acs_url?.message}>
        <input className={input} autoComplete="off" placeholder="http://acs.example:7547" {...register("acs_url")} />
      </Field>
      <Field label="Nama pengguna ACS" error={formState.errors.username?.message}>
        <input className={input} autoComplete="off" {...register("username")} />
      </Field>
      {/* PasswordInput bersama (tombol mata) seperti drawer settings
          lain; shouldDirty wajib supaya Simpan dan guard buang
          perubahan menyala saat kata sandi baru diketik. */}
      <Field label={edit?.has_password ? "Kata sandi ACS (kosongkan bila tetap)" : "Kata sandi ACS"} error={formState.errors.password?.message}>
        <PasswordInput id="tr069-acs-password" label="Kata sandi ACS" value={watch("password") ?? ""} disabled={clearPassword}
                       onChange={(v) => setValue("password", v, { shouldValidate: true, shouldDirty: true })} />
      </Field>
      {edit?.has_password && (
        <CheckField label="Kosongkan kata sandi tersimpan">
          <input type="checkbox" className="size-4 shrink-0 accent-brand" checked={clearPassword}
                 onChange={(e) => { setClearPassword(e.target.checked); setPairError(undefined); }} />
        </CheckField>
      )}
      <Field label="Interval inform berkala (detik)" required error={formState.errors.periodic_inform_interval?.message}>
        <input className={input} inputMode="numeric" {...register("periodic_inform_interval")} />
      </Field>
      <Field label="Mode VLAN" error={formState.errors.vlan_mode?.message}>
        <select className={input} {...register("vlan_mode")}>
          <option value="management">Manajemen (iphost 2)</option>
          <option value="internet">Internet (iphost 1)</option>
        </select>
      </Field>
      <Field label="VLAN manajemen" error={formState.errors.mgmt_vlan?.message}>
        <input className={input} inputMode="numeric" placeholder="Contoh: 99" {...register("mgmt_vlan")} />
      </Field>
      <Field label="Prioritas VLAN" error={formState.errors.mgmt_priority?.message}>
        <input className={input} inputMode="numeric" {...register("mgmt_priority")} />
      </Field>
      <Field label="Profil bawaan" error={formState.errors.is_default?.message}>
        <select className={input} {...register("is_default")}>
          <option value="false">Tidak</option>
          <option value="true">Ya</option>
        </select>
      </Field>
      <Field label="Aktif" error={formState.errors.is_active?.message}>
        <select className={input} {...register("is_active")}>
          <option value="true">Ya</option>
          <option value="false">Tidak</option>
        </select>
      </Field>
      <Field label="Keterangan" error={formState.errors.description?.message}>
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

  /* Perangkat dan kesalahan terpaginasi di sisi klien (pola Daftar ONU
     dan Graph Data): endpoint mengembalikan daftar penuh (88 perangkat
     dan 49 kesalahan pada tangkapan putaran 65) dan merender semuanya
     membuat halaman setinggi 7.500px desktop sehingga tabel kesalahan
     terkubur di bawah daftar perangkat. Halaman dijepit ke rentang sah
     supaya penyegaran berkala yang menyusutkan daftar tidak menyisakan
     halaman kosong. */
  const DEVICES_PER_PAGE = 25;
  const FAULTS_PER_PAGE = 10;
  const [devPage, setDevPage] = useState(1);
  const [faultPage, setFaultPage] = useState(1);
  const devTotal = devices.data?.length ?? 0;
  const devPages = Math.max(1, Math.ceil(devTotal / DEVICES_PER_PAGE));
  const devPageNow = Math.min(devPage, devPages);
  const devicesPaged = {
    ...devices,
    data: devices.data ? devices.data.slice((devPageNow - 1) * DEVICES_PER_PAGE, devPageNow * DEVICES_PER_PAGE) : devices.data,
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
    mutationFn: (url: string) => api("/api/settings/tr069/settings", {
      method: "PUT", json: { cwmp_url: url },
    }),
    onSuccess: () => {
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
                 meta="GenieACS: profil, perangkat terdaftar, dan kesalahan">
        {canWrite && (
          <Button variant="primary" data-add-profile onClick={() => setDrawer({ edit: null })}>
            <Plus size={14} /> Tambah profil
          </Button>
        )}
      </PageTitle>

      {/* gap-y lebih lega di mobile: StatCard pipih tanpa bantalan
          (putaran 57), jadi jarak antar baris KPI datang dari grid. */}
      <div className="mb-5 grid grid-cols-2 gap-x-4 gap-y-6 lg:grid-cols-4 lg:gap-4">
        {/* Nilai kata tanpa mono (mono hanya angka/identifier) dan
            konteks pendek di dasar kartu: tanpa konteks, dua kartu
            status menyisakan ruang kosong menggantung di bawah
            nilainya sementara kartu angka sebelahnya berkonteks
            (tangkapan putaran 54). */}
        <StatCard label="CWMP · 7547" value={s ? (s.services.cwmp?.status === "running" ? "Aktif" : "Mati") : "—"} tone={svcTone("cwmp")} mono={false} context="inform ONU ke ACS" />
        <StatCard label="NBI · 7559" value={s ? (s.nbi_ok ? "Aktif" : "Mati") : "—"} tone={svcTone("nbi")} mono={false} context="API server GenieACS" />
        <StatCard label="Perangkat ACS" value={s ? nf.format(s.device_count) : "—"}
                  context={s ? <><span className="font-mono-num">{nf.format(s.online_24h)}</span> aktif 24 jam</> : undefined} />
        {/* Kesalahan adalah hitungan ACS seluruh perangkat, bukan
            milik ONU TR-069 di kartu ini: disebut ACS supaya tidak
            terbaca sebagai kesalahan 10 ONU tersebut. */}
        <StatCard label="ONU TR-069" value={s ? nf.format(s.tr069_onu_count) : "—"}
                  context={s ? <><span className="font-mono-num">{nf.format(s.faults_count)}</span> kesalahan ACS tercatat</> : undefined} />
      </div>

      {/* Status ACS gagal dimuat tidak boleh terbaca sebagai ACS kosong:
          isian mati sampai status terbaca dan galatnya dinyatakan.
          Penyegaran gagal dengan data lama tampil sebagai banner basi,
          bukan diam-diam memakai angka lama. */}
      <InlineSettingCard
        title="Pengaturan ACS"
        label="URL CWMP untuk ONU"
        value={cwmpUrl ?? s?.cwmp_url ?? ""}
        onChange={setCwmpUrl}
        placeholder="http://acs.example:7547"
        disabled={!canWrite || !s}
        canWrite={canWrite}
        saveDisabled={!s || cwmpUrl === null || cwmpUrl.trim() === "" || cwmpUrl === s?.cwmp_url}
        saveReason={!s ? "Status ACS belum terbaca, pengaturan belum dapat disimpan."
          : cwmpUrl !== null && cwmpUrl.trim() === "" ? "URL CWMP tidak boleh kosong."
          : "Belum ada perubahan untuk disimpan."}
        busy={saveSettings.isPending}
        onSave={() => cwmpUrl && saveSettings.mutate(cwmpUrl.trim())}
        error={saveSettings.error?.message ?? null}
        banner={status.isError && !s ? (
          <p className="mb-3 flex flex-wrap items-center gap-2 text-sm text-down" role="alert">
            Status ACS gagal dimuat: {status.error.message}
            <Button size="sm" variant="quiet" aria-label="Coba lagi memuat status ACS" onClick={() => status.refetch()} busy={status.isFetching}>Coba lagi</Button>
          </p>
        ) : status.isError && s ? (
          <StaleBanner onRetry={() => status.refetch()} busy={status.isFetching} />
        ) : undefined}
        note={(
          <p className="mt-2 text-sm text-muted">
            NBI hanya diakses server ({s?.nbi_url ?? "—"}); URL NBI tidak pernah dikirim ke browser.
            {!canWrite && " Pengaturan dan profil TR-069 global hanya bisa diubah Superadmin."}
          </p>
        )}
      />

      <SectionHeader title="Profil TR-069" className="mb-3" />
      <TableCard
        caption="Daftar profil TR-069"
        query={profiles}
        /* Kolom VLAN hanya tampil bila ada profil yang mengisinya:
           kolom strip penuh terbaca belum selesai dan memakan ruang
           napas (pola kolom Tx/Suhu Port PON). VLAN tetap bisa diisi
           lewat drawer Ubah/Tambah profil. */
        columns={(profiles.data ?? []).some((p) => p.mgmt_vlan !== null) ? [
          { label: "Nama", className: "w-[18%]" },
          { label: "URL ACS", className: "w-[30%]" },
          { label: "VLAN", className: "w-[14%] text-right" },
          { label: "Mode", className: "w-[14%]" },
          { label: "Status", className: "w-[12%]" },
          { label: "Aksi", className: "w-[12%] text-right" },
        ] : [
          { label: "Nama", className: "w-[22%]" },
          { label: "URL ACS", className: "w-[34%]" },
          { label: "Mode", className: "w-[16%]" },
          { label: "Status", className: "w-[14%]" },
          { label: "Aksi", className: "w-[14%] text-right" },
        ]}
        empty="Belum ada profil TR-069."
        emptyAction={canWrite ? <Button variant="primary" data-add-profile onClick={() => setDrawer({ edit: null })}><Plus size={14} /> Tambah profil</Button> : undefined}
        loadingText="Memuat profil TR-069"
        row={(p: Tr069Profile) => (
          <tr key={p.id}>
            <td className="font-medium">{p.name}{p.is_default && <span className="ml-2"><TonePill tone="brand">Bawaan</TonePill></span>}</td>
            <td className="font-mono-num text-sm break-all">{p.acs_url}</td>
            {(profiles.data ?? []).some((x) => x.mgmt_vlan !== null) && (
              <td className="text-right font-mono-num">{p.mgmt_vlan ?? "—"}</td>
            )}
            <td>{p.vlan_mode === "management" ? "Manajemen" : "Internet"}</td>
            <td><TonePill tone={p.is_active ? "up" : "idle"}>{p.is_active ? "Aktif" : "Nonaktif"}</TonePill></td>
            <td>
              {canWrite ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Ubah ${p.name}`} onClick={() => setDrawer({ edit: p })}>Ubah</Button>
                  <Button size="sm" variant="dangerQuiet" aria-label={`Hapus ${p.name}`} onClick={() => setDel(p)}>Hapus</Button>
                </div>
              ) : "—"}
            </td>
          </tr>
        )}
        card={(p: Tr069Profile) => (
          <MobileCard key={p.id}>
            <div className="flex items-center justify-between gap-2">
              <span className="min-w-0 font-medium break-words">{p.name}</span>
              <TonePill tone={p.is_active ? "up" : "idle"}>{p.is_active ? "Aktif" : "Nonaktif"}</TonePill>
            </div>
            <p className="font-mono-num mt-1 text-xs break-all text-muted">{p.acs_url}</p>
            <p className="mt-1 text-xs text-muted">
              {p.mgmt_vlan !== null ? <>VLAN {p.mgmt_vlan} · </> : null}{p.vlan_mode === "management" ? "Manajemen" : "Internet"}
              {p.is_default ? " · Bawaan" : ""}
            </p>
            {canWrite && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah ${p.name}`} onClick={() => setDrawer({ edit: p })}>Ubah</Button>
                <Button size="sm" variant="danger" className="w-full" aria-label={`Hapus ${p.name}`} onClick={() => setDel(p)}>Hapus</Button>
              </div>
            )}
          </MobileCard>
        )}
      />

      <SectionHeader title="Perangkat di GenieACS" className="mt-6 mb-3" />
      {/* Kartu mobile terpaginasi 12 di dalam halaman 25: 25 kartu
          perangkat membuat halaman mobile setinggi 6.416px (probe
          putaran 71) dan mengubur tabel Kesalahan di bawahnya. Tabel
          desktop tetap 25 per halaman. */}
      <TableCard
        caption="Daftar perangkat di GenieACS"
        key={devPageNow}
        cardPageSize={12}
        query={devicesPaged}
        columns={[
          { label: "Nomor seri", className: "w-[20%]" },
          { label: "Model", className: "w-[18%]" },
          { label: "Inform terakhir", className: "w-[18%]" },
          { label: "ONU Nexfiber", className: "w-[26%]" },
          { label: "Metode", className: "w-[18%]" },
        ]}
        empty="Tidak ada perangkat di GenieACS."
        loadingText="Memuat perangkat GenieACS"
        row={(d: Tr069DeviceRow) => (
          <tr key={d.device_id}>
            <td className="font-mono-num break-all">{d.serial_number ?? d.device_id}</td>
            <td>{d.model ?? d.manufacturer ?? "—"}</td>
            {/* Waktu persis terlihat, relatifnya di title: pola yang
                sama dengan tabel Kesalahan di bawah dan sel tanggal
                UserManagement (putaran 68). Relatif saja menyembunyikan
                jam inform terakhir dari operator yang menelusuri ONU
                yang berhenti inform. */}
            <td className="font-mono-num whitespace-nowrap"><span title={fmtAgo(d.last_inform)}>{fmtDateTime(d.last_inform)}</span></td>
            <td>
              {/* Area klik tautan diperluas pola DRow (-my-2.5 py-2.5):
                  tautan teks polos hanya setinggi baris teks. min-h-10
                  menggenapkan kotak klik ke 40px setoken sm (leading +
                  padding saja 39px, kelas cacat yang sama dengan
                  tautan OLT/ONU Detail ONU putaran 69). */}
              {d.onu_id ? (
                <Link className="-my-2.5 inline-flex min-h-10 items-center py-2.5 break-words text-brand-text hover:underline" to={`/onu/${d.onu_id}`}>
                  {d.onu_name?.trim() ? d.onu_name : `ONU ${d.onu_id}`}
                </Link>
              ) : <span className="text-muted">Tidak terpasang</span>}
            </td>
            <td>{d.config_method ? <TonePill tone={d.config_method === "tr069" ? "brand" : "idle"}>{d.config_method === "tr069" ? "TR-069" : "OMCI"}</TonePill> : "—"}</td>
          </tr>
        )}
        card={(d: Tr069DeviceRow) => (
          <MobileCard key={d.device_id}>
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono-num font-medium break-all">{d.serial_number ?? d.device_id}</span>
              {d.config_method && <TonePill tone={d.config_method === "tr069" ? "brand" : "idle"}>{d.config_method === "tr069" ? "TR-069" : "OMCI"}</TonePill>}
            </div>
            <p className="mt-1 text-sm text-muted">{d.model ?? d.manufacturer ?? "—"} · inform <span className="font-mono-num" title={fmtAgo(d.last_inform)}>{fmtDateTime(d.last_inform)}</span></p>
            {d.onu_id ? (
              /* Target sentuh 44px seperti tautan nama kartu Graph
                 Data, bukan baris teks 20px (probe 1810). */
              <Link className="mt-1 inline-flex min-h-11 items-center break-words text-brand-text hover:underline" to={`/onu/${d.onu_id}`}>
                {d.onu_name?.trim() ? d.onu_name : `ONU ${d.onu_id}`}
              </Link>
            ) : (
              /* Keadaan tidak terpasang disebut seperti di tabel
                 desktop: kartu mobile tanpa baris ini terbaca
                 seolah perangkatnya terpasang tanpa nama. */
              <p className="mt-1 text-sm text-muted">Tidak terpasang</p>
            )}
          </MobileCard>
        )}
      />

      {devices.data && (
        <PageFooter from={devTotal === 0 ? 0 : (devPageNow - 1) * DEVICES_PER_PAGE + 1}
                    to={Math.min(devPageNow * DEVICES_PER_PAGE, devTotal)} total={devTotal} unit="perangkat">
          {devPages > 1 && <Pagination page={devPageNow} pages={devPages} onPage={setDevPage} label="Paginasi perangkat GenieACS" />}
        </PageFooter>
      )}

      <SectionHeader title="Kesalahan terakhir" className="mt-6 mb-3" />
      <TableCard
        caption="Daftar kesalahan terakhir"
        query={faultsPaged}
        columns={[
          { label: "Kode", className: "w-[14%]" },
          { label: "Pesan", className: "w-[38%]" },
          { label: "Perangkat", className: "w-[28%]" },
          { label: "Waktu", className: "w-[20%] text-right" },
        ]}
        empty="Tidak ada kesalahan."
        loadingText="Memuat kesalahan"
        row={(f: Tr069Fault) => (
          <tr key={f.id ?? `${f.device_id}-${f.timestamp}`}>
            <td className="font-mono-num">{f.code ?? "—"}</td>
            <td className="break-words">{f.message ?? "—"}</td>
            <td className="font-mono-num text-sm break-all">{f.device_id ?? "—"}</td>
            {/* Waktu persis untuk penelusuran kesalahan, relatifnya di
                title: "3 hari" saja menghilangkan jam kejadiannya. */}
            <td className="font-mono-num whitespace-nowrap text-right"><span title={fmtAgo(f.timestamp)}>{fmtDateTime(f.timestamp)}</span></td>
          </tr>
        )}
        card={(f: Tr069Fault) => (
          <MobileCard key={f.id ?? `${f.device_id}-${f.timestamp}`}>
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono-num font-medium">{f.code ?? "—"}</span>
              <span className="font-mono-num text-sm text-muted" title={fmtAgo(f.timestamp)}>{fmtDateTime(f.timestamp)}</span>
            </div>
            <p className="mt-1 text-sm break-words">{f.message ?? "—"}</p>
            <p className="font-mono-num mt-1 text-sm break-all text-muted">{f.device_id ?? "—"}</p>
          </MobileCard>
        )}
      />
      {faults.data && (
        <PageFooter from={faultTotal === 0 ? 0 : (faultPageNow - 1) * FAULTS_PER_PAGE + 1}
                    to={Math.min(faultPageNow * FAULTS_PER_PAGE, faultTotal)} total={faultTotal} unit="kesalahan">
          {faultPages > 1 && <Pagination page={faultPageNow} pages={faultPages} onPage={setFaultPage} label="Paginasi kesalahan" />}
        </PageFooter>
      )}

      {drawer && (
        <ProfileDrawer
          edit={drawer.edit}
          defaultAcsUrl={s?.cwmp_url ?? ""}
          onClose={() => setDrawer(null)}
        />
      )}
      {del && (
        <Confirm
          title={`Hapus profil ${del.name}?`}
          body="Profil yang masih dipakai ONU aktif tidak bisa dihapus."
          action="Hapus profil"
          onConfirm={() => delMut.mutate(del.id)}
          onClose={() => setDel(null)}
          busy={delMut.isPending}
          error={delMut.error?.message}
        />
      )}
    </div>
  );
}
