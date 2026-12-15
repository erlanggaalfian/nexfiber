/** Drawer tambah/edit Zone (dipindah utuh dari pages/settings/Splitters.tsx,
 *  Tahap 2C — tanpa perubahan perilaku/tampilan). */
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useForm } from "react-hook-form";
import * as z from "zod";
import { masterName, snapshotConflict, withinCodePoints } from "../../../lib/formSchemas";
import { Drawer, Field, formGrid2Always, input, monoInput } from "../../crud";
import { NoticeBanner, nf } from "../../data";
import { api, apiList, qs, type Zone } from "../../../lib/api";
import { useServerNameCheck } from "../../../lib/nameCheck";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { useAuth } from "../../../lib/auth";
import { coord, decNum, refineCoordPair } from "./forms";

/* Kunci nama zone backend: "_" dianggap spasi dan spasi
   dirapatkan, jadi nama hanya pemisah ("___") kosong sesudah
   normalisasi dan ditolak, dan "Kecamatan_Selogiri" adalah
   zone yang sama dengan "Kecamatan Selogiri" (putaran 270). */
const zoneNameKey = (v: string) =>
  v.replace(/_/g, " ").split(/\s+/).filter(Boolean).join(" ").toLowerCase();

const zoneSchema = z.object({
  name: masterName()
    .refine((v) => zoneNameKey(v) !== "",
      "Name must contain letters or numbers, not only separators"),
  /* ID eksternal dinilai clean_optional_text backend: kontrol
     ditolak, bukan hanya batas panjang (putaran 270). */
  /* Dinilai ter-trim seperti terkirimnya (putaran 314, pola
     masterName): ID sah ber-spasi tepi hasil tempelan tidak
     ditolak galat isian padahal bentuk terkirimnya diterima
     backend. */
  external_id: z.string().trim().refine(withinCodePoints(50), "Maximum 50 characters")
    .refine((v) => !/[\u0000-\u001f\u007f]/.test(v),
      "Must not contain control characters or line breaks"),
  latitude: coord(-90, 90),
  longitude: coord(-180, 180),
}).superRefine(refineCoordPair);
type ZoneForm = z.infer<typeof zoneSchema>;

