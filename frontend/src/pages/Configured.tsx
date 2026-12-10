/** Configured — PRD 3.4.5, wireframe DESIGN 12.5. Daftar ONU terkonfigurasi: cari, filter
 *  multi-pilih (tersimpan di URL), aksi massal, Ekspor CSV yang mengikuti filter aktif.
 *
 *  Semua tabel/dropdown/konfirmasi memakai komponen bersama di components/crud.tsx dan
 *  data.tsx — jangan menulis markup tabel/drawer sendiri di sini (itu yang membuat halaman
 *  kehilangan animasi MOTION 2, lihat bug UserManagement sebelumnya).
 *
 *  Bucket signal TIDAK dihitung di halaman ini: nilai dBm dirender lewat OpticalBadge dan
 *  filternya dikirim ke backend (app/core/signal.py). Satu definisi bucket saja.
 */
import { CaretDown, ListBullets, MagnifyingGlass } from "@phosphor-icons/react";
import { keepPreviousData, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { memo, useCallback, useEffect, useId, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { Confirm, FilterChip, FooterPager, MetaItem, MetaSegments, MobileCard, MultiFilter, PAGE_SIZES, DEFAULT_PAGE_SIZE, SearchField, TableCard, cardMetaGrid, cardTitle, cellSub, checkboxClass, focusFirstVisible, metaLabel, onuRowLink, orDashSr, wrapCenterRow, wrapRow, monoNowrap, toolbarRowCenter, monoBreak, monoStrong, mutedText, blockBreak, strongInk, titleSm, hoverTransition } from "../components/crud";
import { NoticeBanner, PageTitle, PairedTime, RX_BUCKETS, fmt1, nf, onuDisplayName, onuStatusKey, pluralUnit, ponLabel, profileLabel, reasonLabel, statusAccent, statusParts } from "../components/data";
import { OpticalBadge } from "../components/ui/OpticalBadge";
import { CountPill, StatusBadge } from "../components/ui/StatusBadge";
import { insetCardShell } from "../components/ui/Card";
import { Button, buttonClass } from "../components/ui/button";
import { PageFooter } from "../components/ui/Pagination";
import { MobileFilterHead } from "../components/ui/MobileFilterHead";
import {
  ApiError, api, download, qsMulti,
  type BulkActionResult, type Olt, type OltDetail, type OnuRow, type OnuType, type Page, type SpeedProfile,
  type Splitter, type Tr069Profile, type Vlan, type Zone,
} from "../lib/api";
import { useAuth } from "../lib/auth";
import { canonicalIdParam } from "../lib/pagination";
import { NONE } from "../components/onu/detail/shared";

/* Label filter status diturunkan dari peta status bersama
   (statusParts), bukan salinan kedua: daftar nilai tetap lokal
   karena hanya subset status yang bisa difilter di halaman ini. */
const STATUS_OPTIONS = ["online", "offline", "los", "dying_gasp", "power_off", "unknown"]
  .map((value) => ({ value, label: statusParts(value).short }));

/** Label bucket diambil dari RX_BUCKETS supaya tidak ada daftar bucket kedua. */
const SIGNAL_OPTIONS = [
  ...(["good", "fair", "weak", "critical"] as const).map((b) => ({
    value: b, label: RX_BUCKETS[b].label,
  })),
  { value: "los", label: "No reading" },
];


/* Filter layanan/akses (perintah pemilik 2026-12-09): nilai
   himpunan tertutup yang sama dengan gerbang backend. "none"
   pada kolom nullable berarti belum terisi. */
const CONFIG_METHOD_OPTIONS = [
  { value: "tr069", label: "TR-069" },
  { value: "omci", label: "OMCI" },
];
const WAN_MODE_OPTIONS = [
  { value: "pppoe", label: "PPPoE" },
  { value: "dhcp", label: "DHCP" },
  { value: "static", label: "Static" },
  { value: "bridging", label: "Bridging" },
  { value: "webpage", label: "Web page" },
  { value: "none", label: "None" },
];
const ONU_MODE_OPTIONS = [
  { value: "routing", label: "Routing" },
  { value: "bridging", label: "Bridging" },
  { value: "none", label: "None" },
];
const ADMIN_STATE_OPTIONS = [
  { value: "enabled", label: "Active" },
  { value: "disabled", label: "Inactive" },
  { value: "none", label: "None" },
];
const MGMT_IP_OPTIONS = [
  { value: "present", label: "Present" },
  { value: "none", label: "None" },
];
const WAN_REMOTE_OPTIONS = [
  { value: "active", label: "Active" },
  { value: "inactive", label: "Inactive" },
];

/** Filter yang disimpan di URL; multi = daftar, single = satu nilai. */
const MULTI_KEYS = ["status", "signal", "olt_id", "vlan_id", "zone_id", "splitter_id",
                    "download_speed_profile_id", "upload_speed_profile_id", "onu_type",
                    "config_method", "tr069_profile_id", "wan_mode", "onu_mode",
                    "admin_state", "pon_port_id", "mgmt_ip", "wan_remote"] as const;
type MultiKey = (typeof MULTI_KEYS)[number];

/** Kunci filter di dalam panel Filter lainnya: semua kunci multi
 *  selain OLT dan Status yang tampil di baris utama. Tombol panel
 *  menghitungnya supaya filter aktif di dalam panel tertutup tetap
 *  terbaca dari tombolnya (pola MultiFilter dan MobileFilterHead). */
const MORE_KEYS = MULTI_KEYS.filter((k) => k !== "status" && k !== "olt_id");

/** Nilai sah filter himpunan tertutup, cermin gerbang backend
 *  (onu_service: status/signal dan enam set layanan/akses, semua
 *  terbukti sama dengan opsi di atas): nilai asing dari tautan
 *  dalam dibuang saat parsing, bukan dikirim menjadi 422 yang
 *  mengosongkan daftar (pola sanitasi page/size, putaran 202). */
/** Kunci filter ber-id: nilainya dinilai kanonis IdInt backend
 *  (1..bigint) saat parsing alamat. Digit polos saja tidak
 *  cukup: ?olt_id=abc, olt_id=0, dan digit di atas bigint lama
 *  terkirim menjadi 422 yang mengosongkan daftar, dan nol di
 *  depan membuat chip mengaku id lain dari yang dinilai
 *  backend (putaran 270). */
const ID_FILTER_KEYS: ReadonlySet<MultiKey> = new Set([
  "olt_id", "vlan_id", "zone_id", "splitter_id",
  "download_speed_profile_id", "upload_speed_profile_id",
  "tr069_profile_id", "pon_port_id",
]);

/** Kunci filter ber-id yang menerima token "none" (kolom belum
 *  terisi) di backend: enam kunci list[str] di _canon multi-id
 *  onu_service. olt_id dan pon_port_id adalah list[IdInt] murni
 *  dan menolaknya. Kanonisasi id putaran 270 membuang "none"
 *  untuk keenamnya, sehingga opsi None pada filter VLAN, Zone,
 *  Splitter, profil speed, dan profil TR-069 tidak pernah
 *  menempel: memilihnya menulis ?vlan_id=none lalu parsing
 *  membuangnya lagi (putaran 272). */
const NONE_ID_FILTER_KEYS: ReadonlySet<MultiKey> = new Set([
  "vlan_id", "zone_id", "splitter_id",
  "download_speed_profile_id", "upload_speed_profile_id",
  "tr069_profile_id",
]);

/** Bentuk kanonis nilai filter onu_type, cermin _canon_type
 *  backend: spasi tepi dibuang, kosong, lebih dari 50 karakter,
 *  dan ber-kontrol dibuang di sini (backend menjawab 422 untuk
 *  ketiganya dan daftar terjebak galat yang coba-ulangnya tidak
 *  akan pernah berhasil), token "none" ditulis huruf kecil.
 *  Keberadaan namanya tetap dinilai backend (404 untuk nama
 *  hantu): katalog di sini bisa belum termuat atau tidak memuat
 *  string device yang sah backend, jadi nama berbentuk sah
 *  tidak dibuang dari frontend (putaran 272). */
const canonicalOnuTypeParam = (raw: string): string => {
  const name = raw.trim();
  /* Panjang dinilai per code point seperti backend: .length
     unit UTF-16 membuang nama 26 emoji yang sah di backend
     (putaran 272). */
  if (!name || [...name].length > 50 || /[\u0000-\u001f\u007f]/.test(name)) return "";
  return name.toLowerCase() === "none" ? "none" : name;
};

const CLOSED_FILTER_SETS: Partial<Record<MultiKey, ReadonlySet<string>>> = {
  status: new Set(STATUS_OPTIONS.map((o) => o.value)),
  signal: new Set(SIGNAL_OPTIONS.map((o) => o.value)),
  config_method: new Set(CONFIG_METHOD_OPTIONS.map((o) => o.value)),
  wan_mode: new Set(WAN_MODE_OPTIONS.map((o) => o.value)),
  onu_mode: new Set(ONU_MODE_OPTIONS.map((o) => o.value)),
  admin_state: new Set(ADMIN_STATE_OPTIONS.map((o) => o.value)),
  mgmt_ip: new Set(MGMT_IP_OPTIONS.map((o) => o.value)),
  wan_remote: new Set(WAN_REMOTE_OPTIONS.map((o) => o.value)),
};

type BulkAction = "reboot_onu" | "resync_onu" | "set_state" | "delete_onu";

const BULK_LABELS: Record<BulkAction, string> = {
  reboot_onu: "Reboot",
  resync_onu: "Resync",
  set_state: "Disable",
  delete_onu: "Delete",
};

type ConfiguredRowProps = {
  o: OnuRow;
  checked: boolean;
  onToggle: (serial: string, checked: boolean) => void;
  onNavigate: (id: number) => void;
};

/** Baris tabel + kartu mobile Configured, di-memo: tiap ketikan di kotak cari
 *  dan tiap poll 60 detik me-render ulang halaman, tapi data baris (identitas
 *  referensial dari cache React Query, structural sharing) tidak berubah —
 *  tanpa memo, 2×N elemen baris (tabel + kartu mobile) dihitung ulang tiap
 *  kali. Memo hanya berguna karena props-nya stabil: `o` dari cache,
 *  `checked` boolean, callback useCallback. Baris hanya me-render ulang bila
 *  datanya berubah atau checkbox-nya di-toggle. */
/* Metadata kartu mobile memakai MetaItem bersama dari crud.tsx,
   satu bahasa label/nilai dengan kartu Unconfigured dan Daftar ONU. */

/** Rx ONU lewat OpticalBadge bersama: nilai terukur menjadi kapsul
 *  bucket, tanpa bacaan tampil strip untuk semua status termasuk LOS
 *  (keputusan pemilik 2026-12-04). */
function RxValue({ o }: { o: OnuRow }) {
  return <OpticalBadge dbm={o.rx_power_dbm} status={onuStatusKey(o)} />;
}

/* Label pilihan dan badge Rx OLT satu sumber untuk kartu dan
   baris: dua salinan lama bisa menyimpang diam-diam
   (putaran 272). */
const pickLabelOf = (o: OnuRow) =>
  onuDisplayName(o) === o.serial_number ? o.serial_number : `${onuDisplayName(o)} (${o.serial_number})`;

function OltRxValue({ o }: { o: OnuRow }) {
  return (
    <OpticalBadge kind="neutral" title={o.olt_rx_power_dbm === null ? "Rx OLT: no reading" : `Rx OLT ${fmt1(Number(o.olt_rx_power_dbm))} dBm`}
      dbm={o.olt_rx_power_dbm === null ? null : Number(o.olt_rx_power_dbm)} />
  );
}

const ConfiguredCard = memo(function ConfiguredCard({ o, checked, onToggle, onNavigate }: ConfiguredRowProps) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const headId = useId();
  const statusKey = onuStatusKey(o);
  /* Sebab terakhir hanya masuk dropdown detail, dan hanya bila ONU tidak
     online serta sebabnya bukan nama statusnya sendiri: di muka kartu
     logo status sudah cukup menunjukkan keadaan (perintah pemilik
     2026-12-01), sebab lengkap tetap di halaman detail. */
  const showReason = o.status !== "online" && o.last_down_reason && o.last_down_reason !== o.status;
  const pon = ponLabel(o.slot, o.port, o.onu_index);
  /* Kotak pilih bernama pelanggan seperti kartunya, bukan serial number
     saja: daftar kotak centang pembaca layar terbaca sebagai deretan
     serial number tanpa tahu pelanggan mana yang dipilih. */
  const pickLabel = pickLabelOf(o);
  return (
    /* Bantalan kartu 20px dari MobileCard (p-5); jarak antar kartu 16px
       dari tray TableCard bersama, sama dengan daftar mobile lain. */
    <MobileCard onClick={() => onNavigate(o.id)} ariaLabel={`ONU details for ${onuDisplayName(o)}`} className={statusAccent(statusKey)}>
      {/* Muka kartu mengikuti prototipe: ikon status, nama + serial,
          checkbox pilih, chevron detail, lalu metadata Rx dan PON dua
          kolom berlabel kecil. Detail lain masuk dropdown chevron. */}
      <div className="flex items-start gap-3">
        <StatusBadge status={statusKey} reason={o.last_down_reason} withLabel={false} />
        <div className="min-w-0 flex-1">
          {/* Tiga baris: klaster checkbox+chevron 88px menyempitkan kolom nama,
              dua baris memotong nama panjang seperti "Bapak Gatot suharto
              (terminal Ngadirojo)" yang sebelumnya utuh. ONU tanpa nama
              (armada TGR) berjudul serial number lewat onuDisplayName, bukan
              strip yang tidak membedakan kartu satu dari lainnya. */}
          {/* break-words + title seperti nama di tabel desktop: nama
              token tunggal bergaris bawah ("Moch_amin_(rumah_pabrik)")
              tidak punya titik patah alami sehingga terpotong menyamping
              di kartu mobile tanpa cara membaca utuhnya. */}
          {/* Nama membungkus utuh tanpa clamp (putaran 212, pola
              serial number putaran 210): clamp 3 baris + title lama
              menyembunyikan ekor nama sangat panjang dari sentuh
              dan keyboard, padahal nama adalah judul kartu ini. */}
          <span className={`block ${cardTitle}`}>{onuDisplayName(o)}</span>
          {/* Serial Number membungkus penuh, bukan truncate + title:
              identitas kartu tidak boleh hilang sebagian di sentuh
              yang tidak punya hover untuk memulihkannya, pola
              serial number kartu Unconfigured (putaran 210). */}
          <span className={`${cellSub} ${monoBreak}`}>{o.serial_number}</span>
        </div>
        {/* Klaster kontrol kanan: checkbox dan chevron sama-sama target
            44px dan sejajar tengah, bukan checkbox menempel atas dengan
            chevron melayang di bawahnya. */}
        <div className="flex shrink-0 items-center">
          {/* duration token gerak + gerak-dikurangi setoken
              permukaan hover lain: label ini satu-satunya
              transisi rute fokus tanpa motion-reduce dan
              tanpa durasi eksplisit (putaran 184). */}
          <label className={`flex size-11 cursor-pointer items-center justify-center rounded-full ${hoverTransition} motion-reduce:transition-none hover:bg-subtle active:bg-subtle active:scale-[0.98] has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-fiber`} onClick={(e) => e.stopPropagation()}>
            <input
              className={checkboxClass}
              type="checkbox"
              aria-label={`Select ${pickLabel}`}
              checked={checked}
              onChange={(e) => onToggle(o.serial_number, e.target.checked)}
            />
          </label>
          {/* Nama chevron menyebut tindakannya dan berubah mengikuti
              keadaan: "Detail X" bertabrakan dengan nama kartu itu
              sendiri ("Detail ONU X", navigasi ke halaman detail),
              padahal chevron hanya membuka panel di tempat. */}
          <button
            type="button"
            id={headId}
            aria-expanded={open}
            aria-controls={panelId}
            aria-label={`${open ? "Hide" : "Show"} details for ${onuDisplayName(o)}`}
            onClick={(e) => { e.stopPropagation(); setOpen((v) => !v); }}
            /* Umpan tekan scale 0.98 setoken Button: chevron ini
               tombol ikon 44px yang tekannya hanya berganti latar
               (DESIGN §2.1, putaran 194). */
            className={`flex size-11 shrink-0 items-center justify-center rounded-full text-muted ${hoverTransition} motion-reduce:transition-none hover:bg-subtle active:bg-subtle active:scale-[0.98]`}
          >
            <CaretDown size={16} aria-hidden className={`transition-transform duration-[var(--motion-hover)] ease-out motion-reduce:transition-none ${open ? "rotate-180" : ""}`} />
          </button>
        </div>
      </div>
      <dl className={cardMetaGrid}>
        <MetaItem label="Rx ONU"><RxValue o={o} /></MetaItem>
        {/* Nama OLT sans seperti kolom OLT desktop, hanya label PON
            yang mono: seluruh nilai mono membuat nama OLT terbaca
            sebagai kode. */}
        {/* Label menyebut isinya seperti header tabel "OLT · PON":
            label "PON" lama memuat nama OLT juga, lalu panel di
            bawahnya mengulang OLT yang sama (putaran 124). */}
        {/* MetaSegments bersama (putaran 152): pemisah "·" inline
            lama bisa membuka baris bungkus nilai meta di sel
            setengah lebar; segmen bersama menempelkan pemisah di
            akhir nama OLT-nya. */}
        <MetaItem label="OLT · PON"><MetaSegments segments={[o.olt_name, <span className={monoNowrap}>{pon}</span>]} /></MetaItem>
      </dl>
      {open && (
        /* Region bernama tombol pembukanya, pola panel kartu Daftar
           ONU: tanpa ini panel terbuka tanpa nama bagi pembaca
           layar yang melompat antar region. */
        /* pt-4 setoken bagian berborder-t lain (kaki Ringkasan
           network Dashboard, bagian Tambah aturan TR-069):
           pt-3.5 lama membuat jarak garis ke meta pertama 14px,
           2px lebih rapat dari jarak mt-4 di atas garisnya dan
           dari semua bagian berborder-t sekeluarganya
           (putaran 224). */
        <div id={panelId} role="region" aria-labelledby={headId} className="mt-4 animate-[entrance-rise_var(--motion-hover)_ease-out] border-t border-subtle pt-4 motion-reduce:animate-none">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-3">
            {/* Waktu persis terlihat dengan relatif di bawahnya
                lewat PairedTime bersama (putaran 100, pola kartu
                Unconfigured): title hover tidak terjangkau
                sentuhan di kartu mobile. */}
            <MetaItem label="Seen" mono>
              <PairedTime iso={o.last_seen_at} />
            </MetaItem>
            {/* Nilai kosong strip redup orDash, satu bahasa dengan kartu
                Daftar ONU: strip string polos tampil sewarna tinta
                seperti data. */}
            {/* Tipe kode mono seperti subbaris tabel desktop (tipe
                panjang bertanda hubung membungkus di tanda hubungnya,
                bukan dipaksa sebaris meluber); splitter memakai
                SplitterName bersama (kode mono, keterangan lokasi
                sans), bukan nama utuh mono (putaran 88). */}
            <MetaItem label="ONU Type" mono>{orDashSr(o.onu_type, "type not read yet")}</MetaItem>
            <MetaItem label="VLAN" mono>{orDashSr(o.vlan_number, "no VLAN yet")}</MetaItem>
            <MetaItem label="Rx OLT">
              <OltRxValue o={o} />
            </MetaItem>
            <MetaItem label="Splitter">{o.splitter_name ? <SplitterName name={o.splitter_name} /> : NONE}</MetaItem>
            {/* Zone satu keluarga identitas master dengan Splitter:
                kosongnya None, bukan strip (blok identitas Detail ONU). */}
            <MetaItem label="Zone">{o.zone_name ? o.zone_name : NONE}</MetaItem>
            {showReason && (
              /* Sebab adalah prosa, bukan angka mono (sama seperti
                 kartu Daftar ONU): membungkus sebagai kalimat. */
              <MetaItem label="Reason" className="col-span-2">{reasonLabel(o.last_down_reason)}</MetaItem>
            )}
          </dl>
        </div>
      )}
    </MobileCard>
  );
});

/* Nama splitter berlabel lokasi ("WNG-01B0313-depan pasar ngadirojo"):
   kode ODP tampil mono tegas, keterangan lokasinya muted sesudah
   pemisah, supaya mata menangkap kode dulu. Teks utuh tetap tampil
   dan membungkus (tidak dipotong), title memuat nama penuh. */
function SplitterName({ name }: { name: string }) {
  const m = /^([A-Za-z]{2,5}-?\d+[A-Za-z]?\d*)(?:-(.+))?$/.exec(name.trim());
  /* Baris utama text-sm dan keterangan text-xs setoken pasangan
     identitas di sel sebelah (nama text-sm, subbaris text-xs):
     warisan 14px rata lama membuat keterangan lokasi seukuran
     kodenya dan pasangan ini satu-satunya pasangan sel tabel
     rute fokus tanpa hierarki ukuran (putaran 222). Di kartu
     mobile MetaItem sudah 13px, jadi baris utama tidak berubah
     dan keterangan menjadi subbaris 12px seperti subbaris lain. */
  if (!m) return <span className="block text-sm break-words">{name}</span>;
  // Dua baris seperti pasangan nama/serial number di sel sebelah:
  // kode ODP mono utuh di baris pertama, keterangan lokasi muted
  // di baris kedua. Segmen sebaris lama menyisakan pemisah "·"
  // menggantung di awal baris kedua pada sel sempit (tangkapan
  // putaran 90: "TGR-01B0502 / · pertigaan arah poko").
  return (
    <>
      <span className="block text-sm font-mono-num font-medium whitespace-nowrap text-ink">{m[1]}</span>
      {m[2] && <span className={`${cellSub} break-words`}>{m[2]}</span>}
    </>
  );
}

const ConfiguredRow = memo(function ConfiguredRow({ o, checked, onToggle, onNavigate }: ConfiguredRowProps) {
  const pickLabel = pickLabelOf(o);
  return (
    <tr
      /* content-visibility: baris di luar viewport dilewati rendernya.
       * Windowing TableCard sudah membatasi mount 50 baris per langkah, tapi
       * saat scroll jauh jumlah baris ter-mount tetap tumbuh. Estimasi 71px =
       * pitch baris aslinya (tautan identitas min-h-11 44px + bantalan sel
       * 26px + garis bawah 1px, sama dengan pitch skeleton tabel
       * ini; terukur 71px putaran 156); estimasi 56px lama
       * membuat tinggi gulir menyusut 15px per baris belum ter-render
       * sehingga thumb scrollbar melompat saat baris pertama tampil.
       * `auto` mengingat tinggi asli setelah pertama tampil, jadi baris
       * nama 2-baris tidak melompat (putaran 152). */
      style={{ contentVisibility: "auto", containIntrinsicSize: "auto 71px" }}
      className="cursor-pointer"
      data-kb-row
      onClick={() => onNavigate(o.id)}
    >
      <td className="text-center" onClick={(e) => e.stopPropagation()}>
        {/* Seluruh sel adalah target klik, bukan hanya kotak 20px:
            label memenuhi bantalan sel lewat margin negatif sebesar
            padding .tbl, jadi area klik menutup sel penuh tanpa
            meninggikan baris (min-h-11 lama membuat baris 70px dan
            header 71px, jauh di atas tabel lain yang 43px). */}
        <label className="flex cursor-pointer items-center justify-center -my-[0.8125rem] -mx-[0.875rem] px-[0.875rem] py-[0.8125rem] has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-fiber">
          <input
            className={checkboxClass}
            type="checkbox"
            aria-label={`Select ${pickLabel}`}
            checked={checked}
            onChange={(e) => onToggle(o.serial_number, e.target.checked)}
          />
        </label>
      </td>
      <td className="text-center">
        {/* Kolom Status tabel ini ikon-saja (permintaan user 2026-10-28):
         * keterangan lengkap tetap ada di title (hover mouse) dan sebagai
         * nama aksesibel lingkaran ikon untuk pembaca layar —
         * withLabel={false} memakai keduanya lewat StatusBadge, tanpa
         * tooltip kustom. Kartu mobile halaman ini juga ikon-saja
         * (pola kartu mobile pemilik: ikon status + aksen tepi), sebab
         * putusnya terbaca di panel detail kartu. */}
        <StatusBadge status={onuStatusKey(o)}
                     reason={o.last_down_reason} withLabel={false} />
      </td>
      {/* Nama/OLT/splitter/zone dibungkus span block break-words
          (permintaan user 2026-10-28): nama TIDAK boleh dipotong
          "..." — teks panjang dilanjutkan ke baris bawah. Di layout
          tabel auto, max-w menahan kolom melebar, dan break-words
          memecah kata panjang (mis. nama ODP) bila perlu. title
          dipertahankan sebagai info tambahan saat hover. */}
      {/* Identitas berpasangan (dokumen §5.3, Tahap 3 Precision Utility):
          nama pelanggan semibold 13-14px di atas, SN + tipe ONU mono-num
          muted di bawah — satu kolom, tanpa menghilangkan satu pun titik
          data (kolom "Serial number" lama dilebur ke sini; sortir server
          tetap sort=serial). */}
      <td className="text-left">
        {/* Nama + serial number satu tautan pembuka detail, pola Daftar
            ONU: sebelumnya baris ini hanya bisa dibuka klik mouse
            (tr onClick) dan shortcut j/k, pengguna Tab tidak pernah
            menemukan tautan ke Detail ONU di tabel desktop.
            stopPropagation supaya klik tautan tidak ikut memicu
            onClick baris dan menavigasi dua kali. */}
        <Link to={`/onu/${o.id}`} data-kb-open
              onClick={(e) => e.stopPropagation()}
              className={onuRowLink}>
          {/* Nama tinta seperti judul baris Logs dan Perlu
              perhatian Dashboard, cobalt hanya saat hover:
              cobalt permanen di 50 nama sehalaman menghabiskan
              satu aksen sebagai warna teks massal (putaran 124). */}
          {/* Warna hover memudar setoken transisi latar baris
              tabelnya (putaran 188, pola judul Perlu perhatian
              Dashboard). */}
          <span className={`${blockBreak} ${titleSm} transition-colors duration-[var(--motion-hover)] ease-out group-hover:text-brand-text group-hover:underline motion-reduce:transition-none`}>
            {onuDisplayName(o)}
          </span>
          <span className={cellSub}>
            <MetaSegments segments={[
              <span className={monoNowrap}>{o.serial_number}</span>,
              /* Tipe panjang membungkus di tanda hubungnya:
                 nowrap lama meluber untuk tipe bentuk panjang
                 (ONU-type-eth-4-pots-2-catv-0) di kolom Nama
                 lebar lg; serial tetap utuh sebaris. */
              ...(o.onu_type ? [<span className={monoBreak}>{o.onu_type}</span>] : []),
            ]} />
          </span>
        </Link>
      </td>
      <td className="text-left">
        {/* OLT dan PON bersegmen MetaSegments bersama seperti subbaris
            nama di sebelahnya: pemisah teks lepas lama bisa menggantung
            di ujung baris saat nama OLT panjang membungkus (putaran 94).
            Warna pemisah tetap faint lewat className akar segmen. */}
        <span className="block max-w-44">
          <MetaSegments className="text-faint" segments={[
            <span className={strongInk}>{o.olt_name}</span>,
            <span className={`${monoNowrap} text-muted`}>{ponLabel(o.slot, o.port, o.onu_index)}</span>,
          ]} />
        </span>
      </td>
      <td className={`text-right ${monoStrong} text-ink`}>{orDashSr(o.vlan_number, "no VLAN yet")}</td>
      <td className="hidden text-left lg:table-cell">
        <span className={blockBreak}>
          {o.splitter_name ? <SplitterName name={o.splitter_name} /> : NONE}
        </span>
      </td>
      <td className="hidden text-left text-muted lg:table-cell">
        <span className={blockBreak}>
          {o.zone_name ? o.zone_name : NONE}
        </span>
      </td>
      {/* Rx ONU lewat OpticalBadge bucket (satu definisi RX_BUCKETS);
          Rx OLT kapsul netral bentuk sama tanpa bucket (ambang bucket
          adalah ambang 1490nm, bukan 1310nm). Null tampil strip. */}
      <td className="text-right font-mono-num">
        <RxValue o={o} />
      </td>
      <td className="hidden text-right lg:table-cell">
        <OltRxValue o={o} />
      </td>
    </tr>
  );
});

export function Configured() {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { isManager } = useAuth();
  const [picked, setPicked] = useState<string[]>([]);
  const [showMoreFilters, setShowMoreFilters] = useState(false);
  const [bulk, setBulk] = useState<BulkAction | null>(null);
  /* Nota job sebagai baris status (kotak + semibold, bobot yang sama dengan
   * banner sebagian gagal di Dashboard): warn bila ada gagal atau error,
   * netral bila semua job berhasil dibuat. */
  const [note, setNote] = useState<{ text: string; warn: boolean } | null>(null);
  const [downloadError, setDownloadError] = useState("");

  /* Batas backend daftar ONU: q maksimal 200 karakter dan page
     maksimal 10000. Nilai di atasnya menjawab 422 dan penjepit
     halaman-ke-terakhir tidak pernah jalan karena datanya tidak
     pernah tiba, jadi keduanya dijepit di sanitasi dan ditulis
     ulang ke alamat oleh normalisasi di bawah (putaran 268).
     q berkarakter kontrol ditolak clean_search_term backend
     422, jadi q utuh dibuang di sini; batas 200 dinilai per
     code point supaya pasangan surrogate tidak terbelah.
     Spasi tepi dibiarkan: backend memangkasnya sendiri dan
     memangkas di sini memakan spasi yang sedang diketik di
     tengah kata pencarian berikutnya (putaran 272). */
  const rawQ = params.get("q") ?? "";
  const q = [...rawQ].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 200).join("");
  // Sanitasi page/size seperti Logs: NaN/nol/negatif -> 1, size di luar
  // PAGE_SIZES bersama -> DEFAULT_PAGE_SIZE. Tanpa ini ?page=abc dulu
  // jadi NaN dan dikirim ke backend (422), dan ?size=7 membuat footer
  // "1–7 dari N" padahal backend tetap memotong sesuai size-nya.
  const rawPage = Number(params.get("page") ?? 1);
  const page = Number.isFinite(rawPage) && rawPage >= 1 ? Math.min(10000, Math.floor(rawPage)) : 1;
  const rawSize = Number(params.get("size") ?? DEFAULT_PAGE_SIZE);
  const size = PAGE_SIZES.includes(rawSize) ? rawSize : DEFAULT_PAGE_SIZE;
  // Kotak cari controlled + debounce 300ms: sebelumnya input uncontrolled
  // (defaultValue) sehingga Reset (setParams kosong) tidak mengosongkan kotak,
  // dan tiap ketikan langsung memicu query baru.
  const [searchText, setSearchText] = useState(q);
  useEffect(() => { setSearchText(q); }, [q]);
  useEffect(() => {
    if (searchText === q) return;
    const t = setTimeout(() => patch({ q: searchText }), 300);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchText]);
  const multi = useMemo(() => {
    const out = {} as Record<MultiKey, string[]>;
    for (const k of MULTI_KEYS) {
      /* Duplikat (?status=los&status=los) menjadi satu: backend
         mengkanonisasi dedupe, tetapi chip dan hitungan filter
         aktif menggandakannya. Nilai himpunan tertutup di luar
         set sah dibuang di sini supaya tautan basi tidak
         mengirim 422 (putaran 202). Nilai id dikanonisasi
         (ID_FILTER_KEYS) dan tiap daftar dibatasi 200 nilai,
         batas max_length daftar backend (putaran 270). */
      const seen = new Set<string>();
      const closed = CLOSED_FILTER_SETS[k];
      const isId = ID_FILTER_KEYS.has(k);
      out[k] = params.getAll(k).flatMap((raw) => {
        /* Token "none" dinilai tanpa peka huruf seperti backend
           (value.lower() == "none") lalu ditulis kanonis huruf
           kecil; bentuk "NONE" lama lolos parsing mentah lalu
           chipnya tidak cocok opsi mana pun (putaran 272). */
        const v = isId
          ? (NONE_ID_FILTER_KEYS.has(k) && raw.toLowerCase() === "none" ? "none" : canonicalIdParam(raw))
          : k === "onu_type" ? canonicalOnuTypeParam(raw) : raw;
        /* Dedupe onu_type tanpa peka huruf seperti backend
           (katalog unik per lower(name)): "F609" dan "f609"
           lama menjadi dua chip untuk satu filter yang sama
           (putaran 272). */
        const dedupeKey = k === "onu_type" ? v.toLowerCase() : v;
        if (!v || seen.has(dedupeKey)) return [];
        seen.add(dedupeKey);
        return !closed || closed.has(v) ? [v] : [];
      }).slice(0, 200);
    }
    return out;
  }, [params]);

  function patch(next: Record<string, string | string[] | number | undefined>, resetPage = true) {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(next)) {
      p.delete(k);
      if (Array.isArray(v)) v.forEach((item) => p.append(k, item));
      else if (v !== undefined && v !== "") p.set(k, String(v));
    }
    if (resetPage) p.delete("page");
    setParams(p, { replace: true });
    /* Pilihan massal hanya dilepas saat filter, pencarian, atau
       ukuran halaman berubah (resetPage): berpindah halaman server
       saja tidak boleh membuang pilihan halaman sebelumnya diam
       diam, operator memilih lintas halaman untuk satu aksi massal
       (putaran 126). Bar aksi massal menyebut total pilihannya,
       jadi pilihan lintas halaman tetap terlihat hitungannya. */
    if (resetPage) setPicked([]);
    /* Nota hasil aksi (ekspor, aksi massal) menilai pilihan dan
       filter sebelumnya: filter, pencarian, atau ukuran halaman
       yang berubah membuatnya basi di atas daftar baru, jadi
       dilepas bersama pilihan (putaran 128). Pindah halaman
       saja mempertahankannya, sama seperti pilihan. */
    if (resetPage) { setNote(null); setDownloadError(""); }
  }

  const filterQuery = { q, page, size, ...multi };
  const onus = useQuery({
    queryKey: ["onus", filterQuery],
    queryFn: () => api<Page<OnuRow>>(`/api/onus${qsMulti({ ...filterQuery, sort: "serial" })}`),
    refetchInterval: 60_000,  // DESIGN 13: auto-refresh 60 detik
    placeholderData: keepPreviousData,
  });
  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts"), staleTime: 300_000 });
  const vlans = useQuery({ queryKey: ["vlans"], queryFn: () => api<Vlan[]>("/api/vlans"), staleTime: 300_000 });
  const zones = useQuery({ queryKey: ["zones"], queryFn: () => api<Zone[]>("/api/zones"), staleTime: 300_000 });
  const splitters = useQuery({
    queryKey: ["splitters"], queryFn: () => api<Splitter[]>("/api/splitters"),
    staleTime: 300_000,
  });
  const profiles = useQuery({
    queryKey: ["speed-profiles"], queryFn: () => api<SpeedProfile[]>("/api/speed-profiles"),
    staleTime: 300_000,
  });
  const onuTypeCatalog = useQuery({
    queryKey: ["onu-types"], queryFn: () => api<OnuType[]>("/api/onu-types"),
    staleTime: 300_000,
  });
  const tr069Profiles = useQuery({
    queryKey: ["tr069-profiles"], queryFn: () => api<Tr069Profile[]>("/api/settings/tr069/profiles"),
    staleTime: 300_000,
  });
  /* Opsi port PON dari detail OLT dalam scope: diambil hanya
     saat panel filter terbuka atau chip port PON aktif, supaya
     muat halaman biasa tidak membayar detail semua OLT. Kunci
     query sama dengan halaman Detail OLT, jadi cache terbagi. */
  const ponDetails = useQueries({
    queries: (olts.data ?? []).map((o) => ({
      queryKey: ["olts", o.id, "detail"],
      queryFn: () => api<OltDetail>(`/api/olts/${o.id}`),
      staleTime: 300_000,
      enabled: showMoreFilters || multi.pon_port_id.length > 0,
    })),
  });
  const ponOptions = useMemo(() => {
    const out: { value: string; label: string }[] = [];
    (olts.data ?? []).forEach((o, i) => {
      for (const p of ponDetails[i]?.data?.pon_ports ?? []) {
        /* OLT nonaktif ditandai seperti select Unconfigured:
           ONU-nya berstatus beku dan tabel tidak punya kolom
           Seen untuk membaca kebekuannya (putaran 272). */
        out.push({ value: String(p.id), label: `${o.name}${o.is_active ? "" : " (inactive)"} ${p.slot}/${p.port}` });
      }
    });
    return out;
  }, [olts.data, ponDetails]);
  const ponLoading = ponDetails.some((d) => d.isPending && d.fetchStatus !== "idle");
  const ponError = ponDetails.find((d) => d.isError)?.error?.message ?? null;

  const exportCsv = useMutation({
    /* Percobaan ekspor baru membatalkan nota dan galat download
       sebelumnya: nota "Ekspor CSV selesai" lama tidak boleh tetap
       tampil selagi ekspor berikutnya berjalan (putaran 132, pola
       onMutate runBulk putaran 128). */
    onMutate: () => { setNote(null); setDownloadError(""); },
    mutationFn: () => download(
      `/api/onus/export.csv${qsMulti({ ...filterQuery, page: undefined, size: undefined, sort: "serial" })}`,
      "onu.csv",
    ),
    /* Sukses ekspor dinyatakan sebagai nota status: download yang
       mulai diam-diam tidak memberi tahu pengguna keyboard dan
       pembaca layar bahwa berkasnya sudah dibuat. */
    onSuccess: (name) => { setDownloadError(""); setNote({ text: `CSV export completed, the ${name} file was downloaded.`, warn: false }); },
    onError: (e: Error) => { setNote(null); setDownloadError(e.message); },
  });

  /* Aksi set_state massal mengikuti keadaan pilihan: semua terpilih sudah
   * nonaktif (admin_state disabled) berarti maksudnya mengaktifkan kembali,
   * bukan mengirim job nonaktif yang tidak mengubah apa pun. Pilihan
   * campuran tetap Nonaktifkan. Hanya baris halaman tampil yang diketahui
   * keadaannya; pilihan dari halaman lain membuat hitungan tidak lengkap
   * dan jatuh ke Nonaktifkan. */
  const pickedRows = (onus.data?.items ?? []).filter((o) => picked.includes(o.serial_number));
  const bulkEnable = picked.length > 0 && pickedRows.length === picked.length
    && pickedRows.every((o) => o.admin_state === "disabled");
  const bulkLabel = (a: BulkAction) => (a === "set_state" ? (bulkEnable ? "Enable" : "Disable") : BULK_LABELS[a]);

  const runBulk = useMutation({
    /* Percobaan baru membatalkan nota aksi sebelumnya: banner
       lama tidak boleh tetap menilai percobaan yang sedang
       berjalan (putaran 128). */
    onMutate: () => setNote(null),
    mutationFn: (action: BulkAction) =>
      api<BulkActionResult>("/api/onus/bulk", {
        method: "POST",
        /* confirm:true wajib di server untuk bulk destruktif
           (delete/reboot/nonaktif, putaran 274 A274-5): mutasi
           ini hanya jalan dari dialog konfirmasi bulk. */
        json: { serials: picked, action, ...(action === "set_state" ? { enabled: bulkEnable } : {}),
          ...(action === "delete_onu" || action === "reboot_onu" || (action === "set_state" && !bulkEnable) ? { confirm: true } : {}) },
      }),
    onSuccess: (r) => {
      // Tanpa optimistic update (AGENTS.md): baris baru berubah setelah job selesai.
      setNote({
        text: `${nf.format(r.queued)} ${pluralUnit("job", r.queued)} created${r.failed ? `, ${nf.format(r.failed)} failed: ${
          r.items.filter((i) => i.error).map((i) => `${i.serial_number} (${i.error})`).join("; ")}` : "."}`,
        warn: r.failed > 0,
      });
      setBulk(null);
      setPicked([]);
      qc.invalidateQueries({ queryKey: ["onus"] });
      /* Bar aksi massal lepas bersama pilihan yang dikosongkan, dan
         tombol pemicu dialog ikut hilang: fokus kembali ke isian
         cari, bukan jatuh ke body. */
      requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
    },
    /* Galat tampil di dialog konfirmasi yang masih terbuka
       (error di bawah), dekat tombol pemicunya; nota halaman
       baru diisi saat dialog ditutup supaya kegagalan yang sama
       tidak diumumkan dua kali sekaligus (putaran 128). */
  });

  const rows = onus.data?.items ?? [];
  const total = onus.data?.total ?? 0;
  const pages = Math.max(Math.ceil(total / size), 1);
  // Clamp page ke halaman terakhir bila total menyusut (pola yang sama dengan Logs).
  useEffect(() => {
    if (onus.data && page > pages) patch({ page: pages }, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onus.data, page, pages]);
  /* Alamat dibangun ulang dari whitelist kunci yang halaman ini
     kenal dengan nilai tersanitasi satu kemunculan: nilai tak
     sah (page=abc, size=7, filter asing/duplikat) ditulis ulang
     seperti pola putaran 132/202, dan kunci asing (sort, state,
     foo) serta duplikat tunggal (q=a&q=b) ikut dibuang supaya
     alamat tidak mengaku sortir atau saringan yang tidak
     diterapkan halaman (putaran 272). Normalisasi bukan
     perubahan filter, jadi pilihan dan nota tidak dilepas. */
  useEffect(() => {
    const clean = new URLSearchParams();
    if (q !== "") clean.set("q", q);
    if (params.get("page") !== null) clean.set("page", String(page));
    if (params.get("size") !== null) clean.set("size", String(size));
    for (const k of MULTI_KEYS) multi[k].forEach((v) => clean.append(k, v));
    if (clean.toString() !== params.toString()) setParams(clean, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  /* Set untuk cek `checked` per baris O(1) (bukan `picked.includes` O(n) per
   * baris), dan callback toggle/navigasi stabil supaya memo baris tidak batal
   * tiap render — toggle memakai functional setState jadi identitasnya tetap
   * walau `picked` berubah; hanya baris yang checkbox-nya berubah yang
   * me-render ulang. */
  const pickedSet = useMemo(() => new Set(picked), [picked]);
  /* Pilih semua berarti semua baris halaman tampil terpilih, bukan
     jumlah pilihan sama dengan jumlah baris: pilihan lintas
     halaman membuat keduanya berbeda (putaran 126). */
  const allPicked = rows.length > 0 && rows.every((r) => pickedSet.has(r.serial_number));
  const somePicked = rows.some((r) => pickedSet.has(r.serial_number));
  const togglePick = useCallback((serial: string, checked: boolean) => {
    setPicked((prev) => (checked ? [...prev, serial] : prev.filter((s) => s !== serial)));
  }, []);
  const goOnu = useCallback((id: number) => { navigate(`/onu/${id}`); }, [navigate]);

  const labelFor = (key: MultiKey, value: string) => {
    if (value === "none") return "None";
    /* Daftar opsi yang gagal dimuat menjawab "#id" seperti cabang
       pon_port_id di bawah: data undefined sesudah galat bukan
       "Loading…" selamanya untuk chip filter yang aktif
       (putaran 262). */
    const find = <T extends { id: number }>(list: T[] | undefined, isError: boolean, name: (t: T) => string) => {
      if (list === undefined) return isError ? `#${value}` : "Loading…";
      const hit = list.find((x) => String(x.id) === value);
      return hit ? name(hit) : "Not found";
    };
    switch (key) {
      case "status": return STATUS_OPTIONS.find((o) => o.value === value)?.label ?? "Not found";
      case "signal": return SIGNAL_OPTIONS.find((o) => o.value === value)?.label ?? "Not found";
      case "olt_id": return find(olts.data, olts.isError, (o) => o.is_active ? o.name : `${o.name} (inactive)`);
      case "vlan_id": return find(vlans.data, vlans.isError, (v) => `VLAN ${v.vlan_id}`);
      case "zone_id": return find(zones.data, zones.isError, (z) => z.name);
      case "splitter_id": return find(splitters.data, splitters.isError, (s) => s.name);
      case "download_speed_profile_id": return find(profiles.data, profiles.isError, (p) => p.name);
      case "upload_speed_profile_id": return find(profiles.data, profiles.isError, (p) => p.name);
      case "config_method": return CONFIG_METHOD_OPTIONS.find((o) => o.value === value)?.label ?? "Not found";
      case "tr069_profile_id": return find(tr069Profiles.data, tr069Profiles.isError, (p) => p.name);
      case "wan_mode": return WAN_MODE_OPTIONS.find((o) => o.value === value)?.label ?? "Not found";
      case "onu_mode": return ONU_MODE_OPTIONS.find((o) => o.value === value)?.label ?? "Not found";
      case "admin_state": return ADMIN_STATE_OPTIONS.find((o) => o.value === value)?.label ?? "Not found";
      case "pon_port_id": {
        const hit = ponOptions.find((o) => o.value === value);
        if (hit) return hit.label;
        /* "Loading…" hanya selagi daftar OLT/detail PON benar-benar
           berjalan (termasuk opsi sebagian termuat); galat
           menjawab "#id" seperti opsi yatim MultiFilter, bukan
           mengaku memuat selamanya atau "Not found" untuk
           port yang mungkin ada di OLT yang detailnya gagal
           (putaran 202). */
        if (olts.isPending || ponLoading) return "Loading…";
        if (olts.isError || ponError) return `#${value}`;
        return "Not found";
      }
      case "mgmt_ip": return MGMT_IP_OPTIONS.find((o) => o.value === value)?.label ?? "Not found";
      case "wan_remote": return WAN_REMOTE_OPTIONS.find((o) => o.value === value)?.label ?? "Not found";
      default: return value;
    }
  };
  const chipTitle: Record<MultiKey, string> = {
    status: "Status", signal: "Signal", olt_id: "OLT", vlan_id: "VLAN", zone_id: "Zone",
    splitter_id: "Splitter", download_speed_profile_id: "Download Profile", upload_speed_profile_id: "Upload Profile",
    onu_type: "ONU Type", config_method: "Configuration method", tr069_profile_id: "TR-069 Profile",
    wan_mode: "WAN Mode", onu_mode: "ONU Mode", admin_state: "Admin status",
    pon_port_id: "PON Port", mgmt_ip: "Management IP", wan_remote: "WAN Remote Access",
  };
  const activeChips = MULTI_KEYS.flatMap((k) => multi[k].map((v) => ({ key: k, value: v })));
  const moreActiveCount = MORE_KEYS.reduce((n, k) => n + multi[k].length, 0);
  /* Filter status hanya lewat MultiFilter "Status" (perintah pemilik
   * 2026-12-02: baris pill cepat Semua/Online/LOS/Down/PowerDown/Unknown/
   * Attenuation Tinggi dihapus). Semantiknya tidak berubah: LOS = status los
   * (FO cut), Down = offline, PowerDown = dying_gasp + power_off,
   * attenuation tinggi = filter Signal Fair+Weak+Critical di Filter lainnya.
   * Tautan Dashboard ?status=... tetap jalan dan tercermin di dropdown
   * Status + chip filter aktif. */
  // Opsi tipe = gabungan katalog + nilai yang muncul di baris. Mengganti opsi
  // sepenuhnya dengan katalog TIDAK aman: Onu.onu_type adalah string bebas
  // (nama katalog saat authorize, tapi bisa juga tipe pending/legacy seperti
  // "ALL-ONT"), sehingga tipe di luar katalog akan hilang dari filter dan
  // tidak bisa dipilih lagi. Gabungan ini memperbaiki keterbatasan lama
  // (opsi hanya dari halaman aktif) tanpa menghilangkan tipe yang sudah ada.
  const onuTypes = useMemo(
    () => [...new Set([
      ...(onuTypeCatalog.data ?? []).map((t) => t.name),
      ...rows.map((r) => r.onu_type).filter((t): t is string => !!t),
    ])].map((t) => ({ value: t, label: t })),
    [onuTypeCatalog.data, rows],
  );

  /* Kontrol filter dipakai dua cabang (DRY, tanpa salinan logika): desktop
   * inline, mobile isian cari terlihat + sisanya di MobileFilterHead.
   * Keduanya terikat state yang sama (searchText/multi/showMoreFilters/
   * patch) sehingga perilaku filter identik — hanya wadahnya yang berbeda
   * di bawah 768px. Fungsi render biasa (bukan komponen) supaya tidak
   * me-remount dan input cari tidak kehilangan fokus saat mengetik. */
  /* Reset semua filter: satu fungsi untuk tombol "Reset filters" di
     toolbar dan di keadaan kosong. */
  const resetFilters = () => {
    setSearchText("");
    setParams(new URLSearchParams(), { replace: true });
    /* Reset adalah perubahan filter penuh, jadi pilihan massal dan
       nota hasil aksi ikut dilepas seperti patch(resetPage):
       melewati patch membuat pilihan dan nota ekspor filter lama
       bertahan di atas daftar tanpa filter (putaran 132). */
    setPicked([]);
    setNote(null);
    setDownloadError("");
    /* Tombol reset melepas dirinya sendiri (chip dan keadaan kosong
       hilang sesudah daftar terisi lagi): fokus kembali ke isian
       cari yang terlihat, bukan jatuh ke body. */
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };

  /* Isian cari terpisah dari kontrol lain (putaran 100): di mobile
     ia selalu terlihat di atas kepala Filter seperti Log dan
     Unconfigured, bukan tersembunyi di dalam panel lipat — mencari
     pelanggan di 2.304 ONU adalah aksi pertama halaman ini.
     Desktop tetap satu baris cari + filter. Elemen yang sama
     dirender dua cabang (satu disembunyikan CSS), terikat state
     yang sama seperti cabang filterControls lama. */
  const searchField = (
    /* Placeholder pendek supaya utuh di lebar mobile: bentuk
       "serial number" lama terpotong di tepi kanan isian 390px
       (tangkapan sebelum putaran 254); cakupan utuhnya tetap
       disebut aria-label. */
    <SearchField value={searchText} onChange={setSearchText} maxLength={200}
                 placeholder="Search name, serial, address…" ariaLabel="Search ONUs by name, serial number, or address"
                 wrapperClassName="relative min-w-56 flex-1 max-sm:basis-full sm:max-w-md" />
  );
  const resetButton = (activeChips.length > 0 || q) ? (
    <Button variant="quiet" onClick={resetFilters}>
      Reset filters
    </Button>
  ) : null;
  /* Sufiks id per cabang: restControls dirender dua kali
     (toolbar desktop dan MobileFilterHead), jadi id panel
     tanpa sufiks ganda di DOM dan aria-controls menunjuk id
     ambigu (putaran 124). */
  const restControls = (showReset: boolean, idSuffix: string) => (
    <>
      <MultiFilter label="OLT" value={multi.olt_id} onChange={(v) => patch({ olt_id: v })}
        loading={olts.isPending} error={olts.error?.message ?? null} onRetry={() => olts.refetch()} retryBusy={olts.isFetching}
        options={(olts.data ?? []).map((o) => ({ value: String(o.id), label: o.is_active ? o.name : `${o.name} (inactive)` }))} />
      <MultiFilter label="Status" value={multi.status} onChange={(v) => patch({ status: v })}
        options={STATUS_OPTIONS} />
      {/* md (42px), sejajar isian cari dan MultiFilter di baris yang sama;
          sm 36px membuat tombol ini tampak tenggelam di antara keduanya
          (tangkapan putaran 48). */}
      {/* Filter aktif di dalam panel terbaca dari tombolnya juga
          saat panel tertutup (brandSoft + hitungan, pola
          MultiFilter dan MobileFilterHead): tombol polos lama
          menyembunyikan lima belas filter aktif di balik panel
          tertutup dan hanya chip di bawahnya yang mengakuinya
          (putaran 198). */}
      <Button variant={moreActiveCount ? "brandSoft" : "secondary"} onClick={() => setShowMoreFilters((v) => !v)} aria-expanded={showMoreFilters} aria-controls={`configured-filter-lainnya-${idSuffix}`}
              aria-label={moreActiveCount ? `More filters, ${nf.format(moreActiveCount)} selected` : "More filters"}>
        {showMoreFilters ? "Hide filters" : "More filters"}{moreActiveCount ? ` · ${moreActiveCount}` : ""}
      </Button>
      {showMoreFilters && (
        /* Filter lanjutan dikelompokkan dalam satu panel berbingkai tipis
         * berjudul kecil, supaya baris filter tidak lagi terasa padat.
         * Bantalan p-5 sm:p-6 dan kepala mb-4 setoken kartu dan inset lain (Card,
         * inset Graph Data): p-5 polos + mb-3 lama membuat panel ini
         * satu-satunya permukaan berbingkai yang 4px lebih rapat di
         * desktop (putaran 152). Entrance fade+rise setoken
         * panel MobileFilterHead: panel lama muncul seketika
         * satu-satunya panel lipat tanpa gerak masuk
         * (putaran 198). */
        <div id={`configured-filter-lainnya-${idSuffix}`} role="group" aria-labelledby={`configured-filter-lainnya-judul-${idSuffix}`} className={`${insetCardShell} w-full animate-[entrance-rise_var(--motion-fade)_ease-out] motion-reduce:animate-none`}>
          {/* Judul panel satu tingkat di atas kepala kelompok
              (text-sm semibold ink): metaLabel yang sama persis
              dengan empat kepala kelompok di bawahnya membuat
              hierarki panel datar, judul tidak terbaca sebagai
              judul (putaran 198). */}
          <p id={`configured-filter-lainnya-judul-${idSuffix}`} className={`mb-4 ${titleSm}`}>More filters</p>
          {/* Filter dikelompokkan per maksud (perintah pemilik
              2026-12-09 menambah filter TR-069 dan layanan):
              device, layanan, TR-069 dan akses, lokasi dan
              status. Kepala kelompok memakai metaLabel; tiap
              kelompok adalah grup bernama lewat aria-labelledby
              ke kepala terlihatnya, setoken panelnya sendiri,
              supaya batasnya terbaca pembaca layar tanpa nama
              ganda dari aria-label (putaran 198, diselaraskan
              putaran 202). */}
          {/* gap-y-4 di tiap grup: kontrol MultiFilter yang
              membungkus ke baris berikutnya berjarak 16px
              setoken bilah alat di atas panel ini (putaran
              226); gap-3 rata lama membuat baris kontrol
              kedua 12px, lebih rapat dari ritme bungkus
              bilah alat halaman yang sama (putaran 228). */}
          <div className="flex flex-col gap-5">
            <div role="group" aria-labelledby={`configured-filter-grup-device-${idSuffix}`}>
              <p id={`configured-filter-grup-device-${idSuffix}`} className={`${metaLabel} mb-3`}>Device</p>
              <div className={`${wrapRow} items-center`}>
            <MultiFilter label="Signal" value={multi.signal} onChange={(v) => patch({ signal: v })}
              options={SIGNAL_OPTIONS} />
            {/* Label utuh seperti isian ONU Type Authorize dan
                drawer Preset serta MetaItem kartu halaman ini:
                "Type" polos satu-satunya nama konsep tipe ONU
                yang disingkat di filter ini (putaran 258). */}
            <MultiFilter label="ONU Type" value={multi.onu_type} onChange={(v) => patch({ onu_type: v })}
              loading={onuTypeCatalog.isPending} error={onuTypeCatalog.error?.message ?? null} onRetry={() => onuTypeCatalog.refetch()} retryBusy={onuTypeCatalog.isFetching}
              options={[{ value: "none", label: "None" }, ...onuTypes]} />
            {/* Opsi PON Port diturunkan dari daftar OLT + detailnya:
                daftar OLT yang gagal dimuat membuat detailnya tidak
                pernah berjalan, jadi keadaan memuat/gagal daftar OLT
                ikut diteruskan — tanpa ini popover mengaku "No
                options yet" padahal sebabnya daftar OLT gagal,
                tidak sejajar chip PON Port yang sudah menjawab
                "#id" pada galat yang sama (putaran 264). */}
            <MultiFilter label="PON Port" value={multi.pon_port_id} onChange={(v) => patch({ pon_port_id: v })}
              loading={olts.isPending || ponLoading} error={ponError ?? olts.error?.message ?? null}
              onRetry={() => { if (olts.isError) olts.refetch(); ponDetails.forEach((d) => d.refetch()); }}
              retryBusy={ponDetails.some((d) => d.isFetching)}
              options={ponOptions} />
              </div>
            </div>
            <div role="group" aria-labelledby={`configured-filter-grup-layanan-${idSuffix}`}>
              <p id={`configured-filter-grup-layanan-${idSuffix}`} className={`${metaLabel} mb-3`}>Service</p>
              <div className={`${wrapRow} items-center`}>
            <MultiFilter label="Download Profile" value={multi.download_speed_profile_id}
              onChange={(v) => patch({ download_speed_profile_id: v })}
              loading={profiles.isPending} error={profiles.error?.message ?? null} onRetry={() => profiles.refetch()} retryBusy={profiles.isFetching}
              options={[{ value: "none", label: "None" }, ...(profiles.data ?? []).filter((p) => p.direction === "download")
                .map((p) => ({ value: String(p.id), label: profileLabel(p.name, p.speed_kbps) }))]} />
            <MultiFilter label="Upload Profile" value={multi.upload_speed_profile_id}
              onChange={(v) => patch({ upload_speed_profile_id: v })}
              loading={profiles.isPending} error={profiles.error?.message ?? null} onRetry={() => profiles.refetch()} retryBusy={profiles.isFetching}
              options={[{ value: "none", label: "None" }, ...(profiles.data ?? []).filter((p) => p.direction === "upload")
                .map((p) => ({ value: String(p.id), label: profileLabel(p.name, p.speed_kbps) }))]} />
            <MultiFilter label="VLAN" value={multi.vlan_id} onChange={(v) => patch({ vlan_id: v })}
              loading={vlans.isPending} error={vlans.error?.message ?? null} onRetry={() => vlans.refetch()} retryBusy={vlans.isFetching}
              options={[{ value: "none", label: "None" }, ...(vlans.data ?? []).map((v) => ({ value: String(v.id), label: `VLAN ${v.vlan_id} · ${v.name}` }))]} />
            <MultiFilter label="WAN Mode" value={multi.wan_mode} onChange={(v) => patch({ wan_mode: v })}
              options={WAN_MODE_OPTIONS} />
            <MultiFilter label="ONU Mode" value={multi.onu_mode} onChange={(v) => patch({ onu_mode: v })}
              options={ONU_MODE_OPTIONS} />
              </div>
            </div>
            <div role="group" aria-labelledby={`configured-filter-grup-tr069-akses-${idSuffix}`}>
              <p id={`configured-filter-grup-tr069-akses-${idSuffix}`} className={`${metaLabel} mb-3`}>TR-069 and access</p>
              <div className={`${wrapRow} items-center`}>
            <MultiFilter label="Configuration method" value={multi.config_method} onChange={(v) => patch({ config_method: v })}
              options={CONFIG_METHOD_OPTIONS} />
            <MultiFilter label="TR-069 Profile" value={multi.tr069_profile_id}
              onChange={(v) => patch({ tr069_profile_id: v })}
              loading={tr069Profiles.isPending} error={tr069Profiles.error?.message ?? null} onRetry={() => tr069Profiles.refetch()} retryBusy={tr069Profiles.isFetching}
              options={[{ value: "none", label: "None" }, ...(tr069Profiles.data ?? []).map((p) => ({ value: String(p.id), label: p.name }))]} />
            <MultiFilter label="Management IP" value={multi.mgmt_ip} onChange={(v) => patch({ mgmt_ip: v })}
              options={MGMT_IP_OPTIONS} />
            <MultiFilter label="WAN Remote Access" value={multi.wan_remote} onChange={(v) => patch({ wan_remote: v })}
              options={WAN_REMOTE_OPTIONS} />
              </div>
            </div>
            <div role="group" aria-labelledby={`configured-filter-grup-lokasi-status-${idSuffix}`}>
              <p id={`configured-filter-grup-lokasi-status-${idSuffix}`} className={`${metaLabel} mb-3`}>Location and status</p>
              <div className={`${wrapRow} items-center`}>
            <MultiFilter label="Zone" value={multi.zone_id} onChange={(v) => patch({ zone_id: v })}
              loading={zones.isPending} error={zones.error?.message ?? null} onRetry={() => zones.refetch()} retryBusy={zones.isFetching}
              options={[{ value: "none", label: "None" }, ...(zones.data ?? []).map((z) => ({ value: String(z.id), label: z.name }))]} />
            <MultiFilter label="Splitter" value={multi.splitter_id}
              onChange={(v) => patch({ splitter_id: v })}
              loading={splitters.isPending} error={splitters.error?.message ?? null} onRetry={() => splitters.refetch()} retryBusy={splitters.isFetching}
              options={[{ value: "none", label: "None" }, ...(splitters.data ?? []).map((s) => ({ value: String(s.id), label: s.name }))]} />
            <MultiFilter label="Admin status" value={multi.admin_state} onChange={(v) => patch({ admin_state: v })}
              options={ADMIN_STATE_OPTIONS} />
              </div>
            </div>
          </div>
        </div>
      )}
      {/* Reset di ujung baris desktop; di mobile reset yang sama
          tampil di samping isian cari yang selalu terlihat, jadi
          panel lipat tidak memuat salinan keduanya. */}
      {showReset && resetButton}
    </>
  );

  return (
    <>
      {/* Mobile: judul sr-only, aksi satu baris penuh lebar yang disengaja:
          jumlah ONU kiri + Export CSV kanan. Select "Sync pelanggan"
          dihapus 2026-12-02 atas perintah pemilik (job status yang sama
          sudah jalan otomatis tiap 1 menit). Desktop tetap sebaris. */}
      <PageTitle title="Configured" icon={<ListBullets size={16} />} actionsClassName="max-md:basis-full">
        <div className="flex w-full flex-wrap items-center gap-3">
          {/* Selagi filter atau halaman baru dimuat (placeholder),
              total lama adalah total pilihan sebelumnya: kapsul
              menunjukkan skeleton memuat seperti baris tabel yang
              teredup, bukan angka lama seolah hasil filter baru
              (putaran 134). Penyegaran berkala kunci yang sama
              bukan placeholder, jadi kapsul tidak berkedip tiap
              poll. */}
          <CountPill count={onus.isPlaceholderData ? null : onus.data ? total : null} pending={onus.isPending || onus.isPlaceholderData} unit="ONU" />
          <Button className="max-md:ml-auto" onClick={() => exportCsv.mutate()} busy={exportCsv.isPending}>
            {exportCsv.isPending ? "Preparing…" : "Export CSV"}
          </Button>
        </div>
      </PageTitle>

      {/* Desktop (≥768px): toolbar lega tanpa kotak panel seperti
          prototipe, search memanjang + filter OLT/Status sebaris, filter
          lanjutan tetap dilipat di panel "Filter lainnya". Distance antar
          kontrol 12px, jarak ke tabel 20px. */}
      {/* Celah baris bungkus 16px (gap-y-4) setoken bilah alat
          berlabel Logs/Unconfigured dan jarak kepala ke panel
          MobileFilterHead: gap-3 rata lama membuat panel Filter
          lainnya yang terbuka berjarak 12px dari baris tombolnya,
          satu-satunya panel lipat rute fokus yang lebih rapat
          dari ritme kepala ke panel 16px (putaran 226). */}
      <div className={`hidden ${toolbarRowCenter} md:flex`}>
        {searchField}
        {restControls(true, "desktop")}
      </div>
      {/* Mobile (<768px): isian cari selalu terlihat seperti Log
          (putaran 100), kepala "Filter · N aktif" melipat kontrol
          lain yang sama persis; hitungan kepalanya kini tepat
          menghitung filter di dalam panelnya. Perilaku filter
          tidak berubah, hanya wadahnya. */}
      {/* Distance baris cari ke kepala Filter 20px (mb-5), sama
          dengan tumpukan bilah alat + kepala filter Logs: mb-3
          lama membuat dua tumpukan yang sama berjarak beda
          antarhalaman (putaran 110). */}
      {/* gap-y-4 setoken baris bungkus bilah alat Logs: Reset
          yang membungkus ke bawah isian cari berjarak 16px,
          bukan 12px (putaran 226). */}
      <div className={`${toolbarRowCenter} md:hidden`}>
        {searchField}
        {resetButton}
      </div>
      <MobileFilterHead activeCount={activeChips.length} className="mb-5">
        {restControls(false, "mobile")}
      </MobileFilterHead>

      {activeChips.length > 0 && (
        /* gap-x-3 gap-y-4 setoken baris kontrol membungkus lain
           (bilah alat putaran 226, grup filter putaran 228): chip
           44px berjarak 8px lama terbaca rapat saat membungkus
           dua baris (putaran 136), dan gap-3 rata sesudahnya
           membuat baris kedua chip berjarak 12px, di bawah ritme
           bungkus kontrol 16px halaman yang sama (putaran 230). */
        <div className={toolbarRowCenter}>
          <span className={mutedText}>Active filters</span>
          {activeChips.map(({ key, value }) => (
            <FilterChip
              key={`${key}:${value}`}
              label={`${chipTitle[key]}: ${labelFor(key, value)}`}
              onRemove={() => patch({ [key]: multi[key].filter((v) => v !== value) })}
            />
          ))}
          {/* Reset menyeluruh cukup satu di toolbar ("Reset filters");
              baris chip hanya melepas filter satu-satu lewat chip-nya,
              supaya satu aksi tidak tampil tiga kali (P19). */}
        </div>
      )}

      {(note || downloadError) && (
        /* Kegagalan sebagian dan galat download adalah alert, bukan
           status sopan (pola nota Authorize dan Unconfigured). */
        <NoticeBanner tone={(note?.warn || !note) ? "warn" : "neutral"} role={(note?.warn || downloadError) ? "alert" : "status"} className="mb-6">
          {downloadError || note?.text}
        </NoticeBanner>
      )}
      {total > 50000 && (
        /* Bentuk banner yang sama dengan peringatan lain di halaman
           ini dan Dashboard: teks warn polos lama terbaca catatan
           kaki, bukan peringatan batas ekspor. */
        <NoticeBanner tone="warn" role="status" className="mb-6">
          CSV export only exports <span className="font-mono-num">{nf.format(50000)}</span> of <span className="font-mono-num">{nf.format(total)}</span> {pluralUnit("row", total)} (backend limit).
        </NoticeBanner>
      )}

      {/* Kartu mobile terpaginasi 12 di dalam halaman server (50
          kartu sekaligus setinggi 8.808px pada probe putaran 68);
          tabel desktop tetap satu halaman server penuh. Kunci
          dari parameter URL mengembalikan halaman kartu ke 1
          setiap halaman/filter server berubah, tanpa menggeser
          halaman kartu pada penyegaran berkala. Pilihan massal
          tetap tersimpan per serial number lintas halaman kartu. */}
      <TableCard
        caption="Configured ONU list"
        resetKey={params.toString()}
        cardPageSize={12}
        tallRows
        /* Kartu mobile tertutup terukur 147px untuk nama satu
           baris (putaran 156): bantalan 42 + kepala berklaster
           44 + jarak meta 16 + meta Rx/PON 45 (label 16px +
           nilai kapsul Rx 22px + jarak label-nilai 2px + sisa
           lh; hitungan lama 36px memakai nilai teks polos).
           Nama dua baris 162px, strip Rx tanpa bacaan 142px.
           Skeleton bar 67px + celah 4px = pitch baris 71px. */
        skeletonRowClass="h-[67px]"
        cardSkeletonHeight={147}
        query={{ ...onus, data: rows }}
        loadingText="Loading configured ONUs…"
        /* Tanpa filter aktif, daftar kosong berarti memang belum ada
           ONU terkonfigurasi, bukan filter yang tidak cocok. */
        empty={(searchText.trim() !== "" || activeChips.length > 0) ? "No ONUs match these filters." : "No configured ONUs yet."}
        /* Ikon kosong tersaring kaca pembesar seperti daftar fokus
           lain (Unconfigured, Settings): ikon halaman polos lama
           membuat hasil filter kosong terbaca armada kosong
           sungguhan (putaran 146). */
        emptyIcon={(searchText.trim() !== "" || activeChips.length > 0) ? <MagnifyingGlass size={22} aria-hidden /> : <ListBullets size={22} aria-hidden />}
        /* Aksi tunggal keadaan kosong adalah aksi utama permukaan itu
           (DESIGN §8: sebab + satu aksi), jadi tombol isi fiber seperti
           Reset filters Unconfigured dan tombol tambah settings, bukan
           tautan quiet yang tenggelam di tengah kartu kosong. */
        emptyAction={(searchText.trim() !== "" || activeChips.length > 0) ? (
          <Button variant="fiber" onClick={resetFilters}>Reset filters</Button>
        ) : (
          /* Armada kosong tanpa filter bukan jalan buntu: langkah
             berikutnya adalah otorisasi dari Unconfigured, jadi
             keadaan kosongnya menawarkan tautan ke sana, pola
             aksi kosong Daftar OLT Dashboard (putaran 124). */
          <Link to="/unconfigured" className={buttonClass("fiber", "md")}>View Unconfigured</Link>
        )}
        /* Filter eksplisit hantu atau di luar cakupan dijawab backend
           404 bernama (termasuk nama onu_type yang tidak dikenal):
           Try Again tidak akan pernah berhasil selama filternya
           sama, jadi keadaan galatnya menawarkan Reset filters
           sebagai jalan keluar (putaran 274, pola banner Logs). */
        errorAction={onus.error instanceof ApiError && onus.error.status === 404 && activeChips.length > 0 ? (
          <Button variant="secondary" onClick={resetFilters}>Reset filters</Button>
        ) : undefined}
        columns={[
          { label: "", header: (
            /* Label memenuhi bantalan sel (margin negatif sebesar
               padding .tbl): seluruh sel header bisa diklik. Kotak
               16px menyamai tinggi baris teks kepala (text-xxs) supaya
               checkbox 20px tidak meninggikan header menjadi 47px di
               atas 43px tabel lain; checkbox tetap 20px dan terpusat. */
            <label className="flex cursor-pointer items-center justify-center -my-[0.8125rem] -mx-[0.875rem] px-[0.875rem] py-[0.8125rem] has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-fiber">
              <span className="flex h-4 items-center justify-center">
              {/* Centang kepala hanya menambah atau melepas baris
                  halaman tampil: pilihan halaman lain tidak ikut
                  terbuang atau tertimpa (putaran 126). Setengah
                  terpilih di halaman ini tampil indeterminate. */}
              <input type="checkbox" className={checkboxClass} aria-label="Select all on this page" checked={allPicked}
                     ref={(el) => { if (el) el.indeterminate = somePicked && !allPicked; }}
                     onChange={(e) => setPicked((prev) => e.target.checked
                       ? [...new Set([...prev, ...rows.map((r) => r.serial_number)])]
                       : prev.filter((s) => !rows.some((r) => r.serial_number === s)))} />
              </span>
            </label>
          /* Kolom centang 5%: label memenuhi sel (tinggi 46px), tetapi
             lebar 4% lama hanya ±38px pada tabel 1024px sehingga
             target sentuh efektif di bawah patokan 40px; 5% memberi
             ±46px di lebar tersempit tabel. Ruangnya dari Nama. */
          ), className: "w-[5%] text-center" },
          { label: "Status", className: "w-[7%] text-center" },
          /* "Serial number ↑" dilebur ke kolom Nama pelanggan (Tahap 3);
             sortir server tetap sort=serial di query. Lebar tetap 100%
             (5+7+23+11+7+17+11+10+9). Rx dilebarkan putaran 20:
             kapsul bersatuan dBm (putaran 18) membungkus satuannya ke
             baris kedua di lebar 8%/6%. */
          { label: "Customer Name", className: "w-[23%]" },
          { label: "OLT · PON", className: "w-[11%]" },
          { label: "VLAN", className: "w-[7%] text-right" },
          /* Splitter 19% dan Zone 11%: Zone 7% memecah kata satu kata
             seperti Wuryantoro menjadi dua baris di tengah kata
             (tangkapan 2026-12-04), dan 10% masih memecahnya pada
             lebar 1024 (ruang pakai ±66px dari kebutuhan ±73px),
             sedangkan nama ODP panjang memang membungkus dua baris di
             lebar berapa pun yang wajar. Teks tetap membungkus utuh
             (permintaan user 2026-10-28), hanya kata zone yang umum
             kini muat satu baris di semua lebar tabel. */
          /* Di 2xl Splitter 19% dan Zone 9%: pada lebar itu Zone 9%
             masih memberi ruang pakai sekitar 88px, di atas kebutuhan
             kata zone umum sekitar 73px, sedangkan subteks lokasi
             splitter yang membungkus dua baris mendapat ruangnya
             (tangkapan putaran 106); lebar lg sampai xl tidak berubah
             supaya kasus 1024 di atas tetap aman. */
          { label: "Splitter", className: "hidden w-[17%] lg:table-cell 2xl:w-[19%]" },
          { label: "Zone", className: "hidden w-[11%] lg:table-cell 2xl:w-[9%]" },
          { label: "Rx ONU", className: "w-[10%] text-right" },
          { label: "Rx OLT", className: "hidden w-[9%] text-right lg:table-cell" }]}
        card={(o: OnuRow) => (
          <ConfiguredCard key={o.id} o={o} checked={pickedSet.has(o.serial_number)}
                          onToggle={togglePick} onNavigate={goOnu} />
        )}
        row={(o: OnuRow) => (
          <ConfiguredRow key={o.id} o={o} checked={pickedSet.has(o.serial_number)}
                         onToggle={togglePick} onNavigate={goOnu} />
        )}
      />

      {/* Footer hanya sesudah data tiba: selama memuat total 0 terbaca
          sebagai armada kosong (pola tab Daftar ONU Detail OLT). */}
      {onus.data && (
      /* Rentang dari gema server (page/size data), bukan parameter
         URL baru: selagi placeholder tampil, footer lama mengaku
         rentang ukuran baru di atas baris lama. Footer ikut
         teredup setoken TableCard selagi placeholder
         (putaran 272). */
      <div className={onus.isPlaceholderData ? "opacity-60" : undefined} aria-busy={onus.isPlaceholderData || undefined}>
      <PageFooter from={(onus.data.page - 1) * onus.data.size + 1} to={Math.min(onus.data.page * onus.data.size, total)} total={total} unit="ONU">
        {/* FooterPager bersama (putaran 234): pager + pemilih per
            halaman satu sumber dengan Logs. */}
        <FooterPager page={page} pages={pages} onPage={(p) => patch({ page: p }, false)} label="Configured ONU list pagination" size={size} onSize={(v) => patch({ size: v })} />
      </PageFooter>
      </div>
      )}

      {/* gap-y-2 setoken baris bungkus banner bertombol
          (putaran 178/179): gap-3 rata membuat baris tombol
          kedua di mobile 4px lebih jauh dari baris teksnya
          daripada banner sejenis (putaran 180). */}
      {picked.length > 0 && (
        <div className={`sticky bottom-[calc(4rem+env(safe-area-inset-bottom))] z-30 mt-4 ${wrapCenterRow} rounded-xl border border-subtle bg-surface p-5 shadow-overlay lg:bottom-0`}>
          {/* Hitungan terumumkan: bar ini muncul jauh dari kotak yang
              dicentang, pembaca layar tidak tahu pilihan bertambah. */}
          {/* text-sm setoken teks semibold lain di bar yang sama
              (peringatan batas 200) dan teks banner: warisan body
              14px lama membuat hitungan ini satu-satunya teks bar
              aksi massal yang lebih besar dari peringatan di
              sebelahnya (putaran 224, pola label Skeleton
              putaran 222). */}
          <span className="text-sm font-semibold" role="status"><span className="font-mono-num">{nf.format(picked.length)}</span> selected</span>
          {/* Batas backend 200 ONU per aksi massal (BULK_MAX):
              pilihan lintas halaman bisa melewatinya, jadi batasnya
              dinyatakan di bar ini dan aksinya terhalang sampai
              pilihan dikurangi, bukan ditolak sesudah konfirmasi.
              Terhalang berpola blocked (putaran 200), bukan mati
              diam: tombol disabled tidak terjangkau keyboard dan
              pembaca layar, padahal kliknya kini membuka dialog
              konfirmasi yang menyebut sebabnya di kaki dialog
              (pola tombol Port VLAN terhalang), dan nama
              aksesibelnya ikut menyebut batasnya. */}
          {picked.length > 200 && (
            <span className="text-sm font-semibold text-warn" role="alert">Maximum <span className="font-mono-num">200</span> ONUs per bulk action. Reduce your selection first.</span>
          )}
          {/* Reboot, Sinkron ulang, dan Nonaktifkan memutus atau mengubah
              layanan pelanggan: garis rose (danger) seperti kelompok
              destruktif Detail ONU, bukan secondary yang sama dengan
              Batal pilih. Aktifkan bukan destruktif, tetap secondary. */}
          <Button size="sm" variant="danger" blocked={picked.length > 200} aria-label={`Reboot ${nf.format(picked.length)} selected ${pluralUnit("ONU", picked.length)}${picked.length > 200 ? " (exceeds the limit of 200 ONUs per bulk action)" : ""}`} onClick={() => setBulk("reboot_onu")}>Reboot</Button>
          <Button size="sm" variant="danger" blocked={picked.length > 200} aria-label={`Resync ${nf.format(picked.length)} selected ${pluralUnit("ONU", picked.length)}${picked.length > 200 ? " (exceeds the limit of 200 ONUs per bulk action)" : ""}`} onClick={() => setBulk("resync_onu")}>Resync</Button>
          <Button size="sm" variant={bulkEnable ? "secondary" : "danger"} blocked={picked.length > 200} aria-label={`${bulkEnable ? "Enable" : "Disable"} ${nf.format(picked.length)} selected ${pluralUnit("ONU", picked.length)}${picked.length > 200 ? " (exceeds the limit of 200 ONUs per bulk action)" : ""}`} onClick={() => setBulk("set_state")}>{bulkEnable ? "Enable" : "Disable"}</Button>
          <Button size="sm" aria-label={`Clear selection of ${nf.format(picked.length)} ${pluralUnit("ONU", picked.length)}`} onClick={() => { setPicked([]); requestAnimationFrame(() => focusFirstVisible('main input[type="search"]')); }}>Clear selection</Button>
          {/* Hapus dipisah visual ke ujung kanan bar (ml-auto) dan terisi
              penuh: aksi paling merusak di bar ini, jangan berderet
              setara dengan aksi destruktif lain. */}
          {isManager && (
            <Button size="sm" variant="dangerSolid" className="ml-auto" blocked={picked.length > 200} aria-label={`Delete ${nf.format(picked.length)} selected ${pluralUnit("ONU", picked.length)}${picked.length > 200 ? " (exceeds the limit of 200 ONUs per bulk action)" : ""}`} onClick={() => setBulk("delete_onu")}>Delete</Button>
          )}
        </div>
      )}

      {bulk && (
        <Confirm
          title={`${bulkLabel(bulk)} ${nf.format(picked.length)} ${pluralUnit("ONU", picked.length)}?`}
          body={`One job is created per ONU and run by the worker. ${
            bulk === "delete_onu"
              ? "The ONUs will be deleted from the OLT and from the Nexfiber list. Signal History will be retained."
              : bulk === "set_state"
                ? bulkEnable
                  ? "ONU services will be re-enabled on the OLT. Changes will only be visible after the jobs complete."
                  : "All ONU services will be turned off on the OLT. Changes will only be visible after the jobs complete."
                : "Changes will only be visible after the jobs complete."
          }`}
          action={bulkLabel(bulk)}
          /* Pilihan di atas batas backend membuka dialog ini
             dalam keadaan terhalang: sebabnya terbaca di kaki
             dialog, bukan hanya di bar yang tertutup dialog. */
          disabled={picked.length > 200}
          disabledReason={picked.length > 200 ? "Maximum 200 ONUs per bulk action. Reduce your selection first." : undefined}
          // Aktifkan bukan aksi destruktif: tombolnya cobalt seperti
          // modal Aktifkan ONU tunggal, bukan merah bawaan Confirm.
          danger={!(bulk === "set_state" && bulkEnable)}
          busy={runBulk.isPending}
          error={runBulk.error?.message}
          onConfirm={() => runBulk.mutate(bulk)}
          /* Tutup mewariskan galatnya ke nota halaman lalu
             mereset mutasi: konfirmasi aksi massal berikutnya
             tidak dibuka dengan galat aksi sebelumnya
             (putaran 128). */
          onClose={() => {
            if (runBulk.isError) setNote({ text: runBulk.error.message, warn: true });
            runBulk.reset();
            setBulk(null);
          }}
        />
      )}

      {/* ponytail: pilih-semua di header kolom pertama hanya untuk halaman yang
          tampil, bukan seluruh hasil filter; pilihan bertahan lintas halaman
          server sampai batas 200 ONU per aksi massal di backend (BULK_MAX).
          skipped: "pilih semua hasil filter", tambah kalau operator memang butuh
          aksi >200 ONU sekaligus. */}
    </>
  );
}
