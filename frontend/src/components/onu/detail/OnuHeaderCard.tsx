/** Kartu kepala ONU Detail (Tahap 2A): blok `Status Device`, dan blok `Identitas`.
 *
 *  Strip identitas + navigasi jangkar 11 section DIHAPUS 2026-11-30 atas perintah
 *  pemilik (keputusan #7 dibalik, lihat DESIGN.md §15.6); info yang sama tetap ada
 *  di blok Identitas (OLT, ONU, SN) dan Status Device.
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx` (isi, urutan, dan perilaku tidak
 *  berubah). `OnuIdentityCard` tinggal di berkas ini karena ia pasangan grid
 *  `Identity | Network & Services`: halaman merender keduanya di dalam satu
 *  grid `lg:grid-cols-12`, jadi kartu identitas tidak dipisah ke berkas sendiri.
 */
import { CaretDown } from "@phosphor-icons/react";
import { insetCardShell } from "../../ui/Card";
import { useId, useState } from "react";
import { Link } from "react-router";
import { coordText, dashSr, fmt1, fmt2, fmtAgo, fmtDateTime, fmtTimeDay, oltDisplayName, orDashSr, kindIs, onuStatusIs, onuStatusKey, rxBucket, RX_BUCKETS, SignalSegments, statusLabel, validRxDbm } from "../../data";
import { MetaSegments, monoNowrap, mutedText11, mutedTextXs, unitMuted } from "../../crud";
import { IconTile } from "../../ui/KpiCard";
import { InfoTag, StatusBadge } from "../../ui/StatusBadge";
import { TitleIcon } from "../icons";
import type { OnuType } from "../../../lib/api";
import type { OnuModalState } from "../modals/OnuActionModals";
import { OnuHardwareRearPanel, type OnuTypeCatalogState } from "./OnuHardwareCard";
import {
  Block, configStateLabel, downCauseLabel, DRow, fmtDistance, fromMasterOrDescription,
  matchStateLabel, NONE, oltInactive, oltInactiveReason, onuOnline, orNone, stateTone, TRow,
} from "./shared";
import type { DetailWithVlans } from "./shared";

/** Satu kartu signal Rx (mock `.so-meter` versi baru): nama arah + badge bucket di atas,
 *  nilai mono besar di bawah. Lebar mengikuti grid dua kolom induknya. Bucket & warna
 *  tetap dari RX_BUCKETS bersama (tidak pernah dihitung ulang di halaman ini). */
