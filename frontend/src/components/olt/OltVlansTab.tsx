import { MagnifyingGlass, Tag } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import * as z from "zod";
import { masterName } from "../../lib/formSchemas";
import {
  Confirm, Drawer, Field, JobTrace, MobileCard, TableCard, cardActions, filterInput, input, rowActions,
} from "../crud";
import { ModalShell } from "../onu/modals/ModalShell";
import { Button } from "../ui/button";
import { TonePill } from "../ui/StatusBadge";
import { PageFooter, Pagination } from "../ui/Pagination";
import { api, qs, type OltInterface, type Vlan } from "../../lib/api";
import { DONE, useJob } from "../../lib/jobs";
import { nf } from "../data";
import { TabHead } from "./TabHead";

const VLAN_TYPES = ["internet", "management", "voip", "iptv", "other"] as const;
const TAG_ACTIONS = ["tag", "transparent", "translate"] as const;

/** Label tampil nilai mentah backend (satu sumber untuk tabel, kartu
 *  mobile, dan pilihan drawer). */
const TYPE_LABEL: Record<string, string> = {
  internet: "Internet", management: "Manajemen", voip: "VoIP", iptv: "IPTV", other: "Lainnya",
};
const TAG_LABEL: Record<string, string> = {
  tag: "Tag", transparent: "Transparan", translate: "Alihkan",
};
const typeLabel = (t: string) => TYPE_LABEL[t] ?? t;
const tagLabel = (t: string) => TAG_LABEL[t] ?? t;

/** Keadaan push VLAN OLT: backend mengirim push_state pada daftar
 *  manager (include_inactive). Cadangan untuk server lama: VLAN OLT
 *  nonaktif tanpa penanda pending berarti push gagal. */
const pushFailed = (v: Vlan) =>
  v.push_state === "failed" || (v.olt_id !== null && !v.is_active && v.push_state !== "pending");
const pushPending = (v: Vlan) => v.push_state === "pending";

/** Sebab tombol Port terhalang, satu sumber untuk kartu, baris tabel,
 *  dan dialog penjelasnya: null berarti port uplink bisa diatur. */
const portBlockReason = (v: Vlan): string | null =>
  v.olt_id === null
    ? "VLAN global tidak punya port uplink per OLT, jadi portnya tidak diatur di sini."
    : pushFailed(v)
      ? "Kirim VLAN ini ke OLT gagal. Kirim ulang dulu lewat tombol Kirim ulang di baris yang sama, lalu atur portnya."
      : pushPending(v)
        ? "Kirim VLAN ini ke OLT masih berjalan. Tunggu sampai selesai, lalu atur portnya."
        : null;

function PushStatePill({ vlan }: { vlan: Vlan }) {
  if (pushFailed(vlan)) return <TonePill tone="down">Kirim gagal</TonePill>;
  if (pushPending(vlan)) return <TonePill tone="warn">Kirim berjalan</TonePill>;
  return null;
}

type VlanForm = z.infer<typeof vlanSchema>;
const vlanNum = (min: number, max: number, label: string) =>
  z.string().refine(
    (v) => v === "" || (/^\d+$/.test(v) && Number(v) >= min && Number(v) <= max),
    `${label} harus ${min} sampai ${max}`,
  );
const vlanSchema = z.object({
  vlan_id: z.string().min(1, "Wajib diisi").refine(
    (v) => /^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 4094, "Angka 1 sampai 4094"),
  name: masterName(),
  type: z.enum(VLAN_TYPES),
  description: z.string().max(255, "Deskripsi maksimal 255 karakter"),
  gemport: z.string().refine(
    (v) => v === "" || (/^\d+$/.test(v) && Number(v) >= 1), "GEM port harus 1 atau lebih"),
  tag_action: z.enum(TAG_ACTIONS),
  user_vlan: vlanNum(1, 4094, "User VLAN"),
});

