/** Update Management and VoIP IP, Enable/Disable VoIP, Update IPTV.
 *
 *  Body `mgmt-ip` {mode,ip} dan `iptv` {enabled} persis kontrak backend
 *  (`build_mgmt_ip`: pool/manual/release; perintah `mgmt-ip` tidak memakai VLAN).
 *  Body `voip-enable` HANYA {port}: backend hanya mengirim `voip protocol sip`
 *  (satu-satunya sintaks VoIP yang terbukti di perangkat) dan MENOLAK eksplisit
 *  bila dikirimi nomor/sandi SIP — akun SIP tidak diprovisi lewat CLI OLT karena
 *  tidak ada sintaksnya yang terbukti, jadi modal ini tidak lagi menampilkan
 *  field nomor/sandi yang dulu dikirim lalu dibuang diam-diam.
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type IpPool } from "../../../lib/api";
import { Button } from "../../ui/button";
import { ModalShell, Help, Radios, Row, field } from "./ModalShell";
/** Netmask dari panjang prefix CIDR pool, mis. /22 -> 255.255.252.0. */
function netmaskOf(cidr: string): string {
  const bits = Number(cidr.split("/")[1] ?? 24);
  const mask = bits === 0 ? 0 : (0xffffffff << (32 - bits)) >>> 0;
  return [24, 16, 8, 0].map((s) => (mask >>> s) & 0xff).join(".");
}


type Common = {
  supported: boolean | null;
  note?: string | null;
  busy?: boolean;
  error?: string | null;
  onClose: () => void;
};

export function MgmtIpModal(
  { current, oltId, onSubmit, ...c }:
  Common & {
    oltId: number;
    // Mode tampilan perangkat (inactive/static/dhcp) dipetakan ke mode perintah
    // backend: static -> manual, inactive -> release. Mode dhcp tidak punya padanan
    // perintah `mgmt-ip`, jadi dibiarkan kosong sampai operator memilih aksi.
    current: { mode: string | null; ip: string | null };
    onSubmit: (body: { mode: string; ip: string | null; netmask?: string }) => void;
  },
) {
  const initMode = ((): "" | "pool" | "manual" | "release" => {
    const v = (current.mode ?? "").toLowerCase();
    return v === "static" ? "manual" : v === "inactive" ? "release" : "";
  })();
  const [mode, setMode] = useState<"" | "pool" | "manual" | "release">(initMode);
  const [ip, setIp] = useState(current.ip ?? "");
  // Sebelumnya manual selalu memakai /24 tanpa field: jaringan management yang bukan
  // /24 tidak bisa diisi dengan benar. Default tetap 255.255.255.0.
  const [netmask, setNetmask] = useState("255.255.255.0");
  const ipv4Ok = (v: string) => /^(\d{1,3}\.){3}\d{1,3}$/.test(v)
    && v.split(".").every((o) => Number(o) <= 255);
  const netmaskOk = ipv4Ok(netmask);
  // IP manual divalidasi di klien seperti pool IP settings: format salah
  // tidak lagi lolos ke backend dan kembali sebagai galat umum.
  const ipOk = ipv4Ok(ip.trim());
  const pools = useQuery({
    queryKey: ["ip-pools", oltId],
    queryFn: () => api<IpPool[]>(`/api/ip-pools?olt_id=${oltId}`),
  });
  const mgmtPools = (pools.data ?? []).filter((p) => p.kind === "management");
  const pickPool = (id: string) => {
    const pool = mgmtPools.find((p) => String(p.id) === id);
    if (!pool) return;
    if (pool.next_free_ip) setIp(pool.next_free_ip);
    setNetmask(netmaskOf(pool.cidr));
  };
  const unchanged = mode === initMode && ip === (current.ip ?? "") && netmask === "255.255.255.0";
  const ipError = mode === "manual" && ip.trim() !== "" && !ipOk
    ? "Alamat IP harus format IPv4, contoh 192.168.1.10." : undefined;
  const netmaskError = mode === "manual" && !netmaskOk
    ? "Netmask harus format IPv4, contoh 255.255.255.0." : undefined;
  return (
    <ModalShell title="Perbarui IP manajemen dan VoIP" action="Simpan" {...c} dirty={!unchanged}
                disabled={unchanged || mode === "" || (mode === "manual" && (!ipOk || !netmaskOk))}
                onSubmit={() => onSubmit({
                  mode,
                  ip: mode === "manual" ? ip.trim() : null,
                  netmask: mode === "manual" ? netmask.trim() : undefined,
                })}>
      <Row label="Mode IP manajemen" hint={mode === "" ? "Pilih aksi: mode perangkat saat ini tidak bisa dipetakan ke perintah ini." : undefined}>
        <Radios name="mgmt-mode" value={mode} onChange={setMode} autoFocus
                options={[
                  { value: "pool", label: "Otomatis (pool)" },
                  { value: "manual", label: "IP statis" },
                  { value: "release", label: "Lepaskan" },
                ]} />
      </Row>
      {mode === "manual" && (
        <>
          {/* Baris pool selalu tampil: kegagalan muat tidak boleh hilang
              diam-diam seolah pool memang tidak ada. */}
          <Row label="Ambil dari pool manajemen" hint="Mengisi IP bebas berikutnya dan netmask pool.">
            {pools.isPending ? (
              <p className="text-sm text-muted" role="status">Memuat pool manajemen…</p>
            ) : pools.isError ? (
              <span className="flex flex-wrap items-center gap-2 text-sm text-down" role="alert">
                Pool manajemen gagal dimuat.
                <Button size="sm" variant="secondary" onClick={() => pools.refetch()}>Coba lagi</Button>
              </span>
            ) : mgmtPools.length === 0 ? (
              <p className="text-sm text-muted">Belum ada pool manajemen untuk OLT ini. Isi alamat IP manual di bawah.</p>
            ) : (
              <select className={field} defaultValue="" aria-label="Pool manajemen"
                      onChange={(e) => pickPool(e.target.value)}>
                <option value="">Pilih pool…</option>
                {mgmtPools.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name} · {p.cidr} · bebas {p.free_addresses}
                  </option>
                ))}
              </select>
            )}
          </Row>
          <Row label="Alamat IP manajemen" error={ipError}>
            <input className={`${field} font-mono-num`} value={ip} autoComplete="off" aria-label="Alamat IP manajemen"
                   onChange={(e) => setIp(e.target.value.trim())} />
          </Row>
          <Row label="Netmask" hint="Isi sesuai jaringan manajemen bila bukan /24." error={netmaskError}>
            <input className={`${field} font-mono-num`} value={netmask} autoComplete="off" aria-label="Netmask"
                   onChange={(e) => setNetmask(e.target.value.trim())} />
          </Row>
        </>
      )}
    </ModalShell>
  );
}

