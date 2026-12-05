import { WaveSine } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useId, useState, type FormEvent, type ReactNode } from "react";
import { Navigate, useNavigate } from "react-router";
import { AuthError } from "../components/ui/AuthError";
import { Button } from "../components/ui/button";
import { ThemeToggle } from "../components/Layout";
import { input } from "../components/crud";
import { PasswordField } from "../components/onu/modals/ModalShell";

export { PasswordField };
import { api, getToken, setToken } from "../lib/api";
import { login } from "../lib/auth";
import { shouldAutoFocus } from "../lib/desktopFocus";

/** DESIGN 12.1: halaman auth simpel satu kartu di tengah layar, logo dan
 *  nama aplikasi terpusat di atas kartu, label di atas isian, tombol utama
 *  penuh lebar, baris hak cipta di bawah kartu. Satu kartu untuk Login dan
 *  Setup. Tombol toggle tema di sudut kanan atas halaman, memakai
 *  ThemeToggle yang sama dengan top bar desktop. */
export function AuthCard({ onSubmit, children }: { onSubmit: (e: FormEvent<HTMLFormElement>) => void; children: ReactNode }) {
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center bg-canvas p-4">
      <ThemeToggle className="fixed right-4 top-4" />
      {/* noValidate: pesan kosong/pattern ditangani submit dengan kalimat
          Indonesia, bukan tooltip validasi bawaan browser. */}
      <form noValidate onSubmit={onSubmit} className="entrance w-full max-w-[400px] rounded-card border border-subtle bg-surface p-7 shadow-modal sm:p-8">
        <div className="mb-6 flex flex-col items-center text-center">
          <span className="flex size-14 items-center justify-center rounded-xl bg-brand text-on-fiber" aria-hidden>
            <WaveSine size={30} />
          </span>
          <p className="mt-4 text-xl font-semibold tracking-display text-ink">Nexfiber</p>
        </div>
        {children}
      </form>
      <p className="mt-6 text-xs text-muted">© {new Date().getFullYear()} Nexfiber</p>
    </main>
  );
}

