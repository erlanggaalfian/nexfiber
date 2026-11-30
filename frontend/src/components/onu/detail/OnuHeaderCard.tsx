/** Kartu kepala Detail ONU (Tahap 2A): strip identitas + navigasi jangkar +
 *  blok `Status Perangkat`, dan blok `Identitas`.
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx` (isi, urutan, dan perilaku tidak
 *  berubah). `OnuIdentityCard` tinggal di berkas ini karena ia pasangan grid
 *  `Identitas | Jaringan & Layanan`: halaman merender keduanya di dalam satu
 *  grid `lg:grid-cols-12`, jadi kartu identitas tidak dipisah ke berkas sendiri.
 */
import { Link } from "react-router";
import { StatusBadge, fmtDateTime, rxBucket, RX_BUCKETS } from "../../data";
import { Button } from "../../ui/button";
import type { OnuModalState } from "../modals/OnuActionModals";
import {
  Block, DASH, dash, DRow, fmtDistance, fromMasterOrDescription, orDash, orNone,
  stateTone, TRow,
} from "./shared";
import type { DetailWithVlans } from "./shared";

/** Navigasi jangkar Tahap 5 (keputusan #7): 11 section halaman, link ke `#id` section
 *  yang sama. BUKAN sticky (DECISIONS.md melarang sticky selain header aplikasi). */
const ANCHORS = [
  { id: "status", label: "Status" },
  { id: "identitas", label: "Identitas" },
  { id: "jaringan", label: "Jaringan" },
  { id: "diagnostik", label: "Diagnostik" },
  { id: "trafik", label: "Trafik" },
  { id: "sinyal", label: "Sinyal" },
  { id: "profil", label: "Profil" },
  { id: "port", label: "Port" },
  { id: "wifi", label: "WiFi" },
  { id: "layanan", label: "Layanan" },
  { id: "aksi-onu", label: "Aksi" },
] as const;

/** Satu kartu sinyal Rx (mock `.so-meter` versi baru): nama arah + badge bucket di atas,
 *  nilai mono besar di bawah. Lebar mengikuti grid dua kolom induknya. Bucket & warna
 *  tetap dari RX_BUCKETS bersama (tidak pernah dihitung ulang di halaman ini). */
function RxBox({ title, value }: { title: string; value: number | null }) {
  const b = rxBucket(value);
  const meta = b ? RX_BUCKETS[b] : null;
  // Nilai kritis ditonjolkan merah kuat supaya terbaca sekilas.
  const strong = b === "critical";
  const tone = b === "good" ? "text-up" : b ? "text-warn" : "text-muted";
  // De-nesting: tanpa border sendiri, latar subtle di dalam Block — sebelumnya
  // kotak berborder di dalam kartu berborder (bingkai ganda). Kini kartu metrik
  // rounded-2xl bg-subtle berborder sendiri (§5C): kontras di Dark Mode karena
  // --bg-subtle (#182622) satu langkah di atas --bg-surface (#111b18).
  return (
    <div className="min-w-0 rounded-2xl border border-subtle bg-subtle p-4">
      {/* flex-wrap: di 390px badge bisa turun baris — label tak pernah dipotong (mock). */}
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-1.5">
        <span className="text-xs font-medium leading-tight text-muted" title={title}>{title}</span>
        <span className={`shrink-0 rounded-sm border border-subtle bg-surface px-1.5 py-0.5 text-[10px] font-semibold ${strong ? "text-down" : tone}`}>
          {meta ? meta.label : "LOS"}
        </span>
      </div>
      <div className="flex items-baseline gap-1.5">
        {/* text-metric, bukan text-2xl: text-2xl tidak ada di tema (index.css mereset
            --text-*: initial dan hanya mendefinisikan xs/sm/base/lg/xl/metric), jadi
            nilai lama dirender 13px, bukan ~24px. dBm 1 desimal di semua permukaan. */}
        <span className={`font-mono-num text-metric font-bold ${strong ? "text-down" : tone}`}>
          {value === null ? "LOS" : value.toFixed(1)}
        </span>
        {value !== null && <span className="font-mono-num text-xs text-faint">dBm</span>}
      </div>
      {/* Segmen signal bar yang sama dengan tabel (48x4), di bawah angka, badge kata
          dipertahankan. Hanya pola segmennya yang dipakai — bukan komponen SignalBar
          utuh, karena komponen itu ikut merender angka dan akan menduplikasi nilai
          RxBox ini. */}
      <div className="mt-1.5 flex w-12 gap-px" aria-hidden>
        {[0, 1, 2].map((i) => (
          <span key={i} className={`h-1 flex-1 transition-colors duration-300 ease-out motion-reduce:transition-none ${i < (meta ? meta.segments : 0) ? (meta ? meta.color : "") : "bg-line-strong"}`} />
        ))}
      </div>
    </div>
  );
}

/** Satu sel metrik optik polos (Jarak kabel): label + nilai mono besar + satuan,
 *  tanpa badge bucket (tidak ada bucket untuk nilai ini). Kartu yang sama dengan
 *  RxBox supaya sel-sel grid optik sejajar (§5C). */
