import { Check, Copy, MagnifyingGlass, Plus, Users } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { Navigate, useSearchParams } from "react-router";
import * as z from "zod";
import { liveRowById, masterName, snapshotConflict, withinCodePoints } from "../../lib/formSchemas";
import { MasterListNote, NoticeBanner, PageTitle, PairedTime, ROLE_LABEL, fmtAgo, fmtDateTime, nf, oltNameOf, pluralUnit, roleIs, roleLabel, usernameOf } from "../../components/data";
import { Confirm, Field, FieldGroup, FilterStateNote, MetaSegments, MobileCard, MobileCardHead, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, checkboxClass, dashSr, filterInput, filterLabel, focusFirstVisible, input, monoInput, orDashSr, toolbarRow, monoNowrap, monoBreak, monoRight, mutedText, mutedTextXs, strongBreak, errorText, hoverTransition } from "../../components/crud";
import { DrawerShell, ModalShell, PasswordInput } from "../../components/onu/modals/ModalShell";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { ActivePill, TonePill } from "../../components/ui/StatusBadge";
import { api, apiList, listTruncation, qs, type Olt, type Role } from "../../lib/api";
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
  /* Username dinilai pada bentuk terkirimnya (trim + huruf
     kecil): tempelan ber-spasi tepi lama ditolak padahal
     bentuk terkirimnya sah (putaran 282). */
  username: z.string()
    .refine((v) => v.trim() !== "", "Required")
    .refine((v) => [...v.trim()].length >= 3, "At least 3 characters")
    .refine((v) => [...v.trim()].length <= 64, "At most 64 characters")
    .refine((v) => /^[a-zA-Z0-9_.-]+$/.test(v.trim()), "Only letters, numbers, . _ -"),
  full_name: masterName(255),
  password: z.string().refine(withinCodePoints(128), "At most 128 characters"),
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

const useUsers = (role: string, enabled: boolean, watch = false, q = "") =>
  useQuery({
    placeholderData: keepPreviousData, queryKey: ["users", role, q],
    /* Pencarian server sejak putaran 302: q menilai username
       ATAU full_name di backend, jadi user di luar plafon
       daftar tanpa saringan tetap ketemu dan totalnya menilai
       himpunan tersaring. */
    queryFn: () => apiList<UserRow>(`/api/users${qs({ role, q })}`), enabled,
    /* Dialog nonaktif/hapus menilai baris hidup (putaran 290). */
    refetchInterval: watch ? 15_000 : false,
  });

/** PRD 3.4.9 add/edit. Role options follow PRD 3.7: Superadmin may create any role,
 *  an Admin may create Admin/User (its Users land under itself). Changing the role of an
 *  existing user stays Superadmin-only. */
