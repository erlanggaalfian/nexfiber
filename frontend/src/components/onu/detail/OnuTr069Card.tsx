/** Panel TR-069 Detail ONU: profil ACS, data device GenieACS, dan aksi
 *  job (pasang/lepas profil via CLI OLT; refresh/reboot/reset/ubah
 *  parameter via NBI). Tanpa optimistic update: hasil job tampil lewat
 *  JobTrace dan data di-refresh sesudah job selesai.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Children, cloneElement, isValidElement, useEffect, useId, useRef, useState } from "react";
import {
  ArrowClockwise, Broadcast, CaretDown, ChartLine, Globe, Info,
  MagnifyingGlass, PhoneCall, PlugsConnected, ShareNetwork,
  ShieldCheck, Users,
} from "@phosphor-icons/react";
import { Confirm, FilterStateNote, JobTrace, MetaSegments, cardMetaNext, cardTitle, input, tableScrollLg, skeletonTitle, chipWrapRow, btnWide, formActionsEnd, monoBreak, mutedText, mutedTextXs, skeletonIcon, strongInk, titleSm } from "../../crud";
import { Help, HelpPanel, ModalShell, PasswordInput, Radios, Row as ModalRow, Select, fieldError, fieldHint } from "../modals/ModalShell";
import { BytesText, ErrorState, NoticeBanner, PctValue, StaleBanner, UptimeValue, dashSr, fmt1, fmtAgo, fmtDateTime, ipv4HostValid, ipv4ToNum, ipv4Valid, netmaskPrefix, orDashSr, pluralUnit, staticTrioErrors } from "../../data";
import { Button } from "../../ui/button";
import { IconTile } from "../../ui/KpiCard";
import { TonePill } from "../../ui/StatusBadge";
import { useToast } from "../../ui/Toast";
import {
  ApiError, api, type OnuDetail, type OnuTr069, type Tr069Profile, type Vlan,
} from "../../../lib/api";
import { useJob } from "../../../lib/jobs";
import { ROW_GAP, Section, breakableUnderscore, dash, insetPanel } from "./shared";

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  /* Kolom label dan tipografi mengikuti DRow (140px, semibold 12px)
     supaya baris baca TR-069 segaris vertikal dengan baris Detail
     ONU lain di halaman yang sama; nilai token panjang tanpa spasi
     patah di tepi kartu lewat overflow-wrap anywhere. Di mobile label
     menumpuk di atas nilai seperti DRow dan ERow: kolom label 140px
     sebaris menyisakan nilai sempit yang patah berkali-kali (mis.
     ACS Device) dan ritme baris baca jadi beda of baris sunting. */
  /* Celah kolom ROW_GAP bersama, bukan literal 18px salinan:
     dua salinan token yang sama menyimpang diam-diam saat
     salah satu diubah (DRY). */
  return (
    <div className={`grid gap-y-1 py-2 sm:grid-cols-[140px_minmax(0,1fr)] sm:items-baseline ${ROW_GAP}`}>
      <span className="text-xs font-semibold leading-[19px] text-muted">{label}</span>
      <span className="min-w-0 text-sm leading-[19px] [overflow-wrap:anywhere]">{children}</span>
    </div>
  );
}

/** Nilai mono bersegmen (MAC, IP, signal): segmen utuh pola meta kartu
 *  mobile, pemisah menempel di akhir segmen sebelumnya seperti
 *  MetaSegments (putaran 96): penempelan di awal segmen berikutnya
 *  (putaran 65) membuat segmen yang membungkus membuka baris baru
 *  dengan "·" yatim, kelas cacat yang sama dengan kartu Users. */
function Segs({ parts }: { parts: React.ReactNode[] }) {
  return (
    <span className={chipWrapRow}>
      {parts.map((p, i) => (
        /* Segmen kosong persis strip diredupkan seperti
           penanda kosong lain: strip tinta di antara nilai
           mono terbaca nilai terbaca nol (putaran 159).
           String polos (MAC, IP) mono; segmen terstruktur
           membawa kata sans dan angka mono sendiri supaya
           kata "signal/channel" tidak ikut mono (putaran 163). */
        <span key={i} className="whitespace-nowrap">{typeof p === "string" ? (p === "—" ? dashSr("not read yet") : <span className="font-mono-num">{p}</span>) : p}{i < parts.length - 1 && <span aria-hidden>{"\u00A0·"}</span>}</span>
      ))}
    </span>
  );
}

/* Connection name WAN ("2_INTERNET_R_VID_15") di ringkasan kepala kartu
 *  memakai breakableUnderscore bersama (shared.tsx): patah sesudah
 *  garis bawah di batas token, bukan di tengah token (putaran 101,
 *  disatukan putaran 107 supaya blok identitas memakai logika sama).
 *  MetaSegments bersama tidak diubah. */

const yesNo = (v: boolean | null | undefined) => (v == null ? dashSr("not read yet") : v ? "Yes" : "No");
/* Ukuran byte memakai formatBytes bersama di components/data. */
const fmtSpeed = (v: unknown) => {
  const s = dash(v);
  if (s === "—") return dashSr("speed not read yet");
  const m = s.match(/^(?:Auto_)?(\d+)$/);
  /* "(otomatis)" bahasa UI yang sama dengan pilihan ESelect
     dan label Speed Uplink: "(auto)" lama satu-satunya
     sisa Inggris di segmen port ini (putaran 161). Angka
     mono, kata akhiran sans seperti SpeedValue Uplink. */
  if (!m) return s;
  return <><span className="font-mono-num">{m[1]}</span> Mbps{s.startsWith("Auto") ? " (auto)" : ""}</>;
};
/* Dupleks satu bahasa dengan duplexLabel tab Uplink
   ("full/half/auto duplex"): token "Half/Full"
   mentah dan akhiran "(auto)" tidak tampil apa adanya. */
const fmtDuplex = (v: unknown) => {
  const s = dash(v);
  if (s === "—") return dashSr("duplex not read yet");
  if (s === "Auto_Half") return "half duplex (auto)";
  if (s === "Auto_Full") return "full duplex (auto)";
  if (s === "Half") return "half duplex";
  if (s === "Full") return "full duplex";
  if (s === "Auto") return "auto duplex";
  return s;
};
/* Status device TR-069 (LAN/WLAN/suara) sebagai kapsul
   Indonesia satu bahasa dengan LinkChip Uplink dan StatusCell
   Kartu OLT: token mentah "Up"/"Registered" tidak tampil apa
   adanya, kosong jujur "Unknown" bukan pill strip,
   kosakata tak dikenal tampil apa adanya di tooltip judul
   kapsulnya (putaran 161). */
function tr069StatusLabel(status: unknown): { label: string; tone: "up" | "idle" | "down"; title?: string } {
  const raw = typeof status === "string" ? status.trim() : "";
  const key = raw.toLowerCase();
  if (key === "up") return { label: "Active", tone: "up" };
  if (key === "registered") return { label: "Registered", tone: "up" };
  if (key === "connected") return { label: "Connected", tone: "up" };
  if (key === "down" || key === "lowerlayerdown") return { label: "Inactive", tone: "down" };
  if (key === "disconnected") return { label: "Disconnected", tone: "down" };
  if (key === "error") return { label: "Error", tone: "down" };
  if (key === "disabled") return { label: "Inactive", tone: "idle" };
  if (key === "registering") return { label: "Registering", tone: "idle" };
  if (key === "unregistered") return { label: "Not registered yet", tone: "idle" };
  if (key === "connecting") return { label: "Connecting", tone: "idle" };
  if (key === "disconnecting" || key === "pendingdisconnect") return { label: "Disconnecting", tone: "idle" };
  if (key === "unconfigured") return { label: "Not configured yet", tone: "idle" };
  if (key === "dormant") return { label: "Dormant", tone: "idle" };
  if (key === "notpresent") return { label: "Not installed", tone: "idle" };
  /* "Unknown" satu bahasa dengan kapsul tak dikenal
     Uplink/Kartu OLT: "Unknown" lama di baris Status
     WAN satu-satunya varian (putaran 161). */
  if (key === "" || key === "unknown") return { label: "Unknown", tone: "idle", title: raw || undefined };
  return { label: raw, tone: "idle" };
}
function Tr069StatusPill({ status }: { status: unknown }) {
  const s = tr069StatusLabel(status);
  return <TonePill tone={s.tone} title={s.title}>{s.label}</TonePill>;
}
/* Connection type WAN token device ("IP_Routed") tampil
   bahasa Mode ONU aplikasi (Routing/Bridging): token
   bergaris bawah mentah terbaca nilai belum diterjemahkan
   (putaran 161). Tak dikenal tampil apa adanya. */
const connTypeLabel = (v: unknown) => {
  const s = typeof v === "string" ? v.trim() : "";
  if (!s) return dashSr("type not read yet");
  const key = s.toLowerCase();
  if (key === "ip_routed") return "IP Routing";
  if (key === "ip_bridged") return "IP Bridging";
  if (key === "pppoe_bridged") return "PPPoE Bridging";
  if (key === "pppoe_relay") return "PPPoE Relay";
  if (key === "l2tp_relay") return "L2TP Relay";
  return s;
};
/* Angka mono kata sans untuk nilai majemuk (putaran 163):
   satuan MB/%/dBm dan kata hari/jam/mnt tidak ikut mono.
   Tanpa bacaan tampil DASH redup seperti orDash di baris
   yang sama, bukan strip tinta mono (putaran 159). */
const ramNode = (kb: unknown) => {
  const n = typeof kb === "number" ? kb : Number(kb);
  return Number.isFinite(n) ? <><span className="font-mono-num">{Math.round(n / 1024)}</span> MB</> : dashSr("not read yet");
};
/* Uptime kini UptimeValue bersama di data.tsx (putaran 165):
   pemisahan token fmtUptime lokal lama menyalin bahasa
   mono/sans yang sama dengan Informasi OLT dan Monitoring. */

/** Label indeks interface WAN "2.1" diturunkan of path device
 *  (WANConnectionDevice.2.WANIPConnection.1), bukan of field index
 *  ringkasan: pohon ACS yang belum lengkap bisa memberi index kosong
 *  atau bukan angka, dan judul tidak boleh menampilkan undefined/NaN.
 *  Path tidak terbaca jatuh ke index numerik bila sah, selain itu
 *  judul tanpa nomor. */
const wanIndexLabel = (path: string | null | undefined, index: unknown): string | null => {
  const m = String(path ?? "").match(/WANConnectionDevice\.(\d+)\.WAN(?:PPP|IP)Connection\.(\d+)/);
  if (m) return `${m[1]}.${m[2]}`;
  const n = typeof index === "number" ? index : Number(index);
  return Number.isFinite(n) ? `${n}.1` : null;
};

/** Kartu akordeon panel TR-069: kepala bisa diklik untuk buka tutup,
 *  isi tampil dengan animasi tinggi halus. Ikon + judul + ringkasan
 *  satu baris di kepala; tombol refresh subtree dan Edit di kanan. */
