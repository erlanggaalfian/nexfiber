import * as z from "zod";

/* Karakter kontrol ditolak clean_name/clean_optional_text backend
   di semua posisi, termasuk tepi (tab tepi bukan spasi yang
   dibuang strip): nama tempelan ber-newline atau ber-kontrol
   lama lolos skema ini lalu menjadi 422 umum sesudah kirim
   (putaran 270). */
const NO_CONTROL = /^[^\u0000-\u001f\u007f]*$/;
const CONTROL_MSG = "Must not contain control characters or line breaks";

/** Nama master (zone, splitter, tipe ONU, profil, VLAN, OLT, preset):
 *  cerminan `clean_name` backend — spasi tepi dibuang dan nama yang hanya
 *  berisi spasi ditolak di sini juga, supaya galatnya tampil di bawah isian
 *  sebelum perjalanan ke server. Batas panjang dinilai pada nilai
 *  MENTAH sebelum trim, sama seperti max_length skema backend yang
 *  berjalan sebelum validator strip-nya: nama 101 karakter ber-spasi
 *  tepi lama lolos di sini (dinilai sesudah trim) lalu ditolak 422
 *  umum. Server tetap penentu akhir (422-nya ditampilkan formulir
 *  apa adanya lewat `lib/api.ts`). */
export const masterName = (max = 100) =>
  z.string()
    .max(max, `Maximum ${max} characters`)
    .refine((v) => NO_CONTROL.test(v), CONTROL_MSG)
    .trim()
    .min(1, "Required");

/** Nama yang masuk perintah device sebagai satu token (profil
 *  speed, tipe ONU): cerminan `CLI_TOKEN_PATTERN` backend — huruf,
 *  angka, titik, garis bawah, garis miring, titik dua, dan tanda hubung
 *  saja, tanpa spasi, karena spasi menggeser argumen perintah CLI.
 *  Pola dinilai pada nilai mentah seperti pattern skema backend:
 *  spasi tepi lama ikut ter-trim di sini lalu ditolak backend
 *  sebagai token tidak sah (putaran 270). */
export const cliTokenName = (max = 50, opts?: { rejectTrailingHyphen?: boolean; allowTrailingHyphenFor?: string }) =>
  z.string()
    .max(max, `Maximum ${max} characters`)
    .refine((v) => v.trim().length >= 1, "Required")
    .refine((v) => /^[\w.:/-]+$/.test(v),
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
