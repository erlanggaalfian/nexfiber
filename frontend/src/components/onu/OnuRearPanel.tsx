/** Physical Port Panel ONU — versi padat gaya mock `onu-detail-mock.html` (baris port kecil:
 *  PON menyala, LAN1..N, Reset, Power) + chip "1 PON · N LAN" di judul.
 *
 *  Semua yang digambar diturunkan dari data NYATA:
 *  - jumlah port LAN dan telepon dari katalog ONU Types (`/api/onu-types`), bukan angka tetap
 *    (jumlah telepon hanya dibacakan di `aria-label`, jack telepon tidak digambar);
 *  - lampu PON hijau hanya saat status ONU benar-benar `online` (satu state nyata, tanpa
 *    animasi/pulse);
 *  - warna tiap jack LAN mengikuti `ethEnabled` (dari `port_configs.eth`, konfigurasi
 *    terakhir yang ditulis Nexfiber — bukan baca live device, sama seperti tabel
 *    Port Ethernet): active = hijau signal, inactive = rose signal (down),
 *    null = belum diketahui (netral zinc, seperti sebelum ada data).
 *
 *  Panel tidak pernah dirender saat tipe ONU belum ada di katalog — lebih baik kosong daripada
 *  menggambar port yang belum tentu ada di device.
 *  ponytail: jack Tel tidak digambar (tidak ada di daftar port mock); tambah bila pemilik minta. */
import { insetCardShell } from "../ui/Card";

function Port({ label, children, bold }: { label: string; children: React.ReactNode; bold?: boolean }) {
  return (
    <div className="flex shrink-0 flex-col items-center gap-1">
      {children}
      <span className={`font-mono-num text-[11px] leading-none ${bold ? "font-bold text-brand-text" : "font-medium text-muted"}`}>
        {label}
      </span>
    </div>
  );
}

/** Satu jack LAN (§5C, Precision Utility): active / inactive / belum diketahui
 *  dibedakan lewat warna token semantik yang tajam di kedua tema — emerald
 *  `--signal-good` untuk active, rose `--signal-critical` untuk inactive (down),
 *  netral zinc (`border-line` / `bg-sunken`) bila statusnya belum diketahui. */
function LanJack({ state, label }: { state: "up" | "down" | "unknown"; label: string }) {
  const box = state === "up"
    ? "border-signal-good"
    : state === "down" ? "border-signal-critical" : "border-line";
  const jack = state === "up"
    ? "border-signal-good bg-signal-good"
    : state === "down" ? "border-signal-critical bg-signal-critical" : "border-line bg-sunken";
  const stateText = state === "up" ? "active" : state === "down" ? "inactive" : "status unknown";
  /* Keadaan per jack juga terbaca tanpa warna (putaran 289):
     title tidak terjangkau sentuh, jadi teks on/off/? tampil
     di bawah label jack. */
  const stateMark = state === "up" ? "on" : state === "down" ? "off" : "?";
  return (
    <Port label={label}>
      <span title={`${label} ${stateText}`}
            className={`flex h-7 w-7 items-end justify-center rounded-sm border bg-surface pb-1 ${box}`}>
        <span aria-hidden className={`h-2 w-2.5 rounded-sm border ${jack}`} />
      </span>
      <span aria-hidden className="-mt-0.5 text-[10px] leading-none text-muted">{stateMark}</span>
    </Port>
  );
}

