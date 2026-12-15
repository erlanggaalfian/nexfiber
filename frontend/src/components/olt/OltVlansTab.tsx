import { MagnifyingGlass, Tag } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import * as z from "zod";
import { Confirm, Drawer, Field, FilterStateNote, JobTrace, MetaSegments, MobileCard, MobileCardHead, SearchField, retryRestoringFocus, TableCard, cardActions, cardMetaFirst, cardMetaNext, cellSub, dashSr, formGrid2, input, rowActions, monoInput, toolbarRowCenter, blockBreak, errorTextXs, mutedText, mutedTextXs } from "../crud";
import { MasterListNote, NoticeBanner, nf, pluralUnit, kindIs, pushStateIs } from "../data";
import { ModalShell } from "../onu/modals/ModalShell";
import { Button } from "../ui/button";
import { TonePill } from "../ui/StatusBadge";
import { PageFooter, Pagination } from "../ui/Pagination";
import { ApiError, api, apiList, qs, type OltInterfacesResponse, type Vlan } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { isJobActive, useJob, jobIsDone, jobStatusIs } from "../../lib/jobs";
import { isWellFormedText, liveRowById, snapshotConflict, withinCodePoints } from "../../lib/formSchemas";
import { useSearchParams } from "react-router";
import { TabHead } from "./TabHead";

const VLAN_TYPES = ["internet", "management", "voip", "iptv", "other"] as const;
const TAG_ACTIONS = ["tag", "transparent", "translate"] as const;

/** Label tampil nilai mentah backend (satu sumber untuk tabel, kartu
 *  mobile, dan pilihan drawer). */
const TYPE_LABEL: Record<string, string> = {
  internet: "Internet", management: "Management", voip: "VoIP", iptv: "IPTV", other: "Other",
};
const TAG_LABEL: Record<string, string> = {
  tag: "Tag", transparent: "Transparent", translate: "Translate",
};
/* Type/tag/mode port dinilai hasil trim tanpa peka huruf
   (putaran 655, pola label mode/DHCP port putaran 654): nilai
   kosong atau spasi-saja lama tampil kosong polos di sel tabel,
   segmen kartu mobile, sesudah titik dua mode port, dan opsi
   tersimpan drawer menjadi " (saved)", dan nilai bertepi spasi
   atau berhuruf besar lolos mentah melewati peta labelnya.
   Kosong dinyatakan Unknown, nilai asing tampil apa adanya
   hasil trim. */
const typeLabel = (t: string) => {
  const clean = t.trim();
  return TYPE_LABEL[clean.toLowerCase()] ?? (clean || "Unknown");
};
const tagLabel = (t: string) => {
  const clean = t.trim();
  return TAG_LABEL[clean.toLowerCase()] ?? (clean || "Unknown");
};
/* Mode port tersimpan di JSONB hanya disanitasi teks-ke-teks
   backend: nilai di luar tagged/untagged tampil apa adanya,
   bukan mengaku Untagged (putaran 263). */
const portModeLabel = (m: string) => {
  const clean = m.trim();
  const lower = clean.toLowerCase();
  return lower === "tagged" ? "Tagged" : lower === "untagged" ? "Untagged" : (clean || "Unknown");
};

/** Keadaan push VLAN OLT: backend mengirim push_state pada daftar
 *  manager (include_inactive), dinilai pushStateIs hasil trim
 *  tanpa peka huruf (putaran 674). Cadangan untuk server lama
 *  yang tidak mengirim push_state sama sekali: VLAN OLT nonaktif
 *  dengan push_state kosong berarti push gagal. Nilai asing
 *  yang terisi tidak mengaku gagal maupun pending. */
const pushFailed = (v: Vlan) =>
  pushStateIs(v.push_state, "failed")
  || (v.olt_id !== null && !v.is_active && (v.push_state ?? "").trim() === "");
const pushPending = (v: Vlan) => pushStateIs(v.push_state, "pending");

/** Sebab tombol Port terhalang, satu sumber untuk kartu, baris tabel,
 *  dan dialog penjelasnya: null berarti port uplink bisa diatur. */
const portBlockReason = (v: Vlan, inactive = false): string | null =>
  v.olt_id === null
    ? "Global VLANs have no per-OLT uplink ports, so their ports are not configured here."
    : inactive
      ? "This OLT is inactive, so uplink ports cannot be changed on the device. Enable it in OLT Management first."
      : pushFailed(v)
      ? "Sending this VLAN to the OLT failed. Resend it first with the Resend button on the same row, then configure its ports."
      : pushPending(v)
        ? "Sending this VLAN to the OLT is still running. Wait until it finishes, then configure its ports."
        : null;
/** VLAN global hanya bisa ditulis Superadmin (backend
 *  _require_global_write): sebab terhalang satu sumber
 *  untuk Edit dan dialog Hapus (putaran 273). */
const globalVlanWriteReason = (isSuperadmin: boolean, v: Vlan) =>
  v.olt_id === null && !isSuperadmin ? "Only a Superadmin can change a global VLAN." : null;
/** Nama uplink kanonis backend (zte_c320.validate_uplink_name):
 *  gei/xgei + tiga komponen 1..64, pemisah _ atau -, nol di
 *  depan runtuh ke bentuk int-nya. Null berarti nama tidak
 *  sah dan backend menolaknya bila terkirim. */
const canonicalUplinkName = (name: string): string | null => {
  const m = /^(x?gei)[_-]([0-9]+)\/([0-9]+)\/([0-9]+)$/i.exec(name.trim());
  if (!m) return null;
  const parts = [Number(m[2]), Number(m[3]), Number(m[4])];
  if (parts.some((n) => !Number.isInteger(n) || n < 1 || n > 64)) return null;
  return `${m[1].toLowerCase()}_${parts[0]}/${parts[1]}/${parts[2]}`;
};

function PushStatePill({ vlan }: { vlan: Vlan }) {
  if (pushFailed(vlan)) return <TonePill tone="down">Push failed</TonePill>;
  if (pushPending(vlan)) return <TonePill tone="warn">Push running</TonePill>;
  return null;
}

type VlanForm = z.infer<ReturnType<typeof makeVlanSchema>>;
const vlanNum = (min: number, max: number, label: string, stored = "") =>
  z.string().refine(
    (v) => v === "" || v === stored || (/^\d+$/.test(v) && Number(v) >= min && Number(v) <= max),
    `${label} must be ${min} to ${max}`,
  );
// Nama dan deskripsi VLAN OLT dikirim ke CLI device: tanda tanya
// membuka bantuan interaktif CLI ZTE dan karakter kontrol ditolak
// transport, jadi keduanya ditolak di sini sejajar gerbang server
// (putaran 103) alih-alih gagal sebagai job device.
const cliText = (v: string) => isWellFormedText(v) && !/[?\u0000-\u001f\u007f]/.test(v);
const CLI_TEXT_MSG = "Question marks, control characters, and invalid characters cannot be used in OLT CLI text";
/* Skema per suntingan: nilai tersimpan persis lewat apa
   adanya (pola allowStoredFor putaran 276-278) dan PATCH
   hanya mengirim field yang berubah, jadi nama/deskripsi
   warisan bertanda tanya, tipe/tag_action di luar enum, dan
   gemport/user_vlan warisan di luar rentang tidak lagi
   mengunci suntingan field lain. Nilai yang diubah tetap
   digerbangi penuh. Pasangan tag_action/user_vlan hanya
   dinilai bila pasangan itu disentuh, sejajar gerbang
   keadaan akhir backend yang hanya menilai pasangan saat
   salah satunya terkirim (putaran 279). */
const makeVlanSchema = (edit: Vlan | null) => {
  const storedName = edit?.name ?? "";
  const storedDesc = edit?.description ?? "";
  const storedType = edit?.type ?? "";
  const storedTag = edit?.tag_action ?? "tag";
  const storedGemport = edit?.gemport ? String(edit.gemport) : "";
  const storedUserVlan = edit?.user_vlan ? String(edit.user_vlan) : "";
  return z.object({
    vlan_id: z.string().min(1, "Required").refine(
      (v) => /^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 4094, "Number from 1 to 4094"),
    name: z.string()
      .refine((v) => v.trim() === storedName.trim() || withinCodePoints(100)(v.trim()), "Maximum 100 characters")
      .refine((v) => v === storedName || cliText(v), CLI_TEXT_MSG)
      .trim().min(1, "Required"),
    /* Pesan enum eksplisit seperti vlan_mode TR-069 (putaran
       271): pesan bawaan zod tidak menyebut pilihan yang
       harus diambil operator untuk nilai warisan. */
    type: z.string().refine(
      (v) => (VLAN_TYPES as readonly string[]).includes(v) || v === storedType,
      "Select a VLAN type"),
    description: z.string()
      .refine((v) => v.trim() === storedDesc.trim() || withinCodePoints(255)(v.trim()), "Description is at most 255 characters")
      .refine((v) => v === storedDesc || cliText(v), CLI_TEXT_MSG),
    /* Batas atas sama dengan skema backend (le=2147483647):
       angka raksasa lama lolos cek >= 1 lalu ditolak 422
       umum (putaran 267). */
    gemport: z.string().refine(
      (v) => v === "" || v === storedGemport || (/^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 2147483647), "GEM port must be 1 to 2147483647"),
    tag_action: z.string().refine(
      (v) => (TAG_ACTIONS as readonly string[]).includes(v) || v === storedTag,
      "Select a tag action"),
    user_vlan: vlanNum(1, 4094, "User VLAN", storedUserVlan),
  // Pasangan tag_action/user_vlan satu kesatuan sejajar gerbang server
  // (putaran 187): user_vlan adalah target translate, jadi translate
  // wajib ber-target berbeda dari nomornya sendiri dan aksi lain tidak
  // boleh membawa target.
  }).superRefine((f, ctx) => {
    const pairTouched = !edit || f.tag_action !== storedTag || f.user_vlan !== storedUserVlan;
    if (!pairTouched) return;
    if (f.tag_action === "translate") {
      if (f.user_vlan === "") {
        ctx.addIssue({ code: "custom", path: ["user_vlan"], message: "Required for the Translate action" });
      } else if (Number(f.user_vlan) === Number(f.vlan_id)) {
        ctx.addIssue({ code: "custom", path: ["user_vlan"], message: "User VLAN must differ from the VLAN number" });
      }
    } else if (f.user_vlan !== "") {
      ctx.addIssue({ code: "custom", path: ["user_vlan"], message: "User VLAN is only for the Translate action" });
    }
  });
};

