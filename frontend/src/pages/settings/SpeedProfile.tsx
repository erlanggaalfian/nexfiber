/** Settings -> Speed Profile (PRD 3.4.12). VLAN hanya dibaca untuk dropdown — tidak ada
 *  create/edit VLAN di halaman ini (DECISIONS: UI VLAN penuh nanti di Detail OLT).
 *  Opsi A: satu baris = satu arah. Tab Download/Upload (pola sama dengan Splitter & Zone)
 *  — dua master data terpisah, bukan satu list dengan kolom arah.
 */
import { Gauge, MagnifyingGlass, Plus } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import { useSearchParams } from "react-router";
import * as z from "zod";
import { cliTokenName } from "../../lib/formSchemas";
import { CheckField, Confirm, Drawer, Field, FilterStateNote, JobTrace, MobileCard, TableCard, cardActions, filterInput, focusFirstVisible, input, orDash, rowActions } from "../../components/crud";
import { PageTitle, nf, profileMbps, profileSpeedParts } from "../../components/data";

/** Nilai kecepatan profil: angka mono dengan satuan redup lebih kecil,
 *  satu bentuk untuk kolom tabel dan kartu mobile supaya laju yang
 *  sama tidak tampil 20,0 Mbps di desktop dan 20 Mbps di kartu.
 *  Nilai kbps persisnya tetap di title. */
function SpeedValue({ kbps }: { kbps: number }) {
  const p = profileSpeedParts(kbps, true);
  return (
    /* Nilai dan satuan satu segmen utuh: bungkus baris tidak boleh
       memisahkan satuan ke baris berikutnya (pola TrafficText
       putaran 51, berlaku kolom tabel dan meta kartu mobile). */
    <span title={`${nf.format(kbps)} kbps`} className="whitespace-nowrap">
      {p.value} <span className="text-[11px] text-muted">{p.unit}</span>
      {/* kbps persisnya hanya di title (tidak terjangkau sentuhan dan
          tidak diumumkan pembaca layar): salinannya sr-only supaya
          nilai persisnya tetap terbaca tanpa memadatkan sel. */}
      <span className="sr-only"> ({nf.format(kbps)} kbps)</span>
    </span>
  );
}
import { Button } from "../../components/ui/button";
import { TonePill } from "../../components/ui/StatusBadge";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { PillTabs, pillTabId } from "../../components/ui/PillTabs";
import { api, qs, type Olt, type SpeedProfileRow, type Vlan } from "../../lib/api";
import { useAuth } from "../../lib/auth";
import { shouldAutoFocus } from "../../lib/desktopFocus";

const ALL = "";
const PAGE_SIZE = 20;
const nullable = (v: string) => (v === "" ? null : v);

const schema = z.object({
  name: cliTokenName(61),
  // Kosong harus "Wajib diisi", bukan "Minimal 64 kbps" dari coerce "" -> 0.
  speed_kbps: z.string().min(1, "Wajib diisi")
    .refine((v) => /^\d+$/.test(v.trim()), "Harus bilangan bulat")
    .refine((v) => Number(v) >= 64, "Minimal 64 kbps")
    .refine((v) => Number(v) <= 10_000_000, "Maksimal 10.000.000 kbps"),
  olt_id: z.string(),
  vlan_db_id: z.string(),
  description: z.string().max(255, "Maksimal 255 karakter"),
  is_active: z.boolean().default(true),
});
type Form = z.input<typeof schema>;

/** Select kosong = NULL di API (olt_id NULL = semua OLT, vlan_db_id NULL = tanpa VLAN).
 *  is_active hanya dikirim saat edit (create tidak punya field itu di backend). */
const toPayload = (f: Form, direction: "download" | "upload", edit: boolean) => {
  const v = schema.parse(f);
  return {
    name: v.name,
    // Arah profil tetap sejak dibuat: skema PATCH tidak menerimanya dan
    // backend kini menolak field asing, jadi hanya kirim saat buat.
    ...(edit ? {} : { direction }),
    speed_kbps: Number(v.speed_kbps),
    olt_id: nullable(v.olt_id) && Number(v.olt_id),
    vlan_db_id: nullable(v.vlan_db_id) && Number(v.vlan_db_id),
    description: nullable(v.description),
    ...(edit ? { is_active: v.is_active } : {}),
  };
};

