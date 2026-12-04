import { WaveSine } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useId, useState, type FormEvent, type ReactNode } from "react";
import { Navigate, useNavigate } from "react-router";
import { Button } from "../components/ui/button";
import { ThemeToggle } from "../components/Layout";
import { input } from "../components/crud";
import { PasswordInput } from "../components/onu/modals/ModalShell";
import { api, getToken, setToken } from "../lib/api";
import { login } from "../lib/auth";
import { shouldAutoFocus } from "../lib/desktopFocus";

/** DESIGN 12.1: satu kartu untuk Login dan Setup. Halaman auth tanpa top
 *  bar, jadi tombol toggle tema ada di sudut kanan atas halaman, memakai
 *  ThemeToggle yang sama dengan top bar desktop. Kartu mengikuti
 *  prototipe: logo gelombang cobalt, label di atas isian, petunjuk
 *  persisten di bawah isian, tombol utama penuh lebar di tengah. */
export function AuthCard({ onSubmit, children }: { onSubmit: (e: FormEvent<HTMLFormElement>) => void; children: ReactNode }) {
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center bg-canvas p-4">
      <ThemeToggle className="fixed right-4 top-4" />
      {/* noValidate: pesan kosong/pattern ditangani submit dengan kalimat
          Indonesia, bukan tooltip validasi bawaan browser. */}
      <form noValidate onSubmit={onSubmit} className="entrance w-full max-w-[420px] rounded-card border border-subtle bg-surface p-7 shadow-modal sm:p-8">
        <p className="flex items-center gap-2.5 text-lg font-semibold text-ink">
          <span className="flex size-10 items-center justify-center rounded-md border border-brand-soft bg-brand-soft text-brand" aria-hidden>
            <WaveSine size={22} />
          </span>
          Nexfiber
        </p>
        {children}
      </form>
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

/** Isian kata sandi auth: tombol mata dari PasswordInput bersama,
 *  petunjuk persisten di bawahnya. Nilai dipegang state pemanggil. */
export function PasswordField({ label, hint, error, value, onChange, autoComplete, placeholder, minLength, required = true }: {
  label: string; hint?: string; error?: string; value: string; onChange: (v: string) => void;
  autoComplete: string; placeholder?: string; minLength?: number; required?: boolean;
}) {
  const id = useId();
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;
  return (
    <div className="mb-3.5">
      <label htmlFor={id} className="mb-1.5 block text-sm font-semibold text-ink">
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </label>
      <PasswordInput id={id} label={label} value={value} onChange={onChange}
                     autoComplete={autoComplete} placeholder={placeholder}
                     ariaInvalid={Boolean(error)} ariaDescribedBy={describedBy}
                     ariaRequired={required} />
      {hint && <span id={hintId} className="mt-1.5 block text-xs text-muted">{hint}</span>}
      {error && <span id={errorId} className="mt-1.5 block text-xs text-down" role="alert">{error}</span>}
      {minLength !== undefined && value.length > 0 && value.length < minLength && (
        <span className="mt-1.5 block text-xs text-down">Minimal {minLength} karakter.</span>
      )}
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
      <h1 className="mt-5 mb-1 text-xl font-semibold text-ink">{title}</h1>
      <p className="mb-5 text-sm text-muted">{subtitle}</p>
      <div aria-busy>
        {Array.from({ length: fields }, (_, i) => (
          <div key={i} className="mb-4">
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
      <h1 className="mt-5 mb-1 text-xl font-semibold text-ink">Masuk</h1>
      <p className="mb-5 text-sm text-muted">Kelola OLT dan ONU dari satu tempat.</p>
      <Field label="Nama pengguna" name="username" autoFocus={shouldAutoFocus()} autoComplete="username" spellCheck={false}
             placeholder="Contoh: operator1" />
      <PasswordField label="Kata sandi" value={password} onChange={setPassword}
                     autoComplete="current-password" />
      {error && <p className="mb-3 text-sm text-down" role="alert">{error}</p>}
      <Button type="submit" variant="fiber" className="w-full justify-center" disabled={busy} busy={busy}>
        {busy ? "Masuk…" : "Masuk"}
      </Button>
      <p className="mt-4 text-center text-xs text-muted">Belum punya akun? Akun dibuat oleh admin Nexfiber.</p>
    </AuthCard>
  );
}
