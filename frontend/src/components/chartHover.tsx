/** Popup hover grafik bersama (satu implementasi untuk grafik histori
 *  Detail ONU, LineChart Graph Data, dan grafik LIVE): pointer memilih
 *  sampel terdekat pada sumbu waktu nyata, garis penuntun digambar di
 *  SVG pemanggil, titik seri digambar sebagai elemen HTML bulat, dan
 *  popup HTML menampilkan waktu serta nilai tiap seri pada sampel itu.
 *  Nilai yang tidak terbaca pada sampel terpilih tampil strip, tidak
 *  diinterpolasi.
 *
 *  Sentuh: pilihan bertahan sesudah jari diangkat (popup tidak hanya
 *  berkedip) sampai ketukan di luar grafik atau tombol Esc. Popup
 *  dijepit ke dalam wadah berdasarkan lebar terukur, jadi tidak
 *  meluber tepi kanan pada lebar mobile.
 *
 *  Sampel terdekat yang lebih jauh dari ambang celah seri (gapMs)
 *  menyembunyikan popup: mengarahkan pointer ke tengah celah panjang
 *  tidak melompat ke sampel di tepi celah.
 */
import { useEffect, useLayoutEffect, useRef, useState } from "react";

function nearestIdx(times: number[], tStart: number, tEnd: number, frac: number, gapMs?: number): number | null {
  if (tEnd === tStart) return null;
  const target = tStart + Math.min(1, Math.max(0, frac)) * (tEnd - tStart);
  let best: number | null = null;
  let bestD = Infinity;
  times.forEach((t, i) => {
    if (!Number.isFinite(t)) return;
    const d = Math.abs(t - target);
    if (d < bestD) { bestD = d; best = i; }
  });
  if (best !== null && gapMs !== undefined && bestD > gapMs) return null;
  return best;
}

function stepIdx(times: number[], cur: number | null, dir: 1 | -1): number | null {
  const valid = times.map((t, i) => (Number.isFinite(t) ? i : -1)).filter((i) => i >= 0);
  if (valid.length === 0) return null;
  if (cur === null) return dir === 1 ? valid[0] : valid[valid.length - 1];
  const pos = valid.indexOf(cur);
  const next = pos === -1 ? 0 : Math.min(valid.length - 1, Math.max(0, pos + dir));
  return valid[next];
}

export type ChartHover = {
  idx: number | null;
  setIdx: (i: number | null) => void;
  ref: React.RefObject<HTMLDivElement | null>;
  /** Props wadah grafik: sebar ke div relatif yang membungkus SVG. */
  containerProps: {
    ref: React.RefObject<HTMLDivElement | null>;
    tabIndex: number;
    role: string;
    "aria-label": string;
    onPointerMove: (e: React.PointerEvent) => void;
    onPointerDown: (e: React.PointerEvent) => void;
    onPointerLeave: (e: React.PointerEvent) => void;
    onBlur: () => void;
    onFocus: () => void;
    onKeyDown: (e: React.KeyboardEvent) => void;
  };
};

/** Hook hover bersama. `resetKey` menandai identitas data atau rentang:
 *  berubah berarti pilihan lama dibuang (indeks lama menunjuk sampel
 *  lain). Grafik LIVE memberi resetKey stabil (serial) supaya titik
 *  baru tiap detik tidak membuang pilihan yang sedang dibaca. */
