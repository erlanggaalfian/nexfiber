import { LockKey, WaveSine } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useState, type FormEvent, type ReactNode } from "react";
import { Navigate } from "react-router";
import { PageTitle, StaleBanner } from "../components/data";
import { PasswordField } from "../components/onu/modals/ModalShell";
import { AuthError } from "../components/ui/AuthError";
import { Button } from "../components/ui/button";
import { ThemeToggle } from "../components/ui/ThemeToggle";
import { api, getToken, setToken, type Me } from "./api";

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
  // Backend menolak kata sandi baru yang sama dengan yang lama (422);
  // peringatkan di isian sebelum kirim supaya tidak berakhir galat server.
  const sameAsOld = newPw.length > 0 && newPw === oldPw;
  // Tanpa panjang minimum (keputusan pemilik 2026-12-05): kata sandi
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
  const strengthLabel = ["", "Cukup", "Kuat", "Sangat kuat"][strength];
  const strengthTone = ["", "bg-warn", "bg-brand", "bg-up"][strength];
  // Petunjuk hanya saat ada yang perlu dinyatakan: cocok terbukti,
  // atau sama-dengan-lama (ditampilkan sebagai galat di bawah).
  // Cabang lama "Ulangi kata sandi yang sama di bawah" tampil sejak
  // isian masih kosong dan menggandakan petunjuk isian ulangi
  // (tangkapan putaran 58).
  const strengthHint = newPw === confirm && confirm.length > 0
    ? "Kata sandi baru sama."
    : undefined;
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    /* Galat validasi per isian + fokus ke isian itu (pola Login dan
       Setup); banner hanya untuk galat server. */
    if (!oldPw) {
      setFieldErrors({ old: "Kata sandi saat ini wajib diisi." });
      document.getElementById("pw-old")?.focus();
      return;
    }
    if (!newPw) {
      setFieldErrors({ new: "Kata sandi baru wajib diisi." });
      document.getElementById("pw-new")?.focus();
      return;
    }
    if (sameAsOld) {
      document.getElementById("pw-new")?.focus();
      return;
    }
    if (newPw !== confirm) {
      setFieldErrors({ confirm: "Kata sandi baru belum sama." });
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
      setError(err instanceof Error ? err.message : "Ganti kata sandi gagal");
      setBusy(false);
      /* Penolakan server hampir selalu kata sandi saat ini salah:
         fokuskan isiannya, pola galat per isian di atas. */
      document.getElementById("pw-old")?.focus();
    }
  }
  const fields = (
    <>
      <PasswordField label="Kata sandi saat ini" id="pw-old" error={fieldErrors.old} value={oldPw}
               onChange={(v) => { setOldPw(v); setFieldErrors((p) => ({ ...p, old: undefined })); }}
               autoComplete="current-password" />
      <PasswordField label="Kata sandi baru" id="pw-new" value={newPw}
               onChange={(v) => { setNewPw(v); setFieldErrors((p) => ({ ...p, new: undefined })); }}
               autoComplete="new-password"
               hint={sameAsOld ? undefined : strengthHint}
               error={fieldErrors.new ?? (sameAsOld ? "Kata sandi baru tidak boleh sama dengan kata sandi lama." : undefined)} />
      {newPw.length > 0 && (
        <div className="-mt-1 mb-3">
          <div className="flex gap-1" aria-hidden>
            {[1, 2, 3].map((i) => (
              <span key={i} className={`h-1.5 flex-1 rounded-full ${i <= strength ? strengthTone : "bg-subtle"}`} />
            ))}
          </div>
          <p className="mt-1 text-xs text-muted" aria-live="polite">Kekuatan: {strengthLabel || "Lemah"}</p>
        </div>
      )}
      <PasswordField label="Ulangi kata sandi baru" id="pw-confirm" value={confirm}
               onChange={(v) => { setConfirm(v); setFieldErrors((p) => ({ ...p, confirm: undefined })); }}
               autoComplete="new-password"
               hint="Ketik ulang kata sandi baru yang sama."
               error={fieldErrors.confirm} />
      <AuthError message={error} />
    </>
  );
  if (page) {
    return (
      // Judul dan kartu satu kolom 560px: tepi judul sejajar tepi kartu,
      // ruang kosong di kanan terbaca sebagai ruang napas, bukan sisa.
      <div className="w-full max-w-[560px]">
        <PageTitle title="Ubah kata sandi" icon={<LockKey size={16} aria-hidden />} meta="Kata sandi akun masuk Nexfiber" />
        <form noValidate onSubmit={submit} className="entrance w-full rounded-card border border-subtle bg-surface p-7 shadow-card sm:p-8">
          {fields}
          {/* Sesudah simpan sesi lama tercabut dan pengguna masuk lagi
              dengan kata sandi baru; nyatakan di muka supaya tidak
              terbaca sebagai keluar mendadak tanpa sebab. */}
          <p className="mt-1 text-sm text-muted">Sesudah disimpan, Anda akan keluar dan masuk lagi dengan kata sandi baru.</p>
          <div className="mt-4 flex justify-end">
            <Button type="submit" variant="fiber" className="max-md:w-full" disabled={busy} busy={busy}>
              {busy ? "Menyimpan…" : "Simpan kata sandi"}
            </Button>
          </div>
        </form>
      </div>
    );
  }
  return (
    <main className="flex min-h-dvh flex-col items-center justify-center bg-canvas p-4">
      {/* Sama seperti kartu auth Login/Setup: halaman tanpa top bar
          tetap punya toggle tema di sudut kanan atas. */}
      <ThemeToggle className="fixed right-4 top-4" />
      <form noValidate onSubmit={submit} className="entrance w-full max-w-[420px] rounded-card border border-subtle bg-surface p-7 shadow-modal sm:p-8">
        <p className="flex items-center gap-2.5 text-lg font-semibold text-ink">
          <span className="flex size-10 items-center justify-center rounded-md border border-brand-soft bg-brand-soft text-brand-text" aria-hidden>
            <WaveSine size={22} />
          </span>
          Nexfiber
        </p>
        <h1 className="mt-5 mb-1 text-xl font-semibold text-ink">{title ?? "Kata sandi Anda harus diganti"}</h1>
        <p className="mb-5 text-sm text-muted">Ganti kata sandi sementara dengan kata sandi baru untuk masuk.</p>
        {fields}
        <Button type="submit" variant="fiber" className="w-full justify-center" disabled={busy} busy={busy}>
          {busy ? "Menyimpan…" : "Ganti kata sandi"}
        </Button>
      </form>
    </main>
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
      title="Ubah kata sandi"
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
      <p className="text-muted">Memuat sesi…</p>
    </main>
  );
  const status = (q.error as (Error & { status?: number }) | null)?.status;
  if (status === 401) return <Navigate to="/login" replace />;
  if (q.isError && !q.data) {
    // Jalan buntu sebelumnya: hanya teks error tanpa aksi apa pun.
    // 401 sudah diarahkan ke login di atas. Error lain (jaringan/server)
    // tanpa data sesi lama diberi tombol Coba lagi dan Keluar.
    const logout = () => {
      setToken(null);
      qc.clear();
      location.assign("/login");
    };
    return (
      <main className="flex min-h-dvh flex-col items-center justify-center gap-4 p-4">
        <p className="text-down" role="alert">Gagal memuat sesi: {q.error.message}</p>
        <div className="flex gap-2">
          <Button variant="fiber" onClick={() => void qc.invalidateQueries({ queryKey: ["me"] })} busy={q.isFetching}>
            Coba lagi
          </Button>
          <Button onClick={logout}>Keluar</Button>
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
            message="Penyegaran sesi gagal. Data sesi terakhir tetap dipakai."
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