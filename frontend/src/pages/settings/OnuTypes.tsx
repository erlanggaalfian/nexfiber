/** Settings -> ONU Types (PRD 3.4.10). Katalog global: Superadmin kelola, peran lain baca saja. */
import { Cpu, MagnifyingGlass, Plus } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { useSearchParams } from "react-router";
import * as z from "zod";
import { cliTokenName } from "../../lib/formSchemas";
import { CheckField, Confirm, Drawer, Field, MetaSegments, MobileCard, MobileCardHead, SearchField, TableCard, cardActions, cardMetaFirst, cardMetaNext, checkboxClass, dashSr, filterInput, filterLabel, focusFirstVisible, input, monoInput, rowActions, toolbarRow, monoRight, blockBreak } from "../../components/crud";
import { PageTitle, nf, pluralUnit } from "../../components/data";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { ActivePill } from "../../components/ui/StatusBadge";
import { api, qs, type OnuPreset, type OnuType } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { shouldAutoFocus } from "../../lib/desktopFocus";

const PON_TYPES = [
  ["gpon", "GPON"], ["epon", "EPON"], ["xgpon", "XG-PON"], ["xgspon", "XGS-PON"],
] as const;
const CAPABILITIES = [
  ["bridging", "Bridging"], ["bridging_routing", "Bridging + Routing"],
] as const;
const label = (pairs: readonly (readonly [string, string])[], v: string) =>
  pairs.find(([k]) => k === v)?.[1] ?? v;

// Angka wajib: kosong harus "Wajib diisi", bukan 0 diam-diam (coerce "" -> 0
// membuat port yang dikosongkan tersimpan 0 tanpa pesan).
const intIn = (min: number, max: number) =>
  z.string().min(1, "Required")
    .refine((v) => /^\d+$/.test(v.trim()), "Must be a whole number")
    .refine((v) => Number(v) >= min, `Minimum ${min}`)
    .refine((v) => Number(v) <= max, `Maximum ${max}`);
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
const makeSchema = (storedName?: string) => z.object({
  pon_type: z.enum(["gpon", "epon", "xgpon", "xgspon"]),
  name: cliTokenName(50, { rejectTrailingHyphen: true, allowTrailingHyphenFor: storedName }),
  eth_ports: intIn(0, 32),
  wifi_ssids: intIn(0, 32),
  voip_ports: intIn(0, 32),
  catv: z.boolean(),
  capability: z.enum(["bridging", "bridging_routing"]),
  allow_custom_profiles: z.boolean(),
  is_active: z.boolean(),
});
type Form = z.input<ReturnType<typeof makeSchema>>;

