import { ArrowLeft, CaretDown, Check, List, MagnifyingGlass, Monitor, Moon, Sun, Warning, WaveSine, X } from "@phosphor-icons/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { DropdownMenu, Popover } from "radix-ui";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { Link, NavLink, Outlet, useLocation, useNavigate } from "react-router";
import { api, qs, type OltRow, type OnuRow, type Page, type PendingOnu, type SystemStatus } from "../lib/api";
import { useAuth } from "../lib/auth";
import { shouldAutoFocus } from "../lib/desktopFocus";
import { useJobStream } from "../lib/jobs";
import { HEADER, TABS, pageTitle, settingsFor } from "../lib/nav";
import { THEMES, useTheme, type Theme } from "../lib/theme";
import { fmtTime } from "./data";
import { ToastProvider } from "./ui/Toast";

const ROLE_LABEL = { superadmin: "Superadmin", admin: "Admin", user: "User" };
const overlay = "z-50 rounded-md border border-subtle bg-surface p-1 shadow-overlay";
const menuItem =
  "flex h-9 cursor-pointer items-center gap-2 rounded-sm px-2 text-sm text-primary outline-none data-[highlighted]:bg-subtle data-[highlighted]:outline-2 data-[highlighted]:outline-solid data-[highlighted]:outline-focus max-lg:min-h-12";

function usePending() {
  return useQuery({
    queryKey: ["pending"],
    queryFn: () => api<PendingOnu[]>("/api/onus/pending"),
    refetchInterval: 60_000,
  }).data?.length ?? 0;
}

function Badge({ n, className = "" }: { n: number; className?: string }) {
  if (!n) return null;
  return (
    /* Kapsul tint amber 10% + teks warn (Precision Utility Tahap 6): putih di
       atas amber solid hanya 2.15:1, jadi badge tidak lagi memakai fill amber. */
    <span className={`rounded-full bg-amber/10 px-1.5 font-mono text-xs leading-4 text-warn ring-1 ring-inset ring-amber/20 ${className}`}>
      {n > 99 ? "99+" : n}
    </span>
  );
}

/** Menu aktif netral (Precision Utility, Tahap 2, 2026-12-01 — MEMBALIK
 *  menu aktif brand-soft §15.4: latar bg-subtle + teks text-ink semibold +
 *  aksen kiri tipis 2px bg-brand, bukan latar brand-soft + teks brand-text). */
const menuClass = (active: boolean) =>
  `relative flex h-12 items-center gap-1.5 rounded-sm px-2 text-sm xl:px-3 ${
    active
      ? "bg-subtle font-semibold text-ink before:absolute before:left-0 before:top-1/2 before:h-5 before:w-[2px] before:-translate-y-1/2 before:rounded-full before:bg-brand"
      : "font-medium text-secondary hover:bg-subtle hover:text-primary"
  }`;

