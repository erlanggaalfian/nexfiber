/** Pembungkus semua modal aksi ONU + bagian form yang dipakai berulang.
 *
 *  Satu bentuk untuk 20+ modal: judul, isi yang bisa discroll, footer `Batal` + tombol aksi.
 *  Di bawah `sm` modal memakai lebar penuh layar (dikurangi margin) supaya 390px tidak
 *  pernah meluber ke samping; di desktop lebarnya dibatasi `max-w`.
 *
 *  Aksi yang driver-nya belum mendukung TIDAK disembunyikan: modalnya tetap terbuka supaya
 *  operator bisa melihat isinya, tombol simpannya mati dengan catatan "Belum didukung"
 *  (kontrak `GET /api/onus/{id}/actions`).
 */
import { Eye, EyeSlash, Info, Warning, X } from "@phosphor-icons/react";
import { Dialog } from "radix-ui";
import { cloneElement, isValidElement, useEffect, useId, useState, type ReactElement, type ReactNode } from "react";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { Button } from "../../ui/button";
import { IconTile } from "../../ui/KpiCard";

/** Kontrol form: SATU tinggi dengan crud.input (42px desktop, 44px di
 *  bawah lg mengikuti target sentuh DESIGN S9). Nilai ini SAMA PERSIS dengan
 *  crud.input (`bg-subtle border-subtle text-primary`, diselaraskan Tahap 5)
 *  — penyelarasan yang dulu ditunda ke agen §3 sudah mendarat. */
/* Padding kanan 36px sama dengan crud.input: chevron select tidak
   menutup teks pilihan panjang. */
export const field =
  "h-[42px] w-full min-w-0 rounded-md border border-strong bg-surface pl-3.5 pr-9 text-sm text-primary max-lg:h-11 disabled:cursor-not-allowed disabled:border-line disabled:bg-sunken disabled:text-muted";
export const selectCls = field;

/** Kotak catatan acuan (`.help-block` di dalam panel): kartu `surface` di atas badan `sunken`. */
export function Help({ children, warn }: { children: ReactNode; warn?: boolean }) {
  const Icon = warn ? Warning : Info;
  return (
    <p className={`flex items-start gap-1.5 text-xs ${warn ? "text-warn" : "text-muted"}`}>
      <Icon size={13} aria-hidden className="mt-0.5 shrink-0" />
      <span className="min-w-0">{children}</span>
    </p>
  );
}

/** Panel catatan penuh lebar (acuan `.attached-vlans-help`): latar sunken tanpa
 *  border sendiri (de-boxing §6 — sudah berada di dalam modal berborder). */
export function HelpPanel({ children }: { children: ReactNode }) {
  return (
    <div className="mt-2.5 space-y-1 rounded-sm bg-subtle px-3 py-2.5">{children}</div>
  );
}

/** Baris form acuan `form-horizontal`: label `col-sm-3` kanan + tebal, kontrol `col-sm-9`;
 *  menumpuk jadi satu kolom di mobile supaya 390px tidak pernah meluber.
 *  Label terikat (WIG: klik label memfokuskan kontrol): `<label htmlFor>` + id yang
 *  disuntikkan ke anak pertama lewat cloneElement. Anak yang dipakai Row selalu
 *  satu elemen: keempat komponen lokal (Select/Radios/VlanMulti/PasswordInput)
 *  menerima prop `id` dan meneruskannya ke kontrol pertamanya; elemen DOM
 *  (input/select) menerima id langsung. Anak non-elemen (teks statis) dibiarkan
 *  apa adanya. htmlFor yang menggantung tidak berefek, label tetap terbaca. */
export function Row({ label, children, hint, error, required }: { label: string; children: ReactNode; hint?: ReactNode; error?: string; required?: boolean }) {
  const id = useId();
  const errorId = useId();
  /* Anak DOM menerima atribut aria-* langsung; anak komponen
     (Select/Radios/VlanMulti/PasswordInput) menerima prop aria* yang
     diteruskannya ke kontrol/grupnya. Wajib ditandai `*` visual saja
     (DESIGN §16), aria-required yang berbicara ke pembaca layar. */
  const control = isValidElement(children)
    ? cloneElement(children as ReactElement<Record<string, unknown>>, {
        id,
        ...(typeof children.type === "string"
          ? {
              ...(error ? { "aria-invalid": true, "aria-describedby": errorId } : {}),
              ...(required ? { "aria-required": true } : {}),
            }
          : {
              ...(error ? { ariaInvalid: true, ariaDescribedBy: errorId } : {}),
              ...(required ? { ariaRequired: true } : {}),
              ariaLabel: label,
            }),
      } as Record<string, unknown>)
    : children;
  return (
    <div className="mb-3.5" data-field-invalid={error ? "true" : undefined}>
      <label htmlFor={id} className="mb-1.5 block text-sm font-semibold text-ink">
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </label>
      <div className="min-w-0">
        {control}
        {/* Galat isian tampil di bawah kontrolnya, pola yang sama dengan
            Field settings: Simpan tidak lagi mati tanpa penjelasan.
            Galat terhubung ke kontrol lewat aria-describedby supaya
            pembaca layar menyebut alasan isian tidak sah. */}
        {error
          ? <span id={errorId} className="mt-1.5 block text-xs text-down">{error}</span>
          : hint && <div className="mt-1.5">{typeof hint === "string" ? <Help>{hint}</Help> : hint}</div>}
      </div>
    </div>
  );
}

