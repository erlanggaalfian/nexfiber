import { ArrowRight, Broadcast, LockKey, ShieldCheck, SlidersHorizontal, User, WarningCircle, WaveSine } from "@phosphor-icons/react";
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

/** Panel merek sisi kiri halaman auth (desktop): permukaan pekat token
 *  auth-panel dengan logo gelombang cobalt, satu kalimat penjelas, dan
 *  tiga kemampuan nyata aplikasi. Garis gelombang di bawah echo logo
 *  WaveSine, statis tanpa animasi berulang. Mobile memakai kepala merek
 *  ringkas di atas kartu, panel ini disembunyikan. */
function BrandPanel() {
  const capabilities = [
    { icon: <Broadcast size={18} aria-hidden />, title: "Monitoring langsung", desc: "Status ONU, sinyal optik, dan trafik terpantau terus." },
    { icon: <SlidersHorizontal size={18} aria-hidden />, title: "Konfigurasi terpusat", desc: "Otorisasi ONU, mode WAN, dan profil TR-069 dalam satu alur." },
    { icon: <ShieldCheck size={18} aria-hidden />, title: "Akses terkendali", desc: "Peran pengguna dan riwayat aktivitas tercatat rapi." },
  ];
  return (
    <aside className="relative hidden overflow-hidden border-r border-subtle bg-auth-panel text-white lg:flex lg:flex-col lg:p-10 xl:p-14" aria-hidden>
      <p className="entrance relative z-10 flex items-center gap-3 text-lg font-semibold tracking-display">
        <span className="flex size-11 items-center justify-center rounded-lg bg-brand text-on-fiber">
          <WaveSine size={24} />
        </span>
        Nexfiber
      </p>
      <div className="entrance relative z-10 flex flex-1 flex-col justify-center py-14">
        <p className="max-w-[420px] text-[26px] font-semibold leading-[34px] tracking-display">
          Kelola jaringan fiber dari satu tempat.
        </p>
        <p className="mt-3 max-w-[400px] text-sm leading-relaxed text-white/65">
          Pantau OLT dan ONU, atur konfigurasi pelanggan, dan jaga kualitas sinyal tanpa berpindah alat.
        </p>
        <ul className="stagger mt-10 space-y-5">
          {capabilities.map((c) => (
            <li key={c.title} className="flex gap-3.5">
              <span className="flex size-9 shrink-0 items-center justify-center rounded-md border border-white/10 bg-white/5 text-white/85">
                {c.icon}
              </span>
              <span>
                <span className="block text-sm font-semibold">{c.title}</span>
                <span className="mt-0.5 block text-xs leading-relaxed text-white/55">{c.desc}</span>
              </span>
            </li>
          ))}
        </ul>
        <p className="mt-12 text-xs text-white/45">Akses khusus operator jaringan.</p>
      </div>
      <svg className="pointer-events-none absolute inset-x-0 bottom-0 h-[220px] w-full" viewBox="0 0 800 220" preserveAspectRatio="none" fill="none">
        <path d="M0 130 C 140 70, 260 190, 400 130 S 660 70, 800 130" stroke="white" strokeOpacity="0.07" strokeWidth="1.5" />
        <path d="M0 160 C 140 100, 260 220, 400 160 S 660 100, 800 160" stroke="white" strokeOpacity="0.05" strokeWidth="1.5" />
        <path d="M0 100 C 140 40, 260 160, 400 100 S 660 40, 800 100" stroke="var(--auth-accent)" strokeOpacity="0.55" strokeWidth="1.5" />
      </svg>
    </aside>
  );
}

/** DESIGN 12.1: halaman auth dua kolom di desktop, panel merek di kiri
 *  dan kartu formulir di kanan; mobile satu kolom dengan kepala merek
 *  ringkas di atas kartu. Satu kartu untuk Login dan Setup. Tombol
 *  toggle tema di sudut kanan atas sisi formulir, memakai ThemeToggle
 *  yang sama dengan top bar desktop. */
export function AuthCard({ onSubmit, children }: { onSubmit: (e: FormEvent<HTMLFormElement>) => void; children: ReactNode }) {
  return (
    <main className="grid min-h-dvh bg-canvas lg:grid-cols-[minmax(0,1.05fr)_minmax(0,1fr)]">
      <BrandPanel />
      <section className="relative flex flex-col items-center justify-center p-4 sm:p-8">
        <ThemeToggle className="absolute right-4 top-4" />
        <div className="mb-6 flex flex-col items-center text-center lg:hidden" aria-hidden>
          <span className="flex size-11 items-center justify-center rounded-lg bg-brand text-on-fiber">
            <WaveSine size={24} />
          </span>
          <p className="mt-3 text-base font-semibold tracking-display text-ink">Nexfiber</p>
          <p className="mt-1 text-xs text-muted">Manajemen OLT dan ONU</p>
        </div>
        {/* noValidate: pesan kosong/pattern ditangani submit dengan kalimat
            Indonesia, bukan tooltip validasi bawaan browser. */}
        <form noValidate onSubmit={onSubmit} className="entrance w-full max-w-[420px] rounded-card border border-subtle bg-surface p-7 shadow-modal sm:p-8">
          {children}
        </form>
      </section>
    </main>
  );
}

export function Field({ label, hint, id, icon, ...rest }: { label: string; hint?: string; icon?: ReactNode } & React.InputHTMLAttributes<HTMLInputElement>) {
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
      <span className="relative flex items-center">
        {icon && <span className="pointer-events-none absolute left-3.5 flex text-faint" aria-hidden>{icon}</span>}
        <input required={required} aria-required={required || undefined} className={icon ? input.replace("pl-3.5", "pl-10") : input} id={fieldId} aria-describedby={hintId} {...rest} />
      </span>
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
      <h1 className="mb-1 text-xl font-semibold tracking-display text-ink">{title}</h1>
      <p className="mb-6 text-sm text-muted">{subtitle}</p>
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
      <h1 className="mb-1 text-xl font-semibold tracking-display text-ink">Masuk</h1>
      <p className="mb-6 text-sm text-muted">Kelola OLT dan ONU dari satu tempat.</p>
      <Field label="Nama pengguna" name="username" autoFocus={shouldAutoFocus()} autoComplete="username" spellCheck={false}
             placeholder="Contoh: operator1" icon={<User size={16} aria-hidden />} />
      <PasswordField label="Kata sandi" value={password} onChange={setPassword}
                     autoComplete="current-password" icon={<LockKey size={16} aria-hidden />} />
      <AuthError message={error} />
      <Button type="submit" variant="fiber" className="w-full justify-center" disabled={busy} busy={busy}>
        {busy ? "Masuk…" : <>Masuk <ArrowRight size={16} aria-hidden /></>}
      </Button>
      <p className="mt-5 text-center text-xs text-muted">Belum punya akun? Akun dibuat oleh admin Nexfiber.</p>
    </AuthCard>
  );
}