function SettingsMenu() {
  const { me } = useAuth();
  const { pathname } = useLocation();
  const items = settingsFor(me.role);
  const active = pathname.startsWith("/settings");
  return (
    <DropdownMenu.Root modal={false}>
      <DropdownMenu.Trigger className={menuClass(active)} aria-current={active ? "page" : undefined}>
        Settings <CaretDown size={12} aria-hidden />
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align="start" sideOffset={4} className={`${overlay} w-60`}>
          {items.map((i, idx) => {
            const sep = i.soon && !items[idx - 1]?.soon;
            const Ic = i.icon;
            const isActive = pathname === i.to;
            return (
              <div key={i.to}>
                {sep && <DropdownMenu.Separator className="my-1 h-px bg-line" />}
                {i.soon ? (
                  <DropdownMenu.Item disabled className={`${menuItem} cursor-not-allowed text-faint`}>
                    <Ic size={16} aria-hidden /> <span className="flex-1">{i.label}</span>
                    <span className="text-xs">Segera</span>
                  </DropdownMenu.Item>
                ) : (
                  <DropdownMenu.Item asChild className={`${menuItem}${isActive ? " relative bg-subtle font-semibold text-ink before:absolute before:left-0 before:top-1/2 before:h-5 before:w-[2px] before:-translate-y-1/2 before:rounded-full before:bg-brand" : ""}`}>
                    <Link to={i.to} aria-current={isActive ? "page" : undefined}>
                      <Ic size={16} aria-hidden /> {i.label}
                    </Link>
                  </DropdownMenu.Item>
                )}
              </div>
            );
          })}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

/** AUDIT §4.1 zona kanan: pill status Live Worker/OLT yang ringkas — titik +
 *  label pendek, detail di popover. Sumbernya hanya state frontend yang sudah
 *  ada: GET /api/system/status (polling 30 dtk, sama seperti sebelumnya) +
 *  status koneksi SSE dari useJobStream (disconnected, diteruskan Layout).
 *  Tanpa endpoint baru, tanpa pulse (DESIGN §15.4 terjemahan #3: dot statis).
 *  `compact` = hanya titik (top bar mobile yang sempit); desktop menampilkan
 *  label, disembunyikan di bawah xl seperti sebelumnya demi ruang. */
function StatusPill({ disconnected, compact = false }: { disconnected: boolean; compact?: boolean }) {
  const q = useQuery({
    queryKey: ["system-status"],
    queryFn: () => api<SystemStatus>("/api/system/status"),
    refetchInterval: 30_000,
  });
  const alive = q.data?.worker_alive;
  // Tertunda = worker hidup tapi masih ada job yang mengantre (data yang sudah
  // diambil query ini, tanpa endpoint/polling baru, tanpa animasi pada titik).
  const stalled = alive && (q.data?.jobs_pending ?? 0) > 0;
  const label = q.isPending
    ? "Memeriksa"
    : !alive
      ? "Worker mati"
      : disconnected
        ? "Update terputus"
        : stalled
          ? "Sistem tertunda"
          : "Sistem aktif";
  const color = q.isPending ? "bg-idle" : !alive ? "bg-down" : disconnected || stalled ? "bg-warn" : "bg-up";
  return (
    <Popover.Root>
      <Popover.Trigger
        className="flex h-8 items-center gap-1.5 rounded-sm px-2 text-xs text-secondary transition-colors duration-[var(--motion-hover)] hover:bg-subtle hover:text-primary motion-reduce:transition-none"
        aria-label={`Status sistem: ${label}`}
      >
        <span className={`size-1.5 rounded-full ${color}`} aria-hidden />
        <span className={compact ? "sr-only" : "max-xl:sr-only"}>{label}</span>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content align="end" sideOffset={4} className={`${overlay} w-60 p-3 text-sm`}>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
            <dt className="text-secondary">Worker</dt>
            <dd>{alive ? "Aktif" : "Mati"} · {fmtTime(q.data?.worker_heartbeat_at ?? null)}</dd>
            <dt className="text-secondary">Job antre</dt>
            <dd className="font-mono">{q.data?.jobs_pending ?? "—"}</dd>
            <dt className="text-secondary">Poll terakhir</dt>
            <dd className="font-mono">{fmtTime(q.data?.last_poll_at ?? null)}</dd>
            <dt className="text-secondary">Update job</dt>
            <dd className={disconnected ? "text-warn" : undefined}>{disconnected ? "Terputus" : "Terhubung"}</dd>
          </dl>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

const initials = (name: string) =>
  name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0].toUpperCase()).join("") || "?";

function AvatarMenu() {
  const { me, logout } = useAuth();
  const [theme, setTheme] = useTheme();
  return (
    <DropdownMenu.Root modal={false}>
      <DropdownMenu.Trigger
        className="flex size-12 items-center justify-center lg:size-7"
        aria-label={`Akun ${me.full_name}`}
      >
        <span className="flex size-7 items-center justify-center rounded-full bg-subtle text-xs font-semibold text-primary">
          {initials(me.full_name)}
        </span>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align="end" sideOffset={4} className={`${overlay} w-60`}>
          <div className="px-2 py-1.5">
            <p className="truncate text-sm text-primary">{me.full_name}</p>
            <p className="text-xs text-secondary">{ROLE_LABEL[me.role]}</p>
          </div>
          <DropdownMenu.Separator className="my-1 h-px bg-line" />
          <DropdownMenu.Item asChild className={menuItem}>
            <Link to="/akun/password">Ganti password</Link>
          </DropdownMenu.Item>
          <DropdownMenu.Label className="px-2 pt-1.5 text-xs text-secondary">Tema</DropdownMenu.Label>
          <DropdownMenu.RadioGroup value={theme} onValueChange={(v) => setTheme(v as Theme)}>
            {THEMES.map(([v, l]) => (
              <DropdownMenu.RadioItem key={v} value={v} className={`${menuItem} data-[state=checked]:font-semibold`}>
                <span className="flex w-4 justify-center text-brand">{theme === v ? <Check size={14} aria-hidden /> : null}</span> {l}
              </DropdownMenu.RadioItem>
            ))}
          </DropdownMenu.RadioGroup>
          <DropdownMenu.Separator className="my-1 h-px bg-line" />
          <DropdownMenu.Item onSelect={logout} className={menuItem}>Logout</DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

const THEME_ICON = { system: Monitor, light: Sun, dark: Moon } as const;

/** DESIGN §3/§15.3 (D1): tombol toggle tema di top bar desktop dan di
 *  halaman auth (tanpa top bar). Siklus Sistem → Terang → Gelap, memakai
 *  useTheme() + THEMES yang sama dengan item radio Tema di AvatarMenu.
 *  Satu komponen bersama (DRY): dipakai DesktopHeader dan AuthCard. */
export function ThemeToggle({ className = "" }: { className?: string }) {
  const [theme, setTheme] = useTheme();
  const idx = THEMES.findIndex(([v]) => v === theme);
  const [nextValue] = THEMES[(idx + 1) % THEMES.length];
  const [, label] = THEMES[idx] ?? THEMES[0];
  const Ic = THEME_ICON[theme];
  const hint = `Tema: ${label}, klik untuk mengganti`;
  return (
    <button
      type="button"
      onClick={() => setTheme(nextValue)}
      className={`flex size-8 items-center justify-center rounded-sm text-secondary transition-colors duration-[var(--motion-hover)] hover:bg-subtle hover:text-primary motion-reduce:transition-none ${className}`}
      aria-label={hint}
      title={hint}
    >
      <Ic size={16} aria-hidden />
    </button>
  );
}

type SearchHit = { key: string; kind: "onu" | "olt"; title: string; sub: string; to: string };

/** AUDIT §4.1 zona tengah: pemicu Quick Search ringan. Desktop: tombol
 *  mirip input (240px, 32px, placeholder + hint ⌘K, DESIGN §11); mobile:
 *  tombol ikon saja. Palette-nya di QuickSearchPalette di bawah. */
function QuickSearchTrigger({ onOpen, compact = false }: { onOpen: () => void; compact?: boolean }) {
  if (compact) {
    return (
      <button
        type="button"
        onClick={onOpen}
        className="flex size-12 shrink-0 items-center justify-center rounded-sm text-secondary transition-colors duration-[var(--motion-hover)] hover:bg-subtle hover:text-primary motion-reduce:transition-none"
        aria-label="Cari ONU atau OLT (Ctrl+K)"
        title="Cari (Ctrl+K)"
      >
        <MagnifyingGlass size={20} aria-hidden />
      </button>
    );
  }
  return (
    <button
      type="button"
      onClick={onOpen}
      className="flex h-8 w-44 min-w-0 items-center gap-2 rounded-md border border-subtle bg-surface px-2.5 text-sm text-secondary transition-colors duration-[var(--motion-hover)] hover:bg-subtle hover:text-primary motion-reduce:transition-none xl:w-60"
      aria-label="Cari ONU atau OLT (Ctrl+K)"
    >
      <MagnifyingGlass size={14} aria-hidden className="shrink-0" />
      <span className="min-w-0 flex-1 truncate text-left">Cari SN, nama, OLT…</span>
      <kbd className="hidden shrink-0 rounded-sm border border-subtle px-1 font-mono text-xs xl:block">⌘K</kbd>
    </button>
  );
}

/** Palette Quick Search (DESIGN §11/§13: ⌘K/Ctrl+K atau "/"). Mencari SN /
 *  nama pelanggan lewat endpoint list yang sudah ada — GET /api/onus?q=
 *  (mencocokkan serial, nama pelanggan, customer_id, MAC, nama, alamat,
 *  PPPoE, external_id) dan GET /api/olts/rows?search= untuk OLT — tanpa
 *  endpoint backend baru. Hasil dikelompokkan ONU · OLT; Enter/klik
 *  membuka Detail ONU (/onu/:id) atau Detail OLT (/olt/:id). */
function QuickSearchPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const navigate = useNavigate();
  const [q, setQ] = useState("");
  const [debounced, setDebounced] = useState("");
  const [active, setActive] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const restoreFocusRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setQ("");
    setDebounced("");
    setActive(0);
    // Ingat elemen yang fokus sebelum palette terbuka (tombol pemicu atau
    // elemen lain saat dibuka lewat Ctrl+K), supaya fokus bisa kembali
    // ke sana saat palette ditutup tanpa navigasi.
    const prev = document.activeElement;
    restoreFocusRef.current = prev instanceof HTMLElement && prev !== inputRef.current ? prev : null;
    if (shouldAutoFocus()) inputRef.current?.focus();
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = "";
    };
  }, [open ]);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(q.trim()), 200);
    return () => clearTimeout(t);
  }, [q]);
  useEffect(() => { setActive(0); }, [debounced]);

  const ready = open && debounced.length >= 2;
  const onus = useQuery({
    queryKey: ["quick-search-onus", debounced],
    queryFn: () => api<Page<OnuRow>>(`/api/onus${qs({ q: debounced, page: 1, size: 8, sort: "serial" })}`),
    enabled: ready,
  });
  const olts = useQuery({
    queryKey: ["quick-search-olts", debounced],
    queryFn: () => api<OltRow[]>(`/api/olts/rows${qs({ search: debounced })}`),
    enabled: ready,
  });

  const hits = useMemo<SearchHit[]>(() => {
    const out: SearchHit[] = [];
    for (const o of onus.data?.items ?? []) {
      out.push({
        key: `onu-${o.id}`,
        kind: "onu",
        title: o.serial_number,
        sub: `${o.customer_name ?? o.name ?? "Tanpa nama"} · ${o.olt_name} ${o.slot}/${o.port}${o.onu_index === null ? "" : `:${o.onu_index}`}`,
        to: `/onu/${o.id}`,
      });
    }
    for (const o of olts.data ?? []) {
      out.push({
        key: `olt-${o.id}`,
        kind: "olt",
        title: o.name,
        sub: `${o.host} · ${o.onu_online}/${o.onu_count} ONU online`,
        to: `/olt/${o.id}`,
      });
    }
    return out;
  }, [onus.data, olts.data]);
  const onuHits = hits.filter((h) => h.kind === "onu");
  const oltHits = hits.filter((h) => h.kind === "olt");

  if (!open) return null;
  const close = () => {
    onClose();
    restoreFocusRef.current?.focus();
  };
  const go = (hit: SearchHit) => {
    onClose();
    navigate(hit.to);
  };
  const searching = ready && (onus.isPending || olts.isPending);
  const failed = ready && (onus.isError || olts.isError);
  const onKeyDown = (e: ReactKeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((a) => (hits.length ? (a + 1) % hits.length : 0));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => (hits.length ? (a - 1 + hits.length) % hits.length : 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (hits[active]) go(hits[active]);
    } else if (e.key === "Escape") {
      e.preventDefault();
      close();
    }
  };
  const row = (hit: SearchHit, index: number) => (
    <li key={hit.key} id={hit.key} role="option" aria-selected={index === active}>
      <button
        type="button"
        onClick={() => go(hit)}
        onMouseEnter={() => setActive(index)}
        className={`block w-full rounded-sm px-3 py-2 text-left transition-colors duration-[var(--motion-hover)] motion-reduce:transition-none ${index === active ? "bg-subtle" : ""}`}
      >
        <span className={`block truncate text-sm font-semibold ${hit.kind === "onu" ? "font-mono-num" : ""}`}>{hit.title}</span>
        <span className="block truncate text-xs text-secondary">{hit.sub}</span>
      </button>
    </li>
  );
  return (
    <div className="fixed inset-0 z-50" role="dialog" aria-modal="true" aria-label="Pencarian cepat">
      <button
        type="button"
        aria-label="Tutup pencarian"
        onClick={close}
        className="absolute inset-0 cursor-default bg-black/60"
      />
      <div className="entrance relative mx-auto mt-[10vh] w-[calc(100%-2rem)] max-w-[560px] overflow-hidden rounded-lg border border-subtle bg-surface shadow-modal">
        <div className="flex h-12 items-center gap-2 border-b border-subtle px-4">
          <MagnifyingGlass size={16} aria-hidden className="shrink-0 text-secondary" />
          <input
            ref={inputRef}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={onKeyDown}
            role="combobox"
            aria-expanded={ready}
            aria-controls="quick-search-results"
            aria-activedescendant={hits[active]?.key}
            placeholder="Cari SN, nama pelanggan, OLT…"
            aria-label="Cari SN, nama pelanggan, OLT"
            className="min-w-0 flex-1 bg-transparent text-base text-primary outline-none placeholder:text-faint"
          />
          {q && (
            <button
              type="button"
              onClick={() => setQ("")}
              className="flex size-8 shrink-0 items-center justify-center rounded-sm text-secondary hover:bg-subtle hover:text-primary"
              aria-label="Bersihkan pencarian"
            >
              <X size={16} aria-hidden />
            </button>
          )}
          <kbd className="hidden shrink-0 rounded-sm border border-subtle px-1 font-mono text-xs text-secondary sm:block">Esc</kbd>
        </div>
        <div id="quick-search-results" role="listbox" aria-label="Hasil pencarian" className="max-h-[50vh] overflow-y-auto p-1">
          {debounced.length < 2 ? (
            <p className="px-3 py-4 text-sm text-secondary">Ketik minimal 2 karakter untuk mencari SN, nama pelanggan, atau OLT.</p>
          ) : searching ? (
            <p className="px-3 py-4 text-sm text-secondary">Mencari…</p>
          ) : failed ? (
            <p className="px-3 py-4 text-sm text-down">Pencarian gagal. Coba lagi.</p>
          ) : hits.length === 0 ? (
            <p className="px-3 py-4 text-sm text-secondary">Tidak ada hasil untuk “{debounced}”.</p>
          ) : (
            <>
              {onuHits.length > 0 && (
                <section aria-label="ONU">
                  <h2 className="px-3 pb-1 pt-2 text-xs font-semibold uppercase tracking-wider text-secondary">ONU</h2>
                  <ul>{onuHits.map((h) => row(h, hits.indexOf(h)))}</ul>
                </section>
              )}
              {oltHits.length > 0 && (
                <section aria-label="OLT">
                  <h2 className="px-3 pb-1 pt-2 text-xs font-semibold uppercase tracking-wider text-secondary">OLT</h2>
                  <ul>{oltHits.map((h) => row(h, hits.indexOf(h)))}</ul>
                </section>
              )}
            </>
          )}
        </div>
        <p className="border-t border-subtle px-4 py-2 text-xs text-secondary">Panah atas/bawah untuk memilih, Enter untuk membuka, Esc untuk menutup.</p>
      </div>
    </div>
  );
}

