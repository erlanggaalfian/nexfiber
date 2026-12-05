import { Check, Copy, MagnifyingGlass, Plus, Users } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { useForm } from "react-hook-form";
import { Navigate } from "react-router";
import * as z from "zod";
import { masterName } from "../../lib/formSchemas";
import { PageTitle, ROLE_LABEL, fmtAgo, fmtDateTime, nf, roleLabel } from "../../components/data";
import { Confirm, Dash, Field, FieldGroup, FilterStateNote, MobileCard, TableCard, cardActions, filterInput, focusFirstVisible, input, orDash } from "../../components/crud";
import { DrawerShell, ModalShell, PasswordInput } from "../../components/onu/modals/ModalShell";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { TonePill } from "../../components/ui/StatusBadge";
import { api, qs, type Olt, type Role } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { shouldAutoFocus } from "../../lib/desktopFocus";
import { copyText } from "../../lib/clipboard";

export type UserRow = {
  id: number; username: string; full_name: string; role: Role; admin_id: number | null;
  admin_username: string | null; olt_count: number; is_active: boolean;
  must_change_password: boolean; last_login_at: string | null; created_at: string;
};

const baseSchema = z.object({
  username: z.string().min(1, "Wajib diisi").min(3, "Minimal 3 karakter").max(64, "Maksimal 64 karakter").regex(/^[a-zA-Z0-9_.-]+$/, "Hanya huruf, angka, . _ -"),
  full_name: masterName(255),
  password: z.string().max(128, "Maksimal 128 karakter"),
  role: z.enum(["superadmin", "admin", "user"]),
  admin_id: z.string(),
});
type Form = z.infer<typeof baseSchema>;

// Syarat yang bergantung konteks masuk skema lewat superRefine supaya
// galatnya tampil pada submit yang sama dengan galat isian lain:
// kata sandi wajib saat buat (kosong hanya sah saat ubah), Admin induk
// wajib untuk peran Pengguna yang dibuat Superadmin.
const makeSchema = (isCreate: boolean, isSuper: boolean) =>
  baseSchema.superRefine((f, ctx) => {
    if (isCreate && !f.password)
      ctx.addIssue({ code: "custom", path: ["password"], message: "Wajib diisi" });
    if (isSuper && f.role === "user" && !f.admin_id)
      ctx.addIssue({ code: "custom", path: ["admin_id"], message: "Pilih Admin induk" });
  });

const useUsers = (role: string, enabled: boolean) =>
  useQuery({ queryKey: ["users", role], queryFn: () => api<UserRow[]>(`/api/users${qs({ role })}`), enabled });

/** PRD 3.4.9 add/edit. Role options follow PRD 3.7: Superadmin may create any role,
 *  an Admin may create Admin/User (its Users land under itself). Changing the role of an
 *  existing user stays Superadmin-only. */
