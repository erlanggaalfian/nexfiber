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
import { Children, Fragment, cloneElement, isValidElement, useEffect, useId, useState, type ReactElement, type ReactNode } from "react";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { retryRestoringFocus } from "../../data";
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
/** Isian modal identifier mono satu pola (putaran 241):
 *  field berfont mono untuk nilai teknis modal Detail ONU
 *  (PPPoE, VLAN, koordinat, port). Komposisi yang sama
 *  sebelumnya ditulis tangan empat belas kali di lima
 *  berkas modal sehingga isian teknis bisa kehilangan
 *  font mono-nya saat salah satu diubah. */
export const monoField = `${field} font-mono-num`;
/** Label isian satu pola (putaran 243): label 14px
 *  semibold di atas isian berjarak 6px untuk Field
 *  modal, Field crud, Authorize, dan Login. Sebelumnya
 *  kelas yang sama ditulis tangan enam kali sehingga
 *  jarak label ke isian bisa menyimpang antar form.
 *  Tinggal di ModalShell karena crud mengimpor dari
 *  sini, bukan sebaliknya. */
export const fieldLabel = "mb-1.5 block text-sm font-semibold text-ink";
/** Pesan galat isian satu pola (putaran 243): teks
 *  galat 12px di bawah isian berjarak 6px untuk Field
 *  modal, Field crud, kartu TR-069, dan Login.
 *  Sebelumnya kelas yang sama ditulis tangan tujuh
 *  kali. */
export const fieldError = "mt-1.5 block text-xs text-down";
/** Petunjuk isian satu pola (putaran 244): teks petunjuk
 *  12px di bawah isian berjarak 6px, pasangan fieldError
 *  untuk Field crud, Authorize, Speed Profile, Login, dan
 *  baris sunting TR-069. Sebelumnya kelas yang sama ditulis
 *  tangan tujuh kali sehingga jarak petunjuk ke isian bisa
 *  menyimpang dari jarak galatnya. */
export const fieldHint = "mt-1.5 block text-xs text-muted";

/** Kotak catatan acuan (`.help-block` di dalam panel): kartu `surface` di atas badan `sunken`. */
export function Help({ children, warn }: { children: ReactNode; warn?: boolean }) {
  const Icon = warn ? Warning : Info;
  return (
    <p className={`flex items-start gap-1.5 text-xs ${warn ? "text-warn" : "text-muted"}`}>
      {/* Ikon 14 setoken ikon catatan status text-xs lain
          (JobTrace): 13 lama satu-satunya ikon catatan di
          luar keluarga 14. */}
      <Icon size={14} aria-hidden className="mt-0.5 shrink-0" />
      <span className="min-w-0">{children}</span>
    </p>
  );
}

/** Panel catatan penuh lebar (acuan `.attached-vlans-help`): latar sunken tanpa
 *  border sendiri (de-boxing §6 — sudah berada di dalam modal berborder). */