export function Field({ label, hint, error, id, ...rest }: { label: string; hint?: string; error?: string } & React.InputHTMLAttributes<HTMLInputElement>) {
  const autoId = useId();
  const fieldId = id ?? autoId;
  const hintId = hint ? `${fieldId}-hint` : undefined;
  const errorId = error ? `${fieldId}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;
  const required = rest.required !== false;
  return (
    <div className="mb-3.5">
      <label htmlFor={fieldId} className="mb-1.5 block text-sm font-semibold text-ink">
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </label>
      {/* Galat per isian sama seperti PasswordField: aria-invalid dan
          teks galat terhubung aria-describedby, bukan hanya banner
          umum yang tidak menyebut isian mana yang salah. */}
      <input required={required} aria-required={required || undefined} aria-invalid={error ? true : undefined}
             className={input} id={fieldId} aria-describedby={describedBy} {...rest} />
      {hint && <span id={hintId} className="mt-1.5 block text-xs text-muted">{hint}</span>}
      {error && <span id={errorId} className="mt-1.5 block text-xs text-down" role="alert">{error}</span>}
    </div>
  );
}

/** Pindahkan fokus ke isian yang galat sesudah kirim: banner saja
 *  membuat pengguna keyboard dan pembaca layar menebak isian mana
 *  yang harus diperbaiki. */
export function focusField(id: string) {
  document.getElementById(id)?.focus();
}

/** Galat auth satu bentuk untuk Login, Setup, dan Ubah kata sandi:
 *  komponennya di ui/AuthError, diteruskan dari sini supaya impor
 *  Setup tidak berubah. */
export { AuthError } from "../components/ui/AuthError";

export const useSetupNeeded = () =>
  useQuery({ queryKey: ["setup"], queryFn: () => api<{ needed: boolean }>("/api/auth/setup"), staleTime: Infinity });

/** Kerangka muat kartu auth selagi status setup awal diperiksa: bentuknya
 *  mengikuti formulir (bar label, bar isian 42px, bar petunjuk bila ada,
 *  tombol) supaya kartu tidak meloncat dan formulir masuk tidak berkedip
 *  sebelum pengalihan ke Setup pada instalasi baru. */
export function AuthSkeleton({ title, subtitle, fields, hints = false }: {
  title: string; subtitle: string; fields: number; hints?: boolean;
}) {
  return (
    <AuthCard onSubmit={(e) => e.preventDefault()}>
      <h1 className="mb-1 text-center text-lg font-semibold tracking-display text-ink">{title}</h1>
      <p className="mb-6 text-center text-sm text-muted">{subtitle}</p>
      <div aria-busy>
        {Array.from({ length: fields }, (_, i) => (
          <div key={i} className="mb-3.5">
            <div className="mb-1.5 h-4 w-28 rounded-sm bg-sunken" />
            <div className="h-[42px] rounded-md bg-sunken" />
            {hints && <div className="mt-1.5 h-3 w-2/3 rounded-sm bg-sunken" />}
          </div>
        ))}
        <div className="h-[42px] rounded-md bg-sunken" />
      </div>
    </AuthCard>
  );
}

/** Pesan error login mentah backend dipetakan ke kalimat umum Indonesia;
 *  pesan spesifik (mis. lockout dengan durasi) tampil apa adanya. */
export function mapLoginError(message: string): string {
  const m = message.toLowerCase();
  if (m.includes("username atau password") || m.includes("password salah") || m.includes("kredensial")) {
    return "Nama pengguna atau kata sandi salah.";
  }
  if (m.includes("nonaktif") || m.includes("dinonaktifkan") || m.includes("disabled") || m.includes("tidak aktif")) {
    return "Akun dinonaktifkan. Hubungi admin.";
  }
  return message;
}

export function Login() {
  const navigate = useNavigate();
  const setup = useSetupNeeded();
  const [error, setError] = useState("");
  const [fieldErrors, setFieldErrors] = useState<{ username?: string; password?: string }>({});
  const [busy, setBusy] = useState(false);
  const [password, setPassword] = useState("");

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    if (!String(f.get("username") ?? "").trim()) {
      setFieldErrors({ username: "Nama pengguna wajib diisi." });
      focusField("login-username");
      return;
    }
    if (!password) {
      setFieldErrors({ password: "Kata sandi wajib diisi." });
      focusField("login-password");
      return;
    }
    setFieldErrors({});
    setBusy(true);
    setError("");
    try {
      await login(String(f.get("username")), password);
      // Selalu mendarat di Dashboard sesudah masuk (keputusan pemilik
      // 2026-12-03), bukan kembali ke halaman terakhir sebelum sesi habis.
      navigate("/", { replace: true });
    } catch (err) {
      setToken(null);
      setError(err instanceof Error ? mapLoginError(err.message) : "Login gagal");
      setBusy(false);
      /* Login ditolak hampir selalu soal kata sandi: fokuskan
         isiannya supaya bisa langsung diketik ulang, pola galat
         per isian di atas. */
      focusField("login-password");
    }
  }

  if (setup.isPending) return (
    <AuthSkeleton title="Masuk" subtitle="Kelola OLT dan ONU dari satu tempat." fields={2} />
  );
  if (setup.data?.needed) return <Navigate to="/setup" replace />;
  // Sesi masih berlaku: jangan tampilkan formulir masuk lagi. Token mati
  // dibersihkan api() saat query me menjawab 401, jadi tidak meloop.
  if (getToken()) return <Navigate to="/" replace />;
  return (
    <AuthCard onSubmit={submit}>
      <h1 className="sr-only">Masuk</h1>
      <Field label="Nama pengguna" name="username" id="login-username" error={fieldErrors.username}
             onChange={() => setFieldErrors((p) => ({ ...p, username: undefined }))}
             autoFocus={shouldAutoFocus()} autoComplete="username" spellCheck={false}
             placeholder="Contoh: operator1" />
      <PasswordField label="Kata sandi" id="login-password" error={fieldErrors.password} value={password}
                     onChange={(v) => { setPassword(v); setFieldErrors((p) => ({ ...p, password: undefined })); }}
                     autoComplete="current-password" />
      <AuthError message={error} />
      <Button type="submit" variant="fiber" className="w-full justify-center" disabled={busy} busy={busy}>
        {busy ? "Masuk…" : "Masuk"}
      </Button>
      <p className="mt-5 text-center text-xs text-muted">Belum punya akun? Akun dibuat oleh admin Nexfiber.</p>
    </AuthCard>
  );
}
