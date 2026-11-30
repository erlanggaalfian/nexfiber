import { CheckCircle, Warning, XCircle } from "@phosphor-icons/react";
import { nf } from "../data";
import type { OltDetail as Detail } from "../../lib/api";

/** Health Strip Detail OLT (AUDIT §5 Tahap 3, UX-04): ringkasan anomali di atas
 *  halaman, di bawah PageTitle dan di atas tab, supaya operator melihatnya
 *  sebelum menggulir ke tabel. Hanya memakai data `GET /api/olts/{id}/detail`
 *  yang sudah di-fetch halaman ini — tanpa endpoint baru, tanpa field API baru.
 *
 *  Ambang yang dipakai (semuanya sudah ada di kode, bukan karangan):
 *  - CPU/RAM: >= 90% down, >= 75% warn — ambang yang sama dengan bar metrik
 *    `Metric` di OltMonitoringTab. Duplikasi angka disengaja: mengekstraknya
 *    berarti menyentuh file Tahap 2 di luar cakupan tahap ini; bila ambang
 *    berubah, ubah di kedua tempat.
 *  - Port PON down: `oper_state !== "up"` — pemetaan yang sama dengan
 *    OltPonTable (`up` = online, sisanya offline, termasuk null).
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

const DOWN_TONE: Record<Severity, { icon: typeof XCircle; color: string }> = {
  down: { icon: XCircle, color: "text-down" },
  warn: { icon: Warning, color: "text-warn" },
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
  if (v >= 90) return { severity: "down", title: `${label} ${v.toFixed(0)}%`, detail: "kritis (≥ 90%)" };
  if (v >= 75) return { severity: "warn", title: `${label} ${v.toFixed(0)}%`, detail: "tinggi (≥ 75%)" };
  return null;
}

function collectItems(d: Detail): Item[] {
  const down: Item[] = [];
  const warn: Item[] = [];
  if (d.status !== "online") down.push({ severity: "down", title: "OLT offline" });
  const cpu = loadItem("CPU", d.cpu_pct);
  const ram = loadItem("RAM", d.ram_pct);
  for (const it of [cpu, ram]) if (it) (it.severity === "down" ? down : warn).push(it);
  const ponDown = d.pon_ports.filter((p) => p.oper_state !== "up");
  if (ponDown.length > 0) {
    const names = ponDown.slice(0, 3).map((p) => `${p.slot}/${p.port}`);
    down.push({
      severity: "down",
      title: `${nf.format(ponDown.length)} port PON down`,
      detail: ponDown.length > 3 ? `${names.join(", ")} +${ponDown.length - 3} lagi` : names.join(", "),
    });
  }
  const cardsDown = d.cards.filter((c) => c.status === "offline");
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
  const onuDown = Object.entries(d.onu_by_status)
    .filter(([k]) => k in ONU_DOWN_LABELS)
    .map(([k, n]) => ({ label: ONU_DOWN_LABELS[k], n }));
  const onuDownTotal = onuDown.reduce((s, e) => s + e.n, 0);
  if (onuDownTotal > 0) {
    warn.push({
      severity: "warn",
      title: `${nf.format(onuDownTotal)} ONU bermasalah`,
      detail: onuDown.map((e) => `${e.label} ${nf.format(e.n)}`).join(" · "),
    });
  }
  if (d.last_sync_at === null) warn.push({ severity: "warn", title: "Belum pernah tersinkron" });
  return [...down, ...warn];
}

export function OltHealthStrip({ d }: { d: Detail }) {
  const items = collectItems(d);
  const online = d.onu_by_status.online ?? 0;
  if (items.length === 0) {
    return (
      <div className="entrance mb-3 flex flex-wrap items-center gap-2 rounded-2xl border border-subtle bg-surface p-4" role="status">
        <CheckCircle size={18} className="shrink-0 text-up" aria-hidden />
        <span className="text-sm font-semibold text-up">Semua sehat</span>
        <span className="text-sm text-muted">
          {nf.format(online)} dari {nf.format(d.onu_count)} ONU online
        </span>
      </div>
    );
  }
  const worst: Severity = items.some((i) => i.severity === "down") ? "down" : "warn";
  return (
    <div
      className={`entrance mb-3 flex flex-wrap items-center gap-x-5 gap-y-2 rounded-2xl border p-4 ${
        worst === "down" ? "border-down/20 bg-down/10" : "border-warn/20 bg-warn/10"
      }`}
      role="status"
    >
      {items.map((it) => {
        const { icon: Icon, color } = DOWN_TONE[it.severity];
        return (
          <span key={it.title} className={`inline-flex min-w-0 items-center gap-1.5 ${color}`} title={it.full ?? it.detail}>
            <Icon size={18} className="shrink-0" aria-hidden />
            <span className="text-sm font-semibold whitespace-nowrap">{it.title}</span>
            {it.detail && <span className="min-w-0 truncate text-sm">{it.detail}</span>}
          </span>
        );
      })}
    </div>
  );
}
