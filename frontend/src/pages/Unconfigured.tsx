/** Unconfigured — PRD 3.4.3, wireframe DESIGN 12.3. Daftar ONU belum terdaftar hasil job
 *  `sync_unconfigured` (jalan tiap 1 menit di worker); tombol Pindai ulang memaksa satu
 *  pindai lebih awal: OLT terpilih, atau semua OLT bila filter "Semua OLT" (satu job
 *  per OLT, karena endpoint rescan menerima satu olt_id per panggilan).
 *
 *  ponytail: kolom "Rx saat terdeteksi" tidak ditampilkan — tabel unconfigured_onus memang
 *  tidak menyimpan Rx (ONU belum diotorisasi, belum ada entri optical). skipped: kolom Rx,
 *  tambah kalau sync_unconfigured mulai merekam Rx.
 */
import { PlusCircle, MagnifyingGlass } from "@phosphor-icons/react";
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { memo, useCallback, useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { canonicalIdParam } from "../lib/pagination";
import { FilterStateNote, JobTrace, MetaItem, MetaSegments, MobileCard, SearchField, TableCard, cardTitle, filterInput, filterLabel, focusFirstVisible, cardMetaGrid, cellSub, toolbarRow, monoNowrap, mutedText, strongBreak } from "../components/crud";
import { NoticeBanner, PageTitle, PairedTime, dashSr, detectedTypeLabel, fmtAgo, fmtDateTime, ponLabel } from "../components/data";
import { Button } from "../components/ui/button";
import { CountPill, InfoTag } from "../components/ui/StatusBadge";
import { ApiError, api, qs, type Olt, type PendingOnu } from "../lib/api";

const ALL = "";

type UnconfiguredRowProps = {
  p: PendingOnu;
  onAuthorize: (oltId: number, serial: string) => void;
  /* OLT nonaktif ditolak backend saat otorisasi: tombolnya
     tertahan beralasan, bukan jalan buntu sesudah formulir
     terisi penuh (putaran 270). */
  authorizeBlock?: string;
};

/** Baris tabel + kartu mobile Unconfigured, di-memo: poll 60 detik me-render
 *  ulang halaman, tapi data baris (identitas referensial dari cache React
 *  Query) tidak berubah — tanpa memo, 2×N elemen baris dihitung ulang tiap
 *  poll. Callback `onAuthorize` stabil (useCallback) supaya memo tidak batal. */
/* Metadata kartu mobile memakai MetaItem bersama dari crud.tsx,
   satu bahasa label/nilai dengan kartu Configured. Nilai metadata
   membungkus penuh: tipe deteksi panjang
   (ONU-type-eth-4-pots-2-catv-0) terpotong elipsis di sel setengah
   lebar dan sentuhan tidak punya hover untuk memulihkannya. */

const UnconfiguredCard = memo(function UnconfiguredCard({ p, onAuthorize, authorizeBlock }: UnconfiguredRowProps) {
  return (
    /* Bantalan kartu 20px dari MobileCard (p-5); jarak antar kartu 16px
       dari tray TableCard bersama, sama dengan daftar mobile lain. */
    <MobileCard>
      {/* items-start seperti kepala kartu mobile lain (Logs,
          Configured, Settings putaran 112): kapsul OLT sejajar
          baris pertama serial number yang membungkus, bukan melayang
          di tengah judul dua baris. gap-3 menyamakan jarak judul
          ke kapsul dengan kepala kartu mobile lain (putaran 136). */}
      <div className="flex items-start gap-3">
        {/* Serial Number membungkus penuh, tidak terpotong elipsis:
            identitas baris ini tidak boleh hilang sebagian di
            sentuh yang tidak punya hover untuk memulihkannya. */}
        <p className={`min-w-0 flex-1 font-mono-num ${cardTitle}`}>{p.serial_number}</p>
        {/* Nama OLT membungkus di kartu mobile, tidak terpotong
            elipsis: title hover tidak terjangkau sentuhan (putaran 20). */}
        <InfoTag><span className="break-words">{p.olt_name}</span></InfoTag>
      </div>
      <dl className={cardMetaGrid}>
        <MetaItem label="PON" mono><span className="whitespace-nowrap">{ponLabel(p.slot, p.port)}</span></MetaItem>
        {/* Tipe asli kode mono; "Tidak terdeteksi" kata sans
            (putaran 88). */}
        <MetaItem label="Detected Type" mono={detectedTypeLabel(p.onu_type) !== "Not detected"}>{detectedTypeLabel(p.onu_type)}</MetaItem>
        {/* Waktu persis terlihat dengan relatif di bawahnya lewat
            PairedTime bersama (putaran 100): salinan tangan dua span
            lama memberi relatif bobot normal, sedangkan PairedTime
            tabel halaman ini dan MetaItem Graph Data/Detail OLT
            mewarisi bobot nilai metanya; satu komponen, satu bobot. */}
        <MetaItem label="First seen" mono>
          <PairedTime iso={p.first_seen_at} />
        </MetaItem>
        <MetaItem label="Last seen" mono>
          <PairedTime iso={p.last_seen_at} />
        </MetaItem>
      </dl>
      {/* Aksi tunggal halaman ini memakai tombol isi fiber, penuh lebar
          dengan jarak lega dari metadata dan tinggi sentuh 48px. */}
      <Button variant="fiber" className="mt-4 min-h-12 w-full" blocked={!!authorizeBlock} title={authorizeBlock}
              aria-label={authorizeBlock ? `Authorize ${p.serial_number} (${authorizeBlock})` : `Authorize ${p.serial_number}`}
              onClick={() => { if (!authorizeBlock) onAuthorize(p.olt_id, p.serial_number); }}>
        Authorize
      </Button>
      {authorizeBlock && <p className={`mt-2 ${mutedText}`} role="status">{authorizeBlock}</p>}
    </MobileCard>
  );
});

const UnconfiguredRow = memo(function UnconfiguredRow({ p, onAuthorize, authorizeBlock }: UnconfiguredRowProps) {
  return (
    <tr
      /* content-visibility: baris di luar viewport dilewati rendernya.
       * Estimasi 67px = pitch baris aslinya (tombol Otorisasi sm 40px +
       * bantalan sel 26px + garis bawah 1px, sama dengan pitch
       * skeleton tabel ini; terukur 67px putaran 156);
       * estimasi 56px lama membuat thumb scrollbar melompat 11px per
       * baris saat baris pertama tampil. `auto` mengingat tinggi asli
       * setelah pertama tampil (putaran 152). */
      style={{ contentVisibility: "auto", containIntrinsicSize: "auto 67px" }}
      data-kb-row
    >
      <td className="text-left">
        {/* Nama OLT membungkus di dalam kapsulnya seperti kolom
            OLT Configured, bukan terpotong elipsis. */}
        <InfoTag className="max-w-44"><span className="break-words">{p.olt_name}</span></InfoTag>
      </td>
      {/* PON satu kolom format penuh rak/slot/port seperti kartu mobile
          dan daftar ONU lain, bukan slot dan port terpisah. */}
      <td className={monoNowrap}>{ponLabel(p.slot, p.port)}</td>
      {/* Identitas berpasangan (dokumen §5.3, Tahap 3 Precision Utility):
          SN mono-num semibold di atas, tipe deteksi mono-num muted di bawah
          — satu kolom, tanpa menghilangkan satu pun titik data. */}
      <td className="text-left">
        <span className={`block font-mono-num text-sm ${strongBreak}`}>{p.serial_number}</span>
        <span className={`${cellSub} ${detectedTypeLabel(p.onu_type) !== "Not detected" ? "font-mono-num" : ""}`}>{detectedTypeLabel(p.onu_type)}</span>
      </td>
      {/* Waktu berpasangan seperti tabel Log: absolut mono di atas,
          relatif mono muted terlihat di bawahnya, bukan hanya di
          title hover (putaran 94). Sel serial number di sebelahnya
          sudah dua baris, jadi tinggi baris tidak berubah; pembaca
          layar mendengar pasangan yang sama tanpa salinan sr-only. */}
      <td className="text-right">
        <PairedTime iso={p.first_seen_at} />
      </td>
      <td className="text-right">
        <PairedTime iso={p.last_seen_at} />
      </td>
      <td className="text-right">
        <Button variant="fiber" size="sm" data-kb-open blocked={!!authorizeBlock} title={authorizeBlock}
                aria-label={authorizeBlock ? `Authorize ${p.serial_number} (${authorizeBlock})` : `Authorize ${p.serial_number}`}
                onClick={() => { if (!authorizeBlock) onAuthorize(p.olt_id, p.serial_number); }}>
          Authorize
        </Button>
      </td>
    </tr>
  );
});

export function Unconfigured() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  /* Filter hidup di alamat seperti Configured dan Logs: refresh
     dan tombol kembali dari Authorize lama membuang filter OLT
     dan pencarian, dan queue satu OLT tidak bisa di-deep-link
     (putaran 272). olt_id dinilai kanonis IdInt backend. */
  const [params, setParams] = useSearchParams();
  const oltId = canonicalIdParam(params.get("olt_id"));
  const q = params.get("q") ?? "";
  const patch = (next: Record<string, string>) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(next)) v === "" ? p.delete(k) : p.set(k, v);
    setParams(p, { replace: true });
  };
  const setOltId = (v: string) => patch({ olt_id: v });
  const setQ = (v: string) => patch({ q: v });
  /* Alamat dibangun ulang dari whitelist {olt_id, q} dengan
     nilai tersanitasi: kunci asing dan olt_id tak sah tidak
     menetap mengaku saringan yang tidak diterapkan. */
  useEffect(() => {
    const clean = new URLSearchParams();
    if (oltId !== "") clean.set("olt_id", oltId);
    if (q !== "") clean.set("q", q);
    if (clean.toString() !== params.toString()) setParams(clean, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [params]);
  /* Nota job sebagai baris status (kotak + semibold, gaya yang sama dengan
   * banner sebagian gagal di Dashboard): warn bila gagal, netral bila sukses. */
  const [note, setNote] = useState<{ text: string; warn: boolean } | null>(null);
  /* Job pindai yang dibuat tombol Pindai ulang ditelusuri JobTrace
     (pola job Baca dari OLT Speed Profile): nota statis "berjalan
     sebagai job" lama tidak pernah berubah saat job selesai atau
     gagal, dan job yang tidak pernah ditonton tidak menjadi toast
     (pelacak jobToast hanya melaporkan job yang pernah ditonton),
     jadi kegagalan pindai diam tanpa kabar. */
  const [scanJobs, setScanJobs] = useState<number[]>([]);

  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts"), staleTime: 300_000 });
  const pending = useQuery({
    queryKey: ["pending", oltId],
    /* Endpoint pending berpaginasi limit 1000: halaman
       berikutnya diambil ber-offset sampai halaman pendek
       tiba, supaya queue Semua OLT di atas 1000 baris tidak
       terpotong diam-diam dan hitungan/pencarian lokal mengaku
       lengkap (putaran 272). Baris yang bergeser antar halaman
       didupe per OLT+serial. */
    queryFn: async () => {
      const all: PendingOnu[] = [];
      const seen = new Set<string>();
      for (let offset = 0; ; offset += 1000) {
        const pageRows = await api<PendingOnu[]>(`/api/onus/pending${qs({ olt_id: oltId, limit: 1000, offset })}`);
        for (const r of pageRows) {
          const key = `${r.olt_id}:${r.serial_number}`;
          if (!seen.has(key)) { seen.add(key); all.push(r); }
        }
        if (pageRows.length < 1000) return all;
      }
    },
    refetchInterval: 60_000,
    /* Ganti filter OLT mempertahankan daftar lama teredup lewat
       TableCard (pola Configured dan Logs), bukan skeleton penuh
       yang membuang daftar yang sedang dibaca (putaran 132). */
    placeholderData: keepPreviousData,
  });
  /* OLT nonaktif ditolak backend untuk rescan maupun otorisasi
     (get_olt_for_action): pindai "Semua OLT" hanya menargetkan
     OLT aktif dan menyebut yang dilewati, OLT nonaktif terpilih
     menahan tombolnya, dan tombol Authorize barisnya tertahan
     beralasan (putaran 270). */
  const inactiveOlts = new Map((olts.data ?? []).filter((o) => !o.is_active).map((o) => [o.id, o.name]));
  const authorizeBlockOf = (p: PendingOnu): string | undefined =>
    olts.isSuccess && inactiveOlts.has(p.olt_id)
      ? `OLT ${inactiveOlts.get(p.olt_id)} is inactive. Enable it in Settings, OLT Management first.`
      : undefined;
  const selectedOlt = oltId === "" ? undefined : (olts.data ?? []).find((o) => String(o.id) === oltId);
  const activeOltCount = (olts.data ?? []).filter((o) => o.is_active).length;
  const rescanBlock = !olts.isSuccess ? undefined
    : selectedOlt && !selectedOlt.is_active
      ? `OLT ${selectedOlt.name} is inactive. Enable it in Settings, OLT Management first.`
      : (olts.data ?? []).length === 0
        ? "No OLTs registered yet."
        : oltId === "" && activeOltCount === 0
          ? "No active OLTs to scan. Enable an OLT in Settings, OLT Management first."
          : undefined;

  const rescan = useMutation({
    mutationFn: async () => {
      /* Endpoint rescan butuh satu olt_id per panggilan, jadi filter "Semua
       * OLT" berarti satu job per OLT aktif yang terlihat. Satu OLT gagal tidak
       * menggagalkan yang lain; nota menyebut job yang berhasil dibuat. */
      if (oltId === "" && olts.data === undefined) {
        throw new Error("The OLT list has not loaded yet, please try again.");
      }
      const targets = oltId ? [Number(oltId)] : (olts.data ?? []).filter((o) => o.is_active).map((o) => o.id);
      const skippedNames = oltId ? [] : (olts.data ?? []).filter((o) => !o.is_active).map((o) => o.name);
      if (targets.length === 0) {
        throw new Error((olts.data ?? []).length === 0 ? "No OLTs registered yet." : "No active OLTs to scan.");
      }
      const settled = await Promise.allSettled(targets.map((id) =>
        api<{ job_id: number }>(`/api/onus/pending/rescan${qs({ olt_id: String(id) })}`, { method: "POST" }),
      ));
      const ids = settled.flatMap((s) => (s.status === "fulfilled" ? [s.value.job_id] : []));
      /* OLT yang gagal disebut namanya, bukan hanya hitungannya:
         nota tanpa nama entitas membuat operator menebak OLT mana
         yang harus diperiksa (putaran 132, pola banner bernama
         putaran 128/130). */
      const oltName = (id: number) => (olts.data ?? []).find((o) => o.id === id)?.name ?? `OLT ${id}`;
      const failedNames = targets.filter((_, i) => settled[i].status === "rejected").map(oltName);
      if (ids.length === 0) {
        const first = settled.find((s) => s.status === "rejected") as PromiseRejectedResult | undefined;
        const reason = first?.reason instanceof Error ? first.reason.message : "Rescan failed.";
        throw new Error(targets.length === 1 ? `Rescan of ${oltName(targets[0])} failed: ${reason}` : reason);
      }
      return { ids, failedNames, skippedNames };
    },
    onMutate: () => setNote(null),
    onSuccess: ({ ids, failedNames, skippedNames }) => {
      /* Keadaan job yang berhasil dibuat dinyatakan JobTrace per job
         (berjalan, selesai, gagal beserta sebabnya); nota hanya
         untuk OLT yang gagal dibuatkan job, yang tidak punya job
         untuk ditelusuri. Keberhasilan sebagian tetap jujur:
         OLT yang gagal disebut namanya, bukan dilaporkan sukses
         penuh (putaran 132). */
      /* Job pindai baru ditambahkan, bukan menggantikan: pindai
         kedua selagi job pertama berjalan lama melepas JobTrace
         job pertama dari DOM sehingga penyelesaiannya tidak
         pernah menjadi toast (putaran 272). */
      setScanJobs((prev) => [...new Set([...prev, ...ids])].slice(-12));
      /* OLT nonaktif yang dilewati disebut namanya: pindai
         "Semua OLT" yang diam-diam melewatkan OLT terbaca
         sebagai pindai penuh (putaran 270). */
      const skippedText = skippedNames.length > 0
        ? `Inactive OLTs skipped: ${skippedNames.join(", ")}. Enable them to include them in the scan.`
        : "";
      setNote(failedNames.length > 0
        ? { text: `Failed to create scan jobs for OLT ${failedNames.join(", ")}. Jobs that were created are tracked below.${skippedText ? ` ${skippedText}` : ""}`, warn: true }
        : skippedText ? { text: skippedText, warn: false } : null);
      qc.invalidateQueries({ queryKey: ["pending"] });
    },
    onError: (e: Error) => setNote({ text: e.message, warn: true }),
  });

  const lastSeen = (pending.data ?? []).map((p) => p.last_seen_at).sort().at(-1) ?? null;
  // Pencarian menyaring daftar yang sudah dimuat penuh dari backend
  // (semua halaman pending diambil di queryFn), jadi hasilnya lengkap.
  const needle = q.trim().toLowerCase();
  const filtered = needle === "" ? (pending.data ?? [])
    : (pending.data ?? []).filter((p) =>
        /* Label tampil ikut dicari: tipe "unknown" tampil sebagai
           "Tidak terdeteksi", jadi pencarian kata itu harus cocok. */
        [p.serial_number, p.onu_type ?? "", detectedTypeLabel(p.onu_type), p.olt_name ?? ""]
          .some((v) => v.toLowerCase().includes(needle)));
  /* Selagi daftar filter baru dimuat (placeholder), daftar lama
     tampil teredup lewat TableCard; daftar lama yang kosong tetap
     skeleton sampai data barunya tiba, dijaga terpusat di
     TableCard sejak putaran 133 (sebelumnya isPending dipaksa di
     sini, putaran 132). */
  const listQuery = { ...pending, data: filtered };
  /* Navigasi stabil supaya memo baris tidak batal tiap render. */
  const goAuthorize = useCallback((oltId: number, serial: string) => {
    /* Serial warisan di luar SERIAL_PATTERN bisa berkarakter
       #, ?, atau /: tanpa encode ia memecah segmen rute dan
       halaman Authorize membuka serial yang salah (putaran 272,
       pola tautan Logs Dashboard). */
    navigate(`/unconfigured/authorize/${oltId}/${encodeURIComponent(serial)}`);
  }, [navigate]);

  /* Satu tombol Pindai ulang dipakai di dua tempat (judul + emptyAction):
   * tombol judul disembunyikan saat empty state tampil supaya tombol yang
   * sama tidak muncul dua kali. Tombol selalu aktif, tidak lagi mati saat
   * filter "Semua OLT" (oltId awal ""). */
  const scanButton = (
    <Button variant="fiber" className="max-md:order-3 max-md:basis-full" blocked={!!rescanBlock} title={rescanBlock}
            aria-label={rescanBlock ? `Rescan (${rescanBlock})` : undefined}
            onClick={() => { if (!rescanBlock) rescan.mutate(); }} busy={rescan.isPending}>
      {rescan.isPending ? "Requesting scan…" : "Rescan"}
    </Button>
  );
  const isEmpty = pending.isSuccess && !pending.isPlaceholderData && (pending.data ?? []).length === 0;
  /* Filter aktif (pencarian atau OLT tertentu) mengubah makna kosong:
   * queue OLT lain bisa saja terisi, dan Pindai ulang tidak menjawab
   * pencarian yang tidak cocok. Aksi kosongnya Reset filters (pola
   * Configured), bukan Pindai ulang. */
  const filteredEmpty = needle !== "" || oltId !== "";
  const selectedOltName = oltId === "" ? null
    : (olts.data ?? []).find((o) => String(o.id) === oltId)?.name ?? null;
  /* Reset melepas tombolnya sendiri dari DOM (keadaan kosong dan
     toolbar sama-sama hilang sesudah daftar terisi lagi): fokus
     kembali ke isian cari, bukan jatuh ke body. */
  const doReset = () => {
    setQ(""); setOltId(""); setNote(null); setScanJobs([]);
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };
  const resetFilter = (
    <Button variant="fiber" onClick={doReset}>
      Reset filters
    </Button>
  );

  return (
    <>
      {/* Mobile: baris bertumpuk yang disengaja — kapsul hitungan di
          baris pertama, waktu pindai selebar baris rata kiri di
          bawahnya, tombol Pindai selebar baris paling bawah.
          Desktop tetap sebaris dengan waktu pindai di kanan. */}
      <PageTitle title="Unconfigured" icon={<PlusCircle size={16} />} actionsClassName="max-md:basis-full">
        <div className="flex w-full flex-wrap items-center gap-3">
          {/* Hitungan judul satu bentuk dengan Configured: kapsul netral
              mono; keterangan filter tetap teks muted di sebelahnya. */}
          {/* Hitungan terumumkan saat pencarian atau filter OLT
              mengubah isi daftar: halaman ini tidak punya footer
              hitungan aria-live seperti daftar berpaginasi server. */}
          <span aria-live="polite">
            {/* Placeholder hanya terjadi saat filter OLT berganti:
                daftar lama milik OLT sebelumnya, jadi hitungannya
                skeleton memuat, bukan jumlah queue OLT lama yang
                terbaca sebagai queue OLT baru (putaran 134;
                sebelumnya hanya daftar lama kosong yang dijaga). */}
            <CountPill count={pending.isPlaceholderData ? null : pending.data ? filtered.length : null} pending={pending.isPending || pending.isPlaceholderData} unit="ONU" />
          </span>
          {/* Keterangan filter dan waktu pindai hanya untuk data
              yang benar-benar milik filter aktif: selagi data
              placeholder filter sebelumnya tampil teredup,
              keterangan "di OLT baru" akan menamai baris lama
              dengan OLT yang salah (putaran 132). */}
          {pending.data && !pending.isPlaceholderData && selectedOltName && <span className={mutedText}>on {selectedOltName}</span>}
          {pending.data && !pending.isPlaceholderData && needle !== "" && <span className={mutedText}>matching your search</span>}
          {/* Waktu pindai hanya diketahui dari baris queue; "Queue
              kosong" hanya sesudah data tiba, selama memuat strip supaya
              tidak terbaca queue benar-benar kosong. */}
          {/* Waktu pindai mono seperti subjudul Dashboard, relatifnya
              ikut terlihat: "baru saja" menjawab kesegaran queue
              tanpa operator menghitung selisih jam sendiri. Dua
              segmen utuh (tanggal, relatif berpemisah menempel)
              dalam flex membungkus: bungkus baris hanya jatuh di
              antara segmen, tidak di tengah tanggal. Di mobile
              segmen ini mengambil baris penuh rata kiri di bawah
              kapsul (order-2, sebelum tombol order-3): ml-auto lama
              mendorongnya menjorok kanan saat membungkus ke baris
              sendiri, terbaca baris yatim (tangkapan putaran 102). */}
          {/* Selagi memuat tampil bar skeleton selebar teks
              aslinya, bukan strip: strip berarti waktu pindai
              tidak diketahui, padahal datanya sedang dalam
              perjalanan (pola putaran 124; kapsul hitungan di
              baris yang sama sudah skeleton). Strip tersisa
              untuk galat tanpa data (putaran 160). */}
          {/* text-sm: teks klaster aksi judul satu ukuran dengan tombol
              dan meta judul halaman lain (13px/18px); tanpa ini teksnya
              warisan body 14px/20px sehingga bar skeleton h-[18px] di
              bawahnya 2px lebih pendek dari teks aslinya dan isi
              melompat saat data tiba (putaran 218). */}
          <span className={`ml-auto ${mutedText} max-md:order-2 max-md:ml-0 max-md:basis-full`}>{pending.isPlaceholderData || pending.isPending ? (
            <>
              <span className="sr-only" role="status">Loading scan time</span>
              <span className="inline-flex items-center gap-2" aria-hidden>
                {/* h-[18px] setinggi baris text-sm lh18 aslinya
                    (putaran 186): bar h-4 lama membuat baris
                    waktu pindai mobile 2px lebih pendek dari
                    teksnya. */}
                <span className="h-[18px] w-52 max-w-[60vw] rounded-sm bg-sunken" />
                <span className="h-[18px] w-16 rounded-sm bg-sunken" />
              </span>
            </>
          ) : lastSeen ? (
            /* MetaSegments bersama (putaran 152): pemisah "·"
               tulisan tangan lama menempel di awal segmen relatif
               sehingga baris bungkus kedua membuka dengan titik
               yatim; segmen bersama menempelkan pemisah di akhir
               segmen tanggalnya, bungkus tetap hanya di antara
               segmen seperti maksud putaran 102. */
            <MetaSegments segments={[
              <span className="whitespace-nowrap">Last scan <span className="font-mono-num">{fmtDateTime(lastSeen)}</span></span>,
              <span className={monoNowrap}>{fmtAgo(lastSeen)}</span>,
            ]} />
          ) : pending.isSuccess ? "Queue empty" : dashSr("scan time not read yet")}</span>
          {!isEmpty && scanButton}
        </div>
      </PageTitle>

      {/* Toolbar lega mengikuti prototipe: gap 12px, jarak ke tabel 20px;
          select selebar baris di mobile, 256px di desktop. */}
      {/* Label terlihat di atas select (pola Logs putaran 124,
          disapu putaran 136): select ber-aria-label saja tampil
          anonim sesudah OLT dipilih. items-end meratakan tepi
          bawah isian cari, select, dan Reset; nota
          FilterStateNote di bawah select menggeser select sesaat
          selagi daftar OLT dimuat atau gagal, sama seperti
          select sekunder Logs, sedangkan items-start lama kini
          menyisakan selisih tetap setinggi label. Celah baris
          bungkus 16px (gap-y-4, putaran 192) setoken bilah alat
          berlabel Logs: label OLT yang membungkus ke baris
          sendiri tidak menempel ke isian cari di atasnya. */}
      <div className={`${toolbarRow} items-end`}>
        {/* Placeholder pendek supaya utuh di lebar mobile 390px,
            pola placeholder cari Configured putaran 254: bentuk
            "serial number" lama terpotong di tepi kanan isian;
            cakupan utuhnya tetap disebut aria-label. */}
        <SearchField value={q} onChange={setQ}
                     placeholder="Search serial, type, or OLT…" ariaLabel="Search serial number, type, or OLT" />
        {/* Tanpa gap pembungkus setoken kolom select Logs
            putaran 224: FilterStateNote membawa mt-1.5 sendiri,
            gap-1 lama menumpuknya menjadi 10px di bawah select. */}
        <span className="inline-flex w-full flex-col sm:w-64">
          <label className={filterLabel}>
            OLT
            <select value={oltId} onChange={(e) => { setOltId(e.target.value); setNote(null); }}
                    aria-label="Show by OLT" aria-describedby={olts.isPending || olts.isError ? "unconf-olt-note" : undefined} className={`${filterInput} w-full`}>
            <option value={ALL}>All OLTs</option>
            {/* OLT terpilih yang hilang dari daftar (terhapus atau
                cakupan berubah selagi halaman terbuka) tetap tampil
                sebagai opsi cadangan: tanpa ini select mengaku
                "Semua OLT" padahal queue di bawahnya masih
                tersaring OLT itu (putaran 130, pola opsi cadangan
                filter Logs putaran 128). */}
            {oltId !== "" && !(olts.data ?? []).some((o) => String(o.id) === oltId) && (
              <option value={oltId}>{olts.isPending ? `Loading OLT (id ${oltId})` : `Saved OLT (id ${oltId})`}</option>
            )}
            {(olts.data ?? []).map((o) => <option key={o.id} value={o.id}>{o.name}{o.is_active ? "" : " (inactive)"}</option>)}
            </select>
          </label>
          <FilterStateNote id="unconf-olt-note" loading={olts.isPending} error={olts.error?.message ?? null} onRetry={() => olts.refetch()} retryBusy={olts.isFetching} label="OLT" />
        </span>
        {/* Reset toolbar saat filter aktif dan hasil tidak kosong;
            saat hasil kosong reset yang sama tampil di empty state,
            tidak dobel (pola Configured). */}
        {filteredEmpty && filtered.length > 0 && (
          /* md (42px) sejajar isian cari dan select OLT di baris
             yang sama, pola Reset filters Configured: sm 40px
             lama tenggelam 2px di antara keduanya (putaran 122). */
          <Button variant="quiet" onClick={doReset}>
            Reset filters
          </Button>
        )}
      </div>

      {rescanBlock && (
        /* Sebab tombol Pindai tertahan tampil terlihat, bukan
           hanya title hover yang tidak terjangkau sentuh
           (putaran 270). */
        <NoticeBanner tone="warn" className="mb-6">
          {rescanBlock}
        </NoticeBanner>
      )}

      {note && (
        /* Kegagalan pindai (warn) adalah alert, bukan status sopan:
           pola yang sama dengan nota Authorize dan JobTrace. */
        <NoticeBanner tone={note.warn ? "warn" : "neutral"} role={note.warn ? "alert" : "status"} className="mb-6">
          {note.text}
        </NoticeBanner>
      )}

      {/* Jejak job pindai per OLT: selesai dan gagalnya terumumkan
          JobTrace, dan daftar di bawahnya segar lewat invalidasi
          stream job (sync_unconfigured menginvalidasi pending). */}
      {scanJobs.length > 0 && (
        /* mt-3 bawaan JobTrace pertama dinetralkan: tanpa ini
           jarak toolbar/note ke jejak menjadi 32px (mb-5 + mt-3)
           di luar token bilah alat 20px; bungkus mb-6 memberi
           jarak antar bagian 24px ke tabel di bawahnya
           (putaran 168); jejak berikutnya tetap mt-3 antarjejak. */
        <div className="mb-6 [&>*:first-child]:mt-0">
          {scanJobs.map((id) => <JobTrace key={id} jobId={id} />)}
        </div>
      )}

      {/* Kartu mobile terpaginasi 12 seperti Port PON: queue
          pending tidak berpaginasi di server, jadi tanpa ini kartu
          mobile memuat seluruh queue sekaligus. Kunci dari
          filter mengembalikan halaman kartu ke 1 setiap filter
          berubah; penyegaran data tanpa perubahan filter tidak
          menggeser halaman yang sedang dibaca. */}
      <TableCard
        caption="Unconfigured ONU list"
        resetKey={`${oltId}-${needle}`}
        cardPageSize={12}
        tallRows
        /* Kartu mobile terukur 248px (putaran 156): bantalan 42 +
           kepala 22 + grid meta (jarak 16 + baris PON/tipe 44 +
           celah 12 + baris waktu berpasangan 48) + tombol
           Otorisasi 64. Baris PON/tipe 44px (label 16px + nilai
           18px + jarak label-nilai 2px + sisa lh), bukan 50px
           hitungan lama. Skeleton bar 63px + celah 4px = pitch
           baris 67px. */
        skeletonRowClass="h-[63px]"
        cardSkeletonHeight={248}
        query={listQuery}
        loadingText="Loading unregistered ONUs…"
        /* Waktu pindai dan keadaan queue sudah tampil di kepala halaman,
           jadi teks kosong tidak mengulanginya. */
        empty={filteredEmpty ? "No ONUs match these filters."
          : "No new ONUs detected yet."}
        emptyIcon={filteredEmpty ? <MagnifyingGlass size={22} aria-hidden /> : <PlusCircle size={22} aria-hidden />}
        emptyAction={filteredEmpty ? resetFilter : scanButton}
        /* OLT filter hantu atau di luar cakupan dijawab backend 404:
           Try Again tidak akan pernah berhasil selama filternya
           sama, jadi keadaan galatnya menawarkan Reset filters
           (putaran 274, pola Configured). */
        errorAction={pending.error instanceof ApiError && pending.error.status === 404 && oltId !== "" ? resetFilter : undefined}
        /* "Tipe deteksi" dilebur ke kolom Serial Number (Tahap 3): SN di atas,
           tipe di bawah dalam sel yang sama. */
        /* Dua kolom waktu 17% (putaran 124): 15% lama memberi
           ruang isi ±114px di lebar 1024 untuk tanggal mono
           ±136px sehingga dua kolom waktu saling menimpa;
           ruangnya dari Serial Number yang subbaris tipenya memang
           membungkus. */
        columns={[{ label: "OLT", className: "w-[14%]" }, { label: "PON", className: "w-[12%]" },
          { label: "Serial Number", className: "w-[26%]" },
          { label: "First seen", className: "w-[17%] text-right" },
          { label: "Last seen", className: "w-[17%] text-right" },
          { label: "Actions", className: "w-[14%] text-right" }]}
        card={(p: PendingOnu) => (
          <UnconfiguredCard key={p.id} p={p} onAuthorize={goAuthorize} authorizeBlock={authorizeBlockOf(p)} />
        )}
        row={(p: PendingOnu) => (
          <UnconfiguredRow key={p.id} p={p} onAuthorize={goAuthorize} authorizeBlock={authorizeBlockOf(p)} />
        )}
      />
    </>
  );
}
