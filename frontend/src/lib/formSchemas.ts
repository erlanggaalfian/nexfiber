import * as z from "zod";

/* Karakter kontrol ditolak clean_name/clean_optional_text backend
   di semua posisi, termasuk tepi (tab tepi bukan spasi yang
   dibuang strip): nama tempelan ber-newline atau ber-kontrol
   lama lolos skema ini lalu menjadi 422 umum sesudah kirim
   (putaran 270). */
const NO_CONTROL = /^[^\u0000-\u001f\u007f]*$/;
const CONTROL_MSG = "Must not contain control characters or line breaks";

/** Teks tak aman untuk backend (putaran 289): karakter kontrol
 *  dan surogat tunggal hasil tempel ditolak Pydantic/gerbang
 *  288 sebagai 422 umum. Pasangan surogat sah (karakter astral)
 *  tetap lolos lewat isWellFormed. */
/** Pasangan surogat utuh: target lib belum memuat
 *  String.isWellFormed, jadi pemeriksaannya manual. */
export function isWellFormedText(v: string): boolean {
  for (let i = 0; i < v.length; i++) {
    const c = v.charCodeAt(i);
    if (c >= 0xd800 && c <= 0xdbff) {
      const n = v.charCodeAt(i + 1);
      if (!(n >= 0xdc00 && n <= 0xdfff)) return false;
      i += 1;
    } else if (c >= 0xdc00 && c <= 0xdfff) return false;
  }
  return true;
}

export function unsafeTextError(v: string): string | undefined {
  if (!isWellFormedText(v)) return "Must not contain invalid characters";
  if (!NO_CONTROL.test(v)) return CONTROL_MSG;
  return undefined;
}

/* Batas panjang backend (max_length pydantic) menghitung code
   point Python, sedangkan zod .max() dan String.length menghitung
   unit UTF-16: teks berkarakter astral (emoji, aksara di luar BMP)
   yang sah di backend lama tertolak frontend pada separuh batasnya
   (pola perbaikan putaran 281 pada profil TR-069 dan VPN, kini
   disapu ke semua isian teks bebas rute fokus putaran 282). */
export const withinCodePoints = (max: number) => (v: string) => [...v].length <= max;

/** Konflik suntingan bersamaan pada drawer snapshot
 *  (putaran 285, pola banner Advanced putaran 283): field
 *  yang diubah operator dan juga berubah di server sejak
 *  drawer dibuka akan ditimpa diam-diam saat Save. Nilai
 *  dibandingkan ter-trim seperti flag berubah drawer
 *  pemakainya; live null (baris terhapus/buat baru) bukan
 *  konflik. */
export function snapshotConflict<T extends Record<string, string>>(
  initial: T,
  form: T,
  live: T | null,
  changed: (k: keyof T) => boolean,
): boolean {
  if (live === null) return false;
  return (Object.keys(initial) as (keyof T)[]).some((k) =>
    changed(k) && live[k].trim() !== initial[k].trim() && live[k].trim() !== form[k].trim());
}

/** Baris hidup untuk dialog atas baris snapshot (putaran 290):
 *  dialog hapus/nonaktif menilai penjaga dan hitungannya dari
 *  baris daftar terkini, bukan potret saat tombol diklik, sama
 *  seperti drawer edit putaran 288. undefined berarti barisnya
 *  sudah tidak ada di daftar hidup (terhapus dari tempat lain)
 *  atau daftarnya belum termuat; pemanggil membedakan keduanya
 *  dari keadaan query daftarnya. */
export function liveRowById<T extends { id: number }>(
  items: readonly T[] | undefined,
  id: number,
): T | undefined {
  return items?.find((x) => x.id === id);
}

/** Nama master (zone, splitter, tipe ONU, profil, VLAN, OLT, preset):
 *  cerminan `clean_name` backend — spasi tepi dibuang dan nama yang hanya
 *  berisi spasi ditolak di sini juga, supaya galatnya tampil di bawah isian
 *  sebelum perjalanan ke server. Batas panjang dan karakter kontrol
 *  dinilai pada nilai TER-TRIM, karena nilai terkirim memang hasil
 *  trim skema ini dan max_length/`clean_name` backend menilai nilai
 *  terkirim itu: nama sah ber-spasi tepi hasil tempelan lama ditolak
 *  galat isian padahal bentuk terkirimnya diterima backend (pola
 *  perbaikan Name Setup putaran 313). Kontrol di tengah nilai tetap
 *  tertolak. Server tetap penentu akhir (422-nya ditampilkan formulir
 *  apa adanya lewat `lib/api.ts`). */
export const masterName = (max = 100) =>
  z.string()
    .trim()
    .refine(withinCodePoints(max), `Maximum ${max} characters`)
    .refine((v) => NO_CONTROL.test(v), CONTROL_MSG)
    .refine((v) => isWellFormedText(v), "Must not contain invalid characters")
    .min(1, "Required");

/** Nama yang masuk perintah device sebagai satu token (profil
 *  speed, tipe ONU): cerminan `CLI_TOKEN_PATTERN` backend — huruf,
 *  angka, titik, garis bawah, garis miring, titik dua, dan tanda hubung
 *  saja, tanpa spasi, karena spasi menggeser argumen perintah CLI.
 *  Pola dinilai pada nilai mentah seperti pattern skema backend:
 *  spasi tepi lama ikut ter-trim di sini lalu ditolak backend
 *  sebagai token tidak sah (putaran 270). */
export const cliTokenName = (max = 50, opts?: { rejectTrailingHyphen?: boolean; allowTrailingHyphenFor?: string; allowStoredFor?: string }) =>
  z.string()
    /* Nama warisan tersimpan boleh lewat apa adanya (allowStoredFor):
       nama hasil sinkron perangkat bisa 62-100 karakter atau di luar
       pola token, dan gerbang pola/batas biasa mengunci seluruh
       suntingan baris itu; pemanggil tidak mengirim nama tak
       berubah itu ke backend (putaran 276, pola fragmen 274). */
    .refine((v) => v === opts?.allowStoredFor || withinCodePoints(max)(v), `Maximum ${max} characters`)
    .refine((v) => v.trim().length >= 1, "Required")
    .refine((v) => v === opts?.allowStoredFor || /^[\w.:/-]+$/.test(v),
      "Only letters, numbers, dots, underscores, slashes, colons, and hyphens (no spaces)")
    /* Nama tipe ONU berakhir tanda hubung ditolak backend
       sebagai fragmen wrap device; nama profil speed tidak,
       jadi gerbangnya per pemakai (putaran 272). Satu nama
       fragmen yang sudah tersimpan boleh lewat apa adanya
       (allowTrailingHyphenFor) supaya field lain tipe itu tetap
       bisa disunting; pemanggil tidak mengirim nama tak berubah
       itu ke backend (putaran 274). */
    .refine((v) => !opts?.rejectTrailingHyphen || !v.endsWith("-") || v === opts.allowTrailingHyphenFor,
      "Must not end with a hyphen (truncated name)");
