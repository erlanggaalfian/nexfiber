/** Configured — PRD 3.4.5, wireframe DESIGN 12.5. Daftar ONU terkonfigurasi: cari, filter
 *  multi-pilih (tersimpan di URL), aksi massal, Ekspor CSV yang mengikuti filter aktif.
 *
 *  Semua tabel/dropdown/konfirmasi memakai komponen bersama di components/crud.tsx dan
 *  data.tsx — jangan menulis markup tabel/drawer sendiri di sini (itu yang membuat halaman
 *  kehilangan animasi MOTION 2, lihat bug UserManagement sebelumnya).
 *
 *  Bucket sinyal TIDAK dihitung di halaman ini: nilai dBm dirender lewat OpticalBadge dan
 *  filternya dikirim ke backend (app/core/signal.py). Satu definisi bucket saja.
 */
import { CaretDown, ListBullets, MagnifyingGlass } from "@phosphor-icons/react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { memo, useCallback, useEffect, useId, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import {
  Confirm, FilterChip, MetaItem, MobileCard, MultiFilter, TableCard, filterInput, focusFirstVisible, orDash,
} from "../components/crud";
import { fmtAgo, fmtDateTime, PageTitle, RX_BUCKETS, fmt1, nf, onuDisplayName, onuStatusKey, ponLabel, profileLabel, reasonLabel, statusAccent, statusParts } from "../components/data";
import { OpticalBadge } from "../components/ui/OpticalBadge";
import { StatusBadge, TonePill } from "../components/ui/StatusBadge";
import { Button } from "../components/ui/button";
import { PageFooter, Pagination } from "../components/ui/Pagination";
import { MobileFilterHead } from "../components/ui/MobileFilterHead";
import {
  api, download, qsMulti,
  type BulkActionResult, type Olt, type OnuRow, type OnuType, type Page, type SpeedProfile,
  type Splitter, type Vlan, type Zone,
} from "../lib/api";
import { useAuth } from "../lib/auth";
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
  { value: "los", label: "Tanpa bacaan" },
];

const SIZES = [25, 50, 100, 200];

/** Filter yang disimpan di URL; multi = daftar, single = satu nilai. */
const MULTI_KEYS = ["status", "signal", "olt_id", "vlan_id", "zone_id", "splitter_id",
                    "download_speed_profile_id", "upload_speed_profile_id", "onu_type"] as const;
type MultiKey = (typeof MULTI_KEYS)[number];

type BulkAction = "reboot_onu" | "resync_onu" | "set_state" | "delete_onu";

