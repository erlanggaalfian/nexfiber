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
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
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
import { BackLink, ErrorPage, NoticeBanner, NotFoundPage, StaleBanner, fmtDateTime, oltDownAdjective, validRxDbm, pluralUnit } from "../components/data";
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
  api, ApiError, qs, type OnuLog, type OnuType, type SignalPoint,
  type TrafficHistoryPoint, type Vlan,
} from "../lib/api";
import { FilterStateNote, JobTrace, mutedText } from "../components/crud";
import { ModalError, ModalShell, Row, Select } from "../components/onu/modals/ModalShell";
import { Button } from "../components/ui/button";
import { useToast } from "../components/ui/Toast";
import { useAuth } from "../lib/auth";
import { DONE, useJob } from "../lib/jobs";
import type { TrafficPoint } from "../lib/traffic";
import {
  attachedVlanNumbers, LIVE_POLL_MS, type DetailWithVlans,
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
function PrimaryVlanModal({ serial, oltId, currentVlanId, onClose, onDone }: {
  serial: string; oltId: number; currentVlanId: number | null;
  onClose: () => void; onDone: (msg: string) => void;
}) {
  const [selected, setSelected] = useState(currentVlanId != null ? String(currentVlanId) : "");
  const [jobId, setJobId] = useState<number | null>(null);
  const vlans = useQuery({
    queryKey: ["vlans", oltId],
    queryFn: () => api<Vlan[]>(`/api/vlans${qs({ olt_id: oltId })}`),
  });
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
  const effectiveRows = [...(vlans.data ?? [])
    .filter((v) => v.olt_id === oltId || v.olt_id == null)
    .reduce((m, v) => {
      const cur = m.get(v.vlan_id);
      if (!cur || (v.olt_id !== null && cur.olt_id == null)) m.set(v.vlan_id, v);
      return m;
    }, new Map<number, Vlan>()).values()];
  const rows = effectiveRows.filter((v) => v.is_active && v.type !== "management");
  /* VLAN primer tersimpan yang tidak lagi layak (nonaktif,
     management, atau terhapus) tidak boleh tampil sebagai
     "Select VLAN…" sementara nilainya tetap terpilih:
     opsi cadangan menampilkannya dan Simpan mati sampai
     VLAN layanan aktif dipilih (pola modal tipe ONU). */
  const selectedStale = !vlans.isPending && selected !== "" && !rows.some((v) => String(v.id) === selected);
  if (jobId !== null) {
    return (
      <ModalShell title={`Primary VLAN change job #${jobId}`} icon={<Tag size={16} aria-hidden />}
                  onClose={() => { onDone(`Primary VLAN change job #${jobId} created.`); onClose(); }}
                  closeLabel="Close">
        <JobTrace jobId={jobId} />
      </ModalShell>
    );
  }
  const dirty = selected !== (currentVlanId != null ? String(currentVlanId) : "");
  return (
    <ModalShell title="Change primary VLAN" icon={<Tag size={16} aria-hidden />} onClose={onClose} action="Save"
                busy={save.isPending} error={save.error?.message ?? null} dirty={dirty}
                disabled={!selected || Number(selected) === currentVlanId || vlans.isPending || selectedStale}
                disabledReason={vlans.isPending ? "Loading VLAN list…"
                  : vlans.isError ? "Failed to load the VLAN list."
                  : selectedStale ? "The saved primary VLAN is no longer an active service VLAN. Choose another VLAN."
                  : !selected ? "Select a VLAN first." : undefined}
                onSubmit={() => save.mutate()}>
      <Row label="VLAN" error={selectedStale ? "The saved primary VLAN is inactive, a management VLAN, or deleted. Choose an active service VLAN." : undefined}>
        {/* Select tetap setinggi field selama daftar VLAN dimuat
            atau gagal: teks pendek lama menyusutkan modal lalu
            melompat saat pilihan tiba (putaran 125). */}
        {/* Nota keadaan daftar dan penjelasan daftar kosong
            terhubung ke select-nya (putaran 205, pola F204-4):
            select mati atau tanpa pilihan sebelumnya hanya
            dijelaskan paragraf lepas di bawahnya. */}
        <Select value={selected} onChange={setSelected} label="VLAN" placeholder="Select VLAN…" mono autoFocus disabled={vlans.isPending || vlans.isError}
                ariaDescribedBy={vlans.isPending || vlans.isError ? "onu-vlan-note" : rows.length === 0 ? "onu-vlan-empty" : undefined}>
          {selectedStale && (
            <option value={selected}>VLAN {vlans.data?.find((v) => String(v.id) === selected)?.vlan_id ?? selected} (saved, no longer available)</option>
          )}
          {rows.map((v) => (
            /* VLAN tanpa port uplink belum tentu ditolak backend
               (egress bisa terbukti dari ONU lain), jadi tetap
               bisa dipilih dengan penanda jujur, bukan dimatikan
               (putaran 269). */
            <option key={v.id} value={v.id}>VLAN {v.vlan_id}{v.name ? ` · ${v.name}` : ""}{Object.keys(v.uplink_ports ?? {}).length === 0 ? " · no uplink port yet" : ""}</option>
          ))}
        </Select>
        <FilterStateNote id="onu-vlan-note" loading={vlans.isPending} error={vlans.isError ? "Failed to load the VLAN list." : null} onRetry={() => vlans.refetch()} retryBusy={vlans.isFetching} label="VLAN" />
      </Row>
      {/* Daftar kosong harus jujur: pemilih tanpa pilihan dan Save
          mati tanpa penjelasan terlihat seperti popup rusak. */}
      {!vlans.isPending && !vlans.error && rows.length === 0 && (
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
  const [range, setRange] = useState<RangeKey>(() => rangeFromUrl("range"));
  const [srange, setSrange] = useState<RangeKey>(() => rangeFromUrl("srange"));
  /* Parameter rentang dikanonisasi sekali saat halaman
     dibuka: nilai tak dikenal atau bawaan 24h tidak boleh
     menetap di alamat sementara grafiknya menampilkan 24h,
     tautan yang dibagikan lalu mengaku rentang lain
     (putaran 271, pola parameter kanonis putaran 270). */
  useEffect(() => {
    const next = new URLSearchParams(params);
    let changed = false;
    for (const key of ["range", "srange"] as const) {
      const v = params.get(key);
      if (v !== null && v !== "48h" && v !== "7d" && v !== "30d") {
        next.delete(key);
        changed = true;
      }
    }
    if (changed) setParams(next, { replace: true });
    // Hanya kanonisasi awal: toggle sesudahnya menulis lewat pickRange.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  /** Tulis balik rentang ke URL (replace, tanpa entri history baru).
   *  Bawaan 24h ditulis sebagai ketiadaan parameter, bentuk
   *  kanonis yang sama dengan tab bawaan Detail OLT. */
  const pickRange = (key: "range" | "srange", set: (v: RangeKey) => void) => (v: RangeKey) => {
    set(v);
    setParams((p) => {
      const next = new URLSearchParams(p);
      if (v === "24h") next.delete(key); else next.set(key, v);
      return next;
    }, { replace: true });
  };
  /** Modal aksi ONU (kontrak `/api/onus/{id}/actions`), satu state untuk semua modal. */
  const [modal, setModal] = useState<OnuModalState | null>(null);
  // Panel TR-069 tinggal di kartu Status, tampil hanya sesudah tombolnya
  // diklik (perintah pemilik 2026-12-04).
  const [tr069Open, setTr069Open] = useState(false);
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
    setLiveIp(null);
    setLiveWanIp(null);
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
    queryKey: ["onu", routeKey],
    queryFn: () => api<DetailWithVlans>(detailPath(routeKey)),
    refetchInterval: live ? LIVE_MS : false,
    // Jeda retry pendek: buka halaman sesudah restart deploy
    // (API mati belasan seconds) tidak boleh menahan skeleton
    // selama backoff bawaan 1-2 seconds berlapis; pulih secepat
    // API menjawab lagi. 404/403 tidak diulang.
    retry: (count, e) =>
      !(e instanceof ApiError && (e.status === 404 || e.status === 403)) && count < 3,
    retryDelay: (attempt) => Math.min(400 * 2 ** attempt, 2000),
  });
  // Derive WAN dari ACS bisa masih berjalan di latar belakang saat
  // detail pertama tiba (fetch ACS lambat tidak lagi menahan
  // respons): ambil ulang beberapa kali sampai pending selesai.
  const deriveTries = useRef(0);
  /* Keadaan derive untuk tampilan: pending selagi ambil ulang masih
     berjalan, stalled sesudah batas ambil ulang habis tetapi backend
     masih menandai pending. Tanpa penanda ini nilai WAN lama tampil
     seolah final padahal penyelarasan ACS belum selesai. */
  const [deriveStalled, setDeriveStalled] = useState(false);
  useEffect(() => { deriveTries.current = 0; setDeriveStalled(false); }, [routeKey]);
  useEffect(() => {
    if (!onu.data?.wan_derive_pending) { setDeriveStalled(false); return; }
    if (deriveTries.current >= 6) { setDeriveStalled(true); return; }
    deriveTries.current += 1;
    const t = setTimeout(() => { void onu.refetch(); }, 3000);
    return () => clearTimeout(t);
  }, [onu.data?.wan_derive_pending, onu.dataUpdatedAt]);
  /** Satu-satunya identitas untuk semua operasi: serial dari respons detail. */
  const serial = onu.data?.serial_number ?? "";
  /** IP terbaca device (POST /api/onus/{id}/refresh-ip, sumber `show gpon remote-onu
   *  ip-host`) untuk tautan buka tab baru. `liveIp` = IP VLAN management (Mgmt IP),
   *  `liveWanIp` = IP host di VLAN non-management (Setup WAN). null = belum terbaca. */
  const [liveIp, setLiveIp] = useState<string | null>(null);
  const [liveWanIp, setLiveWanIp] = useState<string | null>(null);
  const fetchIp = () => {
    const id = onu.data?.id;
    if (!id) return;
    // ONU tidak online atau OLT tidak terjangkau: membaca IP ke device
    // hanya akan gagal dan menimpa IP terakhir dengan kekosongan. IP yang
    // tampil tetap bacaan terakhir dari cache (prototipe putaran 15).
    const cur = onu.data;
    if (!cur || cur.status !== "online" || cur.admin_state === "disabled"
        || (cur.olt_status ?? "online") !== "online") return;
    api<{ ip_address: string | null; wan_ip_address: string | null }>(
      `/api/onus/${id}/refresh-ip`, { method: "POST" })
      .then((r) => {
        setLiveIp(r.ip_address ?? null);
        setLiveWanIp(r.wan_ip_address ?? null);
        /* Bacaan berhasil membatalkan nota kegagalan baca IP
           sebelumnya: tanpa ini banner peringatan menetap di
           atas IP yang baru terbaca. Nota hasil aksi lain tidak
           disentuh. */
        setNoteState((old) => (old && old.warn && old.text.startsWith("Failed to read the device IP") ? null : old));
      })
      // Jangan diam-diam: kalau pembacaan IP gagal, operator harus tahu bahwa
      // IP yang tampil masih dari cache, bukan hasil baca device terbaru.
      .catch((e: Error) => setNote(`Failed to read the device IP: ${e.message}`, true));
  };
  // Refresh IP HANYA saat dibuka bila salah satu kolom masih kosong di cache DB — satu
  // POST mengisi dua-duanya (`ip_address` management + `wan_ip_address` non-management);
  // kalau sudah ada, tampilkan langsung dari cache, jangan tunggu SSH ke OLT.
  useEffect(() => {
    if (onu.data?.id && (!onu.data?.ip_address || !onu.data?.wan_ip_address)) fetchIp();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onu.data?.id]);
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
    placeholderData: keepPreviousData,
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
    placeholderData: keepPreviousData,
  });
  /** Jumlah port Ethernet/SSID/VoIP/CATV berasal dari katalog ONU Types (master data nyata),
   *  bukan angka hardcode per tipe. */
  const onuTypes = useQuery({
    queryKey: ["onu-types"], queryFn: () => api<OnuType[]>("/api/onu-types"),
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
    mutationFn: (view: DiagView) =>
      api<{ job_id: number }>(`/api/onus/${serial}/diagnostics`, { method: "POST", json: { view } }),
    onSuccess: (r, view) => {
      setDiagView(view);
      setDiagJobId(r.job_id);
    },
    onError: (e: Error) => {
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
    diagJobId !== null && !diagJob.isError && !(diagJob.data && DONE.has(diagJob.data.status));
  const diagRunning = diag.isPending || diagJobActive;

  /** Running-config sukses = backend sudah menyinkronkan mode WAN/PPPoE ke DB: refresh ONU. */
  const diagDone = diagJob.data?.status === "success" && diagView === "running" ? diagJob.data.id : null;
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

  // Param numerik 0 bukan ID sah: halaman tidak ditemukan, bukan
  // permintaan yang pasti gagal. Param serial tetap lewat endpoint
  // serial; galat 404 di bawah juga berakhir di halaman ini.
  if (isNumericId(routeKey) && Number(routeKey) <= 0) {
    return <NotFoundPage title="ONU not found" detail="The ONU number in this address is invalid." />;
  }
  if (onu.isPending) return <OnuDetailSkeleton />;
  if ((onu.isError || !onu.data) && !onu.data) {
    if (onu.error instanceof ApiError && onu.error.status === 404) {
      return <NotFoundPage title="ONU not found" detail="The ONU you are looking for does not exist or has been deleted." />;
    }
    return <ErrorPage title="ONU Details" message={onu.error?.message ?? "Failed to load the ONU"} onRetry={() => onu.refetch()} retryBusy={onu.isFetching} />;
  }
  const d = onu.data;
  const ipLive = liveIp ?? d.ip_address;
  const wanIpLive = liveWanIp ?? d.wan_ip_address;
  // Katalog dicocokkan UTAMA lewat ID; nama hanya fallback bila ID tidak ada (nama
  // usang tidak boleh mengalahkan ID yang valid).
  // Keadaan katalog diteruskan ke kartu device keras: katalog
  // yang masih memuat atau gagal tanpa data tidak boleh tampil
  // sebagai "type not registered yet" (putaran 89). Data lama yang
  // masih ada saat refresh gagal tetap sah (ready).
  const catalogState = onuTypes.data ? "ready" as const
    : onuTypes.isError ? "error" as const : "pending" as const;
  const specs = (onuTypes.data ?? []).find((t) => t.id === d.onu_type_id)
    ?? (d.onu_type_id === null
      ? (onuTypes.data ?? []).find((t) => t.name.toLowerCase() === (d.onu_type ?? "").toLowerCase())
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
    diag.mutate(view);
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
    diagRunning && diagJob.data?.status === "pending" ? (diagJob.data?.error_message ?? "") : "";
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
    if (diagJob.data?.status === "failed") {
      return `Job #${diagJob.data.id} failed: ${diagJob.data.error_message ?? "no description"}`;
    }
    return `Waiting for the "${DIAG_LABEL[diagView ?? "status"]}" read job result from the OLT…`;
  };

  /** Data yang dipakai modal aksi: subset detail, tanpa menyalin seluruh tipe halaman. */

  const modalOnu: ModalOnu = {
    id: d.id, serial_number: d.serial_number, onu_type_id: d.onu_type_id,
    external_id: d.external_id, olt_id: d.olt_id, olt_name: d.olt_name,
    slot: d.slot, port: d.port, onu_index: d.onu_index, onu_mode: d.onu_mode, wan_mode: d.wan_mode, pppoe_username: d.pppoe_username,
    wan_vlan: d.wan_vlan ?? null, pppoe_password: d.pppoe_password ?? null,
    config_method: d.config_method ?? "omci", wan_ip_address: d.wan_ip_address ?? null,
    mgmt_ip_mode: d.mgmt_ip_mode, mgmt_vlan: d.mgmt_vlan ?? null,
    wan_remote_access: d.wan_remote_access ?? false, ip_address: ipLive,
    download_profile_name: d.download_profile_name, upload_profile_name: d.upload_profile_name,
    download_speed_profile_id: d.download_speed_profile_id, upload_speed_profile_id: d.upload_speed_profile_id,
    zone_id: d.zone_id, splitter_id: d.splitter_id, splitter_port: d.splitter_port,
    name: d.name, customer_name: d.customer_name, address: d.address, contact: d.contact,
    latitude: d.latitude, longitude: d.longitude,
    attached_vlans: attachedVlanNumbers(d),
    port_configs: d.port_configs ?? null,
  };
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
      {onu.isError && <StaleBanner className="mb-0" onRetry={() => onu.refetch()} busy={onu.isFetching} />}

      {note && (
        <NoticeBanner tone={note.warn ? "warn" : "neutral"} role="status">{note.text}</NoticeBanner>
      )}

      {/* Baris kepala: navigasi kembali (desktop saja, mobile sudah punya
          tombol kembali di top bar) dan satu-satunya tombol Refresh dari
          OLT di kanan atas. */}
      <div className="flex flex-wrap items-center gap-x-2 gap-y-3">
        <BackLink to="/configured" label="Configured" className="hidden lg:inline-flex" />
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
          <Button size="sm" variant="secondary" disabled={onu.isFetching} busy={onu.isFetching} className="max-md:grow"
                  onClick={() => {
                    onu.refetch(); fetchIp();
                    if (d.status !== "online" || d.admin_state === "disabled") {
                      /* last_seen_at kosong berarti never
                         online: kalimat lama berakhir "data
                         terakhir ." tanpa waktu apa pun
                         (putaran 131). */
                      setNote(d.last_seen_at
                        ? `The ONU is not online; the data shown is the last data from ${fmtDateTime(d.last_seen_at)}.`
                        : "The ONU is not online and has never been online; the data shown is the last stored data.", true);
                    }
                  }}>
            {onu.isFetching ? "Loading…" : "Refresh from OLT"}
          </Button>
        </div>
      </div>

      {(d.olt_status ?? "online") !== "online" && (
        /* Keluarga banner bersama (semibold, sm:px-5) seperti
           banner tak terjangkau Detail OLT dan Graph Data
           (putaran 111). */
        <NoticeBanner tone="down">
          OLT {d.olt_name} is {oltDownAdjective(d.olt_status ?? "")}.{" "}
          {d.olt_last_sync_at
            ? <>The data below is the last synced data from {fmtDateTime(d.olt_last_sync_at)};{" "}</>
            : "The OLT has never synced; "}
          {/* Area klik diperluas pola tautan DRow (-my-2.5 py-2.5):
              tautan inline polos hanya setinggi baris teks 17px di
              mobile (probe putaran 93), margin negatif menjaga
              tinggi baris banner tidak berubah. */}
          <Link className="-my-2.5 inline-flex min-h-11 items-center py-2.5 font-medium underline lg:min-h-10" to={`/olt/${d.olt_id}`}>Open OLT details to sync</Link>.
        </NoticeBanner>
      )}

      <OnuHeaderCard d={d} specs={specs} catalog={catalogState} onCatalogRetry={() => onuTypes.refetch()} />

      {/* items-start: kartu Informasi memeluk isinya, bukan meregang
          setinggi kartu Status-Layanan yang lebih tinggi dan
          menyisakan ruang kosong di dalam bingkainya (tangkapan
          putaran 121: sekitar 180px kosong di dasar kartu kiri). */}
      <div className="entrance grid items-start gap-6 lg:grid-cols-12">
        <OnuIdentityCard d={d} onuIf={onuIf} isManager={isManager} onAction={setModal} />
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

      <OnuDiagnosticsPanel
        d={d}
        live={live} onToggleLive={() => { setLive(!live); setLivePaused(false); }}
        livePaused={livePaused} onTogglePause={() => setLivePaused(!livePaused)}
        diagView={diagView} diagRunView={diagRunView} diagJobId={diagJobId}
        diagStatus={diagStatus} diagSecs={diagSecs} diagMsg={diagMsg} diagQueueMsg={diagQueueMsg}
        diagRunning={diagRunning} diagText={diagText()} diagOutput={diagOutput} diagCommand={diagCommand}
        diagFailed={diagJob.isError || diagJob.data?.status === "failed"}
        isManager={isManager} onRunDiag={runDiag}
        tr069Open={tr069Open} onToggleTr069={() => setTr069Open(!tr069Open)} tr069JobId={tr069JobId}
        trafficPoints={traffic.points} trafficError={traffic.error}
        latest={latest} liveMax={liveMax}
      />

      <OnuOpticalCard
        range={range} srange={srange}
        onRange={pickRange("range", setRange)} onSrange={pickRange("srange", setSrange)}
        signal={signal} trafficHistory={trafficHistory} serial={serial}
      />

      <OnuSpeedProfileCard d={d} onAction={setModal} />

      <div className="grid items-start gap-6">
        <OnuHardwareCard d={d} specs={specs} onAction={setModal} catalog={catalogState} onCatalogRetry={() => onuTypes.refetch()} />
      </div>

      <OnuExtraServicesCard specs={specs} onAction={setModal} catalog={catalogState} onCatalogRetry={() => onuTypes.refetch()} />

      <OnuActionsCard d={d} logs={logs} isManager={isManager} onAction={setModal} />

      {/* Bar aksi melayang mobile (Reboot / Resync config / Semua aksi)
          DIHAPUS 2026-12-01 21:20 WIB atas perintah pemilik: aksi yang sama
          sudah ada di seksi Aksi ONU di halaman ini, bar melayang hanya
          menduplikasinya dan memakan ruang di atas bottom bar. */}

      {/* Semua modal aksi ONU dirender satu kali di sini; isinya dipilih oleh `modal`. */}
      <Suspense fallback={null}>
        <OnuActionModals state={modal} onu={modalOnu} onClose={() => setModal(null)}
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
        <PrimaryVlanModal serial={onu.data.serial_number} oltId={onu.data.olt_id}
                          currentVlanId={onu.data.vlan_id}
                          onClose={() => setVlanPrimerOpen(false)}
                          onDone={(text) => { setNote(text); toast.success(text); }} />
      )}
      {tr069ProfileOpen && onu.data && (
        <Tr069ProfileModal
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
