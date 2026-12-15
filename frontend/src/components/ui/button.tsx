import { CircleNotch } from "@phosphor-icons/react";
import { useEffect, useRef, type ButtonHTMLAttributes } from "react";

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
  /** Keadaan aktif kontrol filter (MultiFilter terpilih): tint
   *  brand yang sama dengan TonePill brand dan kepala filter
   *  mobile aktif, supaya filter aktif terbaca di desktop juga,
   *  bukan hanya dari angka kecil di labelnya. */
  brandSoft: "border border-brand-soft bg-brand-soft font-semibold text-brand-text hover:opacity-90",
  quiet: "text-brand-text hover:underline",
  ghost: "text-brand-text hover:bg-brand-soft",
  danger: "border border-destructive-text text-destructive-text hover:bg-sunken",
  /** Hapus pada baris tabel dan kartu: teks merah tenang sejajar aksi
   *  quiet di sebelahnya, tanpa bingkai yang berulang di setiap baris.
   *  Isyarat bahaya tetap dari warna teks dan dialog konfirmasi. */
  dangerQuiet: "text-destructive-text hover:underline",
  /** Aksi merusak sebagai tombol utama footer modal (acuan SmartOLT `btn-danger` terisi penuh).
   *  Rose (`--destructive`), pengganti amber untuk aksi berbahaya. */
  dangerSolid: "border border-destructive bg-destructive font-semibold text-on-destructive hover:opacity-90",
  destructive: "border border-destructive bg-destructive font-semibold text-on-destructive hover:opacity-90",
};
/* Tinggi md disamakan dengan isian form 42px (crud.input, filterInput,
   ModalShell.field): tombol dan isian yang sebaris di baris filter dan
   footer modal harus sejajar tepinya, bukan beda 2px. sm 40px (naik
   dari 36px putaran 66): aksi baris tabel dan tombol kecil mandiri
   mencapai patokan target sekitar 40px dan sejajar kontrol kepala
   h-10 (StatusPill, pemicu cari); baris tabel beraksi ikut lega
   setinggi baris identitas dua baris. Di bawah lg (1024px, wilayah
   navigasi bawah DESIGN S9) semua tombol naik ke target sentuh 44px
   lewat min-height, termasuk tablet 768-1023px. */
const SIZES = { sm: "h-10 px-3 max-lg:min-h-11", md: "h-[42px] px-4 max-lg:min-h-11", lg: "h-11 px-5 max-lg:min-h-11" };

type Props = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: keyof typeof VARIANTS;
  size?: keyof typeof SIZES;
  /** State sibuk (DESIGN §13): spinner 14px di kiri label, label tetap tampil.
   *  Satu tempat di sini, semua pemakai Button ikut. Pemanggil cukup mengisi
   *  `busy`, tanpa menulis spinner sendiri. buttonClass hanya merangkai class,
   *  jadi slot spinner tinggal di komponen ini. */
  busy?: boolean;
  /** Terhalang tetapi tetap bisa diklik: klik membuka dialog yang
   *  menjelaskan sebabnya. Warna muted, bukan opacity. */
  blocked?: boolean;
};

/* Aksi terhalang tetapi tetap bisa diklik (dialognya menjelaskan
   sebabnya; tooltip tombol disabled tidak pernah tampil, apalagi di
   sentuh). Isyarat visualnya warna muted berkontras penuh, bukan
   opacity: opacity 50 persen pada teks merah menghasilkan merah muda
   pudar yang terbaca seperti glitch dan gagal kontras. Keluarga isi
   (primary/destructive) tidak punya bentuk terhalang yang sah, jadi
   jatuh ke garis muted yang sama. Aksi teks terhalang (quiet,
   dangerQuiet) memakai garis bawah titik-titik: tanpa isyarat itu
   teks muted polos terbaca sama seperti tombol nonaktif yang inert,
   padahal kliknya membuka penjelasan (tangkapan Speed Profile
   putaran 54: "Simpan ke OLT" dan "Hapus" abu tanpa petunjuk bisa
   diklik). Keluarga berbingkai sudah terbaca sebagai tombol dari
   bingkainya, jadi tidak butuh garis bawah. */
const BLOCKED_VARIANTS: Record<keyof typeof VARIANTS, string> = {
  fiber: "border border-line bg-surface text-muted hover:bg-sunken",
  primary: "border border-line bg-surface text-muted hover:bg-sunken",
  secondary: "border border-line bg-surface text-muted hover:bg-sunken",
  brandSoft: "border border-line bg-surface text-muted hover:bg-sunken",
  quiet: "text-muted underline decoration-dotted underline-offset-4 hover:decoration-solid",
  ghost: "text-muted hover:bg-sunken",
  danger: "border border-line text-muted hover:bg-sunken",
  dangerQuiet: "text-muted underline decoration-dotted underline-offset-4 hover:decoration-solid",
  dangerSolid: "border border-line bg-surface text-muted hover:bg-sunken",
  destructive: "border border-line bg-surface text-muted hover:bg-sunken",
};

/* Keadaan nonaktif memakai permukaan muted berkontras penuh, bukan
   opacity: opacity 50 persen pada tombol isi brand menghasilkan biru
   pucat dengan teks putih setengah transparan yang gagal kontras dan
   terbaca seperti glitch (sama alasannya dengan BLOCKED_VARIANTS).
   Keluarga isi jatuh ke permukaan sunken bergaris, keluarga garis dan
   teks cukup berganti warna teks; hover dimatikan saat nonaktif. */