export function VoipEnableModal(
  { port, ports, onSubmit, ...c }:
  Common & {
    port: number;
    /** Jumlah port telepon tipe ONU dari katalog; di atas 1 operator
     *  memilih portnya, sebelumnya port 2 tidak pernah bisa diaktifkan. */
    ports?: number;
    onSubmit: (body: { port: number; mode: "enable" | "disable" }) => void;
  },
) {
  const [picked, setPicked] = useState(String(port));
  // Keadaan VoIP per port tidak terbaca dari OLT (tidak ada sumber bacanya),
  // jadi modal ini menjalankan aksi yang dipilih operator, bukan menebak
  // keadaan kini. Sebelumnya hanya Aktifkan yang terjangkau: sesudah VoIP
  // aktif tidak ada jalan mematikannya dari UI padahal backend mendukung
  // voip-disable.
  const [mode, setMode] = useState<"enable" | "disable">("enable");
  const total = ports && ports > 1 ? ports : 1;
  return (
    <ModalShell title="Layanan VoIP" action={mode === "enable" ? "Aktifkan" : "Ya, matikan"}
                warn={mode === "disable"} {...c}
                onSubmit={() => onSubmit({ port: Number(picked), mode })}>
      <Row label="Aksi">
        <Radios name="voip-mode" value={mode} onChange={setMode} autoFocus
                options={[
                  { value: "enable", label: "Aktifkan" },
                  { value: "disable", label: "Nonaktifkan" },
                ]} />
      </Row>
      <Row label="Port">
        {total > 1 ? (
          <Radios name="voip-port" value={picked} onChange={setPicked}
                  options={Array.from({ length: total }, (_, i) => ({
                    value: String(i + 1), label: `pots_0/${i + 1}`,
                  }))} />
        ) : (
          <span className="font-mono-num text-sm text-muted">pots_0/{port}</span>
        )}
      </Row>
      <Help>
        Keadaan VoIP per port tidak terbaca dari OLT, jadi pilihan di atas
        menjalankan aksi yang dipilih. Hanya protokol VoIP yang diatur dari
        OLT (voip protocol sip). Akun SIP (nomor dan sandi) tidak diprovisi
        lewat CLI OLT karena sintaksnya belum terbukti, jadi isian itu sengaja
        tidak ditampilkan.
      </Help>
    </ModalShell>
  );
}

export function IptvModal(
  { onSubmit, ...c }:
  Common & { onSubmit: (body: { enabled: boolean }) => void },
) {
  // Keadaan IPTV ONU tidak terbaca dari OLT (tidak ada sumber bacanya di
  // Nexfiber), jadi modal ini menjalankan aksi yang dipilih operator,
  // pola yang sama dengan modal VoIP. Nilai awal karangan "Nonaktif"
  // tidak dipakai: itu akan terbaca sebagai keadaan perangkat.
  const [mode, setMode] = useState<"enable" | "disable">("enable");
  return (
    <ModalShell title="Layanan IPTV" action={mode === "enable" ? "Aktifkan" : "Ya, matikan"}
                warn={mode === "disable"} {...c}
                onSubmit={() => onSubmit({ enabled: mode === "enable" })}>
      <Row label="Aksi">
        <Radios name="iptv-mode" value={mode} onChange={setMode} autoFocus
                options={[
                  { value: "enable", label: "Aktifkan" },
                  { value: "disable", label: "Nonaktifkan" },
                ]} />
      </Row>
      <Help>
        Keadaan IPTV ONU ini tidak terbaca dari OLT, jadi pilihan di atas
        menjalankan aksi yang dipilih.
      </Help>
    </ModalShell>
  );
}