export function useChartHover({ times, tStart, tEnd, gapMs, resetKey, label }: {
  times: number[];
  tStart: number;
  tEnd: number;
  /** Ambang celah seri yang sama dengan pemutus garis seri itu. */
  gapMs?: number;
  resetKey: string;
  /** Nama grafik untuk petunjuk pembaca layar. */
  label: string;
}): ChartHover {
  const [idx, setIdxState] = useState<number | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  const pinnedRef = useRef(false);
  const setIdx = (i: number | null) => {
    if (i === null) pinnedRef.current = false;
    setIdxState(i);
  };

  useEffect(() => {
    pinnedRef.current = false;
    setIdxState(null);
  }, [resetKey]);

  // Pilihan sentuh yang terpaku dibuang oleh ketukan di luar grafik
  // atau Esc di mana pun, bukan oleh pointerleave sesudah jari diangkat.
  useEffect(() => {
    if (idx === null || !pinnedRef.current) return;
    const onDown = (e: PointerEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setIdx(null);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setIdx(null);
    };
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [idx]);

  const pick = (clientX: number, pointerType: string) => {
    const el = ref.current;
    if (!el) return;
    const r = el.getBoundingClientRect();
    if (r.width === 0) return;
    const i = nearestIdx(times, tStart, tEnd, (clientX - r.left) / r.width, gapMs);
    pinnedRef.current = pointerType === "touch" && i !== null;
    setIdxState(i);
  };

  return {
    idx,
    setIdx,
    ref,
    containerProps: {
      ref,
      tabIndex: 0,
      role: "application",
      "aria-label": `${label}. Use the left and right arrow keys to select a sample, Home and End for the first and last sample, Esc to close the details.`,
      onPointerMove: (e) => pick(e.clientX, e.pointerType),
      onPointerDown: (e) => pick(e.clientX, e.pointerType),
      onPointerLeave: (e) => {
        if (e.pointerType !== "touch" && !pinnedRef.current) setIdx(null);
      },
      onBlur: () => {
        if (!pinnedRef.current) setIdx(null);
      },
      onFocus: () => setIdxState((cur) => cur ?? stepIdx(times, null, -1)),
      onKeyDown: (e) => {
        if (e.key === "ArrowRight") { e.preventDefault(); setIdxState((cur) => stepIdx(times, cur, 1)); }
        else if (e.key === "ArrowLeft") { e.preventDefault(); setIdxState((cur) => stepIdx(times, cur, -1)); }
        // Home/End melompat ke sampel ujung: rentang sebulan punya
        // ratusan sampel, panah saja memaksa ratusan ketukan untuk
        // mencapai awal atau akhir grafik.
        else if (e.key === "Home") { e.preventDefault(); setIdxState(stepIdx(times, null, 1)); }
        else if (e.key === "End") { e.preventDefault(); setIdxState(stepIdx(times, null, -1)); }
        else if (e.key === "Escape") setIdx(null);
      },
    },
  };
}

/** Popup nilai sampel terpilih, dijepit ke dalam wadah grafik
 *  berdasarkan lebar terukur wadah dan popup (bukan ambang persen
 *  tetap), supaya tepi kanan mobile 390px tidak meluber. */
export function ChartPopup({ xPct, title, rows }: {
  xPct: number;
  title: string;
  rows: { dot: string; label: string; value: string }[];
}) {
  const popupRef = useRef<HTMLDivElement>(null);
  const [left, setLeft] = useState<number | null>(null);
  useLayoutEffect(() => {
    const el = popupRef.current;
    const parent = el?.offsetParent as HTMLElement | null;
    if (!el || !parent) return;
    const measure = () => {
      const pw = el.offsetWidth;
      const cw = parent.clientWidth;
      const xPx = (xPct / 100) * cw;
      const right = xPx + 10;
      const next = right + pw <= cw ? right : Math.max(0, Math.min(xPx - pw - 10, cw - pw));
      setLeft(Math.max(0, next));
    };
    measure();
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : null;
    ro?.observe(parent);
    return () => ro?.disconnect();
  }, [xPct, title, rows]);
  /* shadow-overlay, bukan shadow-lg: tema mereset namespace
     --shadow-* dan hanya mendefinisikan overlay/modal/card, jadi
     shadow-lg tidak menghasilkan CSS apa pun dan popup grafik ini
     satu-satunya overlay tanpa bayangan (putaran 527). */
  return (
    <div
      ref={popupRef}
      className="pointer-events-none absolute top-1 z-10 max-w-[calc(100%-8px)] rounded-lg border border-subtle bg-surface px-2.5 py-2 shadow-overlay"
      style={left === null
        ? { left: `${xPct}%`, transform: xPct > 55 ? "translateX(calc(-100% - 10px))" : "translateX(10px)" }
        : { left: `${left}px` }}
    >
      <p className="font-mono-num text-[11px] font-semibold whitespace-nowrap text-ink">{title}</p>
      {rows.map((r) => (
        <p key={r.label} className="mt-0.5 flex items-center gap-1.5 text-[11px] whitespace-nowrap text-muted">
          <span aria-hidden className={`inline-block size-2 shrink-0 rounded-full ${r.dot}`} />
          {r.label}
          {/* Sampel tanpa bacaan tampil strip redup bersalinan
              sr-only (putaran 215): strip mono tinta penuh
              terbaca seperti nilai terukur, padahal celah data
              tidak pernah diinterpolasi. */}
          {r.value === "—"
            ? <span className="font-mono-num font-medium text-muted">—<span className="sr-only"> no data at this sample</span></span>
            : <span className="font-mono-num font-medium text-ink">{r.value}</span>}
        </p>
      ))}
    </div>
  );
}

/** Titik seri pada grafik sebagai elemen HTML bulat terposisi persen.
 *  Lingkaran SVG di viewBox preserveAspectRatio none tampil elips
 *  lebar, jadi titik hover dan titik sampel tunggal memakai elemen
 *  ini di dalam wadah relatif yang sama dengan SVG. */
export function ChartDot({ xPct, yPct, className, ring = false }: {
  xPct: number;
  yPct: number;
  /** Kelas latar titik, mis. bg-fiber. */
  className: string;
  /** Cincin permukaan untuk titik hover supaya terbaca di atas garis. */
  ring?: boolean;
}) {
  return (
    <span
      aria-hidden
      className={`pointer-events-none absolute z-[5] ${ring ? "size-2.5" : "size-1.5"} -translate-x-1/2 -translate-y-1/2 rounded-full ${className} ${ring ? "ring-2 ring-surface" : ""}`}
      style={{ left: `${xPct}%`, top: `${yPct}%` }}
    />
  );
}

/** Pengumuman ringkas nilai titik terpilih untuk pembaca layar:
 *  waktu dan nilai seri yang sama dengan popup visual. */
export function ChartLiveRegion({ text }: { text: string }) {
  return (
    <span className="sr-only" aria-live="polite">{text}</span>
  );
}
