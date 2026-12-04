import { RX_BUCKETS, fmt1, rxBucket, validRxDbm } from "../data";

/** Warna teks angka sinyal datang dari `RX_BUCKETS.text` bersama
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
 *  opsional, di atas latar tint lembut bucket. Bar segmen sinyal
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
  /** Status ONU (statusKey). Tanpa bacaan Rx pada ONU yang mati (status
   *  selain `los`) tampil "-" polos, bukan kapsul LOS: LOS hanya untuk
   *  serat putus (keputusan pemilik 2026-12-02). */
  status?: string;
  /** Tampilkan label bucket ("Good", "Fair", ...) di samping angka. */
  withLabel?: boolean;
  className?: string;
}) {
  if (kind === "tx" || kind === "neutral") {
    if (dbm === null) {
      return (
        <span className={`font-mono-num ${className}`} title={titleProp ?? "Tanpa bacaan"}>
          —
        </span>
      );
    }
    return (
      <span
        className={`inline-flex items-center gap-1.5 rounded-full border border-line bg-subtle px-2 py-0.5 font-mono-num text-xs font-medium text-ink ${className}`}
        title={titleProp ?? `${fmt1(dbm)} dBm`}
      >
        {/* Satuan kecil redup seperti satuan kecepatan Speed Profile
            (putaran 18): angka kapsul tidak lagi berdiri tanpa satuan
            di kolom Rx dan rata-rata sinyal PON. nowrap: satuan tidak
            boleh jatuh ke baris kedua di kolom sempit (tangkapan
            putaran 20: kapsul Configured tampil bertumpuk). */}
        <span className="whitespace-nowrap">{fmt1(dbm)} <span className="text-[10px] font-normal opacity-75">dBm</span></span>
      </span>
    );
  }

  // Nilai di luar rentang sah (validRxDbm bersama: -40 s/d di bawah 0)
  // adalah artefak tanpa bacaan, bukan angka yang boleh dicetak:
  // pill LOS hanya untuk status los, keadaan lain tampil strip.
  if (!validRxDbm(dbm)) {
    if (status !== "los") {
      // Sama persis dengan tampilan Rx OLT tanpa bacaan: "—" polos mewarisi
      // ukuran dan warna teks selnya, bukan hyphen kecil abu-abu.
      return (
        <span className={`font-mono-num ${className}`} title="Rx: tanpa bacaan">
          —
        </span>
      );
    }
    return (
      <span className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono-num text-xs font-medium ${pillFor("bg-signal-los")} text-down ${className}`} title="Rx: LOS">
        <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-signal-los" />
        <span>LOS</span>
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

  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 font-mono-num text-xs font-medium ${pill} ${textCls} ${className}`} title={title}>
      <span aria-hidden className={`size-1.5 shrink-0 rounded-full ${dotCls}`} />
      <span className="whitespace-nowrap">{value} <span className="text-[10px] font-normal opacity-75">dBm</span></span>
      {withLabel && <span>{label}</span>}
    </span>
  );
}
