import { ArrowClockwise, Broadcast, Clock, Globe, GlobeX, Info, Key, MagnifyingGlass, SignIn, Thermometer, Trash, User, Wrench } from "@phosphor-icons/react";
import type { Icon } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { Bar, ErrorState, PageTitle, RX_BUCKETS, StatusBadge, fmtAgo, fmtTime, nf, type RxBucket } from "../components/data";
import { Button, buttonClass } from "../components/ui/button";
import { IconTile, KpiCard, SectionHead } from "../components/ui/KpiCard";
import type { KpiTint } from "../components/ui/KpiCard";
import { api, type Dashboard as Dash, type OltRow } from "../lib/api";
import { useAuth } from "../lib/auth";
import { LOG_CATEGORIES } from "./Logs";

const sum = (r: Record<string, number>) => Object.values(r).reduce((a, b) => a + b, 0);

/** Baris kartu KPI (DESIGN §12.2/§15.3, pola SmartOLT §1.3): 4 KpiCard,
 *  data SAMA dengan strip lama (angka, subline, tautan filter) — hanya
 *  disajikan ulang. Angka memakai .font-mono-num dari KpiCard (audit §5A).
 *  Tint latar 2 detik saat auto-refresh mengubah angka diteruskan lewat prop
 *  `changed` (kunci snapshot: olt/online/notOnline/unconfigured), sama
 *  seperti SignalCard. */
