import { LockKey } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useState, type FormEvent, type ReactNode } from "react";
import { Navigate } from "react-router";
import { PageTitle, StaleBanner } from "../components/data";
import { PasswordField } from "../components/onu/modals/ModalShell";
import { AuthCard, AuthHead } from "../components/ui/AuthCard";
import { detailCardShell } from "../components/ui/Card";
import { AuthError } from "../components/ui/AuthError";
import { Button } from "../components/ui/button";
import { api, getToken, setToken, type Me } from "./api";
import { btnFull, formActionsEnd, mutedText, mutedTextXs } from "../components/crud";

type Auth = { me: Me; isManager: boolean; isSuperadmin: boolean; logout: () => void };
const AuthContext = createContext<Auth | null>(null);

export async function login(username: string, password: string) {
  const r = await api<{ access_token: string }>("/api/auth/login", { method: "POST", json: { username, password } });
  setToken(r.access_token);
}

/** Form ganti password yang ditampilkan saat must_change_password aktif.

    Sebelumnya flag ini tidak pernah dibaca di mana pun, sehingga password
    sementara hasil reset berlaku selamanya. Login tetap berhasil (token
    valid), tapi pengguna tidak bisa masuk ke aplikasi sebelum mengganti
    password lewat endpoint /api/auth/change-password — itu jalan keluarnya,
    bukan jebakan tanpa jalan. Setelah berhasil, token lama tercabut karena
    password_hash berubah, jadi token sesi ini ikut diganti lewat login ulang
    sederhana: form ini memanggil change-password lalu memaksa login ulang
    dengan password baru supaya sesi berjalan dengan token yang baru. */
