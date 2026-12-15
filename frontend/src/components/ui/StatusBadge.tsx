import { StatusGlyph, nf, pluralUnit, statusParts, statusTone } from "../data";

/** Kapsul status ramping (Precision Utility 2026-12-01): `text-xs
 *  font-medium px-2 py-0.5 rounded-full` + dot 6px + latar tint lembut
 *  (bg 10% / border 20% dari warna status).
 *
 *  Membungkus `StatusBadge` dari `components/data.tsx` — peta status ->
 *  ikon/warna/label (ONU_STATUS) TETAP di sana, satu-satunya sumber
 *  (AGENTS.md "DRY"). Tint kapsul di sini dikunci ke token warna
 *  kanonik lewat `statusTone()` (bukan peta status kedua): satu status
 *  hanya punya satu warna, di semua permukaan.
 *
 *  Bentuk mengikuti DESIGN §8: teks + ikon pembeda per status (bukan
 *  warna saja), tanpa glow, tanpa pulse. Kunci status = nilai enum
 *  backend (`onus.status`, `olts.status`, `admin_state` "disabled") —
 *  termasuk status kesehatan OLT (online/offline/unreachable). Status
 *  tak dikenal jatuh ke "Belum diketahui". `withLabel=false` hanya
 *  untuk kolom sempit (lihat pengecualian Configured di DESIGN §8):
 *  label lengkap tetap ada sebagai nama aksesibel lingkaran ikon
 *  (role img + aria-label) dan tooltip `title`; dot tidak dirender
 *  dalam mode ikon-saja (ikon pembeda sudah menjadi penanda).
 *
 *  CATATAN: kapsul (rounded-full) adalah penyimpangan sadar dari
 *  larangan pill DESIGN §6 — diputuskan spesifikasi Precision Utility
 *  2026-12-01 (badge status memakai kapsul ramping, bukan blok warna). */
const PILL: Record<string, string> = {
  "text-up": "border-up/20 bg-up/10 text-up",
  "text-down": "border-down/20 bg-down/10 text-down",
  "text-warn": "border-warn/20 bg-warn/10 text-warn",
  "text-idle": "border-line bg-subtle text-muted",
  "text-offline": "border-line bg-subtle text-offline",
};

/** Kapsul nada bersama untuk status non-enum (kartu OLT, tautan uplink,
 *  hasil log, port ONU, aktif/nonaktif settings): satu bentuk kapsul
 *  StatusBadge, nada dari peta PILL yang sama. `brand` untuk penanda
 *  bawaan/default; `dot={false}` untuk label kategori yang bukan
 *  keadaan hidup (peran, bawaan) supaya titik tidak mengklaim status. */
