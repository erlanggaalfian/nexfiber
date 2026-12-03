import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { lazy, StrictMode, Suspense, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Link, Route, Routes, useLocation } from "react-router";
import { Compass, LockKey } from "@phosphor-icons/react";
import { PageTitle, ROLE_LABEL, Skeleton } from "./components/data";
import { Card } from "./components/ui/Card";
import { Layout } from "./components/Layout";
import { ChangePasswordPage, RequireAuth, useAuth } from "./lib/auth";
// Side effect: lib/theme menerapkan tema tersimpan/sistem saat dimuat, sebelum
// render pertama — penting untuk /login dan /setup yang tidak memanggil useTheme().
import "./lib/theme";
import { pageTitle } from "./lib/nav";
import type { Role } from "./lib/api";
import { Dashboard } from "./pages/Dashboard";
import { Lainnya } from "./pages/Lainnya";
import { Login } from "./pages/Login";
import { GraphData } from "./pages/settings/GraphData";
import { Setup } from "./pages/Setup";
import "./styles/index.css";

/** Route lazy (React.lazy + Suspense): halaman di bawah ini tidak dibutuhkan
 *  saat pertama buka (first paint = Login/Setup atau Dashboard), jadi kodenya
 *  dipecah jadi chunk terpisah oleh Vite dan dimuat saat rutenya dibuka.
 *  Fallback memakai Skeleton bersama (baris 42px, tanpa pulse) supaya tinggi
 *  halaman tidak melompat saat chunk tiba.
 *  Yang sengaja TETAP eager: Login/Setup (entry point), Dashboard (first
 *  paint), Lainnya (71 baris, menu saja — chunk sendiri tidak sebanding
 *  dengan kilat loading saat ganti tab bawah), GraphData (JSX rutenya dipatok
 *  persis oleh tests/graph-data.check.mjs — jangan dibungkus Suspense). */
const Configured = lazy(() =>
  import("./pages/Configured").then((m) => ({ default: m.Configured })));
const Unconfigured = lazy(() =>
  import("./pages/Unconfigured").then((m) => ({ default: m.Unconfigured })));
const AuthorizeOnu = lazy(() =>
  import("./pages/AuthorizeOnu").then((m) => ({ default: m.AuthorizeOnu })));
const OnuDetail = lazy(() =>
  import("./pages/OnuDetail").then((m) => ({ default: m.OnuDetail })));
const OltDetail = lazy(() =>
  import("./pages/OltDetail").then((m) => ({ default: m.OltDetail })));
const Logs = lazy(() =>
  import("./pages/Logs").then((m) => ({ default: m.Logs })));
const OltManagement = lazy(() =>
  import("./pages/settings/OltManagement").then((m) => ({ default: m.OltManagement })));
const UserManagement = lazy(() =>
  import("./pages/settings/UserManagement").then((m) => ({ default: m.UserManagement })));
const OnuTypes = lazy(() =>
  import("./pages/settings/OnuTypes").then((m) => ({ default: m.OnuTypes })));
const Splitters = lazy(() =>
  import("./pages/settings/Splitters").then((m) => ({ default: m.Splitters })));
const SpeedProfile = lazy(() =>
  import("./pages/settings/SpeedProfile").then((m) => ({ default: m.SpeedProfile })));

function PageFallback() {
  return <Skeleton rows={4} text="Memuat halaman…" />;
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 30_000, retry: 2, refetchOnWindowFocus: true, refetchIntervalInBackground: false },
  },
});

/** Keadaan kosong satu halaman penuh: ikon, judul, satu kalimat, satu
 *  aksi utama. Dipakai 404, halaman belum dibangun, dan gerbang peran
 *  supaya tiga layar itu tidak polos dan seragam. */
function PageEmpty({ icon, title, body }: { icon: ReactNode; title: string; body: string }) {
  return (
    <Card className="mx-auto mt-10 flex max-w-xl flex-col items-center px-6 py-14 text-center">
      <span aria-hidden className="mb-4 flex h-12 w-12 items-center justify-center rounded-full bg-subtle text-muted">
        {icon}
      </span>
      <h2 className="text-lg font-semibold text-ink">{title}</h2>
      <p className="mt-1.5 max-w-sm text-sm text-muted">{body}</p>
      <Link to="/" className="mt-6 inline-flex min-h-11 items-center rounded-full bg-brand px-5 text-sm font-semibold text-on-fiber">
        Kembali ke Dashboard
      </Link>
    </Card>
  );
}