function KpiGrid({ d, isManager, changed }: { d: Dash; isManager: boolean; changed: ReadonlySet<string> }) {
  const onu = d.onu_by_status;
  const total = sum(onu);
  const online = onu.online ?? 0;
  // "Tidak online" = total - online, termasuk unknown. Link-nya harus memakai
  // SEMUA status itu (filter status backend menerima list), bukan hanya
  // ?status=offline yang dulu hanya menampilkan subset dari angka kartu.
  const notOnline = total - online;
  const notOnlineQuery = ["offline", "los", "dying_gasp", "power_off", "unknown"]
    .map((s) => `status=${s}`).join("&");
  const onlinePct = total > 0 ? Math.round((online / total) * 100) : 0;
  return (
    // Kartu terpisah (pola KPI dashboard-design), grid 2 kolom HP (tile
    // ringkas ala aplikasi, sejak 2026-12-01 — 1 kolom penuh membuat
    // kartu terasa kosong dan scroll panjang), 4 kolom lg, rata kiri.
    // tracking-display di sini diwariskan ke angka besar KpiCard
    // (letter-spacing -0.015em, class didefinisikan Tahap 0; angka hidup
    // di dalam KpiCard milik Tahap 1, jadi tidak bisa ditempel langsung).
    // Label uppercase menimpa warisan ini dengan tracking-wider sendiri.
    <div className="stagger grid grid-cols-2 gap-2.5 tracking-display sm:gap-3 lg:grid-cols-4">
      {/* olt_by_status dihitung dari OLT aktif saja, sedangkan tabel OLT di bawah
          menampilkan semua OLT non-terhapus — labelnya dibuat jujur, bukan "Total".
          Subteks hijau + dot STATIS (audit §5A: dot live pulse diterjemahkan
          jadi dot statis, tanpa pulse — tanpa animasi loop, DESIGN §15.3). */}
      <KpiCard label="OLT Aktif" value={nf.format(sum(d.olt_by_status))}
        context={<><span className="size-1.5 shrink-0 rounded-full bg-signal-good" aria-hidden /><span className="text-signal-good"><span className="font-mono-num">{nf.format(d.olt_by_status.online ?? 0)}</span> terhubung</span></>}
        icon={<Broadcast size={20} />} tint="fiber"
        to={isManager ? "/settings/olts" : undefined} changed={changed.has("olt")} />
      {/* Progress bar tipis di bawah (Bar bersama, tone dibalik dari UsageBar:
          100% = semua ONU online = hijau, lihat OnuRatioBar di bawah).
          Garis 2px: Bar bersama h-1 (4px, data.tsx di luar cakupan),
          dipotong lewat pembungkus overflow-hidden. */}
      <KpiCard label="ONU Online" value={nf.format(online)} context={<>dari <span className="font-mono-num">{nf.format(total)}</span> · <span className="font-mono-num">{onlinePct}%</span></>}
        foot={<span className="block h-[2px] w-full overflow-hidden rounded-full"><Bar pct={onlinePct} tone="bg-signal-good" className="w-full" /></span>}
        icon={<Globe size={20} />} tint="up" to="/configured?status=online" changed={changed.has("online")} />
      {/* 2 pill badge sejajar (audit §5A): LOS merah lembut, DG amber lembut. */}
      <KpiCard label="ONU Tidak Online" value={nf.format(notOnline)}
        context={<>
          <span className="rounded-full border border-signal-los/30 bg-signal-los/10 px-2 py-0.5 font-mono-num text-signal-los">LOS {nf.format(onu.los ?? 0)}</span>
          <span className="rounded-full border border-warn/30 bg-warn/10 px-2 py-0.5 font-mono-num text-warn">DG {nf.format(onu.dying_gasp ?? 0)}</span>
        </>}
        icon={<GlobeX size={20} />} tint="down" to={`/configured?${notOnlineQuery}`} changed={changed.has("notOnline")} />
      {/* Kartu ini TIDAK memakai `to`: tombol tidak boleh bersarang di dalam
          tautan. Tombol Scan (wireframe §12.2) ditaruh di baris konteks
          sebagai tautan ke /unconfigured — tempat Scan ulang yang sebenarnya
          berada — bukan pemicu job baru (scan butuh satu OLT per panggilan).
          Aksen peringatan (tint warn + teks warn) hanya bila antrean > 0
          (audit §5A); bila 0, tint netral + teks muted. */}
      <KpiCard label="Unconfigured" value={nf.format(d.unconfigured)}
        context={(
          <>
            {d.unconfigured > 0
              ? <span className="text-warn">menunggu otorisasi</span>
              : <span>tidak ada antrean</span>}
            <Link to="/unconfigured" className={`${buttonClass("secondary", "sm")} max-sm:w-full`}>
              <MagnifyingGlass size={14} aria-hidden /> Scan baru
            </Link>
          </>
        )}
        icon={<MagnifyingGlass size={20} />} tint={d.unconfigured > 0 ? "warn" : "idle"} changed={changed.has("unconfigured")} />
    </div>
  );
}

/** Kartu Kualitas Sinyal (audit §5A, MENANG atas DESIGN §12.2 untuk bagian
 *  ini atas keputusan koordinator: bentuk satu baris readout §12.2 diganti
 *  bentuk kartu audit apa adanya): kartu rounded-2xl p-5, header + pill
 *  "dari Y ONU", stacked bar 12px, grid 5 kartu kecil yang dapat diklik ke
 *  /configured?signal=<bucket>. Warna dari RX_BUCKETS (LOS: bg-signal-los,
 *  token sinyal audit §1.3) supaya label+warna tak pernah menyimpang.
 *  Sorot silang dipertahankan: hover/fokus satu bucket me-ring bucket itu
 *  di bar DAN di kartu, bucket lain diredupkan. Segmen yang berubah di
 *  auto-refresh mendapat tint latar 2 detik (timer di Dashboard, sama
 *  seperti kartu KPI). */
