/** Tab jaringan Detail OLT (prototipe 2026-12-02): Pool IP, ACL Remote,
 *  Profil VoIP, Lanjutan, dan editor Pengaturan OLT. Backend master ada di
 *  /api/ip-pools, /api/remote-acls, /api/voip-profiles, /api/olts/{id}/settings,
 *  /api/olts/settings/advanced. Penegakan ACL dan profil VoIP ke perangkat
 *  menunggu verifikasi perintah CLI; UI menyatakan itu apa adanya. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  api, errText, type AdvancedSettings, type IpPool, type OltSettings, type RemoteAcl, type VoipProfile,
} from "../../lib/api";
import { Globe, PhoneCall, ShieldCheck } from "@phosphor-icons/react";
import { CheckField, Confirm, Drawer, Field, FieldGroup, MobileCard, cardActions, input, orDash, rowActions } from "../crud";
import { ErrorState, Skeleton, fmtDec, ipv4Valid, nf } from "../data";
import { EmptyState } from "../ui/EmptyState";
import { Button } from "../ui/button";
import { TonePill } from "../ui/StatusBadge";
import { Card } from "../ui/Card";
import { TabHead } from "./TabHead";
import { PasswordInput } from "../onu/modals/ModalShell";
import { useToast } from "../ui/Toast";
import { useAuth } from "../../lib/auth";

/** Validasi klien drawer jaringan: bentuk IPv4 (ipv4Valid bersama di
 *  data.tsx) dan CIDR dicek di sini supaya galat tampil di bawah
 *  isian dengan kalimat Indonesia, bukan sebagai pesan umum sesudah
 *  permintaan terkirim. Backend tetap penegak terakhir (mis. CIDR
 *  tumpang tindih). */
const cidrValid = (v: string) => {
  const [ip, prefix] = v.split("/");
  return ipv4Valid(ip ?? "") && /^\d+$/.test(prefix ?? "") && Number(prefix) <= 32;
};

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
 *  data dimuat ulang: fokus dipulihkan ke tombol Tambah tab ini,
 *  yang selalu ada, bukan jatuh ke body. */
const focusAddButton = (id: string) => {
  requestAnimationFrame(() => document.getElementById(id)?.focus());
};

/** Kepala tab jaringan mengikuti pola tab Detail OLT lain: TabHead di
 *  luar isi, bukan judul di dalam kartu. Tab tabel (Pool IP, ACL,
 *  VoIP) membungkus tabelnya di NetTable seperti TableCard; tab form
 *  (Lanjutan) membungkus formulirnya di Card seperti panel Informasi
 *  OLT. Judul tidak lagi melompat posisi saat berpindah tab. */
function TabShell({ title, action, form = false, children }: { title: string; action?: React.ReactNode; form?: boolean; children: React.ReactNode }) {
  return (
    <>
      <TabHead title={title} action={action} />
      {form ? <Card>{children}</Card> : children}
    </>
  );
}

/** Cangkang tabel tab jaringan, kelas yang sama dengan section
 *  TableCard: kartu berbingkai di desktop, tray transparan di mobile
 *  supaya MobileCard tampil sebagai kartu mandiri. */
function NetTable({ children }: { children: React.ReactNode }) {
  // Daftar kartu mobile di bawah memakai grid yang sama dengan
  // TableCard (satu kolom ponsel, dua kolom tablet sm sampai lg):
  // flex satu kolom lama membuat kartu selebar layar tablet yang
  // separuh isinya kosong, berbeda dari tab VLAN/Uplink/PON di
  // halaman yang sama.
  return (
    <section className="entrance w-full overflow-hidden rounded-xl border border-subtle bg-surface shadow-card max-lg:border-0 max-lg:bg-transparent max-lg:shadow-none">
      {children}
    </section>
  );
}

function useCrud<T extends { id: number }>(key: string, path: string, oltId: number, label: string) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({
    queryKey: [key, oltId],
    queryFn: () => api<T[]>(`${path}?olt_id=${oltId}`),
  });
  const invalidate = () => qc.invalidateQueries({ queryKey: [key, oltId] });
  const save = useMutation({
    mutationFn: (v: { id?: number; body: unknown }) =>
      api(`${path}${v.id ? `/${v.id}` : ""}`, { method: v.id ? "PATCH" : "POST", json: v.body }),
    // Toast menyebut bendanya seperti toast lain di aplikasi
    // ("Port PON tersimpan", "Pengaturan OLT tersimpan"), bukan
    // "Tersimpan" generik yang tidak memberi tahu apa yang berubah.
    onSuccess: () => { invalidate(); toast.success(`${label} tersimpan`); },
  });
  const remove = useMutation({
    mutationFn: (id: number) => api(`${path}/${id}`, { method: "DELETE" }),
    onSuccess: () => { invalidate(); toast.success(`${label} terhapus`); },
  });
  return { q, save, remove };
}

/* ---------------- Pool IP ---------------- */

type PoolForm = { name: string; cidr: string; kind: "wan" | "management"; gateway: string; note: string };

