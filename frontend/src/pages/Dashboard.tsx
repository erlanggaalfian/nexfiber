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
 *  disajikan ulang. Angka dibungkus span tabular-nums (KpiCard sendiri
 *  tidak memakainya). Tint latar 2 detik saat auto-refresh mengubah angka
 *  diteruskan lewat prop `changed` (kunci snapshot: olt/online/notOnline/
 *  unconfigured), sama seperti SignalRow. */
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
  const value = (n: number) => <span className="tabular-nums">{nf.format(n)}</span>;
  return (
    // Kartu terpisah (pola KPI dashboard-design), grid 1 kolom HP,
    // 2 kolom sm, 4 kolom lg.
    <div className="stagger grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {/* olt_by_status dihitung dari OLT aktif saja, sedangkan tabel OLT di bawah
          menampilkan semua OLT non-terhapus — labelnya dibuat jujur, bukan "Total". */}
      <KpiCard label="OLT Aktif" value={value(sum(d.olt_by_status))}
        context={`${nf.format(d.olt_by_status.online ?? 0)} terhubung`}
        icon={<Broadcast size={20} />} tint="fiber"
        to={isManager ? "/settings/olts" : undefined} changed={changed.has("olt")} />
      <KpiCard label="ONU Online" value={value(online)} context={`dari ${nf.format(total)}`}
        icon={<Globe size={20} />} tint="up" to="/configured?status=online" changed={changed.has("online")} />
      <KpiCard label="ONU Tidak Online" value={value(notOnline)}
        context={`LOS ${nf.format(onu.los ?? 0)} · DG ${nf.format(onu.dying_gasp ?? 0)}`}
        icon={<GlobeX size={20} />} tint="down" to={`/configured?${notOnlineQuery}`} changed={changed.has("notOnline")} />
      {/* Kartu ini TIDAK memakai `to`: tombol tidak boleh bersarang di dalam
          tautan. Tombol Scan (wireframe §12.2) ditaruh di baris konteks
          sebagai tautan ke /unconfigured — tempat Scan ulang yang sebenarnya
          berada — bukan pemicu job baru (scan butuh satu OLT per panggilan). */}
      <KpiCard label="Unconfigured" value={value(d.unconfigured)}
        context={(
          <Link to="/unconfigured" className={buttonClass("secondary", "sm")}>
            <MagnifyingGlass size={14} aria-hidden /> Scan baru
          </Link>
        )}
        icon={<MagnifyingGlass size={20} />} tint="warn" changed={changed.has("unconfigured")} />
    </div>
  );
}

/** Baris sinyal (PRD 3.4.2 c3, DESIGN §12.2): SATU BARIS, bukan kartu — label
 *  "Kualitas sinyal" + segmen klikabel (label + angka + mini-bar proporsional).
 *  Memakai RX_BUCKETS (sama dengan SignalBar di Configured) supaya label+warna
 *  tak pernah menyimpang. Mini-bar lebar 48px (w-12), sama seperti motif signal
 *  bar §8. Segmen yang berubah di auto-refresh mendapat tint latar 2 detik
 *  (timer di Dashboard, sama seperti kartu KPI). Hit-area segmen 44px (min-h-11);
 *  tampilan bar tetap 48x4px. */
