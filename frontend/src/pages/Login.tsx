import { WaveSine } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent, type ReactNode } from "react";
import { Navigate, useNavigate, useSearchParams } from "react-router";
import { Button } from "../components/ui/button";
import { ThemeToggle } from "../components/Layout";
import { input } from "../components/crud";
import { api, setToken } from "../lib/api";
import { login } from "../lib/auth";
import { shouldAutoFocus } from "../lib/desktopFocus";

/* Kartu auth memakai token input bersama (crud.input, DESIGN §8: 32px
   desktop, 48px di bawah 768px) — dulu string ini diduplikasi di sini dengan
   radius lama, sehingga radius sistem bisa menyimpang lagi. Tombol submit
   mengikuti tinggi tombol default, bukan 40px terpisah. */

/** DESIGN 12.1: one card for Login and Setup. Halaman auth tanpa top bar,
 *  jadi tombol toggle tema (DESIGN §3/§15.3, D1) ada di sudut kanan atas
 *  halaman, memakai ThemeToggle yang sama dengan top bar desktop. */
export function AuthCard({ onSubmit, children }: { onSubmit: (e: FormEvent<HTMLFormElement>) => void; children: ReactNode }) {
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center gap-4 bg-canvas p-4">
      <ThemeToggle className="fixed right-4 top-4" />
      <p className="flex items-center gap-2 text-lg font-semibold">
        <WaveSine size={20} className="text-fiber" /> Nexfiber
      </p>
      {/* Kartu auth audit §5D: rounded-card = 16px (padanan rounded-2xl di
          tema ini; rounded-2xl tidak ada karena --radius-*: initial),
          shadow-modal = bayangan besar tema (padanan shadow-lg yang juga
          tidak ada di tema). Token surface/border dual-mode, jadi kartu
          aman di terang dan gelap; identitas brand tetap fiber #0F5C4A
          (terang) / #10b981 (gelap) lewat text-fiber. */}
      <form onSubmit={onSubmit} className="entrance w-full max-w-[360px] rounded-card border border-subtle bg-surface p-6 shadow-modal sm:p-8">
        {children}
      </form>
    </main>
  );
}

export function Field({ label, ...rest }: { label: string } & React.InputHTMLAttributes<HTMLInputElement>) {
  return (
    <label className="mb-4 block">
      <span className="mb-1 block text-muted">{label}</span>
      <input required className={input} {...rest} />
    </label>
  );
}

export const useSetupNeeded = () =>
  useQuery({ queryKey: ["setup"], queryFn: () => api<{ needed: boolean }>("/api/auth/setup"), staleTime: Infinity });

/** Pesan error login mentah backend dipetakan ke kalimat umum Indonesia;
 *  pesan spesifik (mis. lockout dengan durasi) tampil apa adanya. */
export function mapLoginError(message: string): string {
  const m = message.toLowerCase();
  if (m.includes("username atau password") || m.includes("password salah") || m.includes("kredensial")) {
    return "Username atau password salah.";
  }
  if (m.includes("nonaktif") || m.includes("dinonaktifkan") || m.includes("disabled") || m.includes("tidak aktif")) {
    return "Akun dinonaktifkan. Hubungi admin.";
  }
  return message;
}

export function Login() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const setup = useSetupNeeded();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    setBusy(true);
    setError("");
    try {
      await login(String(f.get("username")), String(f.get("password")));
      const next = params.get("next");
      // Validasi next yang ketat: hanya path internal absolut, bukan
      // //evil.com (redirect protokol-relatif), bukan /\evil.com, dan bukan
      // /login atau /setup (akan meloop kembali ke halaman auth).
      const safeNext =
        next !== null &&
        next.startsWith("/") &&
        !next.startsWith("//") &&
        !next.startsWith("/\\") &&
        next !== "/login" &&
        next !== "/setup" &&
        !next.startsWith("/login?") &&
        !next.startsWith("/login#") &&
        !next.startsWith("/setup?") &&
        !next.startsWith("/setup#");
      navigate(safeNext ? next! : "/", { replace: true });
    } catch (err) {
      setToken(null);
      setError(err instanceof Error ? mapLoginError(err.message) : "Login gagal");
      setBusy(false);
    }
  }

  if (setup.data?.needed) return <Navigate to="/setup" replace />;
  return (
    <AuthCard onSubmit={submit}>
      <h1 className="mb-4 text-xl font-semibold">Masuk</h1>
      <Field label="Username" name="username" autoFocus={shouldAutoFocus()} autoComplete="username" />
      <Field label="Password" name="password" type="password" autoComplete="current-password" />
      {error && <p className="mb-3 text-down" role="alert">{error}</p>}
      <Button type="submit" variant="fiber" className="w-full" disabled={busy}>
        {busy ? "Masuk ..." : "Masuk"}
      </Button>
    </AuthCard>
  );
}
