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
  /* config-options dapat memuat baris global dan OLT bernomor
     sama tanpa olt_id. Bila salah satu baris bernomor itu
     management, nomornya tidak ditawarkan: baris efektif
     backend bisa jadi baris management itu dan pilihan akan
     pasti ditolak. Dedup per nomor juga mencegah kunci
     React ganda (putaran 273). */
  const master = new Map<number, VlanOption>();
  const managementNumbers = new Set<number>();
  for (const v of vlans ?? []) {
    if (!master.has(v.number)) master.set(v.number, v);
    if (v.is_management) managementNumbers.add(v.number);
  }
  const picked = new Set(attached.filter((n) => !managementNumbers.has(n)));
  if (current !== null && !managementNumbers.has(current)) picked.add(current);
  return [...picked].sort((a, b) => a - b)
    .map((n) => ({ number: n, name: master.get(n)?.name ?? null }));
}

export function wanVlanIsManagement(
  vlans: VlanOption[] | undefined, current: number | null,
): boolean {
  return current !== null && (vlans ?? []).some((v) => v.number === current && v.is_management);
}
