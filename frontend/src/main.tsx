import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { tableCardShell } from "./components/ui/Card";
import { lazy, StrictMode, Suspense, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router";
import { Compass, LockKey } from "@phosphor-icons/react";
import { EmptyPageCard, NotFoundPage, PageTitle, Skeleton, roleIs, roleLabel } from "./components/data";
import { skeletonField, toolbarRowCenter } from "./components/crud";
import { OnuDetailSkeleton } from "./components/onu/detail/OnuDetailSkeleton";
import { OLT_MANAGER_ONLY, OLT_TABS, OltDetailSkeleton, resolveOltTab } from "./components/olt/OltDetailSkeleton";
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
 *  Fallback-nya berbentuk halaman tujuannya (PageFallback di bawah,
 *  tanpa pulse) supaya chunk yang tiba menggantikan bentuk yang
 *  sama dengan skeleton halamannya, bukan bar generik.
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
const Tr069 = lazy(() =>
  import("./pages/settings/Tr069").then((m) => ({ default: m.Tr069 })));
const VpnTunnels = lazy(() =>
  import("./pages/settings/VpnTunnels").then((m) => ({ default: m.VpnTunnels })));

/* Fallback Suspense berbentuk halaman yang akan datang, bukan bar
   generik "Memuat halaman…": fallback generik lama tampil sesaat
   lalu digantikan skeleton halaman (putaran 119/120) sehingga
   pengguna melihat dua lapis skeleton yang tidak berhubungan
   (tangkapan sesudah putaran 120, rute Configured). Bentuk per
   keluarga rute mencerminkan skeleton halamannya sendiri —
   daftar: PageTitle berjudul asli + kartu TableCard berbar kepala
   dan Skeleton kartu; Detail ONU: baris tautan balik, kartu
   Device, grid Informasi dan Status-Layanan berpitch DRow,
   kartu grafik; Detail OLT: judul, kartu kepala, baris KPI,
   strip kesehatan, tab pill, kartu isi; Otorisasi: kartu bagian
   berisian dan kartu Ringkasan — supaya chunk yang tiba
   menggantikan bentuk yang sama, bukan melompat ke bentuk lain. */
function PageFallback() {
  const { pathname, search } = useLocation();
  const { isManager } = useAuth();
  const title = pageTitle(pathname);
  /* Detail ONU dan Detail OLT memakai skeleton halamannya
     sendiri (komponen bersama): salinan tangan lama menyimpang
     dari skeleton halaman (tile 32px, baris 12/10 tanpa blok
     Rx dan kartu diagnostik, kepala tab generik) sehingga
     chunk yang tiba tetap melompat (putaran 151). */
  if (pathname.startsWith("/onu/")) return <OnuDetailSkeleton />;
  if (pathname.startsWith("/olt/")) {
    const tabs = isManager ? OLT_TABS : OLT_TABS.filter((t) => !OLT_MANAGER_ONLY.includes(t));
    const tabParam = resolveOltTab(new URLSearchParams(search).get("tab"));
    const tab = tabParam !== null && tabs.includes(tabParam) ? tabParam : "OLT Detail";
    return <OltDetailSkeleton tab={tab} isManager={isManager} />;
  }
  if (pathname.startsWith("/unconfigured/authorize")) {
    return (
      <div aria-busy>
        <p className="sr-only" role="status">Loading ONU…</p>
        <div aria-hidden>
          {/* Kepala halaman dicerminkan seperti AuthorizeSkeleton
              (putaran 144): tautan kembali desktop dan tile ikon
              judul, supaya chunk yang tiba tidak melompat. */}
          <div className="mb-6">
            <div className="mb-1 hidden h-11 items-center lg:flex"><div className="h-5 w-28 bg-sunken" /></div>
            <div className="flex min-h-12 items-center gap-2.5 max-lg:min-h-0">
              <div className="size-6 shrink-0 rounded-md bg-sunken max-lg:hidden" />
              <div className="min-w-0">
                <div className="h-7 w-48 bg-sunken max-lg:hidden" />
                <div className="mt-1 h-4 w-72 max-w-full bg-sunken" />
              </div>
            </div>
          </div>
          <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_340px]">
            <div className="grid gap-6">
              {Array.from({ length: 2 }, (_, c) => (
                <div key={c} className="rounded-xl border border-line/60 bg-surface p-5 sm:p-6">
                  <div className="h-5 w-28 bg-sunken" />
                  <div className="mt-1.5 h-4 w-56 max-w-full bg-sunken" />
                  <div className="mt-4 grid gap-x-4 gap-y-4 sm:grid-cols-2">
                    {Array.from({ length: 4 }, (_, i) => (
                      <div key={i}>
                        <div className="h-4 w-24 bg-sunken" />
                        <div className="mt-1.5 h-11 rounded-md bg-sunken" />
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
            <div className="rounded-xl border border-line/60 bg-surface p-5 sm:p-6">
              <div className="h-5 w-24 bg-sunken" />
              <div className="mt-3 divide-y divide-line/60">
                {Array.from({ length: 5 }, (_, i) => (
                  <div key={i} className="h-10 bg-sunken" />
                ))}
              </div>
              <div className="mt-4 h-11 rounded-md bg-sunken" />
            </div>
          </div>
        </div>
      </div>
    );
  }
  return (
    <div aria-busy>
      {/* Judul asli dicerminkan utuh (putaran 144): tile ikon, baris
          meta, dan tombol aksi halaman daftar Settings semuanya ada
          di halaman aslinya, jadi judul polos lama membuat judul
          bergeser 34px dan isi melompat turun saat chunk tiba. */}
      <PageTitle title={title} icon={<span aria-hidden className="block size-4 rounded-sm bg-sunken" />}
                 meta={<span aria-hidden className="block h-4 w-72 max-w-full bg-sunken" />}>
        <span aria-hidden className="block h-[42px] w-40 rounded-md bg-sunken max-lg:min-h-11" />
      </PageTitle>
      {/* Baris bilah cari dicerminkan (putaran 572): semua halaman
          daftar di fallback generik ini membuka dengan bilah alat
          berisi SearchField (OLT Management, Users, ONU Types,
          Speed Profile, TR-069, VPN, Splitters, Configured,
          Unconfigured, Logs), tetapi fallback lama langsung
          menaruh kartu tabel di bawah judul sehingga kartu
          melompat turun 62px desktop (isian 42px + mb-5) dan
          64px mobile (44px + mb-5) saat chunk tiba, terukur
          live di /olt (tabel asli y236 desktop dan kartu pertama
          y247 mobile berbanding kartu skeleton tepat di bawah
          judul). Cerminnya memakai token toolbarRowCenter dan
          skeletonField yang sama dengan bilah aslinya, selebar
          pembungkus SearchField bawaan (min-w-52 flex-1
          sm:max-w-sm); kontrol tambahan bilah yang lebih ramai
          (filter Configured/Unconfigured/Logs) tetap menggeser
          seperlunya, bukan lagi seluruh baris cari. */}
      <div className={toolbarRowCenter} aria-hidden>
        <span className="relative min-w-52 flex-1 sm:max-w-sm">
          <span className={`block ${skeletonField}`} />
        </span>
      </div>
      <section className={tableCardShell}>
        <div className="hidden h-[42px] border-b border-strong bg-subtle lg:block" aria-hidden />
        <Skeleton rows={4} mobileCards text={`Loading ${title}…`} />
      </section>
    </div>
  );
}

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { staleTime: 30_000, retry: 2, refetchOnWindowFocus: true, refetchIntervalInBackground: false },
  },
});

/** Keadaan kosong satu halaman penuh memakai EmptyPageCard bersama
 *  (components/data.tsx): 404, halaman belum dibangun, dan gerbang peran
 *  satu bentuk yang sama. */
function PageEmpty({ icon, title, body }: { icon: ReactNode; title: string; body: string }) {
  return <EmptyPageCard icon={icon} title={title} detail={body} />;
}

function NotFound() {
  return <NotFoundPage />;
}

// ponytail: routes for later stages render this until their page is built.
function Placeholder() {
  const title = pageTitle(useLocation().pathname);
  return (
    <>
      <PageTitle title={title} icon={<Compass size={16} aria-hidden />} />
      <PageEmpty
        icon={<Compass size={24} />}
        title="Not available yet"
        body={`The ${title} page has not been built at this stage yet.`}
      />
    </>
  );
}

/** Gate role di UI, konsisten dengan menu (settingsFor): bukan redirect diam-diam,
 *  melainkan halaman penjelasan + tautan ke Dashboard. Gate backend tetap penentu. */
function RequireSettingsRole({ roles, children }: { roles: Role[]; children: ReactNode }) {
  const { me } = useAuth();
  if (!roles.some((r) => roleIs(me.role, r))) {
    return (
      <>
        <PageTitle title="No access" icon={<LockKey size={16} aria-hidden />} />
        <PageEmpty
          icon={<LockKey size={24} />}
          title="Insufficient role"
          body={`This page is only for ${roles.map((r) => roleLabel(r)).join(", ")}. Your role: ${roleLabel(me.role)}.`}
        />
      </>
    );
  }
  return <>{children}</>;
}

const MANAGERS: Role[] = ["superadmin", "admin"];

/* Alias alamat lama meneruskan query dan hash ke rute
   kanonisnya (putaran 606): Navigate polos membuangnya,
   sehingga tautan penanda buku /settings/types?q=..&page=2
   atau /olt?q=.. mendarat di daftar tanpa saringan halaman
   pertama seolah saringannya tidak pernah ada. Halaman tujuan
   tetap menyaring parameternya sendiri lewat whitelist-nya. */
function AliasRedirect({ to }: { to: string }) {
  const { search, hash } = useLocation();
  return <Navigate to={{ pathname: to, search, hash }} replace />;
}

// Hanya halaman "Segera" yang dikenal yang masih memakai Placeholder; URL settings
// lain yang tidak dikenal diarahkan ke NotFound (bukan Placeholder yang menyamarkan typo).
// VPN Tunnels dan TR-069 sudah jadi halaman nyata (2026-12-04).
const LATER: string[] = [];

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
            <Route path="/olt" element={<AliasRedirect to="/settings/olts" />} />
            {/* Alamat polos tanpa parameter wajib diarahkan ke
                halaman kanonisnya, bukan "Page not found" generik
                yang mengaku alamatnya tidak ada (putaran 274). */}
            <Route path="/authorize" element={<AliasRedirect to="/unconfigured" />} />
            <Route path="/unconfigured/authorize" element={<AliasRedirect to="/unconfigured" />} />
            <Route path="/onu" element={<AliasRedirect to="/configured" />} />
            <Route path="/settings" element={<AliasRedirect to="/lainnya" />} />
            {/* Alias alamat lama yang masih dipakai tautan dan
                penanda buku: tanpa ini ketiganya jatuh ke halaman
                tidak ditemukan padahal halamannya ada (tangkapan
                putaran 118). */}
            <Route path="/settings/types" element={<AliasRedirect to="/settings/onu-types" />} />
            <Route path="/settings/speed-profile" element={<AliasRedirect to="/settings/speed-profiles" />} />
            <Route path="/password" element={<AliasRedirect to="/akun/password" />} />
            <Route path="/olt/:id" element={<Suspense fallback={<PageFallback />}><OltDetail /></Suspense>} />
            <Route path="/settings/olts" element={<Suspense fallback={<PageFallback />}><RequireSettingsRole roles={MANAGERS}><OltManagement /></RequireSettingsRole></Suspense>} />
            <Route path="/settings/users" element={<Suspense fallback={<PageFallback />}><RequireSettingsRole roles={MANAGERS}><UserManagement /></RequireSettingsRole></Suspense>} />
            <Route path="/settings/onu-types" element={<Suspense fallback={<PageFallback />}><RequireSettingsRole roles={MANAGERS}><OnuTypes /></RequireSettingsRole></Suspense>} />
            <Route path="/settings/splitters" element={<Suspense fallback={<PageFallback />}><Splitters /></Suspense>} />
            <Route path="/settings/speed-profiles" element={<Suspense fallback={<PageFallback />}><SpeedProfile /></Suspense>} />
            <Route path="/settings/graph-data" element={<RequireSettingsRole roles={MANAGERS}><GraphData /></RequireSettingsRole>} />
            <Route path="/settings/tr069" element={<Suspense fallback={<PageFallback />}><RequireSettingsRole roles={MANAGERS}><Tr069 /></RequireSettingsRole></Suspense>} />
            <Route path="/settings/vpn" element={<Suspense fallback={<PageFallback />}><RequireSettingsRole roles={MANAGERS}><VpnTunnels /></RequireSettingsRole></Suspense>} />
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
