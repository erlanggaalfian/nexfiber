import * as z from "zod";

/** Nama master (zona, splitter, tipe ONU, profil, VLAN, OLT, preset):
 *  cerminan `clean_name` backend — spasi tepi dibuang dan nama yang hanya
 *  berisi spasi ditolak di sini juga, supaya galatnya tampil di bawah isian
 *  sebelum perjalanan ke server. Server tetap penentu akhir (422-nya
 *  ditampilkan formulir apa adanya lewat `lib/api.ts`). */
export const masterName = (max = 100) =>
  z.string().trim().min(1, "Wajib diisi").max(max, `Maksimal ${max} karakter`);