/** AUDIT §4.1 zona kiri (mobile/tablet): drawer navigasi berisi item nav
 *  yang sudah ada — tab utama (HEADER + Logs, dari lib/nav), grup Pengaturan
 *  (settingsFor sesuai peran, sama seperti SettingsMenu/Lainnya), dan grup
 *  Akun. Bukan sidebar desktop: hanya dirender di bawah lg, menutup saat
 *  tautan diklik atau Esc ditekan. Backdrop bg-black/60 tanpa blur (glass
 *  hanya di top bar, DESIGN §15.4 terjemahan #2). */
function NavDrawer({ open, onClose, onClosed, pending }: { open: boolean; onClose: () => void; onClosed?: () => void; pending: number }) {
  const { me, logout } = useAuth();
  const { pathname } = useLocation();
  const [visible, setVisible] = useState(false);
  const [mounted, setMounted] = useState(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const onClosedRef = useRef(onClosed);
  onClosedRef.current = onClosed;
  const closeTimer = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (!open) return undefined;
    window.clearTimeout(closeTimer.current);
    setMounted(true);
    const raf = requestAnimationFrame(() => requestAnimationFrame(() => setVisible(true)));
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onCloseRef.current();
    };
    window.addEventListener("keydown", onKey);
    document.body.style.overflow = "hidden";
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("keydown", onKey);
      // Keluar: tetap terpasang selama slide-out 250ms (motion-panel),
      // baru unmount + kembalikan fokus ke pemicu lewat onClosed.
      setVisible(false);
      closeTimer.current = window.setTimeout(() => {
        setMounted(false);
        document.body.style.overflow = "";
        onClosedRef.current?.();
      }, 250);
    };
  }, [open]);
  if (!mounted) return null;
  const drawerItem = (active: boolean) =>
    `relative flex h-12 items-center gap-3 rounded-md px-3 text-sm transition-colors duration-[var(--motion-hover)] motion-reduce:transition-none ${
      active ? "bg-subtle font-semibold text-ink before:absolute before:left-0 before:top-1/2 before:h-5 before:w-[2px] before:-translate-y-1/2 before:rounded-full before:bg-brand" : "font-medium text-secondary hover:bg-subtle hover:text-primary"
    }`;
  const items = HEADER;
  return (
    <div className="fixed inset-0 z-50 lg:hidden" role="dialog" aria-modal="true" aria-label="Menu navigasi" id="nav-drawer">
      <button
        type="button"
        aria-label="Tutup menu navigasi"
        onClick={onClose}
        className={`absolute inset-0 cursor-default bg-black/60 transition-opacity duration-[var(--motion-panel)] ease-out motion-reduce:transition-none ${visible ? "opacity-100" : "opacity-0"}`}
      />
      <aside
        className={`absolute inset-y-0 left-0 flex w-72 max-w-[85vw] flex-col border-r border-subtle bg-surface shadow-modal transition-transform duration-[var(--motion-panel)] ease-out motion-reduce:transition-none ${visible ? "translate-x-0" : "-translate-x-full"}`}
      >
        <div className="flex h-14 shrink-0 items-center gap-2 border-b border-subtle px-4">
          <Link to="/" onClick={onClose} className="flex min-w-0 flex-1 items-center gap-2 text-[15px] font-semibold text-primary">
            <WaveSine size={20} aria-hidden className="shrink-0 text-brand" /> Nexfiber
          </Link>
          <button
            type="button"
            onClick={onClose}
            className="flex size-11 shrink-0 items-center justify-center rounded-sm text-secondary transition-colors duration-[var(--motion-hover)] hover:bg-subtle hover:text-primary motion-reduce:transition-none"
            aria-label="Tutup menu navigasi"
          >
            <X size={20} aria-hidden />
          </button>
        </div>
        <nav aria-label="Menu utama" className="min-h-0 flex-1 overflow-y-auto p-2">
          <ul>
            {items.map((i) => {
              const Ic = i.icon;
              const active = pathname === i.to;
              return (
                <li key={i.to}>
                  <NavLink to={i.to} end={i.to === "/"} onClick={onClose} aria-current={active ? "page" : undefined} className={drawerItem(active)}>
                    <Ic size={20} aria-hidden className="shrink-0" />
                    <span className="flex-1">{i.label}</span>
                    {i.to === "/unconfigured" && <Badge n={pending} />}
                  </NavLink>
                </li>
              );
            })}
          </ul>
          <h2 className="px-3 pb-1 pt-4 text-xs font-semibold uppercase tracking-wider text-secondary">Pengaturan</h2>
          <ul>
            {settingsFor(me.role).map((i) => {
              const Ic = i.icon;
              const active = pathname === i.to;
              return (
                <li key={i.to}>
                  {i.soon ? (
                    <span className={`${drawerItem(false)} text-faint`} aria-disabled>
                      <Ic size={20} aria-hidden className="shrink-0" />
                      <span className="flex-1">{i.label}</span>
                      <span className="text-xs">Segera</span>
                    </span>
                  ) : (
                    <NavLink to={i.to} onClick={onClose} aria-current={active ? "page" : undefined} className={drawerItem(active)}>
                      <Ic size={20} aria-hidden className="shrink-0" />
                      <span className="flex-1">{i.label}</span>
                    </NavLink>
                  )}
                </li>
              );
            })}
          </ul>
          <h2 className="px-3 pb-1 pt-4 text-xs font-semibold uppercase tracking-wider text-secondary">Akun</h2>
          <ul>
            <li>
              <Link to="/akun/password" onClick={onClose} className={drawerItem(pathname === "/akun/password")}>
                Ganti password
              </Link>
            </li>
            <li>
              <button type="button" onClick={logout} className={`${drawerItem(false)} w-full text-down`}>
                Logout
              </button>
            </li>
          </ul>
        </nav>
      </aside>
    </div>
  );
}

