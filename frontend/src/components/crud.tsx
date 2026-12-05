/** Shared list+dialog CRUD bits for the Settings pages (DESIGN 12.8: judul + tambah, filter, tabel,
 *  form edit = dialog tengah seperti modal, hapus = dialog konfirmasi kecil). Satu sumber supaya tiap halaman tidak
 *  menulis ulang markup yang sama.
 */
import { CaretDown, CheckCircle, CircleNotch, X, XCircle } from "@phosphor-icons/react";
import { Popover } from "radix-ui";
import type { ReactElement, ReactNode } from "react";
import { Children, Fragment, cloneElement, isValidElement, useEffect, useId, useRef, useState } from "react";
import { DONE, jobStatusLabel, useJob } from "../lib/jobs";
import { ConfirmShell, DrawerShell } from "./onu/modals/ModalShell";
import { Bar, ErrorState, Skeleton, StaleBanner, nf } from "./data";
import { EmptyState } from "./ui/EmptyState";
import { Pagination } from "./ui/Pagination";
import { SectionHeader } from "./ui/SectionHeader";
import { Button } from "./ui/button";

/* SATU tinggi form di seluruh aplikasi: crud.input dan ModalShell.field
   memakai nilai yang sama persis, 42px di desktop dan 44px di bawah lg
   (target sentuh mengikuti navigasi bawah <1024px, DESIGN S9). min-w-0 mencegah input
   meluber di grid sempit (mis. lat/long AuthorizeOnu). */
/* Padding kanan 36px (pr-9) di kedua token: chevron select bawaan
   peramban, ikon kalender isian tanggal, dan tombol hapus isian cari
   semuanya tinggal di tepi kanan; padding 14px lama membuat teks
   panjang ("Semua pengguna") tertutup chevron. Isian teks biasa ikut
   mendapat ruang kanan yang sama, tidak ada yang tertutup. */
/* Keadaan nonaktif isian satu pola dengan tombol nonaktif (putaran 26):
   permukaan sunken dan teks muted berkontras penuh, bukan opacity yang
   memudarkan nilai sampai sulit dibaca dan bukan gaya bawaan peramban. */
export const input =
  "h-[42px] w-full min-w-0 rounded-md border border-strong bg-surface pl-3.5 pr-9 text-sm text-primary max-lg:h-11 disabled:cursor-not-allowed disabled:border-line disabled:bg-sunken disabled:text-muted";
/* Dipertahankan untuk halaman yang masih memakainya; TableCard sendiri tidak
   lagi memakai token ini — padding selnya diatur .tbl di index.css. */
export const filterInput =
  "h-[42px] min-w-0 rounded-md border border-strong bg-surface pl-3.5 pr-9 text-sm text-primary placeholder:text-faint max-lg:h-11 disabled:cursor-not-allowed disabled:border-line disabled:bg-sunken disabled:text-muted";

/** Aksi baris tabel satu pola: sebaris rata kanan, tidak pernah
 *  bertumpuk. Kolom Aksi halaman wajib cukup lebar untuk isinya
 *  (putaran 17: kolom 11% membuat Ubah/Hapus bertumpuk dan baris
 *  setinggi 110px untuk isi satu baris). */
export const rowActions = "flex flex-nowrap items-center justify-end gap-1";

/** Aksi kartu mobile satu pola: grid dua kolom, tombol selebar selnya
 *  (target sentuh 44px dari size sm di bawah lg). Flex-wrap lama
 *  menyisakan tombol yatim di baris kedua (Hapus pada kartu pengguna).
 *  Tombol terakhir ganjil diberi col-span-2 oleh pemanggil. */
export const cardActions = "mt-3 grid grid-cols-2 gap-2";

/** Metadata satu pola (label kecil di atas nilai, pola .drow
 *  prototipe): SATU bahasa label/nilai bertumpuk untuk semua permukaan
 *  (kartu mobile Configured/Unconfigured/Daftar ONU, grid Informasi
 *  OLT, statistik Graph Data) lewat komponen MetaItem di bawah,
 *  supaya label dan nilai tidak ditulis ulang per halaman dengan
 *  ukuran dan bobot yang menyimpang. Nilai membungkus penuh, tidak
 *  truncate: sel setengah lebar kartu memotong nama splitter berlabel
 *  lokasi dan tipe ONU panjang tanpa jalan pulih di sentuh.
 *  [overflow-wrap:anywhere] (bukan break-words saja): token panjang
 *  tanpa spasi (alamat hasil parse description berunderscore, serial)
 *  harus patah di tepi sel; break-word tidak memecah token seperti
 *  itu di semua konteks flex/grid sehingga nilai meluber keluar
 *  kartu di mobile (tangkapan putaran 46, Detail ONU 652). */
/* Nilai kosong tabel satu bahasa: strip redup (muted), bukan strip
   sewarna tinta yang terbaca seperti data. Kata None miring adalah
   konvensi khusus blok identitas Detail ONU (onu/detail/shared.tsx,
   acuan pemilik), bukan bahasa tabel umum; di tabel daftar dan
   settings nilai kosong selalu strip redup ini. */
export const Dash = <span className="text-muted">—</span>;
export const orDash = (v: unknown) =>
  v === null || v === undefined || v === "" ? Dash : <>{String(v)}</>;

export const metaLabel = "text-[11px] font-medium uppercase tracking-wide text-muted";
export const metaValue = "mt-0.5 text-[13px] leading-snug font-medium text-ink [overflow-wrap:anywhere]";
export const metaMono = "mt-0.5 font-mono-num text-[13px] leading-snug font-medium text-ink [overflow-wrap:anywhere]";

