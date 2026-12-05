import { LOAD_DOWN_PCT, LOAD_WARN_PCT, fmtAgo, fmtDateTime, fmtPct, nf, ponLabel } from "../data";
import type { OltDetail as Detail } from "../../lib/api";

/** Health Strip Detail OLT (AUDIT §5 Tahap 3, UX-04): ringkasan anomali di atas
 *  halaman, di bawah PageTitle dan di atas tab, supaya operator melihatnya
 *  sebelum menggulir ke tabel. Hanya memakai data `GET /api/olts/{id}/detail`
 *  yang sudah di-fetch halaman ini — tanpa endpoint baru, tanpa field API baru.
 *
 *  Ambang yang dipakai (semuanya sudah ada di kode, bukan karangan):
 *  - CPU/RAM: LOAD_DOWN_PCT/LOAD_WARN_PCT dari components/data, ambang
 *    yang sama dengan bar metrik Monitoring dan sel persen kartu OLT.
 *  - Port PON down: hanya `oper_state === "down"`. Nilai null berarti
 *    SNMP belum terbaca (bukan port mati): dihitung terpisah sebagai
 *    peringatan "status port belum terbaca", tidak pernah diklaim down.
 *  - Kartu offline: `cards[].status === "offline"` saja. Status kartu adalah
 *    token mentah `show card` (parser `zte_c320._parse_cards`, lowercased)
 *    yang kosakatanya tidak terverifikasi di repo, jadi nilai lain tidak
 *    ditebak sebagai sehat atau sakit.
 *  - ONU bermasalah: jumlah `onu_by_status` berkunci down menurut
 *    `ONU_STATUS` di components/data.tsx (offline, los, dying_gasp,
 *    power_off, unreachable). `disabled`/`unknown` bukan anomali.
 *  - `last_error` terisi dan `status !== "online"` (aturan yang sama dengan
 *    pengurutan Dashboard: bukan "online" = tidak online) tampil apa adanya.
 *  - `last_sync_at` null = belum pernah tersinkron; tanpa ambang kedaluwarsa
 *    karena tidak ada ambang staleness yang ditetapkan di mana pun.
 *
 *  Yang SENGAJA tidak dideteksi (datanya tidak ada di API detail):
 *  - Suhu tinggi: tidak ada ambang suhu di kode, backend, DESIGN.md, maupun
 *    PRD mana pun (lihat komentar `TempPill` di Dashboard.tsx) — mewarnai
 *    suhu tanpa ambang berarti mengarang.
 *  - Port uplink down: `uplink_ports` di API detail hanya daftar nama string;
 *    status link live hanya ada di query terpisah tab Interfaces
 *    (`GET /api/olts/{id}/interfaces`, satu sesi CLI per buka tab). Strip ini
 *    tidak memanggilnya supaya halaman tidak membuka sesi CLI tambahan.
 *  - Jalur CLI/SNMP terputus per protokol: API detail tidak membawa boolean
 *    `cli_ok`/`snmp_ok` terpisah; yang ada hanya `status` + `last_error`
 *    sebagai proksi (DECISIONS.md "Audit fitur SmartOLT" juga melarang
 *    menentukan status protokol dari string-matching pesan).
 */
type Severity = "down" | "warn";
/** `title` = teks lengkap untuk tooltip; bila kosong, `detail` yang dipakai. */
type Item = { severity: Severity; title: string; detail?: string; full?: string };

/** Dot status per severity (Tahap 3 Precision Utility, token baru): severitas
 *  hanya lewat dot kecil + teks — tanpa ikon besar, tanpa fill latar warna
 *  pekat; wadah strip netral di kedua keadaan. */
const DOT: Record<Severity, string> = {
  down: "bg-down",
  warn: "bg-warn",
};

/** Status ONU yang dihitung sebagai bermasalah, dengan label singkat untuk
 *  rincian strip. Kunci mengikuti enum `onus.status` (lihat `ONU_STATUS`). */
const ONU_DOWN_LABELS: Record<string, string> = {
  offline: "Offline",
  los: "LOS",
  dying_gasp: "Dying Gasp",
  power_off: "Mati listrik",
  unreachable: "Tak terjangkau",
};

function loadItem(label: string, v: number | null): Item | null {
  if (v === null) return null;
  if (v >= LOAD_DOWN_PCT) return { severity: "down", title: `${label} ${fmtPct(v)}`, detail: `kritis (≥ ${LOAD_DOWN_PCT}%)` };
  if (v >= LOAD_WARN_PCT) return { severity: "warn", title: `${label} ${fmtPct(v)}`, detail: `tinggi (≥ ${LOAD_WARN_PCT}%)` };
  return null;
}

