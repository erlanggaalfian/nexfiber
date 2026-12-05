/** Kartu kepala Detail ONU (Tahap 2A): blok `Status Perangkat`, dan blok `Identitas`.
 *
 *  Strip identitas + navigasi jangkar 11 section DIHAPUS 2026-11-30 atas perintah
 *  pemilik (keputusan #7 dibalik, lihat DESIGN.md §15.6); info yang sama tetap ada
 *  di blok Identitas (OLT, ONU, SN) dan Status Perangkat.
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx` (isi, urutan, dan perilaku tidak
 *  berubah). `OnuIdentityCard` tinggal di berkas ini karena ia pasangan grid
 *  `Identitas | Jaringan & Layanan`: halaman merender keduanya di dalam satu
 *  grid `lg:grid-cols-12`, jadi kartu identitas tidak dipisah ke berkas sendiri.
 */
import { CaretDown } from "@phosphor-icons/react";
import { useId, useState } from "react";
import { Link } from "react-router";
import { coordText, fmt1, fmt2, fmtDateTime, fmtTime, onuStatusKey, rxBucket, RX_BUCKETS, SignalSegments, statusLabel, validRxDbm } from "../../data";
import { IconTile } from "../../ui/KpiCard";
import { InfoTag, StatusBadge } from "../../ui/StatusBadge";
import { TitleIcon } from "../icons";
import type { OnuType } from "../../../lib/api";
import type { OnuModalState } from "../modals/OnuActionModals";
import { OnuHardwareRearPanel } from "./OnuHardwareCard";
import {
  Block, configStateLabel, DASH, downCauseLabel, DRow, fmtDistance, fromMasterOrDescription,
  matchStateLabel, NONE, onuOnline, orDash, orNone, stateTone, TRow,
} from "./shared";
import type { DetailWithVlans } from "./shared";

/** Satu kartu sinyal Rx (mock `.so-meter` versi baru): nama arah + badge bucket di atas,
 *  nilai mono besar di bawah. Lebar mengikuti grid dua kolom induknya. Bucket & warna
 *  tetap dari RX_BUCKETS bersama (tidak pernah dihitung ulang di halaman ini). */
export function RxBox({ title, value, status, lastSample, neutral }: {
  title: string; value: number | null; status: string;
  /** Rx arah upstream (OLT Rx 1310nm): ambang bucket adalah ambang Rx
   *  ONU, jadi nilai ini tampil netral tanpa label bucket dan tanpa
   *  signal bar, sama seperti Rx OLT di Configured. */
  neutral?: boolean;
  /** Sampel sah terakhir dari riwayat sinyal: ditampilkan sebagai subteks
   *  saat nilai kini kosong, supaya strip tidak bertabrakan dengan grafik
   *  di halaman yang sama. Nilai utama tetap strip (patokan pemilik). */
  lastSample?: { value: number; at: string } | null;
}) {
  const b = neutral ? null : rxBucket(value);
  const meta = b ? RX_BUCKETS[b] : null;
  // Tanpa bacaan sah (validRxDbm bersama, termasuk artefak di luar
  // rentang): strip untuk semua status termasuk LOS (keputusan
  // pemilik 2026-12-04), bukan angka karangan dan bukan tulisan LOS.
  const noReading = validRxDbm(value) ? null : "—";
  // Warna teks bucket dari RX_BUCKETS bersama: Kritis merah, Lemah
  // oranye, Cukup amber, Baik hijau; tanpa bacaan redup.
  const tone = meta ? meta.text : "text-muted";
  // De-nesting: tanpa border sendiri, latar subtle di dalam Block — sebelumnya
  // kotak berborder di dalam kartu berborder (bingkai ganda). Kini kartu metrik
  // rounded-xl bg-subtle berborder sendiri (§5C): kontras di Dark Mode karena
  // --bg-subtle satu langkah di atas --bg-surface. Angka utama font-mono-num
  // besar + tracking-display (Precision Utility): nilai dBm adalah fokus kartu ini.
  return (
    <div className="min-w-0 rounded-xl border border-subtle bg-subtle p-4">
      {/* flex-wrap: di 390px badge bisa turun baris — label tak pernah dipotong (mock). */}
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-1.5">
        <span className="text-xs font-medium leading-tight text-muted" title={title}>{title}</span>
        {(!neutral || !validRxDbm(value)) && (
          <span className={`shrink-0 rounded-sm border border-subtle bg-surface px-1.5 py-0.5 text-[10px] font-semibold ${tone}`}>
            {meta ? meta.label : "Tanpa bacaan"}
          </span>
        )}
      </div>
      <div className="flex items-baseline gap-1.5">
        {/* text-metric, bukan text-2xl: text-2xl tidak ada di tema (index.css mereset
            --text-*: initial dan hanya mendefinisikan xs/sm/base/lg/xl/metric), jadi
            nilai lama dirender 13px, bukan ~24px. dBm 1 desimal di semua permukaan. */}
        <span className={`font-mono-num text-metric font-bold tracking-display ${neutral && validRxDbm(value) ? "text-ink" : tone}`}>
          {validRxDbm(value) ? fmt1(value) : noReading}
        </span>
        {validRxDbm(value) && <span className="font-mono-num text-xs text-muted">dBm</span>}
      </div>
      {!neutral && <SignalSegments value={value} />}
      {!validRxDbm(value) && status !== "los" && lastSample && (
        <p className="mt-1 font-mono-num text-[11px] text-muted">
          Sampel terakhir {fmt1(lastSample.value)} dBm · {fmtTime(lastSample.at)}
        </p>
      )}
    </div>
  );
}

