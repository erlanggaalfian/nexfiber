/** Panel Port Fisik ONU — versi padat gaya mock `onu-detail-mock.html` (baris port kecil:
 *  PON menyala, LAN1..N, Reset, Power) + chip "1 PON · N LAN" di judul.
 *
 *  Semua yang digambar diturunkan dari data NYATA:
 *  - jumlah port LAN dan telepon dari katalog ONU Types (`/api/onu-types`), bukan angka tetap
 *    (jumlah telepon hanya dibacakan di `aria-label`, jack telepon tidak digambar);
 *  - lampu PON hijau hanya saat status ONU benar-benar `online` (satu state nyata, tanpa
 *    animasi/pulse);
 *  - warna tiap jack LAN mengikuti `ethEnabled` (dari `port_configs.eth`, konfigurasi
 *    terakhir yang ditulis Nexfiber — bukan baca live perangkat, sama seperti tabel
 *    Port Ethernet): aktif = hijau sinyal, nonaktif = rose sinyal (down),
 *    null = belum diketahui (netral zinc, seperti sebelum ada data).
 *
 *  Panel tidak pernah dirender saat tipe ONU belum ada di katalog — lebih baik kosong daripada
 *  menggambar port yang belum tentu ada di perangkat.
 *  ponytail: jack Tel tidak digambar (tidak ada di daftar port mock); tambah bila pemilik minta. */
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

/** Satu jack LAN (§5C, Precision Utility): aktif / nonaktif / belum diketahui
 *  dibedakan lewat warna token semantik yang tajam di kedua tema — emerald
 *  `--signal-good` untuk aktif, rose `--signal-critical` untuk nonaktif (down),
 *  netral zinc (`border-line` / `bg-sunken`) bila statusnya belum diketahui. */
function LanJack({ state, label }: { state: "up" | "down" | "unknown"; label: string }) {
  const box = state === "up"
    ? "border-signal-good"
    : state === "down" ? "border-signal-critical" : "border-line";
  const jack = state === "up"
    ? "border-signal-good bg-signal-good"
    : state === "down" ? "border-signal-critical bg-signal-critical" : "border-line bg-sunken";
  const stateText = state === "up" ? "aktif" : state === "down" ? "nonaktif" : "status belum diketahui";
  return (
    <Port label={label}>
      <span title={`${label} ${stateText}`}
            className={`flex h-7 w-7 items-end justify-center rounded-sm border bg-surface pb-1 ${box}`}>
        <span aria-hidden className={`h-2 w-2.5 rounded-sm border ${jack}`} />
      </span>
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
    ? `${ethPorts} port LAN`
    : `${activeCount} dari ${known.length} port LAN aktif`;
  return (
    <div className="rounded-xl border border-subtle bg-subtle p-4"
         role="img"
         aria-label={`Panel port fisik ONU: 1 port PON (${online ? "menyala" : "mati"}), ${voipPorts} port telepon, ${lanSummary}`}>
      <div className="mb-1.5 flex items-center justify-between gap-2">
        <span className="text-[11px] font-semibold text-muted">Panel Port Fisik</span>
        <span className="rounded-sm border border-subtle bg-surface px-1.5 py-0.5 font-mono-num text-[11px] text-muted">
          1 PON · {ethPorts} LAN
        </span>
      </div>
      <div className="flex items-center justify-between gap-1 overflow-x-auto py-1">
        <Port label="PON" bold>
          <span className={`flex h-7 w-7 items-center justify-center rounded-sm border bg-surface ${online ? "border-signal-good" : "border-offline"}`}>
            <span aria-hidden className={`h-2 w-2 rounded-full ${online ? "bg-signal-good" : "bg-offline"}`} />
          </span>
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