/** AUDIT §4.1: top bar sticky 56px (h-14) dengan glass halus — bg-surface/80
 *  + backdrop-blur-md, border-b border-subtle, z-30 — di desktop dan mobile.
 *  Tiga zona: kiri logo + nav atas desktop (tetap, DESIGN §11), tengah
 *  pemicu Quick Search, kanan pill status + ThemeToggle + AvatarMenu.
 *  Tanpa CTA berat halaman (aksi halaman tetap di Page Header). */
function DesktopHeader({ pending, disconnected, onSearchOpen }: { pending: number; disconnected: boolean; onSearchOpen: () => void }) {
  return (
    <header className="sticky top-0 z-30 hidden h-14 border-b border-subtle bg-surface/80 backdrop-blur-md lg:block">
      <div className="mx-auto flex h-full max-w-[1440px] items-center gap-4 px-8">
        <Link to="/" className="flex shrink-0 items-center gap-2 text-[15px] font-semibold text-primary">
          <WaveSine size={20} aria-hidden className="text-brand" /> Nexfiber
        </Link>
        <nav aria-label="Menu utama" className="flex shrink-0 items-center gap-1">
          {HEADER.slice(0, 3).map((i) => (
            <NavLink key={i.to} to={i.to} end className={({ isActive }) => menuClass(isActive)}>
              {i.label}
              {i.to === "/unconfigured" && <Badge n={pending} />}
            </NavLink>
          ))}
          <SettingsMenu />
          <NavLink to="/logs" className={({ isActive }) => menuClass(isActive)}>Logs</NavLink>
        </nav>
        <div className="flex min-w-0 flex-1 justify-center">
          <QuickSearchTrigger onOpen={onSearchOpen} />
        </div>
        <div className="ml-auto flex shrink-0 items-center gap-2">
          <StatusPill disconnected={disconnected} />
          <ThemeToggle />
          <AvatarMenu />
        </div>
      </div>
    </header>
  );
}