function UserDrawer({ edit, childCount, activeSuperadmins, onClose }: { edit: UserRow | null; childCount: number; activeSuperadmins: number; onClose: () => void }) {
  const { me } = useAuth();
  const qc = useQueryClient();
  const isSuper = me.role === "superadmin";
  const mayPickRole = isSuper || !edit;
  /* Kata sandi SENDIRI hanya diganti lewat halaman Ubah kata sandi
     (memverifikasi kata sandi lama); backend menolaknya di PATCH ini,
     jadi isiannya tidak ditawarkan untuk akun sendiri. */
  const isSelf = !!edit && edit.id === me.id;
  const admins = useQuery({
    queryKey: ["users", "admin"],
    queryFn: () => api<UserRow[]>("/api/users?role=admin"),
    enabled: isSuper,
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
      const postBody: Record<string, unknown> = { ...body, username: f.username, password: f.password };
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
  const role = watch("role");
  /* Penjaga demote backend, sejajar penjaga nonaktif/hapus di daftar:
     Superadmin terakhir tidak bisa didemote, dan demote ke User ditolak
     bila masih memiliki OLT atau punya User di bawahnya. Nyatakan di
     isian Peran dan matikan Simpan selama terhalang, bukan menunggu
     penolakan sesudah kirim. */
  const demoteBlock = !edit ? undefined
    : edit.role === "superadmin" && role !== "superadmin" && activeSuperadmins <= 1
      ? "Superadmin aktif terakhir tidak bisa didemote. Buat Superadmin aktif lain dulu."
      : role === "user" && edit.role !== "user" && edit.olt_count > 0
        ? `Pengguna ini masih memiliki ${nf.format(edit.olt_count)} OLT. Pindahkan atau hapus OLT-nya dulu sebelum peran diturunkan ke User.`
        : role === "user" && edit.role !== "user" && childCount > 0
          ? `Pengguna ini masih punya ${nf.format(childCount)} User di bawahnya. Hapus atau pindahkan dulu sebelum peran diturunkan ke User.`
          : undefined;

  return (
    <DrawerShell
      title={edit ? `Ubah ${edit.username}` : "Tambah pengguna"}
      dirty={formState.isDirty || picked !== null}
      /* Akses OLT pengguna yang diubah gagal dimuat: Simpan mati supaya
         daftar akses yang tidak lengkap tidak menimpa akses tersimpan. */
      disabled={(edit ? !(formState.isDirty || picked !== null) : false)
        || (!!edit && access.isError) || !!demoteBlock}
      disabledReason={demoteBlock
        ?? (edit && access.isError
          ? "Akses OLT pengguna ini gagal dimuat, Simpan mati supaya akses tersimpan tidak tertimpa daftar yang tidak lengkap."
          : undefined)}
      onClose={onClose}
      onSubmit={() => void handleSubmit((f) => save.mutate(f))()}
      busy={save.isPending}
      error={save.isError ? save.error.message : undefined}
    >
              {!edit && (
                <Field label="Nama pengguna" required error={formState.errors.username?.message}>
                  <input className={`${input} font-mono-num`} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} placeholder="Contoh: operator1" {...register("username")} />
                </Field>
              )}
              <Field label="Nama" required error={formState.errors.full_name?.message}>
                <input className={input} autoComplete="off" placeholder="Contoh: Operator Satu" {...register("full_name")} />
              </Field>
              {isSelf ? (
                <p className="mb-3.5 text-sm text-muted">
                  Kata sandi akun sendiri diganti lewat halaman Ubah kata sandi.
                </p>
              ) : (
                <Field
                  label={edit ? "Kata sandi baru (kosong = tidak diubah)" : "Kata sandi"}
                  required={!edit}
                  error={formState.errors.password?.message}
                >
                  <PasswordInput label="Kata sandi" value={watch("password") ?? ""}
                                 onChange={(v) => setValue("password", v, { shouldValidate: true, shouldDirty: true })} />
                </Field>
              )}
              {mayPickRole && (
                <Field label="Peran" error={demoteBlock}>
                  <select className={input} {...register("role")}>
                    <option value="user">{ROLE_LABEL.user}</option>
                    <option value="admin">{ROLE_LABEL.admin}</option>
                    {isSuper && <option value="superadmin">{ROLE_LABEL.superadmin}</option>}
                  </select>
                </Field>
              )}
              {isSuper && role === "user" && (
                <Field label="Admin induk" required error={formState.errors.admin_id?.message}>
                  {admins.isError ? (
                    <FilterStateNote error="Daftar Admin gagal dimuat." onRetry={() => admins.refetch()} retryBusy={admins.isFetching} label="Admin" />
                  ) : admins.isPending ? (
                    <FilterStateNote loading />
                  ) : (
                    <select className={input} {...register("admin_id")}>
                      <option value="">Pilih Admin…</option>
                      {(admins.data ?? []).map((a) => (
                        <option key={a.id} value={a.id}>{a.username}</option>
                      ))}
                    </select>
                  )}
                </Field>
              )}
              {isSuper && role !== "user" && (
                <FieldGroup label="OLT yang dikelola">
                  {olts.isError ? (
                    <FilterStateNote error="Daftar OLT gagal dimuat." onRetry={() => olts.refetch()} retryBusy={olts.isFetching} label="OLT" />
                  ) : access.isError ? (
                    <FilterStateNote error="Akses OLT pengguna ini gagal dimuat." onRetry={() => access.refetch()} retryBusy={access.isFetching} label="akses OLT" />
                  ) : olts.isPending || access.isPending ? (
                    <p className="text-muted">Memuat OLT…</p>
                  ) : (olts.data ?? []).length === 0 ? (
                    <p className="text-muted">Belum ada OLT.</p>
                  ) : (
                    <div className="max-h-56 overflow-y-auto rounded-sm border border-subtle p-1.5">
                      {(olts.data ?? []).map((o) => (
                        <label
                          key={o.id}
                          className="flex min-h-11 cursor-pointer items-center gap-2.5 rounded-sm px-2 py-1.5 transition-colors duration-150 ease-out motion-reduce:transition-none hover:bg-sunken"
                        >
                          <input
                            type="checkbox"
                            className="size-5 shrink-0 accent-brand"
                            checked={oltIds.includes(o.id)}
                            onChange={() => toggleOlt(o.id)}
                          />
                          <span className="min-w-0 break-words" title={o.name}>{o.name}</span>
                          <span className="ml-auto shrink-0 font-mono-num text-xs text-muted">{o.host}</span>
                        </label>
                      ))}
                    </div>
                  )}
                  <span className="mt-1 block text-xs text-muted">
                    OLT milik pengguna ini tetap bisa dikelola walau tidak dicentang.
                  </span>
                </FieldGroup>
              )}
    </DrawerShell>
  );
}

/* Dialog konfirmasi memakai Confirm bersama dari crud.tsx; komponen
   lokal lama hanya membungkus ConfirmShell yang sama dengan default
   danger berbeda. Atur ulang kata sandi bukan aksi destruktif, jadi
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
  /* Kata sandi sementara membawa nama penggunanya: judul dialog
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
    onSuccess: () => { invalidate(); setOff(null); },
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
    <Button variant="fiber" data-add-user onClick={() => setDrawer({ edit: null })}><Plus size={14} aria-hidden /> Tambah pengguna</Button>
  );
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. Pencarian/filter aktif
   * bukan keadaan kosong sungguhan: tombol judul tetap tampil dan teks
   * kosong menyatakan tidak ada yang cocok, bukan "belum ada". */
  const filtering = term !== "" || role !== "";
  const isEmpty = users.isSuccess && rows.length === 0 && !filtering;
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
      return { reason: `Masih memiliki ${nf.format(u.olt_count)} OLT, tidak bisa dinonaktifkan atau dihapus`, guidance: "Pindahkan kepemilikan OLT itu dulu" };
    const kids = childCount(u.id);
    if (kids > 0)
      return { reason: `Masih punya ${nf.format(kids)} User di bawahnya, tidak bisa dinonaktifkan atau dihapus`, guidance: "Hapus atau pindahkan User di bawahnya dulu" };
    if (u.role === "superadmin" && u.is_active && activeSuperadmins <= 1)
      return { reason: "Superadmin aktif terakhir, tidak bisa dinonaktifkan atau dihapus", guidance: "Buat Superadmin aktif lain dulu" };
    return undefined;
  };
  const oltBlock = (u: UserRow) => blockFor(u)?.reason;
  const offBlock = off ? blockFor(off) : undefined;
  const delBlock = del ? blockFor(del) : undefined;

  return (
    <>
      <PageTitle title="User Management" icon={<Users size={16} aria-hidden />}>
        {!isEmpty && addButton}
      </PageTitle>
      <p className="mb-4 text-sm text-secondary">Pengguna aplikasi, peran, dan OLT yang boleh mereka kelola.</p>

      <div className="mb-5 flex flex-wrap gap-3">
        <span className="relative w-full sm:w-72">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input
            type="search"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Cari nama pengguna atau nama…"
            aria-label="Cari nama pengguna atau nama"
            className={`${filterInput} w-full pl-9`}
          />
        </span>
        <select
          value={role}
          onChange={(e) => setRole(e.target.value)}
          aria-label="Filter peran"
          className={`${filterInput} w-full sm:w-auto`}
        >
          <option value="">Semua peran</option>
          {me.role === "superadmin" && <option value="superadmin">{ROLE_LABEL.superadmin}</option>}
          {me.role === "superadmin" && <option value="admin">{ROLE_LABEL.admin}</option>}
          <option value="user">{ROLE_LABEL.user}</option>
        </select>
      </div>

      <TableCard
        caption="Daftar pengguna"
        query={{ ...users, data: pageRows }}
        loadingText="Memuat pengguna…"
        empty={filtering ? "Tidak ada pengguna yang cocok dengan pencarian." : "Belum ada pengguna."}
        emptyIcon={filtering ? <MagnifyingGlass size={22} aria-hidden /> : <Users size={22} aria-hidden />}
        emptyAction={filtering
          ? <Button size="sm" onClick={() => { setQ(""); setRole(""); requestAnimationFrame(() => focusFirstVisible('main input[type="search"]')); }}>Hapus filter</Button>
          : addButton}
        columns={[
          /* Nama pengguna 12/11%: kepala "NAMA PENGGUNA" satu baris
             (10% lama membungkusnya dua baris, tangkapan 1840);
             ruangnya dari Nama dan Peran. */
          { label: "Nama pengguna", className: "w-[12%] whitespace-nowrap 2xl:w-[11%]" }, { label: "Nama", className: "w-[10%] 2xl:w-[8%]" },
          { label: "Peran", className: "w-[11%] 2xl:w-[9%]" }, { label: "Admin induk", className: "hidden w-[10%] whitespace-nowrap xl:table-cell 2xl:w-[9%]" },
          { label: "OLT", className: "w-[5%] text-right" }, { label: "Aktif", className: "w-[10%] text-center 2xl:w-[9%]" },
          // Dua kolom tanggal 12% di 2xl seperti Sinkron terakhir OLT
          // Management: tanggal mono "24 Okt 26, 14:23" butuh sekitar
          // 155px termasuk bantalan sel, jadi 10-11% lama membuat isi
          // sel lebih lebar dari selnya pada layout tetap (probe
          // putaran 66 menandainya terpotong dan kedua tanggal nyaris
          // menyatu). Ruangnya dari Nama (nama membungkus, break-words)
          // dan Admin induk (9% masih menampung kepalanya satu baris;
          // 8% membungkusnya dua baris, tangkapan 2150).
          // Admin induk tampil mulai xl dan Dibuat mulai 2xl: pada
          // 1024-1279 ruangnya dipakai pill Peran/Aktif dan grid Aksi
          // yang tidak boleh meluber; kedua nilai tetap ada di kartu
          // di bawah lg dan di drawer Ubah. Mulai 2xl Aksi melebar ke
          // 25% supaya empat aksi muat sebaris seperti tabel lain.
          { label: "Login terakhir", className: "w-[12%] text-right" }, { label: "Dibuat", className: "hidden w-[12%] text-right 2xl:table-cell" },
          { label: "Aksi", className: "w-[19%] text-right 2xl:w-[25%]" },
        ]}
        card={(u) => (
          <MobileCard key={u.id}>
            <div className="flex items-center justify-between gap-2">
              <span className="min-w-0 break-words font-medium leading-snug" title={u.full_name}>{u.full_name}</span>
              <span className="shrink-0"><TonePill tone={u.is_active ? "up" : "idle"}>{u.is_active ? "Aktif" : "Nonaktif"}</TonePill></span>
            </div>
            <p className="mt-1.5 break-words font-mono-num text-xs leading-snug text-muted" title={`${u.username} · ${roleLabel(u.role)}${u.admin_username ? ` · ${u.admin_username}` : ""}`}>
              {u.username} · {roleLabel(u.role)}
              {u.admin_username ? ` · ${u.admin_username}` : ""}
            </p>
            {/* Dua baris tetap: satu baris panjang patah tepat sesudah
                pemisah "·" di lebar 390px sehingga tanggal Dibuat yatim
                di baris kedua. */}
            <p className="mt-1 font-mono-num text-xs leading-relaxed text-muted">
              OLT {u.role === "user" ? "—" : nf.format(u.olt_count)} · Login terakhir {fmtDateTime(u.last_login_at)}
              <span className="block">Dibuat {fmtDateTime(u.created_at)}</span>
            </p>
            {/* Kartu sentuh: aksi berbingkai (secondary/danger) supaya
                area sentuh 44px terlihat sebagai tombol, bukan teks
                tautan; baris tabel desktop tetap quiet. Grid dua kolom
                (cardActions bersama): empat aksi tersusun 2x2, bukan
                flex-wrap yang menyisakan Hapus yatim di baris kedua.
                Kartu diri sendiri hanya punya Ubah, melebar penuh. */}
            <div className={cardActions}>
              <Button size="sm" variant="secondary" className={`w-full ${u.id === me.id ? "col-span-2" : ""}`} aria-label={`Ubah ${u.username}`} onClick={() => setDrawer({ edit: u })}>Ubah</Button>
              {u.id !== me.id && (
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Atur ulang kata sandi ${u.username}`} onClick={() => setReset(u)}>Atur ulang</Button>
              )}
              {u.id !== me.id && (u.is_active ? (
                <Button size="sm" variant="secondary" className="w-full" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Nonaktifkan ${u.username} (${oltBlock(u)})` : `Nonaktifkan ${u.username}`} onClick={() => setOff(u)}>Nonaktifkan</Button>
              ) : (
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Aktifkan ${u.username}`} disabled={setActive.isPending} busy={setActive.isPending && setActive.variables?.u.id === u.id} onClick={() => setActive.mutate({ u, is_active: true })}>Aktifkan</Button>
              ))}
              {u.id !== me.id && (
                <Button size="sm" variant="danger" className="w-full" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Hapus ${u.username} (${oltBlock(u)})` : `Hapus ${u.username}`} onClick={() => setDel(u)}>Hapus</Button>
              )}
            </div>
          </MobileCard>
        )}
        row={(u) => (
          <tr key={u.id}>
            <td className="font-mono-num break-all">{u.username}</td>
            <td className="font-semibold break-words">{u.full_name}</td>
            <td>
              <TonePill tone={u.role === "superadmin" ? "warn" : "idle"} dot={false}>{roleLabel(u.role)}</TonePill>
            </td>
            <td className="hidden font-mono-num break-all xl:table-cell">{orDash(u.admin_username)}</td>
            <td className="font-mono-num text-right">{u.role === "user" ? Dash : nf.format(u.olt_count)}</td>
            <td className="text-center">
              <TonePill tone={u.is_active ? "up" : "idle"}>{u.is_active ? "Aktif" : "Nonaktif"}</TonePill>
            </td>
            {/* Title relatif seperti sel tanggal tabel kesalahan TR-069:
                absolut tampil, "5 mnt lalu" di title hover. */}
            <td className="font-mono-num whitespace-nowrap text-right" title={fmtAgo(u.last_login_at)}>{fmtDateTime(u.last_login_at)}</td>
            <td className="hidden font-mono-num whitespace-nowrap text-right 2xl:table-cell" title={fmtAgo(u.created_at)}>{fmtDateTime(u.created_at)}</td>
            <td className="text-right">
              {/* Grid dua kolom di bawah 2xl: empat aksi tersusun 2x2
                  dengan tepi kanan sejajar antarbaris (Ubah di atas
                  Nonaktifkan, Atur ulang di atas Hapus), menggantikan
                  flex-wrap yang titik patahnya acak mengikuti lebar
                  kolom. Label terlihat "Atur ulang" pendek supaya grid
                  muat di lebar 1024; aria-label dan judul dialog tetap
                  "Atur ulang kata sandi". Mulai 2xl kolom Aksi cukup
                  lebar untuk empat aksi sebaris seperti tabel lain. */}
              <div className="grid grid-cols-[auto_auto] justify-end justify-items-end gap-x-1 gap-y-1 2xl:flex 2xl:flex-nowrap 2xl:items-center">
                <Button size="sm" variant="quiet" aria-label={`Ubah ${u.username}`} onClick={() => setDrawer({ edit: u })}>Ubah</Button>
                {u.id !== me.id && (
                  <Button size="sm" variant="quiet" aria-label={`Atur ulang kata sandi ${u.username}`} onClick={() => setReset(u)}>Atur ulang</Button>
                )}
                {u.id !== me.id && (
                  u.is_active ? (
                    <Button size="sm" variant="quiet" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Nonaktifkan ${u.username} (${oltBlock(u)})` : `Nonaktifkan ${u.username}`} onClick={() => setOff(u)}>Nonaktifkan</Button>
                  ) : (
                    <Button
                      size="sm"
                      variant="quiet"
                      aria-label={`Aktifkan ${u.username}`}
                      disabled={setActive.isPending}
                      busy={setActive.isPending && setActive.variables?.u.id === u.id}
                      onClick={() => setActive.mutate({ u, is_active: true })}
                    >
                      Aktifkan
                    </Button>
                  )
                )}
                {u.id !== me.id && (
                  <Button size="sm" variant="dangerQuiet" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Hapus ${u.username} (${oltBlock(u)})` : `Hapus ${u.username}`} onClick={() => setDel(u)}>Hapus</Button>
                )}
              </div>
            </td>
          </tr>
        )}
      />

      {pages > 1 && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={rows.length} unit="pengguna">
          <Pagination page={safePage} pages={pages} onPage={setPage} label="Paginasi daftar pengguna" />
        </PageFooter>
      )}

      {drawer && <UserDrawer edit={drawer.edit} childCount={drawer.edit ? childCount(drawer.edit.id) : 0} activeSuperadmins={activeSuperadmins} onClose={() => setDrawer(null)} />}
      {off && (
        <Confirm
          title={`Nonaktifkan ${off.username}?`}
          body={offBlock
            ? `${offBlock.reason}. ${offBlock.guidance}, baru pengguna ini bisa dinonaktifkan.`
            : "Pengguna tidak dihapus, hanya tidak bisa login lagi."}
          disabled={!!offBlock}
          disabledReason={offBlock ? `${offBlock.reason}. ${offBlock.guidance}, baru pengguna ini bisa dinonaktifkan.` : undefined}
          action="Nonaktifkan"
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
          title={`Hapus ${del.username}?`}
          body={delBlock
            ? `${delBlock.reason}. ${delBlock.guidance}, baru pengguna ini bisa dihapus.`
            : "Pengguna hilang dari daftar tapi tetap tersimpan (soft-delete) supaya Logs dan kepemilikan OLT lama tetap utuh. Tidak bisa login lagi."}
          disabled={!!delBlock}
          disabledReason={delBlock ? `${delBlock.reason}. ${delBlock.guidance}, baru pengguna ini bisa dihapus.` : undefined}
          action="Hapus"
          busy={remove.isPending}
          error={remove.error?.message}
          onConfirm={() => remove.mutate(del)}
          onClose={() => { remove.reset(); setDel(null); }}
        />
      )}
      {reset && (
        <Confirm danger={false}
          title={`Atur ulang kata sandi ${reset.username}?`}
          body="Kata sandi lama langsung tidak berlaku; kata sandi sementara ditampilkan sekali dan wajib diganti saat masuk berikutnya."
          action="Atur ulang"
          busy={resetPw.isPending}
          error={resetPw.error?.message}
          onConfirm={() => resetPw.mutate(reset)}
          onClose={() => { resetPw.reset(); setReset(null); }}
        />
      )}
      {temp && (
        <ModalShell title={`Kata sandi sementara ${temp.username}`} closeLabel="Selesai"
                    onClose={() => {
                      const username = temp.username;
                      setTemp(null); setTempCopied(false); setTempCopyFailed(false);
                      requestAnimationFrame(() => {
                        const btn = document.querySelector<HTMLElement>(`[aria-label="Atur ulang kata sandi ${username}"]`);
                        if (btn && btn.offsetParent !== null) btn.focus();
                        else focusFirstVisible("[data-add-user]");
                      });
                    }}>
          <p className="mb-3 text-muted">Catat sekarang; tidak bisa dilihat lagi.</p>
          <div className="flex items-stretch gap-2">
            <p className="flex min-w-0 flex-1 items-center rounded-sm bg-sunken px-3 py-2 font-mono-num break-all select-all">{temp.password}</p>
            <Button size="md" variant="secondary"
                    onClick={() => void copyText(temp.password).then((ok) => {
                      setTempCopied(ok);
                      setTempCopyFailed(!ok);
                      if (ok) setTimeout(() => setTempCopied(false), 2000);
                    })}>
              {tempCopied ? <Check size={14} aria-hidden /> : <Copy size={14} aria-hidden />}
              {tempCopied ? "Tersalin" : "Salin"}
            </Button>
          </div>
          {/* Salin berhasil terumumkan, pola salin skrip VPN dan
              output diagnostik: label tombol saja tidak mengumumkan
              dirinya sesudah klik. */}
          <span className="sr-only" role="status">{tempCopied ? "Kata sandi tersalin" : ""}</span>
          {tempCopyFailed && (
            <p className="mt-2 text-sm text-down" role="alert">
              Salin otomatis gagal di peramban ini. Ketuk kata sandi untuk memilihnya, lalu salin manual.
            </p>
          )}
        </ModalShell>
      )}
    </>
  );
}