function SignalRow({ onu_by_signal, changed, hovered, onHover }: {
  onu_by_signal: Record<string, number>;
  changed: ReadonlySet<string>;
  /** Bucket yang sedang di-hover (null = tidak ada), state milik Dashboard.
   *  Interaksi silang ala SmartOLT §1.4: segmen yang di-hover diberi ring,
   *  segmen lain diredupkan. Di Dashboard bar dan kartu breakdown adalah
   *  segmen yang sama (tidak ada kartu breakdown terpisah), jadi hover satu
   *  segmen me-ring segmen itu sendiri dan meredupkan sisanya. */
  hovered: string | null;
  onHover: (key: string | null) => void;
}) {
  const los = onu_by_signal.los ?? 0;
  // Total = semua bucket + LOS (dihitung eksplisit, bukan sum() atas record, supaya
  // kunci lain yang mungkin dikirim backend tidak ikut terhitung ganda).
  const total = (onu_by_signal.good ?? 0) + (onu_by_signal.fair ?? 0)
    + (onu_by_signal.weak ?? 0) + (onu_by_signal.critical ?? 0) + los;
  const seg = (key: string, label: string, color: string, value: number, to: string) => {
    const pct = total > 0 ? Math.min(value / total, 1) * 100 : 0;
    return (
      <Link key={key} to={to} aria-label={`Sinyal ${label}: ${nf.format(value)} ONU`}
            onMouseEnter={() => onHover(key)} onMouseLeave={() => onHover(null)}
            onFocus={() => onHover(key)} onBlur={() => onHover(null)}
            className={`flex min-h-11 items-center gap-2 rounded-md px-2.5 py-1.5 transition duration-200 ease-out motion-reduce:transition-none hover:bg-sunken ${changed.has(key) ? "bg-sunken" : ""} ${hovered === key ? "ring-2 ring-fiber" : hovered ? "opacity-45" : ""}`}>
        <span className="text-xs text-muted">{label}</span>
        <span className="font-mono text-sm font-semibold tabular-nums">{nf.format(value)}</span>
        <span className="flex h-1 w-12 bg-sunken" aria-hidden>
          <span className={`h-1 transition-[width] duration-300 ease-out motion-reduce:transition-none ${color}`}
                style={{ width: `${pct}%` }} />
        </span>
      </Link>
    );
  };
  return (
    <div className="flex flex-wrap items-center gap-x-1 gap-y-1">
      <span className="mr-1 text-xs font-semibold uppercase tracking-wider text-muted">Kualitas sinyal</span>
      {(Object.entries(RX_BUCKETS) as [RxBucket, (typeof RX_BUCKETS)[RxBucket]][]).map(
        ([bucket, { label, color }]) => seg(
          bucket, label, color,
          onu_by_signal[bucket] ?? 0, `/configured?signal=${bucket}`,
        ),
      )}
      {seg("los", "LOS", "bg-down", los, "/configured?signal=los")}
      <span className="ml-1 text-xs text-muted">dari {nf.format(total)} ONU</span>
    </div>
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
    <span className="inline-flex items-center gap-2 font-mono">
      <Bar pct={count > 0 ? (online / count) * 100 : 0} tone="bg-fiber" />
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
    <span className="inline-flex items-center gap-1 rounded-full border border-line bg-sunken px-2 py-0.5 font-mono text-xs text-muted">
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
        <Link key={o.id} to={`/olt/${o.id}`} className="block px-3 py-3">
          <div className="flex items-center justify-between gap-2">
            <span className="min-w-0 truncate font-semibold">{o.name}</span>
            <StatusBadge status={o.status} withLabel />
          </div>
          <p className="font-mono text-xs text-muted">
            ONU <OnuRatioBar online={o.onu_online} count={o.onu_count} />
          </p>
          <p className="font-mono text-xs text-muted">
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
              <td><Link to={`/olt/${o.id}`} className="block max-w-60 truncate font-semibold hover:underline" title={o.name}>{o.name}</Link></td>
              <td><StatusBadge status={o.status} withLabel /></td>
              <td><OnuRatioBar online={o.onu_online} count={o.onu_count} /></td>
              <td className="font-mono text-right">{o.cpu_pct == null ? "—" : `${o.cpu_pct.toFixed(0)}%`}</td>
              <td className="font-mono text-right">{o.ram_pct == null ? "—" : `${o.ram_pct.toFixed(0)}%`}</td>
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
            <span className="flex min-w-0 items-center gap-1.5 truncate">
              <span className={`size-1.5 shrink-0 ${l.success ? "bg-up" : "bg-down"}`} aria-hidden />
              <span className="shrink-0 text-muted">{l.username ?? "sistem"}</span>
              <span className="truncate">{LOG_CATEGORIES.find((c) => c.value === l.category)?.label ?? l.category}</span>
              {l.onu_serial && <span className="min-w-0 truncate font-mono text-muted">{l.onu_serial}</span>}
              {l.olt_name && <span className="text-muted">@ {l.olt_name}</span>}
            </span>
            <span className="shrink-0 font-mono text-xs text-muted">{fmtAgo(l.created_at)}</span>
          </Link>
        </li>
        );
      })}
    </ul>
  );
}