/** Pilihan radio berbentuk pill, pola yang sama dengan radio Mode ONU di
 *  Authorize: pill terpilih berbingkai cobalt dengan latar brand-soft,
 *  target sentuh 44px di mobile dan 42px di desktop (setinggi isian), membungkus rapi untuk
 *  label panjang ("Melalui halaman web ONU"). Input radio tetap terlihat
 *  dan bisa difokus keyboard (ring pada pill lewat has-[:focus-visible]). */
export function Radios<T extends string>(
  { name, value, options, onChange, autoFocus, id, ariaLabel, ariaRequired, ariaInvalid, ariaDescribedBy }:
  { name: string; value: T; options: { value: T; label: string; disabled?: boolean }[]; onChange: (v: T) => void; autoFocus?: boolean; id?: string; ariaLabel?: string; ariaRequired?: boolean; ariaInvalid?: boolean; ariaDescribedBy?: string },
) {
  return (
    <div role="radiogroup" aria-label={ariaLabel} aria-required={ariaRequired || undefined}
         aria-invalid={ariaInvalid || undefined} aria-describedby={ariaDescribedBy}
         className="flex flex-wrap gap-2 py-0.5">
      {options.map((o, i) => (
        <label key={o.value}
               className={`flex min-h-11 cursor-pointer items-center gap-2 rounded-md border px-3.5 text-sm transition-colors duration-150 ease-out motion-reduce:transition-none lg:min-h-[42px] has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-1 has-[:focus-visible]:outline-fiber ${
                 o.disabled
                   ? "cursor-not-allowed border-line bg-sunken text-muted"
                   : value === o.value
                     ? "border-brand bg-brand-soft font-semibold text-brand-text"
                     : "border-strong bg-surface text-ink hover:bg-sunken"
               }`}>
          <input type="radio" name={name} value={o.value} checked={value === o.value}
                 className="size-4 shrink-0 accent-brand"
                 disabled={o.disabled} autoFocus={autoFocus && value === o.value && shouldAutoFocus()}
                 id={id && i === 0 ? id : undefined}
                 onChange={() => onChange(o.value)} />
          <span>{o.label}</span>
        </label>
      ))}
    </div>
  );
}

/** Kata sandi: hanya di state lokal pemanggil, tombol mata untuk melihat sementara.
 *  Tidak pernah ditulis ke URL/console — komponen ini tidak menyimpan apa pun sendiri. */
export function PasswordInput(
  { value, onChange, placeholder, label, id, autoComplete = "new-password", name, ariaLabel, ariaInvalid, ariaDescribedBy, ariaRequired, disabled, icon }:
  { value: string; onChange: (v: string) => void; placeholder?: string; label: string; id?: string; autoComplete?: string; name?: string; ariaLabel?: string; ariaInvalid?: boolean; ariaDescribedBy?: string; ariaRequired?: boolean; disabled?: boolean; icon?: ReactNode },
) {
  const [shown, setShown] = useState(false);
  // Di dalam Row, label terlihat terhubung lewat htmlFor/id, jadi
  // aria-label tidak dipasang (aria-label akan menimpa label terlihat
  // dan nama aksesibelnya bisa berbeda dari teks yang dilihat).
  // Pemakaian langsung tanpa Row tetap memakai label sebagai nama.
  const name_ = ariaLabel ?? label;
  return (
    <span className="relative flex items-center">
      {icon && <span className="pointer-events-none absolute left-3.5 flex text-faint" aria-hidden>{icon}</span>}
      <input className={`${icon ? field.replace("pl-3.5", "pl-10") : field} pr-11`} type={shown ? "text" : "password"} value={value}
             autoComplete={autoComplete} placeholder={placeholder} aria-label={ariaLabel ? undefined : label} id={id} name={name}
             aria-invalid={ariaInvalid || undefined} aria-describedby={ariaDescribedBy}
             aria-required={ariaRequired || undefined} disabled={disabled}
             onChange={(e) => onChange(e.target.value)} />
      {/* Target sentuh 44px (DESIGN §9): tombol 44×44 terpusat di dalam input,
          jadi di desktop (input 32px) ia sedikit meluber vertikal, tapi tetap
          di dalam baris form dan tidak menggeser field lain. */}
      {/* Nama aksesibel dan tooltip di tombolnya sendiri, pola yang sama
          dengan tombol mata PPPoE di shared.tsx: span sr-only di dalam
          tombol terbaca terpotong tanpa title oleh probe dan hover di
          ikon tidak memunculkan keterangan apa pun. */}
      <button type="button" onClick={() => setShown(!shown)} aria-pressed={shown} disabled={disabled}
              aria-label={shown ? `Sembunyikan ${name_}` : `Tampilkan ${name_}`}
              title={shown ? "Sembunyikan" : "Tampilkan"}
              className="absolute right-0.5 top-1/2 flex size-11 -translate-y-1/2 items-center justify-center text-brand-text hover:opacity-80 disabled:cursor-not-allowed disabled:text-muted disabled:hover:opacity-100">
        {shown ? <EyeSlash size={16} aria-hidden /> : <Eye size={16} aria-hidden />}
      </button>
    </span>
  );
}