export function HelpPanel({ children }: { children: ReactNode }) {
  return (
    <div className="mt-2.5 space-y-1 rounded-sm bg-subtle px-3.5 py-2.5">{children}</div>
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
/** Suntikan id + aria-* ke kontrol pertama anak Field/Row, satu
 *  sumber untuk Field settings (crud) dan Row modal ini: kontrol
 *  pertama menerima id label, aria-invalid/required, dan
 *  aria-describedby gabungan (petunjuk kontrol sendiri, petunjuk
 *  Field/Row, galat) supaya tidak ada petunjuk yang terputus saat
 *  suntikan menimpa prop anak. Anak DOM menerima atribut aria-*
 *  langsung; anak komponen (Select/Radios/VlanMulti/PasswordInput)
 *  menerima prop aria* yang diteruskannya ke kontrol/grupnya.
 *  Fragmen, larik, dan pembungkus DOM (label/div/span) ditembus
 *  sampai kontrol DOM pertama (putaran 335: checkbox Authorize di
 *  dalam label pembungkusnya lama tidak menerima suntikan, jadi
 *  htmlFor Field menggantung dan hint/galatnya tidak terhubung);
 *  komponen di dalam pembungkus tidak disuntik karena belum tentu
 *  kontrol form, dan anak non-kontrol (teks statis) dibiarkan
 *  apa adanya. */
export function injectFieldAria(children: ReactNode, opts: {
  id: string; label: string; error?: string; errorId: string;
  /** Id petunjuk yang benar-benar dirender pemanggil. */
  hintId?: string; required?: boolean;
}): { node: ReactNode; controlId: string } {
  const { id, label, error, errorId, hintId, required } = opts;
  let injected = false;
  /* Id efektif kontrol pertama: kontrol ber-id eksplisit
     mempertahankan id-nya, jadi htmlFor label harus menunjuk
     id itu, bukan id suntikan yang tidak pernah masuk DOM.
     htmlFor menggantung lama membuat klik label tidak
     memfokuskan isian dan asosiasi programatiknya putus
     (putaran 285). */
  let controlId = id;
  const inject = (node: ReactNode, nested = false): ReactNode => {
    if (injected || !isValidElement(node)) return node;
    if (node.type === Fragment) {
      const frag = node as ReactElement<{ children?: ReactNode }>;
      return cloneElement(frag, {}, Children.map(frag.props.children, (child) => inject(child, nested)));
    }
    if (typeof node.type === "string" && ["input", "select", "textarea"].includes(node.type)) {
      injected = true;
      const el = node as ReactElement<{ id?: string; "aria-invalid"?: boolean; "aria-describedby"?: string; "aria-required"?: boolean }>;
      const describedBy = [el.props["aria-describedby"], hintId, error ? errorId : undefined].filter(Boolean).join(" ") || undefined;
      controlId = el.props.id ?? id;
      return cloneElement(el, {
        id: controlId,
        ...(error ? { "aria-invalid": true } : {}),
        ...(required ? { "aria-required": true } : {}),
        ...(describedBy ? { "aria-describedby": describedBy } : {}),
      });
    }
    if (typeof node.type === "function" && !nested) {
      injected = true;
      const el = node as ReactElement<Record<string, unknown>>;
      const describedBy = [(el.props.ariaDescribedBy as string | undefined), hintId, error ? errorId : undefined].filter(Boolean).join(" ") || undefined;
      controlId = (el.props.id as string | undefined) ?? id;
      return cloneElement(el, {
        id: controlId,
        /* Nama grup komponen (Radios) datang dari label Field/Row:
           tanpa ini grup radio tidak bernama dan label htmlFor
           hanya menunjuk radio pertama. */
        ariaLabel: (el.props.ariaLabel as string | undefined) ?? label,
        ...(error ? { ariaInvalid: true } : {}),
        ...(required ? { ariaRequired: true } : {}),
        ...(describedBy ? { ariaDescribedBy: describedBy } : {}),
      } as Record<string, unknown>);
    }
    if (typeof node.type === "string") {
      const el = node as ReactElement<{ children?: ReactNode }>;
      if (el.props.children !== undefined) {
        return cloneElement(el, {}, Children.map(el.props.children, (child) => inject(child, true)));
      }
    }
    return node;
  };
  return { node: Children.map(children, (child) => inject(child)), controlId };
}

export function Row({ label, children, hint, error, required }: { label: string; children: ReactNode; hint?: ReactNode; error?: string; required?: boolean }) {
  const id = useId();
  const errorId = useId();
  const hintId = useId();
  /* Petunjuk Row terhubung ke kontrolnya seperti petunjuk Field
     (putaran 205): petunjuk lepas lama (mis. sebab port splitter
     mati, syarat password WiFi) hanya tampil visual, pembaca
     layar yang memfokuskan kontrolnya tidak mendengarnya. Galat
     menggantikan petunjuk pada render, jadi id petunjuk hanya
     masuk aria-describedby selagi petunjuk itu tampil. Wajib
     ditandai `*` visual saja (DESIGN §16), aria-required yang
     berbicara ke pembaca layar. */
  const { node: control, controlId } = injectFieldAria(children, {
    id, label, error, errorId, required,
    hintId: hint && !error ? hintId : undefined,
  });
  return (
    <div className="mb-3.5" data-field-invalid={error ? "true" : undefined}>
      <label htmlFor={controlId} className={fieldLabel}>
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </label>
      <div className="min-w-0">
        {control}
        {/* Galat isian tampil di bawah kontrolnya, pola yang sama dengan
            Field settings: Simpan tidak lagi mati tanpa penjelasan.
            Galat terhubung ke kontrol lewat aria-describedby supaya
            pembaca layar menyebut alasan isian tidak sah, dan
            role alert mengumumkannya saat muncul seperti Field,
            PasswordField, dan ERow TR-069 (putaran 368: Row adalah
            satu-satunya keluarga galat isian tanpa pengumuman itu). */}
        {error
          ? <span id={errorId} className={fieldError} role="alert">{error}</span>
          : hint && <div id={hintId} className="mt-1.5">{typeof hint === "string" ? <Help>{hint}</Help> : hint}</div>}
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
               className={`flex min-h-11 cursor-pointer items-center gap-2.5 rounded-md border px-3.5 text-sm transition-colors duration-[var(--motion-hover)] ease-out motion-reduce:transition-none lg:min-h-[42px] has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-1 has-[:focus-visible]:outline-fiber ${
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

/** Password: hanya di state lokal pemanggil, tombol mata untuk melihat sementara.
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
      {/* spellCheck/autoCorrect mati: saat mata membuka kata
          sandi menjadi teks, garis ejaan dan koreksi otomatis
          ponsel tidak boleh mengotori password atau community
          yang diketik (putaran 160). */}
      <input className={`${icon ? field.replace("pl-3.5", "pl-10") : field} pr-11`} type={shown ? "text" : "password"} value={value}
             autoComplete={autoComplete} spellCheck={false} autoCapitalize="none" autoCorrect="off"
             placeholder={placeholder} aria-label={ariaLabel ? undefined : label} id={id} name={name}
             aria-invalid={ariaInvalid || undefined} aria-describedby={ariaDescribedBy}
             aria-required={ariaRequired || undefined} disabled={disabled}
             onChange={(e) => onChange(e.target.value)} />
      {/* Target sentuh 44px di ponsel (DESIGN §9) setinggi isian
          44px; di desktop tingginya 40px di dalam isian 42px
          supaya cincin fokusnya tidak meluber melewati bingkai
          isian (putaran 443: tombol 44px beradius 0 lama membuat
          outline fokus persegi menembus sudut membulat isian di
          /password desktop dan mobile). Bentuknya mengikuti
          tombol mata PPPoE di shared.tsx: rounded-sm, latar
          hover sunken, dan umpan tekan scale, bukan hover
          opasitas persegi tanpa latar. */}
      {/* Nama aksesibel dan tooltip di tombolnya sendiri, pola yang sama
          dengan tombol mata PPPoE di shared.tsx: span sr-only di dalam
          tombol terbaca terpotong tanpa title oleh probe dan hover di
          ikon tidak memunculkan keterangan apa pun. */}
      <button type="button" onClick={() => setShown(!shown)} aria-pressed={shown} disabled={disabled}
              aria-label={shown ? `Hide ${name_}` : `Show ${name_}`}
              title={shown ? "Hide" : "Show"}
              className="absolute right-0.5 top-1/2 flex size-11 -translate-y-1/2 items-center justify-center rounded-sm text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-sunken active:scale-[0.98] disabled:cursor-not-allowed disabled:text-muted disabled:hover:bg-transparent lg:h-10">
        {shown ? <EyeSlash size={16} aria-hidden /> : <Eye size={16} aria-hidden />}
      </button>
    </span>
  );
}

/** Isian password berlabel untuk halaman auth dan ganti password:
 *  label terlihat terhubung htmlFor, petunjuk dan galat terhubung
 *  aria-describedby, galat menandai aria-invalid. Satu pembungkus ini
 *  dipakai Login, Setup, dan form ganti password supaya kaitan
 *  aksesibilitasnya tidak berbeda antar halaman. */
export function PasswordField({ label, hint, hintTone = "muted", error, value, onChange, autoComplete, placeholder, minLength, required = true, icon, id: idProp, describedBy: describedByProp }: {
  label: string; hint?: string; error?: string; value: string; onChange: (v: string) => void;
  /** Keterangan tambahan di luar komponen (meter kekuatan kata
   *  sandi baru) yang ikut terhubung aria-describedby ke isiannya,
   *  digabung dengan petunjuk dan galat komponen ini. */
  describedBy?: string;
  /** Nada petunjuk: "up" untuk keadaan positif terkonfirmasi
   *  (password ulangi sudah sama), setoken penanda Tersimpan. */
  hintTone?: "muted" | "up";
  autoComplete: string; placeholder?: string; minLength?: number; required?: boolean; icon?: ReactNode;
  /** Id tetap dari pemanggil supaya form auth bisa memindahkan fokus
   *  ke isian yang galat sesudah kirim. */
  id?: string;
}) {
  const autoId = useId();
  const id = idProp ?? autoId;
  /* Galat menggantikan petunjuk, pola Row di berkas ini: petunjuk
     "Retype the same new password" tampil persis di atas galat
     ketidakcocokannya (putaran 431). */
  const hintId = hint && !error ? `${id}-hint` : undefined;
  const errorId = error ? `${id}-error` : undefined;
  const describedBy = [hintId, describedByProp, errorId].filter(Boolean).join(" ") || undefined;
  return (
    <div className="mb-3.5" data-field-invalid={error ? "true" : undefined}>
      <label htmlFor={id} className={fieldLabel}>
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </label>
      <PasswordInput id={id} label={label} ariaLabel={label} value={value} onChange={onChange}
                     autoComplete={autoComplete} placeholder={placeholder} icon={icon}
                     ariaInvalid={Boolean(error)} ariaDescribedBy={describedBy}
                     ariaRequired={required} />
      {hint && !error && <span id={hintId} className={`mt-1.5 block text-xs ${hintTone === "up" ? "text-up" : "text-muted"}`}>{hint}</span>}
      {error && <span id={errorId} className={fieldError} role="alert">{error}</span>}
      {minLength !== undefined && value.length > 0 && value.length < minLength && (
        <span className={fieldError}>Minimum {minLength} characters.</span>
      )}
    </div>
  );
}

/** Multiselect VLAN: kotak cari + "Pilih semua" + daftar checkbox (acuan: VLANs / Allowed VLANs).
 *  Opsi ditulis "ID - Nama", kecuali nama bawaan "VLAN{id}" yang cukup
 *  tampil sekali (bukan "15 - VLAN15"); VLAN management sudah disaring
 *  di `serviceVlanOptions`. */
/** Keadaan query pilihan async modal ONU (pola OptionsState
 *  putaran 124): memuat bukan kosong, dan galat stale atau
 *  kosong palsu tidak boleh tampil sebelum data tiba
 *  (putaran 125). */
export type OptionsState = {
  isPending: boolean;
  error?: string | null;
  isFetching?: boolean;
  onRetry?: () => void;
};

export function VlanMulti(
  { options, value, onChange, label, autoFocus, id, loading, ariaRequired, ariaInvalid, ariaDescribedBy, staleRemovable, truncated, unverified }:
  {
    /** `blockedReason` = opsi tampil tetapi tidak bisa dipilih
     *  (mis. VLAN tanpa port uplink, putaran 280): checkbox mati
     *  dan sebabnya tertulis di barisnya, bukan opsi hilang
     *  diam-diam. Nilai yang sudah terpilih tidak pernah
     *  terhalang: pemanggil hanya menandai penambahan baru. */
    options: { number: number; name: string; blockedReason?: string }[];
    value: number[];
    onChange: (next: number[]) => void;
    label: string;
    autoFocus?: boolean;
    id?: string;
    /** Pilihan masih dimuat: daftar kosong berarti memuat. */
    loading?: boolean;
    ariaRequired?: boolean;
    ariaInvalid?: boolean;
    ariaDescribedBy?: string;
    /** Nilai terpilih di luar daftar opsi tampil sebagai baris
     *  tercentang berlabel "(saved, no longer available)" yang
     *  bisa dilepas: tanpa baris itu nilai basi tidak terlihat
     *  dan tidak bisa di-uncheck, lalu ikut terkirim dan
     *  ditolak backend (putaran 271). Modal attached VLANs
     *  tidak memakainya: VLAN tersembunyinya memang wajib
     *  dipertahankan apa adanya. */
    staleRemovable?: boolean;
    /** Daftar opsi bukan seluruh VLAN (terpotong plafon
        master atau VLAN management disaring keluar oleh
        pemanggil): pencarian hanya menyaring opsi termuat,
        jadi teks kosongnya tidak boleh memvonis tidak ada
        yang cocok di server (putaran 303, pola MultiFilter
        putaran 302). */
    truncated?: boolean;
    /** Daftar opsi belum terverifikasi (muatan gagal atau
        galat tanpa data): nilai tersimpan di luar opsi tidak
        boleh divonis hilang dan daftar kosong tidak boleh
        divonis tidak ada VLAN; baris basi tetap bisa dilepas
        dengan label belum terverifikasi (putaran 313, pola
        optionsLoaded modal Lokasi putaran 303). */
    unverified?: boolean;
  },
) {
  const [q, setQ] = useState("");
  const needle = q.trim().toLowerCase();
  const stale: { number: number; name: string; blockedReason?: string }[] = staleRemovable && !loading
    ? value.filter((n) => !options.some((o) => o.number === n))
      .map((n) => ({ number: n, name: unverified ? "(saved, not verified yet)" : "(saved, no longer available)" }))
    : [];
  const allOptions = [...options, ...stale];
  const shown = needle
    ? allOptions.filter((o) => `${o.number} - ${o.name}`.toLowerCase().includes(needle))
    : allOptions;
  /* Pilih semua hanya menyentuh opsi yang bisa dipilih: opsi
     terhalang (blockedReason) tidak ikut terpilih diam-diam
     lalu ditolak backend (putaran 280). */
  const selectableShown = shown.filter((o) => o.blockedReason === undefined);
  const allShown = selectableShown.length > 0 && selectableShown.every((o) => value.includes(o.number));
  const toggle = (n: number) =>
    onChange(value.includes(n) ? value.filter((x) => x !== n) : [...value, n].sort((a, b) => a - b));
  return (
    /* De-boxing §6 (Tahap 2): tanpa border sendiri di dalam modal berborder.
       Pemisah lewat latar sunken tipis saja; garis `border-b`/`border-t` di
       dalam (kepala cari, ringkasan) dipertahankan sebagai satu-satunya garis. */
    <div role="group" aria-label={label} aria-required={ariaRequired || undefined}
         aria-invalid={ariaInvalid || undefined} aria-describedby={ariaDescribedBy}
         className="rounded-md bg-sunken/20">
      <div className="flex items-center gap-2 border-b p-3">
        <input className={field} placeholder="Search VLANs…" value={q} aria-label={`Search VLANs…: Search ${label}`} id={id} disabled={loading} autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" enterKeyHint="search"
               autoFocus={autoFocus && shouldAutoFocus()} onChange={(e) => setQ(e.target.value)}
               /* Enter saat mencari tidak men-submit Save
                  modal (putaran 283). */
               onKeyDown={(e) => { if (e.key === "Enter") e.preventDefault(); }} />
        {/* Setinggi isian cari di baris yang sama (md 42px):
            sm 40px lama beda 2px dari field di sebelahnya
            (putaran 125). */}
        <Button size="md" variant="quiet" className="shrink-0" disabled={loading || selectableShown.length === 0}
                onClick={() => onChange(allShown
                  ? value.filter((v) => !selectableShown.some((o) => o.number === v))
                  : [...new Set([...value, ...selectableShown.map((o) => o.number)])].sort((a, b) => a - b))}>
          {allShown ? "Clear" : "Select All"}
        </Button>
      </div>
      {truncated && !loading && (
        /* Nota terpotong tampil juga sesudah termuat (pola
           MultiFilter putaran 302): tanpa nota ini daftar
           sebagian mengaku memuat semua VLAN. */
        <p className="px-3 pt-2 text-xs text-muted" role="status">Only the loaded VLANs are shown.</p>
      )}
      {/* Daftar pilihan bernafas setoken daftar pilihan lain
          (gap-2, bantalan 12px): gap-1/p-2 lama menempelkan
          baris sentuh 44px berjarak 4px (putaran 285). */}
      <div className="flex max-h-64 flex-col gap-2 overflow-y-auto p-3">
        {shown.length === 0 && (
          <p className="p-1.5 text-xs text-muted" role={loading ? "status" : undefined}>
            {loading ? "Loading VLANs…"
              : unverified && allOptions.length === 0
                ? "VLAN options could not be verified yet."
                : allOptions.length === 0
                ? truncated ? "No VLANs among the loaded options." : "No VLANs yet"
                : truncated || unverified ? "No matches among the loaded options." : "No matches"}
          </p>
        )}
        {shown.map((o) => (
          /* Kotak centang size-5 (20px, DESIGN §8) setoken
             MultiFilter/CheckField: size-4 lama satu-satunya
             keluarga centang berlabel sama yang glifnya lebih
             kecil (putaran 177). Radio Radios di atas tetap
             size-4, keluarga radio pill 16px. */
          /* Opsi terhalang yang sudah tercentang (egress berubah
             sesudah refetch) tetap bisa dilepas: checkbox mati
             total akan mengunci operator di keadaan yang Save-nya
             tertahan tanpa jalan keluar (putaran 280). */
          <label key={o.number} className={`flex min-h-11 items-center gap-2.5 rounded-sm px-2 py-1.5 text-sm transition-colors duration-[var(--motion-hover)] ease-out motion-reduce:transition-none ${o.blockedReason === undefined || value.includes(o.number) ? "cursor-pointer hover:bg-sunken" : "cursor-not-allowed"}`}>
            <input type="checkbox" className="size-5 shrink-0 accent-brand" checked={value.includes(o.number)} disabled={o.blockedReason !== undefined && !value.includes(o.number)} onChange={() => toggle(o.number)} />
            <span className={`min-w-0 break-words ${o.blockedReason === undefined ? "" : "text-muted"}`}>{o.name === `VLAN${o.number}`
              ? <span className="font-mono-num text-xs">{o.name}</span>
              : <><span className="font-mono-num text-xs">{o.number}</span> - {o.name}</>}
              {o.blockedReason !== undefined && <span> · {o.blockedReason}</span>}</span>
          </label>
        ))}
      </div>
      {value.length > 0 && (
        <p className="border-t px-2.5 py-2 text-xs text-muted">Selected: <span className="font-mono-num">{value.join(", ")}</span></p>
      )}
    </div>
  );
}

/** Select sederhana dengan opsi placeholder di urutan pertama (nilai kosong).
 *  `mono` = nilai yang ditampilkan bersifat teknis (VLAN ID, PON, nomor port):
 *  memakai `.font-mono-num` (audit §4.2). */
export function Select(
  { value, onChange, placeholder, children, label, autoFocus, id, mono, disabled, ariaRequired, ariaInvalid, ariaDescribedBy }:
  { value: string; onChange: (v: string) => void; placeholder?: string; children: ReactNode; label?: string; autoFocus?: boolean; id?: string; mono?: boolean; disabled?: boolean; ariaRequired?: boolean; ariaInvalid?: boolean; ariaDescribedBy?: string },
) {
  /* Chevron digambar aturan select terpusat di index.css, sama dengan
     select native di settings dan filter; tidak ada ikon sendiri di
     sini supaya dua gaya chevron tidak hidup berdampingan lagi. */
  return (
    <select className={`${selectCls} ${mono && value ? "font-mono-num" : ""}`} value={value} aria-label={label} id={id} disabled={disabled}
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
  "fixed inset-0 z-40 bg-black/40 backdrop-blur-[3px] data-[state=open]:animate-[fade-in_var(--motion-hover)_ease-out] data-[state=closed]:animate-[dialog-fade-out_var(--motion-hover)_ease-in] motion-reduce:animate-none";
/* Overlay guard buang perubahan: dialog kedua di atas dialog induk.
 * Tanpa blur tambahan dan gelap yang sama, supaya latar tidak digelapkan
 * dua kali; z-index eksplisit di atas panel induk. */
const OVERLAY_GUARD =
  "fixed inset-0 z-[60] bg-black/40 data-[state=open]:animate-[fade-in_var(--motion-hover)_ease-out] data-[state=closed]:animate-[dialog-fade-out_var(--motion-hover)_ease-in] motion-reduce:animate-none";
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
  "top-1/2 left-1/2 max-h-[92dvh] w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 rounded-xl data-[state=open]:animate-[dialog-zoom-in_var(--motion-panel)_ease-out] data-[state=closed]:animate-[dialog-zoom-out_var(--motion-hover)_ease-in] motion-reduce:animate-none";
/* TIDAK ADA lagi varian drawer/samping (permintaan user 2026-10-28: semua
 * pop up — Settings maupun edit — di tengah, seragam dengan modal ONU dan
 * dialog konfirmasi. Varian drawer kanan 480px dihapus supaya tidak ada
 * halaman yang bisa kembali ke posisi samping diam-diam. */

/* Penanda dialog pengganti untuk pemulihan fokus ModalFrame di
   bawah: jumlah rangka dialog yang sedang terpasang dan elemen
   pemulih dialog non-guard terakhir yang dibuka dari halaman. */
let mountedModalFrames = 0;
let lastModalRestoreEl: HTMLElement | null = null;

export function ModalFrame({ width = "max-w-[600px]", title, icon, subtitle, onClose, onSubmit, onEdit, footer, busy, guard, children }: {
  /** Kelas `max-w-*` dialog tengah. */
  width?: string;
  /** Isian di badan dialog berubah: shell pemakai memakainya untuk
   *  membersihkan galat server basi (putaran 129). */
  onEdit?: () => void;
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
     fokus dibiarkan di body).
     Dialog non-guard yang terpasang selagi dialog lain masih
     terpasang adalah dialog pengganti, bukan dialog baru dari
     halaman: dialog status job menggantikan modal konfirmasi aksi
     ONU, dan saat render pertamanya elemen terfokus adalah tombol
     kirim modal lama yang akan lepas (atau body, karena tombol
     sibuknya nonaktif), jadi mencatatnya membuat fokus jatuh ke
     body sesudah dialog job ditutup (terbukti live desktop dan
     mobile putaran 498 pada Detail ONU LOS dengan respons aksi
     diganti di browser uji, tanpa mengubah data server:
     activeElement BODY sesudah Close). Dialog pengganti mewarisi
     elemen pemulih dialog sebelumnya; dialog guard di atas dialog
     induk tetap mencatat elemen terfokus di dialog induknya,
     karena menutup guard harus kembali ke dialog induk, bukan ke
     pemicu halaman. */
  const [restoreEl] = useState<HTMLElement | null>(() => {
    if (typeof document === "undefined") return null;
    if (!guard && mountedModalFrames > 0) return lastModalRestoreEl;
    const active = document.activeElement instanceof HTMLElement && document.activeElement !== document.body
      ? document.activeElement : null;
    if (!guard) lastModalRestoreEl = active;
    return active;
  });
  useEffect(() => {
    mountedModalFrames += 1;
    return () => {
      mountedModalFrames -= 1;
      if (restoreEl && document.contains(restoreEl)) restoreEl.focus();
    };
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
            {typeof title === "string" ? `Dialog ${title}.` : "Nexfiber application dialog."}
          </Dialog.Description>
          <div className="flex items-start justify-between gap-3 border-b border-subtle px-6 py-5">
            {branded ? (
              <div className="flex min-w-0 items-start gap-2.5">
                {icon && <IconTile icon={icon} size="sm" />}
                <div className="min-w-0">
                  <Dialog.Title className="min-w-0 text-lg font-semibold break-words text-primary">{title}</Dialog.Title>
                  {/* mt-1 setoken judul ke deskripsi bersama
                      (PageTitle, SectionHeader, TabHead): rata
                      0px lama menempelkan subjudul ke judul
                      dialog (putaran 180). */}
                  {subtitle && <div className="mt-1 min-w-0 text-xs break-words text-muted">{subtitle}</div>}
                </div>
              </div>
            ) : (
              <div className="min-w-0">
                <Dialog.Title className="min-w-0 text-lg font-semibold break-words text-primary">{title}</Dialog.Title>
              </div>
            )}
            <Dialog.Close
              disabled={busy}
              className="-mr-1 flex size-11 shrink-0 items-center justify-center rounded-sm text-muted transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle hover:text-primary active:scale-[0.98] disabled:cursor-not-allowed disabled:text-muted disabled:hover:bg-transparent disabled:hover:text-muted"
              aria-label="Close"
            >
              <X size={16} aria-hidden />
            </Dialog.Close>
          </div>
          {/* noValidate: validasi bawaan browser (tooltip bahasa browser
              untuk min/max/required) menghalangi pesan galat aplikasi
              berbahasa Indonesia di bawah isian; semua form di shell ini
              memvalidasi sendiri (zod/manual) dan menampilkan galatnya. */}
          {/* Enter di isian menembak submit form walau tombol
              aksi nonaktif/sibuk: selagi busy kiriman kedua
              tidak boleh jalan (job ganda, galat 409
              menimpa jejak job pertama) (putaran 281). */}
          <form
            noValidate
            onSubmit={(e) => { e.preventDefault(); if (!busy) onSubmit?.(); }}
            onChangeCapture={onEdit}
            className="flex min-h-0 flex-1 flex-col"
          >
            {/* Badan lebih teredam dari header+footer supaya form menonjol. */}
            {/* Isian badan mati selagi sibuk (putaran 287):
                ketikan perbaikan selama simpan berjalan lama
                dibuang diam-diam oleh onSuccess yang menutup
                drawer, seolah perbaikan itu ikut tersimpan.
                Satu fieldset di rangka bersama menonaktifkan
                isian dan tombol badan selama busy. */}
            <div className="min-h-0 flex-1 overflow-y-auto bg-surface px-6 py-5">
              {/* aria-busy (putaran 330, pola select retensi
                  Graph Data putaran 328): isian mati selagi
                  simpan berjalan terbaca terkunci permanen
                  tanpa penanda sibuknya; tombol Simpan memang
                  ber-spinner, tetapi fokus keyboard yang
                  berhenti di isian mati tidak mendengar sebabnya. */}
              <fieldset disabled={busy} aria-busy={busy || undefined} className="m-0 min-w-0 border-0 p-0">{children}</fieldset>
            </div>
            {/* HP: footer jadi kolom tombol penuh lebar (target sentuh 48px dari
                Button) supaya aksi tidak berdesakan di kanan sheet.
                Selektor keturunan (bukan anak langsung): tombol `extra`
                ModalShell dibungkus <span>, jadi [&>button] dulu melewatkannya
                dan tombol itu tidak penuh lebar di HP. */}
            {/* gap-2 setoken deret tombol bersama (cardActions,
                Pagination, PillTabs): gap-2.5 lama membuat
                tombol footer 2px lebih renggang dari deret
                tombol lain, dan di mobile kolom tombol penuh
                berjarak 10px bukan 8px (putaran 180). */}
            <div className="flex flex-wrap items-center justify-end gap-2 border-t border-subtle bg-surface px-6 py-4 max-md:flex-col max-md:items-stretch max-md:[&_button]:w-full">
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
    <ConfirmShell title="Discard changes?" body="Unsaved changes will be lost."
                  action="Discard changes" danger guard
                  onConfirm={onClose} onClose={() => setDiscard(false)} />
  ) : null;
  return { requestClose, discardDialog };
}

/** Galat query dukungan (actions/config-options) yang diteruskan
 *  OnuActionModals ke modal pemakainya: satu tipe bersama supaya
 *  setiap modal meneruskannya ke ModalShell dengan nama yang sama
 *  (putaran 257). ModalShell memblokir kirim dan menampilkan galat
 *  + Coba lagi di footer selagi form dan isiannya tetap utuh. */
export type SupportErrProps = {
  supportError?: string | null;
  /* Promise retry dikembalikan pemanggil supaya pemulihan
     fokus Try Again footer bisa menunggu selesainya
     (putaran 522). */
  onRetrySupport?: () => Promise<unknown> | unknown;
  supportRetryBusy?: boolean;
  /** Aksi terhalang keadaan (mis. OLT nonaktif, putaran 282):
   *  tombol aksi mati dan sebabnya tampil apa adanya di kaki
   *  dialog, bukan awalan "Not supported yet" milik dukungan
   *  vendor. */
  blockedReason?: string | null;
};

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
  /* Promise retry dikembalikan pemanggil supaya pemulihan
     fokus Try Again footer bisa menunggu selesainya
     (putaran 522). */
  onRetrySupport?: () => Promise<unknown> | unknown;
  /** Query dukungan sedang di-refresh: Coba lagi berpola busy. */
  supportRetryBusy?: boolean;
  /** Aksi terhalang keadaan (mis. OLT nonaktif, putaran 282):
   *  kirim terblokir dan sebabnya tampil apa adanya. */
  blockedReason?: string | null;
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
  title, icon, subtitle, onClose, onSubmit, action = "Save", busy, error, supported = true, note,
  supportError, onRetrySupport, supportRetryBusy, blockedReason,
  danger, warn, wide, disabled, disabledReason, closeLabel = "Cancel", busyLabel = "Saving…", dirty, extra, children,
}: ShellProps) {
  const unsupported = supported === false;
  const supportLoading = supported === null;
  const supportBlocked = unsupported || supportLoading || !!supportError || !!blockedReason;
  /* Tombol aksi mati tidak boleh diam (pola DrawerShell putaran 68,
     kini disamakan ke modal ONU): sebab eksplisit dari pemanggil
     menang, sesudah itu keadaan bersih dinyatakan apa adanya. Sebab
     dukungan (memuat/belum didukung/galat) sudah dinyatakan di badan
     dialog, jadi catatan kaki tidak mengulanginya. */
  const footerReason = !busy && !supportBlocked && disabled
    ? disabledReason ?? (dirty === false ? "No changes to save yet." : undefined)
    : undefined;
  const { requestClose: guardClose, discardDialog } = useDiscardGuard(dirty, onClose);
  // Selagi busy, Batal, silang, Esc, dan klik overlay tidak menutup
  // modal (ModalFrame menahan jalur Radix lewat prop busy).
  const requestClose = () => { if (!busy) guardClose(); };
  /* Galat server modal aksi ONU (err di OnuActionModals) dibersihkan
     begitu isian berubah: galat lama di kaki modal terbaca sebagai
     penilaian atas nilai yang baru diketik (pola putaran 125-128 di
     drawer settings; modal ONU belum tersapu karena err-nya hidup di
     induk, bukan di modal). Penanda dibuang lagi saat kirim supaya
     galat yang sama persis dari percobaan baru tetap tampil
     (putaran 129). */
  const [errorDismissed, setErrorDismissed] = useState(false);
  const visibleError = error && !errorDismissed ? error : null;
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
      onEdit={() => { if (error) setErrorDismissed(true); }}
      /* Tombol aksi mati (busy, dukungan terhalang, atau
         disabled pemanggil) juga menahan submit form:
         Enter di isian lama melewati tombol mati itu dan
         mengirim nilai yang gerbangnya sudah ditolak
         (putaran 281). */
      onSubmit={supportBlocked || busy || disabled ? undefined : () => { setErrorDismissed(false); onSubmit?.(); }}
      footer={
        <>
          {/* Umpan balik server dan dukungan hidup di footer yang
              selalu terlihat, bukan di dasar badan yang bisa
              digulir: operator yang menekan Simpan selagi badan
              tergulir ke atas tidak melihat galat di ujung bawah
              isi sama sekali (putaran 124). */}
          {visibleError && <p className="w-full text-left text-xs text-down" role="alert">{visibleError}</p>}
          {supportLoading && !supportError && (
            <p className="w-full text-left text-xs text-muted" role="status">
              Loading action data from the server…
            </p>
          )}
          {/* gap-x-3 gap-y-2 setoken pasangan teks + tombol
              banner (putaran 232-233): gap-3 rata lama membuat
              tombol yang turun baris berjarak 12px dari pesan
              galat footer dialog ini. */}
          {supportError && (
            <span className="flex w-full flex-wrap items-center gap-x-3 gap-y-2 text-left">
              <span className="text-xs text-down" role="alert">{supportError}</span>
              {onRetrySupport && (
                /* Try Again yang berhasil melepas galat footer ini
                   bersama tombol yang terfokus, jadi fokus jatuh
                   ke body tepat saat data aksi pulih di dialog
                   yang masih terbuka; helper bersama
                   memindahkannya ke kontrol aktif pertama dialog
                   hanya bila fokus sungguh sudah di body
                   (putaran 522). */
                <Button size="sm" variant="secondary" aria-label="Try Again to load action data" onClick={(e) => void retryRestoringFocus(onRetrySupport, e.currentTarget.closest('[role="dialog"]'))} busy={supportRetryBusy}>Try Again</Button>
              )}
            </span>
          )}
          {unsupported && (
            <p className="w-full text-left text-xs text-warn" role="status">
              Not supported yet{note ? `: ${note}` : ""}
            </p>
          )}
          {blockedReason && (
            <p className="w-full text-left text-xs text-warn" role="status">
              {blockedReason}
            </p>
          )}
          {/* Mobile (<768px): footer jadi kolom, jadi urutan visual harus
              aksi utama, batal, lalu aksi destruktif — DOM-nya batal dulu,
              maka tombol diberi order mobile (order-1 utama, order-2 batal,
              order-3 extra destruktif). Desktop tidak berubah: extra tetap
              di kiri lewat mr-auto. */}
          {/* Dialog baca-saja (tanpa onSubmit): extra memuat aksi
              utamanya (Salin skrip, salin password sementara),
              jadi extra naik order-1 di atas Tutup; order-3 hanya
              untuk extra destruktif di samping form (putaran 163). */}
          {extra && <span className={`mr-auto max-md:w-full max-md:[&_button]:w-full ${onSubmit ? "max-md:order-3" : "max-md:order-1"}`}>{extra}</span>}
          {/* Dialog baca-saja: menutup bukan CTA, jadi tombol tutup
              sekunder dan tidak ada tombol solid yang bersaing. */}
          {!onSubmit && <Button size="md" variant="secondary" onClick={requestClose} disabled={busy} className="max-md:order-2">{closeLabel}</Button>}
          {onSubmit && (
            <>
              {footerReason && (
                <span id="modal-disabled-reason" className="mr-auto text-xs text-muted max-md:mb-1 max-md:text-center md:min-w-0 md:flex-1">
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
  action = "Save", busyLabel = "Saving…", closeLabel = "Cancel", children, submitDescribedBy,
}: {
  title: ReactNode; icon?: ReactNode; subtitle?: ReactNode; onClose: () => void; onSubmit: () => void;
  busy?: boolean; error?: string | null; disabled?: boolean; dirty?: boolean;
  /** Alasan Simpan mati selain belum-berubah (mis. pilihan wajib belum
   *  dipilih, data pendukung gagal dimuat): tampil di kaki dialog dan
   *  terhubung ke tombol lewat aria-describedby, pola ModalShell.
   *  Sebab yang sudah tampil per isian tidak perlu diulang di sini. */
  disabledReason?: string;
  /** Id paragraf akibat Simpan di badan drawer (mis. port putus
   *  sesaat, zone semua ONU ditimpa): terhubung ke tombol Simpan
   *  lewat aria-describedby supaya akibatnya terbaca saat tombol
   *  difokuskan, bukan hanya saat menjelajah badan drawer
   *  (putaran 205). Digabung dengan id sebab mati kaki dialog. */
  submitDescribedBy?: string;
  action?: string; busyLabel?: string; closeLabel?: string; children?: ReactNode;
}) {
  const { requestClose: guardClose, discardDialog } = useDiscardGuard(dirty, onClose);
  const requestClose = () => { if (!busy) guardClose(); };
  /* Simpan mati tidak boleh diam: sebab eksplisit dari pemanggil
     menang, sesudah itu keadaan bersih dinyatakan apa adanya di kaki
     dialog (pola ModalShell), bukan dibiarkan operator menebak kenapa
     tombol utamanya tidak bisa diklik. */
  const footerReason = !busy && disabled
    ? disabledReason ?? (dirty === false ? "No changes to save yet." : undefined)
    : undefined;
  return (
    <>
    <ModalFrame
      title={title}
      icon={icon}
      subtitle={subtitle}
      onClose={requestClose}
      busy={busy}
      /* Submit form mengikuti keadaan tombol Simpan:
         Enter tidak boleh melewati Simpan yang mati
         karena sibuk atau tidak sah (putaran 281). */
      onSubmit={() => { if (!busy && !disabled) onSubmit(); }}
      footer={
        <>
          {/* Galat server di footer yang selalu terlihat: di dasar
              badan yang bisa digulir ia hilang dari layar saat
              Simpan ditekan dari footer (putaran 124). */}
          {error && <p className="w-full text-left text-xs text-down" role="alert">{error}</p>}
          {footerReason && (
            <span id="drawer-disabled-reason" className="mr-auto text-xs text-muted max-md:mb-1 max-md:text-center md:min-w-0 md:flex-1">
              {footerReason}
            </span>
          )}
          <Button size="md" variant="secondary" onClick={requestClose} disabled={busy} className="max-md:order-2">
            {closeLabel}
          </Button>
          <Button size="md" type="submit" variant="fiber" busy={busy} disabled={busy || disabled} className="max-md:order-1"
                  title={footerReason}
                  aria-describedby={[footerReason ? "drawer-disabled-reason" : undefined, submitDescribedBy].filter(Boolean).join(" ") || undefined}>
            {busy ? busyLabel : action}
          </Button>
        </>
      }
    >
      {children}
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
  closeLabel = "Cancel", dirty, guard, children,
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
      /* Enter di dialog konfirmasi mengikuti tombol
         aksinya: konfirmasi yang mati atau sibuk tidak
         boleh terkirim lewat submit form (putaran 281). */
      onSubmit={() => { if (!busy && !disabled) onConfirm(); }}
      footer={
        <>
          {error && <p className="w-full text-left text-xs text-down" role="alert">{error}</p>}
          {/* Sebab tombol aksi mati tampil terlihat di kaki
              dialog, pola footerReason ModalShell (putaran 300):
              bentuk lama hanya menaruhnya di title tombol
              nonaktif yang tak terjangkau sentuh/keyboard dan
              aria-describedby menunjuk paragraf body yang tidak
              memuat sebabnya. */}
          {/* md:flex-1 + min-w-0 (putaran 452): sebab kaki yang
              panjang membungkus teksnya sendiri, bukan mendorong
              tombol aksi turun baris di dialog konfirmasi 400px
              (Cancel/Delete bertumpuk di desktop, tangkapan
              Delete ALL-ONT). Kelas yang sama di span sebab
              ModalShell dan DrawerShell. */}
          {disabled && !busy && disabledReason && (
            <span id="confirm-disabled-reason" className="mr-auto text-xs text-muted max-md:mb-1 max-md:text-center md:min-w-0 md:flex-1">
              {disabledReason}
            </span>
          )}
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
      {body && <p className="text-sm text-muted">{body}</p>}
      {children}
    </ModalFrame>
    {discardDialog}
    </>
  );
}