function OnuTypeDrawer({ edit, presetCount, presetUnverified, onClose }: { edit: OnuType | null; presetCount: number; presetUnverified?: boolean; onClose: () => void }) {
  const qc = useQueryClient();
  const schema = makeSchema(edit?.name);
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
  const save = useMutation({
    mutationFn: (f: Form) => {
      const v = schema.parse(f);
      const json: Record<string, unknown> = { ...v, eth_ports: Number(v.eth_ports), wifi_ssids: Number(v.wifi_ssids), voip_ports: Number(v.voip_ports) };
      /* Nama tak berubah tidak dikirim saat edit: backend hanya
         menilai nama bila dikirim, dan nama fragmen tersimpan
         (berakhir "-") ditolak clean_onu_type_name bila ikut
         terkirim, sehingga suntingan port/status tipe fragmen
         selalu 422 (putaran 274, pola host warisan OLT). */
      if (edit && v.name === edit.name) delete json.name;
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
  const renamed = !!edit && watch("name").trim().toLowerCase() !== edit.name.toLowerCase();
  const renameBlock = edit && renamed && edit.onu_count > 0
    ? `This type is used by ${nf.format(edit.onu_count)} ${pluralUnit("ONU", edit.onu_count)} and cannot be renamed; the type name follows the type reported by the device.`
    : edit && renamed && presetCount > 0
      ? `This type is used by ${nf.format(presetCount)} ${pluralUnit("preset", presetCount)} and cannot be renamed. Update those presets first.`
      : undefined;
  const deactivateBlock = edit && edit.is_active && !watch("is_active") && presetCount > 0
    ? `This type is used by ${nf.format(presetCount)} ${pluralUnit("preset", presetCount)} and cannot be disabled. Update those presets first.`
    : undefined;
  /* Nama katalog unik global (huruf kecil): duplikat lama
     terkirim menjadi konflik umum di kaki drawer. Katalog
     penuh terbaca tanpa filter pencarian halaman, jadi
     duplikatnya tertahan di isian nama (putaran 270). */
  const catalog = useQuery({
    queryKey: ["onu-types", "catalog-names"],
    queryFn: () => api<OnuType[]>("/api/onu-types"),
  });
  const duplicateBlock = catalog.isSuccess
    && watch("name").trim() !== ""
    && (catalog.data ?? []).some((t) => t.id !== edit?.id
      && t.name.toLowerCase() === watch("name").trim().toLowerCase())
    ? "An ONU type with this name already exists. Choose another name."
    : undefined;
  /* Query penjaga yang gagal tidak terbaca nol: ganti nama dan
     nonaktif tertahan sampai rujukan preset terverifikasi, dan
     nama baru tertahan sampai katalog nama termuat
     (putaran 272). */
  const guardBlock = edit && presetUnverified && (renamed || (edit.is_active && !watch("is_active")))
    ? "Preset usage could not be verified because the preset list failed to load. Retry loading it before renaming or disabling this type."
    : catalog.isError && (!edit || renamed)
      ? "The type name catalog failed to load, so name uniqueness could not be verified. Retry loading it first."
      : undefined;
  const drawerBlock = renameBlock ?? duplicateBlock ?? deactivateBlock ?? guardBlock;

  return (
    <Drawer
      title={edit ? `Edit ${edit.name}` : "Add ONU type"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={(edit ? !formState.isDirty : false) || !!drawerBlock}
      disabledReason={drawerBlock}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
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
        <input className={monoInput} autoFocus={shouldAutoFocus()} autoComplete="off" spellCheck={false} placeholder="Example: F609" {...register("name")} />
      </Field>
      {/* gap-x-4 seperti grid form lain (Authorize, drawer
          Splitters): gap-3 lama memberi jarak antar kolom 12px
          dan, saat bertumpuk satu kolom di mobile, jarak vertikal
          12px + mb Field 14px = 26px, dua kali ritme isian 14px
          di form lain (putaran 108). */}
      {/* inputMode numeric eksplisit setoken isian port
          Authorize: type=number saja tidak selalu membuka pad
          angka di semua papan ketik ponsel (putaran 154). */}
      <div className="grid grid-cols-3 gap-x-4 max-md:grid-cols-1">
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
      <CheckField label="CATV">
        <input type="checkbox" className={checkboxClass} {...register("catv")} />
      </CheckField>
      <CheckField label="Allow custom profiles">
        <input type="checkbox" className={checkboxClass} {...register("allow_custom_profiles")} />
      </CheckField>
      <CheckField label="Active">
        <input type="checkbox" className={checkboxClass} {...register("is_active")} />
      </CheckField>
    </Drawer>
  );
}

export function OnuTypes() {
  const { me } = useAuth();
  const qc = useQueryClient();
  const canWrite = me.role === "superadmin";
  const [q, setQ] = useState("");
  const [params, setParams] = useSearchParams();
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
  useEffect(() => {
    if (rawPon === "" || pon !== "") return;
    const p = new URLSearchParams(params);
    p.delete("pon");
    setParams(p, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  const setPon = (v: string) => {
    const p = new URLSearchParams(params);
    if (!v) p.delete("pon"); else p.set("pon", v);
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
    queryKey: ["onu-types", q],
    queryFn: () => api<OnuType[]>(`/api/onu-types${qs({ q })}`),
  });
  /* Pemakaian preset per tipe dari daftar preset terlihat (kunci
     sama dengan halaman Splitters): backend menolak hapus, ganti
     nama, dan nonaktif tipe yang masih dirujuk preset, dan
     hitungan itu kini menahan aksinya di sini (putaran 268). */
  const presets = useQuery({
    queryKey: ["onu-presets"],
    queryFn: () => api<OnuPreset[]>("/api/onu-presets"),
    enabled: canWrite,
  });
  const presetCountOf = (typeId: number) =>
    (presets.data ?? []).filter((p) => p.onu_type_id === typeId).length;
  const deleteBlock = (t: OnuType): string | undefined =>
    t.onu_count > 0
      ? `Used by ${nf.format(t.onu_count)} ${pluralUnit("ONU", t.onu_count)}, cannot be deleted`
      : presetCountOf(t.id) > 0
        ? `Used by ${nf.format(presetCountOf(t.id))} ${pluralUnit("preset", presetCountOf(t.id))}, cannot be deleted`
        : presets.isError
          ? "Preset usage could not be verified; retry loading the preset list first"
          : undefined;
  const remove = useMutation({
    mutationFn: (t: OnuType) => api<void>(`/api/onu-types/${t.id}`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["onu-types"] }); setDel(null);
      requestAnimationFrame(() => focusFirstVisible("[data-add-onu-type]"));
    },
  });

  const rows = (types.data ?? []).filter((t) => !pon || t.pon_type === pon);

  // Katalog tipe tumbuh otomatis dari device dan bisa puluhan
  // baris: terpaginasi 20 per halaman seperti daftar settings lain
  // (Speed Profile, Splitter), halaman kembali ke 1 setiap filter
  // berubah. Tanpa ini daftar mobile-nya memuat semua kartu
  // sekaligus (5.112px pada probe putaran 68).
  const PAGE_SIZE = 20;
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [q, pon]);
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = rows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

  const addButton = canWrite ? (
    <Button variant="fiber" data-add-onu-type onClick={() => setDrawer({ edit: null })}><Plus size={14} aria-hidden /> Add ONU type</Button>
  ) : null;
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. Pencarian/filter aktif
   * bukan keadaan kosong sungguhan: teks kosong menyatakan tidak ada
   * yang cocok dan tombol judul tetap tampil. */
  const filtering = q.trim() !== "" || pon !== "";
  const isEmpty = types.isSuccess && rows.length === 0 && !filtering;
  /* Satu handler Reset filter untuk toolbar dan keadaan kosong;
     teks isian ikut kosong lewat effect sinkron searchText. */
  const resetFilters = () => {
    setQ(""); setPon("");
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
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
                     placeholder="Search ONU types…" ariaLabel="Search ONU types" />
        <label className={`${filterLabel} w-full sm:w-auto`}>
          PON Type
          <select value={pon} onChange={(e) => setPon(e.target.value)} aria-label="Filter by PON type"
                  className={filterInput}>
            <option value="">All PON Types</option>
            {PON_TYPES.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
          </select>
        </label>
        {/* Reset toolbar saat filter aktif dan hasil tidak kosong,
            pola Configured dan Unconfigured (putaran 122). */}
        {filtering && rows.length > 0 && (
          <Button variant="quiet" onClick={resetFilters}>Reset filters</Button>
        )}
      </div>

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
        /* Kartu mobile terukur 196px peran tulis (putaran 156,
           blok aksi mt-4 putaran 170):
           bantalan 42 + judul 22 + meta dua baris tetap 48 +
           kapabilitas 24 + dua tombol 60; baca-saja 136px. */
        skeletonRowClass={canWrite ? "h-[63px]" : "h-[45px]"}
        cardSkeletonHeight={canWrite ? 196 : 136}
        query={{ ...types, data: pageRows }}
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
            <MobileCardHead title={t.name} mono>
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
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Edit ${t.name}`} onClick={() => setDrawer({ edit: t })}>Edit</Button>
                {/* Hapus yang terhalang tetap bisa diklik: dialognya menjelaskan
                    sebabnya (tooltip pada tombol disabled tidak pernah tampil,
                    apalagi di sentuh). Redup = isyarat visual saja. */}
                <Button size="sm" variant="danger" className="w-full" blocked={!!deleteBlock(t)}
                        title={deleteBlock(t)}
                        aria-label={deleteBlock(t) ? `Delete ${t.name} (${deleteBlock(t)})` : `Delete ${t.name}`}
                        onClick={() => setDel(t)}>Delete</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(t: OnuType) => (
          <tr key={t.id}>
            <td>{label(PON_TYPES, t.pon_type)}</td>
            <td className="font-mono-num font-medium"><span className={blockBreak}>{t.name}</span></td>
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
                  <Button size="sm" variant="quiet" aria-label={`Edit ${t.name}`} onClick={() => setDrawer({ edit: t })}>Edit</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={!!deleteBlock(t)}
                          title={deleteBlock(t)}
                          aria-label={deleteBlock(t) ? `Delete ${t.name} (${deleteBlock(t)})` : `Delete ${t.name}`}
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
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={rows.length} unit="ONU types">
          {pages > 1 && <Pagination page={safePage} pages={pages} onPage={setPage} label="ONU type list pagination" />}
        </PageFooter>
      )}

      {drawer && <OnuTypeDrawer edit={drawer.edit} presetCount={drawer.edit ? presetCountOf(drawer.edit.id) : 0} presetUnverified={presets.isError} onClose={() => setDrawer(null)} />}
      {del && (
        <Confirm
          title={`Delete ${del.name}?`}
          body={del.onu_count > 0
            ? `This type is used by ${nf.format(del.onu_count)} ${pluralUnit("ONU", del.onu_count)}. Move or delete ${del.onu_count === 1 ? "that ONU" : "those ONUs"} first, then this type can be deleted.`
            : presetCountOf(del.id) > 0
              ? `This type is used by ${nf.format(presetCountOf(del.id))} ${pluralUnit("preset", presetCountOf(del.id))}. Update ${presetCountOf(del.id) === 1 ? "that preset" : "those presets"} first, then this type can be deleted.`
              : "The ONU type will be permanently deleted."}
          action="Delete"
          disabled={!!deleteBlock(del)}
          disabledReason={deleteBlock(del)}
          busy={remove.isPending}
          error={remove.error?.message}
          onConfirm={() => remove.mutate(del)}
          onClose={() => { remove.reset(); setDel(null); }}
        />
      )}
    </>
  );
}
