import { PlugsConnected } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { MetaSegments, MobileCard, MobileCardHead, TableCard, cardActions, cellSub, dashSr, orDashSr, blockBreak, monoBreak, monoRight, mutedTextXs, unitMuted } from "../crud";
import { mbpsParts, pluralUnit, kindIs } from "../data";
import { Button } from "../ui/button";
import { TonePill } from "../ui/StatusBadge";
import type { OltInterface } from "../../lib/api";

/** Bentuk query yang dipakai TableCard (dipakai ulang dari hasil useQuery). */
export type UplinkQuery = {
  isPending: boolean; isError: boolean; error: Error | null;
  data?: OltInterface[]; refetch: () => void;
};

/** Chip status tautan uplink tiga keadaan jujur (pola port PON): "up"
 *  Aktif, "down" Tidak aktif, nilai lain/kosong Belum diketahui. Token
 *  device di luar up/down tidak boleh tampil sebagai port mati. */
function LinkChip({ link }: { link: string | null }) {
  if (link === "up") return <TonePill tone="up">Active</TonePill>;
  if (link === "down") return <TonePill tone="down">Inactive</TonePill>;
  return <TonePill tone="idle">Unknown</TonePill>;
}

/** Label Indonesia nilai mentah device (media/admin/duplex/nego):
 *  teks device seperti "Admin activate" tidak tampil apa adanya.
 *  String kosong/spasi saja dari parser device adalah belum
 *  terbaca yang sama dengan null (keluarga blankValue putaran
 *  395): label lama mengembalikannya apa adanya sehingga sel
 *  media/mode/duplex/nego/speed tampil kosong polos tanpa
 *  strip, dan baris kartu mobile ikut tampil berlabel tanpa
 *  nilai (putaran 400). */
const blank = (v: string | null): v is null | "" => v === null || v.trim() === "";
const mediaLabel = (v: string | null) =>
  blank(v) ? "—" : v!.toLowerCase().includes("optic") ? "Optical" : v!.toLowerCase().includes("electric") ? "Electrical" : v!;
const adminLabel = (v: string | null) => {
  if (blank(v)) return "—";
  const s = v!.toLowerCase();
  if (s.includes("deactivate") || s.includes("disable")) return "admin disabled";
  if (s.includes("activate") || s.includes("enable")) return "admin enabled";
  return v;
};
const duplexLabel = (v: string | null) =>
  blank(v) ? "—" : v!.toLowerCase().includes("full") ? "full duplex" : v!.toLowerCase().includes("half") ? "half duplex" : v!.toLowerCase().includes("auto") ? "auto duplex" : v!;
const negoLabel = (v: string | null) =>
  blank(v) ? "—" : v!.toLowerCase().includes("enable") ? "Enabled" : v!.toLowerCase().includes("disable") ? "Disabled" : v!;
/** Negosiasi otomatis sebagai kapsul yang sama bahasanya dengan Link. */
function NegoCell({ v }: { v: string | null }) {
  /* Belum terbaca tampil strip redup bersalinan sr-only
     seperti sel kosong lain di tabel ini (putaran 213):
     strip tinta negoLabel terbaca seperti nilai negosiasi
     terukur (putaran 159). */
  if (blank(v)) return dashSr("negotiation not read yet");
  const label = negoLabel(v);
  if (label === "Enabled") return <TonePill tone="up">Enabled</TonePill>;
  if (label === "Disabled") return <TonePill tone="idle">Disabled</TonePill>;
  /* Label device tak dikenal adalah token mentah: mono
     seperti token device lain di tabel ini (putaran 253). */
  return <span className={monoBreak}>{label}</span>;
}
const modeLabel = (v: string | null) => {
  if (blank(v)) return "—";
  const s = v!.toLowerCase();
  if (s.includes("trunk")) return "Trunk";
  if (s.includes("hybrid")) return "Hybrid";
  if (s.includes("access")) return "Access";
  return v;
};
/* Satu bahasa satuan speed kolom ini: 10000 tampil 10 Gbps,
   2500 tampil 2,5 Gbps, di bawah 1000 tetap Mbps. Speed
   konfigurasi dan speed terukur memakai pemformat yang sama
   (putaran 209): bentuk lama mencetak konfigurasi 10000 sebagai
   "10000 Mbps" di kolom yang sama dengan terukur "10 Gbps",
   sehingga dua port 10G terbaca beda bahasa satuan. */
/* mbpsParts bersama dari data.tsx (putaran 287). */

