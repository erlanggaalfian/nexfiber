import { Broadcast, Globe, LinkBreak, Thermometer } from "@phosphor-icons/react";
import { MetaSegments, kpiGrid4Rata, strongInk } from "../crud";
import { PctValue, TempValue, dashSr, fmtAgo, fmtDateTime, nf } from "../data";
import { cardShell } from "../ui/Card";
import { KpiCard } from "../ui/KpiCard";

/** Baris KPI satu OLT (Total ONU, Online, LOS, Temperature): satu sumber untuk
 *  kepala Detail OLT dan kartu OLT Graph Data. Sebelumnya kedua halaman
 *  menulis empat kartu yang sama sendiri-sendiri dan konteksnya sempat
 *  menyimpang: Detail OLT menyebut "cable fiber putus" juga saat LOS 0
 *  dan Graph Data menyebut waktu sinkron lama sebagai sinkron kini saat
 *  OLT tidak online. Di sini konteksnya satu bahasa jujur: LOS 0 berbunyi
 *  "tidak ada LOS", kapasitas nol berbunyi "port PON belum terdeteksi"
 *  (pon_port_count ditulis dari hasil pindai, OLT baru mulai 0), dan
 *  temperature OLT tak terjangkau dilabeli "terakhir", bukan sinkron kini.
 *  `flat` diteruskan ke KpiCard untuk ubin di dalam kartu Graph Data. */
/** Cermin skeleton baris KPI: grid dan tinggi ubin yang sama
 *  dengan KpiCard aslinya (baris label setinggi tile 32px,
 *  angka mt-3 leading-none 22px/30px, konteks pt-3 text-xs)
 *  supaya kepala Detail OLT dan kartu OLT Graph Data tidak
 *  melompat saat angka tiba. Satu sumber di sini mengikuti
 *  OltKpiRow, bukan ditulis ulang per halaman (putaran 119). */
