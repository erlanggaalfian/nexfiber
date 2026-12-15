/** Dashboard: ringkasan agregat semua OLT (tanpa pemilih OLT, detail per
 *  OLT ada di halaman Detail OLT). Tata letak mengikuti prototipe:
 *  banner LOS ramping, Distribusi signal Rx selebar penuh, 4 kartu KPI
 *  (Total ONU, Online, LOS, Tidak online), grid dua kolom berisi Perlu
 *  perhatian di kiri dan Daftar OLT + Ringkasan network di kanan,
 *  lalu Aktivitas terbaru.
 *  Semua angka berasal dari satu query /api/dashboard yang sama seperti
 *  sebelumnya; tidak ada data atau perilaku yang berubah, hanya
 *  presentasinya disusun ulang. Distance antar kartu KPI 16px (gap-4),
 *  jarak antar bagian 24px (gap-6, setara bantalan kartu p-6 supaya jarak antar bagian tidak lebih rapat dari isi ke tepi kartu, putaran 166). */
import {
  ArrowClockwise, Broadcast, CheckCircle, Clock, Globe, GlobeX, House, Info, Key, LinkBreak,
  MagnifyingGlass, Plug, Pulse, Question, SignIn, Trash, User, Users, Warning, Wrench,
} from "@phosphor-icons/react";
import type { Icon } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { ErrorState, NoticeBanner, PageTitle, PctValue, RX_BUCKETS, StaleBanner, TempValue, dashSr, dropWhen, fmt1, fmtAgo, fmtTimeDay, nf, oltLabelById, oltOptionLabel, onuDisplayName, pluralUnit, orDashSr, ponLabel, statusParts, validRxDbm, vendorLabel, normalizedCounts, oltStatusIs } from "../components/data";
import { MetaSegments, cellSub, divideList, factRow, headLink, kpiGrid4Rata, signalGrid, wrapCenterRow, monoNowrap, monoBreak, monoStrong, mutedText, mutedTextXs, sectionStack, skeletonTitleLg, strongBreak, strongInk, hoverTransition } from "../components/crud";
import { Button, buttonClass } from "../components/ui/button";
import { Card, cardShellShadow } from "../components/ui/Card";
import { IconTile, KpiCard, SectionHead } from "../components/ui/KpiCard";
import type { KpiTint } from "../components/ui/KpiCard";
import { ActivePill, InfoTag, StatusBadge, TonePill } from "../components/ui/StatusBadge";
import { EmptyState } from "../components/ui/EmptyState";
import { api, type Dashboard as Dash, type OltRow } from "../lib/api";
import { useAuth } from "../lib/auth";
import { actionTitle } from "../lib/actionTitles";

const sum = (r: Record<string, number>) => Object.values(r).reduce((a, b) => a + b, 0);

/* Agregat dashboard backend hanya menghitung OLT aktif (status
   OLT nonaktif membeku), sedangkan Configured menghitung semua:
   tautan angka dashboard menyertakan olt_id OLT aktif bila ada
   OLT nonaktif supaya total tujuan sama dengan angka kartu dan
   chip OLT menyatakan cakupannya (putaran 272). */
const scopeSuffix = (d: Dash, sep: "?" | "&"): string => {
  if (!d.olts.some((o) => !o.is_active)) return "";
  return sep + d.olts.filter((o) => o.is_active).map((o) => `olt_id=${o.id}`).join("&");
};
/* Seluruh OLT nonaktif: cakupan aktif kosong tidak punya bentuk
   olt_id di backend, jadi tautan cakupan lama runtuh menjadi
   Configured tanpa saringan yang totalnya bertabrakan dengan
   angka kartu 0 (putaran 282). Kartu/ubin menjadi statis. */
const noActiveOlt = (d: Dash) => d.olts.length > 0 && !d.olts.some((o) => o.is_active);
const hasInactiveOlt = (d: Dash) => d.olts.some((o) => !o.is_active);

/* Satu hitungan total/online/los/notOnline untuk kartu KPI dan
   snapshot perubahan: dua salinan lama bisa menyimpang diam-diam
   (putaran 272). */
function dashboardTotals(d: Dash) {
  const onu = normalizedCounts(d.onu_by_status);
  const total = sum(onu);
  const online = onu.online ?? 0;
  return { total, online, los: onu.los ?? 0, notOnline: total - online };
}

/* ONU online tanpa bacaan Rx (putaran 290): bucket signal
   "los" menghitung semua ONU tanpa bacaan (belum terukur +
   tidak online), jadi selisihnya terhadap tidak-online
   adalah ONU online yang sinyalnya belum terverifikasi.
   Negatif (agregat sesaat tidak konsisten) dijepit nol. */
const onlineNoReading = (d: Dash) =>
  Math.max(0, (normalizedCounts(d.onu_by_signal).los ?? 0) - dashboardTotals(d).notOnline);

/** Angka hitung naik 650ms dari nilai tampil sebelumnya (0 saat pertama
 *  tampil) ke nilai baru, ease-out kubik seperti countUp prototipe.
 *  prefers-reduced-motion: nilai langsung tampil tanpa animasi.
 *  Format ribuan id-ID lewat nf bersama. */
function CountUp({ value }: { value: number }) {
  const [display, setDisplay] = useState(0);
  const currentRef = useRef(0);
  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      currentRef.current = value;
      setDisplay(value);
      return;
    }
    const from = currentRef.current;
    if (from === value) {
      setDisplay(value);
      return;
    }
    let raf = 0;
    const t0 = performance.now();
    const tick = (t: number) => {
      const k = Math.min((t - t0) / 650, 1);
      const e = 1 - Math.pow(1 - k, 3);
      const v = Math.round(from + (value - from) * e);
      currentRef.current = v;
      setDisplay(v);
      if (k < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [value]);
  /* Angka animasi disembunyikan dari pembaca layar dan nilai akhir
     yang persis disalin sr-only: tanpa ini pembaca layar bisa
     membaca angka antara yang belum selesai naik, dan tautan kartu
     KPI bernama angka yang salah sesaat. */
  return (
    <>
      <span aria-hidden>{nf.format(display)}</span>
      <span className="sr-only">{nf.format(value)}</span>
    </>
  );
}

/** Banner LOS ramping (prototipe .alert): tampil hanya bila ada LOS,
 *  berisi jumlah LOS, keterangan singkat, dan tautan ke daftar LOS. */
function LosBanner({ los, scope }: { los: number; scope: string }) {
  return (
    <NoticeBanner tone="down" flex className="entrance">
      {/* Ikon 16px setoken Warning kepala Perlu perhatian di
          halaman yang sama: 18px lama satu-satunya ukuran ikon
          di rute fokus di luar keluarga 14/16/20/22
          (putaran 228). */}
      <Warning size={16} className="shrink-0 text-down" aria-hidden />
      {/* text-sm setoken keluarga banner lain (semibold 13px/18px):
          tanpa ukuran, judul banner ini warisan body 14px/20px
          sehingga garis dasarnya tidak sejajar keterangan text-sm
          di sebelahnya dan bannernya 2px lebih tinggi dari banner
          OLT gagal di halaman yang sama (putaran 218). */}
      <p className="text-sm font-semibold text-down">
        <span className="font-mono-num">{nf.format(los)}</span> active LOS
      </p>
      <p className={mutedText}>Fiber cable break detected, check the related customer's fiber path.</p>
      {/* Nama aksesibel menyebut jumlahnya seperti tautan View all
          berkualifikasi di halaman ini: "View LOS" polos tidak
          menyebut berapa ONU yang dibuka daftarnya (putaran 333).
          Diawali frasa terlihatnya utuh "View LOS" (putaran 355):
          bentuk "View <jumlah> LOS ..." lama memecah frasa itu
          sehingga perintah suara menyebut teks yang tidak ada
          di nama aksesibelnya. */}
      <Link to={`/configured?status=los${scope}`} aria-label={`View LOS: ${nf.format(los)} LOS ${pluralUnit("ONU", los)} in Configured`} className={`${buttonClass("secondary", "sm")} ml-auto max-sm:ml-0 max-sm:w-full`}>
        View LOS
      </Link>
    </NoticeBanner>
  );
}

/** 4 kartu KPI prototipe: Total ONU, Online, LOS, Tidak online.
 *  Angka memakai CountUp; tint latar 2 detik saat auto-refresh mengubah
 *  angka diteruskan lewat prop `changed` seperti sebelumnya. */