/* Speed tampil: angka mono-num, satuan sans 11px redup
   setoken SpeedValue Speed Profile dan satuan OpticalBadge
   (putaran 162), token device mono-num, kata "Otomatis" sans
   seperti kata mode/dupleks di sel sebelahnya. Bentuk lama
   membungkus seluruh label mono-num sehingga kata Otomatis tampil
   mono di antara kata sans (tangkapan putaran 161) dan satuan
   Mbps ikut mono (putaran 163). */
function SpeedValue({ v }: { v: string | null }) {
  if (blank(v)) return dashSr("speed not read yet");
  if (/^\d+$/.test(v)) {
    const { label, unit } = mbpsParts(Number(v));
    return <span className="whitespace-nowrap"><span className="font-mono-num">{label}</span> <span className={unitMuted}>{unit}</span></span>;
  }
  if (v.toLowerCase().includes("auto")) return <>Auto</>;
  return <span className="font-mono-num">{v}</span>;
}

/** Speed terukur port yang tautannya up (ifHighSpeed), satuan
 *  dari mbpsParts bersama SpeedValue. */
function ActualSpeedValue({ mbps }: { mbps: number }) {
  /* Terukur tak hingga/negatif bukan bacaan (keluarga putaran
     396-397): mbpsParts lama mencetak "NaN Mbps". */
  if (!Number.isFinite(mbps) || mbps < 0) return dashSr("speed not read yet");
  const { label, unit } = mbpsParts(mbps);
  return (
    <span className="whitespace-nowrap" title="Measured speed from the device">
      <span className="font-mono-num">{label}</span>{" "}
      <span className={unitMuted}>{unit}</span>
      {/* Pembeda terukur vs konfigurasi ikut terbaca pembaca
          layar (putaran 207): tanpa ini angka terukur dan angka
          konfigurasi terbaca sama persis di kolom yang sama. */}
      <span className="sr-only"> (measured from the device)</span>
    </span>
  );
}

/** Label LACP: mode anggota (active/passive/on) dan mode grup
 *  (802.3ad/static) dalam satu bahasa. Nilai dinilai hasil trim
 *  (putaran 661): kosong/spasi-saja kembali null supaya fallback
 *  ?? "LACP" pemanggil terpicu, bukan segmen kosong polos, dan
 *  nilai bertepi spasi seperti " LACP "/" on " mencapai label
 *  kanoniknya; nilai asing tampil apa adanya hasil trim. */
const lacpModeLabel = (v: string | null) => {
  const clean = v?.trim();
  if (!clean) return null;
  const s = clean.toLowerCase();
  if (s.includes("802.3ad") || s === "lacp") return "LACP";
  if (s.includes("active")) return "LACP active";
  if (s.includes("passive")) return "LACP passive";
  if (s.includes("static") || s === "on") return "Static";
  return clean;
};

/** Daftar VLAN device ("100,200,300") per VLAN utuh: koma
 *  menempel pada VLAN sebelumnya dan spasi pemisah berada DI
 *  LUAR segmen nowrap sebagai teks biasa, jadi baris bisa
 *  membungkus antar-VLAN tanpa mematah nomor di tengah.
 *  Spasi di dalam segmen nowrap (bentuk lama) tidak memberi
 *  titik patah antar-segmen, sehingga daftar panjang meluber
 *  keluar sel ke kolom sebelahnya (tangkapan pemilik
 *  2026-12-08: 22 VLAN WNG menembus kolom Speed). */
function VlanListText({ vlans }: { vlans: string }) {
  const parts = vlans.split(",").map((v) => v.trim()).filter(Boolean);
  return (
    <span className="font-mono-num">
      {parts.map((v, i) => (
        <span key={`${v}-${i}`}>
          <span className="whitespace-nowrap">{v}{i < parts.length - 1 ? "," : ""}</span>
          {i < parts.length - 1 ? " " : ""}
        </span>
      ))}
    </span>
  );
}

/** Tabel port uplink (tab Interfaces Detail OLT). Dibaca live dari OLT,
 *  jadi query-nya dilempar dari tab, bukan dibuat di sini. */
