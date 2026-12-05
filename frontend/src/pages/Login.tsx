import { WarningCircle, WaveSine } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useId, useState, type FormEvent, type ReactNode } from "react";
import { Navigate, useNavigate } from "react-router";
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
          <span className="flex size-14 items-center justify-center rounded-2xl bg-brand text-on-fiber" aria-hidden>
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

export function Field({ label, hint, id, ...rest }: { label: string; hint?: string } & React.InputHTMLAttributes<HTMLInputElement>) {
  const autoId = useId();
  const fieldId = id ?? autoId;
  const hintId = hint ? `${fieldId}-hint` : undefined;
  const required = rest.required !== false;
  return (
    <div className="mb-3.5">
      <label htmlFor={fieldId} className="mb-1.5 block text-sm font-semibold text-ink">
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </label>
      <input required={required} aria-required={required || undefined} className={input} id={fieldId} aria-describedby={hintId} {...rest} />
      {hint && <span id={hintId} className="mt-1.5 block text-xs text-muted">{hint}</span>}
    </div>
  );
}

/** Galat auth sebagai banner tinted berikon di atas tombol, satu bentuk
 *  untuk Login dan Setup. */
export function AuthError({ message }: { message: string }) {
  if (!message) return null;
  return (
    <div role="alert" className="entrance mb-4 flex items-start gap-2.5 rounded-md border border-down/30 bg-down/10 px-3.5 py-3">
      <WarningCircle size={16} className="mt-px shrink-0 text-down" aria-hidden />
      <p className="text-sm text-down">{message}</p>
    </div>
  );
}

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
  const [busy, setBusy] = useState(false);
  const [password, setPassword] = useState("");

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    if (!String(f.get("username") ?? "").trim() || !password) {
      setError("Isi nama pengguna dan kata sandi.");
      return;
    }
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
      <Field label="Nama pengguna" name="username" autoFocus={shouldAutoFocus()} autoComplete="username" spellCheck={false}
             placeholder="Contoh: operator1" />
      <PasswordField label="Kata sandi" value={password} onChange={setPassword}
                     autoComplete="current-password" />
      <AuthError message={error} />
      <Button type="submit" variant="fiber" className="w-full justify-center" disabled={busy} busy={busy}>
        {busy ? "Masuk…" : "Masuk"}
      </Button>
      <p className="mt-5 text-center text-xs text-muted">Belum punya akun? Akun dibuat oleh admin Nexfiber.</p>
    </AuthCard>
  );
}
