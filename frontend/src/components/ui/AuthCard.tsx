import { WaveSine } from "@phosphor-icons/react";
import type { FormEvent, ReactNode } from "react";
import { ThemeToggle } from "./ThemeToggle";
import { mutedText, mutedTextXs } from "../crud";

/** DESIGN 12.1: halaman auth simpel satu kartu di tengah layar, logo dan
 *  nama aplikasi terpusat di dalam kartu yang sama dengan formulirnya
 *  (perintah pemilik 2026-12-09: logo dan nama di kotakan yang sama,
 *  bukan melayang di atas kartu), label di atas isian, tombol utama
 *  penuh lebar, baris hak cipta di bawah kartu. Satu kartu untuk Login,
 *  Setup, dan layar wajib ganti password. Tombol toggle tema di sudut
 *  kanan atas halaman, memakai ThemeToggle yang sama dengan top bar
 *  desktop. Tinggal di ui/ supaya lib/auth memakainya tanpa siklus impor
 *  lewat halaman Login. */
/** Kepala kartu auth (putaran 237): judul terpusat dan
 *  subjudul muted di bawahnya, satu bentuk untuk Setup,
 *  layar wajib ganti password, dan cermin skeletonnya.
 *  Sebelumnya pasangan kelas yang sama ditulis tangan empat
 *  kali sehingga jarak judul ke isian pertama bisa menyimpang
 *  antar layar auth. Login tidak memakainya: judulnya
 *  sr-only tanpa subjudul terlihat (DESIGN 12.1). */
export function AuthHead({ title, subtitle }: { title: string; subtitle: string }) {
  return (
    <>
      <h1 className="mb-1 text-center text-lg font-semibold tracking-display text-ink">{title}</h1>
      <p className={`mb-6 text-center ${mutedText}`}>{subtitle}</p>
    </>
  );
}

export function AuthCard({ onSubmit, children }: { onSubmit: (e: FormEvent<HTMLFormElement>) => void; children: ReactNode }) {
  /* Ruang toggle tema fixed (44px di top-4) dicadangkan spacer
     atas ber-tinggi minimum, bukan bantalan atas tetap: bantalan
     68px lama (putaran 431, kartu Setup mobile 726px tidak
     ditimpa toggle) ikut menggeser grup kartu Login pendek
     26px ke bawah dari tengah layar mobile 390x844 (kartu mulai
     y207, ruang bawah 155px, putaran 457). Spacer flex-1 di
     atas dan bawah membagi sisa ruang sama rata untuk kartu
     pendek, dan tinggi minimum 52px di bawah sm hanya terpakai
     saat kartu tinggi sehingga jarak atasnya tetap 68px
     (16px bantalan + 52px spacer) seperti sebelumnya. Mulai sm
     kartu 400px terpusat jauh dari sudut, minimumnya nol. */
  return (
    <main className="flex min-h-dvh flex-col items-center bg-canvas px-4 py-4">
      <ThemeToggle className="fixed right-4 top-4" />
      <div aria-hidden className="min-h-[3.25rem] flex-1 sm:min-h-0" />
      {/* noValidate: pesan kosong/pattern ditangani submit dengan kalimat
          Indonesia, bukan tooltip validasi bawaan browser. */}
      <form noValidate onSubmit={onSubmit} className="entrance w-full max-w-[400px] rounded-card border border-subtle bg-surface p-7 shadow-modal sm:p-8">
        {/* Logo dan nama di dalam kartu yang sama dengan formulir
            (DESIGN §12.1, perintah pemilik 2026-12-09), hak cipta
            tetap di bawah kartu. */}
        <div className="mb-6 flex flex-col items-center text-center">
          <span className="flex size-14 items-center justify-center rounded-xl bg-brand text-on-fiber" aria-hidden>
            <WaveSine size={30} />
          </span>
          <p className="mt-4 text-xl font-semibold tracking-display text-ink">Nexfiber</p>
        </div>
        {children}
      </form>
      {/* mt-4, bukan mt-6: kartu Setup mobile 726px + spacer atas
          52px + hak cipta berjarak 24px membuat dokumen 850px pada
          viewport 390x844, gulir mati 6px padahal seluruh isi
          sudah terlihat (putaran 458). Jarak 16px tetap lega dan
          totalnya 842px, muat satu layar. */}
      <p className={`mt-4 ${mutedTextXs}`}>© {new Date().getFullYear()} Nexfiber</p>
      <div aria-hidden className="flex-1" />
    </main>
  );
}
