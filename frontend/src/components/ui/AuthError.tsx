import { WarningCircle } from "@phosphor-icons/react";

/** Galat auth sebagai banner tinted berikon di atas tombol, satu bentuk
 *  untuk Login, Setup, dan Ubah password. Tinggal di ui/ (bukan di
 *  pages/Login) supaya lib/auth.tsx bisa memakainya tanpa impor
 *  melingkar pages -> lib -> pages. */
export function AuthError({ message }: { message: string }) {
  if (!message) return null;
  return (
    /* Bentuk banner satu keluarga dengan banner nota halaman
       (rounded-xl px-4 py-3 sm:px-5, teks semibold, putaran
       111): rounded-md px-3.5 berteks polos lama membuat
       galat auth satu-satunya banner tinted bersudut dan
       berbobot beda. Ikon tetap (keputusan banner tinted
       berikon), jarak ikon ke teks gap-2.5 setoken baris
       berikon lain (putaran 181). */
    <div role="alert" className="entrance mb-4 flex items-start gap-2.5 rounded-xl border border-down/30 bg-down/10 px-4 py-3 sm:px-5">
      <WarningCircle size={16} className="mt-px shrink-0 text-down" aria-hidden />
      <p className="text-sm font-semibold text-down">{message}</p>
    </div>
  );
}
