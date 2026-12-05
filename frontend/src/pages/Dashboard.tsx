/** Dashboard: ringkasan agregat semua OLT (tanpa pemilih OLT, detail per
 *  OLT ada di halaman Detail OLT). Tata letak mengikuti prototipe:
 *  banner LOS ramping, Distribusi sinyal Rx selebar penuh, 4 kartu KPI
 *  (Total ONU, Online, LOS, Tidak online), grid dua kolom berisi Perlu
 *  perhatian di kiri dan Daftar OLT + Ringkasan jaringan di kanan,
 *  lalu Aktivitas terbaru.
 *  Semua angka berasal dari satu query /api/dashboard yang sama seperti
 *  sebelumnya; tidak ada data atau perilaku yang berubah, hanya
 *  presentasinya disusun ulang. Jarak antar kartu KPI 16px (gap-4),
 *  jarak antar bagian 20px (gap-5). */
import {
  ArrowClockwise, Broadcast, Clock, Globe, GlobeX, Info, Key, LinkBreak,
  MagnifyingGlass, Plug, Pulse, Question, SignIn, Trash, User, Users, Warning, Wrench,
} from "@phosphor-icons/react";
import type { Icon } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { ErrorState, PageTitle, RX_BUCKETS, StaleBanner, dropWhen, fmt1, fmtAgo, fmtPct, fmtTemp, fmtTimeDay, nf, onuDisplayName, ponLabel, validRxDbm, vendorLabel } from "../components/data";
import { Button, buttonClass } from "../components/ui/button";
import { Card } from "../components/ui/Card";
import { IconTile, KpiCard, SectionHead } from "../components/ui/KpiCard";
import type { KpiTint } from "../components/ui/KpiCard";
import { InfoTag, StatusBadge, TonePill } from "../components/ui/StatusBadge";
import { EmptyState } from "../components/ui/EmptyState";
import { api, type Dashboard as Dash, type OltRow } from "../lib/api";
import { useAuth } from "../lib/auth";
import { actionTitle } from "../lib/actionTitles";

const sum = (r: Record<string, number>) => Object.values(r).reduce((a, b) => a + b, 0);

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
function LosBanner({ los }: { los: number }) {
  return (
    <div role="alert" className="entrance flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-down/30 bg-down/10 px-4 py-3 sm:px-5">
      <Warning size={18} className="shrink-0 text-down" aria-hidden />
      <p className="font-semibold text-down">
        <span className="font-mono-num">{nf.format(los)}</span> LOS aktif
      </p>
      <p className="text-sm text-muted">Kabel fiber putus terdeteksi, periksa jalur fiber pelanggan terkait.</p>
      <Link to="/configured?status=los" className={`${buttonClass("secondary", "sm")} ml-auto max-sm:ml-0 max-sm:w-full`}>
        Lihat LOS
      </Link>
    </div>
  );
}

/** 4 kartu KPI prototipe: Total ONU, Online, LOS, Tidak online.
 *  Angka memakai CountUp; tint latar 2 detik saat auto-refresh mengubah
 *  angka diteruskan lewat prop `changed` seperti sebelumnya. */
