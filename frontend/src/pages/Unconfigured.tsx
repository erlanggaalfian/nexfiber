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
import { keepPreviousData, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { memo, useCallback, useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { canonicalIdParam } from "../lib/pagination";
import { FilterStateNote, JobTrace, MetaItem, MetaSegments, MobileCard, SearchField, TableCard, cardTitle, filterInput, filterLabel, focusFirstVisible, cardMetaGrid, cellSub, toolbarRow, monoNowrap, mutedText, strongBreak } from "../components/crud";
import { NoticeBanner, PageTitle, PairedTime, dashSr, detectedTypeLabel, fmtAgo, fmtDateTime, nf, oltLabelById, oltOptionLabel, ponLabel } from "../components/data";
import { Button } from "../components/ui/button";
import { CountPill, InfoTag } from "../components/ui/StatusBadge";
import { ApiError, api, apiList, fetchAllPending, listTruncation, qs, type Job, type Olt, type PendingOnu } from "../lib/api";
import { jobIsDone } from "../lib/jobs";

const ALL = "";

type UnconfiguredRowProps = {
  p: PendingOnu;
  /* Label OLT baris ini dari daftar OLT halaman (putaran 318):
     nama payload polos tidak membedakan OLT senama. */
  oltLabel: string;
  onAuthorize: (oltId: number, serial: string) => void;
  /* OLT nonaktif ditolak backend saat otorisasi: tombolnya
     tertahan beralasan, bukan jalan buntu sesudah formulir
     terisi penuh (putaran 270). */
  authorizeBlock?: string;
  /* Nota sebab yang terlihat di bawah tombol: kosong bila
     kalimat yang sama sudah tampil sebagai banner Rescan di
     atas daftar, supaya sebab yang sama tidak berulang di
     banner dan di setiap baris (putaran 595). Sebabnya tetap
     di title dan nama aksesibel tombol. */
  authorizeBlockNote?: string;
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

const UnconfiguredCard = memo(function UnconfiguredCard({ p, oltLabel, onAuthorize, authorizeBlock, authorizeBlockNote }: UnconfiguredRowProps) {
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
        <InfoTag><span className="break-words">{oltLabel}</span></InfoTag>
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
          dengan jarak lega dari metadata dan tinggi sentuh 48px.
          Kelasnya max-lg:min-h-12, bukan min-h-12 polos:
          min-h-12 kalah urutan stylesheet dari
          max-lg:min-h-11 ukuran md Button (terukur 44px
          putaran 460) dan h-12 pun kalah dari h-[42px]
          ukuran itu, jadi tinggi 48px yang dimaksud tidak
          pernah tampil; max-lg:min-h-12 sekelas varian
          dengan penimpanya dan urut sesudahnya di CSS hasil
          build, itu yang berlaku. */}
      <Button variant="fiber" className="mt-4 max-lg:min-h-12 w-full" blocked={!!authorizeBlock} title={authorizeBlock}
              aria-label={authorizeBlock ? `Authorize ${p.serial_number} (${authorizeBlock})` : `Authorize ${p.serial_number}`}
              onClick={() => { if (!authorizeBlock) onAuthorize(p.olt_id, p.serial_number); }}>
        Authorize
      </Button>
      {authorizeBlockNote && <p className={`mt-1.5 ${mutedText}`} role="status">{authorizeBlockNote}</p>}
    </MobileCard>
  );
});

const UnconfiguredRow = memo(function UnconfiguredRow({ p, oltLabel, onAuthorize, authorizeBlock, authorizeBlockNote }: UnconfiguredRowProps) {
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
        <InfoTag className="max-w-44"><span className="break-words">{oltLabel}</span></InfoTag>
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
        {/* Sebab terhalang terlihat di bawah tombol seperti kartu
            mobile halaman ini, bukan hanya title hover: operator
            keyboard dan sentuh lama tidak melihat sebabnya dan
            tombol abu terasa mati (putaran 327). Baris hanya
            meninggi pada keadaan terhalang yang langka, dan
            content-visibility auto mengingat tinggi aslinya. */}
        {authorizeBlockNote && <span className={`mt-1.5 block break-words text-right ${mutedText}`} role="status">{authorizeBlockNote}</span>}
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
  /* q dari tautan dalam bisa membawa karakter kontrol yang
     tidak pernah bisa diketik lewat SearchField (isian itu
     membuangnya saat mengetik): buang di sini supaya alamat
     kanonis tidak menyimpan karakter tak terlihat yang
     menyaring daftar jadi kosong tanpa sebab terbaca
     (putaran 276, pola sanitasi q Configured/Logs). */
  /* Jepit 200 code point seperti q daftar lain (putaran 284):
     q tautan dalam yang sangat panjang lama menetap utuh di
     alamat kanonis dan menyaring daftar kosong tanpa batas. */
  const q = [...(params.get("q") ?? "")].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 200).join("");
  /* Sub-halaman kartu mobile ikut alamat {cpage}
     (putaran 286): filter bertahan di URL tetapi potongan
     kartu 12 reset ke 1 sesudah refresh/kembali dari
     Authorize. Filter berubah meresetnya ke 1 lewat patch. */
  const rawCpage = Number(params.get("cpage"));
  const cardPage = Number.isFinite(rawCpage) && rawCpage >= 1 ? Math.min(10000, Math.floor(rawCpage)) : 1;
  const patch = (next: Record<string, string>) => {
    const p = new URLSearchParams(params);
    for (const [k, v] of Object.entries(next)) v === "" ? p.delete(k) : p.set(k, v);
    /* Halaman kartu hanya bertahan bila patch ini memang
       menulisnya (putaran 286). */
    if (!("cpage" in next)) p.delete("cpage");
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
    if (params.get("cpage") !== null) clean.set("cpage", String(cardPage));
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
  /* Job pindai membawa OLT pemiliknya (putaran 294): status
     berjalannya menahan pindai ganda per OLT, jadi pemetaan
     job ke OLT tidak boleh hilang seperti daftar id polos. */
  const [scanJobs, setScanJobs] = useState<{ jobId: number; oltId: number }[]>([]);

  /* Daftar OLT ikut menyegar semenit (putaran 298): penilaian
     OLT nonaktif untuk tombol Authorize dan Rescan membaca
     daftar ini, dan bentuk lama membekukannya sampai fokus
     jendela sesudah staleTime lewat. */
  const olts = useQuery({ queryKey: ["olts"], queryFn: () => apiList<Olt>("/api/olts"), staleTime: 300_000, refetchInterval: 60_000 });
  const pending = useQuery({
    queryKey: ["pending", oltId],
    /* Seluruh halaman pending diambil fetchAllPending bersama
       (putaran 298, memindahkan putaran 272 ke lib/api):
       antrean di atas 1000 baris tidak terpotong diam-diam
       dan hitungan/pencarian lokal mengaku lengkap. */
    queryFn: () => fetchAllPending(oltId),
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
  /* Label OLT satu sumber untuk baris, pesan penahan, dan nota
     pindai (putaran 318): nama senama berhost seperti pemilih
     OLT halaman ini, bukan nama polos payload. */
  const oltLabelOf = (id: number, fallback: string) =>
    oltLabelById(olts.data?.items ?? [], id, fallback, !!olts.data?.truncated);
  const inactiveOlts = new Map((olts.data?.items ?? []).filter((o) => !o.is_active).map((o) => [o.id, oltOptionLabel(olts.data?.items ?? [], o, !!olts.data?.truncated)]));
  /* Daftar OLT yang belum termuat atau gagal bukan bukti OLT
     baris ini aktif (putaran 300): cabang pending/error lama
     membiarkan Authorize jalan ke formulir yang ditolak
     backend untuk OLT nonaktif. Samakan dengan rescanBlock. */
  /* OLT baris ini yang tidak ada di baris termuat daftar
     terpotong belum tentu aktif (putaran 306, pola
     enableBlock Users putaran 286): peta nonaktif dari
     daftar sebagian tidak membuktikan OLT di luar baris
     termuat aktif, jadi Authorize tertahan sebagai belum
     terverifikasi, bukan lolos ke formulir yang ditolak
     backend. OLT yang hilang dari daftar utuh sekelas:
     statusnya tidak terbaca dari daftar ini. */
  const authorizeBlockOf = (p: PendingOnu): string | undefined =>
    olts.isPending ? "Loading the OLT list…"
    : olts.isError ? "The OLT list failed to load. Try again first."
    : inactiveOlts.has(p.olt_id)
      ? `OLT ${inactiveOlts.get(p.olt_id)} is inactive. Enable it in Settings, OLT Management first.`
      : !(olts.data?.items ?? []).some((o) => o.id === p.olt_id)
        ? olts.data?.truncated
          ? "The OLT list is incomplete, so this OLT's status could not be verified yet. Try again first."
          : "This OLT no longer appears in the OLT list, so its status could not be verified. Try again first."
        : undefined;
  const selectedOlt = oltId === "" ? undefined : (olts.data?.items ?? []).find((o) => String(o.id) === oltId);
  const activeOltCount = (olts.data?.items ?? []).filter((o) => o.is_active).length;
  /* Pindai yang masih berjalan menahan pindai ganda per OLT
     (putaran 294, pola job baca Speed Profile putaran 292):
     tombol lama hanya sibuk selagi POST pembuatan job
     berjalan, lalu klik kedua mengantrekan job pindai ganda
     untuk OLT yang sama selagi job pertama masih berjalan di
     perangkat. Status dibaca dari cache query job yang sama
     dengan JobTrace (kunci ["jobs", id]). */
  const scanJobStates = useQueries({
    queries: scanJobs.map((s) => ({
      queryKey: ["jobs", s.jobId],
      queryFn: () => api<Job>(`/api/jobs/${s.jobId}`),
      retry: false,
      refetchInterval: (q: { state: { error: unknown; data?: Job } }) =>
        q.state.error || (q.state.data && jobIsDone(q.state.data.status)) ? false as const : 3000,
    })),
  });
  /* Status job yang gagal dibaca bukan bukti pindai selesai
     (putaran 300, pola cek koneksi OLT): pengecualian isError
     lama menyalakan lagi Rescan dan mengantrekan pindai ganda
     selagi job lama mungkin masih berjalan. */
  const scanRunningOltIds = new Set(scanJobs.flatMap((s, i) => {
    const st = scanJobStates[i];
    return !(st?.data && jobIsDone(st.data.status)) ? [s.oltId] : [];
  }));
  useEffect(() => {
    if (scanJobs.length <= 12) return;
    const doneIdx = scanJobs.findIndex((_s, i) => scanJobStates[i]?.data && jobIsDone(scanJobStates[i].data.status));
    if (doneIdx >= 0) setScanJobs((prev) => prev.filter((_, i) => i !== doneIdx));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scanJobs, scanJobStates]);
  const scanTargetIds = oltId ? [Number(oltId)] : (olts.data?.items ?? []).filter((o) => o.is_active).map((o) => o.id);
  const allTargetsScanning = scanTargetIds.length > 0 && scanTargetIds.every((id) => scanRunningOltIds.has(id));
  const rescanBlock = olts.isPending ? "Loading the OLT list…"
    : olts.isError ? "The OLT list failed to load. Try again first."
    : !olts.isSuccess ? undefined
    : oltId === "" && olts.data?.truncated
      ? `The OLT list is incomplete (first ${nf.format(olts.data.items.length)} of ${nf.format(olts.data.total ?? 0)} loaded), so an all-OLT rescan would skip OLTs beyond the loaded rows. Select one OLT to rescan it.`
      /* OLT terpilih dari alamat yang tidak ada di daftar (di luar
         baris termuat daftar terpotong, atau sudah hilang dari
         daftar utuh): status aktifnya tidak terbaca dari daftar
         ini, jadi pindai tertahan sebagai belum terverifikasi
         seperti gerbang Authorize di atasnya, bukan lolos ke
         pindai yang ditolak backend (putaran 310). */
      : oltId !== "" && !selectedOlt
        ? olts.data?.truncated
          ? "The OLT list is incomplete, so this OLT's status could not be verified yet. Try again first."
          : "This OLT no longer appears in the OLT list, so its status could not be verified. Try again first."
      : selectedOlt && !selectedOlt.is_active
      ? `OLT ${oltOptionLabel(olts.data?.items ?? [], selectedOlt, !!olts.data?.truncated)} is inactive. Enable it in Settings, OLT Management first.`
      : (olts.data?.items ?? []).length === 0
        ? "No OLTs registered yet."
        : oltId === "" && activeOltCount === 0
          ? "No active OLTs to scan. Enable an OLT in Settings, OLT Management first."
          : allTargetsScanning
            ? oltId === ""
              ? "A scan is already running for every active OLT. Wait for the running scans to finish first."
              : `A scan is already running for OLT ${selectedOlt ? oltOptionLabel(olts.data?.items ?? [], selectedOlt, !!olts.data?.truncated) : ""}. Wait for the running scan to finish first.`
            : undefined;

  /* Nota baris hanya sebab yang belum tampil di banner Rescan:
     daftar OLT memuat/gagal dan OLT terpilih nonaktif menghasilkan
     kalimat yang sama persis di banner dan di tiap baris. */
  const authorizeBlockNoteOf = (p: PendingOnu): string | undefined => {
    const block = authorizeBlockOf(p);
    return block !== undefined && block !== rescanBlock ? block : undefined;
  };

  const rescan = useMutation({
    mutationFn: async () => {
      /* Endpoint rescan butuh satu olt_id per panggilan, jadi filter "Semua
       * OLT" berarti satu job per OLT aktif yang terlihat. Satu OLT gagal tidak
       * menggagalkan yang lain; nota menyebut job yang berhasil dibuat. */
      if (oltId === "" && olts.data === undefined) {
        throw new Error("The OLT list has not loaded yet, please try again.");
      }
      const allTargets = oltId ? [Number(oltId)] : (olts.data?.items ?? []).filter((o) => o.is_active).map((o) => o.id);
      const skippedNames = oltId ? [] : (olts.data?.items ?? []).filter((o) => !o.is_active).map((o) => oltOptionLabel(olts.data?.items ?? [], o, !!olts.data?.truncated));
      /* OLT yang pindainya masih berjalan dilewati, bukan
         diantrekan job ganda (putaran 294): pindai "Semua OLT"
         tetap memindai OLT lain dan nota menyebut yang
         dilewati karena pindainya berjalan. */
      const oltNameOf = (id: number) => oltLabelOf(id, `OLT ${id}`);
      const skippedRunningNames = allTargets.filter((id) => scanRunningOltIds.has(id)).map(oltNameOf);
      const targets = allTargets.filter((id) => !scanRunningOltIds.has(id));
      if (allTargets.length === 0) {
        throw new Error((olts.data?.items ?? []).length === 0 ? "No OLTs registered yet." : "No active OLTs to scan.");
      }
      if (targets.length === 0) {
        throw new Error(`A scan is already running for OLT ${skippedRunningNames.join(", ")}. Wait for the running scan to finish first.`);
      }
      const settled = await Promise.allSettled(targets.map((id) =>
        api<{ job_id: number }>(`/api/onus/pending/rescan${qs({ olt_id: String(id) })}`, { method: "POST" }),
      ));
      const ids = settled.flatMap((s, i) => (s.status === "fulfilled" ? [{ jobId: s.value.job_id, oltId: targets[i] }] : []));
      /* OLT yang gagal disebut namanya, bukan hanya hitungannya:
         nota tanpa nama entitas membuat operator menebak OLT mana
         yang harus diperiksa (putaran 132, pola banner bernama
         putaran 128/130). */
      const oltName = oltNameOf;
      const failedNames = targets.filter((_, i) => settled[i].status === "rejected").map(oltName);
      if (ids.length === 0) {
        const first = settled.find((s) => s.status === "rejected") as PromiseRejectedResult | undefined;
        const reason = first?.reason instanceof Error ? first.reason.message : "Rescan failed.";
        throw new Error(targets.length === 1 ? `Rescan of ${oltName(targets[0])} failed: ${reason}` : reason);
      }
      return { ids, failedNames, skippedNames, skippedRunningNames };
    },
    onMutate: () => setNote(null),
    onSuccess: ({ ids, failedNames, skippedNames, skippedRunningNames }) => {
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
      setScanJobs((prev) => [...prev.filter((s) => !ids.some((n) => n.jobId === s.jobId)), ...ids]);
      /* OLT nonaktif yang dilewati disebut namanya: pindai
         "Semua OLT" yang diam-diam melewatkan OLT terbaca
         sebagai pindai penuh (putaran 270). OLT yang
         pindainya masih berjalan sekelas (putaran 294). */
      const skippedText = [
        skippedNames.length > 0
          ? `Inactive OLTs skipped: ${skippedNames.join(", ")}. Enable them to include them in the scan.`
          : "",
        skippedRunningNames.length > 0
          ? `Scans already running, skipped: ${skippedRunningNames.join(", ")}.`
          : "",
      ].filter(Boolean).join(" ");
      setNote(failedNames.length > 0
        ? { text: `Failed to create scan jobs for OLT ${failedNames.join(", ")}. Jobs that were created are tracked below.${skippedText ? ` ${skippedText}` : ""}`, warn: true }
        : skippedText ? { text: skippedText, warn: false } : null);
      qc.invalidateQueries({ queryKey: ["pending"] });
    },
    onError: (e: Error) => setNote({ text: e.message, warn: true }),
  });

  /* Label Last scan hanya membaca cap pindai sukses dari backend
     (header agregat dan last_scan_at per baris, putaran 294 dan
     296). Cadangan last_seen_at baris terbaru lama dihapus
     (putaran 604): last_seen_at adalah waktu ONU terakhir terlihat,
     bukan waktu pindai sukses, jadi baris warisan tanpa pindai
     sukses tercatat terbaca seolah baru terpindai pada jam itu.
     Tanpa cap pindai, kepala halaman menyatakannya apa adanya. */
  const pendingRows = pending.data?.rows ?? [];
  const lastScan = [pending.data?.lastScanAt ?? null, ...pendingRows.map((p) => p.last_scan_at)]
    .filter((v): v is string => v !== null).sort().at(-1) ?? null;
  // Pencarian menyaring daftar yang sudah dimuat penuh dari backend
  // (semua halaman pending diambil di queryFn), jadi hasilnya lengkap.
  const needle = q.trim().toLowerCase();
  const filtered = needle === "" ? pendingRows
    : pendingRows.filter((p) =>
        /* Label tampil ikut dicari: tipe "unknown" tampil sebagai
           "Tidak terdeteksi", jadi pencarian kata itu harus cocok. */
        /* Label OLT tampil ikut dicari (putaran 318): host pada
           label senama yang terlihat operator harus bisa
           ditemukan pencarian yang sama. */
        [p.serial_number, p.onu_type ?? "", detectedTypeLabel(p.onu_type), p.olt_name ?? "", oltLabelOf(p.olt_id, p.olt_name ?? "")]
          .some((v) => v.toLowerCase().includes(needle)));
  /* Selagi daftar filter baru dimuat (placeholder), daftar lama
     tampil teredup lewat TableCard; daftar lama yang kosong tetap
     skeleton sampai data barunya tiba, dijaga terpusat di
     TableCard sejak putaran 133 (sebelumnya isPending dipaksa di
     sini, putaran 132). */
  /* Try Again yang berhasil melepas kartu galat, banner basi, atau
     nota pilihan OLT dari DOM bersama tombol yang sedang terfokus,
     jadi fokus jatuh ke body tepat saat datanya pulih (terbukti live
     desktop dan mobile dengan respons pending dan daftar OLT
     digagalkan lalu dipulihkan di browser uji: activeElement BODY
     di kedua jalur). Fokus pindah ke kontrol penyegaran yang sama
     yang tersisa, tombol Rescan untuk daftar pending dan select
     OLT untuk nota pilihannya, ditunda satu frame sampai keadaan
     barunya terpasang. Try Again yang gagal lagi tidak disentuh,
     pemulihan fokus sibuk Button mengembalikannya ke tombol Try
     Again yang masih tampil (pola Dashboard putaran 494). */
  const retryPending = async () => {
    const r = await pending.refetch();
    if (!r.isError) requestAnimationFrame(() => document.getElementById("unconfigured-rescan")?.focus());
  };
  const retryOlts = async () => {
    const r = await olts.refetch();
    if (!r.isError) requestAnimationFrame(() => document.getElementById("unconfigured-olt-filter")?.focus());
  };
  const listQuery = { ...pending, data: filtered, refetch: retryPending };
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
    <Button id="unconfigured-rescan" variant="fiber" className="max-md:order-3 max-md:basis-full" blocked={!!rescanBlock} title={rescanBlock}
            /* Cakupan pindai ikut nama aksesibel (putaran 337):
               teks terlihat "Rescan" sama persis baik menyasar
               semua OLT aktif maupun satu OLT terpilih, padahal
               akibatnya beda jauh; sebab tertahan tetap
               didahulukan seperti sebelumnya. */
            /* Sibuk didahulukan: teks terlihat berubah menjadi
               Requesting scan…/Scanning…, jadi nama aksesibel
               harus diawali teks itu, bukan Rescan yang sudah
               tidak terlihat (putaran 353). */
            aria-label={rescan.isPending ? `Requesting scan… (${oltId === "" ? "all active OLTs" : `OLT ${selectedOlt ? oltOptionLabel(olts.data?.items ?? [], selectedOlt, !!olts.data?.truncated) : oltId}`} for unconfigured ONUs)`
              : allTargetsScanning ? `Scanning… (${oltId === "" ? "all active OLTs" : `OLT ${selectedOlt ? oltOptionLabel(olts.data?.items ?? [], selectedOlt, !!olts.data?.truncated) : oltId}`} for unconfigured ONUs)`
              : rescanBlock ? `Rescan (${rescanBlock})`
              : oltId === "" ? "Rescan all active OLTs for unconfigured ONUs"
              : `Rescan OLT ${selectedOlt ? oltOptionLabel(olts.data?.items ?? [], selectedOlt, !!olts.data?.truncated) : oltId} for unconfigured ONUs`}
            onClick={() => { if (!rescanBlock) rescan.mutate(); }} busy={rescan.isPending || allTargetsScanning}>
      {rescan.isPending ? "Requesting scan…" : allTargetsScanning ? "Scanning…" : "Rescan"}
    </Button>
  );
  const isEmpty = pending.isSuccess && !pending.isPlaceholderData && pendingRows.length === 0;
  /* Filter aktif (pencarian atau OLT tertentu) mengubah makna kosong:
   * queue OLT lain bisa saja terisi, dan Pindai ulang tidak menjawab
   * pencarian yang tidak cocok. Aksi kosongnya Reset filters (pola
   * Configured), bukan Pindai ulang. */
  const filteredEmpty = needle !== "" || oltId !== "";
  const selectedOltName = oltId === "" ? null
    : selectedOlt ? oltOptionLabel(olts.data?.items ?? [], selectedOlt, !!olts.data?.truncated) : null;
  /* Reset melepas tombolnya sendiri dari DOM (keadaan kosong dan
     toolbar sama-sama hilang sesudah daftar terisi lagi): fokus
     kembali ke isian cari, bukan jatuh ke body. */
  const doReset = () => {
    /* Satu penulisan alamat kosong: dua patch berurutan
       (setQ lalu setOltId) sama-sama dibangun dari params
       render yang sama sehingga penulisan kedua menimpa
       yang pertama dan pencarian lama bertahan di alamat
       sesudah Reset (putaran 286). */
    setParams(new URLSearchParams(), { replace: true });
    setNote(null); setScanJobs([]);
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
          {/* inline-flex: span sebaris lama setinggi 23px oleh
              strut garisnya, 1px di atas kapsul 22px, ikut
              menggeser klaster judul mobile skeleton 1px dari
              aslinya (putaran 567). */}
          <span aria-live="polite" className="inline-flex">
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
          {/* "Queue empty" hanya sesudah data tiba dan barisnya
              memang kosong; queue terisi tanpa cap pindai sukses
              dinyatakan "No successful scan recorded", bukan
              meminjam last_seen_at barisnya (putaran 604). */}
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
              {/* Tiga bar selebar segmen MetaSegments aslinya
                  (putaran 567): segmen tanggal+pemisah 201px,
                  relatif 70px, cakupan 105px, celah antar
                  segmen 6px, total 388px sama dengan teks
                  aslinya 387,5px. Dua bar lama 208+64px tanpa
                  segmen cakupan hanya 280px, jadi klaster
                  judul desktop melompat menyamping 107px saat
                  data tiba, dan di mobile teks asli membungkus
                  dua baris 36px di bawah viewport 428px
                  (kontainer 388px) sedangkan bar sebaris lama
                  setinggi 23px oleh strut span sebarisnya,
                  sehingga judul skeleton 126px berbanding
                  asli 138px di 320-427px dan 126 berbanding
                  120px di 428-767px. flex membungkus bar
                  cakupan ke baris kedua persis di ambang
                  bungkus teksnya dan membuang strut itu;
                  bar cakupan hanya saat filter Semua OLT,
                  sama dengan segmen aslinya yang tidak tampil
                  pada OLT tertentu. h-[18px] setinggi baris
                  text-sm lh18 aslinya (putaran 186). */}
              <span className="flex flex-wrap items-center gap-x-1.5" aria-hidden>
                <span className="h-[18px] w-[201px] rounded-sm bg-sunken" />
                <span className="h-[18px] w-[70px] rounded-sm bg-sunken" />
                {oltId === "" && <span className="h-[18px] w-[105px] rounded-sm bg-sunken" />}
              </span>
            </>
          ) : lastScan ? (
            /* MetaSegments bersama (putaran 152): pemisah "·"
               tulisan tangan lama menempel di awal segmen relatif
               sehingga baris bungkus kedua membuka dengan titik
               yatim; segmen bersama menempelkan pemisah di akhir
               segmen tanggalnya, bungkus tetap hanya di antara
               segmen seperti maksud putaran 102. */
            <MetaSegments segments={[
              <span className="whitespace-nowrap">Last scan <span className="font-mono-num">{fmtDateTime(lastScan)}</span></span>,
              <span className={monoNowrap}>{fmtAgo(lastScan)}</span>,
              /* Saat All OLTs capnya adalah pindai sukses paling
                 baru antar-OLT (max backend), bukan pindai semua
                 OLT: segmen cakupan menyebutnya supaya OLT yang
                 lama tidak terpindai tidak terbaca baru terpindai
                 (putaran 322). OLT tertentu sudah disebut
                 keterangan "on {OLT}" di sebelah kapsul. */
              ...(oltId === "" && ((olts.data?.items.length ?? 0) > 1 || olts.data?.truncated)
                ? [<span className="whitespace-nowrap">latest across OLTs</span>] : []),
            ]} />
          ) : pending.isSuccess && pendingRows.length === 0 ? "Queue empty"
            : pending.isSuccess ? "No successful scan recorded"
            : dashSr("scan time not read yet")}</span>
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
        {/* Nama aksesibel menyebut host OLT juga: label OLT senama
            memuat host dan ikut dicari saringan klien di atas,
            jadi host yang terlihat operator memang bisa ditemukan
            (putaran 347, pola cakupan cari putaran 346). */}
        <SearchField value={q} onChange={setQ} maxLength={200}
                     placeholder="Search serial, type, or OLT…" ariaLabel="Search serial, type, or OLT…: Search unconfigured ONUs by serial number, type, OLT name, or OLT host" />
        {/* Tanpa gap pembungkus setoken kolom select Logs
            putaran 224: FilterStateNote membawa mt-1.5 sendiri,
            gap-1 lama menumpuknya menjadi 10px di bawah select. */}
        {/* Nama aksesibel select diawali label terlihat OLT pola
            OLT filter Speed Profile putaran 360: Show by OLT lama
            menaruh label terlihat di ekor nama sehingga perintah
            suara menyebut OLT tidak membuka nama aksesibelnya
            (putaran 361). */}
        <span className="inline-flex w-full flex-col sm:w-64">
          <label className={filterLabel}>
            OLT
            <select id="unconfigured-olt-filter" value={oltId} onChange={(e) => { setOltId(e.target.value); setNote(null); }}
                    aria-label="OLT filter" aria-describedby={olts.isPending || olts.isError || olts.data?.truncated ? "unconf-olt-note" : undefined} className={`${filterInput} w-full`}>
            <option value={ALL}>All OLTs</option>
            {/* OLT terpilih yang hilang dari daftar (terhapus atau
                cakupan berubah selagi halaman terbuka) tetap tampil
                sebagai opsi cadangan: tanpa ini select mengaku
                "Semua OLT" padahal queue di bawahnya masih
                tersaring OLT itu (putaran 130, pola opsi cadangan
                filter Logs putaran 128). */}
            {oltId !== "" && !(olts.data?.items ?? []).some((o) => String(o.id) === oltId) && (
              <option value={oltId}>{olts.isPending ? `Loading OLT (id ${oltId})` : `Saved OLT (id ${oltId})`}</option>
            )}
            {(olts.data?.items ?? []).map((o) => <option key={o.id} value={o.id}>{oltOptionLabel(olts.data?.items ?? [], o, !!olts.data?.truncated)}{o.is_active ? "" : " (inactive)"}</option>)}
            </select>
          </label>
          <FilterStateNote id="unconf-olt-note" loading={olts.isPending} error={olts.error?.message ?? null} onRetry={retryOlts} retryBusy={olts.isFetching} label="OLT" truncated={listTruncation(olts.data)} />
        </span>
        {/* Reset toolbar saat filter aktif dan hasil tidak kosong;
            saat hasil kosong reset yang sama tampil di empty state,
            tidak dobel (pola Configured). Galat muat awal tanpa data
            ikut memegang reset toolbar (putaran 475, pola Configured
            dan Logs): keadaan galatnya hanya menawarkan Try Again,
            kecuali 404 OLT yang memegang resetnya sendiri, jadi
            filter pencarian yang aktif tidak punya jalan keluar
            satu klik. Galat penyegaran dengan data lama tidak ikut:
            hasil kosongnya tetap empty state ber-reset fiber, dan
            reset toolbar akan menggandakannya; galat 404 OLT juga
            tidak ikut karena aksi galatnya sudah Reset filters. */}
        {filteredEmpty && (filtered.length > 0 || (pending.isError && !pending.data
          && !(pending.error instanceof ApiError && pending.error.status === 404 && oltId !== ""))) && (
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
        /* Sebab terhalang persisten, bukan kegagalan aksi: role
           status seperti sebab terhalang per baris di halaman ini,
           bukan alert bawaan (putaran 333). */
        <NoticeBanner tone="warn" role="status" className="mb-6">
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
          {scanJobs.map((s) => <JobTrace key={s.jobId} jobId={s.jobId} />)}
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
        cardPage={cardPage}
        onCardPageChange={(cp) => patch({ cpage: cp > 1 ? String(cp) : "" })}
        tallRows
        /* Kartu mobile terukur 254px (putaran 460): kartu asli
           250px saat tombol Authorize masih 44px (min-h-12
           kalah dari max-lg:min-h-11 ukuran Button), naik
           4px sesudah max-lg:min-h-12 membuat tombolnya benar 48px.
           Angka 248px lama (putaran 156) mengandaikan tombol
           48px yang tidak pernah tampil dan tetap 2px di
           bawah kartu aslinya, jadi skeleton melompat saat
           data tiba. Skeleton bar 63px + celah 4px = pitch
           baris 67px. */
        skeletonRowClass="h-[63px]"
        cardSkeletonHeight={254}
        /* Tinggi kartu asli 272px, bukan 254px, di rentang kolom
           meta sempit (putaran 543): tanggal PairedTime 13px butuh
           kolom meta sekitar 134px, sedangkan di viewport 365px ke
           bawah kolomnya 133px ke bawah dan di kartu dua kolom sm
           640 sampai 731px kolomnya 111 sampai 133px, jadi tanggal
           First/Last seen patah sesudah koma menjadi dua baris dan
           kartu meninggi 18px (terukur 320/360/640/700/728: kartu
           272px, dl meta 128px; 366/390/736/768: 254px, dl 110px).
           Skeleton tetap 254px lama membuat empat kartu melompat
           72px saat data tiba di rentang itu; kelas per rentang ini
           mencerminkan tinggi aslinya, rentang lain tetap 254px.
           Rentangnya sengaja tidak tumpang tindih: max-[365px] di
           CSS hasil build urut sebelum max-lg, jadi tinggi dasar
           max-lg 254px akan menimpa 272px di ponsel sempit.
           max-[365px] Tailwind berarti di bawah 365px, jadi rentang
           254px mulai tepat 365px dan 731px (kartu asli di kedua
           lebar batas itu 254px, terukur sesudah deploy 543);
           mulai 366/732 menyisakan celah skeleton 63px di batas. */
        cardSkeletonClass="max-[365px]:h-[272px] min-[365px]:max-sm:h-[254px] sm:max-[731px]:h-[272px] min-[731px]:max-lg:h-[254px]"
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
        /* Dua kolom waktu 19% (putaran 528): 18% sejak putaran
           124 memberi ruang isi 142px di lebar 1024 (tabel
           942px), sedangkan tanggal mono 14px terukur 143,6px,
           jadi tanggal patah sesudah koma dan baris meninggi
           67px menjadi 85px tepat di lebar lg pertama tabel
           tampil, padahal kolom OLT dan PON berlebih ruang.
           19% seperti kolom Time Logs memberi ruang isi
           ±151px; ruangnya dari OLT 14% menjadi 13% (kapsul
           nama pendek tetap sebaris, nama panjang memang
           membungkus) dan PON 12% menjadi 11% (isi terpanjang
           1/14/16 ±59px tetap muat di ruang isi ±76px).
           Serial Number dan Actions tidak berubah. */
        columns={[{ label: "OLT", className: "w-[13%]" }, { label: "PON", className: "w-[11%]" },
          { label: "Serial Number", className: "w-[24%]" },
          { label: "First seen", className: "w-[19%] text-right" },
          { label: "Last seen", className: "w-[19%] text-right" },
          { label: "Actions", className: "w-[14%] text-right" }]}
        card={(p: PendingOnu) => (
          <UnconfiguredCard key={p.id} p={p} oltLabel={oltLabelOf(p.olt_id, p.olt_name)} onAuthorize={goAuthorize} authorizeBlock={authorizeBlockOf(p)} authorizeBlockNote={authorizeBlockNoteOf(p)} />
        )}
        row={(p: PendingOnu) => (
          <UnconfiguredRow key={p.id} p={p} oltLabel={oltLabelOf(p.olt_id, p.olt_name)} onAuthorize={goAuthorize} authorizeBlock={authorizeBlockOf(p)} authorizeBlockNote={authorizeBlockNoteOf(p)} />
        )}
      />
    </>
  );
}
