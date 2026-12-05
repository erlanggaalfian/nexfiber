/** Detail ONU — PRD 3.4.6. Komposisi tipis (Tahap 2A): data/state/job/modal
 *  tinggal di halaman ini; tiap section dirender sub-komponen di
 *  `components/onu/detail/` (Header, Service, Diagnostics, Optical, Hardware).
 *  Isi, urutan, dan perilaku tidak berubah dari satu halaman sebelumnya.
 *
 *  Tata letak mengikuti mock pemilik `onu-detail-mock.html` (grid label rata-kanan bold /
 *  nilai): bagian atas BLOK `Status Perangkat` full-width (grid metrik optik 3 sel +
 *  kartu telemetri 5 baris) → dua kolom `Identitas` | `Jaringan & Layanan`
 *  (`lg:col-span-6`) → section `Diagnostik` gaya mock (judul + sub di kolom 140px, tombol
 *  operasi kiri-kanan judul, + panel LIVE realtime saat LIVE aktif) → section
 *  `Trafik & Histori Sinyal` (dua kartu grafik + toggle rentang) → tabel Profil
 *  Kecepatan → Port Ethernet → WiFi →
 *  Layanan (VoIP/IPTV/CATV) → Aksi siklus hidup → Log aksi.
 *
 *  Label baris mengikuti TABEL RENAME pemilik (Bahasa Indonesia: `Tipe ONU`,
 *  `Preset konfigurasi`, `VLAN terpasang`, `Mode ONU`, `Setup WAN`, ...); akronim teknis
 *  (OLT/ONU/SN/PPPoE/TR069/VLAN/WiFi/IP) tetap. Kredensial PPPoE DUA baris terpisah
 *  (`Nama pengguna PPPoE` / `Kata sandi PPPoE`); kata sandi mask default `**********` dengan
 *  satu tombol mata.
 *
 *  Penyesuaian pemilik terhadap desain acuan (sengaja TIDAK diikuti):
 *  - Shelf/Board, Slot, Port, GPON channel, Tx ONU, suhu, tegangan, MAC TIDAK ditampilkan
 *    (dijaga `tests/onu-detail.check.mjs`: field dan label baris itu tidak boleh
 *    dirender). Audit §5C (2026-11-30) sempat meminta Tx ONU, Suhu, dan Voltase
 *    masuk grid metrik optik, tetapi permintaan itu TIDAK dijalankan karena
 *    bertentangan dengan keputusan pemilik yang dijaga tes tersebut — grid optik
 *    hanya berisi metrik yang diizinkan (RX ONU, OLT RX, Jarak kabel);
 *  - Rx null = "LOS", tidak pernah digambar sebagai angka (mis. −30) yang tidak dibaca;
 *  - kolom identitas yang memang kosong ditulis `None` miring seperti acuan; baris
 *    spesifikasi koneksi memakai `Inactive`/"—" sesuai aturan pemilik;
 *  - baris kredensial PPPoE hanya muncul saat `wan_mode === "pppoe"`; username tampil apa
 *    adanya dari backend dan kata sandi selalu mask default (buka lewat tombol mata; tanpa
 *    nilai dari backend: `Hanya untuk manager`);
 *  - `Pps`/`Avg size` di panel LIVE = "—": kontrak counter backend hanya octet, tidak ada
 *    counter paket. Tidak ada OID/CLI baru yang ditambahkan ke perangkat untuk ini;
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
 *  components/crud.tsx, StatusBadge/Panel dari components/data.tsx. Bucket sinyal
 *  tidak pernah dihitung ulang di halaman ini.
 *
 *  Semua aksi ke perangkat = job: tombol hanya membuat job lalu menunggu statusnya. TANPA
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
import { BackLink, ErrorPage, NotFoundPage, Skeleton, StaleBanner, fmtDateTime, validRxDbm } from "../components/data";

/** Sampel sah terakhir dari riwayat sinyal yang sudah dimuat halaman:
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
import { JobTrace } from "../components/crud";
import { ModalShell, Row, Select } from "../components/onu/modals/ModalShell";
import { Button } from "../components/ui/button";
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
 *  dari sampel LIVE sebelumnya (hanya trafik sejak 2026-12-03; panggilan
 *  pertama backend membaca counter dua kali supaya laju langsung ada).
 *
 *  - berhenti total saat `enabled` false dan saat unmount; hasil fetch yang
 *    datang terlambat diabaikan lewat flag `alive`;
 *  - dijeda saat tab tidak terlihat dan saat `paused` (titik sesi dipertahankan);
 *  - laju null (counter reset) tidak digambar sebagai titik;
 *  - backend mengoalesensi bacaan dalam jendela 1 detik: sampel yang sama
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
          setError("Cap waktu sampel LIVE tidak sah, sampel dilewati.");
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
        setError(e instanceof Error ? e.message : "Gagal membaca sampel LIVE");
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

/** Ubah VLAN primer (onu.vlan_id) lewat job set_onu_vlan — endpoint ini sebelumnya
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
  // Pemilih VLAN hanya menawarkan VLAN aktif: baris nonaktif adalah
  // VLAN yang gagal ter-push ke OLT dan belum bisa dipakai ONU.
  const rows = (vlans.data ?? []).filter((v) => v.is_active && (v.olt_id === oltId || v.olt_id == null));
  if (jobId !== null) {
    return (
      <ModalShell title={`Job ubah VLAN primer #${jobId}`} icon={<Tag size={16} aria-hidden />}
                  onClose={() => { onDone(`Job ubah VLAN primer #${jobId} dibuat.`); onClose(); }}
                  closeLabel="Tutup">
        <JobTrace jobId={jobId} />
      </ModalShell>
    );
  }
  const dirty = selected !== (currentVlanId != null ? String(currentVlanId) : "");
  return (
    <ModalShell title="Ubah VLAN primer" icon={<Tag size={16} aria-hidden />} onClose={onClose} action="Simpan"
                busy={save.isPending} error={save.error?.message ?? null} dirty={dirty}
                disabled={!selected || Number(selected) === currentVlanId || vlans.isPending}
                disabledReason={vlans.isPending ? "Memuat daftar VLAN…"
                  : vlans.isError ? "Daftar VLAN gagal dimuat."
                  : !selected ? "Pilih VLAN dulu." : undefined}
                onSubmit={() => save.mutate()}>
      <Row label="VLAN">
        {vlans.isPending ? (
          <p className="text-sm text-muted" role="status">Memuat daftar VLAN…</p>
        ) : (
          <Select value={selected} onChange={setSelected} label="VLAN" placeholder="Pilih VLAN…" mono autoFocus>
            {rows.map((v) => (
              <option key={v.id} value={v.id}>VLAN {v.vlan_id}{v.name ? ` · ${v.name}` : ""}</option>
            ))}
          </Select>
        )}
      </Row>
      {/* Daftar kosong harus jujur: pemilih tanpa pilihan dan Simpan
          mati tanpa penjelasan terlihat seperti popup rusak. */}
      {!vlans.isPending && !vlans.error && rows.length === 0 && (
        <p className="mt-2 text-sm text-muted" role="status">
          Belum ada VLAN aktif untuk OLT ini. Aktifkan VLAN di Detail OLT dulu.
        </p>
      )}
      {vlans.error && <p className="mt-2 text-xs text-down">{vlans.error.message}</p>}
    </ModalShell>
  );
}