function AccordionCard({ icon, title, summary, defaultOpen, dirty, onRefresh, refreshBusy, refreshDisabled, refreshDisabledReason, refreshOnExpand, children }: {
  icon: React.ReactNode; title: string; summary?: React.ReactNode;
  defaultOpen?: boolean;
  /** Ada suntingan belum diterapkan di kartu ini: penanda di
      kepala kartu supaya perubahan kotor terlihat walau bilah
      Apply di dasar kartu panjang belum terlihat
      (putaran 125). */
  dirty?: boolean;
  onRefresh?: () => void; refreshBusy?: boolean;
  /** Tombol mati tanpa spinner, spinner hanya milik kartu
      yang sedang di-refresh. Sebabnya bisa job lain berjalan
      atau ONU belum dikelola TR-069 aplikasi (putaran 273). */
  refreshDisabled?: boolean;
  refreshDisabledReason?: string;
  /** Data bagian ini basi menurut cap waktu ACS: membuka kartu
      refresh bagiannya sekali (refresh cerdas perintah
      pemilik 2026-12-09), bukan seluruh panel saat dibuka. */
  refreshOnExpand?: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(!!defaultOpen);
  // Isi kartu baru dipasang saat pertama dibuka (lazy-mount
  // perintah pemilik 2026-12-09): badan 16 kartu yang tertutup
  // sebelumnya ikut terpasang semua (1.653 node, 132 isian
  // terukur) walau tidak terlihat. Sesudah terpasang ia tetap
  // terpasang supaya animasi tinggi dan keadaan formulirnya
  // utuh; kartu defaultOpen terpasang sejak awal.
  const [mounted, setMounted] = useState(!!defaultOpen);
  const expandedOnce = useRef(false);
  const panelId = useId();
  const headId = useId();
  const toggle = () => {
    if (!open) {
      setMounted(true);
      if (refreshOnExpand && onRefresh && !refreshDisabled
          && !expandedOnce.current) {
        expandedOnce.current = true;
        onRefresh();
      }
    }
    setOpen(!open);
  };
  return (
    <div data-tr069-card className="overflow-hidden rounded-xl border border-line bg-surface">
      <div className="flex items-center gap-2 pr-2">
        <button type="button" id={headId} data-card-title={title} onClick={toggle} aria-expanded={open} aria-controls={panelId}
                className="grid min-w-0 flex-1 grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 px-4 py-4 text-left transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle active:bg-subtle active:scale-[0.99] sm:px-5">
          {/* Ikon dan chevron menempati dua baris desktop (judul +
              ringkasan) supaya tetap terpusat vertikal seperti pola
              flex lama; tanpa ringkasan tidak ada baris kedua.
              Tile of IconTile md bersama: tile tulisan tangan
              lama (rounded-lg tanpa border) satu-satunya tile
              32px di aplikasi yang bersudut dan berbingkai beda
              of tile KPI dan kepala section (putaran 145). */}
          <IconTile icon={icon} size="md" className={summary ? "sm:row-span-2" : ""} />
          {/* Judul membungkus utuh di semua ukuran: truncate
              desktop dan clamp mobile lama menyembunyikan ekor
              judul of sentuh dan keyboard, title tidak
              terjangkau keduanya (putaran 213). Kolom judul
              minmax(0,1fr) memberi batas lebar nyata
              (pengganti flex-1 putaran 99). */}
          <span className={`flex min-w-0 items-center gap-2.5 ${titleSm}`}>
            <span className="min-w-0 break-words">{title}</span>
            {dirty && <TonePill tone="warn" dot={false}>Not saved yet</TonePill>}
          </span>
          <CaretDown size={16} aria-hidden
                     className={`shrink-0 text-muted transition-transform duration-[var(--motion-entrance)] ease-out motion-reduce:transition-none ${summary ? "sm:row-span-2" : ""} ${open ? "rotate-180" : ""}`} />
          {/* Ringkasan mobile baris penuh sejajar teks judul (pl-11 =
              ikon 32px + celah 12px): di kolom judul yang sempit nama
              koneksi mono "2_INTERNET_R_VID_15" patah di tengah token
              menjadi "2_INTERNET_R_" / "VID_15" (tangkapan putaran
              105). Baris penuh memberi nama itu satu baris utuh.
              Desktop ringkasan tetap di kolom judul, di bawah judul.
              Ringkasan membungkus utuh tanpa clamp/truncate
              (putaran 213): ekor ringkasan (IP, SSID) tidak lagi
              hanya terbaca lewat title hover. */}
          {summary && <span className={`col-span-3 block min-w-0 pl-11 ${mutedTextXs} break-words sm:col-span-1 sm:col-start-2 sm:pl-0`}>{summary}</span>}
        </button>
        {onRefresh && (
          <Button size="sm" variant="quiet" busy={refreshBusy} disabled={refreshDisabled}
                  title={refreshDisabled ? refreshDisabledReason ?? "Another job is running" : "Refresh this section from the device"}
                  className="min-w-11"
                  onClick={onRefresh} aria-label={refreshDisabled ? `Refresh ${title}: ${(refreshDisabledReason ?? "another job is running").toLowerCase()}` : `Refresh ${title}`}>
            {/* Saat sibuk spinner Button menggantikan ikon muat
                ulang: keduanya tampil berdampingan terbaca dua
                panah melingkar kembar (tangkapan putaran 99). */}
            {!refreshBusy && <ArrowClockwise size={14} aria-hidden />}
          </Button>
        )}
      </div>
      {/* Panel adalah region bernama kepala kartunya (pola akordeon):
          navigasi region pembaca layar menemukan isi kartu ini
          dengan nama kartunya, bukan wilayah tanpa nama. */}
      {/* Panel tertutup tetap terpasang untuk animasi tinggi, jadi
          inert wajib: tanpa itu isian dan tombol kartu tertutup
          tetap bisa difokus keyboard dan terbaca pembaca layar
          padahal tidak terlihat. */}
      {/* Animasi tinggi setoken motion-entrance (300ms, keputusan
          panel akordeon), tetapi berhenti pada gerak dikurangi
          seperti transisi lain; chevron kepala seirama token yang
          sama (putaran 183, token putaran 191). */}
      <div id={panelId} role="region" aria-labelledby={headId} className="grid transition-[grid-template-rows] duration-[var(--motion-entrance)] ease-out motion-reduce:transition-none"
           ref={(el) => { if (el) el.inert = !open; }}
           style={{ gridTemplateRows: open ? "1fr" : "0fr" }}>
        <div className="min-h-0 overflow-hidden">
          <div className="border-t border-subtle px-4 py-3.5 sm:px-5">{mounted ? children : null}</div>
        </div>
      </div>
    </div>
  );
}

/** Waktu auto-refresh TR-069 terakhir per ONU (di luar komponen):
 *  panel yang dipasang ulang (pindah tab, buka tutup) tidak memicu
 *  job refresh baru selama refresh terakhir belum 5 menit. */
const lastAutoRefreshAt = new Map<number, number>();
const AUTO_REFRESH_MS = 5 * 60_000;

export function OnuTr069Card({ d, embedded, watchJobId }: {
  d: OnuDetail; embedded?: boolean;
  /** Job of popup profil: panel menontonnya di latar belakang
   *  (popup langsung tertutup sesudah job dibuat). */
  watchJobId?: number | null;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [jobId, setJobId] = useState<number | null>(null);
  useEffect(() => {
    if (watchJobId != null) setJobId(watchJobId);
  }, [watchJobId]);
  const [confirm, setConfirm] = useState<"factory-reset" | "delete-device" | null>(null);
  const [mappingDelete, setMappingDelete] = useState<string | null>(null);

  const tr069 = useQuery({
    queryKey: ["onu-tr069", d.id],
    queryFn: () => api<OnuTr069>(`/api/onus/${d.id}/tr069`),
  });
  const job = useJob(jobId);
  const jobDone = job.data && ["success", "failed", "cancelled"].includes(job.data.status);
  useEffect(() => {
    if (jobDone) {
      qc.invalidateQueries({ queryKey: ["onu-tr069", d.id] });
      qc.invalidateQueries({ queryKey: ["onus", d.serial_number] });
      qc.invalidateQueries({ queryKey: ["onu", d.id] });
    }
  }, [jobDone, qc, d.id, d.serial_number]);

  const act = useMutation({
    mutationFn: ({ kind, body }: { kind: string; body: Record<string, unknown> }) =>
      api<{ job_id: number }>(`/api/onus/${d.id}/tr069/actions/${kind}`, {
        method: "POST", json: body,
      }),
    onSuccess: (r) => setJobId(r.job_id),
    // 409 berisi job aktif (mis. refresh per kartu selagi
    // auto-refresh panel masih berjalan): tonton job itu seperti
    // popup profil, jangan tampilkan galat mentahnya sebagai
    // peringatan merah di panel (tangkapan putaran 103). Tanpa
    // penontonan ini panel juga tidak refresh datanya
    // sesudah job yang sedang berjalan itu selesai.
    onError: (e) => {
      if (e instanceof ApiError && e.status === 409 && e.activeJobId) { setJobId(e.activeJobId); return; }
      // Job tidak tercipta: tidak ada bagian yang sedang dimuat
      // ulang, spinner per kartu harus padam.
      setRefreshingKey(null);
      // Galat kirim dinyatakan toast selain banner di dasar
      // panel: tombol Apply yang ditekan bisa jauh di atas
      // banner itu pada panel akordeon panjang, jadi kegagalan
      // tidak terlihat of posisi pemicu (putaran 125).
      toast.error(e instanceof Error ? e.message : "Unknown error", null);
    },
  });
  // Sibuk mengikuti job yang berjalan, bukan hanya fase pembuatan
  // job: mutasi selesai begitu job_id diterima, jadi tanpa ini
  // tombol hidup lagi selagi job masih berjalan dan operator bisa
  // mengantre job kedua.
  // Status job gagal dibaca tidak boleh membuat seluruh panel
  // sibuk selamanya: JobTrace menampilkan galatnya dan tombol
  // hidup lagi untuk coba ulang (pola diagRunning Detail ONU).
  const busy = act.isPending || (jobId !== null && !job.isError && !jobDone);
  /* Satu Apply kartu Security bisa membawa dua section
     (security lalu wlan untuk MAC filter), tetapi backend
     hanya mengizinkan satu job set-params aktif per ONU.
     Panggilan kedua ditahan di antrean lokal dan dijalankan
     sesudah job pertama sukses; bentuk lama menelan 409-nya
     sebagai penontonan job pertama sehingga perubahan MAC
     filter hilang diam-diam (putaran 273). */
  const pendingApplyRef = useRef<{ section: string; payload: Record<string, unknown> } | null>(null);
  const applyStartingRef = useRef(false);
  const applySection = (section: string, payload: Record<string, unknown>) => {
    if (applyStartingRef.current || busy) {
      pendingApplyRef.current = { section, payload };
      return;
    }
    applyStartingRef.current = true;
    act.mutate({ kind: "set-params", body: { section, ...payload } }, {
      onSettled: () => { applyStartingRef.current = false; },
      /* Job pertama gagal tercipta (bukan 409 ber-job aktif
         yang ditonton act): antrean MAC filter tidak boleh
         hidup terus dan berjalan sesudah job lain yang tidak
         terkait sukses (putaran 273). */
      onError: (e) => {
        if (e instanceof ApiError && e.status === 409 && e.activeJobId) return;
        if (pendingApplyRef.current) {
          pendingApplyRef.current = null;
          toast.error("The queued MAC filter change was not applied because the previous job could not be created.", null);
        }
      },
    });
  };
  useEffect(() => {
    if (!jobDone) return;
    const pending = pendingApplyRef.current;
    if (!pending) return;
    pendingApplyRef.current = null;
    if (job.data?.status === "success") applySection(pending.section, pending.payload);
    else toast.error("The queued MAC filter change was not applied because the previous job did not succeed.", null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobDone, job.data?.status]);
  // Kunci bagian yang sedang di-refresh ("all" untuk Refresh
  // semua): spinner hanya tampil di kartu itu, kartu lain tombol
  // muat ulangnya mati tanpa spinner karena job per ONU serial
  // (perintah pemilik 2026-12-09: refresh per bagian hanya
  // refresh bagian itu).
  const [refreshingKey, setRefreshingKey] = useState<string | null>(null);
  useEffect(() => {
    if (jobDone) setRefreshingKey(null);
  }, [jobDone]);
  const refreshSection = (key: string, paths: string[]) => {
    setRefreshingKey(key);
    act.mutate({ kind: "refresh", body: { paths } });
  };

  // Panel dibuka refresh semua subtree utama of device:
  // pohon ACS bersifat malas (parameter baru ada sesudah
  // refreshObject), jadi tanpa ini kartu tampil setengah kosong.
  // Penjaganya berbasis waktu per ONU (lastAutoRefreshAt), bukan
  // per pemasangan panel: pasang ulang dalam 5 menit tidak
  // mengantre job refresh baru. Job selesai memicu refresh data
  // panel.
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const autoRefresh = useMutation({
    mutationFn: (paths: string[]) =>
      api<{ job_id: number }>(`/api/onus/${d.id}/tr069/actions/refresh`, {
        method: "POST", json: { paths },
      }),
    onSuccess: (r) => { setRefreshError(null); setJobId(r.job_id); },
    // Job refresh lain masih berjalan (409) bukan galat untuk
    // ditampilkan, tetapi job aktifnya wajib ditonton: tanpa itu
    // selesai job tersebut tidak memicu refresh data panel dan
    // tombol per kartu tetap hidup untuk mengantre 409 kedua
    // (tangkapan putaran 103). 409 tanpa id job aktif tetap diam
    // seperti sebelumnya. Galat lain ditampilkan sebagai catatan
    // di panel.
    onError: (e) => {
      if (e instanceof ApiError && e.status === 409) {
        if (e.activeJobId) { setRefreshError(null); setJobId(e.activeJobId); }
        return;
      }
      setRefreshingKey(null);
      setRefreshError(e instanceof Error ? e.message : "Unknown error");
    },
  });
  // Job berikutnya yang sukses (mis. refresh manual per kartu
  // sesudah auto-refresh gagal) membatalkan banner refreshError:
  // data panel sudah di-refresh job itu, banner lama mengaku
  // refresh masih gagal (putaran 129).
  useEffect(() => {
    if (jobDone && job.data?.status === "success") setRefreshError(null);
  }, [jobDone, job.data?.status]);
  useEffect(() => {
    const dev = tr069.data?.device;
    if (!dev || tr069.data?.config_method !== "tr069") return;
    if (Date.now() - (lastAutoRefreshAt.get(d.id) ?? 0) <= AUTO_REFRESH_MS) return;
    // Refresh cerdas (perintah pemilik 2026-12-09): hanya grup
    // subtree yang cap waktu ACS-nya basi yang di-refresh;
    // panel yang datanya segar tampil tanpa job device.
    const stale = staleGroupPaths(dev, tr069.data?.section_timestamps);
    if (stale.length === 0) return;
    lastAutoRefreshAt.set(d.id, Date.now());
    setRefreshingKey("all");
    autoRefresh.mutate(stale);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tr069.data]);

  const t = tr069.data;
  const dev = t?.device ?? null;

  const body = (
    <>
      {tr069.isPending ? (
        /* Skeleton mencerminkan panelnya: baris metode lalu kepala
           kartu akordeon (tile ikon, judul, ringkasan, chevron).
           Tiga bar generik lama membuat panel melompat ratusan px
           saat belasan kartu akordeon tiba (putaran 125). */
        <div aria-busy>
          <span className="sr-only" role="status">Loading TR-069 data…</span>
          <div aria-hidden>
            <div className="flex min-h-[38px] items-center gap-4 py-2 max-sm:min-h-[59px]">
              <div className="h-4 w-36 shrink-0 bg-sunken" />
              <div className="h-6 w-20 rounded-full bg-sunken" />
            </div>
            <div className="mt-4 flex flex-col gap-4">
              {Array.from({ length: 8 }, (_, i) => (
                <div key={i} className="flex items-center gap-3 rounded-xl border border-line bg-surface px-4 py-3.5 sm:px-5">
                  {/* Blok tile mencerminkan IconTile md (rounded-md):
                      rounded-lg lama mencerminkan tile tulisan
                      tangan yang sudah diganti (putaran 145). */}
                  <div className="size-8 shrink-0 rounded-md bg-sunken" />
                  <div className="min-w-0 flex-1">
                    {/* Judul text-sm lh20 dan ringkasan text-xs
                        lh16 yang di mobile turun sebaris penuh
                        (putaran 163). */}
                    <div className={skeletonTitle} />
                    <div className="mt-1.5 h-4 w-56 max-w-full bg-sunken" />
                    <div className="mt-1 hidden h-4 w-40 max-w-full bg-sunken max-sm:block" />
                  </div>
                  <div className={skeletonIcon} />
                </div>
              ))}
            </div>
          </div>
        </div>
      ) : tr069.isError && !tr069.data ? (
        <ErrorState message={`Failed to load TR-069 data: ${tr069.error.message}`} onRetry={() => tr069.refetch()} retryBusy={tr069.isFetching} />
      ) : (
        <>
          {/* Penyegaran latar gagal (mis. sesudah job selesai
              memicu refresh) tidak menghapus panel yang sudah
              terbaca: data terakhir tetap tampil dengan banner
              basi, ErrorState penuh hanya tanpa data (pola
              grafik dan tab OLT putaran 125). */}
          {tr069.isError && <StaleBanner className="mb-4" onRetry={() => tr069.refetch()} busy={tr069.isFetching} />}
          <Row label="Configuration method">
            <TonePill tone={t?.config_method === "tr069" ? "brand" : "idle"}>
              {t?.config_method === "tr069" ? "TR-069" : "OMCI"}
            </TonePill>
            {t?.profile && <span className="ml-2 text-muted">Profile {t.profile.name}</span>}
          </Row>
          {/* Galat ACS dan refresh di dalam panel memakai keluarga
              banner halaman yang sama: teks merah lepas py-1 lama
              tenggelam di antara baris Row padahal data di bawahnya
              tidak terbaca (putaran 115). */}
          {t?.acs_error && <NoticeBanner tone="down" className="mt-4">GenieACS: {t.acs_error}</NoticeBanner>}
          {refreshError && (
            <NoticeBanner tone="down" className="mt-4">
              Failed to refresh TR-069 data from the device: {refreshError}
            </NoticeBanner>
          )}
          {/* mt-4: nota ini bisa langsung mengikuti banner galat di
              atasnya; token dalam kartu 16px (putaran 171),
              py-1 lama membuatnya menempel ke banner
              (putaran 115). */}
          {t && t.config_method !== "tr069" && (
            <p className={`mt-4 ${mutedText}`}>
              This ONU does not use TR-069 from the app yet. The ACS data below is read-only;
              action buttons activate after a TR-069 profile is installed from the app.
            </p>
          )}
          {!dev && !t?.acs_error && (
            <p className={`mt-4 ${mutedText}`}>
              This ONU is not registered in GenieACS yet. Install a TR-069 profile, then wait for the ONU's first inform.
            </p>
          )}
          {dev && (
            <>
            {/* Galat kirim lama dibersihkan begitu isian kartu mana
                pun berubah: banner di dasar panel terbaca sebagai
                penilaian atas nilai yang baru diketik (putaran 129,
                pola galat basi putaran 125-128). */}
            <div onChangeCapture={() => { if (act.isError) act.reset(); }}>
            {/* Refresh semua di atas daftar kartu (perintah pemilik
                2026-12-09): refresh seluruh subtree panel
                dalam satu job; tombol per kartu hanya memuat
                ulang bagiannya sendiri. */}
            <div className={formActionsEnd}>
              <Button size="sm" busy={busy && refreshingKey === "all"}
                      disabled={t?.config_method !== "tr069" || (busy && refreshingKey !== "all")}
                      title={t?.config_method !== "tr069" ? "Install a TR-069 profile from the app first" : busy && refreshingKey !== "all" ? "Another job is running" : "Refresh all sections from the device"}
                      aria-label={t?.config_method !== "tr069" ? "Refresh all: install a TR-069 profile from the app first" : busy && refreshingKey !== "all" ? "Refresh all: another job is running" : undefined}
                      onClick={() => refreshSection("all", allRefreshPaths(dev))}>
                {!(busy && refreshingKey === "all") && <ArrowClockwise size={14} aria-hidden />}
                Refresh all
              </Button>
            </div>
            <Tr069Sections
              dev={dev}
              managed={t?.config_method === "tr069"}
              busy={busy}
              refreshingKey={refreshingKey}
              sectionTimestamps={t?.section_timestamps}
              onRefresh={refreshSection}
              onApply={applySection}
              onDeleteMapping={(path) => setMappingDelete(path)}
            />
            </div>
            {/* Mobile: grid dua kolom selebar panel seperti Aksi
                device, tombol tidak membungkus dengan lebar timpang;
                desktop sebaris membungkus. Sebab tombol mati disebut
                paragraf terlihat di atas panel dan ikut di aria-label
                (pola UserManagement) supaya pembaca layar mendapat
                sebab yang sama, bukan hanya title hover. */}
            <div className="mt-4 grid grid-cols-2 gap-x-2 gap-y-3 sm:flex sm:flex-wrap">
              <Button size="sm" className={btnWide} busy={busy} disabled={t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Install a TR-069 profile from the app first" : undefined}
                      aria-label={t?.config_method !== "tr069" ? "Refresh interfaces: install a TR-069 profile from the app first" : undefined}
                      onClick={() => act.mutate({ kind: "refresh", body: {} })}>
                Refresh interfaces
              </Button>
              <Button size="sm" className={btnWide} busy={busy} disabled={t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Install a TR-069 profile from the app first" : undefined}
                      aria-label={t?.config_method !== "tr069" ? "Reboot via TR-069: install a TR-069 profile from the app first" : undefined}
                      onClick={() => act.mutate({ kind: "reboot", body: {} })}>
                Reboot via TR-069
              </Button>
              <Button size="sm" className={btnWide} variant="danger" disabled={busy || t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Install a TR-069 profile from the app first" : busy ? "Another job is running" : undefined}
                      aria-label={t?.config_method !== "tr069" ? "Factory reset: install a TR-069 profile from the app first" : busy ? "Factory reset: another job is running" : undefined}
                      onClick={() => setConfirm("factory-reset")}>
                Factory reset
              </Button>
              <Button size="sm" className={btnWide} variant="danger" disabled={busy || t?.config_method !== "tr069"}
                      title={t?.config_method !== "tr069" ? "Install a TR-069 profile from the app first" : busy ? "Another job is running" : undefined}
                      aria-label={t?.config_method !== "tr069" ? "Delete from ACS: install a TR-069 profile from the app first" : busy ? "Delete from ACS: another job is running" : undefined}
                      onClick={() => setConfirm("delete-device")}>
                Delete from ACS
              </Button>
            </div>
            </>
          )}
          {/* 409 berisi job aktif sudah ditonton di onError act:
              galat mentahnya tidak ditampilkan lagi di sini, pola
              yang sama dengan popup TR-069 profile. */}
          {act.error && !(act.error instanceof ApiError && act.error.status === 409 && act.error.activeJobId) && (
            <NoticeBanner tone="down" className="mt-4">{act.error.message}</NoticeBanner>
          )}
          <JobTrace jobId={jobId} />
        </>
      )}

      {confirm === "factory-reset" && (
        <Confirm
          title="Factory reset via TR-069?"
          body="The ONU returns to factory settings and the customer configuration is lost until it is reprovisioned."
          action="Factory reset"
          busy={busy}
          onConfirm={() => { act.mutate({ kind: "factory-reset", body: { confirm: true } }); setConfirm(null); }}
          onClose={() => setConfirm(null)}
        />
      )}
      {confirm === "delete-device" && (
        <Confirm
          title="Delete the device from GenieACS?"
          body="The ACS record (including old WiFi/WAN data) is deleted. The ONU re-registers at the next inform if the TR-069 profile is still installed."
          action="Delete from ACS"
          busy={busy}
          onConfirm={() => { act.mutate({ kind: "delete-device", body: { confirm: true } }); setConfirm(null); }}
          onClose={() => setConfirm(null)}
        />
      )}
      {mappingDelete && (
        <Confirm
          title="Delete this port forward?"
          body="The port forward rule is deleted from the ONU via TR-069."
          action="Delete port forward"
          busy={busy}
          onConfirm={() => {
            act.mutate({ kind: "set-params", body: { section: "port_forward", fields: { action: "delete", path: mappingDelete } } });
            setMappingDelete(null);
            // Baris rule hilang sesudah job selesai: fokus ke
            // kepala kartu Port Forward yang selalu aktif. Tombol
            // Tambah tidak bisa jadi sasaran: ia mati selama job
            // berjalan dan selama isian tambah belum lengkap,
            // jadi fokus ke sana selalu gagal.
            requestAnimationFrame(() => document.querySelector<HTMLElement>('button[data-card-title="Port Forwarding"]')?.focus());
          }}
          onClose={() => setMappingDelete(null)}
        />
      )}
    </>
  );

  // Tertanam di kartu Status: panel hanya tampil sesudah tombol TR-069
  // diklik (perintah pemilik 2026-12-04), bukan kartu tersendiri.
  if (embedded) {
    /* Bantalan panel tertanam p-5 setoken inset selebar kartu lain
       (inset grafik dan LIVE Detail ONU): p-4 lama membuat panel
       ini yang tersempit di antara inset selebar kartu (putaran
       143, rule putaran 137). Kepala ke isi 12px setoken
       CardHead kartu grafik. */
    return (
      <div id="tr069" className="mt-4 rounded-xl border border-line bg-sunken/50 p-5 sm:p-6">
        <div className="mb-3">
          <span className={titleSm}>TR-069</span>
        </div>
        {body}
      </div>
    );
  }
  return (
    <Section label="TR-069" card id="tr069">
      {body}
    </Section>
  );
}

type DevSummary = NonNullable<OnuTr069["device"]>;
type ApplyFn = (section: string, body: Record<string, unknown>) => void;

const IGD = "InternetGatewayDevice";
const PATHS = {
  general: `${IGD}.DeviceInfo`,
  wan: `${IGD}.WANDevice.1`,
  wanConn: `${IGD}.WANDevice.1.WANConnectionDevice`,
  lan: `${IGD}.LANDevice.1`,
  lanPorts: `${IGD}.LANDevice.1.LANEthernetInterfaceConfig`,
  lanDhcp: `${IGD}.LANDevice.1.LANHostConfigManagement`,
  wlan: (i: number) => `${IGD}.LANDevice.1.WLANConfiguration.${i}`,
  wlanAll: `${IGD}.LANDevice.1.WLANConfiguration`,
  hosts: `${IGD}.LANDevice.1.Hosts`,
  survey: `${IGD}.LANDevice.1.WiFi.NeighboringWiFiDiagnostic`,
  security: `${IGD}.UserInterface`,
  voice: `${IGD}.Services.VoiceService.1`,
  log: `${IGD}.DeviceInfo.DeviceLog`,
};

/** Ambang basi cap waktu ACS per bagian (refresh cerdas perintah
 *  pemilik 2026-12-09): bagian yang capnya lebih tua of ini,
 *  atau belum pernah dimuat, di-refresh; yang segar tidak
 *  membayar job refresh device (median 47 detik terukur). */
const STALE_MS = 5 * 60_000;

type SectionTimestamps = Record<string, number | null> | undefined;

function pathStale(ts: SectionTimestamps, path: string): boolean {
  // Backend lama tanpa cap waktu: kesegaran tidak diketahui
  // berarti basi, arah gagal yang aman (refresh seperti dulu).
  if (!ts) return true;
  const v = ts[path];
  return v == null || Date.now() - v > STALE_MS;
}

function anyStale(ts: SectionTimestamps, paths: string[]): boolean {
  return paths.some((p) => pathStale(ts, p));
}

/** Grup subtree yang basi untuk refresh otomatis saat panel
 *  dibuka: grup LAN dinilai of bagian-bagiannya, jadi Hosts
 *  yang basi tidak memaksa seluruh LANDevice di-refresh bila
 *  grupnya segar... grup tetap satu path refresh LANDevice.1
 *  bila ada anggotanya yang basi, supaya jumlah path di bawah
 *  batas 8 backend. */
function staleGroupPaths(dev: DevSummary, ts: SectionTimestamps): string[] {
  if (!ts) return allRefreshPaths(dev);
  const vendor = dev.fh_acl != null ? `${IGD}.X_FH_ACL` : `${IGD}.X_HW_Security`;
  const groups: [string, string[]][] = [
    [PATHS.general, [PATHS.general]],
    [PATHS.lan, [PATHS.wlanAll, PATHS.lanDhcp, PATHS.lanPorts, PATHS.hosts, PATHS.survey]],
    [PATHS.wan, [PATHS.wan]],
    [PATHS.security, [PATHS.security]],
    [vendor, [vendor]],
    [PATHS.voice, [PATHS.voice]],
  ];
  return groups.filter(([, members]) => anyStale(ts, members)).map(([p]) => p);
}

/** Seluruh subtree panel untuk tombol Refresh semua (max 8 path
 *  di backend). Refresh otomatis saat panel dibuka memakai
 *  staleGroupPaths, bukan daftar penuh ini. */
function allRefreshPaths(dev: DevSummary): string[] {
  return [
    PATHS.general,
    PATHS.lan,
    PATHS.wan,
    PATHS.security,
    // Subtree security mengikuti vendor: X_FH_ACL hanya ada di
    // FiberHome, X_HW_Security hanya di Huawei.
    ...(dev.fh_acl != null
      ? [`${IGD}.X_FH_ACL`]
      : [`${IGD}.X_HW_Security`]),
    PATHS.voice,
  ];
}

/* Boolean yang belum terbaca dari device (null) bukan "false":
   boolStr lama mengubahnya jadi "false" sehingga EBool menampilkan
   Inactive/Off seolah device melaporkan mati, padahal parameternya
   belum pernah terbaca (kelas cacat ratio splitter putaran 258).
   Kosong tampil "Not read yet" lewat opsi cadangan ESelect, dan
   pilihan eksplisit operator tetap terkirim sebagai boolean lewat
   konversi === "true" pada field yang berubah. */
const boolStr = (v: boolean | null | undefined) => (v == null ? "" : v ? "true" : "false");
const str = (v: unknown) => (v == null ? "" : String(v));

/* Status aktif ringkasan kartu: enable yang belum terbaca
   (null dari backend) bukan Inactive. Bentuk lama
   `enable ? "Active" : "Inactive"` mengaku DHCP server, SSID,
   dan aturan port forward mati padahal parameternya belum
   pernah terbaca (putaran 267, kelas boolStr putaran 258 yang
   tersisa di ringkasan). */
const activeText = (v: boolean | null | undefined) =>
  v == null ? "active status not read yet" : v ? "Active" : "Inactive";

/* Penahan Apply cerminan validator backend set-params
   (tr069_service._validate_section_fields): nilai yang pasti
   ditolak 422 disebut di isiannya dan Apply mati, bukan
   terkirim menjadi galat umum sesudah job dibuat (putaran
   267). Number("") lama bahkan mengubah lease kosong menjadi
   0 dan VLAN kosong menjadi 0 diam-diam. */
const intError = (v: string, lo: number, hi: number, label: string) =>
  !/^-?\d+$/.test(v.trim()) || Number(v) < lo || Number(v) > hi
    ? `${label} must be a whole number from ${lo} to ${hi}.` : undefined;
const vlanFieldError = (v: string) => intError(v, 1, 4094, "VLAN");
const hostFieldError = (v: string, label: string) =>
  ipv4HostValid(v) ? undefined : `${label} must be a valid unicast IPv4 address.`;
const dnsListError = (v: string, label: string) => {
  if (v.length > 1024) return `${label} must be at most 1024 characters.`;
  const parts = v.split(",").map((p) => p.trim()).filter(Boolean);
  return parts.length === 0 || parts.some((p) => !ipv4HostValid(p))
    ? `${label} must be a valid IPv4 address (comma-separated for more than one).` : undefined;
};
const maskFieldError = (v: string) =>
  netmaskPrefix(v) === null
    ? "Subnet mask must be contiguous (e.g. 255.255.255.0), not 0.0.0.0." : undefined;
const ssidFieldError = (v: string) => {
  const bytes = new TextEncoder().encode(v).length;
  return /[\u0000-\u001f\u007f]/.test(v) || bytes < 1 || bytes > 32
    ? "SSID must be 1 to 32 bytes, without control characters." : undefined;
};
const wifiPasswordError = (v: string) => {
  const isPskHex = v.length === 64 && /^[0-9a-fA-F]+$/.test(v);
  const bytes = new TextEncoder().encode(v).length;
  const isPassphrase = bytes >= 8 && bytes <= 63 && /^[\x20-\x7e]+$/.test(v);
  return isPskHex || isPassphrase
    ? undefined : "WiFi password must be 8 to 63 printable ASCII characters (or 64 hex for a raw PSK).";
};
/* Semua field teks section ditolak backend bila berkarakter
   kontrol atau lebih dari 1024 karakter
   (_validate_set_params): field yang belum punya penahan
   khusus (kode provisioning, nama layanan, negara, nomor
   direktori, deskripsi port forward, kata sandi non-WiFi)
   lama terkirim menjadi galat umum sesudah Apply. Hanya
   field yang berubah dinilai: nilai perangkat lama yang
   tidak diubah tidak pernah terkirim (putaran 271). */
const textFieldError = (v: string, label: string) =>
  /[\u0000-\u001f\u007f]/.test(v)
    ? `${label} must not contain control characters.`
    : v.length > 1024 ? `${label} must be at most 1024 characters.` : undefined;

/** Form inline per kartu: nilai awal of data device, berubah
 *  berarti kotor dan tombol Apply/Cancel muncul (keputusan pemilik
 *  2026-12-04: tanpa popup ubah, langsung sunting di kartu). */
function useCardForm(initial: Record<string, string>) {
  const signature = JSON.stringify(initial);
  const [values, setValues] = useState(initial);
  const [base, setBase] = useState(initial);
  useEffect(() => {
    const parsed = JSON.parse(signature) as Record<string, string>;
    setValues(parsed);
    setBase(parsed);
  }, [signature]);
  const dirty = Object.keys(base).some((k) => values[k] !== base[k]);
  const changed = () =>
    Object.fromEntries(Object.entries(values).filter(([k, v]) => v !== base[k]));
  return {
    values, dirty, changed,
    set: (k: string, v: string) => setValues((s) => ({ ...s, [k]: v })),
    reset: () => setValues(base),
  };
}

function ApplyBar({ dirty, busy, disabled, onApply, onCancel, label, blockedReason }: {
  dirty: boolean; busy: boolean; disabled: boolean;
  onApply: () => void; onCancel: () => void;
  /* Nama kartu/baris pemilik perubahan: banyak ApplyBar bisa tampil
     bersamaan, jadi Apply dan Cancel harus menyebut sasarannya. */
  label: string;
  /* Sebab Apply tertahan validasi (putaran 267): galatnya sudah
     menempel di isian penyebabnya, sebab ini menyusul di nama
     aksesibel tombol supaya tombol mati tidak terbaca tanpa
     sebab oleh pembaca layar. */
  blockedReason?: string;
}) {
  /* Bilah ini lepas of DOM begitu perubahan batal atau selesai
     diterapkan, membawa tombol yang sedang terfokus: tanpa
     pemulihan, fokus keyboard jatuh ke body dan operator harus
     menab ulang of awal halaman. Kepala kartu pemiliknya
     dicatat selagi bilah tampil; fokus dipulihkan ke sana hanya
     bila fokus memang hilang (body), bukan mencuri fokus yang
     sudah berpindah ke kontrol lain selama job berjalan. */
  const rootRef = useRef<HTMLDivElement>(null);
  const headRef = useRef<HTMLElement | null>(null);
  const wasDirty = useRef(false);
  useEffect(() => {
    if (dirty) {
      wasDirty.current = true;
      headRef.current = rootRef.current?.closest("[data-tr069-card]")
        ?.querySelector<HTMLElement>("button[aria-expanded]") ?? null;
    } else if (wasDirty.current) {
      wasDirty.current = false;
      if (document.activeElement === document.body) headRef.current?.focus();
    }
  }, [dirty]);
  if (!dirty) return null;
  return (
    <div ref={rootRef} className="mt-4 flex flex-wrap items-center justify-end gap-x-2 gap-y-3 border-t border-subtle pt-4">
      <span className="mr-auto text-xs font-medium text-warn" role="status">There are unapplied changes</span>
      <Button size="sm" variant="secondary" disabled={busy} aria-label={`Cancel changes to ${label}`} onClick={onCancel}>Cancel</Button>
      <Button size="sm" variant="primary" busy={busy} disabled={disabled} aria-label={blockedReason ? `Apply changes to ${label}: ${blockedReason}` : `Apply changes to ${label}`} onClick={onApply}>
        Apply
      </Button>
    </div>
  );
}

function ERow({ label, error, hint, children }: { label: string; error?: string; hint?: string; children: React.ReactNode }) {
  /* Mobile: label di atas isian supaya isian selebar kartu dan tidak
     terpotong; desktop label dan isian sebaris seperti baris baca.
     Label terikat ke kontrol lewat htmlFor/id (pola Field/Row):
     klik label memfokuskan isian dan pembaca layar menyebut nama
     isian of label yang terlihat. Grup radio memakai labelId
     sebagai aria-labelledby. Galat menempel ke isiannya lewat
     aria-invalid + aria-describedby seperti Field settings, bukan
     daftar galat lepas di bawah form. Petunjuk ikut pola yang sama
     (putaran 203): isian yang mati karena pilihan saudaranya
     (pengalamatan DHCP, channel otomatis) menyebut sebabnya lewat
     aria-describedby, bukan hanya terbaca of pilihan di atasnya. */
  const id = useId();
  const labelId = `${id}-label`;
  const errorId = `${id}-error`;
  const hintId = `${id}-hint`;
  const describedBy = [hint ? hintId : undefined, error ? errorId : undefined].filter(Boolean).join(" ") || undefined;
  const kids = Children.map(children, (c) =>
    isValidElement(c)
      ? cloneElement(c as React.ReactElement<{ id?: string; labelId?: string; ariaInvalid?: boolean; ariaDescribedBy?: string }>, {
          id, labelId,
          ...(error ? { ariaInvalid: true } : {}),
          ...(describedBy ? { ariaDescribedBy: describedBy } : {}),
        })
      : c);
  return (
    <div className={`flex flex-col gap-1.5 py-2 sm:flex-row sm:items-center ${ROW_GAP}`}>
      {/* Label isian memakai gaya label baris baca (Row/DRow: semibold
          12px muted, kolom 140px): dalam satu kartu akordeon baris
          baca dan baris sunting bergantian, dua gaya label yang beda
          membuat kolom label terlihat tidak segaris keluarga. */}
      <label id={labelId} htmlFor={id} className="text-xs font-semibold leading-[19px] text-muted sm:w-[140px] sm:shrink-0">{label}</label>
      <span className="min-w-0 flex-1">
        {kids}
        {hint && <span id={hintId} className={fieldHint}>{hint}</span>}
        {error && <span id={errorId} className={fieldError} role="alert">{error}</span>}
      </span>
    </div>
  );
}

function EText({ value, onChange, disabled, mono, type, id, placeholder, ariaInvalid, ariaDescribedBy }: {
  value: string; onChange: (v: string) => void; disabled: boolean;
  mono?: boolean; type?: string; id?: string; placeholder?: string;
  ariaInvalid?: boolean; ariaDescribedBy?: string;
}) {
  /* Batas lebar xl, bukan md: panel TR-069 selebar halaman,
     isian md (448px) menyisakan separuh kanan kartu kosong
     sedangkan baris baca membentang penuh (tangkapan putaran
     103). xl tetap membatasi baris isian panjang supaya nilai
     pendek tidak meregang selebar kartu. */
  /* Isian angka membuka pad angka ponsel dan isian mono
     (IP, username, kode) tanpa cek eja seperti isian
     identitas rute lain (putaran 153-155): type=number saja
     tidak menjamin pad angka di semua peramban ponsel. */
  return (
    <input id={id} className={`${input} max-w-xl ${mono ? "font-mono-num" : ""}`} autoComplete="off"
           spellCheck={mono ? false : undefined} inputMode={type === "number" ? "numeric" : undefined}
           type={type ?? "text"} value={value} disabled={disabled} placeholder={placeholder}
           aria-invalid={ariaInvalid || undefined} aria-describedby={ariaDescribedBy}
           onChange={(e) => onChange(e.target.value)} />
  );
}

function ESelect({ value, onChange, disabled, options, id, ariaInvalid, ariaDescribedBy }: {
  value: string; onChange: (v: string) => void; disabled: boolean;
  options: { value: string; label: string }[]; id?: string;
  ariaInvalid?: boolean; ariaDescribedBy?: string;
}) {
  return (
    <select id={id} className={`${input} max-w-xl`} value={value} disabled={disabled}
            aria-invalid={ariaInvalid || undefined} aria-describedby={ariaDescribedBy}
            onChange={(e) => onChange(e.target.value)}>
      {/* Nilai device di luar daftar opsi (belum terbaca, atau
          varian vendor seperti beacon/security/tx_power lain)
          tampil sebagai opsi cadangan mati: tanpa itu select
          mengaku opsi pertama (DHCP, WPA/WPA2, Active) padahal
          nilai device-nya bukan itu, dan operator bisa
          "mengubah" ke nilai yang sebenarnya sudah berlaku
          (pola opsi cadangan select putaran 258). */}
      {!options.some((o) => o.value === value) && (
        <option value={value} disabled>{value === "" ? "Not read yet" : `${value} (device)`}</option>
      )}
      {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
    </select>
  );
}

function EBool({ value, onChange, disabled, onLabel = "Active", offLabel = "Inactive", id, ariaInvalid, ariaDescribedBy }: {
  value: string; onChange: (v: string) => void; disabled: boolean;
  onLabel?: string; offLabel?: string; id?: string;
  ariaInvalid?: boolean; ariaDescribedBy?: string;
}) {
  return (
    <ESelect id={id} value={value} onChange={onChange} disabled={disabled} ariaInvalid={ariaInvalid} ariaDescribedBy={ariaDescribedBy}
             options={[{ value: "true", label: onLabel }, { value: "false", label: offLabel }]} />
  );
}

function ERadios({ name, value, onChange, disabled, onLabel = "Active", offLabel = "Inactive", id, labelId, ariaInvalid, ariaDescribedBy }: {
  name: string; value: string; onChange: (v: string) => void; disabled: boolean;
  onLabel?: string; offLabel?: string; id?: string; labelId?: string;
  ariaInvalid?: boolean; ariaDescribedBy?: string;
}) {
  const opt = (v: string, label: string) => (
    /* Bantalan dan celah label setoken CheckField bersama
       (px-2, gap-2.5): px-1.5/gap-1.5 lama satu-satunya label
       radio/centang yang lebih rapat (putaran 113). Glif radio
       tetap size-4 keluarga radio pill; ejaan aksen disamakan
       ke accent-brand bersama (putaran 177). */
    <label key={v} className={`inline-flex min-h-11 items-center gap-2.5 rounded-sm px-2 text-sm transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none ${disabled ? "cursor-not-allowed text-muted" : "cursor-pointer text-ink hover:bg-sunken active:scale-[0.99]"}`}>
      <input type="radio" name={name} value={v} checked={value === v} disabled={disabled}
             onChange={() => onChange(v)} className="size-4 accent-brand" />
      {label}
    </label>
  );
  /* Celah bungkus gap-y-2 setoken Radios pill dan baris bungkus
     bertarget sentuh lain: gap-y-1 lama menempelkan dua baris
     label radio 44px hanya 4px saat membungkus di kartu sempit
     (putaran 185). */
  return <div id={id} role="radiogroup" aria-labelledby={labelId} aria-invalid={ariaInvalid || undefined} aria-describedby={ariaDescribedBy} className="flex flex-wrap items-center gap-x-5 gap-y-2 py-1.5">{opt("true", onLabel)}{opt("false", offLabel)}</div>;
}

function EPassword({ label, value, onChange, disabled, id, ariaInvalid, ariaDescribedBy }: {
  label: string; value: string; onChange: (v: string) => void; disabled: boolean; id?: string;
  ariaInvalid?: boolean; ariaDescribedBy?: string;
}) {
  /* Petunjuk dan galat ERow diteruskan ke PasswordInput seperti
     EText/ESelect (putaran 207): tanpa ini suntikan aria ERow
     berhenti di komponen ini dan isian password adalah
     satu-satunya kontrol ERow yang tidak pernah terhubung ke
     petunjuk atau galat barisnya. */
  return (
    <span className="block max-w-xl">
      <PasswordInput id={id} label={label} value={value} onChange={onChange} disabled={disabled}
                     ariaInvalid={ariaInvalid} ariaDescribedBy={ariaDescribedBy} />
    </span>
  );
}

function GeneralCard({ dev, managed, busy, refreshBusy, refreshDisabled, refreshDisabledReason, refreshOnExpand, onRefresh, onApply }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
  refreshBusy: boolean; refreshDisabled: boolean; refreshDisabledReason?: string; refreshOnExpand?: boolean;
}) {
  const g: NonNullable<DevSummary["general"]> = dev.general ?? ({} as NonNullable<DevSummary["general"]>);
  const form = useCardForm({
    provisioning_code: str(g.provisioning_code),
    led_switch: boolStr(g.led_switch),
  });
  const dis = !managed || busy;
  const provCodeError = "provisioning_code" in form.changed()
    ? textFieldError(form.values.provisioning_code.trim(), "Provisioning code") : undefined;
  // Ringkasan kepala kartu: model di depan. Nama produsen panjang
  // ("Huawei Technologies Co., Ltd (OUI: 00259E)") memakan seluruh
  // baris ringkasan mobile sehingga modelnya terpotong titik-titik
  // (tangkapan putaran 48). Manufacturer utuh tetap tampil di isi kartu.
  const summary = (
    /* Mobile bertumpuk: nama produsen panjang membungkus sebaris
       menjadi empat baris dengan pemisah memimpin baris tengah
       (tangkapan putaran 97); bertumpuk memberi model dan produsen
       barisnya sendiri tanpa pemisah. Segmen model mono
       seperti baris Model di isi kartu; produsen nama tetap
       sans (putaran 149). */
    <MetaSegments stackBelowSm segments={[
      ...(dev.model ? [<span key="model" className="break-words font-mono-num">{dev.model}</span>] : []),
      ...(dev.manufacturer ? [<span key="mfr" className="break-words">{dev.manufacturer}</span>] : []),
    ]} />
  );
  return (
    <AccordionCard icon={<Info size={16} aria-hidden />} title="General" defaultOpen dirty={form.dirty}
      summary={summary}
      onRefresh={onRefresh} refreshBusy={refreshBusy} refreshDisabled={refreshDisabled} refreshDisabledReason={refreshDisabledReason} refreshOnExpand={refreshOnExpand}>
      <Row label="Manufacturer">{orDashSr(g.manufacturer, "manufacturer not read yet")}{g.manufacturer_oui ? ` (OUI: ${String(g.manufacturer_oui)})` : ""}</Row>
      {/* Model dan model data kode mono seperti versi dan
          serial number di kartu yang sama (putaran 149). */}
      <Row label="Model"><span className="font-mono-num">{orDashSr(dev.model, "model not read yet")}</span></Row>
      <Row label="Software version"><span className="font-mono-num">{orDashSr(dev.software_version, "version not read yet")}</span></Row>
      <Row label="Hardware version"><span className="font-mono-num">{orDashSr(g.hardware_version, "version not read yet")}</span></Row>
      <ERow label="Provisioning code" error={provCodeError}>
        <EText mono value={form.values.provisioning_code} disabled={dis}
               onChange={(v) => form.set("provisioning_code", v)} />
      </ERow>
      <Row label="Data model"><span className="font-mono-num">{orDashSr(g.data_model, "data model not read yet")}</span></Row>
      <Row label="GPON serial number"><span className="font-mono-num">{orDashSr(g.gpon_serial, "serial number not read yet")}</span></Row>
      <Row label="TR-069 serial number"><span className="font-mono-num">{orDashSr(dev.serial_number, "serial number not read yet")}</span></Row>
      <Row label="ACS Device"><span className="font-mono-num">{orDashSr(dev.device_id, "device not read yet")}</span></Row>
      {/* Angka CPU dan RAM mono seperti ubin metrik tab
          Monitoring Detail OLT (putaran 149). */}
      <Row label="CPU usage"><PctValue value={g.cpu_usage} /></Row>
      <Row label="Total RAM">{ramNode(g.ram_total_kb)}</Row>
      <Row label="Free RAM">{ramNode(g.ram_free_kb)}</Row>
      <Row label="Uptime"><UptimeValue value={g.uptime} /></Row>
      <ERow label="LED light">
        <EBool value={form.values.led_switch} disabled={dis} onLabel="On" offLabel="Off"
               onChange={(v) => form.set("led_switch", v)} />
      </ERow>
      {/* Waktu persis terlihat seperti tabel device Settings
          TR-069, relatifnya menyusul: relatif saja menghilangkan
          jam inform terakhir ONU yang berhenti inform. */}
      <Row label="Last inform">{dev.last_inform ? <><span className="font-mono-num">{fmtDateTime(dev.last_inform)}</span> <span className="text-muted">(<span className="font-mono-num">{fmtAgo(dev.last_inform)}</span>)</span></> : dashSr("never informed")}</Row>
      {/* Nilai dBm mono seperti bacaan Rx di seluruh
          aplikasi (putaran 149). */}
      <Row label="ACS optical power">{dev.optical_power == null ? dashSr("not read yet") : <><span className="font-mono-num">{fmt1(Number(dev.optical_power))}</span> dBm</>}</Row>
      <ApplyBar label="General" dirty={form.dirty} busy={busy} disabled={dis || !!provCodeError} blockedReason={provCodeError} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          /* Kode yang dikosongkan terkirim sebagai pengosongan:
             bentuk lama membuangnya diam-diam sehingga Apply
             tidak melakukan apa pun dan perubahan tetap kotor
             (putaran 267). Backend menerima string kosong
             untuk field teks ini. */
          if ("provisioning_code" in c) fields.provisioning_code = c.provisioning_code.trim();
          if ("led_switch" in c) fields.led_switch = c.led_switch === "true";
          if (Object.keys(fields).length) onApply("general", { fields });
        }} />
    </AccordionCard>
  );
}

function PppCard({ ppp, managed, busy, refreshBusy, refreshDisabled, refreshDisabledReason, refreshOnExpand, onRefresh, onApply }: {
  ppp: NonNullable<DevSummary["ppp"]>[number]; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
  refreshBusy: boolean; refreshDisabled: boolean; refreshDisabledReason?: string; refreshOnExpand?: boolean;
}) {
  const form = useCardForm({
    username: str(ppp.username),
    password: str(ppp.password),
    service_name: str(ppp.service_name),
    vlan: str(ppp.vlan),
    nat: boolStr(ppp.nat),
  });
  const dis = !managed || busy;
  const idx = wanIndexLabel(ppp.path, ppp.index);
  /* Username kosong dan VLAN di luar 1-4094 pasti ditolak
     backend (NONEMPTY_STRING_FIELDS dan _acs_vlan): tahan
     Apply dengan galat di isiannya (putaran 267). */
  const changedKeys = Object.keys(form.changed());
  const usernameError = changedKeys.includes("username")
    ? form.values.username === "" ? "Username must not be empty." : textFieldError(form.values.username, "Username")
    : undefined;
  const passwordError = changedKeys.includes("password")
    ? form.values.password === "" ? "Password must not be empty." : textFieldError(form.values.password, "Password")
    : undefined;
  const serviceNameError = changedKeys.includes("service_name")
    ? textFieldError(form.values.service_name, "PPPoE service name") : undefined;
  const vlanError = changedKeys.includes("vlan") ? vlanFieldError(form.values.vlan) : undefined;
  const blocked = usernameError ?? passwordError ?? serviceNameError ?? vlanError;
  return (
    <AccordionCard icon={<Globe size={16} aria-hidden />}
      /* Connection name panjang ("2_INTERNET_R_VID_15") di judul
         terpotong elipsis mobile sampai tinggal "·..." (tangkapan
         putaran 97): nama pindah ke ringkasan sebagai segmen mono
         yang patah utuh, judul tinggal identitas interface-nya. */
      title={`Interface PPP${idx ? ` ${idx}` : ""}`} dirty={form.dirty}
      summary={(
        <MetaSegments stackBelowSm segments={[
          <span key="name" className={monoBreak}>{breakableUnderscore(ppp.name ?? "PPPoE")}</span>,
          tr069StatusLabel(ppp.connection_status).label,
          <span key="ip" className="whitespace-nowrap">{ppp.external_ip ? <span className="font-mono-num">{ppp.external_ip}</span> : dashSr("External IP not read yet")}</span>,
        ]} />
      )}
      onRefresh={onRefresh} refreshBusy={refreshBusy} refreshDisabled={refreshDisabled} refreshDisabledReason={refreshDisabledReason} refreshOnExpand={refreshOnExpand}>
      <Row label="Status"><Tr069StatusPill status={ppp.connection_status} /></Row>
      <Row label="Connection name">{orDashSr(ppp.name, "name not read yet")}</Row>
      <Row label="Connection type">{connTypeLabel(ppp.connection_type)}</Row>
      <ERow label="Username" error={usernameError}>
        <EText mono value={form.values.username} disabled={dis}
               onChange={(v) => form.set("username", v)} />
      </ERow>
      <ERow label="Password" error={passwordError}>
        <EPassword label="PPPoE password" value={form.values.password} disabled={dis}
                   onChange={(v) => form.set("password", v)} />
      </ERow>
      <ERow label="PPPoE service name" error={serviceNameError}>
        <EText mono value={form.values.service_name} disabled={dis}
               onChange={(v) => form.set("service_name", v)} />
      </ERow>
      <Row label="External IP"><span className="font-mono-num">{orDashSr(ppp.external_ip, "IP not read yet")}</span></Row>
      <Row label="MAC"><span className="font-mono-num">{orDashSr(ppp.mac, "MAC not read yet")}</span></Row>
      <ERow label="VLAN" error={vlanError}>
        <EText mono type="number" value={form.values.vlan} disabled={dis}
               onChange={(v) => form.set("vlan", v)} />
      </ERow>
      <ERow label="NAT">
        <EBool value={form.values.nat} disabled={dis} onChange={(v) => form.set("nat", v)} />
      </ERow>
      <Row label="MRU">{ppp.mru == null ? dashSr("MRU not read yet") : <span className="font-mono-num">{String(ppp.mru)}</span>}{ppp.max_mru != null ? <> (max <span className="font-mono-num">{String(ppp.max_mru)}</span>)</> : ""}</Row>
      <Row label="Connection trigger">{orDashSr(ppp.trigger, "trigger not read yet")}</Row>
      <Row label="Connection uptime"><UptimeValue value={ppp.uptime} /></Row>
      <ApplyBar label={`Interface PPP${idx ? ` ${idx}` : ""} · ${ppp.name ?? "PPPoE"}`} dirty={form.dirty} busy={busy} disabled={dis || !!blocked} blockedReason={blocked} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          if ("username" in c) fields.username = c.username;
          if ("password" in c && c.password) fields.password = c.password;
          if ("service_name" in c) fields.svc_name = c.service_name;
          if ("vlan" in c) fields.vlan = Number(c.vlan);
          if ("nat" in c) fields.nat = c.nat === "true";
          if (Object.keys(fields).length) onApply("ppp", { fields, base_path: ppp.path });
        }} />
    </AccordionCard>
  );
}

function IpCard({ ip, managed, busy, refreshBusy, refreshDisabled, refreshDisabledReason, refreshOnExpand, onRefresh, onApply }: {
  ip: NonNullable<DevSummary["ip"]>[number]; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
  refreshBusy: boolean; refreshDisabled: boolean; refreshDisabledReason?: string; refreshOnExpand?: boolean;
}) {
  const form = useCardForm({
    /* Tanpa bawaan "DHCP" karangan: addressing yang belum
       terbaca tampil "Not read yet" lewat opsi cadangan
       ESelect, bukan mengaku DHCP (putaran 267). */
    addressing_type: str(ip.addressing_type),
    external_ip: str(ip.external_ip),
    subnet_mask: str(ip.subnet_mask),
    gateway: str(ip.gateway),
    dns: str(ip.dns),
    vlan: str(ip.vlan),
    nat: boolStr(ip.nat),
  });
  const dis = !managed || busy;
  const isStatic = form.values.addressing_type === "Static";
  const idx = wanIndexLabel(ip.path, ip.index);
  /* Cerminan validator backend section ip (putaran 267):
     field yang berubah dinilai bentuknya (IPv4 unicast,
     mask kontigu, daftar DNS, VLAN 1-4094), dan trio
     IP+mask (+gateway bila ikut berubah) dinilai sebagai
     kesatuan hanya bila keduanya dikirim, sama seperti
     backend menilai suntingan parsial. */
  const changedKeys = Object.keys(form.changed());
  const trio = isStatic && changedKeys.includes("external_ip") && changedKeys.includes("subnet_mask")
    ? staticTrioErrors(form.values.external_ip, form.values.subnet_mask,
        changedKeys.includes("gateway") ? form.values.gateway : undefined,
        { ipLabel: "External IP" })
    : {};
  /* Field statis hanya terkirim pada mode Static (onApply di
     bawah): galatnya tidak menahan penerapan DHCP. */
  const ipError = isStatic ? trio.ip ?? (changedKeys.includes("external_ip") ? hostFieldError(form.values.external_ip, "External IP") : undefined) : undefined;
  const maskError = isStatic ? trio.subnet ?? (changedKeys.includes("subnet_mask") ? maskFieldError(form.values.subnet_mask) : undefined) : undefined;
  const gatewayError = isStatic ? trio.gateway ?? (changedKeys.includes("gateway") ? hostFieldError(form.values.gateway, "Gateway") : undefined) : undefined;
  const dnsError = changedKeys.includes("dns") ? dnsListError(form.values.dns, "DNS") : undefined;
  const vlanError = changedKeys.includes("vlan") ? vlanFieldError(form.values.vlan) : undefined;
  const blocked = ipError ?? maskError ?? gatewayError ?? dnsError ?? vlanError;
  return (
    <AccordionCard icon={<Globe size={16} aria-hidden />}
      /* Sama seperti kartu PPP: nama koneksi panjang tinggal di
         ringkasan, bukan judul yang terpotong mobile. */
      title={`Interface IP${idx ? ` ${idx}` : ""}`} dirty={form.dirty}
      summary={(
        <MetaSegments stackBelowSm segments={[
          <span key="name" className={monoBreak}>{breakableUnderscore(ip.name ?? "WAN IP")}</span>,
          tr069StatusLabel(ip.connection_status).label,
          <span key="ip" className="whitespace-nowrap">{ip.external_ip ? <span className="font-mono-num">{ip.external_ip}</span> : dashSr("External IP not read yet")}</span>,
        ]} />
      )}
      onRefresh={onRefresh} refreshBusy={refreshBusy} refreshDisabled={refreshDisabled} refreshDisabledReason={refreshDisabledReason} refreshOnExpand={refreshOnExpand}>
      <Row label="Status"><Tr069StatusPill status={ip.connection_status} /></Row>
      <Row label="Connection type">{connTypeLabel(ip.connection_type)}</Row>
      <ERow label="Addressing">
        <ESelect value={form.values.addressing_type} disabled={dis}
                 onChange={(v) => form.set("addressing_type", v)}
                 options={[{ value: "DHCP", label: "DHCP" }, { value: "Static", label: "Static" }]} />
      </ERow>
      <ERow label="External IP" error={ipError} hint={!isStatic ? (form.values.addressing_type === "" ? "Addressing not read yet. Select Static to edit these fields." : "Only used with static addressing.") : undefined}>
        <EText mono value={form.values.external_ip} disabled={dis || !isStatic}
               onChange={(v) => form.set("external_ip", v)} />
      </ERow>
      <ERow label="Subnet mask" error={maskError} hint={!isStatic ? (form.values.addressing_type === "" ? "Addressing not read yet. Select Static to edit these fields." : "Only used with static addressing.") : undefined}>
        <EText mono value={form.values.subnet_mask} disabled={dis || !isStatic}
               onChange={(v) => form.set("subnet_mask", v)} />
      </ERow>
      <ERow label="Gateway" error={gatewayError} hint={!isStatic ? (form.values.addressing_type === "" ? "Addressing not read yet. Select Static to edit these fields." : "Only used with static addressing.") : undefined}>
        <EText mono value={form.values.gateway} disabled={dis || !isStatic}
               onChange={(v) => form.set("gateway", v)} />
      </ERow>
      <ERow label="DNS" error={dnsError}>
        <EText mono value={form.values.dns} disabled={dis}
               onChange={(v) => form.set("dns", v)} />
      </ERow>
      <Row label="MAC"><span className="font-mono-num">{orDashSr(ip.mac, "MAC not read yet")}</span></Row>
      <ERow label="VLAN" error={vlanError}>
        <EText mono type="number" value={form.values.vlan} disabled={dis}
               onChange={(v) => form.set("vlan", v)} />
      </ERow>
      <ERow label="NAT">
        <EBool value={form.values.nat} disabled={dis} onChange={(v) => form.set("nat", v)} />
      </ERow>
      <ApplyBar label={`Interface IP${idx ? ` ${idx}` : ""} · ${ip.name ?? "WAN IP"}`} dirty={form.dirty} busy={busy} disabled={dis || !!blocked} blockedReason={blocked} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          if ("addressing_type" in c) fields.addressing_type = c.addressing_type;
          if (isStatic) {
            if ("external_ip" in c) fields.external_ip = c.external_ip;
            if ("subnet_mask" in c) fields.subnet_mask = c.subnet_mask;
            if ("gateway" in c) fields.gateway = c.gateway;
          }
          if ("dns" in c) fields.dns = c.dns;
          if ("vlan" in c) fields.vlan = Number(c.vlan);
          if ("nat" in c) fields.nat = c.nat === "true";
          if (Object.keys(fields).length) onApply("ip", { fields, base_path: ip.path });
        }} />
    </AccordionCard>
  );
}

