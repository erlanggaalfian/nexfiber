import { useArrowNav } from "../../lib/arrowNav";

/** Kontrol segmented bersama untuk pilihan rentang/arah (prototipe
 *  putaran 13): semantik radiogroup, segmen aktif permukaan terang teks
 *  cobalt, panah kiri/kanan/Home/End berpindah sekaligus mengaktifkan,
 *  target sentuh 44px di mobile; di desktop segmen 36px di dalam wadah
 *  42px sejajar isian filter (probe putaran 39: segmen 32px lama
 *  terasa sempit dibanding tombol sm 36px di permukaan yang sama).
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
      className={`flex w-full max-w-full rounded-full border border-subtle bg-surface p-[2px] sm:inline-flex sm:w-auto ${className}`}
    >
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          {...itemProps(o.value)}
          onClick={() => onChange(o.value)}
          /* Desktop 36px + bantalan wadah 2px dua sisi + bingkai = 42px,
             sejajar isian filter di sebelahnya; mobile tetap 44px. */
          className={`min-h-11 min-w-0 flex-1 rounded-full px-1 text-sm whitespace-nowrap transition-colors duration-150 ease-out motion-reduce:transition-none sm:flex-none sm:px-3 lg:min-h-9 ${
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