export function ZoneDrawer({ edit, editLabel, onClose }: {
  edit: Zone | null;
  /** Label judul berkualifikasi external ID dari halaman
      (putaran 325). */
  editLabel?: string;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const { register, handleSubmit, watch, formState } = useForm<ZoneForm>({
    resolver: zodResolver(zoneSchema),
    mode: "onTouched",
    defaultValues: {
      name: edit?.name ?? "",
      external_id: edit?.external_id ?? "",
      latitude: edit?.latitude != null ? String(edit.latitude) : "",
      longitude: edit?.longitude != null ? String(edit.longitude) : "",
    },
  });
  const buildBody = (f: ZoneForm) => {
      /* Nama dikirim dalam bentuk kanonis backend
         (_clean_zone_name: "_" menjadi spasi, spasi
         dirapatkan, huruf besar/kecil dipertahankan) dan ID
         eksternal ter-trim: nilai terkirim sama dengan yang
         tersimpan, bukan berubah diam-diam sesudah simpan
         (putaran 272). */
      const canonicalName = (v: string) =>
        v.replace(/_/g, " ").split(/\s+/).filter(Boolean).join(" ");
      const full = {
        name: canonicalName(f.name),
        external_id: f.external_id.trim() || null,
        latitude: decNum(f.latitude), longitude: decNum(f.longitude),
      };
      /* PATCH hanya field yang berubah (ZoneUpdate PatchModel):
         nama dibandingkan kanonis lawan kanonis supaya zone
         warisan ber-underscore tidak terkirim (dan ternormalisasi
         diam-diam) oleh suntingan koordinat saja, dan suntingan
         bersamaan tidak ditimpa nilai basi (putaran 278). */
      const body: Record<string, unknown> = edit ? {} : full;
      if (edit) {
        if (full.name !== canonicalName(edit.name)) body.name = full.name;
        if (f.external_id.trim() !== (edit.external_id ?? "")) body.external_id = full.external_id;
        if (full.latitude !== (edit.latitude ?? null)) body.latitude = full.latitude;
        if (full.longitude !== (edit.longitude ?? null)) body.longitude = full.longitude;
      }
      return body;
  };
  const save = useMutation({
    mutationFn: (f: ZoneForm) => {
      const body = buildBody(f);
      return edit
        ? api<Zone>(`/api/zones/${edit.id}`, { method: "PATCH", json: body })
        : api<Zone>("/api/zones", { method: "POST", json: body });
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["zones"] }); onClose(); },
  });
  /* Galat simpan lama dibersihkan saat isian berubah (pola
     drawer profil TR-069 putaran 125, putaran 128). */
  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    const sub = watch(() => { if (saveRef.current.isError) saveRef.current.reset(); });
    return () => sub.unsubscribe();
  }, [watch]);
  /* Nama zone unik per pemilik sesudah normalisasi kunci di
     atas: duplikat lama terkirim menjadi konflik umum.
     Ember pemiliknya pemilik zone saat ubah dan penulisnya
     sendiri saat buat (putaran 270). */
  const { me } = useAuth();
  /* Daftar zone ini juga sumber baris hidup drawer: konflik
     suntingan bersamaan dinilai dari baris server kini, bukan
     snapshot saat drawer dibuka (putaran 288, pola konflik
     profil TR-069 putaran 285). Penyegaran 15 detik selagi
     drawer edit terbuka supaya baris hidupnya tidak membeku. */
  const zoneList = useQuery({
    queryKey: ["zones"],
    queryFn: () => apiList<Zone>("/api/zones"),
    /* Mode buat ikut menyegar (putaran 298): penilaian nama
       duplikat membaca daftar yang sama. */
    refetchInterval: 15_000,
  });
  const live = edit ? (zoneList.data?.items ?? []).find((zn) => zn.id === edit.id) ?? null : null;
  const watchedName = watch("name");
  const nameOwner = edit ? edit.owner_id : me.id;
  /* Keunikan nama dinilai lewat pencarian server q
     (putaran 304, pola F303-3 Authorize): daftar zone
     terplafon MASTER_LIST_MAX, jadi ganti nama lama tertahan
     sebagai belum terverifikasi walau server bisa
     menjawabnya. Kunci nama ternormalisasi ("_" menjadi
     spasi), jadi istilah cari adalah token terpanjang kunci
     itu: baris sekunci sama selalu memuat token itu apa
     adanya, termasuk baris warisan ber-underscore, dan
     kecocokannya dinilai ulang per kunci di sini. Hasil q
     yang ikut terpotong tetap belum terverifikasi. */
  const watchedKey = zoneNameKey(watchedName);
  const nameChanged = !edit || watchedKey !== zoneNameKey(edit.name);
  const searchToken = watchedKey.split(" ").sort((a, b) => b.length - a.length)[0] ?? "";
  const nameCheck = useServerNameCheck<Zone>({
    queryKey: ["zones", "name-check"],
    term: searchToken,
    enabled: nameChanged && watchedKey !== ""
      && !/[\u0000-\u001f\u007f]/.test(watchedName)
      && withinCodePoints(100)(watchedName.trim()),
    queryFn: (term) => apiList<Zone>(`/api/zones${qs({ q: term })}`),
    matches: (zn) => zn.id !== edit?.id && zn.owner_id === nameOwner
      && zoneNameKey(zn.name) === watchedKey,
  });
  const nameError = watchedKey !== ""
    && (nameCheck.taken || (zoneList.isSuccess
      && (zoneList.data?.items ?? []).some((zn) => zn.id !== edit?.id
        && zn.owner_id === nameOwner
        && zoneNameKey(zn.name) === watchedKey)))
    ? "A zone with this name already exists. Choose another name."
    : undefined;
  /* Katalog penjaga yang gagal tidak terbaca nol: nama baru
     tertahan sampai keunikannya terverifikasi (putaran 282).
     Daftar utuh tanpa duplikat atau hasil q utuh tanpa
     kecocokan sekunci sama-sama membuktikan nama bebas
     (putaran 304); daftar yang masih dimuat sekelas gagal
     dimuat selama pemeriksaan q belum menjawab untuk nama
     kini (putaran 292). */
  const nameVerifiedFree = (zoneList.isSuccess && !zoneList.data?.truncated)
    || nameCheck.verifiedFree;
  const guardBlock = !nameChanged || watchedKey === "" || nameError || nameVerifiedFree
    ? undefined
    : nameCheck.isError
      ? "Zone name uniqueness could not be verified. Retry loading it first."
      : nameCheck.truncated
        ? "Zone name uniqueness could not be verified yet: too many zones match this name search."
        : nameCheck.checkable
          ? "Zone name uniqueness is still being checked, so it could not be verified yet."
          : zoneList.isPending
            ? "The zone list is still loading, so name uniqueness could not be verified yet."
            : zoneList.isError
              ? "The zone list failed to load, so name uniqueness could not be verified. Retry loading it first."
              : zoneList.data?.truncated
                ? `The zone list is incomplete (first ${nf.format(zoneList.data.items.length)} of ${nf.format(zoneList.data.total ?? 0)} loaded), so name uniqueness could not be verified.`
                : undefined;
  /* Baris edit yang hilang dari daftar penuh (dihapus dari
     tempat lain selagi drawer terbuka) dinyatakan dan menahan
     simpan: bentuk lama PATCH baris yang sudah tidak ada dan
     berakhir galat umum di kaki drawer, tanpa banner konflik
     karena baris hidupnya kosong (putaran 294, pola dialog
     hapus putaran 290). Daftar terpotong tidak menilai hilang:
     baris di luar potongan memang tidak terlihat. */
  const editGone = !!edit && zoneList.isSuccess && !zoneList.data?.truncated && !live;
  const goneBlock = editGone
    ? "This zone no longer appears in the list. Close this drawer and check the list again."
    : undefined;
  const zoneBlocked = goneBlock ?? nameError ?? guardBlock;
  /* Sebab kaki hanya penahan yang belum tampil di mana pun
     (putaran 588, pola ONU type putaran 587): duplikat nama
     sudah tampil sebagai galat isian nama dan baris hilang
     sebagai banner, mengulangnya di kaki drawer
     menduplikasi kalimat yang sama. Penahan Save tetap
     zoneBlocked penuh. */
  const footerBlock = guardBlock;
  /* Dirty dinilai dari body PATCH efektif, bukan teks mentah
     RHF: nilai kanonis-sama (nama ber-underscore/spasi tepi,
     koordinat ber-nol belakang) lama menyalakan Save untuk
     simpan tanpa perubahan yang tertutup seolah tersimpan
     (putaran 282, pola F281-22). Parse gagal jatuh ke dirty
     mentah supaya Save tetap bisa menampilkan galat isiannya. */
  const effectiveDirty = (() => {
    if (!edit) return formState.isDirty;
    const parsed = zoneSchema.safeParse(watch());
    return parsed.success ? Object.keys(buildBody(parsed.data)).length > 0 : formState.isDirty;
  })();
  /* Konflik suntingan bersamaan (putaran 288): field dalam
     payload efektif yang juga berubah di server sejak drawer
     dibuka dinyatakan, bukan ditimpa diam-diam. Nama dinilai
     kanonis seperti perbandingan PATCH-nya. */
  const zoneStr = (zn: Zone) => ({
    name: zn.name.replace(/_/g, " ").split(/\s+/).filter(Boolean).join(" "),
    external_id: zn.external_id ?? "",
    latitude: zn.latitude != null ? String(zn.latitude) : "",
    longitude: zn.longitude != null ? String(zn.longitude) : "",
  });
  const conflict = (() => {
    if (!edit || !live) return false;
    const parsed = zoneSchema.safeParse(watch());
    if (!parsed.success) return false;
    const v = parsed.data;
    const payloadKeys = Object.keys(buildBody(v));
    const numStr = (n: number | null) => (n === null ? "" : String(n));
    return snapshotConflict(zoneStr(edit), {
      name: v.name.replace(/_/g, " ").split(/\s+/).filter(Boolean).join(" "),
      external_id: v.external_id.trim(),
      latitude: numStr(decNum(v.latitude)), longitude: numStr(decNum(v.longitude)),
    }, zoneStr(live), (k) => payloadKeys.includes(k));
  })();

  return (
    <Drawer
      title={edit ? `Edit ${editLabel ?? edit.name}` : "Add zone"}
      onClose={onClose}
      dirty={effectiveDirty}
      disabled={(edit ? !effectiveDirty : false) || !!zoneBlocked}
      disabledReason={footerBlock}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
      {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This zone no longer appears in the list. It may have been deleted while you were editing; close this drawer and check the list again.</NoticeBanner>}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This zone changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
      <Field label="Name" required error={formState.errors.name?.message ?? nameError}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" placeholder="Example: Wonogiri" {...register("name")} />
      </Field>
      <Field label="External ID" error={formState.errors.external_id?.message}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: WNG" {...register("external_id")} /></Field>
      {/* Latitude/Longitude tetap dua kolom di mobile seperti
        drawer Splitter (putaran 468): pasangan pendek bertumpuk
        satu kolom lama menambah 82px tanpa alasan lebar. */}
      <div className={formGrid2Always}>
        <Field label="Latitude" error={formState.errors.latitude?.message}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="decimal" placeholder="Example: -6.200000" {...register("latitude")} /></Field>
        <Field label="Longitude" error={formState.errors.longitude?.message}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="decimal" placeholder="Example: 106.816660" {...register("longitude")} /></Field>
      </div>
    </Drawer>
  );
}
