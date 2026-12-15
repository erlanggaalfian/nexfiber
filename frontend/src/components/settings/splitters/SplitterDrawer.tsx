/** Drawer tambah/edit Splitter (dipindah utuh dari pages/settings/Splitters.tsx,
 *  Tahap 2C — tanpa perubahan perilaku/tampilan). */
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useForm } from "react-hook-form";
import * as z from "zod";
import { masterName, snapshotConflict, withinCodePoints } from "../../../lib/formSchemas";
import { Field, FilterStateNote, retryRestoringFocus, formGrid2, formGrid2Always, input, metaLabel, monoInput, orDashSr, textareaInput, wrapCenterRow, monoRight, mutedText, strongBreak, errorText } from "../../crud";
import { NoticeBanner, nf, splitterLabelOf, splitterNameOf, splitterTypeIs, zoneLabelOf } from "../../data";
import { ModalShell } from "../../onu/modals/ModalShell";
import {
  api, apiList, listTruncation, qs, type OnuPreset, type OnuRow, type Page, type Splitter, type SplitterDetail, type Zone,
} from "../../../lib/api";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { coord, decNum, decRange, num, refineCoordPair } from "./forms";
import type { OptionsState } from "./types";
import { Button } from "../../ui/button";

const RATIOS = ["1:2", "1:4", "1:8", "1:16", "1:32", "1:64"] as const;
const TYPES = [["odc", "ODC"], ["odp", "ODP"]] as const;

/* Kunci identitas nama splitter backend: huruf kecil dan
   -, _, spasi sama-sama pemisah kata. Nama hanya pemisah
   ("___", "-") berkunci kosong dan ditolak backend, dan nama
   berkunci sama di zone yang sama adalah duplikat
   (putaran 270). */
const splitterNameKey = (v: string) =>
  v.toLowerCase().replace(/[-_\s]+/g, " ").trim();
/* Teks opsional splitter (code, location, notes) dinilai
   _clean_optional_text backend: kontrol ditolak, termasuk
   baris baru Enter pada textarea Note (putaran 270). Nilai
   tersimpan persis lewat apa adanya: location/notes lama
   diteruskan mentah ke basis data sebelum gerbang service
   putaran 139, jadi catatan warisan berbaris baru tidak boleh
   mengunci suntingan field lain; nilai itu tidak dikirim saat
   tak berubah (putaran 278). */
/* Batas dan kontrol dinilai pada nilai ter-trim, karena nilai
   terkirim memang ter-trim (kode dikanonikkan, lokasi/catatan
   di-trim di badan kirim) dan max_length/clean_optional_text
   backend menilai nilai terkirim itu: teks sah ber-spasi tepi
   hasil tempelan lama ditolak galat isian padahal bentuk
   terkirimnya diterima backend (putaran 314, pola masterName).
   Nilai tersimpan dibandingkan ter-trim pula supaya nilai
   warisan tak berubah tetap lewat apa adanya. */
const noControlText = (max: number, stored?: string) =>
  z.string().trim().refine(withinCodePoints(max), `Maximum ${max} characters`)
    .refine((v) => v === (stored ?? "").trim() || !/[\u0000-\u001f\u007f]/.test(v),
      "Must not contain control characters or line breaks");
/* Kode dikanonikkan backend: bentuk ODP menjadi huruf besar
   ber-dash, kode bebas lain menjadi huruf besar. Kirim
   bentuk kanonisnya supaya nilai terkirim sama dengan yang
   tersimpan (putaran 270). */
const canonicalSplitterCode = (v: string): string | null => {
  const cleaned = v.trim();
  if (!cleaned) return null;
  const m = /^([A-Za-z]{2,5})-?(\d{2}[A-Za-z]\d{3,5})(?![A-Za-z0-9])/.exec(cleaned);
  return m ? `${m[1].toUpperCase()}-${m[2].toUpperCase()}` : cleaned.toUpperCase();
};
/* Label ODP sesudah kode (cermin split_odp_name backend) dan
   kesamaan label berawalan (_same_odp_label): duplikat kode
   dinilai backend atas pasangan kode kanonis + label ini
   dalam ember OLT yang sama (putaran 272). */
const odpLabel = (name: string): string => {
  const m = /^\s*([A-Za-z]{2,5})-?(\d{2}[A-Za-z]\d{3,5})(?![A-Za-z0-9])[\s_\-]*(.*)$/s.exec(name);
  if (!m) return name.replace(/_/g, " ").split(/\s+/).filter(Boolean).join(" ");
  return m[3].replace(/_/g, " ").split(/\s+/).filter(Boolean).join(" ").replace(/^[-\s]+|[-\s]+$/g, "")
    .replace(/\s(?:au|aut|auth|authd)$/i, "");
};
const sameOdpLabel = (a: string, b: string): boolean => {
  const ka = splitterNameKey(a);
  const kb = splitterNameKey(b);
  return ka === kb || ka.startsWith(kb) || kb.startsWith(ka);
};

/* Zone boleh kosong hanya saat menyunting splitter yang zone
   tersimpannya memang kosong (auto-provision perangkat, terlihat
   lewat OLT-nya): gerbang wajib lama mengunci pengisian ratio
   dan catatan splitter seperti itu sampai operator menetapkan
   zone, padahal PATCH tanpa zone_id sah di backend. Splitter
   baru tetap wajib zone karena zone menentukan pemiliknya
   (putaran 278, pola ratio kosong 258). */