function KpiGrid({ d, changed }: { d: Dash; changed: ReadonlySet<string> }) {
  const onu = normalizedCounts(d.onu_by_status);
  const { total, online, los, notOnline } = dashboardTotals(d);
  const scope = scopeSuffix(d, "&");
  const linkScope = noActiveOlt(d) ? undefined : scope;
  // "Tidak online" = total - online, termasuk unknown. Link-nya memakai
  // SEMUA status itu (filter status backend menerima list) supaya daftar
  // yang terbuka sama persis dengan angka kartu.
  const notOnlineQuery = ["offline", "los", "dying_gasp", "power_off", "unknown"]
    .map((s) => `status=${s}`).join("&");
  const dyingGasp = onu.dying_gasp ?? 0;
  const powerOff = onu.power_off ?? 0;
  const down = onu.offline ?? 0;
  const unknown = onu.unknown ?? 0;
  const onlinePct = total > 0 ? (online / total) * 100 : 0;
  /* Segmen rincian Tidak online: hanya yang tidak nol, jumlahnya sama
     dengan angka kartu (LOS ikut karena angka kartu mencakupnya).
     Dying Gasp dan PowerDown terpisah mengikuti label status per ONU,
     bukan digabung satu nama yang menyembunyikan komposisi saat salah
     satunya nol. Label Dying Gasp, LOS, dan Unknown diturunkan dari
     label pendek status bersama (statusParts) supaya tidak ada
     salinan kedua: "unknown" huruf kecil tulisan tangan lama
     satu-satunya segmen yang tidak sejajar label statusnya di
     permukaan lain (putaran 258). PowerDown dan Down tetap nama
     kelompok Dashboard yang terdokumentasi. */
  const notOnlineSegs = [
    ...(dyingGasp > 0 ? [{ n: dyingGasp, label: statusParts("dying_gasp").short }] : []),
    ...(powerOff > 0 ? [{ n: powerOff, label: "PowerDown" }] : []),
    ...(down > 0 ? [{ n: down, label: "Down" }] : []),
    ...(los > 0 ? [{ n: los, label: statusParts("los").short }] : []),
    ...(unknown > 0 ? [{ n: unknown, label: statusParts("unknown").short }] : []),
  ];
  /* Dua baris seimbang bila segmen lebih dari dua (baris pertama
     ceil(n/2)): bungkus bebas lama menyisakan "· 1 belum diketahui"
     yatim di baris kedua dengan pemisah menggantung di awal baris. */
  const notOnlineRows = notOnlineSegs.length <= 2
    ? [notOnlineSegs]
    : [notOnlineSegs.slice(0, Math.ceil(notOnlineSegs.length / 2)), notOnlineSegs.slice(Math.ceil(notOnlineSegs.length / 2))];
  /* Terhubung hanya OLT aktif berstatus online: status OLT
     nonaktif membeku dan tidak membuktikan sambungan kini
     (putaran 272). */
  const oltOnline = d.olts.filter((o) => o.is_active && oltStatusIs(o.status, "online")).length;
  return (
    <div className={`stagger ${kpiGrid4Rata} tracking-display`}>
      {/* Label jamak seperti KPI Total ONUs Detail OLT: bentuk
          tunggal lama satu-satunya label hitungan Dashboard
          yang tidak menjamaakkan satuannya (putaran 256). */}
      <KpiCard label="Total ONUs" value={<CountUp value={total} />}
        context={<MetaSegments segments={[
          /* Satuan mengikuti hitungan (putaran 250): "3 OLT" lama
             tidak sejajar "3 OLTs registered" daftar OLT. */
          <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(d.olts.length)}</span> {pluralUnit("OLT", d.olts.length)}</span>,
          <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(oltOnline)}</span> connected</span>,
          /* Cakupan agregat dinyatakan bila ada OLT nonaktif:
             angka kartu hanya armada aktif (putaran 272). */
          ...(hasInactiveOlt(d) ? [<span className="whitespace-nowrap">active OLTs only</span>] : []),
        ]} />}
        icon={<Users size={20} />} tint="fiber" to={linkScope === undefined ? undefined : `/configured${scopeSuffix(d, "?")}`} linkHint="View all ONUs in Configured" changed={changed.has("total")} />
      {/* Kualifikasi cakupan melekat pada kartu Online/LOS
          sendiri (putaran 314): segmen "active OLTs only" lama
          hanya di kartu Total, jadi "no LOS"/"no ONUs yet"
          terbaca armada penuh padahal angka hanya armada
          aktif. */}
      <KpiCard label="Online" value={<CountUp value={online} />}
        context={<MetaSegments segments={[
          ...(total > 0
            ? [<span className="whitespace-nowrap"><span className={strongInk}><PctValue value={onlinePct} decimals={1} /></span> of total</span>]
            : [<span className="whitespace-nowrap">no ONUs yet</span>]),
          ...(hasInactiveOlt(d) ? [<span className="whitespace-nowrap">active OLTs only</span>] : []),
        ]} />}
        icon={<Globe size={20} />} tint="up" to={linkScope === undefined ? undefined : `/configured?status=online${scope}`} linkHint="View online ONUs in Configured" changed={changed.has("online")} />
      <KpiCard label="LOS"
        value={<span className={los > 0 ? "text-down" : undefined}><CountUp value={los} /></span>}
        context={<MetaSegments segments={[
          <span className="whitespace-nowrap">{los > 0 ? "fiber cable broken" : "no LOS"}</span>,
          ...(hasInactiveOlt(d) ? [<span className="whitespace-nowrap">active OLTs only</span>] : []),
        ]} />}
        icon={<LinkBreak size={20} />} tint="down" to={linkScope === undefined ? undefined : `/configured?status=los${scope}`} linkHint="View LOS ONUs in Configured" changed={changed.has("los")} />
      <KpiCard label="Not online" value={<CountUp value={notOnline} />}
        /* Armada kosong: notOnline 0 bukan bukti semua ONU online,
           konteksnya sama dengan kartu Online di sebelahnya
           (putaran 264). */
        context={total === 0 || notOnline === 0 ? (
          <MetaSegments segments={[
            <span className="whitespace-nowrap">{total === 0 ? "no ONUs yet" : "all ONUs online"}</span>,
            ...(hasInactiveOlt(d) ? [<span className="whitespace-nowrap">active OLTs only</span>] : []),
          ]} />
        ) : (
          /* Pemisah hanya di antara segmen satu baris, tidak pernah
             membuka baris; frasa segmen dijaga utuh (nowrap). */
          <span className="flex flex-col gap-0.5">
            {notOnlineRows.map((row, ri) => (
              /* Baris segmen memakai MetaSegments bersama (putaran
                 96): salinan tangan lama menempelkan pemisah di awal
                 segmen sehingga bungkus di dalam baris membuka baris
                 baru dengan "· 60 Down" di kartu KPI mobile. Tanpa
                 stackBelowSm: tumpukan per segmen di mobile membuat
                 konteks sampai lima baris dan menyisakan lubang di
                 kartu sebarisnya; baris segmen yang sudah seimbang
                 membungkus di antara segmen dengan pemisah menempel
                 di akhir segmen sebelumnya, jadi tidak ada pemisah
                 yatim (putaran 124). */
              <MetaSegments key={ri} segments={row.map((s) => (
                <span key={s.label} className="whitespace-nowrap"><span className="font-mono-num">{nf.format(s.n)}</span> {s.label}</span>
              ))} />
            ))}
            {hasInactiveOlt(d) && <MetaSegments segments={[<span className="whitespace-nowrap">active OLTs only</span>]} />}
          </span>
        )}
        icon={<Plug size={20} />} tint="idle" to={linkScope === undefined ? undefined : `/configured?${notOnlineQuery}${scope}`} linkHint="View not-online ONUs in Configured" changed={changed.has("notOnline")} />
    </div>
  );
}

/** Satu baris Perlu perhatian. Baris ONU per nama datang dari
 *  `attention` endpoint dashboard (LOS, Rx kritis/lemah, PowerDown, Down,
 *  terurut paling parah); baris OLT gagal poll, Belum diketahui, dan
 *  Unconfigured tetap berkelompok dari agregat yang sama. */
type AttnItem = {
  key: string;
  icon: Icon;
  tint: KpiTint;
  title: string;
  why: ReactNode;
  /* Kapsul: serial dan angka mono, kata sans (putaran 88). */
  chip: ReactNode;
  to: string;
  action: string;
  /* Kualifikasi nama aksesibel tautan judul bila judulnya saja
     tidak membedakan baris (ONU senama): serial + OLT PON
     seperti segmen terlihat barisnya (putaran 329). */
  ariaLabel?: string;
};

const ATTN_KIND: Record<string, { icon: Icon; tint: KpiTint; label: string }> = {
  los: { icon: LinkBreak, tint: "down", label: "LOS" },
  critical: { icon: Warning, tint: "down", label: "Critical Rx" },
  weak: { icon: Warning, tint: "warn", label: "Weak Rx" },
  powerdown: { icon: Plug, tint: "warn", label: "PowerDown" },
  down: { icon: GlobeX, tint: "idle", label: "Down" },
};

function buildAttention(d: Dash): AttnItem[] {
  const onu = normalizedCounts(d.onu_by_status);
  const unknown = onu.unknown ?? 0;
  const items: AttnItem[] = [];
  // "sejak HH.MM" untuk baris putus: bertanggal bila bukan hari ini,
  // memakai dropWhen bersama (Asia/Jakarta) dari last_down_at endpoint
  // dashboard. Cap tidak sah tidak menghasilkan teks sejak.
  const since = (iso: string | null | undefined) => {
    if (!iso || !Number.isFinite(Date.parse(iso))) return "";
    return ` since ${dropWhen(iso)}`;
  };
  for (const a of d.attention ?? []) {
    /* Jenis, status, dan admin_state dinilai hasil trim tanpa
       peka huruf (putaran 665): nilai warisan bertepi spasi atau
       berhuruf besar tidak lagi jatuh ke Unknown, kehilangan
       segmen sejak putus, atau terbaca aktif padahal nonaktif. */
    const kind = a.kind.trim().toLowerCase();
    // Jenis tak dikenal tidak dikarang menjadi Down: label jujurnya
    // Belum diketahui dengan ikon tanya dan tint netral.
    const meta = ATTN_KIND[kind] ?? { icon: Question, tint: "idle" as KpiTint, label: "Unknown" };
    const rxVal = a.rx_power_dbm === null ? null : Number(a.rx_power_dbm);
    const down = kind === "los" || kind === "powerdown" || kind === "down";
    // Jenis powerdown menggabungkan dying_gasp dan power_off di backend;
    // label baris mengikuti status ONU-nya supaya sama dengan pill di
    // Detail ONU (Dying Gasp untuk dying_gasp, PowerDown untuk power_off).
    const kindLabel = kind === "powerdown" && a.status.trim().toLowerCase() === "dying_gasp" ? "Dying Gasp" : meta.label;
    // ONU nonaktif admin terbaca Nonaktif seperti di daftar ONU lain;
    // jenis masalah device-nya tetap disebut dalam kurung.
    const disabled = (a.admin_state ?? "").trim().toLowerCase() === "disabled";
    const label = disabled ? `Inactive (${kindLabel})` : kindLabel;
    items.push({
      key: `onu-${a.onu_id}`, icon: meta.icon, tint: disabled ? "idle" : meta.tint,
      // Payload perhatian hanya membawa customer_name (tanpa nama
      // device): judul jatuh ke serial number lewat helper bersama.
      // Label OLT dinilai dari olt_id payload (backend putaran 321)
      // lewat helper yang sama dengan baris aktivitas: nama polos
      // lama tidak membedakan OLT senama antar-tenant.
      title: onuDisplayName(a),
      // Segmen meta bersama: label PON dan frasa Rx/sejak utuh
      // sebaris, pemisah tidak menggantung di ujung baris kartu
      // sempit (pola meta kartu mobile putaran 84).
      why: (
        <MetaSegments segments={[
          label,
          <>{oltLabelById(d.olts, a.olt_id, a.olt_name)} <span className="whitespace-nowrap">PON <span className={monoNowrap}>{ponLabel(a.slot, a.port)}</span></span></>,
          ...(validRxDbm(rxVal) ? [<span className="whitespace-nowrap">Rx <span className="font-mono-num">{fmt1(rxVal)}</span> dBm</span>] : []),
          /* Cap waktu mono seperti segmen PON dan Rx di baris
             yang sama: frasa sejak sans penuh lama membuat
             tanggal-jamnya satu-satunya nilai teknis sans di
             meta ini (putaran 150). */
          ...(down && since(a.last_down_at) ? [<span className="whitespace-nowrap">since <span className="font-mono-num">{dropWhen(a.last_down_at as string)}</span></span>] : []),
        ]} />
      ),
      chip: <span className={monoBreak} title={a.serial_number}>{a.serial_number}</span>, to: `/onu/${a.onu_id}`, action: "Detail",
      ariaLabel: `${onuDisplayName(a)}: ONU details (${a.serial_number}, ${oltLabelById(d.olts, a.olt_id, a.olt_name)} PON ${ponLabel(a.slot, a.port)})`,
    });
  }
  /* OLT nonaktif masuk perhatian tanpa memandang statusnya:
     status online-nya membeku sejak penonaktifan, jadi saringan
     status lama tidak pernah memunculkan baris nonaktifnya
     (putaran 272). */
  for (const o of d.olts.filter((x) => !oltStatusIs(x.status, "online") || !x.is_active)) {
    /* OLT nonaktif tidak gagal sinkron: sinkronnya memang dimatikan
       operator, jadi sebab dan kapsulnya menyebut nonaktif, bukan
       kegagalan (putaran 266). */
    items.push({
      /* Judul berhost bila senama seperti Daftar OLT di halaman
         yang sama (putaran 318): dua OLT senama yang gagal
         tampil sebagai dua baris perhatian berjudul sama persis
         dan hanya tautannya yang membedakan. */
      key: `olt-${o.id}`, icon: Broadcast, tint: o.is_active ? "down" : "idle", title: oltOptionLabel(d.olts, o),
      why: o.is_active
        ? "OLT failed to sync, the ONU data below it may be outdated."
        : "OLT is inactive, so its ONU data is not being synced.",
      chip: !o.is_active ? "Inactive" : oltStatusIs(o.status, "unreachable") ? "Unreachable" : "Offline",
      to: `/olt/${o.id}`, action: "Detail",
      /* Nama tautan judul menyebut tujuannya seperti baris Daftar
         OLT di halaman ini dan daftar OLT (putaran 349, 351):
         cadangan "Detail <label>" lama satu-satunya baris
         perhatian tanpa tujuan di nama aksesibelnya. */
      ariaLabel: `${oltOptionLabel(d.olts, o)}: OLT details`,
    });
  }
  if (unknown > 0) {
    items.push({
      key: "unknown", icon: Question, tint: "idle", title: "Unknown",
      why: "Status not read yet, usually because its OLT is not connected.",
      chip: <><span className="font-mono-num">{nf.format(unknown)}</span> {pluralUnit("ONU", unknown)}</>, to: `/configured?status=unknown${scopeSuffix(d, "&")}`, action: "View",
      /* Hitungan kapsul ikut nama aksesibel tautan judul seperti
         tautan View LOS banner di halaman ini: "View Unknown"
         polos tidak menyebut berapa ONU yang dibuka daftarnya
         (putaran 347, pola putaran 333). */
      ariaLabel: `Unknown: view ${nf.format(unknown)} unknown-status ${pluralUnit("ONU", unknown)} in Configured`,
    });
  }
  if (d.unconfigured > 0) {
    items.push({
      key: "unconfigured", icon: MagnifyingGlass, tint: "warn", title: "Unconfigured",
      why: "Newly detected ONUs waiting for authorization.",
      chip: <><span className="font-mono-num">{nf.format(d.unconfigured)}</span> {pluralUnit("ONU", d.unconfigured)}</>, to: "/unconfigured", action: "Authorize",
      ariaLabel: `Unconfigured: authorize ${nf.format(d.unconfigured)} unconfigured ${pluralUnit("ONU", d.unconfigured)}`,
    });
  }
  return items;
}

