import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { CaretDown, ListBullets, MagnifyingGlass } from "@phosphor-icons/react";
import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router";
import { MetaItem, MobileCard, TableCard, filterInput, orDash } from "../crud";
import { onuDisplayName, onuStatusKey, reasonLabel, statusAccent, ponLabel } from "../data";
import { OpticalBadge } from "../ui/OpticalBadge";
import { StatusBadge } from "../ui/StatusBadge";
import { PageFooter, Pagination } from "../ui/Pagination";
import { Button } from "../ui/button";
import { api, qs, type OnuRow, type Page } from "../../lib/api";
import { TabHead } from "./TabHead";

/** Kartu mobile Daftar ONU: pola simpel yang sama dengan kartu Configured
 *  (perintah pemilik 2026-12-01) — muka kartu hanya nama, logo status,
 *  Rx, dan PON; serial + sebab masuk dropdown chevron. Komponen tersendiri
 *  (bukan arrow inline) supaya state buka/tutup sah sebagai hook. */
function DaftarOnuCard({ o }: { o: OnuRow }) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const headId = useId();
  const showReason = o.status !== "online" && o.last_down_reason && o.last_down_reason !== o.status;
  return (
    <MobileCard className={statusAccent(onuStatusKey(o))}>
      {/* Nama adalah jalan utama ke Detail ONU: target sentuh 44px,
          bukan baris teks 21px (probe tangkapan 0200). */}
      {/* Judul jatuh ke nomor seri bila tanpa nama (onuDisplayName):
          muka kartu ini tidak menampilkan serial, jadi strip saja
          membuat kartu tanpa identitas apa pun. */}
      <Link to={`/onu/${o.id}`} title={onuDisplayName(o)} className="flex min-h-11 items-center text-[15px] font-semibold leading-snug text-brand-text hover:underline">
        {/* break-words seperti kartu Configured dan Graph Data: nama
            token tunggal bergaris bawah tidak punya titik patah alami
            dan terpotong menyamping tanpa ini (putaran 65). */}
        <span className="line-clamp-2 break-words">{onuDisplayName(o)}</span>
      </Link>
      <div className="mt-2 flex items-center gap-2">
        <StatusBadge status={onuStatusKey(o)} reason={o.last_down_reason} withLabel={false} />
        <OpticalBadge dbm={o.rx_power_dbm} status={onuStatusKey(o)} className="text-xs text-muted" />
        <span className="font-mono-num text-xs text-muted">{ponLabel(o.slot, o.port, o.onu_index)}</span>
        {/* Nama chevron menyebut tindakannya: "Detail X" bertabrakan
            dengan tautan nama di atasnya yang menavigasi ke Detail
            ONU, padahal chevron hanya membuka panel di tempat
            (pola kartu Configured). */}
        <button
          type="button"
          id={headId}
          aria-expanded={open}
          aria-controls={panelId}
          aria-label={`${open ? "Sembunyikan" : "Tampilkan"} detail ${onuDisplayName(o)}`}
          onClick={() => setOpen((v) => !v)}
          className="ml-auto flex size-11 shrink-0 items-center justify-center rounded-full text-muted transition duration-150 ease-out motion-reduce:transition-none hover:bg-subtle active:bg-subtle"
        >
          <CaretDown size={16} aria-hidden className={`transition-transform duration-150 ease-out motion-reduce:transition-none ${open ? "rotate-180" : ""}`} />
        </button>
      </div>
      {open && (
        <div id={panelId} role="region" aria-labelledby={headId} className="mt-3 animate-[entrance-rise_150ms_ease-out] border-t border-subtle pt-3 motion-reduce:animate-none">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-3">
            <MetaItem label="Nomor seri" mono><span className="break-all">{o.serial_number}</span></MetaItem>
            <MetaItem label="Tipe ONU">{orDash(o.onu_type)}</MetaItem>
            <MetaItem label="VLAN" mono>{orDash(o.vlan_number)}</MetaItem>
            {showReason && (
              /* Sebab adalah prosa, bukan angka mono: membungkus
                 seperti Tipe ONU, tidak terpotong elipsis yang di
                 sentuhan tidak punya tooltip (putaran 18). */
              <MetaItem label="Sebab" className="col-span-2">{reasonLabel(o.last_down_reason)}</MetaItem>
            )}
          </dl>
        </div>
      )}
    </MobileCard>
  );
}

