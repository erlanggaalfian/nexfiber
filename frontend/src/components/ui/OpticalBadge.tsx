import { RX_BUCKETS, SignalBar, rxBucket, type RxBucket } from "../data";

/** Warna TEKS angka sinyal memakai token status (DESIGN.md §15.4):
 *  warna bucket sinyal (`--signal-*`) sebagai teks gagal AA di tema
 *  terang, jadi teks memakai `--st-*`. Fair dan Weak sama-sama
 *  "mendekati ambang" (`--st-warn`); Critical dan LOS memakai
 *  `--st-down`. Warna bucket hanya untuk dot/bar (fill), bukan teks. */
const BUCKET_TEXT: Record<RxBucket, string> = {
  good: "text-up",
  fair: "text-warn",
  weak: "text-warn",
  critical: "text-down",
};

/** Badge nilai optik dBm (MISMATCH-03, DESIGN.md §8).
 *
 *  Satu-satunya komponen dBm baru: ambang warna TIDAK ditulis di sini —
 *  `rxBucket` + `RX_BUCKETS` dari `components/data.tsx` adalah kanonik
 *  (sama dengan `rx_bucket()` backend, DESIGN §3 / DECISIONS.md:
 *  Good -8 s/d -25, Fair -25 s/d -27, Weak -27 s/d -28,
 *  Critical <= -28 atau > -8, LOS tanpa nilai). Jangan buat tabel
 *  ambang kedua di mana pun.
 *
 *  Bentuk: titik 6px warna bucket + angka 1 desimal `.font-mono-num`
 *  (tabular-nums, DESIGN §4/§8) + label bucket opsional. `withBar`
 *  menambahkan bar 3 segmen `SignalBar` (data.tsx, motif §1) di depan
 *  angka — bar tidak pernah menggantikan angka.
 *
 *  `kind="tx"`: Tx power tidak punya bucket ambang di DESIGN.md, jadi
 *  dirender netral (teks ink, tanpa dot/bar/label) — hanya angka
 *  1 desimal; tanpa nilai tampil "—", bukan LOS. */
export function OpticalBadge({
  dbm,
  kind = "rx",
  withLabel = false,
  withBar = false,
  className = "",
}: {
  /** Nilai dBm; null = LOS (rx) atau tanpa bacaan (tx). */
  dbm: number | null;
  kind?: "rx" | "tx";
  /** Tampilkan label bucket ("Good", "Fair", ...) di samping angka. */
  withLabel?: boolean;
  /** Tampilkan bar 3 segmen SignalBar di depan angka (hanya rx). */
  withBar?: boolean;
  className?: string;
}) {
  if (kind === "tx") {
    return (
      <span
        className={`inline-flex items-center gap-1.5 font-mono-num text-ink ${className}`}
        title={dbm === null ? "Tx: tanpa bacaan" : `Tx ${dbm.toFixed(1)} dBm`}
      >
        {dbm === null ? "—" : dbm.toFixed(1)}
      </span>
    );
  }

  const bucket = rxBucket(dbm);
  const meta = bucket ? RX_BUCKETS[bucket] : null;
  const label = meta ? meta.label : "LOS";
  const textCls = bucket ? BUCKET_TEXT[bucket] : "text-down";
  const dotCls = meta ? meta.color : "bg-signal-los";
  const value = dbm === null ? "LOS" : dbm.toFixed(1);
  const title = dbm === null ? "Rx: LOS" : `Rx ${dbm.toFixed(1)} dBm (${label})`;

  if (withBar) {
    return (
      <span className={`inline-flex items-center gap-2 ${className}`} title={title}>
        <SignalBar dbm={dbm} />
        {withLabel && <span className={`text-sm ${textCls}`}>{label}</span>}
      </span>
    );
  }

  return (
    <span className={`inline-flex items-center gap-1.5 font-mono-num ${textCls} ${className}`} title={title}>
      <span aria-hidden className={`size-1.5 shrink-0 rounded-sm ${dotCls}`} />
      <span>{value}</span>
      {withLabel && <span>{label}</span>}
    </span>
  );
}