function KpiGrid({ d, changed }: { d: Dash; changed: ReadonlySet<string> }) {
  const onu = d.onu_by_status;
  const total = sum(onu);
  const online = onu.online ?? 0;
  const los = onu.los ?? 0;
  // "Tidak online" = total - online, termasuk unknown. Link-nya memakai
  // SEMUA status itu (filter status backend menerima list) supaya daftar
  // yang terbuka sama persis dengan angka kartu.
  const notOnline = total - online;
  const notOnlineQuery = ["offline", "los", "dying_gasp", "power_off", "unknown"]
    .map((s) => `status=${s}`).join("&");
  const dyingGasp = onu.dying_gasp ?? 0;
  const powerOff = onu.power_off ?? 0;
  const down = onu.offline ?? 0;
  const unknown = onu.unknown ?? 0;
  const onlinePct = total > 0 ? (online / total) * 100 : 0;
  const pctLabel = fmt1(onlinePct);
  /* Segmen rincian Tidak online: hanya yang tidak nol, jumlahnya sama
     dengan angka kartu (LOS ikut karena angka kartu mencakupnya).
     Dying Gasp dan PowerDown terpisah mengikuti label status per ONU,
     bukan digabung satu nama yang menyembunyikan komposisi saat salah
     satunya nol. */
  const notOnlineSegs = [
    ...(dyingGasp > 0 ? [{ n: dyingGasp, label: "Dying Gasp" }] : []),
    ...(powerOff > 0 ? [{ n: powerOff, label: "PowerDown" }] : []),
    ...(down > 0 ? [{ n: down, label: "Down" }] : []),
    ...(los > 0 ? [{ n: los, label: "LOS" }] : []),
    ...(unknown > 0 ? [{ n: unknown, label: "belum diketahui" }] : []),
  ];
  /* Dua baris seimbang bila segmen lebih dari dua (baris pertama
     ceil(n/2)): bungkus bebas lama menyisakan "· 1 belum diketahui"
     yatim di baris kedua dengan pemisah menggantung di awal baris. */
  const notOnlineRows = notOnlineSegs.length <= 2
    ? [notOnlineSegs]
    : [notOnlineSegs.slice(0, Math.ceil(notOnlineSegs.length / 2)), notOnlineSegs.slice(Math.ceil(notOnlineSegs.length / 2))];
  const oltOnline = d.olts.filter((o) => o.status === "online").length;
  return (
    <div className="stagger grid grid-cols-2 gap-4 tracking-display lg:grid-cols-4">
      <KpiCard label="Total ONU" value={<CountUp value={total} />}
        context={<><span className="font-mono-num">{nf.format(d.olts.length)}</span> OLT · <span className="font-mono-num">{nf.format(oltOnline)}</span> terhubung</>}
        icon={<Users size={20} />} tint="fiber" to="/configured" changed={changed.has("total")} />
      <KpiCard label="Online" value={<CountUp value={online} />}
        context={total > 0
          ? <><span className="font-mono-num font-semibold text-ink">{pctLabel}%</span> dari total</>
          : "belum ada ONU"}
        icon={<Globe size={20} />} tint="up" to="/configured?status=online" changed={changed.has("online")} />
      <KpiCard label="LOS"
        value={<span className={los > 0 ? "text-down" : undefined}><CountUp value={los} /></span>}
        context={los > 0 ? "kabel fiber putus" : "tidak ada LOS"}
        icon={<LinkBreak size={20} />} tint="down" to="/configured?status=los" changed={changed.has("los")} />
      <KpiCard label="Tidak online" value={<CountUp value={notOnline} />}
        context={notOnline === 0 ? "semua ONU online" : (
          /* Pemisah hanya di antara segmen satu baris, tidak pernah
             membuka baris; frasa segmen dijaga utuh (nowrap). */
          <span className="flex flex-col gap-0.5">
            {notOnlineRows.map((row, ri) => (
              <span key={ri} className="flex flex-wrap items-center gap-x-1.5">
                {row.map((s, i) => (
                  <span key={s.label} className="flex items-center gap-x-1.5">
                    {i > 0 && <span aria-hidden>·</span>}
                    <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(s.n)}</span> {s.label}</span>
                  </span>
                ))}
              </span>
            ))}
          </span>
        )}
        icon={<Plug size={20} />} tint="idle" to={`/configured?${notOnlineQuery}`} changed={changed.has("notOnline")} />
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
  why: string;
  chip: string;
  to: string;
  action: string;
};

const ATTN_KIND: Record<string, { icon: Icon; tint: KpiTint; label: string }> = {
  los: { icon: LinkBreak, tint: "down", label: "LOS" },
  critical: { icon: Warning, tint: "down", label: "Rx kritis" },
  weak: { icon: Warning, tint: "warn", label: "Rx lemah" },
  powerdown: { icon: Plug, tint: "warn", label: "PowerDown" },
  down: { icon: GlobeX, tint: "idle", label: "Down" },
};

