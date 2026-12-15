/** Settings -> ONU Types (PRD 3.4.10). Katalog global: Superadmin kelola, peran lain baca saja. */
import { Cpu, MagnifyingGlass, Plus } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { useSearchParams } from "react-router";
import * as z from "zod";
import { cliTokenName, liveRowById, snapshotConflict, withinCodePoints } from "../../lib/formSchemas";
import { useServerNameCheck } from "../../lib/nameCheck";
import { CheckField, Confirm, Drawer, Field, MetaSegments, MobileCard, MobileCardHead, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, checkboxClass, dashSr, filterInput, filterLabel, focusFirstVisible, input, monoInput, rowActions, toolbarRow, monoRight, blockBreak } from "../../components/crud";
import { MasterListNote, NoticeBanner, PageTitle, nf, onuTypeNameOf as typeNameOf, pluralUnit, roleIs } from "../../components/data";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { ActivePill } from "../../components/ui/StatusBadge";
import { api, apiList, qs, type OnuType } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { shouldAutoFocus } from "../../lib/desktopFocus";

const PON_TYPES = [
  ["gpon", "GPON"], ["epon", "EPON"], ["xgpon", "XG-PON"], ["xgspon", "XGS-PON"],
] as const;
const CAPABILITIES = [
  ["bridging", "Bridging"], ["bridging_routing", "Bridging + Routing"],
] as const;
/* Nilai enum dinilai hasil trim dan tanpa peka huruf: nilai
   kosong/spasi-saja (baris warisan) lama tampil kosong polos di
   sel PON Type dan Capability desktop serta segmen kartu mobile,
   dan nilai bertepi spasi atau berhuruf besar lolos mentah
   melewati peta labelnya. Kini yang kosong dinyatakan Unknown
   dan yang dikenal tampil label kanoniknya (putaran 650). */
const label = (pairs: readonly (readonly [string, string])[], v: string) => {
  const clean = v.trim();
  return pairs.find(([k]) => k === clean.toLowerCase())?.[1] ?? (clean || "Unknown");
};
/* Nama tipe lewat helper bersama onuTypeNameOf
   (components/data, putaran 636 dan 640). */

// Angka wajib: kosong harus "Wajib diisi", bukan 0 diam-diam (coerce "" -> 0
// membuat port yang dikosongkan tersimpan 0 tanpa pesan).
/* Nilai tersimpan persis lewat apa adanya: port warisan di
   atas 32 atau enum di luar daftar lama mengunci seluruh
   drawer, padahal PATCH backend hanya menilai field terkirim
   dan nilai tak berubah tidak terkirim (putaran 282). */
const intIn = (min: number, max: number, stored?: string) =>
  z.string().min(1, "Required")
    .refine((v) => v === stored || /^\d+$/.test(v.trim()), "Must be a whole number")
    .refine((v) => v === stored || Number(v) >= min, `Minimum ${min}`)
    .refine((v) => v === stored || Number(v) <= max, `Maximum ${max}`);
const enumOrStored = (values: readonly string[], stored?: string) =>
  z.string().refine((v) => v === stored || values.includes(v), "Select a valid value");
/* Akhiran "-" adalah fragmen nama terpotong wrap perangkat:
   clean_onu_type_name backend menolaknya karena perintah
   `onu N type FIBERHOME-` gagal di perangkat (putaran 270).
   Pengecualian satu-satunya: nama fragmen yang sudah tersimpan
   (mis. FIBERHOME- hasil adopsi lama) tetap sah selama tidak
   diubah, dan payload-nya tidak mengirim nama itu (lihat save
   di bawah) supaya port dan status tipenya tetap bisa disunting;
   tanpa pengecualian ini tipe fragmen terkunci total karena
   ganti namanya juga tertahan selama masih dipakai ONU
   (putaran 274). */
const makeSchema = (edit?: OnuType | null) => z.object({
  pon_type: enumOrStored(["gpon", "epon", "xgpon", "xgspon"], edit?.pon_type),
  /* Nama katalog hasil sinkron perangkat disimpan get_or_create_onu_type
     sampai 100 karakter tanpa gerbang pola token, jadi nama tersimpan
     51-100 karakter atau berkarakter di luar token CLI mengunci seluruh
     suntingan tipe itu di gerbang 50/pola ini; nama tersimpan persis
     lewat apa adanya dan tidak dikirim saat tak berubah (putaran 278,
     pola Speed Profile 276). */
  name: cliTokenName(50, { rejectTrailingHyphen: true, allowTrailingHyphenFor: edit?.name, allowStoredFor: edit?.name }),
  eth_ports: intIn(0, 32, edit ? String(edit.eth_ports) : undefined),
  wifi_ssids: intIn(0, 32, edit ? String(edit.wifi_ssids) : undefined),
  voip_ports: intIn(0, 32, edit ? String(edit.voip_ports) : undefined),
  catv: z.boolean(),
  capability: enumOrStored(["bridging", "bridging_routing"], edit?.capability),
  allow_custom_profiles: z.boolean(),
  is_active: z.boolean(),
});
type Form = z.input<ReturnType<typeof makeSchema>>;