function LanDhcpCard({ dev, managed, busy, refreshBusy, refreshDisabled, refreshDisabledReason, refreshOnExpand, onRefresh, onApply }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
  refreshBusy: boolean; refreshDisabled: boolean; refreshDisabledReason?: string; refreshOnExpand?: boolean;
}) {
  const lan = dev.lan ?? {};
  const form = useCardForm({
    dhcp_enable: boolStr(lan.dhcp_enable),
    lan_ip: str(lan.ip),
    lan_subnet: str(lan.subnet),
    dhcp_start: str(lan.dhcp_start),
    dhcp_end: str(lan.dhcp_end),
    lease_time: str(lan.lease_time),
    dns_servers: str(lan.dns_servers),
    domain_name: str(lan.domain_name),
  });
  const dis = !managed || busy;
  /* Cerminan validator backend section lan_dhcp (putaran
     267): alamat yang berubah wajib IPv4 unicast, subnet
     kontigu, lease -1 sampai 2147483647 (kosong bukan 0),
     rentang terbalik tertahan bila kedua ujung berubah, dan
     trio LAN IP+subnet beserta rentang di dalam subnetnya
     dinilai bila fieldnya ikut terkirim. */
  const changedKeys = Object.keys(form.changed());
  const trio = changedKeys.includes("lan_ip") && changedKeys.includes("lan_subnet")
    ? staticTrioErrors(form.values.lan_ip, form.values.lan_subnet, undefined, { ipLabel: "LAN IP" })
    : {};
  const lanIpError = trio.ip ?? (changedKeys.includes("lan_ip") ? hostFieldError(form.values.lan_ip, "LAN IP") : undefined);
  const lanSubnetError = trio.subnet ?? (changedKeys.includes("lan_subnet") ? maskFieldError(form.values.lan_subnet) : undefined);
  const rangeInSubnetError = (key: "dhcp_start" | "dhcp_end") => {
    if (!changedKeys.includes("lan_ip") || !changedKeys.includes("lan_subnet")
      || !changedKeys.includes("dhcp_start") || !changedKeys.includes("dhcp_end")) return undefined;
    const prefix = netmaskPrefix(form.values.lan_subnet);
    if (prefix === null || !ipv4HostValid(form.values.lan_ip) || !ipv4HostValid(form.values[key])) return undefined;
    const size = 2 ** (32 - prefix);
    const network = Math.floor(ipv4ToNum(form.values.lan_ip.trim()) / size) * size;
    const addr = ipv4ToNum(form.values[key].trim());
    const label = key === "dhcp_start" ? "Range start" : "Range end";
    return addr < network || addr > network + size - 1
      || (prefix < 31 && (addr === network || addr === network + size - 1))
      ? `${label} must be a host address in the LAN subnet.` : undefined;
  };
  const startError = rangeInSubnetError("dhcp_start")
    ?? (changedKeys.includes("dhcp_start") ? hostFieldError(form.values.dhcp_start, "Range start") : undefined);
  const endError = rangeInSubnetError("dhcp_end")
    ?? (changedKeys.includes("dhcp_end") ? hostFieldError(form.values.dhcp_end, "Range end") : undefined)
    ?? (changedKeys.includes("dhcp_start") && changedKeys.includes("dhcp_end")
      && ipv4HostValid(form.values.dhcp_start) && ipv4HostValid(form.values.dhcp_end)
      && ipv4ToNum(form.values.dhcp_start.trim()) > ipv4ToNum(form.values.dhcp_end.trim())
      ? "Range start must not be greater than the range end." : undefined);
  const leaseError = changedKeys.includes("lease_time")
    ? intError(form.values.lease_time, -1, 2147483647, "Lease time") : undefined;
  const dnsError = changedKeys.includes("dns_servers") ? dnsListError(form.values.dns_servers, "DNS server") : undefined;
  const domainError = changedKeys.includes("domain_name") ? textFieldError(form.values.domain_name, "Domain name") : undefined;
  const blocked = lanIpError ?? lanSubnetError ?? startError ?? endError ?? leaseError ?? dnsError ?? domainError;
  return (
    <AccordionCard icon={<PlugsConnected size={16} aria-hidden />} title="LAN DHCP Server" dirty={form.dirty}
      summary={(
        <MetaSegments segments={[
          activeText(lan.dhcp_enable),
          <span key="ip" className="whitespace-nowrap">{orDashSr(lan.ip, "LAN IP not read yet")}</span>,
        ]} />
      )}
      onRefresh={onRefresh} refreshBusy={refreshBusy} refreshDisabled={refreshDisabled} refreshDisabledReason={refreshDisabledReason} refreshOnExpand={refreshOnExpand}>
      <ERow label="DHCP server">
        <EBool value={form.values.dhcp_enable} disabled={dis} onChange={(v) => form.set("dhcp_enable", v)} />
      </ERow>
      <ERow label="LAN IP" error={lanIpError}><EText mono value={form.values.lan_ip} disabled={dis} onChange={(v) => form.set("lan_ip", v)} /></ERow>
      <ERow label="LAN subnet" error={lanSubnetError}><EText mono value={form.values.lan_subnet} disabled={dis} onChange={(v) => form.set("lan_subnet", v)} /></ERow>
      <ERow label="Range start" error={startError}><EText mono value={form.values.dhcp_start} disabled={dis} onChange={(v) => form.set("dhcp_start", v)} /></ERow>
      <ERow label="Range end" error={endError}><EText mono value={form.values.dhcp_end} disabled={dis} onChange={(v) => form.set("dhcp_end", v)} /></ERow>
      <ERow label="Lease time (seconds)" error={leaseError}><EText mono type="number" value={form.values.lease_time} disabled={dis} onChange={(v) => form.set("lease_time", v)} /></ERow>
      <ERow label="DNS server" error={dnsError}><EText mono value={form.values.dns_servers} disabled={dis} onChange={(v) => form.set("dns_servers", v)} /></ERow>
      <ERow label="Domain name" error={domainError}><EText mono value={form.values.domain_name} disabled={dis} onChange={(v) => form.set("domain_name", v)} /></ERow>
      <Row label="LAN gateway"><span className="font-mono-num">{orDashSr(lan.ip_routers, "gateway not read yet")}</span></Row>
      <ApplyBar label="LAN DHCP Server" dirty={form.dirty} busy={busy} disabled={dis || !!blocked} blockedReason={blocked} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(c)) {
            fields[k] = k === "dhcp_enable" ? v === "true" : k === "lease_time" ? Number(v) : v;
          }
          if (Object.keys(fields).length) onApply("lan_dhcp", { fields });
        }} />
    </AccordionCard>
  );
}

