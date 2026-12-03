import * as z from "zod";

/** Nama master (zona, splitter, tipe ONU, profil, VLAN, OLT, preset):
 *  cerminan `clean_name` backend — spasi tepi dibuang dan nama yang hanya
 *  berisi spasi ditolak di sini juga, supaya galatnya tampil di bawah isian
 *  sebelum perjalanan ke server. Server tetap penentu akhir (422-nya
 *  ditampilkan formulir apa adanya lewat `lib/api.ts`). */
export const masterName = (max = 100) =>
  z.string().trim().min(1, "Wajib diisi").max(max, `Maksimal ${max} karakter`);

/** Nama yang masuk perintah perangkat sebagai satu token (profil
 *  kecepatan, tipe ONU): cerminan `CLI_TOKEN_PATTERN` backend — huruf,
 *  angka, titik, garis bawah, garis miring, titik dua, dan tanda hubung
 *  saja, tanpa spasi, karena spasi menggeser argumen perintah CLI. */
export const cliTokenName = (max = 50) =>
  masterName(max).regex(/^[\w.:/-]+$/,
    "Hanya huruf, angka, titik, garis bawah, garis miring, titik dua, dan tanda hubung (tanpa spasi)");