function collectItems(d: Detail): Item[] {
  const down: Item[] = [];
  const warn: Item[] = [];
  if (d.status !== "online") down.push({ severity: "down", title: "OLT offline" });
  const cpu = loadItem("CPU", d.cpu_pct);
  const ram = loadItem("RAM", d.ram_pct);
  for (const it of [cpu, ram]) if (it) (it.severity === "down" ? down : warn).push(it);
  // Port kosong (belum ada ONU terpasang) memang down secara fisik dan
  // bukan gangguan: enumerasi port kini lengkap dari perangkat, jadi
  // hanya port down yang punya ONU yang layak jadi peringatan. Port
  // kosong tetap tampil apa adanya di tab Port PON.
  const ponDown = d.pon_ports.filter((p) => p.oper_state === "down" && p.onu_count > 0);
  if (ponDown.length > 0) {
    const names = ponDown.slice(0, 3).map((p) => ponLabel(p.slot, p.port));
    down.push({
      severity: "down",
      title: `${nf.format(ponDown.length)} port PON tidak aktif`,
      /* Nama port diawali kata "port": tanpa itu "1 port PON tidak
         aktif 1/2/2" terbaca seperti hitungan ganda. */
      detail: ponDown.length > 3 ? `port ${names.join(", ")} +${ponDown.length - 3} lagi` : `port ${names.join(", ")}`,
    });
  }
  const ponUnknown = d.pon_ports.filter((p) => p.oper_state !== "up" && p.oper_state !== "down" && p.onu_count > 0);
  if (ponUnknown.length > 0) {
    const names = ponUnknown.slice(0, 3).map((p) => ponLabel(p.slot, p.port));
    warn.push({
      severity: "warn",
      title: `Status ${nf.format(ponUnknown.length)} port PON belum terbaca`,
      detail: ponUnknown.length > 3 ? `port ${names.join(", ")} +${ponUnknown.length - 3} lagi` : `port ${names.join(", ")}`,
    });
  }
  const cardsDown = d.cards.filter((c) => (c.status ?? "").toLowerCase().includes("offline"));
  if (cardsDown.length > 0) {
    down.push({
      severity: "down",
      title: `${nf.format(cardsDown.length)} kartu offline`,
      detail: `slot ${cardsDown.map((c) => c.slot).join(", ")}`,
    });
  }
  if (d.last_error) {
    const msg = d.last_error;
    down.push({
      severity: "down",
      title: "Kesalahan terakhir",
      detail: msg.length > 100 ? `${msg.slice(0, 100)}…` : msg,
      full: msg,
    });
  }
  // Urutan tetap menurut urgensi (LOS kabel putus paling dulu), bukan urutan
  // kunci objek dari backend yang berubah antar muat: strip pernah terbaca
  // "LOS 1 · Dying Gasp 22" lalu "Dying Gasp 22 · LOS 1" pada data sama.
  const onuDown = ["los", "dying_gasp", "power_off", "offline", "unreachable"]
    .filter((k) => (d.onu_by_status[k] ?? 0) > 0)
    .map((k) => ({ label: ONU_DOWN_LABELS[k], n: d.onu_by_status[k] }));
  const onuDownTotal = onuDown.reduce((s, e) => s + e.n, 0);
  if (onuDownTotal > 0) {
    // LOS berarti serat putus: severitas down (titik merah), sejajar
    // banner LOS di Dashboard. Tanpa LOS cukup peringatan.
    const hasLos = (d.onu_by_status.los ?? 0) > 0;
    (hasLos ? down : warn).push({
      severity: hasLos ? "down" : "warn",
      title: `${nf.format(onuDownTotal)} ONU bermasalah`,
      detail: onuDown.map((e) => `${e.label} ${nf.format(e.n)}`).join(" · "),
    });
  }
  if (d.last_sync_at === null) warn.push({ severity: "warn", title: "Belum pernah tersinkron" });
  // Umur health per sumber: nilai CPU atau suhu lama tidak boleh tampil
  // segar hanya karena sinkron bersama baru jalan. Ambang 45 menit sama
  // dengan tiga siklus metrik 15 menit yang terlewat.
  const stale = (iso: string | null | undefined) =>
    iso != null && Date.now() - new Date(iso).getTime() > 45 * 60_000;
  if (stale(d.health_cli_at)) {
    warn.push({ severity: "warn", title: "Metrik CLI lama", detail: `terakhir terbaca ${fmtDateTime(d.health_cli_at ?? null)} (${fmtAgo(d.health_cli_at ?? null)})` });
  }
  if (stale(d.health_snmp_at)) {
    warn.push({ severity: "warn", title: "Metrik SNMP lama", detail: `terakhir terbaca ${fmtDateTime(d.health_snmp_at ?? null)} (${fmtAgo(d.health_snmp_at ?? null)})` });
  }
  return [...down, ...warn];
}

export function OltHealthStrip({ d }: { d: Detail }) {
  const items = collectItems(d);
  const online = d.onu_by_status.online ?? 0;
  if (items.length === 0) {
    return (
      <div className="entrance mb-4 flex flex-wrap items-center gap-2 rounded-card border border-subtle bg-surface px-5 py-4 sm:px-6" role="status">
        <span className="size-2 shrink-0 rounded-full bg-up" aria-hidden />
        <span className="text-sm font-semibold text-ink">Semua sehat</span>
        <span className="text-sm text-muted">
          {nf.format(online)} dari {nf.format(d.onu_count)} ONU online
        </span>
      </div>
    );
  }
  return (
    <div
      className="entrance mb-4 flex flex-wrap items-center gap-x-5 gap-y-2 rounded-card border border-subtle bg-surface px-5 py-4 sm:px-6"
      role="status"
    >
      {items.map((it) => (
        /* Rincian membungkus, tidak terpotong elipsis: strip ini
           tampil di mobile juga, dan sentuhan tidak punya tooltip
           untuk memulihkan rincian yang terpotong. */
        <span key={it.title} className="inline-flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5" title={it.full ?? it.detail}>
          <span className={`size-2 shrink-0 rounded-full ${DOT[it.severity]}`} aria-hidden />
          <span className="text-sm font-semibold whitespace-nowrap text-ink">{it.title}</span>
          {it.detail && <span className="min-w-0 text-sm break-words text-muted">{it.detail}</span>}
        </span>
      ))}
    </div>
  );
}