export function OltPoolsTab({ oltId }: { oltId: number }) {
  const { q, save, remove } = useCrud<IpPool>("ip-pools", "/api/ip-pools", oltId, "Pool IP");
  const [edit, setEdit] = useState<IpPool | null>(null);
  const [adding, setAdding] = useState(false);
  const [del, setDel] = useState<IpPool | null>(null);
  const [form, setForm] = useState<PoolForm>({ name: "", cidr: "", kind: "wan", gateway: "", note: "" });
  const [initial, setInitial] = useState<PoolForm>(form);
  const [tried, setTried] = useState(false);
  const open = (p: IpPool | null) => {
    setEdit(p); setAdding(p === null); setTried(false);
    const f = p ? { name: p.name, cidr: p.cidr, kind: p.kind, gateway: p.gateway ?? "", note: p.note ?? "" }
              : { name: "", cidr: "", kind: "wan" as const, gateway: "", note: "" };
    setForm(f); setInitial(f);
  };
  const dirty = JSON.stringify(form) !== JSON.stringify(initial);
  const errors = {
    name: !form.name.trim() ? "Wajib diisi" : "",
    cidr: !form.cidr.trim() ? "Wajib diisi" : !cidrValid(form.cidr.trim()) ? "Format CIDR tidak valid, contoh 172.29.64.0/22" : "",
    gateway: form.gateway.trim() && !ipv4Valid(form.gateway.trim()) ? "Format IPv4 tidak valid" : "",
  };
  const submit = () => {
    if (errors.name || errors.cidr || errors.gateway) { setTried(true); focusFirstInvalid(); return; }
    save.mutate(
      { id: edit?.id, body: { ...form, name: form.name.trim(), cidr: form.cidr.trim(), olt_id: oltId, gateway: form.gateway.trim() || null, note: form.note.trim() || null } },
      { onSuccess: () => { setEdit(null); setAdding(false); } });
  };
  return (
    <TabShell title="Pool IP ONU" action={<Button id="olt-pool-add" variant="fiber" onClick={() => open(null)}>Tambah pool</Button>}>
      <NetTable>
      {q.isPending ? <Skeleton rows={3} text="Memuat pool IP…" />
        : q.isError ? <ErrorState message={`Gagal memuat pool: ${errText(q.error)}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} />
        : q.data.length === 0 ? (
          <EmptyState
            icon={<Globe size={22} aria-hidden />}
            message="Belum ada pool IP."
          >
            <p className="text-sm text-muted">Pool dipakai pilihan IP statis pada popup WAN dan Mgmt IP.</p>
          </EmptyState>
        )
        : (
          <>
            <div className="hidden overflow-x-auto lg:block">
              <table className="tbl tbl--fixed">
                {/* Satu caption per tabel: caption ganda tidak sah dan
                    yang pertama ("Daftar profil VoIP") menamai tabel
                    pool ini dengan nama tabel lain. */}
                <caption className="sr-only">Daftar pool IP</caption>
                {/* Terpakai 12% dan Bebas 8%: pasangan "12.345 / 65.536"
                    dan hitungan bebas 7 digit meluber pada lebar lama
                    10%/6% di tabel fixed-layout; ruangnya dari Nama dan
                    Catatan yang membungkus/terpotong ber-title. */}
                <thead><tr><th scope="col" className="w-[14%]">Nama</th><th scope="col" className="w-[17%]">Rentang</th><th scope="col" className="w-[8%]">Jenis</th><th scope="col" className="w-[12%] text-right">Terpakai</th><th scope="col" className="w-[8%] text-right">Bebas</th><th scope="col" className="w-[15%]">IP bebas berikutnya</th><th scope="col" className="w-[14%]">Catatan</th><th scope="col" className="w-[12%] text-right">Aksi</th></tr></thead>
                <tbody>
                  {q.data.map((p) => (
                    <tr key={p.id}>
                      <td className="font-semibold break-words">{p.name}</td>
                      <td className="font-mono-num">{p.cidr}</td>
                      <td>{p.kind === "wan" ? "WAN" : "Manajemen"}</td>
                      <td className="text-right font-mono-num">{nf.format(p.used_addresses)} / {nf.format(p.total_addresses)}</td>
                      <td className="text-right font-mono-num">{nf.format(p.free_addresses)}</td>
                      <td className="font-mono-num">{orDash(p.next_free_ip)}</td>
                      <td><span className="block max-w-40 truncate" title={p.note ?? undefined}>{orDash(p.note)}</span></td>
                      <td className="text-right"><div className={rowActions}>
                        <Button size="sm" variant="quiet" aria-label={`Ubah pool ${p.name}`} onClick={() => open(p)}>Ubah</Button>
                        <Button size="sm" variant="dangerQuiet" aria-label={`Hapus pool ${p.name}`} onClick={() => setDel(p)}>Hapus</Button>
                      </div></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="grid grid-cols-1 items-start gap-4 sm:grid-cols-2 lg:hidden">
              {q.data.map((p) => (
                <MobileCard key={p.id}>
                  <p className="font-semibold break-words">{p.name}</p>
                  <p className="font-mono-num text-sm text-muted">{p.cidr} · {p.kind === "wan" ? "WAN" : "Manajemen"}</p>
                  <p className="mt-2 text-sm">Terpakai {nf.format(p.used_addresses)} dari {nf.format(p.total_addresses)} · bebas {nf.format(p.free_addresses)}</p>
                  <p className="mt-1 text-sm text-muted">IP bebas berikutnya <span className="font-mono-num">{p.next_free_ip ?? "—"}</span></p>
                  {p.note && <p className="mt-1 text-sm text-muted">{p.note}</p>}
                  <div className={cardActions}>
                    <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah pool ${p.name}`} onClick={() => open(p)}>Ubah</Button>
                    <Button size="sm" variant="danger" className="w-full" aria-label={`Hapus pool ${p.name}`} onClick={() => setDel(p)}>Hapus</Button>
                  </div>
                </MobileCard>
              ))}
            </div>
          </>
        )}
      </NetTable>
      {(adding || edit) && (
        <Drawer title={edit ? "Ubah pool IP" : "Tambah pool IP"} onClose={() => { setEdit(null); setAdding(false); }}
                onSubmit={submit} busy={save.isPending} dirty={dirty} disabled={edit ? !dirty : false}
                error={save.isError ? errText(save.error) : undefined}>
          <Field label="Nama pool" required error={tried ? errors.name || undefined : undefined}><input className={input} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
          <Field label="Rentang CIDR" required error={tried ? errors.cidr || undefined : undefined}><input className={`${input} font-mono-num`} placeholder="172.29.64.0/22" value={form.cidr} onChange={(e) => setForm({ ...form, cidr: e.target.value })} /></Field>
          <Field label="Jenis">
            <select className={input} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value as PoolForm["kind"] })}>
              <option value="wan">WAN</option><option value="management">Manajemen</option>
            </select>
          </Field>
          <Field label="Gateway" error={tried ? errors.gateway || undefined : undefined}><input className={`${input} font-mono-num`} value={form.gateway} onChange={(e) => setForm({ ...form, gateway: e.target.value })} /></Field>
          <Field label="Catatan (opsional)"><input className={input} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field>
        </Drawer>
      )}
      {del && (
        <Confirm title="Hapus pool IP?" body={`Pool ${del.name} (${del.cidr}) akan dihapus. IP ONU yang sudah terpasang tidak berubah.`}
                 action="Hapus" onClose={() => setDel(null)} busy={remove.isPending}
                 error={remove.isError ? errText(remove.error) : undefined}
                 onConfirm={() => remove.mutate(del.id, { onSuccess: () => { setDel(null); focusAddButton("olt-pool-add"); } })} />
      )}
    </TabShell>
  );
}

/* ---------------- ACL Remote ---------------- */

type AclForm = { name: string; cidr: string; purpose: "wan" | "management"; note: string };