function LanPortRow({ port, managed, busy, onApply }: {
  port: NonNullable<DevSummary["lan_ports"]>[number];
  managed: boolean; busy: boolean; onApply: ApplyFn;
}) {
  const form = useCardForm({
    enable: boolStr(port.enable),
    /* Tanpa bawaan "Auto" karangan: nilai yang belum terbaca
       tampil "Not read yet" lewat opsi cadangan ESelect
       (putaran 267). */
    max_bit_rate: str(port.max_bit_rate),
    duplex_mode: str(port.duplex_mode),
    l3_enable: boolStr(port.l3_enable),
    flow_control: boolStr(port.flow_control),
  });
  const dis = !managed || busy;
  /* Indeks port adalah sasaran tulis backend (1-64) seperti
     baris Voice: indeks 0/hilang dari pohon ACS lama
     terkirim menjadi 422 umum (putaran 271). */
  const portIndex = Number(port.index);
  const indexValid = Number.isInteger(portIndex) && portIndex >= 1 && portIndex <= 64;
  const blocked = indexValid ? undefined : "the LAN port index has not been read yet; refresh the LAN Ports card first";
  return (
    <div className="border-b border-subtle py-2 last:border-0">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        {/* Nama port kosong tampil DASH redup: strip semibold
            tinta terbaca nama port (putaran 159). */}
        {port.name ? <span className={`font-mono-num ${titleSm}`}>{port.name}</span> : dashSr("port name not read yet")}
        <Tr069StatusPill status={port.status} />
        <MetaSegments className={mutedTextXs} segments={[
          <span key="sp" className="whitespace-nowrap">{fmtSpeed(port.speed)}</span>,
          <span key="du" className="whitespace-nowrap">{fmtDuplex(port.duplex)}</span>,
          <span key="mac" className="whitespace-nowrap">MAC {orDashSr(port.mac, "MAC not read yet")}</span>,
        ]} />
      </div>
      <div className="mt-1.5 grid gap-x-4 sm:grid-cols-2">
        <ERow label="Port active"><EBool value={form.values.enable} disabled={dis} onChange={(v) => form.set("enable", v)} /></ERow>
        <ERow label="Max speed">
          <ESelect value={form.values.max_bit_rate} disabled={dis} onChange={(v) => form.set("max_bit_rate", v)}
                   options={["Auto", "10", "100", "1000"].map((v) => ({ value: v, label: v === "Auto" ? "Auto" : `${v} Mbps` }))} />
        </ERow>
        <ERow label="Duplex mode">
          <ESelect value={form.values.duplex_mode} disabled={dis} onChange={(v) => form.set("duplex_mode", v)}
                   options={["Auto", "Full", "Half"].map((v) => ({ value: v, label: v === "Auto" ? "Auto" : v === "Full" ? "Full" : "Half" }))} />
        </ERow>
        <ERow label="L3"><EBool value={form.values.l3_enable} disabled={dis} onChange={(v) => form.set("l3_enable", v)} /></ERow>
        <ERow label="Flow control"><EBool value={form.values.flow_control} disabled={dis} onChange={(v) => form.set("flow_control", v)} /></ERow>
      </div>
      <ApplyBar label={port.name ? `port LAN ${String(port.name)}` : "LAN port not read yet"} dirty={form.dirty} busy={busy} disabled={dis || !!blocked} blockedReason={blocked} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(c)) {
            fields[k] = ["enable", "l3_enable", "flow_control"].includes(k) ? v === "true" : v;
          }
          if (Object.keys(fields).length && indexValid) onApply("lan_port", { fields, index: portIndex });
        }} />
    </div>
  );
}

