import { Cpu } from "@phosphor-icons/react";
import { MobileCard, TableCard } from "../crud";
import { Bar } from "../data";
import { SectionHead } from "../ui/KpiCard";
import type { OltCard } from "../../lib/api";
import { pct } from "./oltFormat";

/** Label fungsi kartu dari tipe perangkat (prototipe putaran 12): tipe
 *  ZTE yang dikenal dipetakan, sisanya ditebak dari kata kunci nama tipe
 *  dan jatuh ke tipe apa adanya bila tidak dikenal. */
function cardFunction(c: OltCard): string | null {
  const t = (c.real_type ?? c.cfg_type ?? "").toUpperCase();
  if (!t) return null;
  if (t.startsWith("PRWH") || t.includes("POWER") || t.includes("PWR")) return "Kartu daya";
  if (t.startsWith("GTGO") || t.startsWith("GTGH") || t.includes("GPON") || t.includes("PON")) return "Kartu layanan GPON";
  if (t.startsWith("SCXN") || t.startsWith("SMXA") || t.startsWith("SMXB") || t.includes("CONTROL") || t.includes("MAIN") || t.includes("CTRL")) return "Kartu kontrol";
  if (t.startsWith("HUVQ") || t.includes("UPLINK") || t.includes("GEI") || t.includes("XGEI")) return "Kartu uplink";
  return null;
}

const isStandby = (c: OltCard) => (c.status ?? "").toLowerCase().includes("standby");
const isOffline = (c: OltCard) => (c.status ?? "").toLowerCase().includes("offline");
const isInservice = (c: OltCard) => {
  const s = (c.status ?? "").toLowerCase();
  return s.includes("inservice") || s.includes("in service") || s === "online" || s === "normal";
};

/** Status kartu sebagai pill Indonesia seragam (pola chip tautan uplink):
 *  nilai mentah perangkat seperti "inservice" tidak tampil apa adanya. */
function StatusCell({ c }: { c: OltCard }) {
  const pill = "inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium";
  if (isInservice(c)) {
    return (
      <span className={`${pill} border-up/20 bg-up/10 text-up`}>
        <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-up" />
        Aktif
      </span>
    );
  }
  if (isStandby(c)) {
    return (
      <span className={`${pill} border-subtle bg-subtle text-muted`}>
        <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-idle" />
        Cadangan
      </span>
    );
  }
  if (isOffline(c)) {
    return (
      <span className={`${pill} border-down/20 bg-down/10 text-down`}>
        <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-down" />
        Offline
      </span>
    );
  }
  // Status kosong atau kosakata perangkat yang belum dikenal: jujur
  // "Belum diketahui" seperti status port PON, nilai mentahnya tetap
  // bisa dilihat lewat tooltip untuk penelusuran.
  return (
    <span className={`${pill} border-subtle bg-subtle text-muted`} title={c.status ?? undefined}>
      <span aria-hidden className="h-1.5 w-1.5 rounded-full bg-idle" />
      Belum diketahui
    </span>
  );
}

/** Sel persen kartu dengan bar mini sewarna kartu metrik Monitoring
 *  (>=90 merah, >=75 kuning, selebihnya cobalt): beban kartu terbaca
 *  sekilas tanpa membuka tab Monitoring. Tanpa bacaan tampil strip,
 *  bukan bar kosong yang terbaca 0 persen. */
function PctCell({ value }: { value: number | null }) {
  if (value === null) return <span className="font-mono-num">—</span>;
  const tone = value >= 90 ? "bg-down" : value >= 75 ? "bg-warn" : "bg-brand";
  return (
    <span className="flex flex-col items-end gap-1.5">
      <span className="font-mono-num">{pct(value)}</span>
      <Bar pct={value} tone={tone} className="w-16" />
    </span>
  );
}

/** Tabel kartu/board OLT (tab Konfigurasi Detail OLT). Data sudah ada di
 *  detail OLT, jadi query-nya objek statis — bukan panggilan API sendiri. */
export function OltCardsTable({ cards }: { cards: OltCard[] }) {
  const query = {
    isPending: false, isError: false, error: null, data: cards, refetch: () => {},
  };
  return (
    /* Sama seperti Port PON: Panel hanya membungkus tabel, bingkainya dihapus
        supaya tidak ganda dengan kartu TableCard; judul dipertahankan polos. */
    <section className="entrance mb-4">
      <div className="mb-3">
        <SectionHead icon={<Cpu size={16} />} title="Kartu OLT" />
      </div>
      <TableCard
        query={query}
          /* "Tipe" dilebur ke kolom Slot (Tahap 3): slot di atas, tipe dan
             label fungsinya di bawah dalam sel yang sama. Lebar kolom tetap
             supaya tabel tidak renggang (prototipe putaran 12). */
          columns={[
            { label: "Slot", className: "w-[26%]" },
            { label: "Port", className: "w-[8%] text-right" },
            { label: "Versi HW", className: "hidden w-[14%] lg:table-cell" },
            { label: "Versi SW", className: "hidden w-[14%] lg:table-cell" },
            { label: "CPU", className: "w-[12%] text-right" },
            { label: "RAM", className: "w-[12%] text-right" },
            { label: "Status", className: "w-[14%]" },
          ]}
          card={(c) => (
            <MobileCard key={c.slot} className={isOffline(c) ? "opacity-60" : undefined}>
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono-num font-medium">Slot {c.slot}</span>
                <span className="text-xs text-muted"><StatusCell c={c} /></span>
              </div>
              <p className="mt-1 truncate text-xs text-muted">
                {c.real_type ?? c.cfg_type ?? "—"}{cardFunction(c) ? ` · ${cardFunction(c)}` : ""}
              </p>
              <p className="mt-1 font-mono-num text-xs text-muted">
                Port {c.port_count ?? "—"} · CPU {pct(c.cpu_pct)} · RAM {pct(c.ram_pct)}
              </p>
              {/* Versi HW/SW kolom desktop tidak boleh hilang di mobile:
                  kartu mobile satu-satunya permukaan kartu di layar kecil. */}
              {(c.hardware_version || c.software_version) && (
                <p className="mt-1 font-mono-num text-xs text-muted">
                  HW {c.hardware_version ?? "—"} · SW {c.software_version ?? "—"}
                </p>
              )}
            </MobileCard>
          )}
          empty="Data kartu belum tersinkron."
          loadingText="Memuat kartu…"
          row={(c) => (
            <tr key={c.slot} className={isOffline(c) ? "opacity-60" : undefined}>
              {/* Slot + tipe berpasangan (dokumen §5.3, Tahap 3): slot
                  mono-num semibold di atas, tipe dan fungsi muted di bawah. */}
              <td>
                <span className="block font-mono-num text-sm font-semibold">{c.slot}</span>
                <span className="block text-xs text-muted">
                  {c.real_type ?? c.cfg_type ?? "—"}{cardFunction(c) ? ` · ${cardFunction(c)}` : ""}
                </span>
              </td>
              <td className="font-mono-num text-right">{c.port_count ?? "—"}</td>
              <td className="hidden font-mono-num lg:table-cell">{c.hardware_version ?? "—"}</td>
              <td className="hidden font-mono-num lg:table-cell">{c.software_version ?? "—"}</td>
              <td className="text-right"><PctCell value={c.cpu_pct} /></td>
              <td className="text-right"><PctCell value={c.ram_pct} /></td>
              <td><StatusCell c={c} /></td>
            </tr>
          )}
      />
    </section>
  );
}