function SignalCard({ onu_by_signal, changed, hovered, onHover }: {
  onu_by_signal: Record<string, number>;
  changed: ReadonlySet<string>;
  /** Bucket yang sedang di-hover (null = tidak ada), state milik Dashboard.
   *  Interaksi silang ala SmartOLT §1.4: bucket yang di-hover diberi ring,
   *  bucket lain diredupkan — berlaku silang antara segmen stacked bar dan
   *  kartu kecil (keduanya segmen yang sama). */
  hovered: string | null;
  onHover: (key: string | null) => void;
}) {
  const los = onu_by_signal.los ?? 0;
  // Total = semua bucket + LOS (dihitung eksplisit, bukan sum() atas record, supaya
  // kunci lain yang mungkin dikirim backend tidak ikut terhitung ganda).
  const total = (onu_by_signal.good ?? 0) + (onu_by_signal.fair ?? 0)
    + (onu_by_signal.weak ?? 0) + (onu_by_signal.critical ?? 0) + los;
  // Urutan audit §5A: Critical, Weak, Fair, Good, LOS — sama dengan urutan
  // RX_BUCKETS + LOS di akhir.
  const buckets = [
    ...(Object.entries(RX_BUCKETS) as [RxBucket, (typeof RX_BUCKETS)[RxBucket]][]).map(
      ([bucket, { label, color }]) => ({
        key: bucket, label, color,
        value: onu_by_signal[bucket] ?? 0, to: `/configured?signal=${bucket}`,
      }),
    ),
    { key: "los", label: "LOS", color: "bg-signal-los", value: los, to: "/configured?signal=los" },
  ];
  const hoverProps = (key: string) => ({
    onMouseEnter: () => onHover(key),
    onMouseLeave: () => onHover(null),
    onFocus: () => onHover(key),
    onBlur: () => onHover(null),
  });
  // Ring pada segmen bar harus inset (bar overflow-hidden memotong ring luar);
  // pada kartu kecil ring luar biasa.
  const dim = (key: string, inset: boolean) =>
    hovered === key ? `ring-2 ${inset ? "ring-inset" : ""} ring-fiber` : hovered ? "opacity-45" : "";
  return (
    <section className="entrance rounded-2xl border border-line/60 bg-surface p-4 sm:p-5">
      <header className="flex items-center justify-between gap-2">
        <h2 className="text-base font-semibold">Kualitas sinyal</h2>
        <span className="rounded-full border border-line bg-sunken px-2.5 py-0.5 text-xs text-muted">
          dari <span className="font-mono-num">{nf.format(total)}</span> ONU
        </span>
      </header>
      {/* Stacked bar 12px (h-3, rounded-full overflow-hidden): satu segmen
          tautan per bucket. Hanya bucket > 0 yang dirender, supaya tidak ada
          tautan selebar 0 yang bisa difokuskan keyboard. Tinggi 12px
          dipertahankan (terkunci §15.4 audit §5A) — aturan garis tipis
          1.5-2px Precision Utility berlaku untuk garis/bar progres, bukan
          untuk stacked bar ini. Tanpa gradien area di kartu ini. */}
      <div className="mt-4 flex h-3 overflow-hidden rounded-full bg-sunken">
        {buckets.filter((b) => b.value > 0).map((b) => {
          const pct = total > 0 ? Math.min(b.value / total, 1) * 100 : 0;
          return (
            <Link key={b.key} to={b.to} aria-label={`Sinyal ${b.label}: ${nf.format(b.value)} ONU`}
              {...hoverProps(b.key)}
              className={`h-3 transition-[width,opacity] duration-300 ease-out motion-reduce:transition-none ${b.color} ${dim(b.key, true)}`}
              style={{ width: `${pct}%` }} />
          );
        })}
      </div>
      {/* Grid 5 kartu kecil: dot warna semantik + angka .font-mono-num besar,
          tiap kartu tautan ke daftar ONU terfilter yang sama dengan segmen bar. */}
      <div className="mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-3 sm:gap-3 lg:grid-cols-5">
        {buckets.map((b) => (
          <Link key={b.key} to={b.to} aria-label={`Sinyal ${b.label}: ${nf.format(b.value)} ONU`}
            {...hoverProps(b.key)}
            className={`flex flex-col gap-1 rounded-xl border border-line/60 p-3 transition duration-200 ease-out motion-reduce:transition-none hover:border-line-strong active:bg-subtle max-sm:flex-row max-sm:items-center max-sm:justify-between max-sm:py-2.5 ${b.key === "los" ? "max-sm:col-span-2" : ""} ${changed.has(b.key) ? "bg-sunken" : "bg-surface"} ${dim(b.key, false)}`}>
            <span className="flex items-center gap-1.5 text-xs text-muted">
              <span className={`size-2 shrink-0 rounded-full ${b.color}`} aria-hidden />
              {b.label}
            </span>
            <span className="font-mono-num text-xl leading-none font-bold tracking-display max-sm:text-lg sm:text-2xl">{nf.format(b.value)}</span>
          </Link>
        ))}
      </div>
    </section>
  );
}