function OpticMetric({ title, value, unit }: { title: string; value: string | null; unit?: string }) {
  return (
    <div className="min-w-0 rounded-2xl border border-subtle bg-subtle p-4">
      <div className="mb-1.5">
        <span className="text-xs font-medium leading-tight text-muted">{title}</span>
      </div>
      <div className="flex items-baseline gap-1.5">
        <span className={`font-mono-num text-metric font-bold ${value === null ? "text-muted" : "text-ink"}`}>
          {value ?? "—"}
        </span>
        {value !== null && unit && <span className="font-mono-num text-xs text-faint">{unit}</span>}
      </div>
    </div>
  );
}

export function OnuHeaderCard(
  { d, onuIf, statusKey, live, liveMs, isFetching, onReload }:
  {
    d: DetailWithVlans; onuIf: string; statusKey: string; live: boolean;
    liveMs: number; isFetching: boolean; onReload: () => void;
  },
) {
  return (
    <>
      {/* Strip identitas: satu baris wrap di mobile, di atas blok Status. StatusBadge
          DIPINDAH ke sini dari blok Status (tidak diduplikasi); urutan section di bawah
          tidak berubah. Nama = customer_name, fallback name; chip SN gaya yang sama
          dengan chip SN di blok Identitas. */}
      <div className="entrance flex flex-wrap items-center gap-2 rounded-lg border border-line/60 bg-surface px-3 py-2">
        <span className="min-w-0 break-words text-base font-semibold">{d.customer_name || d.name || "—"}</span>
        <StatusBadge status={statusKey} reason={d.last_down_reason} withLabel />
        <span className="shrink-0 rounded-sm border border-line bg-sunken px-1.5 py-0.5 font-mono-num font-semibold text-fiber">{d.serial_number}</span>
        <Link className="text-fiber hover:underline" to={`/olt/${d.olt_id}`}>{d.olt_name}</Link>
        <span className="font-mono-num text-xs text-muted">{onuIf}</span>
      </div>

      {/* Navigasi jangkar (keputusan #7, Tahap 5): 11 section halaman, tanpa menambah
          konten. BUKAN sticky. scroll-mt-14 di tiap section supaya judul tidak
          tertutup header aplikasi 56px saat jangkar dilompat. */}
      <nav aria-label="Bagian halaman" className="entrance flex flex-wrap gap-x-3 gap-y-1 rounded-lg border border-line/60 bg-surface px-3 py-2">
        {ANCHORS.map((a) => (
          <a key={a.id} href={`#${a.id}`} className="text-sm text-fiber hover:underline">{a.label}</a>
        ))}
      </nav>

      {/* 1. BAGIAN ATAS mengikuti mock: blok `Status Perangkat` full-width (kartu `Level
          Sinyal Rx` dua kolom + kartu telemetri 6 baris), lalu dua blok bersebelahan
          `Identitas` | `Jaringan & Layanan` (masing-masing `lg:col-span-6` pada grid 12
          kolom). Menumpuk berurutan di bawah `lg`. Nilai kosong tetap `None` miring (blok
          identitas) atau "—" redup. */}
      <Block
        title="Status Perangkat"
        id="status"
        action={
          <div className="flex flex-wrap items-center gap-2">
            {live && (
              <span className="font-mono-num text-xs text-fiber">auto-refresh {liveMs / 1000}s</span>
            )}
            <Button size="sm" variant="quiet" onClick={onReload} disabled={isFetching}>
              {isFetching ? "Memuat ..." : "Muat ulang"}
            </Button>
          </div>
        }
      >
        <div className="flex flex-col gap-3">
          {/* Grid metrik optik (§5C): RX ONU + OLT RX memakai RxBox (badge bucket +
              segmen), Jarak kabel memakai sel polos — ketiganya kartu rounded-2xl
              bg-subtle yang sama supaya kontras di Dark Mode. TX ONU, Suhu, dan
              Voltase TIDAK masuk grid ini: keputusan pemilik yang dijaga
              `tests/onu-detail.check.mjs` melarang ketiganya dirender.
              Rentang normal di kanan judul hanya berlaku untuk Rx. */}
          <div>
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <span className="text-xs font-semibold text-muted">Status optik</span>
              <span className="font-mono-num text-[11px] text-faint">Rx normal −8,0 s/d −27,0 dBm</span>
            </div>
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-3">
              <RxBox title="ONU Rx 1490nm" value={d.rx_power_dbm} />
              <RxBox title="OLT Rx 1310nm" value={d.olt_rx_power_dbm} />
              <OpticMetric title="Jarak kabel" value={d.distance_m === null ? null : fmtDistance(d.distance_m)} />
            </div>
          </div>
          {/* Telemetri 5 baris dalam satu kartu (mock): label grid 140px, titik status kecil
              untuk nilai berstatus, nilai kosong "—" redup. Jarak kabel pindah ke grid
              metrik optik di atas, jadi tidak diulang di sini. */}
          <div className="divide-y divide-line rounded-2xl border border-subtle bg-subtle px-4 text-xs">
            <TRow label="Status match" dot={stateTone(d.match_state)}>{orDash(d.match_state)}</TRow>
            <TRow label="Status konfigurasi" dot={stateTone(d.config_state)}>{orDash(d.config_state)}</TRow>
            <TRow label="Bias laser">
              {d.bias_current_ma === null ? DASH : (
                <span className="font-mono-num">{`${Number(d.bias_current_ma).toFixed(2)} mA`}</span>
              )}
            </TRow>
            <TRow label="Terakhir online">
              {d.last_seen_at ? <span className="font-mono-num">{fmtDateTime(d.last_seen_at)}</span> : DASH}
            </TRow>
            <TRow label="Terakhir down">
              {d.last_down_at ? `${dash(d.last_down_reason)} · ${fmtDateTime(d.last_down_at)}` : DASH}
            </TRow>
          </div>
        </div>
      </Block>
    </>
  );
}