function buildAttention(d: Dash): AttnItem[] {
  const onu = d.onu_by_status;
  const unknown = onu.unknown ?? 0;
  const items: AttnItem[] = [];
  // "sejak HH.MM" untuk baris putus: bertanggal bila bukan hari ini,
  // memakai dropWhen bersama (Asia/Jakarta) dari last_down_at endpoint
  // dashboard. Cap tidak sah tidak menghasilkan teks sejak.
  const since = (iso: string | null | undefined) => {
    if (!iso || !Number.isFinite(Date.parse(iso))) return "";
    return ` sejak ${dropWhen(iso)}`;
  };
  for (const a of d.attention ?? []) {
    // Jenis tak dikenal tidak dikarang menjadi Down: label jujurnya
    // Belum diketahui dengan ikon tanya dan tint netral.
    const meta = ATTN_KIND[a.kind] ?? { icon: Question, tint: "idle" as KpiTint, label: "Belum diketahui" };
    const rxVal = a.rx_power_dbm === null ? null : Number(a.rx_power_dbm);
    const rx = validRxDbm(rxVal) ? ` · Rx ${fmt1(rxVal)} dBm` : "";
    const down = a.kind === "los" || a.kind === "powerdown" || a.kind === "down";
    // Jenis powerdown menggabungkan dying_gasp dan power_off di backend;
    // label baris mengikuti status ONU-nya supaya sama dengan pill di
    // Detail ONU (Dying Gasp untuk dying_gasp, PowerDown untuk power_off).
    const kindLabel = a.kind === "powerdown" && a.status === "dying_gasp" ? "Dying Gasp" : meta.label;
    // ONU nonaktif admin terbaca Nonaktif seperti di daftar ONU lain;
    // jenis masalah perangkatnya tetap disebut dalam kurung.
    const disabled = a.admin_state === "disabled";
    const label = disabled ? `Nonaktif (${kindLabel})` : kindLabel;
    items.push({
      key: `onu-${a.onu_id}`, icon: meta.icon, tint: disabled ? "idle" : meta.tint,
      // Payload perhatian hanya membawa customer_name (tanpa nama
      // perangkat): judul jatuh ke nomor seri lewat helper bersama.
      title: onuDisplayName(a),
      why: `${label} · ${a.olt_name} PON ${ponLabel(a.slot, a.port)}${rx}${down ? since(a.last_down_at) : ""}`,
      chip: a.serial_number, to: `/onu/${a.onu_id}`, action: "Detail",
    });
  }
  for (const o of d.olts.filter((x) => x.status !== "online")) {
    items.push({
      key: `olt-${o.id}`, icon: Broadcast, tint: "down", title: o.name,
      why: "OLT gagal disinkronkan, data ONU di bawahnya mungkin kedaluwarsa.",
      chip: o.status === "unreachable" ? "Tak terjangkau" : "Offline",
      to: `/olt/${o.id}`, action: "Detail",
    });
  }
  if (unknown > 0) {
    items.push({
      key: "unknown", icon: Question, tint: "idle", title: "Belum diketahui",
      why: "Status belum terbaca, biasanya karena OLT tidak terjangkau.",
      chip: `${nf.format(unknown)} ONU`, to: "/configured?status=unknown", action: "Lihat",
    });
  }
  if (d.unconfigured > 0) {
    items.push({
      key: "unconfigured", icon: MagnifyingGlass, tint: "warn", title: "Unconfigured",
      why: "ONU baru terdeteksi menunggu otorisasi.",
      chip: `${nf.format(d.unconfigured)} ONU`, to: "/unconfigured", action: "Otorisasi",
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
  // (tidak online + sinyal lemah/kritis) bertabrakan dengan KPI Tidak
  // Online di halaman yang sama dan terbaca sebagai angka yang salah.
  const byKind = d.attention_by_kind ?? {};
  const downCount = (byKind.los ?? 0) + (byKind.down ?? 0) + (byKind.powerdown ?? 0);
  const signalCount = (byKind.weak ?? 0) + (byKind.critical ?? 0);
  const breakdown = [
    downCount > 0 ? `${nf.format(downCount)} tidak online` : "",
    signalCount > 0 ? `${nf.format(signalCount)} sinyal lemah atau kritis` : "",
  ].filter(Boolean).join(", ");
  return (
    <Card>
      <SectionHead icon={<Warning size={16} />} tint="down" title="Perlu perhatian"
        right={<>
          <span className="text-sm text-muted max-sm:hidden">dari semua OLT</span>
          <Link to="/configured" aria-label="Lihat semua ONU di Configured" className="-mx-1 -my-3 inline-flex items-center px-1 py-3 text-sm font-medium text-brand-text hover:underline">Lihat semua</Link>
        </>} />
      {items.length === 0 ? (
        <EmptyState icon={<Warning size={22} aria-hidden />} message="Tidak ada yang perlu perhatian. Semua ONU dalam keadaan baik." />
      ) : (
        <ul className="mt-2 divide-y divide-line/60">
          {items.map((x) => {
            const ItemIcon = x.icon;
            return (
              <li key={x.key} className="flex flex-wrap items-center gap-x-3.5 gap-y-2.5 py-3.5">
                <IconTile icon={<ItemIcon size={16} />} tint={x.tint} size="md" />
                <span className="min-w-0 flex-1 basis-44">
                  {/* Nama pelanggan bisa bergaris bawah tanpa spasi:
                      break-words supaya tidak meluber di mobile. */}
                  {/* Target sentuh judul diperluas lewat bantalan vertikal
                      yang diimbangi margin negatif: 44px di mobile
                      (py-3), 40px mulai lg (py-2.5) setoken kontrol sm;
                      tata letak baris tidak berubah, ketukan di tepi teks
                      tetap kena. */}
                  <Link to={x.to} className="-my-3 block py-3 font-semibold break-words text-ink hover:text-brand-text hover:underline lg:-my-2.5 lg:py-2.5">{x.title}</Link>
                  <span className="mt-0.5 block text-sm break-words text-muted">{x.why}</span>
                </span>
                {/* Di mobile kapsul + tombol turun ke baris kedua sejajar
                    teks (prototipe .attn2), bukan menyempitkan teks. */}
                <TonePill tone={ATTN_TONE[x.tint]} dot={false} className="font-mono-num max-sm:ml-[46px]">{x.chip}</TonePill>
                <Link to={x.to} aria-label={`${x.action} ${x.title}`} className={`${buttonClass("secondary", "sm")} shrink-0`}>
                  {x.action}
                </Link>
              </li>
            );
          })}
        </ul>
      )}
      {totalOnus > shownOnus && (
        <p className="mt-3 text-sm text-muted">
          Menampilkan {nf.format(shownOnus)} dari {nf.format(totalOnus)} ONU yang perlu perhatian
          {breakdown ? ` (${breakdown})` : ""}, urut dari yang paling mendesak.
        </p>
      )}
    </Card>
  );
}

/** Distribusi sinyal Rx (prototipe): bar bertumpuk dengan penanda ambang
 *  -25 dan -28 dBm (batas warna bar) pada posisi kumulatif bucket, lalu statistik per
 *  bucket (angka CountUp, label Indonesia, rentang dBm). Warna bar dari
 *  RX_BUCKETS bersama supaya label dan warna tidak pernah menyimpang.
 *  Sorot silang dipertahankan: hover atau fokus satu bucket me-ring
 *  bucket itu di bar DAN di statistik, bucket lain diredupkan. Bar
 *  murni visual; statistik per bucket adalah tautan ke Configured
 *  terfilter. */
const SIGNAL_ORDER = [
  { key: "good", label: RX_BUCKETS.good.label, range: "-8 s/d -25", color: RX_BUCKETS.good.color, text: RX_BUCKETS.good.text, tick: "-25", tickOptional: false },
  // Cukup amber dan Lemah oranye (putaran 17): batas -27 punya garis
  // warna sendiri di bar. Label penandanya tetap opsional: tampil hanya
  // bila jaraknya ke penanda -25 dan -28 cukup lega (lihat aturan dua
  // tahap di bawah), garis warna dan legenda rentang tetap menunjukkan
  // batasnya walau label sembunyi.
  { key: "fair", label: RX_BUCKETS.fair.label, range: "-25 s/d -27", color: RX_BUCKETS.fair.color, text: RX_BUCKETS.fair.text, tick: "-27", tickOptional: true },
  { key: "weak", label: RX_BUCKETS.weak.label, range: "-27 s/d -28", color: RX_BUCKETS.weak.color, text: RX_BUCKETS.weak.text, tick: "-28 dBm", tickOptional: false },
  { key: "critical", label: RX_BUCKETS.critical.label, range: "≤ -28 atau > -8", color: RX_BUCKETS.critical.color, text: RX_BUCKETS.critical.text, tick: null, tickOptional: false },
  // Bucket kunci "los" dari backend menghitung ONU tanpa bacaan Rx
  // (belum terukur + tidak online), bukan hanya serat putus. Labelnya
  // "Tanpa bacaan" supaya tidak bertabrakan dengan KPI LOS (serat putus
  // saja) di halaman yang sama; kuncinya tetap untuk filter backend.
  { key: "los", label: "Tanpa bacaan", range: "belum terukur", color: "bg-signal-los", text: "text-ink", tick: null, tickOptional: false },
] as const;

function SignalCard({ d, changed, hovered, onHover }: {
  d: Dash;
  changed: ReadonlySet<string>;
  hovered: string | null;
  onHover: (key: string | null) => void;
}) {
  const sig = d.onu_by_signal;
  const buckets = SIGNAL_ORDER.map((b) => ({
    ...b,
    value: sig[b.key] ?? 0,
    to: `/configured?signal=${b.key}`,
    changedKey: b.key === "los" ? "sigLos" : b.key,
  }));
  // Total ONU terklasifikasi (termasuk LOS tanpa bacaan): penyebut bar.
  // Disebut "terukur" hanya yang punya bacaan Rx, jadi teksnya "ONU" saja.
  const measured = buckets.reduce((a, b) => a + b.value, 0);
  const unknown = d.onu_by_status.unknown ?? 0;
  const hoverProps = (key: string) => ({
    onMouseEnter: () => onHover(key),
    onMouseLeave: () => onHover(null),
    onFocus: () => onHover(key),
    onBlur: () => onHover(null),
  });
  // Ring pada segmen bar harus inset (bar overflow-hidden memotong ring
  // luar); pada statistik ring luar biasa.
  const dim = (key: string, inset: boolean) =>
    hovered === key ? `ring-2 ${inset ? "ring-inset" : ""} ring-fiber` : hovered ? "opacity-45" : "";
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
  // bila menempel penanda wajib sebelumnya (<7%); penanda opsional
  // (-27) tampil hanya bila berjarak minimal 9% dari penanda wajib,
  // supaya label tidak bertabrakan di bar sempit tetapi batas -27
  // tetap terlabel saat Lemah membesar.
  const boundaries = segments.filter((b) => b.tick && b.right > 0 && b.right < 100);
  let lastTickPct = -100;
  const mandatory = boundaries.filter((b) => !b.tickOptional).flatMap((b) => {
    if (b.right - lastTickPct < 7) return [];
    lastTickPct = b.right;
    return [{ key: b.key, label: b.tick as string, pct: b.right }];
  });
  const optional = boundaries.filter((b) => b.tickOptional
    && mandatory.every((m) => Math.abs(m.pct - b.right) >= 9))
    .map((b) => ({ key: b.key, label: b.tick as string, pct: b.right }));
  const ticks = [...mandatory, ...optional].sort((a, b) => a.pct - b.pct);
  // Label penanda rata tengah pada tepinya; di dekat ujung bar label
  // diratakan ke dalam supaya tidak meluber, garis penandanya tetap
  // persis di tepi segmen. Ambang 10/90: label terpanjang "-28 dBm"
  // selebar sekitar 46px, setengahnya 7,5 persen lebar kartu mobile
  // 308px, jadi label rata tengah di atas 90 persen sudah mepet tepi
  // (probe clipped putaran 46).
  const tickAlign = (pct: number) => pct < 10 ? "translate-x-0" : pct > 90 ? "-translate-x-full" : "-translate-x-1/2";
  return (
    <Card>
      <SectionHead icon={<Pulse size={16} />} title="Distribusi sinyal Rx"
        right={<span className="text-sm text-muted">
          <span className="font-mono-num">{nf.format(measured)}</span> ONU
          {unknown > 0 && <> · <span className="font-mono-num">{nf.format(unknown)}</span> status belum diketahui</>}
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
      <div className="relative mt-5 h-[26px] overflow-hidden rounded-md bg-sunken" aria-hidden>
        {segments.map((b, i) => (
          <div key={b.key}
            onMouseEnter={() => onHover(b.key)}
            onMouseLeave={() => onHover(null)}
            className={`absolute inset-y-0 transition-[left,width,opacity] duration-300 ease-out motion-reduce:transition-none ${i > 0 ? "border-l-2 border-surface" : ""} ${b.color} ${dim(b.key, true)}`}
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
      <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        {buckets.map((b) => (
          <Link key={b.key} to={b.to} aria-label={`Sinyal ${b.label} (${b.range}): ${nf.format(b.value)} ONU`}
            {...hoverProps(b.key)}
            className={`block rounded-xl px-4 py-3.5 transition duration-200 ease-out motion-reduce:transition-none hover:bg-sunken active:bg-subtle max-lg:bg-sunken ${b.key === "los" ? "col-span-2 lg:col-span-1" : ""} ${changed.has(b.changedKey) ? "bg-sunken" : ""} ${dim(b.key, false)}`}>
            <span className="block font-mono-num text-[22px] leading-none font-bold tracking-display">
              <CountUp value={b.value} />
            </span>
            {/* Titik warna segmen di samping label: legenda terbaca sebagai
                peta bar di atasnya, bukan hanya teks berwarna. */}
            <span className={`mt-1.5 flex items-center gap-1.5 text-sm font-semibold ${b.text}`}>
              <span aria-hidden className={`size-2 shrink-0 rounded-full ${b.color}`} />
              {b.label}
            </span>
            <span className="block font-mono-num text-xs text-muted">{b.range}</span>
          </Link>
        ))}
      </div>
    </Card>
  );
}

/** Daftar OLT (prototipe .oltrow): satu baris tautan per OLT membuka
 *  Detail OLT, berisi nama, model, status, bar rasio ONU online, dan
 *  meta CPU, RAM, suhu, sinkron terakhir. Urutan dipertahankan: OLT
 *  tidak online dulu, lalu rasio ONU online terendah. */
function OltList({ olts, isManager }: { olts: OltRow[]; isManager: boolean }) {
  const sorted = [...olts].sort((a, b) => {
    const aOff = a.status !== "online" ? 0 : 1;
    const bOff = b.status !== "online" ? 0 : 1;
    if (aOff !== bOff) return aOff - bOff;
    const ra = a.onu_count > 0 ? a.onu_online / a.onu_count : 1;
    const rb = b.onu_count > 0 ? b.onu_online / b.onu_count : 1;
    return ra - rb;
  });
  return (
    <Card>
      <SectionHead icon={<Broadcast size={16} />} title="Daftar OLT"
        right={<>
          <span className="text-sm text-muted"><span className="font-mono-num">{nf.format(olts.length)}</span> OLT</span>
          {isManager && <Link to="/settings/olts" className="-mx-1 -my-3 inline-flex items-center px-1 py-3 text-sm font-medium text-brand-text hover:underline">Kelola OLT</Link>}
        </>} />
      {sorted.length === 0 ? (
        <EmptyState icon={<Broadcast size={22} aria-hidden />} message="Belum ada OLT terdaftar."
                    action={isManager ? <Link to="/settings/olts" className={buttonClass("primary", "md")}>Tambah OLT</Link> : undefined} />
      ) : (
        <div className="mt-2 divide-y divide-line/60">
          {sorted.map((o) => {
            const pct = o.onu_count > 0 ? (o.onu_online / o.onu_count) * 100 : 0;
            const fill = o.status === "online" ? "bg-signal-good" : "bg-signal-los";
            // Tanpa aria-label: nama tautan dari isi baris (nama,
            // status, rasio online, CPU, RAM, suhu, sinkron).
            return (
              <Link key={o.id} to={`/olt/${o.id}`}
                className="block rounded-lg px-2 py-3.5 transition-colors duration-[var(--motion-hover)] hover:bg-sunken focus-visible:bg-sunken active:bg-subtle motion-reduce:transition-none">
                {/* Nama dan model membungkus penuh: baris ini tautan
                    sentuh di mobile, truncate + title tidak bisa
                    dipulihkan tanpa hover. */}
                <span className="flex items-center gap-2.5">
                  <span className="min-w-0 break-words font-semibold text-ink" title={o.name}>{o.name}</span>
                  <span className="min-w-0 break-words text-sm text-muted" title={`${vendorLabel(o.vendor)} ${o.model ?? ""}`.trim()}>{vendorLabel(o.vendor)} {o.model}</span>
                  <span className="ml-auto shrink-0"><StatusBadge status={o.status} withLabel /></span>
                </span>
                <span className="mt-2.5 block h-1.5 overflow-hidden rounded-full bg-sunken" aria-hidden>
                  <span className={`block h-full rounded-full transition-[width] duration-300 ease-out motion-reduce:transition-none ${fill}`}
                    style={{ width: `${pct}%` }} />
                </span>
                {/* Dua baris tetap seimbang (rasio online + CPU + RAM,
                    lalu Suhu + Sinkron): bungkus bebas menyisakan
                    Sinkron yatim sendirian di baris kedua pada lebar
                    kartu sepertiga (tangkapan putaran 54). */}
                <span className="mt-2 flex flex-col gap-y-1 text-[13px] text-muted">
                  <span className="flex flex-wrap gap-x-4">
                    <span className="whitespace-nowrap"><span className="font-mono-num font-semibold text-ink">{nf.format(o.onu_online)}/{nf.format(o.onu_count)}</span> online</span>
                    <span className="whitespace-nowrap">CPU <span className="font-mono-num font-semibold text-ink">{fmtPct(o.cpu_pct)}</span></span>
                    <span className="whitespace-nowrap">RAM <span className="font-mono-num font-semibold text-ink">{fmtPct(o.ram_pct)}</span></span>
                  </span>
                  <span className="flex flex-wrap gap-x-4">
                    <span className="whitespace-nowrap">Suhu <span className="font-mono-num font-semibold text-ink">{fmtTemp(o.temperature_c)}</span></span>
                    <span className="whitespace-nowrap">Sinkron <span className="font-mono-num font-semibold text-ink">{fmtTimeDay(o.last_sync_at)}</span></span>
                  </span>
                </span>
              </Link>
            );
          })}
        </div>
      )}
    </Card>
  );
}

/** Ringkasan jaringan (prototipe .fact): label kiri, nilai kanan.
 *  Memuat fakta OLT yang dulu ada di kartu KPI OLT Aktif dan kartu
 *  Unconfigured, termasuk tombol Pindai baru ke halaman Unconfigured. */
function NetworkSummary({ d }: { d: Dash }) {
  const olts = d.olts;
  const online = olts.filter((o) => o.status === "online").length;
  const gagal = olts.filter((o) => o.status !== "online");
  const unknown = d.onu_by_status.unknown ?? 0;
  const hottest = olts
    .filter((o) => o.temperature_c != null)
    .sort((a, b) => (b.temperature_c ?? 0) - (a.temperature_c ?? 0))[0];
  const facts: { label: string; value: ReactNode }[] = [
    { label: "OLT terdaftar", value: nf.format(olts.length) },
    // olt_by_status dihitung dari OLT aktif saja, jadi labelnya "OLT aktif".
    { label: "OLT aktif", value: nf.format(sum(d.olt_by_status)) },
    { label: "OLT terhubung", value: nf.format(online) },
    {
      label: "OLT tidak terjangkau",
      value: gagal.length === 0 ? "0" : (
        <span className="text-down">{nf.format(gagal.length)} ({gagal.map((o) => o.name).join(", ")})</span>
      ),
    },
    { label: "ONU belum diketahui statusnya", value: nf.format(unknown) },
    {
      label: "Suhu tertinggi",
      value: hottest && hottest.temperature_c != null ? `${fmtTemp(hottest.temperature_c)} (${hottest.name})` : "—",
    },
  ];
  return (
    <Card>
      <SectionHead icon={<Info size={16} />} title="Ringkasan jaringan" />
      <dl className="mt-3">
        {facts.map((f) => (
          <div key={f.label} className="flex items-baseline justify-between gap-4 py-2 text-sm">
            <dt className="text-muted">{f.label}</dt>
            <dd className="text-right font-mono-num font-semibold break-words text-ink">{f.value}</dd>
          </div>
        ))}
      </dl>
      <div className="mt-2 flex flex-wrap items-center justify-between gap-3 border-t border-line/60 pt-3.5">
        <span className="text-sm text-muted">
          Unconfigured <span className="font-mono-num font-semibold text-ink">{nf.format(d.unconfigured)}</span>
          {d.unconfigured > 0 ? " menunggu otorisasi" : ", tidak ada antrean"}
        </span>
        <Link to="/unconfigured" className={buttonClass("secondary", "sm")}>
          <MagnifyingGlass size={14} aria-hidden /> Pindai baru
        </Link>
      </div>
      <p className="mt-3 text-sm text-muted">Detail per OLT, termasuk port PON, ada di halaman Detail OLT.</p>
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
function ActivityFeed({ items }: { items: Dash["recent_activity"] }) {
  if (items.length === 0) return <EmptyState message="Belum ada aktivitas tercatat." />;
  // Aktivitas identik berurutan (mis. login berulang dari sesi yang sama)
  // digabung jadi satu baris berpenanda jumlah, supaya daftar tidak
  // dipenuhi baris yang sama persis dan aktivitas lain tetap terlihat.
  // Waktu yang tampil adalah yang terbaru dari kelompoknya.
  const grouped: { item: Dash["recent_activity"][number]; count: number }[] = [];
  for (const l of items) {
    const prev = grouped[grouped.length - 1];
    if (prev && prev.item.action === l.action && prev.item.username === l.username
        && prev.item.success === l.success && prev.item.onu_serial === l.onu_serial
        && prev.item.olt_name === l.olt_name) {
      prev.count += 1;
    } else {
      grouped.push({ item: l, count: 1 });
    }
  }
  return (
    <ul className="mt-4 grid gap-3 sm:grid-cols-2">
      {grouped.map(({ item: l, count }) => {
        const tile = ACTIVITY_TILES[l.category] ?? { icon: Info, tint: "idle" as KpiTint };
        const TileIcon = tile.icon;
        return (
          <li key={l.id}>
            <Link
              to={l.onu_serial ? `/logs?q=${encodeURIComponent(l.onu_serial)}` : "/logs"}
              className="flex h-full items-center gap-3 rounded-lg border border-line/60 bg-sunken p-4 text-sm hover:border-line-strong"
            >
              <IconTile icon={<TileIcon size={16} />} tint={tile.tint} size="sm" />
              <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                <span className="flex min-w-0 items-center gap-1.5">
                  <span className={`size-1.5 shrink-0 rounded-full ${l.success ? "bg-up" : "bg-down"}`} aria-hidden />
                  {/* Hasil hanya terbaca dari warna titik: judul aksi
                      gagal dan sukses sama persis (kecuali login),
                      jadi pembaca layar dan mata yang tidak membedakan
                      warna tidak tahu baris ini gagal. Awalan sr-only
                      menyebut hasilnya, pola pill Hasil di Logs. */}
                  <span className="sr-only">{l.success ? "Berhasil: " : "Gagal: "}</span>
                  <span className="min-w-0 truncate text-muted" title={l.username ?? "sistem"}>{l.username ?? "sistem"}</span>
                  <span className="line-clamp-2 min-w-0 flex-1" title={actionTitle(l.action, l.success)}>{actionTitle(l.action, l.success)}</span>
                  {count > 1 && (
                    <InfoTag mono title={`${nf.format(count)} kali`}>×{nf.format(count)}<span className="sr-only"> kali</span></InfoTag>
                  )}
                </span>
                {(l.onu_serial || l.olt_name) && (
                  <span className="break-all font-mono-num text-xs text-muted"
                        title={l.onu_serial ? `${l.onu_serial}${l.olt_name ? ` @ ${l.olt_name}` : ""}` : `OLT ${l.olt_name}`}>
                    {l.onu_serial
                      ? `${l.onu_serial}${l.olt_name ? ` @ ${l.olt_name}` : ""}`
                      : `OLT ${l.olt_name}`}
                  </span>
                )}
              </span>
              {/* Waktu persis terlihat dengan relatif di bawahnya,
                  pola dua baris Logs: relatif saja tidak memberi tahu
                  kapan persisnya aktivitas terjadi, dan title hover
                  tidak terjangkau sentuhan. */}
              <span className="flex shrink-0 flex-col items-end gap-0.5 font-mono-num text-xs">
                <span className="text-ink">{fmtTimeDay(l.created_at)}</span>
                <span className="text-muted">{fmtAgo(l.created_at)}</span>
              </span>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}

/** Skeleton berbentuk Dashboard (distribusi sinyal, KPI, grid dua kolom, aktivitas),
 *  bg-sunken, tanpa shimmer/animasi looping. */
function DashboardSkeleton() {
  return (
    <div className="flex flex-col gap-5" aria-busy>
      <p className="text-muted">Menarik data dari OLT…</p>
      <div className="rounded-xl border border-line/60 bg-surface p-5 sm:p-6" aria-hidden>
        <div className="h-5 w-44 bg-sunken" />
        <div className="mt-4 h-[26px] rounded-md bg-sunken" />
        <div className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
          {Array.from({ length: 5 }, (_, i) => (
            <div key={i} className={`h-20 rounded-xl bg-sunken ${i === 4 ? "max-sm:col-span-2" : ""}`} />
          ))}
        </div>
      </div>
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        {Array.from({ length: 4 }, (_, i) => (
          <div key={i} className="rounded-xl border border-line/60 bg-surface p-5">
            <div className="h-4 bg-sunken" />
            <div className="mt-2 h-9 bg-sunken" />
            <div className="mt-4 h-4 bg-sunken" />
          </div>
        ))}
      </div>
      <div className="grid items-start gap-5 lg:grid-cols-3">
        <div className="flex flex-col gap-5 lg:col-span-2">
          <div className="rounded-xl border border-line/60 bg-surface p-5 sm:p-6" aria-hidden>
            <div className="h-5 w-40 bg-sunken" />
            {Array.from({ length: 3 }, (_, i) => (
              <div key={i} className="mt-3 h-10 bg-sunken" />
            ))}
          </div>
        </div>
        <div className="flex flex-col gap-5">
          <div className="rounded-xl border border-line/60 bg-surface p-5 sm:p-6" aria-hidden>
            <div className="h-5 w-32 bg-sunken" />
            {Array.from({ length: 3 }, (_, i) => (
              <div key={i} className="mt-3 h-12 bg-sunken" />
            ))}
          </div>
          <div className="rounded-xl border border-line/60 bg-surface p-5 sm:p-6" aria-hidden>
            <div className="h-5 w-40 bg-sunken" />
            {Array.from({ length: 4 }, (_, i) => (
              <div key={i} className="mt-3 h-4 bg-sunken" />
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

/** Snapshot angka KPI + sinyal untuk mendeteksi sel yang berubah di auto-refresh. */
function dashboardSnapshot(d: Dash): Record<string, number> {
  const onu = d.onu_by_status;
  const total = sum(onu);
  return {
    total,
    online: onu.online ?? 0,
    los: onu.los ?? 0,
    notOnline: total - (onu.online ?? 0),
    good: d.onu_by_signal.good ?? 0,
    fair: d.onu_by_signal.fair ?? 0,
    weak: d.onu_by_signal.weak ?? 0,
    critical: d.onu_by_signal.critical ?? 0,
    sigLos: d.onu_by_signal.los ?? 0,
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
  const updatedLabel = q.dataUpdatedAt ? fmtTimeDay(new Date(q.dataUpdatedAt).toISOString()) : "—";
  const pollLabel = q.data?.last_poll_at ? fmtTimeDay(q.data.last_poll_at) : "—";
  // OLT yang status poll terakhirnya bukan online, untuk banner "sebagian gagal".
  const oltsGagal = (q.data?.olts ?? []).filter((o) => o.status !== "online");
  const losCount = q.data?.onu_by_status.los ?? 0;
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
      <div className="tracking-display">
        <PageTitle title="Dashboard" meta={<><span className="block sm:inline">Diperbarui <span className="font-mono-num">{updatedLabel}</span></span><span className="hidden sm:inline"> · </span><span className="block sm:inline">Sinkron OLT terakhir <span className="font-mono-num">{pollLabel}</span></span></>}>
          {/* busy (spinner + aria-busy), bukan disabled diam: penyegaran
              berkala 60 detik juga melewati keadaan ini, jadi operator
              melihat tombolnya sedang bekerja, bukan mati tanpa sebab. */}
          <Button variant="fiber" onClick={() => q.refetch()} busy={q.isFetching}>
            <ArrowClockwise size={16} /> Perbarui
          </Button>
        </PageTitle>
      </div>
      {q.isPending ? (
        <DashboardSkeleton />
      ) : !q.data ? (
        <ErrorState page message={`Gagal memuat Dashboard: ${q.error?.message ?? ""}`} onRetry={() => q.refetch()} retryBusy={q.isFetching} />
      ) : (
        <div className="flex flex-col gap-5">
          {q.isError && <StaleBanner onRetry={() => q.refetch()} busy={q.isFetching} />}
          {losCount > 0 && <LosBanner los={losCount} />}
          {oltsGagal.length > 0 && (
            <div role="alert" className="entrance flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-warn/30 bg-warn/10 px-4 py-3 sm:px-5">
              <p className="text-sm font-semibold text-warn">
                <span className="font-mono-num">{nf.format(oltsGagal.length)}</span> dari <span className="font-mono-num">{nf.format(q.data.olts.length)}</span> OLT gagal disinkronkan. Data di bawah mungkin kedaluwarsa.
              </p>
              <p className="text-xs text-muted">{oltsGagal.map((o) => o.name).join(" · ")}</p>
            </div>
          )}
          <SignalCard d={q.data} changed={changed} hovered={signalHover} onHover={setSignalHover} />
          <KpiGrid d={q.data} changed={changed} />
          <div className="grid items-start gap-5 lg:grid-cols-3">
            <div className="flex flex-col gap-5 lg:col-span-2">
              <AttentionCard d={q.data} />
            </div>
            <div className="flex flex-col gap-5">
              <OltList olts={q.data.olts} isManager={isManager} />
              <NetworkSummary d={q.data} />
            </div>
          </div>
          <Card>
            <SectionHead icon={<Clock size={16} />} tint="warn" title="Aktivitas terbaru"
              right={<Link to="/logs" aria-label="Lihat semua aktivitas di Logs" className="-mx-1 -my-3 inline-flex items-center px-1 py-3 text-sm font-medium text-brand-text hover:underline">Lihat semua</Link>} />
            <ActivityFeed items={q.data.recent_activity} />
          </Card>
        </div>
      )}
    </>
  );
}
