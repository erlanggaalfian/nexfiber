import { CircleNotch } from "@phosphor-icons/react";
import type { ButtonHTMLAttributes } from "react";

/* Aturan hover per keluarga: tombol isi (fiber/primary/dangerSolid) hover:opacity-90,
   tombol garis (secondary/danger) hover:bg-sunken, quiet hover:underline.
   Teks di atas tombol isi memakai token on-accent (text-on-fiber/text-on-amber/
   text-on-down) dari index.css: terang #ffffff, gelap tinta gelap (lolos AA
   di kedua tema). */
const VARIANTS = {
  fiber: "bg-fiber text-on-fiber font-semibold border border-fiber hover:opacity-90",
  primary: "bg-amber text-on-amber font-semibold border border-amber hover:opacity-90",
  secondary: "border border-line-strong text-ink hover:bg-sunken",
  quiet: "text-fiber hover:underline",
  danger: "border border-down text-down hover:bg-sunken",
  /** Aksi merusak sebagai tombol utama footer modal (acuan SmartOLT `btn-danger` terisi penuh).
   *  Teks memakai token on-down (Tahap 2; dulu dark:text-on-fiber, pengecualian
   *  §15.1 yang kini sudah diganti token khusus). */
  dangerSolid: "bg-down text-on-down font-semibold border border-down hover:opacity-90",
};
/* DESIGN §8: tinggi kontrol desktop 28/32/40px; di bawah 768px semua tombol
   naik ke target sentuh 48px (DESIGN §9) lewat min-height, bukan tinggi baru. */
const SIZES = { sm: "h-7 px-2 max-md:min-h-12", md: "h-8 px-3 max-md:min-h-12", lg: "h-10 px-4 max-md:min-h-12" };

type Props = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: keyof typeof VARIANTS;
  size?: keyof typeof SIZES;
  /** State sibuk (DESIGN §13): spinner 14px di kiri label, label tetap tampil.
   *  Satu tempat di sini, semua pemakai Button ikut. Pemanggil cukup mengisi
   *  `busy`, tanpa menulis spinner sendiri. buttonClass hanya merangkai class,
   *  jadi slot spinner tinggal di komponen ini. */
  busy?: boolean;
};

export const buttonClass = (variant: keyof typeof VARIANTS = "secondary", size: keyof typeof SIZES = "md") =>
  `inline-flex items-center justify-center gap-1.5 rounded-md text-sm whitespace-nowrap transition duration-150 ease-out motion-reduce:transition-none active:scale-[0.98] disabled:opacity-50 disabled:cursor-not-allowed disabled:active:scale-100 ${VARIANTS[variant]} ${SIZES[size]}`;

export function Button({ variant = "secondary", size = "md", busy, className = "", type = "button", children, ...rest }: Props) {
  return (
    <button type={type} aria-busy={busy || undefined} className={`${buttonClass(variant, size)} ${className}`} {...rest}>
      {busy && <CircleNotch size={14} aria-hidden className="animate-spin motion-reduce:animate-none" />}
      {children}
    </button>
  );
}