/** Tab Daftar ONU Detail OLT: tabel ringkas ONU di OLT ini, dipaginasi. */
export function OltDaftarOnuTab({ oltId }: { oltId: number }) {
  // Sebelumnya size=200 tanpa page dan tanpa label total: OLT dengan >200 ONU
  // diam-diam terpotong. Sekarang paginasi penuh (page/total dari endpoint)
  // dengan ukuran 50 per halaman — halaman lain tetap bisa dibuka.
  const [page, setPage] = useState(1);
  // Pencarian nama/SN memakai parameter q endpoint yang sama dengan
  // Configured; halaman kembali ke 1 setiap pencarian berubah.
  const [term, setTerm] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);
  // Debounce 300 ms yang sama dengan Configured: tanpa ini tiap
  // ketikan menembak pencarian delapan kolom ILIKE (E-09 putaran 40).
  const [debouncedTerm, setDebouncedTerm] = useState("");
  useEffect(() => {
    const t = setTimeout(() => setDebouncedTerm(term.trim()), 300);
    return () => clearTimeout(t);
  }, [term]);
  useEffect(() => { setPage(1); }, [debouncedTerm]);
  const q = useQuery({
    queryKey: ["onus", { olt_id: oltId, page, q: debouncedTerm }],
    queryFn: () => api<Page<OnuRow>>(`/api/onus${qs({ olt_id: oltId, page, size: 50, q: debouncedTerm })}`),
    placeholderData: keepPreviousData,
  });
  const rows = { ...q, data: q.data?.items };
  const total = q.data?.total ?? 0;
  const size = q.data?.size ?? 50;
  const pages = total === 0 ? 1 : Math.ceil(total / size);
  const from = total === 0 ? 0 : ((q.data?.page ?? page) - 1) * size + 1;
  const to = Math.min((q.data?.page ?? page) * size, total);
  return (
    <>
      <TabHead title="Daftar ONU" action={
        <Link to={`/configured?olt_id=${oltId}`} className="inline-flex min-h-11 items-center text-sm text-brand-text hover:underline">
          Buka di Configured
        </Link>
      } />
      <div className="mb-4">
        {/* Pencarian berdiri sendiri tanpa filter pendamping di baris
            ini, jadi lebih lebar dari pola w-72 halaman settings yang
            berbagi baris dengan select: placeholder panjangnya muat
            dan kotaknya tidak terlihat hilang di desktop. */}
        <span className="relative block w-full sm:w-96">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input ref={searchRef} type="search" value={term} onChange={(e) => setTerm(e.target.value)}
                 placeholder="Cari nama atau nomor seri ONU…" aria-label="Cari nama atau nomor seri ONU"
                 className={`${filterInput} w-full pl-9`} />
        </span>
      </div>
      {/* Kartu mobile terpaginasi 12 di dalam halaman server (50 ONU):
          tanpa ini halaman mobile setinggi 8.833px (probe putaran 71),
          pola yang sama dengan Configured dan Logs. Tabel desktop
          tetap 50 per halaman. Kunci per halaman server dan pencarian
          mengembalikan halaman kartu ke 1 supaya label "Menampilkan"
          tidak menunjuk potongan halaman server sebelumnya. */}
      <TableCard
        caption="Daftar ONU"
        key={`${page}-${debouncedTerm}`}
        cardPageSize={12}
        query={rows}
        /* "Serial" dilebur ke kolom Pelanggan (Tahap 3): nama di atas, SN
           mono-num di bawah dalam sel yang sama. Lebar kolom dijumlahkan
           100 persen dan Rx rata kanan seperti kolom angka lain, supaya
           tabel tidak renggang di tengah. */
        columns={[
          /* Pelanggan 38% (bukan 48%): nama + SN jarang melewati
             300px, kolom 48% menyisakan ruang kosong besar sebelum
             PON di desktop lebar (tangkapan putaran 41). Ruangnya
             dibagi ke Status dan Rx. */
          { label: "Pelanggan", className: "w-[38%]" }, { label: "PON", className: "w-[14%]" },
          { label: "Status", className: "w-[24%] text-center" }, { label: "Rx", className: "w-[24%] text-right" },
        ]}
        card={(o) => <DaftarOnuCard key={o.id} o={o} />}
        empty={term.trim() !== "" ? "Tidak ada ONU yang cocok dengan pencarian." : "Belum ada ONU terdaftar di OLT ini."}
        emptyIcon={term.trim() !== "" ? <MagnifyingGlass size={22} aria-hidden /> : <ListBullets size={22} aria-hidden />}
        emptyAction={term.trim() !== "" ? (
          <Button size="sm" onClick={() => { setTerm(""); searchRef.current?.focus(); }}>Hapus pencarian</Button>
        ) : (
          <Link to={`/configured?olt_id=${oltId}`} className="inline-flex min-h-11 items-center text-brand-text hover:underline">
            Buka di Configured
          </Link>
        )}
        loadingText="Memuat ONU…"
        row={(o) => (
          <tr key={o.id} data-kb-row>
            {/* Identitas berpasangan (dokumen §5.3, Tahap 3): nama pelanggan
                semibold (tautan ke detail, sama seperti kartu mobile) di
                atas, SN mono-num muted di bawah. */}
            <td>
              {/* Nama + nomor seri satu tautan setinggi 44px: di tablet
                  (1024px, tabel desktop tampil) baris teks nama saja
                  hanya 18px, terlalu kecil untuk sentuh (probe 0810). */}
              <Link to={`/onu/${o.id}`} title={onuDisplayName(o)}
                    className="group flex min-h-11 flex-col justify-center">
                {/* Membungkus dua baris seperti nama di Configured,
                    bukan elipsis satu baris: nama pelanggan terbaca
                    utuh tanpa hover (putaran 65). */}
                <span className="block text-sm font-semibold break-words text-brand-text group-hover:underline line-clamp-2">
                  {onuDisplayName(o)}
                </span>
                <span className="block font-mono-num text-xs text-muted">{o.serial_number}</span>
              </Link>
            </td>
            <td className="font-mono-num">{ponLabel(o.slot, o.port, o.onu_index)}</td>
            <td className="text-center"><StatusBadge status={onuStatusKey(o)} reason={o.last_down_reason} withLabel /></td>
            <td className="text-right"><OpticalBadge dbm={o.rx_power_dbm} status={onuStatusKey(o)} /></td>
          </tr>
        )}
      />
      {/* Footer hanya sesudah data tiba (selama memuat total 0 terbaca
          sebagai OLT kosong) dan pager hanya bila halamannya lebih dari
          satu, sama seperti tab daftar lain. */}
      {q.data && (
        <PageFooter from={from} to={to} total={total} unit="ONU">
          {pages > 1 && <Pagination page={page} pages={pages} onPage={(p) => setPage(p)} label="Paginasi Daftar ONU" />}
        </PageFooter>
      )}
    </>
  );
}