export function OltKpiRowSkeleton({ flat = false, className = "" }: { flat?: boolean; className?: string }) {
  return (
    <div className={`${kpiGrid4Rata} ${className}`} aria-hidden>
      {Array.from({ length: 4 }, (_, i) => (
        <div key={i} className={`${cardShell} ${flat ? "" : "shadow-card"}`}>
          <div className="flex items-start justify-between gap-3">
            <div className="mt-1 h-3.5 w-20 bg-sunken" />
            <div className="size-8 shrink-0 rounded-md bg-sunken" />
          </div>
          {/* Nilai KpiCard leading-none: 22px mobile, 30px
              desktop; konteksnya pt-3 di semua ukuran. Bar
              h-5 dan mt-2 mobile lama membuat ubin 6px lebih
              pendek di ponsel (putaran 139). */}
          <div className="mt-3 h-[22px] w-24 bg-sunken sm:h-[30px]" />
          {/* Konteks Temperature dua baris (tanggal, lalu label
              sinkron + relatif, putaran 253): satu bar konteks
              lama membuat baris KPI menyusut saat data tiba
              karena tinggi barisnya ditentukan kartu Temperature
              (putaran 125). Distance antarbaris mt-0.5 seperti
              gap-y-0.5 MetaSegments bertumpuk aslinya (putaran 151). */}
          {i === 3 ? (
            <div className="mt-3">
              <div className="h-4 w-32 bg-sunken" />
              <div className="mt-0.5 h-4 w-28 bg-sunken" />
              {/* Konteks asli membungkus di kartu mobile sempit
                  (putaran 556): segmen "metrics sync · 10 min ago"
                  dua baris sampai viewport ±439px dan tanggalnya
                  ikut dua baris di bawah 387px, sehingga kartu
                  Temperature asli 170px di 390px dan 186px di
                  320px berbanding skeleton dua bar 154px, baris
                  KPI melompat 16-34px saat data tiba. Bar
                  tambahan setinggi pitch baris konteks 16px
                  (mt-0.5 + h-[14px]) tampil hanya di bawah ambang
                  bungkus terukur itu. */}
              <div className="mt-0.5 h-[14px] w-24 bg-sunken min-[440px]:hidden" />
              <div className="mt-0.5 h-[14px] w-20 bg-sunken min-[387px]:hidden" />
            </div>
          ) : (
            <div className="mt-3 h-4 w-28 bg-sunken" />
          )}
        </div>
      ))}
    </div>
  );
}
export function OltKpiRow({ onuCount, capacity, online, los, unknown, statusOnline, temperatureC, lastSyncAt, healthSyncAt = null, flat = false, className = "" }: {
  onuCount: number;
  /** Kapasitas total dari oltTotalCapacity (jumlah per PON, override menang); 0 berarti port PON belum terdeteksi. */
  capacity: number;
  online: number;
  los: number;
  unknown: number;
  statusOnline: boolean;
  temperatureC: number | null;
  lastSyncAt: string | null;
  /** Cap sinkron metrik (kesehatan) terbaru: kesegaran
      temperature dinilai dari ini, bukan kontak sinkron mana
      pun (putaran 289). */
  healthSyncAt?: string | null;
  flat?: boolean;
  className?: string;
}) {
  return (
    <div className={`${kpiGrid4Rata} ${className}`}>
      <KpiCard
        flat={flat}
        label="Total ONUs"
        value={nf.format(onuCount)}
        context={capacity > 0
          ? <span className="whitespace-nowrap">capacity <span className="font-mono-num">{nf.format(capacity)}</span></span>
          : "PON ports not detected yet"}
        icon={<Broadcast size={16} aria-hidden />}
      />
      <KpiCard
        flat={flat}
        label="Online"
        value={!statusOnline ? dashSr("unknown") : nf.format(online)}
        context={!statusOnline
          ? <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(unknown)}</span> unknown</span>
          : onuCount > 0
            ? <span className="whitespace-nowrap"><span className={strongInk}><PctValue value={(online / onuCount) * 100} decimals={1} /></span> of total</span>
            : "no ONUs yet"}
        icon={<Globe size={16} aria-hidden />}
        tint="up"
      />
      <KpiCard
        flat={flat}
        label="LOS"
        value={!statusOnline ? dashSr("unknown") : <span className={los > 0 ? "text-down" : undefined}>{nf.format(los)}</span>}
        context={!statusOnline ? "unknown" : los > 0 ? "fiber cable cut" : "no LOS"}
        icon={<LinkBreak size={16} aria-hidden />}
        tint={statusOnline && los > 0 ? "down" : "idle"}
      />
      {/* Temperature TempValue varian kpi (putaran 165): satuan 0,55em
          semibold keluarga KPI putaran 163, tak terbaca strip
          redup dari komponennya. */}
      <KpiCard
        flat={flat}
        label="Temperature"
        value={<TempValue kpi value={temperatureC} />}
        context={(healthSyncAt ?? lastSyncAt) ? (
          /* Dua baris pola PairedTime (putaran 253): absolut di
             atas, label sinkron + relatif di bawahnya. Tiga
             baris lama ("metrics sync" / tanggal / "just now")
             membuat kartu ini satu-satunya yang padat di bawah
             melawan tiga saudara berkonteks satu baris
             (tangkapan sebelum 253); baris kedua ±150px sans
             12px ("metrics sync · 45 min ago") muat di kartu
             tersempit ±230px dan membungkus jujur di ponsel.
             mt-auto KpiCard menjaga dasarnya sejajar. */
          <MetaSegments stacked segments={[
            <span key="t" className="font-mono-num">{fmtDateTime(healthSyncAt ?? lastSyncAt)}</span>,
            <span key="ago">{healthSyncAt ? (statusOnline ? "metrics sync" : "last metrics sync") : "last sync"} · <span className="font-mono-num">{fmtAgo(healthSyncAt ?? lastSyncAt)}</span></span>,
          ]} />
        ) : "never synced yet"}
        icon={<Thermometer size={16} aria-hidden />}
        tint="idle"
      />
    </div>
  );
}
