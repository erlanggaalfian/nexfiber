import { RX_BUCKETS, fmt1, rxBucket, validRxDbm } from "../data";
import { unitMuted } from "../crud";

/** Warna teks angka signal datang dari `RX_BUCKETS.text` bersama
 *  (data.tsx): fill bucket sebagai teks gagal AA di tema terang, jadi
 *  tiap bucket membawa pasangan teksnya sendiri. Fair amber dan Weak
 *  oranye dibedakan supaya batas -27 terbaca juga di kapsul. */

/** Kapsul tint lembut dari warna fill bucket kanonik (RX_BUCKETS):
 *  bg 10% / border 20%. Diturunkan dari `meta.color` (`bg-signal-*`),
 *  bukan tabel ambang kedua — ambang tetap hanya di `rxBucket`. */
const pillFor = (fill: string) => `${fill}/10 ${fill.replace("bg-", "border-")}/20`;

/** Badge nilai optik dBm (MISMATCH-03, DESIGN.md §8, Precision Utility
 *  2026-12-01).
 *
 *  Satu-satunya komponen dBm baru: ambang warna TIDAK ditulis di sini —
 *  `rxBucket` + `RX_BUCKETS` dari `components/data.tsx` adalah kanonik
 *  (sama dengan `rx_bucket()` backend, DESIGN §3 / DECISIONS.md:
 *  Good -8 s/d -25, Fair -25 s/d -27, Weak -27 s/d -28,
 *  Critical <= -28 atau > -8, LOS tanpa nilai). Jangan buat tabel
 *  ambang kedua di mana pun.
 *
 *  Bentuk: kapsul ramping `text-xs font-medium px-2 py-0.5
 *  rounded-full` + titik 6px warna bucket + angka 1 desimal
 *  `.font-mono-num` (tabular-nums, DESIGN §4/§8) + label bucket
 *  opsional, di atas latar tint lembut bucket. Bar segmen signal
 *  (dulu `withBar` + `SignalBar` dari data.tsx) DIHAPUS 2026-12-01
 *  atas perintah pemilik: badge kini hanya dot + angka, lebih simpel.
 *
 *  `kind="tx"`: Tx power tidak punya bucket ambang di DESIGN.md, jadi
 *  dirender netral (kapsul subtle, teks ink, tanpa dot/bar/label) —
 *  hanya angka 1 desimal; tanpa nilai tampil "—", bukan LOS. */
