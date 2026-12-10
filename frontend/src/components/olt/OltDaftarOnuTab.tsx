import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { CaretDown, ListBullets, MagnifyingGlass } from "@phosphor-icons/react";
import { useEffect, useId, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";
import { MetaItem, MobileCard, SearchField, TableCard, headLink, onuCardNameLink, onuRowLink, orDashSr, toolbarRowCenter, blockBreak, cellSubMono, mutedTextXs, strongBreak } from "../crud";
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
      {/* Judul jatuh ke serial number bila tanpa nama (onuDisplayName):
          muka kartu ini tidak menampilkan serial, jadi strip saja
          membuat kartu tanpa identitas apa pun. */}
      <Link to={`/onu/${o.id}`} className={onuCardNameLink}>
        {/* break-words seperti kartu Configured dan Graph Data: nama
            token tunggal bergaris bawah tidak punya titik patah alami
            dan terpotong menyamping tanpa ini (putaran 65). */}
        <span className={blockBreak}>{onuDisplayName(o)}</span>
      </Link>
      {/* gap-x-3 setoken baris meta bergrup lain (legenda
          History status, kepala baris TR-069): gap-2 lama
          adalah token deret tombol, membuat lingkaran status,
          kapsul Rx, dan label PON berdesakan 8px (putaran 231). */}
      <div className="mt-2 flex items-center gap-x-3">
        <StatusBadge status={onuStatusKey(o)} reason={o.last_down_reason} withLabel={false} />
        <OpticalBadge dbm={o.rx_power_dbm} status={onuStatusKey(o)} className={mutedTextXs} />
        <span className={`font-mono-num ${mutedTextXs}`}>{ponLabel(o.slot, o.port, o.onu_index)}</span>
        {/* Nama chevron menyebut tindakannya: "Detail X" bertabrakan
            dengan tautan nama di atasnya yang menavigasi ke Detail
            ONU, padahal chevron hanya membuka panel di tempat
            (pola kartu Configured). */}
        <button
          type="button"
          id={headId}
          aria-expanded={open}
          aria-controls={panelId}
          aria-label={`${open ? "Hide" : "Show"} details for ${onuDisplayName(o)}`}
          onClick={() => setOpen((v) => !v)}
          /* Umpan tekan scale 0.98 setoken pasangan chevron kartu
               Configured (putaran 194). */
            className="ml-auto flex size-11 shrink-0 items-center justify-center rounded-full text-muted transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-subtle active:bg-subtle active:scale-[0.98]"
        >
          <CaretDown size={16} aria-hidden className={`transition-transform duration-[var(--motion-hover)] ease-out motion-reduce:transition-none ${open ? "rotate-180" : ""}`} />
        </button>
      </div>
      {open && (
        /* Panel lipat setoken kartu ONU Configured (mt-4 +
           pt-4): mt-3/pt-3 lama membuat panel kartu ini
           6px lebih rapat dari kartu lipat saudaranya
           (putaran 139); pt-4 setoken bagian berborder-t
           lain mengikuti kembarannya (putaran 224). */
        <div id={panelId} role="region" aria-labelledby={headId} className="mt-4 animate-[entrance-rise_var(--motion-hover)_ease-out] border-t border-subtle pt-4 motion-reduce:animate-none">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-3">
            <MetaItem label="Serial Number" mono><span className="break-words">{o.serial_number}</span></MetaItem>
            {/* Tipe ONU kode mono seperti kartu Configured:
                sans di panel ini membuat kode tipe terbaca kata
                (putaran 149). */}
            <MetaItem label="ONU Type" mono>{orDashSr(o.onu_type, "type not read yet")}</MetaItem>
            <MetaItem label="VLAN" mono>{orDashSr(o.vlan_number, "no VLAN yet")}</MetaItem>
            {showReason && (
              /* Sebab adalah prosa, bukan angka mono: membungkus
                 seperti Tipe ONU, tidak terpotong elipsis yang di
                 sentuhan tidak punya tooltip (putaran 18). */
              <MetaItem label="Reason" className="col-span-2">{reasonLabel(o.last_down_reason)}</MetaItem>
            )}
          </dl>
        </div>
      )}
    </MobileCard>
  );
}

