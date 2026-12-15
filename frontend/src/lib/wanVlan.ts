/** Pilihan "WAN VLAN-ID" di modal Update ONU mode.
 *
 *  File terpisah dari `onuActions.ts` supaya bisa diuji langsung dengan Node
 *  (`frontend/tests/onu-mode.check.mjs`) tanpa menarik react-query.
 */

export type VlanOption = { number: number; name: string; is_management: boolean };

/** Sumbernya HANYA VLAN terpasang ONU (yang dicentang di "Update attached VLANs"), bukan
 *  seluruh master VLAN OLT: WAN ONU tidak bisa memakai VLAN yang tidak terpasang padanya.
 *
 *  - VLAN management dibuang (penanda `is_management` dari master, bukan nomor hardcode);
 *  - `current` (VLAN WAN yang sedang berlaku di device) selalu ikut walau tidak ada di
 *    daftar terpasang, supaya nilai nyata tidak hilang dari dropdown — KECUALI VLAN
 *    management: aturan WAN = VLAN yang bukan ditandai management, jadi tidak boleh
 *    ditawarkan/dipertahankan sebagai pilihan WAN;
 *  - `name` null = VLAN ada di device tapi belum terdaftar di master: tampilkan nomornya
 *    apa adanya, jangan dibuang dan jangan dikarang namanya.
 */
export function wanVlanChoices(
  vlans: VlanOption[] | undefined, attached: number[], current: number | null,
): { number: number; name: string | null }[] {
  /* Sejak putaran 280 config-options mengirim satu baris
     efektif per nomor (baris OLT menang atas global), jadi
     `is_management` baris itu adalah putusan backend dan
     dedup konservatif putaran 273 tidak lagi perlu. Peta
     per nomor tetap menjaga satu pilihan per nomor. */
  const master = new Map<number, VlanOption>();
  for (const v of vlans ?? []) {
    if (!master.has(v.number)) master.set(v.number, v);
  }
  const managementNumbers = new Set(
    [...master.values()].filter((v) => v.is_management).map((v) => v.number));
  const picked = new Set(attached.filter((n) => !managementNumbers.has(n)));
  if (current !== null && !managementNumbers.has(current)) picked.add(current);
  return [...picked].sort((a, b) => a - b)
    .map((n) => ({ number: n, name: master.get(n)?.name ?? null }));
}

export function wanVlanIsManagement(
  vlans: VlanOption[] | undefined, current: number | null,
): boolean {
  /* Baris pertama bernomor itu adalah baris efektif backend
     (satu baris per nomor sejak putaran 280). */
  return current !== null
    && (vlans ?? []).find((v) => v.number === current)?.is_management === true;
}
