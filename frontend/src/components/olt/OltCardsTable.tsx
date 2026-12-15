import { Cpu } from "@phosphor-icons/react";
import { MetaSegments, MobileCard, TableCard, cardMetaFirst, cardMetaNext, cardTitle, cellSub, dashSr, orDashSr, monoBreak, monoRight, mutedText, mutedTextXs, strongInk } from "../crud";
import { Bar, PctValue, cardStatusKind, fmtDateTime, loadTone, nf, pluralUnit } from "../data";
import { TabHead } from "./TabHead";
import { Button } from "../ui/button";
import type { OltCard } from "../../lib/api";
import { TonePill } from "../ui/StatusBadge";

/** Label fungsi kartu dari tipe device (prototipe putaran 12): tipe
 *  ZTE yang dikenal dipetakan, sisanya ditebak dari kata kunci nama tipe
 *  dan jatuh ke tipe apa adanya bila tidak dikenal. */
function cardFunction(c: OltCard): string | null {
  const t = (c.real_type ?? c.cfg_type ?? "").toUpperCase();
  if (!t) return null;
  if (t.startsWith("PRWH") || t.includes("POWER") || t.includes("PWR")) return "Power card";
  if (t.startsWith("GTGO") || t.startsWith("GTGH") || t.includes("GPON") || t.includes("PON")) return "GPON service card";
  if (t.startsWith("SCXN") || t.startsWith("SMXA") || t.startsWith("SMXB") || t.includes("CONTROL") || t.includes("MAIN") || t.includes("CTRL")) return "Control card";
  if (t.startsWith("HUVQ") || t.includes("UPLINK") || t.includes("GEI") || t.includes("XGEI")) return "Uplink card";
  return null;
}

/* Klasifikasi status kartu memakai cardStatusKind bersama
   (putaran 287) supaya tabel ini, strip kesehatan, dan
   kepala grup PON tidak mengklasifikasikan token yang
   sama dengan hasil berbeda. */
const isStandby = (c: OltCard) => cardStatusKind(c.status) === "standby";
const isOffline = (c: OltCard) => cardStatusKind(c.status) === "offline";
const isInservice = (c: OltCard) => cardStatusKind(c.status) === "active";

/** Status kartu sebagai TonePill bersama: nilai mentah device
 *  seperti "inservice" tidak tampil apa adanya. */
function StatusCell({ c }: { c: OltCard }) {
  if (isInservice(c)) return <TonePill tone="up">Active</TonePill>;
  if (isStandby(c)) return <TonePill tone="idle">Standby</TonePill>;
  if (isOffline(c)) return <TonePill tone="down">Offline</TonePill>;
  // Status kosong atau kosakata device yang belum dikenal: jujur
  // "Belum diketahui", nilai mentahnya tetap di tooltip dan salinan
  // sr-only (putaran 207): title saja tidak terbaca pembaca layar
  // maupun sentuhan, padahal nilai mentah itulah bahan penelusuran
  // kosakata firmware baru.
  return (
    <TonePill tone="idle" title={c.status ?? undefined}>
      Unknown{c.status ? <span className="sr-only"> (device status: {c.status})</span> : null}
    </TonePill>
  );
}

/** Sel persen kartu dengan bar mini sewarna kartu metrik Monitoring
 *  (ambang loadTone bersama): beban kartu terbaca sekilas tanpa
 *  membuka tab Monitoring. Tanpa bacaan tampil strip, bukan bar
 *  kosong yang terbaca 0 persen. */
function PctCell({ value }: { value: number | null }) {
  /* Tanpa bacaan tampil Dash redup bersama seperti strip
     kosong tabel lain (putaran 154/155): strip tinta mono
     terbaca seperti nilai persen terukur. */
  if (value === null) return dashSr("not read yet");
  const tone = loadTone(value);
  return (
    <span className="flex flex-col items-end gap-1.5">
      {/* Persen PctValue bersama (putaran 165), bukan pemisahan
          pct inline ber spasi sebelum % yang menyalin tokennya. */}
      <PctValue value={value} />
      {/* Bar lebih lebar (w-24 menjadi w-36, putaran 18): kolom CPU
          dan RAM lebar, bar 96px menyisakan ruang kosong besar dan
          beban antar kartu sulit dibandingkan sekilas. */}
      <Bar pct={value} tone={tone} className="w-32" />
    </span>
  );
}

/** Tabel kartu/board OLT (tab Konfigurasi Detail OLT). Data sudah ada di
 *  detail OLT, jadi query-nya objek statis — bukan panggilan API sendiri. */
