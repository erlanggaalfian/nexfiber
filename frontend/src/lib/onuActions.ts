/** Kontrak aksi ONU (modal halaman Detail ONU). Satu sumber untuk tipe + pemanggil API
 *  supaya tiap modal tidak menulis ulang path/invalidate-nya sendiri.
 *
 *    GET  /api/onus/{id}/actions         -> daftar aksi + dukungan driver
 *    GET  /api/onus/{id}/config-options  -> pilihan select (VLAN, zone, splitter, ...)
 *    PUT  /api/onus/{id}/location        -> kolom database saja (langsung berlaku)
 *    POST /api/onus/{id}/actions/{kind}  -> aksi tulis device, selalu dengan confirm:true
 *
 *  `confirm:true` ditambahkan di SINI dan hanya dipanggil setelah pengguna menekan tombol
 *  konfirmasi di modal — tidak ada aksi device yang terkirim dari satu klik saja.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "./api";

export type ActionKind =
  | "attached-vlans" | "onu-mode" | "eth-port" | "wifi-port" | "wifi-clear"
  | "external-id" | "onu-type" | "speed-profile" | "move" | "replace-sn"
  | "mgmt-ip" | "voip-enable" | "voip-disable" | "iptv"
  | "reboot" | "disable" | "enable" | "restore-factory" | "resync-config" | "delete";

export type OnuActionInfo = {
  kind: string;
  supported: boolean;
  writes_device: boolean;
  note?: string | null;
};

export type ActionResult = {
  ok: boolean;
  executed: boolean;
  detail?: string | null;
  commands?: string[] | null;
  /** Diisi backend untuk kind job (reboot/resync/speed/state/delete/restore);
   *  null/undefined untuk aksi langsung yang dieksekusi sinkron. */
  job_id?: number | null;
};

export type OptionVlan = {
  number: number; name: string; is_management: boolean;
  /** Putusan gerbang egress backend untuk PENAMBAHAN VLAN ini ke ONU
   *  ini (global, uplink terisi, atau terbukti dipakai ONU aktif lain
   *  di OLT yang sama; putaran 280). VLAN yang sudah terpasang di ONU
   *  ini dipertahankan backend tanpa syarat egress. */
  has_egress: boolean;
};
export type OnuConfigOptions = {
  vlans: OptionVlan[];
  zones: { id: number; name: string }[];
  splitters: { id: number; name: string; zone_id: number | null; ports: number | null }[];
  sectors: { id: number; name: string }[];
  speed_profiles: { id: number; name: string; direction?: string | null; speed_kbps?: number; pushed?: boolean }[];
  onu_types: { id: number; name: string }[];
  wan_modes: string[];
  /* Penanda plafon MASTER_LIST_MAX per daftar dropdown
     (backend putaran 296): true berarti daftar terpotong
     plafon dan ketiadaan nilai di daftar bukan bukti nilai
     itu hilang (putaran 303). */
  zones_truncated?: boolean;
  splitters_truncated?: boolean;
  onu_types_truncated?: boolean;
  vlans_truncated?: boolean;
  /* Plafon daftar profil kecepatan config-options (backend
     putaran 322): vonis profil tersimpan hilang hanya dari
     daftar utuh, pola vlans_truncated putaran 321. */
  speed_profiles_truncated?: boolean;
};

export type LocationBody = {
  zone_id: number | null; splitter_id: number | null; splitter_port: number | null;
  customer_name: string | null; address: string | null; contact: string | null;
  latitude: number | null; longitude: number | null;
  /* Opsional (putaran 379): tidak dikirim berarti Customer ID
     tidak berubah; backend menolak null/kosong eksplisit dan
     duplikat ONU lain 409, jadi modal hanya mengirimnya bila
     isian ter-trim tidak kosong. */
  customer_id?: string;
};

/** VLAN management disembunyikan dari semua pilihan modal (aturan pemilik: cakupan OLT).
 * Sejak putaran 280 config-options mengirim satu baris EFEKTIF per
 * nomor (baris OLT menang atas global, aturan yang sama dengan
 * gerbang aksi backend), jadi `is_management` pada baris itu adalah
 * putusan backend sendiri: dedup konservatif putaran 273 (sembunyikan
 * nomor yang salah satu baris mentahnya management) tidak lagi perlu
 * dan hanya akan menyembunyikan VLAN layanan yang sah. */
export const serviceVlanOptions = (o: OnuConfigOptions | undefined) =>
  (o?.vlans ?? []).filter((v) => !v.is_management);

/** Sebab VLAN tidak bisa DIPASANG BARU di modal port/attached:
 * backend menolak VLAN tanpa jalan keluar uplink. `installed`
 * adalah nomor yang sudah terpasang/primer di ONU ini (atau sedang
 * dipakai port ini): gerbang eth/wifi backend tidak mengecualikan
 * ONU ini sendiri, jadi nomor itu tetap boleh dipilih walau
 * `has_egress` (yang menilai penambahan) false. */
export const vlanNoEgressReason = (v: OptionVlan, installed: readonly number[]): string | undefined =>
  !v.has_egress && !installed.includes(v.number)
    ? "no uplink port on this OLT yet" : undefined;

export function useOnuAction(onuId: number, watch = false) {
  const qc = useQueryClient();
  /* Selagi modal aksi terbuka, dukungan aksi dan pilihan
     config-options menyegar 15 detik (putaran 299): penjaga
     modal (egress VLAN, profil ter-push, tipe aktif,
     splitter hilang, dukungan driver) ditulis dengan asumsi
     refetch selagi modal terbuka, tetapi query ini lama
     hanya mengambil data saat halaman dimuat sehingga modal
     yang dibuka lama sesudahnya menilai potret basi. */
  const actions = useQuery({
    queryKey: ["onu", onuId, "actions"],
    queryFn: () => api<{ actions: OnuActionInfo[] }>(`/api/onus/${onuId}/actions`),
    refetchInterval: watch ? 15_000 : false,
  });
  const options = useQuery({
    queryKey: ["onu", onuId, "config-options"],
    queryFn: () => api<OnuConfigOptions>(`/api/onus/${onuId}/config-options`),
    refetchInterval: watch ? 15_000 : false,
  });
  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["onu"] });
    qc.invalidateQueries({ queryKey: ["onus"] });
  };
  const run = useMutation({
    mutationFn: ({ kind, body }: { kind: ActionKind; body?: Record<string, unknown> }) =>
      api<ActionResult>(`/api/onus/${onuId}/actions/${kind}`, {
        method: "POST",
        json: { ...(body ?? {}), confirm: true },
      }),
    onSuccess: invalidate,
  });
  const location = useMutation({
    mutationFn: (body: LocationBody) =>
      api<unknown>(`/api/onus/${onuId}/location`, { method: "PUT", json: body }),
    onSuccess: invalidate,
  });
  /** `null` = daftar aksi belum dimuat (bukan "tidak didukung"). */
  const support = (kind: ActionKind): OnuActionInfo | null =>
    actions.data?.actions.find((a) => a.kind === kind) ?? null;
  return { actions, options, run, location, support };
}
