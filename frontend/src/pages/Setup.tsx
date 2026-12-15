import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useState, type FormEvent } from "react";
import { Navigate, useNavigate } from "react-router";
import { Button } from "../components/ui/button";
import { ApiError, api, getToken, setToken } from "../lib/api";
import { shouldAutoFocus } from "../lib/desktopFocus";
import { AuthCard, AuthError, AuthSkeleton, Field, focusField, PasswordField, useSetupNeeded } from "./Login";
import { AuthHead } from "../components/ui/AuthCard";
import { btnFull, focusFirstVisible } from "../components/crud";
import { withinCodePoints } from "../lib/formSchemas";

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
    /* Enter kedua selagi POST pertama berjalan membuat
       POST kedua menjawab 404 dan membelokkan pengguna
       yang baru berhasil ke Login (putaran 281). */
    if (busy) return;
    const f = new FormData(e.currentTarget);
    /* Username dinilai dan dikirim sesudah trim (putaran
       291, pola Login): pola backend berjalan pada nilai
       mentah sebelum validator strip-nya, jadi spasi tepi
       hasil tempelan lama ditolak padahal username
       efektifnya sah. */
    const username = String(f.get("username") ?? "").trim();
    /* Galat validasi tampil per isian dan fokus pindah ke isian itu,
       sama seperti Login; banner hanya untuk galat server. */
    if (!/^[A-Za-z0-9_.\-]{3,64}$/.test(username)) {
      setFieldErrors({ username: "Username must be 3 to 64 characters: letters, numbers, dots, underscores, or hyphens." });
      focusField("setup-username");
      return;
    }
    /* Name dinilai dan dikirim sesudah trim seperti username
       (putaran 291): max_length backend berjalan pada nilai
       mentah sebelum clean_name men-strip-nya, jadi nama sah
       ber-spasi tepi hasil tempelan lama ditolak galat isiannya
       padahal nama efektifnya sah (putaran 313). */
    const fullName = String(f.get("full_name") ?? "").trim();
    if (!fullName) {
      setFieldErrors({ fullName: "Name is required." });
      focusField("setup-full-name");
      return;
    }
    /* Batas backend full_name (maks 255, tanpa karakter
       kontrol lewat clean_name): nama tempelan raksasa lama
       terkirim menjadi galat umum banner (putaran 267).
       Dinilai per code point seperti max_length pydantic
       (putaran 283), bukan unit UTF-16. */
    if (!withinCodePoints(255)(fullName)) {
      setFieldErrors({ fullName: "Name must be at most 255 characters." });
      focusField("setup-full-name");
      return;
    }
    if (/[\u0000-\u001f\u007f]/.test(fullName)) {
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
    if (!withinCodePoints(128)(password)) {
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
          username,
          full_name: fullName,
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
      /* Penolakan server umum lama hanya menampilkan banner dan
         fokus tertinggal di tombol, jadi pengguna keyboard dan
         pembaca layar harus menebak mulai memperbaiki dari mana,
         padahal galat per isian di atas selalu memindahkan fokus
         (pola Login putaran 492 dan ganti password 491). Fokus
         kembali ke isian pertama dengan isinya dipilih supaya
         ketikan perbaikan menggantikannya. Ditunda satu frame:
         fieldset putaran 490 masih disabled pada saat sinkron ini
         (setBusy(false) belum dirender), jadi focus() sinkron
         gagal diam-diam (putaran 493). */
      requestAnimationFrame(() => focusField("setup-username", true));
    }
  }

  /* Try Again status setup yang berhasil melepas kartu galat
     dari DOM bersama tombol yang terfokus, jadi fokus jatuh
     ke body tepat saat formulir pulih; autoFocus desktop
     menyelamatkan desktop saja, mobile tidak (pola Login,
     terbukti live di /login mobile: activeElement BODY).
     Pindah ke isian pertama formulir yang mendarat, ditunda
     satu frame; Try Again yang gagal lagi tetap dipulihkan
     Button ke tombolnya sendiri (putaran 509). */
  const retrySetup = async () => {
    const r = await setup.refetch();
    if (!r.isError) requestAnimationFrame(() => focusFirstVisible("input"));
  };
  /* Pesan galat muat terakhir diingat supaya kartu galat tetap
     tampil selagi Try Again berjalan: refetch sesudah galat
     mengembalikan query ke pending tanpa data, jadi cabang
     skeleton lama mengganti kartu galat 378px menjadi kerangka
     formulir 726px, tombol Try Again lepas dari DOM bersama
     fokusnya, dan busy tombol itu tidak pernah terlihat; sesudah
     gagal lagi kartu menyusut kembali dengan fokus tertinggal
     di body (terukur live putaran 565, desktop dan mobile).
     Kartu galat yang tetap terpasang membuat spinner busy
     terlihat dan fokus dipulihkan Button saat sibuk selesai. */
  const [loadError, setLoadError] = useState("");
  useEffect(() => {
    if (setup.isError) setLoadError(setup.error.message);
  }, [setup.isError, setup.error]);
  // Saat query pending tampilkan kerangka kartu auth bersama yang sama
  // bentuknya dengan form (4 isian, petunjuk di semua isian).
  if (setup.isPending && !loadError) return (
    <AuthSkeleton title="Initial Setup" subtitle="Create the first Superadmin account to get started." fields={4} hintFields={[0, 1, 2, 3]} twoLineHints={[0]} narrowTwoLineHints={[1]} />
  );
  /* Query status gagal bukan berarti penyiapan selesai: data
     kosong karena galat tidak boleh mengarahkan ke Login seolah
     Superadmin sudah ada (putaran 124). */
  if (setup.isError || (setup.isPending && loadError)) return (
    <AuthCard onSubmit={(e) => e.preventDefault()}>
      <AuthHead title="Initial Setup" subtitle="Create the first Superadmin account to get started." />
      <AuthError message={`Failed to load setup status: ${setup.error?.message ?? loadError}`} />
      <Button type="button" variant="fiber" className={btnFull} busy={setup.isFetching} onClick={() => void retrySetup()}>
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
      {/* Isian terkunci selagi pembuatan berjalan (pola fieldset
          login putaran 489): suntingan di tengah jalan lama tetap
          diterima padahal yang terkirim nilai saat tombol ditekan,
          jadi akun bisa tercipta dengan kata sandi lama sementara
          layar menunjukkan kata sandi hasil suntingan (putaran 490). */}
      {/* Isian penutup mb-4 pola Login putaran 564: celah ke
          banner galat dan tombol antarblok 16px, bukan 14px
          ritme antar isian dari mb-3.5 pembungkusnya. */}
      <fieldset disabled={busy} aria-busy={busy || undefined} className="m-0 min-w-0 border-0 p-0 [&>*:last-child]:mb-4">
        <Field label="Username" name="username" id="setup-username" mono error={fieldErrors.username}
               onChange={() => { setFieldErrors((p) => ({ ...p, username: undefined })); if (error) setError(""); }}
               autoFocus={shouldAutoFocus()} autoComplete="username" spellCheck={false} autoCapitalize="none" autoCorrect="off"
               pattern="[A-Za-z0-9_.\-]{3,64}" placeholder="Example: superadmin"
               hint="3 to 64 characters: letters, numbers, dots, underscores, or hyphens." />
        <Field label="Name" name="full_name" id="setup-full-name" error={fieldErrors.fullName}
               onChange={() => { setFieldErrors((p) => ({ ...p, fullName: undefined })); if (error) setError(""); }}
               autoComplete="name" placeholder="Example: Operator One" hint="Full name of the Superadmin account owner." />
        <PasswordField label="Password" id="setup-password" error={fieldErrors.password} value={password}
                       onChange={(v) => { setPassword(v); setFieldErrors((p) => ({ ...p, password: undefined, confirm: undefined })); if (error) setError(""); }}
                       autoComplete="new-password" hint="At most 128 characters." />
        <PasswordField label="Repeat password" id="setup-confirm" value={confirm}
                       onChange={(v) => { setConfirm(v); setFieldErrors((p) => ({ ...p, confirm: undefined })); if (error) setError(""); }}
                       autoComplete="new-password"
                       hint={match ? "Passwords match." : "Retype the same password."} hintTone={match ? "up" : "muted"}
                       error={fieldErrors.confirm} />
      </fieldset>
      <AuthError message={error} />
      <Button type="submit" variant="fiber" className={btnFull} disabled={busy} busy={busy}>
        {busy ? "Creating…" : "Create Superadmin"}
      </Button>
    </AuthCard>
  );
}