function ProfileDrawer({ edit, direction, olts, onClose }: {
  edit: SpeedProfileRow | null; direction: "download" | "upload";
  olts: Olt[]; onClose: () => void;
}) {
  const qc = useQueryClient();
  const { register, handleSubmit, watch, formState } = useForm<Form>({
    resolver: zodResolver(schema),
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
  const vlans = useQuery({
    queryKey: ["vlans", watchedOlt],
    queryFn: () => api<Vlan[]>(`/api/vlans${qs({ olt_id: watchedOlt })}`),
  });
  const vlanRows = vlans.data ?? [];
  // Opsi fallback: nilai lama yang tidak ada di daftar (mis. OLT/VLAN dihapus
  // dari scope) tetap ditampilkan, supaya simpan tidak diam-diam men-null-kan.
  const oltFallback = edit?.olt_id != null && !olts.some((o) => o.id === edit.olt_id);
  const vlanFallback = edit?.vlan_db_id != null && !vlanRows.some((v) => v.id === edit.vlan_db_id);
  const save = useMutation({
    mutationFn: (f: Form) =>
      edit
        ? api<SpeedProfileRow>(`/api/speed-profiles/${edit.id}`, { method: "PATCH", json: toPayload(f, direction, true) })
        : api<SpeedProfileRow>("/api/speed-profiles", { method: "POST", json: toPayload(f, direction, false) }),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["speed-profiles"] }); onClose(); },
  });

  return (
    <Drawer
      title={edit ? `Ubah ${edit.name}` : `Tambah profil ${direction === "download" ? "unduh" : "unggah"}`}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={edit ? !formState.isDirty : false}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
      <Field label="Nama profil" required error={formState.errors.name?.message}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" placeholder={direction === "download" ? "Contoh: 50M-DOWN" : "Contoh: 50M-UP"} {...register("name")} />
      </Field>
      {/* Padanan Mbps lewat petunjuk Field supaya terhubung
          aria-describedby ke isiannya, sama dengan petunjuk isian
          lain; padanan yang sama dengan tabel profil, supaya 20000
          kbps tidak perlu dihitung manual. Di bawah 1000 kbps
          padanannya 0,0 Mbps, jadi petunjuk disembunyikan. */}
      <Field label="Kecepatan (kbps)" required error={formState.errors.speed_kbps?.message}
             hint={Number(watch("speed_kbps")) >= 1000 ? `Setara ${profileMbps(Number(watch("speed_kbps")))}` : undefined}>
        <input className={`${input} font-mono-num`} type="number" min={64} {...register("speed_kbps")} />
      </Field>
      <Field label="OLT">
        <select className={input} {...register("olt_id")}>
          <option value={ALL}>Semua OLT</option>
          {oltFallback && <option value={String(edit!.olt_id)}>OLT tidak tersedia (id {edit!.olt_id})</option>}
          {olts.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
        </select>
      </Field>
      <Field label="VLAN">
        <select className={input} {...register("vlan_db_id")}>
          <option value={ALL}>Tanpa VLAN</option>
          {vlanFallback && <option value={String(edit!.vlan_db_id)}>VLAN tidak tersedia (id {edit!.vlan_db_id})</option>}
          {vlanRows.map((v) => <option key={v.id} value={v.id}>{v.vlan_id} · {v.name}</option>)}
        </select>
        {/* Daftar VLAN tiba async: pilihan kosong saat memuat atau gagal
            tidak boleh terbaca sebagai memang tidak ada VLAN. */}
        {vlans.isPending && <span className="mt-1 block text-xs text-muted" role="status">Memuat daftar VLAN…</span>}
        {vlans.isError && <span className="mt-1 block text-xs text-down" role="alert">Daftar VLAN gagal dimuat, pilihan di atas belum lengkap.</span>}
      </Field>
      <Field label="Keterangan" error={formState.errors.description?.message}>
        <input className={input} autoComplete="off" {...register("description")} />
      </Field>
      {edit && (
        /* Aktif sebagai kotak centang, sama seperti drawer ONU Types
           dan OLT Management; select dua pilihan terasa beda keluarga. */
        <CheckField label="Aktif">
          <input type="checkbox" className="size-4 shrink-0 accent-brand" {...register("is_active")} />
        </CheckField>
      )}
    </Drawer>
  );
}

