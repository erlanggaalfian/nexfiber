/** Form Otorisasi — PRD 3.4.4, wireframe DESIGN 12.4 (audit §5 Tahap 3
 *  butir 2 / UX-02: dua section — 1. Konfigurasi Jaringan & Layanan,
 *  2. Lokasi & Identitas Pelanggan — plus ringkasan sebelum tombol
 *  Authorize dan penanda "dari preset" pada field yang terisi preset).
 *  Mengirim POST /api/onus/authorize lalu memantau job sampai selesai.
 *
 *  Speed profile dipisah jadi 2 dropdown (download/upload, Opsi A) — tiap arah pilih
 *  baris speed_profiles sendiri, bebas dikombinasikan.
 */
import { Warning } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useForm } from "react-hook-form";
import { Link, useNavigate, useParams } from "react-router";
import * as z from "zod";
import { decimalInRange, parseDecimal } from "../lib/decimal";
import { masterName } from "../lib/formSchemas";
import { Field, FieldGroup, input } from "../components/crud";
import { BackLink, EmptyPageCard, ErrorPage, NotFoundPage, PageTitle, Skeleton, detectedTypeLabel, ponLabel, profileLabel } from "../components/data";
import { Card } from "../components/ui/Card";
import { SectionHeader } from "../components/ui/SectionHeader";
import { shouldAutoFocus } from "../lib/desktopFocus";
import { Button, buttonClass } from "../components/ui/button";
import {
  api, qs, type OnuPreset, type OnuType, type PendingOnu, type SpeedProfile, type Splitter,
  type SplitterDetail, type Vlan, type Zone,
} from "../lib/api";
import { DONE, useJob } from "../lib/jobs";
import { onuLabel, wanLabel } from "../components/onu/detail/shared";
import { PasswordInput } from "../components/onu/modals/ModalShell";