function WlanCard({ wlan, managed, busy, refreshBusy, refreshDisabled, refreshDisabledReason, refreshOnExpand, onRefresh, onApply }: {
  wlan: NonNullable<DevSummary["wlan"]>[number]; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
  refreshBusy: boolean; refreshDisabled: boolean; refreshDisabledReason?: string; refreshOnExpand?: boolean;
}) {
  const txOptions = str(wlan.tx_power_supported).split(",").map((s) => s.trim())
    .filter((v) => /^\d+$/.test(v) && Number(v) <= 4294967295);
  const form = useCardForm({
    ssid: str(wlan.ssid),
    password: str(wlan.password),
    enable: boolStr(wlan.enable),
    radio_enabled: boolStr(wlan.radio_enabled),
    /* Tanpa bawaan keamanan karangan: beacon/encryption
       yang belum terbaca tampil "Not read yet" lewat opsi
       cadangan ESelect, bukan mengaku WPA/WPA2 (putaran 267). */
    beacon_type: str(wlan.beacon_type),
    security: str(wlan.wpa_encryption),
    auto_channel: boolStr(wlan.auto_channel),
    channel: str(wlan.channel),
    regulatory_domain: str(wlan.regulatory_domain),
    tx_power: str(wlan.tx_power),
    ssid_broadcast: boolStr(wlan.ssid_broadcast),
    max_devices: str(wlan.max_devices),
    mac_filter: boolStr(wlan.mac_filter),
    wmm: boolStr(wlan.wmm),
  });
  const dis = !managed || busy;
  const autoCh = form.values.auto_channel === "true";
  /* Cerminan validator backend section wlan (putaran 267):
     SSID 1-32 byte tanpa kontrol, kata sandi WPA 8-63 byte
     ASCII tercetak atau PSK 64 heksa, channel dan max
     devices bilangan bulat unsigned. Kata sandi kosong
     berarti tidak diubah, jadi hanya nilai terisi dinilai. */
  const changedKeys = Object.keys(form.changed());
  const ssidError = changedKeys.includes("ssid") ? ssidFieldError(form.values.ssid) : undefined;
  const passError = changedKeys.includes("password")
    ? form.values.password === "" ? "WiFi password must not be empty." : wifiPasswordError(form.values.password)
    : undefined;
  const channelError = changedKeys.includes("channel")
    ? intError(form.values.channel, 0, 4294967295, "Channel") : undefined;
  const maxDevicesError = changedKeys.includes("max_devices")
    ? intError(form.values.max_devices, 0, 4294967295, "Max devices") : undefined;
  const regulatoryError = changedKeys.includes("regulatory_domain")
    ? textFieldError(form.values.regulatory_domain, "Country") : undefined;
  const txPowerError = changedKeys.includes("tx_power")
    ? intError(form.values.tx_power, 0, 4294967295, "Transmit power") : undefined;
  /* wlan_index sasaran tulis backend 1-32: indeks pohon ACS
     di luar itu lama terkirim menjadi 422 umum
     (putaran 271). */
  const wlanIndex = Number(wlan.index);
  const indexValid = Number.isInteger(wlanIndex) && wlanIndex >= 1 && wlanIndex <= 32;
  const blocked = !indexValid
    ? "the WLAN index has not been read yet; refresh the Wireless LAN card first"
    : ssidError ?? passError ?? channelError ?? maxDevicesError ?? regulatoryError ?? txPowerError;
  return (
    <AccordionCard icon={<Broadcast size={16} aria-hidden />}
      title={`Wireless LAN ${wlan.index}${wlan.rf_band ? ` · ${String(wlan.rf_band)}` : ""}`} dirty={form.dirty}
      summary={(
        /* SSID panjang mendapat barisnya sendiri di mobile,
           status menyusul di bawahnya (pola ringkasan kartu
           TR-069 putaran 97). */
        <MetaSegments stackBelowSm segments={[
          <span key="s" className="break-words">{orDashSr(wlan.ssid, "SSID not read yet")}</span>,
          activeText(wlan.enable),
        ]} />
      )}
      onRefresh={onRefresh} refreshBusy={refreshBusy} refreshDisabled={refreshDisabled} refreshDisabledReason={refreshDisabledReason} refreshOnExpand={refreshOnExpand}>
      <ERow label="SSID" error={ssidError}><EText value={form.values.ssid} disabled={dis} onChange={(v) => form.set("ssid", v)} /></ERow>
      <ERow label="WiFi password" error={passError}>
        <EPassword label="WiFi password" value={form.values.password} disabled={dis}
                   onChange={(v) => form.set("password", v)} />
      </ERow>
      <Row label="Status"><Tr069StatusPill status={wlan.status} /></Row>
      <ERow label="Active"><EBool value={form.values.enable} disabled={dis} onChange={(v) => form.set("enable", v)} /></ERow>
      <ERow label="Radio"><EBool value={form.values.radio_enabled} disabled={dis} onChange={(v) => form.set("radio_enabled", v)} /></ERow>
      <Row label="BSSID"><span className="font-mono-num">{orDashSr(wlan.bssid, "BSSID not read yet")}</span></Row>
      <Row label="Standard">{orDashSr(wlan.standard, "standard not read yet")}</Row>
      <ERow label="Security mode">
        <ESelect value={form.values.beacon_type} disabled={dis} onChange={(v) => form.set("beacon_type", v)}
                 options={[
                   { value: "WPAand11i", label: "WPA/WPA2" },
                   { value: "11i", label: "WPA2" },
                   { value: "WPA", label: "WPA" },
                   { value: "Basic", label: "WEP" },
                   { value: "None", label: "Open" },
                 ]} />
      </ERow>
      <ERow label="Encryption">
        <ESelect value={form.values.security} disabled={dis} onChange={(v) => form.set("security", v)}
                 options={[
                   { value: "TKIPandAESEncryption", label: "TKIP + AES" },
                   { value: "AESEncryption", label: "AES" },
                   { value: "TKIPEncryption", label: "TKIP" },
                 ]} />
      </ERow>
      <Row label="Channel width">{wlan.channel_width === "Auto" ? "Auto" : orDashSr(wlan.channel_width, "channel width not read yet")}</Row>
      <ERow label="Automatic channel"><EBool value={form.values.auto_channel} disabled={dis} onChange={(v) => form.set("auto_channel", v)} /></ERow>
      <ERow label="Channel" error={channelError} hint={autoCh ? "The channel is selected automatically by the device." : undefined}>
        <EText mono type="number" value={form.values.channel} disabled={dis || autoCh}
               onChange={(v) => form.set("channel", v)} />
      </ERow>
      <ERow label="Country" error={regulatoryError}><EText mono value={form.values.regulatory_domain} disabled={dis} onChange={(v) => form.set("regulatory_domain", v)} /></ERow>
      <ERow label="Transmit power" error={txPowerError}>
        {/* Daftar dukungan kosong tidak mengarang opsi 100%:
            nilai terbaca di luar daftar tampil lewat opsi
            cadangan ESelect apa adanya (putaran 267). */}
        <ESelect value={form.values.tx_power} disabled={dis} onChange={(v) => form.set("tx_power", v)}
                 options={txOptions.map((v) => ({ value: v, label: `${v} %` }))} />
      </ERow>
      <ERow label="SSID broadcast"><EBool value={form.values.ssid_broadcast} disabled={dis} onLabel="Yes" offLabel="No" onChange={(v) => form.set("ssid_broadcast", v)} /></ERow>
      <ERow label="Max devices" error={maxDevicesError}><EText mono type="number" value={form.values.max_devices} disabled={dis} onChange={(v) => form.set("max_devices", v)} /></ERow>
      <ERow label="MAC filter"><EBool value={form.values.mac_filter} disabled={dis} onChange={(v) => form.set("mac_filter", v)} /></ERow>
      <ERow label="WMM"><EBool value={form.values.wmm} disabled={dis} onChange={(v) => form.set("wmm", v)} /></ERow>
      <Row label="Connected devices">
        {/* Penghitung asosiasi belum terbaca dan daftar device
            terhubung kosong tidak boleh mengaku 0 connected:
            daftar kosong bisa berarti subtree asosiasi belum
            terbaca, bukan terbukti tidak ada device (putaran
            263). Daftar terisi adalah bukti hitungannya. */}
        {(() => {
          const connCount = wlan.total_associations ?? ((wlan.associated?.length ?? 0) > 0 ? wlan.associated!.length : null);
          if (connCount == null) return dashSr("connected device count not read yet");
          return wlan.max_devices == null
            ? <><span className="font-mono-num">{String(connCount)}</span> connected</>
            : <><span className="font-mono-num">{String(connCount)}</span> of max <span className="font-mono-num">{String(wlan.max_devices)}</span> connected</>;
        })()}
      </Row>
      {(wlan.associated ?? []).map((a, i) => (
        <Row key={i} label={`Device ${i + 1}`}>
          <Segs parts={[dash(a.mac) === "—" ? dashSr("MAC not read yet") : <span className="font-mono-num">{dash(a.mac)}</span>, dash(a.ip) === "—" ? dashSr("IP not read yet") : <span className="font-mono-num">{dash(a.ip)}</span>, ...(a.signal != null ? [<>signal <span className="font-mono-num">{String(a.signal)}</span> dBm</>] : [])]} />
        </Row>
      ))}
      <ApplyBar label={`Wireless LAN ${wlan.index}${wlan.ssid ? ` · ${wlan.ssid}` : ""}`} dirty={form.dirty} busy={busy} disabled={dis || !!blocked} blockedReason={blocked} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(c)) {
            if (["enable", "radio_enabled", "auto_channel", "ssid_broadcast", "mac_filter", "wmm"].includes(k)) fields[k] = v === "true";
            else if (["channel", "tx_power", "max_devices"].includes(k)) fields[k] = Number(v);
            else if (k === "password") { if (v) fields.password = v; }
            else fields[k] = v;
          }
          if (Object.keys(fields).length && indexValid) onApply("wlan", { fields, wlan_index: wlanIndex });
        }} />
    </AccordionCard>
  );
}

