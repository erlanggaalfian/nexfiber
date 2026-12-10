import { Check, Copy, MagnifyingGlass, Plus, Users } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { Navigate } from "react-router";
import * as z from "zod";
import { masterName } from "../../lib/formSchemas";
import { NoticeBanner, PageTitle, PairedTime, ROLE_LABEL, fmtAgo, fmtDateTime, nf, pluralUnit, roleLabel } from "../../components/data";
import { Confirm, Field, FieldGroup, FilterStateNote, MetaSegments, MobileCard, MobileCardHead, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, checkboxClass, dashSr, filterInput, filterLabel, focusFirstVisible, input, monoInput, orDashSr, toolbarRow, monoNowrap, monoBreak, monoRight, mutedText, mutedTextXs, strongBreak, errorText, hoverTransition } from "../../components/crud";
import { DrawerShell, ModalShell, PasswordInput } from "../../components/onu/modals/ModalShell";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { ActivePill, TonePill } from "../../components/ui/StatusBadge";
import { api, qs, type Olt, type Role } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { shouldAutoFocus } from "../../lib/desktopFocus";
import { copyText } from "../../lib/clipboard";

/* Hitungan OLT peran User tampil strip: User tidak memiliki OLT
   (aksesnya lewat Admin induk), jadi stripnya berarti tidak
   berlaku, bukan nol dan bukan belum diketahui. Salinan sr-only
   menyebutkannya di kartu mobile dan sel desktop (putaran 208). */
const OLT_NA_USER = dashSr("not applicable for the User role");

export type UserRow = {
  id: number; username: string; full_name: string; role: Role; admin_id: number | null;
  admin_username: string | null; olt_count: number; is_active: boolean;
  must_change_password: boolean; last_login_at: string | null; created_at: string;
};

const baseSchema = z.object({
  username: z.string().min(1, "Required").min(3, "At least 3 characters").max(64, "At most 64 characters").regex(/^[a-zA-Z0-9_.-]+$/, "Only letters, numbers, . _ -"),
  full_name: masterName(255),
  password: z.string().max(128, "At most 128 characters"),
  role: z.enum(["superadmin", "admin", "user"]),
  admin_id: z.string(),
});
type Form = z.infer<typeof baseSchema>;

// Syarat yang bergantung konteks masuk skema lewat superRefine supaya
// galatnya tampil pada submit yang sama dengan galat isian lain:
// password wajib saat buat (kosong hanya sah saat ubah), Admin induk
// wajib untuk peran Pengguna yang dibuat Superadmin.
const makeSchema = (isCreate: boolean, isSuper: boolean) =>
  baseSchema.superRefine((f, ctx) => {
    if (isCreate && !f.password)
      ctx.addIssue({ code: "custom", path: ["password"], message: "Required" });
    if (isSuper && f.role === "user" && !f.admin_id)
      ctx.addIssue({ code: "custom", path: ["admin_id"], message: "Select a parent Admin" });
  });

const useUsers = (role: string, enabled: boolean) =>
  useQuery({ queryKey: ["users", role], queryFn: () => api<UserRow[]>(`/api/users${qs({ role })}`), enabled });

/** PRD 3.4.9 add/edit. Role options follow PRD 3.7: Superadmin may create any role,
 *  an Admin may create Admin/User (its Users land under itself). Changing the role of an
 *  existing user stays Superadmin-only. */
