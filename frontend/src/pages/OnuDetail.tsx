/** Detail ONU — PRD 3.4.6. Komposisi tipis (Tahap 2A): data/state/job/modal
 *  tinggal di halaman ini; tiap section dirender sub-komponen di
 *  `components/onu/detail/` (Header, Service, Diagnostics, Optical, Hardware).
 *  Isi, urutan, dan perilaku tidak berubah dari satu halaman sebelumnya.
 *
 *  Tata letak mengikuti mock pemilik `onu-detail-mock.html` (grid label rata-kanan bold /
 *  nilai): bagian atas BLOK `Status Device` full-width (grid metrik optik 3 sel +
 *  kartu telemetri 5 baris) → dua kolom `Identitas` | `Network & Services`
 *  (`lg:col-span-6`) → section `Diagnostik` gaya mock (judul + sub di kolom 140px, tombol
 *  operasi kiri-kanan judul, + panel LIVE realtime saat LIVE aktif) → section
 *  `Traffic & Histori Signal` (dua kartu grafik + toggle rentang) → tabel Profil
 *  Speed → Port Ethernet → WiFi →
 *  Layanan (VoIP/IPTV/CATV) → Aksi siklus hidup → Log aksi.
 *
 *  Label baris mengikuti TABEL RENAME pemilik (Bahasa Indonesia: `ONU Type`,
 *  `Configuration preset`, `VLAN terpasang`, `Mode ONU`, `Setup WAN`, ...); akronim teknis
 *  (OLT/ONU/SN/PPPoE/TR069/VLAN/WiFi/IP) tetap. Kredensial PPPoE DUA baris terpisah
 *  (`Username PPPoE` / `Password PPPoE`); password mask default `**********` dengan
 *  satu tombol mata.
 *
 *  Penyesuaian pemilik terhadap desain acuan (sengaja TIDAK diikuti):
 *  - Shelf/Board, Slot, Port, GPON channel, Tx ONU, temperature, tegangan, MAC TIDAK ditampilkan
 *    (dijaga `tests/onu-detail.check.mjs`: field dan label baris itu tidak boleh
 *    dirender). Audit §5C (2026-11-30) sempat meminta Tx ONU, Temperature, dan Voltase
 *    masuk grid metrik optik, tetapi permintaan itu TIDAK dijalankan karena
 *    bertentangan dengan keputusan pemilik yang dijaga tes tersebut — grid optik
 *    hanya berisi metrik yang diizinkan (RX ONU, OLT RX, Distance cable);
 *  - Rx null = "LOS", tidak pernah digambar sebagai angka (mis. −30) yang tidak dibaca;
 *  - kolom identitas yang memang kosong ditulis `None` miring seperti acuan; baris
 *    spesifikasi koneksi memakai `Inactive`/"—" sesuai aturan pemilik;
 *  - baris kredensial PPPoE hanya muncul saat `wan_mode === "pppoe"`; username tampil apa
 *    adanya dari backend dan password selalu mask default (buka lewat tombol mata; tanpa
 *    nilai dari backend: `Managers only`);
 *  - `Pps`/`Avg size` di panel LIVE = "—": kontrak counter backend hanya octet, tidak ada
 *    counter paket. Tidak ada OID/CLI baru yang ditambahkan ke device untuk ini;
 *  - kartu `Traffic history` menggambar sampel bps yang BENAR-BENAR tersimpan di DB
 *    (`onu_traffic_history`, diisi job worker `sample_onu_traffic` tiap 5 menit lewat
 *    SNMP); titik tanpa laju (sampel pertama/wrap/sampler berhenti) memutus garis, tidak
 *    pernah digambar nol, dan pesan kosong hanya muncul kalau sampelnya memang belum ada;
 *  - panel `TR-069` (khusus manajer) memakai GenieACS nyata: profil didorong
 *    sebagai job CLI, aksi ACS sebagai job NBI; tanpa data karangan.
 *
 *  Warna memakai token Nexfiber sendiri (`bg-surface`, `text-fiber`, dst.), bukan palet/CDN
 *  desain acuan, dan tidak ada data contoh dari desain yang disalin: semua nilai dari API.
 *
 *  Satu markup untuk desktop & mobile: kartu dua kolom menumpuk di bawah `lg`, label baris
 *  pindah ke atas di bawah `sm`, tabel dibungkus `overflow-x-auto`, toolbar `flex-wrap`.
 *
 *  Komponen bersama dipakai apa adanya (tidak diubah): Confirm/Drawer/TableCard/Field dari
 *  components/crud.tsx, Panel dari components/data.tsx, kapsul StatusBadge dari
 *  components/ui/StatusBadge.tsx. Bucket signal
 *  tidak pernah dihitung ulang di halaman ini.
 *
 *  Semua aksi ke device = job: tombol hanya membuat job lalu menunggu statusnya. TANPA
 *  optimistic update (AGENTS.md).
 */

import { Tag } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import type { ModalOnu, OnuModalState } from "../components/onu/modals/OnuActionModals";
/** Modal aksi dimuat malas: satu komponen ini menarik ~10 file modal
 *  (BasicModals, ConfirmActionModal, Eth/WifiPortModal, LocationModal,
 *  MoveModal, OnuModeModal, ServiceModals, ModalShell) — tidak dibutuhkan
 *  saat halaman pertama dibuka. Tetap di-mount selalu (dibungkus Suspense
 *  fallback null): komponennya mengembalikan null saat `state` null, jadi
 *  tidak ada yang terlihat berubah; chunk tiba paralel sesaat setelah halaman
 *  mount, dan saat pengguna membuka modal pertama kodenya sudah ada. */
const OnuActionModals = lazy(() =>
  import("../components/onu/modals/OnuActionModals").then((m) => ({ default: m.OnuActionModals })));
import { BackLink, ErrorPage, NoticeBanner, NotFoundPage, StaleBanner, fmtAgo, fmtDateTime, oltDisplayName, oltDownAdjective, validRxDbm, pluralUnit, vlanOptionLabel, kindIs, onuStatusIs } from "../components/data";
import { OnuDetailSkeleton } from "../components/onu/detail/OnuDetailSkeleton";

/** Sampel sah terakhir dari history signal yang sudah dimuat halaman:
 *  subteks kotak Rx saat nilai kini kosong (strip tetap nilai utama). */
function lastSignalSample(
  points: SignalPoint[] | undefined,
  field: "rx_power_dbm" | "olt_rx_power_dbm",
): { value: number; at: string } | null {
  const p = [...(points ?? [])].reverse().find((pt) => validRxDbm(pt[field]));
  return p ? { value: p[field] as number, at: p.sampled_at } : null;
}
import {
  api, apiList, ApiError, listTruncation, qs, type OnuLog, type OnuType, type SignalPoint,
  type TrafficHistoryPoint, type Vlan,
} from "../lib/api";
import { FilterStateNote, JobTrace, mutedText, touchH } from "../components/crud";
import { ModalError, ModalShell, Row, Select } from "../components/onu/modals/ModalShell";
import { Button } from "../components/ui/button";
import { useToast } from "../components/ui/Toast";
import { useAuth } from "../lib/auth";
import { canonicalIdParam } from "../lib/pagination";
import { withinCodePoints } from "../lib/formSchemas";
import type { OnuConfigOptions } from "../lib/onuActions";
import { useJob, jobIsDone, jobStatusIs } from "../lib/jobs";
import type { TrafficPoint } from "../lib/traffic";
import {
  attachedVlanNumbers, oltInactiveReason, oltUnreachable, serviceIndexRecorded, serviceVlans, LIVE_POLL_MS, type DetailWithVlans,
} from "../components/onu/detail/shared";
import { OnuHeaderCard, OnuIdentityCard } from "../components/onu/detail/OnuHeaderCard";
import { OnuServiceCard, OnuSpeedProfileCard } from "../components/onu/detail/OnuServiceCard";
import { Tr069ProfileModal } from "../components/onu/detail/OnuTr069Card";
import {
  DIAG_LABEL, OnuActionsCard, OnuDiagnosticsPanel, type DiagView,
} from "../components/onu/detail/OnuDiagnosticsPanel";
import { OnuOpticalCard, type RangeKey } from "../components/onu/detail/OnuOpticalCard";
import { OnuExtraServicesCard, OnuHardwareCard } from "../components/onu/detail/OnuHardwareCard";

/** Interval auto-refresh detail ONU dari database saat LIVE aktif. */
const LIVE_MS = 15_000;

/** LIVE mati sendiri setelah ini supaya tab yang ditinggal terbuka tidak memolling OLT terus. */
const LIVE_MAX_MS = 10 * 60_000;
/** Titik grafik yang disimpan (10 menit @1s = 600, sejajar LIVE_MAX_MS). */
const TRAFFIC_KEEP = 600;