/** Isian kata sandi berlabel untuk halaman auth dan ganti kata sandi:
 *  label terlihat terhubung htmlFor, petunjuk dan galat terhubung
 *  aria-describedby, galat menandai aria-invalid. Satu pembungkus ini
 *  dipakai Login, Setup, dan form ganti kata sandi supaya kaitan
 *  aksesibilitasnya tidak berbeda antar halaman. */
export function PasswordField({ label, hint, error, value, onChange, autoComplete, placeholder, minLength, required = true, icon, id: idProp }: {
  label: string; hint?: string; error?: string; value: string; onChange: (v: string) => void;
  autoComplete: string; placeholder?: string; minLength?: number; required?: boolean; icon?: ReactNode;
  /** Id tetap dari pemanggil supaya form auth bisa memindahkan fokus
   *  ke isian yang galat sesudah kirim. */
  id?: string;
}) {
  const autoId = useId();
  const id = idProp ?? autoId;
  const hintId = hint ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [hintId, errorId].filter(Boolean).join(" ") || undefined;
  return (
    <div className="mb-3.5" data-field-invalid={error ? "true" : undefined}>
      <label htmlFor={id} className="mb-1.5 block text-sm font-semibold text-ink">
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </label>
      <PasswordInput id={id} label={label} ariaLabel={label} value={value} onChange={onChange}
                     autoComplete={autoComplete} placeholder={placeholder} icon={icon}
                     ariaInvalid={Boolean(error)} ariaDescribedBy={describedBy}
                     ariaRequired={required} />
      {hint && <span id={hintId} className="mt-1.5 block text-xs text-muted">{hint}</span>}
      {error && <span id={errorId} className="mt-1.5 block text-xs text-down" role="alert">{error}</span>}
      {minLength !== undefined && value.length > 0 && value.length < minLength && (
        <span className="mt-1.5 block text-xs text-down">Minimal {minLength} karakter.</span>
      )}
    </div>
  );
}

/** Multiselect VLAN: kotak cari + "Pilih semua" + daftar checkbox (acuan: VLANs / Allowed VLANs).
 *  Opsi ditulis "ID - Nama", kecuali nama bawaan "VLAN{id}" yang cukup
 *  tampil sekali (bukan "15 - VLAN15"); VLAN management sudah disaring
 *  di `serviceVlanOptions`. */
export function VlanMulti(
  { options, value, onChange, label, autoFocus, id, ariaRequired, ariaInvalid, ariaDescribedBy }:
  {
    options: { number: number; name: string }[];
    value: number[];
    onChange: (next: number[]) => void;
    label: string;
    autoFocus?: boolean;
    id?: string;
    ariaRequired?: boolean;
    ariaInvalid?: boolean;
    ariaDescribedBy?: string;
  },
) {
  const [q, setQ] = useState("");
  const needle = q.trim().toLowerCase();
  const shown = needle
    ? options.filter((o) => `${o.number} - ${o.name}`.toLowerCase().includes(needle))
    : options;
  const allShown = shown.length > 0 && shown.every((o) => value.includes(o.number));
  const toggle = (n: number) =>
    onChange(value.includes(n) ? value.filter((x) => x !== n) : [...value, n].sort((a, b) => a - b));
  return (
    /* De-boxing §6 (Tahap 2): tanpa border sendiri di dalam modal berborder.
       Pemisah lewat latar sunken tipis saja; garis `border-b`/`border-t` di
       dalam (kepala cari, ringkasan) dipertahankan sebagai satu-satunya garis. */
    <div role="group" aria-label={label} aria-required={ariaRequired || undefined}
         aria-invalid={ariaInvalid || undefined} aria-describedby={ariaDescribedBy}
         className="rounded-md bg-sunken/20">
      <div className="flex items-center gap-2 border-b p-2">
        <input className={field} placeholder="Cari VLAN…" value={q} aria-label={`Cari ${label}`} id={id}
               autoFocus={autoFocus && shouldAutoFocus()} onChange={(e) => setQ(e.target.value)} />
        <Button size="sm" variant="quiet" className="shrink-0"
                onClick={() => onChange(allShown
                  ? value.filter((v) => !shown.some((o) => o.number === v))
                  : [...new Set([...value, ...shown.map((o) => o.number)])].sort((a, b) => a - b))}>
          {allShown ? "Kosongkan" : "Pilih semua"}
        </Button>
      </div>
      <div className="max-h-64 overflow-y-auto p-1.5">
        {shown.length === 0 && (
          <p className="p-1.5 text-xs text-muted">
            {options.length === 0 ? "Belum ada VLAN" : "Tidak cocok"}
          </p>
        )}
        {shown.map((o) => (
          <label key={o.number} className="flex min-h-11 cursor-pointer items-center gap-2.5 rounded-sm px-2 py-1.5 text-sm transition-colors duration-150 ease-out motion-reduce:transition-none hover:bg-sunken">
            <input type="checkbox" className="size-4 shrink-0 accent-brand" checked={value.includes(o.number)} onChange={() => toggle(o.number)} />
            <span className="truncate font-mono-num text-xs" title={o.name === `VLAN${o.number}` ? o.name : `${o.number} - ${o.name}`}>{o.name === `VLAN${o.number}` ? o.name : `${o.number} - ${o.name}`}</span>
          </label>
        ))}
      </div>
      {value.length > 0 && (
        <p className="border-t px-2.5 py-2 font-mono-num text-xs text-muted">Terpilih: {value.join(", ")}</p>
      )}
    </div>
  );
}

