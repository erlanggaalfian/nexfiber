import { useRef, type KeyboardEvent } from "react";

/** Navigasi panah bersama untuk grup tab/segmented (prototipe putaran
 *  12-13): satu perhentian Tab per grup (roving tabindex), panah kiri dan
 *  kanan serta Home dan End berpindah sekaligus mengaktifkan, fokus
 *  mengikuti pilihan aktif. Dipakai PillTabs dan SegmentedControl supaya
 *  perilaku keyboardnya tidak ditulis ulang per komponen. */
export function useArrowNav<T extends string>(
  values: readonly T[],
  value: T,
  onChange: (next: T) => void,
) {
  const refs = useRef(new Map<T, HTMLButtonElement>());
  const onKeyDown = (e: KeyboardEvent) => {
    const i = values.indexOf(value);
    let next: T | null = null;
    if (e.key === "ArrowRight") next = values[(i + 1) % values.length];
    else if (e.key === "ArrowLeft") next = values[(i - 1 + values.length) % values.length];
    else if (e.key === "Home") next = values[0];
    else if (e.key === "End") next = values[values.length - 1];
    if (next === null) return;
    e.preventDefault();
    onChange(next);
    refs.current.get(next)?.focus();
  };
  const itemProps = (v: T) => ({
    ref: (el: HTMLButtonElement | null) => {
      if (el) refs.current.set(v, el);
      else refs.current.delete(v);
    },
    tabIndex: v === value ? 0 : -1,
    onKeyDown,
  });
  return itemProps;
}
