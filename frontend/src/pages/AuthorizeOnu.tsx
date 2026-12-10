/** Form Otorisasi — PRD 3.4.4, wireframe DESIGN 12.4 (audit §5 Tahap 3
 *  butir 2 / UX-02: dua section — 1. Konfigurasi Network & Layanan,
 *  2. Lokasi & Identitas Pelanggan — plus ringkasan sebelum tombol
 *  Authorize dan penanda "dari preset" pada field yang terisi preset).
 *  Mengirim POST /api/onus/authorize lalu memantau job sampai selesai.
 *
 *  Speed profile dipisah jadi 2 dropdown (download/upload, Opsi A) — tiap arah pilih
 *  baris speed_profiles sendiri, bebas dikombinasikan.
 */
import { PlusCircle, Warning } from "@phosphor-icons/react";
import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useForm } from "react-hook-form";
import { Link, useNavigate, useParams } from "react-router";
import * as z from "zod";
import { decimalInRange, decimalPlaces, parseDecimal } from "../lib/decimal";
import { canonicalIdParam } from "../lib/pagination";
import { masterName } from "../lib/formSchemas";
import { Confirm, Field, FieldGroup, MetaSegments, SkeletonCardHead, SkeletonField, divideList, factRow, focusFirstVisible, formGrid2, infoGrid3, input, monoInput, skeletonField, textareaInput, wrapCenterRow, monoNowrap, monoStrong, mutedText, mutedTextXs, strongInk, errorTextXs, hoverTransition } from "../components/crud";
import { BackLink, EmptyPageCard, ErrorPage, NotFoundPage, NoticeBanner, PageTitle, ProfileSpeed, StaleBanner, detectedTypeLabel, pluralUnit, ponLabel, profileLabel, profileSpeedRedundant } from "../components/data";
import { Card, cardShellShadow } from "../components/ui/Card";
import { SectionHeader } from "../components/ui/SectionHeader";
import { shouldAutoFocus } from "../lib/desktopFocus";
import { Button, buttonClass } from "../components/ui/button";
import {
  api, qs, type Olt, type OnuPreset, type OnuType, type PendingOnu, type SpeedProfile, type Splitter,
  type SplitterDetail, type Vlan, type Zone,
} from "../lib/api";
import { DONE, useJob } from "../lib/jobs";
import { useAuth } from "../lib/auth";
import { onuLabel, wanLabel } from "../components/onu/detail/shared";
import { PasswordInput, Radios, fieldHint, fieldLabel } from "../components/onu/modals/ModalShell";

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
const validCliToken = (v: string | null | undefined): string | null =>
  v && [...v].length <= 50 && /^[A-Za-z0-9_.:/-]+$/.test(v) && !v.endsWith("-") ? v : null;
const coordOrNull = (v: string) => {
  const n = parseDecimal(v);
  return n !== null && Number.isFinite(n) ? n : null;
};

/* Karakter kontrol (termasuk newline dari tempelan) ditolak gerbang
   service authorize untuk customer_id, nama, contact, address, dan
   external_id: tanpa cek ini nilai tempelan ber-newline terkirim
   menjadi galat umum sesudah kirim (putaran 268). */
const noControl = (v: string) => !/[\u0000-\u001f\u007f]/.test(v);
const controlMsg = "Must not contain control characters or line breaks";