/** Select sederhana dengan opsi placeholder di urutan pertama (nilai kosong).
 *  `mono` = nilai yang ditampilkan bersifat teknis (VLAN ID, PON, nomor port):
 *  memakai `.font-mono-num` (audit §4.2). */
export function Select(
  { value, onChange, placeholder, children, label, autoFocus, id, mono, ariaRequired, ariaInvalid, ariaDescribedBy }:
  { value: string; onChange: (v: string) => void; placeholder?: string; children: ReactNode; label?: string; autoFocus?: boolean; id?: string; mono?: boolean; ariaRequired?: boolean; ariaInvalid?: boolean; ariaDescribedBy?: string },
) {
  /* Chevron digambar aturan select terpusat di index.css, sama dengan
     select native di settings dan filter; tidak ada ikon sendiri di
     sini supaya dua gaya chevron tidak hidup berdampingan lagi. */
  return (
    <select className={`${selectCls} ${mono && value ? "font-mono-num" : ""}`} value={value} aria-label={label} id={id}
            aria-required={ariaRequired || undefined} aria-invalid={ariaInvalid || undefined}
            aria-describedby={ariaDescribedBy}
            autoFocus={autoFocus && shouldAutoFocus()} onChange={(e) => onChange(e.target.value)}>
      {placeholder !== undefined && <option value="">{placeholder}</option>}
      {children}
    </select>
  );
}

/* ---------------------------------------------------------------------------
 * Kerangka bersama SEMUA pop up aplikasi (modal ONU, form Settings/edit,
 * dialog konfirmasi, dialog detail Logs). Satu overlay, satu posisi tengah,
 * satu radius/shadow, satu
 * header (judul + silang), satu badan `sunken` yang bisa discroll, satu footer
 * kanan. Di bawah `sm` semuanya jadi bottom sheet penuh lebar (DESIGN §12.8).
 * Jangan menulis markup `Dialog.*` baru di halaman: pakai salah satu shell.
 * ------------------------------------------------------------------------- */
/* Precision Utility (dokumen §5.5, DESIGN §15.8 butir 7, Tahap 5): SATU
 *  backdrop lembut untuk SEMUA modal aplikasi — bg-black/40 +
 *  backdrop-blur-[3px], fade 150ms ease-out. MENGGANTIKAN backdrop frosted
 *  audit §4.2 (bg-slate-950/55 dark:bg-slate-950/75 backdrop-blur-sm):
 *  frosted berat diturunkan jadi gelap lembut dengan blur 2px saja. */
const OVERLAY =
  "fixed inset-0 z-40 bg-black/40 backdrop-blur-[3px] data-[state=open]:animate-[fade-in_150ms_ease-out] data-[state=closed]:animate-[dialog-fade-out_150ms_ease-in] motion-reduce:animate-none";
/* Overlay guard buang perubahan: dialog kedua di atas dialog induk.
 * Tanpa blur tambahan dan gelap yang sama, supaya latar tidak digelapkan
 * dua kali; z-index eksplisit di atas panel induk. */
const OVERLAY_GUARD =
  "fixed inset-0 z-[60] bg-black/40 data-[state=open]:animate-[fade-in_150ms_ease-out] data-[state=closed]:animate-[dialog-fade-out_150ms_ease-in] motion-reduce:animate-none";
const PANEL = "fixed z-50 flex flex-col overflow-hidden border border-subtle bg-surface shadow-modal";
const PANEL_GUARD = "fixed z-[70] flex flex-col overflow-hidden border border-subtle bg-surface shadow-modal";
/** Mobile (<768px, sama dengan batas kartu DESIGN §12.10): tempel ke bawah
 *  layar, sudut atas membulat, animasi naik, hormati safe-area. */
const SHEET =
  "max-md:inset-x-0 max-md:top-auto max-md:bottom-0 max-md:left-0 max-md:max-h-[85dvh] max-md:w-full max-md:max-w-none max-md:translate-x-0 max-md:translate-y-0 max-md:rounded-t-xl max-md:rounded-b-none max-md:border-x-0 max-md:border-b-0 max-md:pb-[env(safe-area-inset-bottom)]";
/* Dialog tengah (audit §4.2): fade + scale-95 -> scale-100, motion-panel
   (250ms ease-out); keluar fade + scale ke 95, 150ms ease-in. Keyframe
   dialog-zoom-in/dialog-zoom-out tinggal di index.css (dipindah Tahap 3F
   2026-11-30, berdampingan dengan dialog-fade-out).
   Keyframe hanya menganimasikan `transform: translateY/scale` — pemusatan
   -50%/-50% tetap dipegang utility Tailwind (properti `translate` di
   Tailwind v4), jadi tidak ada penggandaan offset. Di mobile, aturan sheet-in
   di index.css tetap menang seperti sebelumnya; prefers-reduced-motion
   dimatikan global oleh index.css untuk konten dialog. */