function NotFound() {
  return (
    <>
      <PageTitle title="Halaman tidak ditemukan" />
      <PageEmpty
        icon={<Compass size={24} />}
        title="Halaman tidak ditemukan"
        body="Alamat ini tidak ada di Nexfiber. Periksa kembali alamatnya, atau kembali ke Dashboard."
      />
    </>
  );
}

// ponytail: routes for later stages render this until their page is built.
function Placeholder() {
  const title = pageTitle(useLocation().pathname);
  return (
    <>
      <PageTitle title={title} />
      <PageEmpty
        icon={<Compass size={24} />}
        title="Belum tersedia"
        body={`Halaman ${title} belum dibangun pada tahap ini.`}
      />
    </>
  );
}

/** Gate role di UI, konsisten dengan menu (settingsFor): bukan redirect diam-diam,
 *  melainkan halaman penjelasan + tautan ke Dashboard. Gate backend tetap penentu. */
function RequireSettingsRole({ roles, children }: { roles: Role[]; children: ReactNode }) {
  const { me } = useAuth();
  if (!roles.includes(me.role)) {
    return (
      <>
        <PageTitle title="Tidak ada akses" />
        <PageEmpty
          icon={<LockKey size={24} />}
          title="Tidak ada akses"
          body={`Halaman ini hanya untuk ${roles.map((r) => ROLE_LABEL[r] ?? r).join(", ")}. Peran kamu: ${ROLE_LABEL[me.role] ?? me.role}.`}
        />
      </>
    );
  }
  return <>{children}</>;
}

const MANAGERS: Role[] = ["superadmin", "admin"];

// Hanya halaman "Segera" yang dikenal yang masih memakai Placeholder; URL settings
// lain yang tidak dikenal diarahkan ke NotFound (bukan Placeholder yang menyamarkan typo).
const LATER = [
  "/settings/vpn", "/settings/tr069",
];

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route path="/login" element={<Login />} />
          <Route path="/setup" element={<Setup />} />
          <Route element={<RequireAuth><Layout /></RequireAuth>}>
            <Route index element={<Dashboard />} />
            <Route path="/unconfigured" element={<Suspense fallback={<PageFallback />}><Unconfigured /></Suspense>} />
            <Route path="/unconfigured/authorize/:oltId/:serial" element={<Suspense fallback={<PageFallback />}><AuthorizeOnu /></Suspense>} />
            <Route path="/configured" element={<Suspense fallback={<PageFallback />}><Configured /></Suspense>} />
            <Route path="/onu/:id" element={<Suspense fallback={<PageFallback />}><OnuDetail /></Suspense>} />
            <Route path="/lainnya" element={<Lainnya />} />
            <Route path="/akun/password" element={<ChangePasswordPage />} />
            <Route path="/olt/:id" element={<Suspense fallback={<PageFallback />}><OltDetail /></Suspense>} />
            <Route path="/settings/olts" element={<Suspense fallback={<PageFallback />}><RequireSettingsRole roles={MANAGERS}><OltManagement /></RequireSettingsRole></Suspense>} />
            <Route path="/settings/users" element={<Suspense fallback={<PageFallback />}><RequireSettingsRole roles={MANAGERS}><UserManagement /></RequireSettingsRole></Suspense>} />
            <Route path="/settings/onu-types" element={<Suspense fallback={<PageFallback />}><RequireSettingsRole roles={MANAGERS}><OnuTypes /></RequireSettingsRole></Suspense>} />
            <Route path="/settings/splitters" element={<Suspense fallback={<PageFallback />}><Splitters /></Suspense>} />
            <Route path="/settings/speed-profiles" element={<Suspense fallback={<PageFallback />}><SpeedProfile /></Suspense>} />
            <Route path="/settings/graph-data" element={<RequireSettingsRole roles={MANAGERS}><GraphData /></RequireSettingsRole>} />
            <Route path="/logs" element={<Suspense fallback={<PageFallback />}><Logs /></Suspense>} />
            {LATER.map((p) => <Route key={p} path={p} element={<Placeholder />} />)}
            <Route path="/settings/*" element={<NotFound />} />
            <Route path="*" element={<NotFound />} />
          </Route>
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
