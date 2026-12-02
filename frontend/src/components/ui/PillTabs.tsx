import { useArrowNav } from "../../lib/arrowNav";

/** Tab pill bersama (arah prototipe 2026-12-02): tab aktif terisi cobalt,
 *  nonaktif kartu putih berbingkai tipis. Barisnya bisa digeser menyamping
 *  di mobile dan tiap tab target sentuh 44px. Dipakai Detail OLT, Speed
 *  Profile, Splitters & Zone, dan Graph Data supaya gaya tab tidak ditulis
 *  ulang per halaman. Keyboard: satu perhentian Tab, panah/Home/End
 *  berpindah sekaligus mengaktifkan (prototipe putaran 12). */
export function PillTabs<T extends string>({
  tabs, value, onChange, label,
}: {
  tabs: readonly { value: T; label: string }[];
  value: T;
  onChange: (next: T) => void;
  label: string;
}) {
  const itemProps = useArrowNav(tabs.map((t) => t.value), value, onChange);
  return (
    <div
      role="tablist"
      aria-label={label}
      className="flex gap-2 overflow-x-auto pb-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
    >
      {tabs.map((t) => (
        <button
          key={t.value}
          type="button"
          role="tab"
          aria-selected={value === t.value}
          {...itemProps(t.value)}
          onClick={() => onChange(t.value)}
          className={`min-h-11 shrink-0 rounded-full border px-4 text-sm whitespace-nowrap transition-colors duration-150 ease-out motion-reduce:transition-none ${
            value === t.value
              ? "border-brand bg-brand font-semibold text-on-fiber"
              : "border-subtle bg-surface font-medium text-muted hover:border-strong hover:text-ink"
          }`}
        >
          {t.label}
        </button>
      ))}
    </div>
  );
}