function FhSecurityCard({ dev, managed, busy, refreshBusy, refreshDisabled, refreshDisabledReason, refreshOnExpand, onRefresh, onApply }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
  refreshBusy: boolean; refreshDisabled: boolean; refreshDisabledReason?: string; refreshOnExpand?: boolean;
}) {
  const acl = dev.fh_acl ?? { enable: null, mode: null, remote_access: null, rules: [] };
  const rules = acl.rules ?? [];
  /* Bentuk belum terbaca backend (_fh_acl_summary): subtree ACL
     belum pernah di-refresh menjawab enable null + rules kosong.
     Keadaan itu tidak boleh mengaku "0 rules" atau akses WAN
     tertutup, dan Add rule ditahan: backend memasang ulang
     snapshot rule dari pohon ACS, snapshot kosong dari pohon
     yang belum terbaca bisa menghapus rule device yang nyata
     (putaran 265). */
  const aclNotRead = acl.enable === null && rules.length === 0;
  /* Backend membedakan field belum termuat (null) dari string
     kosong sah (StartIp/EndIp kosong = semua IP). Edit yang
     mengubah null menjadi "" melebarkan rule diam-diam, dan
     Add memasang ulang snapshot rule lama sesudah addObject
     meresetnya: rule lama yang snapshot-nya tidak terbaca
     utuh (field null/di luar domain backend) menahan Add
     sebelum job dibuat (putaran 273). */
  const fhIpv4Canonical = (v: string) => ipv4Valid(v)
    && v.split(".").every((o) => !(o.length > 1 && o.startsWith("0")));
  const fhUint = (v: unknown, hi: number) => {
    const n = typeof v === "number" && Number.isInteger(v) ? v
      : typeof v === "string" && /^\d+$/.test(v.trim()) ? Number(v.trim()) : null;
    return n !== null && n >= 0 && n <= hi ? n : null;
  };
  const ruleIndexValid = (r: (typeof rules)[number]) => {
    const n = Number(r.index);
    return Number.isInteger(n) && n >= 1 && n <= 64;
  };
  const ruleSnapshotReadable = (r: (typeof rules)[number]) => {
    const identityEmpty = r.protocol === "" && r.start_ip === "" && r.end_ip === "";
    const nothingLoaded = r.enable == null && r.start_ip == null && r.end_ip == null
      && r.protocol == null && r.interface == null && r.direction == null && r.wan_port == null;
    if (identityEmpty || nothingLoaded) return true;
    const start = r.start_ip ?? "";
    const end = r.end_ip ?? "";
    /* Indeks di luar 1-64 tidak bisa dipulihkan snapshot
       backend ke Rule.{index}: rule nyata berindeks tidak
       sah ikut menahan Add (putaran 273). */
    return ruleIndexValid(r) && r.enable != null && r.start_ip != null && r.end_ip != null
      && (start === "" || fhIpv4Canonical(start))
      && (end === "" || fhIpv4Canonical(end))
      && !(start !== "" && end !== "" && fhIpv4Canonical(start) && fhIpv4Canonical(end) && ipv4ToNum(start) > ipv4ToNum(end))
      && ["ALL", "TCP", "UDP", "ICMP"].includes((r.protocol ?? "").toUpperCase())
      && ["WAN", "LAN"].includes((r.interface ?? "").toUpperCase())
      && fhUint(r.direction, 4294967295) !== null
      && fhUint(r.wan_port, 65535) !== null;
  };
  const snapshotBlocked = rules.some((r) => !ruleSnapshotReadable(r));
  const ruleEditBlocked = (r: (typeof rules)[number]) => !ruleIndexValid(r)
    || r.start_ip == null || r.end_ip == null
    || !["ALL", "TCP", "UDP", "ICMP"].includes((r.protocol ?? "").toUpperCase())
    || !["WAN", "LAN"].includes((r.interface ?? "").toUpperCase());
  const master = useCardForm({
    acl_enable: boolStr(acl.enable),
    remote_access: boolStr(acl.remote_access),
  });
  const [editing, setEditing] = useState<null | { index: number | null }>(null);
  const [form, setForm] = useState({
    enable: "true", start_ip: "", end_ip: "", protocol: "ALL", interface: "WAN",
  });
  const [confirmDelete, setConfirmDelete] = useState<number | null>(null);
  const dis = !managed || busy;
  const focusFormFirst = () => {
    requestAnimationFrame(() => {
      document.querySelector<HTMLElement>("[data-fh-rule-form] input")?.focus();
    });
  };
  const openAdd = () => {
    setForm({ enable: "true", start_ip: "", end_ip: "", protocol: "ALL", interface: "WAN" });
    setEditing({ index: null });
    focusFormFirst();
  };
  const openEdit = (r: (typeof rules)[number]) => {
    setForm({
      /* enable belum terbaca (null) bukan "false": bentuk lama
         membuka form dengan NO terpilih dan Save menulisnya
         sebagai rule nonaktif padahal device belum pernah
         melaporkan keadaan itu (kelas cacat boolStr putaran
         259). Kosong = belum terbaca, Save menuntut pilihan
         eksplisit. protocol/interface null tidak sampai ke
         sini: tombol Edit-nya terhalang sampai kartu dimuat
         ulang. */
      enable: boolStr(r.enable),
      start_ip: r.start_ip ?? "", end_ip: r.end_ip ?? "",
      protocol: r.protocol ?? "ALL", interface: r.interface ?? "WAN",
    });
    setEditing({ index: r.index });
    focusFormFirst();
  };
  /* Form inline dan konfirmasi hapus sebaris menukar tombol yang
     sedang terfokus: tanpa pemindahan fokus eksplisit, fokus jatuh
     ke body tiap kali form dibuka, ditutup, atau konfirmasi
     berganti. Buka form memfokuskan isian pertamanya, tutup
     mengembalikan ke tombol pemicunya, konfirmasi memfokuskan
     Cancel (pilihan aman), dan sesudah hapus ke Add rule. */
  const focusRuleButton = (label: string) => {
    requestAnimationFrame(() => {
      // Aksi rule dirender dua kali (tabel desktop dan kartu
      // mobile, satu tersembunyi CSS): fokuskan yang terlihat.
      const candidates = document.querySelectorAll<HTMLElement>(`button[aria-label="${label}"]`);
      const visible = [...candidates].find((el) => el.offsetParent !== null) ?? candidates[0];
      visible?.focus();
    });
  };
  // Sesudah Save/Delete, job berjalan dan tombol Tambah/Edit mati
  // (dis mencakup busy): fokus ke sana selalu gagal dan jatuh ke
  // body. Kepala akordeon Security selalu aktif, pola yang sama
  // dengan hapus port forward (putaran 89).
  const focusSecurityHead = () => {
    requestAnimationFrame(() => document.querySelector<HTMLElement>('button[data-card-title="Security"]')?.focus());
  };
  const closeEditing = (applied = false) => {
    const idx = editing?.index;
    setEditing(null);
    if (applied) { focusSecurityHead(); return; }
    if (idx === null || idx === undefined) focusRuleButton("Add ACL rule");
    else focusRuleButton(`Edit rule ${idx}`);
  };
  // Rentang IP per nilai utuh: string polos "10.0.0.1 – 10.0.0.9"
  // patah di tengah IP saat kolom sempit. Tanda rentang menempel
  // pada IP awal supaya bungkus hanya jatuh sesudah tanda itu.
  const sourceLabel = (r: (typeof rules)[number]) => {
    if (r.start_ip == null || r.end_ip == null) return dashSr("source IP not read yet");
    if (!r.start_ip && !r.end_ip) return "All IPs";
    if (r.start_ip && r.end_ip && r.start_ip !== r.end_ip) {
      return (
        <span className={chipWrapRow}>
          <span className="whitespace-nowrap">{r.start_ip} –</span>
          <span className="whitespace-nowrap">{r.end_ip}</span>
        </span>
      );
    }
    return <span className="whitespace-nowrap">{r.start_ip || r.end_ip}</span>;
  };
  // Rentang Source IP divalidasi di klien (bentuk IPv4 dan awal tidak
  // melewati akhir): galat tampil di form, bukan sesudah job ACS gagal.
  const startIp = form.start_ip.trim();
  const endIp = form.end_ip.trim();
  /* Backend menilai rentang ACL dengan IPv4Address polos:
     bentuk kanonis tanpa nol di depan, rentang 0.0.0.0
     sampai 255.255.255.255 tetap sah sebagai rentang.
     ipv4Valid polos meloloskan nol di depan menjadi galat
     umum backend (putaran 267). */
  const ipv4Canonical = (v: string) => ipv4Valid(v)
    && v.split(".").every((o) => !(o.length > 1 && o.startsWith("0")));
  const startError = startIp !== "" && !ipv4Canonical(startIp)
    ? "The start source IP must be a valid IPv4 address, or empty for all IPs." : undefined;
  const endError = endIp !== "" && !ipv4Canonical(endIp)
    ? "The end source IP must be a valid IPv4 address, or empty for all IPs."
    : startIp !== "" && endIp !== "" && ipv4ToNum(startIp) > ipv4ToNum(endIp)
      ? "The start source IP must not be greater than the end source IP." : undefined;
  const enableError = editing?.index !== null && editing !== null && form.enable === ""
    ? "The active status of this rule has not been read yet. Select YES or NO."
    : undefined;
  const formError = startError ?? endError ?? enableError ?? null;
  /* Satu daftar aksi rule, dua rupa: sel tabel desktop dan kartu
     mobile memakai tombol yang sama (Edit quiet, Delete dangerQuiet
     seperti tabel lain), konfirmasi hapus sebaris di tempatnya. */
  const ruleActions = (r: (typeof rules)[number]) => (
    /* Celah bungkus gap-y-2 setoken baris bungkus bertombol lain:
       gap-1.5 dua sumbu lama menempelkan tombol konfirmasi baris
       kedua ke baris pertama 6px saat sel aksi desktop membungkus
       (putaran 187); gap-x-1.5 dipertahankan. */
    <span className="flex flex-wrap justify-end gap-x-1.5 gap-y-2">
      {confirmDelete === r.index ? (
        <>
          <Button size="sm" variant="danger" busy={busy} disabled={dis || !ruleIndexValid(r)}
                  aria-label={`Confirm deleting rule ${r.index}`}
                  onClick={() => { setConfirmDelete(null); onApply("security_fh", { fields: { action: "delete", index: r.index } }); focusSecurityHead(); }}>
            Confirm delete
          </Button>
          <Button size="sm" variant="secondary" disabled={dis} autoFocus aria-label={`Cancel deleting rule ${r.index}`} onClick={() => { setConfirmDelete(null); focusRuleButton(`Delete rule ${r.index}`); }}>
            Cancel
          </Button>
        </>
      ) : (
        <>
          {/* Sebab mati selagi formulir rule lain terbuka ikut di
              nama aksesibel dan title (putaran 209): tombol mati
              tanpa sebab terbaca rusak padahal penghalangnya
              formulir yang sedang dibuka di kartu yang sama.
              Label polos kembali begitu formulir ditutup, jadi
              pemulihan fokus focusRuleButton tetap menemukan
              tombolnya. */}
          <Button size="sm" variant="quiet" disabled={dis || editing !== null || ruleEditBlocked(r)}
                  title={ruleEditBlocked(r) ? "The rule is not fully loaded yet; refresh the Security card first" : editing !== null ? "Finish the open rule form first" : undefined}
                  aria-label={ruleEditBlocked(r) ? `Edit rule ${r.index}: the rule is not fully loaded yet; refresh the Security card first` : editing !== null ? `Edit rule ${r.index}: finish the open rule form first` : `Edit rule ${r.index}`} onClick={() => openEdit(r)}>
            Edit
          </Button>
          <Button size="sm" variant="dangerQuiet" disabled={dis || editing !== null || !ruleIndexValid(r)}
                  title={!ruleIndexValid(r) ? "The rule index is not valid yet; refresh the Security card first" : editing !== null ? "Finish the open rule form first" : undefined}
                  aria-label={!ruleIndexValid(r) ? `Delete rule ${r.index}: the rule index is not valid yet; refresh the Security card first` : editing !== null ? `Delete rule ${r.index}: finish the open rule form first` : `Delete rule ${r.index}`} onClick={() => setConfirmDelete(r.index)}>
            Delete
          </Button>
        </>
      )}
    </span>
  );
  return (
    <AccordionCard icon={<ShieldCheck size={16} aria-hidden />} title="Security" dirty={master.dirty}
      summary={(
        <MetaSegments segments={[
          `ACL ${acl.enable ? "active" : acl.enable === false ? "inactive" : "not read yet"}`,
          aclNotRead
            ? <span key="n" className="whitespace-nowrap">rules not read yet</span>
            : <span key="n" className="whitespace-nowrap"><span className="font-mono-num">{rules.length}</span> {pluralUnit("rule", rules.length)}</span>,
        ]} />
      )}
      onRefresh={onRefresh} refreshBusy={refreshBusy} refreshDisabled={refreshDisabled} refreshDisabledReason={refreshDisabledReason} refreshOnExpand={refreshOnExpand}>
      <ERow label="ACL active (main switch)">
        <ERadios name="fh-acl-master" value={master.values.acl_enable} disabled={dis}
                 onChange={(v) => master.set("acl_enable", v)} />
      </ERow>
      {acl.remote_access !== null && (
        <ERow label="Web access from WAN">
          <ERadios name="fh-remote-access" value={master.values.remote_access} disabled={dis}
                   onChange={(v) => master.set("remote_access", v)} />
        </ERow>
      )}
      <ApplyBar label="Security main switch" dirty={master.dirty} busy={busy} disabled={dis} onCancel={master.reset}
        onApply={() => {
          const c = master.changed();
          const fields: Record<string, unknown> = { action: "set_master" };
          if ("acl_enable" in c) fields.acl_enable = c.acl_enable === "true";
          if ("remote_access" in c) fields.remote_access = c.remote_access === "true";
          onApply("security_fh", { fields });
        }} />
      {/* Kepala bagian berborder-t ini mt-4 pt-4 gap-3 setoken
          bagian Add rule Port Forward dan ApplyBar kartu
          yang sama: mt-2 pt-3 gap-2 lama satu-satunya bagian
          berborder-t panel yang lebih rapat of ritmenya
          (putaran 225). */}
      <div className="mt-4 flex items-center justify-between gap-3 border-t border-subtle pt-4">
        <p className={titleSm}>ACL Settings (WAN Access)</p>
        <Button size="sm" variant="secondary" disabled={dis || editing !== null || aclNotRead || snapshotBlocked}
                title={aclNotRead ? "ACL rules have not been read yet; refresh the Security card first" : snapshotBlocked ? "Existing ACL rules are not fully read yet; refresh the Security card first" : editing !== null ? "Finish the open rule form first" : undefined}
                aria-label={aclNotRead ? "Add ACL rule: ACL rules have not been read yet, refresh the Security card first" : snapshotBlocked ? "Add ACL rule: existing ACL rules are not fully read yet, refresh the Security card first" : editing !== null ? "Add ACL rule: finish the open rule form first" : "Add ACL rule"} onClick={openAdd}>
          + Add rule
        </Button>
      </div>
      {snapshotBlocked && rules.length > 0 && (
        <p className={`py-2 ${mutedText}`}>Some existing ACL rules are not fully read yet. Refresh the Security card before adding a rule, so the old rules can be restored exactly.</p>
      )}
      {rules.length === 0 && (
        <p className={`py-2 ${mutedText}`}>{aclNotRead
          ? "No ACL rules read from the device yet. Refresh the Security card to read them."
          : "No ACL rules yet. Without an active rule, remote access from the WAN stays closed."}</p>
      )}
      {rules.length > 0 && (
        <>
          {/* Tabel desktop memakai .tbl terpusat (kepala uppercase,
              hairline, hover baris) seperti tabel lain; mobile kartu
              per rule supaya panel tidak bergulir menyamping. */}
          {/* Beralih ke kartu sampai lg seperti TableCard: di tablet
              bantalan bertumpuk (Layout, kartu, panel, akordeon)
              menyisakan ruang terlalu sempit untuk 6 kolom dan
              tabel bergulir menyamping di dalam panel. */}
          <div className={tableScrollLg}>
            <table className="tbl">
              <caption className="sr-only">FiberHome ACL rule list</caption>
              <thead>
                <tr>
                  <th scope="col">ID</th>
                  {/* Kolom pill status dipusatkan setoken kolom
                      pill Status dan Metode TR-069, Status VPN,
                      dan tab Detail OLT (putaran 141): pill YES dan
                      NO rata kiri lama satu-satunya pill status
                      yang menempel tepi kiri kolomnya
                      (putaran 143). */}
                  <th scope="col" className="text-center">Active</th>
                  <th scope="col">Source IP</th>
                  <th scope="col">Protocol</th>
                  <th scope="col">Interface</th>
                  <th scope="col" className="text-right"><span className="sr-only">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {rules.map((r) => (
                  <tr key={r.index}>
                    <td className="font-mono-num">{r.index}</td>
                    <td className="text-center"><TonePill tone={r.enable ? "up" : "idle"}>{r.enable == null ? dashSr("active status not read yet") : r.enable ? "YES" : "NO"}</TonePill></td>
                    <td className="font-mono-num">{sourceLabel(r)}</td>
                    <td>{orDashSr(r.protocol, "protocol not read yet")}</td>
                    <td>{orDashSr(r.interface, "interface not read yet")}</td>
                    <td className="text-right">{ruleActions(r)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {/* Radius dan bantalan kartu sisipan rounded-xl p-5
              setoken kartu sisipan port Detail ONU (putaran 143). */}
          <div className="grid gap-4 lg:hidden">
            {rules.map((r) => (
              <article key={r.index} className={insetPanel}>
                {/* gap-3 setoken kepala kartu sisipan mobile
                    lain (kartu VPN, VLAN, Uplink: judul 15px
                    dan pill di kanan): gap-2 lama menempelkan
                    pill YES/NO ke judul rule 4px lebih
                    rapat of keluarga kepala kartu sisipan
                    (putaran 223). */}
                <div className="flex min-w-0 items-center justify-between gap-3">
                  {/* Judul kartu sisipan mobile 15px semibold satu
                      keluarga dengan kartu port Detail ONU
                      (putaran 111). */}
                  <p className={cardTitle}>Rule <span className="font-mono-num">{r.index}</span></p>
                  <TonePill tone={r.enable ? "up" : "idle"}>{r.enable == null ? dashSr("active status not read yet") : r.enable ? "YES" : "NO"}</TonePill>
                </div>
                {/* Ritme meta kartu mobile pola putaran 92 (judul ke
                    meta 8px, antar meta 4px, leading-relaxed) setoken
                    kartu PON/VPN/TR-069 Settings: mt-1/mt-0.5 tanpa
                    leading-relaxed lama satu-satunya kartu sisipan
                    yang lebih rapat dari keluarganya (putaran 187). */}
                <p className={`mt-2 flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 ${mutedTextXs} leading-relaxed`}>Source IP <span className="font-mono-num">{sourceLabel(r)}</span></p>
                <p className={cardMetaNext}>
                  <MetaSegments segments={[
                    <span key="pr" className="whitespace-nowrap">{orDashSr(r.protocol, "protocol not read yet")}</span>,
                    <span key="if" className="whitespace-nowrap">{orDashSr(r.interface, "interface not read yet")}</span>,
                  ]} />
                </p>
                <div className="mt-2">{ruleActions(r)}</div>
              </article>
            ))}
          </div>
        </>
      )}
      {/* Inset formulir rounded-xl px-4 py-2 setoken keluarga
          inset Detail ONU dan badan akordeon di atasnya:
          rounded-md px-3 py-1 lama satu-satunya inset formulir
          bersudut 6px, dan judulnya hanya 12px of tepi atas
          inset melawan ritme inset lain (putaran 143). */}
      {editing !== null && (
        <div data-fh-rule-form className="mt-4 rounded-xl border border-subtle bg-sunken/60 px-4 py-2">
          <p className={`pt-2 ${titleSm}`}>
            {editing.index === null ? "Add rule" : `Edit rule ${editing.index}`}
          </p>
          <ERow label="Active" error={enableError}>
            <ERadios name="fh-acl-rule-enable" value={form.enable} disabled={dis}
                     onLabel="YES" offLabel="NO"
                     onChange={(v) => setForm((s) => ({ ...s, enable: v }))} />
          </ERow>
          <ERow label="Start source IP" error={startError}>
            <EText mono value={form.start_ip} disabled={dis} placeholder="Empty = all IPs"
                   onChange={(v) => setForm((s) => ({ ...s, start_ip: v }))} />
          </ERow>
          <ERow label="End source IP" error={endError}>
            <EText mono value={form.end_ip} disabled={dis} placeholder="Empty = all IPs"
                   onChange={(v) => setForm((s) => ({ ...s, end_ip: v }))} />
          </ERow>
          <ERow label="Protocol">
            <ESelect value={form.protocol} disabled={dis}
                     onChange={(v) => setForm((s) => ({ ...s, protocol: v }))}
                     options={["ALL", "TCP", "UDP", "ICMP"].map((v) => ({ value: v, label: v }))} />
          </ERow>
          <ERow label="Interface">
            <ESelect value={form.interface} disabled={dis}
                     onChange={(v) => setForm((s) => ({ ...s, interface: v }))}
                     options={[{ value: "WAN", label: "WAN" }, { value: "LAN", label: "LAN" }]} />
          </ERow>
          <div className="flex flex-wrap items-center justify-end gap-x-2 gap-y-3 border-t border-subtle pt-4 pb-3">
            <Button size="sm" variant="secondary" disabled={busy}
                    aria-label={editing.index === null ? "Cancel adding rule" : `Cancel editing rule ${editing.index}`}
                    onClick={() => closeEditing()}>
              Cancel
            </Button>
            <Button size="sm" variant="primary" busy={busy} disabled={dis || formError !== null}
                    aria-label={enableError ? `Save rule ${editing.index}: select YES or NO for the active status first` : formError !== null ? (editing.index === null ? "Save new rule: fix the source IP marked as invalid first" : `Save rule ${editing.index}: fix the source IP marked as invalid first`) : editing.index === null ? "Save new rule" : `Save rule ${editing.index}`}
                    onClick={() => {
                      onApply("security_fh", {
                        fields: {
                          action: editing.index === null ? "add" : "update",
                          ...(editing.index === null ? {} : { index: editing.index }),
                          enable: form.enable === "true",
                          start_ip: form.start_ip.trim(),
                          end_ip: form.end_ip.trim(),
                          protocol: form.protocol,
                          interface: form.interface,
                        },
                      });
                      closeEditing(true);
                    }}>
              Save
            </Button>
          </div>
        </div>
      )}
      <p className={`pt-2 ${mutedTextXs}`}>
        An ALL rule from the WAN with an empty IP opens remote access (web and other services) from every WAN IP.
        Fill in a source IP range to limit who may connect.
      </p>
    </AccordionCard>
  );
}

function SecurityCard({ dev, managed, busy, refreshBusy, refreshDisabled, refreshDisabledReason, refreshOnExpand, onRefresh, onApply }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
  refreshBusy: boolean; refreshDisabled: boolean; refreshDisabledReason?: string; refreshOnExpand?: boolean;
}) {
  const s: NonNullable<DevSummary["security"]> = dev.security ?? ({} as NonNullable<DevSummary["security"]>);
  const webUser = (s.web_users ?? []).find((u) => Number(u.index) === 1);
  const webAdmin = (s.web_users ?? []).find((u) => Number(u.index) === 2);
  const wlan0 = (dev.wlan ?? [])[0];
  const form = useCardForm({
    ftp_wan: boolStr(s.ftp_wan),
    ftp_lan: boolStr(s.ftp_lan),
    http_wan: boolStr(s.http_wan),
    http_lan: boolStr(s.http_lan),
    ssh_wan: boolStr(s.ssh_wan),
    ssh_lan: boolStr(s.ssh_lan),
    samba_wan: boolStr(s.samba_wan),
    samba_lan: boolStr(s.samba_lan),
    telnet_wan: boolStr(s.telnet_wan),
    telnet_lan: boolStr(s.telnet_lan),
    icmp_echo: boolStr(s.icmp_echo),
    ssh_enable: boolStr(s.ssh_enable),
    telnet_access: boolStr(s.telnet_access),
    cli_username: str(s.cli_username),
    cli_password: "",
    web_user_enable: boolStr(webUser?.enable),
    web_user_name: str(webUser?.username),
    web_user_password: "",
    web_admin_enable: boolStr(webAdmin?.enable),
    web_admin_name: str(webAdmin?.username),
    web_admin_password: "",
    mac_filter: boolStr(wlan0?.mac_filter ?? s.mac_filter),
  });
  const dis = !managed || busy;
  /* Nama akun yang dikosongkan pasti ditolak backend
     (NONEMPTY_STRING_FIELDS: cli_username, web_user_name,
     web_admin_name): tahan Apply di isiannya (putaran 267).
     Kata sandi kosong berarti tidak diubah. */
  const changedKeys = Object.keys(form.changed());
  const nameError = (key: string, label: string) =>
    changedKeys.includes(key)
      ? form.values[key] === "" ? `${label} must not be empty.` : textFieldError(form.values[key], label)
      : undefined;
  const passwordError = (key: string, label: string) =>
    changedKeys.includes(key) && form.values[key] !== "" ? textFieldError(form.values[key], label) : undefined;
  const cliUserError = nameError("cli_username", "CLI user");
  const cliPassError = passwordError("cli_password", "CLI password");
  const webUserError = nameError("web_user_name", "Web user name");
  const webUserPassError = passwordError("web_user_password", "Web user password");
  const webAdminError = nameError("web_admin_name", "Web admin name");
  const webAdminPassError = passwordError("web_admin_password", "Web admin password");
  /* MAC filter ditulis lewat section wlan dengan wlan_index
     WLAN pertama (1-32): tanpa WLAN terbaca atau indeksnya
     tak sah, perubahan itu lama hilang diam-diam dari
     Apply (putaran 271). */
  const wlan0Index = Number(wlan0?.index);
  const macFilterBlocked = changedKeys.includes("mac_filter")
    && !(Number.isInteger(wlan0Index) && wlan0Index >= 1 && wlan0Index <= 32)
    ? "the WLAN index for the MAC filter has not been read yet; refresh the Wireless LAN card first" : undefined;
  const blocked = cliUserError ?? cliPassError ?? webUserError ?? webUserPassError
    ?? webAdminError ?? webAdminPassError ?? macFilterBlocked;
  const R = (label: string, key: string, onLabel?: string, offLabel?: string) => (
    <ERow label={label}>
      <ERadios name={`sec-${key}`} value={form.values[key]} disabled={dis}
               onLabel={onLabel} offLabel={offLabel}
               onChange={(v) => form.set(key, v)} />
    </ERow>
  );
  return (
    <AccordionCard icon={<ShieldCheck size={16} aria-hidden />} title="Security" dirty={form.dirty}
      summary={(
        <MetaSegments segments={[
          <span key="ssh" className="whitespace-nowrap">SSH {s.ssh_enable == null ? dashSr("not read yet") : yesNo(s.ssh_enable)}</span>,
          <span key="tel" className="whitespace-nowrap">Telnet {s.telnet_access == null ? dashSr("not read yet") : yesNo(s.telnet_access)}</span>,
        ]} />
      )}
      onRefresh={onRefresh} refreshBusy={refreshBusy} refreshDisabled={refreshDisabled} refreshDisabledReason={refreshDisabledReason} refreshOnExpand={refreshOnExpand}>
      {R("FTP access from WAN", "ftp_wan")}
      {R("FTP access from LAN", "ftp_lan")}
      {R("Web interface access from WAN", "http_wan")}
      {R("Web interface access from LAN", "http_lan")}
      {R("SSH access from WAN", "ssh_wan")}
      {R("SSH access from LAN", "ssh_lan")}
      {R("Samba access from WAN", "samba_wan")}
      {R("Samba access from LAN", "samba_lan")}
      {R("Telnet access from WAN", "telnet_wan")}
      {R("Telnet access from LAN", "telnet_lan")}
      {R("ICMP Echo reply from WAN", "icmp_echo", "Allow", "Block")}
      {R("SSH service", "ssh_enable")}
      {R("Telnet service", "telnet_access")}
      <ERow label="CLI user" error={cliUserError}><EText mono value={form.values.cli_username} disabled={dis} onChange={(v) => form.set("cli_username", v)} /></ERow>
      <ERow label="CLI password" error={cliPassError}>
        <EPassword label="CLI password" value={form.values.cli_password} disabled={dis}
                   onChange={(v) => form.set("cli_password", v)} />
      </ERow>
      {R("Web user account", "web_user_enable")}
      <ERow label="Web user name" error={webUserError}><EText value={form.values.web_user_name} disabled={dis} onChange={(v) => form.set("web_user_name", v)} /></ERow>
      <ERow label="Web user password" error={webUserPassError}>
        <EPassword label="Web user password" value={form.values.web_user_password} disabled={dis}
                   onChange={(v) => form.set("web_user_password", v)} />
      </ERow>
      {R("Web admin account", "web_admin_enable")}
      <ERow label="Web admin name" error={webAdminError}><EText value={form.values.web_admin_name} disabled={dis} onChange={(v) => form.set("web_admin_name", v)} /></ERow>
      <ERow label="Web admin password" error={webAdminPassError}>
        <EPassword label="Web admin password" value={form.values.web_admin_password} disabled={dis}
                   onChange={(v) => form.set("web_admin_password", v)} />
      </ERow>
      {R("WiFi MAC filter", "mac_filter")}
      <p className={`pt-1 ${mutedTextXs}`}>An empty password means no change.</p>
      <ApplyBar label="Security" dirty={form.dirty} busy={busy} disabled={dis || !!blocked} blockedReason={blocked} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(c)) {
            if (k === "mac_filter") continue;
            if (k.endsWith("_password")) { if (v) fields[k] = v; }
            else if (k === "cli_username" || k.endsWith("_name")) fields[k] = v;
            else fields[k] = v === "true";
          }
          if (Object.keys(fields).length) onApply("security", { fields });
          if ("mac_filter" in c && wlan0 && !macFilterBlocked) {
            onApply("wlan", { wlan_index: wlan0Index, fields: { mac_filter: c.mac_filter === "true" } });
          }
        }} />
    </AccordionCard>
  );
}

function VoiceCard({ dev, managed, busy, refreshBusy, refreshDisabled, refreshDisabledReason, refreshOnExpand, onRefresh, onApply }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
  refreshBusy: boolean; refreshDisabled: boolean; refreshDisabledReason?: string; refreshOnExpand?: boolean;
}) {
  const lines = dev.voice ?? [];
  return (
    <AccordionCard icon={<PhoneCall size={16} aria-hidden />} title="Voice"
      summary={lines.length === 0 ? "not read yet" : <><span className="font-mono-num">{lines.length}</span> {pluralUnit("line", lines.length)}</>} onRefresh={onRefresh} refreshBusy={refreshBusy} refreshDisabled={refreshDisabled} refreshDisabledReason={refreshDisabledReason} refreshOnExpand={refreshOnExpand}>
      {lines.length === 0 && <p className={mutedText}>No voice lines read from the device yet.</p>}
      {lines.map((v, i) => (
        <VoiceLine key={i} voice={v} managed={managed} busy={busy} onApply={onApply} />
      ))}
    </AccordionCard>
  );
}