/** LIVE realtime: polling GET /api/onus/{serial}/live tiap LIVE_POLL_MS.
 *  Satu panggilan mengembalikan laju download/upload yang dihitung backend
 *  dari sampel LIVE sebelumnya (hanya traffic sejak 2026-12-03; panggilan
 *  pertama backend membaca counter dua kali supaya laju langsung ada).
 *
 *  - berhenti total saat `enabled` false dan saat unmount; hasil fetch yang
 *    datang terlambat diabaikan lewat flag `alive`;
 *  - dijeda saat tab tidak terlihat dan saat `paused` (titik sesi dipertahankan);
 *  - laju null (counter reset) tidak digambar sebagai titik;
 *  - backend mengoalesensi bacaan dalam jendela 1 seconds: sampel yang sama
 *    bisa kembali dengan `sampled_at` yang sama, jadi titik hanya ditambah
 *    bila `sampled_at` maju — menggambar sampel yang sama dua kali akan
 *    mengarang kadens yang tidak pernah diukur;
 *  - galat polling tampil sebagai pesan, titik yang sudah terkumpul tetap
 *    digambar (sesi tidak dikosongkan oleh satu kegagalan).
 */
type LiveSample = {
  sampled_at: string;
  download_bps: number | null; upload_bps: number | null;
};

function useLiveSample(serial: string, enabled: boolean, paused: boolean) {
  const [points, setPoints] = useState<TrafficPoint[]>([]);
    const [error, setError] = useState<string | null>(null);
  const inFlight = useRef(false);
  const lastSerial = useRef(serial);

  useEffect(() => {
    if (lastSerial.current !== serial) {
      lastSerial.current = serial;
      setPoints([]); setError(null);
    }
    if (!enabled) {
      setPoints([]); setError(null);
      return;
    }
    if (paused) return;
    let alive = true;
    const tick = async () => {
      if (document.hidden || inFlight.current) return;
      inFlight.current = true;
      try {
        const s = await api<LiveSample>(`/api/onus/${serial}/live`);
        if (!alive) return;
        const t = Date.parse(s.sampled_at);
        if (!Number.isFinite(t) || t <= 0) {
          // Cap waktu tidak sah: sampel dilewati, bukan diganti jam
          // browser. Mengarang waktu sampel memalsukan sumbu grafik.
          setError("Invalid LIVE sample timestamp; sample skipped.");
          return;
        }
        setError(null);
        const down = s.download_bps;
        const up = s.upload_bps;
        if (down !== null && up !== null) {
          setPoints((p) => (p.length && t <= p[p.length - 1].t
            ? p
            : [...p, { t, inMbps: down / 1e6, outMbps: up / 1e6 }].slice(-TRAFFIC_KEEP)));
        }
      } catch (e) {
        if (!alive) return;
        setError(e instanceof Error ? e.message : "Failed to read LIVE samples");
      } finally {
        inFlight.current = false;
      }
    };
    void tick();
    const id = setInterval(() => void tick(), LIVE_POLL_MS);
    return () => {
      alive = false;
      clearInterval(id);
    };
  }, [serial, enabled, paused]);

  return { points, error };
}

/** Param URL `/onu/:id` boleh berupa **ID numerik** (tautan dari Detail OLT) atau serial
 *  number (tautan dari Configured/Form Otorisasi). Detail diambil lewat endpoint yang sesuai;
 *  seluruh operasi per-ONU tetap memakai `d.serial_number` dari respons, bukan nilai URL —
 *  jadi tidak ada tebakan bahwa angka di URL sama dengan serial.
 *
 *  Kontrak yang dipakai untuk bentuk numerik: `GET /api/onus/by-id/{onu_id}` -> OnuDetail
 *  (dimiliki track backend resolver). Selama endpoint itu belum ada, bentuk numerik gagal
 *  dengan pesan API apa adanya — tidak ada fallback yang menebak serial dari ID. */
const isNumericId = (v: string) => /^\d+$/.test(v);
const detailPath = (param: string) =>
  isNumericId(param) ? `/api/onus/by-id/${param}` : `/api/onus/${encodeURIComponent(param)}`;

/** Change primary VLAN (onu.vlan_id) lewat job set_onu_vlan — endpoint ini sebelumnya
 *  tidak punya UI sama sekali, hanya bisa dipanggil lewat API langsung. */
