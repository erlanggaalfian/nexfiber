import { useArrowNav } from "../../lib/arrowNav";

/** Kontrol segmented bersama untuk pilihan rentang/arah (prototipe
 *  putaran 13): semantik radiogroup, segmen aktif permukaan terang teks
 *  cobalt, panah kiri/kanan/Home/End berpindah sekaligus mengaktifkan,
 *  target sentuh 44px di mobile; di desktop segmen 40px setinggi
 *  tombol sm (putaran 66 menaikkan sm ke 40px; probe putaran 67
 *  menemukan segmen 36px lama tertinggal di bawah token itu), wadah
 *  44px sejajar PillTabs.
 *  Dipakai pemilih rentang grafik Detail ONU dan Graph Data. */
export function SegmentedControl<T extends string>({
  options, value, onChange, label, className = "",
}: {
  options: readonly { value: T; label: string }[];
  value: T;
  onChange: (next: T) => void;
  label: string;
  className?: string;
}) {
  const itemProps = useArrowNav(options.map((o) => o.value), value, onChange);
  return (
    <div
      role="radiogroup"
      aria-label={label}
      className={`flex w-full max-w-full rounded-full border border-subtle bg-surface p-[1px] sm:inline-flex sm:w-auto ${className}`}
    >
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          {...itemProps(o.value)}
          onClick={() => onChange(o.value)}
          /* Desktop 40px setinggi tombol sm + bantalan wadah 1px dua
             sisi + bingkai = 44px, sejajar PillTabs; mobile 44px. */
          /* transition (semua properti) + umpan tekan scale 0.98
             setoken Button dan PillTabs: segmen ini satu-satunya
             deret tombol radio rute fokus tanpa umpan tekan
             (DESIGN §2.1, putaran 194). */
          className={`min-h-11 min-w-0 flex-1 rounded-full px-1 text-sm whitespace-nowrap transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none active:scale-[0.98] sm:flex-none sm:px-3 lg:min-h-10 ${
            value === o.value
              ? "bg-brand-soft font-semibold text-brand-text"
              : "font-medium text-muted hover:text-ink"
          }`}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}