/** Nada kapsul per baris perhatian mengikuti nada barisnya, lewat
 *  TonePill bersama (satu peta warna kapsul di StatusBadge). */
const ATTN_TONE: Record<KpiTint, "brand" | "up" | "down" | "warn" | "idle"> = {
  fiber: "brand",
  up: "up",
  down: "down",
  warn: "warn",
  idle: "idle",
};

function AttentionCard({ d }: { d: Dash }) {
  const items = buildAttention(d);
  // Daftar ONU dibatasi backend (8 baris teratas); totalnya dinyatakan
  // supaya potongan itu tidak terbaca sebagai seluruh masalah.
  const shownOnus = d.attention?.length ?? 0;
  const totalOnus = d.attention_total ?? shownOnus;
  // Rincian total per jenis dari backend: tanpa rincian, angka total
  // (tidak online + signal lemah/kritis) bertabrakan dengan KPI Tidak
  // Online di halaman yang sama dan terbaca sebagai angka yang salah.
  /* Kunci rincian per jenis dinilai hasil trim tanpa peka huruf
     dan varian kunci yang sama dijumlahkan (putaran 665), sama
     seperti jenis baris perhatian di atas. */
  const byKind = normalizedCounts(d.attention_by_kind);
  const downCount = (byKind.los ?? 0) + (byKind.down ?? 0) + (byKind.powerdown ?? 0);
  const signalCount = (byKind.weak ?? 0) + (byKind.critical ?? 0);
  /* Rincian sebagai node: angka mono, kata sans seperti
     hitungan footer daftar lain; string polos lama membuat
     catatan kaki ini satu-satunya hitungan Dashboard
     berangka sans (putaran 162). */
  const breakdownParts: ReactNode[] = [
    ...(downCount > 0 ? [<span key="down" className="whitespace-nowrap"><span className="font-mono-num">{nf.format(downCount)}</span> not online</span>] : []),
    ...(signalCount > 0 ? [<span key="sig" className="whitespace-nowrap"><span className="font-mono-num">{nf.format(signalCount)}</span> weak or critical signal</span>] : []),
  ];
  return (
    <Card>
      {/* Tint kepala mengikuti keadaan: tile merah permanen di
          atas pesan "semua dalam keadaan baik" adalah alarm
          tanpa alarm (putaran 124). */}
      <SectionHead icon={items.length ? <Warning size={16} /> : <CheckCircle size={16} />} tint={items.length ? "down" : "up"} title="Needs attention"
        /* justify-between di mobile: cakupan rata kiri di baris
           penuhnya dan View all terdorong ke tepi kanan, sejajar
           tepi kanan Manage OLTs dan View all Recent Activity di
           halaman yang sama; tanpa itu View all menempel sesudah
           teks cakupan di tengah kartu (tangkapan putaran 474:
           tepi kanan 179px berbanding 353px dua tautan kepala
           lain). Desktop tidak berubah: klaster tetap gap-3. */
        rightClassName="max-sm:basis-full max-sm:ml-0 max-sm:justify-between"
        right={<>
          {/* Kualifikasi cakupan tampil juga di mobile sebagai
              baris penuh rata kiri seperti meta Rx Signal
              Distribution: disembunyikan di mobile lama
              membuat daftar perhatian terbaca armada penuh
              (putaran 314). */}
          <span className={mutedText}>{hasInactiveOlt(d) ? "from active OLTs" : "from all OLTs"}</span>
          {/* Tautan kepala bagian satu pola dengan tautan kepala
              Daftar ONU Detail OLT: transisi warna token gerak,
              target 44px di wilayah sentuh dan 40px desktop
              setoken tombol sm; py-3/-my-3 lama membuat tiga
              tautan kepala Dashboard satu-satunya tautan
              sekelas tanpa transisi dan 44px juga di desktop
              (putaran 192). */}
          {/* Umpan tekan scale 0.98 setoken Button quiet: tautan teks
              kustom ini hanya bergaris bawah saat hover, tekannya
              tanpa umpan bentuk (putaran 196). */}
          {!noActiveOlt(d) && <Link to={`/configured${scopeSuffix(d, "?")}`} aria-label="View all ONUs in Configured" className={headLink}>View all</Link>}
        </>} />
      {items.length === 0 ? (
        /* Armada kosong bukan bukti semua ONU sehat: pesannya
           menyebut belum ada ONU dan menunjuk queue deteksi
           (putaran 272, pola kartu KPI putaran 264). */
        dashboardTotals(d).total === 0 ? (
          <EmptyState icon={<CheckCircle size={22} aria-hidden />} message="No ONUs yet. Newly detected ONUs will appear in Unconfigured."
                      action={<Link to="/unconfigured" className={buttonClass("primary", "md")}>View Unconfigured</Link>} />
        ) : onlineNoReading(d) > 0 ? (
          /* ONU online tanpa bacaan Rx tidak masuk jenis perhatian
             backend (LOS/kritis/lemah/powerdown/down), jadi daftar
             perhatian kosong bukan bukti semua ONU sehat selagi
             ada ONU online yang sinyalnya belum terukur: pesannya
             menyebut jumlah itu alih-alih mengaku semuanya baik
             (putaran 290). */
          <EmptyState icon={<CheckCircle size={22} aria-hidden />} message={`Nothing needs attention. ${nf.format(onlineNoReading(d))} online ${pluralUnit("ONU", onlineNoReading(d))} ${onlineNoReading(d) === 1 ? "has" : "have"} no Rx reading yet, so ${onlineNoReading(d) === 1 ? "its" : "their"} signal is unverified.`} />
        ) : (
          <EmptyState icon={<CheckCircle size={22} aria-hidden />} message="Nothing needs attention. All ONUs are in good condition." />
        )
      ) : (
        <ul className={divideList}>
          {items.map((x) => {
            const ItemIcon = x.icon;
            /* Umpan hover satu bahasa dengan baris Daftar OLT di
               halaman yang sama (-mx-2 px-2 rounded-lg
               hover:bg-sunken): baris paling mendesak ini
               sebelumnya satu-satunya daftar tautan tanpa umpan
               latar. Fokus judul di dalamnya ikut menyalakan
               latar lewat focus-within. */
            /* gap-x-3 setoken kepala kartu dan ubin Aktivitas
               di halaman yang sama, gap-y-2 setoken baris
               bungkus banner (putaran 178/179): token lama
               satu-satunya yatim di aplikasi, membuat jarak
               ikon ke teks dan baris kapsul/tombol mobile 2px
               lebih longgar dari semua baris sejenis
               (putaran 180). */
            return (
              <li key={x.key} className={`-mx-2 ${wrapCenterRow} rounded-lg px-2 py-4 transition-colors duration-[var(--motion-hover)] hover:bg-sunken focus-within:bg-sunken motion-reduce:transition-none`}>
                <IconTile icon={<ItemIcon size={16} />} tint={x.tint} size="md" />
                <span className="min-w-0 flex-1 basis-44">
                  {/* Nama pelanggan bisa bergaris bawah tanpa spasi:
                      break-words supaya tidak meluber di mobile. */}
                  {/* Target sentuh judul diperluas lewat bantalan vertikal
                      yang diimbangi margin negatif: 44px di mobile
                      (py-3), 40px mulai lg (py-2.5) setoken kontrol sm;
                      tata letak baris tidak berubah, ketukan di tepi teks
                      tetap kena. */}
                  {/* Satu perhentian Tab per baris: tautan judul adalah
                      pembukanya, tombol aksi di kanan tautan ganda ke
                      tujuan yang sama (tabIndex -1 + aria-hidden)
                      supaya pengguna keyboard tidak menab dua tautan
                      identik berurutan di tiap baris. */}
                  {/* Warna hover memudar setoken latar barisnya
                      (transition-colors motion-hover seperti
                      li pembungkusnya): cobalt lama menyentak
                      seketika sementara latar baris memudar
                      150ms (putaran 188). */}
                  {/* Umpan tekan permukaan 0.99 dari tepi kiri: tautan judul
                      selebar blok ini menyusut ke tengah bila origin
                      bawaan, teksnya melompat mendatar (putaran 196). */}
                  <Link to={x.to} aria-label={x.ariaLabel ?? `${x.action} ${x.title}`} className={`-my-3 block origin-left py-3 ${strongBreak} text-ink ${hoverTransition} hover:text-brand-text hover:underline motion-reduce:transition-none active:scale-[0.99] lg:-my-2.5 lg:py-2.5`}>{x.title}</Link>
                  <span className="mt-0.5 block text-sm break-words text-muted">{x.why}</span>
                </span>
                {/* Di mobile kapsul + tombol turun ke baris kedua sejajar
                    teks (prototipe .attn2), bukan menyempitkan teks.
                    Kapsul baris ONU adalah nomor serinya: awalan sr-only
                    menyebutkannya, angka polos tanpa konteks tidak
                    memberi tahu pembaca layar itu nomor apa. */}
                <TonePill tone={ATTN_TONE[x.tint]} dot={false} wrap={x.key.startsWith("onu-")} className="max-sm:ml-[46px]">
                  {x.key.startsWith("onu-") && <span className="sr-only">Serial Number </span>}{x.chip}
                </TonePill>
                {/* Di mobile tombol menempel tepi kanan baris keduanya
                    (ml-auto): tanpa itu tombol mulai tepat sesudah
                    kapsul sehingga kolom tombol antarbaris tidak sejajar
                    dan separuh kanan baris kosong (tangkapan putaran
                    106); desktop sudah rata kanan lewat flex-1 teks. */}
                <Link to={x.to} tabIndex={-1} aria-hidden className={`${buttonClass("secondary", "sm")} shrink-0 max-sm:ml-auto`}>
                  {x.action}
                </Link>
              </li>
            );
          })}
        </ul>
      )}
      {totalOnus > shownOnus && (
        <p className={`mt-4 ${mutedText}`}>
          Showing <span className="font-mono-num">{nf.format(shownOnus)}</span> of <span className="font-mono-num">{nf.format(totalOnus)}</span> {pluralUnit("ONU", totalOnus)} that {totalOnus === 1 ? "needs" : "need"} attention
          {breakdownParts.length > 0 && <> ({breakdownParts.map((part, i) => <span key={i}>{i > 0 && ", "}{part}</span>)})</>}, sorted by most urgent first.
        </p>
      )}
    </Card>
  );
}