function UserDrawer({ edit, childCount, activeSuperadmins, guardsUnverified, onClose }: { edit: UserRow | null; childCount: number; activeSuperadmins: number; guardsUnverified?: boolean; onClose: () => void }) {
  const { me } = useAuth();
  const qc = useQueryClient();
  const isSuper = me.role === "superadmin";
  const mayPickRole = isSuper || !edit;
  /* Password SENDIRI hanya diganti lewat halaman Ubah password
     (memverifikasi password lama); backend menolaknya di PATCH ini,
     jadi isiannya tidak ditawarkan untuk akun sendiri. */
  const isSelf = !!edit && edit.id === me.id;
  const admins = useQuery({
    queryKey: ["users", "admin"],
    queryFn: () => api<UserRow[]>("/api/users?role=admin"),
    enabled: isSuper,
  });
  /* Duplikat username ditolak constraint unik backend (huruf
     kecil, baris aktif): daftar pengguna terlihat cukup untuk
     menahannya di isiannya saat buat, bukan konflik umum
     sesudah kirim. Username di luar daftar terlihat tetap
     dijaga backend (putaran 268). */
  const allUsers = useQuery({
    queryKey: ["users"],
    queryFn: () => api<UserRow[]>("/api/users"),
    enabled: !edit,
  });
  const schema = useMemo(() => makeSchema(!edit, isSuper), [edit, isSuper]);
  const { register, handleSubmit, watch, setValue, formState } = useForm<Form>({
    resolver: zodResolver(schema),
    mode: "onTouched",
    defaultValues: {
      username: edit?.username ?? "",
      full_name: edit?.full_name ?? "",
      password: "",
      role: edit?.role ?? "user",
      admin_id: edit?.admin_id ? String(edit.admin_id) : "",
    },
  });
  // Checklist OLT = tabel olt_access, satu-satunya tempat akses OLT diatur (Superadmin
  // saja, PRD 3.7). Role "user" tidak punya baris sendiri: aksesnya ikut Admin induknya.
  const olts = useQuery({
    queryKey: ["olts"],
    queryFn: () => api<Olt[]>("/api/olts"),
    enabled: isSuper,
  });
  const access = useQuery({
    queryKey: ["users", "olt-access", edit?.id],
    queryFn: () => api<{ olt_ids: number[] }>(`/api/users/${edit?.id}/olt-access`),
    enabled: isSuper && !!edit,
  });
  const [picked, setPicked] = useState<number[] | null>(null);
  const oltIds = picked ?? access.data?.olt_ids ?? [];
  const toggleOlt = (id: number) =>
    setPicked(oltIds.includes(id) ? oltIds.filter((x) => x !== id) : [...oltIds, id]);

  const save = useMutation({
    mutationFn: async (f: Form) => {
      const body: Record<string, unknown> = { full_name: f.full_name, role: f.role };
      if (f.password && !isSelf) body.password = f.password;
      if (isSuper && f.role === "user") body.admin_id = Number(f.admin_id) || null;
      if (!isSuper) delete body.role;
      // PENYIMPANGAN dari instruksi literal "hapus role di POST bila bukan
      // Superadmin", dengan alasan: UserCreate.role wajib diisi dan Admin
      // memang boleh membuat Admin/User (PRD 3.7) — menghapus role sepenuhnya
      // membuat POST Admin selalu 422. Bug sebenarnya adalah `role: f.role`
      // lama yang menimpa penghapusan di body, sehingga nilai superadmin
      // yang diselundupkan ikut terkirim. Perilaku sekarang: PATCH tetap
      // tanpa role untuk non-Superadmin (mengubah peran memang Superadmin
      // saja); POST mengembalikan role HANYA bila admin/user (yang memang
      // boleh dibuat Admin), dan TIDAK mengembalikan superadmin — jadi
      // percobaan eskalasi lewat POST tidak lagi terkirim, sementara
      // pembuatan Admin/User oleh Admin tetap jalan. Backend _may_set_role
      // tetap menjadi penegak terakhir.
      /* Username disimpan backend dalam huruf kecil (strip +
         lowercase): kirim bentuk kanonisnya supaya nilai yang
         terkirim sama dengan yang tersimpan, bukan huruf besar
         ketikan yang diam-diam berubah sesudah simpan
         (putaran 270). */
      const postBody: Record<string, unknown> = { ...body, username: f.username.trim().toLowerCase(), password: f.password };
      if (!isSuper && (f.role === "admin" || f.role === "user")) postBody.role = f.role;
      const saved = edit
        ? await api<UserRow>(`/api/users/${edit.id}`, { method: "PATCH", json: body })
        : await api<UserRow>("/api/users", { method: "POST", json: postBody });
      if (isSuper && f.role !== "user" && picked) {
        await api<{ olt_ids: number[] }>(`/api/users/${saved.id}/olt-access`, {
          method: "PUT",
          json: { olt_ids: picked },
        });
      }
      return saved;
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["users"] });
      onClose();
    },
  });
  /* Galat simpan lama dibersihkan saat isian berubah: galat di
     kaki drawer tidak boleh terbaca sebagai penilaian atas nilai
     yang baru dikoreksi (pola drawer profil TR-069 putaran 125,
     disapu ke drawer rute fokus putaran 128). Centang OLT ikut
     membersihkan karena ia bagian dari kiriman yang sama. */
  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    const sub = watch(() => { if (saveRef.current.isError) saveRef.current.reset(); });
    return () => sub.unsubscribe();
  }, [watch]);
  useEffect(() => { if (saveRef.current.isError) saveRef.current.reset(); }, [picked]);
  const role = watch("role");
  const adminId = watch("admin_id");
  /* Penjaga demote backend, sejajar penjaga nonaktif/hapus di daftar:
     Superadmin terakhir tidak bisa didemote, dan demote ke User ditolak
     bila masih memiliki OLT atau punya User di bawahnya. Nyatakan di
     isian Peran dan matikan Simpan selama terhalang, bukan menunggu
     penolakan sesudah kirim. */
  const demoteBlock = !edit ? undefined
    : guardsUnverified && role !== edit.role
      ? "Role guards could not be verified because the full user list failed to load. Retry loading it before changing this role."
      : edit.role === "superadmin" && role !== "superadmin" && activeSuperadmins <= 1
      ? "The last active Superadmin cannot be demoted. Create another active Superadmin first."
      : role === "user" && edit.role !== "user" && edit.olt_count > 0
        ? `This user still owns ${nf.format(edit.olt_count)} ${pluralUnit("OLT", edit.olt_count)}. Move or delete ${edit.olt_count === 1 ? "it" : "them"} first before demoting the role to User.`
        : role === "user" && edit.role !== "user" && childCount > 0
          ? `This user still has ${nf.format(childCount)} ${pluralUnit("User", childCount)} under them. Delete or move them first before demoting the role to User.`
          /* Promosi Admin beranak ke Superadmin ditolak backend
             sejajar demote ke User: anak tetap menunjuk induk
             berperan Superadmin dan scope-nya ikut membuka OLT
             Superadmin itu. Promosi lama terkirim menjadi
             konflik umum sesudah kirim (putaran 270). */
          : role === "superadmin" && edit.role === "admin" && childCount > 0
            ? `This Admin still has ${nf.format(childCount)} ${pluralUnit("User", childCount)} under them. Delete or move them first before promoting the role to Superadmin.`
            : undefined;
  /* Induk Admin wajib Admin aktif dan bukan akun itu sendiri
     (backend _parent_id): opsi Admin nonaktif dan akun sendiri saat
     demote lama ditawarkan apa adanya lalu ditolak sesudah kirim.
     Opsi nonaktif kini mati berlabel, akun sendiri tidak ditawarkan,
     dan pilihan tersimpan yang tidak lagi sah menahan Simpan
     (putaran 266). */
  const parentOptions = (admins.data ?? []).filter((a) => a.id !== edit?.id);
  const selectedParent = parentOptions.find((a) => String(a.id) === adminId);
  const parentError = isSuper && role === "user" && adminId !== "" && admins.isSuccess
    ? edit && adminId === String(edit.id)
      ? "A user cannot be their own parent Admin. Select another Admin."
      : !selectedParent
        ? "The selected parent Admin is no longer available. Select another Admin."
        : !selectedParent.is_active
          ? "The selected parent Admin is inactive. Select an active Admin."
          : undefined
    : undefined;
  const usernameError = !edit && allUsers.isSuccess
    && watch("username").trim().toLowerCase() !== ""
    && (allUsers.data ?? []).some((u) => u.username === watch("username").trim().toLowerCase())
    ? "This username is already in use. Choose another username."
    : undefined;
  /* Batas daftar akses backend 200 id (OltAccessBody.olt_ids):
     centang ke-201 lama terkirim menjadi 422 sesudah PATCH
     pengguna ikut tersimpan, jadi simpan separuh gagal tanpa
     sebab di daftar centangnya (putaran 272). */
  const accessCapError = oltIds.length > 200
    ? `At most 200 OLTs can be assigned. ${oltIds.length} are checked; uncheck ${oltIds.length - 200} first.`
    : undefined;
  /* Penerima akses harus Admin/Superadmin aktif di backend:
     mengubah centang pengguna nonaktif lama terkirim menjadi
     galat sesudah PATCH tersimpan (simpan parsial). Daftar
     centangnya mati berlabel dan perubahan yang sudah terlanjur
     menahan Simpan (putaran 272). */
  const accessInactive = !!edit && !edit.is_active;
  const accessInactiveError = accessInactive && picked !== null
    && JSON.stringify([...picked].sort((a, b) => a - b)) !== JSON.stringify([...(access.data?.olt_ids ?? [])].sort((a, b) => a - b))
    ? "This user is inactive, so their OLT access cannot be changed. Enable this user first, or undo the access changes."
    : undefined;
  /* Id yatim tercentang ditolak backend 404 sesudah PATCH
     tersimpan: perubahan centang apa pun menahan Simpan sampai
     id yatim dilepas (putaran 272). Tanpa perubahan centang
     tidak ada PUT terkirim, jadi tidak ditahan. */
  const orphanIds = olts.isSuccess ? oltIds.filter((id) => !(olts.data ?? []).some((o) => o.id === id)) : [];
  const orphanError = picked !== null && orphanIds.length > 0
    ? `${orphanIds.length} checked ${pluralUnit("OLT", orphanIds.length)} ${orphanIds.length === 1 ? "is" : "are"} no longer available. Uncheck ${orphanIds.length === 1 ? "it" : "them"} first.`
    : undefined;
  const accessError = accessCapError ?? accessInactiveError ?? orphanError;

  return (
    <DrawerShell
      title={edit ? `Edit ${edit.username}` : "Add user"}
      dirty={formState.isDirty || picked !== null}
      /* Akses OLT pengguna yang diubah gagal dimuat: Simpan mati supaya
         daftar akses yang tidak lengkap tidak menimpa akses tersimpan. */
      disabled={(edit ? !(formState.isDirty || picked !== null) : false)
        || (!!edit && access.isError) || !!demoteBlock || !!parentError || !!usernameError || !!accessError}
      disabledReason={demoteBlock ?? parentError ?? usernameError ?? accessError
        ?? (edit && access.isError
          ? "This user's OLT access failed to load, so Save is disabled to keep the saved access from being overwritten by an incomplete list."
          : undefined)}
      onClose={onClose}
      onSubmit={() => void handleSubmit((f) => save.mutate(f))()}
      busy={save.isPending}
      error={save.isError ? save.error.message : undefined}
    >
              {!edit && (
                <Field label="Username" required error={formState.errors.username?.message ?? usernameError}>
                  <input className={monoInput} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} placeholder="Example: operator1" {...register("username")} />
                </Field>
              )}
              <Field label="Name" required error={formState.errors.full_name?.message}>
                <input className={input} autoComplete="off" placeholder="Example: Operator One" {...register("full_name")} />
              </Field>
              {isSelf ? (
                <p className={`mb-3.5 ${mutedText}`}>
                  Your own account password is changed on the Change Password page.
                </p>
              ) : (
                /* Batas 128 dinyatakan di muka seperti Setup dan
                   ganti password (putaran 253): galat sesudah
                   kirim saja membuat operator menebak batasnya
                   (putaran 254). */
                <Field
                  label={edit ? "New password (leave blank to keep unchanged)" : "Password"}
                  required={!edit}
                  error={formState.errors.password?.message}
                  hint="At most 128 characters."
                >
                  <PasswordInput label="Password" value={watch("password") ?? ""}
                                 onChange={(v) => setValue("password", v, { shouldValidate: true, shouldDirty: true })} />
                </Field>
              )}
              {mayPickRole && (
                <Field label="Role" error={formState.errors.role?.message ?? demoteBlock}
                       hint={edit && role === "user" && edit.role !== "user" && (access.data?.olt_ids.length ?? 0) > 0
                         ? "Shared OLT access will be removed when this user is demoted to User." : undefined}>
                  <select className={input} {...register("role")}>
                    {/* Nilai peran tersimpan di luar opsi tampil
                        sebagai opsi cadangan: tanpa ini select
                        mengaku opsi pertama padahal nilai
                        formulirnya lain (putaran 272). */}
                    {role && !["user", "admin", "superadmin"].includes(role) && (
                      <option value={role}>{role} (saved)</option>
                    )}
                    {role === "superadmin" && !isSuper && (
                      <option value="superadmin">{ROLE_LABEL.superadmin}</option>
                    )}
                    <option value="user">{ROLE_LABEL.user}</option>
                    <option value="admin">{ROLE_LABEL.admin}</option>
                    {isSuper && <option value="superadmin">{ROLE_LABEL.superadmin}</option>}
                  </select>
                </Field>
              )}
              {isSuper && role === "user" && (
                <Field label="Parent Admin" required error={formState.errors.admin_id?.message ?? parentError}>
                  {/* Select selalu tampil setinggi field (pola drawer
                      Speed Profile): cabang galat lama mengganti
                      select dengan catatan 28px sehingga drawer
                      menyusut lalu melompat saat daftar tiba, dan
                      nilai tersimpan tidak terlihat selama galat.
                      Admin tersimpan tampil sebagai opsi cadangan
                      dengan label keadaan daftarnya (putaran 126). */}
                  {/* Nota keadaan daftar terhubung ke select-nya
                      (putaran 204, pola Graph Data putaran 203):
                      tanpa ini sebab pilihan Admin kosong hanya
                      diumumkan sekali saat nota muncul. */}
                  <select className={input} aria-describedby={admins.isPending || admins.isError ? "user-admin-note" : undefined} {...register("admin_id")}>
                    <option value="">Select an Admin…</option>
                    {/* Cadangan dari nilai terkini formulir: Admin
                        pilihan operator yang hilang dari daftar
                        (terhapus selagi drawer terbuka) tetap tampil
                        berlabel keadaannya, bukan hanya Admin awal
                        edit (putaran 258). */}
                    {adminId && !parentOptions.some((a) => String(a.id) === adminId) && (
                      <option value={adminId}>
                        {admins.isPending
                          ? `Loading Admin (id ${adminId})`
                          : edit && adminId === String(edit.id)
                            ? `${edit.username} (own account)`
                            : admins.isError
                              ? `Saved Admin (id ${adminId})`
                              : `Admin unavailable (id ${adminId})`}
                      </option>
                    )}
                    {parentOptions.map((a) => (
                      <option key={a.id} value={a.id} disabled={!a.is_active}>{a.username}{a.is_active ? "" : " (inactive)"}</option>
                    ))}
                  </select>
                  <FilterStateNote id="user-admin-note" loading={admins.isPending} error={admins.isError ? admins.error.message : undefined}
                                   onRetry={() => admins.refetch()} retryBusy={admins.isFetching} label="Admin" />
                </Field>
              )}
              {/* Petunjuk kepemilikan lewat prop hint FieldGroup
                  (terhubung ke fieldset, putaran 204), hanya saat
                  daftar centangnya tampil: saat daftar kosong atau
                  gagal petunjuk itu tidak menilai apa pun. */}
              {isSuper && role !== "user" && (
                <FieldGroup label="Managed OLTs"
                            error={accessError}
                            hint={accessInactive
                              ? "This user is inactive. Enable this user first to change their OLT access."
                              : !olts.isError && !access.isError && !olts.isPending && !(edit && access.isPending) && (olts.data ?? []).length > 0
                                ? "OLTs owned by this user can still be managed even when unchecked." : undefined}>
                  {olts.isError ? (
                    <FilterStateNote error="Failed to load the OLT list." onRetry={() => olts.refetch()} retryBusy={olts.isFetching} label="OLT" />
                  ) : access.isError ? (
                    <FilterStateNote error="Failed to load this user's OLT access." onRetry={() => access.refetch()} retryBusy={access.isFetching} label="OLT access" />
                  ) : olts.isPending || (!!edit && access.isPending) ? (
                    /* Query akses hanya aktif saat ubah; query nonaktif
                       berstatus pending selamanya di React Query, jadi
                       tanpa penjaga edit daftar centang OLT saat buat
                       pengguna macet di "Memuat OLT…" dan akses OLT
                       pengguna baru tidak pernah bisa dipilih
                       (putaran 126). */
                    /* Kotak yang sama dengan FilterStateNote di cabang
                       galat di atas (mt-1.5 text-sm sejak putaran 177):
                       keadaan memuat dan kosong tidak boleh bergeser
                       ukuran saat berganti ke keadaan galat di tempat
                       yang sama. */
                    <p className={`mt-1.5 ${mutedText}`} role="status">Loading OLTs…</p>
                  ) : (olts.data ?? []).length === 0 ? (
                    <p className={`mt-1.5 ${mutedText}`}>No OLTs registered yet.</p>
                  ) : (
                    <div className="max-h-56 overflow-y-auto overscroll-contain rounded-md border border-subtle p-1.5">
                      {/* overscroll-contain setoken daftar opsi popover
                          MultiFilter: gulir daftar ini yang mentok tidak
                          merambat menggerakkan badan drawer di belakangnya
                          (putaran 222). */}
                      {(olts.data ?? []).map((o) => (
                        /* text-sm setoken baris centang lain
                           (CheckField, VlanMulti, opsi MultiFilter):
                           tanpa ukuran, nama OLT warisan 14px
                           satu-satunya label centang yang lebih
                           besar dari saudaranya (putaran 176). */
                        <label
                          key={o.id}
                          className={`flex min-h-11 cursor-pointer items-center gap-2.5 rounded-sm px-2 py-1.5 text-sm ${hoverTransition} motion-reduce:transition-none hover:bg-sunken active:scale-[0.99]`}
                        >
                          <input
                            type="checkbox"
                            className={checkboxClass}
                            checked={oltIds.includes(o.id)}
                            /* Centang baru mati pada batas 200 backend;
                               melepas centang tetap bisa (putaran 272).
                               Seluruh daftar mati untuk pengguna
                               nonaktif: backend menolak penerima
                               akses nonaktif. */
                            disabled={accessInactive || (!oltIds.includes(o.id) && oltIds.length >= 200)}
                            onChange={() => toggleOlt(o.id)}
                          />
                          <span className="min-w-0 break-words">{o.name}</span>
                          <span className={`ml-auto shrink-0 font-mono-num ${mutedTextXs}`}>{o.host}</span>
                        </label>
                      ))}
                      {/* Akses tersimpan ke OLT yang sudah tidak ada di
                          daftar tetap tampil tercentang berlabel
                          keadaannya: id yatim lama tidak terlihat tetapi
                          ikut terkirim pada centang pertama berikutnya
                          (putaran 262). */}
                      {oltIds.filter((id) => !(olts.data ?? []).some((o) => o.id === id)).map((id) => (
                        <label
                          key={id}
                          className={`flex min-h-11 cursor-pointer items-center gap-2.5 rounded-sm px-2 py-1.5 text-sm ${hoverTransition} motion-reduce:transition-none hover:bg-sunken active:scale-[0.99]`}
                        >
                          <input
                            type="checkbox"
                            className={checkboxClass}
                            checked
                            disabled={accessInactive}
                            onChange={() => toggleOlt(id)}
                          />
                          <span className="min-w-0 break-words">OLT unavailable (id {id})</span>
                        </label>
                      ))}
                    </div>
                  )}
                </FieldGroup>
              )}
    </DrawerShell>
  );
}