/** Satu item metadata bertumpuk (dt di atas dd) di dalam <dl> grid.
 *  `mono` untuk nilai angka/serial/tanggal, `truncate` hanya untuk
 *  nilai yang memang harus satu baris dengan title penuh (serial di
 *  sel sempit Daftar ONU); nilai lain membungkus penuh. Baris
 *  horizontal label-kiri (DRow Detail ONU) adalah keluarga layout
 *  berbeda dan tetap memakai polanya sendiri. */
export function MetaItem({ label, mono = false, truncate = false, title, className = "", children }: {
  label: string;
  mono?: boolean;
  truncate?: boolean;
  title?: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={`min-w-0 ${className}`}>
      <dt className={metaLabel}>{label}</dt>
      <dd className={`${mono ? metaMono : metaValue} ${truncate ? "truncate" : ""}`} title={title}>{children}</dd>
    </div>
  );
}

/** Kartu pengaturan sebaris satu pola (Pengaturan ACS TR-069 dan Host
 *  publik OpenVPN VPN): judul section, satu isian berlabel di atas,
 *  tombol Simpan di kanan (penuh lebar di mobile), galat simpan dan
 *  catatan di bawahnya. Sebelumnya kedua halaman menulis cangkang dan
 *  baris isian yang sama sendiri-sendiri. `banner` tampil di atas
 *  baris isian (mis. status gagal dimuat), `note` di bawahnya. */
export function InlineSettingCard({ title, label, value, onChange, placeholder, disabled, canWrite, saveDisabled, saveReason, busy, onSave, error, banner, note }: {
  title: string; label: string; value: string; onChange: (v: string) => void;
  placeholder?: string; disabled?: boolean; canWrite: boolean;
  saveDisabled?: boolean; busy?: boolean; onSave: () => void;
  /** Sebab Simpan mati (belum berubah, kosong, data belum terbaca):
   *  dinyatakan terlihat di bawah baris isian seperti kaki DrawerShell,
   *  bukan dibiarkan operator menebak kenapa tombol utamanya mati. */
  saveReason?: string;
  error?: string | null; banner?: ReactNode; note?: ReactNode;
}) {
  const reasonId = useId();
  const showReason = !!saveDisabled && !busy && !!saveReason;
  // Bantalan nol di bawah lg seperti StatCard: section pipih tanpa
  // bingkai tidak boleh menggeser judul dan isiannya 20px dari rel
  // kiri halaman (tangkapan putaran 57).
  return (
    <section className="mb-5 rounded-xl border border-subtle bg-surface shadow-card max-lg:border-0 max-lg:p-0 max-lg:shadow-none lg:p-6">
      <SectionHeader title={title} className="mb-3" />
      {banner}
      <div className="flex flex-wrap items-end gap-3">
        {/* Margin bawah Field dinetralkan di baris ini: items-end
            meratakan tombol ke tepi bawah item flex, jadi margin
            14px Field membuat tombol duduk lebih rendah dari isian. */}
        <div className="min-w-64 flex-1 [&>div]:mb-0">
          <Field label={label}>
            <input className={input} value={value} placeholder={placeholder}
                   disabled={disabled} onChange={(e) => onChange(e.target.value)} />
          </Field>
        </div>
        {canWrite && (
          <Button variant="primary" className="w-full sm:w-auto"
                  disabled={saveDisabled} busy={busy} onClick={onSave}
                  title={showReason ? saveReason : undefined}
                  aria-describedby={showReason ? reasonId : undefined}>
            Simpan
          </Button>
        )}
      </div>
      {showReason && <p id={reasonId} className="mt-2 text-xs text-muted">{saveReason}</p>}
      {/* Galat simpan diumumkan: tanpa peran, pembaca layar hanya
          menemukan kegagalan ini bila menjelajah ulang sesudah Simpan. */}
      {error && <p className="mt-2 text-sm text-down" role="alert">{error}</p>}
      {note}
    </section>
  );
}

export function Field({ label, error, required, hint, children }: { label: string; error?: string; required?: boolean; hint?: string; children: ReactNode }) {
  /* Label terikat lewat htmlFor + id suntikan ke kontrol pertama,
     pola yang sama dengan Row modal. Anak Field sering ganda (select
     plus PresetTag, atau fragmen cabang Port splitter di Authorize):
     suntikan lama yang hanya bekerja pada anak tunggal membuat
     aria-invalid hilang dan seluruh anak (termasuk teks galat dan
     tombol Coba lagi) ikut masuk nama aksesibel label. Kini label
     hanya membungkus teksnya, galat terhubung lewat aria-describedby,
     dan kontrol pertama tetap menerima id + aria-invalid walau
     anaknya larik atau fragmen. Anak komponen (PasswordInput, Select,
     Radios, VlanMulti) menerima prop aria* yang sama lewat suntikan
     komponen, bukan hanya anak DOM. Wajib ditandai `*` visual saja
     (DESIGN §16: konvensi kanonik), aria-required pada kontrol yang
     menyampaikan kewajiban ke pembaca layar. */
  const id = useId();
  const errorId = useId();
  const hintId = useId();
  let injected = false;
  const inject = (node: ReactNode): ReactNode => {
    if (injected || !isValidElement(node)) return node;
    if (node.type === Fragment) {
      const frag = node as ReactElement<{ children?: ReactNode }>;
      return cloneElement(frag, {}, Children.map(frag.props.children, inject));
    }
    if (typeof node.type === "string" && ["input", "select", "textarea"].includes(node.type)) {
      injected = true;
      const el = node as ReactElement<{ id?: string; "aria-invalid"?: boolean; "aria-describedby"?: string; "aria-required"?: boolean }>;
      const describedBy = [el.props["aria-describedby"], hint ? hintId : undefined, error ? errorId : undefined].filter(Boolean).join(" ") || undefined;
      return cloneElement(el, {
        id: el.props.id ?? id,
        ...(error ? { "aria-invalid": true } : {}),
        ...(required ? { "aria-required": true } : {}),
        ...(describedBy ? { "aria-describedby": describedBy } : {}),
      });
    }
    if (typeof node.type === "function") {
      injected = true;
      const el = node as ReactElement<Record<string, unknown>>;
      const describedBy = [(el.props.ariaDescribedBy as string | undefined), hint ? hintId : undefined, error ? errorId : undefined].filter(Boolean).join(" ") || undefined;
      return cloneElement(el, {
        id: (el.props.id as string | undefined) ?? id,
        ...(error ? { ariaInvalid: true } : {}),
        ...(required ? { ariaRequired: true } : {}),
        ...(describedBy ? { ariaDescribedBy: describedBy } : {}),
      } as Record<string, unknown>);
    }
    return node;
  };
  const control = Children.map(children, inject);
  return (
    <div className="mb-3.5" data-field-invalid={error ? "true" : undefined}>
      {/* Satu gaya label form di seluruh aplikasi, sama dengan Row modal
          ONU (ModalShell) dan label auth: 13px semibold tinta, jarak ke
          isian 6px, jarak antar isian 14px (DESIGN §16.4). Label kecil
          muted lama membuat drawer settings terasa beda keluarga dari
          popup ONU padahal kerangka dialognya sama. */}
      <label htmlFor={id} className="mb-1.5 block text-sm font-semibold text-ink">
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </label>
      {control}
      {/* Petunjuk satu gaya dengan PasswordField: teks kecil muted di
          bawah isian, terhubung aria-describedby. Dipakai menjelaskan
          isian yang mati saat ubah (tipe OLT, nomor VLAN, CN VPN)
          supaya tombol mati tidak terbaca tanpa sebab. */}
      {hint && <span id={hintId} className="mt-1.5 block text-xs text-muted">{hint}</span>}
      {/* role=alert sama seperti galat PasswordField dan Row modal:
          galat yang muncul sesudah kirim diumumkan, bukan hanya
          terbaca lewat aria-describedby saat isian difokuskan. */}
      {error && <span id={errorId} className="mt-1.5 block text-xs text-down" role="alert">{error}</span>}
    </div>
  );
}

