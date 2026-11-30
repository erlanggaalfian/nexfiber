/** Helper form bersama drawer Splitter/Zone/Preset (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C — tanpa perubahan perilaku). */
import * as z from "zod";

export const num = (v: unknown) =>
  (v === "" || v === null || v === undefined ? null : Number(v));

/** Koordinat: kosong = null, selain itu harus angka dalam rentang. Tanpa ini, "abc"
 *  menjadi NaN yang saat di-JSON-kan berubah jadi null dan diam-diam tersimpan kosong. */
export const coord = (min: number, max: number) =>
  z.string().refine(
    (v) => v === "" || (!Number.isNaN(Number(v)) && Number(v) >= min && Number(v) <= max),
    "Koordinat tidak valid",
  );
