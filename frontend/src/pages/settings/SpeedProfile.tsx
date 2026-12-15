/** Settings -> Speed Profile (PRD 3.4.12). VLAN hanya dibaca untuk dropdown — tidak ada
 *  create/edit VLAN di halaman ini (DECISIONS: UI VLAN penuh nanti di Detail OLT).
 *  Opsi A: satu baris = satu arah. Tab Download/Upload (pola sama dengan Splitter & Zone)
 *  — dua master data terpisah, bukan satu list dengan kolom arah.
 */
import { Gauge, MagnifyingGlass, Plus } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { keepPreviousData, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { useSearchParams } from "react-router";
import * as z from "zod";
import { cliTokenName, liveRowById, snapshotConflict, withinCodePoints } from "../../lib/formSchemas";
import { CheckField, Confirm, Drawer, Field, FilterStateNote, JobTrace, MetaSegments, MobileCard, MobileCardHead, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, cellSub, checkboxClass, dashSr, filterInput, filterLabel, focusFirstVisible, formGrid2Always, input, monoInput, orDashSr, rowActions, textareaInput, toolbarRow, monoRight, strongBreak, mutedText } from "../../components/crud";
import { fieldHint } from "../../components/onu/modals/ModalShell";
import { jobIsDone, jobStatusIs } from "../../lib/jobs";
import { MasterListNote, NoticeBanner, PageTitle, ProfileSpeed, nf, oltLabelById, oltOptionLabel, pluralUnit, profileMbps, speedProfileNameOf as profileNameOf, vlanOptionLabel, isManagerRole, kindIs, roleIs } from "../../components/data";
import { useToast } from "../../components/ui/Toast";

/** Nilai speed profil: angka mono dengan satuan sans redup lebih
 *  kecil (kata sans, angka mono), satu bentuk untuk kolom tabel dan
 *  kartu mobile supaya laju yang sama tidak tampil 20,0 Mbps di
 *  desktop dan 20 Mbps di kartu. Mono dibawa komponen ini sendiri
 *  supaya pemanggil tidak perlu membungkus seluruh baris meta dengan
 *  mono yang ikut memono-kan nama OLT dan kata VLAN/ONU. Nilai kbps
 *  persisnya tetap di title. */
function SpeedValue({ kbps }: { kbps: number }) {
  return (
    /* Nilai dan satuan satu segmen utuh: bungkus baris tidak boleh
       memisahkan satuan ke baris berikutnya (pola TrafficText
       putaran 51, berlaku kolom tabel dan meta kartu mobile).
       Bentuk angka/satuannya kini ProfileSpeed bersama (putaran
       164), komponen ini tinggal menambah title dan salinan
       sr-only kbps persisnya. */
    <span title={`${nf.format(kbps)} kbps`} className="whitespace-nowrap">
      <ProfileSpeed kbps={kbps} table />
      {/* kbps persisnya hanya di title (tidak terjangkau sentuhan dan
          tidak diumumkan pembaca layar): salinannya sr-only supaya
          nilai persisnya tetap terbaca tanpa memadatkan sel. */}
      <span className="sr-only"> ({nf.format(kbps)} kbps)</span>
    </span>
  );
}
import { Button } from "../../components/ui/button";
import { ActivePill } from "../../components/ui/StatusBadge";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { PillTabs, pillTabId } from "../../components/ui/PillTabs";
import { api, apiList, listTruncation, qs, type Job, type Olt, type OltRow, type OnuPreset, type SpeedProfileRow, type Vlan } from "../../lib/api";
import type { UserRow } from "./UserManagement";
import { cleanProfileName } from "../../lib/profileName";
import { useServerNameCheck } from "../../lib/nameCheck";
import { useAuth } from "../../lib/auth";
import { shouldAutoFocus } from "../../lib/desktopFocus";

const ALL = "";
const PAGE_SIZE = 20;

/* Nama profil kosong/spasi-saja (data lama/sinkron perangkat)
   dinyatakan dari id, bukan judul kartu, sel Name, dan label
   dialog kosong polos (putaran 635, pola master Splitters 634). */

/* Rujukan preset ter-scope pemilik (cermin _preset_refs
   backend): profil per-OLT hanya diblokir preset pemilik OLT
   dan penerima akses bersamanya, profil global diblokir preset
   mana pun. Hitungan tak ter-scope lama menahan Superadmin
   karena preset Admin lain yang tidak pernah bisa memakai OLT
   profil itu (putaran 272). */
const ownersOfOlt = (rows: OltRow[] | undefined, oltId: number | null): Set<number> | null => {
  if (oltId === null) return null;
  const row = (rows ?? []).find((o) => o.id === oltId);
  return row ? new Set([row.owner_id, ...row.access_user_ids]) : new Set();
};
const scopedPresetRefs = (
  profile: { name: string; direction: string; olt_id: number | null },
  presets: OnuPreset[] | undefined,
  rows: OltRow[] | undefined,
): OnuPreset[] => {
  const owners = ownersOfOlt(rows, profile.olt_id);
  const wanted = (cleanProfileName(profile.name) ?? profile.name).toLowerCase();
  return (presets ?? []).filter((p) => {
    const ref = kindIs(profile.direction, "download") ? p.download_profile : p.upload_profile;
    return ref !== null
      && (cleanProfileName(ref) ?? ref).toLowerCase() === wanted
      && (owners === null || owners.has(p.owner_id));
  });
};
const nullable = (v: string) => (v === "" ? null : v);

/* Nama dan deskripsi warisan tersimpan boleh lewat apa adanya:
   sinkron perangkat menyimpan nama hasil clean_profile_name
   sampai 100 karakter (di atas batas PATCH 61) dan deskripsi
   lama bisa berbaris baru sebelum backend menolak kontrol;
   gerbang biasa mengunci suntingan kecepatan/Active baris itu
   total. Nilai tak berubah tidak dikirim ke PATCH di bawah
   (putaran 276, pola tipe fragmen putaran 274). */
const makeSchema = (edit: SpeedProfileRow | null) => z.object({
  name: cliTokenName(61, { allowStoredFor: edit?.name }),
  // Kosong harus "Required", bukan "Minimum 64 kbps" dari coerce "" -> 0.
  /* Kecepatan tersimpan di luar rentang lewat apa adanya:
     PATCH backend hanya menilai speed_kbps bila terkirim, dan
     nilai tak berubah tidak terkirim (putaran 282). */
  speed_kbps: z.string().min(1, "Required")
    .refine((v) => v === (edit ? String(edit.speed_kbps) : undefined) || /^\d+$/.test(v.trim()), "Must be a whole number")
    .refine((v) => v === (edit ? String(edit.speed_kbps) : undefined) || Number(v) >= 64, "Minimum 64 kbps")
    .refine((v) => v === (edit ? String(edit.speed_kbps) : undefined) || Number(v) <= 10_000_000, "Maximum 10,000,000 kbps"),
  olt_id: z.string(),
  vlan_db_id: z.string(),
  /* Deskripsi textarea: backend menolak karakter kontrol
     termasuk baris baru Enter, jadi keterangan multi-baris
     lama terkirim menjadi 422 umum (putaran 270). */
  /* Batas dan kontrol dinilai pada nilai ter-trim seperti
     terkirimnya (toPayload men-trim deskripsi): deskripsi sah
     ber-spasi tepi hasil tempelan lama ditolak galat isian
     padahal bentuk terkirimnya diterima backend (putaran 314,
     pola masterName). Nilai tersimpan tak berubah tetap lewat
     apa adanya. */
  description: z.string()
    .refine((v) => v === (edit?.description ?? "") || withinCodePoints(255)(v.trim()), "Maximum 255 characters")
    .refine((v) => v === (edit?.description ?? "") || !/[\u0000-\u001f\u007f]/.test(v.trim()),
      "Must not contain control characters or line breaks"),
  is_active: z.boolean().default(true),
});
type Form = z.input<ReturnType<typeof makeSchema>>;

/** Select kosong = NULL di API (olt_id NULL = semua OLT, vlan_db_id NULL = tanpa VLAN).
 *  is_active hanya dikirim saat edit (create tidak punya field itu di backend). */
const toPayload = (f: Form, direction: "download" | "upload", edit: SpeedProfileRow | null) => {
  const v = makeSchema(edit).parse(f);
  const full = {
    name: v.name,
    speed_kbps: Number(v.speed_kbps),
    olt_id: nullable(v.olt_id) && Number(v.olt_id),
    vlan_db_id: nullable(v.vlan_db_id) && Number(v.vlan_db_id),
    /* Deskripsi ter-trim terkirim: backend tidak men-strip,
       deskripsi hanya-spasi lama tersimpan sebagai subbaris
       kosong terlihat (putaran 282). */
    description: v.description.trim() === "" ? null : v.description.trim(),
    is_active: v.is_active,
  };
  if (!edit) {
    // Arah profil tetap sejak dibuat: skema PATCH tidak menerimanya dan
    // backend kini menolak field asing, jadi hanya kirim saat buat.
    const { is_active: _aktif, ...create } = full;
    return { ...create, direction };
  }
  /* PATCH hanya field yang berubah (SpeedProfileUpdate adalah
     PatchModel, field absen berarti tidak berubah): kiriman
     penuh lama menimpa suntingan bersamaan dengan nilai basi
     dan mengirim nama/deskripsi warisan di luar gerbang kini
     menjadi 422 yang mengunci suntingan field lain
     (putaran 276, pola tab Advanced putaran 275). */
  const out: Record<string, unknown> = {};
  if (full.name !== edit.name) out.name = full.name;
  if (full.speed_kbps !== edit.speed_kbps) out.speed_kbps = full.speed_kbps;
  if (full.olt_id !== edit.olt_id) out.olt_id = full.olt_id;
  if (full.vlan_db_id !== edit.vlan_db_id) out.vlan_db_id = full.vlan_db_id;
  if (full.description !== (edit.description?.trim() || null)) out.description = full.description;
  if (full.is_active !== edit.is_active) out.is_active = full.is_active;
  return out;
};

function ProfileDrawer({ edit, direction, olts, oltsState, onClose }: {
  edit: SpeedProfileRow | null; direction: "download" | "upload";
  olts: Olt[];
  /** Keadaan daftar OLT: select yang hanya berisi Semua OLT
   *  selama memuat atau gagal tidak boleh terbaca sebagai memang
   *  tidak ada OLT lain (putaran 124). */
  oltsState: { isPending: boolean; error: string | null; isFetching: boolean; onRetry: () => Promise<unknown> | unknown; truncated?: { shown: number; total: number } | null };
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const { isManager } = useAuth();
  const { register, handleSubmit, watch, setValue, formState } = useForm<Form>({
    resolver: zodResolver(makeSchema(edit)),
    mode: "onTouched",
    defaultValues: {
      name: edit?.name ?? "",
      speed_kbps: String(edit?.speed_kbps ?? 20000),
      olt_id: edit?.olt_id ? String(edit.olt_id) : ALL,
      vlan_db_id: edit?.vlan_db_id ? String(edit.vlan_db_id) : ALL,
      description: edit?.description ?? "",
      is_active: edit ? edit.is_active : true,
    },
  });
  // VLAN difilter OLT yang dipilih DI DRAWER ini, bukan filter halaman — kalau
  // tidak, ganti OLT di drawer tidak mengubah opsi VLAN.
  const watchedOlt = watch("olt_id");
  /* VLAN pilihan milik OLT sebelumnya tidak boleh ikut terkirim
     sesudah OLT diganti: kosongkan pilihan VLAN pada perubahan OLT
     sesudah mount awal (nilai edit tersimpan tidak disentuh). */
  const prevOlt = useRef<string | null>(null);
  useEffect(() => {
    if (prevOlt.current === null) { prevOlt.current = watchedOlt; return; }
    if (prevOlt.current !== watchedOlt) {
      prevOlt.current = watchedOlt;
      setValue("vlan_db_id", ALL, { shouldDirty: true });
    }
  }, [watchedOlt, setValue]);
  /* Daftar VLAN menyegar selagi drawer terbuka (putaran 298):
     penilaian VLAN terpilih hilang lama membaca daftar beku
     saat drawer dibuka. */
  const vlans = useQuery({
    queryKey: ["vlans", watchedOlt],
    queryFn: () => apiList<Vlan>(`/api/vlans${qs({ olt_id: watchedOlt })}`),
    refetchInterval: 15_000,
  });
  /* Daftar profil semua ember tanpa filter OLT, juga sumber
     baris hidup drawer ini: hitungan ONU pemakai dan konflik
     suntingan bersamaan dinilai dari baris server kini, bukan
     snapshot saat drawer dibuka. Profil bisa berubah dari
     provisioning perangkat selagi drawer terbuka, dan PATCH
     field berubah menimpa field yang sama tanpa dinyatakan
     (putaran 288, pola konflik profil TR-069 putaran 285).
     Penyegaran 15 detik selagi drawer edit terbuka supaya
     baris hidupnya tidak membeku. */
  const allProfiles = useQuery({
    queryKey: ["speed-profiles", "all-buckets"],
    /* include_inactive hanya untuk manager (putaran 296):
       backend menolak flag itu 422 untuk peran user. */
    queryFn: () => apiList<SpeedProfileRow>(`/api/speed-profiles${qs({ include_inactive: isManager ? "true" : undefined })}`),
    /* Mode buat ikut menyegar (putaran 298): penilaian nama
       duplikat membaca daftar yang sama. */
    refetchInterval: 15_000,
  });
  const live = edit ? (allProfiles.data?.items ?? []).find((p) => p.id === edit.id) ?? null : null;
  const liveOnuCount = live?.onu_count ?? edit?.onu_count ?? 0;
  const vlanRows = vlans.data?.items ?? [];
  /* Opsi fallback dari nilai terkini formulir: nilai terpilih
     yang tidak ada di daftar (OLT/VLAN terhapus dari scope
     selagi drawer terbuka, daftar gagal dimuat) tetap
     ditampilkan, supaya select tidak mengaku All OLTs/No VLAN
     padahal id itu yang terkirim dan simpan tidak diam-diam
     men-null-kan. Cadangan dari nilai edit saja meninggalkan
     pilihan operator yang hilang tanpa opsi (putaran 258,
     pola nilai terkini Authorize). */
  const watchedVlan = watch("vlan_db_id");
  const oltFallback = watchedOlt !== ALL && !olts.some((o) => String(o.id) === watchedOlt);
  const vlanFallback = watchedVlan !== ALL && !vlanRows.some((v) => String(v.id) === watchedVlan);
  /* Profil yang masih dipakai ONU: backend menolak perubahan field
     perangkat (nama, kecepatan, OLT, VLAN) supaya basis data dan
     device tidak menyimpang; deskripsi dan Active tetap sah. Simpan
     lama mengirim perubahan itu menjadi konflik umum di kaki drawer
     (putaran 266). */
  const deviceChanged = !!edit && (
    watch("name").trim() !== edit.name
    || Number(watch("speed_kbps")) !== edit.speed_kbps
    || watchedOlt !== (edit.olt_id ? String(edit.olt_id) : ALL)
    || watchedVlan !== (edit.vlan_db_id ? String(edit.vlan_db_id) : ALL));
  /* Vonis pemakaian positif hanya dari baris hidup terbaca:
     snapshot di atas 0 saat baris hidup belum terbaca lama
     dinyatakan sebagai pemakaian kini dan membeku selamanya
     untuk profil di luar plafon daftar (putaran 314, cermin
     F312-2 arah sebaliknya). */
  const inUseBlock = edit && live && liveOnuCount > 0 && deviceChanged
    ? `This profile is used by ${nf.format(liveOnuCount)} ${pluralUnit("ONU", liveOnuCount)}, so its name, speed, OLT, and VLAN cannot be changed. Only the description and Active setting can change. Create a new profile for a different speed.`
    : undefined;
  /* Hitungan pemakai dari snapshot tidak terverifikasi saat
     daftar profil belum termuat/gagal/terpotong (putaran 300):
     perubahan field perangkat lama lolos inUseBlock dari
     snapshot 0 ONU padahal profil baru ditempeli ONU. */
  const inUseUnverifiedBlock = edit && deviceChanged && !live
    && (allProfiles.isPending || allProfiles.isError || !!allProfiles.data?.truncated)
    ? "ONU usage of this profile could not be verified because the profile list failed to load or is incomplete. Retry loading it before changing the name, speed, OLT, or VLAN."
    : undefined;
  /* Referensi yang backend _check_refs pasti tolak: OLT nonaktif
     selalu ditolak (exists_active, termasuk edit field lain pada
     profil warisan), dan VLAN milik OLT yang belum aktif ditolak
     bila baru ditunjuk (VLAN global dan VLAN tersimpan yang tidak
     berubah tetap sah). Opsi nonaktif mati berlabel dan pilihan
     tersimpan tak sah menahan Simpan, bukan galat umum sesudah
     kirim (putaran 268). */
  const selectedOlt = olts.find((o) => String(o.id) === watchedOlt);
  const oltBlock = watchedOlt !== ALL && selectedOlt && !selectedOlt.is_active
    ? "The selected OLT is inactive. Select an active OLT or All OLTs."
    : undefined;
  const selectedVlan = vlanRows.find((v) => String(v.id) === watchedVlan);
  const vlanChanged = watchedVlan !== (edit?.vlan_db_id ? String(edit.vlan_db_id) : ALL);
  /* VLAN milik OLT lain (termasuk profil global) ditolak
     _check_refs pada setiap simpan: saat All OLTs query VLAN
     tanpa olt_id mengembalikan VLAN semua OLT, dan pilihan
     yang pasti ditolak itu lama ditawarkan apa adanya
     (putaran 272). */
  const vlanOwnerMismatch = selectedVlan && selectedVlan.olt_id !== null && String(selectedVlan.olt_id) !== watchedOlt;
  const vlanBlock = vlanOwnerMismatch
    ? watchedOlt === ALL
      ? "This VLAN belongs to a specific OLT, so a global (All OLTs) profile cannot use it. Select a global VLAN or No VLAN."
      : "This VLAN belongs to another OLT. Select a VLAN of the selected OLT, a global VLAN, or No VLAN."
    : selectedVlan && selectedVlan.olt_id !== null && !selectedVlan.is_active && vlanChanged
      ? "This VLAN is not active on the device yet; wait for the VLAN push to succeed first, or select another VLAN."
      : selectedVlan && kindIs(selectedVlan.type, "management") && vlanChanged
        ? "This is a management VLAN; a speed profile must reference a service VLAN. Select a service VLAN or No VLAN."
        : undefined;
  /* OLT/VLAN terpilih yang hilang dari daftar termuat utuh
     menahan Simpan (putaran 300): bentuk lama hanya menilai
     OLT/VLAN yang ditemukan, jadi pilihan terhapus selagi
     drawer terbuka lolos menjadi galat umum backend. Daftar
     gagal/terpotong tidak memvonis hilang. */
  const oltGoneBlock = watchedOlt !== ALL && !selectedOlt && !oltsState.isPending && !oltsState.error && !oltsState.truncated
    ? "The selected OLT is no longer available. Select another OLT or All OLTs."
    : undefined;
  const vlanGoneBlock = watchedVlan !== ALL && vlans.isSuccess && !vlans.data?.truncated && !selectedVlan
    ? "The selected VLAN is no longer available for this OLT. Select another VLAN or No VLAN."
    : undefined;
  /* Pilihan OLT/VLAN yang berubah tetapi daftarnya gagal
     dimuat ulang tidak bisa dinyatakan sah maupun hilang:
     vonis hilang di atas mensyaratkan daftar utuh, jadi
     pilihan yang terhapus operator lain selagi daftarnya
     ikut gagal lama terkirim menjadi galat backend umum
     (putaran 314, pola optionsLoaded F313). Nilai tak
     berubah tidak ikut terkirim pada PATCH, jadi tidak
     ditahan. */
  const oltChanged = watchedOlt !== (edit?.olt_id ? String(edit.olt_id) : ALL);
  const oltUnverifiedBlock = watchedOlt !== ALL && oltChanged && !selectedOlt
    && (oltsState.isPending || !!oltsState.error || !!oltsState.truncated)
    ? "The selected OLT could not be verified because the OLT list is still loading, failed to load, or is incomplete. Retry loading it before saving."
    : undefined;
  const vlanUnverifiedBlock = watchedVlan !== ALL && vlanChanged && !selectedVlan
    && (vlans.isPending || vlans.isError || !!vlans.data?.truncated)
    ? "The selected VLAN could not be verified because the VLAN list is still loading, failed to load, or is incomplete. Retry loading it before saving."
    : undefined;
  const refBlock = oltBlock ?? oltGoneBlock ?? vlanBlock ?? vlanGoneBlock ?? oltUnverifiedBlock ?? vlanUnverifiedBlock;
  const { me } = useAuth();
  const isSuper = roleIs(me.role, "superadmin");
  /* Profil global (All OLTs) hanya ditulis Superadmin
     (_require_global_write): Admin lama ditawari opsi All
     OLTs dan Simpan pada profil global lalu ditolak 403
     umum. Opsi global mati berlabel untuk Admin dan pilihan
     global yang tetap terpilih menahan Simpan (putaran 270). */
  const globalBlock = !isSuper && watchedOlt === ALL
    ? "Only a Superadmin can create or change a global (All OLTs) profile. Select an OLT."
    : undefined;
  /* Duplikat (nama bersih, arah, ember OLT) ditolak backend:
     daftar profil semua ember terbaca dari daftar
     include_inactive tanpa filter OLT, jadi duplikatnya
     tertahan di isian nama (putaran 270). Keunikannya kini
     dinilai juga lewat pencarian server q (putaran 304,
     pola F303-3 Authorize): daftar terplafon MASTER_LIST_MAX,
     jadi nama di luar baris termuat lama menahan simpan
     sebagai belum terverifikasi walau server bisa
     menjawabnya. Kesetaraan nama bersih bukan substring
     (token SMARTOLT interior dan pemisah ganda warisan),
     jadi istilah cari adalah rentetan alfanumerik terpanjang
     nama bersih: baris sebanding bersih selalu memuat
     rentetan itu apa adanya, dan kecocokannya dinilai ulang
     per nama bersih, arah, dan ember di sini. Hasil q yang
     ikut terpotong tetap belum terverifikasi. */
  const watchedName = watch("name");
  const cleanedWatched = (cleanProfileName(watchedName.trim()) ?? watchedName.trim()).toLowerCase();
  const searchToken = (cleanedWatched.match(/[0-9a-z]+/g) ?? [])
    .sort((a, b) => b.length - a.length)[0] ?? "";
  const nameChangedForCheck = !!edit
    && (cleanProfileName(watchedName.trim()) ?? watchedName.trim()).toLowerCase()
      !== (cleanProfileName(edit.name) ?? edit.name).toLowerCase();
  const nameCheck = useServerNameCheck<SpeedProfileRow>({
    queryKey: ["speed-profiles", "name-check", direction],
    term: searchToken,
    enabled: (!edit || nameChangedForCheck) && !/[\u0000-\u001f\u007f]/.test(watchedName)
      && withinCodePoints(100)(watchedName.trim()),
    queryFn: (term) => apiList<SpeedProfileRow>(`/api/speed-profiles${qs({
      q: term, direction, include_inactive: isManager ? "true" : undefined,
    })}`),
    matches: (p) => p.id !== edit?.id && kindIs(p.direction, direction)
      && (p.olt_id === null ? ALL : String(p.olt_id)) === watchedOlt
      && (cleanProfileName(p.name) ?? p.name).toLowerCase() === cleanedWatched,
  });
  const duplicateBlock = watchedName.trim() !== ""
    && (nameCheck.taken || (allProfiles.isSuccess
      && (allProfiles.data?.items ?? []).some((p) => p.id !== edit?.id
        && kindIs(p.direction, direction)
        && (p.olt_id === null ? ALL : String(p.olt_id)) === watchedOlt
        && (cleanProfileName(p.name) ?? p.name).toLowerCase() === cleanedWatched)))
    ? "A speed profile with this name already exists for this OLT. Choose another name."
    : undefined;
  /* Menonaktifkan profil yang dirujuk preset ditolak backend
     sejajar hapus: preset menunjuk profil nonaktif tidak akan
     pernah cocok di Authorize. Rujukan preset terlihat
     (nama bersih + arah) menahan pelepasan centang Active;
     preset di luar daftar terlihat tetap dijaga backend
     (putaran 270). */
  /* Daftar penjaga rujukan menyegar selagi drawer edit
     terbuka (putaran 298): blokir ganti nama/pindah OLT lama
     menilai rujukan preset dari daftar beku. */
  const presets = useQuery({
    queryKey: ["onu-presets"],
    queryFn: () => apiList<OnuPreset>("/api/onu-presets"),
    enabled: !!edit,
    refetchInterval: 15_000,
  });
  /* Pemilik + akses per OLT dari baris OLT (cache bersama
     OltManagement) dan id Superadmin untuk pengecualian
     rujukan terdampar/ambigu backend (putaran 272). apiList
     sejak putaran 300: /api/olts/rows berplafon backend, dan
     daftar terpotong ikut menahan penilaian rujukan seperti
     daftar preset terpotong, bukan terbaca nol rujukan. */
  const oltRows = useQuery({
    queryKey: ["olts", "rows", ""],
    queryFn: () => apiList<OltRow>("/api/olts/rows"),
    enabled: !!edit,
    refetchInterval: 15_000,
  });
  const superadmins = useQuery({
    queryKey: ["users", "superadmin"],
    queryFn: () => apiList<UserRow>("/api/users?role=superadmin"),
    enabled: !!edit,
    refetchInterval: 15_000,
  });
  const superIds = new Set((superadmins.data?.items ?? []).map((u) => u.id));
  const scopedRefs = edit
    ? scopedPresetRefs({ name: edit.name, direction, olt_id: edit.olt_id }, presets.data?.items, oltRows.data?.items)
    : [];
  const presetRefCount = scopedRefs.length;
  /* Hitungan rujukan dari daftar terpotong dinyatakan sebagai
     batas bawah, bukan angka persis: vonis terhalangnya sah
     (rujukan termuat memang ada) tetapi operator yang
     membersihkan sejumlah rujukan yang disebut lama tetap
     terhalang tanpa penjelasan (putaran 314). */
  const refsTruncated = !!(presets.data?.truncated || oltRows.data?.truncated || superadmins.data?.truncated || allProfiles.data?.truncated);
  const refCount = (n: number) => refsTruncated ? `at least ${nf.format(n)}` : nf.format(n);
  const deactivateBlock = edit && edit.is_active && !watch("is_active") && presetRefCount > 0
    ? `This profile is still used by ${refCount(presetRefCount)} ONU ${pluralUnit("preset", presetRefCount)}; change the presets first before disabling this profile.`
    : undefined;
  /* Ganti nama ambigu ditolak backend: nama lama yang juga
     cocok ke profil aktif senama di ember lain dalam cakupan
     pemilik preset rujukan membuat penerusan nama tidak
     punya satu jawaban benar. Pindah OLT yang mendamparkan
     preset (pemilik di luar pemilik/akses tujuan, Superadmin
     dikecualikan) juga ditolak; keduanya lama lolos menjadi
     409 umum (putaran 272). */
  const cleanEditName = edit ? (cleanProfileName(edit.name) ?? edit.name).toLowerCase() : "";
  const nameChanged = nameChangedForCheck;
  const ambiguousRefs = edit && edit.olt_id !== null && nameChanged
    ? scopedRefs.filter((p) => superIds.has(p.owner_id)
        || (allProfiles.data?.items ?? []).some((o) => o.id !== edit.id && o.is_active
          && kindIs(o.direction, direction)
          && (cleanProfileName(o.name) ?? o.name).toLowerCase() === cleanEditName
          && (o.olt_id === null || (ownersOfOlt(oltRows.data?.items, o.olt_id)?.has(p.owner_id) ?? false))))
    : [];
  const renameBlock = ambiguousRefs.length > 0
    ? `This profile name is still used by ${refCount(ambiguousRefs.length)} ONU ${pluralUnit("preset", ambiguousRefs.length)} that also match a same-named profile on another OLT. Change the presets first or rename that same-named profile before renaming this profile.`
    : undefined;
  const destOltId = watchedOlt === ALL ? null : Number(watchedOlt);
  const strandedRefs = edit && destOltId !== edit.olt_id && destOltId !== null
    ? scopedRefs.filter((p) => !superIds.has(p.owner_id)
        && !(ownersOfOlt(oltRows.data?.items, destOltId)?.has(p.owner_id) ?? false))
    : [];
  const moveBlock = strandedRefs.length > 0
    ? `This profile is still used by ${refCount(strandedRefs.length)} ONU ${pluralUnit("preset", strandedRefs.length)} whose owners cannot use the destination OLT. Change the presets first or grant access to the destination OLT before moving this profile.`
    : undefined;
  /* Query penjaga yang gagal tidak boleh terbaca nol rujukan:
     nonaktifkan, ganti nama, dan pindah OLT tertahan sampai
     rujukannya terverifikasi (putaran 272). */
  /* Daftar rujukan terpotong plafon master (putaran 286)
     sekelas gagal dimuat: rujukan di luar baris termuat tidak
     terlihat, jadi tindakan yang sama tertahan. */
  /* Daftar penjaga yang masih dimuat sekelas gagal dimuat
     (putaran 292): bentuk lama hanya menahan pada galat dan
     terpotong, jadi simpan dalam jendela muat pertama menilai
     rujukan dan keunikan dari daftar kosong. */
  /* Keunikan nama terverifikasi dari daftar utuh tanpa
     duplikat atau hasil q utuh tanpa kecocokan sebanding
     (putaran 304); cabang rujukan preset di atas tetap
     menahan ganti nama/pindah OLT selagi daftar rujukannya
     belum utuh, karena q nama tidak menjawab rujukan. */
  const nameVerifiedFree = (allProfiles.isSuccess && !allProfiles.data?.truncated)
    || nameCheck.verifiedFree;
  const guardUnverified = edit && (presets.isError || oltRows.isError || superadmins.isError || allProfiles.isError
      || presets.isPending || oltRows.isPending || superadmins.isPending || allProfiles.isPending
      || presets.data?.truncated || oltRows.data?.truncated || superadmins.data?.truncated || allProfiles.data?.truncated)
    && (!watch("is_active") !== !edit.is_active || nameChanged || destOltId !== edit.olt_id)
    ? "Preset usage could not be verified because a reference list failed to load or is incomplete. Retry loading it before disabling, renaming, or moving this profile."
    : !(!edit || nameChanged) || watchedName.trim() === "" || duplicateBlock || nameVerifiedFree
      ? undefined
      : nameCheck.isError
        ? "Profile name uniqueness could not be verified. Retry loading it first."
        : nameCheck.truncated
          ? "Profile name uniqueness could not be verified yet: too many profiles match this name search."
          : nameCheck.checkable
            ? "Profile name uniqueness is still being checked, so it could not be verified yet."
            : allProfiles.isPending
              ? "The profile list is still loading, so name uniqueness could not be verified yet."
              : allProfiles.isError
                ? "The profile list failed to load, so name uniqueness could not be verified. Retry loading it first."
                : allProfiles.data?.truncated
                  ? `The profile list is incomplete (first ${nf.format(allProfiles.data.items.length)} of ${nf.format(allProfiles.data.total ?? 0)} loaded), so name uniqueness could not be verified.`
                  : undefined;
  /* Baris edit yang hilang dari daftar penuh (dihapus dari
     tempat lain selagi drawer terbuka) dinyatakan dan menahan
     simpan: bentuk lama jatuh ke hitungan snapshot edit dan
     PATCH baris yang sudah tidak ada berakhir galat umum di
     kaki drawer, tanpa banner konflik karena baris hidupnya
     kosong (putaran 294, pola dialog hapus putaran 290).
     Daftar terpotong tidak menilai hilang: baris di luar
     potongan memang tidak terlihat. */
  const editGone = !!edit && allProfiles.isSuccess && !allProfiles.data?.truncated && !live;
  const goneBlock = editGone
    ? "This speed profile no longer appears in the list. Close this drawer and check the list again."
    : undefined;
  const drawerBlock = goneBlock ?? inUseBlock ?? inUseUnverifiedBlock ?? refBlock ?? globalBlock ?? duplicateBlock ?? deactivateBlock ?? renameBlock ?? moveBlock ?? guardUnverified;
  /* Sebab kaki hanya penahan yang belum tampil di mana pun
     (putaran 589, pola Splitter/Zone/Preset putaran 588):
     duplikat dan ganti nama tampil sebagai galat isian nama,
     rujukan OLT/VLAN, profil global, dan pindah OLT sebagai
     galat isian OLT/VLAN, dan baris hilang sebagai banner,
     mengulangnya di kaki drawer menduplikasi kalimat yang
     sama. Penahan Save tetap drawerBlock penuh. */
  const footerBlock = inUseBlock ?? inUseUnverifiedBlock ?? deactivateBlock ?? guardUnverified;
  const save = useMutation({
    mutationFn: (f: Form) =>
      edit
        ? api<SpeedProfileRow>(`/api/speed-profiles/${edit.id}`, { method: "PATCH", json: toPayload(f, direction, edit) })
        : api<SpeedProfileRow>("/api/speed-profiles", { method: "POST", json: toPayload(f, direction, null) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["speed-profiles"] }); onClose(); },
  });
  /* Galat simpan lama dibersihkan saat isian berubah (pola
     drawer profil TR-069 putaran 125, putaran 128). */
  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    const sub = watch(() => { if (saveRef.current.isError) saveRef.current.reset(); });
    return () => sub.unsubscribe();
  }, [watch]);

  /* Dirty dinilai dari payload PATCH efektif, bukan teks
     mentah RHF: kecepatan ber-nol depan ("064") lama
     menyalakan Save untuk simpan tanpa perubahan yang
     tertutup seolah tersimpan (putaran 282, pola F281-22).
     Parse gagal jatuh ke dirty mentah supaya Save tetap bisa
     menampilkan galat isiannya. */
  const effectiveDirty = (() => {
    if (!edit) return formState.isDirty;
    try {
      return Object.keys(toPayload(watch(), direction, edit)).length > 0;
    } catch {
      return formState.isDirty;
    }
  })();
  /* Konflik suntingan bersamaan (putaran 288): field dalam
     payload efektif yang juga berubah di server sejak drawer
     dibuka dinyatakan, bukan ditimpa diam-diam. */
  const profStr = (p: SpeedProfileRow) => ({
    name: p.name, speed_kbps: String(p.speed_kbps),
    olt_id: p.olt_id ? String(p.olt_id) : ALL,
    vlan_db_id: p.vlan_db_id ? String(p.vlan_db_id) : ALL,
    description: p.description?.trim() ?? "", is_active: String(p.is_active),
  });
  const conflict = (() => {
    if (!edit || !live) return false;
    try {
      const payloadKeys = Object.keys(toPayload(watch(), direction, edit));
      const v = makeSchema(edit).parse(watch());
      return snapshotConflict(profStr(edit), {
        name: v.name, speed_kbps: String(Number(v.speed_kbps)),
        olt_id: v.olt_id, vlan_db_id: v.vlan_db_id,
        description: v.description.trim(), is_active: String(v.is_active),
      }, profStr(live), (k) => payloadKeys.includes(k));
    } catch {
      return false;
    }
  })();

  /* Judul drawer menyebut OLT pemilik profil senama
     (putaran 324): nama profil boleh berulang antar-OLT.
     Nama OLT kosong di luar daftar termuat jatuh ke OLT #id
     lewat helper bersama, bukan OLT id tanpa pagar yang
     menyimpang dari label fallback lain (putaran 647). */
  const editLabel = edit
    ? edit.olt_id === null
      ? `${profileNameOf(edit)} (All OLTs)`
      : `${profileNameOf(edit)} on ${oltLabelById(olts, edit.olt_id, edit.olt_name ?? "", !!oltsState.truncated)}`
    : "";
  return (
    <Drawer
      title={edit ? `Edit ${editLabel}` : `Add ${direction === "download" ? "download" : "upload"} profile`}
      onClose={onClose}
      dirty={effectiveDirty}
      disabled={(edit ? !effectiveDirty : false) || !!drawerBlock}
      disabledReason={footerBlock}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
      {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This speed profile no longer appears in the list. It may have been deleted while you were editing; close this drawer and check the list again.</NoticeBanner>}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This speed profile changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
      <Field label="Profile Name" required error={formState.errors.name?.message ?? duplicateBlock ?? renameBlock}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder={direction === "download" ? "Example: 50M-DOWN" : "Example: 50M-UP"} {...register("name")} />
      </Field>
      {/* Padanan Mbps lewat petunjuk Field supaya terhubung
          aria-describedby ke isiannya, sama dengan petunjuk isian
          lain; padanan yang sama dengan tabel profil, supaya 20000
          kbps tidak perlu dihitung manual. Di bawah 1000 kbps
          padanannya 0,0 Mbps, jadi petunjuk disembunyikan. */}
      <Field label="Speed (kbps)" required error={formState.errors.speed_kbps?.message}
             hint={Number(watch("speed_kbps")) >= 1000 ? `Equivalent to ${profileMbps(Number(watch("speed_kbps")))}` : undefined}>
        <input className={monoInput} type="number" min={64} max={10000000} inputMode="numeric" {...register("speed_kbps")} />
      </Field>
      {/* OLT dan VLAN sepasang penempatan profil (VLAN tersaring
          OLT terpilih) tetap dua kolom juga di mobile (putaran
          469, pola pasangan pendek drawer Splitter/Zone putaran
          468): bertumpuk satu kolom lama setinggi 164px di
          390x844 mendorong Description terpotong footer drawer
          dan Active ke bawah lipatan, padahal nilai terpilihnya
          pendek (All OLTs/TGR, No VLAN/206 · VLAN206) sehingga
          kolom sekitar 163px cukup; desktop kolomnya 267px. */}
      <div className={formGrid2Always}>
      <Field label="OLT" error={oltBlock ?? oltGoneBlock ?? oltUnverifiedBlock ?? globalBlock ?? moveBlock}>
        {/* Nota keadaan daftar terhubung ke select-nya
            (putaran 204). */}
        <select className={input} aria-describedby={oltsState.isPending || oltsState.error || oltsState.truncated ? "sp-drawer-olt-note" : undefined} {...register("olt_id")}>
          <option value={ALL} disabled={!isSuper}>All OLTs{isSuper ? "" : " (Superadmin only)"}</option>
          {/* Selama daftar OLT dimuat, nilai tersimpan belum bisa
              dinyatakan tidak tersedia: labelnya menyebut keadaan
              memuatnya (putaran 126). */}
          {oltFallback && <option value={watchedOlt}>{oltsState.isPending ? `Loading OLT (id ${watchedOlt})` : oltsState.error || oltsState.truncated ? `Saved OLT (id ${watchedOlt})` : `OLT unavailable (id ${watchedOlt})`}</option>}
          {/* Label senama berhost seperti pemilih OLT lain
              (putaran 314): dua OLT senama di select drawer ini
              lama tidak bisa dibedakan, dan daftar terpotong
              tidak bisa membuktikan nama unik. */}
          {olts.map((o) => <option key={o.id} value={o.id} disabled={!o.is_active}>{oltOptionLabel(olts, o, !!oltsState.truncated)}{o.is_active ? "" : " (inactive)"}</option>)}
        </select>
        <FilterStateNote id="sp-drawer-olt-note" loading={oltsState.isPending} error={oltsState.error} onRetry={oltsState.onRetry} retryBusy={oltsState.isFetching} label="OLT" truncated={oltsState.truncated} />
      </Field>
      <Field label="VLAN" error={vlanBlock ?? vlanGoneBlock ?? vlanUnverifiedBlock}>
        <select className={input} aria-describedby={vlans.isPending || vlans.isError || vlans.data?.truncated ? "sp-drawer-vlan-note" : undefined} {...register("vlan_db_id")}>
          <option value={ALL}>No VLAN</option>
          {vlanFallback && <option value={watchedVlan}>{vlans.isPending ? `Loading VLAN (id ${watchedVlan})` : vlans.isError || vlans.data?.truncated ? `Saved VLAN (id ${watchedVlan})` : `VLAN unavailable (id ${watchedVlan})`}</option>}
          {vlanRows.map((v) => {
            const unusable = v.olt_id !== null && !v.is_active;
            /* VLAN management mati berlabel seperti drawer
               Preset: memilihnya lama baru memunculkan galat
               penahan di isian (putaran 282). Nilai tersimpan
               yang sedang berlaku tetap bisa dipilih. */
            const mgmt = kindIs(v.type, "management") && String(v.id) !== (edit?.vlan_db_id != null ? String(edit.vlan_db_id) : "");
            /* VLAN milik OLT lain mati berlabel pemiliknya:
               backend menolaknya untuk profil ini
               (putaran 272). */
            const wrongOwner = v.olt_id !== null && String(v.olt_id) !== watchedOlt;
            /* Nama pemilik senama berhost seperti pemilih OLT
               (putaran 314): label pemilik polos tidak membedakan
               dua OLT senama. */
            const ownerOlt = wrongOwner ? olts.find((o) => o.id === v.olt_id) : undefined;
            const ownerName = ownerOlt ? oltOptionLabel(olts, ownerOlt, !!oltsState.truncated) : undefined;
            return <option key={v.id} value={v.id} disabled={unusable || wrongOwner || mgmt}>{vlanOptionLabel(v.vlan_id, v.name)}{unusable ? " (not active yet)" : ""}{wrongOwner ? ` (${ownerName ?? "another OLT"})` : ""}{mgmt ? " (management)" : ""}</option>;
          })}
        </select>
        {/* Daftar VLAN tiba async: pilihan kosong saat memuat atau gagal
            tidak boleh terbaca sebagai memang tidak ada VLAN.
            FilterStateNote yang sama dengan isian OLT di atasnya,
            bukan salinan tangan text-xs (putaran 128). */}
        <FilterStateNote id="sp-drawer-vlan-note" loading={vlans.isPending} error={vlans.isError ? vlans.error.message : undefined}
                         onRetry={() => vlans.refetch()} retryBusy={vlans.isFetching} label="VLAN" truncated={listTruncation(vlans.data)} />
      </Field>
      </div>
      <Field label="Description" error={formState.errors.description?.message}>
        {/* Placeholder contoh seperti isian teks drawer lain:
            tanpa petunjuk isi, keterangan profil kosong
            terbaca isian yang tidak penting (putaran 160).
            Textarea tiga baris setoken textareaInput: keterangan
            sampai 255 karakter tampil membungkus di daftar
            (putaran 248), isian satu baris lama menggulirnya di
            dalam kotak (putaran 254). */}
        {/* Tanpa maxLength: atribut itu memotong tempelan panjang
            diam-diam sebelum gerbang skema 255 sempat bersuara;
            batasnya tampil sebagai galat isian (putaran 276). */}
        <textarea className={textareaInput} rows={3} autoComplete="off" placeholder="Example: 50 Mbps home package" {...register("description")} />
      </Field>
      {edit && (
        /* Aktif sebagai kotak centang, sama seperti drawer ONU Types
           dan OLT Management; select dua pilihan terasa beda keluarga. */
        <CheckField label="Active">
          <input type="checkbox" className={checkboxClass} {...register("is_active")} />
        </CheckField>
      )}
    </Drawer>
  );
}