/** Satu sel metrik optik polos (Jarak kabel): label + nilai mono besar + satuan,
 *  tanpa badge bucket (tidak ada bucket untuk nilai ini). Kartu yang sama dengan
 *  RxBox supaya sel-sel grid optik sejajar (§5C). */
function OpticMetric({ title, value, unit, className = "" }: { title: string; value: string | null; unit?: string; className?: string }) {
  return (
    <div className={`min-w-0 rounded-xl border border-subtle bg-subtle p-4 ${className}`}>
      <div className="mb-1.5">
        <span className="text-xs font-medium leading-tight text-muted">{title}</span>
      </div>
      <div className="flex items-baseline gap-1.5">
        <span className={`font-mono-num text-metric font-bold tracking-display ${value === null ? "text-muted" : "text-ink"}`}>
          {value ?? "—"}
        </span>
        {value !== null && unit && <span className="font-mono-num text-xs text-muted">{unit}</span>}
      </div>
    </div>
  );
}

export function OnuHeaderCard(
  { d, specs }:
  { d: DetailWithVlans; specs: OnuType | undefined },
) {
  // Baris Perangkat bisa dilipat (prototipe): tertutup secara bawaan, kepala
  // memuat ringkasan kondisi fisik. Isi = panel port fisik + telemetri yang
  // sebelumnya tampil terbuka di blok Status Perangkat. Badge status tetap
  // di kepala: admin_state disabled menang atas status perangkat.
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const headId = useId();
  const statusKey = onuStatusKey(d);
  // Tanpa bacaan Rx tampil sama untuk semua status termasuk LOS
  // (keputusan pemilik 2026-12-04): status LOS terbaca dari pill
  // status di sebelahnya, bukan dari teks Rx.
  const rxText = validRxDbm(d.rx_power_dbm)
    ? `Rx ${fmt1(d.rx_power_dbm)} dBm`
    : "Rx tanpa bacaan";
  // Segmen angka+satuan (Rx, jarak) tidak boleh patah di tengah saat
  // ringkasan membungkus di mobile: "603 m" pernah menyisakan "m"
  // sendirian di baris kedua.
  const summaryParts: { text: string; keep?: boolean }[] = [
    { text: "Kondisi fisik dan riwayat" },
    { text: d.onu_type ? d.onu_type : "Tipe belum terdaftar" },
    { text: rxText, keep: true },
    ...(d.distance_m === null ? [] : [{ text: `jarak ${fmtDistance(d.distance_m)}`, keep: true }]),
  ];
  // Sebab di pill terakhir-online hanya tampil bila menambah info di
  // luar label status di sebelahnya (status Dying Gasp tidak diulang
  // sebagai sebab "Dying Gasp" pada pill yang sama barisnya). Sebab yang
  // sama dengan statusnya sendiri (reason "los" pada status LOS) juga
  // tidak menambah info: pill status sudah berbunyi "kabel/serat putus",
  // jadi pill terakhir online cukup memuat waktunya.
  const cause = downCauseLabel(d);
  const statusText = statusLabel(statusKey);
  const showCause = d.last_down_reason !== d.status && d.status !== "los"
    && cause !== statusText && cause !== statusText.split(" · ")[0];
  return (
    <section id="perangkat" className="entrance scroll-mt-14 rounded-xl border border-subtle bg-surface px-5 py-4 sm:px-6 sm:py-5">
      {/* Tombol tidak membungkus: konten membungkus di dalam wadah
          flex-1 dan chevron tetap menempel kanan (pola AccordionCard
          panel TR-069). Bentuk lama flex-wrap pada tombol membuat
          chevron turun sendirian ke baris terakhir di mobile
          (tangkapan putaran 57). */}
      <button type="button" id={headId} onClick={() => setOpen(!open)} aria-expanded={open} aria-controls={panelId}
              className="group flex min-h-11 w-full items-center gap-x-2.5 text-left">
        <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2.5 gap-y-2">
        {/* Tile ikon yang sama dengan kepala Block lain (Informasi ONU,
            Status dan Layanan): kepala Perangkat sebelumnya satu-satunya
            judul blok tanpa ikon dan dengan bantalan vertikal kartu
            penuh, sehingga baris tertutupnya terbaca kosong. */}
        <IconTile icon={<TitleIcon title="Perangkat" />} size="sm" />
        <span className="text-lg font-semibold text-balance text-ink transition-colors duration-150 ease-out group-hover:text-brand-text motion-reduce:transition-none">Perangkat</span>
        <StatusBadge status={statusKey} reason={d.last_down_reason} withLabel />
        {/* ONU tidak online: terakhir online dan sebabnya tampil di kepala
            kartu, bukan hanya di telemetri (prototipe putaran 16-17).
            last_seen_at adalah waktu terakhir ONU online (backend hanya
            menyentuhnya untuk ONU online; ekspor CSV melabelinya
            "Terakhir Online"), jadi istilahnya online, bukan terlihat:
            ONU yang belum pernah online tetap bisa terbaca jarak dan
            inventarisnya dari perangkat. */}
        {!onuOnline(d) && (
          <InfoTag>
            {d.last_seen_at ? `Terakhir online ${fmtDateTime(d.last_seen_at)}` : "Belum pernah online"}{showCause ? ` · ${cause}` : ""}
          </InfoTag>
        )}
        <span className="min-w-0 text-xs text-muted">
          {summaryParts.map((p, i) => (
            // Pemisah di dalam segmen berikutnya (pola OltManagement):
            // bungkus baris tidak meninggalkan "·" sendirian di ujung.
            <span key={p.text}>{i > 0 ? " " : ""}<span className={p.keep ? "whitespace-nowrap" : undefined}>{i > 0 ? "·\u00A0" : ""}{p.text}</span></span>
          ))}
        </span>
        </span>
        <CaretDown size={16} aria-hidden
                   className={`shrink-0 text-muted transition duration-150 ease-out group-hover:text-brand motion-reduce:transition-none ${open ? "rotate-180" : ""}`} />
      </button>
      {open && (
        <div id={panelId} role="region" aria-labelledby={headId} className="mt-4 flex flex-col gap-4 border-t border-line pt-4">
          {/* Panel port fisik dari katalog ONU Types (satu-satunya penurunan
              specs + port_configs ada di OnuHardwareRearPanel). */}
          <OnuHardwareRearPanel specs={specs} portConfigs={d.port_configs ?? null}
                                online={d.status === "online" && d.admin_state !== "disabled"} />
          <div className="grid gap-4 lg:grid-cols-2">
            <OpticMetric title="Jarak kabel" value={d.distance_m === null ? null : fmtDistance(d.distance_m)} />
            {/* Telemetri dalam satu kartu: label grid 140px, titik status kecil
                untuk nilai berstatus, nilai kosong "—" redup. */}
            <div className="divide-y divide-line rounded-xl border border-subtle bg-subtle px-4 text-xs">
              <TRow label="Info SW">
                {d.software_version ? <span className="font-mono-num">{d.software_version}</span> : DASH}
              </TRow>
              <TRow label="Status kesesuaian" dot={stateTone(d.match_state)}>{orDash(matchStateLabel(d.match_state))}</TRow>
              <TRow label="Status konfigurasi" dot={stateTone(d.config_state)}>{orDash(configStateLabel(d.config_state))}</TRow>
              <TRow label="Bias laser">
                {d.bias_current_ma === null ? DASH : (
                  <span className="font-mono-num">{`${fmt2(Number(d.bias_current_ma))} mA`}</span>
                )}
              </TRow>
              <TRow label="Terakhir online">
                {d.last_seen_at ? <span className="font-mono-num">{fmtDateTime(d.last_seen_at)}</span> : DASH}
              </TRow>
              <TRow label="Terakhir down">
                {d.last_down_at ? `${downCauseLabel(d)} · ${fmtDateTime(d.last_down_at)}` : DASH}
              </TRow>
            </div>
          </div>
        </div>
      )}
    </section>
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
        <Block title="Informasi ONU" sub="Koneksi dan pelanggan" id="identitas" className="h-full lg:col-span-6"
               action={<span className="font-mono-num text-xs text-muted">ID: {d.id}</span>}>
          <div className="flex flex-col">
            {/* Tautan nilai memakai pola tombol DRow (-my-2.5 py-2.5):
                kotak klik tepat 40px desktop (lg:min-h-10; leading 19px
                + padding 20px saja = 39px, probe putaran 68) tanpa
                meninggikan baris 28px, mobile 44px. Tautan teks polos
                hanya 19px (probe putaran 39). */}
            <DRow label="OLT" value={
              <Link className="-my-2.5 inline-flex min-h-11 items-center py-2.5 text-brand-text hover:underline lg:min-h-10" to={`/olt/${d.olt_id}`}>{d.olt_name}</Link>
            } />
            <DRow label="ONU" value={
              <Link className="-my-2.5 inline-flex min-h-11 items-center py-2.5 text-brand-text hover:underline lg:min-h-10" to={`/configured?olt_id=${d.olt_id}`}>
                {onuIf}
              </Link>
            } />
            <DRow label="Nomor seri" value={<span className="rounded-sm border border-line bg-sunken px-2 py-0.5 font-mono-num font-semibold text-brand-text">{d.serial_number}</span>}
                  onEdit={isManager ? () => onAction({ kind: "replace-sn" }) : undefined} linkValue />
            <DRow label="Tipe ONU" value={orNone(d.onu_type)}
                  onEdit={isManager ? () => onAction({ kind: "onu-type" }) : undefined} linkValue />
            <DRow label="Preset konfigurasi" value={orNone(d.preset_name)} />
            {/* Nama pelanggan: customer_name, fallback name (ONU 702: customer_name
                kosong di DB, name "Sdr Sulistyo Adhi Negoro" — tanpa fallback baris
                ini tampil "None"). Alamat: string description mentah (d.description)
                tidak lagi dipakai — hanya alamat hasil parse (meta?.address) bila
                backend mengirim device_metadata; bila master kosong dan metadata
                tidak ada, tampil "—". */}
            <DRow label="Nama pelanggan" value={orNone(d.customer_name || d.name)} onEdit={() => onAction({ kind: "location" })} linkValue />
            <DRow label="Alamat"
                  value={fromMasterOrDescription(d.address, meta?.address)}
                  onEdit={() => onAction({ kind: "location" })} linkValue />
            <DRow label="Kontak" value={orNone(d.contact)} onEdit={() => onAction({ kind: "location" })} linkValue />
            <DRow label="Zona" value={fromMasterOrDescription(d.zone_name, meta?.zone)} onEdit={() => onAction({ kind: "location" })} linkValue />
            <DRow label="Splitter" onEdit={() => onAction({ kind: "location" })} linkValue value={
              d.splitter_name
                ? `${d.splitter_name}${d.splitter_port ? ` · port ${d.splitter_port}` : ""}`
                : orNone(meta?.splitter)
            } />
            {/* Baris Sektor disembunyikan (keputusan #8, Tahap 5): nilainya selalu
                None karena belum ada kolomnya di master data Nexfiber, bukan
                penghilangan informasi. */}
            <DRow label="ID eksternal" value={orNone(d.external_id)}
                  onEdit={() => onAction({ kind: "external-id" })} linkValue />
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
                <Link className="-my-2 inline-flex min-h-11 items-center py-2 text-brand-text hover:underline lg:min-h-10" to={`/logs?q=${encodeURIComponent(d.serial_number)}`}>
                  Riwayat
                </Link>
              </>
            } />
            <DRow label="Lokasi" value={d.latitude !== null && d.longitude !== null
              ? <a className="-my-2 inline-flex min-h-11 items-center py-2 text-brand-text hover:underline lg:min-h-10" target="_blank" rel="noreferrer"
                   href={`https://www.openstreetmap.org/?mlat=${d.latitude}&mlon=${d.longitude}#map=17/${d.latitude}/${d.longitude}`}>
                  {coordText(d.latitude, d.longitude)}
                </a>
              : NONE} onEdit={() => onAction({ kind: "location" })} />
          </div>
        </Block>
  );
}