function ChangePasswordForm({ onDone, title, page = false }: { onDone: () => void; title?: string; page?: boolean }) {
  const [error, setError] = useState("");
  const [fieldErrors, setFieldErrors] = useState<{ old?: string; new?: string; confirm?: string }>({});
  const [busy, setBusy] = useState(false);
  const [oldPw, setOldPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [confirm, setConfirm] = useState("");
  const change = useMutation({
    mutationFn: (body: { old_password: string; new_password: string }) =>
      api<void>("/api/auth/change-password", { method: "POST", json: body }),
  });
  /* Ketidakcocokan tidak diumumkan sebagai galat saat mengetik
     (pola Setup putaran 80): galat muncul saat submit, kecocokan
     dinyatakan positif lewat strengthHint di bawah. */
  // Backend menolak password baru yang sama dengan yang lama (422);
  // peringatkan di isian sebelum kirim supaya tidak berakhir galat server.
  const sameAsOld = newPw.length > 0 && newPw === oldPw;
  // Tanpa panjang minimum (keputusan pemilik 2026-12-05): password
  // baru cukup terisi, sama dengan ulangannya, dan berbeda dari yang
  // lama. Meter kekuatan di bawah tetap petunjuk, bukan syarat.
  // Tombol simpan tidak dimatikan diam-diam: submit memvalidasi dan
  // menyebut isian yang kurang, pola yang sama dengan Login dan Setup.
  // Meter kekuatan password (prototipe putaran 13): 3 segmen dari panjang
  // dan ragam karakter. Segmen pertama menuntut dua ragam karakter:
  // delapan karakter satu ragam ("aaaaaaaa") tetap Lemah, bukan Cukup.
  const classes = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((r) => r.test(newPw)).length;
  const strength = newPw.length === 0 ? 0
    : newPw.length >= 16 && classes >= 3 ? 3
    : newPw.length >= 12 && classes >= 2 ? 2
    : newPw.length >= 8 && classes >= 2 ? 1 : 0;
  const strengthLabel = ["", "Fair", "Strong", "Very strong"][strength];
  const strengthTone = ["", "bg-warn", "bg-brand", "bg-up"][strength];
  // Kecocokan dinyatakan di petunjuk isian ulangi, pola Setup:
  // petunjuk lama menempelkan "Password baru sama." ke isian
  // password baru padahal yang cocok adalah ulangannya
  // (putaran 124).
  const match = newPw === confirm && confirm.length > 0;
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    /* Galat validasi per isian + fokus ke isian itu (pola Login dan
       Setup); banner hanya untuk galat server. */
    if (!oldPw) {
      setFieldErrors({ old: "Current password is required." });
      document.getElementById("pw-old")?.focus();
      return;
    }
    /* Batas 128 berlaku juga untuk password saat ini
       (ChangePasswordRequest): tempelan raksasa lama
       terkirim menjadi galat umum banner (putaran 267). */
    if (oldPw.length > 128) {
      setFieldErrors({ old: "Current password must be at most 128 characters." });
      document.getElementById("pw-old")?.focus();
      return;
    }
    if (!newPw) {
      setFieldErrors({ new: "New password is required." });
      document.getElementById("pw-new")?.focus();
      return;
    }
    /* Batas 128 karakter semua jalur password (keputusan pemilik
       2026-12-05): nyatakan di isian, bukan menunggu penolakan
       server yang tidak menunjuk isiannya (putaran 126). */
    if (newPw.length > 128) {
      setFieldErrors({ new: "New password must be at most 128 characters." });
      document.getElementById("pw-new")?.focus();
      return;
    }
    if (sameAsOld) {
      document.getElementById("pw-new")?.focus();
      return;
    }
    if (newPw !== confirm) {
      setFieldErrors({ confirm: "New passwords do not match." });
      document.getElementById("pw-confirm")?.focus();
      return;
    }
    setFieldErrors({});
    setBusy(true);
    setError("");
    try {
      await change.mutateAsync({ old_password: oldPw, new_password: newPw });
      onDone();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to change password.");
      setBusy(false);
      /* Penolakan server hampir selalu password saat ini salah:
         fokuskan isiannya, pola galat per isian di atas. */
      document.getElementById("pw-old")?.focus();
    }
  }
  const fields = (
    <>
      <PasswordField label="Current password" id="pw-old" error={fieldErrors.old} value={oldPw}
               onChange={(v) => { setOldPw(v); setFieldErrors((p) => ({ ...p, old: undefined })); if (error) setError(""); }}
               autoComplete="current-password" />
      {/* Label kekuatan terhubung aria-describedby ke isian kata
          sandi baru (putaran 201): aria-live saja mengumumkannya
          saat mengetik, tetapi fokus ulang ke isian ini tidak
          membacanya. */}
      {/* Batas 128 dinyatakan di muka (putaran 253): galat
          sesudah submit saja membuat penempel password panjang
          baru tahu belakangan. */}
      <PasswordField label="New password" id="pw-new" value={newPw} describedBy="pw-new-strength"
               onChange={(v) => { setNewPw(v); setFieldErrors((p) => ({ ...p, new: undefined })); if (error) setError(""); }}
               autoComplete="new-password" hint="At most 128 characters."
               error={fieldErrors.new ?? (sameAsOld ? "New password must not be the same as the old password." : undefined)} />
      {/* Meter selalu dirender setinggi tetap: kemunculannya pada
          ketikan pertama lama mendorong isian ulangi turun
          sekitar 34px (putaran 124). Jalur kosong adalah keadaan
          awal meter, labelnya menyusul saat ada ketikan. */}
      {/* Distance meter ke isian berikutnya mb-3.5 setoken
          tumpukan Field/PasswordField: mb-3 lama membuat
          isian ulangi 2px lebih rapat dari jarak antar
          isian lain di formulir ini (putaran 225). */}
      <div className="-mt-1 mb-3.5">
        <div className="flex gap-1" aria-hidden>
          {[1, 2, 3].map((i) => (
            <span key={i} className={`h-1.5 flex-1 rounded-full ${i <= strength ? strengthTone : "bg-subtle"}`} />
          ))}
        </div>
        {/* Label meter adalah petunjuk di bawah isian: mt-1.5
            setoken petunjuk Field, bukan mt-1 (putaran 173). */}
        <p id="pw-new-strength" className={`mt-1.5 h-4 ${mutedTextXs}`} aria-live="polite">{newPw.length > 0 ? `Strength: ${strengthLabel || "Weak"}` : ""}</p>
      </div>
      <PasswordField label="Repeat new password" id="pw-confirm" value={confirm}
               onChange={(v) => { setConfirm(v); setFieldErrors((p) => ({ ...p, confirm: undefined })); if (error) setError(""); }}
               autoComplete="new-password"
               hint={match ? "New passwords match." : "Retype the same new password."} hintTone={match ? "up" : "muted"}
               error={fieldErrors.confirm} />
      <AuthError message={error} />
    </>
  );
  if (page) {
    return (
      // Judul dan kartu satu kolom 560px: tepi judul sejajar tepi kartu,
      // ruang kosong di kanan terbaca sebagai ruang napas, bukan sisa.
      <div className="w-full max-w-[560px]">
        <PageTitle title="Change Password" icon={<LockKey size={16} aria-hidden />} meta="Password for your Nexfiber account." />
        <form noValidate onSubmit={submit} className={`entrance w-full ${detailCardShell}`}>
          {fields}
          {/* Sesudah simpan sesi lama tercabut dan pengguna masuk lagi
              dengan password baru; nyatakan di muka supaya tidak
              terbaca sebagai keluar mendadak tanpa sebab. */}
          {/* Catatan kaki form mt-2 setoken catatan kartu
              pengaturan TR-069/VPN, bukan mt-1 yang menempel
              ke petunjuk isian di atasnya (putaran 179). */}
          {/* Akibat simpan terhubung ke tombolnya (putaran 205):
              catatan lepas lama tidak terbaca saat tombol
              Simpan difokuskan. */}
          <p id="pw-save-consequence" className={`mt-2 ${mutedText}`}>After saving, you will be signed out and sign in again with the new password.</p>
          <div className={formActionsEnd}>
            <Button type="submit" variant="fiber" className="max-md:w-full" disabled={busy} busy={busy} aria-describedby="pw-save-consequence">
              {busy ? "Saving…" : "Save password"}
            </Button>
          </div>
        </form>
      </div>
    );
  }
  return (
    /* Kartu auth bersama yang sama dengan Login/Setup (logo terpusat,
       lebar 400px, hak cipta di bawah kartu), bukan salinan kartu
       420px berlogo kiri yang menyimpang dari keluarga auth. */
    <AuthCard onSubmit={submit}>
      <AuthHead title={title ?? "Your password must be changed"} subtitle="Replace your temporary password with a new password to sign in." />
      {fields}
      {/* Akibat simpan sama dengan cabang halaman (putaran 207):
          jalur wajib ganti ini juga mencabut token lama dan
          memaksa masuk lagi, jadi akibatnya dinyatakan dan
          terhubung ke tombolnya, bukan hanya di cabang halaman. */}
      <p id="pw-save-consequence" className={`mt-2 text-center ${mutedText}`}>After saving, you will sign in again with the new password.</p>
      <Button type="submit" variant="fiber" className={`mt-4 ${btnFull}`} disabled={busy} busy={busy} aria-describedby="pw-save-consequence">
        {busy ? "Saving…" : "Change password"}
      </Button>
    </AuthCard>
  );
}