export function OltAclsTab({ oltId }: { oltId: number }) {
  const { q, save, remove } = useCrud<RemoteAcl>("remote-acls", "/api/remote-acls", oltId, "ACL remote");
  const [edit, setEdit] = useState<RemoteAcl | null>(null);
  const [adding, setAdding] = useState(false);
  const [del, setDel] = useState<RemoteAcl | null>(null);
  const [form, setForm] = useState<AclForm>({ name: "", cidr: "", purpose: "wan", note: "" });
  const [initial, setInitial] = useState<AclForm>(form);
  const [tried, setTried] = useState(false);
  const open = (a: RemoteAcl | null) => {
    setEdit(a); setAdding(a === null); setTried(false);
    const f = a ? { name: a.name, cidr: a.cidr, purpose: a.purpose, note: a.note ?? "" }
              : { name: "", cidr: "", purpose: "wan" as const, note: "" };
    setForm(f); setInitial(f);
  };
  const dirty = JSON.stringify(form) !== JSON.stringify(initial);
  const errors = {
    name: !form.name.trim() ? "Wajib diisi" : "",
    cidr: !form.cidr.trim() ? "Wajib diisi" : !cidrValid(form.cidr.trim()) ? "Format CIDR tidak valid, contoh 172.16.152.0/24" : "",
  };
  const submit = () => {
    if (errors.name || errors.cidr) { setTried(true); focusFirstInvalid(); return; }
    save.mutate(
      { id: edit?.id, body: { ...form, name: form.name.trim(), cidr: form.cidr.trim(), olt_id: oltId, note: form.note.trim() || null } },
      { onSuccess: () => { setEdit(null); setAdding(false); } });
  };
  return (
    <TabShell title="ACL Remote" action={<Button id="olt-acl-add" variant="fiber" onClick={() => open(null)}>Tambah ACL</Button>}>
      <p className="mb-4 text-sm text-muted">Daftar jaringan yang diizinkan akses remote. Penerapan ke perangkat menunggu verifikasi perintah CLI; daftar ini menjadi acuan pilihan pada popup WAN.</p>
      <NetTable>
      {q.isPending ? <Skeleton rows={3} text="Memuat ACL…" />
        : q.isError ? <ErrorState message={`Gagal memuat ACL: ${errText(q.error)}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} />
        : q.data.length === 0 ? (
          <EmptyState icon={<ShieldCheck size={22} aria-hidden />} message="Belum ada ACL remote." />
        ) : (
          <>
            <div className="hidden overflow-x-auto lg:block">
              <table className="tbl tbl--fixed">
                <caption className="sr-only">Daftar ACL remote</caption>
                <thead><tr><th scope="col" className="w-[24%]">Nama</th><th scope="col" className="w-[20%]">Jaringan</th><th scope="col" className="w-[20%]">Untuk</th><th scope="col" className="w-[20%]">Catatan</th><th scope="col" className="w-[16%] text-right">Aksi</th></tr></thead>
                <tbody>
                  {q.data.map((a) => (
                    <tr key={a.id}>
                      <td className="font-semibold break-words">{a.name}</td>
                      <td className="font-mono-num">{a.cidr}</td>
                      <td>{a.purpose === "wan" ? "Akses remote WAN" : "Manajemen"}</td>
                      <td><span className="block max-w-40 truncate" title={a.note ?? undefined}>{orDash(a.note)}</span></td>
                      <td className="text-right"><div className={rowActions}>
                        <Button size="sm" variant="quiet" aria-label={`Ubah ACL ${a.name}`} onClick={() => open(a)}>Ubah</Button>
                        <Button size="sm" variant="dangerQuiet" aria-label={`Hapus ACL ${a.name}`} onClick={() => setDel(a)}>Hapus</Button>
                      </div></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="grid grid-cols-1 items-start gap-4 sm:grid-cols-2 lg:hidden">
              {q.data.map((a) => (
                <MobileCard key={a.id}>
                  <p className="font-semibold break-words">{a.name}</p>
                  <p className="font-mono-num text-sm text-muted">{a.cidr}</p>
                  <p className="mt-2 text-sm">{a.purpose === "wan" ? "Akses remote WAN" : "Manajemen"}</p>
                  {a.note && <p className="mt-1 text-sm text-muted">{a.note}</p>}
                  <div className={cardActions}>
                    <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah ACL ${a.name}`} onClick={() => open(a)}>Ubah</Button>
                    <Button size="sm" variant="danger" className="w-full" aria-label={`Hapus ACL ${a.name}`} onClick={() => setDel(a)}>Hapus</Button>
                  </div>
                </MobileCard>
              ))}
            </div>
          </>
        )}
      </NetTable>
      {(adding || edit) && (
        <Drawer title={edit ? "Ubah ACL" : "Tambah ACL"} onClose={() => { setEdit(null); setAdding(false); }}
                onSubmit={submit} busy={save.isPending} dirty={dirty} disabled={edit ? !dirty : false}
                error={save.isError ? errText(save.error) : undefined}>
          <Field label="Nama ACL" required error={tried ? errors.name || undefined : undefined}><input className={input} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
          <Field label="Jaringan CIDR" required error={tried ? errors.cidr || undefined : undefined}><input className={`${input} font-mono-num`} placeholder="172.16.152.0/24" value={form.cidr} onChange={(e) => setForm({ ...form, cidr: e.target.value })} /></Field>
          <Field label="Untuk">
            <select className={input} value={form.purpose} onChange={(e) => setForm({ ...form, purpose: e.target.value as AclForm["purpose"] })}>
              <option value="wan">Akses remote WAN</option><option value="management">Manajemen</option>
            </select>
          </Field>
          <Field label="Catatan (opsional)"><input className={input} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} /></Field>
        </Drawer>
      )}
      {del && (
        <Confirm title="Hapus ACL?" body={`ACL ${del.name} (${del.cidr}) akan dihapus dari daftar.`}
                 action="Hapus" onClose={() => setDel(null)} busy={remove.isPending}
                 error={remove.isError ? errText(remove.error) : undefined}
                 onConfirm={() => remove.mutate(del.id, { onSuccess: () => { setDel(null); focusAddButton("olt-acl-add"); } })} />
      )}
    </TabShell>
  );
}

/* ---------------- Profil VoIP ---------------- */

const CODECS = ["G.711", "G.729", "G.722"] as const;
type VoipForm = { name: string; sip_server: string; sip_port: number; codecs: string[]; is_default: boolean };