export function SpeedProfile() {
  const { me } = useAuth();
  const qc = useQueryClient();
  const canWrite = me.role !== "user";
  const [params, setParams] = useSearchParams();
  const tabParam = params.get("tab") as "download" | "upload" | null;
  const direction: "download" | "upload" =
    tabParam !== null && ["download", "upload"].includes(tabParam) ? tabParam : "download";
  const setDirection = (d: "download" | "upload") => {
    const p = new URLSearchParams(params);
    if (d === "download") p.delete("tab"); else p.set("tab", d);
    setParams(p, { replace: true });
  };
  const [oltId, setOltId] = useState(ALL);
  const [q, setQ] = useState("");
  const [drawer, setDrawer] = useState<{ edit: SpeedProfileRow | null } | null>(null);
  const [del, setDel] = useState<SpeedProfileRow | null>(null);
  const [note, setNote] = useState("");
  const [noteError, setNoteError] = useState(false);
  const [pushJob, setPushJob] = useState<number | null>(null);

  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts") });
  const profiles = useQuery({
    // include_inactive: profile nonaktif tetap tampil dengan badge Nonaktif dan
    // bisa diaktifkan lagi lewat drawer; kalau tidak, reaktivasi lewat UI mustahil.
    queryKey: ["speed-profiles", oltId],
    queryFn: () => api<SpeedProfileRow[]>(`/api/speed-profiles${qs({ olt_id: oltId, include_inactive: "true" })}`),
  });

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
  const push = useMutation({
    mutationFn: (p: SpeedProfileRow) =>
      api<{ job_id: number }>(`/api/speed-profiles/${p.id}/push`, { method: "POST" }),
    onSuccess: (r) => { setPushTarget(null); setPushJob(r.job_id); setNote(`Job simpan ke OLT #${r.job_id} dibuat.`); setNoteError(false); },
    onError: (e: Error) => { setPushTarget(null); setNote(e.message); setNoteError(true); },
  });
  const pushLabel = (p: SpeedProfileRow) =>
    pushTarget === p.id && push.isPending ? "Mengirim…" : "Simpan ke OLT";
  const sync = useMutation({
    mutationFn: () => api<{ job_id: number }>(`/api/speed-profiles/sync${qs({ olt_id: oltId })}`, { method: "POST" }),
    onSuccess: (r) => { invalidate(); setNote(`Job baca dari OLT #${r.job_id} dibuat.`); setNoteError(false); },
    onError: (e: Error) => { setNote(e.message); setNoteError(true); },
  });

  const needle = q.toLowerCase();
  const rows = (profiles.data ?? [])
    .filter((p) => p.direction === direction)
    .filter((p) => !needle || p.name.toLowerCase().includes(needle));
  /* Kolom VLAN hanya tampil bila ada profil arah ini yang mengisinya
     (dinilai sebelum pencarian supaya kolom tidak berkedip saat
     mengetik): VLAN memang bisa diisi lewat drawer profil, jadi
     kolomnya hidup, tetapi kolom strip penuh terbaca belum selesai
     dan memakan ruang napas (pola kolom Tx/Suhu Port PON). */
  const hasVlan = (profiles.data ?? []).some((p) => p.direction === direction && p.vlan_id !== null);
  // Daftar profil bisa puluhan baris: terpaginasi 20 per halaman seperti
  // daftar lain, halaman kembali ke 1 setiap filter berubah.
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [q, direction, oltId]);
  // Fokus tujuan klik Baca dari OLT yang terhalang (belum ada OLT dipilih).
  const oltSelectRef = useRef<HTMLSelectElement>(null);
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = rows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);

  const addButton = canWrite ? (
    <Button variant="fiber" data-add-speed-profile onClick={() => setDrawer({ edit: null })}>
      <Plus size={14} aria-hidden /> Tambah profil {direction === "download" ? "unduh" : "unggah"}
    </Button>
  ) : null;
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. */
  /* Pencarian aktif bukan keadaan kosong sungguhan: teks kosong
   * menyatakan tidak ada yang cocok dan tombol judul tetap tampil. */
  const searching = needle !== "";
  const isEmpty = profiles.isSuccess && rows.length === 0 && !searching;

  return (
    <>
      <PageTitle title="Speed Profile" icon={<Gauge size={16} aria-hidden />}>
        {!isEmpty && addButton}
      </PageTitle>
      <p className="mb-4 text-sm text-secondary">Profil kecepatan unduh dan unggah yang bisa didorong ke OLT. Tiap ONU memasangkan satu profil unduh dan satu profil unggah.</p>

      <div className="mb-4">
        <PillTabs
          label="Arah speed profile"
          tabs={[{ value: "download", label: "Unduh" }, { value: "upload", label: "Unggah" }] as const}
          value={direction}
          onChange={setDirection}
          idPrefix="speed-profile"
        />
      </div>

      {/* Panel tab terhubung ke tabnya (pola GraphData putaran 79):
          tanpa ini tab tidak mengendalikan apa pun bagi pembaca
          layar dan panel tidak bisa difokus dari tab. */}
      <div role="tabpanel" id={pillTabId("speed-profile", direction, "panel")} aria-labelledby={pillTabId("speed-profile", direction, "tab")} tabIndex={0} className="outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
      <div className="mb-5 flex flex-wrap items-center gap-3">
        <select ref={oltSelectRef} value={oltId} onChange={(e) => { setOltId(e.target.value); setNote(""); setNoteError(false); }}
                aria-label="Pilih OLT" className={`${filterInput} w-full sm:w-auto`}>
          <option value={ALL}>Semua OLT</option>
          {(olts.data ?? []).map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
        </select>
        <span className="relative w-full sm:w-64">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input type="search" value={q} onChange={(e) => setQ(e.target.value)}
                 placeholder="Cari profil…" aria-label="Cari profil" className={`${filterInput} w-full pl-9`} />
        </span>
        {canWrite && (
          /* Terhalang, bukan mati diam: klik tanpa OLT terpilih
             menyatakan sebabnya sebagai catatan galat dan memindahkan
             fokus ke pemilih OLT (pola Simpan sebagai preset
             Authorize); catatan petunjuk di bawah tetap tampil
             sebelum klik pertama. */
          <Button blocked={!oltId} disabled={sync.isPending} busy={sync.isPending} className="w-full sm:w-auto"
                  title={!oltId ? "Pilih satu OLT dulu untuk membaca profil dari perangkat." : undefined}
                  onClick={() => {
                    if (!oltId) {
                      setNote("Pilih satu OLT dulu untuk membaca profil dari perangkat.");
                      setNoteError(true);
                      oltSelectRef.current?.focus();
                      return;
                    }
                    sync.mutate();
                  }}>
            {sync.isPending ? "Membaca…" : "Baca dari OLT"}
          </Button>
        )}
        {olts.isError && (
          <FilterStateNote error={olts.error.message} onRetry={() => olts.refetch()} retryBusy={olts.isFetching} label="OLT" />
        )}
        {canWrite && !oltId && !note && !olts.isError && (
          <span className="text-xs text-muted">Pilih satu OLT untuk membaca profil dari perangkat.</span>
        )}
        {note && <span className={noteError ? "text-down" : "text-muted"} role={noteError ? "alert" : "status"}>{note}</span>}
      </div>
      <JobTrace jobId={pushJob} />

      <TableCard
        caption="Daftar profil kecepatan"
        query={{ ...profiles, data: pageRows }}
        loadingText="Memuat profil kecepatan…"
        empty={searching ? "Tidak ada profil yang cocok dengan pencarian." : `Belum ada profil kecepatan ${direction === "download" ? "unduh" : "unggah"}.`}
        emptyIcon={searching ? <MagnifyingGlass size={22} aria-hidden /> : <Gauge size={22} aria-hidden />}
        emptyAction={searching
          ? <Button size="sm" onClick={() => { setQ(""); requestAnimationFrame(() => focusFirstVisible('main input[type="search"]')); }}>Hapus pencarian</Button>
          : addButton ?? undefined}
        columns={hasVlan ? [
          /* Aksi 29%: tiga aksi sebaris (Ubah, Simpan ke OLT, Hapus)
             butuh sekitar 270px termasuk bantalan sel; 22% lama masih
             membungkus Hapus ke baris kedua di lebar lg. Ruang diambil
             dari Nama, Kecepatan, OLT, dan Status. */
          { label: "Nama", className: "w-[24%]" }, { label: "Kecepatan", className: "w-[12%] text-right" },
          { label: "OLT", className: "w-[10%]" }, { label: "VLAN", className: "w-[7%] text-right" },
          { label: "ONU", className: "w-[7%] text-right" }, { label: "Status", className: "w-[11%] text-center" },
          { label: "Aksi", className: "w-[29%] text-right" },
        ] : [
          /* Tanpa kolom VLAN, ruangnya kembali ke Nama dan Aksi. */
          { label: "Nama", className: "w-[28%]" }, { label: "Kecepatan", className: "w-[12%] text-right" },
          { label: "OLT", className: "w-[11%]" },
          { label: "ONU", className: "w-[7%] text-right" }, { label: "Status", className: "w-[11%] text-center" },
          { label: "Aksi", className: "w-[31%] text-right" },
        ]}
        card={(p: SpeedProfileRow) => (
          <MobileCard key={p.id}>
            <div className="flex items-center justify-between gap-2">
              <span className="min-w-0 break-words font-medium leading-snug" title={p.name}>{p.name}</span>
              <span className="shrink-0"><TonePill tone={p.is_active ? "up" : "idle"}>{p.is_active ? "Aktif" : "Nonaktif"}</TonePill></span>
            </div>
            {/* Segmen meta tidak terpotong di tengah frasa ("ONU" /
                angka, "VLAN" / nomor): bungkus hanya jatuh di antara
                segmen, pemisah menempel pada segmen berikutnya. */}
            <p className="mt-1 flex flex-wrap gap-x-1.5 font-mono-num text-xs text-muted">
              <SpeedValue kbps={p.speed_kbps} />
              <span className="whitespace-nowrap">· {p.olt_name ?? "Semua OLT"}</span>
              {p.vlan_id !== null && <span className="whitespace-nowrap">· VLAN {p.vlan_id}</span>}
              <span className="whitespace-nowrap">· ONU {nf.format(p.onu_count)}</span>
            </p>
            {canWrite && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah ${p.name}`} onClick={() => setDrawer({ edit: p })}>Ubah</Button>
                {/* Profil Semua OLT: klik membuka Ubah supaya OLT-nya bisa dipilih
                    (tombol disabled + tooltip tidak menjelaskan apa pun di sentuh). */}
                <Button size="sm" variant="secondary" disabled={push.isPending} busy={pushTarget === p.id && push.isPending} className="w-full" blocked={!p.olt_id}
                        title={!p.olt_id ? "Profil Semua OLT tidak didorong ke satu OLT. Klik untuk mengubah profil dan memilih OLT-nya." : `Dorong profil ini ke OLT ${p.olt_name ?? ""}`}
                        aria-label={!p.olt_id ? `Simpan ${p.name} ke OLT (profil Semua OLT, klik untuk memilih OLT)` : `Simpan ${p.name} ke OLT`}
                        onClick={() => { if (!p.olt_id) { setDrawer({ edit: p }); return; } setPushTarget(p.id); push.mutate(p); }}>{pushLabel(p)}</Button>
                {/* Tiga aksi dalam grid dua kolom: Hapus melebar penuh di
                    baris kedua supaya tidak jadi tombol yatim setengah lebar. */}
                <Button size="sm" variant="danger" className="col-span-2 w-full" blocked={p.onu_count > 0}
                        title={p.onu_count > 0 ? `Dipakai ${nf.format(p.onu_count)} ONU, tidak bisa dihapus` : undefined}
                        aria-label={p.onu_count > 0 ? `Hapus ${p.name} (dipakai ${nf.format(p.onu_count)} ONU, tidak bisa dihapus)` : `Hapus ${p.name}`}
                        onClick={() => setDel(p)}>Hapus</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(p: SpeedProfileRow) => (
          <tr key={p.id}>
            <td className="font-semibold break-words">{p.name}</td>
            <td className="font-mono-num text-right"><SpeedValue kbps={p.speed_kbps} /></td>
            <td className="break-words">{p.olt_name ?? "Semua OLT"}</td>
            {hasVlan && <td className="font-mono-num text-right">{orDash(p.vlan_id)}</td>}
            <td className="font-mono-num text-right">{nf.format(p.onu_count)}</td>
            <td className="text-center">
              <TonePill tone={p.is_active ? "up" : "idle"}>{p.is_active ? "Aktif" : "Nonaktif"}</TonePill>
            </td>
            <td className="text-right">
              {canWrite ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Ubah ${p.name}`} onClick={() => setDrawer({ edit: p })}>Ubah</Button>
                  {/* Simpan ke OLT adalah aksi komit baris ini (mendorong
                      profil ke perangkat): semibold supaya hierarkinya di
                      atas Ubah yang rutin, dan tidak terbaca abu seperti
                      nonaktif (tangkapan putaran 54). Keadaan terhalang
                      (Semua OLT) tetap muted bergaris titik dari Button. */}
                  <Button size="sm" variant="quiet" disabled={push.isPending} busy={pushTarget === p.id && push.isPending} blocked={!p.olt_id}
                          className={p.olt_id ? "font-semibold" : ""}
                          title={!p.olt_id ? "Profil Semua OLT tidak didorong ke satu OLT. Klik untuk mengubah profil dan memilih OLT-nya." : `Dorong profil ini ke OLT ${p.olt_name ?? ""}`}
                          aria-label={!p.olt_id ? `Simpan ${p.name} ke OLT (profil Semua OLT, klik untuk memilih OLT)` : `Simpan ${p.name} ke OLT`}
                          onClick={() => { if (!p.olt_id) { setDrawer({ edit: p }); return; } setPushTarget(p.id); push.mutate(p); }}>{pushLabel(p)}</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={p.onu_count > 0}
                          title={p.onu_count > 0 ? `Dipakai ${nf.format(p.onu_count)} ONU, tidak bisa dihapus` : undefined}
                          aria-label={p.onu_count > 0 ? `Hapus ${p.name} (dipakai ${nf.format(p.onu_count)} ONU, tidak bisa dihapus)` : `Hapus ${p.name}`}
                          onClick={() => setDel(p)}>Hapus</Button>
                </div>
              ) : "—"}
            </td>
          </tr>
        )}
      />
      {pages > 1 && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={rows.length} unit="profil">
          <Pagination page={safePage} pages={pages} onPage={setPage} label={`Paginasi daftar profil ${direction === "download" ? "unduh" : "unggah"}`} />
        </PageFooter>
      )}
      </div>

      {drawer && (
        <ProfileDrawer edit={drawer.edit} direction={direction} olts={olts.data ?? []}
                       onClose={() => setDrawer(null)} />
      )}
      {del && (
        <Confirm
          title={`Hapus ${del.name}?`}
          body={del.onu_count > 0
            ? `Profil ini dipakai ${nf.format(del.onu_count)} ONU. Ganti profil ONU itu dulu, baru profil ini bisa dihapus.`
            : "Profil kecepatan dihapus permanen."}
          action="Hapus"
          disabled={del.onu_count > 0}
          disabledReason={del.onu_count > 0 ? `Dipakai ${nf.format(del.onu_count)} ONU, tidak bisa dihapus` : undefined}
          busy={remove.isPending}
          error={remove.error?.message}
          onConfirm={() => remove.mutate(del)}
          onClose={() => { remove.reset(); setDel(null); }}
        />
      )}
    </>
  );
}
