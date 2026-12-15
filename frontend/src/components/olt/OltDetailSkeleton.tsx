import type { CSSProperties } from "react";
import { OltKpiRowSkeleton } from "./OltKpiRow";
import { detailCardShell, tableCardShell, stripShell} from "../ui/Card";
import { AdvancedFormSkeleton } from "./OltNetworkTabs";
import { kpiGrid4Rata, skeletonTitle } from "../crud";

export const OLT_TABS = ["OLT Detail", "OLT Cards", "PON Ports", "Uplink", "VLAN", "ONU List", "IP Pools", "Remote ACL", "VoIP Profiles", "Monitoring", "Advanced"] as const;
export type OltTab = (typeof OLT_TABS)[number];
export const OLT_MANAGER_ONLY: OltTab[] = ["OLT Cards", "Uplink", "VLAN", "IP Pools", "Remote ACL", "VoIP Profiles", "Advanced"];
/** Nama tab sebelum penyelarasan prototipe, dipetakan ke tab barunya.
 *  Kunci dicocokkan tanpa peduli huruf besar-kecil dan slug Inggris lama
 *  (cards, pons, monitoring, ...) diterima: deep link tebakan tidak boleh
 *  jatuh diam-diam ke tab Detail OLT. Label Indonesia lama (sebelum UI
 *  Inggris 2026-12-09) juga diterima sebagai alias baca; nilai yang
 *  ditulis ke URL selalu label Inggris baru. */
const LEGACY: Record<string, OltTab> = {
  vlans: "VLAN",
  interfaces: "Uplink",
  konfigurasi: "OLT Detail",
  "detail olt": "OLT Detail",
  ringkasan: "OLT Detail",
  cards: "OLT Cards",
  "kartu olt": "OLT Cards",
  pons: "PON Ports",
  "port pon": "PON Ports",
  uplinks: "Uplink",
  onus: "ONU List",
  "daftar onu": "ONU List",
  "ip-pools": "IP Pools",
  "pool ip": "IP Pools",
  "remote-acls": "Remote ACL",
  "acl remote": "Remote ACL",
  "voip-profiles": "VoIP Profiles",
  "profil voip": "VoIP Profiles",
  advanced: "Advanced",
  lanjutan: "Advanced",
};

export function resolveOltTab(raw: string | null): OltTab | null {
  if (raw === null) return null;
  const exact = OLT_TABS.find((t) => t.toLowerCase() === raw.toLowerCase());
  return exact ?? LEGACY[raw.toLowerCase()] ?? null;
}

/* Pitch baris tabel per tab (isi sel tertinggi + bantalan td
   26px, dikurangi celah antarbar 4px) dan tinggi kartu mobile
   tabnya: bar h-[58px] seragam lama membuat tab berpitch 46px
   (Pool IP, ACL Remote) menyusut 16px per baris dan Port PON
   berpitch 77px membesar 15px per baris saat data tiba
   (putaran 151). */
const TABLE_PITCH: Partial<Record<OltTab, { bar: string; card: number }>> = {
  /* Kartu OLT mengikuti skeleton tabelnya sendiri (bar 59px dari
     pitch 63px putaran 179, kartu 193px putaran 139): nilai lama
     57/185 di cermin ini tertinggal dua sapuan sehingga tahap
     skeleton halaman 2px per baris dan 8px per kartu lebih
     pendek dari tahap skeleton tabelnya (putaran 181). */
  "OLT Cards": { bar: "h-[59px]", card: 193 },
  "PON Ports": { bar: "h-[94px] 2xl:h-[79px]", card: 262 },
  /* Kartu Uplink tipikal port tak bertautan 364px (catatan
     24px ikut terhitung, putaran 159; blok aksi mt-4
     putaran 170). */
  "Uplink": { bar: "h-[63px]", card: 364 },
  "VLAN": { bar: "h-[63px]", card: 223 },
  "ONU List": { bar: "h-[67px]", card: 138 },
  "IP Pools": { bar: "h-[43px]", card: 193 },
  "Remote ACL": { bar: "h-[43px]", card: 171 },
  "VoIP Profiles": { bar: "h-[45px]", card: 171 },
};

/* Skeleton Detail OLT mencerminkan tata letak aslinya (judul,
   blok kepala, baris KPI, strip kesehatan, tab pill, kartu isi
   tab) dengan bantalan dan ritme mb-6 yang sama: baris generik
   lama membuat halaman melompat saat data tiba, pola cermin
   skeleton Dashboard putaran 110 (putaran 111). Dipakai
   halaman Detail OLT dan fallback rute main.tsx supaya
   keduanya tidak menyimpang (putaran 151). */
