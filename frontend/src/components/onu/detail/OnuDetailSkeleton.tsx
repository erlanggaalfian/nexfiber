import { ChartSkeleton } from "../../data";
import { insetCardShell } from "../../ui/Card";
import { cardGrid2, skeletonTitle } from "../../crud";
import { blockHeadRow, onuCardShell } from "./shared";

/* Pitch baris DRow di bawah sm per baris, dihitung dari token
   DRow asli (py-1.5 12 + label lh19 + gap-y-1 4 + nilai):
   nilai bertombol linkValue/mata margin-box bersih 24px → 59;
   chip serial number bersih 24 → 59 (putaran 553); InfoTag VLAN 22 → 57; chip
   IpLink bersih 28 → 63; nilai polos 19 → 54. Satu pitch
   seragam 54px lama membuat kartu Informasi 57px dan kartu
   Status 36px lebih pendek dari aslinya di ponsel
   (putaran 151). Baris ID pelanggan ikut dicerminkan:
   tanpa baris itu kartu Informasi skeleton 28px lebih
   pendek di desktop dan 59px di ponsel dari aslinya
   (putaran 554). */
const INFO_ROWS = [
  "max-sm:min-h-[59px]", // OLT (tautan nilai)
  "max-sm:min-h-[59px]", // ONU (tautan nilai)
  "max-sm:min-h-[59px]", // Serial Number (chip dalam tombol)
  "max-sm:min-h-[59px]", // Tipe ONU
  "max-sm:min-h-[54px]", // Preset konfigurasi (polos)
  "max-sm:min-h-[59px]", // Nama pelanggan
  "max-sm:min-h-[59px]", // ID pelanggan
  "max-sm:min-h-[59px]", // Alamat
  "max-sm:min-h-[59px]", // Kontak
  "max-sm:min-h-[59px]", // Zone
  "max-sm:min-h-[59px]", // Splitter
  "max-sm:min-h-[59px]", // ID eksternal
  "max-sm:min-h-[59px]", // Tanggal otorisasi (tautan History)
  "max-sm:min-h-[54px]", // Lokasi (None; berkoordinat 59)
];
/* Tinggi sisipan grafik asli membungkus legenda dan kepala
   di lebar sempit (terukur live putaran 569 pada ONU online:
   traffic 584px di 320-340, 564 di 360-390, 524 di 408, 498
   di 428-460, 486 di sm sampai lg; signal 666 di 320, 606 di
   340, 586 di 360, 562 di 390-408, 542 di 428, 502 di 460,
   484 di sm sampai lg), sedangkan skeleton lama tetap
   500/480px di bawah sm dan 484/464px di sm sampai lg
   sehingga kartu grafik skeleton 146px lebih pendek dari
   aslinya di ponsel 390px dan 270px di 320px, isi di
   bawahnya melompat turun saat data tiba. min-h per rentang
   mencerminkan tinggi asli itu; di 480-639px dan desktop
   skeleton lama sudah dalam 26px dan 2px dari aslinya
   sehingga tidak diubah. */
const TRAFFIC_CHART_MIN_H =
  "max-[359px]:min-h-[584px] min-[360px]:max-[407px]:min-h-[564px] min-[408px]:max-[427px]:min-h-[524px] sm:max-lg:min-h-[486px]";
const SIGNAL_CHART_MIN_H =
  "max-[339px]:min-h-[666px] min-[340px]:max-[359px]:min-h-[606px] min-[360px]:max-[389px]:min-h-[586px] min-[390px]:max-[427px]:min-h-[562px] min-[428px]:max-[459px]:min-h-[542px] min-[460px]:max-sm:min-h-[502px] sm:max-lg:min-h-[484px]";
const SERVICE_ROWS = [
  "max-sm:min-h-[63px]", // IP Manajemen (chip IpLink; None 54)
  "max-sm:min-h-[59px]", // Profil TR-069
  "max-sm:min-h-[54px]", // Autentikasi (polos)
  "max-sm:min-h-[57px]", // VLAN terpasang (InfoTag)
  "max-sm:min-h-[59px]", // VLAN primer
  "max-sm:min-h-[59px]", // Mode ONU
  "max-sm:min-h-[63px]", // Setup WAN (chip IP WAN)
  "max-sm:min-h-[59px]", // Username PPPoE (tombol mata)
  "max-sm:min-h-[59px]", // Password PPPoE (tombol mata)
];

/* Skeleton Detail ONU mencerminkan tata letak aslinya (baris
   kepala, kartu Device, grid Informasi dan Status-Layanan,
   kartu grafik) dengan tumpukan space-y-6 dan bantalan kartu
   yang sama: baris generik lama membuat halaman melompat saat
   data tiba, pola cermin skeleton Dashboard putaran 110
   (putaran 111). Dipakai halaman Detail ONU dan fallback rute
   main.tsx supaya keduanya tidak menyimpang (putaran 151). */