const CENTER =
  "top-1/2 left-1/2 max-h-[92dvh] w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 rounded-xl data-[state=open]:animate-[dialog-zoom-in_var(--motion-panel)_ease-out] data-[state=closed]:animate-[dialog-zoom-out_150ms_ease-in] motion-reduce:animate-none";
/* TIDAK ADA lagi varian drawer/samping (permintaan user 2026-10-28: semua
 * pop up — Settings maupun edit — di tengah, seragam dengan modal ONU dan
 * dialog konfirmasi. Varian drawer kanan 480px dihapus supaya tidak ada
 * halaman yang bisa kembali ke posisi samping diam-diam. */

export function ModalFrame({ width = "max-w-[600px]", title, icon, subtitle, onClose, onSubmit, footer, busy, guard, children }: {
  /** Kelas `max-w-*` dialog tengah. */
  width?: string;
  /** Dialog guard di atas dialog induk: overlay tanpa blur tambahan. */
  guard?: boolean;
  /** Mutasi berjalan: silang, Esc, dan klik overlay tidak menutup
   *  modal, supaya jejak job tidak hilang dari layar selagi permintaan
   *  tetap berjalan di server. */
  busy?: boolean;
  title: ReactNode;
  /** Ikon Phosphor 16px: bila diisi, header memakai pola SmartOLT (DESIGN §15.3):
   *  tile ikon 32px tint fiber + judul + subtitle di bawah judul. Tanpa ikon dan
   *  subtitle, header tampil persis seperti sebelumnya (kompatibel mundur). */
  icon?: ReactNode;
  /** Identitas di bawah judul (SN/OLT/PON), 12px muted. Hanya diisi bila identitas
   *  itu memang sudah ditampilkan modal tersebut. */
  subtitle?: ReactNode;
  onClose: () => void;
  onSubmit?: () => void;
  footer: ReactNode;
  children?: ReactNode;
}) {
  const branded = icon !== undefined || subtitle !== undefined;
  /* Pemulihan fokus sesudah dialog tutup: shell ini dirender bersyarat
     tanpa Dialog.Trigger, jadi Radix tidak punya pemicu untuk
     dikembalikan fokusnya dan fokus jatuh ke body setiap modal,
     drawer, dan konfirmasi ditutup. Elemen yang terfokus sebelum
     dialog terbuka dicatat saat render pertama (sebelum fokus awal
     Radix berjalan) dan difokuskan lagi saat dialog lepas, bila
     elemen itu masih ada (baris yang baru dihapus tidak ada lagi,
     fokus dibiarkan di body). */
  const [restoreEl] = useState<HTMLElement | null>(() =>
    typeof document !== "undefined" && document.activeElement instanceof HTMLElement && document.activeElement !== document.body
      ? document.activeElement : null);
  useEffect(() => () => {
    if (restoreEl && document.contains(restoreEl)) restoreEl.focus();
  }, [restoreEl]);
  return (
    <>
    <Dialog.Root open onOpenChange={(o) => !o && !busy && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className={guard ? OVERLAY_GUARD : OVERLAY} />
        <Dialog.Content
          className={`${guard ? PANEL_GUARD : PANEL} ${CENTER} ${width} ${SHEET}`}
          onOpenAutoFocus={(e) => {
            /* Fokus awal tidak jatuh ke tombol silang (elemen tabbable
             * pertama menurut urutan DOM). Isian ber-autoFocus hanya
             * difokuskan di desktop pointer presisi (kebijakan
             * desktopFocus); selain itu konten dialog jadi titik awal
             * supaya pembaca layar menerima judul lebih dulu. */
            const content = e.currentTarget as HTMLElement;
            const auto = shouldAutoFocus()
              ? content.querySelector<HTMLElement>("[autofocus]")
              : null;
            e.preventDefault();
            (auto ?? content).focus();
          }}
        >
          <Dialog.Description className="sr-only">
            {typeof title === "string" ? `Dialog ${title}.` : "Dialog aplikasi Nexfiber."}
          </Dialog.Description>
          <div className="flex items-start justify-between gap-3 border-b border-subtle px-6 py-5">
            {branded ? (
              <div className="flex min-w-0 items-start gap-2.5">
                {icon && <IconTile icon={icon} size="sm" />}
                <div className="min-w-0">
                  <Dialog.Title className="min-w-0 text-lg font-semibold break-words text-primary">{title}</Dialog.Title>
                  {subtitle && <div className="min-w-0 text-xs break-words text-muted">{subtitle}</div>}
                </div>
              </div>
            ) : (
              <div className="min-w-0">
                <Dialog.Title className="min-w-0 text-lg font-semibold break-words text-primary">{title}</Dialog.Title>
              </div>
            )}
            <Dialog.Close
              disabled={busy}
              className="-mr-1 flex size-11 shrink-0 items-center justify-center rounded-sm text-muted transition-colors duration-150 ease-out motion-reduce:transition-none hover:bg-subtle hover:text-primary disabled:cursor-not-allowed disabled:text-muted disabled:hover:bg-transparent disabled:hover:text-muted"
              aria-label="Tutup"
            >
              <X size={16} aria-hidden />
            </Dialog.Close>
          </div>
          {/* noValidate: validasi bawaan browser (tooltip bahasa browser
              untuk min/max/required) menghalangi pesan galat aplikasi
              berbahasa Indonesia di bawah isian; semua form di shell ini
              memvalidasi sendiri (zod/manual) dan menampilkan galatnya. */}
          <form
            noValidate
            onSubmit={(e) => { e.preventDefault(); onSubmit?.(); }}
            className="flex min-h-0 flex-1 flex-col"
          >
            {/* Badan lebih teredam dari header+footer supaya form menonjol. */}
            <div className="min-h-0 flex-1 overflow-y-auto bg-surface px-6 py-5">{children}</div>
            {/* HP: footer jadi kolom tombol penuh lebar (target sentuh 48px dari
                Button) supaya aksi tidak berdesakan di kanan sheet.
                Selektor keturunan (bukan anak langsung): tombol `extra`
                ModalShell dibungkus <span>, jadi [&>button] dulu melewatkannya
                dan tombol itu tidak penuh lebar di HP. */}
            <div className="flex flex-wrap items-center justify-end gap-2.5 border-t border-subtle bg-surface px-6 py-4 max-md:flex-col max-md:items-stretch max-md:[&_button]:w-full">
              {footer}
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
    </>
  );
}

/** Pesan galat satu bentuk untuk semua pop up. */
export function ModalError({ children }: { children: ReactNode }) {
  return <p className="mt-2 text-xs text-down" role="alert">{children}</p>;
}

/** Guard tutup (DESIGN §13): bila form kotor, silang/Esc/klik overlay/tombol
 *  tutup tidak langsung menutup — tampil dulu dialog konfirmasi kecil yang
 *  sudah ada (ConfirmShell). Bila form bersih, tutup langsung seperti biasa.
 *  Caller yang tidak mengisi `dirty` (dialog tanpa form) tidak kena guard.
 *  Guard aktif di kedua jalur: modal ONU (dirty langsung ke ModalShell) dan
 *  form Settings (crud Drawer/Confirm meneruskan `dirty` ke DrawerShell/
 *  ConfirmShell, dan halaman settings mengisi `dirty={formState.isDirty}`). */
function useDiscardGuard(dirty: boolean | undefined, onClose: () => void) {
  const [discard, setDiscard] = useState(false);
  const requestClose = () => { if (dirty) setDiscard(true); else onClose(); };
  const discardDialog = discard ? (
    <ConfirmShell title="Buang perubahan?" body="Perubahan yang belum disimpan akan hilang."
                  action="Buang perubahan" danger guard
                  onConfirm={onClose} onClose={() => setDiscard(false)} />
  ) : null;
  return { requestClose, discardDialog };
}

export type ShellProps = {
  title: string;
  /** Ikon Phosphor 16px untuk header tile (pola SmartOLT, DESIGN §15.3);
   *  diteruskan ke ModalFrame. */
  icon?: ReactNode;
  /** Subtitle identitas di bawah judul; diteruskan ke ModalFrame. */
  subtitle?: ReactNode;
  onClose: () => void;
  onSubmit?: () => void;
  /** Teks tombol aksi; default `Simpan`. */
  action?: string;
  busy?: boolean;
  error?: string | null;
  /** Dari `GET .../actions`: false = tombol mati + catatan. `null` =
   *  dukungan belum diketahui (query actions atau options belum termuat):
   *  tombol aksi mati dengan keadaan memuat, bukan aktif. */
  supported?: boolean | null;
  note?: string | null;
  /** Galat query actions atau config-options: ditampilkan di modal
   *  dengan Coba lagi, bukan pilihan kosong tanpa sebab. */
  supportError?: string | null;
  onRetrySupport?: () => void;
  /** Query dukungan sedang dimuat ulang: Coba lagi berpola busy. */
  supportRetryBusy?: boolean;
  /** Tombol aksi memakai gaya bahaya (hapus/factory). */
  danger?: boolean;
  /** Aksi berbahaya tingkat menengah (reboot, disable, resync, pindah PON,
   *  matikan VoIP): dulu `warn` = amber/kuning (acuan `btn-warning`), kini
   *  dirender `destructive` rose — DESIGN §15.8 butir 2 membalik §15.2 #1:
   *  amber kini semantik warning saja, bukan warna aksi berbahaya. Nama prop
   *  dipertahankan supaya pemanggil (ConfirmActionModal, MoveModal,
   *  OnuActionModals) tidak perlu diubah. */
  warn?: boolean;
  /** Acuan `configureNetworkPort` memakai dialog 760px, bukan 600px: di 600px
   *  lima radio mode Eth (LAN/Akses/Hybrid/Trunk/Transparan) pecah dua baris,
   *  di 760px muat sebaris; VlanMulti sendiri tidak butuh 900px. */
  wide?: boolean;
  /** Mati karena validasi lokal (mis. konfirmasi belum diketik). */
  disabled?: boolean;
  /** Alasan tombol aksi mati selain belum-berubah (mis. pilihan wajib
   *  belum dipilih): tampil di kaki dialog dan terhubung ke tombol
   *  lewat aria-describedby, pola DrawerShell dan ConfirmShell.
   *  Sebab yang sudah tampil per isian tidak perlu diulang di sini. */
  disabledReason?: string;
  /** Teks tombol tutup; default `Batal` untuk form, `Tutup` untuk dialog
   *  tanpa aksi simpan (diatur pemanggil lewat prop ini bila perlu). */
  closeLabel?: string;
  /** Teks tombol aksi saat `busy`; default `Mengirim…`. */
  busyLabel?: string;
  /** True = form sudah diubah dari nilai awal: penutupan kena guard konfirmasi. */
  dirty?: boolean;
  extra?: ReactNode;
  children?: ReactNode;
};

export function ModalShell({
  title, icon, subtitle, onClose, onSubmit, action = "Simpan", busy, error, supported = true, note,
  supportError, onRetrySupport, supportRetryBusy,
  danger, warn, wide, disabled, disabledReason, closeLabel = "Batal", busyLabel = "Mengirim…", dirty, extra, children,
}: ShellProps) {
  const unsupported = supported === false;
  const supportLoading = supported === null;
  const supportBlocked = unsupported || supportLoading || !!supportError;
  /* Tombol aksi mati tidak boleh diam (pola DrawerShell putaran 68,
     kini disamakan ke modal ONU): sebab eksplisit dari pemanggil
     menang, sesudah itu keadaan bersih dinyatakan apa adanya. Sebab
     dukungan (memuat/belum didukung/galat) sudah dinyatakan di badan
     dialog, jadi catatan kaki tidak mengulanginya. */
  const footerReason = !busy && !supportBlocked && disabled
    ? disabledReason ?? (dirty === false ? "Belum ada perubahan untuk disimpan." : undefined)
    : undefined;
  const { requestClose: guardClose, discardDialog } = useDiscardGuard(dirty, onClose);
  // Selagi busy, Batal, silang, Esc, dan klik overlay tidak menutup
  // modal (ModalFrame menahan jalur Radix lewat prop busy).
  const requestClose = () => { if (!busy) guardClose(); };
  return (
    <>
    <ModalFrame
      title={title}
      icon={icon}
      subtitle={subtitle}
      onClose={requestClose}
      busy={busy}
      /* Lebar acuan `.modal-dialog` 600px (760px untuk port ethernet, lihat `wide`). */
      width={wide ? "max-w-[760px]" : "max-w-[600px]"}
      onSubmit={supportBlocked ? undefined : onSubmit}
      footer={
        <>
          {/* Mobile (<768px): footer jadi kolom, jadi urutan visual harus
              aksi utama, batal, lalu aksi destruktif — DOM-nya batal dulu,
              maka tombol diberi order mobile (order-1 utama, order-2 batal,
              order-3 extra destruktif). Desktop tidak berubah: extra tetap
              di kiri lewat mr-auto. */}
          {extra && <span className="mr-auto max-md:order-3 max-md:w-full max-md:[&_button]:w-full">{extra}</span>}
          {/* Dialog baca-saja: menutup bukan CTA, jadi tombol tutup
              sekunder dan tidak ada tombol solid yang bersaing. */}
          {!onSubmit && <Button size="md" variant="secondary" onClick={requestClose} disabled={busy} className="max-md:order-2">{closeLabel}</Button>}
          {onSubmit && (
            <>
              {footerReason && (
                <span id="modal-disabled-reason" className="mr-auto text-xs text-muted max-md:mb-1 max-md:text-center">
                  {footerReason}
                </span>
              )}
              {/* Batal selalu terlihat (bukan hanya silang/Esc): satu tombol
                  utama tetap aksi simpan, Batal sekunder di kirinya. */}
              <Button size="md" variant="secondary" onClick={requestClose} disabled={busy} className="max-md:order-2">
                {closeLabel}
              </Button>
              <Button size="md" type="submit" className="max-md:order-1"
                      variant={danger || warn ? "destructive" : "fiber"}
                      busy={busy}
                      title={footerReason}
                      aria-describedby={footerReason ? "modal-disabled-reason" : undefined}
                      disabled={busy || supportBlocked || disabled}>
                {busy ? busyLabel : action}
              </Button>
            </>
          )}
        </>
      }
    >
      {children}
      {supportLoading && !supportError && (
        <p className="mt-2 text-xs text-muted" role="status">
          Memuat data aksi dari server…
        </p>
      )}
      {supportError && (
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <ModalError>{supportError}</ModalError>
          {onRetrySupport && (
            <Button size="sm" variant="secondary" aria-label="Coba lagi memuat data aksi" onClick={onRetrySupport} busy={supportRetryBusy}>Coba lagi</Button>
          )}
        </div>
      )}
      {unsupported && (
        <p className="mt-2 text-xs text-warn" role="status">
          Belum didukung{note ? `: ${note}` : ""}
        </p>
      )}
      {error && <ModalError>{error}</ModalError>}
    </ModalFrame>
    {discardDialog}
    </>
  );
}

/** Form Settings/edit (DESIGN §13) — dulu drawer kanan 480px, kini dialog
 *  TENGAH yang sama dengan modal ONU (permintaan user 2026-10-28: seragamkan
 *  semua pop up di tengah). Nama komponen dipertahankan supaya halaman-halaman
 *  pemakai tidak perlu diubah; yang berubah hanya posisinya. */
export function DrawerShell({
  title, icon, subtitle, onClose, onSubmit, busy, error, disabled, disabledReason, dirty,
  action = "Simpan", busyLabel = "Menyimpan…", closeLabel = "Batal", children,
}: {
  title: ReactNode; icon?: ReactNode; subtitle?: ReactNode; onClose: () => void; onSubmit: () => void;
  busy?: boolean; error?: string | null; disabled?: boolean; dirty?: boolean;
  /** Alasan Simpan mati selain belum-berubah (mis. pilihan wajib belum
   *  dipilih, data pendukung gagal dimuat): tampil di kaki dialog dan
   *  terhubung ke tombol lewat aria-describedby, pola ModalShell.
   *  Sebab yang sudah tampil per isian tidak perlu diulang di sini. */
  disabledReason?: string;
  action?: string; busyLabel?: string; closeLabel?: string; children?: ReactNode;
}) {
  const { requestClose: guardClose, discardDialog } = useDiscardGuard(dirty, onClose);
  const requestClose = () => { if (!busy) guardClose(); };
  /* Simpan mati tidak boleh diam: sebab eksplisit dari pemanggil
     menang, sesudah itu keadaan bersih dinyatakan apa adanya di kaki
     dialog (pola ModalShell), bukan dibiarkan operator menebak kenapa
     tombol utamanya tidak bisa diklik. */
  const footerReason = !busy && disabled
    ? disabledReason ?? (dirty === false ? "Belum ada perubahan untuk disimpan." : undefined)
    : undefined;
  return (
    <>
    <ModalFrame
      title={title}
      icon={icon}
      subtitle={subtitle}
      onClose={requestClose}
      busy={busy}
      onSubmit={onSubmit}
      footer={
        <>
          {footerReason && (
            <span id="drawer-disabled-reason" className="mr-auto text-xs text-muted max-md:mb-1 max-md:text-center">
              {footerReason}
            </span>
          )}
          <Button size="md" variant="secondary" onClick={requestClose} disabled={busy} className="max-md:order-2">
            {closeLabel}
          </Button>
          <Button size="md" type="submit" variant="fiber" busy={busy} disabled={busy || disabled} className="max-md:order-1"
                  title={footerReason}
                  aria-describedby={footerReason ? "drawer-disabled-reason" : undefined}>
            {busy ? busyLabel : action}
          </Button>
        </>
      }
    >
      {children}
      {error && <ModalError>{error}</ModalError>}
    </ModalFrame>
    {discardDialog}
    </>
  );
}

/** Dialog konfirmasi kecil (DESIGN §13: 400px, satu kalimat dampak, aksi di kanan).
 *  Label tutup default "Batal" (dialog konfirmasi bukan baca-saja, DESIGN §1);
 *  dialog baca-saja tetap "Tutup" lewat prop closeLabel yang sudah ada. */
export function ConfirmShell({
  title, body, action, onConfirm, onClose, error, busy, disabled, disabledReason, danger = true,
  closeLabel = "Batal", dirty, guard, children,
}: {
  title: ReactNode; body?: ReactNode; action: string;
  onConfirm: () => void; onClose: () => void;
  error?: string | null; busy?: boolean; disabled?: boolean;
  /** Alasan aksi mati (mis. data masih dipakai): menjadi title tombol
   *  aksi dan terhubung ke badan dialog lewat aria-describedby, supaya
   *  tombol nonaktif tidak pernah tanpa penjelasan. */
  disabledReason?: string;
  danger?: boolean;
  closeLabel?: string; dirty?: boolean;
  /** Render sebagai guard di atas dialog induk (overlay tanpa blur tambahan). */
  guard?: boolean;
  children?: ReactNode;
}) {
  const { requestClose: guardClose, discardDialog } = useDiscardGuard(dirty, onClose);
  const requestClose = () => { if (!busy) guardClose(); };
  return (
    <>
    <ModalFrame
      title={title}
      onClose={requestClose}
      busy={busy}
      guard={guard}
      width="max-w-[400px]"
      onSubmit={onConfirm}
      footer={
        <>
          {/* Batal terlihat jelas di samping aksi destruktif: jalan keluar
              tidak boleh hanya silang kecil di pojok. */}
          <Button size="md" variant="secondary" onClick={requestClose} disabled={busy} className="max-md:order-2">
            {closeLabel}
          </Button>
          <Button size="md" type="submit" variant={danger ? "destructive" : "fiber"}
                  busy={busy} disabled={busy || disabled} className="max-md:order-1"
                  title={disabled && !busy ? disabledReason : undefined}
                  aria-describedby={disabled && disabledReason ? "confirm-disabled-reason" : undefined}>
            {action}
          </Button>
        </>
      }
    >
      {body && <p id={disabled && disabledReason ? "confirm-disabled-reason" : undefined} className="text-sm text-muted">{body}</p>}
      {children}
      {error && <ModalError>{error}</ModalError>}
    </ModalFrame>
    {discardDialog}
    </>
  );
}
