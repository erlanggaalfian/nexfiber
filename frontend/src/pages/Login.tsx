import { useQuery } from "@tanstack/react-query";
import { useId, useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";
import { AuthCard, AuthHead } from "../components/ui/AuthCard";
import { AuthError } from "../components/ui/AuthError";
import { NoticeBanner } from "../components/data";
import { Button } from "../components/ui/button";
import { input, skeletonField, monoInput, btnFull, mutedTextXs } from "../components/crud";
import { PasswordField, fieldError, fieldHint, fieldLabel } from "../components/onu/modals/ModalShell";

export { PasswordField };
/** Kartu auth bersama tinggal di ui/AuthCard (dipakai juga layar wajib
 *  ganti password di lib/auth); diteruskan dari sini supaya impor
 *  Setup tidak berubah. */
export { AuthCard } from "../components/ui/AuthCard";
import { api, getToken, setToken } from "../lib/api";
import { login } from "../lib/auth";
import { shouldAutoFocus } from "../lib/desktopFocus";

export function Field({ label, hint, error, id, mono = false, ...rest }: { label: string; hint?: string; error?: string; mono?: boolean } & React.InputHTMLAttributes<HTMLInputElement>) {
  const autoId = useId();
  const fieldId = id ?? autoId;
  const hintId = hint ? `${fieldId}-hint` : undefined;
  const errorId = error ? `${fieldId}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;
  const required = rest.required !== false;
  return (
    <div className="mb-3.5">
      <label htmlFor={fieldId} className={fieldLabel}>
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </label>
      {/* Galat per isian sama seperti PasswordField: aria-invalid dan
          teks galat terhubung aria-describedby, bukan hanya banner
          umum yang tidak menyebut isian mana yang salah. */}
      <input required={required} aria-required={required || undefined} aria-invalid={error ? true : undefined}
             className={mono ? monoInput : input} id={fieldId} aria-describedby={describedBy} {...rest} />
      {hint && <span id={hintId} className={fieldHint}>{hint}</span>}
      {error && <span id={errorId} className={fieldError} role="alert">{error}</span>}
    </div>
  );
}

/** Pindahkan fokus ke isian yang galat sesudah kirim: banner saja
 *  membuat pengguna keyboard dan pembaca layar menebak isian mana
 *  yang harus diperbaiki. */
export function focusField(id: string) {
  document.getElementById(id)?.focus();
}

/** Galat auth satu bentuk untuk Login, Setup, dan Ubah password:
 *  komponennya di ui/AuthError, diteruskan dari sini supaya impor
 *  Setup tidak berubah. */
export { AuthError } from "../components/ui/AuthError";

export const useSetupNeeded = () =>
  useQuery({ queryKey: ["setup"], queryFn: () => api<{ needed: boolean }>("/api/auth/setup"), staleTime: Infinity });

/** Kerangka muat kartu auth selagi status setup awal diperiksa: bentuknya
 *  mengikuti formulir (bar label, bar isian 42px, bar petunjuk bila ada,
 *  tombol) supaya kartu tidak meloncat dan formulir masuk tidak berkedip
 *  sebelum pengalihan ke Setup pada instalasi baru. */
export function AuthSkeleton({ title, subtitle, fields, hintFields = [], twoLineHints = [], footerNote }: {
  title: string; subtitle?: string; fields: number;
  /** Indeks isian yang punya petunjuk di formulir aslinya: bar
   *  petunjuk hanya untuk isian itu. Petunjuk untuk semua isian
   *  membuat kerangka Setup 18px lebih tinggi dari formulirnya
   *  (isian password tanpa petunjuk), jadi kartu menyusut saat
   *  formulir tiba. */
  hintFields?: number[];
  /** Indeks petunjuk yang membungkus dua baris pada lebar kartu
   *  (petunjuk username Setup): barnya dua kali tinggi. */
  twoLineHints?: number[];
  /** Formulir asli punya catatan bawah tombol (Login): bar
   *  kerangkanya supaya kartu tidak tumbuh saat formulir tiba. */
  footerNote?: boolean;
}) {
  return (
    <AuthCard onSubmit={(e) => e.preventDefault()}>
      {/* Tanpa subtitle judulnya sr-only seperti kartu Login asli
          (judul terlihat + subtitle hanya milik Setup); kerangka yang
          menampilkan judul terlihat di Login membuat kartu menyusut
          saat formulir asli tiba. */}
      {subtitle ? (
        <>
          <AuthHead title={title} subtitle={subtitle} />
        </>
      ) : (
        <h1 className="sr-only">{title}</h1>
      )}
      <div aria-busy>
        {/* Status memuat untuk pembaca layar seperti keluarga
            skeleton lain (putaran 163). */}
        <p className="sr-only" role="status">Loading…</p>
        {Array.from({ length: fields }, (_, i) => (
          <div key={i} className="mb-3.5">
            {/* Bar label setinggi baris label asli text-sm 18px
                (token --text-sm--line-height) dan bar petunjuk
                setinggi baris petunjuk 16px: h-5 lama 2px lebih
                tinggi per isian dari label aslinya
                (putaran 139). */}
            <div className="mb-1.5 h-[18px] w-28 rounded-sm bg-sunken" />
            {/* Isian asli 44px di bawah lg (max-lg:h-11); bar kerangka
                mengikuti supaya kartu tidak meloncat 2px per isian. */}
            <div className={skeletonField} />
            {hintFields.includes(i) && <div className={`mt-1.5 w-2/3 rounded-sm bg-sunken ${twoLineHints.includes(i) ? "h-8" : "h-4"}`} />}
          </div>
        ))}
        <div className={skeletonField} />
        {footerNote && <div className="mx-auto mt-5 h-4 w-3/4 rounded-sm bg-sunken" />}
      </div>
    </AuthCard>
  );
}

/** Pesan error login mentah backend dipetakan ke kalimat umum Inggris;
 *  pesan spesifik (mis. lockout dengan durasi) tampil apa adanya.
 *  Backend menjawab akun nonaktif dengan pesan kredensial yang sama
 *  persis (anti-enumerasi, auth_service.login), jadi cabang disabled
 *  di bawah hanya jaring pengaman untuk pesan Inggris lain. */
export function mapLoginError(message: string): string {
  const m = message.toLowerCase();
  if (m.includes("username or password") || m.includes("incorrect") || m.includes("credential")) {
    return "Incorrect username or password.";
  }
  if (m.includes("disabled") || m.includes("inactive") || m.includes("deactivated")) {
    return "Account disabled. Contact an admin.";
  }
  return message;
}

export function Login() {
  const navigate = useNavigate();
  const location = useLocation();
  const setup = useSetupNeeded();
  /* Tiba dari Setup yang keburu selesai di tab lain: sebab
     pengalihannya disebut di kartu masuk (putaran 273). */
  const setupDone = (location.state as { setupDone?: boolean } | null)?.setupDone === true;
  const [error, setError] = useState("");
  const [fieldErrors, setFieldErrors] = useState<{ username?: string; password?: string }>({});
  const [busy, setBusy] = useState(false);
  const [password, setPassword] = useState("");

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    if (!String(f.get("username") ?? "").trim()) {
      setFieldErrors({ username: "Username is required." });
      focusField("login-username");
      return;
    }
    /* Batas skema backend (username 64, password 128):
       tempelan raksasa lama terkirim menjadi galat umum
       banner, bukan galat isiannya (putaran 267). */
    if (String(f.get("username") ?? "").length > 64) {
      setFieldErrors({ username: "Username must be at most 64 characters." });
      focusField("login-username");
      return;
    }
    if (!password) {
      setFieldErrors({ password: "Password is required." });
      focusField("login-password");
      return;
    }
    if (password.length > 128) {
      setFieldErrors({ password: "Password must be at most 128 characters." });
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
      setError(err instanceof Error ? mapLoginError(err.message) : "Sign in failed.");
      setBusy(false);
      /* Login ditolak hampir selalu soal password: fokuskan
         isiannya supaya bisa langsung diketik ulang, pola galat
         per isian di atas. */
      focusField("login-password");
    }
  }

  if (setup.isPending) return (
    <AuthSkeleton title="Sign In" fields={2} footerNote />
  );
  // Sesi masih berlaku: jangan tampilkan formulir masuk lagi. Token mati
  // dibersihkan api() saat query me menjawab 401, jadi tidak meloop.
  if (getToken()) return <Navigate to="/" replace />;
  /* Status penyiapan gagal dimuat bukan berarti penyiapan selesai:
     formulir masuk biasa akan menolak semua kredensial pada
     instalasi baru yang Superadmin-nya belum dibuat, tanpa menyebut
     sebabnya. Nyatakan galatnya dengan jalan coba lagi, pola
     halaman Setup (putaran 126). */
  if (setup.isError) return (
    <AuthCard onSubmit={(e) => e.preventDefault()}>
      <h1 className="sr-only">Sign In</h1>
      <AuthError message={`Failed to load setup status: ${setup.error.message}`} />
      <Button type="button" variant="fiber" className={btnFull} busy={setup.isFetching} onClick={() => setup.refetch()}>
        Try Again
      </Button>
    </AuthCard>
  );
  if (setup.data?.needed) return <Navigate to="/setup" replace />;
  return (
    <AuthCard onSubmit={submit}>
      <h1 className="sr-only">Sign In</h1>
      {setupDone && (
        <NoticeBanner tone="neutral" role="status" className="mb-4">
          Setup is already complete. Sign in with the Superadmin account that was created.
        </NoticeBanner>
      )}
      <Field label="Username" name="username" id="login-username" mono error={fieldErrors.username}
             onChange={() => { setFieldErrors((p) => ({ ...p, username: undefined })); if (error) setError(""); }}
             autoFocus={shouldAutoFocus()} autoComplete="username" spellCheck={false}
             placeholder="Example: operator1" />
      <PasswordField label="Password" id="login-password" error={fieldErrors.password} value={password}
                     onChange={(v) => { setPassword(v); setFieldErrors((p) => ({ ...p, password: undefined })); if (error) setError(""); }}
                     autoComplete="current-password" />
      <AuthError message={error} />
      <Button type="submit" variant="fiber" className={btnFull} disabled={busy} busy={busy}>
        {busy ? "Signing in…" : "Sign In"}
      </Button>
      <p className={`mt-5 text-center ${mutedTextXs}`}>No account yet? Accounts are created by a Nexfiber admin.</p>
    </AuthCard>
  );
}