export function SpeedProfile() {
  const { me } = useAuth();
  const qc = useQueryClient();
  const canWrite = isManagerRole(me.role);
  const [params, setParams] = useSearchParams();
  const tabParam = params.get("tab") as "download" | "upload" | null;
  const direction: "download" | "upload" =
    tabParam !== null && ["download", "upload"].includes(tabParam) ? tabParam : "download";
  /* Tab tak sah dibuang dari alamat, bukan hanya disanitasi
     diam-diam: alamat tab=xyz mengaku arah lain padahal tab
     Download yang tampil (putaran 264, pola Logs putaran 132). */
  /* olt_id saringan server hidup di alamat: refresh dan
     deep-link lama membuangnya (putaran 282). Nilai bukan id
     kanonis jatuh ke ALL (kosong). */
  const rawOltId = params.get("olt_id") ?? "";
  const oltId = /^\d+$/.test(rawOltId) && Number(rawOltId) >= 1 ? String(Number(rawOltId)) : ALL;
  /* Pencarian dan halaman ikut hidup di alamat {tab, olt_id, q,
     page} seperti daftar OLT (putaran 282): refresh lama
     membuang keduanya walau tab dan saringan OLT bertahan
     (putaran 284). q disanitasi seperti q daftar lain:
     kontrol dibuang, jepit 200 code point. Ganti saringan
     membuang parameter page. */
  const rawQ = params.get("q") ?? "";
  const q = [...rawQ].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 200).join("");
  const rawPage = Number(params.get("page"));
  const page = Number.isFinite(rawPage) && rawPage >= 1 ? Math.min(10000, Math.floor(rawPage)) : 1;
  /* Alamat dibangun ulang dari whitelist {tab, olt_id, q, page}
     saja: kunci asing dan duplikat ikut dibuang (putaran 276,
     pola Graph Data putaran 275). */
  const paramsRef = useRef(params);
  paramsRef.current = params;
  useEffect(() => {
    const clean = new URLSearchParams();
    if (direction === "upload") clean.set("tab", "upload");
    if (oltId !== ALL) clean.set("olt_id", oltId);
    if (q !== "") clean.set("q", q);
    if (params.get("page") !== null) clean.set("page", String(page));
    if (clean.toString() !== params.toString()) setParams(clean, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  const setOltId = (v: string) => {
    const p = new URLSearchParams(paramsRef.current);
    if (v !== ALL) p.set("olt_id", v); else p.delete("olt_id");
    p.delete("page");
    setParams(p, { replace: true });
  };
  const setQ = (v: string) => {
    const p = new URLSearchParams(paramsRef.current);
    if (v) p.set("q", v); else p.delete("q");
    p.delete("page");
    setParams(p, { replace: true });
  };
  const setPage = (v: number) => {
    const p = new URLSearchParams(paramsRef.current);
    if (v > 1) p.set("page", String(v)); else p.delete("page");
    setParams(p, { replace: true });
  };
  const setDirection = (d: "download" | "upload") => {
    const p = new URLSearchParams(paramsRef.current);
    if (d === "upload") p.set("tab", d); else p.delete("tab");
    p.delete("page");
    setParams(p, { replace: true });
    /* Nota hasil aksi menilai tab sebelumnya; jejak jobnya tetap
       tampil karena jobnya nyata, notanya dilepas (putaran 128). */
    setNote(""); setNoteError(false);
  };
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
  const [drawer, setDrawer] = useState<{ edit: SpeedProfileRow | null } | null>(null);
  const [del, setDel] = useState<SpeedProfileRow | null>(null);
  const [note, setNote] = useState("");
  const [noteError, setNoteError] = useState(false);
  /* Jejak push ditambahkan, bukan digantikan (putaran 294,
     pola jejak pindai Unconfigured putaran 272): bentuk satu
     job lama membuat push profil kedua melepas JobTrace job
     pertama dan menyalakan lagi tombol profil pertama selagi
     jobnya masih berjalan. */
  const [pushJobs, setPushJobs] = useState<{ jobId: number; profileId: number }[]>([]);
  /* Jejak baca berpasangan OLT pemiliknya (putaran 298, pola
     jejak push putaran 294): bentuk satu job lama menahan
     baca OLT lain selagi baca OLT sebelumnya berjalan dan
     jejaknya tidak menyebut OLT mana yang sedang dibaca. */
  const [syncJobs, setSyncJobs] = useState<{ jobId: number; oltId: number }[]>([]);

  /* Daftar OLT menyegar semenit (putaran 298): penilaian OLT
     nonaktif untuk push dan baca membaca daftar ini. */
  const olts = useQuery({ queryKey: ["olts"], queryFn: () => apiList<Olt>("/api/olts"), refetchInterval: 60_000 });
  const profiles = useQuery({
    placeholderData: keepPreviousData,
    // include_inactive: profile nonaktif tetap tampil dengan badge Nonaktif dan
    // bisa diaktifkan lagi lewat drawer; kalau tidak, reaktivasi lewat UI mustahil.
    /* Pencarian dan arah server sejak putaran 302: q menilai
       nama dan direction menilai arah di backend, jadi profil
       di luar plafon daftar tanpa saringan tetap ketemu dan
       totalnya menilai himpunan tersaring. */
    queryKey: ["speed-profiles", oltId, q, direction],
    queryFn: () => apiList<SpeedProfileRow>(`/api/speed-profiles${qs({ olt_id: oltId, include_inactive: canWrite ? "true" : undefined, q, direction })}`),
    /* Dialog hapus menilai baris hidup (putaran 290), pola
       drawer edit putaran 288. */
    refetchInterval: del ? 15_000 : false,
  });
  /* Try Again TableCard yang berhasil melepas keadaan galat
     atau banner basi dari DOM bersama tombol yang terfokus,
     jadi fokus jatuh ke body tepat saat daftar pulih; pindah
     ke isian cari, kontrol pertama halaman yang sama dengan
     tujuan Reset filters, ditunda satu frame; Try Again yang
     gagal lagi tetap dipulihkan Button ke tombolnya sendiri
     (pola Splitters putaran 505). */
  const retryProfiles = async () => {
    const r = await profiles.refetch();
    if (!r.isError) requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };
  /* Vonis hilang dialog hapus dinilai dari semua profil
     tanpa filter OLT (putaran 300): daftar profiles tersaring
     olt_id, jadi profil yang pindah OLT lama terbaca terhapus.
     Query yang sama dengan drawer membawa onu_count sama. */
  const delAllProfiles = useQuery({
    queryKey: ["speed-profiles", "all-buckets"],
    queryFn: () => apiList<SpeedProfileRow>(`/api/speed-profiles${qs({ include_inactive: canWrite ? "true" : undefined })}`),
    enabled: !!del,
    refetchInterval: del ? 15_000 : false,
  });
  /* Kehadiran VLAN dinilai dari himpunan arah dan OLT yang
     sama tanpa q (putaran 302 adopsi): menilai dari hasil
     pencarian membuat kolom VLAN berkedip hilang saat
     mengetik, padahal kolomnya milik arah tab ini. */
  const vlanPresence = useQuery({
    queryKey: ["speed-profiles", "vlan-presence", oltId, direction],
    queryFn: () => apiList<SpeedProfileRow>(`/api/speed-profiles${qs({ olt_id: oltId, include_inactive: canWrite ? "true" : undefined, direction })}`),
  });
  const delAllLive = del ? liveRowById(delAllProfiles.data?.items, del.id) : undefined;
  const delFilteredLive = del ? liveRowById(profiles.data?.items, del.id) : undefined;
  const delLive = delAllLive ?? delFilteredLive;
  const delGone = !!del && delAllProfiles.isSuccess && !delAllProfiles.data?.truncated && !delAllLive;
  const delShown = delLive ?? del;

  const invalidate = () => qc.invalidateQueries({ queryKey: ["speed-profiles"] });
  const remove = useMutation({
    mutationFn: (p: SpeedProfileRow) => api<void>(`/api/speed-profiles/${p.id}`, { method: "DELETE" }),
    onSuccess: () => {
      invalidate(); setDel(null);
      requestAnimationFrame(() => focusFirstVisible("[data-add-speed-profile]"));
    },
  });
  // Baris yang diklik disimpan supaya label tombolnya saja yang berubah
  // menjadi "Mengirim…" — tombol baris lain tetap mati selama mutasi bersama
  // berjalan (mencegah dua push bersamaan), tapi tidak lagi mati tanpa penjelasan.
  // JobTrace di atas halaman tetap ada sebagai pelengkap, bukan satu-satunya umpan balik.
  const [pushTarget, setPushTarget] = useState<number | null>(null);
  const toast = useToast();
  /* Hasil pembuatan job juga menjadi toast: nota dan JobTrace di
     bilah alat atas jauh dari baris pemicu di bawah halaman, dan
     JobTrace yang terpasang membuat pelacak toast menganggap job
     masih ditonton sehingga penyelesaiannya tidak menjadi toast
     (putaran 124). Hasil buat job cukup toast itu plus JobTrace:
     nota bilah alat lama menulis kalimat yang sama persis
     bersamaan (putaran 600), jadi handler push dan sync kini
     hanya membersihkan nota terhalang lama. Toast galat tidak
     hilang sendiri, jadi sebab gagal tetap terbaca. */
  const push = useMutation({
    mutationFn: (p: SpeedProfileRow) =>
      api<{ job_id: number }>(`/api/speed-profiles/${p.id}/push`, { method: "POST" }),
    onSuccess: (r, p) => { setPushTarget(null); setPushJobs((prev) => [...prev.filter((s) => s.jobId !== r.job_id), { jobId: r.job_id, profileId: p.id }]); setNote(""); setNoteError(false); toast.info(`Save-to-OLT job #${r.job_id} created`); },
    onError: (e: Error) => { setPushTarget(null); setNote(""); setNoteError(false); toast.error(e.message); },
  });
  /* Tombol profil yang job push-nya masih berjalan tertahan:
     klik kedua lama mengantrekan job push ganda yang
     menggantikan jejak job pertama (putaran 282). Penilaian
     per profil dari seluruh jejak push (putaran 294): status
     dibaca dari cache query job yang sama dengan JobTrace
     (kunci ["jobs", id]). */
  const pushJobStates = useQueries({
    queries: pushJobs.map((s) => ({
      queryKey: ["jobs", s.jobId],
      queryFn: () => api<Job>(`/api/jobs/${s.jobId}`),
      retry: false,
      refetchInterval: (q: { state: { error: unknown; data?: Job } }) =>
        q.state.error || (q.state.data && jobIsDone(q.state.data.status)) ? false as const : 3000,
    })),
  });
  /* Status job yang gagal dibaca bukan bukti push selesai,
     dan jejak hanya membuang job DONE tertua (putaran 300,
     pola cek koneksi OLT): bentuk lama mengecualikan isError
     dan slice(-6) membuang jejak berjalan apa pun statusnya. */
  const pushRunningFor = (profileId: number) => pushJobs.some((s, i) =>
    s.profileId === profileId && !(pushJobStates[i]?.data && jobIsDone(pushJobStates[i].data.status)));
  useEffect(() => {
    if (pushJobs.length <= 6) return;
    const doneIdx = pushJobs.findIndex((_s, i) => pushJobStates[i]?.data && jobIsDone(pushJobStates[i].data.status));
    if (doneIdx >= 0) setPushJobs((prev) => prev.filter((_, i) => i !== doneIdx));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pushJobs, pushJobStates]);
  const pushLabel = (p: SpeedProfileRow) =>
    pushTarget === p.id && push.isPending ? "Sending…"
      : pushRunningFor(p.id) ? "Saving…" : "Save to OLT";
  /* Push profil nonaktif dan push/baca ke OLT nonaktif ditolak
     backend saat antre: tombolnya terhalang beralasan, bukan
     mengirim job yang pasti konflik (putaran 268). Status
     OLT yang belum terverifikasi sekelas (putaran 306, pola
     authorizeBlockOf Unconfigured putaran 300): daftar OLT
     yang masih dimuat, gagal, atau terpotong tanpa baris
     OLT itu tidak membuktikan OLT-nya aktif. */
  const oltStatusBlock = (id: number | null, action: string): string | undefined => {
    if (id === null) return undefined;
    if (olts.isPending) return "The OLT list is still loading, so the OLT status could not be verified yet.";
    if (olts.isError) return "The OLT list failed to load, so the OLT status could not be verified yet. Try again first.";
    const found = (olts.data?.items ?? []).find((o) => o.id === id);
    /* Nama senama berhost seperti pemilih OLT halaman ini
       (putaran 318): pesan penahan lama menyebut nama payload
       polos yang tidak membedakan OLT senama mana yang
       nonaktif. */
    if (found) return found.is_active ? undefined : `OLT ${oltOptionLabel(olts.data?.items ?? [], found, !!olts.data?.truncated)} is inactive; enable it first before ${action}.`;
    return olts.data?.truncated
      ? "The OLT list is incomplete, so the OLT status could not be verified yet."
      : "This OLT no longer appears in the OLT list, so its status could not be verified.";
  };
  const pushBlock = (p: SpeedProfileRow): string | undefined =>
    !p.olt_id ? "An All OLTs profile is not pushed to a single OLT. Click to edit the profile and select its OLT."
      : !p.is_active ? "This profile is inactive; enable it first before pushing to the OLT."
        : oltStatusBlock(p.olt_id, "pushing");
  /* Sebab Simpan ke OLT terhalang terlihat di baris/kartu
     (putaran 328, pola F327): klik profil nonaktif atau OLT
     belum terverifikasi lama hanya menulis nota di bilah alat
     di atas daftar, jauh dari tombol yang diketuk di kartu
     mobile terbawah. Profil Semua OLT dikecualikan: kliknya
     membuka drawer Ubah, hasil yang terlihat di tempatnya.
     Klik terhalang tidak lagi menulis sebab yang sama sebagai
     nota bilah alat (putaran 597): sebabnya sudah tampil di
     bawah tombolnya, di title, dan di nama aksesibel. */
  const pushVisibleBlock = (p: SpeedProfileRow): string | undefined =>
    p.olt_id ? pushBlock(p) : undefined;
  /* Satu nama aksesibel Simpan ke OLT untuk kartu dan baris:
     sasaran OLT-nya disebut, bukan hanya di title hover
     (putaran 324). Nama diawali teks terlihatnya utuh
     (Save to OLT, atau Sending/Saving saat sibuk, pola
     putaran 353): bentuk lama Save <nama> to OLT memecah
     frasa terlihat dan tetap bernama Save selagi tombolnya
     terlihat Sending (putaran 354). */
  const saveAriaOf = (p: SpeedProfileRow) => {
    const label = pushLabel(p);
    if (label !== "Save to OLT")
      return `${label}: ${profileLabelOf(p)}${pushBlock(p) ? ` (${pushBlock(p)})` : ""}`;
    if (push.isPending && pushTarget !== p.id)
      return `Save to OLT: ${profileLabelOf(p)} (waiting for another profile to finish saving)`;
    return pushBlock(p)
      ? `Save to OLT: ${profileLabelOf(p)} (${pushBlock(p)})`
      : `Save to OLT: ${profileLabelOf(p)}`;
  };
  const syncOltBlock = oltId !== "" ? oltStatusBlock(Number(oltId), "reading profiles") : undefined;
  /* Label OLT kolom tabel/kartu dari daftar OLT halaman
     (putaran 318): olt_name payload polos tidak membedakan
     profil milik OLT senama yang mana. Profil ber-olt_id
     tetapi olt_name kosong dan OLT-nya di luar daftar termuat
     jatuh ke OLT #id lewat helper bersama, bukan mengaku
     All OLTs seolah profilnya global (putaran 647). */
  const oltLabelOfProfile = (p: SpeedProfileRow) => p.olt_id === null
    ? "All OLTs"
    : oltLabelById(olts.data?.items ?? [], p.olt_id, p.olt_name ?? "", !!olts.data?.truncated);
  /* Nama profil boleh berulang antar-OLT (duplikat hanya
     ditolak per OLT): nama aksesibel aksi baris dan judul
     dialog hapus menyebut OLT pemiliknya, bukan nama polos
     yang sama untuk dua profil berbeda (putaran 324, pola
     label berhost putaran 318). */
  const profileLabelOf = (p: SpeedProfileRow) => p.olt_id === null
    ? `${profileNameOf(p)} (All OLTs)`
    : `${profileNameOf(p)} on ${oltLabelOfProfile(p)}`;
  /* Hapus ditolak backend bila profil masih dipakai ONU,
     dirujuk preset (nama bersih + arah), atau profil global
     dihapus Admin: ketiganya tertahan dengan sebab yang sama
     di tombol dan dialog (putaran 270). Rujukan preset di
     luar daftar terlihat tetap dijaga backend. */
  const presets = useQuery({
    queryKey: ["onu-presets"],
    queryFn: () => apiList<OnuPreset>("/api/onu-presets"),
    enabled: canWrite,
    /* Rujukan preset dialog hapus ikut hidup (putaran 290). */
    refetchInterval: del ? 15_000 : false,
  });
  /* Baris OLT membawa pemilik + akses untuk scoping rujukan
     preset (putaran 272). */
  const oltRows = useQuery({
    queryKey: ["olts", "rows", ""],
    queryFn: () => apiList<OltRow>("/api/olts/rows"),
    enabled: canWrite,
    /* Cakupan rujukan preset dialog hapus ikut hidup
       (putaran 298): daftar presetnya menyegar selagi dialog
       terbuka, baris OLT penentu cakupannya harus sekelas. */
    refetchInterval: del ? 15_000 : false,
  });
  const presetRefCountOf = (p: SpeedProfileRow) =>
    scopedPresetRefs(p, presets.data?.items, oltRows.data?.items).length;
  /* Query penjaga gagal tidak terbaca nol rujukan: hapus
     tertahan sampai rujukan preset terverifikasi, bukan
     dialog yang mengaku aman lalu 409 (putaran 272). */
  const guardUnverified = presets.isError || oltRows.isError || presets.isPending || oltRows.isPending || !!presets.data?.truncated || !!oltRows.data?.truncated;
  /* Hitungan preset dari daftar terpotong adalah batas bawah
     (putaran 314): vonis terhalangnya sah, angkanya belum
     tentu total. */
  const pageRefsTruncated = !!(presets.data?.truncated || oltRows.data?.truncated);
  const pageRefCount = (n: number) => pageRefsTruncated ? `at least ${nf.format(n)}` : nf.format(n);
  const deleteBlock = (p: SpeedProfileRow): string | undefined =>
    p.onu_count > 0
      ? `Used by ${nf.format(p.onu_count)} ${pluralUnit("ONU", p.onu_count)}, cannot be deleted`
      : presetRefCountOf(p) > 0
        ? `Used by ${pageRefCount(presetRefCountOf(p))} ONU ${pluralUnit("preset", presetRefCountOf(p))}, cannot be deleted`
        : guardUnverified
          ? "Preset usage could not be verified; retry loading the preset list first"
          : p.olt_id === null && !roleIs(me.role, "superadmin")
            ? "Global (All OLTs) profile, only a Superadmin can delete it"
            : undefined;
  const sync = useMutation({
    mutationFn: (targetOltId: string) => api<{ job_id: number }>(`/api/speed-profiles/sync${qs({ olt_id: targetOltId })}`, { method: "POST" }),
    onSuccess: (r, targetOltId) => { setSyncJobs((prev) => [...prev.filter((s) => s.jobId !== r.job_id), { jobId: r.job_id, oltId: Number(targetOltId) }]); setNote(""); setNoteError(false); toast.info(`Read-from-OLT job #${r.job_id} created`); },
    onError: (e: Error) => { setNote(""); setNoteError(false); toast.error(e.message); },
  });
  /* Job baca ditelusuri seperti job simpan: daftar di-refresh saat
     jobnya selesai, bukan sesudah job dibuat (invalidasi dini
     membaca daftar lama dan hasilnya tidak pernah muncul tanpa
     refresh manual). Penilaian berjalan per OLT dari seluruh
     jejak baca (putaran 298): status dibaca dari cache query
     job yang sama dengan JobTrace (kunci ["jobs", id]), pola
     jejak push di atas. */
  const syncJobStates = useQueries({
    queries: syncJobs.map((s) => ({
      queryKey: ["jobs", s.jobId],
      queryFn: () => api<Job>(`/api/jobs/${s.jobId}`),
      retry: false,
      refetchInterval: (q: { state: { error: unknown; data?: Job } }) =>
        q.state.error || (q.state.data && jobIsDone(q.state.data.status)) ? false as const : 3000,
    })),
  });
  const syncRunningFor = (targetOltId: string) => targetOltId !== "" && syncJobs.some((s, i) =>
    s.oltId === Number(targetOltId) && !(syncJobStates[i]?.data && jobIsDone(syncJobStates[i].data.status)));
  const syncRunning = syncRunningFor(oltId);
  /* Invalidasi sekali per job baca yang sukses: daftar profil
     OLT mana pun bisa berubah oleh baca itu, dan invalidasi
     berulang tiap render tidak memberi data baru. */
  const syncInvalidatedRef = useRef<Set<number>>(new Set());
  useEffect(() => {
    syncJobs.forEach((s, i) => {
      if (jobStatusIs(syncJobStates[i]?.data?.status, "success") && !syncInvalidatedRef.current.has(s.jobId)) {
        syncInvalidatedRef.current.add(s.jobId);
        invalidate();
      }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [syncJobs, syncJobStates]);
  useEffect(() => {
    if (syncJobs.length <= 6) return;
    const doneIdx = syncJobs.findIndex((_s, i) => syncJobStates[i]?.data && jobIsDone(syncJobStates[i].data.status));
    if (doneIdx >= 0) setSyncJobs((prev) => prev.filter((_, i) => i !== doneIdx));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [syncJobs, syncJobStates]);

  const needle = q.trim().toLowerCase();
  /* Baris tampil adalah hasil saringan server q + direction
     (putaran 302): saringan klien lama di atas daftar
     terplafon membuang profil di luar baris termuat. */
  const rows = profiles.data?.items ?? [];
  /* Kolom VLAN hanya tampil bila ada profil arah ini yang mengisinya
     (dinilai sebelum pencarian supaya kolom tidak berkedip saat
     mengetik): VLAN memang bisa diisi lewat drawer profil, jadi
     kolomnya hidup, tetapi kolom strip penuh terbaca belum selesai
     dan memakan ruang napas (pola kolom Tx/Temperature Port PON). */
  /* Baris tampil ikut bukti kehadiran VLAN (putaran 306):
     daftar kehadiran tanpa q bisa terpotong plafon master
     dan menyembunyikan kolom VLAN padahal baris hasil
     pencarian yang tampil sendiri mengisi VLAN-nya. */
  /* Vonis negatif "tidak ada profil ber-VLAN" hanya dari
     daftar kehadiran utuh tanpa galat: kehadiran yang
     memuat/gagal/terpotong lama menyembunyikan kolom VLAN
     di tengah mengetik, persis kedip yang hendak dicegah
     putaran 306 (putaran 314). Bukti positif dari baris
     tampil dipertahankan. */
  const vlanPresenceKnown = vlanPresence.isSuccess && !vlanPresence.data?.truncated;
  const hasVlan = (vlanPresence.data?.items ?? []).some((p) => p.vlan_id !== null)
    || (profiles.data?.items ?? []).some((p) => p.vlan_id !== null)
    || !vlanPresenceKnown;
  // Daftar profil bisa puluhan baris: terpaginasi 20 per halaman seperti
  // daftar lain, halaman kembali ke 1 setiap filter berubah.
  /* Halaman hidup di alamat (di atas): ganti saringan membuang
     parameter page, jadi tidak ada reset lokal. */
  // Fokus tujuan klik Baca dari OLT yang terhalang (belum ada OLT dipilih).
  const oltSelectRef = useRef<HTMLSelectElement>(null);
  /* Petunjuk memilih OLT terhubung aria-describedby ke
     select-nya (putaran 200): span lepas di bawah select
     hanya tampil visual, pembaca layar yang memfokuskan
     pemilihnya tidak mendengar sebab Baca dari OLT
     terhalang. */
  const oltHintId = useId();
  const showOltHint = canWrite && !oltId && !note && !olts.isError && !olts.isPending;
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = rows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  /* Description kosong dinyatakan hanya bila ada baris lain di
     halaman ini yang terisi (putaran 630, pola induk/koordinat
     Splitter putaran 626): di daftar campuran baris tanpa
     description lama tidak menyatakan apa pun sehingga terbaca
     belum diketahui, dan description spasi-saja lolos gerbang
     truthy sebagai baris kosong polos. Halaman yang semuanya
     tanpa description tidak berubah tampilannya. */
  const hasDescription = pageRows.some((p) => p.description?.trim());
  /* Alamat disamakan ke halaman tampil (putaran 486, pola
     Splitters putaran 485): tautan page=99 lama menampilkan
     halaman terakhir kedua tab (safePage) tetapi alamatnya
     tetap mengaku halaman 99, dan sesudah baris terakhir
     halaman akhir terhapus alamatnya ikut basi. Placeholder
     adalah baris saringan sebelumnya, jadi vonis halamannya
     tidak menilai daftar kini. */
  useEffect(() => {
    if (profiles.isSuccess && !profiles.isPlaceholderData && page > pages) setPage(pages);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profiles.isSuccess, profiles.isPlaceholderData, page, pages]);

  const addButton = canWrite ? (
    <Button variant="fiber" data-add-speed-profile aria-haspopup="dialog" aria-expanded={drawer !== null && drawer.edit === null} onClick={() => setDrawer({ edit: null })}>
      <Plus size={14} aria-hidden /> Add {direction === "download" ? "download" : "upload"} profile
    </Button>
  ) : null;
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. */
  /* Filter aktif (pencarian atau pemilih OLT) bukan keadaan kosong
   * sungguhan: teks kosong menyatakan tidak ada yang cocok dan
   * tombol judul tetap tampil. Pemilih OLT ikut dihitung, bukan
   * hanya pencarian, supaya OLT tanpa profil tidak terbaca seolah
   * belum ada profil sama sekali (putaran 88). */
  const searching = needle !== "";
  const filtering = searching || oltId !== ALL;
  /* Placeholder adalah baris filter sebelumnya (putaran 318). */
  const isEmpty = profiles.isSuccess && !profiles.isPlaceholderData && rows.length === 0 && !filtering;
  /* Satu handler Reset filter untuk toolbar dan keadaan kosong. */
  const resetFilters = () => {
    /* Satu setParams untuk semua saringan, pola ONU Types
       putaran 439: setQ("") lalu setOltId(ALL) lama masing-
       masing membangun alamat dari paramsRef yang sama,
       jadi panggilan kedua menimpa yang pertama dan q
       bertahan sesudah Reset. Tab arah dipertahankan,
       searchText ikut dikosongkan supaya debounce yang
       masih menunggu tidak menghidupkan q lama lagi. */
    setSearchText("");
    const p = new URLSearchParams(paramsRef.current);
    p.delete("q"); p.delete("olt_id"); p.delete("page");
    setParams(p, { replace: true });
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };

  return (
    <>
      <PageTitle title="Speed Profile" icon={<Gauge size={16} aria-hidden />}
                 meta="Download and upload speed profiles that can be pushed to an OLT. Each ONU pairs one download profile with one upload profile.">
        {!isEmpty && addButton}
      </PageTitle>

      {/* Distance tab ke bilah alat 24px (mb-6), ritme antar bagian
          yang sama dengan pembungkus PillTabs Detail OLT, Graph
          Data, dan tab Splitters (putaran 168). */}
      {guardUnverified && canWrite && (
        <div className="mb-6">
          <FilterStateNote loading={presets.isPending || oltRows.isPending} error={presets.error?.message ?? oltRows.error?.message}
                           truncated={listTruncation(presets.data) ?? listTruncation(oltRows.data)}
                           onRetry={() => Promise.all([presets.refetch(), oltRows.refetch()])} retryBusy={presets.isFetching || oltRows.isFetching} label="Preset" />
        </div>
      )}

      <div className="mb-6">
        <PillTabs
          label="Speed profile direction"
          tabs={[{ value: "download", label: "Download" }, { value: "upload", label: "Upload" }] as const}
          value={direction}
          onChange={setDirection}
          idPrefix="speed-profile"
        />
      </div>

      {/* Panel tab terhubung ke tabnya (pola GraphData putaran 79):
          tanpa ini tab tidak mengendalikan apa pun bagi pembaca
          layar dan panel tidak bisa difokus dari tab. */}
      <div role="tabpanel" id={pillTabId("speed-profile", direction, "panel")} aria-labelledby={pillTabId("speed-profile", direction, "tab")} tabIndex={0} className="outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
      {/* items-start: petunjuk di bawah pemilih OLT membuat
          pembungkusnya lebih tinggi dari kontrol lain; items-center
          lama menggeser isian cari dan tombol Baca dari OLT turun
          ±9px dari tepi atas select sehingga tiga kontrol sebaris
          tidak sejajar tepinya (tangkapan putaran 134). */}
      {/* Celah baris bungkus 16px (gap-y-4, putaran 192):
          label OLT yang membungkus ke baris sendiri tidak
          menempel ke isian cari di atasnya, setoken bilah
          alat berlabel Logs. */}
      <div className={`${toolbarRow} items-start`}>
        {/* Urutan bilah alat satu bahasa dengan daftar lain
            (Users, Types, Splitters, Logs, Unconfigured): cari
            dulu, lalu saringan, lalu aksi (putaran 104). Urutan
            lama menaruh pemilih OLT sebelum isian cari, satu-
            satunya daftar yang berbeda, termasuk di mobile. */}
        {/* sm:mt-5: pemilih OLT kini berlabel terlihat di atas
            isian (putaran 140), kolomnya 20px lebih tinggi dari
            isian cari; bilah alat tetap items-start karena
            petunjuk di bawah select, jadi kontrol sebarisnya
            digeser turun setinggi baris label supaya tepi atas
            ketiganya sejajar. Di mobile kontrol bertumpuk dan
            geseran tidak dipakai. */}
        <SearchField value={searchText} onChange={setSearchText} maxLength={200}
                     placeholder="Search profiles…" ariaLabel="Search profiles…: Search profiles by name"
                     wrapperClassName="relative min-w-52 flex-1 sm:mt-5 sm:max-w-sm" />
        {/* Keadaan daftar OLT dinyatakan di pemilihnya (pola
            Unconfigured dan Logs): selama dimuat select hanya
            menunjukkan Semua OLT, dan itu tidak boleh terbaca
            sebagai memang tidak ada OLT lain. Lebar kolom dikunci
            sm:w-64 seperti kolom select Unconfigured: lebar
            shrink-to-fit lama ditentukan teks petunjuk di bawah
            select (sekitar 340px), lebih lebar dari select-nya
            sendiri, sehingga tombol Baca dari OLT terdorong
            menjauh dan tampak melayang terpisah dari kontrol lain
            (tangkapan putaran 136). Petunjuk kini membungkus di
            dalam kolom selebar select-nya. Khusus sm sampai md
            kolomnya 224px (putaran 537): di lebar 640 isi baris
            576px, kolom 256px plus lantai isian cari 208px dan
            tombol Baca 120px tidak muat sebaris sehingga tombol
            itu yatim di baris kedua (y411, sisa baris kosong),
            padahal teks petunjuk hanya 176px dan nilai select
            pendek; 224px membuat ketiganya sebaris (isian cari
            208px di 640) dan mulai md kolom kembali 256px. */}
        <span className="w-full sm:max-md:w-56 md:w-64">
          {/* Label terlihat di atas select (putaran 140): select
              ber-aria-label saja tampil anonim sesudah OLT dipilih
              ("TGR" tanpa nama kontrolnya), pola select bilah
              alat Logs, Users, ONU Types, dan Unconfigured. */}
          {/* Nama select diawali label terlihat OLT, pola Zone
              filter Splitters: "Select OLT" lama tidak diawali
              teks terlihatnya (putaran 360). */}
          <label className={filterLabel}>
            OLT
            <select ref={oltSelectRef} value={oltId} onChange={(e) => { setOltId(e.target.value); setNote(""); setNoteError(false); }}
                    aria-label="OLT filter" aria-describedby={[showOltHint ? oltHintId : undefined, olts.isPending || olts.isError || olts.data?.truncated ? "sp-olt-note" : undefined].filter(Boolean).join(" ") || undefined} className={`${filterInput} w-full`}>
              <option value={ALL}>All OLTs</option>
              {/* OLT terpilih yang hilang dari daftar (terhapus
                  selagi halaman terbuka) tetap tampil sebagai opsi
                  cadangan: tanpa ini select mengaku "All OLTs"
                  padahal daftar di bawahnya masih tersaring OLT
                  itu (pola opsi cadangan filter Logs putaran 128
                  dan Unconfigured putaran 130). */}
              {oltId !== ALL && !(olts.data?.items ?? []).some((o) => String(o.id) === oltId) && (
                <option value={oltId}>{olts.isPending ? `Loading OLT (id ${oltId})` : `Saved OLT (id ${oltId})`}</option>
              )}
              {/* Label senama berhost seperti pemilih OLT lain
                  (putaran 314): saringan profil bisa salah OLT
                  bila dua OLT senama, dan daftar terpotong tidak
                  bisa membuktikan nama unik. */}
              {(olts.data?.items ?? []).map((o) => <option key={o.id} value={o.id}>{oltOptionLabel(olts.data?.items ?? [], o, !!olts.data?.truncated)}</option>)}
            </select>
          </label>
          <FilterStateNote id="sp-olt-note" loading={olts.isPending} error={olts.isError ? olts.error.message : undefined}
                           onRetry={() => olts.refetch()} retryBusy={olts.isFetching} label="OLT" truncated={listTruncation(olts.data)} />
          {/* Petunjuk memilih OLT menempel di pemilihnya, bukan
              baris lepas sesudah tombol Baca: di mobile baris
              lepas itu menambah satu baris bilah alat lagi
              (putaran 124). */}
          {showOltHint && (
            /* Satu baris di kolom 256px (putaran 140): kalimat
               lama membungkus dua baris dan membuat tepi bawah
               bilah alat bergerigi terhadap isian cari; tombol
               Baca dari OLT dan nota galat sesudah klik menyebut
               sumber device-nya secara utuh. */
            /* mt-1.5 setoken petunjuk Field di bawah kontrolnya
               (putaran 172). */
            <span id={oltHintId} className={fieldHint}>Select an OLT to read its profiles.</span>
          )}
        </span>
        {/* Reset toolbar saat filter aktif dan hasil tidak kosong,
            pola Configured dan Unconfigured (putaran 122); urutan
            cari, saringan, reset, lalu aksi Baca dari OLT.
            Reset ikut tampil selagi muat awal tersaring, placeholder
            kosong berjalan, dan galat awal tanpa data (putaran 578,
            pola Users 575, ONU Types 576, tab Splitter 577): syarat
            lama hanya menampilkannya sesudah baris tiba, jadi di
            mobile tombol Baca dari OLT selebar baris 350px saat
            skeleton menyusut mendadak ke 236px begitu Reset 102px
            muncul di baris yang sama saat data tiba (terukur q=a
            390px, keduanya y457), sedangkan galat awal tersaring
            hanya memegang Try Again tanpa jalan keluar satu klik
            dari filter aktif. Hasil kosong yang sudah tiba tetap
            hanya Reset empty state, tanpa duplikasi. */}
        {filtering && (rows.length > 0 || profiles.isPending
          || (profiles.isPlaceholderData && !profiles.isError && rows.length === 0)
          || (profiles.isError && !profiles.data)) && (
          <Button variant="quiet" className="shrink-0 sm:mt-5" onClick={resetFilters}>Reset filters</Button>
        )}
        {canWrite && (
          /* Terhalang, bukan mati diam: klik tanpa OLT terpilih
             menyatakan sebabnya sebagai catatan galat dan memindahkan
             fokus ke pemilih OLT (pola Simpan sebagai preset
             Authorize); catatan petunjuk di bawah tetap tampil
             sebelum klik pertama. */
          <Button blocked={!oltId || !!syncOltBlock} disabled={sync.isPending || syncRunning} busy={sync.isPending || syncRunning} className="flex-1 sm:mt-5 sm:flex-none"
                  title={!oltId ? "Select an OLT first to read profiles from the device." : syncOltBlock ?? (syncRunning ? "A read-from-OLT job is already running." : undefined)}
                  /* Sebab terhalang masuk nama aksesibel, bukan hanya
                     title (pola aksi massal Configured): pembaca layar
                     yang memfokuskan tombolnya mendengar sebabnya
                     sebelum mengklik, bukan sesudah nota galat tampil
                     (putaran 206). */
                  aria-label={sync.isPending || syncRunning ? `Reading… (Read from OLT${syncOltBlock ? `: ${syncOltBlock}` : ""})` : !oltId ? "Read from OLT (select an OLT first to read profiles from the device)" : syncOltBlock ? `Read from OLT (${syncOltBlock})` : undefined}
                  onClick={() => {
                    if (!oltId || syncOltBlock) {
                      setNote(!oltId ? "Select an OLT first to read profiles from the device." : syncOltBlock!);
                      setNoteError(true);
                      oltSelectRef.current?.focus();
                      return;
                    }
                    sync.mutate(oltId);
                  }}>
            {sync.isPending || syncRunning ? "Reading…" : "Read from OLT"}
          </Button>
        )}
        {/* Nota hasil aksi seukuran nota lokal Authorize (text-sm,
            putaran 100): tanpa ukuran ia mewarisi ukuran dasar dan
            melompat lebih besar dari petunjuk text-xs yang
            digantikannya di baris yang sama. */}
        {/* pt-2.5: nota teks sebaris diratakan ke tengah kontrol
            42px di sebelahnya sesudah bilah alat menjadi
            items-start; sm:pt-[30px] menambah baris label
            pemilih OLT (20px, putaran 140) supaya nota tetap
            setengah kontrol yang kini turun sm:mt-5. */}
        {note && <span className={`pt-2.5 text-sm sm:pt-[30px] ${noteError ? "text-down" : "text-muted"}`} role={noteError ? "alert" : "status"}>{note}</span>}
      </div>
      {/* Jejak job dibungkus mb-6 seperti jejak pindai Unconfigured:
          JobTrace hanya membawa mt-3 sendiri, jadi tanpa bungkus
          ini kotak jejak yang aktif menempel langsung ke kartu
          tabel di bawahnya tanpa jarak antar bagian 24px
          (putaran 110, angka putaran 168); mt-3 jejak pertama
          dinetralkan supaya jarak bilah alat ke jejak tetap token
          bilah alat 20px, bukan 32px (putaran 124). */}
      {(pushJobs.length > 0 || syncJobs.length > 0) && (
        <div className="mb-6 [&>*:first-child]:mt-0">
          {pushJobs.map((s) => <JobTrace key={s.jobId} jobId={s.jobId} />)}
          {syncJobs.map((s) => <JobTrace key={s.jobId} jobId={s.jobId} />)}
        </div>
      )}

      <MasterListNote list={profiles.data} noun="speed profiles" hint="Use search, direction, or the OLT filter to narrow the list." className="mb-6" />

      <TableCard
        caption={`List of ${direction === "download" ? "download" : "upload"} speed profiles`}
        /* Baris bertombol aksi sm 40px hanya untuk peran tulis:
           skeleton tall mengikuti tinggi baris aslinya
           (putaran 116). Kelas bar skeleton ikut diikat peran
           yang sama: rowClass tetap 62px lama menimpa tallRows
           kondisionalnya, jadi skeleton peran baca-saja tampil
           20px per baris lebih tinggi dari baris aslinya
           (putaran 148). Pitch baca-saja 49px, bukan 47px: sel
           STATUS berisi TonePill 22px (teks 16 + bantalan 4 +
           border 2) yang lebih tinggi dari teks sel 20px,
           jadi 22 + bantalan sel 26 + garis baris 1 (putaran
           158, setoken bar baca-saja TR-069 45px). */
        tallRows={canWrite}
        /* Kartu mobile terukur 203,9px peran tulis di semua
           20 kartu halaman pertama (putaran 561, lebar kartu
           280-920px): bantalan+border 42 + judul 22 + mt-2 +
           meta 19,9 + blok aksi mt-4 dan dua baris tombol
           44px bercelah 8 = 203,9px; baca-saja tanpa blok
           aksi 112px menjadi 91,9px. Skeleton 205/93 lama
           membulatkan meta ke atas sehingga empat kartu
           skeleton ponsel melompat 4px saat data tiba. */
        skeletonRowClass={canWrite ? "h-[63px]" : "h-[45px]"}
        cardSkeletonHeight={canWrite ? 204 : 92}
        query={{ ...profiles, data: pageRows, refetch: retryProfiles }}
        loadingText="Loading speed profiles…"
        /* Arah dan pencarian dinilai server (putaran 302):
           daftar kosong berarti memang tidak ada profil yang
           cocok, bukan baris termuatnya kebetulan arah lain. */
        empty={filtering ? "No profiles match these filters."
          : `No ${direction === "download" ? "download" : "upload"} speed profiles yet.`}
        emptyIcon={filtering ? <MagnifyingGlass size={22} aria-hidden /> : <Gauge size={22} aria-hidden />}
        emptyAction={filtering
          ? <Button variant="fiber" onClick={resetFilters}>Reset filters</Button>
          : addButton ?? undefined}
        columns={hasVlan ? [
          /* Aksi 29%: tiga aksi sebaris (Ubah, Simpan ke OLT, Hapus)
             butuh sekitar 270px termasuk bantalan sel; 22% lama masih
             membungkus Hapus ke baris kedua di lebar lg. Ruang diambil
             dari Nama, Speed, OLT, dan Status. Di 2xl Aksi 21%
             (±286px pada tabel 1360px) tetap menampung 270px itu dan
             Status 9% (±122px) tetap menampung pill Nonaktif ±106px
             termasuk bantalan sel: ruang kosong antara pill Status
             yang sudah rata tengah dan aksi menyusut, ruangnya
             pindah ke Nama supaya nama profil panjang lebih jarang
             membungkus (putaran 104 dan 142, pola penyeimbangan 2xl
             User Management). */
          { label: "Name", className: "w-[24%] 2xl:w-[34%]" }, { label: "Speed", className: "w-[12%] text-right" },
          { label: "OLT", className: "w-[10%]" }, { label: "VLAN", className: "w-[7%] text-right" },
          { label: "ONU", className: "w-[7%] text-right" }, { label: "Status", className: "w-[11%] text-center 2xl:w-[9%]" },
          { label: "Actions", className: "w-[29%] text-right 2xl:w-[21%]" },
        ] : [
          /* Tanpa kolom VLAN, ruangnya kembali ke Nama dan Aksi;
             penyeimbangan 2xl yang sama (Aksi 22% ±299px, Status
             9% ±122px pada tabel 1360px, putaran 142). */
          { label: "Name", className: "w-[28%] 2xl:w-[39%]" }, { label: "Speed", className: "w-[12%] text-right" },
          { label: "OLT", className: "w-[11%]" },
          { label: "ONU", className: "w-[7%] text-right" }, { label: "Status", className: "w-[11%] text-center 2xl:w-[9%]" },
          { label: "Actions", className: "w-[31%] text-right 2xl:w-[22%]" },
        ]}
        card={(p: SpeedProfileRow) => (
          <MobileCard key={p.id}>
            {/* gap-3: jarak judul ke kapsul 12px, satu bahasa
                kepala kartu mobile rute fokus (putaran 136). */}
            <MobileCardHead title={profileNameOf(p)}>
              <ActivePill active={p.is_active} />
            </MobileCardHead>
            {/* Segmen meta tidak terpotong di tengah frasa ("ONU" /
                angka, "VLAN" / nomor): MetaSegments bersama membungkus
                hanya di antara segmen, pemisah menempel pada segmen
                berikutnya. Nama OLT boleh membungkus: nama panjang
                tidak terpotong keluar kartu. */}
            {/* Kata sans, angka mono per segmen: pembungkus mono lama
                ikut memono-kan nama OLT dan kata VLAN/ONU, padahal
                kolom OLT desktop sans (putaran 88). */}
            <p className={cardMetaFirst}>
              <MetaSegments segments={[
                <SpeedValue kbps={p.speed_kbps} />,
                oltLabelOfProfile(p),
                /* Cermin kolom VLAN desktop: kolomnya hanya ada
                   bila ada profil ber-VLAN (hasVlan), dan baris
                   tanpa VLAN di sana strip no VLAN yet. Kartu
                   lama melewatkan segmennya diam-diam sehingga
                   profil tanpa VLAN terbaca belum diketahui
                   (putaran 611). */
                ...(hasVlan ? [p.vlan_id !== null ? <span className="whitespace-nowrap">VLAN <span className="font-mono-num">{p.vlan_id}</span></span> : "no VLAN yet"] : []),
                <span className="whitespace-nowrap">ONU <span className="font-mono-num">{nf.format(p.onu_count)}</span></span>,
              ]} />
            </p>
            {/* Description yang diisi operator di drawer tampil di
                daftar: sebelumnya nilai tersimpan itu tidak pernah
                terlihat di baris maupun kartu sehingga operator
                tidak bisa membedakan profil bernama mirip tanpa
                membuka Ubah satu per satu (putaran 248). Baris
                meta kedua setoken cardMetaNext kartu mobile lain;
                kartu tanpa description tidak berubah, cermin
                skeleton tetap kartu tipikal tanpa description. */}
            {hasDescription && <p className={`${cardMetaNext} break-words`}>{p.description?.trim() ? p.description.trim() : "no description"}</p>}
            {canWrite && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${profileLabelOf(p)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === p.id} onClick={() => setDrawer({ edit: p })}>Edit</Button>
                {/* Profil Semua OLT: klik membuka Ubah supaya OLT-nya bisa dipilih
                    (tombol disabled + tooltip tidak menjelaskan apa pun di sentuh). */}
                {/* Push bersama menonaktifkan tombol semua baris:
                    baris bukan sasaran menyebut sebab tunggunya,
                    bukan redup tanpa sebab (putaran 204). */}
                {/* Hierarki yang sama dengan baris desktop:
                    Save to OLT adalah aksi komit kartu ini, jadi
                    semibold di atas Edit yang rutin; keadaan
                    terhalang tetap muted bergaris titik dari
                    Button (putaran 441). */}
                <Button size="sm" variant="secondary" disabled={push.isPending || pushRunningFor(p.id)} busy={pushTarget === p.id && push.isPending} className={`w-full ${p.olt_id && !pushBlock(p) ? "font-semibold" : ""}`} blocked={!!pushBlock(p)}
                        title={push.isPending && pushTarget !== p.id ? "Waiting for another profile to finish saving to the OLT." : pushBlock(p) ?? `Push this profile to OLT ${oltLabelOfProfile(p)}`}
                        aria-label={saveAriaOf(p)} aria-haspopup={!p.olt_id ? "dialog" : undefined} aria-expanded={!p.olt_id ? drawer?.edit?.id === p.id : undefined}
                        onClick={() => { if (!p.olt_id) { setDrawer({ edit: p }); return; } if (pushBlock(p)) { return; } setPushTarget(p.id); push.mutate(p); }}>{pushLabel(p)}</Button>
                {/* Tiga aksi dalam grid dua kolom: Hapus melebar penuh di
                    baris kedua supaya tidak jadi tombol yatim setengah lebar. */}
                <Button size="sm" variant="danger" className="col-span-2 w-full" blocked={!!deleteBlock(p)}
                        title={deleteBlock(p)}
                        aria-label={deleteBlock(p) ? `Delete ${profileLabelOf(p)} (${deleteBlock(p)})` : `Delete ${profileLabelOf(p)}`} aria-haspopup="dialog" aria-expanded={del?.id === p.id}
                        onClick={() => setDel(p)}>Delete</Button>
              </div>
            )}
            {canWrite && pushVisibleBlock(p) && (
              <p className={`mt-1.5 ${mutedText}`} role="status">{pushVisibleBlock(p)}</p>
            )}
          </MobileCard>
        )}
        row={(p: SpeedProfileRow) => (
          <tr key={p.id}>
            {/* Subbaris description setoken subbaris sel lain
                (cellSub): nama tetap semibold satu baris pertama,
                description membungkus utuh di bawahnya; baris
                tanpa description tidak berubah (putaran 248). */}
            <td><span className={strongBreak}>{profileNameOf(p)}</span>{hasDescription && <span className={cellSub}>{p.description?.trim() ? p.description.trim() : "no description"}</span>}</td>
            <td className={monoRight}><SpeedValue kbps={p.speed_kbps} /></td>
            <td className="break-words">{oltLabelOfProfile(p)}</td>
            {hasVlan && <td className={monoRight}>{orDashSr(p.vlan_id, "no VLAN yet")}</td>}
            <td className={monoRight}>{nf.format(p.onu_count)}</td>
            <td className="text-center">
              <ActivePill active={p.is_active} />
            </td>
            <td className="text-right">
              {canWrite ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Edit ${profileLabelOf(p)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === p.id} onClick={() => setDrawer({ edit: p })}>Edit</Button>
                  {/* Simpan ke OLT adalah aksi komit baris ini (mendorong
                      profil ke device): semibold supaya hierarkinya di
                      atas Ubah yang rutin, dan tidak terbaca abu seperti
                      nonaktif (tangkapan putaran 54). Keadaan terhalang
                      (Semua OLT) tetap muted bergaris titik dari Button. */}
                  <Button size="sm" variant="quiet" disabled={push.isPending || pushRunningFor(p.id)} busy={pushTarget === p.id && push.isPending} blocked={!!pushBlock(p)}
                          className={p.olt_id && !pushBlock(p) ? "font-semibold" : ""}
                          title={push.isPending && pushTarget !== p.id ? "Waiting for another profile to finish saving to the OLT." : pushBlock(p) ?? `Push this profile to OLT ${oltLabelOfProfile(p)}`}
                          aria-label={saveAriaOf(p)} aria-haspopup={!p.olt_id ? "dialog" : undefined} aria-expanded={!p.olt_id ? drawer?.edit?.id === p.id : undefined}
                          onClick={() => { if (!p.olt_id) { setDrawer({ edit: p }); return; } if (pushBlock(p)) { return; } setPushTarget(p.id); push.mutate(p); }}>{pushLabel(p)}</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={!!deleteBlock(p)}
                          title={deleteBlock(p)}
                          aria-label={deleteBlock(p) ? `Delete ${profileLabelOf(p)} (${deleteBlock(p)})` : `Delete ${profileLabelOf(p)}`} aria-haspopup="dialog" aria-expanded={del?.id === p.id}
                          onClick={() => setDel(p)}>Delete</Button>
                </div>
              ) : dashSr("no actions")}
              {canWrite && pushVisibleBlock(p) && (
                <span className={`mt-1.5 block break-words text-right ${mutedText}`} role="status">{pushVisibleBlock(p)}</span>
              )}
            </td>
          </tr>
        )}
      />
      {/* Footer hitungan tampil juga untuk satu halaman: pencarian
          satu halaman tetap mengumumkan jumlah hasilnya. */}
      {profiles.data && (
      /* Footer ikut teredup selagi placeholder (putaran 318). */
      <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={rows.length} unit="profiles" busy={profiles.isPlaceholderData} totalNote={profiles.data?.truncated ? `counted from loaded rows (list incomplete: first ${nf.format(profiles.data.items.length)} of ${nf.format(profiles.data.total ?? 0)} matching profiles).` : undefined}>
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label={`Pagination for the ${direction === "download" ? "download" : "upload"} profile list`} />}
        </PageFooter>
      )}
      </div>

      {drawer && (
        <ProfileDrawer edit={drawer.edit} direction={direction} olts={olts.data?.items ?? []}
                       oltsState={{ isPending: olts.isPending, error: olts.error?.message ?? null, isFetching: olts.isFetching, onRetry: () => olts.refetch(), truncated: listTruncation(olts.data) }}
                       onClose={() => setDrawer(null)} />
      )}
      {del && delShown && (
        <Confirm
          title={`Delete ${profileLabelOf(delShown)}?`}
          body={delGone
            ? "This speed profile no longer appears in the list. Close this dialog and check the list again."
            : delShown.onu_count > 0
            ? `This profile is used by ${nf.format(delShown.onu_count)} ${pluralUnit("ONU", delShown.onu_count)}. Change ${delShown.onu_count === 1 ? "that ONU's profile" : "those ONUs' profiles"} first, then this profile can be deleted.`
            : presetRefCountOf(delShown) > 0
              ? `This profile is used by ${pageRefCount(presetRefCountOf(delShown))} ONU ${pluralUnit("preset", presetRefCountOf(delShown))}. Change ${presetRefCountOf(delShown) === 1 ? "that preset" : "those presets"} first, then this profile can be deleted.`
              : guardUnverified
                ? "Preset usage could not be verified yet. Retry loading the preset list, then try again."
                : delShown.olt_id === null && !roleIs(me.role, "superadmin")
                  ? "This is a global (All OLTs) profile. Only a Superadmin can delete it."
                  : "The speed profile will be permanently deleted."}
          action="Delete"
          /* Baris hilang, pemakaian, belum terverifikasi, dan
             profil global sudah kalimat badan, sebab kaki yang
             sama dibuang (putaran 594). */
          disabled={delGone || !!deleteBlock(delShown)}
          busy={remove.isPending}
          error={remove.error?.message}
          onConfirm={() => remove.mutate(delShown)}
          onClose={() => { remove.reset(); setDel(null); }}
        />
      )}
    </>
  );
}
