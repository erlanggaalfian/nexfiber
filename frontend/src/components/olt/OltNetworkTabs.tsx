/** Tab network Detail OLT (prototipe 2026-12-02): Pool IP, ACL Remote,
 *  Profil VoIP, Lanjutan, dan editor Pengaturan OLT. Backend master ada di
 *  /api/ip-pools, /api/remote-acls, /api/voip-profiles, /api/olts/{id}/settings,
 *  /api/olts/settings/advanced. Penegakan ACL dan profil VoIP ke device
 *  menunggu verifikasi perintah CLI; UI menyatakan itu apa adanya. */
import { insetCardShell, tableCardShell} from "../ui/Card";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useId, useState } from "react";
import {
  api, apiList, errText, type AdvancedSettings, type IpPool, type Olt, type OltSettings, type PonPort, type RemoteAcl, type VoipProfile,
} from "../../lib/api";
import { Globe, PhoneCall, ShieldCheck } from "@phosphor-icons/react";
import { CheckField, Confirm, Drawer, Field, FieldGroup, MetaSegments, MobileCard, retryRestoringFocus, cardActions, cardGridMobile, cardMetaFirst, cardMetaNext, cardTitle, checkboxClass, dashSr, formGrid2, input, orDashSr, rowActions, skeletonField, monoInput, monoNowrap, tableScrollLg, tblFixed, blockBreak, btnWide, monoBreak, monoRight, mutedText, skeletonCheckRow, skeletonIcon, strongBreak } from "../crud";
import { ErrorState, MasterListNote, NoticeBanner, Skeleton, StaleBanner, cidrRange, fmtDec, hostTokenValid, ipv4HostValid, ipv4ToNum, ipv4Valid, nf, pluralUnit, unicastCidrValid } from "../data";
import { EmptyState } from "../ui/EmptyState";
import { Button } from "../ui/button";
import { TonePill } from "../ui/StatusBadge";
import { Card } from "../ui/Card";
import { TabHead } from "./TabHead";
import { PasswordInput } from "../onu/modals/ModalShell";
import { useToast } from "../ui/Toast";
import { useAuth } from "../../lib/auth";
import { isWellFormedText, liveRowById, snapshotConflict, unsafeTextError, withinCodePoints } from "../../lib/formSchemas";
import { useSaveOltConfig } from "../../lib/jobs";

/** Validasi klien drawer network mencerminkan gerbang backend
 *  network_masters (putaran 269): CIDR strict tanpa host bits
 *  (cidrRange bersama), CIDR pool wajib network unicast utuh,
 *  gateway di dalam CIDR pool dan bukan alamat network/
 *  broadcast, nama clean_name maks 100 tanpa kontrol, catatan
 *  maks 255 tanpa NUL, nama unik per cakupan OLT (indeks
 *  lower(name)). Bentuk longgar lama (split("/") dua bagian
 *  pertama, ipv4Valid polos, nama hanya wajib isi) meloloskan
 *  192.168.1.5/24, gateway di luar pool, dan nama duplikat
 *  menjadi galat umum sesudah kirim. Backend tetap penegak
 *  terakhir (mis. CIDR tumpang tindih antar-pool). */
/* Batas dinilai per code point pada nilai terkirim
   (ter-trim) seperti max_length pydantic (putaran 283):
   .length UTF-16 menolak nama/catatan astral sah di
   separuh batasnya. */
const masterNameError = (v: string, taken: string[]) => {
  const t = v.trim();
  if (!t) return "Required";
  const unsafe = unsafeTextError(v);
  if (unsafe) return unsafe;
  if (!withinCodePoints(100)(t)) return "Maximum 100 characters";
  if (taken.includes(t.toLowerCase())) return "This name is already used in this scope";
  return "";
};
const masterNoteError = (v: string) =>
  v.includes("\u0000") || !isWellFormedText(v) ? "Must not contain invalid characters"
  : !withinCodePoints(255)(v.trim()) ? "Maximum 255 characters" : "";
/** Nama baris satu cakupan (huruf kecil) dari daftar yang
 *  sudah termuat: baris global tidak bertabrakan dengan
 *  baris per-OLT pada indeks unik backend, dan suntingan
 *  baris global dinilai terhadap cakupan globalnya sendiri
 *  (putaran 273). */
const takenNames = <T extends { id: number; name: string; olt_id: number | null }>(
  rows: T[] | undefined, scope: number | null, editId: number | undefined) =>
  (rows ?? []).filter((r) => r.olt_id === scope && r.id !== editId).map((r) => r.name.trim().toLowerCase());
/** Label cakupan baris master: daftar per-OLT ikut memuat
 *  baris global, jadi cakupannya disebut apa adanya di tabel
 *  dan kartu (putaran 273). */
const masterScopeLabel = (oltId: number | null) => (oltId === null ? "Global" : "This OLT");
/** Label identitas baris master berkualifikasi cakupan
 *  (putaran 325): nama pool/ACL/VoIP hanya unik per cakupan
 *  (takenNames di atas), jadi daftar tab ini bisa memuat
 *  baris Global dan baris This OLT bernama sama. Aria aksi,
 *  judul dialog terhalang, judul drawer, dan badan dialog
 *  hapus memakai label ini; kualifikasi cakupannya tampil
 *  bila nama berulang di baris termuat atau daftarnya
 *  terpotong, pola oltOptionLabel. Teks nama terlihat tetap
 *  polos karena subbaris cakupannya sudah tampil di sel
 *  nama dan meta kartu. */
/* Nama master dinilai hasil trim (putaran 646, pola helper
   nama kosong components/data putaran 634-645): nama kosong
   atau spasi-saja (baris warisan) lama tampil kosong polos di
   sel nama tabel dan judul kartu ketiga tab, dan labelnya
   berujung spasi atau berawal kualifikasi yatim " (Global)"
   di aria-label aksi, judul drawer/dialog, dan pesan
   tumpang tindih pool. Nama kosong jatuh ke "#id" supaya
   barisnya tetap teridentifikasi sesudah kata bendanya
   (Edit pool #5), dan perbandingan senama memakai hasil
   trim seperti takenNames. */
const masterNameOf = (row: { id: number; name: string }) =>
  row.name.trim() || `#${row.id}`;
const masterLabelOf = <T extends { id: number; name: string; olt_id: number | null }>(
  items: readonly T[], row: T, truncated = false,
) => truncated || items.some((o) => o.id !== row.id && o.name.trim() === row.name.trim())
  ? `${masterNameOf(row)} (${masterScopeLabel(row.olt_id)})`
  : masterNameOf(row);
/** Baris global hanya bisa ditulis Superadmin (backend
 *  _check_olt_scope): sebab terhalang satu sumber untuk
 *  tombol Edit dan dialog Hapus ketiga tab network. */
const globalWriteReason = (isSuperadmin: boolean, oltId: number | null) =>
  !isSuperadmin && oltId === null ? "Global rows can only be changed by a Superadmin." : null;
/** Tombol Tambah menilai duplikat/tumpang tindih dari daftar
 *  termuat: selama daftar itu belum tiba atau gagal tanpa
 *  data, Tambah terhalang berpenjelasan, bukan membuka
 *  drawer yang gerbangnya menilai daftar kosong. */
const guardListReason = (q: { isPending: boolean; isError: boolean; data?: { items: unknown[]; total: number | null; truncated: boolean } }, label: string) =>
  q.isPending ? `The ${label} list is still loading. Wait until it arrives, then add.`
    : q.isError && !q.data ? `The ${label} list failed to load, so duplicates cannot be checked yet. Try again first.`
    : q.data?.truncated ? `The ${label} list is incomplete (first ${nf.format(q.data.items.length)} of ${nf.format(q.data.total ?? 0)} loaded), so duplicates cannot be checked yet.`
    : null;

/** Kirim yang gagal validasi memindahkan fokus ke isian pertama yang
 *  tidak sah (pola galat auth putaran 78): galatnya sudah terhubung
 *  lewat Field, tetapi fokus yang tertinggal di tombol Simpan
 *  memaksa pengguna keyboard mencari isian yang salah sendiri. */
const focusFirstInvalid = () => {
  requestAnimationFrame(() => {
    document.querySelector<HTMLElement>('[data-field-invalid="true"] input, [data-field-invalid="true"] select, [data-field-invalid="true"] textarea')?.focus();
  });
};

/** Baris yang terhapus membawa tombol Hapusnya ikut hilang sesudah
 *  data di-refresh: fokus dipulihkan ke tombol Tambah tab ini,
 *  yang selalu ada, bukan jatuh ke body. */
const focusAddButton = (id: string) => {
  requestAnimationFrame(() => document.getElementById(id)?.focus());
};

/** Kepala tab network mengikuti pola tab Detail OLT lain: TabHead di
 *  luar isi, bukan judul di dalam kartu. Tab tabel (Pool IP, ACL,
 *  VoIP) membungkus tabelnya di NetTable seperti TableCard; tab form
 *  (Lanjutan) membungkus formulirnya di Card seperti panel Informasi
 *  OLT. Judul tidak lagi melompat posisi saat berpindah tab. */
function TabShell({ title, action, description, form = false, children }: { title: string; action?: React.ReactNode; description?: React.ReactNode; form?: boolean; children: React.ReactNode }) {
  return (
    <>
      <TabHead title={title} action={action} description={description} />
      {form ? <Card>{children}</Card> : children}
    </>
  );
}

/** Cangkang tabel tab network, kelas yang sama dengan section
 *  TableCard: kartu berbingkai di desktop, tray transparan di mobile
 *  supaya MobileCard tampil sebagai kartu mandiri. */
function NetTable({ children, pending = false }: { children: React.ReactNode; pending?: boolean }) {
  // Daftar kartu mobile di bawah memakai grid yang sama dengan
  // TableCard (satu kolom ponsel, dua kolom tablet sm sampai lg):
  // flex satu kolom lama membuat kartu selebar layar tablet yang
  // separuh isinya kosong, berbeda dari tab VLAN/Uplink/PON di
  // halaman yang sama.
  // Entrance hanya untuk isi yang sudah tiba seperti TableCard:
  // skeleton di dalam section entrance memudar dari opacity 0
  // selama 300ms di awal muat (putaran 125).
  return (
    <section className={`${pending ? "" : "entrance"} ${tableCardShell}`}>
      {children}
    </section>
  );
}

/** Skeleton tab network mencerminkan tabelnya seperti cabang
 *  memuat TableCard: bar kepala 43px di desktop, bar setinggi
 *  pitch baris tabelnya (isi sel tertinggi + bantalan td 26px
 *  + garis bawah 1px, dikurangi celah antarbar 4px), dan bar
 *  setinggi kartu mobile di bawah lg. Bar tall seragam lama
 *  (pitch 63px) membuat Pool IP dan ACL Remote yang berpitch
 *  47px menyusut 16px per baris dan Profil VoIP berpitch 49px
 *  (pill Bawaan 22px) membesar 14px per baris saat data tiba
 *  (putaran 151, garis sel putaran 156).
 *  Skeleton generik lama (bar 42px menjorok di dalam bingkai)
 *  membuat kartu menyusut dan melompat saat data datang, dan
 *  di mobile terbaca baris tabel padahal daftarnya berwujud
 *  kartu (putaran 117). */
function NetTableSkeleton({ text, cardHeight, rowClass }: { text: string; cardHeight: number; rowClass?: string }) {
  return (
    <>
      <div aria-hidden className="hidden h-[43px] border-b border-strong bg-subtle lg:block" />
      <Skeleton rows={3} text={text} rowClass={rowClass} mobileCards mobileCardHeight={cardHeight} />
    </>
  );
}

function useCrud<T extends { id: number }>(key: string, path: string, oltId: number, label: string, watch = false) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({
    queryKey: [key, oltId],
    queryFn: () => apiList<T>(`${path}?olt_id=${oltId}`),
    /* Banner konflik suntingan bersamaan diberi makan data
       segar selagi drawer terbuka (putaran 289, pola TR-069
       F287-25). */
    refetchInterval: watch ? 15_000 : false,
  });
  const invalidate = () => qc.invalidateQueries({ queryKey: [key, oltId] });
  const save = useMutation({
    mutationFn: (v: { id?: number; body: unknown }) =>
      api(`${path}${v.id ? `/${v.id}` : ""}`, { method: v.id ? "PATCH" : "POST", json: v.body }),
    // Toast menyebut bendanya seperti toast lain di aplikasi
    // ("Port PON tersimpan", "Pengaturan OLT tersimpan"), bukan
    // "Tersimpan" generik yang tidak memberi tahu apa yang berubah.
    onSuccess: () => { invalidate(); toast.success(`${label} saved`); },
  });
  const remove = useMutation({
    mutationFn: (id: number) => api(`${path}/${id}`, { method: "DELETE" }),
    onSuccess: () => { invalidate(); toast.success(`${label} deleted`); },
  });
  return { q, save, remove };
}

/* ---------------- Pool IP ---------------- */

type PoolForm = { name: string; cidr: string; kind: "wan" | "management"; gateway: string; note: string };

/* Label kind/purpose jujur untuk nilai di luar wan/management
   (baris legacy): bentuk lama `=== "wan" ? WAN : Management`
   menampilkan nilai tak dikenal sebagai Management di tabel,
   kartu, dan select mengaku WAN, padahal backend menyimpan
   nilai lain (kelas cacat opsi cadangan putaran 258). Nilai
   dinilai hasil trim tanpa peka huruf (putaran 657): kind atau
   purpose kosong/spasi-saja lama tampil kosong polos di sel
   tabel dan segmen kartu, opsi tersimpan menjadi (saved)
   berawalan spasi, dan nilai bertepi spasi atau berhuruf besar
   lolos mentah. Yang kosong kini dinyatakan Unknown. */
const poolKindLabel = (kind: string) => {
  const clean = kind.trim();
  const lower = clean.toLowerCase();
  return lower === "wan" ? "WAN" : lower === "management" ? "Management" : (clean || "Unknown");
};
const aclPurposeLabel = (purpose: string) => {
  const clean = purpose.trim();
  const lower = clean.toLowerCase();
  return lower === "wan" ? "WAN remote access" : lower === "management" ? "Management" : (clean || "Unknown");
};