export function OnuDetail() {
  const { id: routeKey = "" } = useParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { isManager } = useAuth();
  /** Rentang tiap kartu grafik = state lokal toggle (24 jam / 7 hari / 30 hari); memilih
   *  rentang di kartu Trafik tidak mengubah kartu Sinyal, begitu pula sebaliknya. Sumber
   *  data tetap endpoint histori/sinyal yang ada — rentang lain menampilkan apa adanya.
   *  Nilai awal dibaca dari query URL `?range` / `?srange` (deep-link), lalu ditulis balik
   *  saat toggle dipakai — state tetap lokal, URL hanya untuk membagikan tautan. */
  const [params, setParams] = useSearchParams();
  const rangeFromUrl = (key: string): RangeKey => {
    const v = params.get(key);
    return v === "48h" || v === "7d" || v === "30d" ? v : "24h";
  };
  const [range, setRange] = useState<RangeKey>(() => rangeFromUrl("range"));
  const [srange, setSrange] = useState<RangeKey>(() => rangeFromUrl("srange"));
  /** Tulis balik rentang ke URL (replace, tanpa entri history baru). */
  const pickRange = (key: "range" | "srange", set: (v: RangeKey) => void) => (v: RangeKey) => {
    set(v);
    setParams((p) => {
      const next = new URLSearchParams(p);
      next.set(key, v);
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
  /** Waktu mulai pembacaan (ms epoch) untuk penghitung detik; tetap sama saat job_id datang. */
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
    // (API mati belasan detik) tidak boleh menahan skeleton
    // selama backoff bawaan 1-2 detik berlapis; pulih secepat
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
  /** IP terbaca perangkat (POST /api/onus/{id}/refresh-ip, sumber `show gpon remote-onu
   *  ip-host`) untuk tautan buka tab baru. `liveIp` = IP VLAN management (Mgmt IP),
   *  `liveWanIp` = IP host di VLAN non-management (Setup WAN). null = belum terbaca. */
  const [liveIp, setLiveIp] = useState<string | null>(null);
  const [liveWanIp, setLiveWanIp] = useState<string | null>(null);
  const fetchIp = () => {
    const id = onu.data?.id;
    if (!id) return;
    // ONU tidak online atau OLT tidak terjangkau: membaca IP ke perangkat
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
      })
      // Jangan diam-diam: kalau pembacaan IP gagal, operator harus tahu bahwa
      // IP yang tampil masih dari cache, bukan hasil baca perangkat terbaru.
      .catch((e: Error) => setNote(`IP perangkat gagal dibaca: ${e.message}`, true));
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
  });
  const logs = useQuery({
    queryKey: ["onu", serial, "logs"],
    queryFn: () => api<OnuLog[]>(`/api/onus/${serial}/logs?limit=50`),
    enabled: serial !== "",
    retry: noRetryMissing,
  });
  /** Histori trafik dari sampel tersimpan (tanpa menyentuh OLT) — rentang sama dengan
   *  kartu sinyal supaya satu pemilih rentang mengatur kedua grafik. */
  const trafficHistory = useQuery({
    queryKey: ["onu", serial, "traffic-history", range],
    queryFn: () =>
      api<TrafficHistoryPoint[]>(`/api/onus/${serial}/traffic/history?range=${range}`),
    enabled: serial !== "",
    retry: noRetryMissing,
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
        // ("masih diproses") vs ONU belum ter-provisioning ("not provisioned yet").
        setDiagMsg(e.message.includes("not provisioned")
          ? "ONU ini belum ter-provisioning (belum ada posisi ONU di perangkat)."
          : "Pembacaan untuk ONU ini masih berjalan, tunggu selesai.");
        return;
      }
      setNote(e.message, true);
    },
  });

  /** Satu job diagnostik butuh ~4-8 detik di OLT, jadi tombol harus mati sampai job SELESAI
   *  (success/failed/cancelled), bukan hanya selama request POST. Polling job berhenti sendiri
   *  saat status selesai (useJob di lib/jobs.ts). */
  const diagJobActive =
    diagJobId !== null && !diagJob.isError && !(diagJob.data && DONE.has(diagJob.data.status));
  const diagRunning = diag.isPending || diagJobActive;

  /** Running-config sukses = backend sudah menyinkronkan mode WAN/PPPoE ke DB: muat ulang ONU. */
  const diagDone = diagJob.data?.status === "success" && diagView === "running" ? diagJob.data.id : null;
  useEffect(() => {
    if (diagDone !== null) qc.invalidateQueries({ queryKey: ["onu"] });
  }, [diagDone, qc]);

  /** Penghitung detik berjalan selama pembacaan, dihitung dari waktu klik. */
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
    return <NotFoundPage title="ONU tidak ditemukan" detail="Nomor ONU pada alamat ini tidak sah." />;
  }
  if (onu.isPending) return <Skeleton text="Memuat detail ONU…" rows={6} />;
  if ((onu.isError || !onu.data) && !onu.data) {
    if (onu.error instanceof ApiError && onu.error.status === 404) {
      return <NotFoundPage title="ONU tidak ditemukan" detail="ONU yang dicari tidak ada atau sudah dihapus." />;
    }
    return <ErrorPage title="Detail ONU" message={onu.error?.message ?? "Gagal memuat ONU"} onRetry={() => onu.refetch()} retryBusy={onu.isFetching} />;
  }
  const d = onu.data;
  const ipLive = liveIp ?? d.ip_address;
  const wanIpLive = liveWanIp ?? d.wan_ip_address;
  // Katalog dicocokkan UTAMA lewat ID; nama hanya fallback bila ID tidak ada (nama
  // usang tidak boleh mengalahkan ID yang valid).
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
  /** Alasan antrean saat job masih pending (mis. "Menunggu sesi CLI OLT yang sedang
   *  dipakai", ditulis worker saat requeue_unpenalized): tampil apa adanya. Hanya saat
   *  pending — setelah sukses, error_message lama tetap menempel di baris job. */
  const diagQueueMsg =
    diagRunning && diagJob.data?.status === "pending" ? (diagJob.data?.error_message ?? "") : "";
  const diagText = () => {
    if (diagRunning) {
      return `Sedang membaca dari OLT… ${diagSecs} detik`;
    }
    if (diagOutput && (diagOutputView === null || diagOutputView === diagView)) return diagOutput;
    if (diagJob.data?.status === "failed") {
      return `Job #${diagJob.data.id} gagal: ${diagJob.data.error_message ?? "tanpa keterangan"}`;
    }
    return `Menunggu hasil job pembacaan "${DIAG_LABEL[diagView ?? "status"]}" dari OLT…`;
  };

  /** Data yang dipakai modal aksi: subset detail, tanpa menyalin seluruh tipe halaman. */

  const modalOnu: ModalOnu = {
    id: d.id, serial_number: d.serial_number, onu_type_id: d.onu_type_id,
    external_id: d.external_id, olt_id: d.olt_id, olt_name: d.olt_name,
    slot: d.slot, port: d.port, onu_mode: d.onu_mode, wan_mode: d.wan_mode, pppoe_username: d.pppoe_username,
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
    <div className="space-y-5">
      {/* Judul halaman hanya untuk pembaca layar: teksnya diminta dihapus dari tampilan
          (desktop maupun mobile), heading dipertahankan demi hierarki aksesibilitas. */}
      <h1 className="sr-only">Detail ONU</h1>

      {onu.isError && <StaleBanner onRetry={() => onu.refetch()} busy={onu.isFetching} />}

      {note && (
        <p className={`rounded-xl border px-4 py-3 text-sm font-semibold ${note.warn ? "border-warn/30 bg-warn/10 text-warn" : "border-line bg-sunken text-ink"}`}
           role="status">{note.text}</p>
      )}

      {/* Baris kepala: navigasi kembali (desktop saja, mobile sudah punya
          tombol kembali di top bar) dan satu-satunya tombol Muat ulang dari
          OLT di kanan atas. */}
      <div className="flex flex-wrap items-center gap-2">
        <BackLink to="/configured" label="Configured" className="hidden lg:inline-flex" />
        <div className="ml-auto flex items-center gap-2 max-md:w-full">
          {live && (
            <span className="font-mono-num text-xs text-brand-text">muat ulang otomatis tiap {LIVE_MS / 1000} detik</span>
          )}
          <Button size="sm" variant="secondary" disabled={onu.isFetching} busy={onu.isFetching} className="max-md:grow"
                  onClick={() => {
                    onu.refetch(); fetchIp();
                    if (d.status !== "online" || d.admin_state === "disabled") {
                      setNote(`ONU belum online, data yang tampil adalah data terakhir ${d.last_seen_at ? fmtDateTime(d.last_seen_at) : ""}.`, true);
                    }
                  }}>
            {onu.isFetching ? "Memuat…" : "Muat ulang dari OLT"}
          </Button>
        </div>
      </div>

      {(d.olt_status ?? "online") !== "online" && (
        <p className="rounded-xl border border-down/30 bg-down/10 px-4 py-3 text-sm text-down" role="alert">
          OLT {d.olt_name} tidak terjangkau. Data di bawah adalah data terakhir sinkron{" "}
          {d.olt_last_sync_at ? fmtDateTime(d.olt_last_sync_at) : "belum pernah"};{" "}
          <Link className="font-medium underline" to={`/olt/${d.olt_id}`}>buka Detail OLT untuk sinkron</Link>.
        </p>
      )}

      <OnuHeaderCard d={d} specs={specs} />

      <div className="entrance grid gap-5 lg:grid-cols-12">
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

      <div className="grid items-start gap-5">
        <OnuHardwareCard d={d} specs={specs} onAction={setModal} />
      </div>

      <OnuExtraServicesCard specs={specs} onAction={setModal} />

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
                           setNote(r?.detail ?? `Aksi ${kind} terkirim.`);
                         }} />
      </Suspense>
      {vlanPrimerOpen && onu.data && (
        <PrimaryVlanModal serial={onu.data.serial_number} oltId={onu.data.olt_id}
                          currentVlanId={onu.data.vlan_id}
                          onClose={() => setVlanPrimerOpen(false)} onDone={setNote} />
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
