import { CircleNotch } from "@phosphor-icons/react";
import type { ButtonHTMLAttributes } from "react";

/* Precision Utility 2026-12-01. Aturan hover per keluarga: tombol isi
   (primary/fiber/destructive/dangerSolid) hover:opacity-90, tombol garis
   (secondary/danger) hover:bg-sunken, quiet hover:underline, ghost
   hover:bg-brand-soft. Teks di atas tombol isi memakai token on-accent
   (text-on-fiber/text-on-destructive) dari index.css (lolos AA di kedua
   tema). Nama varian dipertahankan semua (API tidak berubah):
   - `primary` kini = brand (dulu amber). Amber sebagai warna aksi
     berbahaya DIGANTI rose (`destructive`, lihat bawah); pemakaian
     `primary` untuk aksi berbahaya (Reboot/Resync, 4 tempat) HARUS
     dikonversi ke `destructive` di tahap 4/5 — jangan diam-diam di sini.
   - `fiber` = alias `primary` (brand), dipertahankan untuk pemanggil lama.
   - `danger` (garis) dan `dangerSolid` (isi) dipertahankan sebagai alias
     `destructive`; nama baru `destructive` adalah kanonik.
   - `ghost` = varian baru, setara quiet tanpa underline (hover tint).
   Tidak ada varian bernama amber; tampilan amber lama = `primary` lama. */
const VARIANTS = {
  fiber: "border border-brand bg-brand font-semibold text-on-fiber hover:opacity-90",
  primary: "border border-brand bg-brand font-semibold text-on-fiber hover:opacity-90",
  secondary: "border border-line bg-surface text-ink hover:bg-sunken",
  quiet: "text-brand hover:underline",
  ghost: "text-brand hover:bg-brand-soft",
  danger: "border border-destructive text-destructive hover:bg-sunken",
  /** Hapus pada baris tabel dan kartu: teks merah tenang sejajar aksi
   *  quiet di sebelahnya, tanpa bingkai yang berulang di setiap baris.
   *  Isyarat bahaya tetap dari warna teks dan dialog konfirmasi. */
  dangerQuiet: "text-destructive hover:underline",
  /** Aksi merusak sebagai tombol utama footer modal (acuan SmartOLT `btn-danger` terisi penuh).
   *  Rose (`--destructive`), pengganti amber untuk aksi berbahaya. */
  dangerSolid: "border border-destructive bg-destructive font-semibold text-on-destructive hover:opacity-90",
  destructive: "border border-destructive bg-destructive font-semibold text-on-destructive hover:opacity-90",
};
/* Tinggi md disamakan dengan isian form 42px (crud.input, filterInput,
   ModalShell.field): tombol dan isian yang sebaris di baris filter dan
   footer modal harus sejajar tepinya, bukan beda 2px. Di bawah lg
   (1024px, wilayah navigasi bawah DESIGN S9) semua tombol naik ke
   target sentuh 44px lewat min-height, termasuk tablet 768-1023px. */
const SIZES = { sm: "h-9 px-3 max-lg:min-h-11", md: "h-[42px] px-4 max-lg:min-h-11", lg: "h-11 px-5 max-lg:min-h-11" };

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

export function Button({ variant = "secondary", size = "md", busy, disabled, className = "", type = "button", children, ...rest }: Props) {
  // busy menyiratkan disabled: tombol sibuk tidak boleh bisa diklik
  // lagi hanya karena pemanggil lupa memasang disabled sendiri.
  return (
    <button type={type} aria-busy={busy || undefined} disabled={disabled || busy} className={`${buttonClass(variant, size)} ${className}`} {...rest}>
      {busy && <CircleNotch size={14} aria-hidden className="animate-spin motion-reduce:animate-none" />}
      {children}
    </button>
  );
}
