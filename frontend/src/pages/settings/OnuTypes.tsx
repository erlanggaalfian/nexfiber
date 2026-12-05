/** Settings -> ONU Types (PRD 3.4.10). Katalog global: Superadmin kelola, peran lain baca saja. */
import { Cpu, MagnifyingGlass, Plus } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { useForm } from "react-hook-form";
import { useSearchParams } from "react-router";
import * as z from "zod";
import { cliTokenName } from "../../lib/formSchemas";
import { CheckField, Confirm, Drawer, Field, MobileCard, TableCard, cardActions, filterInput, focusFirstVisible, input, rowActions } from "../../components/crud";
import { PageTitle, nf } from "../../components/data";
import { Button } from "../../components/ui/button";
import { PageFooter, Pagination } from "../../components/ui/Pagination";
import { TonePill } from "../../components/ui/StatusBadge";
import { api, qs, type OnuType } from "../../lib/api";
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
  z.string().min(1, "Wajib diisi")
    .refine((v) => /^\d+$/.test(v.trim()), "Harus bilangan bulat")
    .refine((v) => Number(v) >= min, `Minimal ${min}`)
    .refine((v) => Number(v) <= max, `Maksimal ${max}`);
const schema = z.object({
  pon_type: z.enum(["gpon", "epon", "xgpon", "xgspon"]),
  name: cliTokenName(50),
  eth_ports: intIn(0, 32),
  wifi_ssids: intIn(0, 32),
  voip_ports: intIn(0, 32),
  catv: z.boolean(),
  capability: z.enum(["bridging", "bridging_routing"]),
  allow_custom_profiles: z.boolean(),
  is_active: z.boolean(),
});
type Form = z.input<typeof schema>;