/** Grup checkbox/radio settings sebagai fieldset berlegend: label grup
 *  tidak bisa menunjuk satu kontrol, jadi nama grup datang dari legend
 *  dan kewajiban/galat terhubung ke fieldset. Mengganti Field yang
 *  membungkus div checkbox (htmlFor menggantung, grup tak bernama). */
export function FieldGroup({ label, error, required, className = "", children }: { label: string; error?: string; required?: boolean; className?: string; children: ReactNode }) {
  const errorId = useId();
  return (
    <fieldset className={`mb-3.5 min-w-0 ${className}`} data-field-invalid={error ? "true" : undefined}
              aria-required={required || undefined}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? errorId : undefined}>
      <legend className="mb-1.5 block text-sm font-semibold text-ink">
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </legend>
      {children}
      {error && <span id={errorId} className="mt-1.5 block text-xs text-down" role="alert">{error}</span>}
    </fieldset>
  );
}

/** Baris checkbox satu pola untuk semua form settings: kotak dan label
 *  sebaris dalam satu target sentuh 44px (label di atas kotak sendirian
 *  membuat target kecil dan ruang vertikal terbuang). Anak = input checkbox
 *  pemanggil (register/checked tetap milik pemanggil). */
export function CheckField({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="mb-1.5">
      <label className="flex min-h-11 cursor-pointer items-center gap-2.5 rounded-sm px-2 py-1.5 text-sm text-ink transition-colors duration-150 ease-out motion-reduce:transition-none hover:bg-sunken">
        {children}
        <span>{label}</span>
      </label>
    </div>
  );
}

export function Drawer({ title, onClose, onSubmit, busy, error, dirty, disabled, disabledReason, children }: {
  title: string; onClose: () => void; onSubmit: () => void; busy?: boolean; error?: string;
  dirty?: boolean; disabled?: boolean; disabledReason?: string; children: ReactNode;
}) {
  return (
    <DrawerShell title={title} onClose={onClose} onSubmit={onSubmit} busy={busy} error={error} dirty={dirty} disabled={disabled} disabledReason={disabledReason}>
      {children}
    </DrawerShell>
  );
}

/** Dialog konfirmasi kecil lewat ConfirmShell (ModalShell): SATU backdrop
 *  `bg-black/40 blur 3px` dari ModalFrame, tanpa backdrop sendiri di sini.
 *  `danger` default true (Hapus): pemanggil yang aksinya BUKAN destruktif
 *  (mis. Simpan retensi GraphData) wajib mengisi danger={false} supaya tombol
 *  aksinya primary cobalt, bukan rose. */
export function Confirm({ title, body, action, onConfirm, onClose, error, busy, dirty, disabled, disabledReason, danger = true, children }: {
  title: string; body: string; action: string; onConfirm: () => void; onClose: () => void;
  error?: string; busy?: boolean; dirty?: boolean; disabled?: boolean; disabledReason?: string; danger?: boolean; children?: ReactNode;
}) {
  return (
    <ConfirmShell title={title} body={body} action={action} danger={danger} onConfirm={onConfirm}
                  onClose={onClose} error={error} busy={busy} dirty={dirty} disabled={disabled} disabledReason={disabledReason}>
      {children}
    </ConfirmShell>
  );
}

/** Jejak CLI satu aksi push ke OLT: perintah yang dikirim + respons mentah perangkat.
 *  Hanya untuk sesi saat ini (hilang saat drawer/dialog ditutup) — histori permanen tetap
 *  di halaman Logs. Dipakai tab VLANs dan Interfaces, jangan tulis ulang per halaman.
 */
/** Tampilan memuat status job yang belum selesai (keputusan pemilik
 *  2026-12-05): pemutar + label status + detik berjalan + bar
 *  kemajuan tak tentu, menggantikan teks polos "Job #N: berjalan".
 *  Detik dihitung dari started_at (atau created_at saat mengantre)
 *  dan berdetak tiap detik selama komponen tampil. */