export function OltPoolsTab({ oltId }: { oltId: number }) {
  const { isSuperadmin } = useAuth();
  const [edit, setEdit] = useState<IpPool | null>(null);
  const [adding, setAdding] = useState(false);
  const [del, setDel] = useState<IpPool | null>(null);
  /* Dialog hapus menilai baris hidup (putaran 291, pola
     Settings putaran 290): penyegaran 15 detik selagi
     dialog terbuka memberi makan penilaian itu. */
  const { q, save, remove } = useCrud<IpPool>("ip-pools", "/api/ip-pools", oltId, "IP Pool", adding || edit !== null || del !== null);
  const labelOf = (row: IpPool) => masterLabelOf(q.data?.items ?? [], row, !!q.data?.truncated);
  const liveDel = del ? liveRowById(q.data?.items, del.id) : undefined;
  /* Daftar terpotong tidak memvonis baris hilang (putaran 299, pola editGone). */
  const delGone = !!del && !!q.data && !q.data.truncated && liveDel === undefined;
  const delShown = liveDel ?? del;
  const [blocked, setBlocked] = useState<{ title: string; body: string; action: string; rowId?: number } | null>(null);
  const [form, setForm] = useState<PoolForm>({ name: "", cidr: "", kind: "wan", gateway: "", note: "" });
  const [initial, setInitial] = useState<PoolForm>(form);
  const [tried, setTried] = useState(false);
  /* Galat simpan/hapus mutasi tab ini hidup di komponen tab,
     bukan di drawer: tanpa reset, drawer baris lain dibuka
     dengan galat simpan baris sebelumnya dan konfirmasi hapus
     berikutnya membuka dengan galat hapus lama. Reset saat
     drawer dibuka dan saat isian berubah (pola putaran 125). */
  useEffect(() => { if (save.isError) save.reset(); }, [form]); // eslint-disable-line react-hooks/exhaustive-deps
  const open = (p: IpPool | null) => {
    save.reset();
    setEdit(p); setAdding(p === null); setTried(false);
    const f = p ? { name: p.name, cidr: p.cidr, kind: p.kind, gateway: p.gateway ?? "", note: p.note ?? "" }
              : { name: "", cidr: "", kind: "wan" as const, gateway: "", note: "" };
    setForm(f); setInitial(f);
  };
  const poolRange = cidrRange(form.cidr.trim());
  const gatewayNum = (() => {
    const g = form.gateway.trim();
    if (!g || !ipv4Valid(g) || g.split(".").some((p) => p.length > 1 && p.startsWith("0"))) return null;
    return ipv4ToNum(g);
  })();
  /* Cerminan penjaga tumpang tindih backend (putaran 271):
     pool se-jenis se-OLT yang CIDR-nya tumpang tindih ditolak
     409 karena keduanya menawarkan next_free_ip yang sama.
     Hanya dinilai bila domain alokasi berubah (buat baru atau
     CIDR/jenis berubah) supaya pool warisan yang sudah tumpang
     tindih tetap bisa disunting tak terkait, sama seperti
     backend. Pool global beda cakupan, tidak dibandingkan. */
  /* Cakupan suntingan dipertahankan apa adanya: body lama
     selalu mengirim olt_id tab ini sehingga suntingan
     Superadmin atas baris global memindahkannya menjadi
     baris OLT ini diam-diam (putaran 273). */
  const scope = edit ? edit.olt_id : oltId;
  const allocationChanged = !edit || form.cidr.trim() !== initial.cidr.trim() || form.kind !== initial.kind;
  const overlapPool = allocationChanged && poolRange
    ? (q.data?.items ?? []).find((p) => p.olt_id === scope && p.id !== edit?.id && p.kind === form.kind
        && (() => { const r = cidrRange(p.cidr.trim()); return r !== null && poolRange.start <= r.end && r.start <= poolRange.end; })())
    : undefined;
  /* PATCH hanya field yang berubah (IpPoolPatch backend:
     field absen berarti tidak berubah) dan validasi hanya
     atas field yang berubah: nilai tersimpan warisan yang
     tidak sah lagi (CIDR IPv6 baris manual, tipe di luar
     wan/management) lama mengunci seluruh suntingan karena
     body penuh mengirim ulang nilai itu menjadi 422 dan
     gerbang isian menahannya sejak drawer dibuka. Nilai tak
     berubah tidak dikirim dan tidak dinilai; pasangan
     gateway/CIDR tetap dinilai pada keadaan akhir seperti
     backend check_gateway_in_cidr (putaran 279, pola
     putaran 276-278). */
  const nameChanged = form.name.trim() !== initial.name.trim();
  const cidrChanged = form.cidr.trim() !== initial.cidr.trim();
  const kindChanged = form.kind !== initial.kind;
  const gatewayChanged = (form.gateway.trim() || null) !== (initial.gateway.trim() || null);
  const noteChanged = (form.note.trim() || null) !== (initial.note.trim() || null);
  /* Dirty dari payload PATCH efektif (putaran 283): spasi
     tepi tidak mengaktifkan Save untuk PATCH kosong.
     Buat-baru dinilai dari flag yang sama terhadap initial
     bawaan open(null): `!edit ||` lama membuat drawer
     buat-baru kotor sejak dibuka sehingga menutup tanpa
     mengetik memicu dialog buang perubahan (putaran 285). */
  const dirty = nameChanged || cidrChanged || kindChanged || gatewayChanged || noteChanged;
  /* Konflik suntingan bersamaan dinyatakan seperti tab
     Advanced (putaran 285): daftar menyegar selagi drawer
     terbuka dan perubahan field yang sama oleh pengelola
     lain lama ditimpa diam-diam. */
  const livePool = edit ? (q.data?.items ?? []).find((p) => p.id === edit.id) : undefined;
  /* Baris edit hilang dari daftar penuh selagi drawer
     terbuka (putaran 297, pola drawer Settings putaran
     294): livePool undefined lama membuat konflik mati
     dan PATCH baris terhapus berakhir galat umum. */
  const editGone = !!edit && q.isSuccess && !q.data?.truncated && !livePool;
  const conflict = snapshotConflict(initial, form,
    livePool ? { name: livePool.name, cidr: livePool.cidr, kind: livePool.kind, gateway: livePool.gateway ?? "", note: livePool.note ?? "" } : null,
    (k) => ({ name: nameChanged, cidr: cidrChanged, kind: kindChanged, gateway: gatewayChanged, note: noteChanged })[k]);
  /* Daftar terpotong tidak bisa membuktikan nama bebas
     duplikat atau rentang bebas tumpang tindih (putaran
     301, pola incompleteBlock drawer TR-069 putaran 299):
     penilaian lama memakai baris termuat saja sehingga
     ganti nama atau rentang pada daftar terpotong lolos
     tanpa peringatan lalu ditolak 409 sesudah kirim.
     Duplikat dan tumpang tindih positif dari baris
     termuat tetap bukti; yang ditahan hanya vonis
     bebasnya. Tombol Add sudah tertahan guardListReason,
     tetapi daftar bisa menjadi terpotong selagi drawer
     terbuka karena penyegaran 15 detik. */
  const listIncomplete = !!q.data?.truncated;
  const nameBlock = listIncomplete && (edit ? nameChanged : form.name.trim() !== "")
    ? "The IP pool list is incomplete, so this name cannot be checked for duplicates yet. Keep the current name or try again when the full list loads."
    : undefined;
  const overlapBlock = listIncomplete && allocationChanged && poolRange && !overlapPool
    ? "The IP pool list is incomplete, so this range cannot be checked for overlaps yet. Keep the current range and type or try again when the full list loads."
    : undefined;
  const drawerBlock = nameBlock ?? overlapBlock;
  const errors = {
    name: nameBlock ?? (!edit || nameChanged ? masterNameError(form.name, takenNames(q.data?.items, scope, edit?.id)) : ""),
    /* Tipe tersimpan di luar wan/management (baris legacy)
       tampil sebagai opsi cadangan nonaktif dan tetap
       tersimpan apa adanya selama tidak diganti; menggantinya
       ke WAN/Management tetap bisa kapan pun (putaran 279
       menggantikan paksaan pilih ulang putaran 273, yang
       alasannya hilang sesudah PATCH field berubah). */
    kind: kindChanged && !["wan", "management"].includes(form.kind)
      ? `Saved type "${poolKindLabel(form.kind)}" is no longer supported; select WAN or Management` : "",
    cidr: !edit || cidrChanged
      ? (!form.cidr.trim() ? "Required" : !unicastCidrValid(form.cidr.trim()) ? "Enter a unicast network CIDR without host bits, example 172.29.64.0/22"
        : overlapPool ? `Overlaps pool ${masterNameOf(overlapPool)} (${overlapPool.cidr}) of the same kind and scope` : overlapBlock ?? "")
      : (overlapPool ? `Overlaps pool ${masterNameOf(overlapPool)} (${overlapPool.cidr}) of the same kind and scope` : overlapBlock ?? ""),
    gateway: !form.gateway.trim() ? ""
      : gatewayNum === null ? "Invalid IPv4 format"
      : poolRange && (gatewayNum < poolRange.start || gatewayNum > poolRange.end) ? "Gateway must be within the pool CIDR"
      : poolRange && poolRange.prefix < 31 && (gatewayNum === poolRange.start || gatewayNum === poolRange.end) ? "Gateway must not be the pool network or broadcast address"
      : "",
    note: !edit || noteChanged ? masterNoteError(form.note) : "",
  };
  const submit = () => {
    if (editGone) return;
    if (drawerBlock) { setTried(true); focusFirstInvalid(); return; }
    if (errors.name || errors.kind || errors.cidr || errors.gateway || errors.note) { setTried(true); focusFirstInvalid(); return; }
    const body = edit
      ? {
          ...(nameChanged ? { name: form.name.trim() } : {}),
          ...(cidrChanged ? { cidr: form.cidr.trim() } : {}),
          ...(kindChanged ? { kind: form.kind } : {}),
          ...(gatewayChanged ? { gateway: form.gateway.trim() || null } : {}),
          ...(noteChanged ? { note: form.note.trim() || null } : {}),
        }
      : { ...form, name: form.name.trim(), cidr: form.cidr.trim(), olt_id: scope, gateway: form.gateway.trim() || null, note: form.note.trim() || null };
    save.mutate(
      { id: edit?.id, body },
      { onSuccess: () => { setEdit(null); setAdding(false); } });
  };
  const addReason = guardListReason(q, "IP pool");
  const openEdit = (p: IpPool) => {
    const reason = globalWriteReason(isSuperadmin, p.olt_id);
    if (reason) { setBlocked({ title: `Pool ${labelOf(p)}`, body: reason, action: "Edit pool", rowId: p.id }); return; }
    open(p);
  };
  return (
    <TabShell title="ONU IP Pools" action={(
      <Button id="olt-pool-add" variant="fiber" blocked={addReason !== null} aria-haspopup="dialog" aria-expanded={adding || blocked?.action === "Add pool"}
              aria-label={addReason ? `Add pool: ${addReason}` : undefined}
              onClick={() => (addReason ? setBlocked({ title: "Add IP pool", body: addReason, action: "Add pool" }) : open(null))}>Add pool</Button>
    )}>
      <NetTable pending={q.isPending}>
      {/* Kartu pool: bantalan 42 + judul 21 + tiga baris meta 70 (22 + 26 + 22) + aksi 56 = 189px (putaran 159). */}
      {/* Penyegaran latar gagal tidak menghapus daftar lama:
          data terakhir tetap tampil dengan banner basi seperti
          TableCard, ErrorState penuh hanya tanpa data
          (putaran 125). */}
      {q.isError && q.data && (
        <div className="p-4 pb-0 max-lg:px-0">
          <StaleBanner onRetry={() => q.refetch()} busy={q.isFetching} />
        </div>
      )}
      <MasterListNote list={q.data} noun="IP pools" hint={null} className="m-4 max-lg:mx-0" />
      {q.isPending ? <NetTableSkeleton text="Loading IP pools…" cardHeight={193} />
        : q.isError && !q.data ? <ErrorState message={`Failed to load pools: ${errText(q.error)}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} />
        : q.data.items.length === 0 ? (
          <EmptyState
            icon={<Globe size={22} aria-hidden />}
            message="No IP pools yet."
          >
            <p className={mutedText}>Pools feed the static IP choices in the WAN and Mgmt IP popups.</p>
          </EmptyState>
        )
        : (
          <>
            {/* overscroll-x-contain lewat token pembungkus tabel
                bersama untuk ketiga tabel tab network berkas
                ini: gulir tegak tetap merambat ke halaman
                (keluhan pemilik 2026-12-09). */}
            <div className={tableScrollLg}>
              <table className={tblFixed}>
                {/* Satu caption per tabel: caption ganda tidak sah dan
                    yang pertama ("Daftar profil VoIP") menamai tabel
                    pool ini dengan nama tabel lain. */}
                <caption className="sr-only">IP pool list</caption>
                {/* Terpakai 12% dan Bebas 8%: pasangan "12.345 / 65.536"
                    dan hitungan bebas 7 digit meluber pada lebar lama
                    10%/6% di tabel fixed-layout; ruangnya dari Nama dan
                    Catatan yang membungkus/terpotong ber-title.
                    Putaran 249: Aksi 16% (dua tombol sm Edit+Delete
                    butuh ±146px termasuk bantalan sel; 12% lama
                    hanya 113px di lg sehingga Edit meluber menimpa
                    Catatan), Tipe 11% untuk nilai Management (±103px;
                    8% lama 75px), dan IP bebas berikutnya 16% untuk
                    IPv4 terpanjang mono (±154px); ruangnya dari Nama
                    dan Catatan yang membungkus utuh. */}
                <thead><tr><th scope="col" className="w-[10%]">Name</th><th scope="col" className="w-[18%]">Range</th><th scope="col" className="w-[11%]">Type</th><th scope="col" className="w-[12%] text-right">Used</th><th scope="col" className="w-[8%] text-right">Free</th><th scope="col" className="w-[17%]">Next free IP</th><th scope="col" className="w-[8%]">Note</th><th scope="col" className="w-[16%] text-right">Actions</th></tr></thead>
                <tbody>
                  {q.data.items.map((p) => (
                    <tr key={p.id}>
                      <td className={strongBreak}>{masterNameOf(p)}<span className="mt-0.5 block text-xs font-normal text-muted">{masterScopeLabel(p.olt_id)}</span></td>
                      {/* CIDR dan IP utuh sebaris: tanpa nowrap keduanya
                          patah sesudah garis miring atau titik di tabel
                          fixed-layout dan terbaca seperti dua nilai
                          (kelas cacat Rute VPN putaran 84). */}
                      <td className={monoNowrap}>{p.cidr}</td>
                      <td>{poolKindLabel(p.kind)}</td>
                      <td className={monoRight}>{nf.format(p.used_addresses)} / {nf.format(p.total_addresses)}</td>
                      <td className={monoRight}>{nf.format(p.free_addresses)}</td>
                      {/* IP bebas kosong = pool penuh: stripnya
                          menyebut itu untuk pembaca layar
                          (putaran 211), bukan strip polos. */}
                      <td className={monoNowrap}>{p.next_free_ip ?? dashSr("no free IP")}</td>
                      {/* Catatan membungkus utuh seperti kartu
                          mobile (putaran 211): truncate + title
                          lama menyembunyikan ujung catatan dari
                          sentuh dan keyboard. */}
                      <td><span className={blockBreak}>{orDashSr(p.note, "no note")}</span></td>
                      <td className="text-right"><div className={rowActions}>
                        <Button size="sm" variant="quiet" blocked={globalWriteReason(isSuperadmin, p.olt_id) !== null}
                                aria-label={globalWriteReason(isSuperadmin, p.olt_id) ? `Edit pool ${labelOf(p)}: ${globalWriteReason(isSuperadmin, p.olt_id)}` : `Edit pool ${labelOf(p)}`} aria-haspopup="dialog" aria-expanded={edit?.id === p.id || (blocked?.action === "Edit pool" && blocked.rowId === p.id)}
                                onClick={() => openEdit(p)}>Edit</Button>
                        <Button size="sm" variant="dangerQuiet" blocked={globalWriteReason(isSuperadmin, p.olt_id) !== null}
                                aria-label={globalWriteReason(isSuperadmin, p.olt_id) ? `Delete pool ${labelOf(p)}: ${globalWriteReason(isSuperadmin, p.olt_id)}` : `Delete pool ${labelOf(p)}`} aria-haspopup="dialog" aria-expanded={del?.id === p.id}
                                onClick={() => setDel(p)}>Delete</Button>
                      </div></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className={cardGridMobile}>
              {q.data.items.map((p) => (
                <MobileCard key={p.id}>
                  <p className={cardTitle}>{masterNameOf(p)}</p>
                  {/* Subbaris mono berjarak 4px dari judul seperti
                      subbaris kartu VLAN dan profil TR-069: tanpa
                      jarak, CIDR menempel ke judul (putaran 113). */}
                  <p className={cardMetaFirst}>
                    <MetaSegments segments={[
                      <span key="c" className={monoNowrap}>{p.cidr}</span>,
                      poolKindLabel(p.kind),
                      masterScopeLabel(p.olt_id),
                    ]} />
                  </p>
                  <p className={cardMetaNext}>
                    <MetaSegments segments={[
                      <span key="u" className="whitespace-nowrap">Used <span className="font-mono-num">{nf.format(p.used_addresses)}</span> of <span className="font-mono-num">{nf.format(p.total_addresses)}</span></span>,
                      <span key="f" className="whitespace-nowrap">free <span className="font-mono-num">{nf.format(p.free_addresses)}</span></span>,
                    ]} />
                  </p>
                  <p className={cardMetaNext}>Next free IP {p.next_free_ip ? <span className={monoNowrap}>{p.next_free_ip}</span> : dashSr("no free IP")}</p>
                  {p.note && <p className={cardMetaNext}>{p.note}</p>}
                  <div className={cardActions}>
                    <Button size="sm" variant="secondary" className="w-full" blocked={globalWriteReason(isSuperadmin, p.olt_id) !== null}
                            aria-label={globalWriteReason(isSuperadmin, p.olt_id) ? `Edit pool ${labelOf(p)}: ${globalWriteReason(isSuperadmin, p.olt_id)}` : `Edit pool ${labelOf(p)}`} aria-haspopup="dialog" aria-expanded={edit?.id === p.id || (blocked?.action === "Edit pool" && blocked.rowId === p.id)}
                            onClick={() => openEdit(p)}>Edit</Button>
                    <Button size="sm" variant="danger" className="w-full" blocked={globalWriteReason(isSuperadmin, p.olt_id) !== null}
                            aria-label={globalWriteReason(isSuperadmin, p.olt_id) ? `Delete pool ${labelOf(p)}: ${globalWriteReason(isSuperadmin, p.olt_id)}` : `Delete pool ${labelOf(p)}`} aria-haspopup="dialog" aria-expanded={del?.id === p.id}
                            onClick={() => setDel(p)}>Delete</Button>
                  </div>
                </MobileCard>
              ))}
            </div>
          </>
        )}
      </NetTable>
      {(adding || edit) && (
        <Drawer title={edit ? `Edit pool ${labelOf(edit)}` : "Add IP pool"} onClose={() => { setEdit(null); setAdding(false); }}
                onSubmit={submit} busy={save.isPending} dirty={dirty} disabled={editGone || drawerBlock !== undefined || (edit ? !dirty : false)}
                /* Sebab kaki hanya sebelum percobaan kirim: sesudahnya
                   galat isian nama/CIDR tampil dan kalimat yang sama
                   di kaki menjadi duplikat (putaran 592). */
                disabledReason={!tried ? drawerBlock ?? (edit && !dirty ? "No changes to save yet." : undefined) : undefined}
                error={save.isError ? errText(save.error) : undefined}>
          {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This pool no longer appears in the list. It may have been deleted while you were editing, so it cannot be saved from here. Close this drawer and refresh the list.</NoticeBanner>}
          {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This pool changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
          <Field label="Pool name" required error={tried ? errors.name || undefined : undefined}><input className={input} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: WAN-Pool-1" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
          <Field label="CIDR range" required error={tried ? errors.cidr || undefined : undefined}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: 172.29.64.0/22" value={form.cidr} onChange={(e) => setForm({ ...form, cidr: e.target.value })} /></Field>
          <Field label="Type" error={errors.kind || undefined}>
            <select className={input} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value as PoolForm["kind"] })}>
              {!["wan", "management"].includes(form.kind) && <option value={form.kind} disabled>{poolKindLabel(form.kind)} (saved)</option>}
              <option value="wan">WAN</option><option value="management">Management</option>
            </select>
          </Field>
          <Field label="Gateway" error={tried ? errors.gateway || undefined : undefined}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="decimal" placeholder="Example: 172.29.64.1" value={form.gateway} onChange={(e) => setForm({ ...form, gateway: e.target.value })} /></Field>
          <Field label="Note (optional)" error={tried ? errors.note || undefined : undefined}><input className={input} autoComplete="off" value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field>
        </Drawer>
      )}
      {blocked && (
        <Confirm title={blocked.title} body={blocked.body} action={blocked.action} danger={false}
                 disabled
                 onClose={() => setBlocked(null)} onConfirm={() => setBlocked(null)} />
      )}
      {del && delShown && (
        <Confirm title={`Delete pool ${labelOf(delShown)}?`} body={delGone ? "This IP pool no longer appears in the list, so it cannot be deleted from here. Close this dialog and refresh the list." : globalWriteReason(isSuperadmin, delShown.olt_id) ?? `Pool ${labelOf(delShown)} (${delShown.cidr}) will be deleted.${delShown.olt_id === null ? " This is a global pool, so deleting it affects all OLTs." : ""} IPs already installed on ONUs do not change.`}
                 action="Delete" onClose={() => { setDel(null); remove.reset(); }} busy={remove.isPending}
                 disabled={delGone || globalWriteReason(isSuperadmin, delShown.olt_id) !== null}
                                  error={remove.isError ? errText(remove.error) : undefined}
                 onConfirm={() => remove.mutate(delShown.id, { onSuccess: () => { setDel(null); focusAddButton("olt-pool-add"); } })} />
      )}
    </TabShell>
  );
}

/* ---------------- ACL Remote ---------------- */

type AclForm = { name: string; cidr: string; purpose: "wan" | "management"; note: string };

export function OltAclsTab({ oltId }: { oltId: number }) {
  const { isSuperadmin } = useAuth();
  const [edit, setEdit] = useState<RemoteAcl | null>(null);
  const [adding, setAdding] = useState(false);
  const [del, setDel] = useState<RemoteAcl | null>(null);
  const { q, save, remove } = useCrud<RemoteAcl>("remote-acls", "/api/remote-acls", oltId, "Remote ACL", adding || edit !== null || del !== null);
  const labelOf = (row: RemoteAcl) => masterLabelOf(q.data?.items ?? [], row, !!q.data?.truncated);
  const liveDel = del ? liveRowById(q.data?.items, del.id) : undefined;
  /* Daftar terpotong tidak memvonis baris hilang (putaran 299, pola editGone). */
  const delGone = !!del && !!q.data && !q.data.truncated && liveDel === undefined;
  const delShown = liveDel ?? del;
  const [blocked, setBlocked] = useState<{ title: string; body: string; action: string; rowId?: number } | null>(null);
  const [form, setForm] = useState<AclForm>({ name: "", cidr: "", purpose: "wan", note: "" });
  const [initial, setInitial] = useState<AclForm>(form);
  const [tried, setTried] = useState(false);
  useEffect(() => { if (save.isError) save.reset(); }, [form]); // eslint-disable-line react-hooks/exhaustive-deps
  const open = (a: RemoteAcl | null) => {
    save.reset();
    setEdit(a); setAdding(a === null); setTried(false);
    const f = a ? { name: a.name, cidr: a.cidr, purpose: a.purpose, note: a.note ?? "" }
              : { name: "", cidr: "", purpose: "wan" as const, note: "" };
    setForm(f); setInitial(f);
  };
  /* Cakupan suntingan dipertahankan seperti pool di atas:
     baris global tidak berpindah menjadi baris OLT ini. */
  const scope = edit ? edit.olt_id : oltId;
  /* PATCH hanya field yang berubah dan validasi hanya atas
     field yang berubah, pola pool di atas: CIDR warisan
     (mis. IPv6 baris manual) dan purpose legacy tidak lagi
     mengunci suntingan nama/catatan (putaran 279). */
  const nameChanged = form.name.trim() !== initial.name.trim();
  const cidrChanged = form.cidr.trim() !== initial.cidr.trim();
  const purposeChanged = form.purpose !== initial.purpose;
  const noteChanged = (form.note.trim() || null) !== (initial.note.trim() || null);
  const dirty = nameChanged || cidrChanged || purposeChanged || noteChanged;
  const liveAcl = edit ? (q.data?.items ?? []).find((a) => a.id === edit.id) : undefined;
  /* Baris edit hilang dari daftar penuh (putaran 297,
     pola pool di atas). */
  const editGone = !!edit && q.isSuccess && !q.data?.truncated && !liveAcl;
  const conflict = snapshotConflict(initial, form,
    liveAcl ? { name: liveAcl.name, cidr: liveAcl.cidr, purpose: liveAcl.purpose, note: liveAcl.note ?? "" } : null,
    (k) => ({ name: nameChanged, cidr: cidrChanged, purpose: purposeChanged, note: noteChanged })[k]);
  /* Daftar terpotong menahan ganti nama dengan sebab
     belum terverifikasi (putaran 301, pola pool di atas):
     duplikat positif dari baris termuat tetap bukti,
     vonis bebasnya yang tidak bisa diberikan daftar
     sebagian. */
  const nameBlock = q.data?.truncated && (edit ? nameChanged : form.name.trim() !== "")
    ? "The ACL list is incomplete, so this name cannot be checked for duplicates yet. Keep the current name or try again when the full list loads."
    : undefined;
  const errors = {
    name: nameBlock ?? (!edit || nameChanged ? masterNameError(form.name, takenNames(q.data?.items, scope, edit?.id)) : ""),
    /* Purpose tersimpan di luar wan/management (baris
       legacy) tampil sebagai opsi cadangan nonaktif dan
       tetap tersimpan selama tidak diganti, sama seperti
       tipe pool (putaran 279). */
    purpose: purposeChanged && !["wan", "management"].includes(form.purpose)
      ? `Saved purpose "${aclPurposeLabel(form.purpose)}" is no longer supported; select WAN remote access or Management` : "",
    // ACL memakai _cidr backend tanpa syarat unicast:
    // 0.0.0.0/0 berarti semua sumber dan sah di sini.
    cidr: !edit || cidrChanged
      ? (!form.cidr.trim() ? "Required" : !cidrRange(form.cidr.trim()) ? "Enter a network CIDR without host bits, example 172.16.152.0/24" : "")
      : "",
    note: !edit || noteChanged ? masterNoteError(form.note) : "",
  };
  const submit = () => {
    if (editGone) return;
    if (nameBlock) { setTried(true); focusFirstInvalid(); return; }
    if (errors.name || errors.purpose || errors.cidr || errors.note) { setTried(true); focusFirstInvalid(); return; }
    const body = edit
      ? {
          ...(nameChanged ? { name: form.name.trim() } : {}),
          ...(cidrChanged ? { cidr: form.cidr.trim() } : {}),
          ...(purposeChanged ? { purpose: form.purpose } : {}),
          ...(noteChanged ? { note: form.note.trim() || null } : {}),
        }
      : { ...form, name: form.name.trim(), cidr: form.cidr.trim(), olt_id: scope, note: form.note.trim() || null };
    save.mutate(
      { id: edit?.id, body },
      { onSuccess: () => { setEdit(null); setAdding(false); } });
  };
  const addReason = guardListReason(q, "ACL");
  const openEdit = (a: RemoteAcl) => {
    const reason = globalWriteReason(isSuperadmin, a.olt_id);
    if (reason) { setBlocked({ title: `ACL ${labelOf(a)}`, body: reason, action: "Edit ACL", rowId: a.id }); return; }
    open(a);
  };
  return (
    <TabShell title="Remote ACL" description="Networks allowed for remote access. Applying them to the device awaits CLI command verification; this list feeds the choices in the WAN popup." action={(
      <Button id="olt-acl-add" variant="fiber" blocked={addReason !== null} aria-haspopup="dialog" aria-expanded={adding || blocked?.action === "Add ACL"}
              aria-label={addReason ? `Add ACL: ${addReason}` : undefined}
              onClick={() => (addReason ? setBlocked({ title: "Add ACL", body: addReason, action: "Add ACL" }) : open(null))}>Add ACL</Button>
    )}>
      <NetTable pending={q.isPending}>
      {/* Kartu ACL: bantalan 42 + judul 21 + dua baris meta 48 (22 + 26) + aksi 56 = 167px (putaran 159). */}
      {/* Penyegaran latar gagal tidak menghapus daftar lama:
          data terakhir tetap tampil dengan banner basi seperti
          TableCard, ErrorState penuh hanya tanpa data
          (putaran 125). */}
      {q.isError && q.data && (
        <div className="p-4 pb-0 max-lg:px-0">
          <StaleBanner onRetry={() => q.refetch()} busy={q.isFetching} />
        </div>
      )}
      <MasterListNote list={q.data} noun="remote ACLs" hint={null} className="m-4 max-lg:mx-0" />
      {q.isPending ? <NetTableSkeleton text="Loading ACLs…" cardHeight={171} />
        : q.isError && !q.data ? <ErrorState message={`Failed to load ACLs: ${errText(q.error)}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} />
        : q.data.items.length === 0 ? (
          <EmptyState icon={<ShieldCheck size={22} aria-hidden />} message="No remote ACLs yet." />
        ) : (
          <>
            <div className={tableScrollLg}>
              <table className={tblFixed}>
                <caption className="sr-only">Remote ACL list</caption>
                <thead><tr><th scope="col" className="w-[24%]">Name</th><th scope="col" className="w-[20%]">Network</th><th scope="col" className="w-[20%]">Purpose</th><th scope="col" className="w-[20%]">Note</th><th scope="col" className="w-[16%] text-right">Actions</th></tr></thead>
                <tbody>
                  {q.data.items.map((a) => (
                    <tr key={a.id}>
                      <td className={strongBreak}>{masterNameOf(a)}<span className="mt-0.5 block text-xs font-normal text-muted">{masterScopeLabel(a.olt_id)}</span></td>
                      {/* CIDR utuh sebaris seperti Rentang pool di atas. */}
                      <td className={monoNowrap}>{a.cidr}</td>
                      <td>{aclPurposeLabel(a.purpose)}</td>
                      {/* Catatan membungkus utuh seperti kartu
                          mobile (putaran 211), pola catatan pool. */}
                      <td><span className={blockBreak}>{orDashSr(a.note, "no note")}</span></td>
                      <td className="text-right"><div className={rowActions}>
                        <Button size="sm" variant="quiet" blocked={globalWriteReason(isSuperadmin, a.olt_id) !== null}
                                aria-label={globalWriteReason(isSuperadmin, a.olt_id) ? `Edit ACL ${labelOf(a)}: ${globalWriteReason(isSuperadmin, a.olt_id)}` : `Edit ACL ${labelOf(a)}`} aria-haspopup="dialog" aria-expanded={edit?.id === a.id || (blocked?.action === "Edit ACL" && blocked.rowId === a.id)}
                                onClick={() => openEdit(a)}>Edit</Button>
                        <Button size="sm" variant="dangerQuiet" blocked={globalWriteReason(isSuperadmin, a.olt_id) !== null}
                                aria-label={globalWriteReason(isSuperadmin, a.olt_id) ? `Delete ACL ${labelOf(a)}: ${globalWriteReason(isSuperadmin, a.olt_id)}` : `Delete ACL ${labelOf(a)}`} aria-haspopup="dialog" aria-expanded={del?.id === a.id}
                                onClick={() => setDel(a)}>Delete</Button>
                      </div></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className={cardGridMobile}>
              {q.data.items.map((a) => (
                <MobileCard key={a.id}>
                  <p className={cardTitle}>{masterNameOf(a)}</p>
                  <p className={`${cardMetaFirst} font-mono-num whitespace-nowrap`}>{a.cidr}</p>
                  <p className={cardMetaNext}><MetaSegments segments={[aclPurposeLabel(a.purpose), masterScopeLabel(a.olt_id)]} /></p>
                  {a.note && <p className={cardMetaNext}>{a.note}</p>}
                  <div className={cardActions}>
                    <Button size="sm" variant="secondary" className="w-full" blocked={globalWriteReason(isSuperadmin, a.olt_id) !== null}
                            aria-label={globalWriteReason(isSuperadmin, a.olt_id) ? `Edit ACL ${labelOf(a)}: ${globalWriteReason(isSuperadmin, a.olt_id)}` : `Edit ACL ${labelOf(a)}`} aria-haspopup="dialog" aria-expanded={edit?.id === a.id || (blocked?.action === "Edit ACL" && blocked.rowId === a.id)}
                            onClick={() => openEdit(a)}>Edit</Button>
                    <Button size="sm" variant="danger" className="w-full" blocked={globalWriteReason(isSuperadmin, a.olt_id) !== null}
                            aria-label={globalWriteReason(isSuperadmin, a.olt_id) ? `Delete ACL ${labelOf(a)}: ${globalWriteReason(isSuperadmin, a.olt_id)}` : `Delete ACL ${labelOf(a)}`} aria-haspopup="dialog" aria-expanded={del?.id === a.id}
                            onClick={() => setDel(a)}>Delete</Button>
                  </div>
                </MobileCard>
              ))}
            </div>
          </>
        )}
      </NetTable>
      {(adding || edit) && (
        <Drawer title={edit ? `Edit ACL ${labelOf(edit)}` : "Add ACL"} onClose={() => { setEdit(null); setAdding(false); }}
                onSubmit={submit} busy={save.isPending} dirty={dirty} disabled={editGone || nameBlock !== undefined || (edit ? !dirty : false)}
                disabledReason={!tried ? nameBlock ?? (edit && !dirty ? "No changes to save yet." : undefined) : undefined}
                error={save.isError ? errText(save.error) : undefined}>
          {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This ACL no longer appears in the list. It may have been deleted while you were editing, so it cannot be saved from here. Close this drawer and refresh the list.</NoticeBanner>}
          {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This ACL changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
          <Field label="ACL name" required error={tried ? errors.name || undefined : undefined}><input className={input} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: ACL-WAN" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
          <Field label="Network CIDR" required error={tried ? errors.cidr || undefined : undefined}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: 172.16.152.0/24" value={form.cidr} onChange={(e) => setForm({ ...form, cidr: e.target.value })} /></Field>
          <Field label="Purpose" error={errors.purpose || undefined}>
            <select className={input} value={form.purpose} onChange={(e) => setForm({ ...form, purpose: e.target.value as AclForm["purpose"] })}>
              {!["wan", "management"].includes(form.purpose) && <option value={form.purpose} disabled>{aclPurposeLabel(form.purpose)} (saved)</option>}
              <option value="wan">WAN remote access</option><option value="management">Management</option>
            </select>
          </Field>
          <Field label="Note (optional)" error={tried ? errors.note || undefined : undefined}><input className={input} autoComplete="off" value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field>
        </Drawer>
      )}
      {blocked && (
        <Confirm title={blocked.title} body={blocked.body} action={blocked.action} danger={false}
                 disabled
                 onClose={() => setBlocked(null)} onConfirm={() => setBlocked(null)} />
      )}
      {del && delShown && (
        <Confirm title={`Delete ACL ${labelOf(delShown)}?`} body={delGone ? "This ACL no longer appears in the list, so it cannot be deleted from here. Close this dialog and refresh the list." : globalWriteReason(isSuperadmin, delShown.olt_id) ?? `ACL ${labelOf(delShown)} (${delShown.cidr}) will be removed from the list.${delShown.olt_id === null ? " This is a global ACL, so removing it affects all OLTs." : ""}`}
                 action="Delete" onClose={() => { setDel(null); remove.reset(); }} busy={remove.isPending}
                 disabled={delGone || globalWriteReason(isSuperadmin, delShown.olt_id) !== null}
                                  error={remove.isError ? errText(remove.error) : undefined}
                 onConfirm={() => remove.mutate(delShown.id, { onSuccess: () => { setDel(null); focusAddButton("olt-acl-add"); } })} />
      )}
    </TabShell>
  );
}

/* ---------------- Profil VoIP ---------------- */

const CODECS = ["G.711", "G.729", "G.722"] as const;
type VoipForm = { name: string; sip_server: string; sip_port: number; codecs: string[]; is_default: boolean; note: string };

export function OltVoipTab({ oltId }: { oltId: number }) {
  const { isSuperadmin } = useAuth();
  const [edit, setEdit] = useState<VoipProfile | null>(null);
  const [adding, setAdding] = useState(false);
  const [del, setDel] = useState<VoipProfile | null>(null);
  const { q, save, remove } = useCrud<VoipProfile>("voip-profiles", "/api/voip-profiles", oltId, "VoIP Profile", adding || edit !== null || del !== null);
  const labelOf = (row: VoipProfile) => masterLabelOf(q.data?.items ?? [], row, !!q.data?.truncated);
  const liveDel = del ? liveRowById(q.data?.items, del.id) : undefined;
  /* Daftar terpotong tidak memvonis baris hilang (putaran 299, pola editGone). */
  const delGone = !!del && !!q.data && !q.data.truncated && liveDel === undefined;
  const delShown = liveDel ?? del;
  const [blocked, setBlocked] = useState<{ title: string; body: string; action: string; rowId?: number } | null>(null);
  const [form, setForm] = useState<VoipForm>({ name: "", sip_server: "", sip_port: 5060, codecs: ["G.711"], is_default: false, note: "" });
  const [initial, setInitial] = useState<VoipForm>(form);
  const [tried, setTried] = useState(false);
  useEffect(() => { if (save.isError) save.reset(); }, [form]); // eslint-disable-line react-hooks/exhaustive-deps
  const open = (v: VoipProfile | null) => {
    save.reset();
    setEdit(v); setAdding(v === null); setTried(false);
    const f = v ? { name: v.name, sip_server: v.sip_server, sip_port: v.sip_port, codecs: [...v.codecs], is_default: v.is_default, note: v.note ?? "" }
              : { name: "", sip_server: "", sip_port: 5060, codecs: ["G.711"], is_default: false, note: "" };
    setForm(f); setInitial(f);
  };
  const toggleCodec = (c: string) =>
    setForm({ ...form, codecs: form.codecs.includes(c) ? form.codecs.filter((x) => x !== c) : [...form.codecs, c] });
  /* Codec tersimpan di luar daftar CODECS (baris impor/legacy
     di JSONB) tampil tercentang berlabel (saved) supaya bisa
     dilepas: codec yatim lama tidak terlihat tetapi ikut
     terkirim dan ditolak backend pada suntingan lain
     (putaran 263, kelas akses yatim Users putaran 262). */
  const orphanCodecs = form.codecs.filter((c) => !(CODECS as readonly string[]).includes(c));
  /* Cakupan suntingan dipertahankan seperti pool/ACL. */
  const scope = edit ? edit.olt_id : oltId;
  /* PATCH hanya field yang berubah dan validasi hanya atas
     field yang berubah, pola pool/ACL di atas: server SIP
     warisan yang tidak lolos gerbang kini (mis. loopback
     tersimpan sebelum gerbang 269) dan daftar codec kosong
     hasil saringan respons backend tidak lagi mengunci
     suntingan nama/catatan (putaran 279). */
  const nameChanged = form.name.trim() !== initial.name.trim();
  const sipChanged = form.sip_server.trim() !== initial.sip_server.trim();
  const portChanged = form.sip_port !== initial.sip_port;
  const codecsChanged = [...form.codecs].sort().join(",") !== [...initial.codecs].sort().join(",");
  const defaultChanged = form.is_default !== initial.is_default;
  const noteChanged = (form.note.trim() || null) !== (initial.note.trim() || null);
  const dirty = nameChanged || sipChanged || portChanged || codecsChanged || defaultChanged || noteChanged;
  const liveVoip = edit ? (q.data?.items ?? []).find((v) => v.id === edit.id) : undefined;
  /* Baris edit hilang dari daftar penuh (putaran 297,
     pola pool/ACL di atas). */
  const editGone = !!edit && q.isSuccess && !q.data?.truncated && !liveVoip;
  const voipStr = (f: VoipForm) => ({ name: f.name, sip_server: f.sip_server, sip_port: String(f.sip_port), codecs: [...f.codecs].sort().join(","), is_default: String(f.is_default), note: f.note });
  const conflict = snapshotConflict(voipStr(initial), voipStr(form),
    liveVoip ? voipStr({ name: liveVoip.name, sip_server: liveVoip.sip_server, sip_port: liveVoip.sip_port, codecs: liveVoip.codecs, is_default: liveVoip.is_default, note: liveVoip.note ?? "" }) : null,
    (k) => ({ name: nameChanged, sip_server: sipChanged, sip_port: portChanged, codecs: codecsChanged, is_default: defaultChanged, note: noteChanged })[k]);
  /* Daftar terpotong menahan ganti nama dengan sebab
     belum terverifikasi (putaran 301, pola pool/ACL di
     atas). */
  const nameBlock = q.data?.truncated && (edit ? nameChanged : form.name.trim() !== "")
    ? "The VoIP profile list is incomplete, so this name cannot be checked for duplicates yet. Keep the current name or try again when the full list loads."
    : undefined;
  const errors = {
    name: nameBlock ?? (!edit || nameChanged ? masterNameError(form.name, takenNames(q.data?.items, scope, edit?.id)) : ""),
    // Server SIP dinilai backend normalize_host_token tanpa
    // loopback (dihubungi ONU): cek spasi lama meloloskan
    // 999.999.999.999, sip;evil, dan 127.0.0.1 menjadi
    // galat umum sesudah kirim (putaran 269).
    sip_server: !edit || sipChanged
      ? (!form.sip_server.trim() ? "Required"
        : !withinCodePoints(255)(form.sip_server.trim()) ? "Maximum 255 characters"
        : !hostTokenValid(form.sip_server, false) ? "Enter a valid hostname or unicast IPv4 address, not a loopback address" : "")
      : "",
    sip_port: !edit || portChanged
      ? (!Number.isInteger(form.sip_port) || form.sip_port < 1 || form.sip_port > 65535 ? "Port must be 1 to 65535" : "")
      : "",
    /* Codec yatim tetap terlihat dan bisa dilepas; galatnya
       hanya menahan bila daftar codec ikut berubah, karena
       hanya saat itu daftar terkirim dan dinilai backend. */
    codecs: !edit || codecsChanged
      ? (form.codecs.length === 0 ? "Select at least one codec"
        : orphanCodecs.length > 0 ? `Codec ${orphanCodecs.join(", ")} is no longer supported; uncheck it` : "")
      : "",
    note: !edit || noteChanged ? masterNoteError(form.note) : "",
  };
  const submit = () => {
    if (editGone) return;
    if (nameBlock) { setTried(true); focusFirstInvalid(); return; }
    if (errors.name || errors.sip_server || errors.sip_port || errors.codecs || errors.note) { setTried(true); focusFirstInvalid(); return; }
    const body = edit
      ? {
          ...(nameChanged ? { name: form.name.trim() } : {}),
          ...(sipChanged ? { sip_server: form.sip_server.trim() } : {}),
          ...(portChanged ? { sip_port: form.sip_port } : {}),
          ...(codecsChanged ? { codecs: form.codecs } : {}),
          ...(defaultChanged ? { is_default: form.is_default } : {}),
          ...(noteChanged ? { note: form.note.trim() || null } : {}),
        }
      : { ...form, name: form.name.trim(), sip_server: form.sip_server.trim(), olt_id: scope, note: form.note.trim() || null };
    save.mutate(
      { id: edit?.id, body },
      { onSuccess: () => { setEdit(null); setAdding(false); } });
  };
  const addReason = guardListReason(q, "VoIP profile");
  const openEdit = (v: VoipProfile) => {
    const reason = globalWriteReason(isSuperadmin, v.olt_id);
    if (reason) { setBlocked({ title: `VoIP profile ${labelOf(v)}`, body: reason, action: "Edit VoIP profile", rowId: v.id }); return; }
    open(v);
  };
  return (
    <TabShell title="VoIP Profiles" description="Master SIP servers for voice service. Enabling VoIP per ONU still goes through the VoIP action on ONU Detail." action={(
      <Button id="olt-voip-add" variant="fiber" blocked={addReason !== null} aria-haspopup="dialog" aria-expanded={adding || blocked?.action === "Add VoIP profile"}
              aria-label={addReason ? `Add VoIP profile: ${addReason}` : undefined}
              onClick={() => (addReason ? setBlocked({ title: "Add VoIP profile", body: addReason, action: "Add VoIP profile" }) : open(null))}>Add VoIP profile</Button>
    )}>
      <NetTable pending={q.isPending}>
      {/* Kartu VoIP: bantalan 42 + judul 21 + dua baris meta 48 (22 + 26) + aksi 56 = 167px (putaran 159). */}
      {/* Penyegaran latar gagal tidak menghapus daftar lama:
          data terakhir tetap tampil dengan banner basi seperti
          TableCard, ErrorState penuh hanya tanpa data
          (putaran 125). */}
      {q.isError && q.data && (
        <div className="p-4 pb-0 max-lg:px-0">
          <StaleBanner onRetry={() => q.refetch()} busy={q.isFetching} />
        </div>
      )}
      <MasterListNote list={q.data} noun="VoIP profiles" hint={null} className="m-4 max-lg:mx-0" />
      {q.isPending ? <NetTableSkeleton text="Loading VoIP profiles…" cardHeight={171} rowClass="h-[45px]" />
        : q.isError && !q.data ? <ErrorState message={`Failed to load profiles: ${errText(q.error)}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} />
        : q.data.items.length === 0 ? (
          <EmptyState icon={<PhoneCall size={22} aria-hidden />} message="No VoIP profiles yet." />
        ) : (
          <>
            <div className={tableScrollLg}>
              <table className={tblFixed}>
                <caption className="sr-only">VoIP profile list</caption>
                <thead><tr><th scope="col" className="w-[24%]">Name</th><th scope="col" className="w-[28%]">SIP Server</th><th scope="col" className="w-[18%]">Codecs</th><th scope="col" className="w-[14%]">Note</th><th scope="col" className="w-[16%] text-right">Actions</th></tr></thead>
                <tbody>
                  {q.data.items.map((v) => (
                    <tr key={v.id}>
                      <td className={strongBreak}>{masterNameOf(v)}{v.is_default && (
                        <TonePill tone="brand" dot={false} className="ml-2 align-middle">Default</TonePill>
                      )}<span className="mt-0.5 block text-xs font-normal text-muted">{masterScopeLabel(v.olt_id)}</span></td>
                      <td className={monoBreak}>{v.sip_server}:{v.sip_port}</td>
                      {/* Daftar codec kode teknis mono seperti
                          kolom angka lain (putaran 151). */}
                      <td className="font-mono-num">{v.codecs.join(", ")}</td>
                      <td><span className={blockBreak}>{orDashSr(v.note, "no note")}</span></td>
                      <td className="text-right"><div className={rowActions}>
                        <Button size="sm" variant="quiet" blocked={globalWriteReason(isSuperadmin, v.olt_id) !== null}
                                aria-label={globalWriteReason(isSuperadmin, v.olt_id) ? `Edit VoIP profile ${labelOf(v)}: ${globalWriteReason(isSuperadmin, v.olt_id)}` : `Edit VoIP profile ${labelOf(v)}`} aria-haspopup="dialog" aria-expanded={edit?.id === v.id || (blocked?.action === "Edit VoIP profile" && blocked.rowId === v.id)}
                                onClick={() => openEdit(v)}>Edit</Button>
                        <Button size="sm" variant="dangerQuiet" blocked={globalWriteReason(isSuperadmin, v.olt_id) !== null}
                                aria-label={globalWriteReason(isSuperadmin, v.olt_id) ? `Delete VoIP profile ${labelOf(v)}: ${globalWriteReason(isSuperadmin, v.olt_id)}` : `Delete VoIP profile ${labelOf(v)}`} aria-haspopup="dialog" aria-expanded={del?.id === v.id}
                                onClick={() => setDel(v)}>Delete</Button>
                      </div></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className={cardGridMobile}>
              {q.data.items.map((v) => (
                <MobileCard key={v.id}>
                  <p className={cardTitle}>{masterNameOf(v)}{v.is_default && (
                    <TonePill tone="brand" dot={false} className="ml-2 align-middle">Default</TonePill>
                  )}</p>
                  <p className={`${cardMetaFirst} ${monoBreak}`}>{v.sip_server}:{v.sip_port}</p>
                  <p className={cardMetaNext}><MetaSegments segments={[<span key="c">Codec <span className="font-mono-num">{v.codecs.join(", ")}</span></span>, masterScopeLabel(v.olt_id)]} /></p>
                  {v.note && <p className={cardMetaNext}>{v.note}</p>}
                  <div className={cardActions}>
                    <Button size="sm" variant="secondary" className="w-full" blocked={globalWriteReason(isSuperadmin, v.olt_id) !== null}
                            aria-label={globalWriteReason(isSuperadmin, v.olt_id) ? `Edit VoIP profile ${labelOf(v)}: ${globalWriteReason(isSuperadmin, v.olt_id)}` : `Edit VoIP profile ${labelOf(v)}`} aria-haspopup="dialog" aria-expanded={edit?.id === v.id || (blocked?.action === "Edit VoIP profile" && blocked.rowId === v.id)}
                            onClick={() => openEdit(v)}>Edit</Button>
                    <Button size="sm" variant="danger" className="w-full" blocked={globalWriteReason(isSuperadmin, v.olt_id) !== null}
                            aria-label={globalWriteReason(isSuperadmin, v.olt_id) ? `Delete VoIP profile ${labelOf(v)}: ${globalWriteReason(isSuperadmin, v.olt_id)}` : `Delete VoIP profile ${labelOf(v)}`} aria-haspopup="dialog" aria-expanded={del?.id === v.id}
                            onClick={() => setDel(v)}>Delete</Button>
                  </div>
                </MobileCard>
              ))}
            </div>
          </>
        )}
      </NetTable>
      {(adding || edit) && (
        <Drawer title={edit ? `Edit VoIP profile ${labelOf(edit)}` : "Add VoIP profile"} onClose={() => { setEdit(null); setAdding(false); }}
                onSubmit={submit} busy={save.isPending} dirty={dirty} disabled={editGone || nameBlock !== undefined || (edit ? !dirty : false)}
                disabledReason={!tried ? nameBlock ?? (edit && !dirty ? "No changes to save yet." : undefined) : undefined}
                error={save.isError ? errText(save.error) : undefined}>
          {editGone && <NoticeBanner tone="warn" role="status" className="mb-4">This VoIP profile no longer appears in the list. It may have been deleted while you were editing, so it cannot be saved from here. Close this drawer and refresh the list.</NoticeBanner>}
          {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This VoIP profile changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
          <Field label="Profile name" required error={tried ? errors.name || undefined : undefined}><input className={input} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: VoIP-Main" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
          <Field label="SIP Server" required error={tried ? errors.sip_server || undefined : undefined}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: sip.example.com" value={form.sip_server} onChange={(e) => setForm({ ...form, sip_server: e.target.value })} /></Field>
          <Field label="SIP Port" required error={tried ? errors.sip_port || undefined : undefined}><input className={monoInput} type="number" min={1} max={65535} inputMode="numeric" placeholder="Example: 5060" value={form.sip_port === 0 ? "" : form.sip_port} onChange={(e) => setForm({ ...form, sip_port: e.target.value === "" ? 0 : Number(e.target.value) })} /></Field>
          <FieldGroup label="Codec" required error={tried ? errors.codecs || undefined : undefined}>
            <div className="flex flex-wrap gap-4 py-1">
              {CODECS.map((c) => (
                /* Celah label 10px setoken CheckField bersama
                   (putaran 113); kotak centang size-5 setoken
                   keluarga centang bersama, size-4 lama di tab
                   ini dan drawer TR-069 satu-satunya yang lebih
                   kecil (putaran 177). */
                <label key={c} className="flex min-h-11 cursor-pointer items-center gap-2.5 rounded-sm px-2 text-sm transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-sunken active:scale-[0.99]">
                  <input type="checkbox" className={checkboxClass} checked={form.codecs.includes(c)} onChange={() => toggleCodec(c)} /> {c}
                </label>
              ))}
              {orphanCodecs.map((c) => (
                <label key={c} className="flex min-h-11 cursor-pointer items-center gap-2.5 rounded-sm px-2 text-sm transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-sunken active:scale-[0.99]">
                  <input type="checkbox" className={checkboxClass} checked onChange={() => toggleCodec(c)} /> {c} (saved)
                </label>
              ))}
            </div>
          </FieldGroup>
          <Field label="Note (optional)" error={tried ? errors.note || undefined : undefined}><input className={input} autoComplete="off" value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field>
          <CheckField label="Make this the default profile">
            <input type="checkbox" className={checkboxClass} checked={form.is_default} onChange={(e) => setForm({ ...form, is_default: e.target.checked })} />
          </CheckField>
        </Drawer>
      )}
      {blocked && (
        <Confirm title={blocked.title} body={blocked.body} action={blocked.action} danger={false}
                 disabled
                 onClose={() => setBlocked(null)} onConfirm={() => setBlocked(null)} />
      )}
      {del && delShown && (
        <Confirm title={`Delete VoIP profile ${labelOf(delShown)}?`} body={delGone ? "This VoIP profile no longer appears in the list, so it cannot be deleted from here. Close this dialog and refresh the list." : globalWriteReason(isSuperadmin, delShown.olt_id) ?? `Profile ${labelOf(delShown)} will be removed from the master list.${delShown.olt_id === null ? " This is a global profile, so removing it affects all OLTs." : ""}`}
                 action="Delete" onClose={() => { setDel(null); remove.reset(); }} busy={remove.isPending}
                 disabled={delGone || globalWriteReason(isSuperadmin, delShown.olt_id) !== null}
                                  error={remove.isError ? errText(remove.error) : undefined}
                 onConfirm={() => remove.mutate(delShown.id, { onSuccess: () => { setDel(null); focusAddButton("olt-voip-add"); } })} />
      )}
    </TabShell>
  );
}

/* ---------------- Lanjutan ---------------- */

/** Skeleton formulir Lanjutan mencerminkan formulir aslinya
 *  (grid interval, sakelar, tombol aksi): baris generik lama
 *  jauh lebih pendek dari formulirnya (putaran 125). Dipakai
 *  tab Lanjutan dan skeleton Detail OLT supaya keduanya tidak
 *  menyimpang (putaran 151). */
export function AdvancedFormSkeleton() {
  return (
    <>
      <p className="sr-only" role="status">Loading advanced settings…</p>
      <div aria-hidden>
        <div className="grid gap-x-4 sm:grid-cols-2 lg:grid-cols-3">
          {Array.from({ length: 5 }, (_, i) => (
            <div key={i} className="mb-3.5">
              {/* Label setinggi baris label Field (18px) dan
                  petunjuk durasi manusiawi di bawah isian:
                  tanpa keduanya tiap isian 24px lebih pendek
                  dari aslinya (putaran 139). */}
              <div className="mb-1.5 h-[18px] w-44 max-w-full bg-sunken" />
              <div className={skeletonField} />
              <div className="mt-1.5 h-4 w-24 bg-sunken" />
            </div>
          ))}
          <div className="mb-3.5 self-center">
            <div className="h-4 w-full bg-sunken" />
            <div className="mt-1.5 h-4 w-full bg-sunken" />
            <div className="mt-1.5 h-4 w-3/4 bg-sunken" />
            <div className="mt-1.5 hidden h-4 w-1/2 bg-sunken max-sm:block" />
          </div>
        </div>
        {/* Dua kartu sakelar dicerminkan sebagai kartu inset
            seperti bentuk akhirnya (CheckField + isian interval
            di kartu pertama, CheckField + catatan di kartu
            kedua): dua baris teks lama jauh lebih pendek dari
            kartunya dan formulir melompat saat data tiba
            (putaran 129). */}
        <div className="mt-4 grid items-start gap-4 sm:grid-cols-2">
          <div className={insetCardShell}>
            {/* CheckField asli bermargin bawah 6px dan Field di
                bawahnya bermargin 14px serta berpetunjuk durasi:
                cermin lama 46px lebih pendek dari kartunya
                (putaran 139). */}
            <div className={`${skeletonCheckRow} -mx-2`}>
              <div className={skeletonIcon} />
              <div className="h-4 w-52 max-w-full bg-sunken" />
            </div>
            <div className="mt-4 mb-3.5">
              <div className="mb-1.5 h-[18px] w-44 max-w-full bg-sunken" />
              <div className={skeletonField} />
              <div className="mt-1.5 h-4 w-24 bg-sunken" />
            </div>
          </div>
          <div className={insetCardShell}>
            <div className={`${skeletonCheckRow} -mx-2`}>
              <div className={skeletonIcon} />
              <div className="h-4 w-60 max-w-full bg-sunken" />
            </div>
            <div className="mt-4">
              <div className="h-4 w-full bg-sunken" />
              <div className="mt-1.5 h-4 w-full bg-sunken" />
              <div className="mt-1.5 h-4 w-3/4 bg-sunken" />
            </div>
          </div>
        </div>
        <div className="mt-6 flex flex-col gap-3 sm:flex-row">
          <div className="h-[42px] w-full rounded-md bg-sunken max-lg:h-11 sm:w-24" />
          <div className="h-[42px] w-full rounded-md bg-sunken max-lg:h-11 sm:w-52" />
        </div>
        {/* Catatan sebab Simpan mati di bawah tombol ikut
            dicerminkan (putaran 139). */}
        <div className="mt-1.5 h-[18px] w-64 max-w-full bg-sunken" />
      </div>
    </>
  );
}

export function OltAdvancedTab({ oltId, inactive = false, draft, onDraftChange }: {
  oltId: number; inactive?: boolean;
  /* Draft pengaturan global dimiliki halaman (putaran 287)
     supaya pindah tab/OLT tidak membuang suntingan. */
  draft: { form: AdvancedSettings | null; base: AdvancedSettings | null };
  onDraftChange: (d: { form: AdvancedSettings | null; base: AdvancedSettings | null }) => void;
}) {
  const { isSuperadmin } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [inactiveNote, setInactiveNote] = useState(false);
  const q = useQuery({ queryKey: ["advanced-settings"], queryFn: () => api<AdvancedSettings>("/api/olts/settings/advanced"), refetchInterval: draft.form !== null ? 15_000 : false });
  /* Snapshot awal suntingan (putaran 283): payload dan
     dirty dibandingkan ke snapshot ini, bukan data server
     terbaru, supaya suntingan Superadmin lain tidak
     ditimpa nilai basi. Form dan snapshot kini draft
     halaman (putaran 287). */
  const form = draft.form;
  const initial = draft.base;
  const setDraft = (nextForm: AdvancedSettings | null, nextBase: AdvancedSettings | null) =>
    onDraftChange({ form: nextForm, base: nextBase });
  const autoDeleteDescId = useId();
  const saveReasonId = useId();
  const save = useMutation({
    mutationFn: (body: Partial<AdvancedSettings>) =>
      api<AdvancedSettings>("/api/olts/settings/advanced", { method: "PATCH", json: body }),
    onSuccess: (data) => {
      qc.setQueryData(["advanced-settings"], data);
      setDraft(null, null);
      toast.success(data.requires_worker_restart
        ? "Saved. New intervals take effect after the worker restarts."
        : "Advanced settings saved");
    },
  });
  const saveConfig = useSaveOltConfig(oltId, () => toast.success("Save configuration job queued"));
  // Keadaan muat dan gagal tetap di dalam cangkang tab yang sama dengan
  // keadaan berhasil, supaya judul dan kartu tab tidak hilang sesaat.
  if (q.isPending) return (
    <TabShell title="Advanced" form>
      <AdvancedFormSkeleton />
    </TabShell>
  );
  // Penyegaran gagal dengan data lama tidak menghapus formulir:
  // nilai terakhir tetap tampil dengan banner basi (putaran 125).
  if (q.isError && !q.data) return <TabShell title="Advanced" form><ErrorState message={`Failed to load: ${errText(q.error)}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} /></TabShell>;
  const v = form ?? q.data;
  // Isian dikosongkan disimpan sebagai 0 dan ditampilkan kosong (bukan
  // angka 0 yang menyesatkan); Simpan mati sampai semua interval valid.
  /* Galat simpan lama dibersihkan saat isian berubah: banner
     galat di dalam kartu terbaca sebagai penilaian atas nilai
     yang baru diketik (pola putaran 125). */
  const clearSaveErrors = () => {
    if (save.isError) save.reset();
    if (saveConfig.errorText) saveConfig.reset();
  };
  const num = (key: keyof AdvancedSettings) => (e: React.ChangeEvent<HTMLInputElement>) => {
    clearSaveErrors();
    setDraft({ ...v, [key]: e.target.value === "" ? 0 : Number(e.target.value) }, initial ?? q.data);
  };
  const numVal = (n: number) => (n === 0 ? "" : n);
  // Padanan manusia untuk interval detik besar (900 terbaca sebagai
  // 15 menit tanpa hitung mental); di bawah semenit tidak perlu.
  const humanSecs = (n: number) => n >= 3600
    ? `Equals ${fmtDec(n / 3600, n % 3600 ? 1 : 0)} ${pluralUnit("hour", n / 3600)}`
    : n >= 60 ? `Equals ${fmtDec(n / 60, n % 60 ? 1 : 0)} ${pluralUnit("minute", n / 60)}` : "";
  const humanMins = (n: number) => n >= 60
    ? `Equals ${fmtDec(n / 60, n % 60 ? 1 : 0)} ${pluralUnit("hour", n / 60)}` : "";
  // Batas atas sama dengan skema backend AdvancedSettingsUpdate: tanpa
  // cek ini nilai di atas batas lolos di UI lalu ditolak 422 generik.
  // Interval simpan otomatis hanya wajib valid saat sakelarnya aktif;
  // saat mati isian dinonaktifkan dan nilai tersimpan yang terkirim,
  // supaya mematikan simpan otomatis tidak terhalang isian kosong.
  const base = initial ?? q.data;
  const fieldChanged = (k: keyof AdvancedSettings) => form !== null && form[k] !== base[k];
  const autoSaveMins = v.auto_save_config_minutes >= 5 && v.auto_save_config_minutes <= 1440
    ? v.auto_save_config_minutes : base.auto_save_config_minutes;
  /* Backend StrictInt: desimal seperti 30.5 lolos cek rentang
     lama lalu ditolak 422 umum, jadi keutuhan bilangan ikut
     dinilai di sini (putaran 265). */
  const intIn = (n: number, lo: number, hi: number) => Number.isInteger(n) && n >= lo && n <= hi;
  /* Hanya field yang berubah divalidasi (putaran 283):
     interval warisan di luar rentang tidak mengunci
     suntingan sakelar lain karena backend hanya menilai
     field terkirim. */
  const valid = (!fieldChanged("polling_status_seconds") || intIn(v.polling_status_seconds, 30, 3600))
    && (!fieldChanged("polling_metadata_seconds") || intIn(v.polling_metadata_seconds, 30, 3600))
    && (!fieldChanged("polling_optical_seconds") || intIn(v.polling_optical_seconds, 60, 86400))
    && (!fieldChanged("polling_unconfigured_seconds") || intIn(v.polling_unconfigured_seconds, 30, 3600))
    && (!fieldChanged("traffic_sample_minutes") || intIn(v.traffic_sample_minutes, 1, 60))
    && (!v.auto_save_config_enabled
      || (!(fieldChanged("auto_save_config_minutes") || fieldChanged("auto_save_config_enabled"))
        || intIn(v.auto_save_config_minutes, 5, 1440)));
  // Galat per isian di bawah isian itu sendiri (pola Field drawer lain),
  // bukan satu kalimat panjang di bawah formulir yang memaksa operator
  // mencocokkan rentang ke isian yang salah satu per satu.
  const rangeError = (changed: boolean, ok: boolean, text: string) => (changed && !ok ? text : undefined);
  const fieldErrors = {
    status: rangeError(fieldChanged("polling_status_seconds"), intIn(v.polling_status_seconds, 30, 3600), "Must be a whole number from 30 to 3,600 seconds"),
    metadata: rangeError(fieldChanged("polling_metadata_seconds"), intIn(v.polling_metadata_seconds, 30, 3600), "Must be a whole number from 30 to 3,600 seconds"),
    optical: rangeError(fieldChanged("polling_optical_seconds"), intIn(v.polling_optical_seconds, 60, 86400), "Must be a whole number from 60 to 86,400 seconds"),
    unconfigured: rangeError(fieldChanged("polling_unconfigured_seconds"), intIn(v.polling_unconfigured_seconds, 30, 3600), "Must be a whole number from 30 to 3,600 seconds"),
    traffic: rangeError(fieldChanged("traffic_sample_minutes"), intIn(v.traffic_sample_minutes, 1, 60), "Must be a whole number from 1 to 60 minutes"),
    autosave: rangeError(v.auto_save_config_enabled && (fieldChanged("auto_save_config_minutes") || fieldChanged("auto_save_config_enabled")), intIn(v.auto_save_config_minutes, 5, 1440), "Must be a whole number from 5 to 1,440 minutes"),
  };
  const toggle = (key: keyof AdvancedSettings) => (e: React.ChangeEvent<HTMLInputElement>) => {
    clearSaveErrors();
    setDraft({ ...v, [key]: e.target.checked }, initial ?? q.data);
  };
  /* Payload PATCH dibangun sekali untuk dirty dan kirim
     (pola pembangun tunggal putaran 283): menyalakan
     auto-save, mengubah interval, lalu mematikan lagi dari
     basis mati lama menghasilkan dirty true berpayload {}
     sehingga Save mengirim PATCH kosong dan mengaku
     tersimpan (putaran 285). Hanya field berubah yang
     dikirim (putaran 275); interval auto-save yang berubah
     selagi sakelarnya mati tidak dikirim. */
  const buildPayload = (): Partial<AdvancedSettings> => {
    const isi: Partial<AdvancedSettings> = {};
    if (!form) return isi;
    (Object.keys(form) as (keyof AdvancedSettings)[]).forEach((k) => {
      if (k === "requires_worker_restart" || form[k] === base[k]) return;
      if (k === "auto_save_config_minutes" && !form.auto_save_config_enabled) return;
      (isi as Record<string, unknown>)[k] = k === "auto_save_config_minutes" ? autoSaveMins : form[k];
    });
    return isi;
  };
  const payload = buildPayload();
  // Kotor hanya bila payload efektif tidak kosong (mengubah lalu
  // mengembalikan ke angka semula tidak lagi menyalakan Simpan).
  const dirty = Object.keys(payload).length > 0;
  /* Konflik suntingan bersamaan pada field yang sama
     dinyatakan, bukan ditimpa diam-diam (putaran 283). */
  const conflict = form !== null && (Object.keys(base) as (keyof AdvancedSettings)[])
    .some((k) => k !== "requires_worker_restart" && form[k] !== base[k] && q.data[k] !== base[k] && q.data[k] !== form[k]);
  return (
    <TabShell title="Advanced" form>
      {q.isError && <StaleBanner onRetry={() => q.refetch()} busy={q.isFetching} />}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">These settings changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
      {/* Pengaturan lanjutan berlaku global untuk semua OLT: backend hanya
          menerima perubahan dari Superadmin, jadi Admin melihatnya
          baca-saja (bukan tombol Simpan yang pasti ditolak 403). */}
      {/* Sebab peran terhubung ke fieldset-nya juga
          (putaran 330): catatan Superadmin di bawah tombol
          hanya terhubung ke tombol Simpan, jadi isian mati
          yang difokuskan pembaca layar tidak menyebut
          sebabnya. */}
      <fieldset disabled={!isSuperadmin} aria-describedby={!isSuperadmin ? saveReasonId : undefined} className="min-w-0">
      {/* Tiga kolom di desktop: lima isian interval mengisi dua baris
          3+2 dan sel terakhir diisi catatan keberlakuan interval yang
          sebelumnya menggantung di bawah formulir, jadi tidak ada lagi
          kolom kanan kosong di samping Interval sampel traffic dan
          urutan isian tidak berubah. */}
      {/* Petunjuk "Setara ..." lewat prop hint Field (putaran 199):
          span lepas lama tampil visual saja tanpa aria-describedby,
          jadi pembaca layar tidak mendengar padanan menit/jamnya
          saat isian difokuskan. Kelas span hint Field sama persis,
          tampilan tidak berubah. */}
      <div className="grid gap-x-4 sm:grid-cols-2 lg:grid-cols-3">
        <Field label="ONU status sync interval (seconds)" required error={fieldErrors.status} hint={humanSecs(v.polling_status_seconds) || undefined}><input id="advanced-status" className={monoInput} type="number" inputMode="numeric" min={30} max={3600} value={numVal(v.polling_status_seconds)} onChange={num("polling_status_seconds")} /></Field>
        <Field label="ONU metadata sync interval (seconds)" required error={fieldErrors.metadata} hint={humanSecs(v.polling_metadata_seconds) || undefined}><input id="advanced-metadata" className={monoInput} type="number" inputMode="numeric" min={30} max={3600} value={numVal(v.polling_metadata_seconds)} onChange={num("polling_metadata_seconds")} /></Field>
        <Field label="Optical and metrics sync interval (seconds)" required error={fieldErrors.optical} hint={humanSecs(v.polling_optical_seconds) || undefined}><input id="advanced-optical" className={monoInput} type="number" inputMode="numeric" min={60} max={86400} value={numVal(v.polling_optical_seconds)} onChange={num("polling_optical_seconds")} /></Field>
        <Field label="Unconfigured scan interval (seconds)" required error={fieldErrors.unconfigured} hint={humanSecs(v.polling_unconfigured_seconds) || undefined}><input id="advanced-unconfigured" className={monoInput} type="number" inputMode="numeric" min={30} max={3600} value={numVal(v.polling_unconfigured_seconds)} onChange={num("polling_unconfigured_seconds")} /></Field>
        <Field label="Traffic sample interval (minutes)" required error={fieldErrors.traffic} hint={humanMins(v.traffic_sample_minutes) || undefined}><input id="advanced-traffic" className={monoInput} type="number" inputMode="numeric" min={1} max={60} value={numVal(v.traffic_sample_minutes)} onChange={num("traffic_sample_minutes")} /></Field>
        <p className={`mb-3.5 self-center ${mutedText}`}>Interval changes apply after the worker restarts. The auto-save and auto-delete switches apply immediately.</p>
      </div>
      {/* items-start: tinggi kartu mengikuti isi. Tanpa itu kartu Hapus
          otomatis meregang setinggi kartu Simpan otomatis dan menyisakan
          ruang kosong besar di bawah teksnya (tangkapan putaran 47). */}
      {/* Bantalan kartu sakelar insetCardShell 20/24px setoken kartu
          sisipan Detail ONU dan Graph Data: p-5 rata lama membuat
          kedua kartu ini satu-satunya kartu sisipan berbantalan
          desktop 20px (putaran 237); cermin skeletonnya ikut. */}
      <div className="mt-4 grid items-start gap-4 sm:grid-cols-2">
        <div className={insetCardShell}>
          <CheckField inset label="Save OLT configuration automatically">
            <input type="checkbox" className={checkboxClass} checked={v.auto_save_config_enabled} onChange={toggle("auto_save_config_enabled")} />
          </CheckField>
          <div className="mt-4">
            <Field label="Auto-save interval (minutes)" required={v.auto_save_config_enabled} error={fieldErrors.autosave} hint={v.auto_save_config_enabled ? humanMins(v.auto_save_config_minutes) || undefined : "Enable Save OLT configuration automatically to change this interval."}><input id="advanced-autosave" className={monoInput} type="number" inputMode="numeric" min={5} max={1440} disabled={!v.auto_save_config_enabled} value={numVal(v.auto_save_config_minutes)} onChange={num("auto_save_config_minutes")} /></Field>
          </div>
        </div>
        <div className={insetCardShell}>
          {/* Keterangan akibat sakelar terhubung aria-describedby
              (putaran 199): paragraf lepas lama tidak terbaca saat
              kotak centang difokuskan, padahal ia menjelaskan
              penghapusan lunak yang diaktifkan sakelar ini. */}
          <CheckField inset label="Automatically delete ONUs missing from the OLT">
            <input type="checkbox" className={checkboxClass} aria-describedby={autoDeleteDescId} checked={v.auto_delete_missing_enabled} onChange={toggle("auto_delete_missing_enabled")} />
          </CheckField>
          <p id={autoDeleteDescId} className={`mt-4 ${mutedText}`}>ONUs no longer in the OLT inventory are soft-deleted at sync, guarded by a complete snapshot and mass-disappearance checks.</p>
        </div>
      </div>
      {/* Galat simpan di dalam kartu memakai keluarga banner
          halaman yang sama: teks merah lepas mt-2 lama terbaca
          galat isian padahal seluruh simpanan gagal (putaran 115). */}
      {save.isError && <NoticeBanner tone="down" className="mt-4">{errText(save.error)}</NoticeBanner>}
      {saveConfig.errorText && <NoticeBanner tone="down" className="mt-4">Save configuration to OLT failed: {saveConfig.errorText}</NoticeBanner>}
      </fieldset>
      <div className="mt-6 flex flex-col gap-3 sm:flex-row sm:flex-wrap">
        {/* Sebab Simpan mati terhubung ke tombolnya (title +
            aria-describedby) setoken InlineSettingCard dan kaki
            DrawerShell (putaran 201): catatan di bawah tombol lama
            hanya tampil visual tanpa kaitan ke kontrolnya. Sebab
            peran dan belum berubah dihubungkan ke catatan itu;
            sebab tidak sah kini terhalang berlabel dan kliknya
            memfokuskan isian galatnya (putaran 307). */}
        {/* Isian tidak sah: Save terhalang, bukan mati diam
            (putaran 307, pola Pratinjau Graph Data): kliknya
            memindahkan fokus ke isian interval pertama yang
            galat, dan sebabnya terbaca di nama aksesibelnya.
            Sebab peran dan belum-berubah tetap disabled +
            catatan terhubung di bawah. */}
        <Button variant="fiber" className={btnWide} busy={save.isPending} disabled={!dirty || !isSuperadmin}
                blocked={dirty && isSuperadmin && !valid}
                aria-label={dirty && isSuperadmin && !valid ? "Save: fix the highlighted interval fields first" : undefined}
                title={!isSuperadmin ? "These settings apply globally to all OLTs; only a Superadmin can change them." : dirty && !valid ? "Fix the highlighted interval fields first." : isSuperadmin && !dirty && !save.isPending ? "No changes to save yet." : undefined}
                aria-describedby={!isSuperadmin || (isSuperadmin && !dirty) ? saveReasonId : undefined}
                onClick={() => {
                  if (!form) return;
                  if (!valid) {
                    const firstInvalid = fieldErrors.status ? "advanced-status"
                      : fieldErrors.metadata ? "advanced-metadata"
                      : fieldErrors.optical ? "advanced-optical"
                      : fieldErrors.unconfigured ? "advanced-unconfigured"
                      : fieldErrors.traffic ? "advanced-traffic" : "advanced-autosave";
                    document.getElementById(firstInvalid)?.focus();
                    return;
                  }
                  save.mutate(payload);
                }}>Save</Button>
        {dirty && <Button variant="secondary" className={btnWide} onClick={() => setDraft(null, null)}>Discard changes</Button>}
        {/* Simpan konfigurasi adalah job perangkat: OLT
            nonaktif ditolak 409 backend, jadi tombolnya
            terhalang berpenjelasan (putaran 273). */}
        <Button className={btnWide} blocked={inactive} busy={saveConfig.busy} disabled={saveConfig.busy}
                aria-label={inactive ? "Save configuration to OLT: this OLT is inactive, enable it in OLT Management first" : undefined}
                onClick={() => (inactive ? setInactiveNote(true) : saveConfig.start())}>Save configuration to OLT</Button>
      </div>
      {inactiveNote && inactive && (
        <NoticeBanner tone="neutral" role="status" className="mt-4">
          This OLT is inactive, so its configuration cannot be saved to the device. Enable it in OLT Management first.
        </NoticeBanner>
      )}
      {/* Simpan mati karena belum ada perubahan dinyatakan seperti
          kaki DrawerShell; sebab tidak sah sudah terbaca di galat
          per isian, sebab peran di catatan Superadmin di bawah. */}
      {isSuperadmin && !dirty && <p id={saveReasonId} className={`mt-1.5 ${mutedText}`}>No changes to save yet.</p>}
      {!isSuperadmin && <p id={saveReasonId} className={`mt-1.5 ${mutedText}`}>These settings apply globally to all OLTs; only a Superadmin can change them.</p>}
    </TabShell>
  );
}

/* ---------------- Editor Pengaturan OLT ---------------- */

export function OltSettingsModal({ oltId, ponPorts = [], onClose }: { oltId: number; ponPorts?: PonPort[]; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  /* Modal selalu terbuka selama terpasang: penyegaran berkala
     memberi makan banner konflik baseline (putaran 289). */
  const q = useQuery({ queryKey: ["olt-settings", oltId], queryFn: () => api<OltSettings>(`/api/olts/${oltId}/settings`), refetchInterval: 15_000 });
  /* Daftar OLT untuk cerminan indeks unik host+CLI port:
     tabrakan dengan OLT aktif lain ditahan di isian, bukan
     menjadi 409 umum sesudah kirim (putaran 273). */
  const oltsQ = useQuery({ queryKey: ["olts"], queryFn: () => apiList<Olt>("/api/olts"), refetchInterval: 15_000 });
  const [form, setForm] = useState<Record<string, string>>({});
  const [tried, setTried] = useState(false);
  const save = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      api<OltSettings>(`/api/olts/${oltId}/settings`, { method: "PATCH", json: body }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["olt-settings", oltId] });
      qc.invalidateQueries({ queryKey: ["olts", oltId, "detail"] });
      toast.success("OLT settings saved");
      onClose();
    },
  });
  /* Baseline dibekukan saat data pertama tiba (putaran
     285): penilaian berubah lama membaca q.data hidup
     sehingga refetch fokus menggeser baseline diam-diam
     dan suntingan bersamaan tertimpa tanpa dinyatakan.
     q.data hidup tetap dipakai untuk banner konflik.
     Hooks ini wajib di atas return muat/gagal di bawah:
     hooks sesudah early return membuat drawer crash
     "Rendered more hooks" saat cache dingin atau galat
     lalu sukses (putaran 287). */
  const [base, setBase] = useState<OltSettings | null>(null);
  useEffect(() => { if (q.data && base === null) setBase(q.data); }, [q.data, base]);
  /* Galat simpan server dibersihkan saat isian berubah, pola
     yang sama dengan drawer network di berkas ini. */
  useEffect(() => { if (save.isError) save.reset(); }, [form]); // eslint-disable-line react-hooks/exhaustive-deps
  // Keadaan muat dan gagal tetap di dalam drawer yang sama supaya tidak
  // muncul sebagai blok lepas di halaman dan selalu bisa ditutup.
  if (q.isPending) return (
    <Drawer title="Edit OLT settings" onClose={onClose} onSubmit={() => {}} disabled>
      {/* Skeleton mencerminkan grup isian drawer aslinya, bukan
          tiga baris generik (putaran 125). */}
      <p className="sr-only" role="status">Loading settings…</p>
      <div aria-hidden>
        {/* Grup dan hitungan isian mengikuti drawer aslinya
            (Koneksi, Kredensial, Ambang dan batas, Modul):
            sepuluh isian polos lama tanpa kepala grup membuat
            isi drawer melompat jauh saat data tiba, dan label
            setinggi baris label Field (18px) (putaran 139). */}
        {/* mb-4 mengikuti groupHead asli (putaran 169). */}
        <div className="mb-4 h-4 w-20 bg-sunken" />
        {Array.from({ length: 2 }, (_, i) => (
          <div key={i} className="mb-3.5">
            <div className="mb-1.5 h-[18px] w-36 max-w-full bg-sunken" />
            <div className={skeletonField} />
          </div>
        ))}
        <div className={formGrid2}>
          {Array.from({ length: 2 }, (_, i) => (
            <div key={i} className="mb-3.5">
              <div className="mb-1.5 h-[18px] w-28 max-w-full bg-sunken" />
              <div className={skeletonField} />
            </div>
          ))}
        </div>
        <div className="mt-6 mb-4 h-4 w-24 bg-sunken" />
        {/* Catatan grup membungkus dua baris pada sheet
            mobile (putaran 163). */}
        <div className="mb-3 h-9 w-full bg-sunken sm:h-[18px]" />
        {/* Urutan asli: empat isian kredensial, centang hapus
            enable, isian community tulis, centang hapus
            community, isian catatan koneksi (putaran 163). */}
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className="mb-3.5">
            <div className="mb-1.5 h-[18px] w-40 max-w-full bg-sunken" />
            <div className={skeletonField} />
          </div>
        ))}
        <div className={skeletonCheckRow}>
          <div className={skeletonIcon} />
          <div className="h-4 w-56 max-w-full bg-sunken" />
        </div>
        <div className="mb-3.5">
          <div className="mb-1.5 h-[18px] w-40 max-w-full bg-sunken" />
          <div className={skeletonField} />
        </div>
        <div className={skeletonCheckRow}>
          <div className={skeletonIcon} />
          <div className="h-4 w-56 max-w-full bg-sunken" />
        </div>
        <div className="mb-3.5">
          <div className="mb-1.5 h-[18px] w-32 max-w-full bg-sunken" />
          <div className={skeletonField} />
        </div>
        <div className="mt-6 mb-4 h-4 w-32 bg-sunken" />
        <div className={formGrid2}>
          {Array.from({ length: 4 }, (_, i) => (
            <div key={i} className="mb-3.5">
              <div className="mb-1.5 h-[18px] w-40 max-w-full bg-sunken" />
              <div className={skeletonField} />
              {/* Isian ketiga membawa catatan di bawahnya
                  (putaran 163). */}
              {i === 2 && <div className="mt-1 h-8 w-full bg-sunken sm:h-4" />}
            </div>
          ))}
        </div>
        {Array.from({ length: 2 }, (_, i) => (
          <div key={i} className="mb-3.5">
            <div className="mb-1.5 h-[18px] w-44 max-w-full bg-sunken" />
            <div className={skeletonField} />
          </div>
        ))}
        <div className="mt-6 mb-4 h-4 w-16 bg-sunken" />
        {Array.from({ length: 2 }, (_, i) => (
          <div key={i} className={skeletonCheckRow}>
            <div className={skeletonIcon} />
            <div className="h-4 w-40 max-w-full bg-sunken" />
          </div>
        ))}
      </div>
    </Drawer>
  );
  if (q.isError && !q.data) return (
    <Drawer title="Edit OLT settings" onClose={onClose} onSubmit={() => {}} disabled>
      <ErrorState message={`Failed to load: ${errText(q.error)}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} />
    </Drawer>
  );
  const d = base ?? q.data;
  const liveD = q.data;
  const val = (key: string, fallback: string) => form[key] ?? fallback;
  const set = (key: string) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [key]: e.target.value });
  const setVal = (key: string) => (v: string) => setForm({ ...form, [key]: v });
  /* Dirty dinilai dari body PATCH efektif di bawah
     (putaran 283), bukan perbandingan mentah: spasi tepi
     nama tidak lagi mengaktifkan Save untuk PATCH kosong. */
  // Isian angka/nama yang dikosongkan tidak boleh diam-diam dilewati
  // body (Simpan tampak berhasil padahal nilai lama bertahan): galat
  // tampil di bawah isian dan pengiriman berhenti.
  const portError = (v: string) =>
    !/^\d+$/.test(v) || Number(v) < 1 || Number(v) > 65535 ? "Port must be 1 to 65535" : "";
  const numError = (v: string) => (v.trim() === "" || !Number.isFinite(Number(v)) ? "Must be a number" : "");
  // Rentang yang sama dengan skema backend (-40 s.d. di bawah 0 dBm,
  // domain Rx sah; ambang >= 0 membuat semua ONU masuk perhatian), dan
  // ambang kritis harus di bawah ambang peringatan (lebih negatif):
  // tanpa cek silang ini pasangan terbalik tersimpan dan peringatan
  // tidak pernah mendahului kritis.
  const dbmError = (v: string) =>
    numError(v) || (Number(v) < -40 || Number(v) >= 0 ? "Must be -40 to below 0 dBm" : "");
  /* Cerminan gerbang backend pengaturan OLT (putaran 269):
     nama clean_name maks 100 tanpa kontrol; host IPv4
     unicast kanonis (normalize_ipv4 service, loopback sah
     untuk lab); username CLI token tanpa spasi; kredensial
     spasi-saja ditolak service sebagai kosong; community
     tanpa kontrol maks 255 sesudah strip; catatan koneksi
     maks 255 tanpa NUL; token NTP host sah tanpa loopback.
     Bentuk lama hanya menilai wajib-isi/format kasar,
     sisanya menjadi galat umum sesudah kirim. */
  /* Kredensial terkirim mentah (spasi tepi berarti), jadi
     batasnya dinilai pada nilai mentah per code point
     seperti max_length pydantic (putaran 283): penilaian
     ter-trim UTF-16 lama meloloskan tempelan mentah lewat
     batas menjadi 422 umum dan menolak kredensial astral
     sah di separuh batasnya. */
  const credentialError = (v: string, max: number, control: boolean) =>
    v === "" ? ""
    : v.trim() === "" ? "Must not be spaces only"
    : control && unsafeTextError(v) ? unsafeTextError(v)!
    : !withinCodePoints(max)(v) ? `Maximum ${max} characters` : "";
  /* Nilai tersimpan warisan yang tidak lagi sah (host bukan
     IPv4, port/ambang/NTP di luar gerbang kini) tidak boleh
     mengunci suntingan field lain: backend PATCH hanya
     menilai field yang dikirim dan pasangan ambang hanya
     bila disentuh (putaran 55), dan body di bawah hanya
     mengirim field yang berubah. Gerbang field tersimpan
     karena itu hanya menilai nilai yang benar-benar berubah
     (putaran 273, pola host warisan putaran 272). */
  const hostChanged = form.host !== undefined && form.host.trim() !== d.host;
  const numChanged = (k: string, stored: number) =>
    form[k] !== undefined && Number(form[k]) !== stored;
  const ntpChanged = form.ntp_servers !== undefined
    && form.ntp_servers.split(",").map((x) => x.trim()).filter(Boolean).join(",") !== d.ntp_servers.join(",");
  const thresholdTouched = numChanged("signal_warn_dbm", d.signal_warn_dbm)
    || numChanged("signal_critical_dbm", d.signal_critical_dbm);
  /* Nama dinilai sesudah trim dan hanya bila hasil trimnya
     berubah: bantalan spasi nama tersimpan yang sah tidak
     lagi menjadi 422 max_length mentah backend, dan nama
     terkirim selalu bentuk ter-trimnya (putaran 273). */
  const nameChanged = form.name !== undefined && form.name.trim() !== d.name;
  const noteChanged = form.connection_note !== undefined && form.connection_note !== (d.connection_note ?? "");
  const rejectChanged = form.reject_below_dbm !== undefined
    && (form.reject_below_dbm === "" ? d.reject_below_dbm !== null : Number(form.reject_below_dbm) !== d.reject_below_dbm);
  const igmpChanged = form.max_igmp_channels !== undefined
    && (form.max_igmp_channels === "" ? d.max_igmp_channels !== null : Number(form.max_igmp_channels) !== d.max_igmp_channels);
  /* Lantai kapasitas default: PON tanpa override sendiri
     tidak boleh diturunkan di bawah jumlah ONU-nya kini.
     Lantai ONU ID terbesar tidak dibawa data PON frontend,
     jadi sebabnya menyebut pemeriksaan server itu apa
     adanya (putaran 273). */
  const capacityFloor = ponPorts.filter((p) => p.max_onus === null)
    .reduce((max, p) => Math.max(max, p.onu_count), 0);
  const maxOnuChanged = numChanged("max_onu_per_port", d.max_onu_per_port);
  const maxOnuValue = Number(val("max_onu_per_port", String(d.max_onu_per_port)));
  /* Tabrakan host+CLI port dengan OLT belum terhapus lain:
     pasangan efektif dinilai hanya bila host atau port CLI
     berubah, sama seperti indeks unik parsial backend. */
  const cliPortChanged = numChanged("cli_port", d.cli_port);
  const effectiveHost = hostChanged ? form.host.trim() : d.host;
  const effectiveCliPort = cliPortChanged ? Number(form.cli_port) : d.cli_port;
  const hostCollision = (hostChanged || cliPortChanged) && Number.isInteger(effectiveCliPort)
    ? (oltsQ.data?.items ?? []).find((o) => o.id !== oltId && o.host === effectiveHost && o.cli_port === effectiveCliPort)
    : undefined;
  /* Pending dan error dibedakan: keadaan error lama berbunyi
     "has not loaded yet" dan host tidak bisa diubah tanpa
     menutup drawer; error menyebut kegagalannya dan daftar
     bisa dicoba lagi dari banner di bawah (putaran 285). */
  const collisionError = hostCollision
    ? `OLT ${masterNameOf(hostCollision)} already uses ${effectiveHost}:${effectiveCliPort}`
    : (hostChanged || cliPortChanged) && oltsQ.data?.truncated
      ? `The OLT list is incomplete (first ${nf.format(oltsQ.data.items.length)} of ${nf.format(oltsQ.data.total ?? 0)} loaded), so this address and CLI port cannot be checked for duplicates yet`
      : (hostChanged || cliPortChanged) && !oltsQ.data
        ? oltsQ.isError
          ? "The OLT list failed to load, so this address and CLI port cannot be checked for duplicates yet"
          : "The OLT list has not loaded yet, so this address and CLI port cannot be checked for duplicates"
        : "";
  const errors = {
    name: nameChanged ? masterNameError(form.name, []) : "",
    host: !hostChanged ? "" : !val("host", d.host).trim() ? "Required" : !ipv4HostValid(val("host", d.host)) ? "Enter a valid unicast IPv4 address" : collisionError,
    cli_username: val("cli_username", "") === "" ? ""
      : /\s/.test(val("cli_username", "")) ? "CLI username must not contain spaces"
      : unsafeTextError(val("cli_username", "")) ? unsafeTextError(val("cli_username", ""))!
      : !withinCodePoints(100)(val("cli_username", "").trim()) ? "Maximum 100 characters" : "",
    /* Kata sandi CLI dan enable berkarakter kontrol kini
       ditolak backend 422 (putaran 288): gerbang kontrol
       credentialError dinyalakan untuk keduanya supaya
       galatnya menempel di isian, bukan galat umum sesudah
       kirim. Spasi tetap sah di kata sandi perangkat. */
    cli_password: credentialError(val("cli_password", ""), 1024, true),
    snmp_community: credentialError(val("snmp_community", ""), 255, true),
    /* Enable password spasi-saja ditolak service sebagai
       kosong: gerbangnya sama dengan kredensial lain,
       bukan hanya panjang (putaran 273). */
    cli_enable_password: credentialError(val("cli_enable_password", ""), 1024, true),
    snmp_community_rw: credentialError(val("snmp_community_rw", ""), 255, true),
    connection_note: !noteChanged ? ""
      : val("connection_note", d.connection_note ?? "").includes("\u0000") || !isWellFormedText(val("connection_note", d.connection_note ?? "")) ? "Must not contain invalid characters"
      : !withinCodePoints(255)(val("connection_note", d.connection_note ?? "")) ? "Maximum 255 characters" : "",
    cli_port: cliPortChanged ? (portError(val("cli_port", String(d.cli_port))) || (!hostChanged ? collisionError : "")) : "",
    snmp_port: numChanged("snmp_port", d.snmp_port) ? portError(val("snmp_port", String(d.snmp_port))) : "",
    signal_warn_dbm: numChanged("signal_warn_dbm", d.signal_warn_dbm) ? dbmError(val("signal_warn_dbm", String(d.signal_warn_dbm))) : "",
    signal_critical_dbm: (numChanged("signal_critical_dbm", d.signal_critical_dbm) ? dbmError(val("signal_critical_dbm", String(d.signal_critical_dbm))) : "")
      || (thresholdTouched
        && Number(val("signal_critical_dbm", String(d.signal_critical_dbm))) >= Number(val("signal_warn_dbm", String(d.signal_warn_dbm)))
        ? "Critical threshold must be below the warning threshold" : ""),
    reject_below_dbm: !rejectChanged || val("reject_below_dbm", "").trim() === ""
      ? "" : dbmError(val("reject_below_dbm", "")),
    max_igmp_channels: !igmpChanged || val("max_igmp_channels", "").trim() === ""
      ? "" : (!/^\d+$/.test(val("max_igmp_channels", "")) || Number(val("max_igmp_channels", "")) < 1 || Number(val("max_igmp_channels", "")) > 1024
        ? "Must be 1 to 1024" : ""),
    max_onu_per_port: !maxOnuChanged ? ""
      : (!/^\d+$/.test(val("max_onu_per_port", String(d.max_onu_per_port))) || maxOnuValue < 1 || maxOnuValue > 256)
        ? "Must be 1 to 256"
        : maxOnuValue < capacityFloor
          ? `Must be at least ${capacityFloor} because a PON without its own capacity already has ${capacityFloor} ONUs; the server also checks the largest ONU ID`
          : "",
    // Cerminan skema backend: maks 8 token host/IP dinilai
    // normalize_host_token tanpa loopback (token dihubungi
    // OLT, 127.0.0.1 menunjuk OLT itu sendiri).
    ntp_servers: (() => {
      if (!ntpChanged) return "";
      const tokens = val("ntp_servers", d.ntp_servers.join(", ")).split(",").map((x) => x.trim()).filter(Boolean);
      if (tokens.length > 8) return "At most 8 NTP servers";
      const bad = tokens.find((t) => !withinCodePoints(255)(t) || !hostTokenValid(t, false));
      if (bad) return `NTP server "${bad}" is not a valid hostname or unicast IPv4 address`;
      return "";
    })(),
  };
  const buildBody = (): Record<string, unknown> => {
    const body: Record<string, unknown> = {};
    if (nameChanged) body.name = form.name.trim();
    const textKeys = ["cli_username", "cli_password", "snmp_community"];
    for (const k of textKeys) if (form[k]) body[k] = form[k];
    /* Host tak berubah tidak dikirim ulang: host warisan
       bukan IPv4 yang diketik ulang sama persis ditolak
       validator backend padahal tidak ada perubahan
       (putaran 273). */
    if (hostChanged) body.host = form.host.trim();
    // Kredensial opsional: nilai baru menang atas flag hapus bila
    // keduanya terisi; flag hapus hanya dikirim bila tidak ada nilai baru.
    if (form.cli_enable_password) body.cli_enable_password = form.cli_enable_password;
    else if (form.clear_cli_enable_password === "1") body.clear_cli_enable_password = true;
    if (form.snmp_community_rw) body.snmp_community_rw = form.snmp_community_rw;
    else if (form.clear_snmp_community_rw === "1") body.clear_snmp_community_rw = true;
    if (igmpChanged) {
      if (form.max_igmp_channels === "") body.clear_max_igmp_channels = true;
      else body.max_igmp_channels = Number(form.max_igmp_channels);
    }
    // Catatan koneksi boleh dikosongkan: kirim "" supaya tersimpan kosong,
    // bukan tertinggal nilai lama. Nilai tak berubah tidak
    // dikirim ulang supaya catatan warisan tidak dinilai lagi.
    if (noteChanged) body.connection_note = form.connection_note;
    /* Angka hanya dikirim bila benar-benar berubah: nilai
       warisan di luar gerbang kini tidak ikut terkirim pada
       suntingan field lain (putaran 273). */
    const numKeys: [string, number][] = [
      ["cli_port", d.cli_port], ["snmp_port", d.snmp_port], ["max_onu_per_port", d.max_onu_per_port],
      ["signal_warn_dbm", d.signal_warn_dbm], ["signal_critical_dbm", d.signal_critical_dbm],
    ];
    for (const [k, stored] of numKeys) if (numChanged(k, stored)) body[k] = Number(form[k]);
    if (rejectChanged) {
      if (form.reject_below_dbm === "") body.clear_reject_below = true;
      else body.reject_below_dbm = Number(form.reject_below_dbm);
    }
    if (ntpChanged)
      body.ntp_servers = form.ntp_servers.split(",").map((x) => x.trim()).filter(Boolean);
    if (form.iptv_enabled !== undefined && (form.iptv_enabled === "1") !== d.iptv_enabled) body.iptv_enabled = form.iptv_enabled === "1";
    if (form.snmp_traps_enabled !== undefined && (form.snmp_traps_enabled === "1") !== d.snmp_traps_enabled) body.snmp_traps_enabled = form.snmp_traps_enabled === "1";
    return body;
  };
  const dirty = Object.keys(buildBody()).length > 0;
  /* Konflik suntingan bersamaan (putaran 285): field dalam
     body efektif yang juga berubah di server sejak modal
     dibuka dinyatakan seperti tab Advanced. Kredensial
     write-only tidak dibandingkan. */
  const settingsVal = (s: OltSettings, k: string): string => {
    const v = (s as unknown as Record<string, unknown>)[k];
    return Array.isArray(v) ? v.join(",") : v === null || v === undefined ? "" : String(v);
  };
  const bodyNow = buildBody();
  const conflict = base !== null && liveD !== undefined && Object.keys(bodyNow).some((k) => {
    if (k.includes("password") || k.includes("community") || k.startsWith("clear_")) return false;
    const live = settingsVal(liveD, k);
    const bv = bodyNow[k];
    const bodyStr = Array.isArray(bv) ? bv.join(",") : bv === null || bv === undefined ? "" : String(bv);
    return live !== settingsVal(base, k) && live !== bodyStr;
  });
  const submit = () => {
    if (Object.values(errors).some(Boolean)) { setTried(true); focusFirstInvalid(); return; }
    save.mutate(buildBody());
  };
  // Judul grup drawer panjang ini: dua puluh isian datar tanpa kelompok
  // memaksa operator memindai semuanya untuk satu perubahan. Gaya judul
  // mengikuti kepala Panel (uppercase text-xs muted), pemisah cukup
  // jarak, tanpa garis tambahan.
  /* Kelas kepala Panel persis (font-medium, tracking 0.02em):
     semibold tracking-wide lama menyimpang dari kepala Panel
     yang disebut komentar di atas (putaran 113). */
  /* Distance kepala ke isi 16px (mb-4) seperti kepala Panel pb-4:
     mb-2.5 lama mengaku kelas kepala Panel persis padahal
     6px lebih rapat ke isian pertama (putaran 169). */
  const groupHead = "mt-6 mb-4 text-xs font-medium uppercase tracking-[0.02em] text-muted first:mt-0";
  return (
    <Drawer title="Edit OLT settings" onClose={onClose} onSubmit={submit}
            busy={save.isPending} dirty={dirty} disabled={!dirty}
            disabledReason={!dirty ? "No changes to save yet." : undefined}
            error={save.isError ? errText(save.error) : undefined}>
      {/* Penyegaran gagal dengan data lama: formulir tetap
          tampil dengan banner basi, bukan diganti layar galat
          (putaran 125). */}
      {q.isError && <StaleBanner onRetry={() => q.refetch()} busy={q.isFetching} />}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">These settings changed on the server while you were editing. Saving sends only your changed fields and overwrites the same fields; review before saving.</NoticeBanner>}
      {/* Daftar penjaga tabrakan host gagal dimuat: jalan coba
          lagi di tempat, bukan menutup drawer (putaran 285). */}
      {oltsQ.isError && !oltsQ.data && (
        <NoticeBanner tone="down" flex>
          The OLT list failed to load, so address and CLI port duplicates cannot be checked yet.
          <Button size="sm" variant="secondary" className="ml-auto" aria-label="Try Again loading the OLT list" onClick={(e) => void retryRestoringFocus(() => oltsQ.refetch(), e.currentTarget.closest('form, [role="dialog"]'))} busy={oltsQ.isFetching}>Try Again</Button>
        </NoticeBanner>
      )}
      <h3 className={groupHead}>Connection</h3>
      <Field label="OLT name" required error={tried ? errors.name || undefined : undefined}><input className={input} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" value={val("name", d.name)} onChange={set("name")} /></Field>
      {/* inputMode decimal setoken isian host OLT Management
          (putaran 336): alamat ini IPv4 saja, pad angka ponsel
          yang sama di kedua permukaan sunting OLT. */}
      <Field label="Management address" required error={tried ? errors.host || undefined : undefined}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" inputMode="decimal" value={val("host", d.host)} onChange={set("host")} /></Field>
      <div className="grid gap-x-4 sm:grid-cols-2">
        <Field label="CLI Port" required error={tried ? errors.cli_port || undefined : undefined}><input className={monoInput} type="number" min={1} max={65535} inputMode="numeric" value={val("cli_port", String(d.cli_port))} onChange={set("cli_port")} /></Field>
        <Field label="SNMP Port" required error={tried ? errors.snmp_port || undefined : undefined}><input className={monoInput} type="number" min={1} max={65535} inputMode="numeric" value={val("snmp_port", String(d.snmp_port))} onChange={set("snmp_port")} /></Field>
      </div>
      <h3 className={groupHead}>Credentials</h3>
      {/* Satu catatan untuk lima isian kredensial, menggantikan frasa
          "(kosongkan bila tidak berubah)" yang berulang di tiap label. */}
      {/* mb-3.5 setoken ritme tumpukan formulir (Field
          mb-3.5 di drawer ini dan formulir auth): mb-3 lama
          membuat isian kredensial pertama 2px lebih rapat
          ke catatan grupnya dari jarak antar-isian di
          bawahnya (putaran 223). */}
      <p className={`mb-3.5 ${mutedText}`}>Leave unchanged fields empty. Stored values are not shown.</p>
      <Field label="New CLI username" error={tried ? errors.cli_username || undefined : undefined}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" value={val("cli_username", "")} onChange={set("cli_username")} placeholder="Stored, not shown" /></Field>
      <Field label="New CLI password" error={tried ? errors.cli_password || undefined : undefined}><PasswordInput label="New CLI password" value={val("cli_password", "")} onChange={setVal("cli_password")} placeholder="Stored encrypted" /></Field>
      <Field label="New SNMP community" error={tried ? errors.snmp_community || undefined : undefined}><PasswordInput label="New SNMP community" value={val("snmp_community", "")} onChange={setVal("snmp_community")} placeholder="Stored encrypted" /></Field>
      {/* Nilai baru dan flag hapus saling meniadakan secara terlihat
          (putaran 203): sebelumnya nilai baru menang diam-diam atas
          flag hapus yang tetap tercentang, jadi centang "Hapus"
          terbaca berlaku padahal tidak dikirim. Mengetik nilai baru
          melepas centangnya; mencentang hapus mengosongkan ketikan. */}
      <Field label="New CLI enable password" error={tried ? errors.cli_enable_password || undefined : undefined}><PasswordInput label="New CLI enable password" value={val("cli_enable_password", "")} onChange={(v) => setForm({ ...form, cli_enable_password: v, clear_cli_enable_password: "0" })} placeholder={d.has_cli_enable_password ? "Stored encrypted" : "Not stored yet"} /></Field>
      {d.has_cli_enable_password && (
        <CheckField label="Delete stored CLI enable password">
          <input type="checkbox" className={checkboxClass} checked={val("clear_cli_enable_password", "0") === "1"}
                 onChange={(e) => setForm({ ...form, clear_cli_enable_password: e.target.checked ? "1" : "0", ...(e.target.checked ? { cli_enable_password: "" } : {}) })} />
        </CheckField>
      )}
      <Field label="New SNMP write community" error={tried ? errors.snmp_community_rw || undefined : undefined}><PasswordInput label="New SNMP write community" value={val("snmp_community_rw", "")} onChange={(v) => setForm({ ...form, snmp_community_rw: v, clear_snmp_community_rw: "0" })} placeholder={d.has_snmp_community_rw ? "Stored encrypted" : "Not stored yet"} /></Field>
      {d.has_snmp_community_rw && (
        <CheckField label="Delete stored SNMP write community">
          <input type="checkbox" className={checkboxClass} checked={val("clear_snmp_community_rw", "0") === "1"}
                 onChange={(e) => setForm({ ...form, clear_snmp_community_rw: e.target.checked ? "1" : "0", ...(e.target.checked ? { snmp_community_rw: "" } : {}) })} />
        </CheckField>
      )}
      <Field label="Connection note" error={tried ? errors.connection_note || undefined : undefined}><input className={input} autoComplete="off" value={val("connection_note", d.connection_note ?? "")} onChange={set("connection_note")} placeholder="Example: VPN tunnel, route, and so on" /></Field>
      <h3 className={groupHead}>Thresholds and limits</h3>
      <div className="grid gap-x-4 sm:grid-cols-2">
        <Field label="Signal warning threshold (dBm)" required error={tried ? errors.signal_warn_dbm || undefined : undefined}><input className={monoInput} type="number" min={-40} max={-0.1} step="0.1" inputMode="decimal" value={val("signal_warn_dbm", String(d.signal_warn_dbm))} onChange={set("signal_warn_dbm")} /></Field>
        <Field label="Signal critical threshold (dBm)" required error={tried ? errors.signal_critical_dbm || undefined : undefined}><input className={monoInput} type="number" min={-40} max={-0.1} step="0.1" inputMode="decimal" value={val("signal_critical_dbm", String(d.signal_critical_dbm))} onChange={set("signal_critical_dbm")} /></Field>
        <Field label="Warn when Rx is below (dBm)" error={tried ? errors.reject_below_dbm || undefined : undefined}
               hint="Authorization is not rejected automatically. The warning is recorded after the first optical reading.">
          <input className={monoInput} type="number" min={-40} max={-0.1} step="0.1" inputMode="decimal" placeholder="Empty = no warning" value={val("reject_below_dbm", d.reject_below_dbm === null ? "" : String(d.reject_below_dbm))} onChange={set("reject_below_dbm")} />
        </Field>
        <Field label="Max ONUs per port" required error={tried ? errors.max_onu_per_port || undefined : undefined}><input className={monoInput} type="number" min={1} max={256} inputMode="numeric" value={val("max_onu_per_port", String(d.max_onu_per_port))} onChange={set("max_onu_per_port")} /></Field>
      </div>
      <Field label="NTP servers (comma-separated)" error={tried ? errors.ntp_servers || undefined : undefined}><input className={monoInput} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" placeholder="Example: 192.168.1.1, 192.168.1.2" value={val("ntp_servers", d.ntp_servers.join(", "))} onChange={set("ntp_servers")} /></Field>
      <Field label="Max IGMP channels" error={tried ? errors.max_igmp_channels || undefined : undefined}>
        <input className={monoInput} type="number" min={1} max={1024} inputMode="numeric" placeholder="Empty = no limit" value={val("max_igmp_channels", d.max_igmp_channels === null ? "" : String(d.max_igmp_channels))} onChange={set("max_igmp_channels")} />
      </Field>
      <h3 className={groupHead}>Modules</h3>
      <CheckField label="IPTV module active">
        <input type="checkbox" className={checkboxClass} checked={val("iptv_enabled", d.iptv_enabled ? "1" : "0") === "1"}
               onChange={(e) => setForm({ ...form, iptv_enabled: e.target.checked ? "1" : "0" })} />
      </CheckField>
      <CheckField label="SNMP traps active">
        <input type="checkbox" className={checkboxClass} checked={val("snmp_traps_enabled", d.snmp_traps_enabled ? "1" : "0") === "1"}
               onChange={(e) => setForm({ ...form, snmp_traps_enabled: e.target.checked ? "1" : "0" })} />
      </CheckField>
    </Drawer>
  );
}
