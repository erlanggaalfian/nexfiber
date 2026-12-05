import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Navigate, useNavigate } from "react-router";
import { Button } from "../components/ui/button";
import { api, setToken } from "../lib/api";
import { shouldAutoFocus } from "../lib/desktopFocus";
import { AuthCard, AuthError, AuthSkeleton, Field, focusField, PasswordField, useSetupNeeded } from "./Login";

/** PRD 3.4.1: creates the first Superadmin; the backend answers 404 once any user exists. */
export function Setup() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const setup = useSetupNeeded();
  const [error, setError] = useState("");
  const [fieldErrors, setFieldErrors] = useState<{ username?: string; fullName?: string; password?: string; confirm?: string }>({});
  const [busy, setBusy] = useState(false);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    /* Galat validasi tampil per isian dan fokus pindah ke isian itu,
       sama seperti Login; banner hanya untuk galat server. */
    if (!/^[A-Za-z0-9_.\-]{3,64}$/.test(String(f.get("username") ?? ""))) {
      setFieldErrors({ username: "Nama pengguna harus 3 sampai 64 karakter: huruf, angka, titik, garis bawah, atau strip." });
      focusField("setup-username");
      return;
    }
    if (!String(f.get("full_name") ?? "").trim()) {
      setFieldErrors({ fullName: "Nama wajib diisi." });
      focusField("setup-full-name");
      return;
    }
    if (!password) {
      setFieldErrors({ password: "Kata sandi wajib diisi." });
      focusField("setup-password");
      return;
    }
    if (password !== confirm) {
      setFieldErrors({ confirm: "Kata sandi belum sama." });
      focusField("setup-confirm");
      return;
    }
    setFieldErrors({});
    setBusy(true);
    setError("");
    try {
      const r = await api<{ access_token: string }>("/api/auth/setup", {
        method: "POST",
        json: {
          username: String(f.get("username")),
          full_name: String(f.get("full_name")),
          password,
          password_confirm: confirm,
        },
      });
      setToken(r.access_token);
      qc.setQueryData(["setup"], { needed: false });
      navigate("/", { replace: true });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Penyiapan gagal.");
      setBusy(false);
    }
  }

  // Saat query pending tampilkan kerangka kartu auth bersama yang sama
  // bentuknya dengan form (4 field berpetunjuk + tombol).
  if (setup.isPending) return (
    <AuthSkeleton title="Penyiapan awal" subtitle="Buat akun Superadmin pertama untuk memulai." fields={4} hints />
  );
  if (!setup.data?.needed) return <Navigate to="/login" replace />;
  /* Ketidakcocokan tidak diumumkan sebagai galat saat mengetik:
     isian ulangi memang belum sama di tengah ketikan, dan alert
     yang menyala di tiap ketikan hanya berisik. Galat muncul saat
     submit; kecocokan dinyatakan positif lewat petunjuk. */
  const match = confirm.length > 0 && password === confirm;
  return (
    <AuthCard onSubmit={submit}>
      <h1 className="mb-1 text-center text-lg font-semibold tracking-display text-ink">Penyiapan awal</h1>
      <p className="mb-6 text-center text-sm text-muted">Buat akun Superadmin pertama untuk memulai.</p>
      <Field label="Nama pengguna" name="username" id="setup-username" error={fieldErrors.username}
             onChange={() => setFieldErrors((p) => ({ ...p, username: undefined }))}
             autoFocus={shouldAutoFocus()} autoComplete="username" spellCheck={false}
             pattern="[A-Za-z0-9_.\-]{3,64}" placeholder="superadmin"
             hint="3 sampai 64 karakter: huruf, angka, titik, garis bawah, atau strip." />
      <Field label="Nama" name="full_name" id="setup-full-name" error={fieldErrors.fullName}
             onChange={() => setFieldErrors((p) => ({ ...p, fullName: undefined }))}
             autoComplete="name" hint="Nama lengkap pemilik akun Superadmin." />
      <PasswordField label="Kata sandi" id="setup-password" error={fieldErrors.password} value={password}
                     onChange={(v) => { setPassword(v); setFieldErrors((p) => ({ ...p, password: undefined })); }}
                     autoComplete="new-password" />
      <PasswordField label="Ulangi kata sandi" id="setup-confirm" value={confirm}
                     onChange={(v) => { setConfirm(v); setFieldErrors((p) => ({ ...p, confirm: undefined })); }}
                     autoComplete="new-password"
                     hint={match ? "Kata sandi sama." : "Ketik ulang kata sandi yang sama."}
                     error={fieldErrors.confirm} />
      <AuthError message={error} />
      <Button type="submit" variant="fiber" className="w-full justify-center" disabled={busy} busy={busy}>
        {busy ? "Membuat…" : "Buat Superadmin"}
      </Button>
    </AuthCard>
  );
}