function VoiceLine({ voice, managed, busy, onApply }: {
  voice: NonNullable<DevSummary["voice"]>[number];
  managed: boolean; busy: boolean; onApply: ApplyFn;
}) {
  const form = useCardForm({
    enable: boolStr(voice.enable),
    directory_number: str(voice.directory_number),
    sip_username: str(voice.sip_username),
    sip_password: "",
  });
  const dis = !managed || busy;
  /* Indeks baris adalah sasaran tulis backend (1-64):
     indeks hilang/nol tidak boleh menjadi baris 1 karangan
     lewat `?? 1` lama, dan username SIP kosong pasti
     ditolak backend (NONEMPTY_STRING_FIELDS) (putaran 267). */
  const lineIndex = Number(voice.line_index);
  const indexValid = Number.isInteger(lineIndex) && lineIndex >= 1 && lineIndex <= 64;
  const changedKeys = Object.keys(form.changed());
  const sipUserError = changedKeys.includes("sip_username")
    ? form.values.sip_username === "" ? "SIP user must not be empty." : textFieldError(form.values.sip_username, "SIP user")
    : undefined;
  const dirNumError = changedKeys.includes("directory_number")
    ? textFieldError(form.values.directory_number, "Directory number") : undefined;
  const sipPassError = changedKeys.includes("sip_password") && form.values.sip_password !== ""
    ? textFieldError(form.values.sip_password, "SIP password") : undefined;
  const blocked = !indexValid ? "the line index has not been read yet; refresh the Voice card first" : sipUserError ?? dirNumError ?? sipPassError;
  return (
    <div className="border-b border-subtle py-2 last:border-0">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className={titleSm}>{indexValid ? `Line ${lineIndex}` : "Line not read yet"}</span>
        <Tr069StatusPill status={voice.status} />
        <span className={mutedTextXs}>
          SIP server {voice.sip_server ? <><span className="font-mono-num">{String(voice.sip_server)}</span>{voice.sip_port != null ? `:${String(voice.sip_port)}` : ""}</> : dashSr("SIP server not read yet")}
        </span>
      </div>
      <ERow label="Line Active"><EBool value={form.values.enable} disabled={dis} onChange={(v) => form.set("enable", v)} /></ERow>
      <ERow label="Directory number" error={dirNumError}><EText mono value={form.values.directory_number} disabled={dis} onChange={(v) => form.set("directory_number", v)} /></ERow>
      <ERow label="SIP user" error={sipUserError}><EText mono value={form.values.sip_username} disabled={dis} onChange={(v) => form.set("sip_username", v)} /></ERow>
      <ERow label="SIP password" error={sipPassError}>
        <EPassword label="SIP password" value={form.values.sip_password} disabled={dis}
                   onChange={(v) => form.set("sip_password", v)} />
      </ERow>
      <ApplyBar label={indexValid ? `voice line ${lineIndex}` : "voice line not read yet"} dirty={form.dirty} busy={busy} disabled={dis || !!blocked} blockedReason={blocked} onCancel={form.reset}
        onApply={() => {
          const c = form.changed();
          const fields: Record<string, unknown> = {};
          for (const [k, v] of Object.entries(c)) {
            if (k === "sip_password") { if (v) fields[k] = v; }
            else if (k === "enable") fields[k] = v === "true";
            else fields[k] = v;
          }
          if (Object.keys(fields).length && indexValid) {
            onApply("voice", { fields, index: lineIndex });
          }
        }} />
    </div>
  );
}

function PortForwardCard({ dev, managed, busy, refreshBusy, refreshDisabled, refreshDisabledReason, refreshOnExpand, onRefresh, onApply, onDeleteMapping }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  onRefresh: () => void; onApply: ApplyFn;
  refreshBusy: boolean; refreshDisabled: boolean; refreshDisabledReason?: string; refreshOnExpand?: boolean; onDeleteMapping: (path: string) => void;
}) {
  const wanBases = [
    ...(dev.ppp ?? []).map((p) => {
      const lbl = wanIndexLabel(p.path, p.index);
      return { path: p.path, label: `PPP${lbl ? ` ${lbl}` : ""} · ${p.name ?? "PPPoE"}` };
    }),
    ...(dev.ip ?? []).map((p) => {
      const lbl = wanIndexLabel(p.path, p.index);
      return { path: p.path, label: `IP${lbl ? ` ${lbl}` : ""} · ${p.name ?? "WAN IP"}` };
    }),
  ];
  const mappings = [
    ...(dev.ppp ?? []).flatMap((p) => (p.port_mappings ?? []).map((m) => ({ ...m, wan: p.name ?? "PPPoE", wan_path: p.path }))),
    ...(dev.ip ?? []).flatMap((p) => (p.port_mappings ?? []).map((m) => ({ ...m, wan: p.name ?? "WAN IP", wan_path: p.path }))),
  ];
  const [form, setForm] = useState({
    wan_path: "", description: "", external_port: "", internal_client: "",
    internal_port: "", protocol: "TCP",
  });
  const dis = !managed || busy;
  const wanPath = form.wan_path || wanBases[0]?.path || "";
  // Port dan Internal IP divalidasi di klien: nilai di luar rentang
  // atau bukan IPv4 disebut di form, bukan gagal sesudah job ACS.
  const portValid = (v: string) => /^\d+$/.test(v.trim()) && Number(v) >= 1 && Number(v) <= 65535;
  const fieldErrors = {
    description: textFieldError(form.description, "Description"),
    external_port: form.external_port.trim() !== "" && !portValid(form.external_port)
      ? "The external port must be a number from 1 to 65535." : undefined,
    /* Backend menilai internal_client dengan _ipv4_field
       (unicast kanonis): ipv4Valid polos meloloskan nol di
       depan dan alamat multicast menjadi galat umum
       (putaran 267). */
    internal_client: form.internal_client.trim() !== "" && !ipv4HostValid(form.internal_client.trim())
      ? "The internal IP must be a valid unicast IPv4 address." : undefined,
    internal_port: form.internal_port.trim() !== "" && !portValid(form.internal_port)
      ? "The internal port must be a number from 1 to 65535." : undefined,
  };
  /* Worker menolak ExternalPort+protokol yang sudah dipakai
     mapping lengkap lain di WAN yang sama bila tujuan
     internalnya berbeda; identitas persis sama dipakai ulang
     idempoten. Perataan mappings lama membuang path WAN
     sehingga konflik lintas WAN tidak bisa dibedakan
     (putaran 273). */
  const strictPort = (v: unknown) => {
    const n = typeof v === "number" && Number.isInteger(v) ? v
      : typeof v === "string" && /^-?\d+$/.test(v.trim()) ? Number(v.trim()) : null;
    return n !== null && n >= 1 && n <= 65535 ? n : null;
  };
  const duplicateExternal = (() => {
    if (!portValid(form.external_port) || !portValid(form.internal_port) || !ipv4HostValid(form.internal_client.trim())) return false;
    const ext = Number(form.external_port);
    const intPort = Number(form.internal_port);
    const client = form.internal_client.trim();
    return mappings.some((m) => {
      if (m.wan_path !== wanPath) return false;
      const mExt = strictPort(m.external_port);
      const mInt = strictPort(m.internal_port);
      const mClient = typeof m.internal_client === "string" ? m.internal_client.trim() : "";
      const mProtocol = typeof m.protocol === "string" ? m.protocol.trim() : "";
      if (mExt === null || mInt === null || !mClient || !mProtocol) return false;
      if (mProtocol.toLowerCase() !== form.protocol.toLowerCase() || mExt !== ext) return false;
      return !(mClient === client && mInt === intPort);
    });
  })();
  if (duplicateExternal && !fieldErrors.external_port) {
    fieldErrors.external_port = "This external port and protocol are already used by another rule on this WAN connection. Edit or delete that rule first.";
  }
  const externalPortText = (m: (typeof mappings)[number]) => {
    const ext = strictPort(m.external_port);
    if (ext === null) return null;
    const end = strictPort(m.external_port_end);
    return end !== null && end !== ext ? `${ext}-${end}` : String(ext);
  };
  const addReady = !!wanPath && !!form.external_port && !!form.internal_client && !!form.internal_port
    && !fieldErrors.description && !fieldErrors.external_port && !fieldErrors.internal_client && !fieldErrors.internal_port;
  return (
    <AccordionCard icon={<ShareNetwork size={16} aria-hidden />} title="Port Forwarding"
      summary={mappings.length === 0 ? "not read yet" : <><span className="font-mono-num">{mappings.length}</span> {pluralUnit("rule", mappings.length)}</>} onRefresh={onRefresh} refreshBusy={refreshBusy} refreshDisabled={refreshDisabled} refreshDisabledReason={refreshDisabledReason} refreshOnExpand={refreshOnExpand}>
      {mappings.length === 0 && <p className={mutedText}>No port forward rules read from the device yet.</p>}
      {/* Baris bertombol Hapus: celah bungkus gap-y-2 setoken
          baris bungkus bertombol lain, bukan gap-y-1 yang
          menempelkan tombol ke meta saat membungkus
          (putaran 183). */}
      {mappings.map((m) => (
        <div key={m.path} className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-subtle py-2 last:border-0">
          <span className={`font-mono-num ${titleSm}`}>
            {orDashSr(m.protocol, "protocol not read yet")} {externalPortText(m) ?? dashSr("external port not read yet")} → {orDashSr(m.internal_client, "internal client not read yet")}:{orDashSr(m.internal_port, "internal port not read yet")}
          </span>
          <TonePill tone={m.enabled ? "up" : "idle"}>{m.enabled == null ? dashSr("active status not read yet") : m.enabled ? "Active" : "Inactive"}</TonePill>
          <MetaSegments className={mutedTextXs} segments={[
            <span key="w" className="break-words">{m.wan}</span>,
            ...(m.description ? [<span key="d" className="break-words">{String(m.description)}</span>] : []),
            ...(m.remote_host ? [<span key="r" className="break-words">Remote host <span className="font-mono-num">{String(m.remote_host)}</span></span>] : []),
          ]} />
          <span className="ml-auto">
            <Button size="sm" variant="dangerQuiet" disabled={dis}
                    aria-label={`Delete port forward ${m.protocol ?? "protocol not read yet"} ${externalPortText(m) ?? "external port not read yet"} to ${m.internal_client ?? "internal client not read yet"}:${m.internal_port ?? "internal port not read yet"}`}
                    onClick={() => onDeleteMapping(m.path)}>
              Delete
            </Button>
          </span>
        </div>
      ))}
      <div className="mt-4 border-t border-subtle pt-4">
        <p className="mb-1 text-xs font-semibold text-muted">Add rule</p>
        {/* Tanpa koneksi WAN terbaca, select ini kosong dan tombol
            Tambah terhalang oleh sebab itu, bukan oleh isian port:
            sebabnya disebut di baris ini dan di petunjuk tombol
            (putaran 207). */}
        <ERow label="WAN Connection" hint={wanBases.length === 0 ? "No WAN connections read from the device yet; refresh the TR-069 panel first." : undefined}>
          <ESelect value={wanPath} disabled={dis || wanBases.length === 0}
                   onChange={(v) => setForm((s) => ({ ...s, wan_path: v }))}
                   options={wanBases.map((w) => ({ value: w.path, label: w.label }))} />
        </ERow>
        <ERow label="Description" error={fieldErrors.description}><EText value={form.description} disabled={dis} onChange={(v) => setForm((s) => ({ ...s, description: v }))} /></ERow>
        <ERow label="External port" error={fieldErrors.external_port}><EText mono type="number" value={form.external_port} disabled={dis} onChange={(v) => setForm((s) => ({ ...s, external_port: v }))} /></ERow>
        <ERow label="Internal IP" error={fieldErrors.internal_client}><EText mono value={form.internal_client} disabled={dis} onChange={(v) => setForm((s) => ({ ...s, internal_client: v }))} /></ERow>
        <ERow label="Internal port" error={fieldErrors.internal_port}><EText mono type="number" value={form.internal_port} disabled={dis} onChange={(v) => setForm((s) => ({ ...s, internal_port: v }))} /></ERow>
        <ERow label="Protocol">
          <ESelect value={form.protocol} disabled={dis} onChange={(v) => setForm((s) => ({ ...s, protocol: v }))}
                   options={["TCP", "UDP", "TCP/UDP"].map((v) => ({ value: v, label: v }))} />
        </ERow>
        {/* Galat tidak sah menempel ke isiannya lewat ERow; isian
            wajib yang belum lengkap disebut ringkas di sini. */}
        {/* Petunjuk sebab tombol terhalang: mt-1.5 setoken
            petunjuk Field (putaran 173). */}
        {!addReady && !dis && !fieldErrors.description && !fieldErrors.external_port && !fieldErrors.internal_client && !fieldErrors.internal_port && (
          <p id="tr069-pf-hint" className={`mt-1.5 ${mutedTextXs}`}>{wanBases.length === 0
            ? "No WAN connections read from the device yet; refresh the TR-069 panel first."
            : "Fill in the external port, internal IP, and internal port to add a rule."}</p>
        )}
        {/* mt-4: total 24px of isian terakhir ke tombol
            (ERow py-2 8px + 16px) setoken baris aksi formulir
            rule ACL di kartu yang sama (pt-4 sesudah ERow):
            mt-2 lama membuat tombol Tambah 8px lebih rapat
            ke isiannya daripada formulir saudaranya. */}
        <div className={formActionsEnd}>
          {/* Saat galat isian tampil, petunjuk isian wajib disembunyikan
              dan tombol ini mati tanpa sebab terbaca of tombolnya:
              sebabnya masuk nama aksesibel (putaran 209), galatnya
              sendiri tetap menempel ke isian lewat ERow. */}
          <Button id="tr069-pf-add" size="sm" variant="primary" className={btnWide} busy={busy} disabled={dis || !addReady}
                  aria-label={!dis && (fieldErrors.description || fieldErrors.external_port || fieldErrors.internal_client || fieldErrors.internal_port) ? "Add port forward: fix the fields marked as invalid first" : undefined}
                  aria-describedby={!addReady && !dis && !fieldErrors.description && !fieldErrors.external_port && !fieldErrors.internal_client && !fieldErrors.internal_port ? "tr069-pf-hint" : undefined}
                  onClick={() => onApply("port_forward", {
                    fields: {
                      action: "add", wan_path: wanPath,
                      description: form.description,
                      external_port: Number(form.external_port),
                      internal_client: form.internal_client,
                      internal_port: Number(form.internal_port),
                      protocol: form.protocol,
                    },
                  })}>
            Add port forward
          </Button>
        </div>
      </div>
    </AccordionCard>
  );
}