export function OltVoipTab({ oltId }: { oltId: number }) {
  const { q, save, remove } = useCrud<VoipProfile>("voip-profiles", "/api/voip-profiles", oltId, "Profil VoIP");
  const [edit, setEdit] = useState<VoipProfile | null>(null);
  const [adding, setAdding] = useState(false);
  const [del, setDel] = useState<VoipProfile | null>(null);
  const [form, setForm] = useState<VoipForm>({ name: "", sip_server: "", sip_port: 5060, codecs: ["G.711"], is_default: false });
  const [initial, setInitial] = useState<VoipForm>(form);
  const [tried, setTried] = useState(false);
  const open = (v: VoipProfile | null) => {
    setEdit(v); setAdding(v === null); setTried(false);
    const f = v ? { name: v.name, sip_server: v.sip_server, sip_port: v.sip_port, codecs: [...v.codecs], is_default: v.is_default }
              : { name: "", sip_server: "", sip_port: 5060, codecs: ["G.711"], is_default: false };
    setForm(f); setInitial(f);
  };
  const dirty = JSON.stringify(form) !== JSON.stringify(initial);
  const toggleCodec = (c: string) =>
    setForm({ ...form, codecs: form.codecs.includes(c) ? form.codecs.filter((x) => x !== c) : [...form.codecs, c] });
  const errors = {
    name: !form.name.trim() ? "Wajib diisi" : "",
    // Server SIP satu token host/IP (backend menolak spasi sejak skema):
    // spasi di tengah ditolak di sini juga supaya galatnya di bawah isian.
    sip_server: !form.sip_server.trim() ? "Wajib diisi"
      : /\s/.test(form.sip_server.trim()) ? "Server SIP tidak boleh memuat spasi" : "",
    sip_port: !Number.isInteger(form.sip_port) || form.sip_port < 1 || form.sip_port > 65535 ? "Port harus 1 sampai 65535" : "",
    codecs: form.codecs.length === 0 ? "Pilih minimal satu codec" : "",
  };
  const submit = () => {
    if (errors.name || errors.sip_server || errors.sip_port || errors.codecs) { setTried(true); focusFirstInvalid(); return; }
    save.mutate(
      { id: edit?.id, body: { ...form, name: form.name.trim(), sip_server: form.sip_server.trim(), olt_id: oltId } },
      { onSuccess: () => { setEdit(null); setAdding(false); } });
  };
  return (
    <TabShell title="Profil VoIP" action={<Button id="olt-voip-add" variant="fiber" onClick={() => open(null)}>Tambah profil VoIP</Button>}>
      <p className="mb-4 text-sm text-muted">Master server SIP untuk layanan suara. Pengaktifan VoIP per ONU tetap lewat aksi VoIP di Detail ONU.</p>
      <NetTable>
      {q.isPending ? <Skeleton rows={3} text="Memuat profil VoIP…" />
        : q.isError ? <ErrorState message={`Gagal memuat profil: ${errText(q.error)}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} />
        : q.data.length === 0 ? (
          <EmptyState icon={<PhoneCall size={22} aria-hidden />} message="Belum ada profil VoIP." />
        ) : (
          <>
            <div className="hidden overflow-x-auto lg:block">
              <table className="tbl tbl--fixed">
                <caption className="sr-only">Daftar profil VoIP</caption>
                <thead><tr><th scope="col" className="w-[28%]">Nama</th><th scope="col" className="w-[34%]">Server SIP</th><th scope="col" className="w-[20%]">Codec</th><th scope="col" className="w-[18%] text-right">Aksi</th></tr></thead>
                <tbody>
                  {q.data.map((v) => (
                    <tr key={v.id}>
                      <td className="font-semibold break-words">{v.name}{v.is_default && (
                        <TonePill tone="brand" dot={false} className="ml-2 align-middle">Bawaan</TonePill>
                      )}</td>
                      <td className="font-mono-num break-all">{v.sip_server}:{v.sip_port}</td>
                      <td>{v.codecs.join(", ")}</td>
                      <td className="text-right"><div className={rowActions}>
                        <Button size="sm" variant="quiet" aria-label={`Ubah profil VoIP ${v.name}`} onClick={() => open(v)}>Ubah</Button>
                        <Button size="sm" variant="dangerQuiet" aria-label={`Hapus profil VoIP ${v.name}`} onClick={() => setDel(v)}>Hapus</Button>
                      </div></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="grid grid-cols-1 items-start gap-4 sm:grid-cols-2 lg:hidden">
              {q.data.map((v) => (
                <MobileCard key={v.id}>
                  <p className="font-semibold break-words">{v.name}{v.is_default && (
                    <TonePill tone="brand" dot={false} className="ml-2 align-middle">Bawaan</TonePill>
                  )}</p>
                  <p className="font-mono-num text-sm break-all text-muted">{v.sip_server}:{v.sip_port}</p>
                  <p className="mt-2 text-sm">Codec {v.codecs.join(", ")}</p>
                  <div className={cardActions}>
                    <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah profil VoIP ${v.name}`} onClick={() => open(v)}>Ubah</Button>
                    <Button size="sm" variant="danger" className="w-full" aria-label={`Hapus profil VoIP ${v.name}`} onClick={() => setDel(v)}>Hapus</Button>
                  </div>
                </MobileCard>
              ))}
            </div>
          </>
        )}
      </NetTable>
      {(adding || edit) && (
        <Drawer title={edit ? "Ubah profil VoIP" : "Tambah profil VoIP"} onClose={() => { setEdit(null); setAdding(false); }}
                onSubmit={submit} busy={save.isPending} dirty={dirty} disabled={edit ? !dirty : false}
                error={save.isError ? errText(save.error) : undefined}>
          <Field label="Nama profil" required error={tried ? errors.name || undefined : undefined}><input className={input} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
          <Field label="Server SIP" required error={tried ? errors.sip_server || undefined : undefined}><input className={`${input} font-mono-num`} value={form.sip_server} onChange={(e) => setForm({ ...form, sip_server: e.target.value })} /></Field>
          <Field label="Port SIP" required error={tried ? errors.sip_port || undefined : undefined}><input className={`${input} font-mono-num`} type="number" min={1} max={65535} value={form.sip_port} onChange={(e) => setForm({ ...form, sip_port: Number(e.target.value) })} /></Field>
          <FieldGroup label="Codec" required error={tried ? errors.codecs || undefined : undefined}>
            <div className="flex flex-wrap gap-4 py-1">
              {CODECS.map((c) => (
                <label key={c} className="flex min-h-11 cursor-pointer items-center gap-2 rounded-sm px-2 text-sm transition-colors duration-150 ease-out motion-reduce:transition-none hover:bg-sunken">
                  <input type="checkbox" className="size-4 shrink-0 accent-brand" checked={form.codecs.includes(c)} onChange={() => toggleCodec(c)} /> {c}
                </label>
              ))}
            </div>
          </FieldGroup>
          <CheckField label="Jadikan profil bawaan">
            <input type="checkbox" className="size-4 shrink-0 accent-brand" checked={form.is_default} onChange={(e) => setForm({ ...form, is_default: e.target.checked })} />
          </CheckField>
        </Drawer>
      )}
      {del && (
        <Confirm title="Hapus profil VoIP?" body={`Profil ${del.name} akan dihapus dari master.`}
                 action="Hapus" onClose={() => setDel(null)} busy={remove.isPending}
                 error={remove.isError ? errText(remove.error) : undefined}
                 onConfirm={() => remove.mutate(del.id, { onSuccess: () => { setDel(null); focusAddButton("olt-voip-add"); } })} />
      )}
    </TabShell>
  );
}

/* ---------------- Lanjutan ---------------- */

