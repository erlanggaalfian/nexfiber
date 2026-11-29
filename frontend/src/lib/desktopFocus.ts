/** autoFocus hanya di desktop (Tahap 6, WIG): di mobile autoFocus memunculkan
 *  keyboard tiba-tiba saat modal/form dibuka. Satu sumber, dipakai ModalShell
 *  (Select/Radios/VlanMulti), ConfirmActionModal, dan AuthorizeOnu, supaya
 *  aturan "desktop saja" tidak disalin per file.
 *
 *  Desktop = lebar >=1024px (batas navigasi bawah DESIGN §9) dengan pointer
 *  presisi (mouse/trackpad). */
export function shouldAutoFocus(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false;
  return window.matchMedia("(min-width: 1024px) and (pointer: fine)").matches;
}
