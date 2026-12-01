/** Configured — PRD 3.4.5, wireframe DESIGN 12.5. Daftar ONU terkonfigurasi: cari, filter
 *  multi-pilih (tersimpan di URL), aksi massal, Export CSV yang mengikuti filter aktif.
 *
 *  Semua tabel/dropdown/konfirmasi memakai komponen bersama di components/crud.tsx dan
 *  data.tsx — jangan menulis markup tabel/drawer sendiri di sini (itu yang membuat halaman
 *  kehilangan animasi MOTION 2, lihat bug UserManagement sebelumnya).
 *
 *  Bucket sinyal TIDAK dihitung di halaman ini: nilai dBm dirender lewat OpticalBadge dan
 *  filternya dikirim ke backend (app/core/signal.py). Satu definisi bucket saja.
 */
import { CaretDown, ListBullets } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { memo, useCallback, useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import {
  Confirm, FilterChip, MobileCard, MultiFilter, TableCard, filterInput, input,
} from "../components/crud";
import { PageTitle, RX_BUCKETS, fmtAgo, nf, statusAccent } from "../components/data";
import { OpticalBadge } from "../components/ui/OpticalBadge";
import { StatusBadge } from "../components/ui/StatusBadge";
import { Button } from "../components/ui/button";
import { Pagination } from "../components/ui/Pagination";
import { MobileFilterHead } from "../components/ui/MobileFilterHead";
import {
  api, download, qsMulti,
  type BulkActionResult, type Olt, type OnuRow, type OnuType, type Page, type SpeedProfile,
  type Splitter, type Vlan, type Zone,
} from "../lib/api";
import { useAuth } from "../lib/auth";

const STATUS_OPTIONS = [
  { value: "online", label: "Online" },
  { value: "offline", label: "Offline" },
  { value: "los", label: "LOS" },
  { value: "dying_gasp", label: "Dying Gasp" },
  { value: "power_off", label: "Mati listrik" },
  { value: "unknown", label: "Belum diketahui" },
];

/** Label bucket diambil dari RX_BUCKETS supaya tidak ada daftar bucket kedua. */
const SIGNAL_OPTIONS = [
  ...(["good", "fair", "weak", "critical"] as const).map((b) => ({
    value: b, label: RX_BUCKETS[b].label,
  })),
  { value: "los", label: "LOS / tanpa bacaan" },
];

const SIZES = [25, 50, 100, 200];

/** Filter yang disimpan di URL; multi = daftar, single = satu nilai. */
const MULTI_KEYS = ["status", "signal", "olt_id", "vlan_id", "zone_id", "splitter_id",
                    "download_speed_profile_id", "upload_speed_profile_id", "onu_type"] as const;
type MultiKey = (typeof MULTI_KEYS)[number];

type BulkAction = "reboot_onu" | "resync_onu" | "set_state" | "delete_onu";

const BULK_LABELS: Record<BulkAction, string> = {
  reboot_onu: "Reboot",
  resync_onu: "Resync config",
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
const ConfiguredCard = memo(function ConfiguredCard({ o, checked, onToggle, onNavigate }: ConfiguredRowProps) {
  const [open, setOpen] = useState(false);
  const statusKey = o.admin_state === "disabled" ? "disabled" : o.status;
  /* Sebab terakhir hanya masuk dropdown detail, dan hanya bila ONU tidak
     online serta sebabnya bukan nama statusnya sendiri: di muka kartu
     logo status sudah cukup menunjukkan keadaan (perintah pemilik
     2026-12-01), sebab lengkap tetap di halaman detail. */
  const showReason = o.status !== "online" && o.last_down_reason && o.last_down_reason !== o.status;
  const pon = `${o.slot}/${o.port}${o.onu_index === null ? "" : `:${o.onu_index}`}`;
  return (
    <MobileCard onClick={() => onNavigate(o.id)} className={statusAccent(statusKey)}>
      {/* Kartu simpel (perintah pemilik 2026-12-01): muka kartu hanya nama,
          logo status (ikon saja), Rx, dan PON. Detail yang kurang penting
          (serial, tipe, OLT, VLAN, terlihat, sebab) masuk dropdown di
          balik tombol chevron supaya daftar bersih dan mudah dipindai. */}
      <div className="flex items-start justify-between gap-2">
        <span className="line-clamp-2 min-w-0 flex-1 text-[15px] font-semibold leading-snug text-ink">{o.customer_name ?? o.name ?? "—"}</span>
        <span className="-m-2 shrink-0 p-2" onClick={(e) => e.stopPropagation()}>
          <input
            className="size-5 shrink-0"
            type="checkbox"
            aria-label={`Pilih ${o.serial_number}`}
            checked={checked}
            onChange={(e) => onToggle(o.serial_number, e.target.checked)}
          />
        </span>
      </div>
      <div className="mt-2 flex items-center gap-2">
        <StatusBadge status={statusKey} reason={o.last_down_reason} withLabel={false} />
        {/* Rx ONU lewat OpticalBadge: dot 6px + angka dBm. */}
        <OpticalBadge dbm={o.rx_power_dbm} />
        <span className="font-mono-num text-xs text-muted">{pon}</span>
        <button
          type="button"
          aria-expanded={open}
          aria-label={`Detail ${o.customer_name ?? o.name ?? o.serial_number}`}
          onClick={(e) => { e.stopPropagation(); setOpen((v) => !v); }}
          className="ml-auto flex size-9 shrink-0 items-center justify-center rounded-full text-muted transition duration-150 ease-out motion-reduce:transition-none hover:bg-subtle active:bg-subtle"
        >
          <CaretDown size={16} aria-hidden className={`transition-transform duration-150 ease-out motion-reduce:transition-none ${open ? "rotate-180" : ""}`} />
        </button>
      </div>
      {open && (
        <div className="mt-2.5 animate-[entrance-rise_150ms_ease-out] border-t border-subtle/70 pt-2.5 motion-reduce:animate-none">
          <dl className="grid grid-cols-2 gap-x-3 gap-y-2">
            <div>
              <dt className="text-[11px] font-medium uppercase tracking-wide text-muted">Serial</dt>
              <dd className="mt-0.5 truncate font-mono-num text-[13px] font-medium text-ink">{o.serial_number}</dd>
            </div>
            <div>
              <dt className="text-[11px] font-medium uppercase tracking-wide text-muted">Tipe ONU</dt>
              <dd className="mt-0.5 truncate text-[13px] font-medium text-ink">{o.onu_type ?? "—"}</dd>
            </div>
            <div>
              <dt className="text-[11px] font-medium uppercase tracking-wide text-muted">OLT</dt>
              <dd className="mt-0.5 truncate text-[13px] font-medium text-ink">{o.olt_name}</dd>
            </div>
            <div>
              <dt className="text-[11px] font-medium uppercase tracking-wide text-muted">VLAN</dt>
              <dd className="mt-0.5 font-mono-num text-[13px] font-medium text-ink">{o.vlan_number ?? "—"}</dd>
            </div>
            <div>
              <dt className="text-[11px] font-medium uppercase tracking-wide text-muted">Terlihat</dt>
              <dd className="mt-0.5 text-[13px] font-medium text-ink">{fmtAgo(o.last_seen_at)}</dd>
            </div>
            {showReason && (
              <div className="col-span-2">
                <dt className="text-[11px] font-medium uppercase tracking-wide text-muted">Sebab</dt>
                <dd className="mt-0.5 truncate font-mono-num text-[13px] font-medium text-ink">{o.last_down_reason}</dd>
              </div>
            )}
          </dl>
        </div>
      )}
    </MobileCard>
  );
});

const ConfiguredRow = memo(function ConfiguredRow({ o, checked, onToggle, onNavigate }: ConfiguredRowProps) {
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
      onClick={() => onNavigate(o.id)}
    >
      <td className="text-center" onClick={(e) => e.stopPropagation()}>
        <input
          className="size-5"
          type="checkbox"
          aria-label={`Pilih ${o.serial_number}`}
          checked={checked}
          onChange={(e) => onToggle(o.serial_number, e.target.checked)}
        />
      </td>
      <td className="text-center">
        {/* Kolom Status tabel ini ikon-saja (permintaan user 2026-10-28):
         * keterangan lengkap tetap ada di title (hover mouse) dan di
         * sr-only untuk pembaca layar — withLabel={false} memakai keduanya
         * lewat StatusBadge, tanpa tooltip kustom. Kartu mobile halaman
         * ini tetap berlabel karena sentuhan tidak punya hover. */}
        <StatusBadge status={o.admin_state === "disabled" ? "disabled" : o.status}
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
        <span className="block max-w-56 break-words text-sm font-semibold text-ink" title={o.customer_name ?? o.name ?? undefined}>
          {o.customer_name ?? o.name ?? "—"}
        </span>
        <span className="block font-mono-num text-xs text-muted">
          {o.serial_number}{o.onu_type ? ` · ${o.onu_type}` : ""}
        </span>
      </td>
      <td className="font-mono-num text-left text-muted">
        <span className="block max-w-44 break-words"
              title={`${o.olt_name} · ${o.slot}/${o.port}${o.onu_index === null ? "" : `:${o.onu_index}`}`}>
          {o.olt_name} · {o.slot}/{o.port}{o.onu_index === null ? "" : `:${o.onu_index}`}
        </span>
      </td>
      <td className="text-right font-mono-num">{o.vlan_number ?? "—"}</td>
      <td className="hidden text-left lg:table-cell">
        <span className="block max-w-40 break-words" title={o.splitter_name ?? undefined}>
          {o.splitter_name ?? "—"}
        </span>
      </td>
      <td className="hidden text-left lg:table-cell">
        <span className="block max-w-40 break-words" title={o.zone_name ?? undefined}>
          {o.zone_name ?? "—"}
        </span>
      </td>
      {/* Rx ONU lewat OpticalBadge (data.tsx, satu definisi bucket
          RX_BUCKETS); sel ini hanya memberi rata kanan. Rx OLT sengaja
          TETAP angka polos: null di sana berarti "belum terukur" ("—"),
          bukan LOS — OpticalBadge akan mengubahnya jadi "LOS" merah. */}
      <td className="text-right font-mono-num"><OpticalBadge dbm={o.rx_power_dbm} /></td>
      <td className="font-mono-num hidden text-right lg:table-cell">
        {o.olt_rx_power_dbm === null ? "—" : Number(o.olt_rx_power_dbm).toFixed(1)}
      </td>
      <td className="text-right font-mono-num">{fmtAgo(o.last_seen_at)}</td>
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
  });
  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts") });
  const vlans = useQuery({ queryKey: ["vlans"], queryFn: () => api<Vlan[]>("/api/vlans") });
  const zones = useQuery({ queryKey: ["zones"], queryFn: () => api<Zone[]>("/api/zones") });
  const splitters = useQuery({
    queryKey: ["splitters"], queryFn: () => api<Splitter[]>("/api/splitters"),
  });
  const profiles = useQuery({
    queryKey: ["speed-profiles"], queryFn: () => api<SpeedProfile[]>("/api/speed-profiles"),
  });
  const onuTypeCatalog = useQuery({
    queryKey: ["onu-types"], queryFn: () => api<OnuType[]>("/api/onu-types"),
  });

  const exportCsv = useMutation({
    mutationFn: () => download(
      `/api/onus/export.csv${qsMulti({ ...filterQuery, page: undefined, size: undefined, sort: "serial" })}`,
      "onu.csv",
    ),
    onSuccess: () => setDownloadError(""),
    onError: (e: Error) => setDownloadError(e.message),
  });

  const syncCustomers = useMutation({
    mutationFn: (oltId: string) =>
      api<{ job_id: number }>(`/api/onus/sync${qsMulti({ olt_id: oltId })}`, { method: "POST" }),
    onSuccess: (r) => setNote({ text: `Job sync pelanggan #${r.job_id} dibuat.`, warn: false }),
    onError: (e: Error) => setNote({ text: e.message, warn: true }),
  });

  const runBulk = useMutation({
    mutationFn: (action: BulkAction) =>
      api<BulkActionResult>("/api/onus/bulk", {
        method: "POST",
        json: { serials: picked, action, ...(action === "set_state" ? { enabled: false } : {}) },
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
    const find = <T extends { id: number }>(list: T[] | undefined, name: (t: T) => string) =>
      name(list?.find((x) => String(x.id) === value) ?? ({} as T)) || value;
    switch (key) {
      case "status": return STATUS_OPTIONS.find((o) => o.value === value)?.label ?? value;
      case "signal": return SIGNAL_OPTIONS.find((o) => o.value === value)?.label ?? value;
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
    status: "Status", signal: "Sinyal", olt_id: "OLT", vlan_id: "VLAN", zone_id: "Zone",
    splitter_id: "Splitter", download_speed_profile_id: "Profile DN", upload_speed_profile_id: "Profile UP",
    onu_type: "Tipe",
  };
  const activeChips = MULTI_KEYS.flatMap((k) => multi[k].map((v) => ({ key: k, value: v })));
  /** Quick-filter pills (Tahap 3A, UX-01): 1 klik, memakai state filter URL
   *  yang sudah ada (multi.status / multi.signal via patch), tanpa filter
   *  baru. Tiap pill mengisi SATU dimensi dan mengosongkan dimensi lain
   *  supaya pill saling eksklusif; filter lain (OLT, VLAN, cari, ...) tidak
   *  disentuh. "Redaman Tinggi" = semua bucket RX_BUCKETS kecuali "good",
   *  yaitu bucket yang dikembalikan rxBucket untuk Rx di bawah -25 dBm
   *  (Fair, Weak, Critical); bucket Critical di situ juga mencakup Rx di
   *  atas -8 dBm (kelewat kuat) karena filter backend hanya mengenal
   *  bucket, bukan rentang — keduanya tetap butuh triase. "LOS" memakai
   *  filter STATUS los (FO cut, kabel/serat putus) sejak 2026-12-01,
   *  BUKAN lagi filter sinyal: filter sinyal lama (Rx tanpa bacaan)
   *  ikut menangkap ONU offline dan dying_gasp, jadi daftar LOS berisi
   *  ONU yang sebenarnya Down / PowerDown. Tautan lama ?signal=los
   *  (mis. segmen LOS kartu distribusi sinyal Dashboard) tetap jalan
   *  sebagai filter sinyal, tapi pill LOS tidak lagi menyala untuknya
   *  karena isi pill dan isi tautan itu kini berbeda. "Down" = status
   *  offline. "PowerDown" = status dying_gasp +
   *  power_off (keduanya kondisi listrik pelanggan mati: dying gasp =
   *  alarm terakhir saat listrik padam, power_off = mati listrik; di DB
   *  saat ini 30 dying_gasp, 0 power_off). "Unknown" = status unknown
   *  (saat ini 0 baris, tetap disediakan atas perintah pemilik). */
  const HIGH_LOSS_SIGNAL = (Object.keys(RX_BUCKETS) as (keyof typeof RX_BUCKETS)[])
    .filter((b) => b !== "good");
  const sameSet = (a: string[], b: readonly string[]) =>
    a.length === b.length && b.every((v) => a.includes(v));
  const quickFilter: "all" | "online" | "los" | "down" | "powerDown" | "unknown" | "highLoss" | null =
    multi.status.length === 0 && multi.signal.length === 0 ? "all"
    : sameSet(multi.status, ["online"]) && multi.signal.length === 0 ? "online"
    : sameSet(multi.status, ["los"]) && multi.signal.length === 0 ? "los"
    : sameSet(multi.status, ["offline"]) && multi.signal.length === 0 ? "down"
    : sameSet(multi.status, ["dying_gasp", "power_off"]) && multi.signal.length === 0 ? "powerDown"
    : sameSet(multi.status, ["unknown"]) && multi.signal.length === 0 ? "unknown"
    : multi.status.length === 0 && sameSet(multi.signal, HIGH_LOSS_SIGNAL) ? "highLoss"
    : null;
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
  const filterControls = () => (
    <>
      <input
        className={`${input} max-w-xs`}
        placeholder="Nama, SN, alamat, PPPoE, external ID …"
        value={searchText}
        aria-label="Cari ONU"
        onChange={(e) => setSearchText(e.target.value)}
      />
      <MultiFilter label="OLT" value={multi.olt_id} onChange={(v) => patch({ olt_id: v })}
        options={(olts.data ?? []).map((o) => ({ value: String(o.id), label: o.name }))} />
      <MultiFilter label="Status" value={multi.status} onChange={(v) => patch({ status: v })}
        options={STATUS_OPTIONS} />
      <Button size="sm" onClick={() => setShowMoreFilters((v) => !v)} aria-expanded={showMoreFilters}>
        {showMoreFilters ? "Sembunyikan filter" : "Filter lainnya"}
      </Button>
      {showMoreFilters && (
        /* Filter lanjutan dikelompokkan dalam satu panel berbingkai tipis
         * berjudul kecil, supaya baris filter tidak lagi terasa padat. Semua
         * 7 filter, urutan, label, dan perilaku dipertahankan. */
        <div className="w-full rounded-lg border border-subtle bg-subtle p-3">
          <p className="mb-2 text-xs font-semibold text-muted">Filter lainnya</p>
          <div className="flex flex-wrap items-center gap-2">
            <MultiFilter label="Sinyal" value={multi.signal} onChange={(v) => patch({ signal: v })}
              options={SIGNAL_OPTIONS} />
            <MultiFilter label="Tipe" value={multi.onu_type} onChange={(v) => patch({ onu_type: v })}
              options={onuTypes} />
            <MultiFilter label="Profile download" value={multi.download_speed_profile_id}
              onChange={(v) => patch({ download_speed_profile_id: v })}
              options={(profiles.data ?? []).filter((p) => p.direction === "download")
                .map((p) => ({ value: String(p.id), label: p.name }))} />
            <MultiFilter label="Profile upload" value={multi.upload_speed_profile_id}
              onChange={(v) => patch({ upload_speed_profile_id: v })}
              options={(profiles.data ?? []).filter((p) => p.direction === "upload")
                .map((p) => ({ value: String(p.id), label: p.name }))} />
            <MultiFilter label="VLAN" value={multi.vlan_id} onChange={(v) => patch({ vlan_id: v })}
              options={(vlans.data ?? []).map((v) => ({ value: String(v.id), label: `VLAN ${v.vlan_id} · ${v.name}` }))} />
            <MultiFilter label="Zone" value={multi.zone_id} onChange={(v) => patch({ zone_id: v })}
              options={(zones.data ?? []).map((z) => ({ value: String(z.id), label: z.name }))} />
            <MultiFilter label="Splitter" value={multi.splitter_id}
              onChange={(v) => patch({ splitter_id: v })}
              options={(splitters.data ?? []).map((s) => ({ value: String(s.id), label: s.name }))} />
          </div>
        </div>
      )}
      {(activeChips.length > 0 || q) && (
        <Button variant="quiet" size="sm" onClick={() => { setSearchText(""); setParams(new URLSearchParams(), { replace: true }); }}>
          Reset
        </Button>
      )}
    </>
  );

  return (
    <>
      {/* Mobile: judul sr-only, aksi jadi dua baris penuh lebar yang
          disengaja — jumlah ONU kiri + Export CSV kanan, select Sync
          selebar baris di bawahnya (sebelumnya Export CSV menggantung
          sendirian hasil wrap). Desktop tetap sebaris. */}
      <PageTitle title="Configured" icon={<ListBullets size={16} />} actionsClassName="max-md:basis-full">
        <div className="flex w-full flex-wrap items-center gap-2">
          <span className="shrink-0 font-mono-num text-muted">{nf.format(total)} ONU</span>
          {isManager && (
            <select
              aria-label="Sync pelanggan dari OLT"
              className={`${filterInput} max-md:order-3 max-md:basis-full sm:max-w-56`}
              value=""
              onChange={(e) => e.target.value && syncCustomers.mutate(e.target.value)}
            >
              <option value="">Sync pelanggan …</option>
              {(olts.data ?? []).map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
            </select>
          )}
          <Button className="max-md:ml-auto" onClick={() => exportCsv.mutate()} disabled={exportCsv.isPending}>
            {exportCsv.isPending ? "Menyiapkan …" : "Export CSV"}
          </Button>
        </div>
      </PageTitle>

      {/* Desktop (≥768px): filter bar terstruktur dalam satu panel
          (audit §5B): search + filter OLT/Status sebaris, filter lanjutan
          di dalam panel "Filter lainnya", tanpa filter baru/dihapus. */}
      <div className="mb-3 hidden flex-wrap items-center gap-2 rounded-2xl border border-subtle bg-surface p-4 md:flex">
        {filterControls()}
      </div>
      {/* Mobile (<768px): pola lipat adopsi vibekoding §3.3 — kepala "Filter · N aktif"
          + panel berisi kontrol yang sama persis. Sebelumnya kontrol tampil inline
          membungkus di mobile; perilaku filter tidak berubah, hanya wadahnya. */}
      <MobileFilterHead activeCount={activeChips.length} className="mb-3">
        {filterControls()}
      </MobileFilterHead>

      {activeChips.length > 0 && (
        <div className="mb-3 flex flex-wrap items-center gap-1">
          {activeChips.map(({ key, value }) => (
            <FilterChip
              key={`${key}:${value}`}
              label={`${chipTitle[key]}: ${labelFor(key, value)}`}
              onRemove={() => patch({ [key]: multi[key].filter((v) => v !== value) })}
            />
          ))}
        </div>
      )}

      {(note || downloadError) && (
        <p role="status" className={`mb-3 rounded-md border px-3 py-2 text-sm font-semibold ${(note?.warn || !note) ? "border-warn/30 bg-warn/10 text-warn" : "border-line bg-sunken"}`}>
          {note?.text ?? downloadError}
        </p>
      )}
      {total > 50000 && (
        <p className="mb-2 text-warn" role="status">
          Export CSV hanya mengekspor 50.000 dari {nf.format(total)} baris (batas backend).
        </p>
      )}

      {/* Quick-filter pills, tepat di atas tabel (semua viewport, di luar
          panel filter lipat mobile supaya selalu 1 klik). Bentuk tombol
          rounded-md biasa (DESIGN §6: tanpa pill kapsul); pill aktif solid
          fiber, sisanya secondary — pola yang sama dengan Pagination aktif. */}
      <div role="group" aria-label="Filter cepat ONU" className="mb-3 flex flex-wrap items-center gap-2 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden max-sm:flex-nowrap max-sm:overflow-x-auto max-sm:pb-1 max-sm:[&>*]:shrink-0">
        <Button size="sm" variant={quickFilter === "all" ? "fiber" : "secondary"}
          aria-pressed={quickFilter === "all"} onClick={() => patch({ status: [], signal: [] })}>Semua</Button>
        <Button size="sm" variant={quickFilter === "online" ? "fiber" : "secondary"}
          aria-pressed={quickFilter === "online"} onClick={() => patch({ status: ["online"], signal: [] })}>Online</Button>
        <Button size="sm" variant={quickFilter === "los" ? "fiber" : "secondary"}
          aria-pressed={quickFilter === "los"} onClick={() => patch({ status: ["los"], signal: [] })}
          title="Hanya ONU dengan status LOS (FO cut)">LOS</Button>
        <Button size="sm" variant={quickFilter === "down" ? "fiber" : "secondary"}
          aria-pressed={quickFilter === "down"} onClick={() => patch({ status: ["offline"], signal: [] })}>Down</Button>
        <Button size="sm" variant={quickFilter === "powerDown" ? "fiber" : "secondary"}
          aria-pressed={quickFilter === "powerDown"} onClick={() => patch({ status: ["dying_gasp", "power_off"], signal: [] })}
          title="Listrik pelanggan mati: Dying Gasp + Mati listrik">PowerDown</Button>
        <Button size="sm" variant={quickFilter === "unknown" ? "fiber" : "secondary"}
          aria-pressed={quickFilter === "unknown"} onClick={() => patch({ status: ["unknown"], signal: [] })}>Unknown</Button>
        <Button size="sm" variant={quickFilter === "highLoss" ? "fiber" : "secondary"}
          aria-pressed={quickFilter === "highLoss"} onClick={() => patch({ status: [], signal: [...HIGH_LOSS_SIGNAL] })}
          title="Rx di bawah -25 dBm: Fair, Weak, Critical">Redaman Tinggi</Button>
      </div>

      <TableCard
        query={{ ...onus, data: rows }}
        loadingText="Memuat ONU terkonfigurasi …"
        empty="Tidak ada ONU yang cocok dengan filter ini."
        columns={[
          { label: "", header: (
            <input type="checkbox" className="size-5" aria-label="Pilih semua di halaman ini" checked={allPicked}
                   onChange={(e) => setPicked(e.target.checked ? rows.map((r) => r.serial_number) : [])} />
          ), className: "text-center" },
          { label: "Status", className: "text-center" },
          /* "Serial number ↑" dilebur ke kolom Nama pelanggan (Tahap 3);
             sortir server tetap sort=serial di query. */
          "Nama pelanggan", "OLT · PON",
          { label: "VLAN", className: "text-right" },
          { label: "Splitter", className: "hidden lg:table-cell" },
          { label: "Zone", className: "hidden lg:table-cell" },
          { label: "Rx ONU", className: "text-right" },
          { label: "Rx OLT", className: "hidden text-right lg:table-cell" },
          { label: "Terlihat", className: "text-right" }]}
        card={(o: OnuRow) => (
          <ConfiguredCard key={o.id} o={o} checked={pickedSet.has(o.serial_number)}
                          onToggle={togglePick} onNavigate={goOnu} />
        )}
        row={(o: OnuRow) => (
          <ConfiguredRow key={o.id} o={o} checked={pickedSet.has(o.serial_number)}
                         onToggle={togglePick} onNavigate={goOnu} />
        )}
      />

      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-muted">
        <span className="font-mono-num">
          {total === 0 ? "0" : `${(page - 1) * size + 1}–${Math.min(page * size, total)}`} dari {nf.format(total)}
        </span>
        <div className="flex items-center gap-2">
          <Pagination page={page} pages={pages} onPage={(p) => patch({ page: p }, false)} />
          <select aria-label="Jumlah per halaman" className={filterInput} value={size}
                  onChange={(e) => patch({ size: e.target.value })}>
            {SIZES.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </div>
      </div>

      {picked.length > 0 && (
        <div className="sticky bottom-[calc(4rem+env(safe-area-inset-bottom))] z-30 mt-2 flex flex-wrap items-center gap-2 rounded-lg border border-subtle bg-surface p-2 shadow-overlay lg:bottom-0">
          <span className="font-mono-num font-semibold">{picked.length} dipilih</span>
          <Button size="sm" onClick={() => setBulk("reboot_onu")}>Reboot</Button>
          <Button size="sm" onClick={() => setBulk("resync_onu")}>Resync config</Button>
          <Button size="sm" onClick={() => setBulk("set_state")}>Nonaktifkan</Button>
          <Button size="sm" variant="quiet" onClick={() => setPicked([])}>Batal pilih</Button>
          {/* Hapus dipisah visual ke ujung kanan bar (ml-auto): satu-satunya
              aksi destruktif di bar ini, jangan berderet dengan aksi rutin. */}
          {isManager && (
            <Button size="sm" variant="danger" className="ml-auto" onClick={() => setBulk("delete_onu")}>Hapus</Button>
          )}
        </div>
      )}

      {bulk && (
        <Confirm
          title={`${BULK_LABELS[bulk]} ${picked.length} ONU?`}
          body={`Satu job dibuat per ONU dan dijalankan oleh worker. ${
            bulk === "delete_onu"
              ? "ONU dihapus dari OLT dan di-soft-delete di Nexfiber."
              : "Perubahan baru terlihat setelah job selesai."
          }`}
          action={BULK_LABELS[bulk]}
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