export function OltCardsTable({ cards, onSync, syncing = false, inactive = false, lastSyncAt = null, invalidCount = 0 }: {
  cards: OltCard[];
  /** Cap sinkron terakhir OLT: daftar kosong sesudah sinkron
      bukan "belum disinkronkan" (putaran 289). */
  lastSyncAt?: string | null;
  /* Kartu JSONB tidak valid yang dilewati backend (putaran 322):
     kosongnya daftar bisa berarti kartu terbaca tetapi rusak,
     dan daftar terisi bisa parsial tanpa nota ini. */
  invalidCount?: number;
  /** Aksi keadaan kosong: data kartu hanya tiba lewat Sinkronkan
      kepala halaman (tab ini khusus pengelola). */
  onSync?: () => void; syncing?: boolean;
  /* OLT nonaktif: sinkron terhalang berpenjelasan di kepala
     halaman (putaran 273). */
  inactive?: boolean;
}) {
  const query = {
    isPending: false, isError: false, error: null, data: cards, refetch: () => {},
  };
  return (
    /* Sama seperti Port PON: Panel hanya membungkus tabel, bingkainya dihapus
        supaya tidak ganda dengan kartu TableCard; judul dipertahankan polos.
        Tanpa margin bawah: akar tab lain tidak membawa margin ekor,
        ruang bawah halaman milik Layout (putaran 139). */
    <section className="entrance">
      <TabHead title="OLT Cards" />
      {invalidCount > 0 && cards.length > 0 && (
        <p className={`mb-6 ${mutedText}`} role="status">
          <span className="font-mono-num">{nf.format(invalidCount)}</span> card {pluralUnit("record", invalidCount)} from the last sync could not be read and {invalidCount === 1 ? "is" : "are"} not shown. Sync again to re-read the OLT cards.
        </p>
      )}
      <TableCard
        caption="OLT card list"
        query={query}
        /* Sel Slot dua baris (slot lh18 + subbaris mt-0.5 2px
           + tipe lh16 = 36px, subbaris setoken sel berpasangan
           putaran 178-179) membuat pitch baris 63px (36 +
           bantalan td 26 + garis 1px); kartu mobile berblok
           metrik CPU/RAM
           setinggi 193px (bantalan 42 + kepala 22 + tipe 26 +
           Port 22 + metrik 45 + versi 36; blok metrik dan versi
           ber-mt-4 token 16px putaran 175). Bar tall dan kartu
           lama menyimpang 2px per baris/kartu (putaran 151,
           garis sel putaran 156).
           Bawaan skeleton 112px dan bar satu baris membuat
           daftar ini menyusut ratusan px saat data tiba
           (putaran 139). */
        skeletonRowClass="h-[59px]"
        cardSkeletonHeight={193}
          /* "Tipe" dilebur ke kolom Slot (Tahap 3): slot di atas, tipe dan
             label fungsinya di bawah dalam sel yang sama. Lebar kolom tetap
             supaya tabel tidak renggang (prototipe putaran 12). */
          /* HW/SW Version 11% sejak putaran 249: kepala dua
             katanya butuh ±104px termasuk bantalan sel, 10%
             lama (94px di lg) mematahkannya dua baris sementara
             kepala lain sebaris; ruangnya dari CPU/RAM 18%
             menjadi 17% (160px, tetap di atas kebutuhan nilai
             persen + bar ±142px). */
          columns={[
            { label: "Slot", className: "w-[20%]" },
            { label: "Ports", className: "w-[8%] text-right" },
            { label: "HW Version", className: "hidden w-[11%] lg:table-cell" },
            { label: "SW Version", className: "hidden w-[11%] lg:table-cell" },
            { label: "CPU", className: "w-[17%] text-right" },
            { label: "RAM", className: "w-[17%] text-right" },
            /* Status 12%: pill "Belum diketahui" tidak meluber keluar
               sel (9% lama lebih sempit dari pill-nya di lebar lg). */
            { label: "Status", className: "w-[16%] text-center" },
          ]}
          /* Kartu dan baris offline tidak diredupkan opacity: teks
             muted di 60% gagal kontras AA (alasan yang sama dengan
             keadaan nonaktif tombol). Pill Offline membawa keadaannya. */
          card={(c) => (
            <MobileCard key={c.slot}>
              {/* Kepala kartu gap-3 dan judul ke meta 8px setoken
                  ritme kartu mobile lain (putaran 92/137): gap-2
                  dan mt-1.5 lama membuat kartu ini lebih rapat
                  dari kartu tab sebelahnya (putaran 139). */}
              <div className="flex items-center justify-between gap-3">
                {/* Judul cardTitle bersama (putaran 235): kata Slot
                    sans, nomor mono (putaran 163). Pembungkus tetap
                    items-center karena judul Slot selalu sebaris
                    dengan statusnya, bukan judul membungkus pola
                    MobileCardHead. */}
                <span className={cardTitle}>Slot <span className="font-mono-num">{c.slot}</span></span>
                <span className={mutedTextXs}><StatusCell c={c} /></span>
              </div>
              {/* Tipe membungkus penuh: di sentuhan tidak ada tooltip
                  untuk memulihkan teks yang terpotong elipsis. */}
              <p className={cardMetaFirst}>
                <MetaSegments segments={[
                  <span key="t" className="whitespace-nowrap">{(c.real_type ?? c.cfg_type) ? <span className="font-mono-num">{c.real_type ?? c.cfg_type}</span> : dashSr("card type not read yet")}</span>,
                  ...(cardFunction(c) ? [<span key="f" className="break-words">{cardFunction(c)}</span>] : []),
                ]} />
              </p>
              {/* Antar meta 4px seperti kartu mobile lain: mt-2
                  lama membuat dua baris meta kartu ini berjarak
                  dua kali ritme saudaranya (putaran 139). */}
              <p className={cardMetaNext}>
                Ports <span className="font-mono-num text-ink">{orDashSr(c.port_count, "port count not read yet")}</span>
              </p>
              {/* CPU/RAM memakai pola kartu metrik Monitoring (label,
                  angka, bar Bar yang sama) dalam bentuk mini dua kolom,
                  bukan angka teks saja: beban kartu terbaca sekilas di
                  mobile seperti di tabel desktop. Tanpa bacaan tampil
                  strip tanpa bar, bukan bar kosong 0 persen. */}
              {/* Distance ubin 16px setoken pasangan ubin Rx dan grid
                  ubin lain: gap-3 lama tertinggal dari sapuan
                  token yang sama (putaran 139). */}
              <div className="mt-4 grid grid-cols-2 gap-4">
                {([["CPU", c.cpu_pct], ["RAM", c.ram_pct]] as const).map(([label, value]) => (
                  <div key={label}>
                    <p className={mutedTextXs}>
                      {label} {value === null ? dashSr("not read yet") : <span className={strongInk}><PctValue value={value} /></span>}
                    </p>
                    {value !== null && <Bar pct={value} tone={loadTone(value)} className="mt-1.5 w-full" />}
                  </div>
                ))}
              </div>
              {/* Versi HW/SW kolom desktop tidak boleh hilang di mobile:
                  kartu mobile satu-satunya permukaan kartu di layar kecil.
                  Barisnya selalu tampil, juga bila kedua versi belum
                  terbaca: menyembunyikan baris utuh saat keduanya kosong
                  membuat keadaan itu terbaca belum diketahui, padahal
                  kolom desktopnya strip version not read yet per versi
                  (putaran 615). */}
              <p className={`mt-4 ${mutedTextXs} leading-relaxed`}>
                <MetaSegments segments={[
                  <span key="hw">HW Version {c.hardware_version ? <span className={monoBreak}>{c.hardware_version}</span> : dashSr("version not read yet")}</span>,
                  <span key="sw">SW Version {c.software_version ? <span className={monoBreak}>{c.software_version}</span> : dashSr("version not read yet")}</span>,
                ]} />
              </p>
            </MobileCard>
          )}
          empty={invalidCount > 0
            ? `The card data read at the last sync could not be used (${nf.format(invalidCount)} invalid card ${pluralUnit("record", invalidCount)}). Sync again to re-read the OLT cards.`
            : lastSyncAt ? `No cards were read at the last sync (${fmtDateTime(lastSyncAt)}). Sync again to re-read the OLT cards.` : "Card data has not been synced yet. Sync to read the OLT cards."}
          emptyIcon={<Cpu size={22} aria-hidden />}
          emptyAction={onSync ? (
            <Button variant="fiber" blocked={inactive} busy={syncing} onClick={onSync}
                    aria-label={inactive ? "Sync: this OLT is inactive, enable it in OLT Management first" : undefined}>Sync</Button>
          ) : undefined}
          loadingText="Loading cards…"
          row={(c) => (
            <tr key={c.slot}>
              {/* Slot + tipe berpasangan (dokumen §5.3, Tahap 3): slot
                  mono-num semibold di atas, tipe dan fungsi muted di bawah. */}
              <td>
                <span className="block font-mono-num text-sm font-semibold">{c.slot}</span>
                <span className={cellSub}>
                  <MetaSegments segments={[
                    <span key="t" className={monoBreak}>{(c.real_type ?? c.cfg_type) ? c.real_type ?? c.cfg_type : dashSr("card type not read yet")}</span>,
                    ...(cardFunction(c) ? [<span key="f" className="break-words">{cardFunction(c)}</span>] : []),
                  ]} />
                </span>
              </td>
              <td className={monoRight}>{orDashSr(c.port_count, "port count not read yet")}</td>
              <td className={`hidden lg:table-cell ${monoBreak}`}>{orDashSr(c.hardware_version, "version not read yet")}</td>
              <td className={`hidden lg:table-cell ${monoBreak}`}>{orDashSr(c.software_version, "version not read yet")}</td>
              <td className="text-right"><PctCell value={c.cpu_pct} /></td>
              <td className="text-right"><PctCell value={c.ram_pct} /></td>
              <td className="text-center"><StatusCell c={c} /></td>
            </tr>
          )}
      />
    </section>
  );
}
