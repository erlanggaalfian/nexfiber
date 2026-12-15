import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";
import { AuthCard, AuthHead } from "../components/ui/AuthCard";
import { AuthError } from "../components/ui/AuthError";
import { NoticeBanner } from "../components/data";
import { Button } from "../components/ui/button";
import { input, skeletonField, monoInput, btnFull, focusFirstVisible, mutedTextXs } from "../components/crud";
import { PasswordField, fieldError, fieldHint, fieldLabel } from "../components/onu/modals/ModalShell";

export { PasswordField };
/** Kartu auth bersama tinggal di ui/AuthCard (dipakai juga layar wajib
 *  ganti password di lib/auth); diteruskan dari sini supaya impor
 *  Setup tidak berubah. */
export { AuthCard } from "../components/ui/AuthCard";
import { api, getToken, setToken } from "../lib/api";
import { login } from "../lib/auth";
import { shouldAutoFocus } from "../lib/desktopFocus";
import { withinCodePoints } from "../lib/formSchemas";

export function Field({ label, hint, error, id, mono = false, ...rest }: { label: string; hint?: string; error?: string; mono?: boolean } & React.InputHTMLAttributes<HTMLInputElement>) {
  const autoId = useId();
  const fieldId = id ?? autoId;
  /* Galat menggantikan petunjuk, pola Row di ModalShell: petunjuk
     Setup username mengulang kalimat galatnya persis di atas galat
     itu sendiri (putaran 431), dan id petunjuk hanya masuk
     aria-describedby selagi petunjuk tampil. */
  const hintId = hint && !error ? `${fieldId}-hint` : undefined;
  const errorId = error ? `${fieldId}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;
  const required = rest.required !== false;
  return (
    /* Penanda galat pembungkus sama seperti PasswordField dan
       Field settings (putaran 444): tanpa ini isian teks auth
       yang galat hanya berteks merah, bingkainya tetap cobalt
       fokus, tidak merah seperti isian kata sandi. */
    <div className="mb-3.5" data-field-invalid={error ? "true" : undefined}>
      <label htmlFor={fieldId} className={fieldLabel}>
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </label>
      {/* Galat per isian sama seperti PasswordField: aria-invalid dan
          teks galat terhubung aria-describedby, bukan hanya banner
          umum yang tidak menyebut isian mana yang salah. */}
      <input required={required} aria-required={required || undefined} aria-invalid={error ? true : undefined}
             className={mono ? monoInput : input} id={fieldId} aria-describedby={describedBy} {...rest} />
      {hint && !error && <span id={hintId} className={fieldHint}>{hint}</span>}
      {error && <span id={errorId} className={fieldError} role="alert">{error}</span>}
    </div>
  );
}

/** Pindahkan fokus ke isian yang galat sesudah kirim: banner saja
 *  membuat pengguna keyboard dan pembaca layar menebak isian mana
 *  yang harus diperbaiki. */
export function focusField(id: string, select = false) {
  const el = document.getElementById(id);
  el?.focus();
  /* Sesudah penolakan kredensial isi kata sandi dipilih:
     kursor di ujung kata sandi salah lama membuat ketikan
     perbaikan menempel di belakangnya dan percobaan
     berikutnya hampir pasti gagal lagi (putaran 285). */
  if (select && el instanceof HTMLInputElement) el.select();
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
export function AuthSkeleton({ title, subtitle, fields, hintFields = [], twoLineHints = [], narrowTwoLineHints = [], footerNote }: {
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
  /** Indeks petunjuk yang hanya membungkus dua baris di ponsel
   *  sempit (petunjuk Name Setup, teks 239px: dua baris sampai
   *  viewport 329px, sebaris mulai 330px): barnya h-4 biasa dan
   *  h-8 di bawah 330px, tanpa ini kartu skeleton 320px 16px
   *  lebih pendek dari formulirnya dan meloncat saat tiba
   *  (putaran 541). */
  narrowTwoLineHints?: number[];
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
          /* Isian penutup mb-4 seperti fieldset formulir aslinya
             (putaran 564): celah ke bar tombol 16px antarblok,
             bukan 14px ritme antar isian. */
          <div key={i} className={i === fields - 1 ? "mb-4" : "mb-3.5"}>
            {/* Bar label setinggi baris label asli text-sm 18px
                (token --text-sm--line-height) dan bar petunjuk
                setinggi baris petunjuk 16px: h-5 lama 2px lebih
                tinggi per isian dari label aslinya
                (putaran 139). */}
            <div className="mb-1.5 h-[18px] w-28 rounded-sm bg-sunken" />
            {/* Isian asli 44px di bawah lg (max-lg:h-11); bar kerangka
                mengikuti supaya kartu tidak meloncat 2px per isian. */}
            <div className={skeletonField} />
            {hintFields.includes(i) && <div className={`mt-1.5 w-2/3 rounded-sm bg-sunken ${twoLineHints.includes(i) ? "h-8" : narrowTwoLineHints.includes(i) ? "h-4 max-[330px]:h-8" : "h-4"}`} />}
          </div>
        ))}
        <div className={skeletonField} />
        {/* Catatan bawah tombol Login membungkus dua baris pada
            viewport 406px ke bawah (terukur putaran 423: kartu
            skeleton mobile 390px setinggi 426px, formulir aslinya
            442px), jadi barnya dua baris di lebar itu dan sebaris
            mulai 407px; bar h-4 polos lama membuat kartu tumbuh
            16px saat formulir tiba di ponsel. */}
        {footerNote && <div className="mx-auto mt-5 h-4 w-3/4 rounded-sm bg-sunken max-[406px]:h-8" />}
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
    /* Enter kedua selagi permintaan pertama berjalan tidak
       boleh mengirim login ganda (putaran 281). */
    if (busy) return;
    const f = new FormData(e.currentTarget);
    /* Username dinilai dan dikirim sesudah trim (putaran
       291): batas max_length backend berjalan pada nilai
       mentah sebelum validator strip-nya, jadi tempelan
       ber-spasi tepi lama ditolak galat umum padahal
       username efektifnya sah. */
    const username = String(f.get("username") ?? "").trim();
    if (!username) {
      setFieldErrors({ username: "Username is required." });
      focusField("login-username");
      return;
    }
    /* Batas skema backend (username 64, password 128):
       tempelan raksasa lama terkirim menjadi galat umum
       banner, bukan galat isiannya (putaran 267). Dinilai per
       code point seperti max_length pydantic (putaran 283):
       .length UTF-16 menolak kata sandi astral sah di separuh
       batasnya. */
    if (!withinCodePoints(64)(username)) {
      setFieldErrors({ username: "Username must be at most 64 characters." });
      focusField("login-username");
      return;
    }
    if (!password) {
      setFieldErrors({ password: "Password is required." });
      focusField("login-password");
      return;
    }
    if (!withinCodePoints(128)(password)) {
      setFieldErrors({ password: "Password must be at most 128 characters." });
      focusField("login-password");
      return;
    }
    setFieldErrors({});
    setBusy(true);
    setError("");
    try {
      await login(username, password);
      // Selalu mendarat di Dashboard sesudah masuk (keputusan pemilik
      // 2026-12-03), bukan kembali ke halaman terakhir sebelum sesi habis.
      navigate("/", { replace: true });
    } catch (err) {
      setToken(null);
      setError(err instanceof Error ? mapLoginError(err.message) : "Sign in failed.");
      setBusy(false);
      /* Login ditolak hampir selalu soal password: fokuskan
         isiannya supaya bisa langsung diketik ulang, pola galat
         per isian di atas. Isinya dipilih supaya ketikan
         perbaikan menggantikan kata sandi salah, bukan
         menempel di belakangnya (putaran 285). Fokus ditunda
         satu frame: fieldset putaran 489 masih disabled pada
         saat sinkron ini (setBusy(false) belum dirender), jadi
         focus() lama gagal diam-diam dan fokus tertinggal di
         tombol (terbukti build lokal desktop dan mobile,
         putaran 492). */
      requestAnimationFrame(() => focusField("login-password", true));
    }
  }

  /* Try Again status setup yang berhasil melepas kartu galat
     dari DOM bersama tombol yang terfokus, jadi fokus jatuh
     ke body tepat saat formulir pulih; autoFocus desktop
     menyelamatkan desktop saja, mobile tidak (terbukti live:
     activeElement BODY di mobile). Pindah ke isian pertama
     formulir yang mendarat, ditunda satu frame; Try Again
     yang gagal lagi tetap dipulihkan Button ke tombolnya
     sendiri (putaran 509). */
  const retrySetup = async () => {
    const r = await setup.refetch();
    if (!r.isError) requestAnimationFrame(() => focusFirstVisible("input"));
  };
  /* Pesan galat muat terakhir diingat supaya kartu galat tetap
     tampil selagi Try Again berjalan, pola Setup putaran 565:
     refetch sesudah galat mengembalikan query ke pending tanpa
     data, jadi cabang skeleton lama mengganti kartu galat
     menjadi kerangka formulir, tombol Try Again lepas dari DOM
     bersama fokusnya, dan busy tombol itu tidak pernah terlihat. */
  const [loadError, setLoadError] = useState("");
  useEffect(() => {
    if (setup.isError) setLoadError(setup.error.message);
  }, [setup.isError, setup.error]);
  if (setup.isPending && !loadError) return (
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
  if (setup.isError || (setup.isPending && loadError)) return (
    <AuthCard onSubmit={(e) => e.preventDefault()}>
      <h1 className="sr-only">Sign In</h1>
      <AuthError message={`Failed to load setup status: ${setup.error?.message ?? loadError}`} />
      <Button type="button" variant="fiber" className={btnFull} busy={setup.isFetching} onClick={() => void retrySetup()}>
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
      {/* Isian terkunci selagi masuk berjalan (pola fieldset ganti
          password putaran 488): suntingan di tengah jalan lama tetap
          diterima padahal yang terkirim kredensial saat tombol
          ditekan, lalu penolakan memilih isi kata sandi hasil
          suntingan itu seolah itulah yang ditolak (putaran 489). */}
      {/* Isian penutup mb-4, bukan mb-3.5 bawaan pembungkusnya:
          celah isian terakhir ke banner galat dan ke tombol
          adalah celah antarblok 16px setoken banner ke tombol
          (mb-4 AuthError), terukur live putaran 564 celah lama
          14px di desktop dan mobile sehingga banner duduk 14px
          di bawah isian tetapi 16px di atas tombol. */}
      <fieldset disabled={busy} aria-busy={busy || undefined} className="m-0 min-w-0 border-0 p-0 [&>*:last-child]:mb-4">
        <Field label="Username" name="username" id="login-username" mono error={fieldErrors.username}
               onChange={() => { setFieldErrors((p) => ({ ...p, username: undefined })); if (error) setError(""); }}
               autoFocus={shouldAutoFocus()} autoComplete="username" spellCheck={false} autoCapitalize="none" autoCorrect="off"
               placeholder="Example: operator1" />
        <PasswordField label="Password" id="login-password" error={fieldErrors.password} value={password}
                       onChange={(v) => { setPassword(v); setFieldErrors((p) => ({ ...p, password: undefined })); if (error) setError(""); }}
                       autoComplete="current-password" />
      </fieldset>
      <AuthError message={error} />
      <Button type="submit" variant="fiber" className={btnFull} disabled={busy} busy={busy}>
        {busy ? "Signing in…" : "Sign In"}
      </Button>
      {/* Catatan akun belum ada hanya untuk kunjungan biasa:
          tiba dari Setup yang keburu selesai, nota di atas kartu
          sudah menyatakan akun Superadmin-nya terbuat, jadi
          catatan ini bertentangan konteksnya dan mengulang
          keterangan akun dua kali dalam satu kartu (putaran 599). */}
      {!setupDone && (
        <p className={`mt-5 text-center ${mutedTextXs}`}>No account yet? Accounts are created by a Nexfiber admin.</p>
      )}
    </AuthCard>
  );
}