function JobLoading({ jobId, status, since }: {
  jobId: number; status: string | undefined; since: string | null | undefined;
}) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const started = since ? Date.parse(since) : NaN;
  const secs = Number.isFinite(started)
    ? Math.max(0, Math.floor((now - started) / 1000)) : null;
  /* Job sinkron bisa berjalan menit-menitan: "150 detik" terbaca
     lambat, jadi menit dipisah supaya lamanya langsung tertangkap.
     Hitungan detik disembunyikan dari pembaca layar: wilayah
     role=status yang berubah tiap detik akan diumumkan berulang. */
  const dur = secs === null ? null
    : secs < 60 ? `${secs} detik`
    : `${Math.floor(secs / 60)} mnt ${secs % 60} dtk`;
  /* Tanpa aria-label: wilayah status mengumumkan perubahan isi teksnya;
     aria-label pada wilayah hidup menimpa isi itu di sebagian pembaca
     layar sehingga perubahan label status tidak terumumkan. Teksnya
     sendiri sudah menyebut nomor job dan statusnya. */
  return (
    <div role="status">
      <p className="flex items-center gap-1.5 text-muted">
        <CircleNotch size={14} aria-hidden
                     className="shrink-0 animate-spin text-brand motion-reduce:animate-none" />
        <span>
          Job #{jobId}: {jobStatusLabel(status)}
          {dur !== null && <span aria-hidden>{` · ${dur}`}</span>}
        </span>
      </p>
      <div className="mt-2 h-1 overflow-hidden rounded-full bg-line" aria-hidden>
        <div className="h-full w-1/3 rounded-full bg-brand animate-[job-progress_1.2s_ease-in-out_infinite] motion-reduce:animate-none" />
      </div>
    </div>
  );
}

export function JobTrace({ jobId }: { jobId: number | null }) {
  const { data: job, isError, error, refetch, isFetching } = useJob(jobId);
  if (jobId === null) return null;
  // Query job gagal (mis. 404/403): polling berhenti di useJob, jadi
  // tanpa cabang ini labelnya "menunggu" selamanya. Tampilkan galat
  // jujur dengan jalan coba lagi.
  if (isError) {
    return (
      <div className="mt-3 rounded-sm bg-sunken px-3 py-2 text-xs">
        <p className="flex flex-wrap items-center gap-2 text-down" role="alert">
          Status job #{jobId} tidak bisa dibaca{error?.message ? `: ${error.message}` : ""}.
          <Button size="sm" variant="secondary" aria-label={`Coba lagi membaca status job #${jobId}`} onClick={() => refetch()} busy={isFetching}>Coba lagi</Button>
        </p>
      </div>
    );
  }
  const trace = (job?.result as { debug_log?: { command?: string; output?: string } } | null)
    ?.debug_log;
  const done = job ? DONE.has(job.status) : false;
  const failed = job?.status === "failed";
  return (
    /* De-boxing §6: tanpa border sendiri (sudah di dalam modal berborder) —
       latar sunken; status gagal tetap terbaca lewat teks text-down. */
    <div className="mt-3 rounded-sm bg-sunken px-3 py-2 text-xs">
      {done ? (
        /* Selesainya job diumumkan: JobLoading (role=status) lepas
           saat job selesai, jadi tanpa peran di sini hasil akhir
           hanya terbaca bila operator menjelajah ulang. Gagal memakai
           alert, sama seperti toast hasil job. */
        <p role={failed ? "alert" : "status"} className={`flex items-center gap-1.5 ${failed ? "text-down" : "text-muted"}`}>
          {failed
            ? <XCircle size={14} aria-hidden className="shrink-0" />
            : <CheckCircle size={14} aria-hidden className="shrink-0 text-up" />}
          <span>
            Job #{jobId}: {jobStatusLabel(job?.status)}
            {job?.error_message ? `: ${job.error_message}` : ""}
          </span>
        </p>
      ) : (
        <JobLoading jobId={jobId} status={job?.status}
                    since={job?.started_at ?? job?.created_at} />
      )}
      {trace ? (
        <details className="mt-1">
          <summary className="flex min-h-11 cursor-pointer items-center text-muted hover:text-ink">Jejak CLI</summary>
          <pre className="mt-1 max-h-48 overflow-auto bg-surface p-2 font-mono whitespace-pre-wrap break-words">
            {`$ ${trace.command ?? "—"}\n${trace.output ?? ""}`.trim()}
          </pre>
        </details>
      ) : (
        done && <p className="mt-1 text-muted">Tidak ada jejak CLI untuk job ini.</p>
      )}
    </div>
  );
}

/** Baris daftar mobile DESIGN §8/§12.10 (maks 3 baris: identitas+status, mono
 *  redup, angka penentu keputusan). Barisnya sendiri BUKAN kartu berkotak
 *  (bahasa kartu 2026-10-29): tanpa bingkai, tanpa latar sendiri, tanpa
 *  shadow, tanpa tinggi minimum — baris menyatu dengan kartu tabel induk
 *  dan dipisah dari baris lain oleh pembatas container TableCard
 *  (divide-y), dengan napas vertikal py-3. Pola yang sama dipakai semua
 *  `card` di bawah supaya daftar HP tidak ditulis ulang per halaman
 *  dengan struktur berbeda-beda. */
