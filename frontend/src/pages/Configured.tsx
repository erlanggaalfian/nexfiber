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
import { memo, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { Confirm, FilterChip, FooterPager, MetaItem, MetaSegments, MobileCard, MultiFilter, PAGE_SIZES, DEFAULT_PAGE_SIZE, SearchField, TableCard, cardMetaGrid, cardTitle, cellSub, checkboxClass, focusFirstVisible, metaLabel, onuRowLink, orDashSr, retryRestoringFocus, wrapCenterRow, wrapRow, monoNowrap, toolbarRowCenter, monoBreak, monoStrong, mutedText, blockBreak, strongInk, titleSm, hoverTransition } from "../components/crud";
import { NoticeBanner, PageTitle, PairedTime, RX_BUCKETS, fmt1, nf, oltLabelById, oltOptionLabel, onuDisplayName, onuPickLabel, onuStatusKey, pluralUnit, ponLabel, profileLabel, reasonLabel, speedProfileNameOf, splitterLabelOf, splitterNameOf, tr069ProfileNameOf, vlanOptionLabel, zoneLabelOf, zoneNameOf, statusAccent, statusParts, kindIs, onuStatusIs } from "../components/data";
import { OpticalBadge } from "../components/ui/OpticalBadge";
import { CountPill, StatusBadge } from "../components/ui/StatusBadge";
import { insetCardShell } from "../components/ui/Card";
import { Button, buttonClass } from "../components/ui/button";
import { PageFooter } from "../components/ui/Pagination";
import { MobileFilterHead } from "../components/ui/MobileFilterHead";
import {
  ApiError, api, apiList, download, listTruncation, qsMulti,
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
  /* Label OLT baris ini dari daftar OLT halaman (putaran 318):
     nama payload polos tidak membedakan OLT senama. */
  oltLabel: string;
  checked: boolean;
  onToggle: (serial: string, checked: boolean, adminState: string | null, label: string) => void;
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
const pickLabelOf = onuPickLabel;

function OltRxValue({ o }: { o: OnuRow }) {
  return (
    <OpticalBadge kind="neutral" title={o.olt_rx_power_dbm === null ? "Rx OLT: no reading" : `Rx OLT ${fmt1(Number(o.olt_rx_power_dbm))} dBm`}
      dbm={o.olt_rx_power_dbm === null ? null : Number(o.olt_rx_power_dbm)} />
  );
}

const ConfiguredCard = memo(function ConfiguredCard({ o, oltLabel, checked, onToggle, onNavigate }: ConfiguredRowProps) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const headId = useId();
  const statusKey = onuStatusKey(o);
  /* Sebab terakhir hanya masuk dropdown detail, dan hanya bila ONU tidak
     online serta sebabnya bukan nama statusnya sendiri: di muka kartu
     logo status sudah cukup menunjukkan keadaan (perintah pemilik
     2026-12-01), sebab lengkap tetap di halaman detail. */
  const showReason = !onuStatusIs(o.status, "online") && o.last_down_reason && !kindIs(o.last_down_reason, o.status);
  const pon = ponLabel(o.slot, o.port, o.onu_index);
  /* Kotak pilih bernama pelanggan seperti kartunya, bukan serial number
     saja: daftar kotak centang pembaca layar terbaca sebagai deretan
     serial number tanpa tahu pelanggan mana yang dipilih. */
  const pickLabel = pickLabelOf(o);
  return (
    /* Bantalan kartu 20px dari MobileCard (p-5); jarak antar kartu 16px
       dari tray TableCard bersama, sama dengan daftar mobile lain.
       Nama aksesibel tautan judul dan chevron-nya memakai pickLabel
       (nama + serial) seperti kotak pilih di kartu yang sama:
       nama pelanggan senama di PON berbeda membuat dua kartu
       berlabel sama persis bagi pembaca layar (putaran 329). */
    <MobileCard onClick={() => onNavigate(o.id)} className={statusAccent(statusKey)}>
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
          {/* Nama adalah pembuka asli kartu (putaran 335): kartu klik
              tidak lagi role button karena berisi checkbox dan chevron.
              Bantalan vertikal diimbangi margin negatif pola judul
              Needs attention Dashboard: target sentuh sekitar 44px
              tanpa meninggikan kartu. */}
          <Link to={`/onu/${o.id}`} aria-label={`${pickLabel}: ONU details`}
                onClick={(e) => e.stopPropagation()}
                className={`-my-3 block origin-left py-3 ${cardTitle} ${hoverTransition} hover:text-brand-text hover:underline motion-reduce:transition-none active:scale-[0.99]`}>{onuDisplayName(o)}</Link>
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
              onChange={(e) => onToggle(o.serial_number, e.target.checked, o.admin_state, onuDisplayName(o))}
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
            aria-label={`${open ? "Hide" : "Show"} details for ${pickLabel}`}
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
        <MetaItem label="OLT · PON"><MetaSegments segments={[oltLabel, <span className={monoNowrap}>{pon}</span>]} /></MetaItem>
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
            {/* Label mengikuti istilah field yang sama di kepala
                Device, telemetri Detail ONU, dan ekspor CSV
                ("Last online"): "Seen" lama satu-satunya label
                yang menyiratkan ONU sekadar terlihat, padahal
                last_seen_at hanya disentuh saat ONU online
                (putaran 607). */}
            <MetaItem label="Last online" mono>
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
            {/* Nama master spasi-saja dinyatakan None seperti
                kosong, bukan sel kosong: gerbang truthy lama
                meloloskan " " sebagai nama (putaran 620, pola
                nama pelanggan Authorize putaran 616). */}
            <MetaItem label="Splitter">{o.splitter_name?.trim() ? <SplitterName name={o.splitter_name.trim()} /> : NONE}</MetaItem>
            {/* Zone satu keluarga identitas master dengan Splitter:
                kosongnya None, bukan strip (blok identitas Detail ONU). */}
            <MetaItem label="Zone">{o.zone_name?.trim() ? o.zone_name.trim() : NONE}</MetaItem>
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
      <span className="block text-sm font-mono-num font-medium break-words text-ink">{m[1]}</span>
      {m[2] && <span className={`${cellSub} break-words`}>{m[2]}</span>}
    </>
  );
}

const ConfiguredRow = memo(function ConfiguredRow({ o, oltLabel, checked, onToggle, onNavigate }: ConfiguredRowProps) {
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
            onChange={(e) => onToggle(o.serial_number, e.target.checked, o.admin_state, onuDisplayName(o))}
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
          auth date terbaru dulu, sort=-auth_date). */}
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
              <span className={monoBreak}>{o.serial_number}</span>,
              /* Tipe panjang membungkus di tanda hubungnya:
                 nowrap lama meluber untuk tipe bentuk panjang
                 (ONU-type-eth-4-pots-2-catv-0) di kolom Nama
                 lebar lg; serial tetap utuh sebaris. */
              ...(o.onu_type?.trim() ? [<span className={monoBreak}>{o.onu_type.trim()}</span>] : []),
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
            <span className={strongInk}>{oltLabel}</span>,
            <span className={`${monoNowrap} text-muted`}>{ponLabel(o.slot, o.port, o.onu_index)}</span>,
          ]} />
        </span>
      </td>
      <td className={`text-right ${monoStrong} text-ink`}>{orDashSr(o.vlan_number, "no VLAN yet")}</td>
      {/* Splitter tampil mulai xl, sama dengan kepala kolomnya:
          di lg kolom sekunder ini disembunyikan (DESIGN §9,
          putaran 544). */}
      <td className="hidden text-left xl:table-cell">
        <span className={blockBreak}>
          {o.splitter_name?.trim() ? <SplitterName name={o.splitter_name.trim()} /> : NONE}
        </span>
      </td>
      <td className="hidden text-left text-muted lg:table-cell">
        <span className={blockBreak}>
          {o.zone_name?.trim() ? o.zone_name.trim() : NONE}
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
  /* Keadaan admin tiap serial terpilih dicatat saat dipilih:
     arah aksi set_state massal dinilai dari seluruh pilihan,
     bukan hanya baris halaman tampil (putaran 280). */
  const [pickedStates, setPickedStates] = useState<ReadonlyMap<string, string>>(new Map());
  /* Label tinjauan tiap serial terpilih (nama pelanggan saat
     dipilih): dialog bulk lintas halaman lama hanya memberi
     deretan serial, padahal operator memilih berdasarkan
     nama di kartu/baris (putaran 300). */
  const [pickedLabels, setPickedLabels] = useState<ReadonlyMap<string, string>>(new Map());
  const [showMoreFilters, setShowMoreFilters] = useState(false);
  const [bulk, setBulk] = useState<BulkAction | null>(null);
  /* Arah set_state dibekukan saat dialog dibuka (putaran 292):
     catatan admin_state pilihan disegarkan dari baris tampil
     tiap poll, jadi arah Enable/Disable lama bisa berbalik
     selagi dialog terbuka dan tombol konfirmasi mengerjakan
     arah yang tidak ditinjau operator saat membuka dialog.
     Arah hidup yang berbeda dari bekunya menahan konfirmasi. */
  const [bulkFrozenEnable, setBulkFrozenEnable] = useState<boolean | null>(null);
  /* Daftar serial dibekukan saat dialog dibuka (putaran 296):
     dialog konfirmasi lama hanya menyebut jumlah, jadi operator
     mengonfirmasi aksi destruktif atas pilihan lintas halaman
     tanpa bisa meninjau ONU mana saja yang terkena, dan kiriman
     membaca `picked` hidup. Potret ini yang ditampilkan sebagai
     daftar serial di dialog dan yang dikirim mutasi. */
  const [bulkSerials, setBulkSerials] = useState<string[]>([]);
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
  /* Sub-halaman kartu mobile ikut alamat {cpage}
     (putaran 286): halaman server bertahan di URL tetapi
     potongan kartu 12 reset ke 1 sesudah refresh/kembali
     dari Detail ONU. Filter, pencarian, ukuran, dan
     halaman server berubah meresetnya ke 1 lewat patch. */
  const rawCpage = Number(params.get("cpage"));
  const cardPage = Number.isFinite(rawCpage) && rawCpage >= 1 ? Math.min(10000, Math.floor(rawCpage)) : 1;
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

  /* patch membaca params terbaru lewat ref: closure timeout
     debounce lama menimpa perubahan filter yang terjadi dalam
     jendela 300 ms sesudah ketikan terakhir (putaran 282). */
  const paramsRef = useRef(params);
  paramsRef.current = params;
  function patch(next: Record<string, string | string[] | number | undefined>, resetPage = true) {
    const p = new URLSearchParams(paramsRef.current);
    for (const [k, v] of Object.entries(next)) {
      p.delete(k);
      if (Array.isArray(v)) v.forEach((item) => p.append(k, item));
      else if (v !== undefined && v !== "") p.set(k, String(v));
    }
    if (resetPage) p.delete("page");
    /* Halaman kartu hanya bertahan bila patch ini memang
       menulisnya: filter, pencarian, ukuran, dan halaman
       server berubah semuanya memulai potongan kartu dari
       awal (putaran 286). */
    if (!("cpage" in next)) p.delete("cpage");
    setParams(p, { replace: true });
    /* Pilihan massal hanya dilepas saat filter, pencarian, atau
       ukuran halaman berubah (resetPage): berpindah halaman server
       saja tidak boleh membuang pilihan halaman sebelumnya diam
       diam, operator memilih lintas halaman untuk satu aksi massal
       (putaran 126). Bar aksi massal menyebut total pilihannya,
       jadi pilihan lintas halaman tetap terlihat hitungannya. */
    if (resetPage) { setPicked([]); setPickedStates(new Map()); setPickedLabels(new Map()); }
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
    queryFn: () => api<Page<OnuRow>>(`/api/onus${qsMulti({ ...filterQuery, sort: "-auth_date" })}`),
    /* Selagi dialog massal terbuka penyegaran dipercepat
       (putaran 298): penilaian arah set_state yang berubah
       membaca baris tampil terkini, dan 60 detik lama membuat
       banner arah berubah datang terlambat. */
    refetchInterval: bulk ? 15_000 : 60_000,  // DESIGN 13: auto-refresh 60 detik
    placeholderData: keepPreviousData,
  });
  /* Try Again yang berhasil melepas kartu galat atau banner basi
     dari DOM bersama tombol yang sedang terfokus, jadi fokus
     jatuh ke body tepat saat daftarnya pulih (terbukti live
     desktop dan mobile putaran 496 dengan respons daftar
     digagalkan lalu dipulihkan di browser uji: activeElement
     BODY di keduanya). Fokus pindah ke isian cari yang selalu
     terlihat, ditunda satu frame sampai keadaan barunya
     terpasang. Try Again yang gagal lagi tidak disentuh,
     pemulihan fokus sibuk Button mengembalikannya ke tombol
     Try Again yang masih tampil (pola putaran 494/495). */
  const retryOnus = async () => {
    const r = await onus.refetch();
    if (!r.isError) requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };
  /* Daftar pilihan filter ikut menyegar semenit (putaran
     298): chip dan opsi filter lama membeku pada nama saat
     halaman dibuka, jadi zone yang diganti namanya atau
     splitter yang terhapus tetap mengaku nama lamanya. */
  const olts = useQuery({ queryKey: ["olts"], queryFn: () => apiList<Olt>("/api/olts"), staleTime: 300_000, refetchInterval: 60_000 });
  const vlans = useQuery({ queryKey: ["vlans"], queryFn: () => apiList<Vlan>("/api/vlans"), staleTime: 300_000, refetchInterval: 60_000 });
  const zones = useQuery({ queryKey: ["zones"], queryFn: () => apiList<Zone>("/api/zones"), staleTime: 300_000, refetchInterval: 60_000 });
  const splitters = useQuery({
    queryKey: ["splitters"], queryFn: () => apiList<Splitter>("/api/splitters"),
    staleTime: 300_000, refetchInterval: 60_000,
  });
  const profiles = useQuery({
    queryKey: ["speed-profiles"], queryFn: () => apiList<SpeedProfile>("/api/speed-profiles"),
    staleTime: 300_000, refetchInterval: 60_000,
  });
  const onuTypeCatalog = useQuery({
    queryKey: ["onu-types"], queryFn: () => apiList<OnuType>("/api/onu-types"),
    staleTime: 300_000, refetchInterval: 60_000,
  });
  /* Nilai tipe tersimpan berbeda dari server (putaran 302):
     tipe legacy perangkat yang hanya ada di halaman lain
     kini bisa dipilih, bukan hanya katalog dan baris halaman
     aktif. Plafon 1.000 dengan total jujur dari header. */
  const onuTypeOptions = useQuery({
    queryKey: ["onus", "type-options"],
    queryFn: () => apiList<string>("/api/onus/type-options"),
    staleTime: 300_000, refetchInterval: 60_000,
  });
  const tr069Profiles = useQuery({
    queryKey: ["tr069-profiles"], queryFn: () => apiList<Tr069Profile>("/api/settings/tr069/profiles"),
    staleTime: 300_000, refetchInterval: 60_000,
  });
  /* Opsi port PON dari detail OLT dalam scope: diambil hanya
     saat panel filter terbuka atau chip port PON aktif, supaya
     muat halaman biasa tidak membayar detail semua OLT. Kunci
     query sama dengan halaman Detail OLT, jadi cache terbagi. */
  const ponDetails = useQueries({
    queries: (olts.data?.items ?? []).map((o) => ({
      queryKey: ["olts", o.id, "detail"],
      queryFn: () => api<OltDetail>(`/api/olts/${o.id}`),
      staleTime: 300_000,
      /* Opsi PON ikut menyegar semenit selagi panel terbuka
         (putaran 300), setoken katalog filter lain putaran 298:
         label PON basi lama bertahan 5 menit. */
      refetchInterval: 60_000,
      enabled: showMoreFilters || multi.pon_port_id.length > 0,
    })),
  });
  const ponOptions = useMemo(() => {
    const out: { value: string; label: string }[] = [];
    (olts.data?.items ?? []).forEach((o, i) => {
      for (const p of ponDetails[i]?.data?.pon_ports ?? []) {
        /* OLT nonaktif ditandai seperti select Unconfigured:
           ONU-nya berstatus beku dan tabel tidak punya kolom
           Seen untuk membaca kebekuannya (putaran 272). */
        out.push({ value: String(p.id), label: `${oltOptionLabel(olts.data?.items ?? [], o, !!olts.data?.truncated)}${o.is_active ? "" : " (inactive)"} ${p.slot}/${p.port}` });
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
    /* Ekspor memakai teks cari terkini, bukan q alamat yang
       masih menunggu debounce: klik ekspor dalam jendela 300 ms
       lama mengekspor pencarian sebelumnya (putaran 282). */
    mutationFn: () => download(
      `/api/onus/export.csv${qsMulti({ ...filterQuery, q: searchText, page: undefined, size: undefined, sort: "-auth_date" })}`,
      "onu.csv",
    ),
    /* Sukses ekspor dinyatakan sebagai nota status: download yang
       mulai diam-diam tidak memberi tahu pengguna keyboard dan
       pembaca layar bahwa berkasnya sudah dibuat. */
    onSuccess: (r) => {
      setDownloadError("");
      setNote(r.truncated
        ? { text: `CSV export truncated: the ${r.name} file contains the first 50,000 of ${r.total !== null ? nf.format(r.total) : "more"} rows (backend limit). Narrow the filters to export the rest.`, warn: true }
        : { text: `CSV export completed, the ${r.name} file was downloaded.`, warn: false });
    },
    onError: (e: Error) => { setNote(null); setDownloadError(e.message); },
  });

  /* Aksi set_state massal mengikuti keadaan pilihan: semua terpilih sudah
   * nonaktif (admin_state disabled) berarti maksudnya mengaktifkan kembali,
   * bukan mengirim job nonaktif yang tidak mengubah apa pun. Pilihan
   * campuran tetap Nonaktifkan. Keadaan dinilai dari catatan per serial
   * saat dipilih (pickedStates): penilaian lama hanya mengenal baris
   * halaman tampil, jadi pilihan lintas halaman yang semuanya nonaktif
   * jatuh ke Nonaktifkan dan tombolnya mengaku arah yang salah
   * (putaran 280). Serial tanpa catatan (tidak mungkin lewat jalur
   * pilih mana pun) tetap jatuh ke Nonaktifkan. */
  /* Arah dinilai dari ringkasan admin_state hidup seluruh
     pilihan (POST /api/onus/bulk/state-summary, putaran 300):
     catatan pickedStates hanya disegarkan dari baris halaman
     tampil, jadi pilihan lintas halaman yang keadaannya
     berubah tidak pernah terdeteksi. Catatan lokal tetap
     cadangan selagi ringkasan belum tiba. */
  const bulkSummary = useQuery({
    queryKey: ["bulk-state", picked.join(",")],
    queryFn: () => api<{ total: number; enabled: number; disabled: number; unknown: number; ambiguous: number; missing: number; all_disabled: boolean }>(
      "/api/onus/bulk/state-summary", { method: "POST", json: { serials: picked } }),
    enabled: picked.length > 0 && picked.length <= 200,
    refetchInterval: bulk ? 15_000 : 30_000,
  });
  const bulkEnable = bulkSummary.data
    ? bulkSummary.data.all_disabled
    : picked.length > 0 && picked.every((s) => pickedStates.get(s) === "disabled");
  const openBulk = (a: BulkAction) => {
    setBulkFrozenEnable(a === "set_state" ? bulkEnable : null);
    setBulkSerials([...picked]);
    setBulk(a);
  };
  const bulkDialogEnable = bulk === "set_state" ? (bulkFrozenEnable ?? bulkEnable) : bulkEnable;
  const bulkDirectionChanged = bulk === "set_state" && bulkFrozenEnable !== null && bulkEnable !== bulkFrozenEnable;
  /* Ringkasan yang gagal atau belum tiba tidak bisa memvonis
     arah set_state maupun hitungan hilang: cadangan snapshot
     pickedStates hanya untuk label bar, dialog tidak boleh
     mengonfirmasi arah dari cadangan itu (putaran 314, pola
     F312-2). Data basi tertahan cache sesudah penyegaran
     gagal juga belum terverifikasi. */
  const bulkUnverified = bulkSummary.isError || !bulkSummary.data;
  const bulkSetStateUnverified = bulk === "set_state" && bulkUnverified;
  const bulkMissing = bulkUnverified ? 0 : (bulkSummary.data?.missing ?? 0);
  /* Serial ambigu (terdaftar di lebih dari satu OLT dalam scope)
     ditolak backend per serial saat antre seperti serial hilang,
     dan admin_state unknown berarti keadaan kini belum terbaca
     (putaran 318): dialog lama hanya menyebut missing, jadi
     konfirmasi mengaku satu job per ONU padahal serial ambigu
     pasti dilaporkan gagal dan arah set_state menimpa ONU yang
     keadaan adminnya belum terbaca tanpa dinyatakan. */
  const bulkAmbiguous = bulkUnverified ? 0 : (bulkSummary.data?.ambiguous ?? 0);
  const bulkUnknown = bulkUnverified ? 0 : (bulkSummary.data?.unknown ?? 0);
  const bulkDialogLabel = bulk ? (bulk === "set_state" ? (bulkDialogEnable ? "Enable" : "Disable") : BULK_LABELS[bulk]) : "";

  const runBulk = useMutation({
    /* Percobaan baru membatalkan nota aksi sebelumnya: banner
       lama tidak boleh tetap menilai percobaan yang sedang
       berjalan (putaran 128). */
    onMutate: () => setNote(null),
    mutationFn: ({ action, enable, serials }: { action: BulkAction; enable: boolean; serials: string[] }) =>
      api<BulkActionResult>("/api/onus/bulk", {
        method: "POST",
        /* confirm:true wajib di server untuk bulk destruktif
           (delete/reboot/nonaktif, putaran 274 A274-5): mutasi
           ini hanya jalan dari dialog konfirmasi bulk. Arah
           set_state adalah arah beku dialog (putaran 292) dan
           serialnya potret beku dialog (putaran 296), bukan
           keadaan hidup saat mutasi berjalan. */
        json: { serials, action, ...(action === "set_state" ? { enabled: enable } : {}),
          ...(action === "delete_onu" || action === "reboot_onu" || (action === "set_state" && !enable) ? { confirm: true } : {}) },
      }),
    onSuccess: (r) => {
      // Tanpa optimistic update (AGENTS.md): baris baru berubah setelah job selesai.
      setNote({
        text: `${nf.format(r.queued)} ${pluralUnit("job", r.queued)} created${r.failed ? `, ${nf.format(r.failed)} failed: ${
          r.items.filter((i) => i.error).map((i) => `${i.serial_number} (${i.error})`).join("; ")}` : "."}`,
        warn: r.failed > 0,
      });
      setBulk(null);
      setBulkFrozenEnable(null);
      setBulkSerials([]);
      setPicked([]);
      setPickedStates(new Map());
      setPickedLabels(new Map());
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
  /* Catatan admin_state pilihan disegarkan dari baris tampil
     terkini: potret saat memilih lama mengaku arah Enable di
     atas baris yang keadaan adminnya berubah dari luar
     (putaran 282). Catatan lintas halaman dipertahankan. */
  useEffect(() => {
    setPickedStates((prev) => {
      let changed = false;
      const next = new Map(prev);
      for (const r of rows) {
        if (next.has(r.serial_number) && next.get(r.serial_number) !== r.admin_state) {
          next.set(r.serial_number, r.admin_state ?? "");
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [rows]);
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
    if (params.get("cpage") !== null) clean.set("cpage", String(cardPage));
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
  const togglePick = useCallback((serial: string, checked: boolean, adminState: string | null, label: string) => {
    setPicked((prev) => (checked ? [...prev, serial] : prev.filter((s) => s !== serial)));
    setPickedStates((prev) => {
      const next = new Map(prev);
      if (checked) next.set(serial, adminState ?? ""); else next.delete(serial);
      return next;
    });
    setPickedLabels((prev) => {
      const next = new Map(prev);
      if (checked) next.set(serial, label); else next.delete(serial);
      return next;
    });
  }, []);
  const goOnu = useCallback((id: number) => { navigate(`/onu/${id}`); }, [navigate]);

  const labelFor = (key: MultiKey, value: string) => {
    if (value === "none") return "None";
    /* Daftar opsi yang gagal dimuat menjawab "#id" seperti cabang
       pon_port_id di bawah: data undefined sesudah galat bukan
       "Loading…" selamanya untuk chip filter yang aktif
       (putaran 262). */
    /* Daftar terpotong plafon master (putaran 286): nilai di
       luar baris termuat belum tentu tidak ada, jadi chipnya
       menjawab #id seperti keadaan galat, bukan "Not found". */
    const find = <T extends { id: number }>(list: T[] | undefined, isError: boolean, truncated: boolean, name: (t: T) => string) => {
      if (list === undefined) return isError ? `#${value}` : "Loading…";
      const hit = list.find((x) => String(x.id) === value);
      /* Daftar basi tertahan cache selagi penyegarannya gagal
         tidak bisa memvonis nilai hilang: #id seperti cabang
         pon_port_id, bukan "Not found" (putaran 314). */
      return hit ? name(hit) : truncated || isError ? `#${value}` : "Not found";
    };
    switch (key) {
      case "status": return STATUS_OPTIONS.find((o) => o.value === value)?.label ?? "Not found";
      case "signal": return SIGNAL_OPTIONS.find((o) => o.value === value)?.label ?? "Not found";
      case "olt_id": return find(olts.data?.items, olts.isError, !!olts.data?.truncated, (o) => o.is_active ? oltOptionLabel(olts.data?.items ?? [], o, !!olts.data?.truncated) : `${oltOptionLabel(olts.data?.items ?? [], o, !!olts.data?.truncated)} (inactive)`);
      case "vlan_id": return find(vlans.data?.items, vlans.isError, !!vlans.data?.truncated, (v) => `VLAN ${v.vlan_id}`);
      case "zone_id": return find(zones.data?.items, zones.isError, !!zones.data?.truncated, (z) => zoneNameOf(z));
      case "splitter_id": return find(splitters.data?.items, splitters.isError, !!splitters.data?.truncated, (s) => splitterNameOf(s));
      case "download_speed_profile_id": return find(profiles.data?.items, profiles.isError, !!profiles.data?.truncated, (p) => speedProfileNameOf(p));
      case "upload_speed_profile_id": return find(profiles.data?.items, profiles.isError, !!profiles.data?.truncated, (p) => speedProfileNameOf(p));
      case "config_method": return CONFIG_METHOD_OPTIONS.find((o) => o.value === value)?.label ?? "Not found";
      case "tr069_profile_id": return find(tr069Profiles.data?.items, tr069Profiles.isError, !!tr069Profiles.data?.truncated, (p) => tr069ProfileNameOf(p));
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
        /* Daftar OLT terpotong plafon master: opsi PON hanya
           mencakup OLT termuat, jadi port OLT di luar baris
           termuat belum tentu tidak ada; chipnya menjawab #id
           seperti kunci daftar lain (putaran 290, pola
           putaran 286 yang terlewat cabang ini). */
        if (olts.isError || ponError || olts.data?.truncated) return `#${value}`;
        return "Not found";
      }
      /* Chip tipe mengikuti ejaan katalog seperti nilai
         MultiFilter-nya (putaran 292): tautan ?onu_type=f609
         lama berchip "f609" padahal katalog dan backend
         menamainya "F609". */
      case "onu_type": return onuTypes.find((o) => o.value.toLowerCase() === value.toLowerCase())?.value ?? value;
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
  /* Vonis tersaring dinilai dari q yang dijawab server (hasil
     debounce di alamat), bukan ketikan mentah searchText: selagi
     debounce 300 ms berjalan sesudah teks dikosongkan, server
     masih menyaring istilah lama dan daftar kosongnya bukan
     armada kosong (putaran 308, pola F307-1 tab ONU List). */
  const filtering = q.trim() !== "" || activeChips.length > 0;
  const moreActiveCount = MORE_KEYS.reduce((n, k) => n + multi[k].length, 0);
  /* Filter status hanya lewat MultiFilter "Status" (perintah pemilik
   * 2026-12-02: baris pill cepat Semua/Online/LOS/Down/PowerDown/Unknown/
   * Attenuation Tinggi dihapus). Semantiknya tidak berubah: LOS = status los
   * (FO cut), Down = offline, PowerDown = dying_gasp + power_off,
   * attenuation tinggi = filter Signal Fair+Weak+Critical di Filter lainnya.
   * Tautan Dashboard ?status=... tetap jalan dan tercermin di dropdown
   * Status + chip filter aktif. */
  // Opsi tipe = gabungan katalog + nilai tersimpan server
  // (type-options, putaran 302) + nilai baris halaman aktif
  // sebagai cadangan. Mengganti opsi
  // sepenuhnya dengan katalog TIDAK aman: Onu.onu_type adalah string bebas
  // (nama katalog saat authorize, tapi bisa juga tipe pending/legacy seperti
  // "ALL-ONT"), sehingga tipe di luar katalog akan hilang dari filter dan
  // tidak bisa dipilih lagi. Gabungan ini memperbaiki keterbatasan lama
  // (opsi hanya dari halaman aktif) tanpa menghilangkan tipe yang sudah ada.
  /* Dedupe tanpa peka huruf dengan ejaan katalog menang
     (putaran 300): Set peka-huruf lama membuat katalog
     "F609" dan baris "f609" menjadi dua opsi, dan opsi
     barisnya tidak pernah tampak tercentang karena nilai
     terpilih dipetakan ke ejaan katalog. */
  const onuTypes = useMemo(() => {
    const byKey = new Map<string, string>();
    for (const t of (onuTypeCatalog.data?.items ?? []).map((x) => x.name)) byKey.set(t.toLowerCase(), t);
    /* Nilai tersimpan dari type-options server (putaran 302)
       sesudah katalog supaya ejaan katalog menang, lalu baris
       halaman aktif sebagai cadangan selagi opsi server
       belum termuat atau gagal. */
    for (const t of onuTypeOptions.data?.items ?? []) {
      if (!byKey.has(t.toLowerCase())) byKey.set(t.toLowerCase(), t);
    }
    for (const t of rows.map((r) => r.onu_type).filter((x): x is string => !!x)) {
      if (!byKey.has(t.toLowerCase())) byKey.set(t.toLowerCase(), t);
    }
    return [...byKey.values()].map((t) => ({ value: t, label: t }));
  }, [onuTypeCatalog.data, onuTypeOptions.data, rows]);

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
    setPickedStates(new Map());
    setPickedLabels(new Map());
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
                 placeholder="Search name, serial, address…" ariaLabel="Search name, serial, address…: Search ONUs by customer or ONU name, serial number, customer ID, MAC address, address, PPPoE username, or external ID"
                 wrapperClassName="relative min-w-56 flex-1 max-sm:basis-full sm:max-w-md" />
  );
  /* Toolbar hanya saat hasil tidak kosong (pola Unconfigured dan
     daftar lain putaran 122): keadaan kosong tersaring sudah
     memegang Reset filters fiber sendiri, jadi tombol quiet
     toolbar lama membuat satu aksi tampil dua kali di desktop
     dan mobile (tangkapan putaran 424). Galat tetap memegang
     reset toolbar karena aksi galatnya hanya untuk 404.
     Selagi muat awal atau placeholder kosong berjalan Reset ikut
     tampil (putaran 581, pola Logs 574): di mobile tombol ini
     membungkus ke baris sendiri di bawah isian cari setinggi
     44px plus celah 16px, jadi kemunculannya sesudah data tiba
     menggeser kepala Filter turun 60px (terukur live q=a 390px:
     kepala Filter y225 selagi skeleton, y285 sesudah tiba, Reset
     x20 y221); desktop sebaris x880 y172 dan tabel tetap y235.
     Hasil kosong yang sudah tiba tetap hanya Reset empty state. */
  const resetButton = filtering && (rows.length > 0 || onus.isPending
    || (onus.isPlaceholderData && !onus.isError && rows.length === 0)
    || onus.isError) ? (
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
        loading={olts.isPending} error={olts.error?.message ?? null} onRetry={() => olts.refetch()} retryBusy={olts.isFetching} truncated={listTruncation(olts.data)}
        options={(olts.data?.items ?? []).map((o) => ({ value: String(o.id), label: o.is_active ? oltOptionLabel(olts.data?.items ?? [], o, !!olts.data?.truncated) : `${oltOptionLabel(olts.data?.items ?? [], o, !!olts.data?.truncated)} (inactive)` }))} />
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
              /* Nama aksesibel mengikuti teks terlihatnya (putaran
                 351): panel terbuka teksnya "Hide filters", tetapi
                 aria-label lama tetap "More filters" sehingga
                 perintah suara dan pembaca layar menyebut aksi
                 kebalikan dari yang terlihat, beda chevron kartu
                 halaman ini yang namanya mengikuti keadaan. */
              aria-label={moreActiveCount ? `${showMoreFilters ? "Hide" : "More"} filters, ${nf.format(moreActiveCount)} selected` : showMoreFilters ? "Hide filters" : "More filters"}>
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
          {/* Dua kolom di desktop (putaran 419): empat kelompok
              bertumpuk selebar panel menyisakan separuh kanan
              kosong dan mendorong tabel sekitar 470px ke bawah
              pada 1600px; grid dua kolom memakai ruang itu
              tanpa menyempitkan kontrolnya, mobile tetap satu
              kolom bertumpuk. */}
          {/* Kolom mandiri per pasangan kelompok (putaran 529):
              grid baris bersama lama meregangkan keempat kelompok
              menjadi 132px setinggi kelompok dua baris, sehingga
              Device dan Location and status yang isinya satu baris
              (74px) menyisakan ruang kosong 58px di bawah tombolnya
              dan panel 368px; pasangan Device+Service dan
              TR-069+Location masing-masing 218px seimbang, urutan
              DOM/tab dan tumpukan mobile satu kolom tidak berubah. */}
          <div className="grid gap-5 lg:grid-cols-2 lg:gap-x-10">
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
              {/* Nilai onu_type dipetakan ke ejaan katalog yang
                  cocok tanpa peka huruf: tautan ?onu_type=f609
                  lama tampil sebagai yatim ganda di popover
                  sementara backend mencocokkannya per lower(name)
                  (putaran 282). */}
              <MultiFilter label="ONU Type" value={multi.onu_type.map((v) => onuTypes.find((o) => o.value.toLowerCase() === v.toLowerCase())?.value ?? v)} onChange={(v) => patch({ onu_type: v })}
                loading={onuTypeCatalog.isPending || onuTypeOptions.isPending} error={onuTypeCatalog.error?.message ?? onuTypeOptions.error?.message ?? null} onRetry={() => Promise.all([onuTypeCatalog.refetch(), onuTypeOptions.refetch()])} retryBusy={onuTypeCatalog.isFetching || onuTypeOptions.isFetching} truncated={listTruncation(onuTypeCatalog.data) ?? listTruncation(onuTypeOptions.data)}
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
                onRetry={() => Promise.all([...(olts.isError ? [olts.refetch()] : []), ...ponDetails.map((d) => d.refetch())])}
                retryBusy={ponDetails.some((d) => d.isFetching)} truncated={listTruncation(olts.data)}
                options={ponOptions} />
                </div>
              </div>
              <div role="group" aria-labelledby={`configured-filter-grup-layanan-${idSuffix}`}>
                <p id={`configured-filter-grup-layanan-${idSuffix}`} className={`${metaLabel} mb-3`}>Service</p>
                <div className={`${wrapRow} items-center`}>
              <MultiFilter label="Download Profile" value={multi.download_speed_profile_id}
                onChange={(v) => patch({ download_speed_profile_id: v })}
                loading={profiles.isPending} error={profiles.error?.message ?? null} onRetry={() => profiles.refetch()} retryBusy={profiles.isFetching} truncated={listTruncation(profiles.data)}
                options={[{ value: "none", label: "None" }, ...(profiles.data?.items ?? []).filter((p) => kindIs(p.direction, "download"))
                  .map((p) => ({ value: String(p.id), label: profileLabel(speedProfileNameOf(p), p.speed_kbps) }))]} />
              <MultiFilter label="Upload Profile" value={multi.upload_speed_profile_id}
                onChange={(v) => patch({ upload_speed_profile_id: v })}
                loading={profiles.isPending} error={profiles.error?.message ?? null} onRetry={() => profiles.refetch()} retryBusy={profiles.isFetching} truncated={listTruncation(profiles.data)}
                options={[{ value: "none", label: "None" }, ...(profiles.data?.items ?? []).filter((p) => kindIs(p.direction, "upload"))
                  .map((p) => ({ value: String(p.id), label: profileLabel(speedProfileNameOf(p), p.speed_kbps) }))]} />
              <MultiFilter label="VLAN" value={multi.vlan_id} onChange={(v) => patch({ vlan_id: v })}
                loading={vlans.isPending} error={vlans.error?.message ?? null} onRetry={() => vlans.refetch()} retryBusy={vlans.isFetching} truncated={listTruncation(vlans.data)}
                options={[{ value: "none", label: "None" }, ...(vlans.data?.items ?? []).map((v) => ({ value: String(v.id), label: `VLAN ${vlanOptionLabel(v.vlan_id, v.name)}` }))]} />
              <MultiFilter label="WAN Mode" value={multi.wan_mode} onChange={(v) => patch({ wan_mode: v })}
                options={WAN_MODE_OPTIONS} />
              <MultiFilter label="ONU Mode" value={multi.onu_mode} onChange={(v) => patch({ onu_mode: v })}
                options={ONU_MODE_OPTIONS} />
                </div>
              </div>
            </div>
            <div className="flex flex-col gap-5">
              <div role="group" aria-labelledby={`configured-filter-grup-tr069-akses-${idSuffix}`}>
                <p id={`configured-filter-grup-tr069-akses-${idSuffix}`} className={`${metaLabel} mb-3`}>TR-069 and access</p>
                <div className={`${wrapRow} items-center`}>
              <MultiFilter label="Configuration method" value={multi.config_method} onChange={(v) => patch({ config_method: v })}
                options={CONFIG_METHOD_OPTIONS} />
              <MultiFilter label="TR-069 Profile" value={multi.tr069_profile_id}
                onChange={(v) => patch({ tr069_profile_id: v })}
                loading={tr069Profiles.isPending} error={tr069Profiles.error?.message ?? null} onRetry={() => tr069Profiles.refetch()} retryBusy={tr069Profiles.isFetching} truncated={listTruncation(tr069Profiles.data)}
                options={[{ value: "none", label: "None" }, ...(tr069Profiles.data?.items ?? []).map((p) => ({ value: String(p.id), label: tr069ProfileNameOf(p) }))]} />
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
                loading={zones.isPending} error={zones.error?.message ?? null} onRetry={() => zones.refetch()} retryBusy={zones.isFetching} truncated={listTruncation(zones.data)}
                options={[{ value: "none", label: "None" }, ...(zones.data?.items ?? []).map((z) => ({ value: String(z.id), label: zoneLabelOf(zones.data?.items ?? [], z, !!zones.data?.truncated) }))]} />
              <MultiFilter label="Splitter" value={multi.splitter_id}
                onChange={(v) => patch({ splitter_id: v })}
                loading={splitters.isPending} error={splitters.error?.message ?? null} onRetry={() => splitters.refetch()} retryBusy={splitters.isFetching} truncated={listTruncation(splitters.data)}
                options={[{ value: "none", label: "None" }, ...(splitters.data?.items ?? []).map((s) => ({ value: String(s.id), label: splitterLabelOf(splitters.data?.items ?? [], s, !!splitters.data?.truncated) }))]} />
              <MultiFilter label="Admin status" value={multi.admin_state} onChange={(v) => patch({ admin_state: v })}
                options={ADMIN_STATE_OPTIONS} />
                </div>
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
          {/* Cakupan ekspor ikut nama aksesibel (putaran 337):
              ekspor mengikuti saringan aktif, tetapi teks
              "Export CSV" polos terbaca mengekspor semua ONU
              juga selagi daftar tersaring. */}
          <Button className="max-md:ml-auto" onClick={() => exportCsv.mutate()} busy={exportCsv.isPending}
                  /* Sibuk diawali Preparing… seperti teks
                     terlihatnya, cakupan ekspor tetap ikut
                     (putaran 353). */
                  aria-label={exportCsv.isPending
                    ? (searchText.trim() !== "" || activeChips.length > 0 ? "Preparing… Export CSV of the filtered ONUs" : "Preparing… Export CSV of all ONUs")
                    : searchText.trim() !== "" || activeChips.length > 0 ? "Export CSV of the filtered ONUs" : "Export CSV of all ONUs"}>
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
      {total > 50000 && !onus.isPlaceholderData && (
        /* Bentuk banner yang sama dengan peringatan lain di halaman
           ini dan Dashboard: teks warn polos lama terbaca catatan
           kaki, bukan peringatan batas ekspor. Selagi placeholder,
           totalnya milik filter sebelumnya, jadi banner menunggu
           data filter ini seperti kapsul hitungan (putaran 314). */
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
        resetKey={`${page}-${size}-${q}-${JSON.stringify(multi)}`}
        cardPageSize={12}
        cardPage={cardPage}
        onCardPageChange={(cp) => patch({ cpage: cp > 1 ? cp : undefined }, false)}
        tallRows
        /* Kartu mobile tertutup terukur ulang putaran 568 dari
           12 kartu halaman pertama: nama satu baris + kapsul Rx
           146px, strip Rx tanpa bacaan 141,9px, nama dua baris
           161,3px. Di kartu sempit (di bawah sekitar 360px:
           viewport di bawah 400px satu kolom, 640-775px dua
           kolom) nama modal membungkus dua baris sehingga kartu
           modal 161,3px, sedangkan skeleton tetap 147px lama
           membuat empat kartu skeleton ponsel 390px menyusut
           total sekitar 23px saat data tiba (610,5 berbanding
           588px) dan di 320px sekitar 74px. Kelas per rentang
           mencerminkan tinggi modalnya, pola Unconfigured
           putaran 543 dan Users putaran 558.
           Skeleton bar 67px + celah 4px = pitch baris 71px. */
        skeletonRowClass="h-[67px]"
        cardSkeletonHeight={146}
        cardSkeletonClass="max-[400px]:h-[161px] min-[400px]:max-sm:h-[146px] sm:max-[776px]:h-[161px] min-[776px]:max-lg:h-[146px]"
        query={{ ...onus, data: rows, refetch: retryOnus }}
        loadingText="Loading configured ONUs…"
        /* Tanpa filter aktif, daftar kosong berarti memang belum ada
           ONU terkonfigurasi, bukan filter yang tidak cocok. */
        empty={filtering ? "No ONUs match these filters." : "No configured ONUs yet."}
        /* Ikon kosong tersaring kaca pembesar seperti daftar fokus
           lain (Unconfigured, Settings): ikon halaman polos lama
           membuat hasil filter kosong terbaca armada kosong
           sungguhan (putaran 146). */
        emptyIcon={filtering ? <MagnifyingGlass size={22} aria-hidden /> : <ListBullets size={22} aria-hidden />}
        /* Aksi tunggal keadaan kosong adalah aksi utama permukaan itu
           (DESIGN §8: sebab + satu aksi), jadi tombol isi fiber seperti
           Reset filters Unconfigured dan tombol tambah settings, bukan
           tautan quiet yang tenggelam di tengah kartu kosong. */
        emptyAction={filtering ? (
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
              <input type="checkbox" className={checkboxClass} aria-label={`Select all ${nf.format(rows.length)} ${pluralUnit("ONU", rows.length)} on this page`} checked={allPicked}
                     ref={(el) => { if (el) el.indeterminate = somePicked && !allPicked; }}
                     onChange={(e) => {
                       setPicked((prev) => e.target.checked
                         ? [...new Set([...prev, ...rows.map((r) => r.serial_number)])]
                         : prev.filter((s) => !rows.some((r) => r.serial_number === s)));
                       /* Catatan keadaan mengikuti pilihan kepala
                          yang sama (putaran 280). */
                       setPickedStates((prev) => {
                         const next = new Map(prev);
                         for (const r of rows) {
                           if (e.target.checked) next.set(r.serial_number, r.admin_state ?? "");
                           else next.delete(r.serial_number);
                         }
                         return next;
                       });
                       setPickedLabels((prev) => {
                         const next = new Map(prev);
                         for (const r of rows) {
                           if (e.target.checked) next.set(r.serial_number, onuDisplayName(r));
                           else next.delete(r.serial_number);
                         }
                         return next;
                       });
                     }} />
              </span>
            </label>
          /* Kolom centang 5%: label memenuhi sel (tinggi 46px), tetapi
             lebar 4% lama hanya ±38px pada tabel 1024px sehingga
             target sentuh efektif di bawah patokan 40px; 5% memberi
             ±46px di lebar tersempit tabel. Ruangnya dari Nama. */
          ), className: "w-[5%] text-center" },
          /* Di lg (1024 sampai 1279px) Splitter disembunyikan sesuai
             urutan kolom sekunder DESIGN §9 (Splitter, lalu Zone,
             lalu Rx OLT) dan ruangnya dibagi ke kolom yang selalu
             terlihat (putaran 544): sembilan kolom sekaligus di
             tabel 942px pada 1024px membuat segmen OLT · PON
             membungkus dua baris di semua baris (ruang pakai 76px
             dari kebutuhan sekitar 104px, span 40px), Zone
             Kismantoro01 patah di tengah kata (kebutuhan sekitar
             90px), kapsul Rx ONU 93px meluber dari ruang pakai
             85px, dan baris meninggi 95 sampai 113px berbanding
             71 sampai 79px di 1280px. Lebar lg kini berjumlah 100%
             tanpa Splitter (5+8+28+15+7+13+13+11): Status 8%
             memberi ruang pakai 47px untuk kepala 44px, OLT · PON
             15% memberi 113px, Zone 13% memberi 94px, Rx ONU 13%
             memberi 94px untuk kapsul 93px. Mulai xl Splitter
             kembali tampil dan semua lebar kembali ke susunan lama
             berjumlah 100% (5+7+23+11+7+17+11+10+9); di 2xl
             Splitter 19% dari Zone 9% seperti putaran 106. */
          { label: "Status", className: "w-[8%] text-center xl:w-[7%]" },
          /* "Serial number ↑" dilebur ke kolom Nama pelanggan (Tahap 3);
             sortir server auth date terbaru dulu di query. */
          { label: "Customer Name", className: "w-[28%] xl:w-[23%]" },
          { label: "OLT · PON", className: "w-[15%] xl:w-[11%]" },
          { label: "VLAN", className: "w-[7%] text-right" },
          { label: "Splitter", className: "hidden xl:table-cell xl:w-[17%] 2xl:w-[19%]" },
          { label: "Zone", className: "hidden w-[13%] lg:table-cell xl:w-[11%] 2xl:w-[9%]" },
          { label: "Rx ONU", className: "w-[13%] text-right xl:w-[10%]" },
          { label: "Rx OLT", className: "hidden w-[11%] text-right lg:table-cell xl:w-[9%]" }]}
        card={(o: OnuRow) => (
          <ConfiguredCard key={o.id} o={o} oltLabel={oltLabelById(olts.data?.items ?? [], o.olt_id, o.olt_name, !!olts.data?.truncated)} checked={pickedSet.has(o.serial_number)}
                          onToggle={togglePick} onNavigate={goOnu} />
        )}
        row={(o: OnuRow) => (
          <ConfiguredRow key={o.id} o={o} oltLabel={oltLabelById(olts.data?.items ?? [], o.olt_id, o.olt_name, !!olts.data?.truncated)} checked={pickedSet.has(o.serial_number)}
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
      <PageFooter from={(onus.data.page - 1) * onus.data.size + 1} to={Math.min(onus.data.page * onus.data.size, total)} total={total} unit="ONU" busy={onus.isPlaceholderData}>
        {/* FooterPager bersama (putaran 234): pager + pemilih per
            halaman satu sumber dengan Logs. */}
        <FooterPager page={page} pages={pages} onPage={(p) => patch({ page: p }, false)} label="Configured ONU list pagination" size={size} onSize={(v) => patch({ size: v })} />
      </PageFooter>
      )}

      {/* gap-y-2 setoken baris bungkus banner bertombol
          (putaran 178/179): gap-3 rata membuat baris tombol
          kedua di mobile 4px lebih jauh dari baris teksnya
          daripada banner sejenis (putaran 180). */}
      {picked.length > 0 && (
        /* +1px: navbar bawah mobile h-16 (64px) plus border atas 1px =
           65px; bottom 4rem saja membuat bar ini tumpang tindih
           geometris 1px dengan navbar (terukur putaran 532: bar
           bottom 780px, navbar mulai y=779px di viewport 844px).
           Pola sama di bar aksi AuthorizeOnu. */
        <div className={`sticky bottom-[calc(4rem+1px+env(safe-area-inset-bottom))] z-30 mt-4 ${wrapCenterRow} rounded-xl border border-subtle bg-surface p-5 shadow-overlay lg:bottom-0`}>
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
          {/* Dialog konfirmasi bulk dibuka manual tanpa
              Dialog.Trigger Radix: tiap pemicu menyatakan
              haspopup dialog dan expanded mengikuti aksi
              bulk-nya sendiri, pola pemicu TR-069 putaran 372.
              Keadaan terhalang di atas 200 pun tetap membuka
              dialog yang menyebut sebabnya, jadi haspopup
              tidak bersyarat (putaran 373). */}
          <Button size="sm" variant="danger" blocked={picked.length > 200} aria-label={`Reboot ${nf.format(picked.length)} selected ${pluralUnit("ONU", picked.length)}${picked.length > 200 ? " (exceeds the limit of 200 ONUs per bulk action)" : ""}`} aria-haspopup="dialog" aria-expanded={bulk === "reboot_onu"} onClick={() => openBulk("reboot_onu")}>Reboot</Button>
          <Button size="sm" variant="danger" blocked={picked.length > 200} aria-label={`Resync ${nf.format(picked.length)} selected ${pluralUnit("ONU", picked.length)}${picked.length > 200 ? " (exceeds the limit of 200 ONUs per bulk action)" : ""}`} aria-haspopup="dialog" aria-expanded={bulk === "resync_onu"} onClick={() => openBulk("resync_onu")}>Resync</Button>
          <Button size="sm" variant={bulkEnable ? "secondary" : "danger"} blocked={picked.length > 200} aria-label={`${bulkEnable ? "Enable" : "Disable"} ${nf.format(picked.length)} selected ${pluralUnit("ONU", picked.length)}${picked.length > 200 ? " (exceeds the limit of 200 ONUs per bulk action)" : ""}`} aria-haspopup="dialog" aria-expanded={bulk === "set_state"} onClick={() => openBulk("set_state")}>{bulkEnable ? "Enable" : "Disable"}</Button>
          <Button size="sm" aria-label={`Clear selection of ${nf.format(picked.length)} ${pluralUnit("ONU", picked.length)}`} onClick={() => { setPicked([]); setPickedStates(new Map()); setPickedLabels(new Map()); requestAnimationFrame(() => focusFirstVisible('main input[type="search"]')); }}>Clear selection</Button>
          {/* Hapus dipisah visual ke ujung kanan bar (ml-auto) dan terisi
              penuh: aksi paling merusak di bar ini, jangan berderet
              setara dengan aksi destruktif lain. */}
          {isManager && (
            <Button size="sm" variant="dangerSolid" className="ml-auto" blocked={picked.length > 200} aria-label={`Delete ${nf.format(picked.length)} selected ${pluralUnit("ONU", picked.length)}${picked.length > 200 ? " (exceeds the limit of 200 ONUs per bulk action)" : ""}`} aria-haspopup="dialog" aria-expanded={bulk === "delete_onu"} onClick={() => openBulk("delete_onu")}>Delete</Button>
          )}
        </div>
      )}

      {bulk && (
        <Confirm
          title={`${bulkDialogLabel} ${nf.format(bulkSerials.length)} ${pluralUnit("ONU", bulkSerials.length)}?`}
          body={`One job is created per ONU and run by the worker. ${
            bulk === "delete_onu"
              ? "The ONUs will be deleted from the OLT and from the Nexfiber list. Signal History will be retained."
              : bulk === "set_state"
                ? bulkDialogEnable
                  ? "ONU services will be re-enabled on the OLT. Changes will only be visible after the jobs complete."
                  : "All ONU services will be turned off on the OLT. Changes will only be visible after the jobs complete."
                : "Changes will only be visible after the jobs complete."
          }${bulkDirectionChanged ? " The admin state of the selection changed while this dialog was open, so the action direction is no longer the one shown here. Close this dialog and review the selection again." : ""}${bulkMissing > 0 ? ` ${nf.format(bulkMissing)} of the selected ${pluralUnit("ONU", bulkMissing)} ${bulkMissing === 1 ? "is" : "are"} no longer available and will be reported as failed.` : ""}${bulkAmbiguous > 0 ? ` ${nf.format(bulkAmbiguous)} of the selected serial ${pluralUnit("number", bulkAmbiguous)} ${bulkAmbiguous === 1 ? "matches ONUs" : "match ONUs"} on more than one OLT and will be reported as failed.` : ""}${bulk === "set_state" && bulkUnknown > 0 ? ` ${nf.format(bulkUnknown)} of the selected ${pluralUnit("ONU", bulkUnknown)} ${bulkUnknown === 1 ? "has" : "have"} no admin state read yet.` : ""}${bulkUnverified ? " Whether any of the selection is no longer available could not be verified yet; unavailable ONUs will be reported as failed." : ""}`}
          action={bulkDialogLabel}
          /* Pilihan di atas batas backend membuka dialog ini
             dalam keadaan terhalang: sebabnya terbaca di kaki
             dialog, bukan hanya di bar yang tertutup dialog.
             Sebab kaki hanya yang belum tampil di badan atau
             nota dialog (putaran 594): arah set_state yang
             berubah sudah kalimat badan, ringkasan yang belum
             terverifikasi sudah kalimat badan plus nota dan
             tombol Try Again di bawah. Penahan konfirmasi
             tetap rantai penuh. */
          disabled={bulkSerials.length > 200 || bulkDirectionChanged || bulkSetStateUnverified}
          disabledReason={bulkSerials.length > 200 ? "Maximum 200 ONUs per bulk action. Reduce your selection first." : undefined}
          // Aktifkan bukan aksi destruktif: tombolnya cobalt seperti
          // modal Aktifkan ONU tunggal, bukan merah bawaan Confirm.
          danger={!(bulk === "set_state" && bulkDialogEnable)}
          busy={runBulk.isPending}
          error={runBulk.error?.message}
          onConfirm={() => { if (!bulkDirectionChanged && !bulkSetStateUnverified) runBulk.mutate({ action: bulk, enable: bulkDialogEnable, serials: bulkSerials }); }}
          /* Tutup mewariskan galatnya ke nota halaman lalu
             mereset mutasi: konfirmasi aksi massal berikutnya
             tidak dibuka dengan galat aksi sebelumnya
             (putaran 128). */
          onClose={() => {
            if (runBulk.isError) setNote({ text: runBulk.error.message, warn: true });
            runBulk.reset();
            setBulk(null);
            setBulkFrozenEnable(null);
            setBulkSerials([]);
          }}
        >
          {/* Daftar serial potret dialog (putaran 296): pilihan
              lintas halaman tidak terlihat dari halaman tampil,
              jadi jumlah saja tidak cukup untuk meninjau aksi
              destruktif. Daftarnya mono, bergulir di dalam
              dialog, dan urutannya urutan pilihan operator. */}
          {bulkUnverified && (
            /* Jalan coba lagi untuk ringkasan yang belum
               terverifikasi (putaran 314): sebab tertahannya
               konfirmasi set_state terbaca di kaki dialog,
               pemulihan ringkasannya di sini. */
            <div className="mt-4 flex flex-wrap items-center gap-3">
              <p className={mutedText} role="status">The selection state could not be verified yet.</p>
              {/* Nama berkualifikasi + kapital Try Again setoken
                  tombol coba lagi lain (putaran 331): bentuk polos
                  lama satu-satunya Try again tanpa kualifikasi dan
                  berkapital kecil di aplikasi. Refetch yang berhasil
                  melepas blok belum-terverifikasi ini dari DOM
                  bersama tombol yang terfokus, jadi fokus jatuh ke
                  body di dalam dialog yang masih terbuka; helper
                  bersama memindahkannya ke kontrol aktif pertama
                  dialog (putaran 525). */}
              <Button size="sm" aria-label="Try Again loading the selection state" busy={bulkSummary.isFetching} disabled={bulkSummary.isFetching} onClick={(e) => void retryRestoringFocus(() => bulkSummary.refetch(), e.currentTarget.closest('[role="dialog"]'))}>Try Again</Button>
            </div>
          )}
          <div className="mt-4">
            <p className="text-sm font-semibold">Selected ONUs</p>
            {/* Daftar bergulir tanpa elemen fokusabel di dalamnya:
                tabIndex 0 supaya keyboard bisa menggulirnya, pola
                blok pre fokusabel Logs putaran 331 (putaran 333). */}
            <ul tabIndex={0} aria-label={`Selected ONUs, ${nf.format(bulkSerials.length)} ${pluralUnit("ONU", bulkSerials.length)}`}
                className="mt-2 max-h-44 overflow-y-auto overscroll-contain rounded-lg border border-subtle bg-subtle px-3 py-2">
              {bulkSerials.map((s) => (
                <li key={s} className="flex flex-wrap items-baseline gap-x-2 py-1 text-sm">
                  <span className="min-w-0 break-words font-medium">{pickedLabels.get(s) || s}</span>
                  {pickedLabels.get(s) && pickedLabels.get(s) !== s && <span className="font-mono-num text-muted">{s}</span>}
                </li>
              ))}
            </ul>
          </div>
        </Confirm>
      )}

      {/* ponytail: pilih-semua di header kolom pertama hanya untuk halaman yang
          tampil, bukan seluruh hasil filter; pilihan bertahan lintas halaman
          server sampai batas 200 ONU per aksi massal di backend (BULK_MAX).
          skipped: "pilih semua hasil filter", tambah kalau operator memang butuh
          aksi >200 ONU sekaligus. */}
    </>
  );
}