/** Distribusi signal Rx (prototipe): bar bertumpuk dengan penanda ambang
 *  -25 dan -28 (batas warna bar) pada posisi kumulatif bucket, lalu statistik per
 *  bucket (angka CountUp, label Indonesia, rentang dBm). Warna bar dari
 *  RX_BUCKETS bersama supaya label dan warna tidak pernah menyimpang.
 *  Sorot silang dipertahankan: hover atau fokus satu bucket me-ring
 *  bucket itu di bar DAN di statistik, bucket lain diredupkan. Bar
 *  murni visual; statistik per bucket adalah tautan ke Configured
 *  terfilter. */
/* Label, rentang, warna, dan penanda diturunkan dari RX_BUCKETS
   bersama (putaran 272): ambang signal satu sumber. Penanda
   -27 opsional: tampil hanya bila jaraknya ke penanda -25 dan
   -28 cukup lega (aturan dua tahap di bawah). */
const SIGNAL_ORDER = [
  { key: "good", ...RX_BUCKETS.good },
  { key: "fair", ...RX_BUCKETS.fair },
  { key: "weak", ...RX_BUCKETS.weak },
  { key: "critical", ...RX_BUCKETS.critical },
  // Bucket kunci "los" dari backend menghitung ONU tanpa bacaan Rx
  // (belum terukur + tidak online), bukan hanya serat putus. Labelnya
  // "Tanpa bacaan" supaya tidak bertabrakan dengan KPI LOS (serat putus
  // saja) di halaman yang sama; kuncinya tetap untuk filter backend.
  { key: "los", label: "No reading", range: "not measured yet", color: "bg-signal-los", text: "text-ink", tick: null, tickOptional: false },
] as const;

function SignalCard({ d, changed, hovered, onHover }: {
  d: Dash;
  changed: ReadonlySet<string>;
  hovered: string | null;
  onHover: (key: string | null) => void;
}) {
  const sig = normalizedCounts(d.onu_by_signal);
  const buckets = SIGNAL_ORDER.map((b) => ({
    ...b,
    value: sig[b.key] ?? 0,
    to: noActiveOlt(d) ? undefined : `/configured?signal=${b.key}${scopeSuffix(d, "&")}`,
    changedKey: b.key === "los" ? "sigLos" : b.key,
  }));
  // Total ONU terklasifikasi (termasuk LOS tanpa bacaan): penyebut bar.
  // Disebut "terukur" hanya yang punya bacaan Rx, jadi teksnya "ONU" saja.
  const measured = buckets.reduce((a, b) => a + b.value, 0);
  const unknown = normalizedCounts(d.onu_by_status).unknown ?? 0;
  const hoverProps = (key: string) => ({
    onMouseEnter: () => onHover(key),
    onMouseLeave: () => onHover(null),
    onFocus: () => onHover(key),
    onBlur: () => onHover(null),
  });
  // Ring pada segmen bar harus inset (bar overflow-hidden memotong ring
  // luar); pada statistik ring luar biasa. Redup opacity hanya untuk
  // segmen bar (murni visual, aria-hidden): meredupkan tautan bucket
  // lain ke 45% membuat teksnya gagal kontras selagi satu bucket
  // difokuskan, jadi sorot tautan cukup ring pada bucket terpilih.
  const dim = (key: string, inset: boolean) =>
    hovered === key ? `ring-2 ${inset ? "ring-inset" : ""} ring-fiber` : hovered && inset ? "opacity-45" : "";
  // Segmen dan penanda ambang berbagi satu hitungan kumulatif yang sama:
  // tepi kanan segmen bucket berpenanda adalah posisi penandanya persis,
  // tanpa penjepitan persen yang menggeser label dari tepinya. Segmen
  // digambar absolut (left/width persen kumulatif) supaya celah pemisah
  // tidak menggeser tepi seperti flex gap.
  let acc = 0;
  const segments = buckets.map((b) => {
    const left = measured > 0 ? (acc / measured) * 100 : 0;
    acc += b.value;
    const right = measured > 0 ? (acc / measured) * 100 : 0;
    return { ...b, left, width: right - left, right };
  }).filter((b) => b.value > 0);
  // Penanda batas hanya bermakna bila ada data di kedua sisinya.
  // Dua tahap: penanda batas warna (-25, -28) wajib dan hanya gugur
  // bila menempel penanda wajib sebelumnya (<11%); penanda opsional
  // (-27) tampil hanya bila berjarak minimal 11% dari penanda wajib,
  // supaya label tidak bertabrakan di bar sempit tetapi batas -27
  // tetap terlabel saat Lemah membesar. Ambang 11% dari lebar label
  // mono 11px: dua label "-25"/"-28" sekitar 20px butuh jarak pusat
  // 20px, dan label rata kiri di bawah 10% memanjang penuh ke kanan
  // sehingga kebutuhan terburuknya sekitar 33px atau 10,6% lebar isi
  // kartu mobile 310px; ambang lama 7/9% meloloskan pasangan yang
  // masih tumpang tindih (putaran 327). Label "-28" tanpa satuan
  // seperti ubin bucket di bawahnya.
  const boundaries = segments.filter((b) => b.tick && b.right > 0 && b.right < 100);
  let lastTickPct = -100;
  const mandatory = boundaries.filter((b) => !b.tickOptional).flatMap((b) => {
    if (b.right - lastTickPct < 11) return [];
    lastTickPct = b.right;
    return [{ key: b.key, label: b.tick as string, pct: b.right }];
  });
  const optional = boundaries.filter((b) => b.tickOptional
    && mandatory.every((m) => Math.abs(m.pct - b.right) >= 11))
    .map((b) => ({ key: b.key, label: b.tick as string, pct: b.right }));
  const ticks = [...mandatory, ...optional].sort((a, b) => a.pct - b.pct);
  // Label penanda rata tengah pada tepinya; di dekat ujung bar label
  // diratakan ke dalam supaya tidak meluber, garis penandanya tetap
  // persis di tepi segmen. Ambang 10/90: label terpanjang "-28"
  // selebar sekitar 20px, setengahnya 3,2 persen lebar kartu mobile
  // 310px; ambang 10/90 lama dipertahankan supaya label tidak
  // pernah mepet tepi (probe clipped putaran 46).
  const tickAlign = (pct: number) => pct < 10 ? "translate-x-0" : pct > 90 ? "-translate-x-full" : "-translate-x-1/2";
  return (
    <Card>
      {/* Meta hitungan panjang: di mobile mengambil baris penuh rata
          kiri di bawah judul, bukan membungkus menjorok kanan oleh
          ml-auto wadah SectionHead (tangkapan putaran 102). */}
      <SectionHead icon={<Pulse size={16} />} title="Rx Signal Distribution"
        rightClassName="max-sm:basis-full max-sm:ml-0"
        right={<span className={mutedText}>
          <MetaSegments segments={[
            <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(measured)}</span> {pluralUnit("ONU", measured)}</span>,
            /* Unknown sudah termasuk total terukur (bucket No
               reading): segmen dinyatakan sebagai bagian total,
               bukan tambahan di luarnya (putaran 300). */
            ...(unknown > 0 ? [<span className="whitespace-nowrap">including <span className="font-mono-num">{nf.format(unknown)}</span> status unknown</span>] : []),
            /* Nol terukur dinyatakan, bukan bar kosong tanpa
               sebab; cakupan aktif dinyatakan bila ada OLT
               nonaktif (putaran 272). */
            ...(measured === 0 ? [<span className="whitespace-nowrap">no ONUs yet</span>] : []),
            ...(hasInactiveOlt(d) ? [<span className="whitespace-nowrap">active OLTs only</span>] : []),
          ]} />
        </span>} />
      {/* Bar bertumpuk setinggi 26px seperti prototipe, murni visual:
          segmen bucket kecil terlalu sempit untuk target sentuh dan
          ubin bucket di bawahnya sudah menjadi tautan yang sama dengan
          label yang sama, jadi segmen tidak interaktif (hover mouse
          tetap menyorot silang lewat hoverProps). */}
      {/* Pemisah 2px antar segmen berupa garis kiri warna permukaan di
          dalam lebar segmen (border-box): semua batas bucket terlihat,
          termasuk -27 antara Cukup dan Lemah, tanpa menggeser tepi
          segmen dari posisi kumulatif penandanya. */}
      <div className="relative mt-4 h-[26px] overflow-hidden rounded-md bg-sunken" aria-hidden>
        {segments.map((b, i) => (
          <div key={b.key}
            onMouseEnter={() => onHover(b.key)}
            onMouseLeave={() => onHover(null)}
            className={`absolute inset-y-0 transition-[left,width,opacity] duration-[var(--motion-entrance)] ease-out motion-reduce:transition-none ${i > 0 ? "border-l-2 border-surface" : ""} ${b.color} ${dim(b.key, true)}`}
            style={{ left: `${b.left}%`, width: `${b.width}%` }} />
        ))}
      </div>
      {/* Penanda dan label absolut dari titik tepinya (kotak penanda
          selebar 0): kotak label tidak lagi memanjang melewati tepi
          kanan wadah, dan tinggi wadah memuat garis 6px + label
          14px persis tanpa terpotong. */}
      <div className="relative mt-1 h-[22px] font-mono-num text-[11px] text-muted" aria-hidden>
        {ticks.map((t) => (
          <span key={t.key} className="absolute top-0 w-0" style={{ left: `${t.pct}%` }}>
            <span className="absolute left-0 top-0 block h-[6px] w-px -translate-x-1/2 bg-line-strong" />
            <span className={`absolute left-0 top-[8px] block leading-[14px] whitespace-nowrap ${tickAlign(t.pct)}`}>{t.label}</span>
          </span>
        ))}
      </div>
      {/* Distance antar ubin 16px setoken grid KPI di halaman yang
          sama (gap-4, DESIGN §16.4): gap-3 lama membuat grid
          ubin dan grid Aktivitas terbaru di bawahnya terasa lebih
          rapat dari ritme kartu Dashboard lain (putaran 108). */}
      <div className={signalGrid}>
        {buckets.map((b) => {
          /* Ubin statis tanpa umpan hover/tekan: permukaan
             yang tidak bisa diklik lama berubah garis saat
             hover dan menyusut saat ditekan seolah tautan
             (putaran 314, cermin cabang statis KpiCard). */
          const tileBase = `block rounded-lg border bg-sunken p-5 ${b.key === "los" ? "col-span-2 lg:col-span-1" : ""} ${changed.has(b.changedKey) ? "border-brand" : "border-line/60"} ${dim(b.key, false)}`;
          const tileClass = `${tileBase} ${hoverTransition} motion-reduce:transition-none hover:border-line-strong focus-visible:border-line-strong active:bg-subtle active:scale-[0.99]`;
          const tileBody = (<>
            <span className="block font-mono-num text-xl leading-none font-bold tracking-display">
              <CountUp value={b.value} />
            </span>
            <span className={`mt-1.5 flex items-center gap-1.5 text-sm font-semibold ${b.text}`}>
              <span aria-hidden className={`size-2 shrink-0 rounded-full ${b.color}`} />
              {b.label}
            </span>
            <span className={cellSub}>{rangeNodes(b.range)}</span>
          </>);
          /* Tanpa OLT aktif ubin statis: tautan cakupan kosong
             lama membuka Configured tanpa saringan (putaran 282). */
          return b.to === undefined ? (
            <div key={b.key} className={tileBase}>{tileBody}</div>
          ) : (
          /* Tanpa aria-label: nama tautan dari isi ubinnya
             (hitungan, label, rentang terlihat berurutan) plus
             petunjuk sr-only tujuannya, pola KpiCard dan baris
             Daftar OLT di halaman ini. aria-label lama
             "View signal ..." mengacak urutan teks terlihat
             sehingga perintah suara menyebut hitungan atau
             label yang tidak membuka nama aksesibelnya
             (putaran 359). */
          <Link key={b.key} to={b.to}
            {...hoverProps(b.key)}
            /* Satu bahasa ubin klik dengan Aktivitas terbaru di
               halaman yang sama (border + bg-sunken + radius lg):
               ubin polos desktop lama tidak menunjukkan batas
               sentuhnya sampai di-hover. Sorot berubah memakai
               garis border-brand yang sama dengan KpiCard di
               halaman ini (putaran 156): latar brand-soft lama
               di mode gelap mengubah dua ubin menjadi permukaan
               biru tua yang terbaca kategori permanen pada
               tangkapan, padahal penandanya hanya 2 detik;
               garis cobalt terbaca penanda sesaat di kedua tema
               dan permukaan ubin tetap sunken netral. */
            /* Umpan tekan ubin klikabel di dalam kartu: latar
               subtle + scale 0.99 setoken MobileCard dan
               hover-lift:active; skala lama tidak ada sehingga
               ubin ini dan ubin Aktivitas di bawahnya satu-satunya
               permukaan klikabel Dashboard tanpa umpan tekan
               bentuk (putaran 194). */
            className={tileClass}>
            {tileBody}
            <span className="sr-only">View signal {b.label} in Configured</span>
          </Link>
          );
        })}
      </div>
    </Card>
  );
}