/* Dialog konfirmasi memakai Confirm bersama dari crud.tsx; komponen
   lokal lama hanya membungkus ConfirmShell yang sama dengan default
   danger berbeda. Atur ulang password bukan aksi destruktif, jadi
   danger={false} ditulis eksplisit di pemanggilnya. */

export function UserManagement() {
  const { me, isManager } = useAuth();
  const qc = useQueryClient();
  const [role, setRole] = useState("");
  const [q, setQ] = useState("");
  const [drawer, setDrawer] = useState<{ edit: UserRow | null } | null>(null);
  const [off, setOff] = useState<UserRow | null>(null);
  const [del, setDel] = useState<UserRow | null>(null);
  const [reset, setReset] = useState<UserRow | null>(null);
  /* Password sementara membawa nama penggunanya: judul dialog
     menyebut pemiliknya, dan fokus sesudah dialog tutup kembali ke
     tombol Atur ulang baris itu, bukan jatuh ke body karena dialog
     konfirmasi sebelumnya sudah lepas. */
  const [temp, setTemp] = useState<{ password: string; username: string } | null>(null);
  const [tempCopied, setTempCopied] = useState(false);
  const [tempCopyFailed, setTempCopyFailed] = useState(false);
  const users = useUsers(role, isManager);
  /* Daftar tanpa filter peran untuk menghitung penjaga nonaktif/hapus
     dan demote (anak per admin_id, Superadmin aktif): daftar terfilter
     peran menyembunyikan baris yang justru menentukan halangannya.
     Saat filter peran kosong queryKey-nya sama dengan users, jadi
     tidak ada muat ganda. */
  const allUsers = useUsers("", isManager);

  const invalidate = () => qc.invalidateQueries({ queryKey: ["users"] });
  const setActive = useMutation({
    mutationFn: ({ u, is_active }: { u: UserRow; is_active: boolean }) =>
      api<UserRow>(`/api/users/${u.id}`, { method: "PATCH", json: { is_active } }),
    onSuccess: (_data, vars) => {
      invalidate(); setOff(null);
      /* Baris berganti tombol (Aktifkan menjadi Nonaktifkan atau
         sebaliknya) dan dialog Nonaktifkan menutup ke tombol yang
         sudah tidak ada: fokus ke tombol lawan baris yang sama. */
      requestAnimationFrame(() => focusFirstVisible(
        `[aria-label="${vars.is_active ? "Disable" : "Enable"} ${vars.u.username}"]`));
    },
  });
  const remove = useMutation({
    mutationFn: (u: UserRow) => api<void>(`/api/users/${u.id}`, { method: "DELETE" }),
    onSuccess: () => {
      invalidate(); setDel(null);
      /* Baris terhapus membawa tombol Hapusnya: fokus ke Tambah
         pengguna yang selalu ada. */
      requestAnimationFrame(() => focusFirstVisible("[data-add-user]"));
    },
  });
  const resetPw = useMutation({
    mutationFn: (u: UserRow) => api<{ password: string }>(`/api/users/${u.id}/reset-password`, { method: "POST" }),
    onSuccess: (r, u) => { invalidate(); setReset(null); setTemp({ password: r.password, username: u.username }); },
  });

  const term = q.trim().toLowerCase();
  const rows = (users.data ?? []).filter(
    (u) => !term || u.username.toLowerCase().includes(term) || u.full_name.toLowerCase().includes(term),
  );

  // Daftar pengguna terpaginasi 20 per halaman seperti daftar
  // settings lain; penjaga nonaktif/hapus tetap dihitung dari
  // allRows tanpa filter di bawah, bukan dari halaman ini.
  const PAGE_SIZE = 20;
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [q, role]);
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = rows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

  // Menu already hides this page for role "user"; a typed URL stops here (backend also 403s).
  if (!isManager) return <Navigate to="/" replace />;

  const addButton = (
    <Button variant="fiber" data-add-user onClick={() => setDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add user</Button>
  );
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. Pencarian/filter aktif
   * bukan keadaan kosong sungguhan: tombol judul tetap tampil dan teks
   * kosong menyatakan tidak ada yang cocok, bukan "belum ada". */
  const filtering = term !== "" || role !== "";
  const isEmpty = users.isSuccess && rows.length === 0 && !filtering;
  /* Satu handler Reset filter untuk toolbar dan keadaan kosong;
     fokus kembali ke isian cari karena tombolnya melepas
     dirinya sendiri sesudah daftar terisi lagi. */
  const resetFilters = () => {
    setQ(""); setRole("");
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };
  /* Penjaga backend (_check_deactivable) menolak menonaktifkan/menghapus
     pengguna yang masih memiliki OLT (peran apa pun), masih punya User
     di bawahnya, atau Superadmin aktif terakhir, dengan urutan cek yang
     sama. Ketiganya terhitung dari daftar tanpa filter peran, jadi
     tombolnya terhalang sejak daftar dan dialognya menjelaskan
     halangannya (tooltip tombol disabled tidak pernah tampil, apalagi
     di sentuh); backend tetap penegak terakhir bila datanya berubah
     di antara muat dan klik. */
  const allRows = allUsers.data ?? users.data ?? [];
  const childCount = (id: number) => allRows.filter((r) => r.admin_id === id).length;
  const activeSuperadmins = allRows.filter((r) => r.role === "superadmin" && r.is_active).length;
  const blockFor = (u: UserRow): { reason: string; guidance: string } | undefined => {
    if (u.olt_count > 0)
      return { reason: `Still owns ${nf.format(u.olt_count)} ${pluralUnit("OLT", u.olt_count)}, cannot be disabled or deleted`, guidance: u.olt_count === 1 ? "Move ownership of that OLT first" : "Move ownership of those OLTs first" };
    /* Daftar tanpa filter yang gagal membuat hitungan anak dan
       Superadmin aktif jatuh ke daftar terfilter peran yang
       salah: nonaktif/hapus tertahan sampai terverifikasi
       (putaran 272). */
    if (allUsers.isError)
      return { reason: "User guards could not be verified, cannot be disabled or deleted yet", guidance: "Retry loading the full user list first" };
    const kids = childCount(u.id);
    if (kids > 0)
      return { reason: `Still has ${nf.format(kids)} ${pluralUnit("User", kids)} under them, cannot be disabled or deleted`, guidance: kids === 1 ? "Delete or move the User under them first" : "Delete or move the Users under them first" };
    if (u.role === "superadmin" && u.is_active && activeSuperadmins <= 1)
      return { reason: "Last active Superadmin, cannot be disabled or deleted", guidance: "Create another active Superadmin first" };
    return undefined;
  };
  const oltBlock = (u: UserRow) => blockFor(u)?.reason;
  /* Mengaktifkan kembali User mensyaratkan induk Admin aktif
     (backend _parent_active): tombol Enable lama mengirimnya lalu
     banner galat umum yang menjawab. Dinilai dari daftar tanpa
     filter yang sama; daftar belum termuat tidak mengarang
     halangan (putaran 266). */
  const enableBlock = (u: UserRow): string | undefined => {
    if (u.role !== "user" || u.admin_id === null || !allUsers.isSuccess) return undefined;
    const parent = allRows.find((r) => r.id === u.admin_id);
    return parent && parent.role === "admin" && parent.is_active
      ? undefined
      : "Parent Admin is not an active Admin; move this User to an active Admin first or activate the parent";
  };
  const offBlock = off ? blockFor(off) : undefined;
  const delBlock = del ? blockFor(del) : undefined;

  return (
    <>
      {/* Subjudul lewat meta PageTitle (putaran 100): paragraf lepas
          lama duduk 20px di bawah baris judul dan mulai dari tepi
          ikon, bukan sejajar teks judul; meta menempel di bawah
          judul seperti Dashboard, TR-069, dan VPN. */}
      <PageTitle title="User Management" icon={<Users size={16} aria-hidden />}
                 meta="Application users, their roles, and the OLTs they may manage.">
        {!isEmpty && addButton}
      </PageTitle>

      {/* items-end: label terlihat di atas select (pola Logs
          putaran 124, disapu putaran 136) membuat pembungkusnya
          lebih tinggi dari isian cari; tepi bawah yang sejajar
          membuat kedua isian sebaris. Select ber-aria-label saja
          tampil anonim sesudah dipilih ("Pengguna" tanpa nama
          kontrolnya). Celah baris bungkus 16px (gap-y-4,
          putaran 192) setoken bilah alat berlabel Logs. */}
      <div className={`${toolbarRow} items-end`}>
        <SearchField value={q} onChange={setQ}
                     placeholder="Search username or name…" ariaLabel="Search username or name" />
        <label className={`${filterLabel} w-full sm:w-auto`}>
          Role
          <select
            value={role}
            onChange={(e) => setRole(e.target.value)}
            aria-label="Filter by role"
            className={filterInput}
          >
            <option value="">All roles</option>
            {me.role === "superadmin" && <option value="superadmin">{ROLE_LABEL.superadmin}</option>}
            {me.role === "superadmin" && <option value="admin">{ROLE_LABEL.admin}</option>}
            <option value="user">{ROLE_LABEL.user}</option>
          </select>
        </label>
        {/* Reset toolbar saat filter aktif dan hasil tidak kosong,
            pola Configured dan Unconfigured (putaran 122). */}
        {filtering && rows.length > 0 && (
          <Button variant="quiet" onClick={resetFilters}>Reset filters</Button>
        )}
      </div>

      {/* Aktifkan berjalan langsung tanpa dialog, jadi galatnya
          tidak punya rumah: galat setActive lama hanya dirender di
          dialog Nonaktifkan, sehingga Aktifkan yang gagal diam
          tanpa kabar (putaran 130). Banner di atas tabel menyebut
          penggunanya, pola banner cek koneksi OLT Management
          (putaran 128); jalur Nonaktifkan tetap berdialog dan
          membuka dialognya mereset mutasi supaya galat Aktifkan
          tidak ikut tampil di sana. */}
      {setActive.isError && setActive.variables?.is_active && (
        <NoticeBanner tone="down" className="mb-6">Failed to enable {setActive.variables.u.username}: {setActive.error.message}</NoticeBanner>
      )}

      <TableCard
        caption="User list"
        tallRows
        /* Kartu mobile pengguna lain terukur 248px (putaran 156,
           blok aksi mt-4 putaran 170; kartu diri sendiri 215px):
           bantalan 42 + judul 22 +
           meta pengguna 28 + meta OLT/login dua baris 44 +
           empat tombol dua baris 112. Skeleton bar mengikuti
           pitch baris asli: grid aksi 2x2 di bawah 2xl 115px
           (88px tombol ber-gap-y-2 putaran 184 + bantalan
           26px + garis 1px), sebaris mulai 2xl 67px. */
        skeletonRowClass="h-[111px] 2xl:h-[63px]"
        cardSkeletonHeight={248}
        query={{ ...users, data: pageRows }}
        loadingText="Loading users…"
        empty={filtering ? "No users match these filters." : "No users yet."}
        emptyIcon={filtering ? <MagnifyingGlass size={22} aria-hidden /> : <Users size={22} aria-hidden />}
        emptyAction={filtering
          ? <Button variant="fiber" onClick={resetFilters}>Reset filters</Button>
          : addButton}
        columns={[
          /* Username 12/11%: kepala "NAMA PENGGUNA" satu baris
             (10% lama membungkusnya dua baris, tangkapan 1840);
             ruangnya dari Nama dan Peran. */
          { label: "Username", className: "w-[12%] whitespace-nowrap 2xl:w-[11%]" }, { label: "Name", className: "w-[10%] 2xl:w-[8%]" },
          /* Peran rata tengah setoken kolom Aktif di tabel yang
             sama dan kolom Metode TR-069: dua kapsul kategori
             sebaris tidak boleh beda rata (putaran 142). */
          { label: "Role", className: "w-[11%] text-center 2xl:w-[9%]" }, { label: "Parent Admin", className: "hidden w-[10%] whitespace-nowrap xl:table-cell 2xl:w-[9%]" },
          { label: "OLT", className: "w-[5%] text-right" }, { label: "Active", className: "w-[10%] text-center 2xl:w-[9%]" },
          // Dua kolom tanggal 13%: tanggal mono Inggris
          // "10 Dec 2026, 00:26" (18 karakter, ±151px teks)
          // butuh ±179px termasuk bantalan sel; 12% lama
          // (±171px di tabel 2xl ±1424px) mematahkannya dua
          // baris sesudah koma di kedua kolom (tangkapan
          // sebelum putaran 250) sementara Logs 16% dan
          // Unconfigured 17% menampilkannya sebaris. 13%
          // memberi ±185px di 2xl dan ±164px di lg (patah
          // sesudah koma PairedTime tetap penjaga di lg).
          // Ruangnya dari Aksi 2xl 25% menjadi 23% (±327px,
          // tetap di atas kebutuhan empat aksinya ±260px).
          // Admin induk tampil mulai xl dan Dibuat mulai 2xl: pada
          // 1024-1279 ruangnya dipakai pill Peran/Aktif dan grid Aksi
          // yang tidak boleh meluber; kedua nilai tetap ada di kartu
          // di bawah lg dan di drawer Ubah.
          { label: "Last login", className: "w-[13%] text-right" }, { label: "Created", className: "hidden w-[13%] text-right 2xl:table-cell" },
          { label: "Actions", className: "w-[19%] text-right 2xl:w-[23%]" },
        ]}
        card={(u) => (
          <MobileCard key={u.id}>
            {/* gap-3: jarak judul ke kapsul 12px, satu bahasa
                kepala kartu mobile rute fokus (putaran 136). */}
            <MobileCardHead title={u.full_name}>
              <ActivePill active={u.is_active} />
            </MobileCardHead>
            {/* Username mono (kode), peran sans (kata): pembungkus
                mono lama ikut memono-kan label peran (putaran 88). */}
            <p className={`${cardMetaFirst} break-words`}>
              <MetaSegments segments={[
                <span className="font-mono-num">{u.username}</span>,
                roleLabel(u.role),
                /* Admin induk berlabel seperti kolom Parent Admin
                   desktop: username kedua polos sesudah username
                   pemilik kartu terbaca dua identitas tanpa
                   hubungan. */
                ...(u.admin_username ? [<span className="whitespace-nowrap">Parent <span className="font-mono-num">{u.admin_username}</span></span>] : []),
              ]} />
            </p>
            {/* Password sementara yang belum diganti dinyatakan:
                operator perlu tahu akun mana yang masih memakai
                password dari Atur ulang. */}
            {/* leading-relaxed setoken meta kartu mobile lain:
                baris peringatan ini membungkus dua baris di
                390px dan leading-snug lama satu-satunya meta
                kartu yang lebih rapat dari saudaranya
                (putaran 172). */}
            {u.must_change_password && (
              <p className="mt-1 text-xs leading-relaxed text-warn">Temporary password, must be changed at next sign-in.</p>
            )}
            {/* Dua baris tetap: satu baris panjang patah tepat sesudah
                pemisah "·" di lebar 390px sehingga tanggal Dibuat yatim
                di baris kedua. */}
            {/* Kata sans, angka dan waktu mono per segmen (putaran 88). */}
            <p className={cardMetaNext}>
              {/* Relatif login ikut terlihat di sentuh seperti kartu
                  Log dan VPN, bukan hanya absolut yang harus dihitung
                  sendiri selisihnya (putaran 94). */}
              <MetaSegments segments={[
                <span className="whitespace-nowrap">OLT {u.role === "user" ? OLT_NA_USER : <span className="font-mono-num">{nf.format(u.olt_count)}</span>}</span>,
                /* Belum pernah login tampil strip bersalinan
                   sr-only "belum tercatat" seperti PairedTime
                   desktop halaman ini (putaran 210). */
                <span className="whitespace-nowrap">Last login {u.last_login_at ? <span className="font-mono-num">{fmtDateTime(u.last_login_at)}</span> : dashSr("not recorded yet")}</span>,
                ...(u.last_login_at ? [<span className={monoNowrap}>{fmtAgo(u.last_login_at)}</span>] : []),
              ]} />
              <span className="block whitespace-nowrap">Created <span className="font-mono-num">{fmtDateTime(u.created_at)}</span></span>
            </p>
            {/* Kartu sentuh: aksi berbingkai (secondary/danger) supaya
                area sentuh 44px terlihat sebagai tombol, bukan teks
                tautan; baris tabel desktop tetap quiet. Grid dua kolom
                (cardActions bersama): empat aksi tersusun 2x2, bukan
                flex-wrap yang menyisakan Hapus yatim di baris kedua.
                Kartu diri sendiri hanya punya Ubah, melebar penuh. */}
            <div className={cardActions}>
              <Button size="sm" variant="secondary" className={`w-full ${u.id === me.id ? "col-span-2" : ""}`} aria-label={`Edit ${u.username}`} onClick={() => setDrawer({ edit: u })}>Edit</Button>
              {u.id !== me.id && (
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Reset password ${u.username}`} onClick={() => setReset(u)}>Reset</Button>
              )}
              {/* Mutasi bersama menonaktifkan Aktifkan semua baris:
                  baris bukan sasaran menyebut sebab tunggunya di
                  nama aksesibel, bukan redup tanpa sebab
                  (putaran 204, pola Refresh semua putaran 203). */}
              {u.id !== me.id && (u.is_active ? (
                <Button size="sm" variant="secondary" className="w-full" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Disable ${u.username} (${oltBlock(u)})` : `Disable ${u.username}`} onClick={() => { setActive.reset(); setOff(u); }}>Disable</Button>
              ) : (
                <Button size="sm" variant="secondary" className="w-full" blocked={!!enableBlock(u)} title={enableBlock(u)} aria-label={enableBlock(u) ? `Enable ${u.username} (${enableBlock(u)})` : setActive.isPending && setActive.variables?.u.id !== u.id ? `Enable ${u.username} (waiting for another user change to finish)` : `Enable ${u.username}`} disabled={setActive.isPending} busy={setActive.isPending && setActive.variables?.u.id === u.id} onClick={() => { if (enableBlock(u)) return; setActive.mutate({ u, is_active: true }); }}>Enable</Button>
              ))}
              {u.id !== me.id && (
                <Button size="sm" variant="danger" className="w-full" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Delete ${u.username} (${oltBlock(u)})` : `Delete ${u.username}`} onClick={() => setDel(u)}>Delete</Button>
              )}
            </div>
          </MobileCard>
        )}
        row={(u) => (
          <tr key={u.id}>
            <td className={monoBreak}>{u.username}</td>
            <td className={strongBreak}>{u.full_name}</td>
            <td className="text-center">
              <TonePill tone={u.role === "superadmin" ? "warn" : "idle"} dot={false}>{roleLabel(u.role)}</TonePill>
            </td>
            <td className={`hidden ${monoBreak} xl:table-cell`}>{orDashSr(u.admin_username, "no parent admin")}</td>
            <td className={monoRight}>{u.role === "user" ? OLT_NA_USER : nf.format(u.olt_count)}</td>
            <td className="text-center">
              <ActivePill active={u.is_active} />
              {/* mt-0.5: pill 22px + celah 2px + teks 16px =
                  40px setinggi tombol aksi, jadi baris kata
                  sandi sementara tidak meninggikan pitch
                  barisnya 2px di atas baris lain (putaran 160). */}
              {u.must_change_password && (
                <span className="mt-0.5 block text-xs text-warn">temporary password</span>
              )}
            </td>
            {/* Waktu berpasangan seperti tabel Log dan Unconfigured:
                absolut mono di atas, relatif mono muted terlihat di
                bawahnya, bukan hanya title hover (putaran 94). Login
                terakhir kosong hanya menampilkan strip absolutnya,
                tanpa baris relatif strip kedua. */}
            <td className="text-right">
              <PairedTime iso={u.last_login_at} />
            </td>
            <td className="hidden text-right 2xl:table-cell">
              <PairedTime iso={u.created_at} />
            </td>
            <td className="text-right">
              {/* Grid dua kolom di bawah 2xl: empat aksi tersusun 2x2
                  dengan tepi kanan sejajar antarbaris (Ubah di atas
                  Nonaktifkan, Atur ulang di atas Hapus), menggantikan
                  flex-wrap yang titik patahnya acak mengikuti lebar
                  kolom. Label terlihat "Atur ulang" pendek supaya grid
                  muat di lebar 1024; aria-label dan judul dialog tetap
                  "Atur ulang password". Mulai 2xl kolom Aksi cukup
                  lebar untuk empat aksi sebaris seperti tabel lain. */}
              {/* gap-y-2: baris kedua grid tombol berjarak 8px
                  setoken grid aksi kartu mobile (cardActions
                  gap-2) dan baris bungkus bertombol lain;
                  gap-y-1 lama satu-satunya tumpukan tombol
                  4px di rute fokus (putaran 184). */}
              <div className="grid grid-cols-[auto_auto] justify-end justify-items-end gap-x-1 gap-y-2 2xl:flex 2xl:flex-nowrap 2xl:items-center">
                <Button size="sm" variant="quiet" aria-label={`Edit ${u.username}`} onClick={() => setDrawer({ edit: u })}>Edit</Button>
                {u.id !== me.id && (
                  <Button size="sm" variant="quiet" aria-label={`Reset password ${u.username}`} onClick={() => setReset(u)}>Reset</Button>
                )}
                {u.id !== me.id && (
                  u.is_active ? (
                    <Button size="sm" variant="quiet" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Disable ${u.username} (${oltBlock(u)})` : `Disable ${u.username}`} onClick={() => { setActive.reset(); setOff(u); }}>Disable</Button>
                  ) : (
                    <Button
                      size="sm"
                      variant="quiet"
                      blocked={!!enableBlock(u)}
                      title={enableBlock(u)}
                      aria-label={enableBlock(u) ? `Enable ${u.username} (${enableBlock(u)})` : setActive.isPending && setActive.variables?.u.id !== u.id ? `Enable ${u.username} (waiting for another user change to finish)` : `Enable ${u.username}`}
                      disabled={setActive.isPending}
                      busy={setActive.isPending && setActive.variables?.u.id === u.id}
                      onClick={() => { if (enableBlock(u)) return; setActive.mutate({ u, is_active: true }); }}
                    >
                      Enable
                    </Button>
                  )
                )}
                {u.id !== me.id && (
                  <Button size="sm" variant="dangerQuiet" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Delete ${u.username} (${oltBlock(u)})` : `Delete ${u.username}`} onClick={() => setDel(u)}>Delete</Button>
                )}
              </div>
            </td>
          </tr>
        )}
      />

      {/* Footer hitungan tampil juga untuk satu halaman (pola
          Configured dan Logs): pencarian satu halaman tetap
          mengumumkan jumlah hasilnya, pagernya saja yang menunggu
          halaman kedua. */}
      {users.data && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={rows.length} unit="users">
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="User list pagination" />}
        </PageFooter>
      )}

      {drawer && <UserDrawer edit={drawer.edit} childCount={drawer.edit ? childCount(drawer.edit.id) : 0} activeSuperadmins={activeSuperadmins} guardsUnverified={allUsers.isError} onClose={() => setDrawer(null)} />}
      {off && (
        <Confirm
          title={`Disable ${off.username}?`}
          body={offBlock
            ? `${offBlock.reason}. ${offBlock.guidance} before this user can be disabled.`
            : "The user is not deleted, they just can no longer sign in."}
          disabled={!!offBlock}
          disabledReason={offBlock ? `${offBlock.reason}. ${offBlock.guidance} before this user can be disabled.` : undefined}
          action="Disable"
          /* Disable = aksi berbahaya (DESIGN §15.8 butir 2): tombol aksi
             destructive rose, bukan primary cobalt. */
          danger
          busy={setActive.isPending}
          error={setActive.error?.message}
          onConfirm={() => setActive.mutate({ u: off, is_active: false })}
          onClose={() => { setActive.reset(); setOff(null); }}
        />
      )}
      {del && (
        <Confirm danger
          title={`Delete ${del.username}?`}
          body={delBlock
            ? `${delBlock.reason}. ${delBlock.guidance} before this user can be deleted.`
            : "The user disappears from the list but stays stored (soft-delete) so Logs and past OLT ownership remain intact. They can no longer sign in."}
          disabled={!!delBlock}
          disabledReason={delBlock ? `${delBlock.reason}. ${delBlock.guidance} before this user can be deleted.` : undefined}
          action="Delete"
          busy={remove.isPending}
          error={remove.error?.message}
          onConfirm={() => remove.mutate(del)}
          onClose={() => { remove.reset(); setDel(null); }}
        />
      )}
      {reset && (
        <Confirm danger={false}
          title={`Reset password for ${reset.username}?`}
          body="The old password stops working immediately; a temporary password is shown once and must be changed at next sign-in."
          action="Reset"
          busy={resetPw.isPending}
          error={resetPw.error?.message}
          onConfirm={() => resetPw.mutate(reset)}
          onClose={() => { resetPw.reset(); setReset(null); }}
        />
      )}
      {temp && (
        <ModalShell title={`Temporary password for ${temp.username}`} closeLabel="Done"
                    onClose={() => {
                      const username = temp.username;
                      setTemp(null); setTempCopied(false); setTempCopyFailed(false);
                      requestAnimationFrame(() => {
                        const btn = document.querySelector<HTMLElement>(`[aria-label="Reset password ${username}"]`);
                        if (btn && btn.offsetParent !== null) btn.focus();
                        else focusFirstVisible("[data-add-user]");
                      });
                    }}>
          {/* text-sm seperti isi dialog lain (badan ConfirmShell,
              nota dialog Logs) dan jarak blok 16px yang sama. */}
          <p className={`mb-4 ${mutedText}`}>Write it down now; it cannot be viewed again.</p>
          <div className="flex items-stretch gap-2">
            {/* px-3.5 setoken kotak sunken lain (JobTrace,
                StaticValue Authorize): px-3 lama menempelkan
                password 2px lebih rapat ke tepi kotaknya
                (putaran 154). */}
            <p className="flex min-w-0 flex-1 items-center rounded-md bg-sunken px-3.5 py-2 font-mono-num break-all select-all">{temp.password}</p>
            <Button size="md" variant="secondary"
                    onClick={() => void copyText(temp.password).then((ok) => {
                      setTempCopied(ok);
                      setTempCopyFailed(!ok);
                      if (ok) setTimeout(() => setTempCopied(false), 2000);
                    })}>
              {tempCopied ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
              {tempCopied ? "Copied" : "Copy"}
            </Button>
          </div>
          {/* Salin berhasil terumumkan, pola salin skrip VPN dan
              output diagnostik: label tombol saja tidak mengumumkan
              dirinya sesudah klik. */}
          <span className="sr-only" role="status">{tempCopied ? "Password copied" : ""}</span>
          {/* Galat salin di bawah baris salin pemicunya: mt-1.5
              setoken nota di bawah tombol (putaran 174). */}
          {tempCopyFailed && (
            <p className={`mt-1.5 ${errorText}`} role="alert">
              Automatic copy failed in this browser. Tap the password to select it, then copy it manually.
            </p>
          )}
        </ModalShell>
      )}
    </>
  );
}