/** Baris OLT (PRD 3.4.2 c4): satu baris per OLT, data sama dengan OLT Management
 *  (`olt_service.list_rows`) — bukan query terpisah. Di bawah 768px jadi kartu
 *  DESIGN §12.10 (nama+status, ONU on/total, CPU/RAM/suhu). */
/** Bar rasio ONU online, geometri UsageBar (48x4, transisi lebar 300ms) — tapi
 *  tonenya DIBALIK dari UsageBar: di UsageBar 100% = penuh = merah (kapasitas),
 *  di sini 100% = semua ONU online = hijau. Karena itu memakai Bar bersama
 *  (data.tsx) dengan tone fiber, bukan UsageBar dan bukan bar lokal baru (DRY). */
function OnuRatioBar({ online, count }: { online: number; count: number }) {
  return (
    <span className="inline-flex items-center gap-2 font-mono-num">
      <span className="block h-[2px] w-12 shrink-0 overflow-hidden rounded-full">
        <Bar pct={count > 0 ? (online / count) * 100 : 0} tone="bg-fiber" className="w-full" />
      </span>
      {online}/{count}
    </span>
  );
}

/** Suhu sebagai pill tint NETRAL (ikon termometer): TIDAK diwarnai up/warn/
 *  down karena tidak ada ambang suhu di kode mana pun (frontend, backend,
 *  DESIGN.md, PRD) — mewarnai tanpa ambang berarti mengarang. Bila pemilik
 *  menetapkan ambang, pill ini tempatnya. Null = "—" tanpa pill. */
function TempPill({ c }: { c: number | null }) {
  if (c == null) return <>—</>;
  return (
    <span className="inline-flex items-center gap-1 rounded-full border border-line bg-sunken px-2 py-0.5 font-mono-num text-xs text-muted">
      <Thermometer size={12} aria-hidden />{c.toFixed(0)}°C
    </span>
  );
}