export function OnuDetailSkeleton() {
  return (
    <div className="space-y-6" aria-busy>
      {/* Status memuat hanya untuk pembaca layar (pola skeleton
          Dashboard putaran 124): baris terlihat sebagai item
          pertama tumpukan membuat isi melompat ±40px saat data
          tiba (putaran 125). */}
      <p className="sr-only" role="status">Loading ONU details…</p>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-3" aria-hidden>
        <div className="h-5 w-28 bg-sunken max-lg:hidden" />
        {/* Tombol Refresh asli 44px di bawah lg dan 42px mulai
            lg (touchH, putaran 548): bar h-10 lama membuat baris
            kepala menyusut 4px di mobile (putaran 139) dan 2px
            di desktop. */}
        <div className="ml-auto h-[42px] w-44 rounded-md bg-sunken max-lg:h-11 max-md:w-full" />
      </div>
      <div className="rounded-xl border border-subtle bg-surface px-5 py-4 sm:px-6 sm:py-5" aria-hidden>
        {/* Baris kepala setinggi tile ikon 32px seperti tombol
            Device asli, dan ringkasan mobile bertumpuk dua
            baris di baris penuhnya: min-h-11 satu baris lama
            12px lebih tinggi di desktop dan ±28px lebih pendek
            di mobile (putaran 139). */}
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-2">
          {/* Blok tile mencerminkan IconTile sm kepala Device
              (24px rounded-md): blok 32px rounded-lg lama membuat
              baris kepala 8px lebih tinggi dari aslinya (tile 24,
              judul 22, kapsul status 24) sehingga kartu menyusut
              saat data tiba (putaran 145). */}
          <div className="size-6 shrink-0 rounded-md bg-sunken" />
          <div className="h-5 w-28 bg-sunken" />
          <div className="h-6 w-20 rounded-full bg-sunken" />
          <div className="h-4 w-64 max-w-full bg-sunken max-sm:hidden" />
          <div className="hidden max-sm:block max-sm:basis-full">
            <div className="h-4 w-56 max-w-full bg-sunken" />
            <div className="mt-1 h-4 w-40 max-w-full bg-sunken" />
          </div>
        </div>
      </div>
      <div className="grid items-start gap-6 lg:grid-cols-12" aria-hidden>
        {/* Jumlah baris dan pitch-nya mencerminkan DRow asli:
            Informasi ONU 14 baris; Status-Layanan blok Level
            signal Rx lalu 9 baris termasuk pasangan PPPoE.
            Pitch 44px sm sampai lg dan 28px di desktop; di
            bawah sm per baris (INFO_ROWS/SERVICE_ROWS).
            Hitungan lama (12 dan 10 baris tanpa blok Rx)
            membuat kartu Informasi melompat 28 sampai 54px
            dan kartu Status sekitar 110px saat data tiba
            (putaran 139, pitch ponsel putaran 151). */}
        {[{ rows: INFO_ROWS, rx: false }, { rows: SERVICE_ROWS, rx: true }].map((card, i) => (
          <div key={i} className={`${onuCardShell} lg:col-span-6`}>
            {/* Kepala mencerminkan Block aslinya: tile IconTile sm
                24px rounded-md (blok 32px rounded-lg lama 8px
                lebih tinggi dari baris kepala asli 24px), subjudul
                text-xs yang di mobile turun ke baris penuhnya
                (tanpa baris ini kartu mobile melompat turun 24px
                saat data tiba), dan meta ID Informasi ONU di kanan
                (putaran 145). */}
            <div className={blockHeadRow}>
              <div className="size-6 shrink-0 rounded-md bg-sunken" />
              <div className={skeletonTitle} />
              <div className="h-4 w-32 bg-sunken max-sm:order-3 max-sm:ml-[34px] max-sm:basis-full" />
              {i === 0 && <div className="ml-auto h-4 w-14 bg-sunken max-sm:order-2" />}
            </div>
            {card.rx && (
              <div className="mb-2">
                {/* gap-3 cermin kepala Level signal Rx asli
                    (putaran 223): kerangka meniru jarak kepala
                    aslinya supaya kartu tidak bergeser saat
                    data tiba. */}
                <div className="mb-1.5 flex items-center justify-between gap-3">
                  <div className="h-4 w-24 bg-sunken" />
                  <div className="h-4 w-28 bg-sunken" />
                </div>
                {/* Cermin ubin Rx asli: bantalan 48px desktop dan
                    40px mobile + kepala 22px (mobile 45px
                    bertumpuk, celah bungkus gap-y-2 putaran 191)
                    + mb-1.5 + metrik lh32 + baris
                    "Measured at the OLT" 19px + border 2px =
                    129px desktop, 144px mobile; 127/139 lama
                    2px lebih pendek (putaran 143, 151). */}
                <div className="grid grid-cols-2 gap-4">
                  {Array.from({ length: 2 }, (_, j) => (
                    <div key={j} className={`flex h-[129px] flex-col ${insetCardShell} max-sm:h-[144px]`}>
                      <div className="h-4 w-20 max-w-full bg-sunken" />
                      <div className="mt-3 h-8 w-20 max-w-full bg-sunken" />
                      <div className="mt-auto h-[5px] w-full bg-sunken" />
                    </div>
                  ))}
                </div>
              </div>
            )}
            {card.rows.map((pitch, j) => (
              <div key={j} className={`flex min-h-11 items-center gap-4 ${pitch} max-sm:flex-col max-sm:items-start max-sm:justify-center max-sm:gap-y-1 lg:min-h-7`}>
                <div className="h-4 w-28 shrink-0 bg-sunken" />
                <div className="h-4 w-44 max-w-full bg-sunken" />
              </div>
            ))}
          </div>
        ))}
      </div>
      {/* Kartu Status diagnostik di antara grid dan kartu grafik:
          tanpa cerminnya kartu grafik melompat turun setinggi
          kartu ini (±150px desktop, ±230px mobile) saat data
          tiba (putaran 139). */}
      <div className={onuCardShell} aria-hidden>
        {/* Kepala Status diagnostik kini SectionHeader bertile
            24px (putaran 163): cermin tile size-6 dan subjudul
            tampil penuh di mobile seperti aslinya yang turun
            sebaris penuh. */}
        <div className={blockHeadRow}>
          <div className="size-6 shrink-0 bg-sunken" />
          <div className="h-[22px] w-20 bg-sunken" />
          <div className="h-4 w-48 max-w-full bg-sunken max-sm:order-3 max-sm:basis-full" />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <div className="h-11 w-24 rounded-md bg-sunken lg:h-[42px]" />
          <div className="h-11 w-40 rounded-md bg-sunken lg:h-[42px]" />
          <div className="h-11 w-36 rounded-md bg-sunken lg:h-[42px]" />
          <div className="h-11 w-24 rounded-md bg-sunken lg:h-[42px]" />
          <div className="h-11 w-20 rounded-md bg-sunken lg:h-[42px]" />
          <div className="ml-auto h-11 w-[110px] rounded-md bg-sunken max-sm:w-full lg:h-[42px]" />
        </div>
        {/* Catatan asli membungkus tiga baris di mobile:
            satu bar lama membuat kartu menyusut saat data
            tiba (putaran 163). */}
        <div className="mt-2.5">
          <div className="h-4 w-96 max-w-full bg-sunken" />
          <div className="mt-1 hidden h-4 w-80 max-w-full bg-sunken max-sm:block" />
          <div className="mt-1 hidden h-4 w-56 max-w-full bg-sunken max-sm:block" />
        </div>
      </div>
      <div className={onuCardShell} aria-hidden>
        {/* Tile SectionHeader kartu grafik IconTile sm 24px
            rounded-md, bukan blok 32px rounded-lg lama
            (putaran 145). */}
        <div className="mb-3 flex items-center gap-2.5 border-b border-line pb-2.5">
          <div className="size-6 shrink-0 rounded-md bg-sunken" />
          <div className="h-5 w-48 bg-sunken" />
        </div>
        <div className={cardGrid2}>
          {Array.from({ length: 2 }, (_, i) => (
            /* Bantalan dan kepala dua baris mencerminkan ChartCard
               aslinya (p-5 sm:p-6, judul + rentang berjarak 10px):
               bantalan p-4 sm:p-5 dan kepala satu baris lama
               membuat kartu menyusut saat data tiba
               (putaran 113). Kepala dua baris setinggi aslinya:
               baris judul bertombol min-h-11 (42px desktop),
               lalu pemilih rentang min-h-11; bar h-4 dan h-9
               lama membuat inset 30px lebih pendek
               (putaran 119). Legenda traffic dua baris, signal
               satu baris, sumbu dummy mt-1 (putaran 151). */
            <div key={i} className={`${insetCardShell} ${i === 0 ? TRAFFIC_CHART_MIN_H : SIGNAL_CHART_MIN_H}`}>
              <div className="mb-3 flex flex-col gap-2.5">
                {/* Mobile: judul baris sendiri, tombol rata
                    kanan di baris berikutnya seperti ChartCard
                    asli (putaran 163). */}
                <div className="flex flex-wrap items-center gap-x-2 gap-y-2 lg:min-h-[42px]">
                  <div className="h-4 w-32 bg-sunken" />
                  <div className="ml-auto flex max-sm:basis-full max-sm:justify-end">
                    <div className="h-10 w-44 shrink-0 rounded-md bg-sunken max-lg:h-11" />
                  </div>
                </div>
                <div className="h-11 w-72 max-w-full rounded-full bg-sunken" />
              </div>
              <ChartSkeleton height="h-36" legendRows={i === 0 ? 2 : 1} />
              {/* Baris titik/ambang dan strip 88px di bawah
                  grafik asli ikut dicerminkan (putaran 163). */}
              <div className="mt-1 h-5 w-28 bg-sunken" />
              <div className="mt-2">
                <div className={skeletonTitle} />
                <div className="mt-1 h-5 w-56 max-w-full bg-sunken" />
                <div className="mt-1 h-2 rounded-full bg-sunken" />
                <div className="mt-1 h-5 w-32 max-w-full bg-sunken" />
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