const DISABLED_VARIANTS: Record<keyof typeof VARIANTS, string> = {
  fiber: "disabled:border-line disabled:bg-sunken disabled:text-muted disabled:hover:opacity-100",
  primary: "disabled:border-line disabled:bg-sunken disabled:text-muted disabled:hover:opacity-100",
  secondary: "disabled:text-muted disabled:hover:bg-surface",
  brandSoft: "disabled:border-line disabled:bg-sunken disabled:text-muted disabled:hover:opacity-100",
  quiet: "disabled:text-muted disabled:hover:no-underline",
  ghost: "disabled:text-muted disabled:hover:bg-transparent",
  danger: "disabled:border-line disabled:text-muted disabled:hover:bg-transparent",
  dangerQuiet: "disabled:text-muted disabled:hover:no-underline",
  dangerSolid: "disabled:border-line disabled:bg-sunken disabled:text-muted disabled:hover:opacity-100",
  destructive: "disabled:border-line disabled:bg-sunken disabled:text-muted disabled:hover:opacity-100",
};

export const buttonClass = (variant: keyof typeof VARIANTS = "secondary", size: keyof typeof SIZES = "md", blocked = false, busy = false) =>
  `inline-flex items-center justify-center gap-1.5 rounded-md text-sm whitespace-nowrap transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none active:scale-[0.98] disabled:cursor-not-allowed disabled:active:scale-100 ${blocked ? BLOCKED_VARIANTS[variant] : VARIANTS[variant]} ${busy ? BUSY_VARIANTS[variant] : DISABLED_VARIANTS[variant]} ${SIZES[size]}`;

/* Sibuk dibedakan dari nonaktif murni: tombol sibuk keluarga isi tetap
   terisi penuh (spinner dan labelnya yang menandai keadaan), gaya
   muted hanya untuk nonaktif yang benar-benar inert. Kelas sibuk
   MENGGANTIKAN kelas nonaktif, bukan menumpuk di atasnya: urutan
   cascade Tailwind menaruh disabled:bg-sunken sesudah
   disabled:bg-brand dan disabled:text-on-fiber sesudah
   disabled:text-muted, jadi tumpukan lama menghasilkan teks putih
   di atas latar sunken pucat pada tombol isi yang sibuk (Update
   Dashboard terbaca hampir hilang di tangkapan terang, putaran 382).
   Keluarga garis/teks cukup mematikan hover-nya selagi sibuk. */
const BUSY_VARIANTS: Record<keyof typeof VARIANTS, string> = {
  fiber: "disabled:border-brand disabled:bg-brand disabled:text-on-fiber disabled:hover:opacity-100",
  primary: "disabled:border-brand disabled:bg-brand disabled:text-on-fiber disabled:hover:opacity-100",
  secondary: "disabled:hover:bg-surface",
  brandSoft: "disabled:hover:opacity-100",
  quiet: "disabled:hover:no-underline",
  ghost: "disabled:hover:bg-transparent",
  danger: "disabled:hover:bg-transparent",
  dangerQuiet: "disabled:hover:no-underline",
  dangerSolid: "disabled:border-destructive disabled:bg-destructive disabled:text-on-destructive disabled:hover:opacity-100",
  destructive: "disabled:border-destructive disabled:bg-destructive disabled:text-on-destructive disabled:hover:opacity-100",
};

export function Button({ variant = "secondary", size = "md", busy, blocked, disabled, className = "", type = "button", children, onFocus, onBlur, ...rest }: Props) {
  // busy menyiratkan disabled: tombol sibuk tidak boleh bisa diklik
  // lagi hanya karena pemanggil lupa memasang disabled sendiri.
  /* Menonaktifkan tombol yang sedang terfokus memindahkan fokus ke
     body di peramban, dan mengaktifkannya lagi tidak mengembalikan
     fokus itu: pengguna keyboard yang menekan Perbarui, Simpan, atau
     Gunakan GPS kehilangan tempatnya setiap kali tombolnya sibuk.
     Ingat tombol ini pernah terfokus, lalu pulihkan fokusnya saat
     sibuk selesai hanya bila fokus memang hilang ke body (pengguna
     yang sudah berpindah ke kontrol lain tidak diganggu: blur ke
     elemen lain menghapus ingatan ini lewat relatedTarget). */
  const ref = useRef<HTMLButtonElement>(null);
  const hadFocus = useRef(false);
  useEffect(() => {
    if (busy) return;
    const active = document.activeElement;
    if (hadFocus.current && (!active || active === document.body)) ref.current?.focus();
  }, [busy]);
  return (
    <button ref={ref} type={type} aria-busy={busy || undefined} disabled={disabled || busy}
            onFocus={(e) => { hadFocus.current = true; onFocus?.(e); }}
            onBlur={(e) => { if (e.relatedTarget) hadFocus.current = false; onBlur?.(e); }}
            className={`${buttonClass(variant, size, blocked, busy)} ${busy ? "[&>svg:not(.animate-spin)]:hidden" : ""} ${className}`} {...rest}>
      {/* Saat sibuk spinner menggantikan ikon anak langsung (mis.
          ArrowClockwise pada Perbarui Dashboard): tanpa ini dua
          ikon tampil berdampingan, terbukti di tangkapan skeleton
          Dashboard putaran 122. Teks tetap tampil. */}
      {busy && <CircleNotch size={14} aria-hidden className="animate-spin motion-reduce:animate-none" />}
      {children}
    </button>
  );
}