/** Daftar OLT (prototipe .oltrow): satu baris tautan per OLT membuka
 *  Detail OLT, berisi nama, model, status, bar rasio ONU online, dan
 *  meta CPU, RAM, temperature, sinkron terakhir. Urutan dipertahankan: OLT
 *  tidak online dulu, lalu rasio ONU online terendah. */
/** Nilai metrik belum terbaca tampil strip; salinan sr-only
 *  menyebutkannya supaya pembaca layar tidak mendengar strip polos
 *  tanpa tahu metriknya memang belum terbaca. Stripnya redup
 *  bahasa Dash bersama: strip tinta di antara nilai semibold
 *  terbaca seperti nilai terukur (putaran 154). */
const readOrUnknown = (v: string) =>
  v === "—" ? dashSr("not read yet") : v;

/** Rentang bucket signal: angka mono utuh, kata penghubung sans.
 *  Teks rentang utuh lama bermono penuh ikut memono-kan kata
 *  "s/d", "atau", dan frasa "belum terukur" (putaran 88). Simbol
 *  ≤ dan > menempel pada angka sesudahnya supaya tidak terpisah
 *  baris dari angkanya. */
function rangeNodes(range: string): ReactNode[] {
  const parts = range.split(" ");
  const out: ReactNode[] = [];
  for (let i = 0; i < parts.length; i++) {
    const t = parts[i];
    if ((t === "≤" || t === ">") && parts[i + 1]) {
      out.push(<span key={i} className={monoNowrap}>{t} {parts[i + 1]}</span>);
      i++;
    } else if (/\d/.test(t)) {
      out.push(<span key={i} className={monoNowrap}>{t}</span>);
    } else {
      out.push(<span key={i}>{t}</span>);
    }
    if (i < parts.length - 1) out.push(" ");
  }
  return out;
}

function OltList({ olts, isManager }: { olts: OltRow[]; isManager: boolean }) {
  const sorted = [...olts].sort((a, b) => {
    /* Kelompok tidak diketahui mencakup OLT nonaktif: status
       online-nya membeku, bukan sambungan kini (putaran 272). */
    const aOff = a.is_active && oltStatusIs(a.status, "online") ? 1 : 0;
    const bOff = b.is_active && oltStatusIs(b.status, "online") ? 1 : 0;
    if (aOff !== bOff) return aOff - bOff;
    const ra = a.onu_count > 0 ? a.onu_online / a.onu_count : 1;
    const rb = b.onu_count > 0 ? b.onu_online / b.onu_count : 1;
    return ra - rb;
  });
  return (
    <Card>
      <SectionHead icon={<Broadcast size={16} />} title="OLT List"
        right={<>
          <span className={mutedText}><span className="font-mono-num">{nf.format(olts.length)}</span> {pluralUnit("OLT", olts.length)}</span>
          {isManager && <Link to="/settings/olts" className={headLink}>Manage OLTs</Link>}
        </>} />
      {sorted.length === 0 ? (
        <EmptyState icon={<Broadcast size={22} aria-hidden />} message="No OLTs registered yet."
                    action={isManager ? <Link to="/settings/olts" className={buttonClass("primary", "md")}>Add OLT</Link> : undefined} />
      ) : (
        <div className="mt-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          {sorted.map((o) => {
            /* OLT tidak terhubung: hitungan online di basis data
               adalah bacaan terakhir sebelum putus, bukan keadaan
               sekarang. Baris ini menyatakan "—/N · status belum
               diketahui" seperti sel ONU online OLT Management dan
               kartu mobile-nya, bukan rasio basi yang terbaca
               terkini; bar tanpa isian (lebar 0) tidak mengarang
               pangsa online-nya (putaran 134). */
            /* OLT nonaktif berstatus online beku: rasio dan
               kesehatannya bacaan terakhir sebelum penonaktifan,
               jadi diperlakukan tidak diketahui seperti OLT
               putus (putaran 272). */
            const known = o.is_active && oltStatusIs(o.status, "online");
            const pct = known && o.onu_count > 0 ? (o.onu_online / o.onu_count) * 100 : 0;
            const fill = known ? "bg-signal-good" : "bg-signal-los";
            // Tanpa aria-label: nama tautan dari isi baris (nama,
            // status, rasio online, CPU, RAM, temperature, sinkron).
            return (
              /* Margin negatif sebesar bantalan baris: teks baris
                 sejajar judul SectionHead di tepi kartu, latar hover
                 tetap melebar 8px ke kedua sisi seperti baris
                 Perlu perhatian yang tanpa bantalan samping. */
              <Link key={o.id} to={`/olt/${o.id}`}
                className={`block rounded-xl border border-line/60 bg-sunken/40 p-4 ${hoverTransition} hover:bg-sunken focus-visible:bg-sunken active:bg-subtle active:scale-[0.99] motion-reduce:transition-none`}>
                {/* Nama dan model membungkus penuh: baris ini tautan
                    sentuh di mobile, truncate + title tidak bisa
                    dipulihkan tanpa hover. */}
                {/* Nama dan model bertumpuk dalam satu blok teks:
                    sebaris bertiga dengan kapsul status, nama
                    berhost senama dan model sama-sama menyusut
                    dan membungkus dua baris berdampingan seperti
                    dua kolom sempit di kartu sepertiga desktop
                    dan mobile, kapsul melayang di tengah blok
                    teks (putaran 327). Pola pasangan identitas
                    Configured: nama blok, model blok di bawahnya,
                    kapsul tetap kanan sejajar baris nama. */}
                <span className="flex items-start gap-2.5">
                  <span className="min-w-0 flex-1">
                    {/* Nama senama berhost seperti pemilih OLT lain
                        (putaran 314): dua OLT senama berbaris di
                        daftar ini lama hanya dibedakan statistiknya,
                        bukan identitasnya. Daftar dashboard utuh
                        dalam cakupan, jadi host hanya tampil saat
                        nama memang ganda. */}
                    <span className={`block break-words ${strongInk}`}>{oltOptionLabel(olts, o)}</span>
                    {/* Model kode mono seperti segmen model kartu OLT
                        Management: sans di baris ini membuat C320/C300
                        terbaca kata, padahal ia kode model device
                        (putaran 148). */}
                    {/* Model kosong tampil strip bersalinan sr-only, bukan
                        ruang kosong sesudah vendor yang terbaca vendor
                        tanpa model (putaran 214). */}
                    <span className={`mt-0.5 block break-words ${mutedText}`}>{vendorLabel(o.vendor)} <span className="font-mono-num">{orDashSr(o.model, "model not read yet")}</span></span>
                  </span>
                  <span className="flex shrink-0 items-center gap-2">
                    {!o.is_active && <ActivePill active={false} />}
                    <StatusBadge status={o.status} withLabel />
                  </span>
                </span>
                <span className="mt-2 block h-1.5 overflow-hidden rounded-full bg-sunken" aria-hidden>
                  <span className={`block h-full rounded-full transition-[width] duration-[var(--motion-entrance)] ease-out motion-reduce:transition-none ${fill}`}
                    style={{ width: `${pct}%` }} />
                </span>
                {/* Dua baris tetap seimbang (rasio online + CPU + RAM,
                    lalu Temperature + Sinkron): bungkus bebas menyisakan
                    Sinkron yatim sendirian di baris kedua pada lebar
                    kartu sepertiga (tangkapan putaran 54). */}
                <span className={`mt-2 flex flex-col gap-y-1 ${mutedText}`}>
                  {/* gap-y-1 setoken celah antar baris tetap di
                      atasnya: bungkus di dalam baris (varian
                      status belum diketahui di kartu sepertiga)
                      lama menempelkan baris segmen kedua 0px ke
                      baris pertamanya, satu-satunya bungkus meta
                      Dashboard tanpa celah vertikal (putaran
                      188). Pitch tak terbungkus tidak berubah
                      oleh celah ini. */}
                  <span className="flex flex-wrap gap-x-4 gap-y-1">
                    {known ? (
                      <span className="whitespace-nowrap"><span className={`${monoStrong} text-ink`}>{nf.format(o.onu_online)}/{nf.format(o.onu_count)}</span> online</span>
                    ) : (
                      <>
                        {/* Strip belum diketahui redup seperti
                            sel online daftar OLT: tinta penuh
                            lama terbaca nilai terukur (putaran
                            160). */}
                        <span className="whitespace-nowrap"><span className={`${monoStrong} text-muted`}>—/{nf.format(o.onu_count)}<span className="sr-only"> {pluralUnit("ONU", o.onu_count)} registered</span></span></span>
                        <span className="whitespace-nowrap">status unknown</span>
                      </>
                    )}
                    {/* CPU, RAM, dan Temperature OLT tidak terhubung adalah
                        bacaan kesehatan terakhir sebelum putus: tampil
                        strip belum terbaca seperti hitungan online-nya,
                        waktu Sinkron di bawah tetap menyebut kapan
                        terakhir terbaca (putaran 134). */}
                    <span className="whitespace-nowrap">CPU <span className={strongInk}><PctValue value={known ? o.cpu_pct : null} /></span></span>
                    <span className="whitespace-nowrap">RAM <span className={strongInk}><PctValue value={known ? o.ram_pct : null} /></span></span>
                  </span>
                  <span className="flex flex-wrap gap-x-4 gap-y-1">
                    <span className="whitespace-nowrap">Temperature <span className={strongInk}><TempValue value={known ? o.temperature_c : null} /></span></span>
                    <span className="whitespace-nowrap">Sync <span className={`${monoStrong} text-ink`}>{readOrUnknown(fmtTimeDay(o.last_sync_at))}</span></span>
                  </span>
                </span>
                {/* Tujuan baris disebut sr-only di akhir nama tautan
                    (putaran 349): isi baris saja tidak menyebut
                    Detail OLT, beda tautan nama daftar OLT yang
                    berlabel "<nama>: OLT details" (putaran 357). */}
                <span className="sr-only">Open OLT details</span>
              </Link>
            );
          })}
        </div>
      )}
    </Card>
  );
}