export function OltDetailSkeleton({ tab, isManager }: { tab: OltTab; isManager: boolean }) {
  const pitch = TABLE_PITCH[tab] ?? { bar: "h-[59px]", card: 168 };
  /* Kartu Port PON baca-saja tanpa aksi setinggi 150px, bukan
     262px kartu pengelola (putaran 163, 170). */
  const cardH = tab === "PON Ports" && !isManager ? 150 : pitch.card;
  /* Bar Port PON pengelola mengikuti pitch terukur tabelnya
     (putaran 551): 111px sampai 1198px, 81px pada
     1199-1307px, 74px mulai 1308px; nilai lama 111px sampai
     2xl lalu 79px melebihkan skeleton 26-30px per baris di
     1199-1535px dan 5px per baris di 1600px. Baca-saja
     tetap pitch tabelnya. */
  const barH = tab === "PON Ports" && isManager ? "h-[111px] min-[1199px]:h-[81px] min-[1308px]:h-[74px]" : pitch.bar;
  return (
    <div aria-busy>
      {/* Status memuat hanya untuk pembaca layar (pola skeleton
          Dashboard putaran 124): baris terlihat + mb-5 lama
          menyusutkan halaman ±44px saat data tiba (putaran 125). */}
      <p className="sr-only" role="status">Loading OLT Detail…</p>
      {/* Baris BackLink desktop (min-h-11 + mb-1) di atas judul:
          tanpa baris ini isi desktop melompat turun 48px saat
          data tiba (putaran 151). */}
      <div className="mb-1 hidden h-11 items-center lg:flex" aria-hidden>
        <div className="h-[18px] w-32 bg-sunken" />
      </div>
      <div className="mb-6 flex min-h-12 items-center max-lg:min-h-0" aria-hidden>
        <div className="h-7 w-48 bg-sunken max-lg:hidden" />
      </div>
      <div className={`mb-6 ${detailCardShell}`} aria-hidden>
        {/* Lebar bar selebar isi aslinya (kapsul status ±86px,
            host ±112px, model ±72px) supaya baris kepala mobile
            tetap satu baris seperti aslinya; bar lama yang lebih
            lebar membungkus model ke baris kedua dan mendorong
            tombol turun. Baris sinkron mobile membungkus dua
            baris, tombol sm 44px di bawah lg (putaran 139).
            Tombol kepala hanya untuk pengelola: skeleton lama
            selalu menggambarnya sehingga baris kepala peran
            baca-saja 18px lebih tinggi dari aslinya
            (putaran 151). */}
        <div className="flex flex-wrap items-center gap-x-4 gap-y-3">
          {/* Baris nama OLT mobile (text-base lh24, putaran 601). */}
          <div className="w-full lg:hidden"><div className="h-6 w-32 max-w-full bg-sunken" /></div>
          <div className="h-6 w-[86px] rounded-full bg-sunken" />
          <div className="h-5 w-28 bg-sunken" />
          <div className="h-5 w-[72px] bg-sunken" />
          {/* Cermin baris aksi asli putaran 481: selebar kartu
              dan berbagi lebar sama di mobile. */}
          {isManager && (
            <div className="flex w-full flex-wrap gap-x-2 gap-y-3 sm:ml-auto sm:w-auto">
              <div className="h-10 w-36 flex-1 rounded-md bg-sunken max-lg:h-11 sm:flex-none" />
              <div className="h-10 w-28 flex-1 rounded-md bg-sunken max-lg:h-11 sm:flex-none" />
            </div>
          )}
        </div>
        <div className="mt-3 h-4 w-72 max-w-full bg-sunken" />
        {/* Baris sinkron kedua menempel tanpa celah seperti
            baris teks lh16 aslinya: mt-1 lama 4px berlebih
            (putaran 151). */}
        <div className="hidden h-4 w-40 max-w-full bg-sunken max-sm:block" />
      </div>
      <OltKpiRowSkeleton className="mb-6" />
      {/* Strip kesehatan asli membungkus lima butir text-sm
          lh18: bar h-5 lama 2px lebih tinggi per baris dan
          empat bar membungkus dua baris di ponsel padahal
          aslinya tiga (putaran 125, 151). */}
      <div className={`mb-6 ${stripShell}`} aria-hidden>
        <div className="flex flex-wrap gap-x-4 gap-y-2">
          <div className="h-[18px] w-36 bg-sunken" />
          <div className="h-[18px] w-28 bg-sunken" />
          <div className="h-[18px] w-44 bg-sunken" />
          <div className="h-[18px] w-24 bg-sunken" />
          <div className="h-[18px] w-56 bg-sunken" />
        </div>
      </div>
      {/* Bilah tab asli: pembungkus lengket rounded-xl bg-app
          py-2 + bantalan PillTabs px-1 pt-1/pb-1 + pill
          min-h-11 = 68px (putaran 151). Skeleton lama enam
          pill w-28 tanpa pita bg-app: terukur live putaran 573
          pengelola melihat 11 pill selebar 67-118px di pita
          bg-app selebar kolom, peran baca-saja 4 pill, jadi
          skeleton kini mencerminkan pita dan lebar pill per
          peran itu; tinggi total tetap 68px. */}
      <div className="mb-6 rounded-xl bg-app py-2" aria-hidden>
        <div className="flex gap-2 overflow-hidden px-1 py-1">
          {(isManager
            ? ["w-[95px]", "w-[94px]", "w-[95px]", "w-[72px]", "w-[67px]", "w-[118px]", "w-[83px]", "w-[106px]", "w-[111px]", "w-[98px]", "w-[93px]"]
            : ["w-[95px]", "w-[95px]", "w-[118px]", "w-[98px]"]
          ).map((w, i) => (
            <div key={i} className={`h-11 ${w} shrink-0 rounded-full bg-sunken`} />
          ))}
        </div>
      </div>
      {/* Kepala isi mencerminkan TabHead tab aktif: bar judul
          24px lama membuat isi tab beraksi (tombol md 42px,
          44px di bawah lg) melompat turun 18px dan tab
          berketerangan (Uplink, ACL Remote, Profil VoIP)
          kehilangan baris keterangannya (mt-1 + baris text-sm
          18px) saat data tiba. Tab tanpa aksi (Detail OLT,
          Kartu OLT, Port PON, Lanjutan) berkepala judul 22px
          saja; aksi Daftar ONU tautan 40px desktop/44px
          mobile; aksi Monitoring hanya untuk pengelola
          (putaran 145). */}
      <div className="mb-4" aria-hidden>
        {/* Celah bungkus mencerminkan TabHead (gap-x-2.5
            gap-y-3, putaran 193). */}
        <div className="flex flex-wrap items-center justify-between gap-x-2.5 gap-y-3">
          <div className="h-[22px] w-32 bg-sunken" />
          {(tab === "VLAN" || tab === "Uplink" || tab === "IP Pools" || tab === "Remote ACL" || tab === "VoIP Profiles" || (tab === "Monitoring" && isManager)) && (
            <div className="h-[42px] w-32 rounded-md bg-sunken max-lg:h-11" />
          )}
          {tab === "ONU List" && <div className="h-10 w-36 rounded-md bg-sunken max-lg:h-11" />}
        </div>
        {tab === "Uplink" && (
          <>
            <div className="mt-1 h-[18px] w-96 max-w-full bg-sunken" />
            <div className="mt-1 h-[18px] w-40 bg-sunken sm:hidden" />
          </>
        )}
        {tab === "Remote ACL" && (
          <>
            <div className="mt-1 h-[18px] w-full max-w-3xl bg-sunken" />
            <div className="mt-1 h-[18px] w-2/3 bg-sunken max-sm:w-full lg:hidden" />
            <div className="mt-1 h-[18px] w-1/2 bg-sunken sm:hidden" />
          </>
        )}
        {tab === "VoIP Profiles" && (
          <>
            <div className="mt-1 h-[18px] w-full max-w-2xl bg-sunken" />
            <div className="mt-1 h-[18px] w-3/5 bg-sunken md:hidden" />
          </>
        )}
      </div>
      {/* Isi skeleton mengikuti tab aktif dari URL: deep-link ke
          tab tabel/formulir lama tetap mencerminkan grid Detail
          OLT lalu melompat ke bentuk tab aslinya (putaran 125). */}
      {tab === "OLT Detail" ? (
        <>
        <div className={detailCardShell} aria-hidden>
          <div className="mb-4 h-5 w-36 bg-sunken" />
          {/* Butir MetaItem asli: label lh warisan 20px + mt-0.5
              + nilai lh18 = 40px; butir Status berpill 44px,
              butir Sinkron sebaris 40px di 2xl dan 58px saat
              membungkus di bawahnya (putaran 253). Bar label h-3 +
              nilai h-5 lama (36px) membuat grid desktop 28px
              dan mobile 40px lebih pendek (putaran 151). */}
          <div className="grid grid-cols-2 gap-x-4 gap-y-3 lg:grid-cols-5">
            {Array.from({ length: 10 }, (_, i) => (
              <div key={i}>
                {/* Label Versi device lunak dan Sinkron
                    metrik terakhir membungkus dua baris di
                    ponsel (putaran 163). */}
                <div className={i === 8 || i === 9 ? "h-10 w-28 max-w-full bg-sunken sm:h-5 sm:w-20" : "h-5 w-20 bg-sunken"} />
                {i === 2 ? (
                  <div className="mt-0.5 h-[22px] w-24 rounded-full bg-sunken" />
                ) : i === 9 ? (
                  /* Sinkron sebaris (putaran 253): satu baris
                     18px di 2xl, membungkus dua baris 36px di
                     bawahnya; dua bar bertumpuk lama mencerminkan
                     PairedTime bertumpuk yang sudah diganti. */
                  <div className="mt-0.5 h-9 w-56 max-w-full bg-sunken 2xl:h-[18px]" />
                ) : (
                  <div className="mt-0.5 h-[18px] w-24 bg-sunken" />
                )}
              </div>
            ))}
          </div>
        </div>
        {/* Kartu Pengaturan OLT (pengelola) dan pratinjau ONU di
            bawah Informasi ikut dicerminkan: skeleton lama
            berhenti di kartu Informasi sehingga halaman tumbuh
            ±900px saat data tiba dan pratinjau melompat turun
            melewati lipatan layar (putaran 159). Baris
            Pengaturan 17 baris (10 dasar + 7 tambahan) berpitch
            47px desktop dan 57px daftar mobile; pratinjau
            berbentuk TableCard tab Daftar ONU. */}
        {isManager && (
          <div className={`mt-6 ${detailCardShell}`} aria-hidden>
            <div className="mb-4 flex flex-wrap items-center justify-between gap-x-2.5 gap-y-3">
              <div className="h-5 w-36 bg-sunken" />
              <div className="h-[42px] w-36 rounded-md bg-sunken max-lg:h-11" />
            </div>
            <div className="hidden lg:block">
              <div className="h-[43px] border-b border-strong bg-subtle" />
              {/* Tanpa bantalan p-4: tabel Pengaturan asli
                  langsung dalam pembungkus gulir; bantalan lama
                  menambah 32px dari total asli 841px
                  (putaran 163). */}
              <div>
                {Array.from({ length: 17 }, (_, i) => (
                  <div key={i} className={`${i === 16 ? "mb-0 h-[46px]" : "mb-1 h-[43px]"} rounded-sm bg-sunken`} />
                ))}
              </div>
            </div>
            <div className="lg:hidden">
              {Array.from({ length: 17 }, (_, i) => (
                <div key={i} className="border-b border-subtle py-2.5 last:border-b-0">
                  <div className="h-5 w-32 max-w-full rounded-sm bg-sunken" />
                  <div className="mt-0.5 h-[18px] w-44 max-w-full rounded-sm bg-sunken" />
                </div>
              ))}
            </div>
            <div className="mt-4 h-4 w-96 max-w-full bg-sunken" />
          </div>
        )}
        <div className="mt-6" aria-hidden>
          <div className="mb-4 flex flex-wrap items-center justify-between gap-x-2.5 gap-y-3">
            <div className={skeletonTitle} />
            <div className="h-10 w-36 rounded-md bg-sunken max-lg:h-11" />
          </div>
          <section className={tableCardShell}>
            <div className="hidden h-[43px] border-b border-strong bg-subtle lg:block" />
            <div className="p-4 max-lg:p-0">
              <div className="mb-2 h-5 w-44 bg-sunken" />
              <div className="max-lg:grid max-lg:grid-cols-1 max-lg:gap-4 sm:max-lg:grid-cols-2">
                {Array.from({ length: 4 }, (_, i) => (
                  <div key={i} className="mb-1 h-[67px] rounded-sm bg-sunken max-lg:mb-0 max-lg:h-[164px] max-lg:rounded-xl" />
                ))}
              </div>
            </div>
          </section>
        </div>
        </>
      ) : tab === "Monitoring" ? (
        /* Tab Monitoring berbentuk grid empat ubin metrik lalu
           panel distribusi: baris tabel generik lama membuat
           isi melompat dari daftar ke grid saat data tiba
           (sisa putaran 125). */
        <div aria-hidden>
          <div className={`mb-6 ${kpiGrid4Rata}`}>
            {Array.from({ length: 4 }, (_, i) => (
              <div key={i} className={`flex flex-col ${detailCardShell}`}>
                {/* Label kpiLabel text-xxs setinggi 16px: bar
                    14px lama 2px lebih pendek per ubin
                    (putaran 159). */}
                <div className="h-4 w-20 bg-sunken" />
                {/* Nilai CPU/RAM text-xl (28px) lalu text-kpi
                    (36px) mulai sm; nilai panjang Uptime dan
                    Sinkron metrik 17px leading-snug membungkus
                    dua baris (47px) di ponsel dan text-xl
                    leading-snug satu baris (30px) mulai sm
                    (putaran 139, 159, 413). */}
                <div className={`mt-3 w-24 bg-sunken ${i < 2 ? "h-7 sm:h-9" : "h-[47px] sm:h-[30px]"}`} />
                {/* Dasar ubin menempel dasar seperti Metric asli
                    (mt-auto pt-3): bar 7px untuk CPU/RAM, baris
                    catatan 16px untuk Uptime dan Sinkron metrik.
                    Bar 8px seragam lama membuat baris ubin 10px
                    lebih pendek dari baris aslinya yang
                    ditentukan ubin bercatatan (putaran 159). */}
                <div className="mt-auto pt-3">
                  {i < 2
                    ? <div className="h-[7px] rounded-full bg-sunken" />
                    : <div className="h-8 w-40 max-w-full bg-sunken sm:h-4" />}
                </div>
              </div>
            ))}
          </div>
          <div className={detailCardShell}>
            {/* Judul Panel asli text-xs lh16 + pb-4: bar h-5
                lama 4px lebih tinggi (putaran 151). */}
            <div className="mb-4 h-4 w-32 bg-sunken" />
            <div className="h-3.5 rounded-md bg-sunken" />
            <div className="mt-4 flex flex-wrap gap-4">
              {/* Empat ubin status tipikal (Online, Offline,
                  Dying Gasp, LOS): tiga ubin lama membuat
                  baris kedua mobile berhenti di satu ubin
                  sebelum ubin keempat tiba (putaran 159). */}
              {/* Tinggi cermin naik 8px mengikuti bantalan ubin
                  p-5 (putaran 245). */}
              {Array.from({ length: 4 }, (_, i) => (
                <div key={i} className="h-[98px] min-w-[180px] flex-1 rounded-xl bg-sunken max-sm:min-w-0 max-sm:basis-[calc(50%-0.5rem)] sm:h-[88px] lg:h-[108px]" />
              ))}
            </div>
          </div>
        </div>
      ) : tab === "Advanced" ? (
        /* Tab Lanjutan berbentuk formulir grid interval lalu
           dua kartu sakelar: cermin bersama tab Lanjutan
           sendiri (putaran 125, 151). */
        <div className={detailCardShell} aria-hidden>
          <AdvancedFormSkeleton />
        </div>
      ) : (
        /* Tab tabel dicerminkan sebagai TableCard: bar thead
           42px, bar pitch baris tabnya, kartu mobile setinggi
           kartu tabnya, bilah cari Daftar ONU. Kartu
           berpadding dengan kepala dan bar 44px lama tidak
           berbentuk tabel mana pun di halaman ini
           (putaran 139). */
        <>
          {/* Bilah cari tab VLAN setoken bilah Daftar ONU
              (SearchField mb-5): cermin bilah lama hanya untuk
              Daftar ONU membuat tabel VLAN melompat turun 62px
              saat data tiba (putaran 145). */}
          {(tab === "ONU List" || tab === "VLAN") && (
            <div className="mb-5" aria-hidden>
              <div className="h-[42px] w-full rounded-md bg-sunken max-lg:h-11 sm:max-w-sm" />
            </div>
          )}
          <section className={tableCardShell} aria-hidden>
            <div className={`hidden border-b border-strong bg-subtle lg:block ${tab === "PON Ports" ? "h-[59px] min-[1321px]:h-[43px]" : tab === "Uplink" ? "h-[59px] 2xl:h-[43px]" : "h-[43px]"}`} />
            <div className="p-4 max-lg:p-0">
              {/* Baris teks status dan empat bar seperti skeleton
                  TableCard sesudah detail tiba: enam bar tanpa
                  teks lama bergeser 28px antar dua tahap
                  skeleton (putaran 163). */}
              <div className="mb-2 h-5 w-44 bg-sunken" />
              <div className="max-lg:grid max-lg:grid-cols-1 max-lg:gap-4 sm:max-lg:grid-cols-2">
                {Array.from({ length: 4 }, (_, i) => (
                  <div key={i} style={{ "--skel-card-h": `${cardH}px` } as CSSProperties}
                       className={`mb-1 ${barH} rounded-sm bg-sunken max-lg:mb-0 max-lg:h-[var(--skel-card-h)] max-lg:rounded-xl`} />
                ))}
              </div>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