export function OltAdvancedTab({ oltId }: { oltId: number }) {
  const { isSuperadmin } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["advanced-settings"], queryFn: () => api<AdvancedSettings>("/api/olts/settings/advanced") });
  const [form, setForm] = useState<AdvancedSettings | null>(null);
  const save = useMutation({
    mutationFn: (body: Partial<AdvancedSettings>) =>
      api<AdvancedSettings>("/api/olts/settings/advanced", { method: "PATCH", json: body }),
    onSuccess: (data) => {
      qc.setQueryData(["advanced-settings"], data);
      setForm(null);
      toast.success(data.requires_worker_restart
        ? "Tersimpan. Interval baru berlaku setelah worker dimulai ulang."
        : "Pengaturan lanjutan tersimpan");
    },
  });
  const saveConfig = useMutation({
    mutationFn: () => api(`/api/olts/${oltId}/save-config`, { method: "POST" }),
    onSuccess: () => toast.success("Job simpan konfigurasi diantrekan"),
  });
  // Keadaan muat dan gagal tetap di dalam cangkang tab yang sama dengan
  // keadaan berhasil, supaya judul dan kartu tab tidak hilang sesaat.
  if (q.isPending) return <TabShell title="Lanjutan" form><Skeleton rows={4} text="Memuat pengaturan lanjutan…" /></TabShell>;
  if (q.isError) return <TabShell title="Lanjutan" form><ErrorState message={`Gagal memuat: ${errText(q.error)}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} /></TabShell>;
  const v = form ?? q.data;
  // Isian dikosongkan disimpan sebagai 0 dan ditampilkan kosong (bukan
  // angka 0 yang menyesatkan); Simpan mati sampai semua interval valid.
  const num = (key: keyof AdvancedSettings) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm({ ...v, [key]: e.target.value === "" ? 0 : Number(e.target.value) });
  const numVal = (n: number) => (n === 0 ? "" : n);
  // Padanan manusia untuk interval detik besar (900 terbaca sebagai
  // 15 menit tanpa hitung mental); di bawah semenit tidak perlu.
  const humanSecs = (n: number) => n >= 3600
    ? `Setara ${fmtDec(n / 3600, n % 3600 ? 1 : 0)} jam`
    : n >= 60 ? `Setara ${fmtDec(n / 60, n % 60 ? 1 : 0)} menit` : "";
  const humanMins = (n: number) => n >= 60
    ? `Setara ${fmtDec(n / 60, n % 60 ? 1 : 0)} jam` : "";
  // Batas atas sama dengan skema backend AdvancedSettingsUpdate: tanpa
  // cek ini nilai di atas batas lolos di UI lalu ditolak 422 generik.
  // Interval simpan otomatis hanya wajib valid saat sakelarnya aktif;
  // saat mati isian dinonaktifkan dan nilai tersimpan yang terkirim,
  // supaya mematikan simpan otomatis tidak terhalang isian kosong.
  const autoSaveMins = v.auto_save_config_minutes >= 5 && v.auto_save_config_minutes <= 1440
    ? v.auto_save_config_minutes : q.data.auto_save_config_minutes;
  const valid = v.polling_status_seconds >= 30 && v.polling_status_seconds <= 3600
    && v.polling_metadata_seconds >= 30 && v.polling_metadata_seconds <= 3600
    && v.polling_optical_seconds >= 60 && v.polling_optical_seconds <= 86400
    && v.polling_unconfigured_seconds >= 30 && v.polling_unconfigured_seconds <= 3600
    && v.traffic_sample_minutes >= 1 && v.traffic_sample_minutes <= 60
    && (!v.auto_save_config_enabled || (v.auto_save_config_minutes >= 5 && v.auto_save_config_minutes <= 1440));
  // Galat per isian di bawah isian itu sendiri (pola Field drawer lain),
  // bukan satu kalimat panjang di bawah formulir yang memaksa operator
  // mencocokkan rentang ke isian yang salah satu per satu.
  const rangeError = (ok: boolean, text: string) => (form !== null && !ok ? text : undefined);
  const fieldErrors = {
    status: rangeError(v.polling_status_seconds >= 30 && v.polling_status_seconds <= 3600, "Harus 30 sampai 3.600 detik"),
    metadata: rangeError(v.polling_metadata_seconds >= 30 && v.polling_metadata_seconds <= 3600, "Harus 30 sampai 3.600 detik"),
    optical: rangeError(v.polling_optical_seconds >= 60 && v.polling_optical_seconds <= 86400, "Harus 60 sampai 86.400 detik"),
    unconfigured: rangeError(v.polling_unconfigured_seconds >= 30 && v.polling_unconfigured_seconds <= 3600, "Harus 30 sampai 3.600 detik"),
    traffic: rangeError(v.traffic_sample_minutes >= 1 && v.traffic_sample_minutes <= 60, "Harus 1 sampai 60 menit"),
    autosave: rangeError(!v.auto_save_config_enabled || (v.auto_save_config_minutes >= 5 && v.auto_save_config_minutes <= 1440), "Harus 5 sampai 1.440 menit"),
  };
  const toggle = (key: keyof AdvancedSettings) => (e: React.ChangeEvent<HTMLInputElement>) =>
    setForm({ ...v, [key]: e.target.checked });
  // Kotor hanya bila nilai benar-benar beda dari tersimpan (mengubah lalu
  // mengembalikan ke angka semula tidak lagi menyalakan Simpan).
  const dirty = form !== null && (Object.keys(q.data) as (keyof AdvancedSettings)[])
    .some((k) => k !== "requires_worker_restart" && form[k] !== q.data[k]);
  return (
    <TabShell title="Lanjutan" form>
      {/* Pengaturan lanjutan berlaku global untuk semua OLT: backend hanya
          menerima perubahan dari Superadmin, jadi Admin melihatnya
          baca-saja (bukan tombol Simpan yang pasti ditolak 403). */}
      <fieldset disabled={!isSuperadmin} className="min-w-0">
      {/* Tiga kolom di desktop: lima isian interval mengisi dua baris
          3+2 dan sel terakhir diisi catatan keberlakuan interval yang
          sebelumnya menggantung di bawah formulir, jadi tidak ada lagi
          kolom kanan kosong di samping Interval sampel trafik dan
          urutan isian tidak berubah. */}
      <div className="grid gap-x-4 sm:grid-cols-2 lg:grid-cols-3">
        <Field label="Interval sinkron status ONU (detik)" required error={fieldErrors.status}><input className={`${input} font-mono-num`} type="number" min={30} max={3600} value={numVal(v.polling_status_seconds)} onChange={num("polling_status_seconds")} />{humanSecs(v.polling_status_seconds) && <span className="mt-1.5 block text-xs text-muted">{humanSecs(v.polling_status_seconds)}</span>}</Field>
        <Field label="Interval sinkron metadata ONU (detik)" required error={fieldErrors.metadata}><input className={`${input} font-mono-num`} type="number" min={30} max={3600} value={numVal(v.polling_metadata_seconds)} onChange={num("polling_metadata_seconds")} />{humanSecs(v.polling_metadata_seconds) && <span className="mt-1.5 block text-xs text-muted">{humanSecs(v.polling_metadata_seconds)}</span>}</Field>
        <Field label="Interval sinkron optik dan metrik (detik)" required error={fieldErrors.optical}><input className={`${input} font-mono-num`} type="number" min={60} max={86400} value={numVal(v.polling_optical_seconds)} onChange={num("polling_optical_seconds")} />{humanSecs(v.polling_optical_seconds) && <span className="mt-1.5 block text-xs text-muted">{humanSecs(v.polling_optical_seconds)}</span>}</Field>
        <Field label="Interval pindai unconfigured (detik)" required error={fieldErrors.unconfigured}><input className={`${input} font-mono-num`} type="number" min={30} max={3600} value={numVal(v.polling_unconfigured_seconds)} onChange={num("polling_unconfigured_seconds")} />{humanSecs(v.polling_unconfigured_seconds) && <span className="mt-1.5 block text-xs text-muted">{humanSecs(v.polling_unconfigured_seconds)}</span>}</Field>
        <Field label="Interval sampel trafik (menit)" required error={fieldErrors.traffic}><input className={`${input} font-mono-num`} type="number" min={1} max={60} value={numVal(v.traffic_sample_minutes)} onChange={num("traffic_sample_minutes")} />{humanMins(v.traffic_sample_minutes) && <span className="mt-1.5 block text-xs text-muted">{humanMins(v.traffic_sample_minutes)}</span>}</Field>
        <p className="mb-3.5 self-center text-sm text-muted">Perubahan interval berlaku setelah worker dimulai ulang. Sakelar simpan otomatis dan hapus otomatis berlaku langsung.</p>
      </div>
      {/* items-start: tinggi kartu mengikuti isi. Tanpa itu kartu Hapus
          otomatis meregang setinggi kartu Simpan otomatis dan menyisakan
          ruang kosong besar di bawah teksnya (tangkapan putaran 47). */}
      <div className="mt-4 grid items-start gap-4 sm:grid-cols-2">
        <div className="rounded-xl border border-subtle bg-subtle p-5">
          <CheckField label="Simpan konfigurasi OLT otomatis">
            <input type="checkbox" className="size-4 shrink-0 accent-brand" checked={v.auto_save_config_enabled} onChange={toggle("auto_save_config_enabled")} />
          </CheckField>
          <div className="mt-3">
            <Field label="Interval simpan otomatis (menit)" required={v.auto_save_config_enabled} error={fieldErrors.autosave}><input className={`${input} font-mono-num`} type="number" min={5} max={1440} disabled={!v.auto_save_config_enabled} value={numVal(v.auto_save_config_minutes)} onChange={num("auto_save_config_minutes")} />{v.auto_save_config_enabled && humanMins(v.auto_save_config_minutes) && <span className="mt-1.5 block text-xs text-muted">{humanMins(v.auto_save_config_minutes)}</span>}</Field>
          </div>
        </div>
        <div className="rounded-xl border border-subtle bg-subtle p-5">
          <CheckField label="Hapus otomatis ONU yang hilang dari OLT">
            <input type="checkbox" className="size-4 shrink-0 accent-brand" checked={v.auto_delete_missing_enabled} onChange={toggle("auto_delete_missing_enabled")} />
          </CheckField>
          <p className="mt-3 text-sm text-muted">ONU yang tidak ada lagi di inventaris OLT dihapus lunak saat sinkron, dengan penjaga snapshot utuh dan hilang massal.</p>
        </div>
      </div>
      {save.isError && <p className="mt-2 text-sm text-down" role="alert">{errText(save.error)}</p>}
      {saveConfig.isError && <p className="mt-2 text-sm text-down" role="alert">Simpan konfigurasi ke OLT gagal: {errText(saveConfig.error)}</p>}
      </fieldset>
      <div className="mt-5 flex flex-col gap-2.5 sm:flex-row sm:flex-wrap">
        <Button variant="fiber" className="w-full sm:w-auto" busy={save.isPending} disabled={!dirty || !valid || !isSuperadmin}
                onClick={() => {
                  if (!form) return;
                  // requires_worker_restart hanya penanda respons GET;
                  // skema PATCH menolak field asing.
                  const { requires_worker_restart: _penanda, ...isi } = form;
                  save.mutate({ ...isi, auto_save_config_minutes: autoSaveMins });
                }}>Simpan</Button>
        {dirty && <Button variant="secondary" className="w-full sm:w-auto" onClick={() => setForm(null)}>Urungkan perubahan</Button>}
        <Button className="w-full sm:w-auto" busy={saveConfig.isPending} onClick={() => saveConfig.mutate()}>Simpan konfigurasi ke OLT</Button>
      </div>
      {/* Simpan mati karena belum ada perubahan dinyatakan seperti
          kaki DrawerShell; sebab tidak sah sudah terbaca di galat
          per isian, sebab peran di catatan Superadmin di bawah. */}
      {isSuperadmin && !dirty && <p className="mt-3 text-sm text-muted">Belum ada perubahan untuk disimpan.</p>}
      {!isSuperadmin && <p className="mt-3 text-sm text-muted">Pengaturan ini berlaku global untuk semua OLT; hanya Superadmin yang bisa mengubahnya.</p>}
    </TabShell>
  );
}

/* ---------------- Editor Pengaturan OLT ---------------- */

export function OltSettingsModal({ oltId, onClose }: { oltId: number; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["olt-settings", oltId], queryFn: () => api<OltSettings>(`/api/olts/${oltId}/settings`) });
  const [form, setForm] = useState<Record<string, string>>({});
  const [tried, setTried] = useState(false);
  const save = useMutation({
    mutationFn: (body: Record<string, unknown>) =>
      api<OltSettings>(`/api/olts/${oltId}/settings`, { method: "PATCH", json: body }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["olt-settings", oltId] });
      qc.invalidateQueries({ queryKey: ["olts", oltId, "detail"] });
      toast.success("Pengaturan OLT tersimpan");
      onClose();
    },
  });
  // Keadaan muat dan gagal tetap di dalam drawer yang sama supaya tidak
  // muncul sebagai blok lepas di halaman dan selalu bisa ditutup.
  if (q.isPending) return (
    <Drawer title="Ubah pengaturan OLT" onClose={onClose} onSubmit={() => {}} disabled disabledReason="Memuat pengaturan…">
      <Skeleton rows={3} text="Memuat pengaturan…" />
    </Drawer>
  );
  if (q.isError) return (
    <Drawer title="Ubah pengaturan OLT" onClose={onClose} onSubmit={() => {}} disabled disabledReason="Pengaturan gagal dimuat.">
      <ErrorState message={`Gagal memuat: ${errText(q.error)}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} />
    </Drawer>
  );
  const d = q.data;
  const val = (key: string, fallback: string) => form[key] ?? fallback;
  const set = (key: string) => (e: React.ChangeEvent<HTMLInputElement>) => setForm({ ...form, [key]: e.target.value });
  const setVal = (key: string) => (v: string) => setForm({ ...form, [key]: v });
  // Kotor bila ada isian yang benar-benar beda dari nilai tersimpan: angka
  // dibandingkan sebagai angka ("-30.0" sama dengan -30), NTP sebagai daftar,
  // kredensial kosong berarti tidak berubah.
  const fallbacks: Record<string, string> = {
    name: d.name, host: d.host, cli_port: String(d.cli_port), snmp_port: String(d.snmp_port),
    cli_username: "", cli_password: "", snmp_community: "",
    cli_enable_password: "", snmp_community_rw: "",
    clear_cli_enable_password: "0", clear_snmp_community_rw: "0",
    max_igmp_channels: d.max_igmp_channels === null ? "" : String(d.max_igmp_channels),
    connection_note: d.connection_note ?? "",
    signal_warn_dbm: String(d.signal_warn_dbm), signal_critical_dbm: String(d.signal_critical_dbm),
    reject_below_dbm: d.reject_below_dbm === null ? "" : String(d.reject_below_dbm),
    max_onu_per_port: String(d.max_onu_per_port),
    ntp_servers: d.ntp_servers.join(", "),
    iptv_enabled: d.iptv_enabled ? "1" : "0", snmp_traps_enabled: d.snmp_traps_enabled ? "1" : "0",
  };
  const numKeysSet = new Set(["cli_port", "snmp_port", "max_onu_per_port", "signal_warn_dbm", "signal_critical_dbm", "reject_below_dbm", "max_igmp_channels"]);
  const dirty = Object.entries(form).some(([k, v]) => {
    const fb = fallbacks[k];
    if (fb === undefined) return v !== "";
    if (k === "ntp_servers")
      return v.split(",").map((x) => x.trim()).filter(Boolean).join(",") !== d.ntp_servers.join(",");
    if (numKeysSet.has(k)) {
      if (v === "" || fb === "") return v !== fb;
      return Number(v) !== Number(fb);
    }
    return v !== fb;
  });
  // Isian angka/nama yang dikosongkan tidak boleh diam-diam dilewati
  // body (Simpan tampak berhasil padahal nilai lama bertahan): galat
  // tampil di bawah isian dan pengiriman berhenti.
  const portError = (v: string) =>
    !/^\d+$/.test(v) || Number(v) < 1 || Number(v) > 65535 ? "Port harus 1 sampai 65535" : "";
  const numError = (v: string) => (v.trim() === "" || !Number.isFinite(Number(v)) ? "Harus berupa angka" : "");
  // Rentang yang sama dengan skema backend (-40 s.d. 10 dBm), dan ambang
  // kritis harus di bawah ambang peringatan (lebih negatif): tanpa cek
  // silang ini pasangan terbalik tersimpan dan peringatan tidak pernah
  // mendahului kritis.
  /* Cerminan skema backend: ambang dBm hidup di domain Rx sah
     -40 <= dBm < 0; ambang >= 0 membuat semua ONU masuk perhatian. */
  const dbmError = (v: string) =>
    numError(v) || (Number(v) < -40 || Number(v) >= 0 ? "Harus -40 sampai di bawah 0 dBm" : "");
  const errors = {
    name: !val("name", d.name).trim() ? "Wajib diisi" : "",
    host: !val("host", d.host).trim() ? "Wajib diisi" : !ipv4Valid(val("host", d.host).trim()) ? "Format IPv4 tidak valid" : "",
    cli_port: portError(val("cli_port", String(d.cli_port))),
    snmp_port: portError(val("snmp_port", String(d.snmp_port))),
    signal_warn_dbm: dbmError(val("signal_warn_dbm", String(d.signal_warn_dbm))),
    signal_critical_dbm: dbmError(val("signal_critical_dbm", String(d.signal_critical_dbm)))
      || (Number(val("signal_critical_dbm", String(d.signal_critical_dbm))) >= Number(val("signal_warn_dbm", String(d.signal_warn_dbm)))
        ? "Ambang kritis harus di bawah ambang peringatan" : ""),
    reject_below_dbm: val("reject_below_dbm", d.reject_below_dbm === null ? "" : String(d.reject_below_dbm)).trim() === ""
      ? "" : dbmError(val("reject_below_dbm", "")),
    max_igmp_channels: val("max_igmp_channels", d.max_igmp_channels === null ? "" : String(d.max_igmp_channels)).trim() === ""
      ? "" : (!/^\d+$/.test(val("max_igmp_channels", "")) || Number(val("max_igmp_channels", "")) < 1 || Number(val("max_igmp_channels", "")) > 1024
        ? "Harus 1 sampai 1024" : ""),
    max_onu_per_port: !/^\d+$/.test(val("max_onu_per_port", String(d.max_onu_per_port)))
      || Number(val("max_onu_per_port", String(d.max_onu_per_port))) < 1
      || Number(val("max_onu_per_port", String(d.max_onu_per_port))) > 256 ? "Harus 1 sampai 256" : "",
    // Cerminan skema backend: maks 8 token host/IP, tanpa spasi di dalam token.
    ntp_servers: (() => {
      const tokens = val("ntp_servers", d.ntp_servers.join(", ")).split(",").map((x) => x.trim()).filter(Boolean);
      if (tokens.length > 8) return "Maksimal 8 server NTP";
      if (tokens.some((t) => /\s/.test(t))) return "Server NTP tidak boleh memuat spasi, pisahkan dengan koma";
      return "";
    })(),
  };
  const submit = () => {
    if (Object.values(errors).some(Boolean)) { setTried(true); focusFirstInvalid(); return; }
    const body: Record<string, unknown> = {};
    const textKeys = ["name", "host", "cli_username", "cli_password", "snmp_community"];
    for (const k of textKeys) if (form[k]) body[k] = form[k];
    // Kredensial opsional: nilai baru menang atas flag hapus bila
    // keduanya terisi; flag hapus hanya dikirim bila tidak ada nilai baru.
    if (form.cli_enable_password) body.cli_enable_password = form.cli_enable_password;
    else if (form.clear_cli_enable_password === "1") body.clear_cli_enable_password = true;
    if (form.snmp_community_rw) body.snmp_community_rw = form.snmp_community_rw;
    else if (form.clear_snmp_community_rw === "1") body.clear_snmp_community_rw = true;
    if (form.max_igmp_channels !== undefined) {
      if (form.max_igmp_channels === "") {
        if (d.max_igmp_channels !== null) body.clear_max_igmp_channels = true;
      } else body.max_igmp_channels = Number(form.max_igmp_channels);
    }
    // Catatan koneksi boleh dikosongkan: kirim "" supaya tersimpan kosong,
    // bukan tertinggal nilai lama.
    if (form.connection_note !== undefined) body.connection_note = form.connection_note;
    const numKeys = ["cli_port", "snmp_port", "max_onu_per_port", "signal_warn_dbm", "signal_critical_dbm"];
    for (const k of numKeys) if (form[k]) body[k] = Number(form[k]);
    if (form.reject_below_dbm !== undefined) {
      if (form.reject_below_dbm === "") {
        if (d.reject_below_dbm !== null) body.clear_reject_below = true;
      } else body.reject_below_dbm = Number(form.reject_below_dbm);
    }
    if (form.ntp_servers !== undefined)
      body.ntp_servers = form.ntp_servers.split(",").map((x) => x.trim()).filter(Boolean);
    if (form.iptv_enabled !== undefined) body.iptv_enabled = form.iptv_enabled === "1";
    if (form.snmp_traps_enabled !== undefined) body.snmp_traps_enabled = form.snmp_traps_enabled === "1";
    save.mutate(body);
  };
  // Judul grup drawer panjang ini: dua puluh isian datar tanpa kelompok
  // memaksa operator memindai semuanya untuk satu perubahan. Gaya judul
  // mengikuti kepala Panel (uppercase text-xs muted), pemisah cukup
  // jarak, tanpa garis tambahan.
  const groupHead = "mt-6 mb-2.5 text-xs font-semibold uppercase tracking-wide text-muted first:mt-0";
  return (
    <Drawer title="Ubah pengaturan OLT" onClose={onClose} onSubmit={submit}
            busy={save.isPending} dirty={dirty} disabled={!dirty}
            error={save.isError ? errText(save.error) : undefined}>
      <p className={groupHead}>Koneksi</p>
      <Field label="Nama OLT" required error={tried ? errors.name || undefined : undefined}><input className={input} value={val("name", d.name)} onChange={set("name")} /></Field>
      <Field label="Alamat manajemen" required error={tried ? errors.host || undefined : undefined}><input className={`${input} font-mono-num`} value={val("host", d.host)} onChange={set("host")} /></Field>
      <div className="grid gap-x-4 sm:grid-cols-2">
        <Field label="Port CLI" required error={tried ? errors.cli_port || undefined : undefined}><input className={`${input} font-mono-num`} type="number" value={val("cli_port", String(d.cli_port))} onChange={set("cli_port")} /></Field>
        <Field label="Port SNMP" required error={tried ? errors.snmp_port || undefined : undefined}><input className={`${input} font-mono-num`} type="number" value={val("snmp_port", String(d.snmp_port))} onChange={set("snmp_port")} /></Field>
      </div>
      <p className={groupHead}>Kredensial</p>
      {/* Satu catatan untuk lima isian kredensial, menggantikan frasa
          "(kosongkan bila tidak berubah)" yang berulang di tiap label. */}
      <p className="mb-3 text-sm text-muted">Kosongkan isian yang tidak berubah. Nilai tersimpan tidak ditampilkan.</p>
      <Field label="Nama pengguna CLI baru"><input className={input} autoComplete="off" value={val("cli_username", "")} onChange={set("cli_username")} placeholder="Tersimpan, tidak ditampilkan" /></Field>
      <Field label="Kata sandi CLI baru"><PasswordInput label="Kata sandi CLI baru" value={val("cli_password", "")} onChange={setVal("cli_password")} placeholder="Tersimpan terenkripsi" /></Field>
      <Field label="Community SNMP baru"><PasswordInput label="Community SNMP baru" value={val("snmp_community", "")} onChange={setVal("snmp_community")} placeholder="Tersimpan terenkripsi" /></Field>
      <Field label="Kata sandi enable CLI baru"><PasswordInput label="Kata sandi enable CLI baru" value={val("cli_enable_password", "")} onChange={setVal("cli_enable_password")} placeholder={d.has_cli_enable_password ? "Tersimpan terenkripsi" : "Belum tersimpan"} /></Field>
      {d.has_cli_enable_password && (
        <CheckField label="Hapus kata sandi enable CLI tersimpan">
          <input type="checkbox" className="size-4 shrink-0 accent-brand" checked={val("clear_cli_enable_password", "0") === "1"}
                 onChange={(e) => setForm({ ...form, clear_cli_enable_password: e.target.checked ? "1" : "0" })} />
        </CheckField>
      )}
      <Field label="Community SNMP tulis baru"><PasswordInput label="Community SNMP tulis baru" value={val("snmp_community_rw", "")} onChange={setVal("snmp_community_rw")} placeholder={d.has_snmp_community_rw ? "Tersimpan terenkripsi" : "Belum tersimpan"} /></Field>
      {d.has_snmp_community_rw && (
        <CheckField label="Hapus community SNMP tulis tersimpan">
          <input type="checkbox" className="size-4 shrink-0 accent-brand" checked={val("clear_snmp_community_rw", "0") === "1"}
                 onChange={(e) => setForm({ ...form, clear_snmp_community_rw: e.target.checked ? "1" : "0" })} />
        </CheckField>
      )}
      <Field label="Catatan koneksi"><input className={input} value={val("connection_note", d.connection_note ?? "")} onChange={set("connection_note")} placeholder="VPN tunnel, route, dan sebagainya" /></Field>
      <p className={groupHead}>Ambang dan batas</p>
      <div className="grid gap-x-4 sm:grid-cols-2">
        <Field label="Ambang sinyal peringatan (dBm)" required error={tried ? errors.signal_warn_dbm || undefined : undefined}><input className={`${input} font-mono-num`} type="number" step="0.1" value={val("signal_warn_dbm", String(d.signal_warn_dbm))} onChange={set("signal_warn_dbm")} /></Field>
        <Field label="Ambang sinyal kritis (dBm)" required error={tried ? errors.signal_critical_dbm || undefined : undefined}><input className={`${input} font-mono-num`} type="number" step="0.1" value={val("signal_critical_dbm", String(d.signal_critical_dbm))} onChange={set("signal_critical_dbm")} /></Field>
        <Field label="Peringatan bila Rx di bawah (dBm)" error={tried ? errors.reject_below_dbm || undefined : undefined}>
          <input className={`${input} font-mono-num`} type="number" step="0.1" placeholder="Kosong = tanpa peringatan" value={val("reject_below_dbm", d.reject_below_dbm === null ? "" : String(d.reject_below_dbm))} onChange={set("reject_below_dbm")} />
          <p className="mt-1 text-xs text-muted">Otorisasi tidak ditolak otomatis. Peringatan tercatat sesudah bacaan optik pertama.</p>
        </Field>
        <Field label="Maks ONU per port" required error={tried ? errors.max_onu_per_port || undefined : undefined}><input className={`${input} font-mono-num`} type="number" min={1} max={256} value={val("max_onu_per_port", String(d.max_onu_per_port))} onChange={set("max_onu_per_port")} /></Field>
      </div>
      <Field label="Server NTP (pisah koma)" error={tried ? errors.ntp_servers || undefined : undefined}><input className={`${input} font-mono-num`} placeholder="Contoh: 192.168.1.1, 192.168.1.2" value={val("ntp_servers", d.ntp_servers.join(", "))} onChange={set("ntp_servers")} /></Field>
      <Field label="Maks kanal IGMP" error={tried ? errors.max_igmp_channels || undefined : undefined}>
        <input className={`${input} font-mono-num`} type="number" min={1} max={1024} placeholder="Kosong = tanpa batas" value={val("max_igmp_channels", d.max_igmp_channels === null ? "" : String(d.max_igmp_channels))} onChange={set("max_igmp_channels")} />
      </Field>
      <p className={groupHead}>Modul</p>
      <CheckField label="Modul IPTV aktif">
        <input type="checkbox" className="size-4 shrink-0 accent-brand" checked={val("iptv_enabled", d.iptv_enabled ? "1" : "0") === "1"}
               onChange={(e) => setForm({ ...form, iptv_enabled: e.target.checked ? "1" : "0" })} />
      </CheckField>
      <CheckField label="Trap SNMP aktif">
        <input type="checkbox" className="size-4 shrink-0 accent-brand" checked={val("snmp_traps_enabled", d.snmp_traps_enabled ? "1" : "0") === "1"}
               onChange={(e) => setForm({ ...form, snmp_traps_enabled: e.target.checked ? "1" : "0" })} />
      </CheckField>
    </Drawer>
  );
}