export function OnuIdentityCard(
  { d, onuIf, isManager, onAction }:
  {
    d: DetailWithVlans; onuIf: string; isManager: boolean;
    onAction: (state: OnuModalState) => void;
  },
) {
  const meta = d.device_metadata ?? null;
  return (
        <Block title="Identitas" id="identitas" className="lg:col-span-6"
               action={<span className="font-mono-num text-xs text-faint">ID: {d.id}</span>}>
          <div className="flex flex-col gap-1">
            <DRow label="OLT" value={
              <Link className="text-fiber hover:underline" to={`/olt/${d.olt_id}`}>{d.olt_name}</Link>
            } />
            <DRow label="ONU" value={
              <Link className="text-fiber hover:underline" to={`/configured?olt_id=${d.olt_id}`}>
                {onuIf}
              </Link>
            } />
            <DRow label="SN" value={<span className="rounded border border-line bg-sunken px-1.5 py-0.5 font-mono-num font-semibold text-fiber">{d.serial_number}</span>}
                  onEdit={isManager ? () => onAction({ kind: "replace-sn" }) : undefined} />
            <DRow label="Tipe ONU" value={orNone(d.onu_type)}
                  onEdit={isManager ? () => onAction({ kind: "onu-type" }) : undefined} />
            <DRow label="Preset konfigurasi" value={orNone(d.preset_name)} />
            {/* Nama/Kontak hanya dari field yang disunting modal Lokasi: fallback ke
                name/phone menampilkan nilai yang tidak bisa dihapus lewat pensil ini.
                Alamat: string description mentah (d.description) tidak lagi dipakai —
                hanya alamat hasil parse (meta?.address) bila backend mengirim
                device_metadata; bila master kosong dan metadata tidak ada, tampil "—". */}
            <DRow label="Nama pelanggan" value={orNone(d.customer_name)} onEdit={() => onAction({ kind: "location" })} />
            <DRow label="Alamat"
                  value={fromMasterOrDescription(d.address, meta?.address)}
                  onEdit={() => onAction({ kind: "location" })} />
            <DRow label="Kontak" value={orNone(d.contact)} onEdit={() => onAction({ kind: "location" })} />
            <DRow label="Zona" value={fromMasterOrDescription(d.zone_name, meta?.zone)} onEdit={() => onAction({ kind: "location" })} />
            <DRow label="Splitter" onEdit={() => onAction({ kind: "location" })} value={
              d.splitter_name
                ? `${d.splitter_name}${d.splitter_port ? ` · port ${d.splitter_port}` : ""}`
                : fromMasterOrDescription(null, meta?.splitter)
            } />
            {/* Baris Sektor disembunyikan (keputusan #8, Tahap 5): nilainya selalu
                None karena belum ada kolomnya di master data Nexfiber, bukan
                penghilangan informasi. */}
            <DRow label="ID eksternal" value={orNone(d.external_id)}
                  onEdit={() => onAction({ kind: "external-id" })} />
            <DRow label="Tanggal otorisasi" value={
              <>
                {fromMasterOrDescription(
                  d.registered_at ? fmtDateTime(d.registered_at) : null,
                  meta?.authorized_on,
                )}
                {d.registered_by_name && (
                  <span className="text-muted">oleh {d.registered_by_name}</span>
                )}
                {/* "History" pada acuan = tautan ke riwayat ONU; di Nexfiber riwayatnya ada
                    di halaman Logs, dicari lewat param `q` yang memang dipakai halaman itu. */}
                <Link className="text-fiber hover:underline" to={`/logs?q=${encodeURIComponent(d.serial_number)}`}>
                  History
                </Link>
              </>
            } />
            <DRow label="Lokasi" value={d.latitude !== null && d.longitude !== null
              ? <a className="text-fiber hover:underline" target="_blank" rel="noreferrer"
                   href={`https://www.openstreetmap.org/?mlat=${d.latitude}&mlon=${d.longitude}#map=17/${d.latitude}/${d.longitude}`}>
                  {Number(d.latitude).toFixed(5)}, {Number(d.longitude).toFixed(5)}
                </a>
              : DASH} onEdit={() => onAction({ kind: "location" })} />
          </div>
        </Block>
  );
}
