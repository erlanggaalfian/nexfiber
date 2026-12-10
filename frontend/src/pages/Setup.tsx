import { useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Navigate, useNavigate } from "react-router";
import { Button } from "../components/ui/button";
import { ApiError, api, getToken, setToken } from "../lib/api";
import { shouldAutoFocus } from "../lib/desktopFocus";
import { AuthCard, AuthError, AuthSkeleton, Field, focusField, PasswordField, useSetupNeeded } from "./Login";
import { AuthHead } from "../components/ui/AuthCard";
import { btnFull } from "../components/crud";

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
      setFieldErrors({ username: "Username must be 3 to 64 characters: letters, numbers, dots, underscores, or hyphens." });
      focusField("setup-username");
      return;
    }
    if (!String(f.get("full_name") ?? "").trim()) {
      setFieldErrors({ fullName: "Name is required." });
      focusField("setup-full-name");
      return;
    }
    /* Batas backend full_name (maks 255, tanpa karakter
       kontrol lewat clean_name): nama tempelan raksasa lama
       terkirim menjadi galat umum banner (putaran 267). */
    if (String(f.get("full_name") ?? "").length > 255) {
      setFieldErrors({ fullName: "Name must be at most 255 characters." });
      focusField("setup-full-name");
      return;
    }
    if (/[\u0000-\u001f\u007f]/.test(String(f.get("full_name") ?? ""))) {
      setFieldErrors({ fullName: "Name must not contain control characters or newlines." });
      focusField("setup-full-name");
      return;
    }
    if (!password) {
      setFieldErrors({ password: "Password is required." });
      focusField("setup-password");
      return;
    }
    /* Batas 128 karakter semua jalur password (keputusan pemilik
       2026-12-05), sama seperti ganti password (putaran 126). */
    if (password.length > 128) {
      setFieldErrors({ password: "Password must be at most 128 characters." });
      focusField("setup-password");
      return;
    }
    if (password !== confirm) {
      setFieldErrors({ confirm: "Passwords do not match." });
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
      /* 404 dari POST setup berarti Superadmin pertama sudah
         dibuat di tab/browser lain selagi formulir ini
         terbuka: segarkan status setup dan arahkan ke Login
         dengan sebabnya, bukan banner "Not found" buntu
         (putaran 273). */
      if (err instanceof ApiError && err.status === 404) {
        qc.setQueryData(["setup"], { needed: false });
        navigate("/login", { replace: true, state: { setupDone: true } });
        return;
      }
      setError(err instanceof Error ? err.message : "Setup failed.");
      setBusy(false);
    }
  }

  // Saat query pending tampilkan kerangka kartu auth bersama yang sama
  // bentuknya dengan form (4 isian, petunjuk di semua isian).
  if (setup.isPending) return (
    <AuthSkeleton title="Initial Setup" subtitle="Create the first Superadmin account to get started." fields={4} hintFields={[0, 1, 2, 3]} twoLineHints={[0]} />
  );
  /* Query status gagal bukan berarti penyiapan selesai: data
     kosong karena galat tidak boleh mengarahkan ke Login seolah
     Superadmin sudah ada (putaran 124). */
  if (setup.isError) return (
    <AuthCard onSubmit={(e) => e.preventDefault()}>
      <AuthHead title="Initial Setup" subtitle="Create the first Superadmin account to get started." />
      <AuthError message={`Failed to load setup status: ${setup.error.message}`} />
      <Button type="button" variant="fiber" className={btnFull} busy={setup.isFetching} onClick={() => setup.refetch()}>
        Try Again
      </Button>
    </AuthCard>
  );
  /* Penyiapan selesai: yang belum masuk ke Login, yang sudah masuk
     langsung ke Dashboard (tanpa singgah di /login yang memantulkan
     token ke "/" juga). Token kedaluwarsa tetap dijaga RequireAuth
     di "/" yang mengembalikan ke /login. */
  if (!setup.data?.needed) return <Navigate to={getToken() ? "/" : "/login"} replace />;
  /* Ketidakcocokan tidak diumumkan sebagai galat saat mengetik:
     isian ulangi memang belum sama di tengah ketikan, dan alert
     yang menyala di tiap ketikan hanya berisik. Galat muncul saat
     submit; kecocokan dinyatakan positif lewat petunjuk. */
  const match = confirm.length > 0 && password === confirm;
  return (
    <AuthCard onSubmit={submit}>
      <AuthHead title="Initial Setup" subtitle="Create the first Superadmin account to get started." />
      <Field label="Username" name="username" id="setup-username" mono error={fieldErrors.username}
             onChange={() => { setFieldErrors((p) => ({ ...p, username: undefined })); if (error) setError(""); }}
             autoFocus={shouldAutoFocus()} autoComplete="username" spellCheck={false}
             pattern="[A-Za-z0-9_.\-]{3,64}" placeholder="Example: superadmin"
             hint="3 to 64 characters: letters, numbers, dots, underscores, or hyphens." />
      <Field label="Name" name="full_name" id="setup-full-name" error={fieldErrors.fullName}
             onChange={() => { setFieldErrors((p) => ({ ...p, fullName: undefined })); if (error) setError(""); }}
             autoComplete="name" placeholder="Example: Operator One" hint="Full name of the Superadmin account owner." />
      <PasswordField label="Password" id="setup-password" error={fieldErrors.password} value={password}
                     onChange={(v) => { setPassword(v); setFieldErrors((p) => ({ ...p, password: undefined })); if (error) setError(""); }}
                     autoComplete="new-password" hint="At most 128 characters." />
      <PasswordField label="Repeat password" id="setup-confirm" value={confirm}
                     onChange={(v) => { setConfirm(v); setFieldErrors((p) => ({ ...p, confirm: undefined })); if (error) setError(""); }}
                     autoComplete="new-password"
                     hint={match ? "Passwords match." : "Retype the same password."} hintTone={match ? "up" : "muted"}
                     error={fieldErrors.confirm} />
      <AuthError message={error} />
      <Button type="submit" variant="fiber" className={btnFull} disabled={busy} busy={busy}>
        {busy ? "Creating…" : "Create Superadmin"}
      </Button>
    </AuthCard>
  );
}