const ALL = "";
const nullable = (v: string) => (v === "" ? null : v);
// numOrNull lama: input non-numerik ("abc") jadi NaN lalu JSON null diam-diam —
// koordinat/port splitter yang salah ketik hilang tanpa pesan. Sekarang NaN tetap
// null di sini sebagai jaring pengaman, tapi schema di bawah MENOLAK input
// non-numerik sebelum submit, jadi pengguna melihat pesannya.
const numOrNull = (v: string) => {
  if (v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};
// Koordinat menerima desimal koma ("-7,123456") lewat pengurai
// bersama; id dan port tetap bilangan bulat lewat numOrNull.
const isNumIn = decimalInRange;
const coordOrNull = (v: string) => {
  const n = parseDecimal(v);
  return n !== null && Number.isFinite(n) ? n : null;
};

const schema = z.object({
  onu_type_id: z.string().min(1, "Pilih tipe ONU"),
  download_speed_profile_id: z.string().min(1, "Pilih profil unduh"),
  upload_speed_profile_id: z.string().min(1, "Pilih profil unggah"),
  vlan_id: z.string().min(1, "Pilih VLAN"),
  onu_mode: z.enum(["routing", "bridging"]),
  wan_mode: z.enum(["webpage", "dhcp", "static", "pppoe"]),
  pppoe_username: z.string().max(100, "Maksimal 100 karakter"),
  pppoe_password: z.string().max(100, "Maksimal 100 karakter"),
  customer_name: masterName(255),
  customer_id: z.string().min(1, "Wajib diisi").max(50, "Maksimal 50 karakter"),
  contact: z.string().max(100, "Maksimal 100 karakter"),
  address: z.string().max(500, "Maksimal 500 karakter"),
  external_id: z.string().max(50, "Maksimal 50 karakter"),
  zone_id: z.string(),
  splitter_id: z.string(),
  splitter_port: z.string().refine((v) => v === "" || (/^\d+$/.test(v) && Number(v) >= 1), {
    message: "Port splitter harus angka 1 atau lebih",
  }),
  latitude: z.string().refine((v) => isNumIn(v, -90, 90), {
    message: "Lintang harus angka -90 sampai 90",
  }),
  longitude: z.string().refine((v) => isNumIn(v, -180, 180), {
    message: "Bujur harus angka -180 sampai 180",
  }),
}).refine((f) => f.onu_mode !== "routing" || f.wan_mode !== "pppoe" || f.pppoe_username.length > 0, {
  // Mode WAN hanya dirender saat Routing; tanpa cek onu_mode, Bridging gagal validasi di
  // field yang tidak tampak dan tombol Otorisasi diam saja.
  path: ["pppoe_username"], message: "Wajib diisi untuk PPPoE",
}).superRefine((f, ctx) => {
  // Pasangan koordinat wajib lengkap, sama seperti popup lokasi
  // Detail ONU: satu koordinat saja tersimpan sebagai titik setengah
  // yang tautan petanya tidak bisa dipakai.
  const latEmpty = f.latitude.trim() === "";
  const lonEmpty = f.longitude.trim() === "";
  if (latEmpty === lonEmpty) return;
  ctx.addIssue({
    code: "custom",
    path: [latEmpty ? "latitude" : "longitude"],
    message: "Isi Lintang dan Bujur sekaligus, atau kosongkan keduanya.",
  });
});
type Form = z.infer<typeof schema>;

const DEFAULTS: Form = {
  onu_type_id: "", download_speed_profile_id: "", upload_speed_profile_id: "", vlan_id: "",
  onu_mode: "routing", wan_mode: "pppoe",
  pppoe_username: "", pppoe_password: "", customer_name: "", customer_id: "", contact: "",
  address: "", external_id: "", zone_id: "", splitter_id: "", splitter_port: "",
  latitude: "", longitude: "",
};

/** Nilai form yang diisi satu preset ("Gunakan preset", PRD 3.4.4). Profile
 *  disimpan per nama, jadi dicocokkan ke baris speed_profiles / vlans OLT
 *  ini saat dipakai; yang tidak ketemu dibiarkan kosong. Satu fungsi dipakai
 *  efek isi-otomatis di bawah DAN penanda "dari preset" (DRY): penanda
 *  tampil hanya bila nilai form saat ini masih sama dengan nilai preset —
 *  field yang sudah diubah manual kehilangan penandanya. */
type PresetValues = {
  onu_type_id: string; download_speed_profile_id: string; upload_speed_profile_id: string;
  vlan_id: string; onu_mode: Form["onu_mode"]; wan_mode: Form["wan_mode"];
  zone_id: string; splitter_id: string;
};
function matchPreset(p: OnuPreset, profiles: SpeedProfile[] | undefined, vlans: Vlan[] | undefined): PresetValues {
  const dn = (profiles ?? []).find((s) => s.direction === "download" && s.name === p.download_profile);
  const up = (profiles ?? []).find((s) => s.direction === "upload" && s.name === p.upload_profile);
  // Preset hanya boleh menunjuk VLAN aktif: VLAN nonaktif adalah VLAN
  // yang gagal ter-push ke OLT dan belum bisa dipakai ONU.
  const vlan = (vlans ?? []).find((v) => v.is_active && v.vlan_id === p.vlan);
  return {
    onu_type_id: String(p.onu_type_id),
    download_speed_profile_id: dn ? String(dn.id) : "",
    upload_speed_profile_id: up ? String(up.id) : "",
    vlan_id: vlan ? String(vlan.id) : "",
    onu_mode: p.onu_mode,
    wan_mode: p.wan_mode,
    zone_id: p.zone_id ? String(p.zone_id) : "",
    splitter_id: p.splitter_id ? String(p.splitter_id) : "",
  };
}

/** Nilai perangkat yang tidak bisa diubah (OLT, slot, port, nomor
 *  seri): label sama dengan Field, nilai teks statis di latar sunken
 *  setinggi isian supaya baris grid tetap sejajar, tanpa tab stop. */
function StaticValue({ label, value, mono, strong }: { label: string; value: string; mono?: boolean; strong?: boolean }) {
  return (
    <div className="mb-3.5">
      <span className="mb-1.5 block text-sm font-semibold text-ink">{label}</span>
      <p className={`flex h-[42px] items-center rounded-md bg-sunken px-3.5 text-sm text-muted max-lg:h-11 ${mono ? "font-mono-num" : ""} ${strong ? "font-semibold text-ink" : ""}`}>{value}</p>
    </div>
  );
}

/** Penanda visual field yang nilainya masih berasal dari preset (bukan
 *  isian manual). Teks pendek warna fiber di bawah kontrol, tanpa ikon. */
function PresetTag({ show }: { show: boolean }) {
  if (!show) return null;
  return <span className="mt-1 block text-xs font-medium text-brand-text">Diisi dari preset</span>;
}

export function AuthorizeOnu() {
  const { oltId = "", serial = "" } = useParams();
  const oltIdNum = Number(oltId);
  const validOltId = Number.isInteger(oltIdNum) && oltIdNum > 0;
  const navigate = useNavigate();
  const qc = useQueryClient();
  const [jobId, setJobId] = useState<number | null>(null);
  const [presetId, setPresetId] = useState(ALL);
  const [presetName, setPresetName] = useState("");
  const [note, setNote] = useState<{ text: string; warn: boolean } | null>(null);
  // Catatan GPS terpisah dari catatan preset di atas formulir: pesan GPS
  // tampil di bawah tombol GPS, bukan di atas halaman yang sudah tergulir.
  // warn membedakan galat (alert) dari keberhasilan (status): koordinat
  // yang terisi dari GPS harus terumumkan, bukan diam.
  const [gpsNote, setGpsNote] = useState<{ text: string; warn: boolean } | null>(null);
  // Catatan preset juga lokal di bawah tombolnya (alasan yang sama
  // dengan GPS): sebab tombol terhalang harus terbaca di tempat klik,
  // bukan di catatan atas formulir yang mungkin sudah tergulir lewat.
  const [presetNote, setPresetNote] = useState<{ text: string; warn: boolean } | null>(null);
  const presetNameRef = useRef<HTMLInputElement>(null);
  const [gpsBusy, setGpsBusy] = useState(false);

  const pending = useQuery({
    queryKey: ["pending", oltId],
    queryFn: () => api<PendingOnu[]>(`/api/onus/pending${qs({ olt_id: oltId })}`),
    enabled: validOltId,
  });
  const onu = (pending.data ?? []).find((p) => p.serial_number === serial);

  const onuTypes = useQuery({ queryKey: ["onu-types"], queryFn: () => api<OnuType[]>("/api/onu-types?active_only=true"), staleTime: 300_000 });
  const profiles = useQuery({
    queryKey: ["speed-profiles", oltId],
    queryFn: () => api<SpeedProfile[]>(`/api/speed-profiles${qs({ olt_id: oltId })}`),
    enabled: validOltId,
  });
  const vlans = useQuery({
    queryKey: ["vlans", oltId],
    queryFn: () => api<Vlan[]>(`/api/vlans${qs({ olt_id: oltId })}`),
    enabled: validOltId,
  });
  // Dropdown dan ringkasan VLAN hanya menawarkan VLAN aktif.
  const activeVlans = (vlans.data ?? []).filter((v) => v.is_active);
  /* Daftar pilihan wajib yang kosong (OLT baru belum punya VLAN,
     profil, atau tipe aktif) harus dinyatakan sebabnya di isian itu
     sendiri: dropdown kosong yang hanya menjawab "Pilih VLAN" saat
     submit menyalahkan operator atas pilihan yang tidak ada. */
  const downProfiles = (profiles.data ?? []).filter((sp) => sp.direction === "download");
  const upProfiles = (profiles.data ?? []).filter((sp) => sp.direction === "upload");
  const noTypes = onuTypes.isSuccess && (onuTypes.data ?? []).length === 0;
  const noVlans = vlans.isSuccess && activeVlans.length === 0;
  const noDown = profiles.isSuccess && downProfiles.length === 0;
  const noUp = profiles.isSuccess && upProfiles.length === 0;
  const zones = useQuery({ queryKey: ["zones"], queryFn: () => api<Zone[]>("/api/zones"), staleTime: 300_000 });
  const splitters = useQuery({ queryKey: ["splitters", "all"], queryFn: () => api<Splitter[]>("/api/splitters") });
  const presets = useQuery({ queryKey: ["onu-presets"], queryFn: () => api<OnuPreset[]>("/api/onu-presets") });

  const { register, handleSubmit, watch, reset, getValues, setValue, formState } = useForm<Form>({
    resolver: zodResolver(schema), mode: "onTouched", defaultValues: DEFAULTS,
  });
  const wanMode = watch("wan_mode");
  const onuMode = watch("onu_mode");
  const splitterId = watch("splitter_id");
  const zoneId = watch("zone_id");
  // Seluruh nilai form (untuk ringkasan + penanda preset di bawah).
  const values = watch();
  // Port splitter yang sudah terpakai tidak boleh dipilih (PRD 3.4.4) — ambil dari detail splitter.
  const splitterDetail = useQuery({
    queryKey: ["splitter", splitterId],
    queryFn: () => api<SplitterDetail>(`/api/splitters/${splitterId}`),
    enabled: !!splitterId,
  });

  // Port splitter milik splitter yang dipilih: mengganti splitter
  // mengosongkan port supaya nomor port splitter lama tidak ikut terkirim.
  useEffect(() => { setValue("splitter_port", ""); }, [splitterId, setValue]);

  // "Gunakan preset": isi otomatis field di bawah (PRD 3.4.4).
  useEffect(() => {
    const p = (presets.data ?? []).find((x) => String(x.id) === presetId);
    if (!p) return;
    reset({ ...getValues(), ...matchPreset(p, profiles.data, vlans.data) });
    /* Isian terisi preset tanpa pengumuman hanya terbaca dari
       penanda kecil per isian: nyatakan penerapannya di catatan
       lokal preset supaya pembaca layar tahu formulir berubah. */
    setPresetNote({ text: `Preset "${p.name}" diterapkan ke formulir.`, warn: false });
  }, [presetId, presets.data, profiles.data, vlans.data, reset, getValues]);

  const authorize = useMutation({
    mutationFn: (f: Form) => {
      const dn = (profiles.data ?? []).find((s) => String(s.id) === f.download_speed_profile_id);
      const up = (profiles.data ?? []).find((s) => String(s.id) === f.upload_speed_profile_id);
      const pppoe = f.onu_mode === "routing" && f.wan_mode === "pppoe";
      return api<{ job_id: number }>("/api/onus/authorize", {
        method: "POST",
        json: {
          olt_id: Number(oltId), serial_number: serial,
          customer_name: f.customer_name, customer_id: f.customer_id,
          name: f.customer_name.slice(0, 100),
          contact: nullable(f.contact), address: nullable(f.address),
          external_id: nullable(f.external_id),
          onu_type: onu?.onu_type ?? null, onu_type_id: Number(f.onu_type_id),
          vlan_id: Number(f.vlan_id),
          download_speed_profile_id: Number(f.download_speed_profile_id),
          upload_speed_profile_id: Number(f.upload_speed_profile_id),
          line_profile_id: dn?.device_profile_id ?? null,
          srv_profile_id: up?.device_profile_id ?? null,
          zone_id: numOrNull(f.zone_id), splitter_id: numOrNull(f.splitter_id),
          splitter_port: numOrNull(f.splitter_port),
          preset_id: numOrNull(presetId),
          onu_mode: f.onu_mode,
          wan_mode: f.onu_mode === "routing" ? f.wan_mode : null,
          pppoe_username: pppoe ? nullable(f.pppoe_username) : null,
          pppoe_password: pppoe ? nullable(f.pppoe_password) : null,
          latitude: coordOrNull(f.latitude), longitude: coordOrNull(f.longitude),
        },
      });
    },
    onSuccess: (r) => setJobId(r.job_id),
  });

  const savePreset = useMutation({
    mutationFn: () => {
      const f = getValues();
      const dn = (profiles.data ?? []).find((s) => String(s.id) === f.download_speed_profile_id);
      const up = (profiles.data ?? []).find((s) => String(s.id) === f.upload_speed_profile_id);
      const vlan = activeVlans.find((v) => String(v.id) === f.vlan_id);
      return api<OnuPreset>("/api/onu-presets", {
        method: "POST",
        json: {
          name: presetName.trim(), onu_type_id: Number(f.onu_type_id), vlan: vlan?.vlan_id ?? null,
          download_profile: dn?.name ?? null, upload_profile: up?.name ?? null,
          onu_mode: f.onu_mode, wan_mode: f.wan_mode,
          zone_id: numOrNull(f.zone_id), splitter_id: numOrNull(f.splitter_id),
        },
      });
    },
    onSuccess: (p) => {
      qc.invalidateQueries({ queryKey: ["onu-presets"] });
      setPresetName("");
      /* Hasil simpan preset di catatan lokal tombolnya, bukan
         catatan atas formulir yang mungkin sudah tergulir lewat. */
      setPresetNote({ text: `Preset "${p.name}" disimpan.`, warn: false });
    },
    onError: (e: Error) => setPresetNote({ text: e.message, warn: true }),
  });

  // Resync untuk baris gagal: authorize ulang dari form yang sama PASTI ditolak
  // duplikat serial di backend (baris gagal dari percobaan pertama masih ada),
  // jadi tombol "Coba lagi" lama menyesatkan. Jalur pemulihan yang benar adalah
  // resync job atas baris gagal itu (diizinkan untuk config_state=failed).
  const resync = useMutation({
    mutationFn: () => api<{ job_id: number }>(`/api/onus/${serial}/resync`, { method: "POST" }),
    onSuccess: (r) => setJobId(r.job_id),
    onError: (e: Error) => setNote({ text: e.message, warn: true }),
  });

  const job = useJob(jobId);
  useEffect(() => {
    // URL Detail ONU memakai id internal (bukan serial): id-nya sudah ada di job hasil
    // authorize (`job.onu_id`), jadi tidak perlu request tambahan untuk menukar serial->id.
    const onuId = job.data?.onu_id;
    if (job.data?.status === "success" && onuId != null) navigate(`/onu/${onuId}`);
  }, [job.data?.status, job.data?.onu_id, navigate]);

  // Penanda "dari preset": nilai preset yang masih sama dengan nilai form.
  const activePreset = (presets.data ?? []).find((x) => String(x.id) === presetId);
  const presetValues = useMemo(
    () => (activePreset ? matchPreset(activePreset, profiles.data, vlans.data) : null),
    [activePreset, profiles.data, vlans.data],
  );
  const isFromPreset = (field: keyof PresetValues) =>
    presetValues != null && presetValues[field] !== "" && values[field] === presetValues[field];

  if (!validOltId) {
    return <NotFoundPage title="OLT tidak ditemukan" detail="Nomor OLT pada alamat otorisasi ini tidak sah." />;
  }
  if (pending.isPending) return <Skeleton text="Memuat ONU…" rows={4} />;
  if (pending.isError) {
    return <ErrorPage title="Otorisasi ONU" message={pending.error.message} onRetry={() => pending.refetch()} retryBusy={pending.isFetching} />;
  }
  if (!onu) {
    return (
      <>
        <PageTitle title="Otorisasi ONU" />
        <EmptyPageCard icon={<Warning size={24} />} title="ONU tidak ada di daftar unconfigured"
          detail={`${serial} tidak ada di daftar unconfigured OLT ini (mungkin sudah diotorisasi).`}
          action={<Link to="/unconfigured" className={`${buttonClass("primary", "md")} mt-6`}>Kembali ke Unconfigured</Link>} />
      </>
    );
  }

  /* busy pada tombol kirim (spinner + aria-busy), bukan disabled diam:
     job otorisasi bisa berjalan semenit lebih, dan teks "Mengirim ke
     OLT…" saja tidak menyatakan tombolnya sedang bekerja. */
  const jobBusy = authorize.isPending || (job.data != null && !DONE.has(job.data.status));
  const jobFailed = job.data?.status === "failed";
  // Dropdown splitter difilter menurut OLT + PON ONU ini + zone yang dipilih
  // (backend juga menolak splitter OLT/PON/zone lain, jadi dropdown yang
  // menampilkan semuanya hanya menghasilkan submit yang pasti ditolak).
  // Splitter yang sedang terpilih dipertahankan sebagai opsi fallback supaya
  // nilai dari preset tidak hilang diam-diam saat filter berubah.
  const filteredSplitters = (splitters.data ?? []).filter((s) =>
    (s.olt_id == null || s.olt_id === Number(oltId)) &&
    (s.pon_port_id == null || onu == null || s.pon_port_id === onu.pon_port_id) &&
    (zoneId === "" || s.zone_id == null || s.zone_id === Number(zoneId)));
  const selectedSplitter = (splitters.data ?? []).find((s) => String(s.id) === splitterId);
  const splitterOptions = selectedSplitter &&
    !filteredSplitters.some((s) => s.id === selectedSplitter.id)
    ? [...filteredSplitters, selectedSplitter] : filteredSplitters;
  const splitter = (splitters.data ?? []).find((s) => String(s.id) === splitterId);
  // Port terpakai hanya dipercaya sesudah detail splitter termuat: selagi
  // memuat atau gagal, daftar port kosong akan terbaca sebagai semua port
  // bebas dan operator bisa memilih port yang sudah dipakai ONU lain.
  const detailPending = !!splitterId && splitterDetail.isPending;
  const detailFailed = !!splitterId && splitterDetail.isError;
  const usedPorts = new Set(
    (splitterDetail.data?.onus ?? []).map((o) => o.splitter_port).filter((p): p is number => p != null),
  );
  // Port bebas splitter berkapasitas: kosong berarti splitter penuh, keadaan
  // yang harus dinyatakan, bukan dropdown kosong tanpa penjelasan.
  const freePorts = splitter?.capacity
    ? Array.from({ length: splitter.capacity }, (_, i) => i + 1).filter((pt) => !usedPorts.has(pt))
    : [];

  // Ringkasan nilai yang akan dikirim (hanya baca-ulang data yang sudah ada).
  const EMPTY = "Belum diisi";
  const typeName = (onuTypes.data ?? []).find((t) => String(t.id) === values.onu_type_id)?.name ?? EMPTY;
  const vlan = activeVlans.find((v) => String(v.id) === values.vlan_id);
  const vlanText = vlan ? `${vlan.vlan_id} · ${vlan.name}` : EMPTY;
  const speedText = (direction: "download" | "upload") => {
    const s = (profiles.data ?? []).find((x) => x.direction === direction &&
      String(x.id) === values[direction === "download" ? "download_speed_profile_id" : "upload_speed_profile_id"]);
    return s ? profileLabel(s.name, s.speed_kbps) : EMPTY;
  };
  const zoneName = (zones.data ?? []).find((zn) => String(zn.id) === values.zone_id)?.name;
  const splitterName = (splitters.data ?? []).find((s) => String(s.id) === values.splitter_id)?.name;
  const locationText = [zoneName, splitterName ? `Splitter ${splitterName}` : null,
    values.splitter_port ? `Port ${values.splitter_port}` : null]
    .filter((x): x is string => Boolean(x)).join(" · ") || EMPTY;

  const downText = speedText("download");
  const upText = speedText("upload");
  const modeText = onuLabel(values.onu_mode) ?? EMPTY;
  const wanText = values.onu_mode === "routing" ? (wanLabel(values.wan_mode) ?? EMPTY) : null;
  const sumRow = (k: string, v: ReactNode) => (
    <div className="flex items-baseline justify-between gap-4 rounded-md bg-sunken px-3 py-2">
      <dt className="shrink-0 text-muted">{k}</dt>
      <dd className="min-w-0 text-right break-words">{v}</dd>
    </div>
  );

  return (
    <>
      <BackLink to="/unconfigured" label="Unconfigured" className="mb-1 hidden lg:inline-flex" />
      <PageTitle title="Otorisasi ONU"
                 meta={`ONU terdeteksi pada OLT ${onu.olt_name}, lengkapi data lalu simpan`} />
      {note && (
        <p className={`mb-3 text-sm ${note.warn ? "text-down" : "text-muted"}`} role={note.warn ? "alert" : "status"}>
          {note.text}
        </p>
      )}
      {/* Pilihan formulir (tipe, profil, VLAN, zona, splitter, preset)
          dimuat terpisah dari data ONU: kegagalannya tidak boleh terbaca
          sebagai daftar kosong yang membuat validasi menyalahkan isian. */}
      {(() => {
        const refs = [
          ["tipe ONU", onuTypes], ["profil kecepatan", profiles], ["VLAN", vlans],
          ["zona", zones], ["splitter", splitters], ["preset", presets],
        ] as const;
        const failed = refs.filter(([, q]) => q.isError);
        if (failed.length > 0) {
          return (
            <p className="mb-3 flex flex-wrap items-center gap-2 text-sm text-down" role="alert">
              Pilihan {failed.map(([n]) => n).join(", ")} gagal dimuat, daftarnya belum lengkap.
              <Button size="sm" variant="quiet" aria-label={`Coba lagi memuat pilihan ${failed.map(([n]) => n).join(", ")}`} onClick={() => failed.forEach(([, q]) => q.refetch())} busy={failed.some(([, q]) => q.isFetching)}>Coba lagi</Button>
            </p>
          );
        }
        if (refs.some(([, q]) => q.isPending)) {
          return <p className="mb-3 text-sm text-muted" role="status">Memuat pilihan formulir…</p>;
        }
        return null;
      })()}

      {/* noValidate: galat zod berbahasa Indonesia di bawah isian yang
          tampil, bukan tooltip validasi bawaan browser. */}
      <form noValidate onSubmit={handleSubmit((f) => authorize.mutate(f))}>
        {/* Dua kolom desktop: empat bagian form di kiri, kartu Ringkasan
            lengket di kanan berisi tombol Simpan dan authorize + Batal.
            Mobile satu kolom, Ringkasan menumpuk di bawah form. Semua field,
            preset, validasi, dan logika simpan dipertahankan. */}
        <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_340px]">
          <div className="grid gap-5">
            <Card>
              <SectionHeader title="Koneksi"
                             description="Preset dan jalur PON tempat ONU terhubung" />
              <div className="mt-4 grid gap-x-4 sm:grid-cols-2">
                <Field label="Gunakan preset">
                  {/* Fokus awal di kontrol pertama formulir: autoFocus lama
                      di Nama pelanggan (kartu terakhir) menggulir halaman
                      ke tengah saat dibuka dan memicu galat "Wajib diisi"
                      sebelum operator menyentuh apa pun. */}
                  <select value={presetId} onChange={(e) => setPresetId(e.target.value)} className={input} autoFocus={shouldAutoFocus()}>
                    <option value={ALL}>Tanpa preset</option>
                    {(presets.data ?? []).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                  </select>
                </Field>
                <Field label="Nama preset baru">
                  <input ref={presetNameRef} value={presetName}
                         onChange={(e) => { setPresetName(e.target.value); setPresetNote(null); }}
                         placeholder="Nama preset baru" className={input} />
                </Field>
              </div>
              <p className="-mt-1 mb-3 text-xs text-muted">
                Preset mengisi tipe, VLAN, kecepatan, dan mode secara otomatis.
              </p>
              {/* Terhalang, bukan mati diam: tombol disabled tidak pernah
                  memunculkan tooltip (apalagi di sentuh), jadi klik saat
                  nama kosong menjelaskan sebabnya di bawah tombol dan
                  memindahkan fokus ke isian nama preset. */}
              <Button blocked={presetName.trim() === ""} disabled={savePreset.isPending} busy={savePreset.isPending}
                      onClick={() => {
                        if (presetName.trim() === "") {
                          setPresetNote({ text: "Isi nama preset baru dulu, lalu simpan sebagai preset.", warn: true });
                          presetNameRef.current?.focus();
                          return;
                        }
                        savePreset.mutate();
                      }}
                      className="max-md:w-full">
                Simpan sebagai preset
              </Button>
              {presetNote && <p className={`mt-2 text-sm ${presetNote.warn ? "text-down" : "text-muted"}`} role={presetNote.warn ? "alert" : "status"}>{presetNote.text}</p>}
              {/* Slot dan Port dua angka pendek: sebaris dua kolom di
                  mobile, OLT penuh di atasnya; mulai sm tiga kolom. */}
              {/* Nilai dari perangkat yang tidak bisa diubah tampil
                  sebagai teks statis, bukan input readOnly: input
                  tampak bisa diedit dan memakan tab stop percuma
                  sebelum isian sungguhan. */}
              <div className="mt-5 grid grid-cols-2 gap-x-4 sm:grid-cols-3">
                <div className="col-span-2 sm:col-span-1">
                  <StaticValue label="OLT" value={onu.olt_name} />
                </div>
                <StaticValue label="Slot" value={String(onu.slot)} mono />
                <StaticValue label="Port" value={String(onu.port)} mono />
              </div>
            </Card>

            <Card>
              <SectionHeader title="Perangkat" description="Identitas dan profil ONU" />
              <div className="mt-4 grid gap-x-4 sm:grid-cols-2">
                <StaticValue label="Nomor seri" value={onu.serial_number} mono strong />
                <Field label="Tipe ONU" required
                       error={noTypes ? undefined : formState.errors.onu_type_id?.message}
                       hint={noTypes ? "Belum ada tipe ONU aktif. Buat tipe di Settings, ONU Types, lalu kembali ke sini." : undefined}>
                  <select className={input} disabled={noTypes} {...register("onu_type_id")}>
                    <option value="">{noTypes ? "Belum ada tipe ONU aktif" : "Pilih tipe ONU…"}</option>
                    {(onuTypes.data ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                  </select>
                  <PresetTag show={isFromPreset("onu_type_id")} />
                </Field>
              </div>
              {onu.onu_type && (
                <p className="-mt-1 text-xs text-muted">
                  {detectedTypeLabel(onu.onu_type) === "Tidak terdeteksi"
                    ? "Tipe perangkat belum terdeteksi, pilih tipe ONU yang sesuai."
                    : <>Tipe terdeteksi perangkat: <span className="font-mono-num">{onu.onu_type}</span></>}
                </p>
              )}
            </Card>

            <Card>
              <SectionHeader title="Layanan" description="Mode, VLAN, zona, dan kecepatan" />
              <div className="mt-4 grid gap-x-4 sm:grid-cols-2">
                {/* Bridging menyembunyikan Mode WAN: grup Mode ONU melebar
                    satu baris penuh supaya pasangan isian di bawahnya
                    (VLAN/Zona, Splitter/Port, Unduh/Unggah) tidak bergeser
                    berpasangan dengan isian yang salah. */}
                {/* FieldGroup bersama: fieldset + legend menamai grup
                    radio ini; radiogroup bersarang di dalamnya dulu
                    mengumumkan nama grup dua kali. */}
                <FieldGroup label="Mode ONU" required className={onuMode === "routing" ? "" : "sm:col-span-2"}>
                  <div className="flex flex-wrap gap-2">
                    {(["routing", "bridging"] as const).map((m) => (
                      <label key={m}
                             className={`flex min-h-11 cursor-pointer items-center gap-2 rounded-md border px-3.5 text-sm transition-colors duration-150 ease-out motion-reduce:transition-none lg:h-[42px] lg:min-h-0 has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-1 has-[:focus-visible]:outline-fiber ${
                               onuMode === m
                                 ? "border-brand bg-brand-soft font-semibold text-brand-text"
                                 : "border-strong bg-surface text-ink hover:bg-sunken"}`}>
                        <input type="radio" className="size-4 shrink-0 accent-brand" value={m} {...register("onu_mode")} />
                        {m === "routing" ? "Routing" : "Bridging"}
                      </label>
                    ))}
                  </div>
                  <PresetTag show={isFromPreset("onu_mode")} />
                </FieldGroup>
                {onuMode === "routing" && (
                  <Field label="Mode WAN" required>
                    <select className={input} {...register("wan_mode")}>
                      <option value="webpage">Melalui halaman web ONU</option>
                      <option value="dhcp">DHCP</option>
                      <option value="static">IP statis</option>
                      <option value="pppoe">PPPoE</option>
                    </select>
                    <PresetTag show={isFromPreset("wan_mode")} />
                  </Field>
                )}
                {onuMode === "routing" && wanMode === "pppoe" && (
                  <>
                    <Field label="Nama pengguna PPPoE" required error={formState.errors.pppoe_username?.message}>
                      <input className={input} autoComplete="off" {...register("pppoe_username")} />
                    </Field>
                    <Field label="Kata sandi PPPoE" error={formState.errors.pppoe_password?.message}>
                      <PasswordInput label="Kata sandi PPPoE" value={watch("pppoe_password") ?? ""}
                                     onChange={(v) => setValue("pppoe_password", v, { shouldValidate: true, shouldDirty: true })} />
                    </Field>
                  </>
                )}
                <Field label="VLAN" required
                       error={noVlans ? undefined : formState.errors.vlan_id?.message}
                       hint={noVlans ? "OLT ini belum punya VLAN aktif, jadi ONU belum bisa diotorisasi. Tambah VLAN atau sinkronkan dari perangkat dulu." : undefined}>
                  <select className={input} disabled={noVlans} {...register("vlan_id")}>
                    <option value="">{noVlans ? "Belum ada VLAN aktif di OLT ini" : "Pilih VLAN…"}</option>
                    {activeVlans.map((v) => <option key={v.id} value={v.id}>{v.vlan_id} · {v.name}</option>)}
                  </select>
                  {noVlans && (
                    /* Tautan jalan keluar setinggi target sentuh:
                       teks 12px polos hanya sekitar 16px, terlalu
                       kecil untuk satu-satunya jalan keluar keadaan
                       ini di mobile (probe putaran 68). */
                    <span className="mt-1 block text-xs">
                      <Link to={`/olt/${oltId}?tab=vlans`} className="inline-flex min-h-11 items-center font-medium text-brand-text hover:underline">
                        Buka tab VLAN Detail OLT
                      </Link>
                    </span>
                  )}
                  <PresetTag show={isFromPreset("vlan_id")} />
                </Field>
                <Field label="Zona">
                  <select className={input} {...register("zone_id")}>
                    <option value="">Tanpa zona</option>
                    {(zones.data ?? []).map((zn) => <option key={zn.id} value={zn.id}>{zn.name}</option>)}
                  </select>
                  <PresetTag show={isFromPreset("zone_id")} />
                </Field>
                <Field label="Splitter (ODB)">
                  <select className={input} {...register("splitter_id")}>
                    <option value="">Tanpa splitter</option>
                    {splitterOptions.map((sp) => <option key={sp.id} value={sp.id}>{sp.name}</option>)}
                  </select>
                  <PresetTag show={isFromPreset("splitter_id")} />
                </Field>
                <Field label="Port splitter"
                       error={formState.errors.splitter_port?.message
                         ?? (!detailPending && !detailFailed && values.splitter_port && usedPorts.has(Number(values.splitter_port))
                           ? "Port ini sudah dipakai ONU lain" : undefined)}>
                  {detailPending ? (
                    <>
                      <select className={input} disabled aria-label="Port splitter">
                        <option>Memuat port splitter…</option>
                      </select>
                      <span className="mt-1 block text-xs text-muted" role="status">
                        Memuat daftar port yang sudah dipakai…
                      </span>
                    </>
                  ) : detailFailed ? (
                    <>
                      <select className={input} disabled aria-label="Port splitter">
                        <option>Port belum bisa dipilih</option>
                      </select>
                      <span className="mt-1 flex flex-wrap items-center gap-2 text-xs text-down" role="alert">
                        Daftar port terpakai gagal dimuat, pilihan port belum bisa dipercaya.
                        <Button size="sm" variant="quiet" aria-label="Coba lagi memuat daftar port splitter" onClick={() => splitterDetail.refetch()} busy={splitterDetail.isFetching}>Coba lagi</Button>
                      </span>
                    </>
                  ) : splitter?.capacity ? (
                    freePorts.length === 0 ? (
                      <>
                        <select className={input} disabled aria-label="Port splitter">
                          <option>Semua port terpakai</option>
                        </select>
                        <span className="mt-1 block text-xs text-muted">
                          Semua {splitter.capacity} port splitter ini sudah dipakai ONU lain. Pilih splitter lain, atau kosongkan port dari Detail ONU.
                        </span>
                      </>
                    ) : (
                      <select className={input} {...register("splitter_port")}>
                        <option value="">Pilih port…</option>
                        {freePorts.map((pt) => <option key={pt} value={pt}>{pt}</option>)}
                      </select>
                    )
                  ) : (
                    <>
                      {/* Kapasitas splitter belum diisi (mayoritas splitter):
                          port tetap bisa diisi manual, bukan dropdown kosong
                          yang membuat port tidak pernah bisa dipilih. */}
                      <input className={`${input} font-mono-num`} type="number" min={1} inputMode="numeric"
                             placeholder={splitterId ? "Nomor port" : "Pilih splitter dulu…"}
                             disabled={!splitterId} {...register("splitter_port")} />
                      {splitterId && (
                        <span className="mt-1 block text-xs text-muted">
                          Kapasitas splitter ini belum diisi, isi nomor port manual.
                        </span>
                      )}
                    </>
                  )}
                </Field>
                <Field label="Kecepatan unduh" required
                       error={noDown ? undefined : formState.errors.download_speed_profile_id?.message}
                       hint={noDown ? "Belum ada profil unduh untuk OLT ini. Buat profil di Settings, Speed Profile." : undefined}>
                  <select className={input} disabled={noDown} {...register("download_speed_profile_id")}>
                    <option value="">{noDown ? "Belum ada profil unduh" : "Pilih profil unduh…"}</option>
                    {downProfiles.map((sp) => (
                      <option key={sp.id} value={sp.id}>{profileLabel(sp.name, sp.speed_kbps)}</option>
                    ))}
                  </select>
                  <PresetTag show={isFromPreset("download_speed_profile_id")} />
                </Field>
                <Field label="Kecepatan unggah" required
                       error={noUp ? undefined : formState.errors.upload_speed_profile_id?.message}
                       hint={noUp ? "Belum ada profil unggah untuk OLT ini. Buat profil di Settings, Speed Profile." : undefined}>
                  <select className={input} disabled={noUp} {...register("upload_speed_profile_id")}>
                    <option value="">{noUp ? "Belum ada profil unggah" : "Pilih profil unggah…"}</option>
                    {upProfiles.map((sp) => (
                      <option key={sp.id} value={sp.id}>{profileLabel(sp.name, sp.speed_kbps)}</option>
                    ))}
                  </select>
                  <PresetTag show={isFromPreset("upload_speed_profile_id")} />
                </Field>
              </div>
            </Card>

            <Card>
              <SectionHeader title="Pelanggan" description="Nama dan kepemilikan ONU" />
              <div className="mt-4 grid gap-x-4 sm:grid-cols-2">
                <Field label="Nama pelanggan" required error={formState.errors.customer_name?.message}>
                  <input className={input} autoComplete="off" {...register("customer_name")} />
                </Field>
                <Field label="ID pelanggan" required error={formState.errors.customer_id?.message}>
                  <input className={input} autoComplete="off" {...register("customer_id")} />
                </Field>
                <Field label="Kontak (HP/WA)" error={formState.errors.contact?.message}><input className={input} autoComplete="off" {...register("contact")} /></Field>
                <Field label="Alamat" error={formState.errors.address?.message}><input className={input} autoComplete="off" {...register("address")} /></Field>
                <Field label="ID eksternal ONU" error={formState.errors.external_id?.message}><input className={input} autoComplete="off" {...register("external_id")} /></Field>
              </div>
              <p className="mt-1 mb-1.5 text-xs font-semibold text-muted">Koordinat</p>
              <div className="grid gap-x-4 sm:grid-cols-2">
                <Field label="Lintang" error={formState.errors.latitude?.message}><input className={`${input} font-mono-num`} inputMode="decimal" {...register("latitude")} /></Field>
                <Field label="Bujur" error={formState.errors.longitude?.message}><input className={`${input} font-mono-num`} inputMode="decimal" {...register("longitude")} /></Field>
              </div>
              <Button disabled={gpsBusy} busy={gpsBusy} onClick={() => {
                if (!navigator.geolocation) {
                  setGpsNote({ text: "GPS tidak tersedia di perangkat ini. Isi koordinat manual.", warn: true });
                  return;
                }
                setGpsBusy(true);
                navigator.geolocation.getCurrentPosition(
                  (pos) => {
                    setGpsBusy(false);
                    setValue("latitude", String(pos.coords.latitude), { shouldDirty: true });
                    setValue("longitude", String(pos.coords.longitude), { shouldDirty: true });
                    setGpsNote({ text: "Koordinat terisi dari GPS perangkat ini.", warn: false });
                  },
                  () => {
                    setGpsBusy(false);
                    setGpsNote({ text: "Lokasi tidak bisa dibaca. Izinkan akses lokasi atau isi koordinat manual.", warn: true });
                  },
                );
              }}>
                {gpsBusy ? "Mencari lokasi…" : "Gunakan GPS"}
              </Button>
              {gpsNote && <p className={`mt-2 text-sm ${gpsNote.warn ? "text-down" : "text-muted"}`} role={gpsNote.warn ? "alert" : "status"}>{gpsNote.text}</p>}
            </Card>
          </div>

          <Card className="lg:sticky lg:top-20">
            <SectionHeader title="Ringkasan" />
            <dl className="mt-4 grid gap-2">
              {sumRow("Nomor seri", <span className="font-mono-num font-semibold">{onu.serial_number}</span>)}
              {sumRow("OLT / PON", <span className="font-mono-num">{onu.olt_name} · {ponLabel(onu.slot, onu.port)}</span>)}
              {sumRow("Tipe ONU", typeName)}
              {/* Mono hanya untuk nilai terisi (angka VLAN dan kecepatan):
                  "Belum diisi" adalah prosa keadaan kosong dan harus
                  tampil sama seperti baris kosong lain di Ringkasan,
                  bukan mono di tiga baris dan sans di sisanya. */}
              {sumRow("VLAN", vlan ? <span className="font-mono-num">{vlanText}</span> : EMPTY)}
              {/* Unduh dan unggah baris sendiri: satu baris gabungan
                  membungkus dua baris rata kanan yang compang-camping
                  di kartu Ringkasan 340px. */}
              {sumRow("Kecepatan unduh", downText === EMPTY ? EMPTY : <span className="font-mono-num">{downText}</span>)}
              {sumRow("Kecepatan unggah", upText === EMPTY ? EMPTY : <span className="font-mono-num">{upText}</span>)}
              {sumRow("Mode", wanText ? `${modeText} · ${wanText}` : modeText)}
              {sumRow("Zona / Splitter", locationText)}
              {sumRow("Nama pelanggan", values.customer_name || EMPTY)}
            </dl>
            {/* Di bawah lg memakai bar aksi lengket di bawah, jadi tombol
                di kartu Ringkasan hanya tampil mulai lg supaya aksi utama
                tidak dobel saat guliran mencapai akhir formulir. */}
            {jobFailed ? (
              <Button type="button" variant="fiber" className="mt-4 w-full max-lg:hidden" disabled={resync.isPending || jobBusy} busy={resync.isPending}
                      onClick={() => resync.mutate()}>
                {resync.isPending ? "Mengirim sinkron ulang…" : "Sinkron ulang (perbaiki baris gagal)"}
              </Button>
            ) : (
              <Button type="submit" variant="fiber" className="mt-4 w-full max-lg:hidden" busy={jobBusy}>
                {jobBusy ? "Mengirim ke OLT…" : "Simpan dan otorisasi"}
              </Button>
            )}
            <Button className="mt-2 w-full max-lg:hidden" onClick={() => navigate("/unconfigured")}>Batal</Button>
            <p className="mt-3 text-xs text-muted">
              Setelah disimpan, ONU berpindah ke daftar Configured dan konfigurasi dikirim ke OLT sebagai job.
            </p>
          </Card>
        </div>

        {(authorize.error || jobFailed) && (
          <p className="mt-3 text-down" role="alert">
            {authorize.error?.message ?? job.data?.error_message ?? "OLT menolak perintah"}
          </p>
        )}
        {/* Job berjalan dinyatakan sebagai status: tombol sibuk saja
            tidak menyebut job-nya, dan halaman berpindah sendiri
            bila berhasil sehingga operator perlu tahu sebabnya. */}
        {jobId !== null && job.data != null && !DONE.has(job.data.status) && (
          <p className="mt-3 text-muted" role="status">
            Job #{jobId} berjalan di OLT. Halaman berpindah ke Detail ONU bila otorisasi berhasil.
          </p>
        )}
        {jobFailed && (
          <p className="mt-3 text-muted" role="status">
            Baris ONU gagal ini sudah ada di database, jadi mengirim authorize yang sama
            akan ditolak duplikat nomor seri. Pakai Sinkron ulang untuk mengotorisasi ulang
            baris gagal tersebut, atau hapus barisnya dulu bila ingin mulai dari awal.
          </p>
        )}
        {/* Di bawah lg: bar aksi lengket di atas bottom bar (tombol
            Ringkasan tetap ada di akhir form). Mulai lg memakai tombol
            di kartu Ringkasan. */}
        <div className="mt-3 hidden gap-2 max-lg:sticky max-lg:bottom-[calc(4rem+env(safe-area-inset-bottom))] max-lg:z-30 max-lg:-mx-5 max-lg:flex max-lg:border-t max-lg:bg-app max-lg:px-5 max-lg:py-3 sm:max-lg:-mx-8 sm:max-lg:px-8">
          <Button className="max-lg:flex-1" onClick={() => navigate("/unconfigured")}>Batal</Button>
          {jobFailed ? (
            <Button type="button" variant="fiber" className="max-lg:flex-1" disabled={resync.isPending || jobBusy} busy={resync.isPending}
                    onClick={() => resync.mutate()}>
              {/* Label pendek di bar mobile: setengah lebar 390px tidak
                  muat label panjang yang tidak boleh membungkus; maksudnya
                  dijelaskan paragraf pemulihan di atas bar ini. */}
              {resync.isPending ? "Mengirim…" : "Sinkron ulang"}
            </Button>
          ) : (
            <Button type="submit" variant="fiber" className="max-lg:flex-1" busy={jobBusy}>
              {jobBusy ? "Mengirim ke OLT…" : "Simpan dan otorisasi"}
            </Button>
          )}
        </div>
      </form>
    </>
  );
}