function UserDrawer({ edit, childCount, activeSuperadmins, guardsUnverified, onClose }: { edit: UserRow | null; childCount: number; activeSuperadmins: number; guardsUnverified?: boolean; onClose: () => void }) {
  const { me } = useAuth();
  const qc = useQueryClient();
  const isSuper = roleIs(me.role, "superadmin");
  const mayPickRole = isSuper || !edit;
  /* Password SENDIRI hanya diganti lewat halaman Ubah password
     (memverifikasi password lama); backend menolaknya di PATCH ini,
     jadi isiannya tidak ditawarkan untuk akun sendiri. */
  const isSelf = !!edit && edit.id === me.id;
  /* Pengguna yang sudah terbuat pada percobaan simpan
     sebelumnya di drawer ini (putaran 292): POST-nya sukses
     tetapi PUT aksesnya gagal, jadi percobaan ulang menilai
     suntingan berikutnya sebagai PATCH terhadap baris ini
     dan username-nya terkunci (UserUpdate tidak membawa
     username). Dinyatakan di sini supaya baris hidup,
     himpunan akses, dan penilaian hilang/konflik percobaan
     ulang membacanya (putaran 298). */
  const [createdUser, setCreatedUser] = useState<UserRow | null>(null);
  const createdPasswordRef = useRef<string | null>(null);
  /* Daftar induk Admin menyegar selagi drawer terbuka
     (putaran 298): penilaian induk terpilih hilang/nonaktif
     lama membaca daftar beku saat drawer dibuka. */
  const admins = useQuery({
    queryKey: ["users", "admin"],
    queryFn: () => apiList<UserRow>("/api/users?role=admin"),
    enabled: isSuper,
    refetchInterval: 15_000,
  });
  /* Duplikat username ditolak constraint unik backend (huruf
     kecil, baris aktif): daftar pengguna terlihat cukup untuk
     menahannya di isiannya saat buat, bukan konflik umum
     sesudah kirim. Username di luar daftar terlihat tetap
     dijaga backend (putaran 268). */
  /* Saat edit daftar ini juga sumber baris hidup drawer:
     penjaga demote dan konflik suntingan bersamaan dinilai
     dari baris server kini, bukan snapshot saat drawer
     dibuka (putaran 288, pola konflik profil TR-069 putaran
     285). Penyegaran 15 detik selagi drawer edit terbuka
     supaya baris hidupnya tidak membeku. */
  /* Penyegaran berlaku juga mode buat (putaran 298): drawer
     hanya terpasang selagi terbuka, dan keunikan username
     serta baris pengguna yang sudah terbuat pada percobaan
     sebelumnya dinilai dari daftar yang sama. */
  const allUsers = useQuery({
    queryKey: ["users"],
    queryFn: () => apiList<UserRow>("/api/users"),
    refetchInterval: 15_000,
  });
  /* Baris dasar percobaan ulang: baris edit, atau pengguna
     yang sudah terbuat pada percobaan sebelumnya. */
  const baselineRow = edit ?? createdUser;
  const live = baselineRow ? (allUsers.data?.items ?? []).find((u) => u.id === baselineRow.id) ?? null : null;
  const liveChildCount = baselineRow && allUsers.data
    ? allUsers.data.items.filter((r) => r.admin_id === baselineRow.id).length : childCount;
  const liveActiveSuperadmins = allUsers.data
    ? allUsers.data.items.filter((r) => roleIs(r.role, "superadmin") && r.is_active).length : activeSuperadmins;
  const liveOltCount = live?.olt_count ?? baselineRow?.olt_count ?? 0;
  /* Pengguna terbuat yang pernah terlihat di daftar segar
     sesudah POST-nya (putaran 298): penilaian hilang hanya
     boleh berjalan sesudah barisnya benar-benar pernah
     terbaca, supaya cache lama yang belum memuat pengguna
     baru tidak menuduhnya terhapus. Admin yang membuat
     Admin lain memang tidak melihat Admin itu di daftarnya
     (DECISIONS.md), jadi barisnya tidak pernah terlihat dan
     tidak pernah dituduh hilang. */
  const createdSeenRef = useRef(false);
  if (createdUser && live && live.id === createdUser.id) createdSeenRef.current = true;
  const createdGone = !!createdUser && createdSeenRef.current
    && allUsers.isSuccess && !allUsers.data?.truncated && !live;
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
  /* Daftar OLT menyegar selagi drawer terbuka (putaran 298):
     penilaian id yatim tercentang lama membaca daftar beku. */
  const olts = useQuery({
    queryKey: ["olts"],
    queryFn: () => apiList<Olt>("/api/olts"),
    enabled: isSuper,
    refetchInterval: 15_000,
  });
  /* Himpunan akses dibaca juga untuk pengguna yang sudah
     terbuat (putaran 298): percobaan ulang PUT-nya menilai
     himpunan server kini, bukan menganggapnya kosong. */
  const access = useQuery({
    queryKey: ["users", "olt-access", baselineRow?.id],
    queryFn: () => api<{ olt_ids: number[] }>(`/api/users/${baselineRow?.id}/olt-access`),
    enabled: isSuper && !!baselineRow,
    /* Penyegaran selagi drawer terbuka: himpunan akses bisa
       diganti operator lain, dan PUT himpunan menimpa
       penggantian itu tanpa dinyatakan (putaran 288). */
    refetchInterval: 15_000,
  });
  /* Himpunan akses saat pertama terbaca dibekukan sebagai
     basis konflik: access.data sendiri ikut bergerak saat
     penyegaran, jadi basisnya tidak bisa dibaca dari sana.
     Pengguna yang baru terbuat mulai dari himpunan kosong,
     jadi basisnya himpunan kosong saat POST selesai, bukan
     bacaan pertama yang mungkin sudah memuat penggantian
     operator lain (putaran 298). */
  const accessBaseRef = useRef<string | null>(null);
  const accessKey = (ids: number[]) => JSON.stringify([...ids].sort((a, b) => a - b));
  if (accessBaseRef.current === null && createdUser) accessBaseRef.current = accessKey([]);
  else if (accessBaseRef.current === null && access.data) accessBaseRef.current = accessKey(access.data.olt_ids);
  const [picked, setPicked] = useState<number[] | null>(null);
  const oltIds = picked ?? access.data?.olt_ids ?? [];
  const toggleOlt = (id: number) =>
    setPicked(oltIds.includes(id) ? oltIds.filter((x) => x !== id) : [...oltIds, id]);

  const save = useMutation({
    mutationFn: async (f: Form) => {
      /* PATCH hanya field yang berubah (UserUpdate PatchModel):
         kiriman penuh lama menimpa suntingan bersamaan nama/peran/
         induk dengan nilai basi drawer, dan admin_id tak berubah
         yang induknya kini nonaktif menilai ulang suntingan nama
         menjadi 422. Peran dan induk hanya Superadmin; peran
         berubah ke user selalu membawa admin_id pilihannya
         (putaran 278). */
      /* Basis PATCH adalah baris edit atau pengguna yang sudah
         terbuat pada percobaan sebelumnya (putaran 292):
         percobaan ulang sesudah POST sukses tetapi PUT akses
         gagal lama melewati seluruh suntingan field berikutnya
         diam-diam dan menutup drawer seolah tersimpan. */
      const baseline = edit ?? createdUser;
      const body: Record<string, unknown> = baseline ? {} : { full_name: f.full_name, role: f.role };
      if (baseline) {
        if (f.full_name !== baseline.full_name) body.full_name = f.full_name;
        if (isSuper && f.role !== baseline.role) body.role = f.role;
        if (isSuper && f.role === "user"
          && (f.role !== baseline.role || (Number(f.admin_id) || null) !== (baseline.admin_id ?? null)))
          body.admin_id = Number(f.admin_id) || null;
      }
      /* Kata sandi yang sama dengan yang sudah terkirim POST
         tidak dikirim ulang sebagai PATCH pada percobaan ulang
         (putaran 292); kata sandi yang diganti sesudahnya ikut. */
      if (f.password && !isSelf && f.password !== createdPasswordRef.current) body.password = f.password;
      if (!baseline && isSuper && f.role === "user") body.admin_id = Number(f.admin_id) || null;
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
      /* PATCH kosong dilewati: simpan yang hanya mengubah akses
         OLT tidak perlu perjalanan PATCH tanpa perubahan
         (putaran 278). */
      /* Baris hasil POST disimpan selama drawer terbuka: PUT
         akses yang gagal sesudah POST sukses lama tidak bisa
         dicoba ulang karena Simpan berikutnya mengulang POST
         dan ditolak duplikat username (putaran 282). Barisnya
         utuh, bukan hanya id, supaya percobaan ulang menilai
         suntingan berikutnya sebagai PATCH terhadapnya
         (putaran 292). */
      const saved = baseline
        ? (Object.keys(body).length
          ? await api<UserRow>(`/api/users/${baseline.id}`, { method: "PATCH", json: body }).then((u) => { if (!edit) setCreatedUser(u); return u; })
          : baseline)
        : await api<UserRow>("/api/users", { method: "POST", json: postBody }).then((u) => { setCreatedUser(u); createdPasswordRef.current = f.password; qc.invalidateQueries({ queryKey: ["users"] }); return u; });
      /* PUT akses hanya bila himpunannya benar berubah: centang
         yang dikembalikan ke himpunan tersimpan lama tetap
         terkirim sebagai penggantian himpunan yang sama
         (putaran 282). */
      const accessSetChanged = picked !== null
        && JSON.stringify([...picked].sort((a, b) => a - b)) !== JSON.stringify([...(access.data?.olt_ids ?? [])].sort((a, b) => a - b));
      if (isSuper && f.role !== "user" && accessSetChanged) {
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
  /* Penjaga demote menilai baris dasar percobaan ulang juga
     (putaran 298): perubahan peran pada pengguna yang sudah
     terbuat adalah PATCH yang sama dengan suntingan biasa. */
  const demoteBlock = !baselineRow ? undefined
    : allUsers.isPending && role !== baselineRow.role
      ? "Role guards could not be verified yet because the full user list is still loading. Wait for it to load before changing this role."
      : (guardsUnverified || allUsers.isError || allUsers.data?.truncated) && role !== baselineRow.role
      ? "Role guards could not be verified because the full user list failed to load or is incomplete. Retry loading it before changing this role."
      : roleIs(baselineRow.role, "superadmin") && !roleIs(role, "superadmin") && liveActiveSuperadmins <= 1
      ? "The last active Superadmin cannot be demoted. Create another active Superadmin first."
      : roleIs(role, "user") && !roleIs(baselineRow.role, "user") && liveOltCount > 0
        ? `This user still owns ${nf.format(liveOltCount)} ${pluralUnit("OLT", liveOltCount)}. Move or delete ${liveOltCount === 1 ? "it" : "them"} first before demoting the role to User.`
        : roleIs(role, "user") && !roleIs(baselineRow.role, "user") && liveChildCount > 0
          ? `This user still has ${nf.format(liveChildCount)} ${pluralUnit("User", liveChildCount)} under them. Delete or move them first before demoting the role to User.`
          /* Promosi Admin beranak ke Superadmin ditolak backend
             sejajar demote ke User: anak tetap menunjuk induk
             berperan Superadmin dan scope-nya ikut membuka OLT
             Superadmin itu. Promosi lama terkirim menjadi
             konflik umum sesudah kirim (putaran 270). */
          : roleIs(role, "superadmin") && roleIs(baselineRow.role, "admin") && liveChildCount > 0
            ? `This Admin still has ${nf.format(liveChildCount)} ${pluralUnit("User", liveChildCount)} under them. Delete or move them first before promoting the role to Superadmin.`
            : undefined;
  /* Induk Admin wajib Admin aktif dan bukan akun itu sendiri
     (backend _parent_id): opsi Admin nonaktif dan akun sendiri saat
     demote lama ditawarkan apa adanya lalu ditolak sesudah kirim.
     Opsi nonaktif kini mati berlabel, akun sendiri tidak ditawarkan,
     dan pilihan tersimpan yang tidak lagi sah menahan Simpan
     (putaran 266). */
  const parentOptions = (admins.data?.items ?? []).filter((a) => a.id !== baselineRow?.id);
  const selectedParent = parentOptions.find((a) => String(a.id) === adminId);
  /* Penahan induk hanya berlaku bila penetapan induk ikut
     terkirim (buat, peran berubah, atau induk diganti): PATCH
     field-berubah tidak mengirim admin_id tak berubah, dan
     backend tidak menilai ulang induk tersimpan pada suntingan
     nama saja (putaran 278). */
  const parentWillSend = !baselineRow || role !== baselineRow.role || adminId !== String(baselineRow.admin_id ?? "");
  const parentError = isSuper && parentWillSend && role === "user" && adminId !== ""
    ? admins.isError
      ? "The parent Admin could not be verified because the Admin list failed to load. Retry loading it first."
      : admins.isSuccess
        ? baselineRow && adminId === String(baselineRow.id)
          ? "A user cannot be their own parent Admin. Select another Admin."
          : !selectedParent
            ? admins.data?.truncated ? undefined : "The selected parent Admin is no longer available. Select another Admin."
            : !selectedParent.is_active
              ? "The selected parent Admin is inactive. Select an active Admin."
              : undefined
        : undefined
    : undefined;
  /* Sesudah POST sukses username tidak dinilai lagi: daftar
     yang disegarkan memuat pengguna yang baru terbuat itu
     sendiri dan akan menuduhnya duplikat (putaran 292). */
  /* Keadaan daftar masih dimuat bukan galat isian (putaran 586,
     pola nota memuat Authorize putaran 585): kalimatnya lama
     tampil dua kali, merah di bawah isian Username yang belum
     disentuh dan lagi sebagai sebab penahan Save di kaki
     drawer, lalu hilangnya saat daftar tiba menggeser seluruh
     formulir naik (pitch Username ke Name 102px lawan 80px di
     desktop, 120px lawan 82px di mobile karena kalimatnya
     membungkus dua baris sampai select Parent Admin terdorong
     ke bawah kaki drawer). Keadaan memuatnya kini hanya sebab
     penahan Save di kaki drawer lewat usernamePending di
     bawah; galat isian tinggal untuk keadaan yang menetap dan
     bisa ditindaklanjuti operator (duplikat, gagal muat,
     daftar terpotong). */
  const usernamePending = !edit && !createdUser && allUsers.isPending
    ? "The user list is still loading, so username uniqueness could not be verified yet."
    : undefined;
  const usernameError = !edit && !createdUser && allUsers.isSuccess
    && watch("username").trim().toLowerCase() !== ""
    && (allUsers.data?.items ?? []).some((u) => u.username === watch("username").trim().toLowerCase())
    ? "This username is already in use. Choose another username."
    : !edit && !createdUser && allUsers.isError
      /* Katalog penjaga yang gagal tidak terbaca nol: buat
         pengguna tertahan sampai keunikan username
         terverifikasi (putaran 282). Daftar terpotong plafon
         master (putaran 286) sekelas: duplikat di luar baris
         termuat tidak terlihat. */
      ? "The user list failed to load, so username uniqueness could not be verified. Retry loading it first."
      : !edit && !createdUser && allUsers.data?.truncated
        ? `The user list is incomplete (first ${nf.format(allUsers.data.items.length)} of ${nf.format(allUsers.data.total ?? 0)} loaded), so username uniqueness could not be verified.`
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
  /* Keaktifan dinilai dari baris hidup (putaran 298):
     pengguna terbuat yang dinonaktifkan operator lain
     selagi drawer terbuka sekelas pengguna edit nonaktif. */
  const accessInactive = !!baselineRow && !(live?.is_active ?? baselineRow.is_active);
  const accessInactiveError = accessInactive && picked !== null
    && JSON.stringify([...picked].sort((a, b) => a - b)) !== JSON.stringify([...(access.data?.olt_ids ?? [])].sort((a, b) => a - b))
    ? "This user is inactive, so their OLT access cannot be changed. Enable this user first, or undo the access changes."
    : undefined;
  /* Id yatim tercentang ditolak backend 404 sesudah PATCH
     tersimpan: perubahan centang apa pun menahan Simpan sampai
     id yatim dilepas (putaran 272). Tanpa perubahan centang
     tidak ada PUT terkirim, jadi tidak ditahan. */
  const orphanIds = olts.isSuccess ? oltIds.filter((id) => !(olts.data?.items ?? []).some((o) => o.id === id)) : [];
  /* Daftar OLT terpotong: id tercentang di luar baris termuat
     belum tentu yatim, jadi penahan yatim tidak mengarang
     vonisnya (putaran 286); barisnya tetap tampil tercentang
     berlabel tersimpan di bawah. */
  const orphanError = picked !== null && orphanIds.length > 0 && !olts.data?.truncated
    ? `${orphanIds.length} checked ${pluralUnit("OLT", orphanIds.length)} ${orphanIds.length === 1 ? "is" : "are"} no longer available. Uncheck ${orphanIds.length === 1 ? "it" : "them"} first.`
    : undefined;
  const accessError = accessCapError ?? accessInactiveError ?? orphanError;
  /* Dirty dinilai dari body efektif terkirim, bukan teks mentah
     RHF: nama ber-spasi tepi (masterName memangkasnya menjadi
     nama tersimpan) dan centang OLT yang dikembalikan ke himpunan
     tersimpan lama menyalakan Save untuk simpan tanpa perubahan
     yang tertutup seolah tersimpan (putaran 282, pola F281-22). */
  const watchedFullName = watch("full_name");
  const watchedPassword = watch("password");
  const accessChanged = picked !== null
    && JSON.stringify([...picked].sort((a, b) => a - b)) !== JSON.stringify([...(access.data?.olt_ids ?? [])].sort((a, b) => a - b));
  /* Dirty percobaan ulang dinilai terhadap baris terbuat
     (putaran 298): kata sandi yang sama dengan yang sudah
     terkirim POST tidak dihitung perubahan, sekelas
     pengecualiannya di mutasi. */
  /* Mode buat menilai dirty dari isian sungguhan seperti drawer
     settings lain (formState.isDirty, putaran 438): bentuk lama
     !baselineRow membuat drawer Tambah yang belum disentuh
     selalu dirty, sehingga Escape/Batal membuka konfirmasi
     buang perubahan padahal tidak ada yang diubah, beda dengan
     drawer Ubah tak tersentuh yang langsung tertutup. Centang
     OLT di luar RHF, jadi accessChanged ikut dinilai. */
  const effectiveDirty = !baselineRow
    ? formState.isDirty || accessChanged
    : watchedFullName.trim() !== baselineRow.full_name
      || (isSuper && role !== baselineRow.role)
      || (isSuper && role === "user" && (Number(adminId) || null) !== (baselineRow.admin_id ?? null))
      || (!!watchedPassword && !isSelf && watchedPassword !== createdPasswordRef.current)
      || accessChanged;
  /* Konflik suntingan bersamaan (putaran 288): field dalam
     payload efektif yang juga berubah di server sejak drawer
     dibuka dinyatakan, bukan ditimpa diam-diam. Kata sandi
     write-only tidak dibandingkan. Himpunan akses dinilai
     sekelas: PUT mengganti seluruh himpunan, jadi perubahan
     server atas himpunan yang sama dinyatakan juga. */
  const userStr = (u: UserRow) => ({
    full_name: u.full_name, role: u.role,
    admin_id: roleIs(u.role, "user") && u.admin_id ? String(u.admin_id) : "",
  });
  /* Konflik percobaan ulang dinilai terhadap baris terbuat
     (putaran 298): suntingan operator lain atas pengguna
     baru itu selagi drawer terbuka dinyatakan, bukan ditimpa
     PATCH/PUT percobaan ulang diam-diam. */
  const fieldConflict = !!baselineRow && !!live && snapshotConflict(userStr(baselineRow), {
    full_name: watchedFullName.trim(), role,
    admin_id: role === "user" && adminId ? String(Number(adminId)) : "",
  }, userStr(live), (k) =>
    k === "full_name" ? watchedFullName.trim() !== baselineRow.full_name
      : k === "role" ? isSuper && role !== baselineRow.role
        : isSuper && role === "user" && (Number(adminId) || null) !== (baselineRow.admin_id ?? null));
  const accessConflict = !!baselineRow && picked !== null && accessBaseRef.current !== null && !!access.data
    && accessKey(access.data.olt_ids) !== accessBaseRef.current
    && accessKey(picked) !== accessBaseRef.current
    && accessKey(picked) !== accessKey(access.data.olt_ids);
  const conflict = fieldConflict || accessConflict;
  /* Baris edit yang hilang dari daftar penuh (dihapus dari
     tempat lain selagi drawer terbuka) dinyatakan dan menahan
     simpan: bentuk lama PATCH baris yang sudah tidak ada dan
     berakhir galat umum di kaki drawer, tanpa banner konflik
     karena baris hidupnya kosong (putaran 294, pola dialog
     hapus putaran 290). Daftar terpotong tidak menilai hilang:
     baris di luar potongan memang tidak terlihat. */
  const editGone = !!edit && allUsers.isSuccess && !allUsers.data?.truncated && !live;
  /* Pengguna terbuat yang hilang sesudah pernah terlihat
     (putaran 298) menahan percobaan ulang beralasan yang
     sama: PATCH/PUT ke baris terhapus berakhir galat umum
     tanpa sebab yang terbaca. */
  const rowGone = editGone || createdGone;
  const goneBlock = rowGone
    ? "This user no longer appears in the list. Close this drawer and check the list again."
    : undefined;
  /* Sebab kaki hanya penahan yang belum tampil di mana pun
     (putaran 590, pola speed profile putaran 589): baris
     hilang tampil sebagai banner, demote sebagai galat isian
     Role, induk sebagai galat isian Parent Admin, duplikat
     username sebagai galat isian Username, dan galat akses
     sebagai galat grup Managed OLTs, mengulangnya di kaki
     drawer menduplikasi kalimat yang sama. Yang tinggal di
     kaki: daftar pengguna masih dimuat (usernamePending,
     memang hanya di kaki sejak putaran 586), galat akses
     saat grupnya tersembunyi karena peran User, dan akses
     gagal dimuat saat notanya tidak tampil (grup tersembunyi
     atau daftar OLT yang gagal lebih dulu dinyatakan).
     Penahan Save tetap rantai penuh di disabled bawah. */
  const footerBlock = usernamePending
    ?? (role === "user" ? accessError : undefined)
    ?? (baselineRow && access.isError && (role === "user" || olts.isError)
      ? "This user's OLT access failed to load, so Save is disabled to keep the saved access from being overwritten by an incomplete list."
      : undefined);

  return (
    <DrawerShell
      title={edit ? `Edit ${usernameOf(edit)}` : "Add user"}
      dirty={effectiveDirty}
      /* Akses OLT pengguna yang diubah gagal dimuat: Simpan mati supaya
         daftar akses yang tidak lengkap tidak menimpa akses tersimpan. */
      disabled={(baselineRow ? !effectiveDirty : false)
        || !!goneBlock || (!!baselineRow && access.isError) || !!demoteBlock || !!parentError || !!usernameError || !!usernamePending || !!accessError}
      disabledReason={footerBlock}
      onClose={onClose}
      onSubmit={() => void handleSubmit((f) => save.mutate(f))()}
      busy={save.isPending}
      error={save.isError ? save.error.message : undefined}
    >
              {rowGone && <NoticeBanner tone="warn" role="status" className="mb-4">This user no longer appears in the list. They may have been deleted while you were editing; close this drawer and check the list again.</NoticeBanner>}
              {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This user changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields{accessConflict ? ", and replaces the OLT access set" : ""}; review before saving.</NoticeBanner>}
              {createdUser && !createdGone && <NoticeBanner tone="warn" role="status" className="mb-4">This user was already created, but the previous save did not finish. Saving again applies only the remaining changes.</NoticeBanner>}
              {!edit && (
                <Field label="Username" required error={formState.errors.username?.message ?? usernameError}
                       hint={createdUser ? "The username can no longer be changed." : undefined}>
                  <input className={monoInput} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: operator1" disabled={!!createdUser} {...register("username")} />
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
                       hint={baselineRow && roleIs(role, "user") && !roleIs(baselineRow.role, "user") && (access.data?.olt_ids.length ?? 0) > 0
                         ? "Shared OLT access will be removed when this user is demoted to User." : undefined}>
                  <select className={input} {...register("role")}>
                    {/* Nilai peran tersimpan di luar opsi tampil
                        sebagai opsi cadangan: tanpa ini select
                        mengaku opsi pertama padahal nilai
                        formulirnya lain (putaran 272). */}
                    {role && !["user", "admin", "superadmin"].includes(role) && (
                      /* Label opsi tersimpan lewat roleLabel:
                         peran spasi-saja lama menjadi " (saved)"
                         berawalan spasi (putaran 656). */
                      <option value={role}>{roleLabel(role)} (saved)</option>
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
                /* Tanpa Admin aktif yang bisa dipilih (instalasi
                   baru: peran bawaan drawer User, daftar Admin
                   kosong atau semuanya nonaktif) select ini jalan
                   buntu: kirim hanya menjawab "Select a parent
                   Admin" padahal tidak ada yang bisa dipilih.
                   Petunjuknya menyebut jalan keluarnya seperti
                   hint opsi kosong drawer Preset/Splitter.
                   Daftar terpotong tidak menilai kosong: Admin
                   aktif bisa berada di luar baris termuat
                   (putaran 483). */
                <Field label="Parent Admin" required error={formState.errors.admin_id?.message ?? parentError}
                       hint={admins.isSuccess && !admins.data?.truncated && !parentOptions.some((a) => a.is_active)
                         ? "No active Admin available yet. Create or enable an Admin first, or choose another role."
                         : undefined}>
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
                  <select className={input} aria-describedby={admins.isPending || admins.isError || admins.data?.truncated ? "user-admin-note" : undefined} {...register("admin_id")}>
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
                          : baselineRow && adminId === String(baselineRow.id)
                            ? `${usernameOf(baselineRow)} (own account)`
                            : admins.isError || admins.data?.truncated
                              ? `Saved Admin (id ${adminId})`
                              : `Admin unavailable (id ${adminId})`}
                      </option>
                    )}
                    {parentOptions.map((a) => (
                      <option key={a.id} value={a.id} disabled={!a.is_active}>{usernameOf(a)}{a.is_active ? "" : " (inactive)"}</option>
                    ))}
                  </select>
                  <FilterStateNote id="user-admin-note" loading={admins.isPending} error={admins.isError ? admins.error.message : undefined}
                                   onRetry={() => admins.refetch()} retryBusy={admins.isFetching} label="Admin" truncated={listTruncation(admins.data)} />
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
                              /* Tepat 200 tercentang: centang baru mati
                                 pada batas backend, jadi sebabnya
                                 disebut di hint grupnya; di atas 200
                                 galat accessCapError yang berbicara
                                 (putaran 310). */
                              : oltIds.length === 200
                                ? "200 OLTs are checked, the maximum that can be assigned. Uncheck one to choose another."
                              : !olts.isError && !access.isError && !olts.isPending && !(baselineRow && access.isPending) && (olts.data?.items ?? []).length > 0
                                ? "OLTs owned by this user are always checked." : undefined}>
                  {olts.isError ? (
                    <FilterStateNote error="Failed to load the OLT list." onRetry={() => olts.refetch()} retryBusy={olts.isFetching} label="OLT" />
                  ) : access.isError ? (
                    <FilterStateNote error="Failed to load this user's OLT access." onRetry={() => access.refetch()} retryBusy={access.isFetching} label="OLT access" />
                  ) : olts.isPending || (!!baselineRow && access.isPending) ? (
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
                  ) : (olts.data?.items ?? []).length === 0 ? (
                    <p className={`mt-1.5 ${mutedText}`}>No OLTs registered yet.</p>
                  ) : (
                    /* Wilayah gulir fokusabel berlabel (putaran 336,
                       pola tabel Installed ONUs putaran 334): saat
                       pengguna nonaktif semua centang mati, jadi
                       tanpa perhentian keyboard ini baris di bawah
                       lipatan max-h-64 tidak bisa digulir keyboard
                       sama sekali. */
                    <div tabIndex={0} role="region" aria-label="Managed OLTs list" className="flex max-h-64 flex-col gap-2 overflow-y-auto overscroll-contain rounded-md border border-subtle p-3 outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
                      {/* overscroll-contain setoken daftar opsi popover
                          MultiFilter: gulir daftar ini yang mentok tidak
                          merambat menggerakkan badan drawer di belakangnya
                          (putaran 222). */}
                      {(olts.data?.items ?? []).map((o) => {
                        /* OLT milik pengguna ini sendiri tidak punya
                           baris olt_access (backend mengecualikannya
                           saat simpan), jadi centangnya diturunkan
                           dari kepemilikan dan dikunci: bentuk lama
                           menampilkannya tidak tercentang saat drawer
                           dibuka lagi sesudah simpan, terbaca seperti
                           centangnya hilang (laporan pengguna
                           2026-12-15). */
                        const owned = !!baselineRow && o.owner_id === baselineRow.id;
                        return (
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
                            checked={owned || oltIds.includes(o.id)}
                            /* Centang baru mati pada batas 200 backend;
                               melepas centang tetap bisa (putaran 272).
                               Seluruh daftar mati untuk pengguna
                               nonaktif: backend menolak penerima
                               akses nonaktif. */
                            disabled={owned || accessInactive || (!oltIds.includes(o.id) && oltIds.length >= 200)}
                            onChange={() => toggleOlt(o.id)}
                          />
                          <span className="min-w-0 break-words">{oltNameOf(o)}</span>
                          {owned && <span className={`shrink-0 ${mutedTextXs}`}>Owner</span>}
                          <span className={`ml-auto shrink-0 font-mono-num ${mutedTextXs}`}>{o.host}</span>
                        </label>
                        );
                      })}
                      {/* Akses tersimpan ke OLT yang sudah tidak ada di
                          daftar tetap tampil tercentang berlabel
                          keadaannya: id yatim lama tidak terlihat tetapi
                          ikut terkirim pada centang pertama berikutnya
                          (putaran 262). */}
                      {oltIds.filter((id) => !(olts.data?.items ?? []).some((o) => o.id === id)).map((id) => (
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
                          <span className="min-w-0 break-words">{olts.data?.truncated ? `Saved OLT (id ${id})` : `OLT unavailable (id ${id})`}</span>
                        </label>
                      ))}
                    </div>
                  )}
                  <MasterListNote list={olts.data} noun="OLTs" hint="OLTs beyond the loaded rows cannot be checked here." variant="inline" className="mb-0" />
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
  /* Filter peran hidup di alamat seperti pon ONU Types
     (putaran 258): refresh lama membuangnya. Nilai sah hanya
     peran yang memang ditawarkan select aktor ini: role
     superadmin di alamat seorang Admin lama akan menyaring
     daftar kosong sementara selectnya mengaku "All roles"
     karena opsi itu tidak dirender untuk Admin (putaran 280). */
  const [params, setParams] = useSearchParams();
  const allowedRoles = roleIs(me.role, "superadmin") ? ["superadmin", "admin", "user"] : ["user"];
  const rawRole = params.get("role") ?? "";
  const role = allowedRoles.includes(rawRole) ? rawRole : "";
  /* Pencarian dan halaman ikut hidup di alamat {role, q, page}
     seperti daftar OLT (putaran 282): refresh dan kembali dari
     drawer lama membuang pencarian serta halaman padahal
     saringan perannya bertahan (putaran 284). q disanitasi
     seperti q daftar lain: kontrol dibuang, jepit 200 code
     point. */
  const rawQ = params.get("q") ?? "";
  const q = [...rawQ].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 200).join("");
  const rawPage = Number(params.get("page"));
  const page = Number.isFinite(rawPage) && rawPage >= 1 ? Math.min(10000, Math.floor(rawPage)) : 1;
  const setRole = (v: string) => {
    const p = new URLSearchParams();
    if (v !== "") p.set("role", v);
    if (q !== "") p.set("q", q);
    setParams(p, { replace: true });
  };
  const setQ = (v: string) => {
    const p = new URLSearchParams();
    if (role !== "") p.set("role", role);
    if (v !== "") p.set("q", v);
    setParams(p, { replace: true });
  };
  const setPage = (v: number) => {
    const p = new URLSearchParams();
    if (role !== "") p.set("role", role);
    if (q !== "") p.set("q", q);
    if (v > 1) p.set("page", String(v));
    setParams(p, { replace: true });
  };
  /* Alamat dibangun ulang dari whitelist {role, q, page} saja:
     kunci asing dan duplikat ikut dibuang (putaran 276, pola
     Graph Data putaran 275). */
  useEffect(() => {
    const clean = new URLSearchParams();
    if (role !== "") clean.set("role", role);
    if (q !== "") clean.set("q", q);
    if (params.get("page") !== null) clean.set("page", String(page));
    if (clean.toString() !== params.toString()) setParams(clean, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  /* Kotak cari terkontrol + debounce 300ms seperti ONU Types:
     pencarian kini menyaring di server, jadi tiap ketikan
     tanpa debounce adalah satu permintaan API (putaran 302). */
  const [searchText, setSearchText] = useState(q);
  useEffect(() => { setSearchText(q); }, [q]);
  useEffect(() => {
    if (searchText === q) return;
    const t = setTimeout(() => setQ(searchText), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchText]);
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
  const dialogWatch = off !== null || del !== null || reset !== null;
  const users = useUsers(role, isManager, dialogWatch, q);
  /* Daftar tanpa filter peran untuk menghitung penjaga nonaktif/hapus
     dan demote (anak per admin_id, Superadmin aktif): daftar terfilter
     peran menyembunyikan baris yang justru menentukan halangannya.
     Saat filter peran kosong queryKey-nya sama dengan users, jadi
     tidak ada muat ganda. */
  const allUsers = useUsers("", isManager, dialogWatch);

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
        `[aria-label="${vars.is_active ? "Disable" : "Enable"} ${usernameOf(vars.u)}"]`));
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
    onSuccess: (r, u) => { invalidate(); setReset(null); setTemp({ password: r.password, username: usernameOf(u) }); },
  });

  const term = q.trim().toLowerCase();
  /* Baris tampil adalah hasil pencarian server (putaran 302):
     saringan klien lama di atas daftar terplafon membuang user
     di luar baris termuat dari hasil pencarian. */
  const rows = users.data?.items ?? [];

  // Daftar pengguna terpaginasi 20 per halaman seperti daftar
  // settings lain; penjaga nonaktif/hapus tetap dihitung dari
  // allRows tanpa filter di bawah, bukan dari halaman ini.
  const PAGE_SIZE = 20;
  /* Halaman hidup di alamat (di atas): ganti pencarian atau
     peran membuang parameter page, jadi tidak ada reset lokal. */
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = rows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  /* Segmen Parent kartu mobile hanya bila ada pengguna berinduk
     di daftar tersaring, pola hasMgmtVlan profil TR-069
     (putaran 613): tanpa itu kartu Admin/Superadmin ikut
     menyatakan no parent admin yang memang tidak berlaku
     baginya, tetapi bila ada yang berinduk, kartu tanpa induk
     harus menyatakannya supaya tidak terbaca belum diketahui
     (putaran 614). */
  /* Username induk spasi-saja bukan induk (putaran 622): ia ikut
     menghidupkan segmen Parent di semua kartu dan tampil
     kosong di kartunya sendiri, padahal kolom desktop lewat
     orDashSr sudah menilainya kosong. */
  const hasParent = rows.some((u) => u.admin_username?.trim());

  // Menu already hides this page for role "user"; a typed URL stops here (backend also 403s).
  if (!isManager) return <Navigate to="/" replace />;

  /* Drawer Add/Edit dan konfirmasi Reset/Disable/Delete dibuka
     manual dari keadaan halaman ini, bukan Dialog.Trigger
     Radix, jadi pemicunya menyatakan haspopup dan expanded
     dialognya sendiri seperti pemicu Splitters (putaran 376,
     pola putaran 374). Node Add yang sama dipakai judul dan
     keadaan kosong, jadi satu penanda di sini menutup
     keduanya. Disable/Delete terhalang tetap membuka
     konfirmasi yang menyebut sebabnya, jadi haspopup-nya
     tidak bersyarat; Enable tidak membuka dialog apa pun
     (mutasi langsung), jadi tidak mengklaim haspopup. */
  const addButton = (
    <Button variant="fiber" data-add-user aria-haspopup="dialog" aria-expanded={drawer !== null && drawer.edit === null} onClick={() => setDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add user</Button>
  );
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. Pencarian/filter aktif
   * bukan keadaan kosong sungguhan: tombol judul tetap tampil dan teks
   * kosong menyatakan tidak ada yang cocok, bukan "belum ada". */
  const filtering = term !== "" || role !== "";
  /* Placeholder adalah baris filter sebelumnya (putaran 318). */
  const isEmpty = users.isSuccess && !users.isPlaceholderData && rows.length === 0 && !filtering;
  /* Satu handler Reset filter untuk toolbar dan keadaan kosong;
     fokus kembali ke isian cari karena tombolnya melepas
     dirinya sendiri sesudah daftar terisi lagi. */
  const resetFilters = () => {
    /* Satu setParams untuk semua saringan, pola ONU Types
       putaran 439: setQ("") lalu setRole("") lama masing-
       masing mempertahankan saringan lain dari closure yang
       sama, jadi panggilan kedua menimpa yang pertama dan
       q bertahan sesudah Reset. searchText ikut dikosongkan
       supaya debounce yang masih menunggu tidak
       menghidupkan q lama lagi. */
    setSearchText("");
    setParams(new URLSearchParams(), { replace: true });
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };
  /* Try Again TableCard yang berhasil melepas keadaan galat
     atau banner basi dari DOM bersama tombol yang terfokus,
     jadi fokus jatuh ke body tepat saat daftar pulih; pindah
     ke isian cari, kontrol pertama halaman yang sama dengan
     tujuan Reset filters, ditunda satu frame; Try Again yang
     gagal lagi tetap dipulihkan Button ke tombolnya sendiri
     (pola Logs putaran 502). */
  const retryUsers = async () => {
    const r = await users.refetch();
    if (!r.isError) requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };
  /* Penjaga backend (_check_deactivable) menolak menonaktifkan/menghapus
     pengguna yang masih memiliki OLT (peran apa pun), masih punya User
     di bawahnya, atau Superadmin aktif terakhir, dengan urutan cek yang
     sama. Ketiganya terhitung dari daftar tanpa filter peran, jadi
     tombolnya terhalang sejak daftar dan dialognya menjelaskan
     halangannya (tooltip tombol disabled tidak pernah tampil, apalagi
     di sentuh); backend tetap penegak terakhir bila datanya berubah
     di antara muat dan klik. */
  const allRows = allUsers.data?.items ?? users.data?.items ?? [];
  const childCount = (id: number) => allRows.filter((r) => r.admin_id === id).length;
  const activeSuperadmins = allRows.filter((r) => roleIs(r.role, "superadmin") && r.is_active).length;
  const blockFor = (u: UserRow): { reason: string; guidance: string } | undefined => {
    if (u.olt_count > 0)
      return { reason: `Still owns ${nf.format(u.olt_count)} ${pluralUnit("OLT", u.olt_count)}, cannot be disabled or deleted`, guidance: u.olt_count === 1 ? "Move ownership of that OLT first" : "Move ownership of those OLTs first" };
    /* Daftar tanpa filter yang gagal membuat hitungan anak dan
       Superadmin aktif jatuh ke daftar terfilter peran yang
       salah: nonaktif/hapus tertahan sampai terverifikasi
       (putaran 272). */
    /* Daftar tanpa filter terpotong plafon master (putaran
       286): hitungan anak dan Superadmin aktif bisa kurang
       dari sebenarnya, jadi penjaga yang sama tertahan. */
    if (allUsers.isError || allUsers.isPending || allUsers.data?.truncated)
      return { reason: "User guards could not be verified yet, cannot be disabled or deleted yet", guidance: "Wait for the full user list to load first" };
    const kids = childCount(u.id);
    if (kids > 0)
      return { reason: `Still has ${nf.format(kids)} ${pluralUnit("User", kids)} under them, cannot be disabled or deleted`, guidance: kids === 1 ? "Delete or move the User under them first" : "Delete or move the Users under them first" };
    if (roleIs(u.role, "superadmin") && u.is_active && activeSuperadmins <= 1)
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
    if (!roleIs(u.role, "user") || u.admin_id === null) return undefined;
    /* Daftar tanpa filter yang masih dimuat/gagal bukan bukti
       induknya sah (putaran 300): bentuk lama mengembalikan
       undefined selama !isSuccess sehingga Enable lolos. */
    if (allUsers.isPending) return "The user list is still loading, so the parent Admin could not be verified yet";
    if (allUsers.isError) return "The user list failed to load, so the parent Admin could not be verified yet";
    if (!allUsers.isSuccess) return undefined;
    /* Induk di luar baris termuat daftar terpotong belum tentu
       tidak aktif: vonisnya belum terverifikasi, bukan vonis
       induk tidak sah (putaran 286). */
    if (allUsers.data?.truncated && !allRows.some((r) => r.id === u.admin_id))
      return "The user list is incomplete, so the parent Admin could not be verified yet";
    const parent = allRows.find((r) => r.id === u.admin_id);
    return parent && roleIs(parent.role, "admin") && parent.is_active
      ? undefined
      : "Parent Admin is not an active Admin; move this User to an active Admin first or activate the parent";
  };
  /* Baris hidup dialog nonaktif/hapus/reset (putaran 290):
     blockFor menilai olt_count, peran, dan is_active baris
     yang diberikan; potret klik lama bisa mengaku bebas
     padahal pengguna baru menerima OLT atau menjadi
     Superadmin aktif terakhir dari tab lain. Baris hilang
     dari daftar utuh berarti sudah tidak ada di daftar. */
  const liveOf = (u: UserRow | null) => (u ? liveRowById(allRows, u.id) : undefined);
  const goneOf = (u: UserRow | null) => !!u && allUsers.isSuccess && !allUsers.isPlaceholderData && !allUsers.data?.truncated && !liveOf(u);
  const offShown = liveOf(off) ?? off;
  const delShown = liveOf(del) ?? del;
  const resetShown = liveOf(reset) ?? reset;
  const offGone = goneOf(off);
  const delGone = goneOf(del);
  const resetGone = goneOf(reset);
  const offBlock = offShown ? blockFor(offShown) : undefined;
  const delBlock = delShown ? blockFor(delShown) : undefined;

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
        <SearchField value={searchText} onChange={setSearchText} maxLength={200}
                     placeholder="Search username or name…" ariaLabel="Search username or name…" />
        {/* Nama select diawali label terlihat Role, pola Zone
            filter Splitters: "Filter by role" lama tidak diawali
            teks terlihatnya sehingga perintah suara menyebut Role
            yang tidak membuka nama aksesibelnya (putaran 360). */}
        <label className={`${filterLabel} w-full sm:w-auto`}>
          Role
          <select
            value={role}
            onChange={(e) => setRole(e.target.value)}
            aria-label="Role filter"
            className={filterInput}
          >
            <option value="">All roles</option>
            {roleIs(me.role, "superadmin") && <option value="superadmin">{ROLE_LABEL.superadmin}</option>}
            {roleIs(me.role, "superadmin") && <option value="admin">{ROLE_LABEL.admin}</option>}
            <option value="user">{ROLE_LABEL.user}</option>
          </select>
        </label>
        {/* Reset toolbar saat filter aktif dan hasil tidak kosong,
            pola Configured dan Unconfigured (putaran 122).
            Di bawah sm label Role selebar baris sehingga Reset
            turun ke baris sendiri di tepi kiri; bantalan px-4
            tombol md lama menjorokkan teksnya 16px dari tepi
            isian dan kartu di atas-bawahnya (tangkapan
            putaran 466), jadi bantalan mendatarnya dilepas
            di bawah sm seperti Reset Logs putaran 465.
            Reset ikut tampil selagi muat awal atau placeholder
            kosong berjalan dan pada galat muat awal tanpa data
            (putaran 575, pola Logs putaran 574): syarat lama
            hanya sesudah baris tiba membuat baris Reset mobile
            44px plus celah 16px muncul belakangan dan kartu
            pertama melompat turun 60px, dan keadaan galatnya
            hanya memegang Try Again tanpa jalan keluar satu
            klik dari filter aktif. Hasil kosong yang sudah tiba
            tetap hanya Reset empty state, tanpa duplikasi. */}
        {filtering && (rows.length > 0 || users.isPending
          || (users.isPlaceholderData && !users.isError && rows.length === 0)
          || (users.isError && !users.data)) && (
          <Button variant="quiet" className="max-sm:px-0" onClick={resetFilters}>Reset filters</Button>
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
        <NoticeBanner tone="down" className="mb-6">Failed to enable {usernameOf(setActive.variables.u)}: {setActive.error.message}</NoticeBanner>
      )}

      <MasterListNote list={users.data} noun="users" hint="Use search or the role filter to narrow the list." className="mb-6" />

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
        /* Kartu pengguna lain tanpa sebab terhalang 266px, bukan
           248px, saat kartu di bawah 350px (putaran 558): baris
           meta OLT dan login terakhir butuh kartu sekitar 350px
           sebaris, di bawahnya segmen relatif login patah ke
           baris kedua dan blok meta 59px berbanding 39px.
           Rentangnya viewport di bawah 390px (kartu selebar
           layar dikurang 40px) dan kartu dua kolom sm 640
           sampai 779px (kartu 280 sampai 349px); terukur live
           kartu terhalang 308px pada 320-350 dan 640-705px
           (meta patah plus sebab dua baris), 290px pada
           355-385 dan 710-770px (meta patah, sebab sebaris),
           271px mulai 390 dan 780px, jadi tanpa sebabnya
           266px di rentang patah dan 248px di rentang lain.
           Skeleton tetap 248px lama membuat empat kartu
           melompat 72px saat data tiba di rentang patah.
           Rentang tidak tumpang tindih seperti Unconfigured
           putaran 543: max-[390px] berarti di bawah 390px,
           jadi 248px mulai tepat 390 dan 780px. */
        cardSkeletonClass="max-[390px]:h-[266px] min-[390px]:max-sm:h-[248px] sm:max-[780px]:h-[266px] min-[780px]:max-lg:h-[248px]"
        query={{ ...users, data: pageRows, refetch: retryUsers }}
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
          /* Kepala jamak: selnya hitungan OLT yang dikelola,
             bukan nama OLT seperti kolom Target OLT di Logs;
             tunggal lama terbaca identitas dan menyimpang dari
             subjudul halaman serta drawer Managed OLTs
             (putaran 649). */
          { label: "OLTs", className: "w-[5%] text-right" }, { label: "Active", className: "w-[10%] text-center 2xl:w-[9%]" },
          // Dua kolom tanggal 13%: tanggal mono Inggris
          // "10 Dec 2026, 00:26" (18 karakter, ±144px teks
          // sesudah letter-spacing font-mono-num) butuh
          // ±172px termasuk bantalan sel; 12% lama
          // (±171px di tabel 2xl ±1424px) mematahkannya dua
          // baris sesudah koma di kedua kolom (tangkapan
          // sebelum putaran 250) sementara Logs 16% dan
          // Unconfigured 17% menampilkannya sebaris. 13%
          // memberi ±185px di 2xl dan 173px di xl 1280
          // (ruang isi 145px, tanggal utuh sebaris).
          // Di bawah xl Parent Admin dan Created tersembunyi,
          // jadi jumlah persen kolom terlihat hanya 80 dan
          // 13% terukur 153px di lg 1024 (tabel 943px, ruang
          // isi 125px): tanggal patah sesudah koma dan baris
          // diri sendiri meninggi 67px menjadi 85px, padahal
          // Username/Name/Role/Active/Actions berlebih ruang
          // (pill terlebar 85px di ruang isi 102px, grid aksi
          // 134px di ruang isi 196px). Last login 16% khusus
          // di bawah xl memberi ±182px (ruang isi ±154px),
          // kolom lain menyusut sebanding 80/83 dan semuanya
          // tetap di atas kebutuhan isinya; mulai xl kembali
          // 13% karena Parent Admin ikut tampil.
          // Ruangnya dari Aksi 2xl 25% menjadi 23% (±327px,
          // tetap di atas kebutuhan empat aksinya ±260px).
          // Admin induk tampil mulai xl dan Dibuat mulai 2xl: pada
          // 1024-1279 ruangnya dipakai pill Peran/Aktif dan grid Aksi
          // yang tidak boleh meluber; kedua nilai tetap ada di kartu
          // di bawah lg dan di drawer Ubah.
          { label: "Last login", className: "w-[13%] text-right max-xl:w-[16%]" }, { label: "Created", className: "hidden w-[13%] text-right 2xl:table-cell" },
          { label: "Actions", className: "w-[19%] text-right 2xl:w-[23%]" },
        ]}
        card={(u) => (
          <MobileCard key={u.id}>
            {/* gap-3: jarak judul ke kapsul 12px, satu bahasa
                kepala kartu mobile rute fokus (putaran 136). */}
            {/* Nama kosong/spasi-saja tidak boleh jadi judul kartu
                kosong: jatuh ke username hasil trim, dan bila
                keduanya kosong dinyatakan no name yet, dinilai
                hasil trim seperti identitas lain (putaran 633). */}
            <MobileCardHead title={u.full_name.trim() || u.username.trim() || "no name yet"}>
              <ActivePill active={u.is_active} />
            </MobileCardHead>
            {/* Username mono (kode), peran sans (kata): pembungkus
                mono lama ikut memono-kan label peran (putaran 88).
                Username yang sama dengan nama di judul kartu tidak
                diulang sebagai segmen: kartu noc live terbaca
                "noc" lalu "noc · Admin", identitas yang sama dua
                kali berurutan tanpa keterangan baru (putaran 625).
                Perbandingan hasil trim tanpa peka huruf besar,
                jadi nama "NOC" dan username "noc" juga satu. */}
            <p className={`${cardMetaFirst} break-words`}>
              <MetaSegments segments={[
                ...((u.full_name.trim() || u.username.trim()).toLowerCase() === u.username.trim().toLowerCase()
                  ? []
                  : [<span className="font-mono-num">{u.username.trim()}</span>]),
                roleLabel(u.role),
                /* Admin induk berlabel seperti kolom Parent Admin
                   desktop: username kedua polos sesudah username
                   pemilik kartu terbaca dua identitas tanpa
                   hubungan. Kosongnya dinyatakan no parent admin
                   bila ada pengguna lain berinduk (hasParent di
                   atas), bukan dilewatkan diam-diam seperti
                   sebelum putaran 614. */
                ...(hasParent ? [u.admin_username?.trim() ? <span>Parent <span className="font-mono-num break-all">{u.admin_username}</span></span> : "no parent admin"] : []),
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
                <span className="whitespace-nowrap">OLT {roleIs(u.role, "user") ? OLT_NA_USER : <span className="font-mono-num">{nf.format(u.olt_count)}</span>}</span>,
                /* Belum pernah login tampil strip bersalinan
                   sr-only "belum tercatat" seperti PairedTime
                   desktop halaman ini (putaran 210). */
                <span className="whitespace-nowrap">Last login {u.last_login_at ? <span className="font-mono-num">{fmtDateTime(u.last_login_at)}</span> : dashSr("not recorded yet")}</span>,
                ...(u.last_login_at ? [<span className={monoNowrap}>{fmtAgo(u.last_login_at)}</span>] : []),
              ]} />
              {/* Relatif Created ikut seperti PairedTime desktop dan
                  segmen Last login di atasnya: absolut saja di kartu
                  mobile membuat umur akun harus dihitung sendiri
                  (putaran 610). */}
              <span className="block whitespace-nowrap">Created <span className="font-mono-num">{fmtDateTime(u.created_at)}</span> · <span className="font-mono-num">{fmtAgo(u.created_at)}</span></span>
            </p>
            {/* Kartu sentuh: aksi berbingkai (secondary/danger) supaya
                area sentuh 44px terlihat sebagai tombol, bukan teks
                tautan; baris tabel desktop tetap quiet. Grid dua kolom
                (cardActions bersama): empat aksi tersusun 2x2, bukan
                flex-wrap yang menyisakan Hapus yatim di baris kedua.
                Kartu diri sendiri hanya punya Ubah, melebar penuh. */}
            <div className={cardActions}>
              <Button size="sm" variant="secondary" className={`w-full ${u.id === me.id ? "col-span-2" : ""}`} aria-label={`Edit ${usernameOf(u)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === u.id} onClick={() => setDrawer({ edit: u })}>Edit</Button>
              {u.id !== me.id && (
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Reset password ${usernameOf(u)}`} aria-haspopup="dialog" aria-expanded={reset?.id === u.id} onClick={() => setReset(u)}>Reset</Button>
              )}
              {/* Mutasi bersama menonaktifkan Aktifkan semua baris:
                  baris bukan sasaran menyebut sebab tunggunya di
                  nama aksesibel (putaran 204, pola Refresh semua
                  putaran 203) dan title seperti sebab enableBlock
                  di rantai yang sama, bukan hanya aria-label
                  (putaran 385). */}
              {u.id !== me.id && (u.is_active ? (
                <Button size="sm" variant="secondary" className="w-full" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Disable ${usernameOf(u)} (${oltBlock(u)})` : `Disable ${usernameOf(u)}`} aria-haspopup="dialog" aria-expanded={off?.id === u.id} onClick={() => { setActive.reset(); setOff(u); }}>Disable</Button>
              ) : (
                <Button size="sm" variant="secondary" className="w-full" blocked={!!enableBlock(u)} title={enableBlock(u) ?? (setActive.isPending && setActive.variables?.u.id !== u.id ? "Waiting for another user change to finish." : undefined)} aria-label={enableBlock(u) ? `Enable ${usernameOf(u)} (${enableBlock(u)})` : setActive.isPending && setActive.variables?.u.id !== u.id ? `Enable ${usernameOf(u)} (waiting for another user change to finish)` : `Enable ${usernameOf(u)}`} disabled={setActive.isPending} busy={setActive.isPending && setActive.variables?.u.id === u.id} onClick={() => { if (enableBlock(u)) return; setActive.mutate({ u, is_active: true }); }}>Enable</Button>
              ))}
              {u.id !== me.id && (
                <Button size="sm" variant="danger" className="w-full" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Delete ${usernameOf(u)} (${oltBlock(u)})` : `Delete ${usernameOf(u)}`} aria-haspopup="dialog" aria-expanded={del?.id === u.id} onClick={() => setDel(u)}>Delete</Button>
              )}
            </div>
            {/* Sebab aksi terhalang terlihat di kartu, bukan hanya
                title dan dialog sesudah klik (putaran 328, pola
                F327): Enable yang terhalang bahkan tidak membuka
                dialog apa pun, jadi tanpa baris ini ketukan pada
                tombol bergaris titik tidak menjawab apa pun yang
                terlihat. */}
            {u.id !== me.id && (u.is_active ? oltBlock(u) : enableBlock(u)) && (
              <p className={`mt-1.5 ${mutedText}`} role="status">{u.is_active ? oltBlock(u) : enableBlock(u)}</p>
            )}
          </MobileCard>
        )}
        row={(u) => (
          <tr key={u.id}>
            {/* Username dan nama kosong/spasi-saja dinyatakan strip
                bersebab, bukan sel kosong polos (putaran 633). */}
            <td className={monoBreak}>{orDashSr(u.username, "no username yet")}</td>
            <td className={strongBreak}>{orDashSr(u.full_name, "no name yet")}</td>
            <td className="text-center">
              <TonePill tone={roleIs(u.role, "superadmin") ? "warn" : "idle"} dot={false}>{roleLabel(u.role)}</TonePill>
            </td>
            <td className={`hidden ${monoBreak} xl:table-cell`}>{orDashSr(u.admin_username, "no parent admin")}</td>
            <td className={monoRight}>{roleIs(u.role, "user") ? OLT_NA_USER : nf.format(u.olt_count)}</td>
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
                <Button size="sm" variant="quiet" aria-label={`Edit ${usernameOf(u)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === u.id} onClick={() => setDrawer({ edit: u })}>Edit</Button>
                {u.id !== me.id && (
                  <Button size="sm" variant="quiet" aria-label={`Reset password ${usernameOf(u)}`} aria-haspopup="dialog" aria-expanded={reset?.id === u.id} onClick={() => setReset(u)}>Reset</Button>
                )}
                {u.id !== me.id && (
                  u.is_active ? (
                    <Button size="sm" variant="quiet" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Disable ${usernameOf(u)} (${oltBlock(u)})` : `Disable ${usernameOf(u)}`} aria-haspopup="dialog" aria-expanded={off?.id === u.id} onClick={() => { setActive.reset(); setOff(u); }}>Disable</Button>
                  ) : (
                    <Button
                      size="sm"
                      variant="quiet"
                      blocked={!!enableBlock(u)}
                      title={enableBlock(u) ?? (setActive.isPending && setActive.variables?.u.id !== u.id ? "Waiting for another user change to finish." : undefined)}
                      aria-label={enableBlock(u) ? `Enable ${usernameOf(u)} (${enableBlock(u)})` : setActive.isPending && setActive.variables?.u.id !== u.id ? `Enable ${usernameOf(u)} (waiting for another user change to finish)` : `Enable ${usernameOf(u)}`}
                      disabled={setActive.isPending}
                      busy={setActive.isPending && setActive.variables?.u.id === u.id}
                      onClick={() => { if (enableBlock(u)) return; setActive.mutate({ u, is_active: true }); }}
                    >
                      Enable
                    </Button>
                  )
                )}
                {u.id !== me.id && (
                  <Button size="sm" variant="dangerQuiet" blocked={!!oltBlock(u)} title={oltBlock(u)} aria-label={oltBlock(u) ? `Delete ${usernameOf(u)} (${oltBlock(u)})` : `Delete ${usernameOf(u)}`} aria-haspopup="dialog" aria-expanded={del?.id === u.id} onClick={() => setDel(u)}>Delete</Button>
                )}
              </div>
              {/* Sebab terhalang terlihat di bawah aksi baris
                  seperti kartu mobile (putaran 328): tombol
                  bergaris titik tanpa sebab terbaca nonaktif
                  tanpa penjelasan sampai dialog dibuka, dan
                  Enable terhalang tidak membuka dialog. */}
              {u.id !== me.id && (u.is_active ? oltBlock(u) : enableBlock(u)) && (
                <span className={`mt-1.5 block break-words text-right ${mutedText}`} role="status">{u.is_active ? oltBlock(u) : enableBlock(u)}</span>
              )}
            </td>
          </tr>
        )}
      />

      {/* Footer hitungan tampil juga untuk satu halaman (pola
          Configured dan Logs): pencarian satu halaman tetap
          mengumumkan jumlah hasilnya, pagernya saja yang menunggu
          halaman kedua. */}
      {users.data && (
      /* Footer ikut teredup selagi placeholder (putaran 318). */
      <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={rows.length} unit="users" busy={users.isPlaceholderData} totalNote={users.data?.truncated ? `counted from loaded rows (list incomplete: first ${nf.format(users.data.items.length)} of ${nf.format(users.data.total ?? 0)} matching users).` : undefined}>
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="User list pagination" />}
        </PageFooter>
      )}

      {drawer && <UserDrawer edit={drawer.edit} childCount={drawer.edit ? childCount(drawer.edit.id) : 0} activeSuperadmins={activeSuperadmins} guardsUnverified={allUsers.isPending || allUsers.isError || !!allUsers.data?.truncated} onClose={() => setDrawer(null)} />}
      {off && offShown && (
        <Confirm
          title={`Disable ${usernameOf(offShown)}?`}
          body={offGone
            ? "This user no longer appears in the list. Close this dialog and check the list again."
            : offBlock
            ? `${offBlock.reason}. ${offBlock.guidance} before this user can be disabled.`
            : "The user is not deleted, they just can no longer sign in."}
          /* Sebab dan panduannya sudah kalimat badan, sebab
             pendek di kaki yang mengulanginya dibuang
             (putaran 594, menggantikan pola putaran 451). */
          disabled={offGone || !!offBlock}
          action="Disable"
          /* Disable = aksi berbahaya (DESIGN §15.8 butir 2): tombol aksi
             destructive rose, bukan primary cobalt. */
          danger
          busy={setActive.isPending}
          error={setActive.error?.message}
          onConfirm={() => setActive.mutate({ u: offShown, is_active: false })}
          onClose={() => { setActive.reset(); setOff(null); }}
        />
      )}
      {del && delShown && (
        <Confirm danger
          title={`Delete ${usernameOf(delShown)}?`}
          body={delGone
            ? "This user no longer appears in the list. Close this dialog and check the list again."
            : delBlock
            ? `${delBlock.reason}. ${delBlock.guidance} before this user can be deleted.`
            : "The user disappears from the list but stays stored (soft-delete) so Logs and past OLT ownership remain intact. They can no longer sign in."}
          disabled={delGone || !!delBlock}
          action="Delete"
          busy={remove.isPending}
          error={remove.error?.message}
          onConfirm={() => remove.mutate(delShown)}
          onClose={() => { remove.reset(); setDel(null); }}
        />
      )}
      {reset && resetShown && (
        <Confirm danger={false}
          title={`Reset password for ${usernameOf(resetShown)}?`}
          body={resetGone
            ? "This user no longer appears in the list. Close this dialog and check the list again."
            : "The old password stops working immediately; a temporary password is shown once and must be changed at next sign-in."}
          action="Reset"
          disabled={resetGone}
          busy={resetPw.isPending}
          error={resetPw.error?.message}
          onConfirm={() => resetPw.mutate(resetShown)}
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