const makeSplitterSchema = (edit: Splitter | null) => z.object({
  name: masterName()
    .refine((v) => splitterNameKey(v) !== "",
      "Name must contain letters or numbers, not only separators"),
  /* Nilai tersimpan di luar enum/rentang lewat apa adanya:
     PATCH backend hanya menilai field terkirim, dan nilai tak
     berubah tidak terkirim (putaran 282). */
  type: z.string().refine((v) => v === edit?.type || v === "odc" || v === "odp", "Select a valid type"),
  /* Ratio boleh kosong hanya untuk splitter lama yang ratio-nya
     memang belum terisi (kolom nullable, splitter hasil adopsi
     device): memaksanya enum membuat nilai awal diam-diam 1:8
     dan simpan suntingan lain ikut menetapkan ratio itu.
     Kosong berarti ratio tidak dikirim saat simpan (putaran 258). */
  ratio: z.string().refine((v) => v === "" || v === edit?.ratio || (RATIOS as readonly string[]).includes(v), "Select a valid ratio"),
  zone_id: z.string().refine((v) => v !== "" || (edit !== null && edit.zone_id == null), "Select a zone"),
  parent_id: z.string(),
  code: noControlText(50, edit?.code ?? undefined),
  location: noControlText(255, edit?.location ?? undefined),
  latitude: coord(-90, 90),
  longitude: coord(-180, 180),
  insertion_loss_db: z.string().refine((v) => v === (edit?.insertion_loss_db != null ? String(edit.insertion_loss_db) : undefined) || decRange(0, 99).safeParse(v).success, "Must be between 0 and 99"),
  notes: noControlText(500, edit?.notes ?? undefined),
}).superRefine(refineCoordPair);
type SplitterForm = z.infer<ReturnType<typeof makeSplitterSchema>>;