function VlanDrawer({ oltId, edit, existing, existingIncomplete, editGone, onClose }: {
  oltId: number; edit: Vlan | null;
  /** Daftar VLAN terpotong: target user_vlan di luar baris
      termuat tidak bisa divonis hilang (putaran 299). */
  existingIncomplete?: boolean;
  /** Baris VLAN termuat tab ini untuk cerminan nomor
      duplikat dan keberadaan target user_vlan backend
      (putaran 269), dan konflik suntingan bersamaan
      terhadap snapshot edit (putaran 285). */
  existing: Vlan[];
  /** Baris edit hilang dari daftar penuh selagi drawer
      terbuka (putaran 297, pola drawer Settings putaran
      294): induk yang menilai dari query-nya karena
      existing kosong tidak membedakan hilang dari belum
      termuat. */
  editGone?: boolean;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const { register, handleSubmit, formState, watch, setError, setFocus } = useForm<VlanForm>({
    resolver: zodResolver(makeVlanSchema(edit)),
    mode: "onTouched",
    defaultValues: {
      vlan_id: edit ? String(edit.vlan_id) : "",
      name: edit?.name ?? "",
      type: (edit?.type ?? "internet") as VlanForm["type"],
      description: edit?.description ?? "",
      gemport: edit?.gemport ? String(edit.gemport) : "",
      tag_action: (edit?.tag_action ?? "tag") as VlanForm["tag_action"],
      user_vlan: edit?.user_vlan ? String(edit.user_vlan) : "",
    },
  });

  // Buat VLAN OLT mengembalikan job_id (VlanCreated) — sebelumnya dibuang
  // karena respons diketik sebagai Vlan, jadi drawer menutup dan tabel
  // di-refresh padahal device belum tentu membuat VLAN. Sekarang drawer
  // tetap terbuka dengan JobTrace sampai job selesai; hanya job sukses yang
  // menutup drawer. Edit (PATCH, tanpa job) dan VLAN global (job_id null)
  // tetap menutup langsung seperti dulu.
  const [jobId, setJobId] = useState<number | null>(null);
  /* Satu pembangun PATCH efektif untuk dirty dan kirim
     (putaran 283): gemport/user_vlan dibandingkan numerik
     (001 sama dengan 1), nama/deskripsi ter-trim. */
  const buildPatch = (f: VlanForm) => {
    if (!edit) return {};
    const storedGem = edit.gemport ? edit.gemport : null;
    const gem = f.gemport === "" ? null : Number(f.gemport);
    const storedUser = edit.user_vlan ? edit.user_vlan : null;
    const user = f.user_vlan === "" ? null : Number(f.user_vlan);
    const pairTouched = f.tag_action !== (edit.tag_action ?? "tag") || user !== storedUser;
    return {
      ...(f.name.trim() !== (edit.name ?? "").trim() ? { name: f.name.trim() } : {}),
      ...(f.type !== edit.type ? { type: f.type } : {}),
      ...((f.description.trim() || null) !== ((edit.description ?? "").trim() || null)
        ? { description: f.description.trim() || null } : {}),
      ...(gem !== storedGem ? { gemport: gem } : {}),
      ...(pairTouched
        ? { tag_action: f.tag_action, user_vlan: f.tag_action === "translate" ? user : null }
        : {}),
    };
  };
  const save = useMutation({
    mutationFn: (f: VlanForm) => {
      const common = {
        /* Deskripsi terkirim ter-trim: spasi-saja lama tersimpan
           apa adanya lalu menjadi perintah CLI description
           kosong di job push (putaran 273, pola teks opsional
           putaran 272). */
        name: f.name, type: f.type, description: f.description.trim() || null,
        gemport: f.gemport ? Number(f.gemport) : null, tag_action: f.tag_action,
        // Target hanya dikirim untuk translate; aksi lain mengirim
        // null supaya PATCH membersihkan target lama (putaran 187).
        user_vlan: f.tag_action === "translate" && f.user_vlan ? Number(f.user_vlan) : null,
      };
      /* PATCH hanya field yang berubah (VlanUpdate PatchModel):
         body penuh lama menilai ulang nilai tersimpan warisan
         menjadi 422 pengunci dan menimpa suntingan bersamaan
         dengan nilai basi drawer. Perbandingan melawan nilai
         awal formulir supaya nilai warisan yang tidak disentuh
         (gemport 0 tampil kosong, deskripsi ber-spasi tepi)
         tidak terkirim hanya karena bentuk ternormalisasinya
         berbeda. Pasangan tag_action/user_vlan dikirim
         bersama hanya bila salah satunya berubah, sejajar
         gerbang pasangan keadaan akhir backend (putaran 279). */
      const patch = edit ? buildPatch(f) : common;
      // vlan_id tidak bisa diubah: itu identitas objek di device (backend menolaknya).
      return edit
        ? api<Vlan>(`/api/vlans/${edit.id}`, { method: "PATCH", json: patch })
        : api<Vlan & { job_id: number | null }>("/api/vlans", {
            method: "POST",
            json: { ...common, olt_id: oltId, vlan_id: Number(f.vlan_id) },
          });
    },
    onError: (e) => {
      /* 409 ber-active_job_id pada create_vlan: tonton job
         pembuatan yang berjalan (putaran 287). */
      if (e instanceof ApiError && e.activeJobId !== undefined) {
        setJobId(e.activeJobId);
        save.reset();
      }
    },
    onSuccess: (r) => {
      // Cabang edit mengembalikan Vlan tanpa job_id; TS tidak bisa menyempitkan
      // union lewat `in` di sini, jadi baca lewat cast eksplisit.
      const jid = (r as Vlan & { job_id?: number | null }).job_id;
      if (!edit && jid !== undefined && jid !== null) {
        setJobId(jid);
      } else {
        qc.invalidateQueries({ queryKey: ["olts", oltId, "vlans"] });
        onClose();
      }
    },
  });
  const job = useJob(jobId);
  useEffect(() => {
    if (jobId !== null && job.data && jobIsDone(job.data.status)) {
      qc.invalidateQueries({ queryKey: ["olts", oltId, "vlans"] });
      if (jobStatusIs(job.data.status, "success")) onClose();
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  /* Galat simpan lama dibersihkan saat isian berubah (pola
     drawer profil TR-069 putaran 125). */
  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    const sub = watch(() => { if (saveRef.current.isError) saveRef.current.reset(); });
    return () => sub.unsubscribe();
  }, [watch]);
  // Job selesai tapi gagal: jejak CLI tetap tampil, tetapi Simpan hidup
  // lagi supaya operator bisa mencoba ulang tanpa menutup drawer.
  // Status job gagal dibaca tidak boleh mengunci drawer sibuk
  // selamanya: JobTrace menampilkan galatnya dan busy lepas supaya
  // drawer bisa ditutup atau Simpan dicoba lagi (pola Detail ONU).
  const jobRunning = isJobActive(jobId, job);
  const tagAction = watch("tag_action");
  const watched = watch();
  const dirty = edit ? Object.keys(buildPatch(watched)).length > 0 : formState.isDirty;
  /* Konflik suntingan bersamaan (putaran 285): field dalam
     PATCH efektif yang juga berubah di server sejak drawer
     dibuka dinyatakan, bukan ditimpa diam-diam. */
  const liveVlan = edit ? existing.find((v) => v.id === edit.id) : undefined;
  const vlanStr = (v: Vlan) => ({
    name: v.name ?? "", type: v.type, description: v.description ?? "",
    gemport: v.gemport ? String(v.gemport) : "", tag_action: v.tag_action ?? "tag",
    user_vlan: v.user_vlan ? String(v.user_vlan) : "",
  });
  const patchKeys = edit ? Object.keys(buildPatch(watched)) : [];
  const conflict = edit !== null && snapshotConflict(vlanStr(edit),
    { name: watched.name, type: watched.type, description: watched.description, gemport: watched.gemport, tag_action: watched.tag_action, user_vlan: watched.user_vlan },
    liveVlan ? vlanStr(liveVlan) : null,
    (k) => patchKeys.includes(k));
  /* Duplikat nomor dan target hilang dinilai langsung
     (putaran 299, pola duplicateBlock drawer Settings
     putaran 298): penilaian lama hanya berjalan saat
     Simpan ditekan, jadi VLAN yang dibuat operator lain
     selagi drawer buat terbuka baru dinyatakan sesudah
     kirim. Duplikat positif dari baris termuat tetap
     bukti walau daftar terpotong; target hilang hanya
     divonis dari daftar utuh. Pemeriksaan saat kirim di
     bawah tetap menjadi penegak terakhir. */
  const dupBlock = !edit && watched.vlan_id.trim() !== "" && Number.isInteger(Number(watched.vlan_id))
    && existing.some((v) => v.olt_id === oltId && v.vlan_id === Number(watched.vlan_id))
    ? `VLAN ${watched.vlan_id} already exists on this OLT`
    : undefined;
  /* Daftar terpotong tidak bisa membuktikan nomor bebas
     duplikat (putaran 311, pola nameBlock pool putaran
     301): tombol Add sudah tertahan addReason saat daftar
     terpotong, tetapi daftar bisa menjadi terpotong
     selagi drawer buat terbuka karena penyegaran 15
     detik, dan nomor di luar baris termuat lama lolos
     tanpa peringatan lalu ditolak 409 sesudah kirim.
     Duplikat positif dari baris termuat tetap bukti
     (dupBlock di atas); yang ditahan hanya vonis
     bebasnya. */
  const incompleteBlock = !edit && existingIncomplete && !dupBlock
    && watched.vlan_id.trim() !== "" && Number.isInteger(Number(watched.vlan_id))
    ? "The VLAN list is incomplete, so this number cannot be checked for duplicates yet. Try again when the full list loads."
    : undefined;
  const pairTouchedLive = !edit || watched.tag_action !== (edit.tag_action ?? "tag")
    || watched.user_vlan !== (edit.user_vlan ? String(edit.user_vlan) : "");
  const targetBlock = pairTouchedLive && watched.tag_action === "translate" && watched.user_vlan !== ""
    && !existingIncomplete
    && !existing.some((v) => v.id !== edit?.id && (v.olt_id === oltId || v.olt_id === null) && v.vlan_id === Number(watched.user_vlan))
    ? `User VLAN ${watched.user_vlan} not found; create the target VLAN first`
    : undefined;
  const drawerBlock = dupBlock ?? incompleteBlock ?? targetBlock;
  /* Sebab kaki hanya yang belum tampil (putaran 590, pola
     speed profile putaran 589): duplikat dan daftar
     terpotong tampil sebagai galat isian VLAN Number,
     target hilang sebagai galat isian User VLAN, dan baris
     hilang sebagai banner, jadi kaki tinggal keadaan belum
     berubah. Penahan Save tetap drawerBlock penuh. */
  const footerBlock = edit && !dirty ? "No changes to save yet." : undefined;

  return (
    <Drawer
      title={edit ? `Edit VLAN ${edit.vlan_id}` : "Add VLAN"}
      onClose={onClose}
      onSubmit={handleSubmit((f) => {
        if (editGone) return;
        /* Nomor duplikat di OLT ini ditabrak indeks unik
           backend menjadi 409 sesudah kirim, dan target
           user_vlan tanpa baris VLAN-nya ditolak
           _validate_user_vlan_target: tahan keduanya di
           isiannya dari daftar yang sudah termuat
           (putaran 269). */
        if (!edit && existing.some((v) => v.olt_id === oltId && v.vlan_id === Number(f.vlan_id))) {
          setError("vlan_id", { message: `VLAN ${f.vlan_id} already exists on this OLT` });
          setFocus("vlan_id");
          return;
        }
        /* Penegak terakhir vonis bebas duplikat di atas
           (putaran 311): kirim Enter selagi daftar
           terpotong tidak boleh mengakui nomor aman dari
           baris termuat saja. */
        if (!edit && existingIncomplete) {
          setError("vlan_id", { message: "The VLAN list is incomplete, so this number cannot be checked for duplicates yet. Try again when the full list loads." });
          setFocus("vlan_id");
          return;
        }
        /* Keberadaan target hanya dinilai bila pasangan
           disentuh: backend _validate_user_vlan_target hanya
           berjalan saat user_vlan terkirim, jadi target
           warisan yang barisnya sudah hilang tidak mengunci
           suntingan field lain (putaran 279). */
        const pairTouched = !edit || f.tag_action !== (edit.tag_action ?? "tag")
          || f.user_vlan !== (edit.user_vlan ? String(edit.user_vlan) : "");
        if (pairTouched && f.tag_action === "translate" && f.user_vlan !== "" && !existingIncomplete
            && !existing.some((v) => v.id !== edit?.id && (v.olt_id === oltId || v.olt_id === null) && v.vlan_id === Number(f.user_vlan))) {
          setError("user_vlan", { message: `User VLAN ${f.user_vlan} not found; create the target VLAN first` });
          setFocus("user_vlan");
          return;
        }
        save.mutate(f);
      })}
      busy={save.isPending || jobRunning}
      dirty={dirty && !jobRunning}
      disabled={editGone || drawerBlock !== undefined || (edit ? !dirty : false)}
      disabledReason={footerBlock}
      submitDescribedBy="vlan-drawer-consequence"
      error={save.error?.message}
    >
      {/* Isian mati selagi job berjalan: edit di tengah job lama
          terbuang saat job sukses menutup drawer, atau teranggap
          tersimpan tanpa pernah dikirim (putaran 125). */}
      {/* aria-busy setoken fieldset rangka ModalShell
          (putaran 330): isian mati selagi job berjalan
          menyatakan keadaan sibuknya, bukan terkunci diam. */}
      <fieldset disabled={save.isPending || jobRunning} aria-busy={save.isPending || jobRunning || undefined} className="min-w-0">
      {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This VLAN no longer appears in the list. It may have been deleted while you were editing, so it cannot be saved from here. Close this drawer and refresh the list.</NoticeBanner>}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This VLAN changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
      <Field label="VLAN Number (1 to 4094)" required error={formState.errors.vlan_id?.message ?? dupBlock ?? incompleteBlock}
             hint={edit ? "The VLAN number cannot be changed; create a new VLAN if the number differs." : undefined}>
        <input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" {...register("vlan_id")} disabled={!!edit} inputMode="numeric" placeholder="Example: 100" />
      </Field>
      <Field label="Name" required error={formState.errors.name?.message}>
        <input className={input} placeholder="Example: INTERNET" autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" {...register("name")} />
      </Field>
      {/* Pasangan isian dua kolom seperti drawer settings lain:
          drawer lebih pendek digulir, isian tetap lega. */}
      <div className={formGrid2}>
        {/* Nilai tersimpan di luar enum (baris adopsi/legacy)
            tampil sebagai opsi cadangan mati berlabel (saved)
            supaya select tidak mengaku opsi pertama
            (Internet/Tag) (pola putaran 258). Nilai itu kini
            boleh tetap tersimpan selama tidak diganti —
            PATCH field berubah tidak mengirimnya — jadi tidak
            ada lagi galat enum yang menahan simpan field lain
            (putaran 279). */}
        <Field label="Type" error={formState.errors.type?.message}>
          <select className={input} {...register("type")}>
            {!(VLAN_TYPES as readonly string[]).includes(watch("type")) && (
              <option value={watch("type")} disabled>{typeLabel(watch("type"))} (saved)</option>
            )}
            {VLAN_TYPES.map((t) => <option key={t} value={t}>{typeLabel(t)}</option>)}
          </select>
        </Field>
        <Field label="Tag action" error={formState.errors.tag_action?.message}>
          <select className={input} {...register("tag_action")}>
            {!(TAG_ACTIONS as readonly string[]).includes(watch("tag_action")) && (
              <option value={watch("tag_action")} disabled>{tagLabel(watch("tag_action"))} (saved)</option>
            )}
            {TAG_ACTIONS.map((t) => <option key={t} value={t}>{tagLabel(t)}</option>)}
          </select>
        </Field>
        <Field label="GEM port" error={formState.errors.gemport?.message}>
          <input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" {...register("gemport")} inputMode="numeric" placeholder="Example: 1" />
        </Field>
        <Field label="User VLAN" required={tagAction === "translate"} error={formState.errors.user_vlan?.message ?? targetBlock}
               hint={tagAction === "translate" ? undefined : "Only for the Translate action."}>
          <input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" {...register("user_vlan")} disabled={tagAction !== "translate"} inputMode="numeric" placeholder="Example: 200" />
        </Field>
      </div>
      <Field label="Description" error={formState.errors.description?.message}>
        <input className={input} autoComplete="off" {...register("description")} />
      </Field>
      {edit && (
        <p id="vlan-drawer-consequence" className={mutedTextXs}>
          Name, description, GEM port, tag action, and user VLAN are only stored in the database and reach the device on the next push. The type can be changed as long as its references still match the new type; affected ONU primaries are recalculated automatically.
        </p>
      )}
      {!edit && (
        <p id="vlan-drawer-consequence" className={mutedTextXs}>
          Saving queues a VLAN creation job on the OLT, and the new VLAN shows as inactive until the job succeeds on the device.
        </p>
      )}
      </fieldset>
      <JobTrace jobId={jobId} />
    </Drawer>
  );
}

/** Tagged/untagged per port uplink. Simpan = job push ke OLT, bukan panggilan langsung. */
function PortsDrawer({ oltId, vlan, liveVlan, ports, onClose }: {
  oltId: number; vlan: Vlan; liveVlan?: Vlan | null; ports: string[]; onClose: () => void;
}) {
  const qc = useQueryClient();
  /* Port tersimpan dikanonisasi ke kunci backend sebelum
     dirender: dua ejaan port yang sama (gei-1/5/1 dan
     gei_1/5/1) menjadi satu baris, dan mode bertentangan
     di antara ejaan itu menahan Simpan sampai operator
     memilih mode yang benar, bukan salah satu menang
     diam-diam (putaran 273, cermin _normalize_ports). */
  const savedMapOf = (v: Vlan) => {
    const map = new Map<string, { modes: string[]; invalidName: boolean }>();
    for (const [name, mode] of Object.entries(v.uplink_ports ?? {})) {
      const canonical = canonicalUplinkName(name);
      const key = canonical ?? name;
      const entry = map.get(key) ?? { modes: [], invalidName: canonical === null };
      entry.modes.push(mode);
      map.set(key, entry);
    }
    return map;
  };
  /* Peta tersimpan dinilai dari baris hidup (putaran 287):
     snapshot saat klik lama membuat banner pencabutan
     mengaku pencabutan yang sudah tidak berlaku sesudah
     job/pengelola lain mengubah port. Snapshot hanya
     basis awal form dan penilaian konflik. */
  const snapshotSavedByKey = savedMapOf(vlan);
  const savedByKey = savedMapOf(liveVlan ?? vlan);
  /* VLAN hilang dari daftar penuh selagi drawer terbuka
     (putaran 297): induk mengirim liveVlan null hanya
     bila daftar penuh membuktikan barisnya tidak ada,
     dan peta port VLAN terhapus tidak boleh terkirim. */
  const vlanGone = liveVlan === null;
  const conflictsOf = (map: Map<string, { modes: string[]; invalidName: boolean }>) => [...map.entries()]
    .filter(([, e]) => new Set(e.modes.filter((m) => m === "tagged" || m === "untagged")).size > 1)
    .map(([k]) => k);
  const conflictPorts = conflictsOf(savedByKey);
  const snapshotConflictPorts = conflictsOf(snapshotSavedByKey);
  /* Port konflik mulai belum terpilih (putaran 283):
     memilih mode awalnya kembali adalah resolusi yang
     harus bisa disimpan, bukan keadaan awal diam-diam. */
  const initialValue = Object.fromEntries([...snapshotSavedByKey.entries()].map(([k, e]) => [k, snapshotConflictPorts.includes(k) ? "" : e.modes[0] ?? ""]));
  const liveInitialValue = Object.fromEntries([...savedByKey.entries()].map(([k, e]) => [k, conflictPorts.includes(k) ? "" : e.modes[0] ?? ""]));
  const [value, setValue] = useState<Record<string, string>>(() => ({ ...initialValue }));
  const [initial, setInitial] = useState<Record<string, string>>(() => ({ ...initialValue }));
  const [resolvedConflicts, setResolvedConflicts] = useState<Set<string>>(new Set());
  const [jobId, setJobId] = useState<number | null>(null);
  const [adoptedJob, setAdoptedJob] = useState(false);
  const pickedOf = (v: Record<string, string>) =>
    Object.fromEntries(Object.entries(v).filter(([k, mode]) => mode !== "" && canonicalUplinkName(k) !== null));
  /* Resolusi konflik adalah perubahan terhadap keadaan
     tersimpan ber-mode ganda walau hasil akhirnya "Not
     configured": pickedOf mengecualikan port konflik dari
     kedua sisi, jadi memilih pencabutan lama tidak pernah
     mengaktifkan Save padahal banner removed menjanjikan
     pencabutan itu (putaran 285). */
  const dirty = JSON.stringify(pickedOf(value)) !== JSON.stringify(pickedOf(initial))
    || Object.entries(value).some(([k, mode]) => mode === "" && (initial[k] ?? "") !== "")
    || resolvedConflicts.size > 0;
  // Daftar sinkron (olt.uplink_ports) hanya terisi bila SNMP ifDescr
  // memberi nama gei/xgei; di WNG daftar itu kosong padahal tab Uplink
  // membaca 4 port live lewat probe CLI. Tanpa cadangan ini drawer
  // permanen kosong dan penugasan port tidak pernah bisa dilakukan.
  // Cadangan: baca live endpoint yang sama dengan tab Uplink (kunci
  // query sama, jadi cache-nya berbagi).
  const forceRef = useRef(false);
  const live = useQuery({
    queryKey: ["olts", oltId, "interfaces"],
    queryFn: () => {
      const force = forceRef.current;
      forceRef.current = false;
      return api<OltInterfacesResponse>(`/api/olts/${oltId}/interfaces${force ? "?force=true" : ""}`);
    },
    enabled: ports.length === 0,
    staleTime: 30_000,
    // Sama dengan tab Uplink: baca live memakai sesi CLI, refocus
    // jendela tidak boleh memicu baca ulang sendiri.
    refetchOnWindowFocus: false,
  });
  const knownPorts = (ports.length > 0 ? ports
    /* Smartgroup LACP bukan port yang bisa ditugasi VLAN lewat
       jalur ini (backend menolak namanya): hanya port fisik. */
    : (live.data?.items.filter((i) => !kindIs(i.kind, "smartgroup")).map((i) => i.name) ?? []))
    .map((p) => canonicalUplinkName(p))
    .filter((p): p is string => p !== null);
  const knownSet = new Set(knownPorts);
  // Port yang tersimpan di DB tapi tidak ada di daftar dikenal tetap dirender:
  // kalau tidak, penugasan lama tidak terlihat dan tidak bisa diubah.
  const allPorts = [...new Set([...knownPorts, ...savedByKey.keys(), ...snapshotSavedByKey.keys()])];
  const removed = [...savedByKey.keys()]
    .filter((p) => (value[p] ?? "") === "" && !(conflictPorts.includes(p) && !resolvedConflicts.has(p)));
  /* Mode tersimpan di luar tagged/untagged tampil sebagai
     opsi cadangan (saved) dan menahan Simpan: select lama
     mengaku Not configured dan nilai asing itu ikut terkirim
     pada perubahan port lain lalu ditolak backend tanpa
     petunjuk port mana (putaran 263). */
  const unknownModePorts = allPorts.filter((p) => {
    const v = value[p] ?? "";
    return v !== "" && v !== "tagged" && v !== "untagged";
  });
  /* Port tersimpan yang namanya tidak sah, atau yang tidak
     ada di daftar uplink sinkron OLT (daftar yang dinilai
     backend set_ports), hanya boleh dicabut: mode apa pun
     yang terkirim ditolak backend "Unknown ports" atau
     nama tidak sah (putaran 273). Daftar live cadangan
     tidak mengikat gerbang ini karena backend hanya
     menilai daftar sinkronnya. */
  const mustRemovePorts = allPorts.filter((p) =>
    canonicalUplinkName(p) === null || (ports.length > 0 && !knownSet.has(p)));
  const activeMustRemove = mustRemovePorts.filter((p) => (value[p] ?? "") !== "");
  const activeConflicts = conflictPorts.filter((p) => !resolvedConflicts.has(p));
  const save = useMutation({
    mutationFn: () => {
      return api<{ job_id: number }>(`/api/vlans/${vlan.id}/ports`, {
        method: "PUT", json: { ports: pickedOf(value) },
      });
    },
    // Drawer dibiarkan terbuka supaya jejak CLI job-nya terbaca di tempat.
    // Tabel baru di-refresh saat job SELESAI, bukan saat queue dibuat — kalau
    // tidak, tabel menampilkan konfigurasi yang belum tentu sampai ke device.
    onSuccess: (r) => setJobId(r.job_id),
    /* 409 ber-active_job_id: tonton job set_vlan_ports yang
       berjalan (putaran 287). Payload job adopsi bisa milik
       pengelola lain, jadi suksesnya dinilai ulang melawan
       baris hidup, bukan langsung mengaku payload ini. */
    onError: (e) => {
      if (e instanceof ApiError && e.activeJobId !== undefined) {
        setAdoptedJob(true);
        setJobId(e.activeJobId);
        save.reset();
      }
    },
  });
  const job = useJob(jobId);
  useEffect(() => {
    if (jobId !== null && job.data && jobIsDone(job.data.status)) {
      qc.invalidateQueries({ queryKey: ["olts", oltId, "vlans"] });
      // Job sukses: nilai kini jadi titik awal baru, jadi Simpan mati lagi
      // dan penutupan tidak kena penjaga buang perubahan.
      if (jobStatusIs(job.data.status, "success") && !adoptedJob) { setInitial({ ...value }); setResolvedConflicts(new Set()); }
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  /* Job adopsi berhasil persis peta port drawer ini:
     basiskan ulang sesudah baris hidup tiba. Hasil berbeda
     tetap kotor dan banner konflik menilai ulang. */
  const livePickedKey = JSON.stringify(pickedOf(liveInitialValue));
  const formPickedKey = JSON.stringify(pickedOf(value));
  useEffect(() => {
    if (adoptedJob && jobStatusIs(job.data?.status, "success") && livePickedKey === formPickedKey) {
      setInitial({ ...value });
      setResolvedConflicts(new Set());
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [adoptedJob, job.data?.status, livePickedKey, formPickedKey]);
  // Pola VlanDrawer: mutasi selesai begitu job_id diterima, jadi busy
  // harus mengikuti job-nya, bukan mutasinya. Selagi job berjalan drawer
  // tidak bisa ditutup dan Simpan tidak bisa mengirim job kedua; sesudah
  // job gagal busy lepas dan Simpan hidup lagi untuk coba ulang.
  // Status job gagal dibaca tidak boleh mengunci drawer sibuk
  // selamanya: JobTrace menampilkan galatnya dan busy lepas supaya
  // drawer bisa ditutup atau Simpan dicoba lagi (pola Detail ONU).
  const jobRunning = isJobActive(jobId, job);
  /* Konflik peta port melawan baris hidup (putaran 287):
     payload adalah peta penuh, jadi perubahan hidup apa
     pun yang tidak sama dengan nilai form akan tertimpa
     saat Save. Sesaat sesudah job sendiri sukses, baris
     hidup lama yang belum menyegar tidak dihitung. */
  const unionKeys = [...new Set([...Object.keys(initial), ...Object.keys(value), ...Object.keys(liveInitialValue)])];
  const liveStaleAfterSuccess = jobStatusIs(job.data?.status, "success")
    && JSON.stringify(liveInitialValue) === JSON.stringify(initialValue);
  const portsConflict = !liveStaleAfterSuccess && unionKeys.some((k) =>
    (liveInitialValue[k] ?? "") !== (initial[k] ?? "") && (value[k] ?? "") !== (liveInitialValue[k] ?? ""));

  return (
    <Drawer
      title={`VLAN ${vlan.vlan_id} uplink ports`}
      onClose={onClose}
      onSubmit={() => { if (!vlanGone) save.mutate(); }}
      busy={save.isPending || jobRunning}
      dirty={dirty && !jobRunning}
      disabled={vlanGone || !dirty || jobRunning || allPorts.length === 0 || unknownModePorts.length > 0 || activeMustRemove.length > 0 || activeConflicts.length > 0}
      /* Sebab kaki tinggal mode tersimpan tak dikenal yang belum
         punya galat isian; hilang, belum terbaca, konflik, dan
         port wajib hapus sudah banner, teks badan, atau galat
         isian portnya (putaran 592). */
      disabledReason={unknownModePorts.length > 0 ? "A saved port mode is not recognized. Select Tagged, Untagged, or Not configured for it first." : undefined}
      submitDescribedBy={allPorts.length > 0 ? "vlan-ports-consequence" : undefined}
      error={save.error?.message}
    >
      {vlanGone && <NoticeBanner tone="warn" role="status" className="mb-4">This VLAN no longer appears in the list. It may have been deleted while you were editing, so its uplink ports cannot be saved from here. Close this drawer and refresh the list.</NoticeBanner>}
      {portsConflict && <NoticeBanner tone="warn" role="status" className="mb-4">These uplink ports changed on the server while you were editing. Saving sends your port map and overwrites the same ports; review before saving.</NoticeBanner>}
      {allPorts.length === 0 ? (
        live.isError ? (
          /* Galat muat yang menggantikan seluruh isi drawer memakai
             keluarga banner yang sama dengan banner halaman:
             teks merah lepas lama terbaca catatan kaki padahal
             tidak ada isian yang bisa diubah (putaran 115).
             Tombolnya secondary karena kini di banner berwarna
             (aturan putaran 112); quiet putaran 113 berlaku untuk
             permukaan polos, yang kini bukan lagi permukaannya. */
          <NoticeBanner tone="down" flex>
            Failed to read uplink ports from the OLT.
            <Button size="sm" variant="secondary" className="ml-auto" aria-label="Try Again reading uplink ports" onClick={(e) => void retryRestoringFocus(() => { forceRef.current = true; return live.refetch(); }, e.currentTarget.closest('form, [role="dialog"]'))} busy={live.isFetching}>Try Again</Button>
          </NoticeBanner>
        ) : (
          <p className="text-muted" role={live.isPending ? "status" : undefined}>
            {live.isPending
              ? "Reading uplink ports from the OLT…"
              : "Uplink ports could not be read from the OLT. Check the live reading on the Uplink tab."}
          </p>
        )
      ) : (
        <>
        {/* Baca live gagal atau masih berjalan selagi port
            tersimpan tampil: daftar dikenal belum tentu lengkap,
            jadi port yang belum terbaca tidak boleh terbaca
            sebagai tidak ada (putaran 129). */}
        {ports.length === 0 && (
          <FilterStateNote id="vlan-ports-note" loading={live.isPending}
                           error={live.isError ? "Failed to read uplink ports from the OLT; the list below only shows saved ports." : null}
                           onRetry={() => { forceRef.current = true; return live.refetch(); }} retryBusy={live.isFetching} label="Uplink ports" />
        )}
        {/* Select port pendek berpasangan dua kolom seperti
            drawer lain (putaran 253): satu Field per port
            selebar drawer membuat daftar port panjang. */}
        <div className={formGrid2}>
        {allPorts.map((port) => {
          const mustRemove = mustRemovePorts.includes(port);
          const conflict = activeConflicts.includes(port);
          return (
          <Field key={port} label={knownSet.has(port) ? port : `${port} (saved)`}
                 error={conflict
                   ? "Saved twice with conflicting modes. Select the correct mode."
                   : mustRemove && (value[port] ?? "") !== ""
                     ? "Not a known uplink port on this OLT. Select Not configured to remove it."
                     : undefined}>
            {/* Nota daftar belum lengkap terhubung ke tiap select
                port (putaran 205): select port tersimpan
                sebelumnya tidak menyebut daftarnya mungkin
                belum lengkap saat difokuskan. */}
            <select
              className={input}
              value={value[port] ?? ""}
              disabled={save.isPending || jobRunning}
              aria-describedby={ports.length === 0 && (live.isPending || live.isError) ? "vlan-ports-note" : undefined}
              onChange={(e) => {
                if (save.isError) save.reset();
                setValue((v) => ({ ...v, [port]: e.target.value }));
                if (conflictPorts.includes(port)) setResolvedConflicts((s) => new Set(s).add(port));
              }}
            >
              <option value="">Not configured</option>
              {mustRemove ? (
                (value[port] ?? "") !== "" && (
                  <option value={value[port]} disabled>{value[port]} (saved)</option>
                )
              ) : (
                <>
                  {unknownModePorts.includes(port) && (
                    <option value={value[port]} disabled>{value[port]} (saved)</option>
                  )}
                  <option value="tagged">Tagged</option>
                  <option value="untagged">Untagged</option>
                </>
              )}
            </select>
          </Field>
          );
        })}
        </div>
        </>
      )}
      {removed.length > 0 && (
        /* Peringatan akibat seluruh simpanan (keanggotaan VLAN
           dicabut dari device) memakai banner warn keluarga
           halaman: text-xs merah lama seukuran galat isian
           terbaca catatan kaki padahal akibatnya menyentuh
           device (putaran 117). */
        <NoticeBanner tone="warn" role="status">
          Ports {removed.join(", ")} changed to "Not configured" will have
          their membership in this VLAN removed from the device when the job runs.
        </NoticeBanner>
      )}
      {allPorts.length > 0 && (
        <p id="vlan-ports-consequence" className={mutedTextXs}>
          Saving queues a job to the OLT. Untagged automatically switches the port to hybrid mode.
        </p>
      )}
      <JobTrace jobId={jobId} />
    </Drawer>
  );
}

/** Tab VLANs Detail OLT: tabel VLAN + drawer tambah/edit + drawer port uplink. */
const PAGE_SIZE = 20;

export function OltVlansTab({ oltId, uplinkPorts, inactive = false }: { oltId: number; uplinkPorts: string[]; inactive?: boolean }) {
  const qc = useQueryClient();
  const { isSuperadmin, isManager } = useAuth();
  /* Pencarian/halaman tab di alamat {vq, vpage}
     (putaran 283, pola TR-069): refresh dan kembali dari
     Detail ONU tidak membuang konteks. Isian menyaring
     seketika; alamat menyusul debounce 300 ms. */
  const [params, setParams] = useSearchParams();
  const vqParam = [...(params.get("vq") ?? "")].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 200).join("");
  const rawVpage = Number(params.get("vpage"));
  const page = Number.isFinite(rawVpage) && rawVpage >= 1 ? Math.min(10000, Math.floor(rawVpage)) : 1;
  /* Sub-halaman kartu mobile ikut alamat {vcpage}
     (putaran 285, pola Daftar ONU). */
  const rawVcpage = Number(params.get("vcpage"));
  const cardPage = Number.isFinite(rawVcpage) && rawVcpage >= 1 ? Math.min(10000, Math.floor(rawVcpage)) : 1;
  const writeParams = (q: string, pg: number, cp = 1) => {
    /* Konteks tab lain bertahan (putaran 289, pola PON). */
    const p = new URLSearchParams(params);
    p.set("tab", "VLAN");
    if (q !== "") p.set("vq", q); else p.delete("vq");
    if (pg > 1) p.set("vpage", String(pg)); else p.delete("vpage");
    if (cp > 1) p.set("vcpage", String(cp)); else p.delete("vcpage");
    setParams(p, { replace: true });
  };
  const setPage = (v: number) => writeParams(vqParam, v);
  const [search, setSearch] = useState(vqParam);
  useEffect(() => { setSearch(vqParam); }, [vqParam]);
  useEffect(() => {
    if (search === vqParam) return;
    const t = setTimeout(() => writeParams(search, 1), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search]);
  const searchRef = useRef<HTMLInputElement>(null);
  const [edit, setEdit] = useState<Vlan | null>(null);
  const [adding, setAdding] = useState(false);
  const [ports, setPorts] = useState<Vlan | null>(null);
  const [portBlockedFor, setPortBlockedFor] = useState<Vlan | null>(null);
  const [blockedAction, setBlockedAction] = useState<{ title: string; body: string; action: string; rowId?: number } | null>(null);
  const [remove, setRemove] = useState<Vlan | null>(null);
  const [delJob, setDelJob] = useState<number | null>(null);

  const q = useQuery({
    queryKey: ["olts", oltId, "vlans"],
    // Tab manager menampilkan baris nonaktif dengan push_state supaya
    // VLAN gagal push terlihat dan bisa dipush ulang. Dropdown
    // otorisasi memanggil daftar tanpa flag ini (aktif saja).
    /* include_inactive hanya untuk manager (putaran 296):
       backend menolak flag itu 422 untuk peran user. */
    queryFn: () => apiList<Vlan>(`/api/vlans${qs({ olt_id: oltId, include_inactive: isManager ? "true" : undefined })}`),
    /* Banner konflik drawer diberi makan data segar selagi
       drawer terbuka (putaran 289); dialog hapus menilai
       baris hidup yang sama (putaran 291). */
    refetchInterval: adding || edit !== null || ports !== null || remove !== null ? 15_000 : false,
  });

  const del = useMutation({
    mutationFn: (v: Vlan) => api<{ job_id: number | null }>(`/api/vlans/${v.id}`, { method: "DELETE" }),
    /* 409 ber-active_job_id: tonton job delete_vlan yang
       berjalan (putaran 287); adopsi aman karena jobnya
       menghapus VLAN yang sama. */
    onError: (e) => {
      if (e instanceof ApiError && e.activeJobId !== undefined) {
        setDelJob(e.activeJobId);
        del.reset();
      }
    },
    onSuccess: (r) => {
      // VLAN global dihapus langsung tanpa job: tutup dialog dan refresh.
      // VLAN OLT: dialog dibiarkan terbuka sampai job selesai (lihat effect di
      // bawah); tabel TIDAK di-refresh saat queue dibuat, supaya baris tidak
      // hilang seolah device sudah menghapus VLAN.
      if (r.job_id === null) {
        setRemove(null);
        qc.invalidateQueries({ queryKey: ["olts", oltId, "vlans"] });
        requestAnimationFrame(() => document.getElementById("olt-vlan-add")?.focus());
      } else {
        setDelJob(r.job_id);
      }
    },
  });
  const delJobData = useJob(delJob);
  const delJobRunning = isJobActive(delJob, delJobData);
  useEffect(() => {
    if (delJob !== null && delJobData.data && jobIsDone(delJobData.data.status)) {
      qc.invalidateQueries({ queryKey: ["olts", oltId, "vlans"] });
      if (jobStatusIs(delJobData.data.status, "success")) {
        setRemove(null);
        requestAnimationFrame(() => document.getElementById("olt-vlan-add")?.focus());
      }
    }
  }, [delJobData.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps

  const [pushTarget, setPushTarget] = useState<Vlan | null>(null);
  const [pushJobId, setPushJobId] = useState<number | null>(null);
  const [pushJobVlanId, setPushJobVlanId] = useState<number | null>(null);
  const pushAgain = useMutation({
    mutationFn: (v: Vlan) => api<{ job_id: number }>(`/api/vlans/${v.id}/push`, { method: "POST" }),
    /* Jejak job kirim sebelumnya dibuang saat kirim baru
       dimulai: modal tidak boleh menampilkan JobTrace job
       lama selagi mutasi barunya masih mengantre. */
    onMutate: (v) => { setPushTarget(v); setPushJobId(null); },
    onSuccess: (r, v) => {
      setPushTarget(v);
      setPushJobId(r.job_id);
      setPushJobVlanId(v.id);
    },
  });
  const pushJob = useJob(pushJobId);
  const pushJobRunning = isJobActive(pushJobId, pushJob);
  useEffect(() => {
    if (pushJobId !== null && pushJob.data && jobIsDone(pushJob.data.status)) {
      qc.invalidateQueries({ queryKey: ["olts", oltId, "vlans"] });
      if (jobStatusIs(pushJob.data.status, "success")) {
        setPushTarget(null);
        setPushJobId(null);
        setPushJobVlanId(null);
      }
    }
  }, [pushJob.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  const pushBusyFor = (v: Vlan) =>
    (pushAgain.isPending && pushAgain.variables?.id === v.id)
    || (pushJobVlanId === v.id && pushJobRunning);

  const uplinkEntries = (v: Vlan) => Object.entries(v.uplink_ports ?? {});
  /* Tampilan segmen meta: angka mono kata sans (putaran 163).
     Title duplikat segmen yang sudah tampil utuh dibuang
     (putaran 217). */
  const portCountNode = (v: Vlan) => {
    /* Hitungan dari kunci kanonis (putaran 287): dua ejaan
       port yang sama adalah satu port, bukan dua. */
    const n = new Set(uplinkEntries(v).map(([name]) => canonicalUplinkName(name) ?? name)).size;
    return <><span className="font-mono-num">{n}</span> {pluralUnit("uplink port", n)}</>;
  };
  // Pola error "penyebab + tindakan" (DESIGN §8, Tahap 5): TableCard bersama hanya
  // merender `query.error.message`, jadi pesannya dipetakan di sini supaya penyebab
  // dari backend tetap terbaca beserta tindakannya; tombol Coba lagi dipertahankan.
  const vlanQuery = {
    ...q,
    error: q.error
      ? new Error(`Failed to load VLANs: ${q.error.message}. Check the connection to the OLT and try again.`)
      : null,
  };
  // Pencarian lokal: daftar VLAN satu OLT bisa puluhan baris; saring
  // nama/nomor/tipe di klien tanpa panggilan tambahan.
  const needle = search.trim().toLowerCase();
  const filtered = needle === "" || !q.data ? q.data?.items : q.data.items.filter((v) =>
    v.name.toLowerCase().includes(needle)
    || String(v.vlan_id).includes(needle)
    || typeLabel(v.type).toLowerCase().includes(needle)
    || (pushFailed(v) && "push failed".includes(needle))
    || (pushPending(v) && "push running".includes(needle)));
  // Terpaginasi 20 per halaman seperti daftar master lain (Splitter,
  // Profil speed): daftar VLAN satu OLT bisa puluhan baris.
  const rows = filtered ?? [];
  /* Satu handler Hapus pencarian untuk toolbar dan keadaan kosong
     (putaran 123): fokus kembali ke isian karena tombolnya melepas
     dirinya sendiri. */
  const clearSearch = () => { setSearch(""); writeParams("", 1); searchRef.current?.focus(); };
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  /* State halaman ikut dijepit (pola TableCard putaran
     282): render saja yang dijepit lama membuat halaman
     lama hidup lagi saat baris menyusut lalu membesar
     (putaran 283). */
  useEffect(() => { if (page > pages) setPage(pages); }, [page, pages]);
  const pageRows = rows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  /* Penjaga halaman untuk segmen port uplink kartu mobile
     (putaran 619): kosongnya dinyatakan hanya bila ada VLAN
     lain di halaman ini yang berport uplink. */
  const hasUplinkPorts = pageRows.some((v) => uplinkEntries(v).length > 0);
  const tableQuery = { ...vlanQuery, data: q.data ? pageRows : filtered };
  /* Gerbang aksi perangkat tab ini (putaran 273): buat,
     kirim ulang, port, dan hapus VLAN OLT ditolak 409
     backend untuk OLT nonaktif, sedangkan Edit DB tetap
     boleh. Tambah juga terhalang selama daftar penjaga
     duplikat belum tiba atau gagal tanpa data. */
  const addReason = inactive
    ? "This OLT is inactive, so a VLAN cannot be created on the device. Enable it in OLT Management first."
    : q.isPending ? "The VLAN list is still loading. Wait until it arrives, then add."
      : q.isError && !q.data ? "The VLAN list failed to load, so duplicate VLAN numbers cannot be checked yet. Try again first."
        : q.data?.truncated ? `The VLAN list is incomplete (first ${nf.format(q.data.items.length)} of ${nf.format(q.data.total ?? 0)} loaded), so duplicate VLAN numbers cannot be checked yet.`
          : null;
  const resendReason = inactive
    ? "This OLT is inactive, so this VLAN cannot be resent to the device. Enable it in OLT Management first."
    : null;
  /* Label identitas VLAN berkualifikasi nomor (putaran
     325): nama VLAN tidak unik (backend hanya menolak
     nomor yang sama dalam cakupan global + OLT ini), jadi
     dua VLAN bernama sama bernomor beda tidak terbedakan
     di aria aksi barisnya. Nomor adalah identitas primer
     VLAN (judul dialog hapus dan drawer sudah memakainya);
     kualifikasi tampil bila nama berulang di baris
     termuat atau daftarnya terpotong, pola
     oltOptionLabel. */
  const vlanLabelOf = (v: Vlan) =>
    q.data?.truncated || (q.data?.items ?? []).some((o) => o.id !== v.id && o.name === v.name)
      ? `${v.name} (VLAN ${v.vlan_id})`
      : v.name;
  const deleteReason = (v: Vlan) => globalVlanWriteReason(isSuperadmin, v)
    ?? (v.olt_id !== null && inactive
      ? "This OLT is inactive, so this VLAN cannot be deleted from the device. Enable it in OLT Management first."
      : null);
  /* Dialog hapus menilai baris hidup (putaran 291, pola
     Settings putaran 290): gerbang global/nonaktif dan
     nomor VLAN dari baris kini, bukan snapshot klik.
     Baris hilang hanya dinyatakan sebelum job hapus
     berjalan; sesudah job sukses dialog ditutup efek
     di atas. */
  const liveRemove = remove ? liveRowById(q.data?.items, remove.id) : undefined;
  const removeGone = !!remove && !!q.data && !q.data.truncated && liveRemove === undefined && delJob === null;
  const removeShown = liveRemove ?? remove;
  const openEdit = (v: Vlan) => {
    const reason = globalVlanWriteReason(isSuperadmin, v);
    if (reason) { setBlockedAction({ title: `VLAN ${v.vlan_id}`, body: reason, action: "Edit VLAN", rowId: v.id }); return; }
    setEdit(v);
  };

  return (
    <>
      <TabHead title="VLAN" action={
        <Button id="olt-vlan-add" variant="fiber" blocked={addReason !== null} aria-haspopup="dialog" aria-expanded={adding || blockedAction?.action === "Add VLAN"}
                aria-label={addReason ? `Add VLAN: ${addReason}` : undefined}
                onClick={() => (addReason ? setBlockedAction({ title: "Add VLAN", body: addReason, action: "Add VLAN" }) : setAdding(true))}>Add VLAN</Button>
      } />
      {/* Bilah alat berjarak 20px ke tabel (mb-5) setoken bilah
          alat Configured dan Daftar ONU (putaran 111). Hitungan
          hasil hanya di PageFooter di bawah tabel seperti halaman
          Settings lain: hitungan bilah alat lama mengulang angka
          yang sama dan dua wilayah aria-live mengumumkan hitungan
          yang sama dua kali (putaran 113). */}
      {/* gap-x-3 gap-y-4 setoken bilah alat membungkus lain
          (Configured, Graph Data, Users, putaran 226-230):
          gap-3 rata lama membuat tombol Hapus pencarian yang
          turun baris di mobile berjarak 12px dari isian cari,
          di bawah ritme bungkus kontrol 16px (putaran 231). */}
      <div className={toolbarRowCenter}>
        {/* SearchField bersama (putaran 101): pola blok yang sama
            dengan tab Daftar ONU, selebar baris di mobile dan
            maks 384px di desktop. */}
        <SearchField value={search} onChange={(v) => setSearch(v)} maxLength={200}
                     placeholder="Search VLAN name, number, or type…" ariaLabel="Search VLAN name, number, or type…: Search VLANs by name, number, type, or push status"
                     inputRef={searchRef}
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
            tiba menggeser isi tab turun 60px (terukur live
            vq=vlan 390px: isian y919 tanpa Clear selagi
            skeleton, Clear x20 y979 sesudah tiba); galat
            awal tersaring juga memegang Clear toolbar.
            Hasil kosong yang sudah tiba tetap hanya Clear
            empty state. Pencarian lokal, jadi tidak ada
            placeholder antar kata kunci. */}
        {needle !== "" && (rows.length > 0 || q.isPending
          || (q.isError && !q.data)) && (
          <Button variant="quiet" onClick={clearSearch}>Clear search</Button>
        )}
      </div>
      {/* Kartu mobile terpaginasi 12 di dalam halaman 20, pola Daftar
          ONU putaran 71: OLT ber-VLAN banyak membuat halaman mobile
          sangat panjang. Tabel desktop tetap 20 per halaman. */}
      <MasterListNote list={q.data} noun="VLANs" />

      <TableCard
        caption="VLAN list"
        resetKey={`${safePage}-${needle}`}
        cardPageSize={12}
        cardPage={cardPage}
        onCardPageChange={(cp) => writeParams(vqParam, page, cp)}
        query={tableQuery}
        /* Tiga tombol aksi sm 40px yang selalu tampil membuat
           pitch baris 67px (40 + bantalan td 26 + garis 1px):
           bar tall lama 4px lebih pendek per baris (putaran
           151, garis sel putaran 156). Nama + nomor VLAN
           berpasangan di bawahnya. */
        skeletonRowClass="h-[63px]"
        /* Kartu mobile: bantalan 42 + judul 21 + meta 26
           (mt-2 + baris 18 leading-relaxed, putaran 137, 170)
           + meta keanggotaan port 22 (mt-1 + baris 18) +
           tiga tombol dua baris 112 (blok aksi mt-4 putaran
           170) = 223px (putaran 119, 151). */
        cardSkeletonHeight={223}
        /* "Nama" dilebur ke kolom VLAN (Tahap 3): nama di atas, nomor VLAN
           mono-num di bawah dalam sel yang sama. */
        columns={[
          { label: "VLAN", className: "w-[18%]" }, { label: "Type", className: "w-[13%]" },
          { label: "Tag", className: "w-[11%]" }, { label: "Uplink ports", className: "w-[23%]" },
          { label: "Scope", className: "w-[12%]" },
          /* Aksi 23%: Ports + Edit + Delete terukur ±179px
             melawan ruang dalam 180px di lg pada 22% lama,
             lolos hanya 0,6px (putaran 253); Push ulang
             (hanya saat push gagal) membungkus ke baris
             kedua di bawahnya. */
          { label: "Actions", className: "w-[23%] text-right" },
        ]}
        card={(v) => (
          <MobileCard key={v.id}>
            {/* items-start: nama VLAN membungkus dua baris, label
                nomor di kanan sejajar baris pertama judul, bukan
                melayang di tengah judul (putaran 113, sapuan
                putaran 112). */}
            {/* Kepala kartu MobileCardHead bersama (putaran 235):
                label nomor di kanan sejajar baris pertama judul
                yang membungkus (putaran 113). */}
            <MobileCardHead title={v.name}>
              {v.name.replace(/\s+/g, "").toUpperCase() !== `VLAN${v.vlan_id}` && (
                <span className={`shrink-0 ${mutedTextXs}`}>VLAN <span className="font-mono-num">{v.vlan_id}</span></span>
              )}
            </MobileCardHead>
            {/* Meta membungkus penuh: di sentuhan tidak ada tooltip
                untuk memulihkan teks yang terpotong elipsis. Segmen
                MetaSegments supaya pemisah tidak menggantung di
                ujung baris (pola kartu mobile putaran 84). */}
            {/* Distance judul ke meta 8px setoken ritme kartu mobile
                lain (Daftar ONU, Uplink, VPN; putaran 92): mt-1
                lama membuat meta menempel judul (putaran 137). */}
            <p className={cardMetaFirst}>
              <MetaSegments segments={[
                typeLabel(v.type), tagLabel(v.tag_action), v.olt_id === null ? "Global" : "OLT",
                /* Cermin kolom Uplink ports desktop: kolomnya
                   selalu ada dan baris tanpa port strip no
                   uplink ports, tetapi segmen hitungan kartu
                   lama hanya tampil bila berport sehingga VLAN
                   tanpa port uplink terbaca belum diketahui,
                   bukan memang belum ada jalannya, di daftar
                   campuran. Kosongnya dinyatakan hanya bila ada
                   VLAN lain di halaman ini yang berport
                   (hasUplinkPorts) supaya halaman yang semuanya
                   tanpa port tidak ikut menyatakan ketiadaan
                   yang tidak membedakan apa pun (putaran 619). */
                ...(hasUplinkPorts ? [uplinkEntries(v).length > 0 ? <span key="pc" className="whitespace-nowrap">{portCountNode(v)}</span> : "no uplink ports"] : []),
              ]} />
            </p>
            {/* Keanggotaan port disebut namanya seperti tabel
                desktop: hitungan saja tidak terbaca jalannya di
                mobile saat tombol Port terhalang (putaran 163). */}
            {uplinkEntries(v).length > 0 && (
              <p className={cardMetaNext}>
                <MetaSegments segments={uplinkEntries(v).map(([p, m]) => (
                  <span key={p} className="whitespace-nowrap"><span className="font-mono-num">{p}</span>: {portModeLabel(m)}</span>
                ))} />
              </p>
            )}
            {/* gap-2.5 setoken pill ke teks di sebelahnya
                (judul ke pill Belum disimpan putaran 227):
                gap-2 lama menempelkan pesan galat push ke
                pill-nya. */}
            {(pushFailed(v) || pushPending(v)) && (
              <p className="mt-2 flex flex-wrap items-center gap-2.5">
                <PushStatePill vlan={v} />
                {v.last_push_error && <span className={errorTextXs}>{v.last_push_error}</span>}
              </p>
            )}
            <div className={cardActions}>
              {pushFailed(v) && (
                <Button size="sm" variant="fiber" className="w-full" blocked={resendReason !== null} disabled={pushBusyFor(v)} busy={pushBusyFor(v)}
                        aria-label={pushBusyFor(v) ? `Queueing push… (Resend VLAN ${vlanLabelOf(v)}${resendReason ? `: ${resendReason}` : ""})` : resendReason ? `Resend VLAN ${vlanLabelOf(v)}: ${resendReason}` : `Resend VLAN ${vlanLabelOf(v)}`} aria-haspopup="dialog" aria-expanded={pushTarget?.id === v.id || (blockedAction?.action === "Resend" && blockedAction.rowId === v.id)}
                        onClick={() => (resendReason ? setBlockedAction({ title: `VLAN ${v.vlan_id}`, body: resendReason, action: "Resend", rowId: v.id }) : pushAgain.mutate(v))}>
                  {pushBusyFor(v) ? "Queueing push…" : "Resend"}
                </Button>
              )}
              <Button size="sm" variant="secondary" className="w-full" blocked={portBlockReason(v, inactive) !== null}
                      aria-label={portBlockReason(v, inactive) ? `Ports: configure uplink ports for ${vlanLabelOf(v)}: ${portBlockReason(v, inactive)}` : `Ports: configure uplink ports for ${vlanLabelOf(v)}`} aria-haspopup="dialog" aria-expanded={ports?.id === v.id || portBlockedFor?.id === v.id}
                      onClick={() => (portBlockReason(v, inactive) ? setPortBlockedFor(v) : setPorts(v))}>Ports</Button>
              <Button size="sm" variant="secondary" className="w-full" blocked={globalVlanWriteReason(isSuperadmin, v) !== null}
                      aria-label={globalVlanWriteReason(isSuperadmin, v) ? `Edit ${vlanLabelOf(v)}: ${globalVlanWriteReason(isSuperadmin, v)}` : `Edit ${vlanLabelOf(v)}`} aria-haspopup="dialog" aria-expanded={edit?.id === v.id || (blockedAction?.action === "Edit VLAN" && blockedAction.rowId === v.id)}
                      onClick={() => openEdit(v)}>Edit</Button>
              {/* Tanpa Push ulang ada tiga aksi: Hapus melebar penuh. */}
              <Button size="sm" variant="danger" className={`w-full ${pushFailed(v) ? "" : "col-span-2"}`} blocked={deleteReason(v) !== null}
                      aria-label={deleteReason(v) ? `Delete ${vlanLabelOf(v)}: ${deleteReason(v)}` : `Delete ${vlanLabelOf(v)}`} aria-haspopup="dialog" aria-expanded={remove?.id === v.id}
                      onClick={() => setRemove(v)}>Delete</Button>
            </div>
          </MobileCard>
        )}
        empty={needle === "" ? "No VLANs for this OLT yet." : q.data?.truncated ? "No loaded VLANs match the search. The VLAN list is incomplete, so the VLAN may exist beyond the loaded rows." : "No VLANs match the search."}
        emptyIcon={needle === "" ? <Tag size={22} aria-hidden /> : <MagnifyingGlass size={22} aria-hidden />}
        emptyAction={needle === "" ? undefined : (
          /* Aksi tunggal keadaan kosong fiber ukuran md seperti
              halaman Settings lain (putaran 113). */
          <Button variant="fiber" onClick={clearSearch}>Clear search</Button>
        )}
        loadingText="Loading VLANs…"
        row={(v) => (
          <tr key={v.id}>
            {/* Nama + nomor VLAN berpasangan (dokumen §5.3, Tahap 3): nama
                semibold di atas, nomor VLAN mono-num muted di bawah. */}
            <td>
              <span className={`${blockBreak} text-sm font-semibold`}>{v.name}</span>
              {v.name.replace(/\s+/g, "").toUpperCase() !== `VLAN${v.vlan_id}` && (
                <span className={cellSub}>VLAN <span className="font-mono-num">{v.vlan_id}</span></span>
              )}
              {/* gap-2.5 sama dengan kartu mobile di atasnya:
                  pill ke pesan galat push satu token di kedua
                  permukaan. */}
              {(pushFailed(v) || pushPending(v)) && (
                <span className="mt-1 flex flex-wrap items-center gap-2.5">
                  <PushStatePill vlan={v} />
                  {v.last_push_error && <span className={errorTextXs}>{v.last_push_error}</span>}
                </span>
              )}
            </td>
            <td>{typeLabel(v.type)}</td>
            <td>{tagLabel(v.tag_action)}</td>
            {/* Nama port mono, kata mode sans: sel mono utuh lama
                memono-kan Bertag/Tanpa tag di antara kata sans sel
                sebelahnya (putaran 163). */}
            <td>
              {uplinkEntries(v).length === 0 ? dashSr("no uplink ports") : (
                <span className="flex flex-wrap gap-x-2.5 gap-y-1">
                  {uplinkEntries(v).map(([p, m]) => (
                    <span key={p} className="whitespace-nowrap">
                      <span className="font-mono-num">{p}</span>: {portModeLabel(m)}
                    </span>
                  ))}
                </span>
              )}
            </td>
            <td>{v.olt_id === null ? "Global" : "OLT"}</td>
            <td className="text-right">
              {/* Push ulang hanya tampil saat push gagal; baris itu sudah
                  bertambah tinggi oleh pill status push, jadi aksinya
                  boleh membungkus. Baris normal: tiga aksi sebaris.
                  Celah bungkus gap-y-2 setoken baris bungkus bertombol
                  lain: gap-1 lama menempelkan baris tombol kedua ke
                  baris pertama 4px saat membungkus (putaran 185). */}
              <div className={pushFailed(v) ? "flex flex-wrap items-center justify-end gap-x-1.5 gap-y-2" : rowActions}>
                {pushFailed(v) && (
                  <Button size="sm" variant="fiber" blocked={resendReason !== null} disabled={pushBusyFor(v)} busy={pushBusyFor(v)}
                          aria-label={pushBusyFor(v) ? `Queueing push… (Resend VLAN ${vlanLabelOf(v)}${resendReason ? `: ${resendReason}` : ""})` : resendReason ? `Resend VLAN ${vlanLabelOf(v)}: ${resendReason}` : `Resend VLAN ${vlanLabelOf(v)}`} aria-haspopup="dialog" aria-expanded={pushTarget?.id === v.id || (blockedAction?.action === "Resend" && blockedAction.rowId === v.id)}
                          onClick={() => (resendReason ? setBlockedAction({ title: `VLAN ${v.vlan_id}`, body: resendReason, action: "Resend", rowId: v.id }) : pushAgain.mutate(v))}>
                    {pushBusyFor(v) ? "Queueing push…" : "Resend"}
                  </Button>
                )}
                <Button size="sm" variant="quiet" blocked={portBlockReason(v, inactive) !== null}
                        aria-label={portBlockReason(v, inactive) ? `Ports: configure uplink ports for ${vlanLabelOf(v)}: ${portBlockReason(v, inactive)}` : `Ports: configure uplink ports for ${vlanLabelOf(v)}`} aria-haspopup="dialog" aria-expanded={ports?.id === v.id || portBlockedFor?.id === v.id}
                        onClick={() => (portBlockReason(v, inactive) ? setPortBlockedFor(v) : setPorts(v))}>Ports</Button>
                <Button size="sm" variant="quiet" blocked={globalVlanWriteReason(isSuperadmin, v) !== null}
                        aria-label={globalVlanWriteReason(isSuperadmin, v) ? `Edit ${vlanLabelOf(v)}: ${globalVlanWriteReason(isSuperadmin, v)}` : `Edit ${vlanLabelOf(v)}`} aria-haspopup="dialog" aria-expanded={edit?.id === v.id || (blockedAction?.action === "Edit VLAN" && blockedAction.rowId === v.id)}
                        onClick={() => openEdit(v)}>Edit</Button>
                <Button size="sm" variant="dangerQuiet" blocked={deleteReason(v) !== null}
                        aria-label={deleteReason(v) ? `Delete ${vlanLabelOf(v)}: ${deleteReason(v)}` : `Delete ${vlanLabelOf(v)}`} aria-haspopup="dialog" aria-expanded={remove?.id === v.id}
                        onClick={() => setRemove(v)}>Delete</Button>
              </div>
            </td>
          </tr>
        )}
      />
      {/* Footer hitungan tampil juga untuk satu halaman seperti
          halaman Settings lain: hitungan hasil saring terbaca
          tanpa membuka bilah alat, pager saja yang menunggu
          halaman kedua (putaran 113, pola OLT Management
          putaran 112). */}
      {/* Total footer adalah baris termuat sesudah saring klien:
          daftar terpotong menyebut cakupannya seperti footer
          device TR-069 dan tunnel VPN, bukan mengaku total
          server (putaran 305, pola totalNote putaran 289).
          Selagi pencarian aktif totalnya adalah hasil saring,
          bukan jumlah termuat, jadi notanya menyebut cakupan
          saring itu, bukan "loaded" polos (putaran 323). */}
      {q.data && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={rows.length} unit="VLAN"
                    totalNote={q.data.truncated ? `${needle !== "" ? "matching the search in the loaded list" : "loaded"} (list incomplete: first ${nf.format(q.data.items.length)} of ${nf.format(q.data.total ?? 0)}).` : undefined}>
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="VLAN pagination" />}
        </PageFooter>
      )}
      {(adding || edit) && (
        <VlanDrawer oltId={oltId} edit={edit} existing={q.data?.items ?? []} existingIncomplete={!!q.data?.truncated} editGone={!!edit && q.isSuccess && !q.data?.truncated && !(q.data?.items ?? []).some((v) => v.id === edit.id)} onClose={() => { setAdding(false); setEdit(null); }} />
      )}
      {ports && (
        <PortsDrawer oltId={oltId} vlan={ports} liveVlan={!q.data || q.data.truncated ? ports : (q.data.items.find((v) => v.id === ports.id) ?? null)} ports={uplinkPorts} onClose={() => setPorts(null)} />
      )}
      {portBlockedFor && (
        <Confirm title={`VLAN ${portBlockedFor.vlan_id} uplink ports`}
                 body={portBlockReason(portBlockedFor, inactive) ?? ""}
                 action="Configure ports" danger={false}
                                  onClose={() => setPortBlockedFor(null)}
                 onConfirm={() => setPortBlockedFor(null)} />
      )}
      {blockedAction && (
        <Confirm title={blockedAction.title} body={blockedAction.body} action={blockedAction.action} danger={false}
                                  onClose={() => setBlockedAction(null)}
                 onConfirm={() => setBlockedAction(null)} />
      )}
      {pushTarget && (
        <ModalShell
          title={`VLAN ${pushTarget.vlan_id} resend job`}
          /* Menutup modal membuang galat kirim sebelumnya,
             tetapi penontonan job tetap berjalan supaya tombol
             Kirim ulang barisnya tetap sibuk sampai job
             selesai; jejak job dibuang di onMutate kirim
             berikutnya. */
          onClose={() => { setPushTarget(null); pushAgain.reset(); }}
          closeLabel="Close"
          error={pushAgain.error?.message ?? null}
        >
          <p className={mutedText}>
            {pushAgain.isPending
              ? "Queueing the resend job to the OLT…"
              : "The resend runs as a job to the OLT. The VLAN row keeps showing as failed until the job succeeds on the device."}
          </p>
          <JobTrace jobId={pushJobId} />
        </ModalShell>
      )}
      {remove && removeShown && (
        <Confirm
          title={`Delete VLAN ${removeShown.vlan_id}?`}
          /* Backend menolak penghapusan selama VLAN masih
             dipakai (_ensure_unused), bukan memutus layanan
             ONU yang memakainya (putaran 273). */
          body={removeGone ? "This VLAN no longer appears in the list, so it cannot be deleted from here. Close this dialog and refresh the list." : deleteReason(removeShown) ?? (removeShown.olt_id === null
            ? "The global VLAN will be deleted directly (without a job) and affects all OLTs. Deletion is refused while it is still in use."
            : "The VLAN will be deleted from the OLT through a job. Deletion is refused while it is still in use.")}
          action="Delete"
          disabled={removeGone || deleteReason(removeShown) !== null}
                    busy={del.isPending || delJobRunning}
          error={del.error?.message}
          onConfirm={() => del.mutate(removeShown)}
          onClose={() => { setRemove(null); setDelJob(null); del.reset(); }}
        >
          <JobTrace jobId={delJob} />
        </Confirm>
      )}
    </>
  );
}