const BULK_LABELS: Record<BulkAction, string> = {
  reboot_onu: "Reboot",
  resync_onu: "Sinkron ulang",
  set_state: "Nonaktifkan",
  delete_onu: "Hapus",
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

const ConfiguredCard = memo(function ConfiguredCard({ o, checked, onToggle, onNavigate }: ConfiguredRowProps) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const statusKey = onuStatusKey(o);
  /* Sebab terakhir hanya masuk dropdown detail, dan hanya bila ONU tidak
     online serta sebabnya bukan nama statusnya sendiri: di muka kartu
     logo status sudah cukup menunjukkan keadaan (perintah pemilik
     2026-12-01), sebab lengkap tetap di halaman detail. */
  const showReason = o.status !== "online" && o.last_down_reason && o.last_down_reason !== o.status;
  const pon = ponLabel(o.slot, o.port, o.onu_index);
  /* Kotak pilih bernama pelanggan seperti kartunya, bukan nomor seri
     saja: daftar kotak centang pembaca layar terbaca sebagai deretan
     nomor seri tanpa tahu pelanggan mana yang dipilih. */
  const pickLabel = onuDisplayName(o) === o.serial_number ? o.serial_number : `${onuDisplayName(o)} (${o.serial_number})`;
  return (
    /* Bantalan kartu 20px dari MobileCard (p-5); jarak antar kartu 16px
       dari tray TableCard bersama, sama dengan daftar mobile lain. */
    <MobileCard onClick={() => onNavigate(o.id)} ariaLabel={`Detail ONU ${onuDisplayName(o)}`} className={statusAccent(statusKey)}>
      {/* Muka kartu mengikuti prototipe: ikon status, nama + serial,
          checkbox pilih, chevron detail, lalu metadata Rx dan PON dua
          kolom berlabel kecil. Detail lain masuk dropdown chevron. */}
      <div className="flex items-start gap-3">
        <StatusBadge status={statusKey} reason={o.last_down_reason} withLabel={false} />
        <div className="min-w-0 flex-1">
          {/* Tiga baris: klaster checkbox+chevron 88px menyempitkan kolom nama,
              dua baris memotong nama panjang seperti "Bapak Gatot suharto
              (terminal Ngadirojo)" yang sebelumnya utuh. ONU tanpa nama
              (armada TGR) berjudul nomor seri lewat onuDisplayName, bukan
              strip yang tidak membedakan kartu satu dari lainnya. */}
          {/* break-words + title seperti nama di tabel desktop: nama
              token tunggal bergaris bawah ("Moch_amin_(rumah_pabrik)")
              tidak punya titik patah alami sehingga terpotong menyamping
              di kartu mobile tanpa cara membaca utuhnya. */}
          <span className="line-clamp-3 text-[15px] font-semibold leading-snug break-words text-ink" title={onuDisplayName(o)}>{onuDisplayName(o)}</span>
          <span className="mt-0.5 block truncate font-mono-num text-xs text-muted" title={o.serial_number}>{o.serial_number}</span>
        </div>
        {/* Klaster kontrol kanan: checkbox dan chevron sama-sama target
            44px dan sejajar tengah, bukan checkbox menempel atas dengan
            chevron melayang di bawahnya. */}
        <div className="flex shrink-0 items-center">
          <label className="flex size-11 cursor-pointer items-center justify-center rounded-full transition-colors hover:bg-subtle active:bg-subtle has-[:focus-visible]:outline has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-fiber" onClick={(e) => e.stopPropagation()}>
            <input
              className="size-5 shrink-0 accent-brand"
              type="checkbox"
              aria-label={`Pilih ${pickLabel}`}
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
            aria-expanded={open}
            aria-controls={panelId}
            aria-label={`${open ? "Sembunyikan" : "Tampilkan"} detail ${onuDisplayName(o)}`}
            onClick={(e) => { e.stopPropagation(); setOpen((v) => !v); }}
            className="flex size-11 shrink-0 items-center justify-center rounded-full text-muted transition duration-150 ease-out motion-reduce:transition-none hover:bg-subtle active:bg-subtle"
          >
            <CaretDown size={16} aria-hidden className={`transition-transform duration-150 ease-out motion-reduce:transition-none ${open ? "rotate-180" : ""}`} />
          </button>
        </div>
      </div>
      <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-3">
        <MetaItem label="Rx ONU"><RxValue o={o} /></MetaItem>
        <MetaItem label="PON" mono>{o.olt_name} · {pon}</MetaItem>
      </dl>
      {open && (
        <div id={panelId} className="mt-4 animate-[entrance-rise_150ms_ease-out] border-t border-subtle pt-3.5 motion-reduce:animate-none">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-3">
            {/* Waktu persis terlihat dengan relatif di bawahnya
                (pola kartu Unconfigured): title hover tidak
                terjangkau sentuhan di kartu mobile. */}
            <MetaItem label="Terlihat" mono>
              {fmtDateTime(o.last_seen_at)}
              <span className="block text-xs font-normal text-muted">{fmtAgo(o.last_seen_at)}</span>
            </MetaItem>
            {/* Nilai kosong strip redup orDash, satu bahasa dengan kartu
                Daftar ONU: strip string polos tampil sewarna tinta
                seperti data. */}
            <MetaItem label="Tipe ONU">{orDash(o.onu_type)}</MetaItem>
            <MetaItem label="OLT">{o.olt_name}</MetaItem>
            <MetaItem label="VLAN" mono>{orDash(o.vlan_number)}</MetaItem>
            <MetaItem label="Rx OLT">
              <OpticalBadge kind="neutral" title={o.olt_rx_power_dbm === null ? "Rx OLT: tanpa bacaan" : `Rx OLT ${fmt1(Number(o.olt_rx_power_dbm))} dBm`} dbm={o.olt_rx_power_dbm === null ? null : Number(o.olt_rx_power_dbm)} />
            </MetaItem>
            <MetaItem label="Splitter" mono>{o.splitter_name ?? NONE}</MetaItem>
            {/* Zona satu keluarga identitas master dengan Splitter:
                kosongnya None, bukan strip (blok identitas Detail ONU). */}
            <MetaItem label="Zona">{o.zone_name ? o.zone_name : NONE}</MetaItem>
            {showReason && (
              /* Sebab adalah prosa, bukan angka mono (sama seperti
                 kartu Daftar ONU): membungkus sebagai kalimat. */
              <MetaItem label="Sebab" className="col-span-2">{reasonLabel(o.last_down_reason)}</MetaItem>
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
  if (!m) return <>{name}</>;
  return (
    <>
      <span className="font-mono-num font-medium text-ink">{m[1]}</span>
      {m[2] && <span className="text-muted"> · {m[2]}</span>}
    </>
  );
}

const ConfiguredRow = memo(function ConfiguredRow({ o, checked, onToggle, onNavigate }: ConfiguredRowProps) {
  const pickLabel = onuDisplayName(o) === o.serial_number ? o.serial_number : `${onuDisplayName(o)} (${o.serial_number})`;
  return (
    <tr
      /* content-visibility: baris di luar viewport dilewati rendernya.
       * Windowing TableCard sudah membatasi mount 50 baris per langkah, tapi
       * saat scroll jauh jumlah baris ter-mount tetap tumbuh. Estimasi 56px =
       * tinggi baris 2-baris identitas (nama + SN, Tahap 3); `auto` mengingat
       * tinggi asli setelah pertama tampil, jadi baris nama 2-baris tidak
       * melompat. */
      style={{ contentVisibility: "auto", containIntrinsicSize: "auto 56px" }}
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
            className="size-5 accent-brand"
            type="checkbox"
            aria-label={`Pilih ${pickLabel}`}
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
         * tooltip kustom. Kartu mobile halaman ini tetap berlabel karena
         * sentuhan tidak punya hover. */}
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
        <span className="block break-words text-sm font-semibold text-ink" title={onuDisplayName(o)}>
          {onuDisplayName(o)}
        </span>
        <span className="block break-words font-mono-num text-xs text-muted"
              title={o.onu_type ? `${o.serial_number} · ${o.onu_type}` : o.serial_number}>
          {o.serial_number}{o.onu_type ? ` · ${o.onu_type}` : ""}
        </span>
      </td>
      <td className="text-left">
        <span className="block max-w-44 break-words"
              title={`${o.olt_name} · ${ponLabel(o.slot, o.port, o.onu_index)}`}>
          <span className="font-semibold text-ink">{o.olt_name}</span>
          <span className="text-faint"> · </span>
          <span className="font-mono-num text-muted">{ponLabel(o.slot, o.port, o.onu_index)}</span>
        </span>
      </td>
      <td className="text-right font-mono-num font-semibold text-ink">{orDash(o.vlan_number)}</td>
      <td className="hidden text-left lg:table-cell">
        <span className="block break-words" title={o.splitter_name ?? undefined}>
          {o.splitter_name ? <SplitterName name={o.splitter_name} /> : NONE}
        </span>
      </td>
      <td className="hidden text-left text-muted lg:table-cell">
        <span className="block break-words" title={o.zone_name ?? undefined}>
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
        <OpticalBadge kind="neutral" title={o.olt_rx_power_dbm === null ? "Rx OLT: tanpa bacaan" : `Rx OLT ${fmt1(Number(o.olt_rx_power_dbm))} dBm`}
          dbm={o.olt_rx_power_dbm === null ? null : Number(o.olt_rx_power_dbm)} />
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

  const q = params.get("q") ?? "";
  // Sanitasi page/size seperti Logs: NaN/nol/negatif -> 1, size di luar SIZES -> 50.
  // Tanpa ini ?page=abc dulu jadi NaN dan dikirim ke backend (422), dan ?size=7
  // membuat footer "1–7 dari N" padahal backend tetap memotong sesuai size-nya.
  const rawPage = Number(params.get("page") ?? 1);
  const page = Number.isFinite(rawPage) && rawPage >= 1 ? Math.floor(rawPage) : 1;
  const rawSize = Number(params.get("size") ?? 50);
  const size = SIZES.includes(rawSize) ? rawSize : 50;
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
    for (const k of MULTI_KEYS) out[k] = params.getAll(k);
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
    setPicked([]);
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

  const exportCsv = useMutation({
    mutationFn: () => download(
      `/api/onus/export.csv${qsMulti({ ...filterQuery, page: undefined, size: undefined, sort: "serial" })}`,
      "onu.csv",
    ),
    onSuccess: () => setDownloadError(""),
    onError: (e: Error) => setDownloadError(e.message),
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
  const bulkLabel = (a: BulkAction) => (a === "set_state" ? (bulkEnable ? "Aktifkan" : "Nonaktifkan") : BULK_LABELS[a]);

  const runBulk = useMutation({
    mutationFn: (action: BulkAction) =>
      api<BulkActionResult>("/api/onus/bulk", {
        method: "POST",
        json: { serials: picked, action, ...(action === "set_state" ? { enabled: bulkEnable } : {}) },
      }),
    onSuccess: (r) => {
      // Tanpa optimistic update (AGENTS.md): baris baru berubah setelah job selesai.
      setNote({
        text: `${r.queued} job dibuat${r.failed ? `, ${r.failed} gagal: ${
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
    onError: (e: Error) => setNote({ text: e.message, warn: true }),
  });

  const rows = onus.data?.items ?? [];
  const total = onus.data?.total ?? 0;
  const pages = Math.max(Math.ceil(total / size), 1);
  // Clamp page ke halaman terakhir bila total menyusut (pola yang sama dengan Logs).
  useEffect(() => {
    if (onus.data && page > pages) patch({ page: pages }, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onus.data, page, pages]);
  const allPicked = rows.length > 0 && picked.length === rows.length;
  /* Set untuk cek `checked` per baris O(1) (bukan `picked.includes` O(n) per
   * baris), dan callback toggle/navigasi stabil supaya memo baris tidak batal
   * tiap render — toggle memakai functional setState jadi identitasnya tetap
   * walau `picked` berubah; hanya baris yang checkbox-nya berubah yang
   * me-render ulang. */
  const pickedSet = useMemo(() => new Set(picked), [picked]);
  const togglePick = useCallback((serial: string, checked: boolean) => {
    setPicked((prev) => (checked ? [...prev, serial] : prev.filter((s) => s !== serial)));
  }, []);
  const goOnu = useCallback((id: number) => { navigate(`/onu/${id}`); }, [navigate]);

  const labelFor = (key: MultiKey, value: string) => {
    if (value === "none") return "None";
    const find = <T extends { id: number }>(list: T[] | undefined, name: (t: T) => string) => {
      if (list === undefined) return "Memuat…";
      const hit = list.find((x) => String(x.id) === value);
      return hit ? name(hit) : "Tidak ditemukan";
    };
    switch (key) {
      case "status": return STATUS_OPTIONS.find((o) => o.value === value)?.label ?? "Tidak ditemukan";
      case "signal": return SIGNAL_OPTIONS.find((o) => o.value === value)?.label ?? "Tidak ditemukan";
      case "olt_id": return find(olts.data, (o) => o.name);
      case "vlan_id": return find(vlans.data, (v) => `VLAN ${v.vlan_id}`);
      case "zone_id": return find(zones.data, (z) => z.name);
      case "splitter_id": return find(splitters.data, (s) => s.name);
      case "download_speed_profile_id": return find(profiles.data, (p) => p.name);
      case "upload_speed_profile_id": return find(profiles.data, (p) => p.name);
      default: return value;
    }
  };
  const chipTitle: Record<MultiKey, string> = {
    status: "Status", signal: "Sinyal", olt_id: "OLT", vlan_id: "VLAN", zone_id: "Zona",
    splitter_id: "Splitter", download_speed_profile_id: "Profil unduh", upload_speed_profile_id: "Profil unggah",
    onu_type: "Tipe",
  };
  const activeChips = MULTI_KEYS.flatMap((k) => multi[k].map((v) => ({ key: k, value: v })));
  /* Filter status hanya lewat MultiFilter "Status" (perintah pemilik
   * 2026-12-02: baris pill cepat Semua/Online/LOS/Down/PowerDown/Unknown/
   * Redaman Tinggi dihapus). Semantiknya tidak berubah: LOS = status los
   * (FO cut), Down = offline, PowerDown = dying_gasp + power_off,
   * redaman tinggi = filter Sinyal Fair+Weak+Critical di Filter lainnya.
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
   * inline, mobile di dalam MobileFilterHead. Keduanya terikat state yang
   * sama (searchText/multi/showMoreFilters/patch) sehingga perilaku filter
   * identik — hanya wadahnya yang berbeda di bawah 768px. Fungsi render biasa
   * (bukan komponen) supaya tidak me-remount dan input cari tidak kehilangan
   * fokus saat mengetik. */
  /* Reset semua filter: satu fungsi untuk tombol "Reset filter" di
     toolbar dan di keadaan kosong. */
  const resetFilters = () => {
    setSearchText("");
    setParams(new URLSearchParams(), { replace: true });
    /* Tombol reset melepas dirinya sendiri (chip dan keadaan kosong
       hilang sesudah daftar terisi lagi): fokus kembali ke isian
       cari yang terlihat, bukan jatuh ke body. */
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };

  const filterControls = () => (
    <>
      {/* max-sm:basis-full: di panel filter mobile isian cari mengambil
          baris sendiri seperti Log, placeholder tidak terpotong di
          tengah kata oleh tombol OLT di baris yang sama (putaran 51). */}
      <span className="relative min-w-56 flex-1 max-sm:basis-full sm:max-w-md">
        <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
        <input
          type="search"
          className={`${filterInput} w-full pl-9`}
          placeholder="Cari nama, nomor seri, alamat…"
          value={searchText}
          aria-label="Cari ONU"
          onChange={(e) => setSearchText(e.target.value)}
        />
      </span>
      <MultiFilter label="OLT" value={multi.olt_id} onChange={(v) => patch({ olt_id: v })}
        loading={olts.isPending} error={olts.error?.message ?? null} onRetry={() => olts.refetch()} retryBusy={olts.isFetching}
        options={(olts.data ?? []).map((o) => ({ value: String(o.id), label: o.name }))} />
      <MultiFilter label="Status" value={multi.status} onChange={(v) => patch({ status: v })}
        options={STATUS_OPTIONS} />
      {/* md (42px), sejajar isian cari dan MultiFilter di baris yang sama;
          sm 36px membuat tombol ini tampak tenggelam di antara keduanya
          (tangkapan putaran 48). */}
      <Button onClick={() => setShowMoreFilters((v) => !v)} aria-expanded={showMoreFilters} aria-controls="configured-filter-lainnya">
        {showMoreFilters ? "Sembunyikan filter" : "Filter lainnya"}
      </Button>
      {showMoreFilters && (
        /* Filter lanjutan dikelompokkan dalam satu panel berbingkai tipis
         * berjudul kecil, supaya baris filter tidak lagi terasa padat. Semua
         * 7 filter, urutan, label, dan perilaku dipertahankan. */
        <div id="configured-filter-lainnya" role="group" aria-labelledby="configured-filter-lainnya-judul" className="w-full rounded-xl border border-subtle bg-subtle p-5">
          <p id="configured-filter-lainnya-judul" className="mb-3 text-xs font-semibold text-muted">Filter lainnya</p>
          <div className="flex flex-wrap items-center gap-3">
            <MultiFilter label="Sinyal" value={multi.signal} onChange={(v) => patch({ signal: v })}
              options={SIGNAL_OPTIONS} />
            <MultiFilter label="Tipe" value={multi.onu_type} onChange={(v) => patch({ onu_type: v })}
              loading={onuTypeCatalog.isPending} error={onuTypeCatalog.error?.message ?? null} onRetry={() => onuTypeCatalog.refetch()} retryBusy={onuTypeCatalog.isFetching}
              options={[{ value: "none", label: "None" }, ...onuTypes]} />
            <MultiFilter label="Profil unduh" value={multi.download_speed_profile_id}
              onChange={(v) => patch({ download_speed_profile_id: v })}
              loading={profiles.isPending} error={profiles.error?.message ?? null} onRetry={() => profiles.refetch()} retryBusy={profiles.isFetching}
              options={[{ value: "none", label: "None" }, ...(profiles.data ?? []).filter((p) => p.direction === "download")
                .map((p) => ({ value: String(p.id), label: profileLabel(p.name, p.speed_kbps) }))]} />
            <MultiFilter label="Profil unggah" value={multi.upload_speed_profile_id}
              onChange={(v) => patch({ upload_speed_profile_id: v })}
              loading={profiles.isPending} error={profiles.error?.message ?? null} onRetry={() => profiles.refetch()} retryBusy={profiles.isFetching}
              options={[{ value: "none", label: "None" }, ...(profiles.data ?? []).filter((p) => p.direction === "upload")
                .map((p) => ({ value: String(p.id), label: profileLabel(p.name, p.speed_kbps) }))]} />
            <MultiFilter label="VLAN" value={multi.vlan_id} onChange={(v) => patch({ vlan_id: v })}
              loading={vlans.isPending} error={vlans.error?.message ?? null} onRetry={() => vlans.refetch()} retryBusy={vlans.isFetching}
              options={[{ value: "none", label: "None" }, ...(vlans.data ?? []).map((v) => ({ value: String(v.id), label: `VLAN ${v.vlan_id} · ${v.name}` }))]} />
            <MultiFilter label="Zona" value={multi.zone_id} onChange={(v) => patch({ zone_id: v })}
              loading={zones.isPending} error={zones.error?.message ?? null} onRetry={() => zones.refetch()} retryBusy={zones.isFetching}
              options={[{ value: "none", label: "None" }, ...(zones.data ?? []).map((z) => ({ value: String(z.id), label: z.name }))]} />
            <MultiFilter label="Splitter" value={multi.splitter_id}
              onChange={(v) => patch({ splitter_id: v })}
              loading={splitters.isPending} error={splitters.error?.message ?? null} onRetry={() => splitters.refetch()} retryBusy={splitters.isFetching}
              options={[{ value: "none", label: "None" }, ...(splitters.data ?? []).map((s) => ({ value: String(s.id), label: s.name }))]} />
          </div>
        </div>
      )}
      {(activeChips.length > 0 || q) && (
        <Button variant="quiet" onClick={resetFilters}>
          Reset filter
        </Button>
      )}
    </>
  );

  return (
    <>
      {/* Mobile: judul sr-only, aksi satu baris penuh lebar yang disengaja:
          jumlah ONU kiri + Export CSV kanan. Select "Sync pelanggan"
          dihapus 2026-12-02 atas perintah pemilik (job status yang sama
          sudah jalan otomatis tiap 1 menit). Desktop tetap sebaris. */}
      <PageTitle title="Configured" icon={<ListBullets size={16} />} actionsClassName="max-md:basis-full">
        <div className="flex w-full flex-wrap items-center gap-2">
          <TonePill tone="idle" dot={false} className="font-mono-num font-semibold">{onus.data ? `${nf.format(total)} ONU` : "— ONU"}</TonePill>
          <Button className="max-md:ml-auto" onClick={() => exportCsv.mutate()} busy={exportCsv.isPending}>
            {exportCsv.isPending ? "Menyiapkan…" : "Ekspor CSV"}
          </Button>
        </div>
      </PageTitle>

      {/* Desktop (≥768px): toolbar lega tanpa kotak panel seperti
          prototipe, search memanjang + filter OLT/Status sebaris, filter
          lanjutan tetap dilipat di panel "Filter lainnya". Jarak antar
          kontrol 12px, jarak ke tabel 20px. */}
      <div className="mb-5 hidden flex-wrap items-center gap-3 md:flex">
        {filterControls()}
      </div>
      {/* Mobile (<768px): kepala "Filter · N aktif" + panel berisi kontrol
          yang sama persis; perilaku filter tidak berubah, hanya wadahnya. */}
      <MobileFilterHead activeCount={activeChips.length} className="mb-5">
        {filterControls()}
      </MobileFilterHead>

      {activeChips.length > 0 && (
        <div className="mb-5 flex flex-wrap items-center gap-2">
          <span className="text-sm text-muted">Filter aktif</span>
          {activeChips.map(({ key, value }) => (
            <FilterChip
              key={`${key}:${value}`}
              label={`${chipTitle[key]}: ${labelFor(key, value)}`}
              onRemove={() => patch({ [key]: multi[key].filter((v) => v !== value) })}
            />
          ))}
          {/* Reset menyeluruh cukup satu di toolbar ("Reset filter");
              baris chip hanya melepas filter satu-satu lewat chip-nya,
              supaya satu aksi tidak tampil tiga kali (P19). */}
        </div>
      )}

      {(note || downloadError) && (
        /* Kegagalan sebagian dan galat unduh adalah alert, bukan
           status sopan (pola nota Authorize dan Unconfigured). */
        <p role={(note?.warn || downloadError) ? "alert" : "status"} className={`mb-5 rounded-xl border px-4 py-3 text-sm font-semibold ${(note?.warn || !note) ? "border-warn/30 bg-warn/10 text-warn" : "border-line bg-sunken"}`}>
          {note?.text ?? downloadError}
        </p>
      )}
      {total > 50000 && (
        <p className="mb-4 text-warn" role="status">
          Ekspor CSV hanya mengekspor 50.000 dari {nf.format(total)} baris (batas backend).
        </p>
      )}

      {/* Kartu mobile terpaginasi 12 di dalam halaman server (50
          kartu sekaligus setinggi 8.808px pada probe putaran 68);
          tabel desktop tetap satu halaman server penuh. Kunci
          dari parameter URL mengembalikan halaman kartu ke 1
          setiap halaman/filter server berubah, tanpa menggeser
          halaman kartu pada penyegaran berkala. Pilihan massal
          tetap tersimpan per nomor seri lintas halaman kartu. */}
      <TableCard
        caption="Daftar ONU terkonfigurasi"
        key={params.toString()}
        cardPageSize={12}
        query={{ ...onus, data: rows }}
        loadingText="Memuat ONU terkonfigurasi…"
        /* Tanpa filter aktif, daftar kosong berarti memang belum ada
           ONU terkonfigurasi, bukan filter yang tidak cocok. */
        empty={(searchText.trim() !== "" || activeChips.length > 0) ? "Tidak ada ONU yang cocok dengan filter ini." : "Belum ada ONU terkonfigurasi."}
        emptyIcon={<ListBullets size={22} aria-hidden />}
        emptyAction={(searchText.trim() !== "" || activeChips.length > 0) ? (
          <Button variant="quiet" onClick={resetFilters}>Reset filter</Button>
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
              <input type="checkbox" className="size-5 shrink-0 accent-brand" aria-label="Pilih semua di halaman ini" checked={allPicked}
                     ref={(el) => { if (el) el.indeterminate = picked.length > 0 && !allPicked; }}
                     onChange={(e) => setPicked(e.target.checked ? rows.map((r) => r.serial_number) : [])} />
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
          { label: "Nama pelanggan", className: "w-[23%]" },
          { label: "OLT · PON", className: "w-[11%]" },
          { label: "VLAN", className: "w-[7%] text-right" },
          /* Splitter 19% dan Zona 11%: Zona 7% memecah kata satu kata
             seperti Wuryantoro menjadi dua baris di tengah kata
             (tangkapan 2026-12-04), dan 10% masih memecahnya pada
             lebar 1024 (ruang pakai ±66px dari kebutuhan ±73px),
             sedangkan nama ODP panjang memang membungkus dua baris di
             lebar berapa pun yang wajar. Teks tetap membungkus utuh
             (permintaan user 2026-10-28), hanya kata zona yang umum
             kini muat satu baris di semua lebar tabel. */
          { label: "Splitter", className: "hidden w-[17%] lg:table-cell" },
          { label: "Zona", className: "hidden w-[11%] lg:table-cell" },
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
      <PageFooter from={((onus.data?.page ?? page) - 1) * size + 1} to={Math.min((onus.data?.page ?? page) * size, total)} total={total} unit="ONU">
        <div className="flex flex-col items-center gap-3 sm:flex-row">
          <Pagination page={page} pages={pages} onPage={(p) => patch({ page: p }, false)} label="Paginasi daftar ONU terkonfigurasi" />
          <label className="flex items-center gap-2 text-sm text-muted">
            <select aria-label="Jumlah per halaman" className={filterInput} value={size}
                    onChange={(e) => patch({ size: e.target.value })}>
              {SIZES.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            per halaman
          </label>
        </div>
      </PageFooter>
      )}

      {picked.length > 0 && (
        <div className="sticky bottom-[calc(4rem+env(safe-area-inset-bottom))] z-30 mt-4 flex flex-wrap items-center gap-3 rounded-xl border border-subtle bg-surface p-4 shadow-overlay sm:p-5 lg:bottom-0">
          {/* Hitungan terumumkan: bar ini muncul jauh dari kotak yang
              dicentang, pembaca layar tidak tahu pilihan bertambah. */}
          <span className="font-mono-num font-semibold" role="status">{nf.format(picked.length)} dipilih</span>
          {/* Reboot, Sinkron ulang, dan Nonaktifkan memutus atau mengubah
              layanan pelanggan: garis rose (danger) seperti kelompok
              destruktif Detail ONU, bukan secondary yang sama dengan
              Batal pilih. Aktifkan bukan destruktif, tetap secondary. */}
          <Button size="sm" variant="danger" aria-label={`Reboot ${nf.format(picked.length)} ONU terpilih`} onClick={() => setBulk("reboot_onu")}>Reboot</Button>
          <Button size="sm" variant="danger" aria-label={`Sinkron ulang ${nf.format(picked.length)} ONU terpilih`} onClick={() => setBulk("resync_onu")}>Sinkron ulang</Button>
          <Button size="sm" variant={bulkEnable ? "secondary" : "danger"} aria-label={`${bulkEnable ? "Aktifkan" : "Nonaktifkan"} ${nf.format(picked.length)} ONU terpilih`} onClick={() => setBulk("set_state")}>{bulkEnable ? "Aktifkan" : "Nonaktifkan"}</Button>
          <Button size="sm" aria-label={`Batal pilih ${nf.format(picked.length)} ONU`} onClick={() => { setPicked([]); requestAnimationFrame(() => focusFirstVisible('main input[type="search"]')); }}>Batal pilih</Button>
          {/* Hapus dipisah visual ke ujung kanan bar (ml-auto) dan terisi
              penuh: aksi paling merusak di bar ini, jangan berderet
              setara dengan aksi destruktif lain. */}
          {isManager && (
            <Button size="sm" variant="dangerSolid" className="ml-auto" aria-label={`Hapus ${nf.format(picked.length)} ONU terpilih`} onClick={() => setBulk("delete_onu")}>Hapus</Button>
          )}
        </div>
      )}

      {bulk && (
        <Confirm
          title={`${bulkLabel(bulk)} ${nf.format(picked.length)} ONU?`}
          body={`Satu job dibuat per ONU dan dijalankan oleh worker. ${
            bulk === "delete_onu"
              ? "ONU dihapus dari OLT dan dari daftar Nexfiber. Riwayat sinyal tetap tersimpan."
              : bulk === "set_state"
                ? bulkEnable
                  ? "Layanan ONU diaktifkan kembali di OLT. Perubahan baru terlihat setelah job selesai."
                  : "Semua layanan ONU dimatikan di OLT. Perubahan baru terlihat setelah job selesai."
                : "Perubahan baru terlihat setelah job selesai."
          }`}
          action={bulkLabel(bulk)}
          // Aktifkan bukan aksi destruktif: tombolnya cobalt seperti
          // modal Aktifkan ONU tunggal, bukan merah bawaan Confirm.
          danger={!(bulk === "set_state" && bulkEnable)}
          busy={runBulk.isPending}
          error={runBulk.error?.message}
          onConfirm={() => runBulk.mutate(bulk)}
          onClose={() => setBulk(null)}
        />
      )}

      {/* ponytail: pilih-semua di header kolom pertama, hanya untuk halaman yang
          tampil, bukan seluruh hasil filter — aksi massal dibatasi 200 ONU di backend.
          skipped: "pilih semua hasil filter", tambah kalau operator memang butuh
          aksi >200 ONU sekaligus. */}
    </>
  );
}
