import { useQuery } from "@tanstack/react-query";
import { CaretDown, ListBullets, MagnifyingGlass } from "@phosphor-icons/react";
import { useEffect, useId, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { MetaItem, MobileCard, SearchField, TableCard, headLink, onuCardNameLink, onuRowLink, orDashSr, toolbarRowCenter, blockBreak, cellSubMono, mutedTextXs, strongBreak } from "../crud";
import { kindIs, onuDisplayName, onuPickLabel, onuStatusIs, onuStatusKey, reasonLabel, statusAccent, ponLabel } from "../data";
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
  const showReason = !onuStatusIs(o.status, "online") && o.last_down_reason && !kindIs(o.last_down_reason, o.status);
  return (
    <MobileCard className={statusAccent(onuStatusKey(o))}>
      {/* Nama adalah jalan utama ke Detail ONU: target sentuh 44px,
          bukan baris teks 21px (probe tangkapan 0200). */}
      {/* Judul jatuh ke serial number bila tanpa nama (onuDisplayName):
          muka kartu ini tidak menampilkan serial, jadi strip saja
          membuat kartu tanpa identitas apa pun. */}
      {/* Tautan nama berkualifikasi serial seperti kartu
          Configured: muka kartu ini tidak menampilkan serial,
          jadi nama senama tidak terbedakan bagi pembaca layar
          (putaran 329). */}
      <Link to={`/onu/${o.id}`} aria-label={`${onuPickLabel(o)}: ONU details`} className={onuCardNameLink}>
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
          aria-label={`${open ? "Hide" : "Show"} details for ${onuPickLabel(o)}`}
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
  /* Pencarian/halaman di alamat {oq, opage} (putaran 283):
     membuka Detail ONU lalu kembali tidak membuang
     konteks daftar ini. */
  const [params, setParams] = useSearchParams();
  const oqParam = [...(params.get("oq") ?? "")].filter((c) => !/[\u0000-\u001f\u007f]/.test(c)).slice(0, 200).join("");
  const rawOpage = Number(params.get("opage"));
  const page = Number.isFinite(rawOpage) && rawOpage >= 1 ? Math.min(10000, Math.floor(rawOpage)) : 1;
  /* Sub-halaman kartu mobile ikut alamat {ocpage}
     (putaran 285): halaman desktop bertahan di URL sejak
     283 tetapi potongan kartu 12 reset ke 1 sesudah
     refresh/kembali. Pencarian/halaman server berubah
     meresetnya ke 1. */
  const rawOcpage = Number(params.get("ocpage"));
  const cardPage = Number.isFinite(rawOcpage) && rawOcpage >= 1 ? Math.min(10000, Math.floor(rawOcpage)) : 1;
  const writeParams = (q: string, pg: number, cp = 1) => {
    /* Konteks tab lain bertahan (putaran 289): membangun dari
       params kini, pola setCardPageOf PON; bentuk lama dari
       nol membuang kunci VLAN/PON yang dijanjikan F287-19. */
    const p = new URLSearchParams(params);
    p.set("tab", "ONU List");
    if (q !== "") p.set("oq", q); else p.delete("oq");
    if (pg > 1) p.set("opage", String(pg)); else p.delete("opage");
    if (cp > 1) p.set("ocpage", String(cp)); else p.delete("ocpage");
    setParams(p, { replace: true });
  };
  const setPage = (v: number) => writeParams(oqParam, v);
  const [term, setTerm] = useState(oqParam);
  /* Isian pencarian mengikuti alamat saat konteks dipulihkan
     (putaran 287, pola tab VLAN): Back/forward atau tautan
     ber-oq tidak lagi menampilkan isian lama di atas hasil
     pencarian alamat. */
  useEffect(() => { setTerm(oqParam); }, [oqParam]);
  const searchRef = useRef<HTMLInputElement>(null);
  // Debounce 300 ms yang sama dengan Configured: tanpa ini tiap
  // ketikan menembak pencarian delapan kolom ILIKE (E-09 putaran 40).
  /* Istilah awal tertrim seperti hasil debounce-nya: oq
     hanya-spasi dari alamat lama memulai query dan vonis
     kosong dengan istilah mentah selagi jendela debounce
     pertama berjalan (putaran 309, pola F307-1). */
  const [debouncedTerm, setDebouncedTerm] = useState(oqParam.trim());
  useEffect(() => {
    const t = setTimeout(() => setDebouncedTerm(term.trim()), 300);
    return () => clearTimeout(t);
  }, [term]);
  useEffect(() => {
    if (debouncedTerm === oqParam) return;
    writeParams(debouncedTerm, 1);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [debouncedTerm]);
  const q = useQuery({
    queryKey: ["onus", { olt_id: oltId, page, q: debouncedTerm }],
    queryFn: () => api<Page<OnuRow>>(`/api/onus${qs({ olt_id: oltId, page, size: 50, q: debouncedTerm })}`),
    /* Data placeholder hanya dari OLT yang sama: baris OLT
       sebelumnya lama tampil di bawah kepala OLT baru
       selagi fetch berjalan (putaran 285). */
    placeholderData: (prev, prevQuery) =>
      (prevQuery?.queryKey[1] as { olt_id?: number } | undefined)?.olt_id === oltId ? prev : undefined,
    /* Daftar menyegar semenit seperti Configured (putaran
       299): status dan Rx daftar ini lama membeku sejak tab
       dibuka sementara daftar ONU yang sama di Configured
       menyegar 60 detik. */
    refetchInterval: 60_000,
  });
  const rows = { ...q, data: q.data?.items };
  const total = q.data?.total ?? 0;
  /* Halaman di luar jangkauan sesudah total menyusut
     (ONU terhapus, sinkron berubah) kembali ke halaman
     terakhir yang ada, pola Configured dan Logs: tanpa
     ini tabel kosong mengaku OLT tanpa ONU dan kaki
     halaman menyebut rentang di luar total
     (putaran 281). */
  const pagesClamp = total === 0 ? 1 : Math.ceil(total / (q.data?.size ?? 50));
  useEffect(() => {
    if (q.data && page > pagesClamp) setPage(pagesClamp);
  }, [q.data, page, pagesClamp]);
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
                     placeholder="Search name, serial, address…" ariaLabel="Search name, serial, address…: Search ONUs by customer or ONU name, serial number, customer ID, MAC address, address, PPPoE username, or external ID"
                     inputRef={searchRef}
                     wrapperClassName="relative block w-full sm:max-w-sm" />
        {/* Hapus pencarian toolbar saat pencarian aktif dan hasil
            tidak kosong, pola daftar OLT putaran 122: tanpa ini
            pencarian hanya bisa dilepas dengan menghapus teks isian
            manual, dan Hapus pencarian di keadaan kosong tidak
            terjangkau selagi hasil ada (putaran 123). */}
        {/* Syarat tampil dinilai dari debouncedTerm yang
            dijawab server seperti vonis kosong di bawahnya,
            bukan ketikan mentah term: teks yang baru
            dikosongkan lama menghilangkan tombol ini selagi
            saringan lama masih aktif dan hasilnya tampil,
            dan ketikan baru memunculkannya sebelum saringan
            itu dijawab (putaran 309, pola toolbar putaran
            308). */}
        {/* Selagi muat awal atau placeholder kosong berjalan
            Clear ikut tampil (putaran 582, pola Configured
            581): di mobile tombol ini membungkus ke baris
            sendiri di bawah isian cari setinggi 44px plus
            celah 16px, jadi kemunculannya sesudah data tiba
            menggeser isi tab turun 60px (terukur live oq=a
            390px: isian y899 tanpa Clear selagi skeleton,
            Clear x20 y959 sesudah tiba); galat muat awal
            tersaring juga memegang Clear toolbar karena aksi
            galatnya hanya Try Again. Hasil kosong yang sudah
            tiba tetap hanya Clear empty state. */}
        {debouncedTerm !== "" && (total > 0 || q.isPending
          || (q.isPlaceholderData && !q.isError && total === 0)
          || (q.isError && !q.data)) && (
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
        cardPage={cardPage}
        onCardPageChange={(cp) => writeParams(oqParam, page, cp)}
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
        /* Vonis kosong dinilai dari kata kunci yang benar-benar
           dijawab data (debouncedTerm), bukan ketikan mentah:
           selagi debounce 300 ms berjalan sesudah pencarian
           dikosongkan, data kosong hasil pencarian lama lama
           mengaku "No ONUs registered on this OLT yet" padahal
           saringannya masih aktif di server (putaran 307,
           kelas vonis subset putaran 296-306). */
        empty={debouncedTerm !== "" ? "No ONUs match the search." : "No ONUs registered on this OLT yet."}
        emptyIcon={debouncedTerm !== "" ? <MagnifyingGlass size={22} aria-hidden /> : <ListBullets size={22} aria-hidden />}
        emptyAction={debouncedTerm !== "" ? (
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
        /* Selagi halaman/pencarian baru dimuat baris dan
           hitungan ini milik placeholder (from/to memakai
           q.data.page lama): footer meredup ber-aria-busy
           seperti tabelnya (putaran 319, pola F318-4),
           bukan mengaku hasil saringan baru. */
        <PageFooter from={from} to={to} total={total} unit="ONU" busy={q.isPlaceholderData}>
          {pages > 1 && <Pagination page={page} pages={pages} onPage={(p) => setPage(p)} label="ONU List pagination" />}
        </PageFooter>
      )}
    </>
  );
}