function PrimaryVlanModal({ onuId, serial, oltId, currentVlanId, oltInactive: oltIsInactive, onClose, onDone }: {
  onuId: number; serial: string; oltId: number; currentVlanId: number | null;
  /** OLT nonaktif menolak job set_onu_vlan 409 (putaran 282). */
  oltInactive?: boolean;
  onClose: () => void; onDone: (msg: string) => void;
}) {
  /* Baseline VLAN primer dibekukan saat modal dibuka
     (putaran 287): dirty lama membandingkan pilihan
     melawan currentVlanId hidup, sehingga perubahan latar
     mengubah pilihan diam menjadi dirty dan Save bisa
     mengembalikan VLAN baru ke nilai lama tanpa pilihan
     ulang operator. */
  const [baseCurrentVlanId] = useState(() => currentVlanId);
  const [selected, setSelected] = useState(baseCurrentVlanId != null ? String(baseCurrentVlanId) : "");
  const [jobId, setJobId] = useState<number | null>(null);
  const vlans = useQuery({
    queryKey: ["vlans", oltId],
    queryFn: () => apiList<Vlan>(`/api/vlans${qs({ olt_id: oltId })}`),
    /* Penilaian basi/egress di bawah hanya hidup bila
       daftarnya menyegar selagi modal terbuka (putaran 291). */
    refetchInterval: 15_000,
  });
  /* Putusan egress backend per nomor dari config-options
     (`has_egress`, putaran 280): gerbang set_onu_vlan menilai
     persis ini (mengecualikan ONU ini sendiri), jadi VLAN
     has_egress=false pasti ditolak sesudah Simpan. Kunci query
     sama dengan useOnuAction supaya cache-nya berbagi. */
  const configOptions = useQuery({
    queryKey: ["onu", onuId, "config-options"],
    queryFn: () => api<OnuConfigOptions>(`/api/onus/${onuId}/config-options`),
    refetchInterval: 15_000,
  });
  const egressByNumber = new Map((configOptions.data?.vlans ?? []).map((v) => [v.number, v.has_egress]));
  const save = useMutation({
    mutationFn: () => api<{ job_id: number }>(`/api/onus/${serial}/vlan`, {
      method: "POST", json: { vlan_id: Number(selected) },
    }),
    // Seperti modal aksi job lainnya: jangan tutup saat job dibuat, tampilkan
    // status job dulu; catatan halaman baru diisi saat dialog status ditutup.
    onSuccess: (r) => { setJobId(r.job_id); },
  });
  // Pemilih VLAN hanya menawarkan VLAN layanan aktif: baris
  // nonaktif adalah VLAN yang gagal ter-push ke OLT, dan VLAN
  // management ditolak backend sebagai VLAN primer pelanggan
  // (_reject_management_vlan) — keduanya lama ditawarkan lalu
  // ditolak sesudah Simpan (putaran 269).
  /* Baris efektif per nomor dulu (baris OLT menang atas
     global bernomor sama, cerminan effective_vlan_by_number
     backend): nomor yang baris OLT-nya management tidak
     boleh ditawarkan dari baris global layanannya, dan dua
     baris bernomor sama tidak tampil sebagai pilihan ganda
     (putaran 271). */
  const effectiveRows = [...(vlans.data?.items ?? [])
    .filter((v) => v.olt_id === oltId || v.olt_id == null)
    .reduce((m, v) => {
      const cur = m.get(v.vlan_id);
      if (!cur || (v.olt_id !== null && cur.olt_id == null)) m.set(v.vlan_id, v);
      return m;
    }, new Map<number, Vlan>()).values()];
  const rows = effectiveRows.filter((v) => v.is_active && !kindIs(v.type, "management"));
  /* VLAN primer tersimpan yang tidak lagi layak (nonaktif,
     management, atau terhapus) tidak boleh tampil sebagai
     "Select VLAN…" sementara nilainya tetap terpilih:
     opsi cadangan menampilkannya dan Simpan mati sampai
     VLAN layanan aktif dipilih (pola modal tipe ONU). */
  /* Basi hanya dinilai sesudah daftar benar-benar tiba:
     daftar yang gagal dimuat membuat rows kosong dan
     bentuk lama menuduh VLAN tersimpan tidak tersedia
     padahal daftarnya saja yang tidak terbaca
     (putaran 281). */
  const selectedStale = !!vlans.data && !vlans.data.truncated && selected !== "" && !rows.some((v) => String(v.id) === selected);
  /* VLAN terpilih yang has_egress-nya false pasti ditolak
     gerbang set_onu_vlan backend: tahan Simpan beralasan dan
     matikan opsinya. VLAN primer yang sedang berlaku tidak
     dimatikan (nilai tersimpan yang ditampilkan; Simpan ke
     nilai yang sama sudah mati oleh dirty). Egress belum
     terbaca (config-options pending/gagal) tidak menggerbangi:
     penanda uplink lama tetap tampil dan backend tetap
     otoritatif (putaran 280). */
  const noEgress = (v: Vlan) => egressByNumber.get(v.vlan_id) === false && v.id !== baseCurrentVlanId;
  const selectedRow = rows.find((v) => String(v.id) === selected);
  const selectedNoEgress = selectedRow !== undefined && noEgress(selectedRow);
  if (jobId !== null) {
    return (
      <ModalShell title={`Primary VLAN change job #${jobId}`} icon={<Tag size={16} aria-hidden />}
                  onClose={() => { onDone(`Primary VLAN change job #${jobId} created.`); onClose(); }}
                  closeLabel="Close">
        <JobTrace jobId={jobId} />
      </ModalShell>
    );
  }
  const dirty = selected !== (baseCurrentVlanId != null ? String(baseCurrentVlanId) : "");
  /* Konflik suntingan bersamaan (putaran 291, pola modal
     kecil lain): VLAN primer tersimpan berubah di server
     sejak modal dibuka dan pilihan operator berbeda dari
     nilai baru itu. */
  const conflict = dirty && currentVlanId !== baseCurrentVlanId && String(currentVlanId ?? "") !== selected;
  return (
    <ModalShell title="Change primary VLAN" icon={<Tag size={16} aria-hidden />} onClose={onClose} action="Save"
                busy={save.isPending} error={save.error?.message ?? null} dirty={dirty}
                disabled={oltIsInactive || !selected || Number(selected) === baseCurrentVlanId || vlans.isPending || selectedStale || selectedNoEgress}
                /* Sebab kaki hanya penahan yang belum tampil di
                   mana pun (putaran 593, pola modal ONU putaran
                   591): memuat dan gagal tampil sebagai nota
                   isian, VLAN basi dan tanpa uplink sebagai
                   galat isiannya, daftar kosong sebagai teks
                   kosongnya. Yang tinggal di kaki OLT nonaktif
                   dan belum memilih VLAN selagi pilihan ada.
                   Penahan Save tetap rantai penuh. */
                disabledReason={oltIsInactive ? "The OLT is inactive. Enable the OLT before running device actions."
                  : !selected && !vlans.isPending && !vlans.isError && (rows.length > 0 || vlans.data?.truncated) ? "Select a VLAN first." : undefined}
                onSubmit={() => save.mutate()}>
      {conflict && (
        <NoticeBanner tone="warn" role="status" className="mb-4">
          This ONU changed on the server while you were editing. Saving will overwrite that change with the values below.
        </NoticeBanner>
      )}
      <Row label="VLAN" error={selectedStale ? "The saved primary VLAN is inactive, a management VLAN, or deleted. Choose an active service VLAN." : selectedNoEgress ? `VLAN ${selectedRow?.vlan_id} has no uplink port on this OLT yet. Set its uplink port in the OLT Detail VLAN tab first.` : undefined}>
        {/* Select tetap setinggi field selama daftar VLAN dimuat
            atau gagal: teks pendek lama menyusutkan modal lalu
            melompat saat pilihan tiba (putaran 125). */}
        {/* Nota keadaan daftar dan penjelasan daftar kosong
            terhubung ke select-nya (putaran 205, pola F204-4):
            select mati atau tanpa pilihan sebelumnya hanya
            dijelaskan paragraf lepas di bawahnya. */}
        <Select value={selected} onChange={setSelected} label="VLAN" placeholder="Select VLAN…" mono autoFocus disabled={vlans.isPending || vlans.isError}
                ariaDescribedBy={vlans.isPending || vlans.isError || vlans.data?.truncated ? "onu-vlan-note" : rows.length === 0 ? "onu-vlan-empty" : undefined}>
          {selectedStale && (
            <option value={selected}>VLAN {vlans.data?.items.find((v) => String(v.id) === selected)?.vlan_id ?? selected} (saved, no longer available)</option>
          )}
          {rows.map((v) => (
            /* VLAN has_egress=false dimatikan beralasan (putusan
               backend, putaran 280). Bila egress belum terbaca,
               penanda lama putaran 269 tetap dipakai: VLAN tanpa
               port uplink belum tentu ditolak (egress bisa
               terbukti dari ONU lain), jadi tetap bisa dipilih. */
            <option key={v.id} value={v.id} disabled={noEgress(v)}>VLAN {vlanOptionLabel(v.vlan_id, v.name)}{noEgress(v) ? " · no uplink port on this OLT yet" : egressByNumber.get(v.vlan_id) === undefined && Object.keys(v.uplink_ports ?? {}).length === 0 ? " · no uplink port yet" : ""}</option>
          ))}
        </Select>
        <FilterStateNote id="onu-vlan-note" loading={vlans.isPending} error={vlans.isError ? "Failed to load the VLAN list." : null} onRetry={() => vlans.refetch()} retryBusy={vlans.isFetching} label="VLAN" truncated={listTruncation(vlans.data)} />
      </Row>
      {/* Daftar kosong harus jujur: pemilih tanpa pilihan dan Save
          mati tanpa penjelasan terlihat seperti popup rusak. */}
      {!vlans.isPending && !vlans.error && !vlans.data?.truncated && rows.length === 0 && (
        <p id="onu-vlan-empty" className={`mt-1.5 ${mutedText}`} role="status">
          No active service VLANs for this OLT yet. Enable a service VLAN in OLT Detail first.
        </p>
      )}
      {/* Galat muat popup memakai ModalError bersama seperti galat
          simpan ModalShell: salinan tangan lama tanpa role tidak
          diumumkan pembaca layar (putaran 115). Jalan coba lagi
          kini di FilterStateNote di bawah select, seperti modal
          pemilih lain (putaran 125). */}
      {vlans.error && <ModalError>{vlans.error.message}</ModalError>}
    </ModalShell>
  );
}