/** Tab Daftar ONU Detail OLT: tabel ringkas ONU di OLT ini, dipaginasi. */
export function OltDaftarOnuTab({ oltId }: { oltId: number }) {
  const navigate = useNavigate();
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
  /* Satu handler Hapus pencarian untuk toolbar dan keadaan kosong
     (putaran 123): fokus kembali ke isian karena tombolnya melepas
     dirinya sendiri. */
  const clearSearch = () => { setTerm(""); searchRef.current?.focus(); };
  const size = q.data?.size ?? 50;
  const pages = total === 0 ? 1 : Math.ceil(total / size);
  const from = total === 0 ? 0 : ((q.data?.page ?? page) - 1) * size + 1;
  const to = Math.min((q.data?.page ?? page) * size, total);
  return (
    <>
      <TabHead title="ONU List" action={
        <Link to={`/configured?olt_id=${oltId}`} className={headLink}>
          Open in Configured
        </Link>
      } />
      {/* Bilah cari berjarak 20px ke tabel (mb-5) setoken bilah
          alat Configured: mb-4 lama membuat bilah alat tab ini
          menempel lebih rapat ke tabelnya daripada bilah alat
          daftar lain (putaran 111). */}
      {/* gap-x-3 gap-y-4 setoken bilah alat membungkus lain
          (Configured, Graph Data, Users, putaran 226-230):
          gap-3 rata lama membuat tombol Hapus pencarian yang
          turun baris di mobile berjarak 12px dari isian cari,
          di bawah ritme bungkus kontrol 16px (putaran 231). */}
      <div className={toolbarRowCenter}>
        {/* SearchField bersama (putaran 101): pencarian berdiri
            sendiri tanpa filter pendamping, jadi pembungkus blok
            selebar baris di mobile dan maks 384px di desktop
            (lebar yang sama dengan pola w-96 lama). */}
        <SearchField value={term} onChange={setTerm} maxLength={200}
                     placeholder="Search ONU name or serial number…" ariaLabel="Search ONU name or serial number"
                     inputRef={searchRef}
                     wrapperClassName="relative block w-full sm:max-w-sm" />
        {/* Hapus pencarian toolbar saat pencarian aktif dan hasil
            tidak kosong, pola daftar OLT putaran 122: tanpa ini
            pencarian hanya bisa dilepas dengan menghapus teks isian
            manual, dan Hapus pencarian di keadaan kosong tidak
            terjangkau selagi hasil ada (putaran 123). */}
        {term.trim() !== "" && total > 0 && (
          <Button variant="quiet" onClick={clearSearch}>Clear search</Button>
        )}
      </div>
      {/* Kartu mobile terpaginasi 12 di dalam halaman server (50 ONU):
          tanpa ini halaman mobile setinggi 8.833px (probe putaran 71),
          pola yang sama dengan Configured dan Logs. Tabel desktop
          tetap 50 per halaman. resetKey per halaman server dan
          pencarian mengembalikan halaman kartu ke 1 supaya label
          "Menampilkan" tidak menunjuk potongan halaman server
          sebelumnya, tanpa remount tiap ketikan (putaran 125). */}
      <TableCard
        caption="ONU List"
        resetKey={`${page}-${debouncedTerm}`}
        cardPageSize={12}
        query={rows}
        /* Identitas dua baris (nama + serial number) dalam tautan
           min-h-11 (44px) membuat pitch baris 71px (44 +
           bantalan td 26 + garis 1px): bar tall lama 8px
           lebih pendek per baris (putaran 151, 156). */
        skeletonRowClass="h-[67px]"
        /* Kartu mobile tertutup: bantalan 42 + nama 44 +
           baris status berchevron 52 = 138px (putaran 119). */
        cardSkeletonHeight={138}
        /* "Serial" dilebur ke kolom Pelanggan (Tahap 3): nama di atas, SN
           mono-num di bawah dalam sel yang sama. Lebar kolom dijumlahkan
           100 persen dan Rx rata kanan seperti kolom angka lain, supaya
           tabel tidak renggang di tengah. */
        columns={[
          /* Pelanggan 34% dan PON 10%: nama + SN jarang melewati
             300px dan label PON pendek, kolom lebar lama (38/14)
             menyisakan ruang kosong besar di tengah tabel
             (tangkapan pemilik 2026-12-08). Status rata kiri,
             bukan tengah: kapsul + teks sebab adalah satu unit,
             rata tengah membuat tepi kiri kapsul berpindah tiap
             baris mengikuti panjang sebabnya. Rx tetap rata
             kanan sebagai kolom angka. */
          { label: "Customer", className: "w-[34%]" }, { label: "PON", className: "w-[10%]" },
          { label: "Status", className: "w-[34%]" }, { label: "Rx", className: "w-[22%] text-right" },
        ]}
        card={(o) => <DaftarOnuCard key={o.id} o={o} />}
        empty={term.trim() !== "" ? "No ONUs match the search." : "No ONUs registered on this OLT yet."}
        emptyIcon={term.trim() !== "" ? <MagnifyingGlass size={22} aria-hidden /> : <ListBullets size={22} aria-hidden />}
        emptyAction={term.trim() !== "" ? (
          /* Aksi tunggal keadaan kosong fiber ukuran md seperti
              halaman Settings lain: sm secondary dan tautan teks
              lama tenggelam di tengah kartu kosong (putaran 113).
              Buka di Configured tetap tombol yang sama dengan aksi
              judul tab (DESIGN 12.7). */
          <Button variant="fiber" onClick={clearSearch}>Clear search</Button>
        ) : (
          <Button variant="fiber" onClick={() => navigate(`/configured?olt_id=${oltId}`)}>
            Open in Configured
          </Button>
        )}
        loadingText="Loading ONUs…"
        row={(o) => (
          <tr key={o.id} data-kb-row>
            {/* Identitas berpasangan (dokumen §5.3, Tahap 3): nama pelanggan
                semibold (tautan ke detail, sama seperti kartu mobile) di
                atas, SN mono-num muted di bawah. */}
            <td>
              {/* Nama + serial number satu tautan setinggi 44px: di tablet
                  (1024px, tabel desktop tampil) baris teks nama saja
                  hanya 18px, terlalu kecil untuk sentuh (probe 0810). */}
              <Link to={`/onu/${o.id}`}
                    className={onuRowLink}>
                {/* Membungkus utuh seperti nama di Configured
                    (putaran 212): clamp dua baris + title lama
                    menyembunyikan ekor nama sangat panjang dari
                    sentuh dan keyboard (putaran 213). */}
                <span className={`block text-sm ${strongBreak} text-brand-text transition-colors duration-[var(--motion-hover)] ease-out motion-reduce:transition-none group-hover:underline`}>
                  {onuDisplayName(o)}
                </span>
                <span className={cellSubMono}>{o.serial_number}</span>
              </Link>
            </td>
            <td className="font-mono-num">{ponLabel(o.slot, o.port, o.onu_index)}</td>
            {/* Rata kiri setoken kepala kolomnya: tepi kapsul
                sejajar tiap baris, sebab mengikuti kapsul. */}
            <td><StatusBadge status={onuStatusKey(o)} reason={o.last_down_reason} withLabel /></td>
            <td className="text-right"><OpticalBadge dbm={o.rx_power_dbm} status={onuStatusKey(o)} /></td>
          </tr>
        )}
      />
      {/* Footer hanya sesudah data tiba (selama memuat total 0 terbaca
          sebagai OLT kosong) dan pager hanya bila halamannya lebih dari
          satu, sama seperti tab daftar lain. */}
      {q.data && (
        <PageFooter from={from} to={to} total={total} unit="ONU">
          {pages > 1 && <Pagination page={page} pages={pages} onPage={(p) => setPage(p)} label="ONU List pagination" />}
        </PageFooter>
      )}
    </>
  );
}
