import { Cpu } from "@phosphor-icons/react";
import { MobileCard, TableCard } from "../crud";
import { SectionHead } from "../ui/KpiCard";
import type { OltCard } from "../../lib/api";
import { pct } from "./oltFormat";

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
          /* "Tipe" dilebur ke kolom Slot (Tahap 3): slot di atas, tipe di
             bawah dalam sel yang sama. */
          columns={["Slot", { label: "Port", className: "text-right" }, { label: "HW", className: "hidden lg:table-cell" }, { label: "SW", className: "hidden lg:table-cell" }, { label: "CPU", className: "text-right" }, { label: "RAM", className: "text-right" }, "Status"]}
          card={(c) => (
            <MobileCard key={c.slot}>
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono-num font-medium">Slot {c.slot}</span>
                <span className="text-xs text-muted">{c.status ?? "—"}</span>
              </div>
              <p className="mt-1 truncate text-xs text-muted">{c.real_type ?? c.cfg_type ?? "—"}</p>
              <p className="mt-1 font-mono-num text-xs text-muted">
                Port {c.port_count ?? "—"} · CPU {pct(c.cpu_pct)} · RAM {pct(c.ram_pct)}
              </p>
            </MobileCard>
          )}
          empty="Data kartu belum tersinkron."
          loadingText="Memuat kartu ..."
          row={(c) => (
            <tr key={c.slot}>
              {/* Slot + tipe berpasangan (dokumen §5.3, Tahap 3): slot
                  mono-num semibold di atas, tipe kartu muted di bawah. */}
              <td>
                <span className="block font-mono-num text-sm font-semibold">{c.slot}</span>
                <span className="block text-xs text-muted">{c.real_type ?? c.cfg_type ?? "—"}</span>
              </td>
              <td className="font-mono-num text-right">{c.port_count ?? "—"}</td>
              <td className="hidden font-mono-num lg:table-cell">{c.hardware_version ?? "—"}</td>
              <td className="hidden font-mono-num lg:table-cell">{c.software_version ?? "—"}</td>
              <td className="font-mono-num text-right">{pct(c.cpu_pct)}</td>
              <td className="font-mono-num text-right">{pct(c.ram_pct)}</td>
              <td>{c.status ?? "—"}</td>
            </tr>
          )}
      />
    </section>
  );
}