/** Konteks section mikro di atas judul top bar mobile, hanya untuk halaman
 *  turunan (detail/settings/akun): halaman tab sudah punya konteks dari
 *  label tabnya sendiri. */
function pageSection(path: string): string | null {
  if (path.startsWith("/settings/")) return "Pengaturan";
  if (path.startsWith("/onu/")) return "Configured";
  if (path.startsWith("/olt/")) return "OLT Management";
  if (path.startsWith("/unconfigured/authorize")) return "Unconfigured";
  if (path === "/akun/password") return "Akun";
  return null;
}

function MobileTopBar({ isTab, title, section, disconnected, onSearchOpen, onMenuOpen, menuBtnRef }: {
  isTab: boolean;
  title: string;
  section: string | null;
  disconnected: boolean;
  onSearchOpen: () => void;
  onMenuOpen: () => void;
  menuBtnRef: { current: HTMLButtonElement | null };
}) {
  const navigate = useNavigate();
  // Bila tidak ada riwayat kembali (mis. dibuka langsung lewat URL), kembali ke
  // Dashboard, bukan navigate(-1) yang tidak ke mana-mana.
  const goBack = () => { window.history.length > 1 ? navigate(-1) : navigate("/"); };
  return (
    <header className="sticky top-0 z-30 flex h-[calc(3.5rem+env(safe-area-inset-top))] items-center gap-1 border-b border-subtle bg-surface/80 px-3 pt-[env(safe-area-inset-top)] backdrop-blur-md lg:hidden">
      <button
        type="button"
        ref={menuBtnRef}
        onClick={onMenuOpen}
        className="-ml-1 flex size-12 shrink-0 items-center justify-center rounded-sm text-primary transition-colors duration-[var(--motion-hover)] hover:bg-subtle motion-reduce:transition-none"
        aria-label="Buka menu navigasi"
        aria-controls="nav-drawer"
      >
        <List size={20} aria-hidden />
      </button>
      {!isTab && (
        <button onClick={goBack} className="flex size-12 shrink-0 items-center justify-center rounded-sm transition-colors duration-[var(--motion-hover)] hover:bg-subtle motion-reduce:transition-none" aria-label="Kembali">
          <ArrowLeft size={20} />
        </button>
      )}
      {/* Breadcrumb ringkas: konteks halaman (eyebrow muted) + judul halaman.
          tracking-display diwariskan ke judul (letter-spacing -0.015em,
          didefinisikan Tahap 0); keduanya truncate supaya tidak menabrak
          pill status + cari + avatar di kanan. */}
      <span className="min-w-0 flex-1">
        {section && (
          <span className="block truncate text-[11px] font-medium uppercase tracking-wider text-muted">{section}</span>
        )}
        <span className="block truncate text-base font-semibold leading-tight tracking-display text-primary">{title}</span>
      </span>
      <StatusPill disconnected={disconnected} compact />
      <QuickSearchTrigger onOpen={onSearchOpen} compact />
      <AvatarMenu />
    </header>
  );
}

