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
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { memo, useCallback, useState } from "react";
import { useNavigate } from "react-router";
import { FilterStateNote, MetaItem, MobileCard, TableCard, filterInput, focusFirstVisible } from "../components/crud";
import { PageTitle, detectedTypeLabel, fmtAgo, fmtDateTime, nf, ponLabel } from "../components/data";
import { Button } from "../components/ui/button";
import { InfoTag, TonePill } from "../components/ui/StatusBadge";
import { api, qs, type Olt, type PendingOnu } from "../lib/api";

const ALL = "";

type UnconfiguredRowProps = {
  p: PendingOnu;
  onAuthorize: (oltId: number, serial: string) => void;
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

const UnconfiguredCard = memo(function UnconfiguredCard({ p, onAuthorize }: UnconfiguredRowProps) {
  return (
    /* Bantalan kartu 20px dari MobileCard (p-5); jarak antar kartu 16px
       dari tray TableCard bersama, sama dengan daftar mobile lain. */
    <MobileCard>
      <div className="flex items-center gap-2.5">
        <p className="min-w-0 flex-1 truncate font-mono-num text-[15px] font-semibold text-ink" title={p.serial_number}>{p.serial_number}</p>
        {/* Nama OLT membungkus di kartu mobile, tidak terpotong
            elipsis: title hover tidak terjangkau sentuhan (putaran 20). */}
        <InfoTag title={p.olt_name}><span className="break-words">{p.olt_name}</span></InfoTag>
      </div>
      <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-3">
        <MetaItem label="PON" mono>{ponLabel(p.slot, p.port)}</MetaItem>
        <MetaItem label="Tipe deteksi" mono title={p.onu_type ?? undefined}>{detectedTypeLabel(p.onu_type)}</MetaItem>
        {/* Waktu persis terlihat dengan relatif di bawahnya, pola dua
            baris Logs: title hover tidak terjangkau sentuhan, jadi
            waktu absolut tidak boleh hanya tinggal di title. */}
        <MetaItem label="Pertama terlihat" mono>
          {fmtDateTime(p.first_seen_at)}
          <span className="block text-xs font-normal text-muted">{fmtAgo(p.first_seen_at)}</span>
        </MetaItem>
        <MetaItem label="Terakhir terlihat" mono>
          {fmtDateTime(p.last_seen_at)}
          <span className="block text-xs font-normal text-muted">{fmtAgo(p.last_seen_at)}</span>
        </MetaItem>
      </dl>
      {/* Aksi tunggal halaman ini memakai tombol isi fiber, penuh lebar
          dengan jarak lega dari metadata dan tinggi sentuh 48px. */}
      <Button variant="fiber" className="mt-4 min-h-12 w-full" aria-label={`Otorisasi ${p.serial_number}`}
              onClick={() => onAuthorize(p.olt_id, p.serial_number)}>
        Otorisasi
      </Button>
    </MobileCard>
  );
});

const UnconfiguredRow = memo(function UnconfiguredRow({ p, onAuthorize }: UnconfiguredRowProps) {
  return (
    <tr
      /* content-visibility: baris di luar viewport dilewati rendernya.
       * Estimasi 56px = tinggi baris 2-baris identitas (SN + tipe, Tahap 3);
       * `auto` mengingat tinggi asli setelah pertama tampil. */
      style={{ contentVisibility: "auto", containIntrinsicSize: "auto 56px" }}
      data-kb-row
    >
      <td className="text-left">
        <InfoTag className="max-w-44" title={p.olt_name}><span className="truncate">{p.olt_name}</span></InfoTag>
      </td>
      {/* PON satu kolom format penuh rak/slot/port seperti kartu mobile
          dan daftar ONU lain, bukan slot dan port terpisah. */}
      <td className="font-mono-num">{ponLabel(p.slot, p.port)}</td>
      {/* Identitas berpasangan (dokumen §5.3, Tahap 3 Precision Utility):
          SN mono-num semibold di atas, tipe deteksi mono-num muted di bawah
          — satu kolom, tanpa menghilangkan satu pun titik data. */}
      <td className="text-left">
        <span className="block font-mono-num text-sm font-semibold">{p.serial_number}</span>
        <span className="block font-mono-num text-xs text-muted">{detectedTypeLabel(p.onu_type)}</span>
      </td>
      {/* Kedua kolom waktu persis terlihat, relatifnya di title
          (pola tabel TR-069 dan Users): sebelumnya kolom terakhir
          relatif saja sehingga kedua kolom tidak sebahasa. Salinan
          sr-only relatifnya supaya pembaca layar mendengar umur
          antrean yang sama dengan kartu mobile, bukan hanya hover. */}
      <td className="text-right font-mono-num whitespace-nowrap" title={fmtAgo(p.first_seen_at)}>{fmtDateTime(p.first_seen_at)}<span className="sr-only"> ({fmtAgo(p.first_seen_at)})</span></td>
      <td className="text-right font-mono-num whitespace-nowrap" title={fmtAgo(p.last_seen_at)}>{fmtDateTime(p.last_seen_at)}<span className="sr-only"> ({fmtAgo(p.last_seen_at)})</span></td>
      <td className="text-right">
        <Button variant="fiber" size="sm" data-kb-open aria-label={`Otorisasi ${p.serial_number}`}
                onClick={() => onAuthorize(p.olt_id, p.serial_number)}>
          Otorisasi
        </Button>
      </td>
    </tr>
  );
});

export function Unconfigured() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [oltId, setOltId] = useState(ALL);
  const [q, setQ] = useState("");
  /* Nota job sebagai baris status (kotak + semibold, gaya yang sama dengan
   * banner sebagian gagal di Dashboard): warn bila gagal, netral bila sukses. */
  const [note, setNote] = useState<{ text: string; warn: boolean } | null>(null);

  const olts = useQuery({ queryKey: ["olts"], queryFn: () => api<Olt[]>("/api/olts"), staleTime: 300_000 });
  const pending = useQuery({
    queryKey: ["pending", oltId],
    queryFn: () => api<PendingOnu[]>(`/api/onus/pending${qs({ olt_id: oltId })}`),
    refetchInterval: 60_000,
  });
  const rescan = useMutation({
    mutationFn: async () => {
      /* Endpoint rescan butuh satu olt_id per panggilan, jadi filter "Semua
       * OLT" berarti satu job per OLT yang terlihat. Satu OLT gagal tidak
       * menggagalkan yang lain; nota menyebut job yang berhasil dibuat. */
      if (oltId === "" && olts.data === undefined) {
        throw new Error("Daftar OLT belum dimuat, coba lagi.");
      }
      const targets = oltId ? [Number(oltId)] : (olts.data ?? []).map((o) => o.id);
      if (targets.length === 0) throw new Error("Belum ada OLT terdaftar.");
      const settled = await Promise.allSettled(targets.map((id) =>
        api<{ job_id: number }>(`/api/onus/pending/rescan${qs({ olt_id: String(id) })}`, { method: "POST" }),
      ));
      const ids = settled.flatMap((s) => (s.status === "fulfilled" ? [s.value.job_id] : []));
      if (ids.length === 0) {
        const first = settled.find((s) => s.status === "rejected") as PromiseRejectedResult | undefined;
        throw first?.reason instanceof Error ? first.reason : new Error("Pindai ulang gagal.");
      }
      return { ids, failed: settled.length - ids.length };
    },
    onSuccess: ({ ids, failed }) => {
      /* Keberhasilan sebagian harus jujur: OLT yang gagal dibuatkan
         job disebut jumlahnya, bukan dilaporkan sukses penuh. */
      const jobs = ids.length === 1
        ? `Pindai ulang berjalan sebagai job #${ids[0]}.`
        : `Pindai ulang berjalan sebagai job #${ids.join(", #")}.`;
      setNote({
        text: failed > 0 ? `${jobs} ${failed} OLT gagal dibuatkan job pindai.` : jobs,
        warn: failed > 0,
      });
      qc.invalidateQueries({ queryKey: ["pending"] });
    },
    onError: (e: Error) => setNote({ text: e.message, warn: true }),
  });

  const lastSeen = (pending.data ?? []).map((p) => p.last_seen_at).sort().at(-1) ?? null;
  // Pencarian menyaring daftar yang sudah dimuat penuh dari backend
  // (endpoint pending tidak berpaginasi), jadi hasilnya lengkap.
  const needle = q.trim().toLowerCase();
  const filtered = needle === "" ? (pending.data ?? [])
    : (pending.data ?? []).filter((p) =>
        /* Label tampil ikut dicari: tipe "unknown" tampil sebagai
           "Tidak terdeteksi", jadi pencarian kata itu harus cocok. */
        [p.serial_number, p.onu_type ?? "", detectedTypeLabel(p.onu_type), p.olt_name ?? ""]
          .some((v) => v.toLowerCase().includes(needle)));
  const listQuery = { ...pending, data: filtered };
  /* Navigasi stabil supaya memo baris tidak batal tiap render. */
  const goAuthorize = useCallback((oltId: number, serial: string) => {
    navigate(`/unconfigured/authorize/${oltId}/${serial}`);
  }, [navigate]);

  /* Satu tombol Pindai ulang dipakai di dua tempat (judul + emptyAction):
   * tombol judul disembunyikan saat empty state tampil supaya tombol yang
   * sama tidak muncul dua kali. Tombol selalu aktif, tidak lagi mati saat
   * filter "Semua OLT" (oltId awal ""). */
  const scanButton = (
    <Button variant="fiber" className="max-md:order-3 max-md:basis-full" onClick={() => rescan.mutate()} busy={rescan.isPending}>
      {rescan.isPending ? "Meminta pindai…" : "Pindai ulang"}
    </Button>
  );
  const isEmpty = pending.isSuccess && (pending.data ?? []).length === 0;
  /* Filter aktif (pencarian atau OLT tertentu) mengubah makna kosong:
   * antrean OLT lain bisa saja terisi, dan Pindai ulang tidak menjawab
   * pencarian yang tidak cocok. Aksi kosongnya Reset filter (pola
   * Configured), bukan Pindai ulang. */
  const filteredEmpty = needle !== "" || oltId !== "";
  const selectedOltName = oltId === "" ? null
    : (olts.data ?? []).find((o) => String(o.id) === oltId)?.name ?? null;
  /* Reset melepas tombolnya sendiri dari DOM (keadaan kosong dan
     toolbar sama-sama hilang sesudah daftar terisi lagi): fokus
     kembali ke isian cari, bukan jatuh ke body. */
  const doReset = () => {
    setQ(""); setOltId(""); setNote(null);
    requestAnimationFrame(() => focusFirstVisible('main input[type="search"]'));
  };
  const resetFilter = (
    <Button variant="fiber" onClick={doReset}>
      Reset filter
    </Button>
  );

  return (
    <>
      {/* Mobile: dua baris penuh lebar yang disengaja (pola Configured) —
          jumlah ONU kiri + waktu scan terakhir kanan sebaris, tombol Pindai
          selebar baris di bawahnya. Desktop tetap sebaris. */}
      <PageTitle title="Unconfigured" icon={<PlusCircle size={16} />} actionsClassName="max-md:basis-full">
        <div className="flex w-full flex-wrap items-center gap-2">
          {/* Hitungan judul satu bentuk dengan Configured: kapsul netral
              mono; keterangan filter tetap teks muted di sebelahnya. */}
          <TonePill tone="idle" dot={false} className="font-mono-num font-semibold">{pending.data ? `${nf.format(filtered.length)} ONU` : "— ONU"}</TonePill>
          {pending.data && selectedOltName && <span className="text-muted">di {selectedOltName}</span>}
          {pending.data && needle !== "" && <span className="text-muted">cocok dengan pencarian</span>}
          {/* Waktu pindai hanya diketahui dari baris antrean; "Antrean
              kosong" hanya sesudah data tiba, selama memuat strip supaya
              tidak terbaca antrean benar-benar kosong. */}
          <span className="ml-auto whitespace-nowrap text-muted">{lastSeen ? `Pindai terakhir ${fmtDateTime(lastSeen)}` : pending.isSuccess ? "Antrean kosong" : "—"}</span>
          {!isEmpty && scanButton}
        </div>
      </PageTitle>

      {/* Toolbar lega mengikuti prototipe: gap 12px, jarak ke tabel 20px;
          select selebar baris di mobile, 256px di desktop. */}
      <div className="mb-5 flex flex-wrap items-center gap-3">
        <span className="relative min-w-52 flex-1 sm:max-w-sm">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input type="search" value={q} onChange={(e) => setQ(e.target.value)}
                 placeholder="Cari nomor seri, tipe, atau OLT…" aria-label="Cari nomor seri, tipe, atau OLT"
                 className={`${filterInput} w-full pl-9`} />
        </span>
        <span className="inline-flex w-full flex-col gap-1 sm:w-64">
          <select value={oltId} onChange={(e) => { setOltId(e.target.value); setNote(null); }}
                  aria-label="Tampilkan per OLT" className={`${filterInput} w-full`}>
            <option value={ALL}>Semua OLT</option>
            {(olts.data ?? []).map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
          </select>
          <FilterStateNote loading={olts.isPending} error={olts.error?.message ?? null} onRetry={() => olts.refetch()} retryBusy={olts.isFetching} label="OLT" />
        </span>
        {/* Reset toolbar saat filter aktif dan hasil tidak kosong;
            saat hasil kosong reset yang sama tampil di empty state,
            tidak dobel (pola Configured). */}
        {filteredEmpty && filtered.length > 0 && (
          <Button variant="quiet" size="sm" onClick={doReset}>
            Reset filter
          </Button>
        )}
      </div>

      {note && (
        /* Kegagalan pindai (warn) adalah alert, bukan status sopan:
           pola yang sama dengan nota Authorize dan JobTrace. */
        <p role={note.warn ? "alert" : "status"} className={`mb-5 rounded-xl border px-4 py-3 text-sm font-semibold ${note.warn ? "border-warn/30 bg-warn/10 text-warn" : "border-line bg-sunken"}`}>
          {note.text}
        </p>
      )}

      {/* Kartu mobile terpaginasi 12 seperti Port PON: antrean
          pending tidak berpaginasi di server, jadi tanpa ini kartu
          mobile memuat seluruh antrean sekaligus. Kunci dari
          filter mengembalikan halaman kartu ke 1 setiap filter
          berubah; penyegaran data tanpa perubahan filter tidak
          menggeser halaman yang sedang dibaca. */}
      <TableCard
        caption="Daftar ONU belum terkonfigurasi"
        key={`${oltId}-${needle}`}
        cardPageSize={12}
        query={listQuery}
        loadingText="Memuat ONU belum terdaftar…"
        /* Waktu pindai dan keadaan antrean sudah tampil di kepala halaman,
           jadi teks kosong tidak mengulanginya. */
        empty={filteredEmpty ? "Tidak ada ONU yang cocok dengan filter ini."
          : "Tidak ada ONU baru terdeteksi."}
        emptyIcon={filteredEmpty ? <MagnifyingGlass size={22} aria-hidden /> : <PlusCircle size={22} aria-hidden />}
        emptyAction={filteredEmpty ? resetFilter : scanButton}
        /* "Tipe deteksi" dilebur ke kolom Nomor seri (Tahap 3): SN di atas,
           tipe di bawah dalam sel yang sama. */
        columns={[{ label: "OLT", className: "w-[14%]" }, { label: "PON", className: "w-[12%]" },
          { label: "Nomor seri", className: "w-[30%]" },
          { label: "Pertama terlihat", className: "w-[15%] text-right" },
          { label: "Terakhir terlihat", className: "w-[15%] text-right" },
          { label: "Aksi", className: "w-[14%] text-right" }]}
        card={(p: PendingOnu) => (
          <UnconfiguredCard key={p.id} p={p} onAuthorize={goAuthorize} />
        )}
        row={(p: PendingOnu) => (
          <UnconfiguredRow key={p.id} p={p} onAuthorize={goAuthorize} />
        )}
      />
    </>
  );
}