export function SplitterDrawer({ edit, editLabel, zones, zonesState, onClose }: {
  edit: Splitter | null;
  /** Label judul berkualifikasi zone dari halaman
      (putaran 325). */
  editLabel?: string;
  zones: Zone[];
  /** Keadaan query zone: memuat, gagal, dan kosong sungguhan
   *  harus terbaca berbeda, bukan sama-sama select kosong
   *  (putaran 124). */
  zonesState: OptionsState;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  /* Penyegaran 15 detik selagi drawer edit terbuka: penjaga
     ratio menilai ONU terpasang dari detail ini dan konflik
     suntingan bersamaan menilai baris hidup dari daftar
     saudara, keduanya membeku tanpa penyegaran (putaran 288,
     pola konflik profil TR-069 putaran 285). */
  const detail = useQuery({
    queryKey: ["splitter", edit?.id],
    queryFn: () => api<SplitterDetail>(`/api/splitters/${edit!.id}`),
    enabled: !!edit,
    refetchInterval: 15_000,
  });
  const siblings = useQuery({
    queryKey: ["splitters", "all"],
    queryFn: () => apiList<Splitter>("/api/splitters"),
    /* Mode buat ikut menyegar (putaran 298): penilaian nama
       dan induk membaca daftar yang sama. */
    refetchInterval: 15_000,
  });
  const live = edit ? (siblings.data?.items ?? []).find((s) => s.id === edit.id) ?? null : null;
  const { register, handleSubmit, watch, setValue, formState } = useForm<SplitterForm>({
    resolver: zodResolver(makeSplitterSchema(edit)),
    mode: "onTouched",
    defaultValues: {
      name: edit?.name ?? "",
      type: (edit?.type ?? "odp") as SplitterForm["type"],
      /* Ratio kosong tetap kosong saat edit: "1:8" bawaan lama
         terbaca ratio tersimpan padahal splitter adopsi belum
         punya ratio, dan simpan apa pun ikut menetapkannya.
         Splitter baru tetap mulai 1:8 sebagai pilihan terlihat
         (putaran 258). */
      ratio: edit ? ((edit.ratio ?? "") as SplitterForm["ratio"]) : "1:8",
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
  const buildBody = (f: SplitterForm) => {
      const full: Record<string, unknown> = {
        name: f.name, type: f.type,
        /* Zone kosong hanya sah untuk splitter tersimpan tanpa
           zone: zone_id tidak dikirim, bukan Number("") yang
           menjadi NaN (putaran 278). */
        ...(f.zone_id ? { zone_id: Number(f.zone_id) } : {}),
        /* Teks opsional dikirim ter-trim seperti _clean_optional_text
           backend menyimpan: nilai terkirim sama dengan tersimpan,
           dan isian hanya-spasi menjadi kosong (putaran 272). */
        parent_id: num(f.parent_id), code: canonicalSplitterCode(f.code), location: f.location.trim() || null,
        latitude: decNum(f.latitude), longitude: decNum(f.longitude),
        insertion_loss_db: decNum(f.insertion_loss_db), notes: f.notes.trim() || null,
        /* Ratio kosong tidak dikirim: PATCH tanpa ratio membiarkan
           ratio lama (termasuk belum terisi) apa adanya, bukan
           menetapkan 1:8 diam-diam (putaran 258). */
        ...(f.ratio ? { ratio: f.ratio } : {}),
      };
      /* PATCH hanya field yang berubah (SplitterUpdate PatchModel):
         kiriman penuh lama menilai ulang nilai tersimpan warisan
         (catatan berbaris baru pra-gerbang, induk warisan) menjadi
         422 pengunci dan menimpa suntingan bersamaan (putaran 278).
         Pasangan koordinat dinilai backend pada keadaan akhir,
         jadi mengirim satu koordinat yang berubah tetap sah. */
      const body: Record<string, unknown> = edit ? {} : full;
      if (edit) {
        if (full.name !== edit.name) body.name = full.name;
        if (full.type !== edit.type) body.type = full.type;
        if (f.zone_id && Number(f.zone_id) !== edit.zone_id) body.zone_id = Number(f.zone_id);
        if (full.parent_id !== (edit.parent_id ?? null)) body.parent_id = full.parent_id;
        /* Kode dibandingkan kanonis lawan kanonis: kode warisan
           huruf kecil yang tidak disentuh lama ikut terkirim
           ternormalisasi pada suntingan field lain (putaran 282). */
        if (canonicalSplitterCode(f.code) !== canonicalSplitterCode(edit.code ?? "")) body.code = full.code;
        /* Location/notes dibandingkan mentah: nilai warisan yang
           tidak disentuh (termasuk spasi tepi atau baris baru lama)
           tidak terkirim hanya karena trim bentuk kirimnya
           berbeda dari tersimpan (putaran 278). */
        if (f.location !== (edit.location ?? "")) body.location = full.location;
        if (full.latitude !== (edit.latitude ?? null)) body.latitude = full.latitude;
        if (full.longitude !== (edit.longitude ?? null)) body.longitude = full.longitude;
        if (full.insertion_loss_db !== (edit.insertion_loss_db ?? null)) body.insertion_loss_db = full.insertion_loss_db;
        if (f.notes !== (edit.notes ?? "")) body.notes = full.notes;
        if (f.ratio && f.ratio !== (edit.ratio ?? "")) body.ratio = f.ratio;
      }
      return body;
  };
  const save = useMutation({
    mutationFn: (f: SplitterForm) => {
      const body = buildBody(f);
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
  /* Galat simpan lama dibersihkan saat isian berubah (pola
     drawer profil TR-069 putaran 125, putaran 128). */
  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    const sub = watch(() => { if (saveRef.current.isError) saveRef.current.reset(); });
    return () => sub.unsubscribe();
  }, [watch]);
  // Induk hanya ODC dan satu zone dengan splitter ini (invariant produk, juga
  // divalidasi backend). Induk lama yang tidak lolos filter tetap ditampilkan
  // sebagai opsi fallback supaya baris legacy tetap bisa disimpan tanpa diubah.
  const watchedZone = watch("zone_id");
  const watchedParent = watch("parent_id");
  const watchedRatio = watch("ratio");
  const allSiblings = siblings.data?.items ?? [];
  /* Turunan splitter yang diubah tidak boleh menjadi induknya:
     backend menolak siklus induk, dan daftar saudara di drawer
     ini cukup untuk menghitung himpunan turunannya, jadi opsi
     turunan tidak ditawarkan (putaran 268). */
  const descendantIds = new Set<number>();
  if (edit) {
    const queue = [edit.id];
    while (queue.length) {
      const cur = queue.pop()!;
      for (const s of allSiblings) {
        if (s.parent_id === cur && !descendantIds.has(s.id)) {
          descendantIds.add(s.id);
          queue.push(s.id);
        }
      }
    }
  }
  const parents = allSiblings.filter((s) =>
    s.id !== edit?.id && !descendantIds.has(s.id) && splitterTypeIs(s.type, "odc") && String(s.zone_id) === watchedZone);
  /* Induk terpilih milik zone sebelumnya tidak boleh ikut terkirim
     sesudah zone diganti. Induk lama legacy pada zone awal edit
     tetap dipertahankan (opsi fallback di bawah); pembersihan
     hanya berjalan sesudah zone berubah dari nilai awal. */
  const initialZone = useRef(edit?.zone_id ? String(edit.zone_id) : "");
  useEffect(() => {
    if (!siblings.data || watchedZone === initialZone.current) return;
    if (watchedParent && !parents.some((s) => String(s.id) === watchedParent)) {
      setValue("parent_id", "", { shouldDirty: true });
    }
  }, [watchedZone, watchedParent, siblings.data, parents, setValue]);
  const parentFallback = edit?.parent_id != null
    && !parents.some((s) => s.id === edit.parent_id)
    ? allSiblings.find((s) => s.id === edit.parent_id) : undefined;
  /* Dua penjaga backend yang datanya sudah ada di drawer ini:
     ratio tidak boleh turun di bawah jumlah ONU terpasang atau
     port tertinggi yang terpakai, dan ODC yang masih punya turunan
     tidak boleh turun menjadi ODP. Simpan lama mengirim keduanya
     menjadi konflik umum di kaki drawer (putaran 266). */
  const watchedType = watch("type");
  const children = edit ? allSiblings.filter((s) => s.parent_id === edit.id) : [];
  const typeError = splitterTypeIs(edit?.type, "odc") && watchedType === "odp" && siblings.isSuccess && children.length > 0
    ? `This splitter still has ${children.length} descendant ${children.length === 1 ? "splitter" : "splitters"}; move its descendants first before changing the type to ODP.`
    : undefined;
  const capacity = watchedRatio ? Number(watchedRatio.split(":")[1]) : null;
  const attachedCount = detail.isSuccess ? (detail.data?.onus.length ?? 0) : (edit?.onu_count ?? 0);
  const maxPort = detail.isSuccess
    ? Math.max(0, ...(detail.data?.onus ?? []).map((o) => o.splitter_port ?? 0)) : 0;
  const ratioError = edit && capacity !== null && capacity < attachedCount
    ? `Ratio ${watchedRatio} (capacity ${capacity}) is smaller than ${attachedCount} ONUs attached to this splitter.`
    : edit && capacity !== null && capacity < maxPort
      ? `Ratio ${watchedRatio} (capacity ${capacity}) is smaller than splitter port ${maxPort} currently used by an ONU.`
      : undefined;
  /* Pindah zone ditolak backend bila turunan masih di zone lama
     atau preset merujuk pasangan zone lama: kedua hitungannya
     terbaca dari daftar saudara dan preset di drawer ini, jadi
     pindahnya tertahan dengan sebabnya (putaran 268). Anak yang
     zone-nya sudah zone tujuan tidak menghalangi, cerminan
     backend. */
  /* Daftar penjaga menyegar selagi drawer edit terbuka
     (putaran 298): blokir pindah zone lama menilai rujukan
     preset dari daftar beku. */
  const presets = useQuery({
    queryKey: ["onu-presets"],
    queryFn: () => apiList<OnuPreset>("/api/onu-presets"),
    enabled: !!edit,
    refetchInterval: 15_000,
  });
  const zoneMoved = !!edit && watchedZone !== "" && watchedZone !== initialZone.current;
  const childZoneConflict = zoneMoved
    ? children.filter((s) => s.zone_id !== null && String(s.zone_id) !== watchedZone).length : 0;
  const presetZoneConflict = zoneMoved
    ? (presets.data?.items ?? []).filter((p) => p.splitter_id === edit!.id && p.zone_id !== null && String(p.zone_id) !== watchedZone).length : 0;
  /* Pindah zone ditolak backend hanya untuk ONU terpasang yang
     zone-nya terisi dan berbeda dari zone tujuan: ONU tanpa zone
     dan ONU yang sudah di zone tujuan tidak menghalangi
     (invariant ONU terpasang di master_data_service). Hitungan
     proksi "semua ONU terpasang" lama menahan pindah yang sah
     dengan sebab yang salah, jadi zone tiap ONU dibaca dari
     daftar ONU berfilter splitter ini (payload detail splitter
     tidak membawa zone_id per ONU). Hitungan hanya dipercaya
     bila daftarnya utuh dan sama dengan hitungan detail; selain
     itu pindahnya tertahan dengan sebab belum terverifikasi,
     bukan klaim jumlah yang belum terbukti (putaran 274). */
  /* Baris daftar ONU tidak membawa zone_id, jadi hitungan tepatnya
     dari total filter yang sama dengan predikat backend: semua
     terpasang dikurangi yang sudah di zone tujuan dan yang tanpa
     zone (filter zone_id=none berarti zone_id kosong). */
  const attachedOnus = useQuery({
    queryKey: ["onus", "splitter-zone-check", edit?.id, watchedZone],
    queryFn: async () => {
      const base = { splitter_id: edit!.id, size: 1 };
      const [all, inTarget, noZone] = await Promise.all([
        api<Page<OnuRow>>(`/api/onus${qs(base)}`),
        api<Page<OnuRow>>(`/api/onus${qs({ ...base, zone_id: watchedZone })}`),
        api<Page<OnuRow>>(`/api/onus${qs({ ...base, zone_id: "none" })}`),
      ]);
      return { total: all.total, mismatch: all.total - inTarget.total - noZone.total };
    },
    enabled: zoneMoved,
    /* Hitungan penjaga pindah zone menyegar selagi penilaian
       pindah berjalan (putaran 298): ONU yang berpindah zone
       dari tempat lain lama tidak mengubah hitungannya. */
    refetchInterval: 15_000,
  });
  const zoneCheckComplete = attachedOnus.isSuccess
    && attachedOnus.data.mismatch >= 0
    && detail.isSuccess
    && attachedOnus.data.total === (detail.data?.onus.length ?? -1);
  const zoneMismatch = zoneCheckComplete ? attachedOnus.data.mismatch : null;
  /* Zone terpilih yang hilang dari daftar utuh menahan
     simpan (putaran 300): bentuk lama hanya menilai konflik
     pindah zone, jadi zone terhapus selagi drawer terbuka
     lolos menjadi galat umum backend. */
  const zoneGoneError = watchedZone !== "" && !zonesState.isPending && !zonesState.error && !zonesState.truncated
    && !zones.some((zn) => String(zn.id) === watchedZone)
    ? "The selected zone is no longer available. Select another zone."
    : undefined;
  const zoneError = childZoneConflict > 0
    ? `This splitter still has ${childZoneConflict} descendant ${childZoneConflict === 1 ? "splitter" : "splitters"} in the old zone; move its descendants first before moving the parent zone.`
    : presetZoneConflict > 0
      ? `This splitter is still referenced by ${presetZoneConflict} ${presetZoneConflict === 1 ? "preset" : "presets"} with the old zone; adjust the preset first before moving the zone.`
      : zoneMoved && zoneMismatch !== null && zoneMismatch > 0
        ? `This splitter still has ${zoneMismatch} ${zoneMismatch === 1 ? "ONU" : "ONUs"} in another zone; move ${zoneMismatch === 1 ? "it" : "them"} first before moving the zone.`
        : zoneMoved && attachedCount > 0 && zoneMismatch === null
          ? "The zones of the attached ONUs could not be verified yet, so the zone move is held. Try again in a moment."
          : undefined;
  /* Induk tersimpan yang ternyata turunan sendiri (data lama):
     backend menilai siklus setiap simpan yang membawa parent_id,
     jadi pilihan itu tertahan sampai induknya diganti. Induk
     warisan bukan ODC atau beda zone juga ditegakkan backend
     pada setiap simpan yang membawa parent_id (drawer ini
     selalu mengirimnya), jadi sebabnya dinyatakan di isian
     Parent, bukan galat umum (putaran 272). */
  const selectedParent = watchedParent !== ""
    ? allSiblings.find((s) => String(s.id) === watchedParent) : undefined;
  const parentGoneError = watchedParent !== "" && siblings.isSuccess && !siblings.data?.truncated && !selectedParent
    ? "The selected parent is no longer available. Select another parent or No parent."
    : undefined;
  const parentError = watchedParent !== "" && descendantIds.has(Number(watchedParent))
    ? "The selected parent is a descendant of this splitter, which would form a cycle. Select another parent."
    : selectedParent && !splitterTypeIs(selectedParent.type, "odc")
      ? "The selected parent is not an ODC. Select an ODC parent or No parent."
      : selectedParent && watchedZone !== "" && String(selectedParent.zone_id) !== watchedZone
        ? "The selected parent is in a different zone. Select a parent in this zone or No parent."
        : undefined;
  /* Nama berkunci sama di zone terpilih adalah duplikat
     backend (_check_splitter_name_unique): daftar saudara
     drawer ini cukup untuk menahannya di isian nama
     (putaran 270). */
  const watchedName = watch("name");
  const nameError = siblings.isSuccess && watchedZone !== ""
    && splitterNameKey(watchedName) !== ""
    && allSiblings.some((s) => s.id !== edit?.id
      && String(s.zone_id) === watchedZone
      && splitterNameKey(s.name) === splitterNameKey(watchedName))
    ? "A splitter with this name already exists in this zone. Choose another name."
    : siblings.isSuccess && watchedZone === "" && canonicalSplitterCode(watch("code")) === null && edit
      && splitterNameKey(watchedName) !== ""
      && allSiblings.some((s) => s.id !== edit.id
        && s.zone_id === null && !s.code
        && (s.olt_id ?? null) === (edit.olt_id ?? null)
        && splitterNameKey(s.name) === splitterNameKey(watchedName))
      ? "A splitter with this name already exists on this OLT. Choose another name."
      : undefined;
  /* Duplikat kode kanonis dalam ember OLT yang sama dengan
     label nama sama/berawalan ditolak backend
     (_check_splitter_code_unique): daftar saudara drawer ini
     cukup untuk menahannya di isian External ID. Ember drawer
     adalah olt_id tersimpan (drawer tidak mengirim olt_id)
     (putaran 272). */
  const watchedCode = watch("code");
  const canonCode = canonicalSplitterCode(watchedCode);
  const codeError = siblings.isSuccess && canonCode !== null
    && allSiblings.some((s) => s.id !== edit?.id
      && (s.code ?? "").toUpperCase() === canonCode
      && (s.olt_id ?? null) === (edit?.olt_id ?? null)
      && sameOdpLabel(odpLabel(s.name), odpLabel(watchedName)))
    ? `A splitter with code '${canonCode}' and a matching name already exists. Choose another External ID or name.`
    : undefined;
  /* Query penjaga yang gagal tidak terbaca nol: nama/kode
     baru, penurunan tipe, penurunan ratio, dan pindah zone
     tertahan sampai datanya terverifikasi (putaran 282). */
  /* Daftar terpotong plafon master (putaran 286) sekelas gagal
     dimuat: duplikat, turunan, dan rujukan preset di luar baris
     termuat tidak terlihat, jadi pemeriksaan yang sama tertahan
     dengan sebab belum terverifikasi. */
  /* Daftar penjaga yang masih dimuat sekelas gagal dimuat
     (putaran 292, pola katalog tipe ONU). */
  const guardBlock = siblings.isPending && (!edit
      || splitterNameKey(watchedName) !== splitterNameKey(edit.name)
      || canonicalSplitterCode(watchedCode) !== canonicalSplitterCode(edit.code ?? "")
      || watchedType !== edit.type || zoneMoved)
    ? "The splitter list is still loading, so name, code, and descendant checks could not be verified yet."
    : siblings.isError && (!edit
      || splitterNameKey(watchedName) !== splitterNameKey(edit.name)
      || canonicalSplitterCode(watchedCode) !== canonicalSplitterCode(edit.code ?? "")
      || watchedType !== edit.type || zoneMoved)
    ? "The splitter list failed to load, so name, code, and descendant checks could not be verified. Retry loading it first."
    : siblings.data?.truncated && (!edit
        || splitterNameKey(watchedName) !== splitterNameKey(edit.name)
        || canonicalSplitterCode(watchedCode) !== canonicalSplitterCode(edit.code ?? "")
        || watchedType !== edit.type || zoneMoved)
      ? `The splitter list is incomplete (first ${nf.format(siblings.data.items.length)} of ${nf.format(siblings.data.total ?? 0)} loaded), so name, code, and descendant checks could not be verified.`
      : edit && detail.isPending && watchedRatio !== (edit.ratio ?? "")
        ? "The splitter detail is still loading, so attached ONUs could not be verified yet before changing the ratio."
        : edit && detail.isError && watchedRatio !== (edit.ratio ?? "")
        ? "The splitter detail failed to load, so attached ONUs could not be verified before changing the ratio. Retry loading it first."
        : zoneMoved && presets.isPending
          ? "The preset list is still loading, so preset references could not be verified yet before moving the zone."
          : zoneMoved && presets.isError
          ? "The preset list failed to load, so preset references could not be verified before moving the zone. Retry loading it first."
          : zoneMoved && presets.data?.truncated
            ? `The preset list is incomplete (first ${nf.format(presets.data.items.length)} of ${nf.format(presets.data.total ?? 0)} loaded), so preset references could not be verified before moving the zone.`
            : undefined;
  /* Baris edit yang hilang dari daftar penuh (dihapus dari
     tempat lain selagi drawer terbuka) dinyatakan dan menahan
     simpan: bentuk lama PATCH baris yang sudah tidak ada dan
     berakhir galat umum di kaki drawer, tanpa banner konflik
     karena baris hidupnya kosong (putaran 294, pola dialog
     hapus putaran 290). Daftar terpotong tidak menilai hilang:
     baris di luar potongan memang tidak terlihat. */
  const editGone = !!edit && siblings.isSuccess && !siblings.data?.truncated && !live;
  const goneBlock = editGone
    ? "This splitter no longer appears in the list. Close this drawer and check the list again."
    : undefined;
  const splitterBlocked = goneBlock ?? ratioError ?? typeError ?? zoneGoneError ?? zoneError ?? parentGoneError ?? parentError ?? nameError ?? codeError ?? guardBlock;
  /* Sebab kaki hanya penahan yang belum tampil di mana pun
     (putaran 588, pola ONU type putaran 587): galat isian
     nama/kode/tipe/ratio/zone/parent dan banner baris hilang
     sudah menyatakan sebabnya, mengulangnya di kaki drawer
     menduplikasi kalimat yang sama dan di mobile membungkus
     dua baris. Penahan Save tetap splitterBlocked penuh. */
  const footerBlock = guardBlock;
  /* Dirty dinilai dari body PATCH efektif, bukan teks mentah
     RHF: kode kanonis-sama (huruf kecil varian tersimpan) dan
     koordinat kanonis-sama lama menyalakan Save untuk simpan
     tanpa perubahan yang tertutup seolah tersimpan (putaran
     282, pola F281-22). Parse gagal jatuh ke dirty mentah
     supaya Save tetap bisa menampilkan galat isiannya. */
  const effectiveDirty = (() => {
    if (!edit) return formState.isDirty;
    const parsed = makeSplitterSchema(edit).safeParse(watch());
    return parsed.success ? Object.keys(buildBody(parsed.data)).length > 0 : formState.isDirty;
  })();
  /* Konflik suntingan bersamaan (putaran 288): field dalam
     payload efektif yang juga berubah di server sejak drawer
     dibuka dinyatakan, bukan ditimpa diam-diam. Kode dinilai
     kanonis dan angka dinilai bentuk numeriknya seperti
     perbandingan PATCH-nya; location dan notes mentah seperti
     perbandingan PATCH-nya. */
  const splitterStr = (s: Splitter) => ({
    name: s.name, type: s.type, ratio: s.ratio ?? "",
    zone_id: s.zone_id ? String(s.zone_id) : "",
    parent_id: s.parent_id ? String(s.parent_id) : "",
    code: canonicalSplitterCode(s.code ?? "") ?? "",
    location: s.location ?? "",
    latitude: s.latitude != null ? String(s.latitude) : "",
    longitude: s.longitude != null ? String(s.longitude) : "",
    insertion_loss_db: s.insertion_loss_db != null ? String(s.insertion_loss_db) : "",
    notes: s.notes ?? "",
  });
  const conflict = (() => {
    if (!edit || !live) return false;
    const parsed = makeSplitterSchema(edit).safeParse(watch());
    if (!parsed.success) return false;
    const v = parsed.data;
    const payloadKeys = Object.keys(buildBody(v));
    const numStr = (n: number | null) => (n === null ? "" : String(n));
    return snapshotConflict(splitterStr(edit), {
      name: v.name, type: v.type, ratio: v.ratio ?? "",
      zone_id: v.zone_id, parent_id: v.parent_id,
      code: canonicalSplitterCode(v.code) ?? "",
      location: v.location,
      latitude: numStr(decNum(v.latitude)), longitude: numStr(decNum(v.longitude)),
      insertion_loss_db: numStr(decNum(v.insertion_loss_db)),
      notes: v.notes,
    }, splitterStr(live), (k) => payloadKeys.includes(k));
  })();

  return (
    // Drawer edit Splitter memakai ModalShell `wide` (760px, sama seperti
    // EthPortModal) supaya tabel ONU terpasang muat; drawer lain tetap 600px.
    <ModalShell
      title={edit ? `Edit ${editLabel ?? edit.name}` : "Add splitter"}
      onClose={onClose}
      dirty={effectiveDirty}
      disabled={(edit ? !effectiveDirty : false) || !!splitterBlocked}
      disabledReason={footerBlock}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      busyLabel="Saving…"
      error={save.error?.message}
      wide
    >
      {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This splitter no longer appears in the list. It may have been deleted while you were editing; close this drawer and check the list again.</NoticeBanner>}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This splitter changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
      <Field label="Name" required error={formState.errors.name?.message ?? nameError}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: WNG-01B0102-Front SMP" {...register("name")} />
      </Field>
      <Field label="External ID" error={formState.errors.code?.message ?? codeError}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: WNG-01B0102" {...register("code")} /></Field>
      {/* Pasangan isian pendek tetap dua kolom di mobile (putaran
        468, pola trio angka ONU Types putaran 467): bertumpuk satu
        kolom lewat formGrid2 lama menambah 82px per pasangan ke
        drawer yang sudah harus digulir; nilai Type/Ratio pendek
        sehingga kolom sekitar 163px di 390px cukup. */}
      <div className={formGrid2Always}>
        <Field label="Type" error={formState.errors.type?.message ?? typeError}>
          <select className={input} {...register("type")}>
            {/* Nilai tipe tersimpan di luar enum tampil sebagai
                opsi cadangan: tanpa ini select mengaku ODC
                padahal nilai formulirnya lain (putaran 272). */}
            {watchedType && !TYPES.some(([v]) => v === watchedType) && (
              <option value={watchedType}>{watchedType} (saved)</option>
            )}
            {TYPES.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
          </select>
        </Field>
        <Field label="Ratio" error={formState.errors.ratio?.message ?? ratioError}
               hint={!ratioError && watchedRatio === "" ? "No ratio yet. Capacity stays unknown until a ratio is set." : undefined}>
          <select className={monoInput} {...register("ratio")}>
            {/* Opsi kosong hanya untuk splitter lama yang ratio-nya
                belum terisi: tanpa ini select mengaku 1:8 padahal
                belum ada ratio tersimpan (putaran 258). */}
            {watchedRatio === "" && <option value="">Not set yet</option>}
            {watchedRatio !== "" && !RATIOS.includes(watchedRatio as typeof RATIOS[number]) && (
              <option value={watchedRatio}>{watchedRatio} (saved)</option>
            )}
            {RATIOS.map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
        </Field>
      </div>
      <Field label="Zone" required={!(edit && edit.zone_id == null)} error={formState.errors.zone_id?.message ?? zoneGoneError ?? zoneError}
             hint={edit && edit.zone_id == null && watchedZone === ""
               ? "No zone yet. This splitter stays visible through its OLT until a zone is set."
               : !zonesState.isPending && !zonesState.error && zones.length === 0 ? "No zones yet. Create a zone in the Zone tab first." : undefined}>
        <select className={input} aria-describedby={zonesState.isPending || zonesState.error || zonesState.truncated ? "splitter-zone-note" : undefined} {...register("zone_id")}>
          <option value="">{edit && edit.zone_id == null ? "No zone yet" : "Select a zone…"}</option>
          {/* Zone terpilih yang hilang dari daftar (daftar dimuat,
              gagal, atau zone terhapus selagi drawer terbuka)
              tetap tampil berlabel keadaannya: opsi cadangan dari
              nilai edit saja meninggalkan nilai pilihan operator
              yang hilang tanpa opsi, select mengaku "Select a
              zone…" padahal id itu yang terkirim (putaran 258,
              pola nilai terkini Authorize). */}
          {watchedZone && !zones.some((zn) => String(zn.id) === watchedZone) && (
            <option value={watchedZone}>{zonesState.isPending ? `Loading zone (id ${watchedZone})` : `Saved zone (id ${watchedZone})`}</option>
          )}
          {/* Opsi zone berkualifikasi external ID bila
              namanya berulang antar-pemilik (putaran 325). */}
          {zones.map((zn) => <option key={zn.id} value={zn.id}>{zoneLabelOf(zones, zn, !!zonesState.truncated)}</option>)}
        </select>
        <FilterStateNote id="splitter-zone-note" loading={zonesState.isPending} error={zonesState.error} onRetry={zonesState.onRetry} retryBusy={zonesState.isFetching} label="Zone" truncated={zonesState.truncated} />
      </Field>
      <Field label="Parent (ODC)" error={parentGoneError ?? parentError}
             hint={!watchedZone
               ? "Select a zone first to see ODC parents."
               : siblings.data && parents.length === 0 && !parentFallback
                 ? siblings.data.truncated
                   ? "No ODC in this zone among the loaded splitters. The splitter list is incomplete, so an ODC may exist beyond the loaded rows."
                   : "No ODC in this zone yet."
                 : undefined}>
        <select className={input} aria-describedby={siblings.isPending || siblings.isError || siblings.data?.truncated ? "splitter-parent-note" : undefined} {...register("parent_id")}>
          <option value="">No parent</option>
          {parentFallback && (
            <option value={parentFallback.id}>{splitterNameOf(parentFallback)} (previous parent{!splitterTypeIs(parentFallback.type, "odc") ? ", not an ODC" : String(parentFallback.zone_id) !== watchedZone ? ", different zone" : ""})</option>
          )}
          {/* Induk terpilih yang tidak ada di daftar induk maupun
              cadangan induk lama (daftar saudara masih dimuat atau
              gagal, induk terhapus) tetap tampil berlabel
              keadaannya: tanpa ini select mengaku "No parent"
              padahal id induk itu yang terkirim saat simpan
              (putaran 258). Penjaganya kesamaan id dengan cadangan
              induk lama, bukan keberadaan cadangan itu: induk
              pilihan operator yang hilang sesudah diganti dari
              induk lama tetap butuh opsi cadangannya sendiri
              walau opsi "(previous parent)" ikut tampil
              (putaran 260). */}
          {watchedParent && !parents.some((s) => String(s.id) === watchedParent) && String(parentFallback?.id) !== watchedParent && (
            <option value={watchedParent}>{siblings.isPending ? `Loading parent (id ${watchedParent})` : `Saved parent (id ${watchedParent})`}</option>
          )}
          {parents.map((s) => <option key={s.id} value={s.id}>{splitterLabelOf(parents, s, !!siblings.data?.truncated)}</option>)}
        </select>
        <FilterStateNote id="splitter-parent-note" loading={siblings.isPending} error={siblings.error?.message ?? null} onRetry={() => siblings.refetch()} retryBusy={siblings.isFetching} label="Parent" truncated={listTruncation(siblings.data)} />
      </Field>
      <Field label="Location" error={formState.errors.location?.message}><input className={input} autoComplete="off" placeholder="Example: In front of SMP N 2" {...register("location")} /></Field>
      {/* Latitude/Longitude sepasang pendek yang sama: dua kolom
          juga di mobile seperti Type/Ratio di atas (putaran 468). */}
      <div className={formGrid2Always}>
        <Field label="Latitude" error={formState.errors.latitude?.message}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="decimal" placeholder="Example: -6.200000" {...register("latitude")} /></Field>
        <Field label="Longitude" error={formState.errors.longitude?.message}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="decimal" placeholder="Example: 106.816660" {...register("longitude")} /></Field>
      </div>
      <div className={formGrid2}>
        <Field label="Insertion attenuation (dB)" error={formState.errors.insertion_loss_db?.message}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="decimal" placeholder="Example: 3.5" {...register("insertion_loss_db")} /></Field>
      </div>
      {/* Note sampai 500 karakter: isian satu baris setengah lebar
          lama menggulir isinya di dalam kotak sempit sehingga
          catatan panjang tidak terbaca utuh saat diperiksa.
          Textarea tiga baris selebar drawer setoken
          textareaInput, pola Address Authorize (putaran 254);
          placeholder contoh seperti isian teks drawer lain
          (putaran 160). */}
      {/* Tanpa maxLength: tempelan panjang terpotong diam-diam
          sebelum gerbang skema 500 bersuara (putaran 276). */}
      <Field label="Note" error={formState.errors.notes?.message}><textarea className={textareaInput} rows={3} autoComplete="off" placeholder="Example: Installed on the pole in front of the village hall" {...register("notes")} /></Field>

      {edit && (
        /* Tanpa mt ekstra: isian terakhir sudah membawa mb-3.5
           ritme antarblok drawer 14px (blok berlabel Community
           SNMP dan Pemilik utama drawer OLT berjarak sama);
           mt-2 lama menjadikannya 22px, pola yang sama dengan
           grup Koordinat Authorize yang diluruskan putaran 172
           (putaran 176). */
        <div>
          {/* Label bagian kecil memakai metaLabel bersama (11px
              medium uppercase tracking-wide): salinan tangan
              text-xs tracking-[0.02em] lama adalah satu-satunya
              label kecil di rute fokus yang tidak memakai token
              bersama itu (putaran 110). */}
          <p className={`${metaLabel} mb-1.5`}>Installed ONUs</p>
          {detail.isPending ? (
            <p className={mutedText} role="status">Loading ONUs…</p>
          ) : detail.isError ? (
            /* Try Again yang berhasil melepas baris galat ini
               bersama tombol terfokus, fokus jatuh ke body di
               dalam drawer yang masih terbuka; pulihkan ke
               kontrol pertama form/dialog lewat helper bersama
               (putaran 521). */
            <p className={`${wrapCenterRow} ${errorText}`} role="alert">
              Failed to load the installed ONU list.
              <Button size="sm" variant="quiet" aria-label="Try Again loading the installed ONU list" onClick={(e) => void retryRestoringFocus(() => detail.refetch(), e.currentTarget.closest('form, [role="dialog"]'))} busy={detail.isFetching}>Try Again</Button>
            </p>
          ) : detail.data?.onus.length ? (
            /* overscroll-x-contain setoken pembungkus tabel
               TableCard: geser mendatar yang mentok tidak
               merambat menjadi navigasi peramban, badan dialog
               tetap tertahan aturan sentral CSS
               .overflow-y-auto (contain penuh menahan gulir
               tegak, keluhan pemilik 2026-12-09). Tabel ini
               tanpa elemen fokusabel di dalamnya, jadi
               pembungkusnya sendiri perhentian keyboard
               ber-region bernama supaya geser mendatarnya
               terjangkau keyboard, pola daftar terpilih
               Configured putaran 333 (putaran 334). */
            <div tabIndex={0} role="region" aria-label="Installed ONUs"
                 className="overflow-x-auto overscroll-x-contain outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
              <table className="tbl tbl--flush">
                <caption className="sr-only">List of ONUs installed on the splitter</caption>
                <thead>
                  <tr><th scope="col" className="text-right">Port</th><th scope="col">Serial Number</th><th scope="col">Customer Name</th></tr>
                </thead>
                <tbody>
                  {detail.data.onus.map((o) => (
                    <tr key={o.id}>
                      <td className={monoRight}>{orDashSr(o.splitter_port, "port not recorded yet")}</td>
                      <td className="font-mono-num">{o.serial_number}</td>
                      <td className={strongBreak}>{orDashSr(o.customer_name ?? o.name, "name not read yet")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : <p className={mutedText}>No ONUs yet.</p>}
        </div>
      )}
    </ModalShell>
  );
}