function BottomNav({ pending }: { pending: number }) {
  const { pathname } = useLocation();
  const qc = useQueryClient();
  return (
    <nav
      aria-label="Menu utama"
      className="fixed inset-x-0 bottom-0 z-40 grid grid-cols-5 border-t border-subtle bg-surface pb-[env(safe-area-inset-bottom)] lg:hidden"
    >
      {TABS.map((t) => {
        const active = pathname === t.to;
        const Ic = t.icon;
        return (
          <Link
            key={t.to}
            to={t.to}
            aria-current={active ? "page" : undefined}
            onClick={() => {
              if (!active) return;
              scrollTo({ top: 0 });
              qc.invalidateQueries();
            }}
            className={`flex h-16 flex-col items-center justify-center gap-1 text-xs ${active ? "font-semibold text-ink" : "font-medium text-secondary"}`}
          >
            <span className="relative flex h-8 w-14 items-center justify-center">
              <span
                className={`absolute inset-0 rounded-nav bg-subtle transition-transform duration-[var(--motion-hover)] ease-out motion-reduce:transition-none ${active ? "scale-100" : "scale-0"}`}
                aria-hidden
              />
              <Ic size={24} aria-hidden weight={active ? "fill" : "regular"} className={`relative ${active ? "text-ink" : ""}`} />
              {t.to === "/unconfigured" && <Badge n={pending} className="absolute -top-1 right-1" />}
            </span>
            {t.label}
          </Link>
        );
      })}
    </nav>
  );
}