export function MobileCard({ children, onClick, className = "", ariaLabel }: { children: ReactNode; onClick?: () => void; className?: string; ariaLabel?: string }) {
  /* Kartu mandiri (desain ulang 2026-12-01): tiap baris mobile adalah kartu
     putih berborder di atas tray bg-subtle TableCard, bukan baris divide-y
     dalam satu lembar — daftar terasa seperti aplikasi. `className` untuk
     aksen status (border-l berwarna) dari pemakai. */
  const cls = `rounded-xl border border-subtle bg-surface p-5 shadow-card ${className}`;
  /* Bukan <button>: satu-satunya MobileCard yang bisa diklik (Configured) berisi
   *  checkbox di dalamnya, jadi <button> akan menelankan konten interaktif dan
   *  berisiko merusak checkbox itu. Sebagai gantinya: role + tabIndex + keyboard
   *  Enter/Space, dengan tampilan dan press yang sama persis. */
  const onKeyDown = onClick
    ? (e: React.KeyboardEvent) => {
        /* Kontrak lipat (adopsi vibekoding §3): interaksi keyboard pada konten
         *  interaktif di dalam kartu (mis. checkbox pilih di kartu Configured)
         *  tidak boleh memicu aksi baris — tanpa pengecualian ini, Space saat
         *  fokus di checkbox malah menavigasi ke halaman detail. */
        const t = e.target as HTMLElement | null;
        if (t && t.closest("input, select, textarea, button, a, [contenteditable]")) return;
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onClick(); }
      }
    : undefined;
  /* Kartu klik bernama barisnya (putaran 74): tanpa aria-label, pembaca
     layar mengumumkan seluruh isi kartu sebagai nama tombolnya. Isi
     kartu tetap terbaca lewat mode jelajah; nama tombolnya saja yang
     diringkas ke identitas baris. */
  return onClick ? (
    <article onClick={onClick} onKeyDown={onKeyDown} role="button" tabIndex={0} aria-label={ariaLabel} className={`${cls} cursor-pointer transition duration-150 ease-out motion-reduce:transition-none active:scale-[0.99] active:bg-subtle`}>{children}</article>
  ) : (
    <article className={cls}>{children}</article>
  );
}

/** Panel tabel + state memuat/gagal/kosong, dipakai semua tabel Settings.
 *  `card` (opsional): bila diisi, di bawah 768px tabel diganti daftar kartu
 *  DESIGN §12.10 dan tabel hanya tampil di md ke atas; tanpa `card`, tabel
 *  tetap scroll horizontal di dalam container (bukan di level halaman). */
/** Kolom tabel: string polos, atau objek bila header butuh node sendiri
 *  (mis. checkbox select-all) atau class sembunyi di bawah 1280px — class yang
 *  sama wajib dipakai di <td> halaman itu, karena <th> dirender TableCard. */
export type TableColumn = string | { label: string; className?: string; header?: ReactNode };

/* Windowing TableCard (DESIGN "Virtualisasi wajib di atas 200 baris"):
 *  ambang dihitung dari baris yang benar-benar ter-mount, bukan dari jumlah
 *  data: TableCard me-mount DUA cabang (kartu mobile + baris tabel, satu
 *  disembunyikan CSS) sehingga 100 baris data = 200 baris ter-render. Di atas
 *  ambang itu hanya 50 baris pertama yang dirender, lalu sentinel di ujung
 *  section (IntersectionObserver, rootMargin 600px) menambah 50 baris tiap
 *  kali pengguna mendekati ujung — tanpa library baru, tanpa tinggi baris
 *  tetap (kartu mobile tingginya variabel, jadi virtualisasi posisi-absolut
 *  dengan tinggi estimasi akan melompat saat estimasi meleset).
 *  Yang sengaja TIDAK berubah: thead (termasuk checkbox select-all) selalu
 *  dirender penuh, urutan/sortir tetap dari server, filter di luar TableCard,
 *  dan kolom hidden di bawah 1280px tetap dari class halaman. `shown` tidak
 *  di-reset saat data berubah (mis. auto-refresh 60 detik): me-reset akan
 *  melipat daftar saat pengguna sedang scroll dalam; slice memotong sendiri
 *  bila data menyusut, dan bila filter berubah daftar baru tetap tampil penuh
 *  bila di bawah ambang. Tanpa IntersectionObserver (browser sangat lama)
 *  tampil tombol "Muat baris lagi" sebagai fallback — di browser modern
 *  tombol ini tidak pernah muncul. */
const TABLE_WINDOW_AT = 100;
const TABLE_CHUNK = 50;