const schema = z.object({
  onu_type_id: z.string().min(1, "Select ONU Type"),
  download_speed_profile_id: z.string().min(1, "Select download profile"),
  upload_speed_profile_id: z.string().min(1, "Select upload profile"),
  vlan_id: z.string().min(1, "Select VLAN"),
  onu_mode: z.enum(["routing", "bridging"]),
  wan_mode: z.enum(["webpage", "dhcp", "static", "pppoe"]),
  /* Bentuk kredensial cerminan core.pppoe backend: gerbang authorize
     menolak username di luar token 1-64 dan password ber-spasi/;/?/
     kontrol, termasuk kredensial simpanan untuk mode selain PPPoE.
     Batas 100 lama meloloskan keduanya menjadi galat umum
     (putaran 268). */
  /* Bentuk kredensial dinilai di superRefine di bawah hanya
     saat PPPoE aktif: penilaian per isian lama mengunci kirim
     tanpa galat terlihat sesudah operator pindah ke DHCP
     (isian PPPoE tidak dirender, payload-nya null)
     (putaran 272). */
  pppoe_username: z.string(),
  pppoe_password: z.string(),
  /* Nama pelanggan menjadi name perangkat (100 karakter pertama):
     validator CLI backend menolak ? (bantuan CLI), tanda kutip, dan
     kontrol pada name, jadi nama ber-? tertahan di sini dengan
     sebabnya, bukan galat umum sesudah kirim (putaran 268). */
  customer_name: masterName(255)
    .refine((v) => noControl(v) && !v.includes("?") && !v.includes('"'),
      "Must not contain ?, double quotes, or control characters: the name is written to the device"),
  /* customer_id dinormalisasi strip di backend lalu kosong ditolak:
     spasi-saja lolos min(1) lama menjadi galat umum (putaran 268).
     Batas 50 dinilai pada nilai mentah sebelum trim seperti
     max_length skema backend: trim().max(50) lama meloloskan
     nilai 51+ karakter ber-spasi tepi menjadi 422 umum
     (putaran 272, pola masterName putaran 270). */
  customer_id: z.string().max(50, "Maximum 50 characters")
    .refine(noControl, controlMsg).trim().min(1, "Required"),
  /* Teks opsional dikirim ter-trim seperti clean_optional_text
     backend menyimpan: spasi-saja menjadi kosong terlihat,
     bukan tersimpan berbeda dari ketikan (putaran 272). */
  contact: z.string().max(100, "Maximum 100 characters").refine(noControl, controlMsg).trim(),
  address: z.string().max(500, "Maximum 500 characters").refine(noControl, controlMsg).trim(),
  external_id: z.string().max(50, "Maximum 50 characters").refine(noControl, controlMsg).trim(),
  zone_id: z.string(),
  splitter_id: z.string(),
  splitter_port: z.string().refine((v) => v === "" || (/^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 2147483647), {
    message: "Splitter port must be a number from 1 to 2,147,483,647",
  }),
  /* Kolom backend Numeric(9,6) membulatkan desimal berlebih
     diam-diam: batas 6 desimal dinyatakan di isian, dan isian
     GPS di bawah ditulis dalam 6 desimal yang sama
     (putaran 272). */
  latitude: z.string().refine((v) => isNumIn(v, -90, 90), {
    message: "Latitude must be a number between -90 and 90",
  }).refine((v) => decimalPlaces(v) <= 6, "Maximum 6 decimal places"),
  longitude: z.string().refine((v) => isNumIn(v, -180, 180), {
    message: "Longitude must be a number between -180 and 180",
  }).refine((v) => decimalPlaces(v) <= 6, "Maximum 6 decimal places"),
}).refine((f) => f.onu_mode !== "routing" || f.wan_mode !== "pppoe" || f.pppoe_username.length > 0, {
  // Mode WAN hanya dirender saat Routing; tanpa cek onu_mode, Bridging gagal validasi di
  // field yang tidak tampak dan tombol Otorisasi diam saja.
  path: ["pppoe_username"], message: "Required for PPPoE",
}).refine((f) => f.onu_mode !== "routing" || f.wan_mode !== "pppoe" || f.pppoe_password.length > 0, {
  // Pasangan kredensial dinilai utuh backend (validate_pppoe_credentials):
  // password kosong pada PPPoE lama terkirim null lalu ditolak umum
  // (putaran 268).
  path: ["pppoe_password"], message: "Required for PPPoE",
}).superRefine((f, ctx) => {
  /* Bentuk kredensial PPPoE cerminan core.pppoe backend,
     hanya saat PPPoE aktif (putaran 272). */
  if (f.onu_mode === "routing" && f.wan_mode === "pppoe") {
    if (f.pppoe_username.length > 64) {
      ctx.addIssue({ code: "custom", path: ["pppoe_username"], message: "Maximum 64 characters" });
    } else if (f.pppoe_username !== "" && !/^[A-Za-z0-9@._-]{1,64}$/.test(f.pppoe_username)) {
      ctx.addIssue({ code: "custom", path: ["pppoe_username"], message: "Only letters, numbers, @ . _ - (no spaces)" });
    }
    if (f.pppoe_password.length > 64) {
      ctx.addIssue({ code: "custom", path: ["pppoe_password"], message: "Maximum 64 characters" });
    } else if (f.pppoe_password !== "" && !/^[^\s;?\u0000-\u001f\u007f]{1,64}$/.test(f.pppoe_password)) {
      ctx.addIssue({ code: "custom", path: ["pppoe_password"], message: "Must not contain spaces, semicolons, question marks, or control characters" });
    }
  }
  // Pasangan koordinat wajib lengkap, sama seperti popup lokasi
  // Detail ONU: satu koordinat saja tersimpan sebagai titik setengah
  // yang tautan petanya tidak bisa dipakai.
  const latEmpty = f.latitude.trim() === "";
  const lonEmpty = f.longitude.trim() === "";
  if (latEmpty === lonEmpty) return;
  ctx.addIssue({
    code: "custom",
    path: [latEmpty ? "latitude" : "longitude"],
    message: "Enter both Latitude and Longitude, or leave both empty.",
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
function matchPreset(p: OnuPreset, profiles: SpeedProfile[] | undefined, vlans: Vlan[] | undefined, types?: OnuType[] | undefined): PresetValues {
  const dn = (profiles ?? []).find((s) => s.direction === "download" && s.name === p.download_profile);
  const up = (profiles ?? []).find((s) => s.direction === "upload" && s.name === p.upload_profile);
  // Preset hanya boleh menunjuk VLAN aktif non-management: VLAN
  // nonaktif gagal ter-push ke OLT, dan VLAN management ditolak
  // backend sebagai VLAN utama pelanggan (putaran 266).
  const vlan = (vlans ?? []).find((v) => v.is_active && v.type !== "management" && v.vlan_id === p.vlan);
  // Tipe preset yang sudah nonaktif tidak ada di pilihan aktif:
  // mengisinya apa adanya membuat select terbaca kosong padahal
  // nilainya terkirim. Kosongkan dan nyatakan belum terisi.
  const type = types === undefined
    ? String(p.onu_type_id)
    : (types.some((t) => String(t.id) === String(p.onu_type_id)) ? String(p.onu_type_id) : "");
  return {
    onu_type_id: type,
    download_speed_profile_id: dn ? String(dn.id) : "",
    upload_speed_profile_id: up ? String(up.id) : "",
    vlan_id: vlan ? String(vlan.id) : "",
    onu_mode: p.onu_mode,
    wan_mode: p.wan_mode,
    zone_id: p.zone_id ? String(p.zone_id) : "",
    splitter_id: p.splitter_id ? String(p.splitter_id) : "",
  };
}

/** Nilai device yang tidak bisa diubah (OLT, slot, port, nomor
 *  seri): label sama dengan Field, nilai teks statis di latar sunken
 *  setinggi isian supaya baris grid tetap sejajar, tanpa tab stop. */
function StaticValue({ label, value, mono, strong }: { label: string; value: string; mono?: boolean; strong?: boolean }) {
  return (
    <div className="mb-3.5">
      <span className={fieldLabel}>{label}</span>
      {/* min-h, bukan tinggi tetap: nilai panjang (nama OLT, nomor
          seri) membungkus di dalam kotak, tidak meluber keluar
          latar sunken; nilai pendek tetap sejajar isian 42px. */}
      <p className={`flex min-h-[42px] items-center rounded-md bg-sunken px-3.5 py-2 text-sm break-words text-muted max-lg:min-h-11 ${mono ? "font-mono-num" : ""} ${strong ? strongInk : ""}`}>{value}</p>
    </div>
  );
}

/** Penanda visual field yang nilainya masih berasal dari preset (bukan
 *  isian manual). Teks pendek warna fiber di bawah kontrol, tanpa ikon. */
function PresetTag({ show }: { show: boolean }) {
  if (!show) return null;
  /* mt-1.5 setoken petunjuk dan galat Field (putaran 136):
     mt-1 lama membuat penanda ini 2px lebih menempel ke
     kontrolnya daripada teks bantu lain di formulir yang sama. */
  return <span className="mt-1.5 block text-xs font-medium text-brand-text">Filled from preset</span>;
}

/** Skeleton berbentuk formulir otorisasi (judul, empat kartu
 *  bagian Koneksi, Device, Layanan, Pelanggan, dan kartu
 *  Ringkasan sembilan baris): kerangka dua kartu dan lima baris
 *  lama membuat halaman melompat ratusan px saat data ONU tiba
 *  (putaran 124). Pitch dicerminkan dari token aslinya: label
 *  Field lh18 + jarak 6px + isian 42px (44px di bawah lg) +
 *  mb-3.5 antar isian, judul bagian text-lg lh22, deskripsi
 *  mt-1 lh18, baris Ringkasan py-3.5 + lh18 = 46px, tombol md
 *  42px. Bar lama (label 20px, isian 44px, celah grid 16px,
 *  baris Ringkasan 44px) membuat skeleton desktop sekitar
 *  40px lebih tinggi dari formulirnya (putaran 150). */
function AuthorizeSkeleton() {
  return (
    <div aria-busy>
      <p className="sr-only" role="status">Loading ONU…</p>
      <div aria-hidden>
        {/* Kepala halaman dicerminkan utuh (putaran 144): baris
            tautan kembali desktop dan tile ikon judul lama tidak
            ada, jadi isi formulir melompat turun sekitar 48px saat
            data tiba; teks status terlihat lama juga memakan satu
            baris yang tidak dimiliki halaman aslinya. */}
        <div className="mb-6">
          <div className="mb-1 hidden h-11 items-center lg:flex"><div className="h-5 w-28 bg-sunken" /></div>
          <div className="flex min-h-12 items-center gap-2.5 max-lg:min-h-0">
            <div className="size-6 shrink-0 rounded-md bg-sunken max-lg:hidden" />
            <div className="min-w-0">
              <div className="h-7 w-48 bg-sunken max-lg:hidden" />
              <div className="mt-1 h-[18px] w-72 max-w-full bg-sunken" />
            </div>
          </div>
        </div>
        <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_340px]">
          <div className="grid gap-6">
            {/* Kartu dicerminkan per struktur aslinya (putaran
                160): hitungan isian polos lama mengarang
                empat isian Koneksi dan tujuh isian
                Pelanggan, padahal Koneksi berisi dua isian
                preset berpetunjuk, tombol simpan preset, dan
                grid statis OLT/Slot/Port, sedangkan Pelanggan
                berisi lima isian, grup Koordinat berlegend,
                dan tombol GPS; kartu skeleton lama menyusut
                puluhan px saat data tiba. Tanpa gap-y: ritme
                vertikal formulir asli datang dari mb-3.5
                Field, bukan celah grid. */}
            <div className={cardShellShadow}>
              <SkeletonCardHead />
              <div className={`mt-4 ${formGrid2}`}>
                <SkeletonField>
                  {/* Petunjuk preset tiga baris di bawah lg, dua
                      baris mulai lg mengikuti lebar kolomnya. */}
                  <div className="mt-1.5 h-12 bg-sunken lg:h-8" />
                </SkeletonField>
                <SkeletonField />
              </div>
              {/* Tombol Simpan sebagai preset md selebar isinya,
                  penuh di bawah md seperti tombol aslinya. */}
              <div className={`${skeletonField} w-48 max-w-full max-md:w-full`} />
              <div className={infoGrid3}>
                <SkeletonField labelW="w-16" className="col-span-2 sm:col-span-1" />
                <SkeletonField labelW="w-16" />
                <SkeletonField labelW="w-16" />
              </div>
            </div>
            <div className={cardShellShadow}>
              <SkeletonCardHead />
              <div className={`mt-4 ${formGrid2}`}>
                <SkeletonField />
                <SkeletonField>
                  {/* Petunjuk deteksi tipe: dua baris di bawah
                      lg, satu baris mulai lg. */}
                  <div className="mt-1.5 h-8 bg-sunken lg:h-4" />
                </SkeletonField>
              </div>
            </div>
            <div className={cardShellShadow}>
              <SkeletonCardHead />
              {/* Sepuluh isian Layanan (Mode ONU, Mode WAN,
                  PPPoE dua, VLAN, Zone, Splitter, Port,
                  Download speed dan upload): delapan isian
                  lama menghilangkan pasangan speed
                  sehingga kartu skeleton 84px lebih pendek
                  di desktop dan 168px di mobile satu kolom
                  (putaran 162). Isian pertama adalah grup
                  radio Mode ONU: Radios py-0.5 + pill 42px
                  (44px di bawah lg) = kontrol 46px (48px),
                  bukan isian 42px. */}
              <div className={`mt-4 ${formGrid2}`}>
                {Array.from({ length: 10 }, (_, i) => (
                  <SkeletonField key={i} fieldClass={i === 0 ? "rounded-md bg-sunken h-[46px] max-lg:h-12" : skeletonField} />
                ))}
              </div>
            </div>
            <div className={cardShellShadow}>
              <SkeletonCardHead />
              <div className={`mt-4 ${formGrid2}`}>
                {Array.from({ length: 4 }, (_, i) => (
                  <SkeletonField key={i} />
                ))}
                {/* Alamat melebar dua kolom seperti isian aslinya;
                    bar setinggi textareaInput 104px mencerminkan
                    textarea tiga barisnya (putaran 254). */}
                <SkeletonField className="sm:col-span-2" fieldClass="h-[104px] rounded-md bg-sunken" />
              </div>
              {/* Grup Koordinat: bar legend lalu dua isian dan
                  tombol GPS md di dalam grupnya (putaran 226):
                  bar tombol di dalam grup mencerminkan jarak
                  14px isian ke tombol aslinya. */}
              <div className="mb-3.5">
                <div className="mb-1.5 h-[18px] w-24 bg-sunken" />
                <div className={formGrid2}>
                  <SkeletonField />
                  <SkeletonField />
                </div>
                <div className={`${skeletonField} w-40 max-w-full`} />
              </div>
            </div>
          </div>
          <div className={cardShellShadow}>
            <div className="h-[22px] w-24 bg-sunken" />
            <div className={divideList}>
              {Array.from({ length: 10 }, (_, i) => (
                <div key={i} className="h-[46px] bg-sunken" />
              ))}
            </div>
            {/* Kaki kartu asli: tombol Simpan md mt-4, Batal md
                mt-2, lalu catatan mt-4 dua baris text-xs di
                lebar kartu 340px (satu baris saat kartu
                selebar halaman di sm sampai lg); bar h-12 lama
                mengasumsikan tiga baris (putaran 160). Tombol
                kartu hanya tampil mulai lg; di bawahnya bar
                aksi lengket di bawah grid yang memuat
                tombolnya. */}
            <div className={`mt-4 ${skeletonField} max-lg:hidden`} />
            <div className={`mt-2 ${skeletonField} max-lg:hidden`} />
            <div className="mt-4 h-8 bg-sunken sm:h-4 lg:h-8" />
          </div>
        </div>
        {/* Cermin bar aksi lengket mobile (py-3 + tombol 44px):
            tanpa cermin ini bar muncul mendadak di kaki halaman
            saat data tiba. */}
        <div className="mt-4 hidden border-t border-line/60 py-3 max-lg:flex max-lg:gap-2">
          <div className="h-11 flex-1 rounded-md bg-sunken" />
          <div className="h-11 flex-1 rounded-md bg-sunken" />
        </div>
      </div>
    </div>
  );
}

export function AuthorizeOnu() {
  const { oltId = "", serial = "" } = useParams();
  const { me } = useAuth();
  /* Id OLT di alamat dinilai kanonis IdInt backend seperti
     parameter id halaman lain: Number() lama menerima "1e3"
     dan digit di atas bigint sebagai bilangan bulat sah lalu
     mengirim bentuk mentahnya menjadi 422 yang mengunci
     formulir di halaman galat, dan "007" mengaku id lain dari
     yang dinilai backend (putaran 272). */
  const oltIdCanon = canonicalIdParam(oltId);
  const oltIdNum = Number(oltIdCanon);
  const validOltId = oltIdCanon !== "";
  const navigate = useNavigate();
  /* Alamat ber-id sah tetapi tidak kanonis ("007") ditulis ulang
     ke bentuk kanonisnya, pola normalisasi alamat halaman lain:
     alamat yang dibagikan ulang tidak mengaku id lain dari yang
     dinilai backend (putaran 272). */
  useEffect(() => {
    if (validOltId && oltId !== oltIdCanon) {
      navigate(`/unconfigured/authorize/${oltIdCanon}/${encodeURIComponent(serial)}`, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [oltId, oltIdCanon, serial]);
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
  const [confirmCancel, setConfirmCancel] = useState(false);

  const pending = useQuery({
    queryKey: ["pending", oltIdCanon],
    queryFn: () => api<PendingOnu[]>(`/api/onus/pending${qs({ olt_id: oltIdCanon })}`),
    enabled: validOltId,
  });
  const onu = (pending.data ?? []).find((p) => p.serial_number === serial);

  const onuTypes = useQuery({ queryKey: ["onu-types"], queryFn: () => api<OnuType[]>("/api/onu-types?active_only=true"), staleTime: 300_000 });
  const profiles = useQuery({
    queryKey: ["speed-profiles", oltIdCanon],
    queryFn: () => api<SpeedProfile[]>(`/api/speed-profiles${qs({ olt_id: oltIdCanon })}`),
    enabled: validOltId,
  });
  const vlans = useQuery({
    queryKey: ["vlans", oltIdCanon],
    queryFn: () => api<Vlan[]>(`/api/vlans${qs({ olt_id: oltIdCanon })}`),
    enabled: validOltId,
  });
  // Dropdown dan ringkasan VLAN hanya menawarkan VLAN aktif yang bisa
  // menjadi VLAN utama: VLAN management ditolak backend sebagai VLAN
  // utama pelanggan, jadi menawarkannya hanya menghasilkan kiriman
  // yang pasti ditolak (putaran 266).
  const activeVlans = (vlans.data ?? []).filter((v) => v.is_active);
  const usableVlans = activeVlans.filter((v) => v.type !== "management");
  /* Daftar pilihan wajib yang kosong (OLT baru belum punya VLAN,
     profil, atau tipe aktif) harus dinyatakan sebabnya di isian itu
     sendiri: dropdown kosong yang hanya menjawab "Select VLAN" saat
     submit menyalahkan operator atas pilihan yang tidak ada. */
  const downProfiles = (profiles.data ?? []).filter((sp) => sp.direction === "download");
  const upProfiles = (profiles.data ?? []).filter((sp) => sp.direction === "upload");
  const noTypes = onuTypes.isSuccess && (onuTypes.data ?? []).length === 0;
  const noVlans = vlans.isSuccess && usableVlans.length === 0;
  const noDown = profiles.isSuccess && downProfiles.length === 0;
  const noUp = profiles.isSuccess && upProfiles.length === 0;
  // Profil yang belum di-push ke OLT ditolak backend saat otorisasi
  // (tidak ada device_profile_id): pilihannya dinonaktifkan dan
  // ditandai, dan arah tanpa satu pun profil ter-push dinyatakan
  // jujur di hint, bukan dibiarkan tampak bisa dipilih (putaran 148).
  const downUnpushedOnly = profiles.isSuccess && downProfiles.length > 0
    && !downProfiles.some((sp) => sp.device_profile_id);
  const upUnpushedOnly = profiles.isSuccess && upProfiles.length > 0
    && !upProfiles.some((sp) => sp.device_profile_id);
  const speedOption = (sp: SpeedProfile) => (
    <option key={sp.id} value={sp.id} disabled={!sp.device_profile_id}>
      {profileLabel(sp.name, sp.speed_kbps)}{sp.device_profile_id ? "" : " (not yet pushed to OLT)"}
    </option>
  );
  /* OLT nonaktif ditolak backend saat otorisasi (409):
     formulir lama tetap bisa dikirim penuh lalu gagal umum
     sesudah kirim. Keadaan aktif OLT tujuan dibaca dari
     daftar OLT yang sama dengan halaman lain (putaran 270). */
  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts"), enabled: validOltId });
  const targetOlt = (olts.data ?? []).find((o) => o.id === oltIdNum);
  const oltInactive = olts.isSuccess && targetOlt !== undefined && !targetOlt.is_active;
  const zones = useQuery({ queryKey: ["zones"], queryFn: () => api<Zone[]>("/api/zones"), staleTime: 300_000 });
  const splitters = useQuery({ queryKey: ["splitters", "all"], queryFn: () => api<Splitter[]>("/api/splitters") });
  const presets = useQuery({ queryKey: ["onu-presets"], queryFn: () => api<OnuPreset[]>("/api/onu-presets") });

  const { register, handleSubmit, watch, reset, getValues, setValue, setFocus, formState } = useForm<Form>({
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
  /* Preset diterapkan sekali per pilihan: efek ini bergantung pada
     data profil/VLAN/tipe, jadi penyegaran latar daftar itu (fokus
     jendela, invalidasi sesudah simpan preset) dulu menerapkan ulang
     preset dan menimpa suntingan operator sesudahnya tanpa kabar
     (putaran 132). Penanda terapan mengingat preset yang sudah
     diterapkan; memilih "Tanpa preset" mengosongkannya supaya preset
     yang sama bisa diterapkan lagi dengan sengaja. Selagi daftar
     pencocokan masih dimuat penerapan menunggu, supaya preset yang
     dipilih sebelum daftarnya tiba tetap terapan penuh sekali. */
  const appliedPresetRef = useRef<string | null>(null);
  useEffect(() => {
    if (presetId === ALL) { appliedPresetRef.current = null; return; }
    if (appliedPresetRef.current === presetId) return;
    const p = (presets.data ?? []).find((x) => String(x.id) === presetId);
    if (!p) return;
    if (profiles.isPending || vlans.isPending || onuTypes.isPending) return;
    appliedPresetRef.current = presetId;
    const matched = matchPreset(p, profiles.data, vlans.data, onuTypes.data);
    reset({ ...getValues(), ...matched });
    /* Isian terisi preset tanpa pengumuman hanya terbaca dari
       penanda kecil per isian: nyatakan penerapannya di catatan
       lokal preset supaya pembaca layar tahu formulir berubah.
       Bagian preset yang tidak ditemukan untuk OLT ini (profil per
       nama, VLAN aktif, tipe aktif) disebut belum terisi, bukan
       dibiarkan kosong diam-diam seolah preset diterapkan penuh. */
    const missing = [
      matched.onu_type_id === "" ? "ONU Type" : "",
      p.download_profile && matched.download_speed_profile_id === "" ? "download profile" : "",
      p.upload_profile && matched.upload_speed_profile_id === "" ? "upload profile" : "",
      p.vlan != null && matched.vlan_id === "" ? "VLAN" : "",
    ].filter(Boolean);
    // Profil preset yang ketemu tetapi belum di-push ke OLT akan
    // ditolak backend: sebut di catatan, jangan diam (putaran 148).
    const matchedDn = (profiles.data ?? []).find((s) => String(s.id) === matched.download_speed_profile_id);
    const matchedUp = (profiles.data ?? []).find((s) => String(s.id) === matched.upload_speed_profile_id);
    const unpushed = [
      matchedDn && !matchedDn.device_profile_id ? "download profile" : "",
      matchedUp && !matchedUp.device_profile_id ? "upload profile" : "",
    ].filter(Boolean);
    setPresetNote({
      text: missing.length
        ? `Preset "${p.name}" applied. Not yet filled: ${missing.join(", ")} (not found for this OLT).${unpushed.length ? ` Not yet pushed to OLT: ${unpushed.join(", ")}.` : ""}`
        : unpushed.length
          ? `Preset "${p.name}" applied. Not yet pushed to OLT: ${unpushed.join(", ")} (push it first in Settings, Speed Profile).`
          : `Preset "${p.name}" applied to the form.`,
      warn: missing.length > 0 || unpushed.length > 0,
    });
  }, [presetId, presets.data, profiles.data, vlans.data, onuTypes.data, reset, getValues]);

  const authorize = useMutation({
    mutationFn: (f: Form) => {
      const dn = (profiles.data ?? []).find((s) => String(s.id) === f.download_speed_profile_id);
      const up = (profiles.data ?? []).find((s) => String(s.id) === f.upload_speed_profile_id);
      const pppoe = f.onu_mode === "routing" && f.wan_mode === "pppoe";
      return api<{ job_id: number }>("/api/onus/authorize", {
        method: "POST",
        json: {
          olt_id: oltIdNum, serial_number: serial,
          customer_name: f.customer_name, customer_id: f.customer_id,
          /* Nama device 100 code point pertama: slice UTF-16
             lama bisa membelah pasangan surrogate di batas
             (putaran 272). */
          name: [...f.customer_name].slice(0, 100).join(""),
          contact: nullable(f.contact), address: nullable(f.address),
          external_id: nullable(f.external_id),
          /* Fragmen tipe pending lama (mis. berakhir "-")
             ditolak skema backend 422 sebelum service bisa
             jatuh ke fallback: kirim hanya token CLI sah
             cerminan is_valid_cli_token, selain itu null dan
             pilihan katalog yang otoritatif (putaran 272). */
          onu_type: validCliToken(onu?.onu_type), onu_type_id: Number(f.onu_type_id),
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
          /* Bridging tidak punya Mode WAN layanan: kirim webpage
             seperti drawer Preset, kalau tidak backend menolak
             pasangan bridging + mode layanan (putaran 266). */
          onu_mode: f.onu_mode, wan_mode: f.onu_mode === "routing" ? f.wan_mode : "webpage",
          zone_id: numOrNull(f.zone_id), splitter_id: numOrNull(f.splitter_id),
        },
      });
    },
    /* Percobaan simpan preset baru membatalkan nota percobaan
       sebelumnya: nota lama tidak boleh tetap tampil selagi
       simpan barunya berjalan (putaran 130). */
    onMutate: () => setPresetNote(null),
    onSuccess: (p) => {
      qc.invalidateQueries({ queryKey: ["onu-presets"] });
      setPresetName("");
      /* Hasil simpan preset di catatan lokal tombolnya, bukan
         catatan atas formulir yang mungkin sudah tergulir lewat. */
      setPresetNote({ text: `Preset "${p.name}" saved.`, warn: false });
    },
    onError: (e: Error) => setPresetNote({ text: e.message, warn: true }),
  });

  // Resync untuk baris gagal: authorize ulang dari form yang sama PASTI ditolak
  // duplikat serial di backend (baris gagal dari percobaan pertama masih ada),
  // jadi tombol "Coba lagi" lama menyesatkan. Jalur pemulihan yang benar adalah
  // resync job atas baris gagal itu (diizinkan untuk config_state=failed).
  const resync = useMutation({
    mutationFn: () => api<{ job_id: number }>(`/api/onus/${serial}/resync`, { method: "POST" }),
    /* Percobaan sinkron ulang baru membatalkan nota kegagalan
       percobaan sebelumnya: nota lama tidak boleh tetap tampil
       selagi job barunya berjalan atau sesudah berhasil
       (putaran 128). */
    onMutate: () => setNote(null),
    onSuccess: (r) => setJobId(r.job_id),
    onError: (e: Error) => setNote({ text: e.message, warn: true }),
  });

  /* Galat kirim authorize dibersihkan saat isian berubah: galat
     server atas kiriman sebelumnya tidak menilai formulir yang
     sudah dikoreksi (putaran 128). Keadaan job gagal tidak
     disentuh: ia tetap benar sampai sinkron ulang berjalan.
     Nota simpan preset ikut dibersihkan (putaran 130): preset
     yang tersimpan atau gagal dinilai dari nilai formulir saat
     tombolnya diklik, jadi sesudah isian berubah nota itu
     menilai nilai yang sudah tidak ada; nama preset bukan
     isian formulir dan sudah membersihkan notanya sendiri. */
  const authorizeRef = useRef(authorize);
  authorizeRef.current = authorize;
  useEffect(() => {
    const sub = watch(() => { if (authorizeRef.current.isError) authorizeRef.current.reset(); setPresetNote(null); });
    return () => sub.unsubscribe();
  }, [watch]);

  const job = useJob(jobId);
  useEffect(() => {
    // URL Detail ONU memakai id internal (bukan serial): id-nya sudah ada di job hasil
    // authorize (`job.onu_id`), jadi tidak perlu request tambahan untuk menukar serial->id.
    const onuId = job.data?.onu_id;
    if (job.data?.status === "success" && onuId != null) navigate(`/onu/${onuId}`);
  }, [job.data?.status, job.data?.onu_id, navigate]);

  /* Job gagal mengganti tombol kirim yang terfokus dengan tombol
     Sinkron ulang: fokus jatuh ke body dan jalan pemulihannya
     harus dicari ulang dari awal halaman. Pulihkan ke tombol
     Sinkron ulang yang terlihat hanya bila fokus memang hilang.
     Efek ini wajib di atas return awal halaman (AuthorizeSkeleton
     dan galat): hook sesudah return bersyarat mengubah jumlah hook
     antar render dan memicu React error 310. */
  /* Job dibatalkan berakhir sama seperti gagal bagi formulir ini:
     baris gagalnya sudah ada dan jalan pemulihannya Sinkron ulang,
     bukan kirim authorize yang sama (putaran 126). */
  const jobFailedEarly = job.data?.status === "failed" || job.data?.status === "cancelled";
  useEffect(() => {
    if (!jobFailedEarly) return;
    requestAnimationFrame(() => {
      const active = document.activeElement;
      if (!active || active === document.body) focusFirstVisible("[data-authorize-resync]");
    });
  }, [jobFailedEarly]);

  // Penanda "dari preset": nilai preset yang masih sama dengan nilai form.
  const activePreset = (presets.data ?? []).find((x) => String(x.id) === presetId);
  const presetValues = useMemo(
    () => (activePreset ? matchPreset(activePreset, profiles.data, vlans.data, onuTypes.data) : null),
    [activePreset, profiles.data, vlans.data, onuTypes.data],
  );
  const isFromPreset = (field: keyof PresetValues) =>
    presetValues != null && presetValues[field] !== "" && values[field] === presetValues[field];

  if (!validOltId) {
    return <NotFoundPage title="OLT not found" detail="The OLT number in this authorization address is invalid." />;
  }
  if (pending.isPending) return <AuthorizeSkeleton />;
  /* Penyegaran latar daftar pending yang gagal tidak membuang
     formulir yang sudah terisi: ErrorPage penuh hanya bila belum
     pernah ada data, data terakhir tetap tampil dengan StaleBanner
     di atas formulir (pola TableCard dan Dashboard, putaran 132). */
  if (pending.isError && !pending.data) {
    return <ErrorPage title="Authorize ONU" icon={<PlusCircle size={16} aria-hidden />} message={pending.error.message} onRetry={() => pending.refetch()} retryBusy={pending.isFetching} />;
  }
  if (!onu) {
    return (
      <>
        <PageTitle title="Authorize ONU" icon={<PlusCircle size={16} aria-hidden />} />
        <EmptyPageCard icon={<Warning size={24} />} title="ONU is not in the unconfigured list"
          detail={`${serial} is not in this OLT's unconfigured list (it may already be authorized).`}
          action={<Link to="/unconfigured" className={`${buttonClass("primary", "md")} mt-6`}>Back to Unconfigured</Link>} />
      </>
    );
  }

  /* busy pada tombol kirim (spinner + aria-busy), bukan disabled diam:
     job otorisasi bisa berjalan semenit lebih, dan teks "Mengirim ke
     OLT…" saja tidak menyatakan tombolnya sedang bekerja. */
  /* Sibuk mencakup jeda sesudah job dibuat tetapi status pertamanya
     belum tiba (job.data masih kosong) dan status yang gagal
     dimuat: tanpa itu tombol kirim menyala lagi sesaat sesudah
     kirim pertama dan operator bisa mengirim authorize kedua yang
     ditolak duplikat serial number (putaran 126). */
  const jobBusy = authorize.isPending
    || (jobId !== null && job.data == null)
    || (job.data != null && !DONE.has(job.data.status));
  /* Status job gagal dimuat bukan berarti job gagal: jobnya bisa
     tetap berjalan di OLT, jadi kirim tetap terhalang dan umpan
     baliknya menawarkan Coba lagi membaca statusnya. */
  const jobUnknown = jobId !== null && job.isError;
  /* Kirim terhalang selagi pilihan formulir dimuat: mengirim saat
     daftarnya belum tiba hanya menghasilkan galat "Pilih tipe
     ONU" pada isian yang belum bisa dipilih. Sebabnya dinyatakan
     banner "Memuat pilihan formulir…" di atas formulir. Daftar
     wajib (tipe, profil, VLAN) yang gagal dimuat menghalangi
     dengan cara yang sama: banner galatnya sudah menawarkan Coba
     lagi, dan galat validasi "Pilih…" akan menyalahkan operator
     atas daftar yang tidak lengkap. Daftar pilihan opsional
     (zone, splitter, preset) yang gagal tidak menghalangi. */
  const refsPending = [onuTypes, profiles, vlans, zones, splitters, presets].some((q) => q.isPending);
  const refsFailedRequired = onuTypes.isError || profiles.isError || vlans.isError;
  /* Daftar pilihan yang gagal dimuat, satu hitungan untuk banner di
     atas formulir dan penjelasan di tombol kirim (putaran 132). */
  const refList = [
    ["ONU type", onuTypes], ["speed profile", profiles], ["VLAN", vlans],
    ["zone", zones], ["splitter", splitters], ["preset", presets],
  ] as const;
  const failedRefs = refList.filter(([, q]) => q.isError);
  const jobFailed = job.data?.status === "failed" || job.data?.status === "cancelled";
  // Dropdown splitter difilter menurut OLT + PON ONU ini + zone yang dipilih
  // (backend juga menolak splitter OLT/PON/zone lain, jadi dropdown yang
  // menampilkan semuanya hanya menghasilkan submit yang pasti ditolak).
  // Splitter yang sedang terpilih dipertahankan sebagai opsi fallback supaya
  // nilai dari preset tidak hilang diam-diam saat filter berubah.
  const filteredSplitters = (splitters.data ?? []).filter((s) =>
    (s.olt_id == null || s.olt_id === oltIdNum) &&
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
  /* Galat port satu sumber untuk isian dan penahan kirim: port
     yang terbukti terpakai atau di luar kapasitas, dan port
     terpilih selagi daftar port terpakai gagal dimuat, tidak
     boleh ikut terkirim hanya untuk ditolak backend — galat di
     isian saja membiarkan tombol kirim aktif menilai nilai yang
     sudah dinyatakan tidak sah di sebelahnya (putaran 264). */
  const portNum = values.splitter_port ? Number(values.splitter_port) : null;
  /* Splitter berkapasitas belum diatur ditolak backend untuk
     otorisasi apa pun, termasuk tanpa port (putaran 268):
     opsinya dimatikan berlabel di bawah, dan nilai yang tetap
     terpilih lewat preset ditahan di sini supaya tidak terkirim
     hanya untuk menjadi 422. */
  const splitterCapacityUnset = splitters.isSuccess && splitter !== undefined && splitter.capacity === null;
  /* Kapasitas adalah batas keras JUMLAH ONU menempel, bukan
     hanya nomor port: splitter berkapasitas 8 dengan 8 ONU
     menempel (sebagian tanpa port) masih menampilkan port
     bebas, padahal backend menolak otorisasi berikutnya
     sebagai splitter penuh. Hitungan menempel dari detail
     termuat, jatuh ke onu_count daftar splitter (putaran 270). */
  const attachedCount = detailPending || detailFailed
    ? null
    : splitterDetail.isSuccess ? (splitterDetail.data?.onus.length ?? 0) : (splitter?.onu_count ?? null);
  const splitterFull = !!splitter?.capacity && attachedCount !== null
    && attachedCount >= splitter.capacity;
  const portError = splitterCapacityUnset
    ? "This splitter's capacity has not been set yet; set the splitter ratio first or select another splitter."
    : splitterFull
      ? `This splitter is full: ${attachedCount} ONUs attached out of capacity ${splitter!.capacity}. Select another splitter, or free a port from ONU Detail.`
      : !detailPending && !detailFailed && portNum !== null && usedPorts.has(portNum)
      ? "This port is already used by another ONU"
      : !detailPending && !detailFailed && portNum !== null && splitter?.capacity && portNum > splitter.capacity
        ? "This port is outside this splitter's capacity" : undefined;
  const portBlocked = portError !== undefined || (detailFailed && portNum !== null);
  // Port bebas splitter berkapasitas: kosong berarti splitter penuh, keadaan
  // yang harus dinyatakan, bukan dropdown kosong tanpa penjelasan.
  const freePorts = splitter?.capacity
    ? Array.from({ length: splitter.capacity }, (_, i) => i + 1).filter((pt) => !usedPorts.has(pt))
    : [];
  /* Nilai select yang hilang dari daftarnya (master dinonaktifkan
     atau terhapus selagi formulir terbuka, preset menunjuk nilai
     lama) tetap tampil sebagai opsi cadangan berlabel keadaan:
     tanpa ini select mengaku pilihan pertama kosong padahal nilai
     itu yang akan terkirim (putaran 132, pola opsi cadangan filter
     Logs putaran 128). */
  const savedOpt = (value: string, found: boolean, label: string) =>
    value !== "" && !found ? <option value={value}>{label}</option> : null;
  const savedLabel = (kind: string, value: string, pending: boolean) =>
    pending ? `Loading ${kind} (id ${value})` : `Saved ${kind} (id ${value})`;
  const inactiveVlan = (vlans.data ?? []).find((v) => String(v.id) === values.vlan_id && !v.is_active);
  const managementVlan = (vlans.data ?? []).find((v) => String(v.id) === values.vlan_id && v.is_active && v.type === "management");
  /* Nilai terpilih yang frontend sendiri tahu pasti ditolak backend
     tidak boleh ikut terkirim hanya untuk menjadi galat umum sesudah
     kirim: tipe/VLAN/profil yang dinonaktifkan atau hilang dari
     daftar aktifnya selagi formulir terbuka, profil yang belum
     di-push ke OLT, zone yang hilang, dan splitter yang tidak lagi
     cocok dengan OLT/PON/zone formulir ini (opsi cadangannya tetap
     tampil supaya nilainya tidak hilang diam-diam). Penahan ini
     sejajar portBlocked putaran 264 untuk nilai referensi lain
     (putaran 266). */
  const typeInvalid = onuTypes.isSuccess && values.onu_type_id !== ""
    && !(onuTypes.data ?? []).some((t) => String(t.id) === values.onu_type_id);
  const vlanInvalid = vlans.isSuccess && values.vlan_id !== ""
    && !usableVlans.some((v) => String(v.id) === values.vlan_id);
  const profileInvalid = (direction: "download" | "upload") => {
    const value = direction === "download" ? values.download_speed_profile_id : values.upload_speed_profile_id;
    if (!profiles.isSuccess || value === "") return false;
    const found = (profiles.data ?? []).find((s) => s.direction === direction && String(s.id) === value);
    return !found || !found.device_profile_id;
  };
  const zoneInvalid = zones.isSuccess && values.zone_id !== ""
    && !(zones.data ?? []).some((zn) => String(zn.id) === values.zone_id);
  const splitterInvalid = splitters.isSuccess && values.splitter_id !== ""
    && !filteredSplitters.some((s) => String(s.id) === values.splitter_id);
  /* Preset terpilih yang hilang dari daftar ditolak backend
     404 sesudah formulir penuh: masuk refsInvalid seperti
     referensi lain (putaran 272). */
  const presetInvalid = presets.isSuccess && presetId !== ""
    && !(presets.data ?? []).some((p) => String(p.id) === presetId);
  const refsInvalid = [
    ...(typeInvalid ? ["ONU Type"] : []),
    ...(vlanInvalid ? ["VLAN"] : []),
    ...(profileInvalid("download") ? ["download profile"] : []),
    ...(profileInvalid("upload") ? ["upload profile"] : []),
    ...(zoneInvalid ? ["zone"] : []),
    ...(splitterInvalid ? ["splitter"] : []),
    ...(presetInvalid ? ["preset"] : []),
  ];
  const refsInvalidBlocked = refsInvalid.length > 0;
  /* Daftar pilihan wajib yang kosong menahan kirim beralasan
     terlihat: klik Save lama hanya gagal zod pada select
     nonaktif tanpa galat dan tanpa sebab di tombol
     (putaran 272). */
  const emptyRequired = [
    ...(noTypes ? ["ONU Type"] : []),
    ...(noVlans ? ["VLAN"] : []),
    ...(noDown ? ["download profile"] : []),
    ...(noUp ? ["upload profile"] : []),
  ];
  const emptyRequiredBlocked = emptyRequired.length > 0;
  /* Customer ID terpakai dicek awal lewat endpoint taken
     ber-scope: duplikat lama menjawab 409 sesudah seluruh
     formulir diisi. taken=false tidak menjamin bebas tenant
     lain, jadi hanya taken=true yang menahan (putaran 272). */
  const customerIdTrimmed = values.customer_id.trim();
  const [customerIdDebounced, setCustomerIdDebounced] = useState("");
  useEffect(() => {
    const t = setTimeout(() => setCustomerIdDebounced(customerIdTrimmed), 300);
    return () => clearTimeout(t);
  }, [customerIdTrimmed]);
  const customerIdCheckable = customerIdDebounced !== ""
    && [...values.customer_id].length <= 50
    && !/[\u0000-\u001f\u007f]/.test(values.customer_id)
    && customerIdDebounced === customerIdTrimmed;
  const customerIdTakenQuery = useQuery({
    queryKey: ["customer-id-taken", customerIdDebounced],
    queryFn: () => api<{ taken: boolean }>(`/api/onus/customer-id-taken${qs({ customer_id: customerIdDebounced })}`),
    enabled: customerIdCheckable,
    staleTime: 0,
  });
  const customerIdTaken = customerIdCheckable && customerIdTakenQuery.data?.taken === true;
  const customerIdError = customerIdTaken
    ? "This Customer ID is already in use. Choose another Customer ID."
    : undefined;
  const profileErrorText = (direction: "download" | "upload") => {
    if (!profileInvalid(direction)) return undefined;
    const value = direction === "download" ? values.download_speed_profile_id : values.upload_speed_profile_id;
    const found = (profiles.data ?? []).find((s) => s.direction === direction && String(s.id) === value);
    return found
      ? "This profile has not been pushed to the OLT yet. Push it first in Settings, Speed Profile, or select another profile."
      : "This profile is no longer available for this OLT. Select another profile.";
  };

  // Ringkasan nilai yang akan dikirim (hanya baca-ulang data yang sudah ada).
  /* Keadaan kosong redup (putaran 100): "Belum diisi" sewarna tinta
     terbaca seperti nilai terisi; nilai terisi tetap tinta, dan
     nama tipe terisi mono sebagai kode seperti kolom Tipe ONU
     tabel lain. */
  const EMPTY = <span className="text-muted">Not filled in yet</span>;
  const typeFound = (onuTypes.data ?? []).find((t) => String(t.id) === values.onu_type_id)?.name;
  /* Ringkasan menyebut nilai tersimpan yang sama dengan opsi
     cadangan selectnya: "Belum diisi" untuk nilai yang sebenarnya
     terisi tetapi hilang dari daftar adalah ringkasan yang
     berbohong tentang kiriman (putaran 132). */
  const typeName = typeFound ? <span className="font-mono-num">{typeFound}</span>
    : values.onu_type_id ? <span className="font-mono-num">{savedLabel("Type", values.onu_type_id, onuTypes.isPending)}</span> : EMPTY;
  const vlan = activeVlans.find((v) => String(v.id) === values.vlan_id);
  /* VLAN tidak aktif bersegmen sama dengan VLAN aktif di atasnya
     (angka mono utuh, nama sans, pemisah MetaSegments): string
     tunggal "101 · nama (tidak aktif)" lama membuat angka VLAN
     satu-satunya nilai teknis sans di Ringkasan dan pemisah
     inline-nya bisa membuka baris bungkus dd sempit sebagai
     yatim (putaran 154). Akhiran "(tidak aktif)" dijaga utuh
     sebaris dari nama yang membungkus. */
  const vlanSegs: ReactNode[] | null = vlan ? [
    <span key="id" className={monoNowrap}>{vlan.vlan_id}</span>,
    vlan.name,
  ] : values.vlan_id ? (inactiveVlan ? [
    <span key="id" className={monoNowrap}>{inactiveVlan.vlan_id}</span>,
    <span key="inactive">{inactiveVlan.name} <span className="whitespace-nowrap">(inactive)</span></span>,
  ] : [
    <span key="saved">{savedLabel("VLAN", values.vlan_id, vlans.isPending)}</span>,
  ]) : null;
  // Segmen Ringkasan: angka mono utuh sebaris, nama sans membungkus,
  // pemisah menempel pada segmen berikutnya (MetaSegments bersama).
  const speedSegs = (direction: "download" | "upload"): ReactNode[] | null => {
    const value = values[direction === "download" ? "download_speed_profile_id" : "upload_speed_profile_id"];
    const s = (profiles.data ?? []).find((x) => x.direction === direction &&
      String(x.id) === value);
    if (!s) return value ? [<span key="saved">{savedLabel("Profile", value, profiles.isPending)}</span>] : null;
    return [
      /* Nama profil sans seperti nama profil di Detail ONU
         (putaran 87); laju angka mono satuan sans (putaran 164). */
      <span key="name" className="font-medium">{s.name}</span>,
      /* Laju ProfileSpeed bersama: angka mono, satuan sans
         (string utuh bermono lama ikut memono-kan Mbps,
         putaran 164). */
      ...(s.speed_kbps && !profileSpeedRedundant(s.name, s.speed_kbps)
        ? [<ProfileSpeed key="mbps" kbps={s.speed_kbps} />] : []),
    ];
  };
  /* Zone efektif mengikuti splitter bila zone kosong
     (invariant backend): ringkasan lama mengaku tanpa zone
     padahal ONU tersimpan berzone splitter-nya
     (putaran 272). */
  const summarySplitter = (splitters.data ?? []).find((s) => String(s.id) === values.splitter_id);
  const effectiveZoneId = values.zone_id || (summarySplitter?.zone_id ? String(summarySplitter.zone_id) : "");
  const zoneName = (zones.data ?? []).find((zn) => String(zn.id) === effectiveZoneId)?.name
    ?? (effectiveZoneId ? savedLabel("Zone", effectiveZoneId, zones.isPending) : undefined);
  const zoneFromSplitter = !values.zone_id && !!summarySplitter?.zone_id;
  const splitterName = (splitters.data ?? []).find((s) => String(s.id) === values.splitter_id)?.name
    ?? (values.splitter_id ? savedLabel("Splitter", values.splitter_id, splitters.isPending) : undefined);
  const locationSegs: ReactNode[] = [
    ...(zoneName ? [<>{zoneName}{zoneFromSplitter ? " (from splitter)" : ""}</>] : []),
    ...(splitterName ? [<>{`Splitter ${splitterName}`}</>] : []),
    ...(values.splitter_port ? [<span key="port" className="whitespace-nowrap">Port <span className="font-mono-num">{values.splitter_port}</span></span>] : []),
  ];

  const downSegs = speedSegs("download");
  const upSegs = speedSegs("upload");
  const modeText = onuLabel(values.onu_mode) ?? EMPTY;
  const wanText = values.onu_mode === "routing" ? (wanLabel(values.wan_mode) ?? EMPTY) : null;
  /* Baris Ringkasan berpisah garis rambut, bukan sembilan kotak
     sunken bertumpuk di dalam kartu berbingkai (de-boxing DESIGN
     §6): nilai kanan tetap sejajar, kartu terbaca satu daftar
     tenang, bukan tumpukan kotak kecil. */
  /* Umpan balik kirim tampil dekat tombol pemicunya di kedua
     lebar: di desktop tombolnya ada di kartu Ringkasan lengket,
     di mobile di bar aksi lengket. Banner lama sesudah grid
     formulir bisa berada di luar layar saat operator menekan
     Simpan dari kartu lengket (desktop) atau bar lengket di
     tengah formulir (mobile), kelas cacat yang sama dengan
     banner Cek koneksi dan Monitoring yang dipindah putaran
     122/123. Satu JSX dirender dua kali dengan visibilitas
     breakpoint (pola tombol Sinkron ulang di bawah): yang
     tersembunyi display:none keluar dari pohon aksesibilitas,
     jadi alert tetap terumumkan satu kali. */
  /* Sebab tombol kirim terhalang dinyatakan terlihat di tombolnya,
     bukan hanya title tooltip yang tidak terjangkau sentuh dan
     banner di atas formulir yang bisa sudah tergulir lewat
     (putaran 132, pola terhalang berpenjelasan putaran 131). */
  /* Sebab kirim terhalang masuk nama aksesibel kedua tombol
     kirimnya (desktop dan bar mobile), bukan hanya nota di
     dekatnya: tombol disabled tidak terjangkau Tab, jadi nama
     aksesibelnya satu-satunya sebab yang terbaca saat tombol
     itu ditemukan lewat daftar tombol pembaca layar, pola
     Simpan sebagai preset putaran 206 (putaran 208). */
  const submitBlockedLabel = oltInactive
    ? `Save and authorize (OLT ${targetOlt?.name ?? ""} is inactive; enable it first)`
    : refsFailedRequired
    ? "Save and authorize (required options failed to load, submission is blocked until the list is complete)"
    : refsPending
      ? "Save and authorize (form options are still loading)"
      : refsInvalidBlocked
        ? "Save and authorize (some selected options are no longer available for this OLT)"
        : emptyRequiredBlocked
          ? "Save and authorize (required options are empty for this OLT)"
          : customerIdTaken
            ? "Save and authorize (the Customer ID is already in use)"
            : portBlocked
              ? "Save and authorize (the selected splitter port cannot be submitted yet)"
              : undefined;
  const refsBlockNote = oltInactive ? (
    <NoticeBanner tone="warn">
      OLT {targetOlt?.name} is inactive, so authorization is blocked. Enable the OLT in Settings, OLT Management first.
    </NoticeBanner>
  ) : refsFailedRequired ? (
    <NoticeBanner tone="warn" flex>
      Required options failed to load, submission is blocked until the list is complete.
      <Button size="sm" variant="secondary" aria-label={`Try again loading options ${failedRefs.map(([n]) => n).join(", ")}`} onClick={() => failedRefs.forEach(([, q]) => q.refetch())} busy={failedRefs.some(([, q]) => q.isFetching)}>Try Again</Button>
    </NoticeBanner>
  ) : refsPending ? (
    <p className={mutedText} role="status">Form options are still loading, submission is blocked until the list arrives.</p>
  ) : refsInvalidBlocked ? (
    <p className={mutedText} role="status">The selected {refsInvalid.join(", ")} {refsInvalid.length === 1 ? "is" : "are"} no longer available for this OLT. Choose an available option first.</p>
  ) : emptyRequiredBlocked ? (
    <p className={mutedText} role="status">No {emptyRequired.join(", ")} available for this OLT yet. Create the missing option in Settings first.</p>
  ) : customerIdTaken ? (
    <p className={mutedText} role="status">This Customer ID is already in use. Choose another Customer ID first.</p>
  ) : portBlocked ? (
    <p className={mutedText} role="status">{splitterFull
      ? "The selected splitter is full. Select another splitter first."
      : portError
        ? "The selected splitter port cannot be submitted. Choose a free port first."
        : "The list of used ports failed to load, so the selected port cannot be submitted yet. Try again or clear the port."}</p>
  ) : null;
  /* gap-4: jarak antarblok umpan balik 16px setoken antarblok
     dalam kartu (mt-4); gap-3 lama membuat tumpukan banner kirim
     4px lebih rapat dari blok formulir di atasnya (putaran 232). */
  const submitFeedback = (note || authorize.error || jobFailed || jobUnknown || (jobId !== null && job.data != null && !DONE.has(job.data.status))) ? (
    <div className="flex flex-col gap-4">
      {/* Nota sinkron ulang tampil di dekat tombol pemicunya,
          bukan banner di atas formulir yang sudah tergulir lewat
          saat operator menekan Sinkron ulang dari bar lengket
          (putaran 132, kelas yang sama dengan umpan balik kirim
          putaran 122/123). */}
      {note && (
        <NoticeBanner tone={note.warn ? "warn" : "neutral"} role={note.warn ? "alert" : "status"}>
          {note.text}
        </NoticeBanner>
      )}
      {(authorize.error || jobFailed) && (
        <NoticeBanner tone="warn">
          {authorize.error?.message ?? job.data?.error_message
            ?? (job.data?.status === "cancelled" ? "Authorization job was cancelled before completion." : "OLT rejected the command")}
        </NoticeBanner>
      )}
      {/* Status job tidak terbaca dinyatakan apa adanya dengan
          jalan coba lagi (pola JobTrace): diam saja membuat
          operator mengira kirimannya hilang dan mengirim ulang
          authorize yang ditolak duplikat. */}
      {jobUnknown && (
        <NoticeBanner tone="warn" flex>
          Status of job #{jobId} failed to load{job.error?.message ? `: ${job.error.message}` : ""}. The job may still be running on the OLT, so resubmitting is blocked until its status can be read.
          <Button size="sm" variant="secondary" aria-label={`Try again reading authorization job status #${jobId}`} onClick={() => job.refetch()} busy={job.isFetching}>Try Again</Button>
        </NoticeBanner>
      )}
      {/* Job berjalan dinyatakan sebagai status: tombol sibuk saja
          tidak menyebut job-nya, dan halaman berpindah sendiri
          bila berhasil sehingga operator perlu tahu sebabnya. */}
      {jobId !== null && job.data != null && !DONE.has(job.data.status) && (
        <p className={mutedText} role="status">
          Job #{jobId} is running on the OLT. The page will move to ONU Detail if authorization succeeds.
        </p>
      )}
    </div>
  ) : null;

  /* Gerbang nama preset baru cerminan masterName backend dan
     keunikan per pemilik (pola PresetDrawer): duplikat dinilai
     atas preset milik sendiri saja, bukan semua preset terlihat;
     batas 100 dan kontrol dinilai pada nilai ter-trim yang
     terkirim. maxLength pada isian dihapus supaya tempelan
     panjang menampilkan sebabnya, bukan terpotong diam-diam
     (putaran 274). */
  const presetNameTrim = presetName.trim();
  const presetNameError = presetNameTrim === "" ? undefined
    : /[\u0000-\u001f\u007f]/.test(presetNameTrim)
      ? "Preset name must not contain control characters or line breaks."
      : presetNameTrim.length > 100
        ? "Preset name must be at most 100 characters."
        : presets.isSuccess && (presets.data ?? []).some((p) => p.owner_id === me.id
            && p.name.toLowerCase() === presetNameTrim.toLowerCase())
          ? "A preset with this name already exists. Choose another preset name."
          : undefined;

  const sumRow = (k: string, v: ReactNode) => (
    /* text-sm seperti baris Ringkasan network Dashboard (pola
       label/nilai py-3.5 berdivide yang sama, putaran 166): tanpa
       ukuran ini baris Ringkasan Authorize tampil 14px,
       satu-satunya daftar ringkasan yang lebih besar dari
       saudaranya. */
    <div className={factRow}>
      <dt className="shrink-0 text-muted">{k}</dt>
      <dd className="min-w-0 text-right break-words">{v}</dd>
    </div>
  );

  return (
    <>
      <BackLink to="/unconfigured" label="Unconfigured" className="mb-1 hidden lg:inline-flex" />
      {/* Ikon tile judul PlusCircle seperti Unconfigured asal alur
          ini (putaran 144): judul polos lama satu-satunya judul
          halaman menu tanpa tile ikon di desktop. */}
      <PageTitle title="Authorize ONU" icon={<PlusCircle size={16} aria-hidden />}
                 meta={`ONU detected on OLT ${onu.olt_name}, complete the data then save.`} />
      {/* Penyegaran daftar pending gagal dengan data terakhir ada:
          formulir tetap tampil, banner ini menyatakan data ONU di
          formulir adalah data terakhir (putaran 132). */}
      {pending.isError && pending.data && (
        <StaleBanner className="mb-6" message="Refreshing the ONU list failed. The ONU data in this form is the last data." onRetry={() => pending.refetch()} busy={pending.isFetching} />
      )}
      {/* Pilihan formulir (tipe, profil, VLAN, zone, splitter, preset)
          dimuat terpisah dari data ONU: kegagalannya tidak boleh terbaca
          sebagai daftar kosong yang membuat validasi menyalahkan isian. */}
      {failedRefs.length > 0 ? (
        <NoticeBanner tone="warn" flex className="mb-6">
          Options {failedRefs.map(([n]) => n).join(", ")} failed to load, the list is not yet complete.
          <Button size="sm" variant="secondary" aria-label={`Try again loading options ${failedRefs.map(([n]) => n).join(", ")}`} onClick={() => failedRefs.forEach(([, q]) => q.refetch())} busy={failedRefs.some(([, q]) => q.isFetching)}>Try Again</Button>
        </NoticeBanner>
      ) : refsPending ? (
        <p className={`mb-6 ${mutedText}`} role="status">Loading form options…</p>
      ) : null}

      {/* noValidate: galat zod berbahasa Indonesia di bawah isian yang
          tampil, bukan tooltip validasi bawaan browser. */}
      <form noValidate onSubmit={handleSubmit((f) => authorize.mutate(f))}>
        {/* Dua kolom desktop: empat bagian form di kiri, kartu Ringkasan
            lengket di kanan berisi tombol Simpan dan authorize + Batal.
            Mobile satu kolom, Ringkasan menumpuk di bawah form. Semua field,
            preset, validasi, dan logika simpan dipertahankan. */}
        <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_340px]">
          <div className="grid gap-6">
            <Card>
              <SectionHeader title="Connection"
                             description="Preset and PON path where the ONU is connected" />
              <div className={`mt-4 ${formGrid2}`}>
                {/* Penjelasan preset tinggal di hint Field-nya
                    (putaran 100): paragraf selebar kartu lama di
                    bawah grid terbaca keterangan kedua isian,
                    padahal ia menjelaskan pilihan preset ini. */}
                <Field label="Use preset"
                       hint={presets.isSuccess && (presets.data ?? []).length === 0
                         ? "No saved presets yet. Fill in the form then save it as a preset. A preset automatically fills in Type, VLAN, speed, and mode."
                         : "A preset automatically fills in Type, VLAN, speed, and mode."}>
                  {/* Fokus awal di kontrol pertama formulir: autoFocus lama
                      di Nama pelanggan (kartu terakhir) menggulir halaman
                      ke tengah saat dibuka dan memicu galat "Required"
                      sebelum operator menyentuh apa pun. */}
                  <select value={presetId} onChange={(e) => setPresetId(e.target.value)} className={input} autoFocus={shouldAutoFocus()}>
                    <option value={ALL}>Without preset</option>
                    {savedOpt(presetId, (presets.data ?? []).some((p) => String(p.id) === presetId), savedLabel("Preset", presetId, presets.isPending))}
                    {(presets.data ?? []).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
                  </select>
                </Field>
                <Field label="New preset name">
                  {/* Placeholder contoh seperti isian lain di aplikasi
                      ("Contoh: ..."), bukan pengulangan labelnya
                      sendiri yang tidak memberi petunjuk isi
                      (putaran 134). */}
                  <input ref={presetNameRef} value={presetName} autoComplete="off"
                         onChange={(e) => { setPresetName(e.target.value); setPresetNote(null); }}
                         placeholder="Example: Standard package" className={input} />
                </Field>
              </div>
              {/* Terhalang, bukan mati diam: tombol disabled tidak pernah
                  memunculkan tooltip (apalagi di sentuh), jadi klik saat
                  nama kosong menjelaskan sebabnya di bawah tombol dan
                  memindahkan fokus ke isian nama preset. */}
              <Button blocked={presetName.trim() === "" || !!presetNameError} disabled={savePreset.isPending} busy={savePreset.isPending}
                      /* Sebab terhalang masuk nama aksesibel (pola
                         aksi massal Configured), dan nota sebab/status
                         di bawahnya terhubung aria-describedby:
                         pembaca layar mendengar sebabnya saat tombol
                         difokuskan, bukan hanya sesudah klik
                         memunculkan nota (putaran 206). */
                      aria-label={presetName.trim() === "" ? "Save as preset (enter a new preset name first)" : presetNameError ? `Save as preset (${presetNameError})` : undefined}
                      aria-describedby={presetNote ? "authorize-preset-note" : undefined}
                      onClick={() => {
                        if (presetName.trim() === "") {
                          setPresetNote({ text: "Enter a new preset name first, then save as preset.", warn: true });
                          presetNameRef.current?.focus();
                          return;
                        }
                        if (presetNameError) {
                          setPresetNote({ text: presetNameError, warn: true });
                          presetNameRef.current?.focus();
                          return;
                        }
                        /* Preset wajib menunjuk tipe ONU: tanpa pilihan
                           ini payload membawa id 0 dan backend menolak
                           dengan pesan yang tidak menunjuk isiannya. */
                        if (!getValues().onu_type_id) {
                          setPresetNote({ text: "Select ONU Type first, then save as preset.", warn: true });
                          setFocus("onu_type_id");
                          return;
                        }
                        /* Nilai terpilih yang hilang dari daftarnya
                           tidak boleh hilang diam-diam menjadi null
                           di preset tersimpan (payload preset
                           menurunkan VLAN/profil dari daftar aktif):
                           nyatakan sebabnya dan fokuskan isiannya,
                           pola penjaga tipe di atas (putaran 266). */
                        const f = getValues();
                        if (f.vlan_id && !usableVlans.some((v) => String(v.id) === f.vlan_id)) {
                          setPresetNote({ text: "Select an available VLAN first, then save as preset.", warn: true });
                          setFocus("vlan_id");
                          return;
                        }
                        if (f.download_speed_profile_id && !(profiles.data ?? []).some((s) => String(s.id) === f.download_speed_profile_id)) {
                          setPresetNote({ text: "Select an available download profile first, then save as preset.", warn: true });
                          setFocus("download_speed_profile_id");
                          return;
                        }
                        if (f.upload_speed_profile_id && !(profiles.data ?? []).some((s) => String(s.id) === f.upload_speed_profile_id)) {
                          setPresetNote({ text: "Select an available upload profile first, then save as preset.", warn: true });
                          setFocus("upload_speed_profile_id");
                          return;
                        }
                        const presetSplitter = (splitters.data ?? []).find((s) => String(s.id) === f.splitter_id);
                        if (f.splitter_id && f.zone_id && presetSplitter && presetSplitter.zone_id !== Number(f.zone_id)) {
                          setPresetNote({ text: "The selected splitter is not in the selected zone. Align the zone and splitter first, then save as preset.", warn: true });
                          setFocus("splitter_id");
                          return;
                        }
                        /* Referensi basi yang sama dengan penahan
                           kirim authorize dan nama preset duplikat
                           tertahan di sini: backend menjawab 404
                           referensi hilang dan 409 nama duplikat
                           sesudah klik (putaran 272). */
                        if (typeInvalid) {
                          setPresetNote({ text: "The selected ONU type is no longer available. Select an available type first, then save as preset.", warn: true });
                          setFocus("onu_type_id");
                          return;
                        }
                        if (zoneInvalid) {
                          setPresetNote({ text: "The selected zone is no longer available. Select an available zone first, then save as preset.", warn: true });
                          setFocus("zone_id");
                          return;
                        }
                        if (f.splitter_id && splitters.isSuccess && !presetSplitter) {
                          setPresetNote({ text: "The selected splitter is no longer available. Select an available splitter first, then save as preset.", warn: true });
                          setFocus("splitter_id");
                          return;
                        }
                        /* Duplikat nama preset dinilai presetNameError
                           di atas (per pemilik, putaran 274). */
                        savePreset.mutate();
                      }}
                      className="max-md:w-full">
                Save as preset
              </Button>
              {/* Nota sebab/status di bawah tombol pemicunya: mt-1.5
                  setoken petunjuk sebab terhalang putaran 173,
                  bukan mt-2. */}
              {presetNote && <p id="authorize-preset-note" className={`mt-1.5 text-sm ${presetNote.warn ? "text-down" : "text-muted"}`} role={presetNote.warn ? "alert" : "status"}>{presetNote.text}</p>}
              {/* Slot dan Port dua angka pendek: sebaris dua kolom di
                  mobile, OLT penuh di atasnya; mulai sm tiga kolom. */}
              {/* Nilai dari device yang tidak bisa diubah tampil
                  sebagai teks statis, bukan input readOnly: input
                  tampak bisa diedit dan memakan tab stop percuma
                  sebelum isian sungguhan. */}
              <div className={infoGrid3}>
                <div className="col-span-2 sm:col-span-1">
                  <StaticValue label="OLT" value={onu.olt_name} />
                </div>
                <StaticValue label="Slot" value={String(onu.slot)} mono />
                <StaticValue label="Port" value={String(onu.port)} mono />
              </div>
            </Card>

            <Card>
              <SectionHeader title="Device" description="ONU identity and profile" />
              <div className={`mt-4 ${formGrid2}`}>
                <StaticValue label="Serial Number" value={onu.serial_number} mono strong />
                {/* Keadaan deteksi tinggal di hint Field Tipe ONU
                    (putaran 100): paragraf selebar kartu lama di
                    bawah grid tampil di bawah Serial Number, padahal
                    ia menjelaskan pilihan tipe ini. Tipe kosong
                    (null) sama belum terdeteksinya dengan
                    "unknown", jadi hint tampil juga saat null. */}
                <Field label="ONU Type" required
                       error={noTypes ? undefined : formState.errors.onu_type_id?.message ?? (typeInvalid ? "This ONU type is no longer active or available. Select another type." : undefined)}
                       hint={noTypes
                         ? "No active ONU Types yet. Create a type in Settings, ONU Types, then come back here."
                         : detectedTypeLabel(onu.onu_type) === "Not detected"
                           ? "Device type not detected yet, select the matching ONU Type."
                           : <>Detected device type: <span className="font-mono-num">{onu.onu_type}</span></>}>
                  <select className={input} disabled={noTypes} {...register("onu_type_id")}>
                    <option value="">{noTypes ? "No active ONU Types yet" : "Select ONU Type…"}</option>
                    {savedOpt(values.onu_type_id, (onuTypes.data ?? []).some((t) => String(t.id) === values.onu_type_id), savedLabel("Type", values.onu_type_id, onuTypes.isPending))}
                    {(onuTypes.data ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
                  </select>
                  <PresetTag show={isFromPreset("onu_type_id")} />
                </Field>
              </div>
            </Card>

            <Card>
              <SectionHeader title="Service" description="Mode, VLAN, zone, and speed" />
              <div className={`mt-4 ${formGrid2}`}>
                {/* Bridging menyembunyikan Mode WAN: grup Mode ONU melebar
                    satu baris penuh supaya pasangan isian di bawahnya
                    (VLAN/Zone, Splitter/Port, Download/Upload) tidak bergeser
                    berpasangan dengan isian yang salah. */}
                {/* FieldGroup bersama: fieldset + legend menamai grup
                    radio ini. Pill-nya Radios bersama (pola yang sama
                    dengan PresetDrawer dan modal Mode ONU, putaran 98:
                    salinan tangan label+input di sini diganti komponen
                    bersama); Radios tanpa ariaLabel sendiri sehingga
                    nama grup hanya datang dari legend, tidak diumumkan
                    dua kali. Target sentuh efektif adalah pill label
                    utuh (min-h-11 mobile, 42px desktop), bukan kotak
                    radio 16px di dalamnya. */}
                <FieldGroup label="ONU Mode" required className={onuMode === "routing" ? "" : "sm:col-span-2"}>
                  <Radios name="onu-mode" value={onuMode}
                          options={[{ value: "routing", label: "Routing" }, { value: "bridging", label: "Bridging" }]}
                          onChange={(v) => setValue("onu_mode", v, { shouldDirty: true, shouldValidate: true })} />
                  <PresetTag show={isFromPreset("onu_mode")} />
                </FieldGroup>
                {onuMode === "routing" && (
                  /* Urutan kata benda-di-depan seperti modal Mode
                     ONU dan drawer Preset (putaran 254): "Mode WAN"
                     lama satu-satunya label terbalik di formulir. */
                  <Field label="WAN Mode" required>
                    <select className={input} {...register("wan_mode")}>
                      <option value="webpage">Through the ONU web page</option>
                      <option value="dhcp">DHCP</option>
                      <option value="static">Static IP</option>
                      <option value="pppoe">PPPoE</option>
                    </select>
                    <PresetTag show={isFromPreset("wan_mode")} />
                  </Field>
                )}
                {onuMode === "routing" && wanMode === "pppoe" && (
                  <>
                    <Field label="PPPoE username" required error={formState.errors.pppoe_username?.message}>
                      {/* Mono seperti tampilannya di Detail ONU
                          (PppoeUsername) dan isian username
                          Users: sans lama membuat ID masuk ini
                          satu-satunya isian identitas sans di
                          formulir (putaran 152). */}
                      <input className={monoInput} autoComplete="off" spellCheck={false} {...register("pppoe_username")} />
                    </Field>
                    <Field label="PPPoE password" error={formState.errors.pppoe_password?.message}>
                      <PasswordInput label="PPPoE password" value={watch("pppoe_password") ?? ""}
                                     onChange={(v) => setValue("pppoe_password", v, { shouldValidate: true, shouldDirty: true })} />
                    </Field>
                  </>
                )}
                <Field label="VLAN" required
                       error={noVlans ? undefined : formState.errors.vlan_id?.message ?? (vlanInvalid
                         ? inactiveVlan ? "This VLAN is inactive and cannot be used yet. Select an active VLAN."
                           : managementVlan ? "This is a management VLAN and cannot be the customer's primary VLAN. Select another VLAN."
                             : "This VLAN is no longer available on this OLT. Select another VLAN."
                         : undefined)}
                       hint={noVlans ? "This OLT has no active VLANs yet, so the ONU cannot be authorized yet. Add a VLAN or sync from the device first."
                         : (() => { const sv = usableVlans.find((v) => String(v.id) === values.vlan_id); return sv && sv.olt_id !== null && Object.keys(sv.uplink_ports ?? {}).length === 0
                           ? "This VLAN has no uplink port recorded yet. It can still be used if another ONU already proves it on this OLT; otherwise sync the OLT uplink first."
                           : undefined; })()}>
                  <select className={input} disabled={noVlans} {...register("vlan_id")}>
                    <option value="">{noVlans ? "No active VLANs on this OLT yet" : "Select VLAN…"}</option>
                    {savedOpt(values.vlan_id, usableVlans.some((v) => String(v.id) === values.vlan_id),
                      inactiveVlan ? `${inactiveVlan.vlan_id} · ${inactiveVlan.name} (inactive)`
                        : managementVlan ? `${managementVlan.vlan_id} · ${managementVlan.name} (management)`
                          : savedLabel("VLAN", values.vlan_id, vlans.isPending))}
                    {/* VLAN OLT tanpa port uplink tercatat ditolak
                        backend kecuali sudah terbukti dipakai ONU
                        lain di OLT ini (require_vlan_egress):
                        labelnya menyatakan keadaan itu tanpa
                        menahan pilihan yang mungkin sah
                        (putaran 270). */}
                    {usableVlans.map((v) => {
                      const noUplink = v.olt_id !== null && Object.keys(v.uplink_ports ?? {}).length === 0;
                      return <option key={v.id} value={v.id}>{v.vlan_id} · {v.name}{noUplink ? " (no uplink port yet)" : ""}</option>;
                    })}
                  </select>
                  {noVlans && (
                    /* Tautan jalan keluar setinggi target sentuh:
                       teks 12px polos hanya sekitar 16px, terlalu
                       kecil untuk satu-satunya jalan keluar keadaan
                       ini di mobile (probe putaran 68). */
                    <span className="mt-1.5 block text-xs">
                      <Link to={`/olt/${oltIdCanon}?tab=vlans`} className={`inline-flex min-h-11 items-center font-medium text-brand-text ${hoverTransition} motion-reduce:transition-none hover:underline active:scale-[0.98]`}>
                        Open the VLAN tab in OLT Detail
                      </Link>
                    </span>
                  )}
                  <PresetTag show={isFromPreset("vlan_id")} />
                </Field>
                <Field label="Zone" error={zoneInvalid ? "This zone is no longer available. Select another zone or leave it empty." : undefined}>
                  <select className={input} {...register("zone_id")}>
                    <option value="">Without zone</option>
                    {savedOpt(values.zone_id, (zones.data ?? []).some((zn) => String(zn.id) === values.zone_id), savedLabel("Zone", values.zone_id, zones.isPending))}
                    {(zones.data ?? []).map((zn) => <option key={zn.id} value={zn.id}>{zn.name}</option>)}
                  </select>
                  <PresetTag show={isFromPreset("zone_id")} />
                </Field>
                <Field label="Splitter (ODB)"
                       error={splitterInvalid ? "This splitter does not match this OLT, PON, and zone. Select another splitter or leave it empty." : undefined}
                       hint={splitters.isSuccess && splitterOptions.length === 0 ? "No splitter for this OLT, PON, and zone. Create a splitter in Settings, Splitters & Zone." : undefined}>
                  <select className={input} {...register("splitter_id")}>
                    <option value="">Without splitter</option>
                    {savedOpt(values.splitter_id, splitterOptions.some((sp) => String(sp.id) === values.splitter_id), savedLabel("Splitter", values.splitter_id, splitters.isPending))}
                    {splitterOptions.map((sp) => {
                      /* Splitter penuh (ONU menempel mencapai
                         kapasitas) ditolak backend untuk
                         otorisasi apa pun: opsinya mati
                         berlabel seperti kapasitas belum
                         diatur (putaran 270). */
                      const full = sp.capacity !== null && sp.onu_count >= sp.capacity;
                      return <option key={sp.id} value={sp.id} disabled={sp.capacity === null || full}>{sp.name}{sp.capacity === null ? " (capacity not set)" : full ? " (full)" : ""}</option>;
                    })}
                  </select>
                  <PresetTag show={isFromPreset("splitter_id")} />
                </Field>
                <Field label="Splitter port"
                       error={formState.errors.splitter_port?.message ?? portError}
                       /* Kapasitas belum diisi lewat prop hint Field
                          (terhubung aria-describedby ke isian port
                          manual), bukan span lepas di bawah isian
                          yang hanya tampil visual (putaran 200,
                          kelas petunjuk Lanjutan putaran 199).
                          Cabang belum ada splitter terpilih memakai
                          hint yang sama: isian port manualnya mati
                          dan tidak terjangkau fokus, jadi sebabnya
                          tidak boleh hanya placeholder di dalam
                          isian mati itu (putaran 206). */
                       hint={!splitterId
                         ? "Select a splitter first to fill in the port number."
                         : !detailPending && !detailFailed && !splitter?.capacity
                           ? "This splitter's capacity has not been set yet; set the splitter ratio first or select another splitter." : undefined}>
                  {detailPending ? (
                    <>
                      <select className={input} disabled aria-label="Splitter port">
                        <option>Loading splitter ports…</option>
                      </select>
                      <span className={fieldHint} role="status">
                        Loading the list of ports already in use…
                      </span>
                    </>
                  ) : detailFailed ? (
                    <>
                      <select className={input} disabled aria-label="Splitter port">
                        <option>Ports cannot be selected yet</option>
                      </select>
                      <span className={`mt-1.5 ${wrapCenterRow} ${errorTextXs}`} role="alert">
                        The list of used ports failed to load, port choices cannot be trusted yet.
                        <Button size="sm" variant="quiet" aria-label="Try again loading the splitter port list" onClick={() => splitterDetail.refetch()} busy={splitterDetail.isFetching}>Try Again</Button>
                      </span>
                    </>
                  ) : splitter?.capacity ? (
                    splitterFull ? (
                      <>
                        <select className={input} disabled aria-label="Splitter port">
                          <option>Splitter full</option>
                        </select>
                        <span className={fieldHint} role="status">
                          This splitter is full: {attachedCount} ONUs attached out of capacity {splitter.capacity}. Select another splitter, or free a port from ONU Detail.
                        </span>
                      </>
                    ) : freePorts.length === 0 ? (
                      <>
                        <select className={input} disabled aria-label="Splitter port">
                          <option>All ports in use</option>
                        </select>
                        {/* role=status seperti nota memuat di atasnya:
                            keadaan ini muncul sesudah splitter dipilih,
                            dan select-nya nonaktif sehingga tidak
                            terjangkau fokus; tanpa pengumuman sebab
                            port tidak bisa dipilih hanya terbaca
                            visual (putaran 200). */}
                        <span className={fieldHint} role="status">
                          All {splitter.capacity} {pluralUnit("port", splitter.capacity)} of this splitter are already used by other ONUs. Select another splitter, or free a port from ONU Detail.
                        </span>
                      </>
                    ) : (
                      <select className={input} {...register("splitter_port")}>
                        <option value="">Select port…</option>
                        {/* Port terpilih yang menjadi terpakai sesudah
                            detail disegarkan tetap tampil terpilih
                            berlabel keadaannya, sejalan galat di
                            bawah isian ini (putaran 132). */}
                        {values.splitter_port && !freePorts.includes(Number(values.splitter_port)) && (
                          <option value={values.splitter_port}>{values.splitter_port}{usedPorts.has(Number(values.splitter_port)) ? " (already in use)" : " (not available)"}</option>
                        )}
                        {freePorts.map((pt) => <option key={pt} value={pt}>{pt}</option>)}
                      </select>
                    )
                  ) : (
                    <>
                      {/* Kapasitas splitter belum diisi (mayoritas splitter):
                          port tetap bisa diisi manual, bukan dropdown kosong
                          yang membuat port tidak pernah bisa dipilih. */}
                      <input className={monoInput} type="number" min={1} inputMode="numeric"
                             /* Placeholder tetap "Nomor port": sebab
                                isian mati kini disebut hint Field di
                                bawahnya, placeholder tidak mengulang
                                kalimat yang sama (putaran 206). */
                             placeholder="Port number"
                             /* Kapasitas belum diatur: backend
                                menolak splitter ini termasuk tanpa
                                port, jadi isian manualnya mati
                                beralasan di hint Field, bukan
                                kontrol yang tidak mengubah hasil
                                (putaran 272). */
                             disabled={!splitterId || splitterCapacityUnset} {...register("splitter_port")} />
                    </>
                  )}
                </Field>
                <Field label="Download speed" required
                       error={noDown ? undefined : formState.errors.download_speed_profile_id?.message ?? profileErrorText("download")}
                       hint={noDown ? "No download profiles for this OLT yet. Create a profile in Settings, Speed Profile." : downUnpushedOnly ? "A download profile exists but has not been pushed to the OLT yet. Push the profile in Settings, Speed Profile." : undefined}>
                  <select className={input} disabled={noDown} {...register("download_speed_profile_id")}>
                    <option value="">{noDown ? "No download profiles yet" : "Select download profile…"}</option>
                    {savedOpt(values.download_speed_profile_id, downProfiles.some((sp) => String(sp.id) === values.download_speed_profile_id), savedLabel("Profile", values.download_speed_profile_id, profiles.isPending))}
                    {downProfiles.map(speedOption)}
                  </select>
                  <PresetTag show={isFromPreset("download_speed_profile_id")} />
                </Field>
                <Field label="Upload speed" required
                       error={noUp ? undefined : formState.errors.upload_speed_profile_id?.message ?? profileErrorText("upload")}
                       hint={noUp ? "No upload profiles for this OLT yet. Create a profile in Settings, Speed Profile." : upUnpushedOnly ? "An upload profile exists but has not been pushed to the OLT yet. Push the profile in Settings, Speed Profile." : undefined}>
                  <select className={input} disabled={noUp} {...register("upload_speed_profile_id")}>
                    <option value="">{noUp ? "No upload profiles yet" : "Select upload profile…"}</option>
                    {savedOpt(values.upload_speed_profile_id, upProfiles.some((sp) => String(sp.id) === values.upload_speed_profile_id), savedLabel("Profile", values.upload_speed_profile_id, profiles.isPending))}
                    {upProfiles.map(speedOption)}
                  </select>
                  <PresetTag show={isFromPreset("upload_speed_profile_id")} />
                </Field>
              </div>
            </Card>

            <Card>
              <SectionHeader title="Customer" description="Name and ONU ownership" />
              <div className={`mt-4 ${formGrid2}`}>
                <Field label="Customer Name" required error={formState.errors.customer_name?.message}
                       hint={[...values.customer_name].length > 100 ? "The device name uses the first 100 characters of this name." : undefined}>
                  {/* Placeholder contoh seperti isian nama lain
                      di aplikasi (Nama preset baru di kartu
                      Koneksi, username User Management):
                      isian pelanggan ini satu-satunya kelompok
                      isian formulir tanpa petunjuk isi
                      (putaran 156). ID pelanggan dan ID
                      eksternal tetap tanpa contoh karena
                      formatnya bebas ditentukan operator. */}
                  <input className={input} autoComplete="off" placeholder="Example: Mr. Andi Saputra" {...register("customer_name")} />
                </Field>
                {/* ID mono seperti isian ID eksternal drawer
                    Splitters/Zone dan tampilan ID eksternal Detail
                    ONU; Kontak inputMode tel supaya papan ketik
                    ponsel membuka pad telepon untuk nomor HP/WA
                    (putaran 152). */}
                <Field label="Customer ID" required error={formState.errors.customer_id?.message ?? customerIdError}>
                  <input className={monoInput} autoComplete="off" spellCheck={false} {...register("customer_id")} />
                </Field>
                <Field label="Contact (Phone/WA)" error={formState.errors.contact?.message}><input className={input} autoComplete="off" inputMode="tel" placeholder="Example: 0812-3456-7890" {...register("contact")} /></Field>
                <Field label="ONU external ID" error={formState.errors.external_id?.message}><input className={monoInput} autoComplete="off" spellCheck={false} {...register("external_id")} /></Field>
                {/* Alamat selebar baris: nilai alamat pelanggan
                    panjang (token berunderscore hasil parse
                    description) terpotong pandangannya di isian
                    setengah lebar dan operator harus menggulir isi
                    isian untuk memeriksanya; baris penuh memberi
                    ruang baca utuh. Urutan isian pendek (Kontak,
                    ID eksternal) berpasangan di baris sebelumnya
                    supaya tidak ada sel grid kosong (putaran 108). */}
                {/* Alamat sampai 500 karakter tidak terbaca utuh di
                    isian satu baris walau selebar baris: textarea
                    tiga baris setoken textareaInput, pola Address
                    modal lokasi putaran 253 (putaran 254). */}
                <Field label="Address" className="sm:col-span-2" error={formState.errors.address?.message}><textarea className={textareaInput} rows={3} maxLength={500} autoComplete="off" placeholder="Example: Dusun Krajan, RT 02/RW 03" {...register("address")} /></Field>
              </div>
              {/* Pasangan koordinat satu grup berlegend: label grup
                  polos lama sekelas label isian sehingga hierarki
                  grup dan isian tidak terbaca pembaca layar. */}
              {/* Tanpa mt ekstra: isian terakhir grid di atas sudah
                  membawa mb-3.5 ritme antar isian, jadi grup ini
                  berjarak 14px seperti FieldGroup OLT drawer Users;
                  mt-2 lama menjadikannya 22px, satu-satunya
                  FieldGroup bermargin atas ekstra (putaran 172). */}
              <FieldGroup label="Coordinates">
                <div className={formGrid2}>
                  {/* Sunting manual membatalkan nota GPS: nota
                      "terisi dari GPS" tidak boleh menilai
                      koordinat yang sudah diganti tangan
                      (putaran 132). setValue dari GPS tidak
                      memicu onChange register ini. */}
                  <Field label="Latitude" error={formState.errors.latitude?.message}><input className={monoInput} inputMode="decimal" placeholder="Example: -6.200000" {...register("latitude", { onChange: () => setGpsNote(null) })} /></Field>
                  <Field label="Longitude" error={formState.errors.longitude?.message}><input className={monoInput} inputMode="decimal" placeholder="Example: 106.816660" {...register("longitude", { onChange: () => setGpsNote(null) })} /></Field>
                </div>
                {/* Tombol GPS di dalam grupnya: di luar grup distance-nya
                    ke isian koordinat 28px (mb-3.5 isian + mb-3.5
                    grup bertumpuk), dua kali jarak tombol Simpan
                    sebagai preset ke isiannya (14px) padahal keduanya
                    tombol aksi isian di atasnya; di dalam grup distance-nya
                    14px yang sama dan tinggi kartu tidak berubah
                    (putaran 226). */}
                <Button disabled={gpsBusy} busy={gpsBusy} onClick={() => {
                  /* Percobaan GPS baru membatalkan nota percobaan
                     sebelumnya selagi lokasi dicari (putaran 132). */
                  setGpsNote(null);
                  if (!navigator.geolocation) {
                    setGpsNote({ text: "GPS is not available on this device. Enter coordinates manually.", warn: true });
                    return;
                  }
                  setGpsBusy(true);
                  navigator.geolocation.getCurrentPosition(
                    (pos) => {
                      setGpsBusy(false);
                      /* GPS ditulis 6 desimal, presisi yang
                         benar-benar tersimpan di Numeric(9,6)
                         (putaran 272). */
                      setValue("latitude", String(Number(pos.coords.latitude.toFixed(6))), { shouldDirty: true, shouldValidate: true });
                      setValue("longitude", String(Number(pos.coords.longitude.toFixed(6))), { shouldDirty: true, shouldValidate: true });
                      setGpsNote({ text: "Coordinates filled in from this device's GPS.", warn: false });
                    },
                    () => {
                      setGpsBusy(false);
                      setGpsNote({ text: "Location cannot be read. Allow location access or enter coordinates manually.", warn: true });
                    },
                  );
                }}>
                  {gpsBusy ? "Finding location…" : "Use GPS"}
                </Button>
                {/* Nota status GPS di bawah tombolnya: mt-1.5 setoken
                    nota preset di atas (putaran 174). */}
                {gpsNote && <p className={`mt-1.5 text-sm ${gpsNote.warn ? "text-down" : "text-muted"}`} role={gpsNote.warn ? "alert" : "status"}>{gpsNote.text}</p>}
              </FieldGroup>
            </Card>
          </div>

          <Card className="lg:sticky lg:top-20">
            <SectionHeader title="Summary" />
            {/* mt-4 seperti daftar Dashboard (putaran 166):
                jarak judul ke daftar 16px di semua kartu
                berdaftar, baris py-3.5 pitch 46px setoken
                Ringkasan network Dashboard. */}
            <dl className={divideList}>
              {sumRow("Serial Number", <span className={monoStrong}>{onu.serial_number}</span>)}
              {/* Nama OLT sans seperti kolom OLT Configured, hanya
                  label PON mono utuh sebaris. */}
              {sumRow("OLT / PON", (
                <MetaSegments className="justify-end" segments={[
                  /* Nama OLT boleh duplikat di backend: host
                     ikut tampil bila nama ini dipakai OLT lain
                     supaya ringkasan tidak ambigu (putaran 272). */
                  (olts.data ?? []).filter((o) => o.name === onu.olt_name).length > 1 && targetOlt
                    ? `${onu.olt_name} · ${targetOlt.host}` : onu.olt_name,
                  <span className={monoNowrap}>{ponLabel(onu.slot, onu.port)}</span>,
                ]} />
              ))}
              {sumRow("ONU Type", typeName)}
              {/* Mono hanya untuk nilai terisi (angka VLAN dan speed):
                  "Belum diisi" adalah prosa keadaan kosong dan harus
                  tampil sama seperti baris kosong lain di Ringkasan,
                  bukan mono di tiga baris dan sans di sisanya. */}
              {sumRow("VLAN", vlanSegs ? (
                <MetaSegments className="justify-end" segments={vlanSegs} />
              ) : EMPTY)}
              {/* Download dan upload baris sendiri: satu baris gabungan
                  membungkus dua baris rata kanan yang compang-camping
                  di kartu Ringkasan 340px. */}
              {sumRow("Download speed", downSegs ? <MetaSegments className="justify-end" segments={downSegs} /> : EMPTY)}
              {sumRow("Upload speed", upSegs ? <MetaSegments className="justify-end" segments={upSegs} /> : EMPTY)}
              {sumRow("Mode", (
                <MetaSegments className="justify-end" segments={[
                  modeText,
                  ...(wanText ? [wanText] : []),
                ]} />
              ))}
              {sumRow("Zone / Splitter", locationSegs.length > 0 ? <MetaSegments className="justify-end" segments={locationSegs} /> : EMPTY)}
              {sumRow("Customer Name", values.customer_name || EMPTY)}
              {sumRow("Customer ID", values.customer_id.trim()
                ? <span className={monoStrong}>{values.customer_id.trim()}</span> : EMPTY)}
            </dl>
            {/* Di bawah lg memakai bar aksi lengket di bawah, jadi tombol
                di kartu Ringkasan hanya tampil mulai lg supaya aksi utama
                tidak dobel saat guliran mencapai akhir formulir. */}
            {jobFailed ? (
              <Button type="button" variant="fiber" data-authorize-resync className="mt-4 w-full max-lg:hidden" disabled={oltInactive || resync.isPending || jobBusy} busy={resync.isPending}
                      onClick={() => resync.mutate()}>
                {resync.isPending ? "Sending resync…" : "Resync (fix the failed row)"}
              </Button>
            ) : (
              <>
                <Button type="submit" variant="fiber" className="mt-4 w-full max-lg:hidden" busy={jobBusy} disabled={oltInactive || refsPending || refsFailedRequired || refsInvalidBlocked || emptyRequiredBlocked || customerIdTaken || portBlocked} aria-label={submitBlockedLabel}>
                  {jobBusy ? "Sending to OLT…" : "Save and authorize"}
                </Button>
                {refsBlockNote && <div className="mt-4 max-lg:hidden">{refsBlockNote}</div>}
              </>
            )}
            <Button className="mt-2 w-full max-lg:hidden" onClick={() => { if (formState.isDirty) setConfirmCancel(true); else navigate("/unconfigured"); }}>Cancel</Button>
            {/* Umpan balik kirim desktop di kartu lengket ini, tepat
                di bawah tombol pemicunya; salinan mobile ada di bar
                aksi lengket. */}
            {submitFeedback && <div className="mt-4 max-lg:hidden">{submitFeedback}</div>}
            <p className={`mt-4 ${mutedTextXs}`}>
              After saving, the ONU moves to the Configured list and the configuration is sent to the OLT as a job.
            </p>
            {/* Penjelasan pemulihan job gagal tinggal di kartu ini
                (kedua lebar): tombol Sinkron ulangnya ada di kartu
                ini (desktop) dan bar lengket tepat di bawah kartu
                ini (mobile), jadi sebabnya terbaca di tempat yang
                sama dengan aksinya. */}
            {jobFailed && (
              <p className={`mt-4 ${mutedText}`} role="status">
                This failed ONU row already exists in the database, so sending the same authorization
                will be rejected as a duplicate serial number. Use Resync to re-authorize
                the failed row, or delete the row first if you want to start over.
              </p>
            )}
          </Card>
        </div>

        {/* Di bawah lg: bar aksi lengket di atas bottom bar (tombol
            Ringkasan tetap ada di akhir form). Mulai lg memakai tombol
            di kartu Ringkasan. Umpan balik kirim mobile tampil di
            dalam bar ini, di atas tombol pemicunya, supaya galat
            terbaca walau operator mengirim dari tengah formulir;
            penjelasan pemulihan job gagal ada di kartu Ringkasan
            tepat di atas bar ini. */}
        <div className="mt-4 hidden flex-col gap-3 max-lg:sticky max-lg:bottom-[calc(4rem+env(safe-area-inset-bottom))] max-lg:z-30 max-lg:-mx-5 max-lg:flex max-lg:border-t max-lg:bg-app max-lg:px-5 max-lg:py-3 sm:max-lg:-mx-8 sm:max-lg:px-8">
          {submitFeedback}
          {!jobFailed && refsBlockNote}
          <div className="flex gap-2">
          <Button className="max-lg:flex-1" onClick={() => { if (formState.isDirty) setConfirmCancel(true); else navigate("/unconfigured"); }}>Cancel</Button>
          {jobFailed ? (
            <Button type="button" variant="fiber" data-authorize-resync className="max-lg:flex-1" disabled={oltInactive || resync.isPending || jobBusy} busy={resync.isPending}
                    onClick={() => resync.mutate()}>
              {/* Label pendek di bar mobile: setengah lebar 390px tidak
                  muat label panjang yang tidak boleh membungkus; maksudnya
                  dijelaskan paragraf pemulihan di atas bar ini. */}
              {resync.isPending ? "Sending…" : "Resync"}
            </Button>
          ) : (
            <Button type="submit" variant="fiber" className="max-lg:flex-1" busy={jobBusy} disabled={oltInactive || refsPending || refsFailedRequired || refsInvalidBlocked || emptyRequiredBlocked || customerIdTaken || portBlocked} aria-label={submitBlockedLabel}>
              {jobBusy ? "Sending to OLT…" : "Save and authorize"}
            </Button>
          )}
          </div>
        </div>
      </form>
      {/* Batal membuang seluruh isian: formulir kotor meminta
          konfirmasi dulu, formulir bersih langsung kembali. */}
      {confirmCancel && (
        <Confirm
          title="Discard authorization entries?"
          body="The form entries have not been saved and will be lost. The ONU will remain in the Unconfigured list."
          action="Discard entries"
          onConfirm={() => navigate("/unconfigured")}
          onClose={() => setConfirmCancel(false)}
        />
      )}
    </>
  );
}
