import { Cpu } from "@phosphor-icons/react";
import { MobileCard, TableCard, orDash } from "../crud";
import { Bar, loadTone } from "../data";
import { TabHead } from "./TabHead";
import type { OltCard } from "../../lib/api";
import { pct } from "./oltFormat";
import { TonePill } from "../ui/StatusBadge";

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

/** Status kartu sebagai TonePill bersama: nilai mentah perangkat
 *  seperti "inservice" tidak tampil apa adanya. */
function StatusCell({ c }: { c: OltCard }) {
  if (isInservice(c)) return <TonePill tone="up">Aktif</TonePill>;
  if (isStandby(c)) return <TonePill tone="idle">Cadangan</TonePill>;
  if (isOffline(c)) return <TonePill tone="down">Offline</TonePill>;
  // Status kosong atau kosakata perangkat yang belum dikenal: jujur
  // "Belum diketahui", nilai mentahnya tetap di tooltip.
  return <TonePill tone="idle" title={c.status ?? undefined}>Belum diketahui</TonePill>;
}

/** Sel persen kartu dengan bar mini sewarna kartu metrik Monitoring
 *  (ambang loadTone bersama): beban kartu terbaca sekilas tanpa
 *  membuka tab Monitoring. Tanpa bacaan tampil strip, bukan bar
 *  kosong yang terbaca 0 persen. */
function PctCell({ value }: { value: number | null }) {
  if (value === null) return <span className="font-mono-num">—</span>;
  const tone = loadTone(value);
  return (
    <span className="flex flex-col items-end gap-1.5">
      <span className="font-mono-num">{pct(value)}</span>
      {/* Bar lebih lebar (w-24 menjadi w-36, putaran 18): kolom CPU
          dan RAM lebar, bar 96px menyisakan ruang kosong besar dan
          beban antar kartu sulit dibandingkan sekilas. */}
      <Bar pct={value} tone={tone} className="w-36" />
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
      <TabHead title="Kartu OLT" />
      <TableCard
        caption="Daftar kartu OLT"
        query={query}
          /* "Tipe" dilebur ke kolom Slot (Tahap 3): slot di atas, tipe dan
             label fungsinya di bawah dalam sel yang sama. Lebar kolom tetap
             supaya tabel tidak renggang (prototipe putaran 12). */
          columns={[
            { label: "Slot", className: "w-[21%]" },
            { label: "Port", className: "w-[7%] text-right" },
            { label: "Versi HW", className: "hidden w-[10%] lg:table-cell" },
            { label: "Versi SW", className: "hidden w-[10%] lg:table-cell" },
            { label: "CPU", className: "w-[20%] text-right" },
            { label: "RAM", className: "w-[20%] text-right" },
            /* Status 12%: pill "Belum diketahui" tidak meluber keluar
               sel (9% lama lebih sempit dari pill-nya di lebar lg). */
            { label: "Status", className: "w-[12%] text-center" },
          ]}
          /* Kartu dan baris offline tidak diredupkan opacity: teks
             muted di 60% gagal kontras AA (alasan yang sama dengan
             keadaan nonaktif tombol). Pill Offline membawa keadaannya. */
          card={(c) => (
            <MobileCard key={c.slot}>
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono-num font-semibold">Slot {c.slot}</span>
                <span className="text-xs text-muted"><StatusCell c={c} /></span>
              </div>
              {/* Tipe membungkus penuh: di sentuhan tidak ada tooltip
                  untuk memulihkan teks yang terpotong elipsis. */}
              <p className="mt-1.5 text-sm break-words text-muted" title={`${c.real_type ?? c.cfg_type ?? "—"}${cardFunction(c) ? ` · ${cardFunction(c)}` : ""}`}>
                {c.real_type ?? c.cfg_type ?? "—"}{cardFunction(c) ? ` · ${cardFunction(c)}` : ""}
              </p>
              <p className="mt-2 text-sm text-muted">
                Port <span className="font-mono-num text-ink">{orDash(c.port_count)}</span>
              </p>
              {/* CPU/RAM memakai pola kartu metrik Monitoring (label,
                  angka, bar Bar yang sama) dalam bentuk mini dua kolom,
                  bukan angka teks saja: beban kartu terbaca sekilas di
                  mobile seperti di tabel desktop. Tanpa bacaan tampil
                  strip tanpa bar, bukan bar kosong 0 persen. */}
              <div className="mt-3 grid grid-cols-2 gap-3">
                {([["CPU", c.cpu_pct], ["RAM", c.ram_pct]] as const).map(([label, value]) => (
                  <div key={label}>
                    <p className="text-xs text-muted">
                      {label} <span className="font-mono-num font-semibold text-ink">{pct(value)}</span>
                    </p>
                    {value !== null && <Bar pct={value} tone={loadTone(value)} className="mt-1.5 w-full" />}
                  </div>
                ))}
              </div>
              {/* Versi HW/SW kolom desktop tidak boleh hilang di mobile:
                  kartu mobile satu-satunya permukaan kartu di layar kecil. */}
              {(c.hardware_version || c.software_version) && (
                <p className="mt-3 font-mono-num text-xs break-words text-muted">
                  Versi HW {c.hardware_version ?? "—"} · Versi SW {c.software_version ?? "—"}
                </p>
              )}
            </MobileCard>
          )}
          empty="Data kartu belum tersinkron."
          emptyIcon={<Cpu size={22} aria-hidden />}
          loadingText="Memuat kartu…"
          row={(c) => (
            <tr key={c.slot}>
              {/* Slot + tipe berpasangan (dokumen §5.3, Tahap 3): slot
                  mono-num semibold di atas, tipe dan fungsi muted di bawah. */}
              <td>
                <span className="block font-mono-num text-sm font-semibold">{c.slot}</span>
                <span className="block text-xs break-words text-muted">
                  {c.real_type ?? c.cfg_type ?? "—"}{cardFunction(c) ? ` · ${cardFunction(c)}` : ""}
                </span>
              </td>
              <td className="font-mono-num text-right">{orDash(c.port_count)}</td>
              <td className="hidden font-mono-num lg:table-cell">{orDash(c.hardware_version)}</td>
              <td className="hidden font-mono-num lg:table-cell">{orDash(c.software_version)}</td>
              <td className="text-right"><PctCell value={c.cpu_pct} /></td>
              <td className="text-right"><PctCell value={c.ram_pct} /></td>
              <td className="text-center"><StatusCell c={c} /></td>
            </tr>
          )}
      />
    </section>
  );
}
