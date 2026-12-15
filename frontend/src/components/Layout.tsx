import { ArrowLeft, CaretDown, Check, MagnifyingGlass, Warning, WaveSine, X } from "@phosphor-icons/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Dialog, DropdownMenu, Popover } from "radix-ui";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { Link, Outlet, useLocation, useNavigate } from "react-router";
import { api, qs, type OnuRow, type Page, type SystemStatus } from "../lib/api";
import { useAuth } from "../lib/auth";
import { useJobStream } from "../lib/jobs";
import { jobToastTracker } from "../lib/jobToast";
import { describeJobError, formatJobError } from "../lib/jobError";
import { HEADER, TABS, pageTitle, settingsFor } from "../lib/nav";
import { CaretRight, ClockCounterClockwise, Key } from "@phosphor-icons/react";
import { THEMES, useTheme, type Theme } from "../lib/theme";
import { dashSr, fmtTime, nf, onuName, pluralUnit, ponLabel, retryRestoringFocus, roleLabel, statusDot, statusLabel } from "./data";
import { ToastProvider, useToast } from "./ui/Toast";
import { Button } from "./ui/button";
import { ThemeToggle } from "./ui/ThemeToggle";
const overlay = "z-50 rounded-md border border-subtle bg-surface p-1 shadow-overlay";
/* Item menu dropdown desktop 40px setoken tombol sm (h-9 lama 36px
   tertinggal di bawah patokan target desktop putaran 66); di bawah lg
   target sentuh 48px dipertahankan. */
/* Item menu, tautan kepala, tombol ikon, baris sheet, dan tab bawah
   berumpan tekan skala setoken Button (putaran 197): transition-colors
   lama tidak menganimasikan skala, dan baris sheet tidak bertransisi
   sama sekali. gap-2.5 setoken baris label text-sm berikon lain
   (label centang dan radio px-2, judul SectionHead): gap-2 lama
   satu-satunya baris ikon 16px ke label text-sm yang menempelkan
   glifnya 8px ke teks (putaran 230). */
/* Hover item dropdown hanya latar halus, tanpa outline biru:
   outline highlighted lama bertabrakan dengan latar menu aktif di
   atasnya sehingga terlihat dobel dan jelek (tangkapan pengguna
   2026-12-15, menu Settings). Menu aktif tetap beda lewat teks
   semibold dan aksen kiri. */
const menuItem =
  "flex h-10 origin-left cursor-pointer items-center gap-2.5 rounded-sm px-2 text-sm text-primary outline-none transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none active:scale-[0.99] data-[highlighted]:bg-subtle data-[highlighted]:text-ink max-lg:min-h-12";

function usePending() {
  /* Badge hanya butuh angka: endpoint count-only ber-scope (putaran
     39), bukan daftar pending sampai 1.000 baris yang panjangnya juga
     salah di atas 1.000. Kunci ["pending", "count"] ikut terinvalidate
     oleh invalidasi prefix ["pending"] sesudah job authorize. */
  return useQuery({
    queryKey: ["pending", "count"],
    queryFn: () => api<{ count: number }>("/api/onus/pending/count"),
    refetchInterval: 60_000,
  }).data?.count ?? 0;
}

function Badge({ n, className = "" }: { n: number; className?: string }) {
  if (!n) return null;
  return (
    /* Kapsul tint amber 10% + teks warn (Precision Utility Tahap 6): putih di
       atas amber solid hanya 2.15:1, jadi badge tidak lagi memakai fill amber. */
    /* font-mono-num: hitungan badge adalah angka teknis,
       tabular seperti angka lain (putaran 169). */
    <span className={`rounded-full bg-amber/10 px-1.5 font-mono-num text-xs leading-4 text-warn ring-1 ring-inset ring-amber/20 ${className}`}>
      {n > 99 ? "99+" : n}
    </span>
  );
}

/** Menu aktif netral (Precision Utility, Tahap 2, 2026-12-01 — MEMBALIK
 *  menu aktif brand-soft §15.4: latar bg-subtle + teks text-ink semibold +
 *  aksen kiri tipis 2px bg-brand, bukan latar brand-soft + teks brand-text). */
const menuClass = (active: boolean) =>
  `relative flex h-12 items-center gap-1.5 rounded-sm px-2 text-sm transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none active:scale-[0.98] xl:px-3 ${
    active
      ? "bg-subtle font-semibold text-ink before:absolute before:left-0 before:top-1/2 before:h-5 before:w-[2px] before:-translate-y-1/2 before:rounded-full before:bg-brand"
      : "font-medium text-secondary hover:bg-subtle hover:text-primary"
  }`;

