import { ArrowRight, LockKey, User, UserCircle } from "@phosphor-icons/react";
import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Navigate, useNavigate } from "react-router";
import { Button } from "../components/ui/button";
import { api, setToken } from "../lib/api";
import { shouldAutoFocus } from "../lib/desktopFocus";
import { AuthCard, AuthError, AuthSkeleton, Field, PasswordField, useSetupNeeded } from "./Login";

/** PRD 3.4.1: creates the first Superadmin; the backend answers 404 once any user exists. */
export function Setup() {
  const navigate = useNavigate();
  const qc = useQueryClient();
  const setup = useSetupNeeded();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    if (!/^[A-Za-z0-9_.\-]{3,64}$/.test(String(f.get("username") ?? ""))) {
      return setError("Nama pengguna harus 3 sampai 64 karakter: huruf, angka, titik, garis bawah, atau strip.");
    }
    if (!String(f.get("full_name") ?? "").trim()) return setError("Nama wajib diisi.");
    if (password.length < 12) return setError("Kata sandi minimal 12 karakter.");
    if (password !== confirm) return setError("Kata sandi tidak sama.");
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
  const mismatch = confirm.length > 0 && password !== confirm;
  return (
    <AuthCard onSubmit={submit}>
      <h1 className="mb-1 text-xl font-semibold tracking-display text-ink">Penyiapan awal</h1>
      <p className="mb-6 text-sm text-muted">Buat akun Superadmin pertama untuk memulai.</p>
      <Field label="Nama pengguna" name="username" autoFocus={shouldAutoFocus()} autoComplete="username" spellCheck={false}
             pattern="[A-Za-z0-9_.\-]{3,64}" placeholder="superadmin" icon={<User size={16} aria-hidden />}
             hint="3 sampai 64 karakter: huruf, angka, titik, garis bawah, atau strip." />
      <Field label="Nama" name="full_name" autoComplete="name" icon={<UserCircle size={16} aria-hidden />} hint="Nama lengkap pemilik akun Superadmin." />
      {/* Tanpa minLength: petunjuk di bawah isian sudah menyatakan
          syarat 12 karakter, baris minLength PasswordField akan
          mengulang kalimat yang sama persis di bawahnya. */}
      <PasswordField label="Kata sandi" value={password} onChange={setPassword}
                     autoComplete="new-password" icon={<LockKey size={16} aria-hidden />}
                     hint="Minimal 12 karakter. Gunakan campuran huruf, angka, dan simbol." />
      <PasswordField label="Ulangi kata sandi" value={confirm} onChange={setConfirm}
                     autoComplete="new-password" icon={<LockKey size={16} aria-hidden />}
                     hint="Ketik ulang kata sandi yang sama."
                     error={mismatch ? "Kata sandi belum sama." : undefined} />
      <AuthError message={error} />
      <Button type="submit" variant="fiber" className="w-full justify-center" disabled={busy} busy={busy}>
        {busy ? "Membuat…" : <>Buat Superadmin <ArrowRight size={16} aria-hidden /></>}
      </Button>
    </AuthCard>
  );
}