export function TonePill({ tone, title, className = "", dot = true, wrap = false, children }: {
  tone: "up" | "down" | "warn" | "idle" | "brand";
  title?: string;
  className?: string;
  dot?: boolean;
  /** Kapsul boleh membungkus isinya (serial warisan panjang):
      nowrap bawaan membuat kapsul selebar isi meluber terpotong
      tepi layar tanpa jalan membaca ekornya (putaran 282). */
  wrap?: boolean;
  children: React.ReactNode;
}) {
  const pill = tone === "brand"
    ? "border-brand-soft bg-brand-soft text-brand-text"
    : PILL[`text-${tone}`] ?? PILL["text-idle"];
  return (
    <span title={title} className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium ${wrap ? "min-w-0 max-w-full whitespace-normal break-words" : "shrink-0 whitespace-nowrap"} ${pill} ${className}`}>
      {dot && <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-current" />}
      {children}
    </span>
  );
}

/** Kapsul Aktif/Nonaktif satu bahasa (putaran 236): pasangan
 *  nada up/idle dan labelnya sebelumnya ditulis tangan di baris
 *  tabel dan kartu mobile ONU Types, Speed Profile, User
 *  Management, dan profil TR-069, sehingga nada atau label
 *  keadaan aktif bisa menyimpang antar daftar settings. */
export function ActivePill({ active }: { active: boolean }) {
  return <TonePill tone={active ? "up" : "idle"}>{active ? "Active" : "Inactive"}</TonePill>;
}

/** Kapsul hitungan judul daftar (Unconfigured, Configured, Logs):
 *  angka mono + satuan sans dalam TonePill idle yang sama. Selama
 *  muatan pertama angka tampil sebagai bar skeleton setinggi baris
 *  teks kapsul, bukan strip: strip adalah penanda nilai tidak
 *  diketahui, jadi "— ONU" sesaat terbaca jumlahnya memang tidak
 *  diketahui padahal datanya sedang dimuat (pola nilai StatCard
 *  putaran 123). Galat tanpa data tetap menjawab strip jujur.
 *  `count` null berarti belum ada angka (muat pertama atau galat);
 *  `pending` membedakan keduanya. */
export function CountPill({ count, unit, pending = false }: {
  count: number | null;
  unit: string;
  pending?: boolean;
}) {
  return (
    <TonePill tone="idle" dot={false} className="font-semibold">
      {count !== null ? (
        <span className="font-mono-num">{nf.format(count)}</span>
      ) : pending ? (
        <>
          <span aria-hidden className="inline-block h-3.5 w-10 rounded-sm bg-line" />
          <span className="sr-only">Loading</span>
        </>
      ) : (
        /* Galat tanpa data: stripnya bersalinan sr-only (putaran
           212) supaya kapsul tidak terbaca "— ONU" tanpa makna;
           pending di atas sudah menjawab "Memuat". */
        <span className="font-mono-num text-muted">—<span className="sr-only"> count not read yet</span></span>
      )}{" "}
      {/* Satuan mengikuti hitungan (putaran 250): "2,604 ONU"
          lama salah jamak di kapsul Configured/Unconfigured;
          count null (muat/galat) belum punya angka sehingga
          satuan tampil apa adanya dari pemanggil. */}
      {count !== null ? pluralUnit(unit, count) : unit}
    </TonePill>
  );
}

/** Tag informasi netral (bukan status): nama OLT, kategori log, VLAN
 *  terpasang, serial number, hitungan. DESIGN §6/§8: kapsul hanya untuk
 *  badge status, chip kecil memakai radius sm. Satu bentuk untuk semua
 *  tag netral supaya radius dan bantalan tidak terbelah antar halaman.
 *  gap-1.5 setoken chip text-xs lain (TonePill, OpticalBadge, chip
 *  filter, chip IP): gap-1 lama satu-satunya chip yang menempelkan
 *  penanda tambahannya (mis. tanda * VLAN belum terdaftar) 4px ke
 *  teksnya (putaran 230). */
export function InfoTag({ title, mono = false, className = "", children }: {
  title?: string;
  mono?: boolean;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <span title={title} className={`inline-flex max-w-full shrink-0 items-center gap-1.5 rounded-sm border border-line bg-sunken px-2 py-0.5 text-xs text-muted ${mono ? "font-mono-num" : ""} ${className}`}>
      {children}
    </span>
  );
}

export function StatusBadge({
  status,
  reason,
  withLabel = true,
  className = "",
}: {
  status: string;
  /** Keterangan tambahan device (mis. last_down_reason): masuk
   *  tooltip + label pembaca layar, tidak mengubah ikon. */
  reason?: string | null;
  /** Default berlabel; false = ikon saja (hanya bila ruang terbukti
   *  tidak cukup, DESIGN §8). */
  withLabel?: boolean;
  className?: string;
}) {
  const tone = statusTone(status);
  const pill = PILL[tone] ?? PILL["text-idle"];
  /* Tanpa label (kartu mobile + kolom Status tabel): ikon saja dalam
     lingkaran bertint 32px — logo status cukup menunjukkan keadaan,
     label penuh tetap di tooltip + pembaca layar (perintah pemilik
     2026-12-01: status mobile cukup logonya). Lingkaran luar yang
     memegang title dan nama aksesibelnya (role img + aria-label dari
     statusParts yang sama): tooltip menutupi seluruh lingkaran, bukan
     hanya kotak ikon di tengahnya, dan tidak ada teks sr-only yang
     terpotong di dalam lingkaran (probe putaran 63 menandai "Online"
     dan "Dying Gasp · listrik pelanggan mati" sebagai teks terpotong
     tanpa title pada kartu Graph Data). */
  if (!withLabel) {
    const { full } = statusParts(status, reason);
    return (
      <span role="img" aria-label={full} title={full}
            className={`inline-flex size-8 shrink-0 items-center justify-center rounded-full border ${pill} ${className}`}>
        <StatusGlyph status={status} />
      </span>
    );
  }
  /* Kapsul hanya memuat label pendek status; sebabnya ("listrik
     pelanggan mati", sebab putus device) tampil sebagai teks redup
     di samping kapsul dan membungkus sebagai prosa, supaya kapsul
     radius penuh tidak tumbuh jadi balok dua baris (putaran 20).
     Teks lengkap tetap di tooltip lewat statusParts().full. */
  const { short, detail, full } = statusParts(status, reason);
  return (
    <span title={full} className={`inline-flex max-w-full flex-wrap items-center gap-x-1.5 gap-y-1 ${className}`}>
      <span className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium whitespace-nowrap ${pill}`}>
        <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-current" />
        <StatusGlyph status={status} size={14} />
        <span>{short}</span>
      </span>
      {detail && <span className="min-w-0 text-xs leading-snug text-muted">{detail}</span>}
    </span>
  );
}