function SettingsMenu() {
  const { me } = useAuth();
  const { pathname } = useLocation();
  const items = settingsFor(me.role);
  // Detail OLT (/olt/:id) dibuka dari OLT Management, jadi menu
  // Settings ikut menyala di sana setoken tab Pengaturan mobile.
  const active = pathname.startsWith("/settings") || pathname.startsWith("/olt/");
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
            const isActive = pathname === i.to || (i.to === "/settings/olts" && pathname.startsWith("/olt/"));
            return (
              <div key={i.to}>
                {sep && <DropdownMenu.Separator className="my-1 h-px bg-line" />}
                {i.soon ? (
                  <DropdownMenu.Item disabled className={`${menuItem} cursor-not-allowed text-faint`}>
                    <Ic size={16} aria-hidden /> <span className="flex-1">{i.label}</span>
                    <span className="text-xs">Coming soon</span>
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

/** AUDIT §4.1 zone kanan: pill status Live Worker/OLT yang ringkas — titik +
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
  // Tanpa data sama sekali (muat pertama gagal): keadaan worker
  // tidak diketahui, bukan terbukti mati. Endpoint status yang
  // gagal dibaca tidak membuktikan worker down, jadi labelnya
  // jujur tidak diketahui berwana warn, bukan merah down
  // (putaran 254: tangkapan Authorize menunjukkan Worker down
  // padahal worker hidup). Refetch gagal sesudah data pernah
  // tiba mempertahankan data basi React Query, jadi cabang ini
  // hanya menyala saat q.data memang belum pernah ada.
  const unknown = !q.isPending && q.data === undefined;
  // Tertunda = worker hidup tapi ada job yang macet mengantre lebih
  // dari 2 menit. Job berkala tiap menit memang selalu sempat pending
  // sesaat sebelum diklaim, jadi "ada pending" saja adalah alarm
  // palsu yang menyala hampir tiap polling.
  const stalled = alive && (q.data?.jobs_stalled ?? 0) > 0;
  const label = q.isPending
    ? "Checking"
    : unknown
      ? "Status unknown"
      : !alive
        ? "Worker down"
        : disconnected
          ? "Updates disconnected"
          : stalled
            ? "System delayed"
            : "System active";
  const color = q.isPending ? "bg-idle" : unknown ? "bg-warn" : !alive ? "bg-down" : disconnected || stalled ? "bg-warn" : "bg-up";
  return (
    <Popover.Root>
      <Popover.Trigger
        className={`flex items-center gap-1.5 rounded-sm text-xs text-secondary transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle hover:text-primary active:scale-[0.98] ${compact ? "size-11 justify-center" : "h-10 px-2"}`}
        /* Nama diawali label status yang terlihat di xl ke atas
           ("System active" dan seterusnya), bukan "System status"
           di depannya: perintah suara menyebut teks terlihat itu
           (putaran 363). Di bawah xl labelnya sr-only, nama yang
           sama tetap menyebut statusnya lebih dulu. */
        aria-label={`${label}: system status`}
      >
        <span className={`size-1.5 rounded-full ${color}`} aria-hidden />
        <span className={compact ? "sr-only" : "max-xl:sr-only"}>{label}</span>
      </Popover.Trigger>
      <Popover.Portal>
        {/* Nama popover menyebut konsep yang sama dengan pemicunya
            (putaran 199, pola popover MultiFilter); pemicunya kini
            diawali label status terlihat (putaran 363). */}
        <Popover.Content align="end" sideOffset={4} aria-label="System status" className={`${overlay} w-60 p-3 text-sm`}>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1">
            <dt className="text-muted">Worker</dt>
            <dd>{unknown ? "Unknown" : alive ? "Active" : "Down"} · <span className="font-mono-num">{q.data?.worker_heartbeat_at ? fmtTime(q.data.worker_heartbeat_at) : dashSr("heartbeat not read yet")}</span></dd>
            <dt className="text-muted">Queued jobs</dt>
            <dd className="font-mono-num">{q.data?.jobs_pending ?? dashSr("count not read yet")}</dd>
            {(q.data?.jobs_stalled ?? 0) > 0 && (<>
              <dt className="text-muted">Stalled jobs</dt>
              <dd className="font-mono-num text-warn">{q.data?.jobs_stalled} waiting &gt; 2 minutes</dd>
            </>)}
            <dt className="text-muted">Last sync</dt>
            <dd className="font-mono-num">{q.data?.last_poll_at ? fmtTime(q.data.last_poll_at) : dashSr("never synced yet")}</dd>
            <dt className="text-muted">Job updates</dt>
            <dd className={disconnected ? "text-warn" : undefined}>{disconnected ? "Disconnected" : "Connected"}</dd>
          </dl>
          {unknown && (
            /* Sebab jujur keadaan tidak diketahui: status gagal
               dibaca, bukan worker terbukti mati; Try Again
               membaca ulang endpoint-nya (putaran 254). */
            <div className="mt-3">
              <p className="text-muted" role="status">System status could not be read{q.error ? `: ${q.error.message}` : ""}. The worker state is unknown, not proven down.</p>
              {/* Try Again yang berhasil melepas blok galat ini
                  dari popover bersama tombol terfokusnya, jadi
                  fokus jatuh ke body di dalam popover yang masih
                  terbuka; pulihkan ke popovernya (satu-satunya
                  wadah ber-tabindex, tanpa kontrol lain) lewat
                  helper bersama, hanya bila fokus sudah di body
                  (putaran 519). */}
              <Button size="sm" variant="secondary" className="mt-2 w-full" aria-label="Try Again reading system status" onClick={(e) => void retryRestoringFocus(() => q.refetch(), e.currentTarget.closest('[role="dialog"]'))} busy={q.isFetching}>Try Again</Button>
            </div>
          )}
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
        className="flex size-12 items-center justify-center lg:size-10"
        aria-label={`Account ${me.full_name}`}
      >
        <span className="flex size-7 items-center justify-center rounded-full bg-subtle text-xs font-semibold text-primary">
          {initials(me.full_name)}
        </span>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align="end" sideOffset={4} className={`${overlay} w-60`}>
          <div className="px-2 py-1.5">
            {/* Nama membungkus utuh: truncate + title lama memotong nama
                panjang di popover 240px tanpa jalan pulih sentuh/keyboard
                (putaran 214). */}
            <p className="break-words text-sm text-primary">{me.full_name}</p>
            <p className="text-xs text-secondary">{roleLabel(me.role)}</p>
          </div>
          <DropdownMenu.Separator className="my-1 h-px bg-line" />
          <DropdownMenu.Item asChild className={menuItem}>
            <Link to="/akun/password">Change Password</Link>
          </DropdownMenu.Item>
          <DropdownMenu.Label className="px-2 pt-1.5 text-xs text-secondary">Theme</DropdownMenu.Label>
          <DropdownMenu.RadioGroup value={theme} onValueChange={(v) => setTheme(v as Theme)}>
            {THEMES.map(([v, l]) => (
              <DropdownMenu.RadioItem key={v} value={v} className={`${menuItem} data-[state=checked]:font-semibold`}>
                <span className="flex w-4 justify-center text-brand">{theme === v ? <Check size={14} aria-hidden /> : null}</span> {l}
              </DropdownMenu.RadioItem>
            ))}
          </DropdownMenu.RadioGroup>
          <DropdownMenu.Separator className="my-1 h-px bg-line" />
          <DropdownMenu.Item onSelect={logout} className={menuItem}>Sign Out</DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}

/* ThemeToggle tinggal di ui/ThemeToggle (dipakai juga lib/auth tanpa
   siklus impor); diteruskan dari sini supaya pemanggil lama
   (Login AuthCard) tidak berubah. */
export { ThemeToggle };

type SearchHit = { key: string; kind: "onu" | "olt"; title: string; sub: string; to: string; status: string };

/** Pemicu Quick Search mobile: tombol ikon saja. Kotak pencarian
 *  desktop di header dihilangkan atas perintah pengguna 2026-12-15;
 *  palette desktop tetap bisa dibuka dengan Ctrl+K atau Cmd+K.
 *  Palette-nya di QuickSearchPalette di bawah. */
function QuickSearchTrigger({ open, onOpen }: { open: boolean; onOpen: () => void }) {
  /* Palette dibuka manual dari keadaan Layout, bukan Dialog.Trigger
     Radix, jadi semantik pemicu dialognya ditulis tangan:
     aria-haspopup dialog dan aria-expanded mengikuti keadaan
     palette, setoken pemicu sheet Settings navbar bawah. */
  return (
    <button
      type="button"
      onClick={onOpen}
      className="flex size-12 shrink-0 items-center justify-center rounded-sm text-secondary transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle hover:text-primary active:scale-[0.98]"
      aria-label="Search ONUs or OLTs (Ctrl+K)"
      aria-haspopup="dialog" aria-expanded={open}
      title="Search (Ctrl+K)"
    >
      <MagnifyingGlass size={20} aria-hidden />
    </button>
  );
}

/** Palette Quick Search (DESIGN §11/§13: ⌘K/Ctrl+K atau "/"). Mencari SN /
 *  nama pelanggan lewat endpoint list yang sudah ada — GET /api/onus?q=
 *  (mencocokkan serial, nama pelanggan, customer_id, MAC, nama, alamat,
 *  PPPoE, external_id) dan GET /api/olts/quick-search untuk OLT
 *  (ringan, tanpa agregat ONU). Hasil dikelompokkan ONU · OLT; Enter/klik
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
  }, [open ]);
  useEffect(() => {
    const t = setTimeout(() => setDebounced(q.trim()), 200);
    return () => clearTimeout(t);
  }, [q]);
  useEffect(() => { setActive(0); }, [debounced]);

  // Minimal 3 karakter: pola ILIKE di bawah 3 karakter tidak membentuk
  // trigram sehingga pencarian memindai tabel (E-09 putaran 40).
  // Dinilai per code point: .length UTF-16 menyalakan gerbang
  // pada 2 karakter astral (putaran 285).
  /* Satu gerbang code point untuk query, cabang render, dan
     pengumuman (putaran 314): cabang render lama menilai
     .length UTF-16, jadi 2 karakter astral menampilkan vonis
     "No matching" dari pencarian yang tidak pernah berjalan. */
  const termReady = [...debounced].length >= 3;
  const ready = open && termReady;
  const onus = useQuery({
    queryKey: ["quick-search-onus", debounced],
    queryFn: () => api<Page<OnuRow>>(`/api/onus${qs({ q: debounced, page: 1, size: 8, sort: "serial" })}`),
    enabled: ready,
  });
  const olts = useQuery({
    queryKey: ["quick-search-olts", debounced],
    // Endpoint ringan tanpa GROUP BY hitungan ONU per jeda ketik.
    queryFn: () => api<{ id: number; name: string; host: string; model: string; status: string }[]>(
      `/api/olts/quick-search${qs({ q: debounced })}`),
    enabled: ready,
  });

  const hits = useMemo<SearchHit[]>(() => {
    const out: SearchHit[] = [];
    for (const o of onus.data?.items ?? []) {
      out.push({
        key: `onu-${o.id}`,
        kind: "onu",
        title: o.serial_number,
        sub: `${onuName(o) ?? "No name"} · ${statusLabel(o.status)} · ${o.olt_name} ${ponLabel(o.slot, o.port, o.onu_index)}`,
        to: `/onu/${o.id}`,
        status: o.status,
      });
    }
    for (const o of olts.data ?? []) {
      out.push({
        key: `olt-${o.id}`,
        kind: "olt",
        title: o.name,
        sub: `${o.host} · ${o.model} · ${statusLabel(o.status)}`,
        to: `/olt/${o.id}`,
        status: o.status,
      });
    }
    return out;
  }, [onus.data, olts.data]);
  const onuHits = hits.filter((h) => h.kind === "onu");
  const oltHits = hits.filter((h) => h.kind === "olt");
  /* Total hasil untuk pengumuman: ONU dibatasi 8 baris tampil,
     totalnya dari server (putaran 314). */
  const totalHits = (onus.data?.total ?? onuHits.length) + oltHits.length;
  /* Hasil menyusut saat query kedua tiba lebih lambat: indeks aktif
     bisa melewati hasil terakhir sehingga aria-activedescendant
     menggantung dan Enter tidak membuka apa pun. Jepit ke hasil
     terakhir yang ada. */
  const safeActive = hits.length ? Math.min(active, hits.length - 1) : 0;

  // Pemulihan fokus ditangani onCloseAutoFocus Dialog di bawah: fokus
  // kembali ke elemen yang fokus sebelum palette terbuka.
  const close = () => {
    onClose();
  };
  const go = (hit: SearchHit) => {
    onClose();
    navigate(hit.to);
  };
  // Keadaan per grup, bukan gabungan: satu query gagal atau lambat tidak
  // boleh membuang hasil grup lain yang sudah tiba (P14).
  const onuSearching = ready && onus.isPending;
  const oltSearching = ready && olts.isPending;
  const onuFailed = ready && onus.isError;
  const oltFailed = ready && olts.isError;
  const anySettled = ready && (!onus.isPending || !olts.isPending);
  const noHits = anySettled && hits.length === 0 && !onuSearching && !oltSearching
    && !onuFailed && !oltFailed;
  const onKeyDown = (e: ReactKeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((a) => (hits.length ? (a + 1) % hits.length : 0));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => (hits.length ? (a - 1 + hits.length) % hits.length : 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      if (hits[safeActive]) go(hits[safeActive]);
    }
    // Esc ditangani Dialog Radix (onOpenChange), jadi menutup dari
    // fokus mana pun di dalam panel, bukan hanya dari isian.
  };
  /* Opsi listbox tidak membungkus tombol fokusabel: pola combobox
     dengan aria-activedescendant menggerakkan pilihan dari isian,
     dan tombol di dalam opsi membuat Tab mendarat di tiap hasil
     serta nama opsi ganda. Klik dan hover ditangani li-nya. */
  const row = (hit: SearchHit, index: number) => (
    <li key={hit.key} id={hit.key} role="option" aria-selected={index === safeActive}
        onClick={() => go(hit)}
        onMouseEnter={() => setActive(index)}
        title={`${hit.title} · ${hit.sub}`}
        className={`block w-full origin-left cursor-pointer rounded-sm px-3 py-2 text-left transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none active:scale-[0.99] ${index === safeActive ? "bg-subtle shadow-[inset_2px_0_0_var(--brand-primary)]" : ""}`}>
      {/* gap-1.5 setoken titik status ke label lain (ubin log
          Dashboard, pemicu StatusPill, kapsul status): gap-2 lama
          satu-satunya klaster titik 6px yang berjarak 8px dari
          labelnya; pl sub di bawahnya mengikuti (6 + 6 = 12px)
          supaya sub tetap sejajar judul (putaran 230). */}
      <span className="flex items-center gap-1.5">
        <span aria-hidden className={`h-1.5 w-1.5 shrink-0 rounded-full ${statusDot(hit.status)}`} />
        <span className={`min-w-0 break-words text-sm font-semibold ${hit.kind === "onu" ? "font-mono-num" : ""}`}>{hit.title}</span>
      </span>
      {/* Judul dan sub hasil membungkus utuh: truncate + title pada li
              menyembunyikan ekor serial/OLT dari sentuh dan keyboard
              (putaran 214). */}
      <span className="mt-0.5 block break-words pl-3 text-xs text-secondary">{hit.sub}</span>
    </li>
  );
  return (
    <Dialog.Root open={open} onOpenChange={(o) => !o && close()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/40 backdrop-blur-[3px] data-[state=open]:animate-[fade-in_var(--motion-hover)_ease-out] data-[state=closed]:animate-[dialog-fade-out_var(--motion-hover)_ease-in] motion-reduce:animate-none" />
        <Dialog.Content
          aria-label="Quick search"
          onOpenAutoFocus={(e) => {
            // Ingat elemen yang fokus sebelum palette terbuka (tombol
            // pemicu atau elemen lain saat dibuka lewat Ctrl+K), lalu
            // fokuskan isian: membuka pencarian memang untuk mengetik,
            // termasuk di mobile (kebijakan shouldAutoFocus modal form
            // tidak berlaku di sini).
            e.preventDefault();
            const prev = document.activeElement;
            restoreFocusRef.current = prev instanceof HTMLElement && prev !== inputRef.current ? prev : null;
            inputRef.current?.focus();
          }}
          onCloseAutoFocus={(e) => {
            e.preventDefault();
            restoreFocusRef.current?.focus();
          }}
          onKeyDown={(e) => {
            // Panah tetap bekerja dari fokus mana pun di panel
            // (mis. sesudah fokus ke tombol Coba lagi).
            if (e.target !== inputRef.current && (e.key === "ArrowDown" || e.key === "ArrowUp")) onKeyDown(e);
          }}
          className="entrance fixed top-[10vh] left-1/2 z-50 flex max-h-[calc(100dvh-12vh)] w-[calc(100vw-2rem)] max-w-[560px] -translate-x-1/2 flex-col overflow-hidden rounded-lg border border-subtle bg-surface shadow-modal outline-none"
        >
        <Dialog.Title className="sr-only">Quick search</Dialog.Title>
        <Dialog.Description className="sr-only">
          Search ONUs by serial number or customer name, or search OLTs by name.
        </Dialog.Description>
        <div className="flex h-12 shrink-0 items-center gap-2 border-b border-subtle px-4 focus-within:shadow-[inset_0_-2px_0_var(--brand-primary)]">
          <MagnifyingGlass size={16} aria-hidden className="shrink-0 text-secondary" />
          <input
            ref={inputRef}
            value={q}
            onChange={(e) => setQ([...e.target.value.replace(/[\u0000-\u001f\u007f]/g, "")].slice(0, 100).join(""))}
            onKeyDown={onKeyDown}
            role="combobox"
            aria-expanded={ready}
            aria-controls="quick-search-results"
            aria-activedescendant={hits[safeActive]?.key}
            placeholder="Search serial number, customer name, OLT…"
            aria-label="Search serial number, customer name, OLT…"
            /* Batas endpoint terketat: quick-search OLT menolak
               q di atas 100 karakter (422) sedangkan daftar ONU
               menerima 200; tempelan panjang lama membuat grup
               OLT galat sementara grup ONU tetap menjawab
               (putaran 272). Dijepit per code point di onChange
               seperti SearchField bersama, bukan atribut
               maxLength UTF-16 yang memotong kueri astral di
               separuh batas; karakter kontrol dibuang supaya
               tempelan ber-tab tidak menjadi 422
               (putaran 285). */
            /* autoCapitalize/autoCorrect mati dan Enter ponsel
               berlabel Search setoken SearchField bersama:
               cari cepat mencakup serial number, kapital dan
               koreksi ponsel mengotori kode yang diketik
               (putaran 348). */
            autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" enterKeyHint="search"
            className="min-w-0 flex-1 bg-transparent text-base text-primary outline-none placeholder:text-faint focus:shadow-none"
          />
          {q && (
            <button
              type="button"
              onClick={() => { setQ(""); inputRef.current?.focus(); }}
              className="flex size-11 shrink-0 items-center justify-center rounded-sm text-secondary transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle hover:text-primary active:scale-[0.98]"
              aria-label="Clear search"
            >
              <X size={16} aria-hidden />
            </button>
          )}
          <kbd className="hidden shrink-0 rounded-sm border border-subtle px-1 font-mono text-xs text-secondary sm:block">Esc</kbd>
        </div>
        {/* Daftar hasil satu-satunya area gulir: panel dibatasi
            max-h keseluruhan, jadi di layar pendek atau saat keyboard
            terbuka panel tidak memanjang melewati tepi bawah.
            Wadah ini bukan listbox: petunjuk dan keadaan tanpa hasil
            bukan opsi. Listbox membungkus dua grup hasil ONU dan OLT
            yang terhubung ke judulnya. */}
        <div id="quick-search-results" className="min-h-0 flex-1 overflow-y-auto p-1">
          {/* Jumlah hasil terumumkan: hasil yang tiba async tidak
              terbaca pembaca layar tanpa daerah hidup ini. */}
          <span className="sr-only" aria-live="polite">
            {/* Pengumuman memakai total server ONU, bukan
                baris tampil yang dibatasi 8 (putaran 314):
                catatan terlihat "Showing X of Y" sudah jujur,
                pengumuman pembaca layarnya yang melebihkan
                ketepatan hitungan tampil. */}
            {!termReady ? "" : noHits ? `No results for "${debounced}".` : hits.length > 0 ? `${nf.format(totalHits)} ${pluralUnit("result", totalHits)} found.` : "Searching…"}
          </span>
          {!termReady ? (
            <p className="px-3 py-4 text-sm text-secondary">Type at least 3 characters to search serial number, customer name, or OLT.</p>
          ) : noHits ? (
            <p className="px-3 py-4 text-sm text-secondary">No results for “{debounced}”.</p>
          ) : (
            <div role="listbox" aria-label="Search results">
              <div role="group" aria-labelledby="quick-search-onu-judul">
                <h2 id="quick-search-onu-judul" className="px-3 pb-1 pt-2 text-xs font-semibold uppercase tracking-wider text-secondary">ONU</h2>
                {onuSearching ? (
                  <p className="px-3 py-2 text-sm text-secondary">Searching…</p>
                ) : onuFailed ? (
                  /* Try Again kedua grup yang berhasil melepas baris
                     galatnya dari dialog bersama tombol terfokusnya,
                     jadi fokus jatuh ke body di dalam dialog cari
                     yang masih terbuka; pulihkan lewat helper
                     bersama ke kontrol aktif pertama dialog (isian
                     cari), hanya bila fokus sudah di body
                     (putaran 519). */
                  <p className="flex flex-wrap items-center gap-x-3 gap-y-2 px-3 py-2 text-sm text-down" role="alert">
                    {/* gap-3 setoken baris galat teks + tombol Coba lagi
                        lain (putaran 227-229): gap-2 lama menempelkan
                        tombol Coba lagi ke pesan galat pencariannya
                        (putaran 230). */}
                    ONU search failed.
                    <Button size="sm" variant="secondary" aria-label="Try Again searching ONUs" busy={onus.isFetching} onClick={(e) => void retryRestoringFocus(() => onus.refetch(), e.currentTarget.closest('[role="dialog"]'))}>Try Again</Button>
                  </p>
                ) : onuHits.length > 0 ? (
                  <>
                    <ul>{onuHits.map((h) => row(h, hits.indexOf(h)))}</ul>
                    {(onus.data?.total ?? 0) > onuHits.length && (
                      <p className="px-3 py-1.5 text-xs text-secondary">
                        {/* Angka mono seperti hitungan daftar lain
                            (putaran 162). */}
                        Showing <span className="font-mono-num">{nf.format(onuHits.length)}</span> of <span className="font-mono-num">{nf.format(onus.data?.total ?? 0)}</span> {pluralUnit("ONU", onus.data?.total ?? 0)}. Narrow your keywords to see the rest.
                      </p>
                    )}
                  </>
                ) : (
                  <p className="px-3 py-2 text-sm text-secondary">No matching ONUs.</p>
                )}
              </div>
              <div role="group" aria-labelledby="quick-search-olt-judul">
                <h2 id="quick-search-olt-judul" className="px-3 pb-1 pt-2 text-xs font-semibold uppercase tracking-wider text-secondary">OLT</h2>
                {oltSearching ? (
                  <p className="px-3 py-2 text-sm text-secondary">Searching…</p>
                ) : oltFailed ? (
                  <p className="flex flex-wrap items-center gap-x-3 gap-y-2 px-3 py-2 text-sm text-down" role="alert">
                    OLT search failed.
                    <Button size="sm" variant="secondary" aria-label="Try Again searching OLTs" busy={olts.isFetching} onClick={(e) => void retryRestoringFocus(() => olts.refetch(), e.currentTarget.closest('[role="dialog"]'))}>Try Again</Button>
                  </p>
                ) : oltHits.length > 0 ? (
                  <ul>{oltHits.map((h) => row(h, hits.indexOf(h)))}</ul>
                ) : (
                  <p className="px-3 py-2 text-sm text-secondary">No matching OLTs.</p>
                )}
              </div>
            </div>
          )}
        </div>
        <p className="shrink-0 border-t border-subtle px-4 py-2 text-xs text-secondary">
          <span className="hidden sm:inline">Up/down arrows to select, Enter to open, Esc to close. Press / to search on the page.</span>
          <span className="sm:hidden">Tap a result to open it.</span>
        </p>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

/** Top bar sticky 56px (h-14) permukaan solid bg-surface, border-b
 *  border-subtle, z-30, di desktop dan mobile. Tanpa glass: patokan
 *  prototipe (DESIGN §16.11) hanya mengizinkan blur tipis di belakang
 *  popup dan drawer, dan top bar prototipe memakai permukaan solid.
 *  Tiga zone: kiri logo + nav atas desktop (tetap, DESIGN §11), tengah
 *  pemicu Quick Search, kanan pill status + ThemeToggle + AvatarMenu.
 *  Tanpa CTA berat halaman (aksi halaman tetap di Page Header). */
/** Item header desktop yang aktif menurut section halaman, cermin
 *  activeTabTo mobile: halaman turunan menyorot menu induknya
 *  (Otorisasi -> Unconfigured, Detail ONU -> Configured) supaya
 *  header tidak kehilangan penanda posisi di subrute. NavLink `end`
 *  lama hanya menyala pada alamat persis. */
function headerActiveTo(path: string): string | null {
  if (path === "/") return "/";
  if (path.startsWith("/unconfigured")) return "/unconfigured";
  if (path.startsWith("/configured") || path.startsWith("/onu/")) return "/configured";
  if (path.startsWith("/logs")) return "/logs";
  return null;
}

function DesktopHeader({ pending, disconnected }: { pending: number; disconnected: boolean }) {
  const { pathname } = useLocation();
  const activeTo = headerActiveTo(pathname);
  const headerLink = (to: string) => ({
    className: menuClass(activeTo === to),
    "aria-current": activeTo === to ? (pathname === to ? "page" as const : "true" as const) : undefined,
  });
  return (
    <header className="sticky top-0 z-30 hidden h-14 border-b border-subtle bg-surface lg:block">
      <div className="mx-auto flex h-full max-w-[1440px] items-center gap-4 px-8">
        {/* Tautan merek setinggi item nav di sebelahnya (h-12):
            py-2 lama membuat target kliknya 36px, satu-satunya
            kontrol kepala desktop di bawah patokan 40px (probe
            putaran 68). px-2 diimbangi -mx-2 supaya posisi logo
            tidak bergeser, hover-nya saja yang melebar. */}
        <Link to="/" className="-mx-2 flex h-12 shrink-0 items-center gap-2 rounded-sm px-2 text-[15px] font-semibold text-primary transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle active:scale-[0.98]">
          <WaveSine size={20} aria-hidden className="text-brand" /> Nexfiber
        </Link>
        <nav aria-label="Main menu" className="flex shrink-0 items-center gap-1">
          {HEADER.slice(0, 3).map((i) => (
            <Link key={i.to} to={i.to} {...headerLink(i.to)}>
              {i.label}
              {i.to === "/unconfigured" && <Badge n={pending} />}
            </Link>
          ))}
          <SettingsMenu />
          <Link to="/logs" {...headerLink("/logs")}>Logs</Link>
        </nav>
        {/* Klaster kanan: status + tema + avatar satu grup sejajar.
            Kotak pencarian desktop dihilangkan atas perintah
            pengguna 2026-12-15, palette tetap lewat Ctrl+K. */}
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
  if (path.startsWith("/settings/")) return "Settings";
  if (path.startsWith("/onu/")) return "Configured";
  if (path.startsWith("/olt/")) return "OLT Management";
  if (path.startsWith("/unconfigured/authorize")) return "Unconfigured";
  if (path === "/akun/password") return "Account";
  return null;
}

/** Top bar mobile: tanpa hamburger sejak 2026-12-01 — navigasi mobile
 *  hanya bottom bar (drawer lama menduplikasi tab bawah + halaman Lainnya).
 *  Kiri: tombol kembali (halaman turunan) + judul; kanan: status, cari, avatar. */
function MobileTopBar({ isTab, title, section, disconnected, searchOpen, onSearchOpen }: {
  isTab: boolean;
  title: string;
  section: string | null;
  disconnected: boolean;
  searchOpen: boolean;
  onSearchOpen: () => void;
}) {
  const navigate = useNavigate();
  // Bila tidak ada history kembali (mis. dibuka langsung lewat URL), kembali ke
  // Dashboard, bukan navigate(-1) yang tidak ke mana-mana.
  // Kembali hanya ke history dalam aplikasi: history.state.idx dari
  // react-router menandai entri yang dibuat router ini; history situs
  // lain (length > 1) tidak boleh membuat tombol ini keluar aplikasi.
  const goBack = () => {
    const idx = (window.history.state as { idx?: number } | null)?.idx;
    if (typeof idx === "number" && idx > 0) navigate(-1);
    else navigate("/");
  };
  return (
    <header className="sticky top-0 z-30 flex min-h-[calc(3.5rem+env(safe-area-inset-top))] items-center gap-1 border-b border-subtle bg-surface px-3 pb-1.5 pt-[calc(env(safe-area-inset-top)+0.375rem)] lg:hidden">
      {!isTab && (
        <button onClick={goBack} className="flex size-12 shrink-0 items-center justify-center rounded-sm transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle active:scale-[0.98]" aria-label="Back">
          <ArrowLeft size={20} />
        </button>
      )}
      {/* Breadcrumb ringkas: konteks halaman (eyebrow muted) + judul halaman.
          tracking-display diwariskan ke judul (letter-spacing -0.015em,
          didefinisikan Tahap 0); keduanya membungkus utuh di kolom
          min-w-0 supaya tidak menabrak pill status + cari + avatar. */}
      <span className="min-w-0 flex-1">
        {section && (
          <span className="block break-words text-[11px] font-medium uppercase tracking-wider text-muted">{section}</span>
        )}
        {/* Judul membungkus utuh: nama OLT atau halaman panjang tetap
            terbaca di sentuh tanpa hover. */}
        {/* Judul dan section membungkus utuh (putaran 214): clamp dua
              baris + title lama menyembunyikan baris ketiga nama OLT
              panjang, dan header kini min-h sehingga judul utuh tidak
              meluber keluar kepala lengket. */}
        <span className="block break-words text-base font-semibold leading-tight tracking-display text-primary">{title}</span>
      </span>
      <StatusPill disconnected={disconnected} compact />
      <QuickSearchTrigger open={searchOpen} onOpen={onSearchOpen} />
      <AvatarMenu />
    </header>
  );
}

/** Tab aktif menurut section halaman: halaman turunan menyorot tab induknya
 *  (Detail ONU -> Configured, pengaturan/detail OLT/akun -> Lainnya) supaya
 *  bottom bar yang kini selalu tampil tetap menunjukkan posisi pengguna. */
function activeTabTo(path: string): string {
  if (path === "/") return "/";
  if (path.startsWith("/unconfigured")) return "/unconfigured";
  if (path.startsWith("/configured") || path.startsWith("/onu/")) return "/configured";
  return "/lainnya";
}

/** Sheet Pengaturan mobile (prototipe 2026-12-02): daftar menu pengaturan
 *  per peran, Logs, dan Ubah Password. Item Phase 2 tampil nonaktif. */
function SettingsSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { me } = useAuth();
  const { pathname } = useLocation();
  const rowCls = "flex min-h-12 origin-left items-center gap-3 rounded-md px-3 text-base text-primary transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle";
  return (
    <Dialog.Root open={open} onOpenChange={(o) => !o && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/40 backdrop-blur-[3px] data-[state=open]:animate-[fade-in_var(--motion-hover)_ease-out] motion-reduce:animate-none lg:hidden" />
        <Dialog.Content
          /* Sheet dibuka dari tombol tab Lainnya tanpa Dialog.Trigger,
             jadi fokus dikembalikan ke tombol itu secara eksplisit;
             tanpa ini fokus jatuh ke body sesudah sheet tutup. */
          onCloseAutoFocus={(e) => {
            e.preventDefault();
            document.querySelector<HTMLElement>("[data-settings-trigger]")?.focus();
          }}
          className="fixed inset-x-0 bottom-0 z-50 max-h-[85dvh] overflow-y-auto rounded-t-xl border-t border-subtle bg-surface px-4 pt-4 pb-[calc(1rem+env(safe-area-inset-bottom))] shadow-modal data-[state=open]:animate-[sheet-in_var(--motion-panel)_ease-out] motion-reduce:animate-none lg:hidden">
          <Dialog.Description className="sr-only">
            Settings menu, Logs, and change password.
          </Dialog.Description>
          <div className="mb-2 flex items-center justify-between">
            <Dialog.Title className="text-lg font-semibold text-primary">Settings</Dialog.Title>
            <Dialog.Close className="flex size-11 items-center justify-center rounded-sm text-muted transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle active:scale-[0.98]" aria-label="Close">
              {/* X 16px setoken tombol Tutup ModalShell dan tombol
                  bersihkan pencarian, sama-sama target size-11:
                  18px lama satu-satunya X tutup di luar keluarga
                  ikon kepala 16px (putaran 230). */}
              <X size={16} aria-hidden />
            </Dialog.Close>
          </div>
          <ul className="flex flex-col gap-1">
            {settingsFor(me.role).map((i) => {
              const Ic = i.icon;
              const active = pathname.startsWith(i.to);
              return (
                <li key={i.to}>
                  {i.soon ? (
                    <span className={`${rowCls} text-faint`} aria-disabled>
                      <Ic size={20} aria-hidden /> <span className="flex-1">{i.label}</span>
                      <span className="text-xs">Coming soon</span>
                    </span>
                  ) : (
                    <Link to={i.to} onClick={onClose} aria-current={active ? "page" : undefined}
                          className={`${rowCls} active:bg-subtle active:scale-[0.99] ${active ? "bg-brand-soft font-semibold text-brand-text" : ""}`}>
                      <Ic size={20} aria-hidden /> <span className="flex-1">{i.label}</span>
                      <CaretRight size={16} aria-hidden className="text-faint" />
                    </Link>
                  )}
                </li>
              );
            })}
            <li>
              <Link to="/logs" onClick={onClose} aria-current={pathname.startsWith("/logs") ? "page" : undefined}
                    className={`${rowCls} active:bg-subtle active:scale-[0.99] ${pathname.startsWith("/logs") ? "bg-brand-soft font-semibold text-brand-text" : ""}`}>
                <ClockCounterClockwise size={20} aria-hidden /> <span className="flex-1">Logs</span>
                <CaretRight size={16} aria-hidden className="text-faint" />
              </Link>
            </li>
            <li>
              <Link to="/akun/password" onClick={onClose} aria-current={pathname === "/akun/password" ? "page" : undefined}
                    className={`${rowCls} active:bg-subtle active:scale-[0.99] ${pathname === "/akun/password" ? "bg-brand-soft font-semibold text-brand-text" : ""}`}>
                <Key size={20} aria-hidden /> <span className="flex-1">Change Password</span>
                <CaretRight size={16} aria-hidden className="text-faint" />
              </Link>
            </li>
          </ul>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function BottomNav({ pending }: { pending: number }) {
  const { pathname } = useLocation();
  const qc = useQueryClient();
  const activeTo = activeTabTo(pathname);
  const [sheetOpen, setSheetOpen] = useState(false);
  const tabCls = (active: boolean) =>
    `flex h-16 flex-col items-center justify-center gap-1 text-[11px] leading-none transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none active:bg-subtle active:scale-[0.98] ${active ? "font-semibold text-brand-text" : "font-medium text-secondary"}`;
  const tabInner = (t: (typeof TABS)[number], active: boolean) => {
    const Ic = t.icon;
    return (
      <>
        <span className="relative flex h-8 w-14 items-center justify-center">
          <span
            className={`absolute inset-0 rounded-nav bg-brand-soft transition-transform duration-[var(--motion-hover)] ease-out motion-reduce:transition-none ${active ? "scale-100" : "scale-0"}`}
            aria-hidden
          />
          <Ic size={24} aria-hidden weight={active ? "fill" : "regular"} className={`relative ${active ? "text-brand" : ""}`} />
          {t.to === "/unconfigured" && <Badge n={pending} className="absolute -top-1 right-1" />}
        </span>
        {t.label}
      </>
    );
  };
  return (
    <>
    <nav
      aria-label="Main menu"
      className="fixed inset-x-0 bottom-0 z-40 grid grid-cols-4 border-t border-subtle bg-surface pb-[env(safe-area-inset-bottom)] lg:hidden"
    >
      {TABS.map((t) => {
        const active = activeTo === t.to;
        const exact = pathname === t.to;
        if (t.to === "/lainnya") {
          return (
            <button key={t.to} type="button" data-settings-trigger onClick={() => setSheetOpen(true)}
                    aria-current={active ? "true" : undefined} aria-haspopup="dialog" aria-expanded={sheetOpen}
                    className={tabCls(active)}>
              {tabInner(t, active)}
            </button>
          );
        }
        return (
          <Link
            key={t.to}
            to={t.to}
            aria-current={active ? (exact ? "page" : "true") : undefined}
            onClick={() => {
              if (!exact) return;
              scrollTo({ top: 0 });
              qc.invalidateQueries();
            }}
            className={tabCls(active)}
          >
            {tabInner(t, active)}
          </Link>
        );
      })}
    </nav>
    <SettingsSheet open={sheetOpen} onClose={() => setSheetOpen(false)} />
    </>
  );
}

/** Jembatan stream job ke toast: tinggal di dalam ToastProvider supaya
 *  bisa memakai useToast, dan meneruskan keadaan putus ke Layout untuk
 *  banner dan pill status. Keputusan toast-nya sendiri murni di
 *  lib/jobToast (hanya job yang pernah ditonton dan penontonnya sudah
 *  pergi; job terjadwal tidak pernah jadi toast). */
function JobStreamBridge({ onDisconnected }: { onDisconnected: (v: boolean) => void }) {
  const toast = useToast();
  const { disconnected } = useJobStream((job) => {
    const decision = jobToastTracker.onJob(job);
    if (!decision) return;
    if (decision.kind === "error") {
      // Detail mentah hanya diteruskan bila pesan tampilnya ringkasan
      // terpetakan; bila tidak terpetakan, pesan tampil sudah memuat
      // teks mentahnya dan baris detail hanya akan mengulang.
      const mapped = describeJobError(decision.detail).action !== "";
      toast.error(`${decision.message}. ${formatJobError(decision.detail)}`, mapped ? decision.detail : null);
    } else if (decision.kind === "success") toast.success(decision.message);
    else {
      // Dibatalkan: sebut alasannya bila backend memberikannya, supaya
      // toast tidak berhenti di "dibatalkan" tanpa sebab.
      const reason = decision.detail?.replace(/\s+/g, " ").trim();
      toast.info(reason ? `${decision.message}. Reason: ${reason}` : decision.message);
    }
  });
  useEffect(() => {
    onDisconnected(disconnected);
  }, [disconnected, onDisconnected]);
  return null;
}

export function Layout() {
  const [disconnected, setDisconnected] = useState(false);
  const pending = usePending();
  const { pathname } = useLocation();
  const isTab = TABS.some((t) => t.to === pathname);
  const [searchOpen, setSearchOpen] = useState(false);
  // Shortcut global (DESIGN §13): Cmd/Ctrl+K cari global (palette),
  // "/" cari halaman (fokus isian pencarian halaman ini; palette bila
  // halaman tidak punya pencarian), j/k pindah baris pada tabel berbaris
  // bisa dibuka (data-kb-row), Enter membuka baris tersorot, Esc ditutup
  // palette/dialog masing-masing. Semua shortcut huruf mati selagi
  // mengetik di field, dengan modifier, atau selagi dialog terbuka.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      const typing = !!t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable);
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearchOpen((v) => !v);
        return;
      }
      if (typing || e.metaKey || e.ctrlKey || e.altKey || searchOpen) return;
      if (document.querySelector('[role="dialog"], [role="alertdialog"]')) return;
      if (e.key === "/") {
        const input = [...document.querySelectorAll<HTMLInputElement>('input[placeholder^="Search"]')]
          .find((el) => !el.disabled && el.offsetParent !== null);
        e.preventDefault();
        if (input) {
          input.focus();
          input.select();
        } else {
          setSearchOpen(true);
        }
        return;
      }
      if (e.key === "j" || e.key === "k") {
        const rows = [...document.querySelectorAll<HTMLElement>("tr[data-kb-row]")]
          .filter((el) => el.offsetParent !== null);
        if (!rows.length) return;
        e.preventDefault();
        const cur = rows.findIndex((el) => el.classList.contains("kb-row-active"));
        const next = cur === -1
          ? (e.key === "j" ? 0 : rows.length - 1)
          : (cur + (e.key === "j" ? 1 : -1) + rows.length) % rows.length;
        rows.forEach((el) => el.classList.remove("kb-row-active"));
        rows[next].classList.add("kb-row-active");
        rows[next].scrollIntoView({ block: "nearest" });
        return;
      }
      if (e.key === "Enter") {
        const active = document.querySelector<HTMLElement>("tr.kb-row-active");
        if (!active) return;
        // Enter pada tombol/tautan yang sedang fokus tetap milik elemen itu.
        if (t && (t.tagName === "BUTTON" || t.tagName === "A" || t.getAttribute("role") === "button")) return;
        e.preventDefault();
        const opener = active.querySelector<HTMLElement>("[data-kb-open]")
          ?? active.querySelector<HTMLElement>("a[href]");
        if (opener) opener.click();
        else active.click();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [searchOpen]);
  // Sorotan baris keyboard tidak menyeberang halaman.
  useEffect(() => {
    document.querySelectorAll("tr.kb-row-active").forEach((el) => el.classList.remove("kb-row-active"));
  }, [pathname]);
  return (
    <ToastProvider>
    <JobStreamBridge onDisconnected={setDisconnected} />
    <div className="flex min-h-dvh flex-col overflow-x-clip">
      <a href="#konten" className="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:border focus:border-subtle focus:bg-surface focus:px-3 focus:py-2 focus:text-sm focus:font-medium">
        Skip to content
      </a>
      {disconnected && (
        <p className="flex items-center justify-center gap-1.5 border-l-2 border-warn bg-sunken px-4 py-2 text-center text-xs text-warn" role="status">
          <Warning size={14} aria-hidden className="shrink-0" />
          <span>Job update connection lost. Job updates may be delayed until the connection recovers.</span>
        </p>
      )}
      <DesktopHeader pending={pending} disconnected={disconnected} />
      <MobileTopBar
        isTab={isTab}
        title={pageTitle(pathname)}
        section={pageSection(pathname)}
        disconnected={disconnected}
        searchOpen={searchOpen}
        onSearchOpen={() => setSearchOpen(true)}
      />
      <QuickSearchPalette open={searchOpen} onClose={() => setSearchOpen(false)} />
      {/* Lembar halaman (framed-sheet, Tahap 2): satu-satunya wadah tingkat halaman.
          Desktop: lembar putih inset 8px (p-2 pembungkus) radius 16px tanpa shadow
          di atas ground tinted; isi padding 24px. Mobile (<1024px): frame hilang,
          lembar jadi layar (tanpa inset/radius), top bar 56px di atas ground. */}
      {/* flex-1: lembar mengisi sisa tinggi viewport supaya halaman pendek
          (queue kosong, ubah password) tidak berhenti di tengah layar
          dengan canvas mengintip di bawahnya. */}
      <div className="mx-auto flex w-full max-w-[1440px] flex-1 flex-col lg:p-2">
        {/* sm hanya px/pt, bukan sm:p-8: p-8 menimpa pb 6.5rem jadi
            32px padahal navbar bawah 65px masih tampil sampai lg,
            sehingga pagination Logs tertutup 33px di 768-1023px
            (putaran 547). */}
        <main id="konten" className="flex-1 bg-surface p-5 pb-[calc(6.5rem+env(safe-area-inset-bottom))] sm:px-8 sm:pt-8 lg:rounded-sheet lg:px-8 lg:py-9 lg:pb-14">
          <Outlet />
        </main>
      </div>
      <BottomNav pending={pending} />
    </div>
    </ToastProvider>
  );
}