export function OnuDetail() {
  const { id: routeKey = "" } = useParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const { isManager } = useAuth();
  /** Rentang tiap kartu grafik = state lokal toggle (24 jam / 7 hari / 30 hari); memilih
   *  rentang di kartu Traffic tidak mengubah kartu Signal, begitu pula sebaliknya. Sumber
   *  data tetap endpoint histori/signal yang ada — rentang lain menampilkan apa adanya.
   *  Nilai awal dibaca dari query URL `?range` / `?srange` (deep-link), lalu ditulis balik
   *  saat toggle dipakai — state tetap lokal, URL hanya untuk membagikan tautan. */
  const [params, setParams] = useSearchParams();
  const rangeFromUrl = (key: string): RangeKey => {
    const v = params.get(key);
    return v === "48h" || v === "7d" || v === "30d" ? v : "24h";
  };
  /* Rentang grafik terkendali alamat (putaran 283): state
     lokal lama tidak pernah disinkronkan dari alamat saat
     navigasi antar-ONU, sehingga grafik bisa mengaku
     rentang lain dari URL. */
  const range = rangeFromUrl("range");
  const srange = rangeFromUrl("srange");
  const routeRef = useRef(routeKey);
  useEffect(() => { routeRef.current = routeKey; }, [routeKey]);
  /* Segmen alamat dikanonisasi seperti Detail OLT (putaran
     275): bentuk numerik dinilai canonicalIdParam sehingga
     "007" menjadi 7 dan id di atas bigint atau 0 menjadi
     tidak ditemukan tanpa permintaan yang pasti 422;
     bentuk serial dibatasi SerialPath backend (1..50
     karakter tanpa kontrol) sehingga serial raksasa tidak
     berakhir di ErrorPage yang coba-ulangnya tidak akan
     pernah berhasil. Parameter asing dibuang (whitelist
     range/srange, pola Detail OLT putaran 273): nilai tak
     dikenal atau bawaan 24h tidak boleh menetap di alamat
     sementara grafiknya menampilkan 24h (putaran 271). */
  const numericSegment = isNumericId(routeKey);
  const canonicalSegment = numericSegment ? canonicalIdParam(routeKey) : routeKey;
  /* Batas 50 SerialPath backend menghitung code point
     Python (putaran 283), bukan unit UTF-16 .length. */
  const segmentValid = numericSegment
    ? canonicalSegment !== ""
    : routeKey.length >= 1 && withinCodePoints(50)(routeKey) && !/[\u0000-\u001f\u007f]/.test(routeKey);
  useEffect(() => {
    if (!segmentValid) return;
    const next = new URLSearchParams();
    for (const key of ["range", "srange"] as const) {
      const v = params.get(key);
      if (v === "48h" || v === "7d" || v === "30d") next.set(key, v);
    }
    /* Panel TR-069 terbuka ikut whitelist (putaran 285):
       refresh dan tautan langsung lama selalu membukanya
       tertutup karena state-nya lokal. */
    if (params.get("panel") === "tr069") next.set("panel", "tr069");
    const search = next.toString();
    if (routeKey !== canonicalSegment || params.toString() !== search) {
      navigate(`/onu/${encodeURIComponent(canonicalSegment)}${search ? `?${search}` : ""}`, { replace: true });
    }
  }, [routeKey, canonicalSegment, segmentValid, params, navigate]);
  /** Tulis balik rentang ke URL (replace, tanpa entri history baru).
   *  Bawaan 24h ditulis sebagai ketiadaan parameter, bentuk
   *  kanonis yang sama dengan tab bawaan Detail OLT. */
  const pickRange = (key: "range" | "srange") => (v: RangeKey) => {
    setParams((p) => {
      const next = new URLSearchParams(p);
      if (v === "24h") next.delete(key); else next.set(key, v);
      return next;
    }, { replace: true });
  };
  /** Modal aksi ONU (kontrak `/api/onus/{id}/actions`), satu state untuk semua modal. */
  const [modal, setModal] = useState<OnuModalState | null>(null);
  // Panel TR-069 tinggal di kartu Status, tampil hanya sesudah tombolnya
  // diklik (perintah pemilik 2026-12-04). Keadaannya di alamat
  // ?panel=tr069 (putaran 285) supaya refresh dan tautan
  // langsung mempertahankan panel terbuka.
  const tr069Open = params.get("panel") === "tr069";
  const setTr069Open = (open: boolean) => {
    setParams((p) => {
      const next = new URLSearchParams(p);
      if (open) next.set("panel", "tr069"); else next.delete("panel");
      return next;
    }, { replace: true });
  };
  // Baris Profil TR-069 membuka popup pemilih profil (perintah pemilik 2026-12-04).
  const [tr069ProfileOpen, setTr069ProfileOpen] = useState(false);
  // Job profil TR-069 dari popup berjalan di latar belakang; panel
  // menontonnya (perintah pemilik 2026-12-04).
  const [tr069JobId, setTr069JobId] = useState<number | null>(null);
  const [vlanPrimerOpen, setVlanPrimerOpen] = useState(false);
  /* Nota hasil aksi satu pola dengan Configured/Unconfigured: kotak
     semibold, amber untuk peringatan, netral untuk sukses. Nota polos
     text-muted lama membuat galat dan sukses tampil sama. */
  const [note, setNoteState] = useState<{ text: string; warn: boolean } | null>(null);
  const setNote = (text: string, warn = false) => setNoteState(text ? { text, warn } : null);
  /** Panel output diagnostik: satu panel, isi = hasil job view yang terakhir diminta. */
  const [diagView, setDiagView] = useState<DiagView | null>(null);
  const [diagJobId, setDiagJobId] = useState<number | null>(null);
  /** View tombol yang sedang berjalan (penanda tombol aktif); null = tidak ada pembacaan. */
  const [diagRunView, setDiagRunView] = useState<DiagView | null>(null);
  /** Pesan khusus toolbar diagnostik (mis. penolakan 409), terpisah dari `note` aksi job. */
  const [diagMsg, setDiagMsg] = useState("");
  /** Waktu mulai pembacaan (ms epoch) untuk penghitung seconds; tetap sama saat job_id datang. */
  const [diagStart, setDiagStart] = useState<number | null>(null);
  const [diagSecs, setDiagSecs] = useState(0);
  const [live, setLive] = useState(false);
  const [livePaused, setLivePaused] = useState(false);
  /** Sampel Rx realtime popup LIVE: diambil dari pemuatan ulang detail tiap
   *  LIVE_MS selama LIVE aktif (data nyata yang sama dengan kartu Rx). */
  
  // Navigasi /onu/A -> /onu/B tanpa unmount: semua state sesi ONU lama harus dibuang,
  // kalau tidak chip IP, panel diagnostik, dan grafik LIVE milik A tampil di B.
  useEffect(() => {
    setLiveIpRead(null);
    setTr069ProfileOpen(false);
    setTr069JobId(null);
    setNote("");
    setDiagView(null);
    setDiagJobId(null);
    setDiagRunView(null);
    setDiagMsg("");
    setDiagStart(null);
    setDiagSecs(0);
    setLive(false);
    setLivePaused(false);
    setModal(null);
    setVlanPrimerOpen(false);
  }, [routeKey]);

  const onu = useQuery({
    queryKey: ["onu", canonicalSegment],
    queryFn: () => api<DetailWithVlans>(detailPath(canonicalSegment)),
    enabled: segmentValid,
    /* Banner konflik modal menilai data hidup (putaran 291,
       pola drawer putaran 289): tanpa penyegaran selagi modal
       terbuka, prop current modal membeku dan konflik
       suntingan bersamaan praktis tidak pernah menyala. */
    /* Panel TR-069 tertanam ikut menyegarkan detail: gerbang
       OLT nonaktif dan metode konfigurasi panel menilai prop
       d, yang tanpa penyegaran membeku selagi panel terbuka
       lama (putaran 295). */
    /* Popup diagnostik ikut menyegarkan detail (putaran 299):
       gerbang tombol diagnostik menilai prop d, yang tanpa
       penyegaran membeku selagi popup terbuka lama. */
    refetchInterval: live || modal !== null || vlanPrimerOpen || tr069ProfileOpen || tr069Open || diagView !== null ? LIVE_MS : false,
    // Jeda retry pendek: buka halaman sesudah restart deploy
    // (API mati belasan seconds) tidak boleh menahan skeleton
    // selama backoff bawaan 1-2 seconds berlapis; pulih secepat
    // API menjawab lagi. 404/403 tidak diulang.
    retry: (count, e) =>
      !(e instanceof ApiError && (e.status === 404 || e.status === 403)) && count < 3,
    retryDelay: (attempt) => Math.min(400 * 2 ** attempt, 2000),
  });
  /* Try Again yang berhasil melepas halaman galat atau banner
     basi dari DOM bersama tombol yang sedang terfokus, jadi
     fokus jatuh ke body tepat saat detailnya pulih (terbukti
     live desktop dan mobile putaran 497 dengan respons detail
     digagalkan lalu dipulihkan di browser uji: activeElement
     BODY di kedua jalur). Fokus pindah ke tombol Refresh from
     OLT, kontrol penyegaran yang sama yang selalu tampil
     sesudah detail termuat, ditunda satu frame sampai keadaan
     barunya terpasang dan tombolnya tidak lagi sibuk. Try
     Again yang gagal lagi tidak disentuh, pemulihan fokus
     sibuk Button mengembalikannya ke tombol Try Again yang
     masih tampil (pola putaran 494-496). */
  const retryOnu = async () => {
    const r = await onu.refetch();
    if (!r.isError) requestAnimationFrame(() => document.getElementById("onu-detail-refresh")?.focus());
  };
  // Derive WAN dari ACS bisa masih berjalan di latar belakang saat
  // detail pertama tiba (fetch ACS lambat tidak lagi menahan
  // respons): ambil ulang beberapa kali sampai pending selesai.
  const deriveTries = useRef(0);
  const deriveWasPending = useRef(false);
  const [deriveTick, setDeriveTick] = useState(0);
  /* Keadaan derive untuk tampilan: pending selagi ambil ulang masih
     berjalan, stalled sesudah batas ambil ulang habis tetapi backend
     masih menandai pending. Tanpa penanda ini nilai WAN lama tampil
     seolah final padahal penyelarasan ACS belum selesai. */
  const [deriveStalled, setDeriveStalled] = useState(false);
  useEffect(() => { deriveTries.current = 0; deriveWasPending.current = false; setDeriveStalled(false); }, [routeKey]);
  useEffect(() => {
    if (!onu.data?.wan_derive_pending) { deriveWasPending.current = false; setDeriveStalled(false); return; }
    /* Episode pending baru mendapat jatah ambil ulang baru;
       kegagalan refetch dihitung percobaan lewat deriveTick
       karena dataUpdatedAt tidak berubah saat gagal
       (putaran 283). */
    if (!deriveWasPending.current) { deriveTries.current = 0; deriveWasPending.current = true; }
    if (deriveTries.current >= 6) { setDeriveStalled(true); return; }
    deriveTries.current += 1;
    const t = setTimeout(() => {
      void onu.refetch().then((r) => { if (r.isError) setDeriveTick((n) => n + 1); });
    }, 3000);
    return () => clearTimeout(t);
  }, [onu.data?.wan_derive_pending, onu.dataUpdatedAt, deriveTick]);
  /** Satu-satunya identitas untuk semua operasi: serial dari respons detail. */
  const serial = onu.data?.serial_number ?? "";
  /* Bentuk serial di alamat dikanonisasi ke id internal
     sesudah detail termuat (putaran 275): URL Detail ONU
     terkunci memakai id, bukan serial, dan backend
     menormalisasi serial (strip + huruf besar) sehingga
     tautan berhuruf kecil membuka ONU yang sama tetapi
     alamatnya mengaku serial lain dari yang tersimpan.
     Bentuk id numerik tidak disentuh: ia bentuk kanonis. */
  const onuId = onu.data?.id;
  useEffect(() => {
    if (!onuId || numericSegment) return;
    const next = new URLSearchParams();
    for (const key of ["range", "srange"] as const) {
      const v = params.get(key);
      if (v === "48h" || v === "7d" || v === "30d") next.set(key, v);
    }
    if (params.get("panel") === "tr069") next.set("panel", "tr069");
    const search = next.toString();
    navigate(`/onu/${onuId}${search ? `?${search}` : ""}`, { replace: true });
  }, [onuId, numericSegment, params, navigate]);
  /** IP terbaca device (POST /api/onus/{id}/refresh-ip, sumber `show gpon remote-onu
   *  ip-host`) untuk tautan buka tab baru. `liveIp` = IP VLAN management (Mgmt IP),
   *  `liveWanIp` = IP host di VLAN non-management (Setup WAN). null = belum terbaca. */
  /* Bacaan IP device disimpan bersama nilai cache yang
     digantikannya: sesudah refetch mengubah cache (job
     Mgmt IP/Mode ONU), bacaan lama tidak lagi mengalahkan
     data detail baru (putaran 283). */
  const [liveIpRead, setLiveIpRead] = useState<{
    ip: string | null; wan: string | null;
    baseIp: string | null; baseWan: string | null;
  } | null>(null);
  const fetchIp = (fresh?: typeof onu.data) => {
    const cur = fresh ?? onu.data;
    const id = cur?.id;
    if (!id) return;
    const callRoute = routeKey;
    // ONU tidak online atau OLT tidak terjangkau: membaca IP ke device
    // hanya akan gagal dan menimpa IP terakhir dengan kekosongan. IP yang
    // tampil tetap bacaan terakhir dari cache (prototipe putaran 15).
    if (!cur || !onuStatusIs(cur.status, "online") || kindIs(cur.admin_state, "disabled")
        || cur.olt_is_active === false
        || (cur.olt_status ?? "online") !== "online") return;
    api<{ ip_address: string | null; wan_ip_address: string | null }>(
      `/api/onus/${id}/refresh-ip`, { method: "POST" })
      .then((r) => {
        if (routeRef.current !== callRoute) return;
        setLiveIpRead({
          ip: r.ip_address ?? null, wan: r.wan_ip_address ?? null,
          baseIp: cur.ip_address ?? null, baseWan: cur.wan_ip_address ?? null,
        });
        /* Bacaan berhasil membatalkan nota kegagalan baca IP
           sebelumnya: tanpa ini banner peringatan menetap di
           atas IP yang baru terbaca. Nota hasil aksi lain tidak
           disentuh. */
        setNoteState((old) => (old && old.warn && old.text.startsWith("Failed to read the device IP") ? null : old));
      })
      // Jangan diam-diam: kalau pembacaan IP gagal, operator harus tahu bahwa
      // IP yang tampil masih dari cache, bukan hasil baca device terbaru.
      .catch((e: Error) => { if (routeRef.current === callRoute) setNote(`Failed to read the device IP: ${e.message}`, true); });
  };
  // Refresh IP HANYA saat dibuka bila salah satu kolom masih kosong di cache DB — satu
  // POST mengisi dua-duanya (`ip_address` management + `wan_ip_address` non-management);
  // kalau sudah ada, tampilkan langsung dari cache, jangan tunggu SSH ke OLT.
  useEffect(() => {
    if (onu.data?.id && (!onu.data?.ip_address || !onu.data?.wan_ip_address)) fetchIp();
    /* Transisi online ikut memicu baca IP (putaran 287):
       effect lama hanya berdependensi id, jadi ONU yang
       online sesudah halaman dibuka tidak pernah dibaca
       IP-nya sampai Refresh kedua. */
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onu.data?.id, onu.data?.status, onu.data?.admin_state, onu.data?.olt_status, onu.data?.olt_is_active, onu.data?.ip_address, onu.data?.wan_ip_address]);
  // 404/403 pada histori/log tidak berubah dengan pengulangan (pola
  // oltSync.ts): retry global hanya memperpanjang skeleton dan
  // memperbanyak request gagal yang sama.
  const noRetryMissing = (count: number, e: Error) =>
    !(e instanceof ApiError && (e.status === 404 || e.status === 403)) && count < 2;
  const signal = useQuery({
    queryKey: ["onu", serial, "signal", srange],
    queryFn: () => api<SignalPoint[]>(`/api/onus/${serial}/signal?range=${srange}`),
    enabled: serial !== "",
    retry: noRetryMissing,
    // Ganti rentang tidak mengedipkan grafik ke skeleton: data
    // rentang lama tampil meredup selagi rentang baru dimuat
    // (pola data lama TableCard putaran 124, putaran 125).
    placeholderData: (prev, prevQuery) => prevQuery?.queryKey[1] === serial ? prev : undefined,
  });
  const logs = useQuery({
    queryKey: ["onu", serial, "logs"],
    queryFn: () => api<OnuLog[]>(`/api/onus/${serial}/logs?limit=50`),
    enabled: serial !== "",
    retry: noRetryMissing,
  });
  /** Histori traffic dari sampel tersimpan (tanpa menyentuh OLT) — rentang sama dengan
   *  kartu signal supaya satu pemilih rentang mengatur kedua grafik. */
  const trafficHistory = useQuery({
    queryKey: ["onu", serial, "traffic-history", range],
    queryFn: () =>
      api<TrafficHistoryPoint[]>(`/api/onus/${serial}/traffic/history?range=${range}`),
    enabled: serial !== "",
    retry: noRetryMissing,
    placeholderData: (prev, prevQuery) => prevQuery?.queryKey[1] === serial ? prev : undefined,
  });
  /** Jumlah port Ethernet/SSID/VoIP/CATV berasal dari katalog ONU Types (master data nyata),
   *  bukan angka hardcode per tipe. */
  const onuTypes = useQuery({
    queryKey: ["onu-types"], queryFn: () => apiList<OnuType>("/api/onu-types"),
    /* Katalog tipe menyegar semenit seperti daftar pilihan
       Configured (putaran 299): jumlah port kartu device
       keras menilai katalog ini, yang lama membeku sejak
       halaman dibuka. */
    refetchInterval: 60_000,
  });
  const diagJob = useJob(diagJobId);
  const traffic = useLiveSample(serial, live && serial !== "", livePaused);

  /** LIVE mati sendiri setelah LIVE_MAX_MS; mati juga saat halaman ditinggalkan. */
  useEffect(() => {
    if (!live) return;
    const id = setTimeout(() => setLive(false), LIVE_MAX_MS);
    return () => clearTimeout(id);
  }, [live]);
  useEffect(() => () => setLive(false), []);

  /** Diagnostik baca-saja: satu job per tombol (backend sibling), hasilnya string output. */
  const diag = useMutation({
    mutationFn: (vars: { view: DiagView; route: string; serial: string }) =>
      api<{ job_id: number }>(`/api/onus/${vars.serial}/diagnostics`, { method: "POST", json: { view: vars.view } }),
    onSuccess: (r, vars) => {
      if (routeRef.current !== vars.route) return;
      setDiagView(vars.view);
      setDiagJobId(r.job_id);
    },
    onError: (e: Error, vars) => {
      if (routeRef.current !== vars.route) return;
      setDiagRunView(null);
      // 409 = backend sengaja menolak job sejenis yang tumpang-tindih untuk ONU yang sama.
      // Pesannya dibuat jelas dan panel hasil sebelumnya dibiarkan utuh.
      if (e instanceof ApiError && e.status === 409) {
        // Backend memakai 409 untuk dua penyebab berbeda: job sejenis masih diproses
        // ("masih diproses") vs ONU not provisioned yet ("not provisioned yet").
        setDiagMsg(e.message.includes("provision")
          ? "This ONU is not provisioned yet (no ONU position on the device yet)."
          : "A read for this ONU is still running; wait for it to finish.");
        return;
      }
      // Galat pembuatan job tampil di panel diagnostik dan popup
      // CLI yang sedang terbuka (diagMsg), bukan nota di kepala
      // halaman di belakang popup: popup lama tetap berbunyi
      // "Waiting for the job result…" padahal permintaannya gagal
      // (putaran 125).
      setDiagMsg(e.message);
    },
  });

  /** Satu job diagnostik butuh ~4-8 seconds di OLT, jadi tombol harus mati sampai job SELESAI
   *  (success/failed/cancelled), bukan hanya selama request POST. Polling job berhenti sendiri
   *  saat status selesai (useJob di lib/jobs.ts). */
  const diagJobActive =
    diagJobId !== null && !diagJob.isError && !(diagJob.data && jobIsDone(diagJob.data.status));
  const diagRunning = diag.isPending || diagJobActive;

  /** Running-config sukses = backend sudah menyinkronkan mode WAN/PPPoE ke DB: refresh ONU. */
  const diagDone = jobStatusIs(diagJob.data?.status, "success") && diagView === "running" ? diagJob.data!.id : null;
  useEffect(() => {
    if (diagDone !== null) qc.invalidateQueries({ queryKey: ["onu"] });
  }, [diagDone, qc]);

  /** Counters seconds berjalan selama pembacaan, dihitung dari waktu klik. */
  useEffect(() => {
    if (!diagRunning || diagStart === null) return;
    const tick = () => setDiagSecs(Math.floor((Date.now() - diagStart) / 1000));
    tick();
    const id = setInterval(tick, 1000);
    return () => clearInterval(id);
  }, [diagRunning, diagStart]);

  // Segmen tidak sah (id numerik 0/di atas bigint, serial di
  // luar batas SerialPath): halaman tidak ditemukan, bukan
  // permintaan yang pasti gagal (putaran 275). Galat 404 di
  // bawah juga berakhir di halaman ini.
  if (!segmentValid) {
    return <NotFoundPage title="ONU not found" detail="The ONU number in this address is invalid." backTo="/configured" backLabel="Back to Configured" />;
  }
  if (onu.isPending) return <OnuDetailSkeleton />;
  if ((onu.isError || !onu.data) && !onu.data) {
    if (onu.error instanceof ApiError && onu.error.status === 404) {
      return <NotFoundPage title="ONU not found" detail="The ONU you are looking for does not exist or has been deleted." backTo="/configured" backLabel="Back to Configured" />;
    }
    return <ErrorPage title="ONU Details" message={onu.error?.message ?? "Failed to load the ONU"} onRetry={retryOnu} retryBusy={onu.isFetching} />;
  }
  const d = onu.data;
  const liveIpFresh = liveIpRead !== null
    && liveIpRead.baseIp === (d.ip_address ?? null)
    && liveIpRead.baseWan === (d.wan_ip_address ?? null);
  const ipLive = liveIpFresh ? (liveIpRead.ip ?? d.ip_address) : d.ip_address;
  const wanIpLive = liveIpFresh ? (liveIpRead.wan ?? d.wan_ip_address) : d.wan_ip_address;
  // Katalog dicocokkan UTAMA lewat ID; nama hanya fallback bila ID tidak ada (nama
  // usang tidak boleh mengalahkan ID yang valid).
  // Keadaan katalog diteruskan ke kartu device keras: katalog
  // yang masih memuat atau gagal tanpa data tidak boleh tampil
  // sebagai "type not registered yet" (putaran 89). Data lama yang
  // masih ada saat refresh gagal tetap sah (ready).
  const catalogState = onuTypes.data ? (onuTypes.data.truncated ? "partial" as const : "ready" as const)
    : onuTypes.isError ? "error" as const : "pending" as const;
  const specs = (onuTypes.data?.items ?? []).find((t) => t.id === d.onu_type_id)
    ?? (d.onu_type_id === null
      ? (onuTypes.data?.items ?? []).find((t) => t.name.toLowerCase() === (d.onu_type ?? "").toLowerCase())
      : undefined);
  const onuIf = `gpon-onu_1/${d.slot}/${d.port}${d.onu_index === null ? "" : `:${d.onu_index}`}`;
  const latest = traffic.points.at(-1) ?? null;
  /** "Max" di panel LIVE = puncak sejak LIVE dinyalakan (titik dibuang saat LIVE mati). */
  const liveMax = traffic.points.length === 0 ? null : {
    out: Math.max(...traffic.points.map((p) => p.outMbps)),
    in: Math.max(...traffic.points.map((p) => p.inMbps)),
  };

  const runDiag = (view: DiagView) => {
    if (diagRunning) return; // tombol sudah disabled; jaga-jaga bila terpanggil lewat keyboard
    setDiagMsg("");
    setDiagRunView(view);
    setDiagStart(Date.now());
    setDiagSecs(0);
    diag.mutate({ view, route: routeKey, serial });
  };

  /** Isi panel output: hanya string yang dikirim backend. Tidak ada rakitan teks di frontend
   *  (satu formatter saja, di backend), tidak ada nilai contoh saat job belum selesai. */
  const diagResult = (diagJob.data?.result ?? {}) as Record<string, unknown>;
  const diagOutput = typeof diagResult.output === "string" ? diagResult.output : "";
  const diagOutputView = typeof diagResult.view === "string" ? diagResult.view : null;
  const diagCommand = typeof diagResult.raw_command === "string" ? diagResult.raw_command : "";
  const diagStatus = diagJob.data?.status ?? (diagRunning ? "pending" : null);
  /** Alasan queue saat job masih pending (mis. "Menunggu sesi CLI OLT yang sedang
   *  dipakai", ditulis worker saat requeue_unpenalized): tampil apa adanya. Hanya saat
   *  pending — setelah sukses, error_message lama tetap menempel di baris job. */
  const diagQueueMsg =
    diagRunning && jobStatusIs(diagJob.data?.status, "pending") ? (diagJob.data?.error_message ?? "") : "";
  const diagText = () => {
    if (diagRunning) {
      return `Reading from the OLT… ${diagSecs} ${pluralUnit("second", diagSecs)}`;
    }
    // Status job gagal dibaca bukan "waiting for results": job-nya
    // mungkin masih berjalan, tetapi halaman tidak tahu, dan
    // kalimat menunggu lama menyembunyikan kegagalan bacanya
    // (putaran 125).
    if (diagJob.isError) {
      return `Failed to read job #${diagJobId} status: ${diagJob.error.message}`;
    }
    if (diagOutput && (diagOutputView === null || diagOutputView === diagView)) return diagOutput;
    if (jobStatusIs(diagJob.data?.status, "failed")) {
      return `Job #${diagJob.data!.id} failed: ${diagJob.data!.error_message ?? "no description"}`;
    }
    /* Job berakhir tanpa output yang bisa ditampilkan bukan
       "waiting for results": dibatalkan dan sukses beroutput
       kosong (atau output milik view lain) lama jatuh ke
       kalimat menunggu di bawah dan popup mengaku menunggu
       selamanya padahal jobnya sudah selesai (putaran 287). */
    if (jobStatusIs(diagJob.data?.status, "cancelled")) {
      return `Job #${diagJob.data!.id} was cancelled before it finished.`;
    }
    if (jobStatusIs(diagJob.data?.status, "success")) {
      return `Job #${diagJob.data!.id} finished but returned no output.`;
    }
    return `Waiting for the "${DIAG_LABEL[diagView ?? "status"]}" read job result from the OLT…`;
  };

  /** Data yang dipakai modal aksi: subset detail, tanpa menyalin seluruh tipe halaman. */

  const modalOnu: ModalOnu = {
    id: d.id, serial_number: d.serial_number, onu_type_id: d.onu_type_id,
    external_id: d.external_id, olt_id: d.olt_id, olt_name: d.olt_name,
    slot: d.slot, port: d.port, onu_index: d.onu_index, onu_mode: d.onu_mode, wan_mode: d.wan_mode,
    onu_mode_source: d.onu_mode_source, wan_mode_source: d.wan_mode_source, pppoe_username: d.pppoe_username,
    wan_vlan: d.wan_vlan ?? null, pppoe_password: d.pppoe_password ?? null,
    config_method: d.config_method ?? "omci", wan_ip_address: d.wan_ip_address ?? null,
    olt_is_active: d.olt_is_active,
    wan_subnet_mask: d.wan_subnet_mask ?? null, wan_gateway: d.wan_gateway ?? null,
    wan_dns: d.wan_dns ?? null, wan_dns_secondary: d.wan_dns_secondary ?? null, mgmt_subnet_mask: d.mgmt_subnet_mask ?? null,
    mgmt_gateway: d.mgmt_gateway ?? null,
    mgmt_ip_mode: d.mgmt_ip_mode, mgmt_vlan: d.mgmt_vlan ?? null,
    wan_remote_access: d.wan_remote_access ?? false, ip_address: ipLive,
    download_profile_name: d.download_profile_name, upload_profile_name: d.upload_profile_name,
    download_speed_profile_id: d.download_speed_profile_id, upload_speed_profile_id: d.upload_speed_profile_id,
    zone_id: d.zone_id, splitter_id: d.splitter_id, splitter_port: d.splitter_port,
    name: d.name, customer_name: d.customer_name, customer_id: d.customer_id, address: d.address, contact: d.contact,
    latitude: d.latitude, longitude: d.longitude,
    attached_vlans: attachedVlanNumbers(d),
    primary_vlan: d.vlan_number ?? null,
    service_index_recorded: serviceIndexRecorded(d),
    port_configs: d.port_configs ?? null,
    device_metadata: d.device_metadata ?? null,
  };
  /* Keadaan konfigurasi yang perlu perhatian (item 2 antrean test
     ONU, putaran 378): config_state hanya tampil di telemetri
     panel Device yang tertutup secara bawaan, jadi ONU online
     yang konfigurasinya gagal terbaca seolah sudah terkonfigurasi.
     Nilai sah dari peta label bersama (shared.tsx): success,
     failed, configuring, initial. Hanya failed dan configuring
     yang dibannerkan di kepala halaman; success tidak bising dan
     initial tetap di telemetri. Gerbang Resync sama dengan kartu
     Aksi perangkat: OLT nonaktif, OLT tak terjangkau, atau status
     ONU belum diketahui menahan job device-nya. */
  const configState = (d.config_state ?? "").trim().toLowerCase();
  const configFailed = configState === "failed";
  const configApplying = configState === "configuring";
  const resyncDeviceBlocked = d.olt_is_active === false || oltUnreachable(d) || onuStatusIs(d.status, "unknown");
  const resyncDeviceReason = d.olt_is_active === false
    ? oltInactiveReason(oltDisplayName(d.olt_name, d.olt_host))
    : oltUnreachable(d) ? "OLT unreachable" : "ONU status unknown";
  /* Baris failed ber-wan_mode tersimpan (PPPoE/DHCP/Static/webpage) tanpa VLAN
     internet tersimpan pasti ditolak backend sebelum menulis ke
     OLT (item 4 antrean test ONU, putaran 380), jadi banner
     menyatakannya dan Resync mati beralasan, bukan gagal sesudah
     ditekan. Penilaian hanya dari field Detail yang ada:
     vlan_number (VLAN primer tersimpan), wan_vlan (VLAN WAN
     terbaca device), dan service_vlans non-management lewat
     serviceVlans bersama; ketiganya kosong berarti tidak ada
     VLAN internet/WAN yang bisa dipakai resync. webpage ikut
     digerbangi karena rantai onu_mode backend menuntut wan_vlan
     untuk semua wan_mode tersimpan; wan_mode kosong tidak punya
     WAN layanan, jadi tidak digerbangi di sini. Bila salah satu VLAN ada, perilaku
     banner putaran 378 tidak berubah. */
  const wanMode = (d.wan_mode ?? "").trim().toLowerCase();
  const resyncNeedsVlan = configFailed
    && (wanMode === "pppoe" || wanMode === "dhcp" || wanMode === "static" || wanMode === "webpage")
    && d.vlan_number == null && d.wan_vlan == null
    && (serviceVlans(d)?.length ?? 0) === 0;
  const resyncVlanReason = "No internet VLAN is stored for this ONU. Set the Primary VLAN first, then Resync.";
  const resyncBlocked = resyncDeviceBlocked || resyncNeedsVlan;
  const resyncBlockedReason = resyncNeedsVlan ? resyncVlanReason : resyncDeviceReason;
  /* Alert pembuka pelanggan (perintah pemilik 2026-12-13): OLT
     aktif yang offline atau unreachable dinyatakan sebagai alert
     pertama di halaman, sebelum baris Refresh dan kartu pelanggan,
     supaya data terakhir tidak terbaca sebagai keadaan live. OLT
     nonaktif punya alert sendiri di bawah karena statusnya beku,
     jadi alert ini tidak menggandakannya. */
  const oltStatus = (d.olt_status ?? "online").trim().toLowerCase();
  const oltOfflineAlert = d.olt_is_active !== false
    && (oltStatus === "offline" || oltStatus === "unreachable");
  return (
    // Tanpa padding bawah tambahan: main Layout sudah memberi ruang untuk
    // bottom bar mobile; padding ekstra era bar aksi melayang (dihapus
    // 2026-12-01) hanya menyisakan ruang kosong berlebih di akhir halaman.
    <div className="space-y-6">
      {/* Judul halaman hanya untuk pembaca layar: teksnya diminta dihapus dari tampilan
          (desktop maupun mobile), heading dipertahankan demi hierarki aksesibilitas. */}
      <h1 className="sr-only">ONU Details</h1>

      {/* mb-0: jarak antar bagian halaman ini milik tumpukan
          space-y-6 (24px, ritme antar bagian putaran 166-167
          setara bantalan kartu p-6); margin banner dinyatakan
          nol supaya ritmenya tidak bergantung pada margin
          bawaan banner (putaran 111). */}
      {onu.isError && <StaleBanner className="mb-0" onRetry={retryOnu} busy={onu.isFetching} />}

      {note && (
        <NoticeBanner tone={note.warn ? "warn" : "neutral"} role="status">{note.text}</NoticeBanner>
      )}

      {oltOfflineAlert && (
        <NoticeBanner tone="down">
          Alert: OLT {oltDisplayName(d.olt_name, d.olt_host)} is {oltDownAdjective(oltStatus)}.{" "}
          {d.olt_last_sync_at
            ? <>This customer data is from the last sync {fmtDateTime(d.olt_last_sync_at)} ({fmtAgo(d.olt_last_sync_at)}); the current ONU status cannot be confirmed until the OLT responds again.{" "}</>
            : "This OLT has never synced, so the current ONU status cannot be confirmed until it responds. "}
          <Link className="-my-2.5 inline-flex min-h-11 items-center py-2.5 font-medium underline lg:min-h-10" to={`/olt/${d.olt_id}`}>Open OLT details to sync</Link>.
        </NoticeBanner>
      )}

      {/* Baris kepala: navigasi kembali (desktop saja, mobile sudah punya
          tombol kembali di top bar) dan satu-satunya tombol Refresh dari
          OLT di kanan atas. */}
      <div className="flex flex-wrap items-center gap-x-2 gap-y-3">
        {/* lg:min-h-[42px]: BackLink bersama min-h-11 (44px)
            karena di Detail OLT/Authorize ia sendirian di atas
            judul, tetapi di sini ia sebaris dengan Refresh
            touchH 42px mulai lg (putaran 548) sehingga baris
            kepala nyata 44px dan 2px lebih tinggi dari bar
            skeletonnya yang 42px: isi melompat turun 2px saat
            data tiba di desktop (terukur live ONU offline
            putaran 549 pada 1024 dan 1600px: BackLink 86x44px
            di y100, Refresh 127x42px di y101; mobile BackLink
            tersembunyi dan Refresh 44px tidak berubah). */}
        <BackLink to="/configured" label="Configured" className="hidden lg:inline-flex lg:min-h-[42px]" />
        {/* gap-3: klaster kanan kepala halaman (meta refresh
            otomatis + tombol) setoken klaster kanan PageTitle
            dan kepala kartu putaran 220; gap-2 lama
            menempelkan meta ke tombolnya 4px lebih rapat dari
            klaster meta-aksi lain (putaran 221). Baris
            pembungkusnya tetap gap-x-2 gap-y-3 keluarga baris
            tombol putaran 197. */}
        <div className="ml-auto flex items-center gap-3 max-md:w-full">
          {live && (
            <span className="text-xs text-brand-text">Auto-refresh every <span className="font-mono-num">{LIVE_MS / 1000}</span> {pluralUnit("second", LIVE_MS / 1000)}</span>
          )}
          {/* touchH: aksi kepala halaman setinggi tombol diagnostik
              dan grafik (42px mulai lg, token putaran 243); sm polos
              lama 40px di desktop sehingga Refresh terbaca lebih
              pendek dari aksi sekunder di bawahnya (terukur live
              putaran 548: Refresh 40px, Get Status/Enlarge/LIVE
              42px pada 1024 dan 1600px, mobile sama-sama 44px). */}
          <Button id="onu-detail-refresh" size="sm" variant="secondary" disabled={onu.isFetching} busy={onu.isFetching} className={`${touchH} max-md:grow`}
                  onClick={() => {
                    /* Baca IP menilai data hasil refetch, bukan
                       snapshot sebelum Refresh (putaran 287):
                       fetchIp lama membaca status offline basi
                       lalu keluar, dan transisi online tidak
                       memicu bacaan baru. */
                    void onu.refetch().then((r) => {
                      const fresh = r.data ?? d;
                      fetchIp(fresh);
                      if (!onuStatusIs(fresh.status, "online") || kindIs(fresh.admin_state, "disabled")) {
                      /* last_seen_at kosong berarti never
                         online: kalimat lama berakhir "data
                         terakhir ." tanpa waktu apa pun
                         (putaran 131). */
                        setNote(fresh.last_seen_at
                          ? `The ONU is not online; the data shown is the last data from ${fmtDateTime(fresh.last_seen_at)}.`
                          : "The ONU is not online and has never been online; the data shown is the last stored data.", true);
                      }
                    });
                  }}>
            {/* Label tetap saat refetch latar (putaran 420):
                tangkapan mobile menunjukkan tombol selebar layar
                berganti jadi "Loading…" sehingga aksi utamanya
                hilang dari pandangan; spinner busy Button sudah
                menandai keadaan sibuk tanpa mengubah label dan
                lebar tombol di desktop. */}
            Refresh from OLT
          </Button>
        </div>
      </div>

      {d.olt_is_active === false && (
        /* OLT nonaktif menolak aksi perangkat 409 (putaran 282):
           dinyatakan di kepala halaman dan aksi-aksinya
           digerbangi beralasan, bukan gagal sesudah form diisi. */
        <NoticeBanner tone="down">
          OLT {oltDisplayName(d.olt_name, d.olt_host)} is inactive. Device actions, live reads, and diagnostics cannot run until the OLT is enabled again; database-only edits (location, external ID) still work.{" "}
          <Link className="-my-2.5 inline-flex min-h-11 items-center py-2.5 font-medium underline lg:min-h-10" to={`/olt/${d.olt_id}`}>Open OLT details</Link>.
        </NoticeBanner>
      )}

      {/* Banner konfigurasi tepat di atas kartu Device yang memuat
          pill status fisik: keduanya terbaca berdampingan tanpa
          mengubah makna status online, dan tanpa membuka panel
          Device yang tertutup. Pemulihan memakai modal
          resync-config yang sama dengan kartu Aksi perangkat,
          bukan aksi baru; saat configuring tidak ada tombol,
          job konfigurasinya sedang berjalan. */}
      {configFailed && (
        <NoticeBanner tone="down" flex>
          <p className="min-w-0">
            Configuration failed. The physical status below is separate: this ONU is not fully
            configured until Resync re-applies its configuration.
            {resyncNeedsVlan && <> No internet VLAN is stored for this ONU, so Resync would be rejected. Set the Primary VLAN first, then Resync.</>}
            {resyncDeviceBlocked && <> Resync cannot run yet: {resyncDeviceReason}</>}
          </p>
          <Button size="sm" variant="fiber" className="ml-auto max-sm:w-full"
                  disabled={resyncBlocked} title={resyncBlocked ? resyncBlockedReason : undefined}
                  aria-label={resyncBlocked ? `Resync: ${resyncBlockedReason}` : undefined}
                  aria-haspopup={resyncBlocked ? undefined : "dialog"}
                  aria-expanded={resyncBlocked ? undefined : modal?.kind === "resync-config"}
                  onClick={() => setModal({ kind: "resync-config" })}>
            Resync
          </Button>
        </NoticeBanner>
      )}
      {configApplying && (
        <NoticeBanner tone="warn" role="status" flex>
          <p className="min-w-0">
            Configuration in progress. The service configuration is still being applied; the
            physical status below is separate.
          </p>
        </NoticeBanner>
      )}

      {/* Key per serial wajib unik antar-saudara: tiga kartu
          ber-key serial yang sama (putaran 287) membuat React
          menggandakan section Device dan Diagnostik di DOM
          live. Awalan per kartu menjaga reset per serial
          tanpa tabrakan key. */}
      <OnuHeaderCard key={`header-${d.serial_number}`} d={d} specs={specs} catalog={catalogState} onCatalogRetry={() => onuTypes.refetch()} />

      {/* items-start: kartu Informasi memeluk isinya, bukan meregang
          setinggi kartu Status-Layanan yang lebih tinggi dan
          menyisakan ruang kosong di dalam bingkainya (tangkapan
          putaran 121: sekitar 180px kosong di dasar kartu kiri). */}
      <div className="entrance grid items-start gap-6 lg:grid-cols-12">
        <OnuIdentityCard d={d} onuIf={onuIf} onAction={setModal} />
        <OnuServiceCard
          d={d} ipLive={ipLive} wanIpLive={wanIpLive} isManager={isManager}
          onAction={setModal} onVlanPrimer={() => setVlanPrimerOpen(true)}
          onOpenTr069={() => setTr069ProfileOpen(true)}
          lastRxSample={lastSignalSample(signal.data, "rx_power_dbm")}
          lastOltRxSample={lastSignalSample(signal.data, "olt_rx_power_dbm")}
          derivePending={Boolean(d.wan_derive_pending) && !deriveStalled}
          deriveStalled={Boolean(d.wan_derive_pending) && deriveStalled}
        />
      </div>

      {/* key per serial: catatan lokal panel (fwNote,
          tr069Note, ekspor) ONU lama lama tampil di ONU
          berikutnya (putaran 285). */}
      <OnuDiagnosticsPanel
        key={`diag-${d.serial_number}`}
        d={d}
        live={live} onToggleLive={() => { setLive(!live); setLivePaused(false); }}
        livePaused={livePaused} onTogglePause={() => setLivePaused(!livePaused)}
        diagView={diagView} diagRunView={diagRunView} diagJobId={diagJobId}
        diagStatus={diagStatus} diagSecs={diagSecs} diagMsg={diagMsg} diagQueueMsg={diagQueueMsg}
        diagRunning={diagRunning} diagText={diagText()} diagOutput={diagOutput} diagCommand={diagCommand}
        diagFailed={diagJob.isError || jobStatusIs(diagJob.data?.status, "failed") || jobStatusIs(diagJob.data?.status, "cancelled")}
        isManager={isManager} onRunDiag={runDiag}
        tr069Open={tr069Open} onToggleTr069={() => setTr069Open(!tr069Open)} tr069JobId={tr069JobId}
        trafficPoints={traffic.points} trafficError={traffic.error}
        latest={latest} liveMax={liveMax}
      />

      <OnuOpticalCard
        key={`optical-${d.serial_number}`}
        range={range} srange={srange}
        onRange={pickRange("range")} onSrange={pickRange("srange")}
        signal={signal} trafficHistory={trafficHistory} serial={serial}
      />

      <OnuSpeedProfileCard d={d} onAction={setModal} />

      <div className="grid items-start gap-6">
        <OnuHardwareCard d={d} specs={specs} onAction={setModal} catalog={catalogState} onCatalogRetry={() => onuTypes.refetch()} />
      </div>

      <OnuExtraServicesCard specs={specs} onAction={setModal} catalog={catalogState} onCatalogRetry={() => onuTypes.refetch()}
                            editBlockedReason={d.olt_is_active === false ? oltInactiveReason(oltDisplayName(d.olt_name, d.olt_host))
                            : oltUnreachable(d) ? `OLT ${oltDisplayName(d.olt_name, d.olt_host)} is unreachable, so VoIP and IPTV cannot be written to the device yet.`
                              : onuStatusIs(d.status, "unknown") ? "The ONU status is unknown, so VoIP and IPTV cannot be written to the device yet."
                                : undefined} />

      <OnuActionsCard d={d} logs={logs} isManager={isManager} onAction={setModal} />

      {/* Bar aksi melayang mobile (Reboot / Resync config / Semua aksi)
          DIHAPUS 2026-12-01 21:20 WIB atas perintah pemilik: aksi yang sama
          sudah ada di seksi Aksi ONU di halaman ini, bar melayang hanya
          menduplikasinya dan memakan ruang di atas bottom bar. */}

      {/* Semua modal aksi ONU dirender satu kali di sini; isinya dipilih oleh `modal`. */}
      <Suspense fallback={null}>
        <OnuActionModals key={d.id} state={modal} onu={modalOnu} onClose={() => setModal(null)}
                         onDone={(kind, r) => {
                           // Setelah Hapus sukses, ONU tidak ada lagi: refetch detail hanya
                           // akan jadi ErrorState 404, jadi pergi ke daftar Configured.
                           // Setelah Replace-SN lewat URL serial, URL lama juga tidak ketemu
                           // lagi — ID numerik tidak berubah, jadi itu URL yang benar.
                           if (kind === "delete") { navigate("/configured"); return; }
                           if (kind === "replace-sn" && d.id != null) { navigate(`/onu/${d.id}`); return; }
                           const text = r?.detail ?? `Action ${kind} sent.`;
                           setNote(text);
                           // Modal ditutup di tengah halaman: nota di
                           // kepala halaman bisa di luar layar dari
                           // posisi pemicu, jadi hasil job juga
                           // dinyatakan toast seperti SpeedProfile
                           // (putaran 125).
                           toast.success(text);
                         }} />
      </Suspense>
      {vlanPrimerOpen && onu.data && (
        <PrimaryVlanModal onuId={onu.data.id} serial={onu.data.serial_number} oltId={onu.data.olt_id}
                          currentVlanId={onu.data.vlan_id} oltInactive={onu.data.olt_is_active === false}
                          onClose={() => setVlanPrimerOpen(false)}
                          onDone={(text) => { setNote(text); toast.success(text); }} />
      )}
      {tr069ProfileOpen && onu.data && (
        <Tr069ProfileModal
          key={onu.data.id}
          d={onu.data}
          onClose={() => setTr069ProfileOpen(false)}
          onDone={(jobId) => {
            setTr069JobId(jobId);
            setTr069Open(true);
            requestAnimationFrame(() => document.getElementById("tr069")?.scrollIntoView({ behavior: "smooth" }));
          }}
        />
      )}
    </div>
  );
}