export function OltUplinkTable({ query, onEdit, onReread, rereading = false, editingName = null }: {
  query: UplinkQuery; onEdit: (p: OltInterface) => void; editingName?: string | null;
  /** Aksi keadaan kosong: port hanya terbaca lewat Baca ulang
      kepala tab, jadi tombolnya ikut tampil di keadaan kosong. */
  onReread?: () => void; rereading?: boolean;
}) {
  return (
    <TableCard
      caption="Uplink port list"
      query={query}
      /* Sel berpasangan dua baris (port+media, speed+
         dupleks) dan tombol Ubah sm yang selalu tampil
         membuat pitch barisnya setinggi baris dua baris;
         skeleton tall mencerminkan pitch itu (putaran 117).
         Subbaris mt-0.5 (putaran 179) terserap pitch tombol
         40px, jadi bar skeleton tidak berubah. */
      skeletonRowClass="h-[63px]"
      skeletonHeadClass="h-[59px] 2xl:h-[43px]"
      /* Kartu mobile: bantalan 42 + judul 22 + grid meta sembilan
         butir lima baris 216 (mt-2 + 5×32 + 4×12) + catatan
         port tak bertautan 24 + tombol Ubah penuh 60 (blok
         aksi mt-4 putaran 170) = 364px.
         Port uplink mayoritas tidak bertautan, jadi kartu
         tipikalnya membawa catatan itu; 292px lama hanya pas
         untuk port bertautan dan membuat daftar port mati
         tumbuh 24px per kartu saat data tiba (putaran 159). */
      cardSkeletonHeight={364}
      /* Media dan Admin dilebur ke subteks sel Port, Duplex ke Speed
         (prototipe putaran 12): kolom Aksi muat utuh, lebar kolom tetap. */
      /* Lebar dihitung dari kata terpanjang kepala 11px
         uppercase + bantalan sel 28px pada tabel 944px di
         lg (isi maks 1440, bantalan halaman 64 + frame 16):
         DESCRIPTION butuh ±101px, NEGOTIATION ±107px,
         ACTIONS ±78px, nama port mono 11 karakter ±120px.
         Deskripsi 9% lama (85px) membuat kepalanya meluber
         menimpa PVID di lg; kini Port 13%, Description 12%,
         Auto negotiation 12%, Actions 9%, ruangnya dari
         Mode and VLAN 20% menjadi 16% yang isinya daftar
         VLAN membungkus (putaran 247). */
      columns={[
        { label: "Port", className: "w-[13%]" },
        /* Description membungkus utuh: teks device dua-tiga
           baris tanpa elipsis. */
        { label: "Description", className: "w-[12%]" },
        { label: "PVID", className: "w-[6%] text-right" },
        /* Mode and VLAN: daftar VLAN utuh (puluhan nomor)
           membungkus di sini, bukan meluber ke kolom
           sebelahnya (tangkapan pemilik 2026-12-08). */
        { label: "Mode and VLAN", className: "w-[16%]" },
        { label: "MTU", className: "w-[6%] text-right" },
        /* Kolom pill rata tengah setoken kolom status tabel
           Detail OLT lain. Link 14% sejak putaran 249: pill
           Inggris terpanjangnya Inactive (±98px termasuk
           bantalan sel) muat di 132px lg, dan 2%nya mendanai
           kepala PVID/MTU 5% lama (47px) yang lebih sempit
           dari kata kepalanya sendiri (±54/±50px) sehingga
           meluber ke kepala tetangga di lg. */
        { label: "Auto-negotiation", className: "w-[12%] text-center" },
        { label: "Speed", className: "w-[12%] text-right" },
        { label: "Link", className: "w-[14%] text-center" },
        /* Aksi 9%: tombol Ubah butuh sekitar 60px. */
        { label: "Actions", className: "w-[9%] text-right" },
      ]}
      card={(p) => {
        /* Baris bernilai kosong dilewati seluruhnya (bukan hanya
           Deskripsi dan Mode): enam baris strip berulang di semua
           kartu hanya menambah keramaian (pola kartu splitter).
           Port tidak aktif tetap menampilkan data konfigurasinya
           yang terbaca seperti tabel desktop. Bila tidak ada satu
           pun yang terbaca, satu kalimat jujur menggantikannya. */
        const rows: [string, ReactNode][] = [
          ...(!blank(p.media) ? [["Media", mediaLabel(p.media)] as [string, ReactNode]] : []),
          ...(p.pvid !== null ? [["PVID", <span className="font-mono-num">{p.pvid}</span>] as [string, ReactNode]] : []),
          ...(p.mtu !== null ? [["MTU", <span className="font-mono-num">{p.mtu}</span>] as [string, ReactNode]] : []),
          ...(!blank(p.speed) || p.actual_speed_mbps !== null ? [[
            "Speed",
            p.link === "up" && p.actual_speed_mbps !== null
              ? <ActualSpeedValue mbps={p.actual_speed_mbps} />
              : <SpeedValue v={p.speed} />,
          ] as [string, ReactNode]] : []),
          ...(!blank(p.duplex) ? [["Duplex", duplexLabel(p.duplex)] as [string, ReactNode]] : []),
          ...(!blank(p.admin_status) ? [["Admin", adminLabel(p.admin_status)] as [string, ReactNode]] : []),
          ...(!blank(p.auto_nego) ? [["Auto-negotiation", negoLabel(p.auto_nego)] as [string, ReactNode]] : []),
          ...(p.description ? [["Description", p.description] as [string, ReactNode]] : []),
          ...(p.mode ? [[
            "Mode and VLAN",
            <span className="block">
              {modeLabel(p.mode)}
              {p.tagged_vlans && (
                <span className={cellSub}>Tagged: <VlanListText vlans={p.tagged_vlans} /></span>
              )}
              {p.untagged_vlans && (
                <span className={cellSub}>Untagged: <VlanListText vlans={p.untagged_vlans} /></span>
              )}
            </span>,
          ] as [string, ReactNode]] : []),
          ...(kindIs(p.kind, "smartgroup") ? [[
            "LACP",
            <MetaSegments segments={[
              lacpModeLabel(p.lacp_mode) ?? "LACP",
              /* members null = daftar member belum terbaca,
                 bukan terbukti nol member (putaran 265). */
              p.members === null ? "members not read yet" : `${p.members.length} ${pluralUnit("member", p.members.length)}`,
            ]} />,
          ] as [string, ReactNode]] : []),
          ...(kindIs(p.kind, "smartgroup") && p.members && p.members.length > 0 ? [[
            "Members",
            <span className="font-mono-num">{p.members.join(", ")}</span>,
          ] as [string, ReactNode]] : []),
          ...(p.lacp_group !== null ? [[
            "LACP",
            <MetaSegments segments={[
              `Group ${p.lacp_group}`,
              lacpModeLabel(p.lacp_mode) ?? "",
            ].filter(Boolean)} />,
          ] as [string, ReactNode]] : []),
        ];
        return (
          <MobileCard key={p.name}>
            {/* items-start: nama port panjang membungkus, chip link
                sejajar baris pertama judul, bukan melayang di
                tengah judul (putaran 113, sapuan putaran 112). */}
            {/* Kepala kartu MobileCardHead bersama (putaran 235):
                judul mono membungkus, chip link sejajar baris
                pertamanya (putaran 109/113). */}
            <MobileCardHead title={p.name} mono>
              <LinkChip link={p.link} />
            </MobileCardHead>
            {rows.length > 0 ? (
              <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-3 text-xs">
                {rows.map(([label, value], ri) => (
                  /* min-w-0 + break-words: nilai token panjang tanpa
                     spasi (deskripsi, daftar VLAN bertag) patah di tepi
                     sel grid, bukan meluber keluar kartu. Kunci
                     label + indeks: smartgroup bisa membawa dua
                     baris berlabel LACP (putaran 253). */
                  <p key={`${label}-${ri}`} className="min-w-0 break-words"><span className="text-muted">{label}</span><br />{value}</p>
                ))}
              </div>
            ) : (
              <p className={`mt-2 ${mutedTextXs}`}>Port data has not been read from the OLT yet.</p>
            )}
            {p.link === "down" && (
              <p className={`mt-2 ${mutedTextXs}`}>No link on this port yet.</p>
            )}
            {!kindIs(p.kind, "smartgroup") && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="col-span-2 w-full" aria-label={`Edit uplink port ${p.name}`} aria-haspopup="dialog" aria-expanded={editingName === p.name} onClick={() => onEdit(p)}>Edit</Button>
              </div>
            )}
          </MobileCard>
        );
      }}
      empty="No uplink ports read on this OLT yet."
      emptyIcon={<PlugsConnected size={22} aria-hidden />}
      emptyAction={onReread ? (
        <Button variant="fiber" busy={rereading} onClick={onReread}>Read again</Button>
      ) : undefined}
      loadingText="Reading uplink ports from the OLT…"
      row={(p) => (
        /* Sel bertumpuk (port+media, mode+daftar VLAN,
           speed+dupleks) sejajar atas: daftar VLAN
           panjang membuat baris tinggi, dan perataan tengah
           bawaan tabel membuat nama port melayang di tengah
           baris. */
        <tr key={p.name} className="[&>td]:align-top">
          {/* Port + media + admin berpasangan: nama port mono-num semibold
              di atas, media dan admin mono-num muted di bawah. */}
          <td>
            <span className={`font-mono-num text-sm font-semibold ${blockBreak}`}>{p.name}</span>
            <span className={cellSub}>
              <MetaSegments segments={[
                /* Subbaris media tanpa label kolom: stripnya
                   menyebut media belum terbaca untuk pembaca
                   layar (putaran 211), bukan strip polos yang
                   terbaca sebagai pemisah. */
                <span key="m" className="whitespace-nowrap">{blank(p.media) ? dashSr("media not read yet") : mediaLabel(p.media)}</span>,
                ...(!blank(p.admin_status) ? [<span key="a" className="whitespace-nowrap">{adminLabel(p.admin_status)}</span>] : []),
                /* Mode dan hitungan member segmen terpisah
                   (putaran 253): satu segmen nowrap ±121-132px
                   meluber dari ruang kolom Port ±95px di lg
                   dan ±126px di xl; bungkus jatuh di antara
                   segmen. */
                ...(kindIs(p.kind, "smartgroup")
                  ? [<span key="g" className="whitespace-nowrap">{lacpModeLabel(p.lacp_mode) ?? "LACP"}</span>,
                     p.members === null
                       ? <span key="gm" className="whitespace-nowrap">members not read yet</span>
                       : <span key="gm" className="whitespace-nowrap"><span className="font-mono-num">{p.members.length}</span> {pluralUnit("member", p.members.length)}</span>]
                  : p.lacp_group !== null
                    ? [<span key="g" className="whitespace-nowrap">LACP group {p.lacp_group}</span>]
                    : []),
              ]} />
            </span>
            {kindIs(p.kind, "smartgroup") && p.members && p.members.length > 0 && (
              <span className={cellSub}>
                Members: <span className="font-mono-num">{p.members.join(", ")}</span>
              </span>
            )}
          </td>
          {/* Deskripsi membungkus utuh, bukan terpotong
              berelipsis: teks device seperti "CONNECT SW
              XXVGEI-1/1/0/14" harus terbaca penuh tanpa
              hover (aturan pemilik: teks panjang membungkus,
              tidak pernah "..."). */}
          <td><span className={blockBreak}>{orDashSr(p.description, "no description")}</span></td>
          <td className={monoRight}>{orDashSr(p.pvid, "PVID not read yet")}</td>
          <td>
            {/* Mode belum terbaca tampil Dash redup seperti
                sel Deskripsi/PVID/MTU di tabel yang sama:
                strip tinta modeLabel terbaca seperti nama
                mode terisi (putaran 155). Daftar bertag dan
                tanpa tag tampil utuh membungkus (keluhan
                pemilik 2026-12-08: daftar terpotong satu baris
                menyembunyikan VLAN selebihnya). */}
            <span className={blockBreak}>{blank(p.mode) ? dashSr("mode not read yet") : modeLabel(p.mode)}</span>
            {p.tagged_vlans && (
              <span className={cellSub}>Tagged: <VlanListText vlans={p.tagged_vlans} /></span>
            )}
            {p.untagged_vlans && (
              <span className={cellSub}>Untagged: <VlanListText vlans={p.untagged_vlans} /></span>
            )}
          </td>
          <td className={monoRight}>{orDashSr(p.mtu, "MTU not read yet")}</td>
          <td className="text-center"><NegoCell v={p.auto_nego} /></td>
          {/* Speed + duplex berpasangan: speed terukur
              port up di atas (konfigurasi port mati), duplex
              muted di bawah. */}
          <td className="text-right">
            <span className="block">
              {p.link === "up" && p.actual_speed_mbps !== null
                ? <ActualSpeedValue mbps={p.actual_speed_mbps} />
                : <SpeedValue v={p.speed} />}
            </span>
            {/* Subbaris dupleks tanpa label kolom: stripnya
                menyebut dupleks belum terbaca (putaran 211). */}
            <span className={cellSub}>{blank(p.duplex) ? dashSr("duplex not read yet") : duplexLabel(p.duplex)}</span>
          </td>
          <td className="text-center"><LinkChip link={p.link} /></td>
          <td className="text-right">
            {kindIs(p.kind, "smartgroup") ? dashSr("no actions") : (
              <Button size="sm" variant="quiet" aria-label={`Edit uplink port ${p.name}`} aria-haspopup="dialog" aria-expanded={editingName === p.name} onClick={() => onEdit(p)}>Edit</Button>
            )}
          </td>
        </tr>
      )}
    />
  );
}