/** Skeleton berbentuk Dashboard (grid 4 kartu KPI + baris sinyal 5 segmen +
 *  baris tabel), bg-sunken, tanpa shimmer/animasi looping. */
function DashboardSkeleton() {
  return (
    <div className="flex flex-col gap-4" aria-busy>
      <p className="text-muted">Menarik data dari OLT …</p>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className="rounded-card border border-line/60 bg-surface p-5">
            <div className="h-4 bg-sunken" />
            <div className="mt-2 h-9 bg-sunken" />
            <div className="mt-4 h-4 bg-sunken" />
          </div>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-x-1 gap-y-1" aria-hidden>
        <div className="mr-1 h-4 w-24 bg-sunken" />
        {Array.from({ length: 5 }, (_, i) => (
          <div key={i} className="h-7 w-28 rounded-md bg-sunken" />
        ))}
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
  // Bucket sinyal yang sedang di-hover (interaksi silang SignalRow, butir 2).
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
      <PageTitle title="Dashboard">
        <Button onClick={() => q.refetch()} disabled={q.isFetching}>
          <ArrowClockwise size={16} /> Refresh
        </Button>
      </PageTitle>
      {/* Baris meta 14px, selalu terlihat di semua lebar di bawah judul
          (dulu: disembunyikan di <768px di balik judul yang diketuk). */}
      <p className="mb-3 text-base text-muted">
        Diperbarui {updatedLabel} · Poll OLT terakhir {pollLabel}
      </p>
      {q.isPending ? (
        <DashboardSkeleton />
      ) : q.isError ? (
        <ErrorState message={`Gagal memuat Dashboard: ${q.error.message}`} onRetry={() => q.refetch()} />
      ) : (
        // Tanpa stagger di parent (sebelumnya stagger bersarang: parent + KpiGrid/
        // SignalRow, sehingga sel naik dua kali). Stagger hanya di dalam grid,
        // section memakai entrance biasa seperti TableCard/Panel.
        <div className="flex flex-col gap-3">
          <KpiGrid d={q.data} isManager={isManager} changed={changed} />
          <SignalRow onu_by_signal={q.data.onu_by_signal} changed={changed} hovered={signalHover} onHover={setSignalHover} />
          {oltsGagal.length > 0 && (
            <div role="alert" className="rounded-md border border-warn/30 bg-warn/10 px-3 py-2 text-sm">
              <p className="font-semibold text-warn">
                {oltsGagal.length} dari {q.data.olts.length} OLT gagal dipolling. Data di bawah mungkin kedaluwarsa.
              </p>
              <p className="mt-0.5 text-xs text-muted">{oltsGagal.map((o) => o.name).join(" · ")}</p>
            </div>
          )}
          {/* Dua kolom di ≥1024px (lg): tabel OLT 2/3 + Aktivitas 1/3.
              Di bawah itu kembali satu kolom bertumpuk. */}
          <div className="grid items-start gap-3 lg:grid-cols-3">
            <section className="entrance overflow-hidden rounded-card border border-line bg-surface lg:col-span-2">
              <div className="border-b border-line-strong px-6 py-4">
                <SectionHead icon={<Broadcast size={16} />} title="OLT" />
              </div>
              <OltTable olts={q.data.olts} />
            </section>
            <section className="entrance rounded-card border border-line/60 bg-surface">
              <div className="border-b border-line-strong px-3 py-3">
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
