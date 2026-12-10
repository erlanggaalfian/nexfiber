/** Helper form bersama drawer Splitter/Zone/Preset (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C — tanpa perubahan perilaku). */
import * as z from "zod";
import { decimalInRange, decimalPlaces, parseDecimal } from "../../../lib/decimal";

export const num = (v: unknown) =>
  (v === "" || v === null || v === undefined ? null : Number(v));

/** Koordinat: kosong = null, selain itu harus angka dalam rentang. Tanpa ini, "abc"
 *  menjadi NaN yang saat di-JSON-kan berubah jadi null dan diam-diam tersimpan kosong.
 *  Pesan menyebut rentangnya, sama seperti popup lokasi Detail ONU.
 *  Desimal koma diterima ("-7,123456"), sama seperti attenuation. */
export const coord = (min: number, max: number) =>
  z.string().refine((v) => decimalInRange(v, min, max), `Must be a number from ${min} to ${max}`)
    .refine((v) => decimalPlaces(v) <= 6, "Maximum 6 decimal places");

/** Angka desimal koma atau titik dalam rentang (mis. attenuation 3,5 dB):
 *  kosong = null, selain itu harus angka sah dalam rentang. */
export const decNum = parseDecimal;
export const decRange = (min: number, max: number, maxDecimals = 2) =>
  z.string().refine((v) => decimalInRange(v, min, max), `Must be a number from ${min} to ${max}`)
    .refine((v) => decimalPlaces(v) <= maxDecimals, `Maximum ${maxDecimals} decimal places`);

/** Pasangan koordinat wajib lengkap: Lintang tanpa Bujur (atau
 *  sebaliknya) tersimpan sebagai titik setengah yang tautan petanya
 *  tidak bisa dipakai. Aturan dan kalimat yang sama dengan popup
 *  lokasi Detail ONU; galat tampil di isian yang kosong. */
export function refineCoordPair(
  f: { latitude: string; longitude: string },
  ctx: z.RefinementCtx,
) {
  const latEmpty = f.latitude.trim() === "";
  const lonEmpty = f.longitude.trim() === "";
  if (latEmpty === lonEmpty) return;
  ctx.addIssue({
    code: "custom",
    path: [latEmpty ? "latitude" : "longitude"],
    message: "Enter both Latitude and Longitude, or leave both empty.",
  });
}
