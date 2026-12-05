import { WarningCircle } from "@phosphor-icons/react";

/** Galat auth sebagai banner tinted berikon di atas tombol, satu bentuk
 *  untuk Login, Setup, dan Ubah kata sandi. Tinggal di ui/ (bukan di
 *  pages/Login) supaya lib/auth.tsx bisa memakainya tanpa impor
 *  melingkar pages -> lib -> pages. */
export function AuthError({ message }: { message: string }) {
  if (!message) return null;
  return (
    <div role="alert" className="entrance mb-4 flex items-start gap-2.5 rounded-md border border-down/30 bg-down/10 px-3.5 py-3">
      <WarningCircle size={16} className="mt-px shrink-0 text-down" aria-hidden />
      <p className="text-sm text-down">{message}</p>
    </div>
  );
}