export function RxBox({ title, value, status, lastSample, neutral }: {
  title: string; value: number | null; status: string;
  /** Rx arah upstream (OLT Rx 1310nm): ambang bucket adalah ambang Rx
   *  ONU, jadi nilai ini tampil netral tanpa label bucket dan tanpa
   *  signal bar, sama seperti Rx OLT di Configured. */
  neutral?: boolean;
  /** Sampel sah terakhir dari history signal: ditampilkan sebagai subteks
   *  saat nilai kini kosong, supaya strip tidak bertabrakan dengan grafik
   *  di halaman yang sama. Nilai utama tetap strip (patokan pemilik). */
  lastSample?: { value: number; at: string } | null;
}) {
  const b = neutral ? null : rxBucket(value);
  const meta = b ? RX_BUCKETS[b] : null;
  // No reading sah (validRxDbm bersama, termasuk artefak di luar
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
    /* Bantalan ubin metrik p-5 sm:p-6 setoken ubin KPI Detail OLT
       (KpiCard, Metric Monitoring): p-4 lama membuat ubin angka
       yang paling sering dibaca operator ini satu-satunya ubin
       metrik berangka besar yang 4-8px lebih sempit dari
       saudaranya, dan ruang napasnya kalah dari inset grafik
       p-5 sm:p-6 di kartu bawahnya (putaran 143). */
    <div className={`flex min-w-0 flex-col ${insetCardShell}`}>
      {/* flex-wrap: di 390px badge bisa turun baris — label tak pernah dipotong (mock).
          min-h dua baris di mobile dan satu baris badge mulai sm: kotak
          OLT netral tanpa badge tidak boleh mengangkat angkanya di atas
          baseline angka ONU (tangkapan putaran 91: -26,5 duduk lebih
          tinggi dari -21,9 dan dasar kotaknya kosong). items-start
          supaya judul kedua kotak tetap sejajar di baris pertama.
          Celah vertikal bungkus gap-y-2 (putaran 191): gap-1.5
          seragam memberi hanya 6px antara judul dan badge yang
          turun baris; min-h mobile naik ke 45px (judul 15 + celah
          8 + badge 22) supaya kedua kotak tetap sama tinggi. */}
      <div className="mb-1.5 flex min-h-[45px] flex-wrap items-start justify-between gap-x-1.5 gap-y-2 sm:min-h-[22px]">
        <span className="text-xs font-medium leading-tight text-muted">{title}</span>
        {/* Badge text-xs setoken pill TonePill/InfoTag: 10px lama
            satu-satunya teks UI di bawah skala token (min xxs
            11px untuk label sumbu), badge bucket ini teks status
            yang dibaca operator (putaran 161). Tinggi badge 22px
            tetap pas min-h sm di atas. */}
        {(!neutral || !validRxDbm(value)) && (
          <span className={`shrink-0 rounded-sm border border-subtle bg-surface px-1.5 py-0.5 text-xs font-semibold ${tone}`}>
            {meta ? meta.label : "No reading"}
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
        {/* Satuan sans 11px setoken OpticalBadge dan SpeedProfile
            (putaran 162): dBm mono text-xs lama satu-satunya satuan
            mono di antara satuan sans permukaan sebelahnya. */}
        {validRxDbm(value) && <span className={unitMuted}>dBm</span>}
      </div>
      {/* Baris bawah menempel dasar kotak (mt-auto): bar segmen ONU,
          keterangan netral OLT, dan sampel terakhir sejajar antar
          kotak walau tinggi isi keduanya beda. Kotak OLT ber bacaan
          sah tidak punya bar (ambang bucket adalah ambang Rx ONU),
          jadi baris bawahnya keterangan pendek itu, bukan ruang
          kosong dan bukan segmen tak menyala yang terbaca nol. */}
      <div className="mt-auto">
        {!neutral && <SignalSegments value={value} />}
        {neutral && (validRxDbm(value) || status === "los" || !lastSample) && (
          /* Bahasa pengguna, bukan jargon pengembang (putaran 95):
             bacaan ini terukur di sisi OLT, ambang bucket adalah
             ambang Rx ONU sehingga tidak ada label Baik/Lemah
             yang jujur untuknya. Keterangan ikut tampil saat
             tanpa bacaan dan tanpa baris sampel terakhir (ONU
             non-online yang belum pernah terbaca, terukur live
             putaran 570): syarat ber bacaan saja menyisakan
             baris bawah kotak OLT kosong berhadapan bar segmen
             kotak ONU di dasar grid yang sama, satu-satunya
             ubin metrik pasangan ini yang dasarnya kosong.
             Bila baris sampel terakhir tampil, keterangan ini
             mengalah supaya baris bawah tidak bertumpuk dua. */
          <p className="mt-2 text-[11px] leading-none text-muted">Measured at the OLT</p>
        )}
        {!validRxDbm(value) && status !== "los" && lastSample && (
          /* Kata sans, nilai dan waktu mono utuh sebaris: bentuk lama
             memono-kan seluruh baris termasuk kata "Last sample"
             dan mematahkan frasa di tengah nilai saat membungkus. */
          <p className={`mt-1 ${mutedText11}`}>
            <MetaSegments segments={[
              <span key="v" className="whitespace-nowrap">Last sample <span className="font-mono-num">{fmt1(lastSample.value)}</span> dBm</span>,
              <span key="t" className={monoNowrap}>{fmtTimeDay(lastSample.at)}</span>,
            ]} />
          </p>
        )}
      </div>
    </div>
  );
}

/** Satu sel metrik optik polos (Distance cable): label + nilai mono besar + satuan,
 *  tanpa badge bucket (tidak ada bucket untuk nilai ini). Kartu yang sama dengan
 *  RxBox supaya sel-sel grid optik sejajar (§5C). */
function OpticMetric({ title, value, unit, className = "" }: { title: string; value: string | null; unit?: string; className?: string }) {
  return (
    <div className={`min-w-0 ${insetCardShell} ${className}`}>
      <div className="mb-1.5">
        <span className="text-xs font-medium leading-tight text-muted">{title}</span>
      </div>
      <div className="flex items-baseline gap-1.5">
        <span className={`font-mono-num text-metric font-bold tracking-display ${value === null ? "text-muted" : "text-ink"}`}>
          {/* Strip distance not read yet bersalinan sr-only
              (putaran 211): ubin ini tanpa badge/catatan
              penjelas seperti RxBox, jadi strip polosnya
              tidak terumumkan pembaca layar. */}
          {value ?? dashSr("not read yet")}
        </span>
        {/* Satuan sans 11px setoken ubin Rx di atasnya. */}
        {value !== null && unit && <span className={unitMuted}>{unit}</span>}
      </div>
    </div>
  );
}

export function OnuHeaderCard(
  { d, specs, catalog, onCatalogRetry }:
  { d: DetailWithVlans; specs: OnuType | undefined;
    catalog?: OnuTypeCatalogState; onCatalogRetry?: () => Promise<unknown> | void },
) {
  // Baris Device bisa dilipat (prototipe): tertutup secara bawaan, kepala
  // memuat ringkasan kondisi fisik. Isi = panel port fisik + telemetri yang
  // sebelumnya tampil terbuka di blok Status Device. Badge status tetap
  // di kepala: admin_state disabled menang atas status device.
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const headId = useId();
  const statusKey = onuStatusKey(d);
  // No reading Rx tampil sama untuk semua status termasuk LOS
  // (keputusan pemilik 2026-12-04): status LOS terbaca dari pill
  // status di sebelahnya, bukan dari teks Rx.
  const rxText = validRxDbm(d.rx_power_dbm)
    ? `Rx ${fmt1(d.rx_power_dbm)} dBm`
    : "Rx: no reading";
  // Segmen angka+satuan (Rx, distance) tidak boleh patah di tengah saat
  // ringkasan membungkus di mobile: "603 m" pernah menyisakan "m"
  // sendirian di baris kedua. Angka mono, kata dan satuan sans
  // (putaran 163).
  const distParts = d.distance_m === null ? null : fmtDistance(d.distance_m).split(" ");
  const summaryParts: { text: string; node?: React.ReactNode; keep?: boolean; mono?: boolean }[] = [
    { text: "Physical condition and history" },
    // ONU Type mono seperti baris ONU Type kartu Informasi:
    // segmen ringkasan ini satu-satunya penyebutan tipe yang
    // masih sans (putaran 151).
    { text: d.onu_type ? d.onu_type : "type not registered yet", mono: !!d.onu_type },
    {
      text: rxText, keep: true,
      node: validRxDbm(d.rx_power_dbm)
        ? <>Rx <span className="font-mono-num">{fmt1(d.rx_power_dbm)}</span> dBm</>
        : rxText,
    },
    ...(distParts ? [{
      text: `distance ${fmtDistance(d.distance_m)}`, keep: true,
      node: <>distance <span className="font-mono-num">{distParts[0]}</span> {distParts[1]}</>,
    }] : []),
  ];
  // Sebab di pill terakhir-online hanya tampil bila menambah info di
  // luar label status di sebelahnya (status Dying Gasp tidak diulang
  // sebagai sebab "Dying Gasp" pada pill yang sama barisnya). Sebab yang
  // sama dengan statusnya sendiri (reason "los" pada status LOS) juga
  // tidak menambah info: pill status sudah berbunyi "cable/fiber cut",
  // jadi pill terakhir online cukup memuat waktunya.
  const cause = downCauseLabel(d);
  const statusText = statusLabel(statusKey);
  const showCause = !kindIs(d.last_down_reason, d.status) && !onuStatusIs(d.status, "los")
    && cause !== statusText && cause !== statusText.split(" · ")[0];
  return (
    <section id="device" className="entrance scroll-mt-14 overflow-hidden rounded-xl border border-subtle bg-surface">
      {/* Tombol tidak membungkus: konten membungkus di dalam wadah
          flex-1 dan chevron tetap menempel kanan (pola AccordionCard
          panel TR-069). Bentuk lama flex-wrap pada tombol membuat
          chevron turun sendirian ke baris terakhir di mobile
          (tangkapan putaran 57). Bantalan kartu pindah ke tombol
          supaya latar hover menutupi sebaris penuh seperti kepala
          akordeon TR-069 (hover:bg-subtle): hover hanya warna judul
          dan chevron lama membuat satu-satunya kepala lipat di
          halaman ini terbaca kurang bisa diklik dibanding kepala
          akordeon lain (putaran 115). Tinggi kartu tertutup tidak
          berubah: bantalan tombol sama dengan bantalan section lama. */}
      <button type="button" id={headId} onClick={() => setOpen(!open)} aria-expanded={open} aria-controls={panelId}
              className="group flex min-h-11 w-full items-start gap-x-2.5 px-5 py-4 text-left transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle active:bg-subtle active:scale-[0.99] sm:px-6 sm:py-5">
        <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2.5 gap-y-2">
        {/* Tile ikon yang sama dengan kepala Block lain (ONU Information,
            Status dan Layanan): kepala Device sebelumnya satu-satunya
            judul blok tanpa ikon dan dengan bantalan vertikal kartu
            penuh, sehingga baris tertutupnya terbaca kosong. */}
        <IconTile icon={<TitleIcon title="Device" />} size="sm" />
        <span className="text-lg font-semibold text-balance text-ink transition-colors duration-[var(--motion-hover)] ease-out group-hover:text-brand-text motion-reduce:transition-none">Device</span>
        <StatusBadge status={statusKey} reason={d.last_down_reason} withLabel />
        {/* ONU tidak online: terakhir online dan sebabnya tampil di kepala
            kartu, bukan hanya di telemetri (prototipe putaran 16-17).
            last_seen_at adalah waktu terakhir ONU online (backend hanya
            menyentuhnya untuk ONU online; ekspor CSV melabelinya
            "Last Online"), jadi istilahnya online, bukan terlihat:
            ONU yang belum pernah online tetap bisa terbaca distance dan
            inventarisnya dari device. */}
        {!onuOnline(d) && (
          <InfoTag>
            <MetaSegments segments={[
              d.last_seen_at
                ? <span key="t" className="whitespace-nowrap">Last online <span className="font-mono-num">{fmtDateTime(d.last_seen_at)}</span></span>
                : "Never been online",
              /* Relatif terlihat menyusul bahasa waktu berpasangan
                 (putaran 95): umur terakhir online terbaca tanpa
                 menghitung dari tanggalnya. */
              ...(d.last_seen_at ? [<span key="ago" className={monoNowrap}>{fmtAgo(d.last_seen_at)}</span>] : []),
              ...(showCause ? [<span key="c" className="break-words">{cause}</span>] : []),
            ]} />
          </InfoTag>
        )}
        {/* Ringkasan dua gabungan bertumpuk di bawah sm
            (putaran 95): empat segmen sebaris membuka baris bungkus
            mobile dengan pemisah yatim di depan "distance 1.15 km";
            dua gabungan ("Physical condition and history · ALL-ONT" dan
            "Rx -21.9 dBm · distance 1.15 km") turun utuh per baris.
            Pemisah di dalam gabungan kini MetaSegments bersarang
            (putaran 153), bukan peta inline berulang: pemisah
            menempel di akhir segmen sebelumnya dan nama tombol
            untuk pembaca layar tidak ikut membunyikan titiknya. */}
        <span className={`min-w-0 ${mutedTextXs}`}>
          <MetaSegments stackBelowSm segments={[
            <span key="g1"><MetaSegments segments={summaryParts.slice(0, 2).map((p) => (
              <span key={p.text} className={`${p.keep ? "whitespace-nowrap " : ""}${p.mono ? "font-mono-num" : ""}`}>{p.node ?? p.text}</span>
            ))} /></span>,
            <span key="g2"><MetaSegments segments={summaryParts.slice(2).map((p) => (
              <span key={p.text} className={`${p.keep ? "whitespace-nowrap " : ""}${p.mono ? "font-mono-num" : ""}`}>{p.node ?? p.text}</span>
            ))} /></span>,
          ]} />
        </span>
        </span>
        {/* Chevron sejajar baris judul (mt-1.5 = tengah baris pertama
            28px), bukan tengah seluruh kepala: pada ONU non-online
            pill terakhir-online membuat kepala mobile tiga baris dan
            chevron lama melayang di samping pill itu, jauh dari judul
            Device (tangkapan putaran 478; akordeon TR-069 menaruh
            chevron di baris judulnya). Desktop satu baris tidak
            berubah: tengah baris pertama sama dengan tengah kepala. */}
        <CaretDown size={16} aria-hidden
                   className={`mt-1.5 shrink-0 text-muted transition duration-[var(--motion-hover)] ease-out group-hover:text-brand motion-reduce:transition-none ${open ? "rotate-180" : ""}`} />
      </button>
      {open && (
        <div id={panelId} role="region" aria-labelledby={headId} className="px-5 pb-4 sm:px-6 sm:pb-5">
        <div className="flex flex-col gap-4 border-t border-line pt-4">
          {/* Panel port fisik dari katalog ONU Types (satu-satunya penurunan
              specs + port_configs ada di OnuHardwareRearPanel). */}
          <OnuHardwareRearPanel specs={specs} portConfigs={d.port_configs ?? null}
                                catalog={catalog} onCatalogRetry={onCatalogRetry}
                                online={onuStatusIs(d.status, "online") && !kindIs(d.admin_state, "disabled")} />
          {/* items-start: kartu Distance cable memeluk isinya, bukan
              meregang setinggi kartu telemetri enam baris di
              sebelahnya dan menyisakan ruang kosong di dasar
              bingkainya (kelas cacat kartu Informasi putaran 129,
              putaran 131). */}
          <div className="grid items-start gap-4 lg:grid-cols-2">
            <OpticMetric title="Cable distance" value={distParts ? distParts[0] : null} unit={distParts ? distParts[1] : undefined} />
            {/* Telemetri dalam satu kartu: label grid 140px, titik status kecil
                untuk nilai berstatus, nilai kosong "—" redup. */}
            {/* Bantalan mendatar inset telemetri mengikuti ubin
                Distance cable di sebelahnya (px-5 sm:px-6): px-4 lama
                membuat label telemetri mulai 4-8px lebih kiri dari
                label ubin pasangannya di baris grid yang sama
                (putaran 143). */}
            <div className="divide-y divide-line rounded-xl border border-subtle bg-subtle px-5 py-3.5 text-xs sm:px-6 sm:py-4">
              <TRow label="Software info">
                {d.software_version ? <span className="font-mono-num">{d.software_version}</span> : dashSr("version not read yet")}
              </TRow>
              <TRow label="Match status" dot={stateTone(d.match_state)}>{orDashSr(matchStateLabel(d.match_state), "status not read yet")}</TRow>
              <TRow label="Configuration status" dot={stateTone(d.config_state)}>{orDashSr(configStateLabel(d.config_state), "status not read yet")}</TRow>
              <TRow label="Laser bias">
                {d.bias_current_ma === null ? dashSr("not read yet") : (
                  <span className="whitespace-nowrap"><span className="font-mono-num">{fmt2(Number(d.bias_current_ma))}</span> <span className={unitMuted}>mA</span></span>
                )}
              </TRow>
              <TRow label="Last online">
                {d.last_seen_at ? (
                  <MetaSegments segments={[
                    <span key="t" className={monoNowrap}>{fmtDateTime(d.last_seen_at)}</span>,
                    <span key="ago" className={`${monoNowrap} text-muted`}>{fmtAgo(d.last_seen_at)}</span>,
                  ]} />
                ) : dashSr("no online event recorded yet")}
              </TRow>
              <TRow label="Last down">
                {d.last_down_at ? (
                  <MetaSegments segments={[
                    <span key="c" className="break-words">{downCauseLabel(d)}</span>,
                    <span key="t" className={`${monoNowrap} text-ink`}>{fmtDateTime(d.last_down_at)}</span>,
                    <span key="ago" className={`${monoNowrap} text-muted`}>{fmtAgo(d.last_down_at)}</span>,
                  ]} />
                ) : dashSr("no down event recorded yet")}
              </TRow>
            </div>
          </div>
        </div>
        </div>
      )}
    </section>
  );
}

export function OnuIdentityCard(
  { d, onuIf, onAction }:
  {
    d: DetailWithVlans; onuIf: string;
    onAction: (state: OnuModalState) => void;
  },
) {
  const meta = d.device_metadata ?? null;
  /* OLT nonaktif menolak Replace SN dan ONU Type 409
     (putaran 282); Location dan External ID murni database
     tetap jalan. */
  /* Label OLT berhost dari payload Detail ONU (backend putaran
     321): tautan identitas dan alasan terhalang menyebut OLT
     yang sama dengan pemilih OLT, tanpa memuat daftar OLT. */
  const oltLabel = oltDisplayName(d.olt_name, d.olt_host);
  const editBlocked = oltInactive(d) ? oltInactiveReason(oltLabel) : undefined;
  /* Tautan peta hanya bila pasangan koordinatnya benar-benar
     terbaca (putaran 394): penjaga !== null lama tetap
     menggambar tautan kosong beraria "null: open ..." saat
     kolom Decimal kosong atau di luar rentang bumi, karena
     coordText mengembalikan null untuk keduanya. */
  const locationText = coordText(d.latitude, d.longitude);
  // Tanpa h-full: items-start grid induk kalah oleh h-full (tinggi
  // 100% area grid) sehingga kartu tetap meregang setinggi kartu
  // Status dan menyisakan ruang kosong di dasar bingkainya
  // (tangkapan putaran 129; maksud putaran 121 belum tercapai).
  return (
        <Block title="ONU Information" sub="Connection and customer" id="identitas" className="lg:col-span-6"
               action={<span className={mutedTextXs}>ID: <span className="font-mono-num">{d.id}</span></span>}>
          <div className="flex flex-col">
            {/* Tautan nilai memakai pola tombol DRow (-my-2.5 py-2.5):
                kotak klik tepat 40px desktop (lg:min-h-10; leading 19px
                + padding 20px saja = 39px, probe putaran 68) tanpa
                meninggikan baris 28px, mobile 44px. Tautan teks polos
                hanya 19px (probe putaran 39). */}
            <DRow label="OLT" value={
              <Link className="-my-2.5 inline-flex min-h-11 items-center py-2.5 text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] lg:min-h-10" to={`/olt/${d.olt_id}`}>{oltLabel}</Link>
            } />
            {/* Interface ONU (gpon-onu_1/1/1:21) identifier
                teknis mono seperti serial number di kartu yang
                sama (putaran 151). */}
            <DRow label="ONU" value={
              <Link className="-my-2.5 inline-flex min-h-11 items-center py-2.5 font-mono-num text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] lg:min-h-10" to={`/configured?olt_id=${d.olt_id}`}>
                {onuIf}
              </Link>
            } />
            {/* Replace SN dan ONU Type bukan kind manager di
                backend (MANAGER_KINDS hanya delete, restore
                factory, move; PRD 3.7 memberi replace ke User
                sebagai kerja operasional): pensilnya tidak
                digerbang peran, sama seperti baris Location di
                bawahnya (putaran 281). */}
            {/* leading-[18px] tanpa py: chip setinggi 20px (18 + border 2)
                sehingga tombol nilai linkValue tepat 40px desktop dan
                44px mobile setoken baris DRow lain; py-0.5 lama dengan
                leading warisan 19px membuat chip 25px dan tombolnya
                45px di kedua ukuran, satu-satunya nilai kartu ini yang
                menembus kotak tombol 40/44px dan menggeser pitch baris
                mobile ke 60px berbanding 59px baris bertombol lain
                (terukur live putaran 553 ONU online: chip serial
                107x45px desktop dan mobile, nilai lain 40/44px). */}
            <DRow label="Serial Number" value={<span className="rounded-sm border border-line bg-sunken px-2 font-mono-num font-semibold leading-[18px] text-brand-text">{d.serial_number}</span>}
                  onEdit={() => onAction({ kind: "replace-sn" })} linkValue editBlockedReason={editBlocked} />
            {/* ONU Type kode mono seperti permukaan Configured
                dan Unconfigured; kosong tetap None sans
                (putaran 149). */}
            <DRow label="ONU Type" value={d.onu_type?.trim() ? <span className="font-mono-num">{d.onu_type.trim()}</span> : orNone(d.onu_type)}
                  onEdit={() => onAction({ kind: "onu-type" })} linkValue editBlockedReason={editBlocked} />
            <DRow label="Configuration preset" value={orNone(d.preset_name)} />
            {/* Customer Name: customer_name, fallback name (ONU 702: customer_name
                kosong di DB, name "Sdr Sulistyo Adhi Negoro" — tanpa fallback baris
                ini tampil "None"). Address: string description mentah (d.description)
                tidak lagi dipakai — hanya alamat hasil parse (meta?.address) bila
                backend mengirim device_metadata; bila master kosong dan metadata
                tidak ada, tampil "—". */}
            <DRow label="Customer Name" value={orNone(d.customer_name?.trim() ? d.customer_name : d.name)} onEdit={() => onAction({ kind: "location" })} linkValue />
            {/* Customer ID identifier mono seperti External ID
                di kartu yang sama; kosong tetap None sans, dan
                pensilnya membuka modal location yang sama
                supaya bisa diisi atau diubah dari sini
                (putaran 379, item 3 antrean test ONU). */}
            <DRow label="Customer ID" value={d.customer_id?.trim() ? <span className="font-mono-num">{d.customer_id.trim()}</span> : orNone(d.customer_id)}
                  onEdit={() => onAction({ kind: "location" })} linkValue />
            <DRow label="Address"
                  value={fromMasterOrDescription(d.address, meta?.address)}
                  onEdit={() => onAction({ kind: "location" })} linkValue />
            <DRow label="Contact" value={orNone(d.contact)} onEdit={() => onAction({ kind: "location" })} linkValue />
            <DRow label="Zone" value={fromMasterOrDescription(d.zone_name, meta?.zone)} onEdit={() => onAction({ kind: "location" })} linkValue />
            <DRow label="Splitter" onEdit={() => onAction({ kind: "location" })} linkValue value={
              d.splitter_name?.trim() ? (
                <MetaSegments segments={[
                  <span key="n" className="break-words">{d.splitter_name.trim()}</span>,
                  ...(d.splitter_port ? [<span key="p" className="whitespace-nowrap">port <span className="font-mono-num">{d.splitter_port}</span></span>] : []),
                ]} />
              ) : orNone(meta?.splitter)
            } />
            {/* Baris Sektor disembunyikan (keputusan #8, Tahap 5): nilainya selalu
                None karena belum ada kolomnya di master data Nexfiber, bukan
                penghilangan informasi. */}
            {/* External ID identifier mono seperti serial number
                di kartu yang sama; kosong tetap None sans
                (putaran 149). */}
            <DRow label="External ID" value={d.external_id?.trim() ? <span className="font-mono-num">{d.external_id.trim()}</span> : orNone(d.external_id)}
                  onEdit={() => onAction({ kind: "external-id" })} linkValue />
            <DRow label="Authorization date" value={
              /* Waktu berpasangan seperti permukaan lain (putaran
                 95): relatif terlihat sesudah absolutnya, segmen
                 utuh supaya bungkus baris mobile tidak membuka
                 baris dengan pemisah yatim. Relatif hanya untuk
                 registered_at device; tanggal hasil parse
                 description bukan cap ISO sehingga tidak dihitung
                 umurnya. */
              <MetaSegments segments={[
                d.registered_at
                  ? <span key="t" className={monoNowrap}>{fmtDateTime(d.registered_at)}</span>
                  : fromMasterOrDescription(null, meta?.authorized_on),
                ...(d.registered_at ? [<span key="ago" className={`${monoNowrap} text-muted`}>{fmtAgo(d.registered_at)}</span>] : []),
                ...(d.registered_by_name ? [<span key="by" className="text-muted">by {d.registered_by_name}</span>] : []),
                /* "History" pada acuan = tautan ke history ONU; di
                   Nexfiber history-nya ada di halaman Logs, dicari
                   lewat param `q` yang memang dipakai halaman itu.
                   Nama tautan menyebut sasarannya: "History" saja
                   di daftar tautan pembaca layar tidak mengatakan
                   history apa dan milik ONU mana. */
                <Link key="hist" className="-my-2.5 inline-flex min-h-11 items-center py-2.5 text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] lg:min-h-10" to={`/logs?q=${encodeURIComponent(d.serial_number)}`}
                      aria-label={`History: ONU activity ${d.serial_number}`}>
                  History
                </Link>,
              ]} />
            } />
            {/* Koordinat angka mono seperti permukaan koordinat
                lain; tautannya -my-2.5 py-2.5 setoken tautan
                nilai DRow lain (putaran 151). */}
            <DRow label="Location" value={locationText
              ? <a className="-my-2.5 inline-flex min-h-11 items-center py-2.5 font-mono-num text-brand-text transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:underline active:scale-[0.98] lg:min-h-10" target="_blank" rel="noreferrer"
                   aria-label={`${locationText}: open ONU ${d.serial_number} location in OpenStreetMap (new tab)`}
                   href={`https://www.openstreetmap.org/?mlat=${d.latitude}&mlon=${d.longitude}#map=17/${d.latitude}/${d.longitude}`}>
                  {locationText}
                </a>
              : NONE} onEdit={() => onAction({ kind: "location" })} />
          </div>
        </Block>
  );
}