export function OnuRearPanel(
  { ethPorts, voipPorts, ethEnabled, online }:
  { ethPorts: number; voipPorts: number; ethEnabled?: Array<boolean | null>; online: boolean },
) {
  const known = (ethEnabled ?? []).filter((v): v is boolean => v !== null);
  const activeCount = known.filter(Boolean).length;
  const lanSummary = known.length === 0
    ? `${ethPorts} LAN ports`
    : `${activeCount} of ${known.length} LAN ports active`;
  /* Label gambar menyebut port mana yang inactive atau belum
     diketahui (putaran 207): hitungan saja tidak memberi tahu
     port mana yang mati, padahal keadaan per port itulah isi
     panel ini dan role img menelan rincian per jack di bawahnya. */
  const portName = (i: number) => `LAN${ethPorts > 1 ? i + 1 : ""}`;
  const downPorts = (ethEnabled ?? []).flatMap((v, i) => (v === false ? [portName(i)] : []));
  const unknownPorts = (ethEnabled ?? []).flatMap((v, i) => (v === null ? [portName(i)] : []));
  const lanDetail = [
    ...(downPorts.length ? [`inactive: ${downPorts.join(", ")}`] : []),
    ...(unknownPorts.length ? [`unknown: ${unknownPorts.join(", ")}`] : []),
  ].join("; ");
  return (
    /* Bantalan inset p-5 setoken inset grafik dan kartu dalam
       lain: p-4 lama membuat panel port satu-satunya inset
       Detail ONU yang lebih sempit dari kartu induknya
       (putaran 135). */
    <div className={insetCardShell}>
      {/* gap-3 setoken kepala justify-between lain (kepala
          kartu KPI, kartu mobile Detail OLT, VPN): gap-2 lama
          membuat label dan chip hitungan panel ini
          satu-satunya pasangan kepala panel berklaster 8px
          (putaran 223). */}
      <div className="mb-2.5 flex items-center justify-between gap-3">
        <span className="text-[11px] font-semibold text-muted">Physical Port Panel</span>
        <span className="rounded-sm border border-subtle bg-surface px-1.5 py-0.5 text-[11px] text-muted">
          <span className="font-mono-num">1</span> PON · <span className="font-mono-num">{ethPorts}</span> LAN
        </span>
      </div>
      {/* Strip port bisa bergulir mendatar di kartu sempit
          tanpa anak terfokus: tabIndex supaya terjangkau
          keyboard, overscroll-x-contain menahan rambatan
          mendatarnya saja (gulir tegak tetap ke halaman),
          dan celah minimum gap-3 setoken klaster kepala
          panel ini (putaran 225). role img + label ringkasan
          menempel di strip fokusabel ini, bukan di kartu
          induknya: bentuk lama menaruh perhentian tab
          ber-aria-label pada div generik di dalam role img,
          yang namanya tidak terekspos dan anak role img
          bersifat presentational, jadi fokus keyboard mendarat
          tanpa nama dan ringkasannya terpisah dari
          perhentiannya (putaran 332). Kepala panel di atas
          kini terbaca sebagai teks biasa seperti tampilannya. */}
      <div tabIndex={0} role="img"
           aria-label={`ONU physical port panel: 1 PON port (${online ? "lit" : "dark"}), ${voipPorts} phone ports, ${lanSummary}${lanDetail ? ` (${lanDetail})` : ""}`}
           className="flex items-center justify-between gap-3 overflow-x-auto overscroll-x-contain py-2">
        <Port label="PON" bold>
          <span className={`flex h-7 w-7 items-center justify-center rounded-sm border bg-surface ${online ? "border-signal-good" : "border-offline"}`}>
            <span aria-hidden className={`h-2 w-2 rounded-full ${online ? "bg-signal-good" : "bg-offline"}`} />
          </span>
          <span aria-hidden className="-mt-0.5 text-[10px] leading-none text-muted">{online ? "lit" : "dark"}</span>
        </Port>
        {Array.from({ length: ethPorts }, (_, i) => (
          <LanJack key={`lan-${i}`} label={`LAN${ethPorts > 1 ? i + 1 : ""}`}
                   state={ethEnabled?.[i] === true ? "up" : ethEnabled?.[i] === false ? "down" : "unknown"} />
        ))}
        <span aria-hidden className="h-6 w-px bg-line-strong" />
        <div className="flex shrink-0 flex-col items-center gap-1">
          <span className="flex h-7 w-3 items-center justify-center">
            <span aria-hidden className="block h-5 w-2 rounded-full border border-subtle bg-surface" />
          </span>
          <span className="font-mono-num text-[11px] font-medium leading-none text-muted">Reset</span>
        </div>
        <div className="flex shrink-0 flex-col items-center gap-1">
          <span className="flex h-7 w-4 items-center justify-center">
            <span aria-hidden className="block h-5 w-3 rounded-sm border border-subtle bg-surface" />
          </span>
          <span className="font-mono-num text-[11px] font-medium leading-none text-muted">Power</span>
        </div>
      </div>
    </div>
  );
}
