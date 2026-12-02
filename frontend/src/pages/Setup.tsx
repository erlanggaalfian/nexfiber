import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Navigate, useNavigate } from "react-router";
import { Button } from "../components/ui/button";
import { api, setToken } from "../lib/api";
import { shouldAutoFocus } from "../lib/desktopFocus";
import { AuthCard, Field, PasswordField, useSetupNeeded } from "./Login";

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
    if (password.length < 12) return setError("Kata sandi minimal 12 karakter");
    if (password !== confirm) return setError("Kata sandi tidak sama");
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
      setError(err instanceof Error ? err.message : "Setup gagal");
      setBusy(false);
    }
  }

  // Saat query pending tampilkan skeleton kartu yang sama bentuknya dengan
  // form (judul + 4 baris field abu-abu + tombol), bukan layar kosong.
  if (setup.isPending) return (
    <AuthCard onSubmit={(e) => e.preventDefault()}>
      <h1 className="mt-5 mb-1 text-xl font-semibold text-ink">Setup awal</h1>
      <p className="mb-5 text-sm text-muted">Buat akun superadmin pertama untuk memulai.</p>
      <div aria-busy>
        {/* Kerangka mengikuti bentuk formulir aslinya: bar label kecil
            di atas bar isian, supaya kartu tidak meloncat saat form tampil. */}
        {[0, 1, 2, 3].map((i) => (
          <div key={i} className="mb-4">
            <div className="mb-1.5 h-4 w-28 rounded bg-sunken" />
            <div className="h-[42px] rounded-md bg-sunken" />
          </div>
        ))}
        <div className="h-[42px] rounded-md bg-sunken" />
      </div>
    </AuthCard>
  );
  if (!setup.data?.needed) return <Navigate to="/login" replace />;
  const mismatch = confirm.length > 0 && password !== confirm;
  return (
    <AuthCard onSubmit={submit}>
      <h1 className="mt-5 mb-1 text-xl font-semibold text-ink">Setup awal</h1>
      <p className="mb-5 text-sm text-muted">Buat akun superadmin pertama untuk memulai.</p>
      <Field label="Nama pengguna" name="username" autoFocus={shouldAutoFocus()} autoComplete="username"
             pattern="[A-Za-z0-9_.\-]{3,64}" placeholder="superadmin"
             hint="3 sampai 64 karakter: huruf, angka, titik, garis bawah, atau strip." />
      <Field label="Nama" name="full_name" autoComplete="name" hint="Nama lengkap pemilik akun superadmin." />
      <PasswordField label="Kata sandi" value={password} onChange={setPassword}
                     autoComplete="new-password" minLength={12}
                     hint="Minimal 12 karakter. Gunakan campuran huruf, angka, dan simbol." />
      <PasswordField label="Ulangi kata sandi" value={confirm} onChange={setConfirm}
                     autoComplete="new-password"
                     hint="Ketik ulang kata sandi yang sama."
                     error={mismatch ? "Kata sandi belum sama." : undefined} />
      {error && <p className="mb-3 text-sm text-down" role="alert">{error}</p>}
      <Button type="submit" variant="fiber" className="w-full justify-center" disabled={busy} busy={busy}>
        {busy ? "Membuat ..." : "Buat Superadmin"}
      </Button>
    </AuthCard>
  );
}