/** Ringkasan network (prototipe .fact): label kiri, nilai kanan.
 *  Memuat fakta OLT yang dulu ada di kartu KPI OLT Aktif dan kartu
 *  Unconfigured, termasuk tautan ke halaman Unconfigured. */
function NetworkSummary({ d }: { d: Dash }) {
  const olts = d.olts;
  const online = olts.filter((o) => o.is_active && oltStatusIs(o.status, "online")).length;
  /* OLT nonaktif tidak gagal terhubung: sinkronnya memang
     dimatikan, jadi ia tidak masuk hitungan merah "tidak
     terhubung" di ringkasan ini (putaran 268, pola banner
     putaran 266). */
  const gagal = olts.filter((o) => !oltStatusIs(o.status, "online") && o.is_active);
  const unknown = normalizedCounts(d.onu_by_status).unknown ?? 0;
  /* Temperature OLT yang tidak terhubung adalah bacaan terakhir sebelum
     putus: memasukkannya membuat "Temperature tertinggi" bisa menunjuk
     angka basi tanpa penanda umurnya di kartu ini (waktu sinkron
     per OLT hanya ada di Daftar OLT sebelahnya). Hanya OLT
     terhubung yang dihitung; tidak ada yang terhubung berarti
     temperature tertinggi belum diketahui (putaran 134). */
  const hottest = olts
    .filter((o) => o.is_active && oltStatusIs(o.status, "online") && o.temperature_c != null)
    .sort((a, b) => (b.temperature_c ?? 0) - (a.temperature_c ?? 0))[0];
  const facts: { label: string; value: ReactNode }[] = [
    { label: "Registered OLTs", value: nf.format(olts.length) },
    // olt_by_status dihitung dari OLT aktif saja, jadi labelnya "OLT aktif".
    { label: "Active OLTs", value: nf.format(sum(d.olt_by_status)) },
    { label: "Connected OLTs", value: nf.format(online) },
    {
      /* Hitungannya semua OLT tidak online (offline dan
         unreachable adalah dua status berbeda di lencana OLT
         daftar sebelahnya), jadi labelnya menyebut tidak
         terhubung, bukan mengaku semuanya unreachable
         (putaran 264). */
      label: "OLTs not connected",
      // Angka tetap mono dari dd, nama OLT sans seperti nama OLT di
      // permukaan lain (nama bukan kode).
      value: gagal.length === 0 ? "0" : (
        /* Nama senama berhost seperti Daftar OLT (putaran 318):
           daftar nama polos mengaku dua OLT senama sebagai satu
           nama yang disebut dua kali tanpa pembeda. */
        <span className="text-down">{nf.format(gagal.length)} <span className="font-sans font-normal">({gagal.map((o) => oltOptionLabel(olts, o)).join(", ")})</span></span>
      ),
    },
    { label: "ONUs with unknown status", value: nf.format(unknown) },
    {
      /* Label menyebut cakupannya (putaran 316): hitungan
         hanya OLT aktif terhubung, jadi "Highest temperature"
         polos mengaku tertinggi armada padahal bacaan
         terakhir OLT putus sengaja tidak ikut. */
      label: "Highest temperature (connected OLTs)",
      value: hottest && hottest.temperature_c != null ? (
        <><TempValue value={hottest.temperature_c} /> <span className="font-sans font-normal">({oltOptionLabel(olts, hottest)})</span></>
      ) : readOrUnknown("—"),
    },
  ];
  return (
    <Card>
      <SectionHead icon={<Info size={16} />} title="Network Summary" />
      {/* Garis rambut antar fakta, ritme yang sama dengan daftar
          Perlu perhatian dan Daftar OLT di kartu sebelah: tanpa
          pemisah, sembilan baris label/nilai terbaca satu blok
          rapat dan angka kanan sulit ditelusuri ke labelnya. */}
      {/* Baris fakta py-3.5 (pitch 46px: bantalan 28px + teks
          text-sm lh18): py-2.5 lama menjadikan daftar ini yang
          paling rapat di Dashboard, di bawah ritme baris Perlu
          perhatian dan Daftar OLT (py-4) di kartu sebelahnya
          (putaran 136). */}
      <dl className={divideList}>
        {facts.map((f) => (
          <div key={f.label} className={factRow}>
            <dt className="text-muted">{f.label}</dt>
            <dd className={`text-right ${monoStrong} break-words text-ink`}>{f.value}</dd>
          </div>
        ))}
      </dl>
      <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-line/60 pt-4">
        <span className={mutedText}>
          Unconfigured <span className={`${monoStrong} text-ink`}>{nf.format(d.unconfigured)}</span>
          {d.unconfigured > 0 ? " waiting for authorization" : ", queue is empty"}
        </span>
        {/* Tautan ini hanya membuka halaman Unconfigured, pindainya
            sendiri berjalan dari tombol Pindai ulang di sana: label
            menyebut tujuannya, bukan menjanjikan pindai yang tidak
            terjadi saat diklik. Nama aksesibel memuat teks terlihat
            "View Unconfigured" plus hitungan antrean di sebelahnya
            (putaran 351): "Open Unconfigured to scan..." lama tidak
            memuat teks terlihatnya dan menjanjikan pindai yang
            komentar ini sendiri larang. */}
        <Link to="/unconfigured" aria-label={d.unconfigured > 0 ? `View Unconfigured: ${nf.format(d.unconfigured)} unconfigured ${pluralUnit("ONU", d.unconfigured)} waiting for authorization` : "View Unconfigured: queue is empty"} className={buttonClass("secondary", "sm")}>
          <MagnifyingGlass size={14} aria-hidden /> View Unconfigured
        </Link>
      </div>
      <p className={`mt-4 ${mutedText}`}>Per-OLT details, including PON ports, are on the OLT Detail page.</p>
    </Card>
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

/** Aktivitas terbaru: 10 log terakhir, tiap baris link ke Logs (difilter
 *  serial ONU bila ada). Judul baris adalah judul aksi yang sama dengan
 *  halaman Log (actionTitle bersama), bukan label kategori: kategori
 *  "Layanan dan data" tidak memberi tahu aksi apa yang terjadi. Tile ikon
 *  tetap per kategori, dot tetap status sukses/gagal. */
function ActivityFeed({ items, truncated, olts }: { items: Dash["recent_activity"]; truncated?: boolean; olts: OltRow[] }) {
  /* Ikon kosong mengikuti ikon kepala bagiannya (Clock), satu
     bahasa dengan kosong Perlu perhatian dan Daftar OLT di
     halaman yang sama: kosong tanpa ikon ini satu-satunya
     keadaan kosong Dashboard yang tampil polos (putaran 146). */
  if (items.length === 0) return <EmptyState icon={<Clock size={22} aria-hidden />} message="No activity recorded yet." />;
  // Aktivitas identik berurutan (mis. login berulang dari sesi yang sama)
  // digabung jadi satu baris berpenanda jumlah, supaya daftar tidak
  // dipenuhi baris yang sama persis dan aktivitas lain tetap terlihat.
  // Waktu yang tampil adalah yang terbaru dari kelompoknya.
  const grouped: { item: Dash["recent_activity"][number]; count: number }[] = [];
  for (const l of items) {
    const prev = grouped[grouped.length - 1];
    if (prev && prev.item.action === l.action && prev.item.username === l.username
        && prev.item.success === l.success && prev.item.onu_serial === l.onu_serial
        && prev.item.olt_id === l.olt_id && prev.item.olt_name === l.olt_name) {
      prev.count += 1;
    } else {
      grouped.push({ item: l, count: 1 });
    }
  }
  return (
    /* Satu kelompok aktivitas mengisi lebar penuh: grid dua
       kolom lama menyisakan separuh kartu kosong yang terbaca
       seperti daftar terpotong (putaran 284). */
    <ul className={`mt-4 grid gap-4 ${grouped.length > 1 ? "sm:grid-cols-2" : ""}`}>
      {grouped.map(({ item: l, count }, gi) => {
        /* Identitas aktivitas dinilai hasil trim seperti Logs
           (putaran 628, diterapkan di Dashboard putaran 631):
           username kosong/spasi-saja adalah aktor tak tercatat
           (unknown user), bukan system (itu hanya username null)
           dan bukan segmen kosong; serial spasi-saja bukan
           sasaran, jadi tidak membuka segmen kosong atau tautan
           Logs tersaring spasi. Nama OLT kosong/spasi-saja dengan
           olt_id dikenal tetap sasaran: labelnya jatuh ke host
           atau "OLT #id" lewat oltLabelById, sama seperti Logs
           putaran 644; tanpa id dan tanpa nama barulah segmen
           OLT tidak dibuka (putaran 645). */
        const username = l.username?.trim();
        const serial = l.onu_serial?.trim();
        const oltName = l.olt_name?.trim();
        const oltLabel = l.olt_id != null || oltName
          ? oltLabelById(olts, l.olt_id, oltName ?? "") : "";
        const tile = ACTIVITY_TILES[l.category.trim().toLowerCase()] ?? { icon: Info, tint: "idle" as KpiTint };
        const TileIcon = tile.icon;
        return (
          /* Kelompok ganjil di atas satu: ubin terakhir mengisi
             dua kolom seperti ubin No reading Rx di halaman yang
             sama, bukan separuh baris dengan separuh kanan kosong
             yang terbaca daftar terpotong (tangkapan putaran 416:
             lima kelompok, ubin terakhir separuh lebar kartu).
             Satu kelompok tetap satu kolom penuh dari grid di
             atas, jadi col-span hanya untuk ganjil di atas satu. */
          <li key={l.id} className={grouped.length > 1 && grouped.length % 2 === 1 && gi === grouped.length - 1 ? "sm:col-span-2" : undefined}>
            <Link
              to={serial ? `/logs?q=${encodeURIComponent(serial)}` : "/logs"}
              /* transition (semua properti) + umpan tekan ubin
                 klikabel setoken ubin signal di atasnya: latar
                 subtle saat ditekan (latar fokusnya sudah ada,
                 latar tekannya satu-satunya yang hilang) dan
                 scale 0.99 (putaran 194). */
              className={`flex h-full items-center gap-3 rounded-lg border border-line/60 bg-sunken p-5 text-sm ${hoverTransition} hover:border-line-strong focus-visible:border-line-strong focus-visible:bg-subtle motion-reduce:transition-none active:bg-subtle active:scale-[0.99]`}
            >
              <IconTile icon={<TileIcon size={16} />} tint={tile.tint} size="sm" />
              <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                {/* Judul aksi baris pertama seperti kartu Logs:
                    username sebaris lama merebut lebar judul
                    sampai judul terpotong dua baris, padahal aksi
                    adalah informasi utama baris ini. Identitas
                    (pengguna, serial, OLT) menjadi baris meta di
                    bawahnya (putaran 124). */}
                <span className="flex min-w-0 items-start gap-1.5">
                  <span className={`mt-[7px] size-1.5 shrink-0 rounded-full ${l.success ? "bg-up" : "bg-down"}`} aria-hidden />
                  {/* Hasil hanya terbaca dari warna titik: judul aksi
                      gagal dan sukses sama persis (kecuali login),
                      jadi pembaca layar dan mata yang tidak membedakan
                      warna tidak tahu baris ini gagal. Awalan sr-only
                      menyebut hasilnya, pola pill Hasil di Logs. */}
                  <span className="sr-only">{l.success ? "Succeeded: " : "Failed: "}</span>
                  {/* Judul aksi membungkus utuh tanpa clamp (putaran 212):
                      clamp 2 baris + title lama menyembunyikan ekor judul
                      panjang di ubin sempit dari sentuh dan keyboard. */}
                  <span className={`min-w-0 flex-1 ${strongBreak} text-ink`}>{actionTitle(l.action, l.success)}</span>
                  {count > 1 && (
                    /* Kelompok terakhir jendela terpotong bisa berlanjut
                       di luar jendela: hitungannya batas bawah, ditandai
                       + supaya tidak mengaku jumlah persis (putaran 323). */
                    <InfoTag mono>×{nf.format(count)}{truncated && gi === grouped.length - 1 ? "+" : ""}<span className="sr-only">{truncated && gi === grouped.length - 1 ? " or more times" : " times"}</span></InfoTag>
                  )}
                </span>
                {/* Serial Number mono utuh, nama OLT sans, pemisah @
                    tidak dibunyikan: teks lepas bermono penuh lama
                    ikut memono-kan nama OLT dan mematahkan serial
                    di tengah token lewat break-all (putaran 88).
                    MetaSegments bersama (putaran 152): pemisah "·"
                    tulisan tangan lama adalah item flex sendiri
                    sehingga bisa membuka baris bungkus sebagai
                    pemisah yatim di ubin sempit; segmen bersama
                    menempelkan pemisah di akhir segmen sebelumnya.
                    Serial dan OLT satu segmen berpemisah @ yang
                    menempel ke serial lewat nbsp, jadi @ tidak
                    membuka baris dari nama OLT-nya. */}
                <span className={mutedTextXs}>
                  {/* Nama OLT senama berhost dari olt_id baris log
                      (putaran 318): nama polos payload tidak
                      membedakan dua OLT senama, padahal daftar
                      OLT dashboard yang sama memuat hostnya. */}
                  <MetaSegments segments={[
                    username ? <span className={monoBreak}>{username}</span> : l.username == null ? "system" : "unknown user",
                    ...(serial ? [<><span className={monoBreak}>{serial}</span>{oltLabel && <><span aria-hidden>{"\u00A0@ "}</span><span className="break-words">{oltLabel}</span></>}</>] : []),
                    ...(!serial && oltLabel ? [<span className="break-words">OLT {oltLabel}</span>] : []),
                  ]} />
                </span>
              </span>
              {/* Waktu persis terlihat dengan relatif di bawahnya,
                  pola dua baris Logs: relatif saja tidak memberi tahu
                  kapan persisnya aktivitas terjadi, dan title hover
                  tidak terjangkau sentuhan. */}
              <span className="flex shrink-0 flex-col items-end gap-0.5 font-mono-num text-xs">
                <span className="text-ink">{fmtTimeDay(l.created_at)}</span>
                <span className="text-muted">{fmtAgo(l.created_at)}</span>
              </span>
              {/* Tujuan ubin disebut sr-only (putaran 349): isi ubin
                  saja tidak menyebut Logs, dan ubin berserial
                  membuka Logs tersaring cari serial itu, bukan
                  detail log ini. */}
              <span className="sr-only">{serial ? `Open logs matching ${serial}` : "Open in Logs"}</span>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

/** Skeleton berbentuk Dashboard (distribusi signal, KPI, grid dua kolom, aktivitas),
 *  bg-sunken, tanpa shimmer/animasi looping. */
function DashboardSkeleton() {
  return (
    <div className={sectionStack} aria-busy>
      {/* Status memuat hanya untuk pembaca layar: baris teks
          terlihat lama tidak punya padanan di halaman terisi,
          jadi seluruh isi melompat naik sekitar 40px (baris
          teks + gap-6) saat data tiba (putaran 124). */}
      <p className="sr-only" role="status">Fetching data from OLTs…</p>
      {/* Banner LOS dicerminkan: di produksi hampir selalu ada
          LOS aktif (31 pada tangkapan sebelum putaran 160),
          jadi tanpa cermin ini seluruh isi melompat turun
          setinggi banner (66px desktop, sekitar 142px
          mobile) saat data tiba. Struktur flex membungkusnya
          ditiru supaya tinggi dihitung dari pembungkusan
          yang sama: bar keterangan selebar teks aslinya,
          dua baris di mobile, tombol penuh di bawah sm
          (putaran 160). Bar judul h-5 setinggi baris teks
          semibold aslinya (lh20): h-6 lama membuat baris
          pertama cermin mobile 4px lebih tinggi dari banner
          aslinya (putaran 184). */}
      <div className={`${wrapCenterRow} rounded-xl border border-line px-4 py-3 sm:px-5`} aria-hidden>
        <div className="size-[18px] shrink-0 rounded-sm bg-sunken" />
        <div className="h-5 w-28 bg-sunken" />
        <div className="h-[18px] w-[430px] max-w-full bg-sunken max-sm:h-9" />
        <div className="ml-auto h-10 w-24 bg-sunken max-lg:h-11 max-sm:ml-0 max-sm:w-full" />
      </div>
      <div className={cardShellShadow} aria-hidden>
        {/* h-6 mencerminkan SectionHead asli (tile ikon 24px):
            h-5 lama membuat seluruh isi kartu bergeser 4px saat
            data tiba (putaran 118). */}
        <div className="h-6 w-44 bg-sunken" />
        {/* Meta hitungan SignalCard mengambil baris penuh di
            bawah sm (rightClassName max-sm:basis-full), jadi
            kepala aslinya 54px di mobile (judul 24 + celah
            bungkus gap-y-3 12 + meta text-sm lh18) berbanding
            bar judul skeleton 24px: kartu skeleton terukur
            500px berbanding asli 530px di semua lebar
            340-639px dan seluruh isi di bawahnya melompat
            turun 30px saat data tiba, sedangkan mulai sm
            meta sebaris judul dan kedua kartu sama persis
            (386px di 640px, 264px di 1600px). Bar meta
            khusus di bawah sm mencerminkan baris itu
            (putaran 566). */}
        <div className="mt-3 h-[18px] w-20 bg-sunken sm:hidden" />
        {/* mt-4 mencerminkan bar SignalCard asli (mt-4, judul ke
            isi 16px setoken dl Ringkasan network dan ubin di
            bawah bar ini; mt-5 lama satu-satunya judul ke isi
            20px di Dashboard, putaran 170). */}
        <div className="mt-4 h-[26px] rounded-md bg-sunken" />
        {/* Baris penanda sumbu SignalCard asli (mt-1 h-[22px])
            ikut dicerminkan: tanpa baris ini ubin di bawahnya
            melompat turun 26px saat data tiba (putaran 120). */}
        <div className="mt-1 h-[22px] bg-sunken" />
        <div className={signalGrid}>
          {Array.from({ length: 5 }, (_, i) => (
            /* Ubin bucket asli 106px (bantalan p-5 40 + angka
               22 + label 24 + rentang 18 (mt-0.5 + lh16) +
               border 2px): bantalan naik p-4 menjadi p-5
               setoken inset KpiCard (putaran 246, dipulihkan
               putaran 248 sesudah terjemahan 344c268
               mengembalikannya ke p-4), skeleton naik 98px
               menjadi 106px mengikuti ubin aslinya. */
            <div key={i} className={`h-[106px] rounded-lg bg-sunken ${i === 4 ? "col-span-2 lg:col-span-1" : ""}`} />
          ))}
        </div>
      </div>
      {/* Bantalan kartu skeleton KPI mencerminkan KpiCard asli
          (p-5 sm:p-6): p-5 polos lama membuat isi skeleton
          bergeser 4px di sm ke atas saat kartu asli tiba
          (putaran 110). */}
      <div className={kpiGrid4Rata}>
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className={cardShellShadow}>
            {/* Baris label setinggi tile ikon KpiCard asli 32px,
                angka mt-3 setinggi text-xl/text-kpi, konteks
                dua baris (kartu Tidak online): bar h-4/h-9 lama
                membuat baris KPI menyusut sekitar 28px di
                desktop saat data tiba (putaran 120). */}
            <div className="h-8 bg-sunken" />
            <div className="mt-3 h-[22px] bg-sunken sm:h-[30px]" />
            {/* Celah antar baris konteks 2px (gap-0.5 baris
                segmen KpiCard): mt-1 lama membuat blok konteks
                skeleton 2px lebih tinggi dari kartu aslinya
                (putaran 156). */}
            <div className="mt-3 h-4 bg-sunken" />
            <div className="mt-0.5 h-4 bg-sunken" />
          </div>
        ))}
      </div>
      {/* Cermin tata letak baru: daftar OLT satu baris selebar
          halaman, lalu perhatian + ringkasan, lalu aktivitas. */}
      <div className={cardShellShadow} aria-hidden>
        <div className={skeletonTitleLg} />
        <div className="mt-4 grid gap-4 sm:grid-cols-2 xl:grid-cols-3 2xl:grid-cols-4">
          {Array.from({ length: 6 }, (_, i) => (
            <div key={i} className="h-[134px] rounded-xl bg-sunken" />
          ))}
        </div>
      </div>
      <div className="grid items-start gap-6 lg:grid-cols-3">
        <div className={`${cardShellShadow} lg:col-span-2`} aria-hidden>
          <div className={skeletonTitleLg} />
          <div className={divideList}>
            {Array.from({ length: 8 }, (_, i) => (
              <div key={i} className={`bg-sunken ${i === 0 ? "h-[72px] max-sm:h-[124px]" : "h-[73px] max-sm:h-[125px]"}`} />
            ))}
          </div>
          <div className="mt-4 h-[54px] bg-sunken sm:h-9 2xl:h-[18px]" />
        </div>
        <div className={cardShellShadow} aria-hidden>
          <div className={skeletonTitleLg} />
          <div className={divideList}>
            {Array.from({ length: 6 }, (_, i) => (
              <div key={i} className={`bg-sunken ${i === 0 ? "h-[46px]" : "h-[47px]"}`} />
            ))}
          </div>
          <div className="mt-4 border-t border-line/60 pt-4">
            <div className="h-[74px] bg-sunken min-[470px]:h-11 lg:h-[70px] 2xl:h-10" />
          </div>
          <div className="mt-4 h-10 bg-sunken lg:h-[60px] xl:h-10 2xl:h-5" />
        </div>
      </div>
      <div className={cardShellShadow} aria-hidden>
        <div className={skeletonTitleLg} />
        <div className="mt-4 grid gap-4 sm:grid-cols-2">
          {Array.from({ length: 6 }, (_, i) => (
            <div key={i} className="h-[78px] rounded-lg bg-sunken" />
          ))}
        </div>
      </div>
    </div>
  );
}

/** Snapshot angka KPI + signal untuk mendeteksi sel yang berubah di auto-refresh. */
function dashboardSnapshot(d: Dash): Record<string, number> {
  const sig = normalizedCounts(d.onu_by_signal);
  return {
    ...dashboardTotals(d),
    good: sig.good ?? 0,
    fair: sig.fair ?? 0,
    weak: sig.weak ?? 0,
    critical: sig.critical ?? 0,
    sigLos: sig.los ?? 0,
  };
}

export function Dashboard() {
  const { isManager } = useAuth();
  const q = useQuery({ queryKey: ["dashboard"], queryFn: () => api<Dash>("/api/dashboard"), refetchInterval: 60_000 });
  // Sel yang berubah: dibandingkan dengan snapshot sebelumnya, ditandai 2 detik
  // lalu dibersihkan (timer, bukan loop). Muat pertama tidak ditandai (prev null).
  const prevRef = useRef<Record<string, number> | null>(null);
  const [changed, setChanged] = useState<ReadonlySet<string>>(new Set());
  // Bucket signal yang sedang di-hover (interaksi silang SignalCard).
  const [signalHover, setSignalHover] = useState<string | null>(null);
  const updatedLabel = q.dataUpdatedAt ? fmtTimeDay(new Date(q.dataUpdatedAt).toISOString()) : "—";
  const pollLabel = q.data?.last_poll_at ? fmtTimeDay(q.data.last_poll_at) : "—";
  // OLT aktif yang status poll terakhirnya bukan online, untuk banner
  // "sebagian gagal": OLT nonaktif tidak gagal sinkron, sinkronnya
  // memang dimatikan (putaran 266).
  const oltsGagal = (q.data?.olts ?? []).filter((o) => !oltStatusIs(o.status, "online") && o.is_active);
  const losCount = normalizedCounts(q.data?.onu_by_status).los ?? 0;
  /* Try Again yang berhasil melepas banner basi atau kartu galat
     dari DOM bersama tombol yang sedang terfokus, jadi fokus
     jatuh ke body dan pengguna keyboard kehilangan tempatnya
     tepat saat datanya pulih (terbukti live desktop dan mobile
     dengan respons dashboard digagalkan lalu dipulihkan di
     browser uji: activeElement BODY di kedua jalur). Fokus
     pindah ke tombol Update judul halaman, kontrol penyegaran
     yang sama yang tersisa; Try Again yang gagal lagi tidak
     disentuh, pemulihan fokus sibuk Button mengembalikannya ke
     tombol Try Again yang masih tampil. Ditunda satu frame:
     tombol Update masih sibuk (disabled) pada render yang sama
     dengan hilangnya banner (putaran 494). */
  const retryDashboard = async () => {
    const r = await q.refetch();
    if (!r.isError) requestAnimationFrame(() => document.getElementById("dashboard-update")?.focus());
  };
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
      {/* Judul berikon House seperti ikon navigasinya, satu
          pola dengan judul Unconfigured, Configured, dan Logs:
          tanpa ikon judul Dashboard mulai 34px lebih kiri dan
          pembungkus tracking-display lama memberinya
          letter-spacing yang tidak dimiliki judul lain. */}
        {/* Selama muatan pertama meta tampil sebagai bar skeleton,
            bukan "Diperbarui —": strip adalah penanda nilai tidak
            diketahui, padahal waktunya sedang dimuat (pola
            CountPill dan StatCard). Galat tanpa data tetap strip.
            Bar mencerminkan meta aslinya (putaran 186): dua
            segmen bertumpuk di mobile (dua baris lh18 = 36px)
            dan sebaris mulai sm, setinggi text-sm lh18. Bar
            h-4 sebaris lama membuat kepala mobile 20px lebih
            pendek dan desktop 2px lebih pendek dari meta
            aslinya sehingga isi melompat saat data tiba.
            Strip meta galat tanpa data lewat readOrUnknown
            (putaran 210): strip polos lama terbaca strip tanpa
            makna, salinan sr-only-nya menyebut belum terbaca
            seperti strip metrik Daftar OLT di halaman ini. */}
        <PageTitle title="Dashboard" icon={<House size={16} />} meta={q.isPending ? (
          <span className="flex flex-col gap-x-2 sm:flex-row sm:items-center">
            <span aria-hidden className="h-[18px] w-32 rounded-sm bg-sunken" />
            <span aria-hidden className="h-[18px] w-44 rounded-sm bg-sunken" />
            <span className="sr-only">Loading Dashboard data</span>
          </span>
        ) : <><span className="block whitespace-nowrap sm:inline">Updated <span className="font-mono-num">{readOrUnknown(updatedLabel)}</span></span>{/* nbsp sebelum titik: spasi biasa membiarkan "·" membuka baris bungkus di lebar sm sempit (putaran 152) */}<span aria-hidden className="hidden sm:inline">{"\u00A0· "}</span><span className="block whitespace-nowrap sm:inline">Last OLT sync <span className="font-mono-num">{readOrUnknown(pollLabel)}</span></span></>}>
          {/* busy (spinner + aria-busy), bukan disabled diam: penyegaran
              berkala 60 detik juga melewati keadaan ini, jadi operator
              melihat tombolnya sedang bekerja, bukan mati tanpa sebab. */}
          {/* Aksi utama judul selebar baris di bawah lg, pola
              Rescan Unconfigured dan View LOS banner di halaman
              ini: tombol 98px lama menyisakan ruang kosong
              selebar meta bertumpuk di atasnya pada mobile
              (putaran 445). Batas lg mengikuti tumpukan
              PageTitle, bukan md Rescan yang berbagi baris
              dengan kapsul hitungan. */}
          <Button id="dashboard-update" variant="fiber" className="max-lg:basis-full" onClick={() => q.refetch()} busy={q.isFetching} aria-label="Update Dashboard data">
            {/* Ikon 14px setoken ikon tombol md lain (Plus tombol
                tambah, Copy Salin, ArrowClockwise tombol sinkron
                Detail OLT) dan pemutar sibuk Button 14px: ikon
                16px lama satu-satunya ikon tombol di rute fokus
                yang lebih besar, dan label bergeser 2px saat
                pemutar 14px menggantikannya selagi sibuk
                (putaran 224). */}
            <ArrowClockwise size={14} aria-hidden /> Update
          </Button>
        </PageTitle>
      {q.isPending ? (
        <DashboardSkeleton />
      ) : !q.data ? (
        <ErrorState page message={`Failed to load Dashboard: ${q.error?.message ?? ""}`} onRetry={retryDashboard} retryBusy={q.isFetching} />
      ) : (
        <div className={sectionStack}>
          {/* mb-0: tumpukan flex gap-6 Dashboard sudah memberi jarak
              24px; mb-4 bawaan banner membuatnya 40px (putaran 111). */}
          {q.isError && <StaleBanner className="mb-0" onRetry={retryDashboard} busy={q.isFetching} />}
          {losCount > 0 && <LosBanner los={losCount} scope={scopeSuffix(q.data, "&")} />}
          {oltsGagal.length > 0 && (
            /* Keadaan persisten hasil muatan, bukan kegagalan aksi
               operator: role status seperti banner batas ekspor
               Configured, bukan alert bawaan yang menyela pembaca
               layar tiap halaman dimuat (putaran 333). */
            <NoticeBanner tone="warn" role="status" flex className="entrance">
              {/* Banner cukup jumlah dan akibatnya: nama OLT yang
                  gagal sudah disebut Perlu perhatian dan
                  Ringkasan network di halaman yang sama, jadi
                  daftar nama ketiga di sini hanya memakan ruang
                  napas (putaran 124). */}
              <p>
                <span className="font-mono-num">{nf.format(oltsGagal.length)}</span> of <span className="font-mono-num">{nf.format(q.data.olts.filter((o) => o.is_active).length)}</span> active {pluralUnit("OLT", q.data.olts.filter((o) => o.is_active).length)} failed to sync. The data below may be outdated.
              </p>
            </NoticeBanner>
          )}
          <SignalCard d={q.data} changed={changed} hovered={signalHover} onHover={setSignalHover} />
          <KpiGrid d={q.data} changed={changed} />
          {/* Daftar OLT satu baris selebar halaman, kartunya
              berjajar dan membungkus sendiri: kolom kanan-kiri
              lama jadi jelek setiap jumlah OLT berubah, satu
              sisi jauh lebih panjang dan sisi lain kosong
              (perintah pemilik 2026-12-15). */}
          <OltList olts={q.data.olts} isManager={isManager} />
          <div className="grid items-start gap-6 lg:grid-cols-3">
            <div className="lg:col-span-2">
              <AttentionCard d={q.data} />
            </div>
            <NetworkSummary d={q.data} />
          </div>
          <Card>
            <SectionHead icon={<Clock size={16} />} tint="fiber" title="Recent Activity"
              right={<Link to="/logs" aria-label="View all activity in Logs" className={headLink}>View all</Link>} />
            <ActivityFeed items={q.data.recent_activity} truncated={q.data.recent_activity_truncated} olts={q.data.olts} />
          </Card>
        </div>
      )}
    </>
  );
}