export function TableCard<T>({ query, columns, caption, empty, emptyAction, emptyIcon, row, card, loadingText, cardPageSize }: {
  query: { isPending: boolean; isError: boolean; isFetching?: boolean; error: Error | null; data?: T[]; dataUpdatedAt?: number; refetch: () => void };
  columns: TableColumn[];
  /** Nama tabel untuk pembaca layar (caption sr-only): tanpa ini
   *  navigasi tabel mengumumkan tabel tanpa nama dan halaman
   *  bertabel banyak (TR-069) tidak bisa dibedakan. */
  caption: string;
  empty: string;
  emptyAction?: ReactNode;
  /** Ikon konteks keadaan kosong (satu bentuk dengan tab jaringan OLT). */
  emptyIcon?: ReactNode;
  row: (item: T) => ReactNode;
  card?: (item: T) => ReactNode;
  loadingText: string;
  /** Paginasi kartu mobile saja; tabel desktop tetap utuh. Daftar
   *  kartu panjang (48 port PON = halaman 13.005px di ponsel, probe
   *  putaran 67) terpaginasi seperti grafik per ONU Graph Data. */
  cardPageSize?: number;
}) {
  const rows = query.data ?? [];
  // Pernah ada data = query pernah sukses (dataUpdatedAt terisi) atau
  // pemanggil menyerahkan array hasil muatan. Galat penyegaran latar
  // dengan data lama tidak mengganti isi tabel dengan layar galat:
  // data terakhir tetap tampil dengan banner penyegaran gagal.
  const hasData = query.dataUpdatedAt !== undefined
    ? query.dataUpdatedAt > 0
    : query.data !== undefined;
  const staleError = query.isError && hasData && !query.isPending;
  const windowing = rows.length > TABLE_WINDOW_AT;
  const [shown, setShown] = useState(TABLE_CHUNK);
  const sentinelRef = useRef<HTMLDivElement | null>(null);
  const shownRows = windowing ? rows.slice(0, shown) : rows;
  // Paginasi kartu: halaman dijepit ke rentang sah supaya penyegaran
  // data yang menyusut tidak menyisakan halaman kartu kosong.
  const [cardPage, setCardPage] = useState(1);
  const cardPages = cardPageSize ? Math.max(1, Math.ceil(rows.length / cardPageSize)) : 1;
  const safeCardPage = Math.min(cardPage, cardPages);
  const cardRows = cardPageSize
    ? rows.slice((safeCardPage - 1) * cardPageSize, safeCardPage * cardPageSize)
    : shownRows;
  useEffect(() => {
    if (!windowing) return;
    const el = sentinelRef.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        setShown((s) => Math.min(s + TABLE_CHUNK, rows.length));
      }
    }, { rootMargin: "600px 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, [windowing, rows.length]);
  return (
    <section className="entrance w-full overflow-hidden rounded-xl border border-subtle bg-surface shadow-card max-lg:border-0 max-lg:bg-transparent max-lg:shadow-none">
      {staleError && (
        <div className="p-4 pb-0 max-lg:px-0">
          <StaleBanner onRetry={() => query.refetch()} busy={query.isFetching} />
        </div>
      )}
      {query.isPending ? (
        <Skeleton text={loadingText} rows={4} />
      ) : query.isError && !hasData ? (
        <ErrorState message={query.error?.message ?? "Gagal memuat"} onRetry={() => query.refetch()} retryBusy={query.isFetching} />
      ) : rows.length === 0 ? (
        /* Keadaan kosong satu bentuk dengan tab OLT: pesan di atas, satu
           aksi di bawahnya, rata tengah. Bentuk lama menaruh tombol
           sebaris teks sehingga tombol tambah terbaca menempel kalimat. */
        <EmptyState message={empty} action={emptyAction} icon={emptyIcon} />
      ) : (
        <>
          {card && (
            /* Di bawah lg (wilayah navigasi bawah, termasuk tablet
               768-1023): kartu putih terpisah berjarak 16px, tepi kartu
               sejajar tepi kolom konten (judul dan filter) — bukan lagi
               baris divide-y dalam satu lembar (desain ulang 2026-12-01
               atas perintah pemilik). Tabel berkolom persen tetap mulai
               lg: pada 768-1023 tabel itu membungkus berlebihan dan
               meluber, sedangkan kartu memuat data yang sama. Satu
               ritme jarak untuk semua daftar: halaman tidak lagi
               menambah margin sendiri per kartu. */
            /* Tablet (sm sampai lg) dua kolom: kartu selebar ponsel
               berdampingan, bukan satu kartu selebar layar yang
               separuh isinya kosong. Ponsel tetap satu kolom. */
            <div className="grid grid-cols-1 items-start gap-4 sm:grid-cols-2 lg:hidden">{cardRows.map(card)}</div>
          )}
          {card && cardPageSize && cardPages > 1 && (
            <div className="mt-4 lg:hidden">
              <p className="mb-2 text-xs text-muted" aria-live="polite">
                Menampilkan {nf.format((safeCardPage - 1) * cardPageSize + 1)} sampai {nf.format((safeCardPage - 1) * cardPageSize + cardRows.length)} dari {nf.format(rows.length)}
              </p>
              <Pagination page={safeCardPage} pages={cardPages} onPage={setCardPage} label={`Paginasi kartu ${caption}`} />
            </div>
          )}
          <div className={`overflow-x-auto ${card ? "hidden lg:block" : ""}`}>
            {/* Kolom berlebar persen (w-[..%]) memakai layout tetap supaya
                tabel renggang tidak menyebar (prototipe putaran 12). */}
            <table className={`tbl ${columns.some((c) => typeof c !== "string" && /w-\[/.test(c.className ?? "")) ? "tbl--fixed" : ""}`}>
              <caption className="sr-only">{caption}</caption>
              {/* Bahasa kartu 2026-10-29 (DESIGN §8): section di atas adalah
               *  SATU kartu lembut (audit §3.1 2026-11-30: w-full rounded-xl
               *  12px + border-subtle + bg-surface + shadow-sm, wrapper
               *  luar; wrapper dalam overflow-x-auto di bawah supaya sudut
               *  tidak terpotong saat scroll horizontal) di atas latar
               *  halaman app, dan tabel di dalamnya berbasis pembatas —
               *  bukan kartu per baris.
               *  State loading/empty/error tetap di dalam kartu ini, tidak
               *  dikeluarkan dari section. Tabel ini tanpa modifier sticky/
               *  inset (keduanya dihapus total, jangan dihidupkan lagi).
               *  Padding/garis/header/hover tabel diatur di bagian TABEL
               *  TERPUSAT di frontend/src/styles/index.css — itu sumber
               *  kebenarannya, jangan menulis ulang bg, padding, atau
               *  border di <table>/<th> di sini. Header tabel TIDAK PERNAH
               *  sticky (putusan terkunci DECISIONS.md 2026-10-29: konten
               *  tidak boleh tertutup header; sticky + pembungkus overflow-x
               *  selalu rusak di satu browser, laporan 2026-10-28/29) —
               *  jangan mengembalikan sticky dalam bentuk apa pun. thead
               *  hanya pembungkus tanpa class dan <tr> header sengaja tanpa
               *  border. Tabel memakai border-separate, dan garis digambar
               *  lewat sel karena border di <tr> diabaikan di model itu.
               *  Jangan kembalikan ke border-collapse. Aksi dalam baris
               *  memakai teks tenang warna fiber (varian quiet), bukan
               *  tombol dan bukan biru contoh. Class per kolom
               *  (col.className) tetap dipertahankan apa adanya di tiap <th>. */}
              <thead>
                <tr>{columns.map((c, i) => {
                  const col = typeof c === "string" ? { label: c } : c;
                  return <th key={col.label || i} scope="col" className={col.className ?? ""}>{col.header ?? col.label}</th>;
                })}</tr>
              </thead>
              <tbody>{shownRows.map(row)}</tbody>
            </table>
          </div>
          {windowing && shown < rows.length && (
            typeof IntersectionObserver === "undefined" ? (
              <div className="p-2">
                <Button size="sm" variant="secondary"
                        onClick={() => setShown((s) => Math.min(s + TABLE_CHUNK, rows.length))}>
                  Muat {Math.min(TABLE_CHUNK, rows.length - shown)} baris lagi ({rows.length - shown} tersisa)
                </Button>
              </div>
            ) : (
              <div ref={sentinelRef} aria-hidden />
            )
          )}
        </>
      )}
    </section>
  );
}

/** Pola "5/8" + bar 48x4 (DESIGN 12.8), sama seperti signal bar.
 *  Bar-nya kini Bar bersama dari data.tsx (bukan salinan markup sendiri). */
export function UsageBar({ used, capacity, active, alignEnd = false }: { used: number; capacity: number | null; active?: number; alignEnd?: boolean }) {
  // active (mis. ONU online pada port PON): bar adalah pangsa aktif
  // dari yang terpasang (active/used), BUKAN dari kapasitas. Bar
  // lama memakai kapasitas sebagai penyebut sehingga port berisi
  // 4 ONU yang semuanya online tampil sebagai segmen kecil 4/128
  // yang terbaca "sedikit yang online" padahal teksnya "Semua
  // online" (tangkapan putaran 54). Kapasitas disebut pemanggil
  // sebagai teks di samping bar, bukan sebagai penyebut bar.
  // Angka active/used juga ditulis pemanggil sebagai teks, jadi
  // cabang ini hanya menggambar barnya.
  if (active !== undefined) {
    const activePct = used > 0 ? Math.min(Math.max(active, 0) / used, 1) * 100 : 0;
    const restPct = used > 0 ? 100 - activePct : 0;
    return (
      <span className="flex h-[7px] w-full min-w-12 overflow-hidden rounded-full bg-[color-mix(in_srgb,var(--text-muted)_24%,transparent)]" aria-hidden>
        <span className="h-full bg-fiber transition-[width] duration-300 ease-out motion-reduce:transition-none" style={{ width: `${activePct}%` }} />
        <span className="h-full bg-[color-mix(in_srgb,var(--text-muted)_55%,transparent)] transition-[width] duration-300 ease-out motion-reduce:transition-none" style={{ width: `${restPct}%` }} />
      </span>
    );
  }
  // Kapasitas belum diisi: tampilkan hitungan ONU saja. Bar kosong dan
  // peringatan berulang di setiap baris membuat tabel ramai tanpa menambah
  // informasi; pengingat mengisi kapasitas cukup satu baris di halaman.
  // alignEnd (sel tabel): hitungan rata kanan supaya tepi kanannya
  // sejajar angka "0/8" baris berkapasitas di kolom yang sama;
  // di kartu mobile hitungan tetap rata kiri seperti meta lain.
  if (!capacity) return alignEnd
    ? <span className="flex w-full min-w-28 items-center justify-end font-mono-num">{nf.format(used)} ONU</span>
    : <span className="font-mono-num">{nf.format(used)} ONU</span>;
  const pct = Math.min(used / capacity, 1) * 100;
  const tone = pct >= 100 ? "bg-down" : pct >= 90 ? "bg-warn" : "bg-fiber";
  return (
    <span className="flex w-full min-w-28 items-center gap-2 font-mono-num">
      <Bar pct={pct} tone={tone} className="min-w-12 flex-1" />
      <span className="shrink-0">{nf.format(used)}/{nf.format(capacity)}</span>
    </span>
  );
}

/** Filter multi-pilih DESIGN 12.5: tombol kecil yang jadi "Status · 2" saat aktif,
 *  isinya checkbox. Dipakai semua filter tabel Configured supaya tidak ada tujuh
 *  variasi dropdown yang ditulis tangan. Kotak cari muncul sendiri saat pilihan
 *  lebih dari SEARCH_MIN — jadi tiap filter panjang (OLT/zone/splitter/VLAN)
 *  tersaring tanpa logic pencarian ditulis ulang di halaman.
 */
const SEARCH_MIN = 8;

/** Keadaan pilihan filter (memuat, gagal, kosong sungguhan dibedakan):
 *  pilihan yang gagal dimuat tidak tampil sebagai belum ada pilihan.
 *  Dipakai MultiFilter dan pemilih OLT atau pengguna berbentuk select
 *  biasa supaya kalimat dan tombol Coba lagi-nya satu bentuk. */
/** Fokus ke elemen pertama yang terlihat dari selektor: beberapa
 *  halaman merender kontrol yang sama dua kali (cabang desktop dan
 *  mobile, tombol tambah judul dan baris sticky), dan memfokuskan
 *  salinan display:none tidak memindahkan fokus ke mana pun.
 *  Dipakai pemulihan fokus sesudah chip/baris/tombol yang terfokus
 *  lepas dari DOM (hapus filter, hapus baris, batal pilih). */
export function focusFirstVisible(selector: string) {
  const els = Array.from(document.querySelectorAll<HTMLElement>(selector));
  const visible = els.find((el) => el.offsetParent !== null) ?? els[0];
  visible?.focus();
}

export function FilterStateNote({ loading, error, onRetry, retryBusy, label }: {
  loading?: boolean;
  error?: string | null;
  onRetry?: () => void;
  /** Muat ulang pilihan sedang berjalan: Coba lagi berpola busy. */
  retryBusy?: boolean;
  /** Nama pilihan yang dimuat, untuk nama tombol Coba lagi. */
  label?: string;
}) {
  if (loading) return <p className="p-1 text-sm text-muted" role="status">Memuat pilihan…</p>;
  if (error) {
    return (
      <p className="flex flex-wrap items-center gap-2 p-1 text-sm text-down" role="alert">
        Pilihan gagal dimuat.
        {onRetry && (
          <Button size="sm" variant="quiet" aria-label={label ? `Coba lagi memuat pilihan ${label}` : "Coba lagi memuat pilihan"} onClick={onRetry} busy={retryBusy}>Coba lagi</Button>
        )}
      </p>
    );
  }
  return null;
}

export function MultiFilter({ label, options, value, onChange, loading, error, onRetry, retryBusy }: {
  label: string;
  options: { value: string; label: string }[];
  value: string[];
  onChange: (next: string[]) => void;
  /** Query opsi masih berjalan: daftar kosong berarti memuat, bukan kosong. */
  loading?: boolean;
  /** Query opsi gagal: tampilkan galat kecil dengan Coba lagi. */
  error?: string | null;
  onRetry?: () => void;
  retryBusy?: boolean;
}) {
  const [q, setQ] = useState("");
  const toggle = (v: string) =>
    onChange(value.includes(v) ? value.filter((x) => x !== v) : [...value, v]);
  const needle = q.trim().toLowerCase();
  const shown = needle ? options.filter((o) => o.label.toLowerCase().includes(needle)) : options;
  return (
    <Popover.Root onOpenChange={(o) => !o && setQ("")}>
      <Popover.Trigger asChild>
        {/* size md = 32px, sama dengan filterInput Settings — bukan sm 28px. */}
        {/* Jumlah terpilih ikut di nama aksesibel: aria-label polos
            menimpa teks terlihat "Status · 2", sehingga pembaca layar
            mendengar filter yang sama persis baik kosong maupun aktif. */}
        <Button size="md" aria-label={value.length ? `Filter ${label}, ${nf.format(value.length)} dipilih` : `Filter ${label}`}>
          {value.length ? `${label} · ${value.length}` : label}
          <CaretDown size={12} aria-hidden />
        </Button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          align="start"
          sideOffset={4}
          collisionPadding={8}
          aria-label={`Filter ${label}`}
          className="z-50 flex max-h-72 w-72 max-w-[calc(100vw-1rem)] flex-col rounded-md border bg-surface p-2 shadow-overlay data-[state=open]:animate-[fade-in_200ms_ease-out]"
        >
          {options.length > SEARCH_MIN && (
            <input
              className={`${input} mb-1`}
              placeholder="Cari…"
              aria-label={`Cari ${label}`}
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          )}
          {(loading || error) && options.length > 0 && (
            <FilterStateNote loading={loading} error={error} onRetry={onRetry} retryBusy={retryBusy} label={label} />
          )}
          {/* Daftar opsi bisa discroll sendiri; overscroll-contain menahan rambatan
              scroll ke halaman di belakang popover (aturan sentral index.css
              hanya menutup badan modal + popover-nya, bukan daftar di dalam). */}
          <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
            {(loading || error) && options.length === 0 ? (
              <FilterStateNote loading={loading} error={error} onRetry={onRetry} retryBusy={retryBusy} label={label} />
            ) : shown.length === 0 && (
              <p className="p-1 text-muted">{options.length === 0 ? "Belum ada pilihan" : "Tidak cocok"}</p>
            )}
            {shown.map((o) => (
              <label key={o.value} className="flex min-h-11 cursor-pointer items-center gap-2 rounded-sm px-1 py-1.5 transition-colors duration-150 ease-out motion-reduce:transition-none hover:bg-sunken">
                <input type="checkbox" checked={value.includes(o.value)} onChange={() => toggle(o.value)} className="size-5 shrink-0 accent-brand" />
                {/* Label panjang (nama profil + kecepatan) membungkus utuh,
                    bukan terpotong titik-titik di tengah kecepatan. */}
                <span className="min-w-0 leading-snug break-words">{o.label}</span>
              </label>
            ))}
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

/** Chip filter aktif (DESIGN 12.5): "Status: Offline ✕". Seluruh chip
 *  adalah tombol setinggi 44px: bentuk lama menaruh tombol X 44px
 *  dengan margin negatif di dalam chip 22px sehingga area sentuhnya
 *  meluber dan bertumpuk chip baris sebelah, sementara badan chip
 *  sendiri tidak bisa diklik. */
export function FilterChip({ label, onRemove }: { label: string; onRemove: () => void }) {
  /* Chip yang dihapus melepas dirinya dari DOM: tanpa pemindahan
     fokus, fokus keyboard jatuh ke body dan operator harus menab
     ulang dari awal halaman. Fokus pindah ke chip berikutnya (atau
     sebelumnya), dan bila chip terakhir yang dihapus, ke isian cari
     daftar itu. */
  const handleRemove = (e: React.MouseEvent<HTMLButtonElement>) => {
    const btn = e.currentTarget;
    const chips = Array.from(btn.parentElement?.querySelectorAll<HTMLButtonElement>("button") ?? []);
    const idx = chips.indexOf(btn);
    const next = chips[idx + 1] ?? chips[idx - 1];
    onRemove();
    requestAnimationFrame(() => {
      if (next && document.contains(next)) next.focus();
      else focusFirstVisible('main input[type="search"]');
    });
  };
  return (
    <button type="button" onClick={handleRemove} aria-label={`Hapus filter ${label}`}
            className="inline-flex min-h-11 items-center gap-1.5 rounded-sm border bg-sunken px-2.5 text-xs text-ink transition-colors duration-150 ease-out hover:bg-subtle motion-reduce:transition-none">
      {label}
      <X size={12} aria-hidden className="shrink-0 text-muted" />
    </button>
  );
}