function OnuTypeDrawer({ edit, onClose }: { edit: OnuType | null; onClose: () => void }) {
  const qc = useQueryClient();
  const { register, handleSubmit, formState } = useForm<Form>({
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
      const json = { ...v, eth_ports: Number(v.eth_ports), wifi_ssids: Number(v.wifi_ssids), voip_ports: Number(v.voip_ports) };
      return edit
        ? api<OnuType>(`/api/onu-types/${edit.id}`, { method: "PATCH", json })
        : api<OnuType>("/api/onu-types", { method: "POST", json });
    },
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["onu-types"] }); onClose(); },
  });

  return (
    <Drawer
      title={edit ? `Ubah ${edit.name}` : "Tambah tipe ONU"}
      onClose={onClose}
      dirty={formState.isDirty}
      disabled={edit ? !formState.isDirty : false}
      onSubmit={handleSubmit((f) => save.mutate(f))}
      busy={save.isPending}
      error={save.error?.message}
    >
      <Field label="Tipe PON">
        <select className={input} {...register("pon_type")}>
          {PON_TYPES.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
        </select>
      </Field>
      <Field label="Nama tipe ONU (sama dengan nama di OLT)" required error={formState.errors.name?.message}>
        <input className={input} autoFocus={shouldAutoFocus()} autoComplete="off" placeholder="Contoh: F609" {...register("name")} />
      </Field>
      <div className="grid grid-cols-3 gap-3 max-md:grid-cols-1">
        <Field label="Port Ethernet" required error={formState.errors.eth_ports?.message}><input className={`${input} font-mono-num`} type="number" min={0} max={32} {...register("eth_ports")} /></Field>
        <Field label="SSID WiFi" required error={formState.errors.wifi_ssids?.message}><input className={`${input} font-mono-num`} type="number" min={0} max={32} {...register("wifi_ssids")} /></Field>
        <Field label="Port VoIP" required error={formState.errors.voip_ports?.message}><input className={`${input} font-mono-num`} type="number" min={0} max={32} {...register("voip_ports")} /></Field>
      </div>
      <Field label="Kemampuan">
        <select className={input} {...register("capability")}>
          {CAPABILITIES.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
        </select>
      </Field>
      <CheckField label="CATV">
        <input type="checkbox" className="size-4 shrink-0 accent-brand" {...register("catv")} />
      </CheckField>
      <CheckField label="Izinkan profil kustom">
        <input type="checkbox" className="size-4 shrink-0 accent-brand" {...register("allow_custom_profiles")} />
      </CheckField>
      <CheckField label="Aktif">
        <input type="checkbox" className="size-4 shrink-0 accent-brand" {...register("is_active")} />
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
  const pon = params.get("pon") ?? "";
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
  const remove = useMutation({
    mutationFn: (t: OnuType) => api<void>(`/api/onu-types/${t.id}`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["onu-types"] }); setDel(null);
      requestAnimationFrame(() => focusFirstVisible("[data-add-onu-type]"));
    },
  });

  const rows = (types.data ?? []).filter((t) => !pon || t.pon_type === pon);

  // Katalog tipe tumbuh otomatis dari perangkat dan bisa puluhan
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
    <Button variant="fiber" data-add-onu-type onClick={() => setDrawer({ edit: null })}><Plus size={14} aria-hidden /> Tambah tipe</Button>
  ) : null;
  /* Satu tombol tambah saja (pola Unconfigured Tahap 4): tombol judul
   * disembunyikan saat empty state tampil supaya tombol yang sama tidak
   * muncul dua kali; tombol di emptyAction tetap. Pencarian/filter aktif
   * bukan keadaan kosong sungguhan: teks kosong menyatakan tidak ada
   * yang cocok dan tombol judul tetap tampil. */
  const filtering = q.trim() !== "" || pon !== "";
  const isEmpty = types.isSuccess && rows.length === 0 && !filtering;

  return (
    <>
      <PageTitle title="ONU Types" icon={<Cpu size={16} aria-hidden />}>
        {!isEmpty && addButton}
      </PageTitle>
      <p className="mb-4 text-sm text-secondary">Katalog tipe ONU: port Ethernet, SSID WiFi, port VoIP, dan kemampuan.</p>

      <div className="mb-5 flex flex-wrap gap-3">
        <span className="relative w-full sm:w-72">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input type="search" value={searchText} onChange={(e) => setSearchText(e.target.value)}
                 placeholder="Cari tipe ONU…" aria-label="Cari tipe ONU" className={`${filterInput} w-full pl-9`} />
        </span>
        <select value={pon} onChange={(e) => setPon(e.target.value)} aria-label="Filter tipe PON"
                className={`${filterInput} w-full sm:w-auto`}>
          <option value="">Semua tipe PON</option>
          {PON_TYPES.map(([v, t]) => <option key={v} value={v}>{t}</option>)}
        </select>
      </div>

      <TableCard
        caption="Daftar tipe ONU"
        query={{ ...types, data: pageRows }}
        loadingText="Memuat tipe ONU…"
        empty={filtering ? "Tidak ada tipe ONU yang cocok dengan pencarian." : "Belum ada tipe ONU."}
        emptyIcon={filtering ? <MagnifyingGlass size={22} aria-hidden /> : <Cpu size={22} aria-hidden />}
        emptyAction={filtering
          ? <Button size="sm" onClick={() => { setQ(""); setPon(""); requestAnimationFrame(() => focusFirstVisible('main input[type="search"]')); }}>Hapus filter</Button>
          : addButton ?? undefined}
        columns={[
          { label: "Tipe PON", className: "w-[9%]" }, { label: "Tipe ONU", className: "w-[14%] xl:w-[13%]" },
          { label: "ONU", className: "w-[7%] text-right" }, { label: "Ethernet", className: "w-[9%] text-right" },
          { label: "WiFi", className: "w-[7%] text-right" }, { label: "VoIP", className: "w-[7%] text-right" },
          /* Kemampuan: "Bridging + Routing" satu baris mulai xl
             (14%, ruangnya dari Tipe ONU yang namanya membungkus);
             di bawah xl kolomnya tidak cukup lebar untuk nowrap
             pada layout tetap sehingga teks meluber ke sel Status,
             jadi di sana ia membungkus dua baris seperti nama. */
          { label: "CATV", className: "hidden w-[8%] text-center xl:table-cell" }, { label: "Kemampuan", className: "w-[13%] xl:w-[14%]" },
          { label: "Status", className: "w-[10%] text-center" },
          /* Aksi 16%: Ubah + Hapus sebaris seperti tabel settings lain. */
          { label: "Aksi", className: "w-[16%] text-right" },
        ]}
        card={(t: OnuType) => (
          <MobileCard key={t.id}>
            <div className="flex items-center justify-between gap-2">
              {/* Nama tipe panjang membungkus penuh, tidak dipotong
                  elipsis: nama utuh adalah identitas katalognya. */}
              <span className="min-w-0 break-words font-medium" title={t.name}>{t.name}</span>
              <span className="shrink-0"><TonePill tone={t.is_active ? "up" : "idle"}>{t.is_active ? "Aktif" : "Nonaktif"}</TonePill></span>
            </div>
            {/* VoIP 0 dan tanpa CATV dinyatakan seperti kolom desktop
                (0 dan Tidak): segmen yang hilang terbaca belum
                diketahui, bukan memang nol/tidak ada. */}
            <p className="mt-2 font-mono-num text-xs leading-relaxed text-muted">
              {label(PON_TYPES, t.pon_type)} · ONU {nf.format(t.onu_count)} · Eth {t.eth_ports} · WiFi {t.wifi_ssids}
              {` · VoIP ${t.voip_ports}`}{t.catv ? " · CATV" : " · tanpa CATV"}
            </p>
            <p className="mt-1 text-xs leading-relaxed text-muted">{label(CAPABILITIES, t.capability)}</p>
            {canWrite && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah ${t.name}`} onClick={() => setDrawer({ edit: t })}>Ubah</Button>
                {/* Hapus yang terhalang tetap bisa diklik: dialognya menjelaskan
                    sebabnya (tooltip pada tombol disabled tidak pernah tampil,
                    apalagi di sentuh). Redup = isyarat visual saja. */}
                <Button size="sm" variant="danger" className="w-full" blocked={t.onu_count > 0}
                        title={t.onu_count > 0 ? `Dipakai ${nf.format(t.onu_count)} ONU, tidak bisa dihapus` : undefined}
                        aria-label={t.onu_count > 0 ? `Hapus ${t.name} (dipakai ${nf.format(t.onu_count)} ONU, tidak bisa dihapus)` : `Hapus ${t.name}`}
                        onClick={() => setDel(t)}>Hapus</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(t: OnuType) => (
          <tr key={t.id}>
            <td>{label(PON_TYPES, t.pon_type)}</td>
            <td className="font-mono-num font-medium"><span className="block break-words" title={t.name}>{t.name}</span></td>
            <td className="font-mono-num text-right">{nf.format(t.onu_count)}</td>
            <td className="font-mono-num text-right">{t.eth_ports}</td>
            <td className="font-mono-num text-right">{t.wifi_ssids}</td>
            <td className="font-mono-num text-right">{t.voip_ports}</td>
            {/* CATV adalah kemampuan, bukan status: teks polos tanpa
                titik status supaya tidak terbaca seperti kolom Status. */}
            <td className="hidden text-center xl:table-cell">
              {t.catv ? <span className="font-medium text-ink">Ya</span> : <span className="text-muted">Tidak</span>}
            </td>
            <td className="xl:whitespace-nowrap">{label(CAPABILITIES, t.capability)}</td>
            <td className="text-center">
              <TonePill tone={t.is_active ? "up" : "idle"}>{t.is_active ? "Aktif" : "Nonaktif"}</TonePill>
            </td>
            <td className="text-right">
              {canWrite ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Ubah ${t.name}`} onClick={() => setDrawer({ edit: t })}>Ubah</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={t.onu_count > 0}
                          title={t.onu_count > 0 ? `Dipakai ${nf.format(t.onu_count)} ONU, tidak bisa dihapus` : undefined}
                          aria-label={t.onu_count > 0 ? `Hapus ${t.name} (dipakai ${nf.format(t.onu_count)} ONU, tidak bisa dihapus)` : `Hapus ${t.name}`}
                          onClick={() => setDel(t)}>Hapus</Button>
                </div>
              ) : "—"}
            </td>
          </tr>
        )}
      />

      {pages > 1 && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={rows.length} unit="tipe ONU">
          <Pagination page={safePage} pages={pages} onPage={setPage} label="Paginasi daftar tipe ONU" />
        </PageFooter>
      )}

      {drawer && <OnuTypeDrawer edit={drawer.edit} onClose={() => setDrawer(null)} />}
      {del && (
        <Confirm
          title={`Hapus ${del.name}?`}
          body={del.onu_count > 0
            ? `Tipe ini dipakai ${nf.format(del.onu_count)} ONU. Pindahkan atau hapus ONU itu dulu, baru tipe ini bisa dihapus.`
            : "Tipe ONU dihapus permanen. Penghapusan juga ditolak bila tipe masih dipakai preset."}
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