/** Halaman ganti password mandiri (/akun/password): pakai ulang form yang sama
 *  dengan jalur wajib, lalu logout paksa sesudahnya — token lama tercabut saat
 *  password berubah, jadi sesi harus dimulai ulang dengan password baru. */
export function ChangePasswordPage() {
  const qc = useQueryClient();
  return (
    <ChangePasswordForm
      page
      title="Change Password"
      onDone={() => {
        setToken(null);
        qc.clear();
        location.assign("/login");
      }}
    />
  );
}

export function RequireAuth({ children }: { children: ReactNode }) {
  const qc = useQueryClient();
  const token = getToken();
  // staleTime terbatas 60 detik (bukan Infinity): perubahan role/status user
  // (mis. dinonaktifkan/diminta ganti password) tidak lagi tertahan selamanya
  // di cache sampai refresh penuh. Dipilih staleTime, bukan invalidate ["me"]
  // di SSE, supaya tidak ada refetch tiap job selesai.
  const q = useQuery({ queryKey: ["me"], queryFn: () => api<Me>("/api/auth/me"), enabled: !!token, staleTime: 60_000 });
  if (!token) return <Navigate to="/login" replace />;
  if (q.isPending) return (
    <main className="flex min-h-dvh items-center justify-center p-4" aria-busy>
      <p className="text-muted">Loading session…</p>
    </main>
  );
  const status = (q.error as (Error & { status?: number }) | null)?.status;
  if (status === 401) return <Navigate to="/login" replace />;
  if (q.isError && !q.data) {
    // Jalan buntu sebelumnya: hanya teks error tanpa aksi apa pun.
    // 401 sudah diarahkan ke login di atas. Error lain (network/server)
    // tanpa data sesi lama diberi tombol Coba lagi dan Keluar.
    const logout = () => {
      setToken(null);
      qc.clear();
      location.assign("/login");
    };
    return (
      <main className="flex min-h-dvh flex-col items-center justify-center gap-4 p-4">
        <p className="text-down" role="alert">Failed to load session: {q.error.message}</p>
        <div className="flex gap-2">
          <Button variant="fiber" onClick={() => void qc.invalidateQueries({ queryKey: ["me"] })} busy={q.isFetching}>
            Try Again
          </Button>
          <Button onClick={logout}>Sign Out</Button>
        </div>
      </main>
    );
  }
  // Galat penyegaran non-401 dengan data sesi lama: aplikasi tetap
  // berjalan memakai sesi terakhir, banner di bawah menyatakan
  // penyegaran gagal. Sesi lama tidak dibuang oleh galat latar.
  const me = q.data;
  if (me.must_change_password) {
    return (
      <ChangePasswordForm
        onDone={() => {
          // Token lama tercabut saat password berubah; arahkan ke login
          // supaya pengguna masuk dengan token baru, bukan token tercabut.
          setToken(null);
          qc.clear();
          location.assign("/login");
        }}
      />
    );
  }
  const logout = () => {
    // Cabut token di server dulu (best-effort): tanpa ini token lama tetap
    // hidup sampai kedaluwarsa walau localStorage sudah dibersihkan.
    void api<void>("/api/auth/logout", { method: "POST" }).catch(() => undefined).finally(() => {
      setToken(null);
      qc.clear();
      location.assign("/login");
    });
  };
  // Menu visibility only; the backend enforces scope and roles on every endpoint (PRD 3.7).
  return (
    <AuthContext value={{ me, isManager: me.role !== "user", isSuperadmin: me.role === "superadmin", logout }}>
      {q.isError && (
        <div className="p-4 pb-0">
          <StaleBanner
            message="Session refresh failed. The last session data is still in use."
            onRetry={() => void qc.invalidateQueries({ queryKey: ["me"] })}
            busy={q.isFetching}
          />
        </div>
      )}
      {children}
    </AuthContext>
  );
}

export function useAuth() {
  const a = useContext(AuthContext);
  if (!a) throw new Error("useAuth outside RequireAuth");
  return a;
}
