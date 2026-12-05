import { useEffect, useRef, useState } from "react";
import { useArrowNav } from "../../lib/arrowNav";

/** Tab pill bersama (arah prototipe 2026-12-02): tab aktif terisi cobalt,
 *  nonaktif kartu putih berbingkai tipis. Barisnya bisa digeser menyamping
 *  di mobile dan tiap tab target sentuh 44px. Dipakai Detail OLT, Speed
 *  Profile, Splitters & Zone, dan Graph Data supaya gaya tab tidak ditulis
 *  ulang per halaman. Keyboard: satu perhentian Tab, panah/Home/End
 *  berpindah sekaligus mengaktifkan (prototipe putaran 12). */
/** Id tab dan panelnya dari satu sumber: nilai tab boleh memuat spasi
 *  ("Detail OLT"), id tidak boleh. Pemanggil memakai fungsi yang sama
 *  untuk id dan aria-labelledby panelnya. */
export const pillTabId = (prefix: string, value: string, kind: "tab" | "panel") =>
  `${prefix}-${value.toLowerCase().replace(/[^a-z0-9]+/g, "-")}-${kind}`;

export function PillTabs<T extends string>({
  tabs, value, onChange, label, idPrefix,
}: {
  tabs: readonly { value: T; label: string }[];
  value: T;
  onChange: (next: T) => void;
  label: string;
  /** Awalan id tab/panel: pemanggil yang membungkus isinya sebagai
   *  tabpanel meneruskannya supaya tab menunjuk panelnya lewat
   *  aria-controls dan panel menunjuk tabnya lewat aria-labelledby.
   *  Tanpa awalan, tab tidak mengklaim panel yang tidak ada. */
  idPrefix?: string;
}) {
  const itemProps = useArrowNav(tabs.map((t) => t.value), value, onChange);
  const listRef = useRef<HTMLDivElement>(null);
  const activeRef = useRef<HTMLButtonElement>(null);
  // Ganti tab terprogram (mis. "Lihat semua ONU" di tab Detail OLT)
  // melepas tombol pemicunya bersama isi tab lama, fokus jatuh ke
  // body dan pengguna keyboard kehilangan tempatnya. Bila fokus
  // memang hilang sesudah nilai berubah, pulihkan ke tab aktif;
  // klik dan panah sudah memegang fokus di tabnya, jadi tidak
  // diganggu. Render pertama tidak memindahkan fokus.
  const prevValue = useRef(value);
  useEffect(() => {
    const changed = prevValue.current !== value;
    prevValue.current = value;
    if (!changed) return;
    const active = document.activeElement;
    if (!active || active === document.body) activeRef.current?.focus();
  }, [value]);
  // Tab aktif harus selalu terlihat: deep-link ?tab= dan perpindahan
  // keyboard bisa menaruh pill aktif di luar layar mobile. Gulir hanya
  // wadahnya (bukan halaman) dan hanya bila pill belum utuh terlihat.
  useEffect(() => {
    const list = listRef.current;
    const btn = activeRef.current;
    if (!list || !btn) return;
    const left = btn.offsetLeft;
    const right = left + btn.offsetWidth;
    if (left < list.scrollLeft || right > list.scrollLeft + list.clientWidth) {
      const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      list.scrollTo({ left: left - (list.clientWidth - btn.offsetWidth) / 2, behavior: reduced ? "auto" : "smooth" });
    }
  }, [value]);
  // Pudar tepi mengikuti posisi gulir: sisi yang masih bisa digeser
  // memudar 48px supaya pill terpotong di tepi (mis. "Upli" pada
  // tangkapan Detail OLT mobile) larut sebagai petunjuk "geser untuk
  // melihat lagi", bukan teks rusak yang terpotong keras. Pudar 24px
  // lama terlalu sempit: teks pill masih terbaca terpotong. Tanpa
  // luapan, tanpa pudar.
  const [fade, setFade] = useState({ left: false, right: false });
  useEffect(() => {
    const list = listRef.current;
    if (!list) return;
    const update = () => {
      const max = list.scrollWidth - list.clientWidth;
      setFade({ left: list.scrollLeft > 4, right: list.scrollLeft < max - 4 });
    };
    update();
    list.addEventListener("scroll", update, { passive: true });
    const ro = new ResizeObserver(update);
    ro.observe(list);
    return () => { list.removeEventListener("scroll", update); ro.disconnect(); };
  }, [tabs]);
  const mask = `linear-gradient(to right, ${fade.left ? "transparent, black 48px" : "black"}, ${fade.right ? "black calc(100% - 48px), transparent" : "black"})`;
  return (
    <div
      ref={listRef}
      role="tablist"
      aria-label={label}
      // Bantalan tepi dan scroll-padding: pill pertama/terakhir tidak
      // menempel tepi wadah, dan pill aktif yang digulir ke tampilan
      // berhenti dengan ruang napas, bukan terpotong di tepi.
      className="flex gap-2 overflow-x-auto px-1 pt-1 pb-1 scroll-px-1 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
      style={{ maskImage: mask, WebkitMaskImage: mask }}
    >
      {tabs.map((t) => {
        const nav = itemProps(t.value);
        return (
          <button
            key={t.value}
            // Ref digabung: navigasi panah dan penanda pill aktif.
            ref={(el) => {
              nav.ref(el);
              if (value === t.value) activeRef.current = el;
            }}
            type="button"
            role="tab"
            id={idPrefix ? pillTabId(idPrefix, t.value, "tab") : undefined}
            /* Semua pemakai membungkus isi tab dalam SATU tabpanel
               bersama yang id-nya mengikuti tab aktif, jadi
               aria-controls tiap tab menunjuk panel yang benar-benar
               ada itu. Menunjuk id per tab membuat tab nonaktif
               mengklaim panel yang tidak pernah dirender. */
            aria-controls={idPrefix ? pillTabId(idPrefix, value, "panel") : undefined}
            aria-selected={value === t.value}
            tabIndex={nav.tabIndex}
            onKeyDown={nav.onKeyDown}
            onClick={() => onChange(t.value)}
            className={`min-h-11 shrink-0 rounded-full border px-4 text-sm whitespace-nowrap transition-colors duration-150 ease-out motion-reduce:transition-none ${
              value === t.value
                ? "border-brand bg-brand font-semibold text-on-fiber"
                : "border-subtle bg-surface font-medium text-muted hover:border-strong hover:text-ink"
            }`}
          >
            {t.label}
          </button>
        );
      })}
    </div>
  );
}