function OnuTypeDrawer({ edit, presetCount, onClose }: { edit: OnuType | null; presetCount: number; onClose: () => void }) {
  const qc = useQueryClient();
  const schema = makeSchema(edit);
  const { register, handleSubmit, watch, formState } = useForm<Form>({
    resolver: zodResolver(schema),
    mode: "onTouched",
    defaultValues: {
      pon_type: (edit?.pon_type ?? "gpon") as Form["pon_type"],
      name: edit?.name ?? "",
      eth_ports: String(edit?.eth_ports ?? 1),
      wifi_ssids: String(edit?.wifi_ssids ?? 0),
      voip_ports: String(edit?.voip_ports ?? 0),
      catv: edit?.catv ?? false,
      capability: (edit?.capability ?? "bridging") as Form["capability"],
      allow_custom_profiles: edit?.allow_custom_profiles ?? false,
      is_active: edit?.is_active ?? true,
    },
  });
  const buildBody = (f: Form) => {
      const v = schema.parse(f);
      const full: Record<string, unknown> = { ...v, eth_ports: Number(v.eth_ports), wifi_ssids: Number(v.wifi_ssids), voip_ports: Number(v.voip_ports) };
      /* PATCH hanya field yang berubah (OnuTypeUpdate PatchModel):
         kiriman penuh lama menilai ulang nilai tersimpan warisan
         (nama fragmen berakhir "-" ditolak clean_onu_type_name,
         nama sinkron 51-100 karakter ditolak batas 50) menjadi 422
         pengunci suntingan port/status, dan menimpa suntingan
         bersamaan dengan nilai basi (putaran 274/278). */
      const json: Record<string, unknown> = edit ? {} : full;
      if (edit) {
        if (full.pon_type !== edit.pon_type) json.pon_type = full.pon_type;
        if (full.name !== edit.name) json.name = full.name;
        if (full.eth_ports !== edit.eth_ports) json.eth_ports = full.eth_ports;
        if (full.wifi_ssids !== edit.wifi_ssids) json.wifi_ssids = full.wifi_ssids;
        if (full.voip_ports !== edit.voip_ports) json.voip_ports = full.voip_ports;
        if (full.catv !== edit.catv) json.catv = full.catv;
        if (full.capability !== edit.capability) json.capability = full.capability;
        if (full.allow_custom_profiles !== edit.allow_custom_profiles) json.allow_custom_profiles = full.allow_custom_profiles;
        if (full.is_active !== edit.is_active) json.is_active = full.is_active;
      }
      return json;
  };
  const save = useMutation({
    mutationFn: (f: Form) => {
      const json = buildBody(f);
      return edit
        ? api<OnuType>(`/api/onu-types/${edit.id}`, { method: "PATCH", json })
        : api<OnuType>("/api/onu-types", { method: "POST", json });
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["onu-types"] }); onClose(); },
  });
  /* Galat simpan lama dibersihkan saat isian berubah (pola
     drawer profil TR-069 putaran 125, putaran 128). */
  const saveRef = useRef(save);
  saveRef.current = save;
  useEffect(() => {
    const sub = watch(() => { if (saveRef.current.isError) saveRef.current.reset(); });
    return () => sub.unsubscribe();
  }, [watch]);
  /* Ganti nama tipe yang masih dipakai ONU ditolak backend (nama
     katalog adalah kunci pencocokan sinkron device; perubahan
     huruf besar/kecil saja tetap sah). Simpan lama mengirimnya
     menjadi konflik umum (putaran 266). Pemakaian preset terbaca
     dari daftar preset yang sama dengan halaman Splitters:
     backend menolak ganti nama dan penonaktifan tipe yang masih
     dirujuk preset, jadi keduanya tertahan di sini juga; preset
     milik pemilik lain di luar daftar terlihat tetap dijaga
     backend (putaran 268). */
  /* Katalog nama penuh tanpa filter pencarian halaman, juga
     sumber baris hidup drawer ini: hitungan pemakaian dan
     konflik suntingan bersamaan dinilai dari baris server
     kini, bukan snapshot saat drawer dibuka. Tipe katalog
     bisa berubah dari sinkron perangkat selagi drawer
     terbuka, dan PATCH field berubah menimpa field yang sama
     tanpa dinyatakan (putaran 288, pola konflik profil
     TR-069 putaran 285). Penyegaran 15 detik selagi drawer
     edit terbuka supaya baris hidupnya tidak membeku. */
  const catalog = useQuery({
    queryKey: ["onu-types", "catalog-names"],
    queryFn: () => apiList<OnuType>("/api/onu-types"),
    /* Mode buat ikut menyegar (putaran 298): penilaian nama
       duplikat membaca katalog yang sama. */
    refetchInterval: 15_000,
  });
  const live = edit ? (catalog.data?.items ?? []).find((t) => t.id === edit.id) ?? null : null;
  const liveOnuCount = live?.onu_count ?? edit?.onu_count ?? 0;
  const livePresetCount = live?.preset_count ?? presetCount;
  const renamed = !!edit && watch("name").trim().toLowerCase() !== edit.name.toLowerCase();
  /* Vonis pemakaian positif hanya dari baris hidup terbaca:
     snapshot di atas 0 saat baris hidup belum terbaca lama
     dinyatakan sebagai pemakaian kini (dengan panduan
     "Update those presets first") dan membeku selamanya
     untuk tipe di luar plafon katalog (putaran 314, cermin
     F312-2 arah sebaliknya); penahan belum terverifikasi di
     bawah yang menjawab keadaan itu. */
  const renameBlock = edit && renamed && live && liveOnuCount > 0
    ? `This type is used by ${nf.format(liveOnuCount)} ${pluralUnit("ONU", liveOnuCount)} and cannot be renamed; the type name follows the type reported by the device.`
    : edit && renamed && live && livePresetCount > 0
      ? `This type is used by ${nf.format(livePresetCount)} ${pluralUnit("preset", livePresetCount)} and cannot be renamed. Update those presets first.`
      : undefined;
  const deactivateBlock = edit && edit.is_active && !watch("is_active") && live && livePresetCount > 0
    ? `This type is used by ${nf.format(livePresetCount)} ${pluralUnit("preset", livePresetCount)} and cannot be disabled. Update those presets first.`
    : undefined;
  /* Penonaktifan menilai preset_count baris hidup: snapshot
     0 preset tidak terverifikasi saat katalog belum
     termuat/gagal/terpotong dan baris hidup belum terbaca
     (putaran 300). Baris hidup yang terbaca di katalog
     terpotong tetap terverifikasi dari preset_count-nya. */
  const deactivating = !!edit && edit.is_active && !watch("is_active");
  const deactivateUnverifiedBlock = deactivating && !live
    && (catalog.isPending || catalog.isError || !!catalog.data?.truncated)
    ? catalog.isPending
      ? "The type catalog is still loading, so preset usage could not be verified yet before disabling this type."
      : catalog.isError
        ? "The type catalog failed to load, so preset usage could not be verified before disabling this type. Retry loading it first."
        : `The type catalog is incomplete (first ${nf.format(catalog.data?.items.length ?? 0)} of ${nf.format(catalog.data?.total ?? 0)} loaded), so preset usage could not be verified before disabling this type.`
    : undefined;
  /* Ganti nama menilai hitungan pemakaian yang sama dari
     baris hidup: snapshot 0 ONU/preset tidak terverifikasi
     saat katalog belum termuat/gagal/terpotong dan baris
     hidup belum terbaca, jadi ganti nama tertahan seperti
     penonaktifan di atas, bukan lolos menjadi penolakan
     backend umum (putaran 312). */
  const renameUnverifiedBlock = renamed && !live
    && (catalog.isPending || catalog.isError || !!catalog.data?.truncated)
    ? catalog.isPending
      ? "The type catalog is still loading, so ONU and preset usage could not be verified yet before renaming this type."
      : catalog.isError
        ? "The type catalog failed to load, so ONU and preset usage could not be verified before renaming this type. Retry loading it first."
        : `The type catalog is incomplete (first ${nf.format(catalog.data?.items.length ?? 0)} of ${nf.format(catalog.data?.total ?? 0)} loaded), so ONU and preset usage could not be verified before renaming this type.`
    : undefined;
  /* Nama katalog unik global (huruf kecil): duplikat lama
     terkirim menjadi konflik umum di kaki drawer. Katalog
     penuh terbaca tanpa filter pencarian halaman, jadi
     duplikatnya tertahan di isian nama (putaran 270).
     Keunikannya kini dinilai juga lewat pencarian server q
     (putaran 304, pola F303-3 Authorize): katalog terplafon
     MASTER_LIST_MAX, jadi nama di luar baris termuat lama
     menahan simpan sebagai belum terverifikasi walau server
     bisa menjawabnya. q menyaring nama katalog global yang
     sama dengan keunikannya, jadi kecocokan persis selalu
     ikut bila ada; hasil q yang ikut terpotong tetap belum
     terverifikasi. */
  const watchedName = watch("name").trim();
  const nameCheck = useServerNameCheck<OnuType>({
    queryKey: ["onu-types", "name-check"],
    term: watchedName,
    enabled: (!edit || renamed) && !/[\u0000-\u001f\u007f]/.test(watchedName)
      && withinCodePoints(100)(watchedName),
    queryFn: (term) => apiList<OnuType>(`/api/onu-types${qs({ q: term })}`),
    matches: (t) => t.id !== edit?.id
      && t.name.toLowerCase() === watchedName.toLowerCase(),
  });
  const duplicateBlock = watchedName !== ""
    && (nameCheck.taken || (catalog.isSuccess
      && (catalog.data?.items ?? []).some((t) => t.id !== edit?.id
        && t.name.toLowerCase() === watchedName.toLowerCase())))
    ? "An ONU type with this name already exists. Choose another name."
    : undefined;
  /* Nama baru tertahan sampai keunikannya terverifikasi
     (putaran 272): katalog utuh tanpa duplikat atau hasil q
     utuh tanpa kecocokan persis sama-sama membuktikan nama
     bebas (putaran 304). Pemakaian preset kini datang
     bersama baris tipe (preset_count backend, putaran 284),
     jadi tidak ada lagi keadaan belum terverifikasi dari
     daftar preset terpisah. Katalog yang masih dimuat
     sekelas gagal dimuat selama pemeriksaan q belum
     menjawab untuk nama kini (putaran 292). */
  const nameVerifiedFree = (catalog.isSuccess && !catalog.data?.truncated)
    || nameCheck.verifiedFree;
  const guardBlock = !(!edit || renamed) || watchedName === "" || duplicateBlock || nameVerifiedFree
    ? undefined
    : nameCheck.isError
      ? "Type name uniqueness could not be verified. Retry loading it first."
      : nameCheck.truncated
        ? "Type name uniqueness could not be verified yet: too many ONU types match this name search."
        : nameCheck.checkable
          ? "Type name uniqueness is still being checked, so it could not be verified yet."
          : catalog.isPending
            ? "The type name catalog is still loading, so name uniqueness could not be verified yet."
            : catalog.isError
              ? "The type name catalog failed to load, so name uniqueness could not be verified. Retry loading it first."
              : catalog.data?.truncated
                ? `The type name catalog is incomplete (first ${nf.format(catalog.data.items.length)} of ${nf.format(catalog.data.total ?? 0)} loaded), so name uniqueness could not be verified.`
                : undefined;
  /* Baris edit yang hilang dari katalog penuh (dihapus dari
     tempat lain selagi drawer terbuka) dinyatakan dan menahan
     simpan: bentuk lama jatuh ke hitungan snapshot edit dan
     PATCH baris yang sudah tidak ada berakhir galat umum di
     kaki drawer, tanpa banner konflik karena baris hidupnya
     kosong (putaran 294, pola dialog hapus putaran 290).
     Katalog terpotong tidak menilai hilang: baris di luar
     potongan memang tidak terlihat. */
  const editGone = !!edit && catalog.isSuccess && !catalog.data?.truncated && !live;
  const goneBlock = editGone
    ? "This ONU type no longer appears in the list. Close this drawer and check the list again."
    : undefined;
  const drawerBlock = goneBlock ?? renameBlock ?? renameUnverifiedBlock ?? duplicateBlock ?? deactivateBlock ?? deactivateUnverifiedBlock ?? guardBlock;
  /* Sebab kaki drawer tidak mengulang kalimat yang sudah tampil
     sebagai galat isian nama (duplikat dan ganti nama terhalang):
     kalimat yang sama lama tampil merah di bawah isian dan lagi
     sebagai sebab penahan Save, dan baris kaki tambahannya di
     mobile membungkus dua baris sehingga dialog tumbuh dan baris
     Active terdorong ke bawah lipatan (terukur live putaran 587
     drawer Add nama duplikat 390x844, pola nota ganda putaran
     585/586). Baris hilang juga sudah banner di atas formulir,
     jadi goneBlock ikut dibuang dari kaki (putaran 596, pola
     drawer Settings lain putaran 588 sampai 590). Penahan
     Save-nya tetap drawerBlock penuh; sebab kaki tinggal untuk
     penahan yang belum tampil di mana pun (belum terverifikasi,
     penonaktifan, keunikan belum terverifikasi). */
  const footerBlock = renameUnverifiedBlock ?? deactivateBlock ?? deactivateUnverifiedBlock ?? guardBlock;
  /* Dirty dinilai dari body PATCH efektif, bukan teks mentah
     RHF: nilai kanonis-sama (angka ber-nol depan, nama
     ber-spasi tepi) lama menyalakan Save untuk simpan tanpa
     perubahan yang tertutup seolah tersimpan (putaran 282,
     pola F281-22). Parse gagal jatuh ke dirty mentah supaya
     Save tetap bisa menampilkan galat isiannya. */
  const effectiveDirty = (() => {
    if (!edit) return formState.isDirty;
    const parsed = schema.safeParse(watch());
    return parsed.success ? Object.keys(buildBody(parsed.data)).length > 0 : formState.isDirty;
  })();
  /* Konflik suntingan bersamaan (putaran 288): field dalam
     payload efektif yang juga berubah di server sejak drawer
     dibuka dinyatakan, bukan ditimpa diam-diam. */
  const typeStr = (t: OnuType) => ({
    pon_type: t.pon_type, name: t.name,
    eth_ports: String(t.eth_ports), wifi_ssids: String(t.wifi_ssids), voip_ports: String(t.voip_ports),
    catv: String(t.catv), capability: t.capability,
    allow_custom_profiles: String(t.allow_custom_profiles), is_active: String(t.is_active),
  });
  const conflict = (() => {
    if (!edit || !live) return false;
    const parsed = schema.safeParse(watch());
    if (!parsed.success) return false;
    const v = parsed.data;
    const payloadKeys = Object.keys(buildBody(v));
    return snapshotConflict(typeStr(edit), {
      pon_type: v.pon_type, name: v.name,
      eth_ports: String(Number(v.eth_ports)), wifi_ssids: String(Number(v.wifi_ssids)), voip_ports: String(Number(v.voip_ports)),
      catv: String(v.catv), capability: v.capability,
      allow_custom_profiles: String(v.allow_custom_profiles), is_active: String(v.is_active),
    }, typeStr(live), (k) => payloadKeys.includes(k));
  })();

  return (
    <Drawer
      title={edit ? `Edit ${typeNameOf(edit)}` : "Add ONU type"}
      onClose={onClose}
      dirty={effectiveDirty}
      disabled={(edit ? !effectiveDirty : false) || !!drawerBlock}
      disabledReason={footerBlock}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
      {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This ONU type no longer appears in the list. It may have been deleted while you were editing; close this drawer and check the list again.</NoticeBanner>}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This ONU type changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
      <Field label="PON Type" error={formState.errors.pon_type?.message}>
        <select className={input} {...register("pon_type")}>
          {/* Nilai tersimpan di luar enum tampil apa adanya sebagai
              opsi cadangan dengan galat enum terhubung ke isiannya:
              select polos mengaku GPON dan penolakan zod tidak
              terlihat (putaran 262, pola tab VLAN putaran 259). */}
          {!PON_TYPES.some(([v]) => v === watch("pon_type")) && (
            <option value={watch("pon_type")}>{watch("pon_type")} (saved)</option>
          )}
          {PON_TYPES.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
        </select>
      </Field>
      <Field label="ONU Type Name (same as the name on the OLT)" required error={formState.errors.name?.message ?? renameBlock ?? duplicateBlock}>
        <input className={monoInput} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: F609" {...register("name")} />
      </Field>
      {/* gap-x-4 seperti grid form lain (Authorize, drawer
          Splitters, putaran 108). Tiga kolom dipertahankan di
          mobile (putaran 467): bertumpuk satu kolom lama membuat
          tiga isian angka pendek selebar 342px setinggi 246px,
          sehingga Capability dan tiga kotak centang di bawahnya
          jatuh di bawah lipatan drawer 390x844 dan harus digulir.
          min-h label hanya di bawah 360px (putaran 535): pada
          360-430px ketiga label terukur satu baris 18px di kolom
          93-117px, jadi min-h-10 lama membuang 22px dan baris
          Active drawer Edit (footer beralasan Save mati) hanya
          4px terlihat di atas footer pada 390x844; di bawah
          360px label memang membungkus dan min-h menyelaraskan
          ketiga isian. Margin bawah grid dipadatkan mobile
          14px menjadi 8px untuk alasan yang sama. */}
      {/* inputMode numeric eksplisit setoken isian port
          Authorize: type=number saja tidak selalu membuka pad
          angka di semua papan ketik ponsel (putaran 154). */}
      <div className="grid grid-cols-3 gap-x-4 max-md:[&>div]:mb-2 max-[359px]:[&_label]:min-h-10">
        <Field label="Ethernet Ports" required error={formState.errors.eth_ports?.message}><input className={monoInput} type="number" min={0} max={32} inputMode="numeric" {...register("eth_ports")} /></Field>
        <Field label="WiFi SSIDs" required error={formState.errors.wifi_ssids?.message}><input className={monoInput} type="number" min={0} max={32} inputMode="numeric" {...register("wifi_ssids")} /></Field>
        <Field label="VoIP Ports" required error={formState.errors.voip_ports?.message}><input className={monoInput} type="number" min={0} max={32} inputMode="numeric" {...register("voip_ports")} /></Field>
      </div>
      <Field label="Capability" error={formState.errors.capability?.message}>
        <select className={input} {...register("capability")}>
          {!CAPABILITIES.some(([v]) => v === watch("capability")) && (
            <option value={watch("capability")}>{watch("capability")} (saved)</option>
          )}
          {CAPABILITIES.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
        </select>
      </Field>
      {/* Tiga baris centang dipadatkan khusus mobile (putaran
          535): target tetap 40px dan celah antar baris 2px,
          menghemat 20px dari pitch 50px bawaan CheckField.
          Bersama label angka di atas, Active naik 48px dari
          y683 (4px terlihat, pusatnya tertutup footer) menjadi
          sekitar y635 dengan dasar 675px, utuh di atas batas
          area gulir 687px pada drawer Edit 390x844. Desktop
          tetap pitch bawaan 50px. */}
      <div className="max-md:[&>div]:mb-0.5 max-md:[&_label]:min-h-10">
        <CheckField label="CATV">
          <input type="checkbox" className={checkboxClass} {...register("catv")} />
        </CheckField>
        <CheckField label="Allow custom profiles">
          <input type="checkbox" className={checkboxClass} {...register("allow_custom_profiles")} />
        </CheckField>
        <CheckField label="Active">
          <input type="checkbox" className={checkboxClass} {...register("is_active")} />
        </CheckField>
      </div>
    </Drawer>
  );
}

export function OnuTypes() {
  const { me } = useAuth();
  const qc = useQueryClient();
  const canWrite = roleIs(me.role, "superadmin");
  const [params, setParams] = useSearchParams();
  /* q pencarian server hidup di alamat seperti pon: refresh
     dan deep-link lama membuangnya (putaran 282). Sanitasi
     cermin backend: kontrol dibuang, jepit 200 code point. */
  const rawQ = params.get("q") ?? "";
  const q = [...rawQ].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 200).join("");
  /* Parameter pon tak sah jatuh ke kosong seperti sanitasi
     category Logs: pon=xyz lama menyaring daftar jadi kosong
     sementara select mengaku "All PON Types" (putaran 258). */
  const rawPon = params.get("pon") ?? "";
  const pon = PON_TYPES.some(([v]) => v === rawPon) ? rawPon : "";
  /* Parameter tak sah dibuang dari alamat, bukan hanya disanitasi
     diam-diam: sanitasi saja menyisakan alamat yang mengaku
     tersaring pon=xyz padahal daftar tampil tanpa filter itu,
     dan alamat yang dibagikan ulang menyesatkan penerima
     berikutnya (putaran 264, pola Logs putaran 132). */
  /* Halaman ikut hidup di alamat {pon, q, page} seperti daftar
     OLT (putaran 282): refresh lama mengembalikan ke halaman 1
     walau saringannya bertahan (putaran 284). Ganti saringan
     membuang parameter page. */
  const rawPage = Number(params.get("page"));
  const page = Number.isFinite(rawPage) && rawPage >= 1 ? Math.min(10000, Math.floor(rawPage)) : 1;
  /* Alamat dibangun ulang dari whitelist {pon, q, page} saja:
     kunci asing dan duplikat ikut dibuang supaya alamat tidak
     mengaku saringan yang tidak diterapkan halaman
     (putaran 276, pola Graph Data putaran 275). */
  const paramsRef = useRef(params);
  paramsRef.current = params;
  useEffect(() => {
    const clean = new URLSearchParams();
    if (pon !== "") clean.set("pon", pon);
    if (q !== "") clean.set("q", q);
    if (params.get("page") !== null) clean.set("page", String(page));
    if (clean.toString() !== params.toString()) setParams(clean, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  const setPon = (v: string) => {
    const p = new URLSearchParams(paramsRef.current);
    if (v) p.set("pon", v); else p.delete("pon");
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
  const [drawer, setDrawer] = useState<{ edit: OnuType | null } | null>(null);
  const [del, setDel] = useState<OnuType | null>(null);

  // Kotak cari controlled + debounce 300ms seperti Configured:
  // pencarian ini menyaring di server, jadi tiap ketikan tanpa
  // debounce adalah satu permintaan API.
  const [searchText, setSearchText] = useState(q);
  useEffect(() => { setSearchText(q); }, [q]);
  useEffect(() => {
    if (searchText === q) return;
    const t = setTimeout(() => setQ(searchText), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchText]);

  const types = useQuery({
    placeholderData: keepPreviousData,
    /* Filter PON server sejak putaran 302: pon_type dinilai
       backend (nilai asing 422), jadi tipe di luar plafon
       daftar tanpa saringan tetap ketemu dan totalnya menilai
       himpunan tersaring. */
    queryKey: ["onu-types", q, pon],
    queryFn: () => apiList<OnuType>(`/api/onu-types${qs({ q, pon_type: pon })}`),
    /* Dialog hapus menilai baris hidup (putaran 290): daftar
       disegarkan selagi dialognya terbuka, pola drawer edit
       putaran 288. */
    refetchInterval: del ? 15_000 : false,
  });
  /* Vonis hilang dialog hapus dinilai dari katalog tanpa
     filter pencarian (putaran 300): daftar types tersaring q
     server, jadi baris yang berganti nama keluar saringan
     lama terbaca terhapus. Katalog yang sama dengan drawer
     membawa onu_count/preset_count yang sama. */
  const delCatalog = useQuery({
    queryKey: ["onu-types", "catalog-names"],
    queryFn: () => apiList<OnuType>("/api/onu-types"),
    enabled: !!del,
    refetchInterval: del ? 15_000 : false,
  });
  /* Baris hidup dialog hapus: hitungan pemakaian dari potret
     klik lama mengaku bisa dihapus padahal ONU/preset baru
     menempel dari tab lain selagi dialog terbuka (putaran 290). */
  const delCatalogLive = del ? liveRowById(delCatalog.data?.items, del.id) : undefined;
  const delFilteredLive = del ? liveRowById(types.data?.items, del.id) : undefined;
  const delLive = delCatalogLive ?? delFilteredLive;
  const delGone = !!del && delCatalog.isSuccess && !delCatalog.data?.truncated && !delCatalogLive;
  const delShown = delLive ?? del;
  /* Pemakaian preset per tipe datang bersama baris tipe
     (preset_count backend, ter-scope pemilik sama seperti
     daftar preset lama; Superadmin global): backend menolak
     hapus, ganti nama, dan nonaktif tipe yang masih dirujuk
     preset, dan hitungan itu menahan aksinya di sini
     (putaran 268, kontrak putaran 284). */
  const presetCountOf = (t: OnuType) => t.preset_count;
  const deleteBlock = (t: OnuType): string | undefined =>
    t.onu_count > 0
      ? `Used by ${nf.format(t.onu_count)} ${pluralUnit("ONU", t.onu_count)}, cannot be deleted`
      : presetCountOf(t) > 0
        ? `Used by ${nf.format(presetCountOf(t))} ${pluralUnit("preset", presetCountOf(t))}, cannot be deleted`
        : undefined;
  const remove = useMutation({
    mutationFn: (t: OnuType) => api<void>(`/api/onu-types/${t.id}`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["onu-types"] }); setDel(null);
      requestAnimationFrame(() => focusFirstVisible("[data-add-onu-type]"));
    },
  });

  /* Baris tampil adalah hasil saringan server q + pon_type
     (putaran 302): saringan PON klien lama di atas daftar
     terplafon membuang tipe di luar baris termuat. */
  const rows = types.data?.items ?? [];

  // Katalog tipe tumbuh otomatis dari device dan bisa puluhan
  // baris: terpaginasi 20 per halaman seperti daftar settings lain
  // (Speed Profile, Splitter), halaman kembali ke 1 setiap filter
  // berubah. Tanpa ini daftar mobile-nya memuat semua kartu
  // sekaligus (5.112px pada probe putaran 68).
  const PAGE_SIZE = 20;
  /* Halaman hidup di alamat (di atas): ganti saringan membuang
     parameter page, jadi tidak ada reset lokal. */
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = rows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  /* Alamat disamakan ke halaman tampil (putaran 484, pola
     Daftar OLT putaran 300): tautan page=99 lama menampilkan
     halaman terakhir tetapi alamatnya tetap mengaku halaman
     99, dan sesudah baris terakhir halaman akhir terhapus
     alamatnya ikut basi. Placeholder adalah baris saringan
     sebelumnya, jadi vonis halamannya tidak menilai daftar
     kini. */
  useEffect(() => {
    if (types.isSuccess && !types.isPlaceholderData && page > pages) setPage(safePage);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [types.isSuccess, types.isPlaceholderData, page, pages]);

  const addButton = canWrite ? (
    <Button variant="fiber" data-add-onu-type aria-haspopup="dialog" aria-expanded={drawer !== null && drawer.edit === null} onClick={() => setDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add ONU type</Button>
  ) : null;
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. Pencarian/filter aktif
   * bukan keadaan kosong sungguhan: teks kosong menyatakan tidak ada
   * yang cocok dan tombol judul tetap tampil. */
  const filtering = q.trim() !== "" || pon !== "";
  /* Placeholder adalah baris filter sebelumnya: kosongnya bukan
     vonis katalog kosong untuk filter kini (putaran 318, pola
     footer teredup Configured). */
  const isEmpty = types.isSuccess && !types.isPlaceholderData && rows.length === 0 && !filtering;
  /* Satu handler Reset filter untuk toolbar dan keadaan kosong;
     teks isian ikut kosong lewat effect sinkron searchText. */
  const resetFilters = () => {
    /* Satu setParams untuk semua saringan: setQ("") lalu
       setPon("") lama masing-masing membangun alamat dari
       paramsRef yang sama, jadi panggilan kedua menimpa
       yang pertama dan q bertahan sesudah Reset (terbukti
       live desktop dan mobile, toolbar dan keadaan kosong,
       putaran 439). searchText ikut dikosongkan supaya
       debounce yang masih menunggu tidak menghidupkan q
       lama lagi. */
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
     (pola Logs putaran 502, User Management putaran 503). */
  const retryTypes = async () => {
    const r = await types.refetch();
    if (!r.isError) requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };

  return (
    <>
      <PageTitle title="ONU Types" icon={<Cpu size={16} aria-hidden />}
                 meta="ONU type catalog: Ethernet ports, WiFi SSIDs, VoIP ports, and capability.">
        {!isEmpty && addButton}
      </PageTitle>

      {/* items-end + label terlihat di atas select, pola Logs
          putaran 124 disapu putaran 136: select ber-aria-label
          saja tampil anonim sesudah dipilih. Celah baris
          bungkus 16px (gap-y-4, putaran 192) setoken bilah
          alat berlabel Logs. */}
      <div className={`${toolbarRow} items-end`}>
        {/* Batas q backend /onu-types 200 karakter (putaran 272). */}
        <SearchField value={searchText} onChange={setSearchText} maxLength={200}
                     placeholder="Search ONU types…" ariaLabel="Search ONU types…: Search ONU types by name" />
        {/* Nama select diawali label terlihat PON Type, pola Zone
            filter Splitters: "Filter by PON type" lama tidak
            diawali teks terlihatnya (putaran 360). */}
        <label className={`${filterLabel} w-full sm:w-auto`}>
          PON Type
          <select value={pon} onChange={(e) => setPon(e.target.value)} aria-label="PON Type filter"
                  className={filterInput}>
            <option value="">All PON Types</option>
            {PON_TYPES.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
          </select>
        </label>
        {/* Reset toolbar saat filter aktif dan hasil tidak kosong,
            pola Configured dan Unconfigured (putaran 122).
            Di bawah sm label PON Type selebar baris sehingga
            Reset turun ke baris sendiri di tepi kiri; bantalan
            px-4 tombol md lama menjorokkan teksnya 16px dari
            tepi isian dan kartu di atas-bawahnya, jadi bantalan
            mendatarnya dilepas di bawah sm (sapuan pola
            User Management putaran 466). Reset ikut tampil
            selagi muat awal atau placeholder kosong berjalan
            dan pada galat muat awal tanpa data (putaran 576,
            pola Users putaran 575): syarat lama hanya
            menampilkannya sesudah baris tiba, jadi baris Reset
            mobile 44px plus celah 16px muncul belakangan dan
            mendorong kartu pertama turun 60px saat data tiba
            (terukur q=a 390px skeleton y345, kartu y405),
            sedangkan galat awal tersaring hanya memegang Try
            Again tanpa jalan keluar satu klik dari filter
            aktif. Hasil kosong yang sudah tiba tetap hanya
            Reset empty state, tanpa duplikasi. */}
        {filtering && (rows.length > 0 || types.isPending
          || (types.isPlaceholderData && !types.isError && rows.length === 0)
          || (types.isError && !types.data)) && (
          <Button variant="quiet" className="max-sm:px-0" onClick={resetFilters}>Reset filters</Button>
        )}
      </div>

      <MasterListNote list={types.data} noun="ONU types" hint="Use search or the PON Type filter to narrow the list." className="mb-6" />

      <TableCard
        caption="ONU Type List"
        /* Baris bertombol aksi sm 40px hanya untuk superadmin:
           skeleton tall hanya saat baris aslinya memang setinggi
           itu (putaran 116). Kelas bar skeleton ikut diikat
           peran yang sama: rowClass tetap 62px lama menimpa
           tallRows kondisionalnya, jadi skeleton peran baca-saja
           tampil 20px per baris lebih tinggi dari baris aslinya
           (putaran 148). Pitch baca-saja 49px, bukan 47px: sel
           STATUS berisi TonePill 22px (teks 16 + bantalan 4 +
           border 2) yang lebih tinggi dari teks sel 20px,
           jadi 22 + bantalan sel 26 + garis baris 1 (putaran
           158, setoken bar baca-saja TR-069 45px). */
        tallRows={canWrite}
        /* Kartu mobile terukur live 195px peran tulis di semua
           lebar kartu 280-456px (putaran 559; hitungan lama
           196px putaran 156 membulatkan meta 19,5px per baris
           ke atas): bantalan+border 42 + kepala 22 + mt-2 +
           meta dua baris 39 + mt-1 + kapabilitas 19,5 +
           mt-4 + tombol 44 = 194,5px. Baca-saja tanpa blok
           aksi 60px menjadi 135px. Skeleton 196/136px lama
           melompat 1px per kartu (4px untuk empat kartu
           skeleton ponsel) saat data tiba. */
        skeletonRowClass={canWrite ? "h-[63px]" : "h-[45px]"}
        cardSkeletonHeight={canWrite ? 195 : 135}
        query={{ ...types, data: pageRows, refetch: retryTypes }}
        loadingText="Loading ONU types…"
        empty={filtering ? "No ONU types match these filters." : "No ONU types yet."}
        emptyIcon={filtering ? <MagnifyingGlass size={22} aria-hidden /> : <Cpu size={22} aria-hidden />}
        emptyAction={filtering
          ? <Button variant="fiber" onClick={resetFilters}>Reset filters</Button>
          : addButton ?? undefined}
        columns={[
          { label: "PON Type", className: "w-[9%] 2xl:w-[8%]" }, { label: "ONU Type", className: "w-[13%] 2xl:w-[20%]" },
          { label: "ONU", className: "w-[7%] text-right" },
          /* Ethernet 10% di lg (putaran 248): kepala satu kata
             "ETHERNET" 11px uppercase ber-tracking butuh ±65px
             teks + 28px bantalan sel = ±93px; 9% lama pada tabel
             lg ±944px hanya ±85px sehingga kepala rata kanan itu
             meluber ±8px melewati bantalan selnya ke arah kepala
             ONU. 10% memberi ±94px, ruangnya dari ONU Type yang
             namanya memang membungkus (13% di lg, 2xl tetap 20%);
             mulai xl tabel ±1180px membuat 9% = ±106px sudah di
             atas kebutuhan, jadi xl kembali 9% dan jumlah xl
             tetap 100%. */
          { label: "Ethernet", className: "w-[10%] text-right xl:w-[9%]" },
          { label: "WiFi", className: "w-[7%] text-right" }, { label: "VoIP", className: "w-[7%] text-right" },
          /* Kemampuan: "Bridging + Routing" satu baris mulai xl
             (14%, ruangnya dari Tipe ONU yang namanya membungkus);
             di bawah xl kolomnya tidak cukup lebar untuk nowrap
             pada layout tetap sehingga teks meluber ke sel Status,
             jadi di sana ia membungkus dua baris seperti nama. */
          { label: "CATV", className: "hidden w-[8%] text-center xl:table-cell" }, { label: "Capability", className: "w-[13%] xl:w-[14%] 2xl:w-[13%]" },
          { label: "Status", className: "w-[10%] text-center" },
          /* Aksi 16%: Ubah + Hapus sebaris seperti tabel settings lain.
             Di 2xl Aksi 11% (sekitar 150px, tetap di atas kebutuhan
             dua aksi sekitar 130px), Tipe PON 8%, Kemampuan 13%, dan
             ruangnya ke Tipe ONU 20%: tangkapan sesudah putaran 106
             pada 1600px membuktikan 17% masih kurang (nama
             ONU-type-eth-4-pots-2-catv-0 tetap patah sesudah "2-"),
             20% memberi ruang pakai sekitar 240px di atas kebutuhan
             mono 26 karakter sekitar 220px; jumlah xl dan 2xl
             sama-sama 100%. */
          { label: "Actions", className: "w-[16%] text-right 2xl:w-[11%]" },
        ]}
        card={(t: OnuType) => (
          <MobileCard key={t.id}>
            {/* Kepala kartu MobileCardHead bersama (putaran 234).
                Nama tipe panjang membungkus penuh, tidak dipotong
                elipsis: nama utuh adalah identitas katalognya. Mono
                seperti sel Tipe ONU desktop: nama tipe adalah kode
                model (F609, HG8145V5), sans mobile lama membuatnya
                terbaca nama orang (putaran 162). */}
            <MobileCardHead title={typeNameOf(t)} mono>
              <ActivePill active={t.is_active} />
            </MobileCardHead>
            {/* VoIP 0 dan tanpa CATV dinyatakan seperti kolom desktop
                (0 dan Tidak): segmen yang hilang terbaca belum
                diketahui, bukan memang nol/tidak ada. */}
            {/* Kata sans, angka mono per segmen: pembungkus mono lama
                ikut memono-kan label PON dan kata Eth/WiFi/VoIP,
                padahal kolom Tipe PON desktop sans (putaran 88). */}
            {/* Dua baris tetap seimbang (PON + ONU + Eth, lalu WiFi +
                VoIP + CATV): satu baris enam segmen patah tepat sebelum
                segmen terakhir pada hitungan ONU tiga digit sehingga
                pemisah membuka baris kedua (tangkapan putaran 94, kartu
                ALL-ONT "· tanpa CATV"). Pola baris tetap yang sama
                dengan meta kartu pengguna dan Daftar OLT Dashboard. */}
            <p className={cardMetaFirst}>
              <MetaSegments segments={[
                label(PON_TYPES, t.pon_type),
                <span className="whitespace-nowrap">ONU <span className="font-mono-num">{nf.format(t.onu_count)}</span></span>,
                /* Label utuh seperti kepala kolom Ethernet desktop
                   dan isian Ethernet Ports drawer: singkatan Eth
                   satu-satunya label kartu mobile yang disingkat
                   dari permukaan lain data yang sama. */
                <span className="whitespace-nowrap">Ethernet <span className="font-mono-num">{t.eth_ports}</span></span>,
              ]} />
              <MetaSegments segments={[
                <span className="whitespace-nowrap">WiFi <span className="font-mono-num">{t.wifi_ssids}</span></span>,
                <span className="whitespace-nowrap">VoIP <span className="font-mono-num">{t.voip_ports}</span></span>,
                t.catv ? "CATV" : <span className="whitespace-nowrap">without CATV</span>,
              ]} />
            </p>
            {/* Kemampuan berlabel seperti kepala kolom Capability
                desktop: nilai mode polos di baris sendiri terbaca
                kelanjutan segmen spesifikasi di atasnya. */}
            <p className={cardMetaNext}>Capability {label(CAPABILITIES, t.capability)}</p>
            {canWrite && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${typeNameOf(t)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === t.id} onClick={() => setDrawer({ edit: t })}>Edit</Button>
                {/* Hapus yang terhalang tetap bisa diklik: dialognya menjelaskan
                    sebabnya (tooltip pada tombol disabled tidak pernah tampil,
                    apalagi di sentuh). Redup = isyarat visual saja. */}
                <Button size="sm" variant="danger" className="w-full" blocked={!!deleteBlock(t)}
                        title={deleteBlock(t)}
                        aria-label={deleteBlock(t) ? `Delete ${typeNameOf(t)} (${deleteBlock(t)})` : `Delete ${typeNameOf(t)}`} aria-haspopup="dialog" aria-expanded={del?.id === t.id}
                        onClick={() => setDel(t)}>Delete</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(t: OnuType) => (
          <tr key={t.id}>
            <td>{label(PON_TYPES, t.pon_type)}</td>
            <td className="font-mono-num font-medium"><span className={blockBreak}>{typeNameOf(t)}</span></td>
            <td className={monoRight}>{nf.format(t.onu_count)}</td>
            <td className={monoRight}>{t.eth_ports}</td>
            <td className={monoRight}>{t.wifi_ssids}</td>
            <td className={monoRight}>{t.voip_ports}</td>
            {/* CATV adalah kemampuan, bukan status: teks polos tanpa
                titik status supaya tidak terbaca seperti kolom Status. */}
            <td className="hidden text-center xl:table-cell">
              {t.catv ? <span className="font-medium text-ink">Yes</span> : <span className="text-muted">No</span>}
            </td>
            <td className="xl:whitespace-nowrap">{label(CAPABILITIES, t.capability)}</td>
            <td className="text-center">
              <ActivePill active={t.is_active} />
            </td>
            <td className="text-right">
              {canWrite ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Edit ${typeNameOf(t)}`} aria-haspopup="dialog" aria-expanded={drawer?.edit?.id === t.id} onClick={() => setDrawer({ edit: t })}>Edit</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={!!deleteBlock(t)}
                          title={deleteBlock(t)}
                          aria-label={deleteBlock(t) ? `Delete ${typeNameOf(t)} (${deleteBlock(t)})` : `Delete ${typeNameOf(t)}`} aria-haspopup="dialog" aria-expanded={del?.id === t.id}
                          onClick={() => setDel(t)}>Delete</Button>
                </div>
              ) : dashSr("no actions")}
            </td>
          </tr>
        )}
      />

      {/* Footer hitungan tampil juga untuk satu halaman: pencarian
          satu halaman tetap mengumumkan jumlah hasilnya. */}
      {types.data && (
      /* Footer ikut teredup selagi placeholder seperti
         Configured/Logs (putaran 318): hitungannya milik
         filter sebelumnya, bukan hasil filter kini. */
      <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={rows.length} unit="ONU types" busy={types.isPlaceholderData} totalNote={types.data?.truncated ? `counted from loaded rows (list incomplete: first ${nf.format(types.data.items.length)} of ${nf.format(types.data.total ?? 0)} matching ONU types).` : undefined}>
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="ONU type list pagination" />}
        </PageFooter>
      )}

      {drawer && <OnuTypeDrawer edit={drawer.edit} presetCount={drawer.edit ? presetCountOf(drawer.edit) : 0} onClose={() => setDrawer(null)} />}
      {del && delShown && (
        <Confirm
          title={`Delete ${typeNameOf(delShown)}?`}
          body={delGone
            ? "This ONU type no longer appears in the list. Close this dialog and check the list again."
            : delShown.onu_count > 0
            ? `This type is used by ${nf.format(delShown.onu_count)} ${pluralUnit("ONU", delShown.onu_count)}. Move or delete ${delShown.onu_count === 1 ? "that ONU" : "those ONUs"} first, then this type can be deleted.`
            : presetCountOf(delShown) > 0
              ? `This type is used by ${nf.format(presetCountOf(delShown))} ${pluralUnit("preset", presetCountOf(delShown))}. Update ${presetCountOf(delShown) === 1 ? "that preset" : "those presets"} first, then this type can be deleted.`
              : "The ONU type will be permanently deleted."}
          action="Delete"
          /* Baris hilang dan pemakaian sudah kalimat badan,
             sebab kaki yang sama dibuang (putaran 594). */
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