export function Layout() {
  const { disconnected } = useJobStream();
  const pending = usePending();
  const { pathname } = useLocation();
  const isTab = TABS.some((t) => t.to === pathname);
  const [searchOpen, setSearchOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const menuBtnRef = useRef<HTMLButtonElement | null>(null);
  // Shortcut global Quick Search (DESIGN §13): Cmd/Ctrl+K membuka/menutup,
  // "/" membuka bila tidak sedang mengetik di field. Palette sendiri
  // menangani Esc dan panah/Enter di inputnya.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      const typing = !!t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable);
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearchOpen((v) => !v);
        return;
      }
      if (e.key === "/" && !typing && !searchOpen) {
        e.preventDefault();
        setSearchOpen(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [searchOpen]);
  return (
    <ToastProvider>
    <div className="min-h-dvh">
      <a href="#konten" className="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:bg-surface focus:p-2">
        Langsung ke konten
      </a>
      {disconnected && (
        <p className="flex items-center justify-center gap-1.5 border-l-2 border-warn bg-sunken px-4 py-2 text-center text-xs text-warn" role="status">
          <Warning size={14} aria-hidden className="shrink-0" />
          <span>Koneksi update job terputus — pembaruan job mungkin tertunda sampai koneksi pulih.</span>
        </p>
      )}
      <DesktopHeader pending={pending} disconnected={disconnected} onSearchOpen={() => setSearchOpen(true)} />
      <MobileTopBar
        isTab={isTab}
        title={pageTitle(pathname)}
        section={pageSection(pathname)}
        disconnected={disconnected}
        onSearchOpen={() => setSearchOpen(true)}
        onMenuOpen={() => setDrawerOpen(true)}
        menuBtnRef={menuBtnRef}
      />
      <NavDrawer open={drawerOpen} onClose={() => setDrawerOpen(false)} onClosed={() => menuBtnRef.current?.focus()} pending={pending} />
      <QuickSearchPalette open={searchOpen} onClose={() => setSearchOpen(false)} />
      {/* Lembar halaman (framed-sheet, Tahap 2): satu-satunya wadah tingkat halaman.
          Desktop: lembar putih inset 8px (p-2 pembungkus) radius 16px tanpa shadow
          di atas ground tinted; isi padding 24px. Mobile (<1024px): frame hilang,
          lembar jadi layar (tanpa inset/radius), top bar 56px di atas ground. */}
      <div className="mx-auto max-w-[1440px] lg:p-2">
        <main id="konten" className={`bg-surface p-6 lg:rounded-sheet ${isTab ? "pb-[calc(6rem+env(safe-area-inset-bottom))] lg:pb-6" : "pb-[calc(1.5rem+env(safe-area-inset-bottom))] lg:pb-6"}`}>
          <Outlet />
        </main>
      </div>
      {isTab && <BottomNav pending={pending} />}
    </div>
    </ToastProvider>
  );
}