export function OpticalBadge({
  dbm,
  kind = "rx",
  status,
  withLabel = false,
  plain = false,
  className = "",
  title: titleProp,
}: {
  /** Nilai dBm; null = LOS (rx) atau tanpa bacaan (tx/netral). */
  dbm: number | null;
  /** "neutral" untuk nilai dBm tanpa bucket Rx ONU (Rx OLT 1310nm,
   *  rata-rata PON): kapsul netral sama bentuknya dengan Rx ONU supaya
   *  kolom dBm satu bahasa, tanpa mengarang ambang baru. */
  kind?: "rx" | "tx" | "neutral";
  /** Tooltip varian netral/tx; bawaan menyebut nilai dBm-nya. */
  title?: string;
  /** Status ONU (statusKey). Tanpa bacaan Rx tampil strip polos untuk
   *  semua status termasuk LOS (keputusan pemilik 2026-12-04); status
   *  hanya membedakan tooltip. */
  status?: string;
  /** Tampilkan label bucket ("Good", "Fair", ...) di samping angka. */
  withLabel?: boolean;
  /** Bentuk polos tanpa kapsul: angka mono + satuan sans 11px, untuk
      kolom tabel sempit yang tidak memuat kapsul (putaran 163). */
  plain?: boolean;
  className?: string;
}) {
  if (kind === "tx" || kind === "neutral") {
    if (dbm === null) {
      /* Strip redup bahasa Dash bersama (putaran 100): strip sewarna
         tinta terbaca seperti nilai terukur, padahal ini ketiadaan
         bacaan; nilai kosong tabel lain selalu strip muted.
         Maknanya tidak boleh hanya di title (tidak diumumkan
         pembaca layar): salinan sr-only menyebut ketiadaan
         bacaannya seperti strip TempValue/PctValue (putaran 208). */
      return (
        <span className={`font-mono-num text-muted ${className}`} title={titleProp ?? "No reading"}>
          —<span className="sr-only"> no reading</span>
        </span>
      );
    }
    if (plain) {
      return (
        <span className={`whitespace-nowrap text-ink ${className}`} title={titleProp ?? `${fmt1(dbm)} dBm`}>
          <span className="font-mono-num">{fmt1(dbm)}</span> <span className={unitMuted}>dBm</span>
        </span>
      );
    }
    return (
      <span
        className={`inline-flex items-center gap-1.5 rounded-full border border-line bg-subtle px-2 py-0.5 font-mono-num text-xs font-medium text-ink ${className}`}
        title={titleProp ?? `${fmt1(dbm)} dBm`}
      >
        {/* Satuan kecil redup seperti satuan speed Speed Profile
            (putaran 18): angka kapsul tidak lagi berdiri tanpa satuan
            di kolom Rx dan rata-rata signal PON. nowrap: satuan tidak
            boleh jatuh ke baris kedua di kolom sempit (tangkapan
            putaran 20: kapsul Configured tampil bertumpuk). */}
        {/* Satuan sans 11px setoken satuan SpeedValue:
            satuan mono 10px lama satu-satunya satuan
            berhuruf mono di aplikasi (putaran 162). */}
        <span className="whitespace-nowrap">{fmt1(dbm)} <span className="font-sans text-[11px] font-normal opacity-75">dBm</span></span>
      </span>
    );
  }

  // Nilai di luar rentang sah (validRxDbm bersama: -40 s/d di bawah 0)
  // adalah artefak tanpa bacaan, bukan angka yang boleh dicetak.
  // Semua status tanpa bacaan tampil strip yang sama, termasuk LOS
  // (keputusan pemilik 2026-12-04: tulisan LOS tidak ditampilkan di
  // kolom Rx; status LOS tetap terbaca dari ikon status dan tooltip).
  if (!validRxDbm(dbm)) {
    /* Pembedaan LOS dan tanpa bacaan hanya di title: salinan
       sr-only membawa pembeda yang sama supaya strip ini tidak
       terbaca strip polos tanpa makna (putaran 208). Tampilan
       stripnya tidak berubah (keputusan pemilik 2026-12-04). */
    return (
      <span className={`font-mono-num text-muted ${className}`}
            title={status === "los" ? "Rx: LOS" : "Rx: no reading"}>
        —<span className="sr-only">{status === "los" ? " LOS, no reading" : " no reading"}</span>
      </span>
    );
  }

  const bucket = rxBucket(dbm);
  const meta = bucket ? RX_BUCKETS[bucket] : null;
  const label = meta ? meta.label : "LOS";
  const textCls = meta ? meta.text : "text-down";
  const dotCls = meta ? meta.color : "bg-signal-los";
  const pill = pillFor(dotCls);
  const value = fmt1(dbm);
  const title = `Rx ${fmt1(dbm)} dBm (${label})`;

  /* Label bucket tanpa withLabel hanya terbaca dari warna kapsul
     dan title: salinan sr-only menyebutkannya supaya nilai yang
     sama tidak kehilangan kelas signal-nya bagi pembaca layar
     dan mata yang tidak membedakan warna (putaran 208). */
  const srLabel = withLabel ? null : <span className="sr-only"> ({label})</span>;
  if (plain) {
    return (
      <span className={`whitespace-nowrap ${textCls} ${className}`} title={title}>
        <span className="font-mono-num">{value}</span> <span className="font-sans text-[11px] opacity-75">dBm</span>
        {withLabel && <span className="font-sans"> {label}</span>}
        {srLabel}
      </span>
    );
  }
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono-num text-xs font-medium ${pill} ${textCls} ${className}`} title={title}>
      <span aria-hidden className={`size-1.5 shrink-0 rounded-full ${dotCls}`} />
      <span className="whitespace-nowrap">{value} <span className="font-sans text-[11px] font-normal opacity-75">dBm</span></span>
      {withLabel && <span className="font-sans">{label}</span>}
      {srLabel}
    </span>
  );
}