function Tr069Sections({ dev, managed, busy, refreshingKey, sectionTimestamps, onRefresh, onApply, onDeleteMapping }: {
  dev: DevSummary; managed: boolean; busy: boolean;
  /** Kunci bagian yang sedang di-refresh; spinner hanya di
      kartu itu, tombol kartu lain mati tanpa spinner. */
  refreshingKey: string | null;
  /** Cap waktu ACS per bagian untuk refresh cerdas saat kartu
      dibuka (perintah pemilik 2026-12-09). */
  sectionTimestamps?: SectionTimestamps;
  onRefresh: (key: string, paths: string[]) => void;
  onApply: ApplyFn;
  onDeleteMapping: (path: string) => void;
}) {
  const g: NonNullable<DevSummary["general"]> = dev.general ?? ({} as NonNullable<DevSummary["general"]>);
  const ports = dev.lan_ports ?? [];
  /* Port berstatus belum terbaca bukan port terputus: ringkasan
     lama menghitungnya tidak terhubung dan mengaku "0 of 0
     ports connected" selagi daftar port belum terbaca
     (putaran 263). */
  const knownStatusPorts = ports.filter((p) => typeof p.status === "string" && p.status.trim() !== "" && p.status.trim().toLowerCase() !== "unknown");
  const connectedPorts = knownStatusPorts.filter((p) => (p.status as string).trim().toLowerCase() === "up").length;
  const unknownStatusPorts = ports.length - knownStatusPorts.length;
  const hosts = dev.hosts ?? [];
  const survey = dev.site_survey ?? [];
  // Per bagian hanya subtree-nya sendiri yang di-refresh
  // (perintah pemilik 2026-12-09): WLAN Counters cukup
  // WLANConfiguration, LAN Devices cukup Hosts, Survey WiFi
  // cukup NeighboringWiFiDiagnostic, koneksi PPP/IP cukup
  // instance koneksinya.
  const rb = (key: string) => busy && refreshingKey === key;
  /* Refresh per kartu adalah aksi ACS: ONU OMCI pasti
     ditolak backend 409, jadi tombol dan refresh-saat-buka
     ditahan sejak awal dengan sebab memasang profil TR-069
     (putaran 273), bukan hanya saat job lain berjalan. */
  const rd = (key: string) => !managed || (busy && refreshingKey !== key);
  const rr = !managed ? "Install a TR-069 profile from the app first" : undefined;
  // Bagian basi di-refresh saat kartunya dibuka (sekali per
  // pasang kartu), bukan seluruh panel saat panel dibuka.
  const st = (paths: string[]) => anyStale(sectionTimestamps, paths);
  // Hanya SSID aktif yang tampil sebagai kartu (perintah pemilik
  // 2026-12-09): Inactive SSIDs bawaan device (fh_ssid2 dan
  // sejenisnya) memenuhi panel tanpa dipakai. Inactive SSIDs
  // tetap bisa dibuka lewat baris pengungkap di bawah daftar
  // supaya operator masih bisa mengaktifkannya of panel.
  const wlanAll = dev.wlan ?? [];
  /* SSID ber-enable belum terbaca (null) bukan SSID
     nonaktif: bentuk lama menghitungnya di "Inactive
     SSIDs" dan menyembunyikan kartunya, lalu WLAN Counters
     mengaku tidak ada SSID aktif (putaran 267). SSID belum
     terbaca tampil sebagai kartu langsung; pengungkap
     Inactive hanya untuk enable === false yang terbukti. */
  const wlanEnabled = wlanAll.filter((w) => w.enable !== false);
  const wlanDisabled = wlanAll.filter((w) => w.enable === false);
  const [showDisabledSsid, setShowDisabledSsid] = useState(false);
  return (
    /* Jarak antar kartu akordeon gap-4 setoken tumpukan
       kartu mobile TableCard: gap-2.5 lama membuat
       belasan kartu berbingkai terasa menempel satu sama
       lain dibanding tumpukan kartu lain di rute fokus;
       cermin skeleton di atas memakai gap yang sama
       (putaran 247). */
    <div className="mt-4 flex flex-col gap-4">
      <GeneralCard dev={dev} managed={managed} busy={busy}
                   refreshBusy={rb("general")} refreshDisabledReason={rr} refreshDisabled={rd("general")} refreshOnExpand={st([PATHS.general])}
                   onRefresh={() => onRefresh("general", [PATHS.general])} onApply={onApply} />
      {(dev.ppp ?? []).map((p) => (
        <PppCard key={p.path} ppp={p} managed={managed} busy={busy}
                 refreshBusy={rb(`ppp:${p.path}`)} refreshDisabledReason={rr} refreshDisabled={rd(`ppp:${p.path}`)} refreshOnExpand={st([PATHS.wan])}
                 onRefresh={() => onRefresh(`ppp:${p.path}`, [p.path])} onApply={onApply} />
      ))}
      <PortForwardCard dev={dev} managed={managed} busy={busy}
                       refreshBusy={rb("portforward")} refreshDisabledReason={rr} refreshDisabled={rd("portforward")} refreshOnExpand={st([PATHS.wanConn])}
                       onRefresh={() => onRefresh("portforward", [PATHS.wanConn])} onApply={onApply}
                       onDeleteMapping={onDeleteMapping} />
      {(dev.ip ?? []).map((p) => (
        <IpCard key={p.path} ip={p} managed={managed} busy={busy}
                refreshBusy={rb(`ip:${p.path}`)} refreshDisabledReason={rr} refreshDisabled={rd(`ip:${p.path}`)} refreshOnExpand={st([PATHS.wan])}
                onRefresh={() => onRefresh(`ip:${p.path}`, [p.path])} onApply={onApply} />
      ))}
      <LanDhcpCard dev={dev} managed={managed} busy={busy}
                   refreshBusy={rb("landhcp")} refreshDisabledReason={rr} refreshDisabled={rd("landhcp")} refreshOnExpand={st([PATHS.lanDhcp])}
                   onRefresh={() => onRefresh("landhcp", [PATHS.lanDhcp])} onApply={onApply} />
      <AccordionCard icon={<PlugsConnected size={16} aria-hidden />} title="LAN Ports"
        summary={ports.length === 0 ? "not read yet" : unknownStatusPorts > 0
          ? <><span className="font-mono-num">{connectedPorts}</span> connected · <span className="font-mono-num">{unknownStatusPorts}</span> status not read yet</>
          : <><span className="font-mono-num">{connectedPorts}</span> of <span className="font-mono-num">{ports.length}</span> {pluralUnit("port", ports.length)} connected</>}
        onRefresh={() => onRefresh("lanports", [PATHS.lanPorts])} refreshBusy={rb("lanports")} refreshDisabledReason={rr} refreshDisabled={rd("lanports")} refreshOnExpand={st([PATHS.lanPorts])}>
        {ports.length === 0 && <p className={mutedText}>LAN ports not read from the device yet.</p>}
        {ports.map((p) => (
          <LanPortRow key={String(p.index)} port={p} managed={managed} busy={busy} onApply={onApply} />
        ))}
      </AccordionCard>
      <AccordionCard icon={<ChartLine size={16} aria-hidden />} title="LAN Counters"
        summary="Traffic per LAN port" onRefresh={() => onRefresh("lancounters", [PATHS.lanPorts])} refreshBusy={rb("lancounters")} refreshDisabledReason={rr} refreshDisabled={rd("lancounters")} refreshOnExpand={st([PATHS.lanPorts])}>
        {ports.length === 0 && <p className={mutedText}>No counters read yet.</p>}
        {ports.map((p) => (
          <Row key={String(p.index)} label={p.name ? String(p.name) : "Port name not read yet"}>
            <MetaSegments segments={[
              <span key="rx" className="whitespace-nowrap">Received <BytesText value={p.counters?.bytes_received} /></span>,
              <span key="tx" className="whitespace-nowrap">Sent <BytesText value={p.counters?.bytes_sent} /></span>,
              <span key="pk" className="whitespace-nowrap">packets <span className="font-mono-num">{orDashSr(p.counters?.packets_received, "incoming packets not read yet")}/{orDashSr(p.counters?.packets_sent, "outgoing packets not read yet")}</span></span>,
              <span key="er" className="whitespace-nowrap">errors <span className="font-mono-num">{orDashSr(p.counters?.errors_received, "incoming errors not read yet")}/{orDashSr(p.counters?.errors_sent, "outgoing errors not read yet")}</span></span>,
            ]} />
          </Row>
        ))}
      </AccordionCard>
      {wlanEnabled.map((w) => (
        <WlanCard key={String(w.index)} wlan={w} managed={managed} busy={busy}
                  refreshBusy={rb(`wlan:${String(w.index)}`)} refreshDisabledReason={rr} refreshDisabled={rd(`wlan:${String(w.index)}`)} refreshOnExpand={st([PATHS.wlanAll])}
                  onRefresh={() => onRefresh(`wlan:${String(w.index)}`, [PATHS.wlan(Number(w.index))])} onApply={onApply} />
      ))}
      {wlanDisabled.length > 0 && (
        <button type="button" onClick={() => setShowDisabledSsid(!showDisabledSsid)}
                aria-expanded={showDisabledSsid}
                className="flex min-h-11 items-center justify-between gap-3 rounded-xl border border-dashed border-line px-4 py-2.5 text-left text-sm text-secondary transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle active:bg-subtle sm:px-5">
          <span>Inactive SSIDs <span className="font-mono-num">{wlanDisabled.length}</span></span>
          <CaretDown size={16} aria-hidden className={`shrink-0 text-muted transition-transform duration-[var(--motion-entrance)] ease-out motion-reduce:transition-none ${showDisabledSsid ? "rotate-180" : ""}`} />
        </button>
      )}
      {showDisabledSsid && wlanDisabled.map((w) => (
        <WlanCard key={String(w.index)} wlan={w} managed={managed} busy={busy}
                  refreshBusy={rb(`wlan:${String(w.index)}`)} refreshDisabledReason={rr} refreshDisabled={rd(`wlan:${String(w.index)}`)} refreshOnExpand={st([PATHS.wlanAll])}
                  onRefresh={() => onRefresh(`wlan:${String(w.index)}`, [PATHS.wlan(Number(w.index))])} onApply={onApply} />
      ))}
      <AccordionCard icon={<ChartLine size={16} aria-hidden />} title="WLAN Counters"
        summary="Traffic per active SSID" onRefresh={() => onRefresh("wlancounters", [PATHS.wlanAll])} refreshBusy={rb("wlancounters")} refreshDisabledReason={rr} refreshDisabled={rd("wlancounters")} refreshOnExpand={st([PATHS.wlanAll])}>
        {wlanEnabled.length === 0 && <p className={mutedText}>{wlanAll.length === 0 ? "No WLAN counters read from the device yet." : "No active SSIDs. Inactive SSID counters are not shown."}</p>}
        {wlanEnabled.map((w) => (
          <Row key={String(w.index)} label={w.ssid ? `SSID ${String(w.index)} · ${String(w.ssid)}` : `SSID ${String(w.index)} not read yet`}>
            <MetaSegments segments={[
              <span key="rx" className="whitespace-nowrap">Received <BytesText value={w.counters?.bytes_received} /></span>,
              <span key="tx" className="whitespace-nowrap">Sent <BytesText value={w.counters?.bytes_sent} /></span>,
              <span key="psk" className="whitespace-nowrap">PSK failures <span className="font-mono-num">{orDashSr(w.counters?.psk_failures, "PSK failures not read yet")}</span></span>,
            ]} />
          </Row>
        ))}
      </AccordionCard>
      <AccordionCard icon={<MagnifyingGlass size={16} aria-hidden />} title="WiFi Survey"
        summary={survey.length === 0 ? "not read yet" : <><span className="font-mono-num">{survey.length}</span> {pluralUnit("network", survey.length)} visible</>} onRefresh={() => onRefresh("survey", [PATHS.survey])} refreshBusy={rb("survey")} refreshDisabledReason={rr} refreshDisabled={rd("survey")} refreshOnExpand={st([PATHS.survey])}>
        {survey.length === 0 && <p className={mutedText}>No survey results read from the device yet.</p>}
        {survey.map((s, i) => (
          <Row key={i} label={dash(s.ssid) === "—" ? "SSID not read yet" : dash(s.ssid)}>
            <Segs parts={[<>channel {s.channel == null ? dashSr("not read yet") : <span className="font-mono-num">{String(s.channel)}</span>}</>, <>signal {s.signal == null ? dashSr("not read yet") : <><span className="font-mono-num">{String(s.signal)}</span> dBm</>}</>, dash(s.security) === "—" ? dashSr("security not read yet") : dash(s.security), dash(s.bssid) === "—" ? dashSr("BSSID not read yet") : <span className="font-mono-num">{dash(s.bssid)}</span>]} />
          </Row>
        ))}
      </AccordionCard>
      <AccordionCard icon={<Users size={16} aria-hidden />} title="LAN Devices"
        summary={hosts.length === 0 ? "not read yet" : <><span className="font-mono-num">{hosts.length}</span> {pluralUnit("device", hosts.length)} on the LAN</>} onRefresh={() => onRefresh("hosts", [PATHS.hosts])} refreshBusy={rb("hosts")} refreshDisabledReason={rr} refreshDisabled={rd("hosts")} refreshOnExpand={st([PATHS.hosts])}>
        {hosts.length === 0 && <p className={mutedText}>No hosts read from the device yet.</p>}
        {hosts.map((h, i) => (
          <Row key={i} label={h.hostname ? String(h.hostname) : h.ip ? String(h.ip) : "Host not read yet"}>
            <Segs parts={[dash(h.mac) === "—" ? dashSr("MAC not read yet") : <span className="font-mono-num">{dash(h.mac)}</span>, dash(h.ip) === "—" ? dashSr("IP not read yet") : <span className="font-mono-num">{dash(h.ip)}</span>, dash(h.interface_type) === "—" ? dashSr("interface type not read yet") : dash(h.interface_type)]} />
          </Row>
        ))}
      </AccordionCard>
      {dev.fh_acl != null ? (
        <FhSecurityCard dev={dev} managed={managed} busy={busy}
                        refreshBusy={rb("security")} refreshDisabledReason={rr} refreshDisabled={rd("security")} refreshOnExpand={st([PATHS.security, dev.fh_acl != null ? `${IGD}.X_FH_ACL` : `${IGD}.X_HW_Security`])}
                        onRefresh={() => onRefresh("security", [`${IGD}.X_FH_ACL`, PATHS.security])} onApply={onApply} />
      ) : (
        <SecurityCard dev={dev} managed={managed} busy={busy}
                      refreshBusy={rb("security")} refreshDisabledReason={rr} refreshDisabled={rd("security")} refreshOnExpand={st([PATHS.security, dev.fh_acl != null ? `${IGD}.X_FH_ACL` : `${IGD}.X_HW_Security`])}
                      onRefresh={() => onRefresh("security", [PATHS.security, `${IGD}.X_HW_Security`])} onApply={onApply} />
      )}
      <VoiceCard dev={dev} managed={managed} busy={busy}
                 refreshBusy={rb("voice")} refreshDisabledReason={rr} refreshDisabled={rd("voice")} refreshOnExpand={st([PATHS.voice])}
                 onRefresh={() => onRefresh("voice", [PATHS.voice])} onApply={onApply} />
      <AccordionCard icon={<Info size={16} aria-hidden />} title="Device Log"
        summary="Device notes" onRefresh={() => onRefresh("log", [PATHS.log])} refreshBusy={rb("log")} refreshDisabledReason={rr} refreshDisabled={rd("log")} refreshOnExpand={st([PATHS.log])}>
        {g.device_log ? (
          /* Radius-md dan bantalan p-3.5 setoken blok pre Log,
             JobTrace, dan skrip VPN (putaran 113, 153).
             tabIndex + aria-label dan overscroll-x-contain
             setoken blok pre lain (Jejak CLI, skrip VPN,
             dialog Logs): log device yang bergulir ini
             terjangkau keyboard, geser mendatar mentok tidak
             merambat, gulir tegak mentok merambat alami ke
             halaman (contain penuh menahannya, keluhan pemilik
             2026-12-09). */
          <pre tabIndex={0} aria-label="Device log" className="max-h-64 overflow-auto overscroll-x-contain whitespace-pre-wrap rounded-md bg-sunken p-3.5 font-mono-num text-xs text-ink [overflow-wrap:anywhere]">
            {String(g.device_log)}
          </pre>
        ) : (
          <p className={mutedText}>The device log is empty or not read yet.</p>
        )}
      </AccordionCard>
    </div>
  );
}

export function Tr069ProfileModal({ d, onClose, onDone }: {
  d: OnuDetail; onClose: () => void; onDone: (jobId: number) => void;
}) {
  const toast = useToast();
  const [selected, setSelected] = useState<string | null>(null);
  const [vlanMode, setVlanMode] = useState<"management" | "internet" | null>(null);
  const tr069 = useQuery({
    queryKey: ["onu-tr069", d.id],
    queryFn: () => api<OnuTr069>(`/api/onus/${d.id}/tr069`),
  });
  const profiles = useQuery({
    queryKey: ["tr069-profiles"],
    queryFn: () => api<Tr069Profile[]>("/api/settings/tr069/profiles"),
  });
  const act = useMutation({
    mutationFn: (body: { profile_id: number | null; vlan_mode?: string }) =>
      api<{ job_id: number }>(`/api/onus/${d.id}/tr069/actions/push-profile`, {
        method: "POST", json: body,
      }),
    // Job berjalan di latar belakang (keputusan pemilik 2026-12-04):
    // popup langsung tertutup sesudah job dibuat, panel TR-069
    // menonton hasilnya, dan toast memberi tahu bila pengguna pergi.
    onSuccess: (r) => {
      toast.info(`TR-069 profile job #${r.job_id} is running in the background`);
      onDone(r.job_id);
      onClose();
    },
    // Save kedua selagi pemasangan sebelumnya masih berjalan menjawab
    // 409 berisi job aktif: tonton job itu dan tutup popup, jangan
    // tampilkan galat mentah "masih pending/running" ke pengguna.
    onError: (e) => {
      if (e instanceof ApiError && e.status === 409 && e.activeJobId) {
        toast.info("TR-069 profile installation is in progress. The result will be reported here; check the profile selection again when it finishes.");
        onDone(e.activeJobId);
        onClose();
      }
    },
  });

  const t = tr069.data;
  const managed = t?.config_method === "tr069";
  const activeProfiles = (profiles.data ?? []).filter((p) => p.is_active);
  const currentValue = managed && t?.profile ? String(t.profile.id) : "disable";
  const value = selected ?? currentValue;
  /* Galat kirim lama tidak menetap selagi pilihan dikoreksi:
     galat di kaki modal terbaca sebagai penilaian atas pilihan
     yang baru diubah (pola drawer profil Settings putaran 125). */
  const pickProfile = (v: string) => { setSelected(v); if (act.isError) act.reset(); };
  const pickMode = (v: "management" | "internet") => { setVlanMode(v); if (act.isError) act.reset(); };
  /* Profile terpasang yang tidak ada di daftar aktif (gagal muat
     atau profil dinonaktifkan) tetap tampil sebagai opsi
     cadangan supaya select nonaktif tidak mengaku Inactive. */
  const profileOptions = t?.profile && !activeProfiles.some((p) => p.id === t.profile?.id)
    ? [...activeProfiles, t.profile]
    : activeProfiles;
  /* Profil terpilih dibaca dari daftar opsi yang sama dengan
     select-nya (termasuk cadangan profil terpasang nonaktif):
     membaca dari activeProfiles saja membuat profil terpasang
     yang dinonaktifkan tampil terpilih di select tetapi
     ringkasan ACS URL/username mengaku "no profile selected
     yet" dan mode VLAN jatuh ke Management (putaran 261). */
  const chosen = profileOptions.find((p) => String(p.id) === value) ?? null;
  /* Push backend menolak profil nonaktif (404) dan profil
     berpasangan kredensial pincang (422): opsi cadangan
     profil terpasang yang dinonaktifkan lama tetap bisa
     dipilih dan perubahan mode VLAN saja menghidupkan
     Simpan menuju penolakan umum (putaran 269). Tandai
     opsi tak layak mati berlabel dan tahan Simpan bila
     nilai terpilih adalah profil itu. */
  const profileBlock = (p: Tr069Profile) => !p.is_active
    ? "inactive"
    : (!!p.username) !== p.has_password ? "credentials incomplete" : null;
  const chosenBlock = chosen ? profileBlock(chosen) : null;
  const mode = vlanMode ?? (chosen?.vlan_mode === "internet" ? "internet" : "management");
  /* Gerbang jalur inform backend (_validate_tr069_push_path)
     dicerminkan persis: VLAN manajemen terpasang dipilih
     _pick_installed_mgmt_vlan dari nomor service_vlans yang
     tipe efektifnya management (baris OLT menang atas
     global), kandidat berbaris OLT didahulukan, lalu urutan
     service_vlans. d.mgmt_vlan hanya kandidat pertama dan
     bisa beda bila dua VLAN management terpasang, jadi
     pilihan backend dihitung ulang dari daftar VLAN OLT;
     selagi daftar itu belum termuat d.mgmt_vlan dipakai
     (putaran 273). */
  const vlansQ = useQuery({
    queryKey: ["vlans", d.olt_id],
    queryFn: () => api<Vlan[]>(`/api/vlans?olt_id=${d.olt_id}`),
  });
  const installedMgmt = (() => {
    if (!vlansQ.data) return d.mgmt_vlan ?? null;
    const eff = new Map<number, Vlan>();
    for (const v of vlansQ.data) {
      if (v.olt_id !== d.olt_id && v.olt_id != null) continue;
      const cur = eff.get(v.vlan_id);
      if (!cur || (v.olt_id !== null && cur.olt_id == null)) eff.set(v.vlan_id, v);
    }
    const serviceVlans = (d as { service_vlans?: { vlan_id: number }[] | null }).service_vlans ?? [];
    const candidates = serviceVlans.map((r) => r.vlan_id)
      .filter((n) => eff.get(n)?.type === "management");
    if (candidates.length === 0) return null;
    return candidates.find((n) => eff.get(n)?.olt_id != null) ?? candidates[0];
  })();
  const pathBlock = value === "disable" || !chosen ? null
    : mode === "management"
      ? chosen.mgmt_vlan != null && installedMgmt !== chosen.mgmt_vlan
        ? `This profile specifies management VLAN ${chosen.mgmt_vlan}, but this ONU does not have a Management IP installed on that VLAN. Install a Management IP on VLAN ${chosen.mgmt_vlan} first, clear mgmt_vlan in the profile, or choose Follow Internet (PPPoE).`
        : installedMgmt == null
          ? "Management mode requires a Management IP installed on this ONU. Install a Management IP first or choose Follow Internet (PPPoE)."
          : null
      : !d.vlan_id
        ? "Follow Internet (PPPoE) requires a primary VLAN on this ONU. Set the ONU VLAN first or choose Management."
        : null;
  const dirty = value !== currentValue
    || (value !== "disable" && mode !== (t?.profile?.vlan_mode === "internet" ? "internet" : "management"));

  return (
    <ModalShell
      title="TR-069 Profile" icon={<Broadcast size={16} aria-hidden />}
      onClose={onClose} action="Save"
      busy={act.isPending}
      error={act.error && !(act.error instanceof ApiError && act.error.status === 409 && act.error.activeJobId) ? act.error.message : null}
      dirty={dirty}
      disabled={!dirty || profiles.isPending || tr069.isPending || vlansQ.isPending || profiles.isError || tr069.isError || chosenBlock !== null || pathBlock !== null}
      disabledReason={profiles.isPending || tr069.isPending || vlansQ.isPending ? "Loading TR-069 profile options…"
        : profiles.isError || tr069.isError ? "Failed to load TR-069 profile options."
        : chosenBlock === "inactive" ? "The installed profile is inactive and cannot be pushed. Choose an active profile or Inactive."
        : chosenBlock === "credentials incomplete" ? "This profile has an incomplete ACS username/password pair and cannot be pushed. Fix it in TR-069 settings first."
        : pathBlock ?? undefined}
      onSubmit={() => act.mutate(value === "disable"
        ? { profile_id: null }
        : { profile_id: Number(value), vlan_mode: mode })}
    >
      <ModalRow label="Profile" error={chosenBlock === "inactive" ? "The installed profile is inactive. Choose an active profile or Inactive." : chosenBlock === "credentials incomplete" ? "This profile has an incomplete ACS username/password pair. Fix it in TR-069 settings first." : undefined}>
        {/* Select tetap setinggi field selama pilihan dimuat atau
            gagal: cabang galat lama mengganti select dengan teks
            pendek sehingga modal menyusut lalu melompat saat
            pilihan tiba, dan select berisi Inactive saja terbaca
            seperti tidak ada profil (sisa putaran 125; pola
            select async modal ONU putaran 125). */}
        <Select value={value} onChange={pickProfile} label="Profile" autoFocus
                disabled={profiles.isPending || tr069.isPending || profiles.isError || tr069.isError}
                ariaDescribedBy={profiles.isPending || tr069.isPending || profiles.isError || tr069.isError ? "onu-tr069-profile-note" : undefined}>
          <option value="disable">Inactive</option>
          {profileOptions.map((p) => {
            const block = profileBlock(p);
            return (
              <option key={p.id} value={p.id} disabled={block !== null && String(p.id) !== value}>
                {p.name}{block ? ` (${block})` : ""}
              </option>
            );
          })}
        </Select>
        <FilterStateNote id="onu-tr069-profile-note" loading={profiles.isPending || tr069.isPending}
                         error={profiles.isError || tr069.isError ? "Failed to load TR-069 profile options." : null}
                         onRetry={() => { profiles.refetch(); tr069.refetch(); }}
                         retryBusy={profiles.isFetching || tr069.isFetching} label="TR-069 profile" />
      </ModalRow>
      <ModalRow label="VLAN" error={pathBlock ?? undefined}>
        <Radios name="tr069-vlan" value={mode} onChange={pickMode}
                options={[
                  { value: "management", label: "Management", disabled: value === "disable" },
                  { value: "internet", label: "Follow Internet (PPPoE)", disabled: value === "disable" },
                ]} />
      </ModalRow>
      {/* HelpPanel bersama of ModalShell: salinan kelas
          tulisan tangan lama menduplikasi panel catatan modal
          persis (mt-2.5, px-3.5) sehingga dua salinan bisa
          menyimpang diam-diam saat token panel diubah
          (putaran 231). */}
      <HelpPanel>
        <p className="text-sm"><span className={strongInk}>ACS URL:</span>{" "}
          {chosen?.acs_url ? <span className={`${monoBreak} text-muted`}>{chosen.acs_url}</span> : dashSr("no profile selected yet")}</p>
        <p className="text-sm"><span className={strongInk}>Username:</span>{" "}
          {chosen?.username ? <span className={`${monoBreak} text-muted`}>{chosen.username}</span> : dashSr("no profile selected yet")}</p>
      </HelpPanel>
      <Help>
        Select a profile, then Save to push the TR-069 configuration to the ONU
        via the OLT CLI. Edit profiles in Settings, TR-069.
      </Help>
    </ModalShell>
  );
}