function OltTable({ olts }: { olts: OltRow[] }) {
  if (olts.length === 0) return <p className="p-4 text-muted">Belum ada OLT terdaftar.</p>;
  // Urutan: OLT tidak online dulu, lalu rasio ONU online terendah. OLT tanpa ONU
  // (count 0) dianggap rasio 1 supaya tidak tampil sebagai yang terburuk.
  const sorted = [...olts].sort((a, b) => {
    const aOff = a.status !== "online" ? 0 : 1;
    const bOff = b.status !== "online" ? 0 : 1;
    if (aOff !== bOff) return aOff - bOff;
    const ra = a.onu_count > 0 ? a.onu_online / a.onu_count : 1;
    const rb = b.onu_count > 0 ? b.onu_online / b.onu_count : 1;
    return ra - rb;
  });
  return (
    <>
    <div className="grid divide-y divide-line/60 md:hidden">
      {sorted.map((o) => (
        <Link key={o.id} to={`/olt/${o.id}`} className="block px-4 py-3.5 transition-colors duration-[var(--motion-hover)] active:bg-subtle motion-reduce:transition-none">
          <div className="flex items-center justify-between gap-2">
            <span className="min-w-0 truncate font-semibold text-ink">{o.name}</span>
            <StatusBadge status={o.status} withLabel />
          </div>
          <p className="mt-1.5 font-mono-num text-xs text-muted">
            ONU <OnuRatioBar online={o.onu_online} count={o.onu_count} />
          </p>
          <p className="mt-1 font-mono-num text-xs text-muted">
            CPU {o.cpu_pct == null ? "—" : `${o.cpu_pct.toFixed(0)}%`} · RAM {o.ram_pct == null ? "—" : `${o.ram_pct.toFixed(0)}%`} · Suhu <TempPill c={o.temperature_c} />
          </p>
        </Link>
      ))}
    </div>
    <div className="hidden overflow-x-auto md:block">
      <table className="tbl">
        <thead>
          <tr>
            {[
              { label: "OLT" }, { label: "Status" }, { label: "ONU" },
              { label: "CPU %", className: "text-right" },
              { label: "RAM %", className: "text-right" },
              { label: "Suhu °C", className: "text-right" },
            ].map((c) => (
              <th key={c.label} className={c.className ?? ""}>{c.label}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {/* Satu jalur navigasi: link di sel nama (bisa difokuskan keyboard).
              Dulu <tr onClick> + <Link> bersarang = dua jalur ke tujuan sama,
              baris tidak bisa difokuskan keyboard. */}
          {sorted.map((o) => (
            <tr key={o.id}>
              <td><Link to={`/olt/${o.id}`} className="block max-w-60 truncate font-semibold text-ink hover:underline" title={o.name}>{o.name}</Link></td>
              <td><StatusBadge status={o.status} withLabel /></td>
              <td className="text-right"><OnuRatioBar online={o.onu_online} count={o.onu_count} /></td>
              <td className="font-mono-num text-right">{o.cpu_pct == null ? "—" : `${o.cpu_pct.toFixed(0)}%`}</td>
              <td className="font-mono-num text-right">{o.ram_pct == null ? "—" : `${o.ram_pct.toFixed(0)}%`}</td>
              <td className="text-right"><TempPill c={o.temperature_c} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
    </>
  );
}

/** Tile ikon per kategori log (kategori sudah ada di LOG_CATEGORIES; tidak
 *  ada kategori baru). Ikon membedakan kategori, tint membedakan nada:
 *  hapus = down, reboot = warn, layanan = up, otorisasi/OLT = fiber,
 *  user/login = netral. Kategori tak dikenal = Info netral. */
const ACTIVITY_TILES: Record<string, { icon: Icon; tint: KpiTint }> = {
  authorize: { icon: Key, tint: "fiber" },
  reboot: { icon: ArrowClockwise, tint: "warn" },
  service: { icon: Wrench, tint: "up" },
  delete: { icon: Trash, tint: "down" },
  olt: { icon: Broadcast, tint: "fiber" },
  user: { icon: User, tint: "idle" },
  login: { icon: SignIn, tint: "idle" },
};

/** Baris aktivitas terbaru (PRD 3.4.2 c5): 10 log terakhir, tiap baris link ke Logs
 *  (difilter serial ONU bila ada). Tiap item jadi kartu dengan tile ikon 32px
 *  tint per kategori (pola SmartOLT §1.6); dot sukses/gagal dipertahankan
 *  karena tile membawa kategori, bukan status sukses. */
function ActivityFeed({ items }: { items: Dash["recent_activity"] }) {
  if (items.length === 0) return <p className="p-4 text-muted">Belum ada aktivitas.</p>;
  return (
    <ul className="flex flex-col gap-2 p-3">
      {items.map((l) => {
        const tile = ACTIVITY_TILES[l.category] ?? { icon: Info, tint: "idle" as KpiTint };
        const TileIcon = tile.icon;
        return (
        <li key={l.id}>
          <Link
            to={l.onu_serial ? `/logs?q=${encodeURIComponent(l.onu_serial)}` : "/logs"}
            className="flex items-center gap-2.5 rounded-lg border border-line/60 bg-sunken p-3 text-sm hover:border-line-strong"
          >
            <IconTile icon={<TileIcon size={16} />} tint={tile.tint} size="sm" />
            {/* Mobile: dua baris (pelaku+kategori, lalu serial @ OLT) supaya
                tidak ada teks terpotong di tengah kata; desktop satu baris
                seperti sebelumnya. */}
            <span className="flex min-w-0 flex-1 flex-col gap-0.5 sm:flex-row sm:items-center sm:gap-1.5">
              <span className="flex min-w-0 items-center gap-1.5">
                <span className={`size-1.5 shrink-0 ${l.success ? "bg-up" : "bg-down"}`} aria-hidden />
                <span className="shrink-0 text-muted">{l.username ?? "sistem"}</span>
                <span className="truncate">{LOG_CATEGORIES.find((c) => c.value === l.category)?.label ?? l.category}</span>
              </span>
              {(l.onu_serial || l.olt_name) && (
                <span className="truncate font-mono-num text-xs text-muted sm:text-sm">
                  {l.onu_serial}{l.onu_serial && l.olt_name ? " " : ""}{l.olt_name ? `@ ${l.olt_name}` : ""}
                </span>
              )}
            </span>
            <span className="shrink-0 font-mono-num text-xs text-muted">{fmtAgo(l.created_at)}</span>
          </Link>
        </li>
        );
      })}
    </ul>
  );
}

/** Skeleton berbentuk Dashboard (grid 4 kartu KPI + kartu sinyal + baris
 *  tabel), bg-sunken, tanpa shimmer/animasi looping. */
function DashboardSkeleton() {
  return (
    <div className="flex flex-col gap-4" aria-busy>
      <p className="text-muted">Menarik data dari OLT …</p>
      <div className="grid grid-cols-2 gap-2.5 sm:gap-3 lg:grid-cols-4">
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className="rounded-card border border-line/60 bg-surface p-4 sm:p-5">
            <div className="h-4 bg-sunken" />
            <div className="mt-2 h-9 bg-sunken" />
            <div className="mt-4 h-4 bg-sunken" />
          </div>
        ))}
      </div>
      <div className="rounded-2xl border border-line/60 bg-surface p-4 sm:p-5" aria-hidden>
        <div className="h-5 w-32 bg-sunken" />
        <div className="mt-4 h-3 rounded-full bg-sunken" />
        <div className="mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-3 sm:gap-3 lg:grid-cols-5">
          {Array.from({ length: 5 }, (_, i) => (
            <div key={i} className={`h-14 rounded-xl bg-sunken ${i === 4 ? "max-sm:col-span-2" : ""}`} />
          ))}
        </div>
      </div>
      <div className="rounded-card border border-line/60 bg-surface p-3">
        {Array.from({ length: 3 }, (_, i) => (
          <div key={i} className="mb-1 h-8 bg-sunken last:mb-0" />
        ))}
      </div>
    </div>
  );
}

/** Snapshot angka KPI + sinyal untuk mendeteksi sel yang berubah di auto-refresh. */
function dashboardSnapshot(d: Dash): Record<string, number> {
  const onu = d.onu_by_status;
  const total = sum(onu);
  return {
    olt: sum(d.olt_by_status),
    online: onu.online ?? 0,
    notOnline: total - (onu.online ?? 0),
    unconfigured: d.unconfigured,
    good: d.onu_by_signal.good ?? 0,
    fair: d.onu_by_signal.fair ?? 0,
    weak: d.onu_by_signal.weak ?? 0,
    critical: d.onu_by_signal.critical ?? 0,
    los: d.onu_by_signal.los ?? 0,
  };
}

export function Dashboard() {
  const { isManager } = useAuth();
  const q = useQuery({ queryKey: ["dashboard"], queryFn: () => api<Dash>("/api/dashboard"), refetchInterval: 60_000 });
  // Sel yang berubah: dibandingkan dengan snapshot sebelumnya, ditandai 2 detik
  // lalu dibersihkan (timer, bukan loop). Muat pertama tidak ditandai (prev null).
  const prevRef = useRef<Record<string, number> | null>(null);
  const [changed, setChanged] = useState<ReadonlySet<string>>(new Set());
  // Bucket sinyal yang sedang di-hover (interaksi silang SignalCard).
  const [signalHover, setSignalHover] = useState<string | null>(null);
  // Ditarik ke variabel supaya teks yang sama tidak ditulis dua kali (DRY):
  // dipakai di baris meta di bawah judul.
  const updatedLabel = q.dataUpdatedAt ? fmtTime(new Date(q.dataUpdatedAt).toISOString()) : "—";
  const pollLabel = q.data?.last_poll_at ? fmtTime(q.data.last_poll_at) : "—";
  // OLT yang status poll terakhirnya bukan online — untuk banner "sebagian gagal"
  // (§8 State data). Dihitung dari data yang sudah ada; tanpa mengarang.
  const oltsGagal = (q.data?.olts ?? []).filter((o) => o.status !== "online");
  useEffect(() => {
    if (!q.data) return;
    const cur = dashboardSnapshot(q.data);
    const prev = prevRef.current;
    prevRef.current = cur;
    if (!prev) return;
    const diff = Object.keys(cur).filter((k) => prev[k] !== cur[k]);
    if (diff.length === 0) return;
    setChanged(new Set(diff));
    const id = setTimeout(() => setChanged(new Set()), 2000);
    return () => clearTimeout(id);
  }, [q.data]);
  return (
    <>
      {/* Judul "Dashboard" dirender PageTitle (data.tsx, di luar cakupan §5A):
          h1 text-xl font-semibold, font-nya Plex Sans via font-sans global
          (audit §1 minta Poppins→Plex Sans; DESIGN §15.3 mengunci font tetap
          IBM Plex Sans + Mono). Bobot bold (700) vs semibold (600) hidup di
          PageTitle dan tidak diubah di sini. tracking-display dibungkus di
          luar supaya letter-spacing -0.015em (class Tahap 0) diwariskan ke
          h1 di dalam PageTitle. Tombol Refresh fiber (audit §5A). */}
      <div className="tracking-display">
        {/* Meta waktu lewat prop `meta` PageTitle (2026-12-01): di mobile ia
            duduk di kiri sejajar tombol Refresh (satu baris header ringkas),
            di desktop di bawah h1 seperti sebelumnya. Kedua waktu memakai
            .font-mono-num (audit §5A). */}
        <PageTitle title="Dashboard" meta={<><span className="block sm:inline">Diperbarui <span className="font-mono-num">{updatedLabel}</span></span><span className="hidden sm:inline"> · </span><span className="block sm:inline">Poll OLT terakhir <span className="font-mono-num">{pollLabel}</span></span></>}>
          <Button variant="fiber" onClick={() => q.refetch()} disabled={q.isFetching}>
            <ArrowClockwise size={16} /> Refresh
          </Button>
        </PageTitle>
      </div>
      {q.isPending ? (
        <DashboardSkeleton />
      ) : q.isError ? (
        <ErrorState message={`Gagal memuat Dashboard: ${q.error.message}`} onRetry={() => q.refetch()} />
      ) : (
        // Tanpa stagger di parent (sebelumnya stagger bersarang: parent + KpiGrid/
        // SignalCard, sehingga sel naik dua kali). Stagger hanya di dalam grid,
        // section memakai entrance biasa seperti TableCard/Panel.
        <div className="flex flex-col gap-3">
          <KpiGrid d={q.data} isManager={isManager} changed={changed} />
          <SignalCard onu_by_signal={q.data.onu_by_signal} changed={changed} hovered={signalHover} onHover={setSignalHover} />
          {/* Quick-filter pills (Tahap 3A, UX-01): di atas tabel OLT, tautan
              1 klik ke Configured terfilter — pemetaan yang sama dengan pill
              Configured (Online = ?status=online, LOS = ?status=los (FO cut,
              sejak 2026-12-01, bukan lagi ?signal=los), Down = ?status=offline,
              PowerDown = ?status=dying_gasp&status=power_off, Unknown =
              ?status=unknown, Redaman Tinggi = ?signal=fair&weak&critical,
              yaitu semua bucket RX_BUCKETS kecuali "good", Rx di bawah
              -25 dBm). Dashboard tidak punya state filter sendiri, jadi pill
              di sini berupa tautan, bukan tombol; bentuk rounded-md secondary
              seperti pill Configured yang tidak aktif (DESIGN §6: tanpa pill
              kapsul). */}
          <div role="group" aria-label="Filter cepat ONU" className="flex flex-wrap items-center gap-2 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden max-sm:flex-nowrap max-sm:overflow-x-auto max-sm:pb-1 max-sm:[&>*]:shrink-0">
            <Link to="/configured" className={buttonClass("secondary", "sm")}>Semua</Link>
            <Link to="/configured?status=online" className={buttonClass("secondary", "sm")}>Online</Link>
            <Link to="/configured?status=los" className={buttonClass("secondary", "sm")}
              title="Hanya ONU dengan status LOS (FO cut)">LOS</Link>
            <Link to="/configured?status=offline" className={buttonClass("secondary", "sm")}>Down</Link>
            <Link to="/configured?status=dying_gasp&status=power_off" className={buttonClass("secondary", "sm")}
              title="Listrik pelanggan mati: Dying Gasp + Mati listrik">PowerDown</Link>
            <Link to="/configured?status=unknown" className={buttonClass("secondary", "sm")}>Unknown</Link>
            <Link to="/configured?signal=fair&signal=weak&signal=critical" className={buttonClass("secondary", "sm")}
              title="Rx di bawah -25 dBm: Fair, Weak, Critical">Redaman Tinggi</Link>
          </div>
          {oltsGagal.length > 0 && (
            <div role="alert" className="rounded-md border border-warn/30 bg-warn/10 px-3 py-2 text-sm">
              <p className="font-semibold text-warn">
                <span className="font-mono-num">{oltsGagal.length}</span> dari <span className="font-mono-num">{q.data.olts.length}</span> OLT gagal dipolling. Data di bawah mungkin kedaluwarsa.
              </p>
              <p className="mt-0.5 text-xs text-muted">{oltsGagal.map((o) => o.name).join(" · ")}</p>
            </div>
          )}
          {/* Dua kolom di ≥1024px (lg): tabel OLT 2/3 + Aktivitas 1/3.
              Di bawah itu kembali satu kolom bertumpuk. */}
          <div className="grid items-start gap-3 lg:grid-cols-3">
            <section className="entrance overflow-hidden rounded-card border border-line bg-surface lg:col-span-2">
              <div className="border-b border-line-strong px-4 py-3 sm:px-6 sm:py-4">
                <SectionHead icon={<Broadcast size={16} />} title="OLT" />
              </div>
              <OltTable olts={q.data.olts} />
            </section>
            <section className="entrance rounded-card border border-line/60 bg-surface">
              <div className="border-b border-line-strong px-4 py-3">
                <SectionHead icon={<Clock size={16} />} tint="warn" title="Aktivitas terbaru"
                  right={<Link to="/logs" className="text-sm text-fiber hover:underline">Lihat semua</Link>} />
              </div>
              <ActivityFeed items={q.data.recent_activity} />
            </section>
          </div>
        </div>
      )}
    </>
  );
}