function VlanDrawer({ oltId, edit, onClose }: { oltId: number; edit: Vlan | null; onClose: () => void }) {
  const qc = useQueryClient();
  const { register, handleSubmit, formState } = useForm<VlanForm>({
    resolver: zodResolver(vlanSchema),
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
  // di-refresh padahal perangkat belum tentu membuat VLAN. Sekarang drawer
  // tetap terbuka dengan JobTrace sampai job selesai; hanya job sukses yang
  // menutup drawer. Edit (PATCH, tanpa job) dan VLAN global (job_id null)
  // tetap menutup langsung seperti dulu.
  const [jobId, setJobId] = useState<number | null>(null);
  const save = useMutation({
    mutationFn: (f: VlanForm) => {
      const common = {
        name: f.name, type: f.type, description: f.description || null,
        gemport: f.gemport ? Number(f.gemport) : null, tag_action: f.tag_action,
        user_vlan: f.user_vlan ? Number(f.user_vlan) : null,
      };
      // vlan_id tidak bisa diubah: itu identitas objek di perangkat (backend menolaknya).
      return edit
        ? api<Vlan>(`/api/vlans/${edit.id}`, { method: "PATCH", json: common })
        : api<Vlan & { job_id: number | null }>("/api/vlans", {
            method: "POST",
            json: { ...common, olt_id: oltId, vlan_id: Number(f.vlan_id) },
          });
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
    if (jobId !== null && job.data && DONE.has(job.data.status)) {
      qc.invalidateQueries({ queryKey: ["olts", oltId, "vlans"] });
      if (job.data.status === "success") onClose();
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  // Job selesai tapi gagal: jejak CLI tetap tampil, tetapi Simpan hidup
  // lagi supaya operator bisa mencoba ulang tanpa menutup drawer.
  // Status job gagal dibaca tidak boleh mengunci drawer sibuk
  // selamanya: JobTrace menampilkan galatnya dan busy lepas supaya
  // drawer bisa ditutup atau Simpan dicoba lagi (pola Detail ONU).
  const jobRunning = jobId !== null && !job.isError && !(job.data && DONE.has(job.data.status));

  return (
    <Drawer
      title={edit ? `Ubah VLAN ${edit.vlan_id}` : "Tambah VLAN"}
      onClose={onClose}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending || jobRunning}
      dirty={formState.isDirty && !jobRunning}
      disabled={edit ? !formState.isDirty : false}
      error={save.error?.message}
    >
      <Field label="Nomor VLAN (1 sampai 4094)" required error={formState.errors.vlan_id?.message}
             hint={edit ? "Nomor VLAN tidak bisa diubah; buat VLAN baru bila nomornya berbeda." : undefined}>
        <input className={`${input} font-mono-num`} {...register("vlan_id")} disabled={!!edit} inputMode="numeric" />
      </Field>
      <Field label="Nama" required error={formState.errors.name?.message}>
        <input className={input} {...register("name")} />
      </Field>
      {/* Pasangan isian dua kolom seperti drawer settings lain:
          drawer lebih pendek digulir, isian tetap lega. */}
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        <Field label="Tipe">
          <select className={input} {...register("type")}>
            {VLAN_TYPES.map((t) => <option key={t} value={t}>{typeLabel(t)}</option>)}
          </select>
        </Field>
        <Field label="Aksi tag">
          <select className={input} {...register("tag_action")}>
            {TAG_ACTIONS.map((t) => <option key={t} value={t}>{tagLabel(t)}</option>)}
          </select>
        </Field>
        <Field label="GEM port" error={formState.errors.gemport?.message}>
          <input className={`${input} font-mono-num`} {...register("gemport")} inputMode="numeric" />
        </Field>
        <Field label="User VLAN" error={formState.errors.user_vlan?.message}>
          <input className={`${input} font-mono-num`} {...register("user_vlan")} inputMode="numeric" />
        </Field>
      </div>
      <Field label="Deskripsi" error={formState.errors.description?.message}>
        <input className={input} {...register("description")} />
      </Field>
      {edit && (
        <p className="text-xs text-muted">
          Deskripsi, GEM port, aksi tag, dan user VLAN hanya tersimpan di database, dan tipe VLAN yang masih dirujuk tidak bisa diubah sebelum rujukannya dilepas.
        </p>
      )}
      {!edit && (
        <p className="text-xs text-muted">
          Menyimpan mengantre job pembuatan VLAN di OLT, dan VLAN baru tampil tidak aktif sampai job sukses di perangkat.
        </p>
      )}
      <JobTrace jobId={jobId} />
    </Drawer>
  );
}

/** Tagged/untagged per port uplink. Simpan = job push ke OLT, bukan panggilan langsung. */
function PortsDrawer({ oltId, vlan, ports, onClose }: {
  oltId: number; vlan: Vlan; ports: string[]; onClose: () => void;
}) {
  const qc = useQueryClient();
  const [value, setValue] = useState<Record<string, string>>(() => ({ ...vlan.uplink_ports }));
  const [initial, setInitial] = useState<Record<string, string>>(() => ({ ...vlan.uplink_ports }));
  const [jobId, setJobId] = useState<number | null>(null);
  const dirty = JSON.stringify(Object.fromEntries(Object.entries(value).filter(([, v]) => v !== "")))
    !== JSON.stringify(Object.fromEntries(Object.entries(initial).filter(([, v]) => v !== "")));
  // Daftar sinkron (olt.uplink_ports) hanya terisi bila SNMP ifDescr
  // memberi nama gei/xgei; di WNG daftar itu kosong padahal tab Uplink
  // membaca 4 port live lewat probe CLI. Tanpa cadangan ini drawer
  // permanen kosong dan penugasan port tidak pernah bisa dilakukan.
  // Cadangan: baca live endpoint yang sama dengan tab Uplink (kunci
  // query sama, jadi cache-nya berbagi).
  const live = useQuery({
    queryKey: ["olts", oltId, "interfaces"],
    queryFn: () => api<OltInterface[]>(`/api/olts/${oltId}/interfaces`),
    enabled: ports.length === 0,
    staleTime: 30_000,
    // Sama dengan tab Uplink: baca live memakai sesi CLI, refocus
    // jendela tidak boleh memicu baca ulang sendiri.
    refetchOnWindowFocus: false,
  });
  const knownPorts = ports.length > 0 ? ports : (live.data?.map((i) => i.name) ?? []);
  // Port yang tersimpan di DB tapi tidak ada di daftar dikenal tetap dirender:
  // kalau tidak, penugasan lama tidak terlihat dan tidak bisa diubah.
  const allPorts = [...new Set([...knownPorts, ...Object.keys(vlan.uplink_ports ?? {})])];
  const removed = Object.keys(vlan.uplink_ports ?? {})
    .filter((p) => (value[p] ?? "") === "");
  const save = useMutation({
    mutationFn: () => {
      const picked = Object.fromEntries(Object.entries(value).filter(([, v]) => v !== ""));
      return api<{ job_id: number }>(`/api/vlans/${vlan.id}/ports`, {
        method: "PUT", json: { ports: picked },
      });
    },
    // Drawer dibiarkan terbuka supaya jejak CLI job-nya terbaca di tempat.
    // Tabel baru di-refresh saat job SELESAI, bukan saat antrean dibuat — kalau
    // tidak, tabel menampilkan konfigurasi yang belum tentu sampai ke perangkat.
    onSuccess: (r) => setJobId(r.job_id),
  });
  const job = useJob(jobId);
  useEffect(() => {
    if (jobId !== null && job.data && DONE.has(job.data.status)) {
      qc.invalidateQueries({ queryKey: ["olts", oltId, "vlans"] });
      // Job sukses: nilai kini jadi titik awal baru, jadi Simpan mati lagi
      // dan penutupan tidak kena penjaga buang perubahan.
      if (job.data.status === "success") setInitial({ ...value });
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  // Pola VlanDrawer: mutasi selesai begitu job_id diterima, jadi busy
  // harus mengikuti job-nya, bukan mutasinya. Selagi job berjalan drawer
  // tidak bisa ditutup dan Simpan tidak bisa mengirim job kedua; sesudah
  // job gagal busy lepas dan Simpan hidup lagi untuk coba ulang.
  // Status job gagal dibaca tidak boleh mengunci drawer sibuk
  // selamanya: JobTrace menampilkan galatnya dan busy lepas supaya
  // drawer bisa ditutup atau Simpan dicoba lagi (pola Detail ONU).
  const jobRunning = jobId !== null && !job.isError && !(job.data && DONE.has(job.data.status));

  return (
    <Drawer
      title={`Port uplink VLAN ${vlan.vlan_id}`}
      onClose={onClose}
      onSubmit={() => save.mutate()}
      busy={save.isPending || jobRunning}
      dirty={dirty && !jobRunning}
      disabled={!dirty || jobRunning || allPorts.length === 0}
      error={save.error?.message}
    >
      {allPorts.length === 0 ? (
        live.isError ? (
          <p className="flex flex-wrap items-center gap-2 text-sm text-down" role="alert">
            Port uplink gagal dibaca dari OLT.
            <Button size="sm" variant="secondary" aria-label="Coba lagi membaca port uplink" onClick={() => live.refetch()} busy={live.isFetching}>Coba lagi</Button>
          </p>
        ) : (
          <p className="text-muted">
            {live.isPending
              ? "Membaca port uplink dari OLT…"
              : "Port uplink tidak terbaca dari OLT. Periksa bacaan langsungnya di tab Uplink."}
          </p>
        )
      ) : (
        allPorts.map((port) => (
          <Field key={port} label={knownPorts.includes(port) ? port : `${port} (tersimpan)`}>
            <select
              className={input}
              value={value[port] ?? ""}
              onChange={(e) => setValue((v) => ({ ...v, [port]: e.target.value }))}
            >
              <option value="">Tidak dikonfigurasi</option>
              <option value="tagged">Bertag</option>
              <option value="untagged">Tanpa tag</option>
            </select>
          </Field>
        ))
      )}
      {removed.length > 0 && (
        <p className="text-xs text-down">
          Port {removed.join(", ")} yang diubah ke "Tidak dikonfigurasi" akan
          dicabut keanggotaan VLAN ini dari perangkat saat job berjalan.
        </p>
      )}
      {allPorts.length > 0 && (
        <p className="text-xs text-muted">
          Menyimpan mengantre job kirim ke OLT. Untagged otomatis mengubah port ke mode hybrid.
        </p>
      )}
      <JobTrace jobId={jobId} />
    </Drawer>
  );
}

/** Tab VLANs Detail OLT: tabel VLAN + drawer tambah/edit + drawer port uplink. */
const PAGE_SIZE = 20;

export function OltVlansTab({ oltId, uplinkPorts }: { oltId: number; uplinkPorts: string[] }) {
  const qc = useQueryClient();
  const [search, setSearch] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);
  const [page, setPage] = useState(1);
  const [edit, setEdit] = useState<Vlan | null>(null);
  const [adding, setAdding] = useState(false);
  const [ports, setPorts] = useState<Vlan | null>(null);
  const [portBlockedFor, setPortBlockedFor] = useState<Vlan | null>(null);
  const [remove, setRemove] = useState<Vlan | null>(null);
  const [delJob, setDelJob] = useState<number | null>(null);

  const q = useQuery({
    queryKey: ["olts", oltId, "vlans"],
    // Tab manager menampilkan baris nonaktif dengan push_state supaya
    // VLAN gagal push terlihat dan bisa dipush ulang. Dropdown
    // otorisasi memanggil daftar tanpa flag ini (aktif saja).
    queryFn: () => api<Vlan[]>(`/api/vlans${qs({ olt_id: oltId, include_inactive: "true" })}`),
  });

  const del = useMutation({
    mutationFn: (v: Vlan) => api<{ job_id: number | null }>(`/api/vlans/${v.id}`, { method: "DELETE" }),
    onSuccess: (r) => {
      // VLAN global dihapus langsung tanpa job: tutup dialog dan refresh.
      // VLAN OLT: dialog dibiarkan terbuka sampai job selesai (lihat effect di
      // bawah); tabel TIDAK di-refresh saat antrean dibuat, supaya baris tidak
      // hilang seolah perangkat sudah menghapus VLAN.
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
  const delJobRunning = delJob !== null && !delJobData.isError && !(delJobData.data && DONE.has(delJobData.data.status));
  useEffect(() => {
    if (delJob !== null && delJobData.data && DONE.has(delJobData.data.status)) {
      qc.invalidateQueries({ queryKey: ["olts", oltId, "vlans"] });
      if (delJobData.data.status === "success") {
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
    onMutate: (v) => setPushTarget(v),
    onSuccess: (r, v) => {
      setPushTarget(v);
      setPushJobId(r.job_id);
      setPushJobVlanId(v.id);
    },
  });
  const pushJob = useJob(pushJobId);
  const pushJobRunning = pushJobId !== null && !pushJob.isError && !(pushJob.data && DONE.has(pushJob.data.status));
  useEffect(() => {
    if (pushJobId !== null && pushJob.data && DONE.has(pushJob.data.status)) {
      qc.invalidateQueries({ queryKey: ["olts", oltId, "vlans"] });
      if (pushJob.data.status === "success") {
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
  const portCountLabel = (v: Vlan) => {
    const n = uplinkEntries(v).length;
    return n === 0 ? "—" : `${n} port uplink`;
  };
  // Pola error "penyebab + tindakan" (DESIGN §8, Tahap 5): TableCard bersama hanya
  // merender `query.error.message`, jadi pesannya dipetakan di sini supaya penyebab
  // dari backend tetap terbaca beserta tindakannya; tombol Coba lagi dipertahankan.
  const vlanQuery = {
    ...q,
    error: q.error
      ? new Error(`Gagal memuat VLAN: ${q.error.message}. Periksa koneksi ke OLT lalu coba lagi.`)
      : null,
  };
  // Pencarian lokal: daftar VLAN satu OLT bisa puluhan baris; saring
  // nama/nomor/tipe di klien tanpa panggilan tambahan.
  const needle = search.trim().toLowerCase();
  const filtered = needle === "" || !q.data ? q.data : q.data.filter((v) =>
    v.name.toLowerCase().includes(needle)
    || String(v.vlan_id).includes(needle)
    || typeLabel(v.type).toLowerCase().includes(needle)
    || (pushFailed(v) && "kirim gagal".includes(needle))
    || (pushPending(v) && "kirim berjalan".includes(needle)));
  // Terpaginasi 20 per halaman seperti daftar master lain (Splitter,
  // Profil kecepatan): daftar VLAN satu OLT bisa puluhan baris.
  const rows = filtered ?? [];
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = rows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  const tableQuery = { ...vlanQuery, data: q.data ? pageRows : filtered };

  return (
    <>
      <TabHead title="VLAN" action={
        <Button id="olt-vlan-add" variant="fiber" onClick={() => setAdding(true)}>Tambah VLAN</Button>
      } />
      <div className="mb-4 flex flex-wrap items-center gap-3">
        {/* Pola cari yang sama dengan halaman lain: ikon kaca pembesar
            di dalam isian filter 42px, bukan isian form polos. */}
        <span className="relative w-full sm:w-72">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input
            ref={searchRef}
            type="search"
            value={search}
            onChange={(e) => { setSearch(e.target.value); setPage(1); }}
            placeholder="Cari nama, nomor, atau tipe VLAN…"
            aria-label="Cari VLAN"
            className={`${filterInput} w-full pl-9`}
          />
        </span>
        {q.data && (
          <p className="text-sm text-muted" aria-live="polite">
            {needle === "" ? `${nf.format(q.data.length)} VLAN` : `${nf.format(filtered?.length ?? 0)} dari ${nf.format(q.data.length)} VLAN`}
          </p>
        )}
      </div>
      {/* Kartu mobile terpaginasi 12 di dalam halaman 20, pola Daftar
          ONU putaran 71: OLT ber-VLAN banyak membuat halaman mobile
          sangat panjang. Tabel desktop tetap 20 per halaman. */}
      <TableCard
        caption="Daftar VLAN"
        key={`${safePage}-${needle}`}
        cardPageSize={12}
        query={tableQuery}
        /* "Nama" dilebur ke kolom VLAN (Tahap 3): nama di atas, nomor VLAN
           mono-num di bawah dalam sel yang sama. */
        columns={[
          { label: "VLAN", className: "w-[18%]" }, { label: "Tipe", className: "w-[13%]" },
          { label: "Tag", className: "w-[9%]" }, { label: "Port uplink", className: "w-[26%]" },
          { label: "Cakupan", className: "w-[12%]" },
          /* Aksi 22%: Port + Ubah + Hapus sebaris; Push ulang (hanya saat
             push gagal) membungkus ke baris kedua di bawahnya. */
          { label: "Aksi", className: "w-[22%] text-right" },
        ]}
        card={(v) => (
          <MobileCard key={v.id}>
            <div className="flex items-center justify-between gap-2">
              <span className="min-w-0 break-words font-medium leading-snug" title={v.name}>{v.name}</span>
              {v.name.replace(/\s+/g, "").toUpperCase() !== `VLAN${v.vlan_id}` && (
                <span className="shrink-0 font-mono-num text-xs text-muted">VLAN {v.vlan_id}</span>
              )}
            </div>
            {/* Meta membungkus penuh: di sentuhan tidak ada tooltip
                untuk memulihkan teks yang terpotong elipsis. */}
            <p className="mt-1 text-xs break-words text-muted"
               title={[typeLabel(v.type), tagLabel(v.tag_action), v.olt_id === null ? "Global" : "OLT",
                 uplinkEntries(v).length > 0 ? portCountLabel(v) : null].filter(Boolean).join(" · ")}>
              {[typeLabel(v.type), tagLabel(v.tag_action), v.olt_id === null ? "Global" : "OLT",
                uplinkEntries(v).length > 0 ? portCountLabel(v) : null].filter(Boolean).join(" · ")}
            </p>
            {(pushFailed(v) || pushPending(v)) && (
              <p className="mt-2 flex flex-wrap items-center gap-2">
                <PushStatePill vlan={v} />
                {v.last_push_error && <span className="text-xs text-down">{v.last_push_error}</span>}
              </p>
            )}
            <div className={cardActions}>
              {pushFailed(v) && (
                <Button size="sm" variant="fiber" className="w-full" disabled={pushBusyFor(v)} busy={pushBusyFor(v)} aria-label={`Kirim ulang VLAN ${v.name}`} onClick={() => pushAgain.mutate(v)}>
                  {pushBusyFor(v) ? "Mengantre kirim…" : "Kirim ulang"}
                </Button>
              )}
              <Button size="sm" variant="secondary" className="w-full" blocked={portBlockReason(v) !== null}
                      aria-label={portBlockReason(v) ? `Atur port uplink ${v.name}: ${portBlockReason(v)}` : `Atur port uplink ${v.name}`}
                      onClick={() => (portBlockReason(v) ? setPortBlockedFor(v) : setPorts(v))}>Port</Button>
              <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah ${v.name}`} onClick={() => setEdit(v)}>Ubah</Button>
              {/* Tanpa Push ulang ada tiga aksi: Hapus melebar penuh. */}
              <Button size="sm" variant="danger" className={`w-full ${pushFailed(v) ? "" : "col-span-2"}`} aria-label={`Hapus ${v.name}`} onClick={() => setRemove(v)}>Hapus</Button>
            </div>
          </MobileCard>
        )}
        empty={needle === "" ? "Belum ada VLAN untuk OLT ini." : "Tidak ada VLAN yang cocok dengan pencarian."}
        emptyIcon={needle === "" ? <Tag size={22} aria-hidden /> : <MagnifyingGlass size={22} aria-hidden />}
        emptyAction={needle === "" ? undefined : (
          <Button size="sm" onClick={() => { setSearch(""); setPage(1); searchRef.current?.focus(); }}>Hapus pencarian</Button>
        )}
        loadingText="Memuat VLAN…"
        row={(v) => (
          <tr key={v.id}>
            {/* Nama + nomor VLAN berpasangan (dokumen §5.3, Tahap 3): nama
                semibold di atas, nomor VLAN mono-num muted di bawah. */}
            <td>
              <span className="block max-w-56 truncate text-sm font-semibold" title={v.name}>{v.name}</span>
              {v.name.replace(/\s+/g, "").toUpperCase() !== `VLAN${v.vlan_id}` && (
                <span className="block font-mono-num text-xs text-muted">VLAN {v.vlan_id}</span>
              )}
              {(pushFailed(v) || pushPending(v)) && (
                <span className="mt-1 flex flex-wrap items-center gap-2">
                  <PushStatePill vlan={v} />
                  {v.last_push_error && <span className="text-xs text-down">{v.last_push_error}</span>}
                </span>
              )}
            </td>
            <td>{typeLabel(v.type)}</td>
            <td>{tagLabel(v.tag_action)}</td>
            <td className="font-mono-num">
              {uplinkEntries(v).length === 0 ? "—" : (
                <span className="flex flex-wrap gap-x-2.5 gap-y-1">
                  {uplinkEntries(v).map(([p, m]) => (
                    <span key={p} className="whitespace-nowrap">
                      {p}: {m === "tagged" ? "Bertag" : "Tanpa tag"}
                    </span>
                  ))}
                </span>
              )}
            </td>
            <td>{v.olt_id === null ? "Global" : "OLT"}</td>
            <td className="text-right">
              {/* Push ulang hanya tampil saat push gagal; baris itu sudah
                  bertambah tinggi oleh pill status push, jadi aksinya
                  boleh membungkus. Baris normal: tiga aksi sebaris. */}
              <div className={pushFailed(v) ? "flex flex-wrap items-center justify-end gap-1" : rowActions}>
                {pushFailed(v) && (
                  <Button size="sm" variant="fiber" disabled={pushBusyFor(v)} busy={pushBusyFor(v)} aria-label={`Kirim ulang VLAN ${v.name}`} onClick={() => pushAgain.mutate(v)}>
                    {pushBusyFor(v) ? "Mengantre kirim…" : "Kirim ulang"}
                  </Button>
                )}
                <Button size="sm" variant="quiet" blocked={portBlockReason(v) !== null}
                        aria-label={portBlockReason(v) ? `Atur port uplink ${v.name}: ${portBlockReason(v)}` : `Atur port uplink ${v.name}`}
                        onClick={() => (portBlockReason(v) ? setPortBlockedFor(v) : setPorts(v))}>Port</Button>
                <Button size="sm" variant="quiet" aria-label={`Ubah ${v.name}`} onClick={() => setEdit(v)}>Ubah</Button>
                <Button size="sm" variant="dangerQuiet" aria-label={`Hapus ${v.name}`} onClick={() => setRemove(v)}>Hapus</Button>
              </div>
            </td>
          </tr>
        )}
      />
      {pages > 1 && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={rows.length} unit="VLAN">
          <Pagination page={safePage} pages={pages} onPage={setPage} label="Paginasi VLAN" />
        </PageFooter>
      )}
      {(adding || edit) && (
        <VlanDrawer oltId={oltId} edit={edit} onClose={() => { setAdding(false); setEdit(null); }} />
      )}
      {ports && (
        <PortsDrawer oltId={oltId} vlan={ports} ports={uplinkPorts} onClose={() => setPorts(null)} />
      )}
      {portBlockedFor && (
        <Confirm title={`Port uplink VLAN ${portBlockedFor.vlan_id}`}
                 body={portBlockReason(portBlockedFor) ?? ""}
                 action="Atur port" danger={false}
                 disabled disabledReason={portBlockReason(portBlockedFor) ?? undefined}
                 onClose={() => setPortBlockedFor(null)}
                 onConfirm={() => setPortBlockedFor(null)} />
      )}
      {pushTarget && (
        <ModalShell
          title={`Job kirim ulang VLAN ${pushTarget.vlan_id}`}
          onClose={() => setPushTarget(null)}
          closeLabel="Tutup"
          error={pushAgain.error?.message ?? null}
        >
          <p className="text-sm text-muted">
            {pushAgain.isPending
              ? "Mengantre job kirim ulang ke OLT…"
              : "Kirim ulang berjalan sebagai job ke OLT. Baris VLAN tetap tampil gagal sampai job sukses di perangkat."}
          </p>
          <JobTrace jobId={pushJobId} />
        </ModalShell>
      )}
      {remove && (
        <Confirm
          title={`Hapus VLAN ${remove.vlan_id}?`}
          body={remove.olt_id === null
            ? "VLAN global akan dihapus langsung (tanpa job) dan berdampak ke semua OLT. ONU yang masih memakainya akan kehilangan layanan."
            : "VLAN akan dihapus dari OLT lewat job. ONU yang masih memakainya akan kehilangan layanan."}
          action="Hapus"
          busy={del.isPending || delJobRunning}
          error={del.error?.message}
          onConfirm={() => del.mutate(remove)}
          onClose={() => { setRemove(null); setDelJob(null); }}
        >
          <JobTrace jobId={delJob} />
        </Confirm>
      )}
    </>
  );
}
