/** Update Management and VoIP IP, Enable/Disable VoIP, Update IPTV.
 *
 *  Body `mgmt-ip` {mode: inactive|dhcp|static, vlan_id, ip, netmask,
 *  gateway, wan_remote} persis kontrak backend (`build_mgmt_ip_host`:
 *  infrastruktur ip-host 2 di VLAN management) dan `iptv` {enabled}.
 *  Body `voip-enable` HANYA {port}: backend hanya mengirim `voip protocol sip`
 *  (satu-satunya sintaks VoIP yang terbukti di perangkat) dan MENOLAK eksplisit
 *  bila dikirimi nomor/sandi SIP — akun SIP tidak diprovisi lewat CLI OLT karena
 *  tidak ada sintaksnya yang terbukti, jadi modal ini tidak lagi menampilkan
 *  field nomor/sandi yang dulu dikirim lalu dibuang diam-diam.
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type IpPool, type Vlan } from "../../../lib/api";
import { Button } from "../../ui/button";
import { ModalShell, Help, Radios, Row, Select, field } from "./ModalShell";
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
    current: { mode: string | null; ip: string | null; mgmtVlan: number | null; wanRemote: boolean };
    onSubmit: (body: {
      mode: string; vlan_id?: number; ip?: string; netmask?: string;
      gateway?: string; wan_remote?: boolean;
    }) => void;
  },
) {
  // Bentuk popup SmartOLT: Mode Nonaktif/DHCP/Static, VLAN manajemen,
  // Static mengisi IP + subnet + gateway, Akses Remote WAN.
  const initMode = ((): "inactive" | "dhcp" | "static" => {
    const v = (current.mode ?? "").toLowerCase();
    return v === "static" ? "static" : v === "dhcp" ? "dhcp" : "inactive";
  })();
  const [mode, setMode] = useState<"inactive" | "dhcp" | "static">(initMode);
  const [vlanId, setVlanId] = useState<string>("");
  const [ip, setIp] = useState(current.ip ?? "");
  const [subnet, setSubnet] = useState("255.255.255.0");
  const [gateway, setGateway] = useState("");
  const [wanRemote, setWanRemote] = useState(current.wanRemote ? "yes" : "no");
  const ipv4Ok = (v: string) => /^(\d{1,3}\.){3}\d{1,3}$/.test(v)
    && v.split(".").every((o) => Number(o) <= 255);
  const subnetOk = ipv4Ok(subnet.trim())
    || (/^\d{1,2}$/.test(subnet.trim()) && Number(subnet.trim()) <= 32);
  const ipOk = ipv4Ok(ip.trim());
  const gatewayOk = gateway.trim() === "" || ipv4Ok(gateway.trim());
  const vlans = useQuery({
    queryKey: ["vlans", oltId],
    queryFn: () => api<Vlan[]>(`/api/vlans?olt_id=${oltId}`),
  });
  const mgmtVlans = (vlans.data ?? []).filter(
    (v) => v.is_active && v.type === "management" && (v.olt_id === oltId || v.olt_id == null));
  const effectiveVlan = vlanId
    || String(mgmtVlans.find((v) => v.vlan_id === current.mgmtVlan)?.id ?? "");
  const pools = useQuery({
    queryKey: ["ip-pools", oltId],
    queryFn: () => api<IpPool[]>(`/api/ip-pools?olt_id=${oltId}`),
  });
  const mgmtPools = (pools.data ?? []).filter((p) => p.kind === "management");
  const pickPool = (id: string) => {
    const pool = mgmtPools.find((p) => String(p.id) === id);
    if (!pool) return;
    if (pool.next_free_ip) setIp(pool.next_free_ip);
    setSubnet(netmaskOf(pool.cidr));
    if (pool.gateway) setGateway(pool.gateway);
  };
  const dirty = mode !== initMode
    || (mode !== "inactive" && effectiveVlan !== String(mgmtVlans.find((v) => v.vlan_id === current.mgmtVlan)?.id ?? ""))
    || (mode === "static" && (ip !== (current.ip ?? "") || subnet !== "255.255.255.0" || gateway !== ""))
    || (mode !== "inactive" && wanRemote !== (current.wanRemote ? "yes" : "no"));
  /* IP kosong pada mode static disebut wajib, bukan hanya format
     salah: sebelumnya Simpan mati tanpa galat apa pun di isian IP
     (putaran 71). */
  const ipError = mode === "static"
    ? ip.trim() === "" ? "Alamat IP wajib diisi."
      : !ipOk ? "Alamat IP harus format IPv4, contoh 192.168.1.10." : undefined
    : undefined;
  const subnetError = mode === "static" && !subnetOk
    ? "Subnet harus netmask (255.255.255.0) atau prefix (24)." : undefined;
  const gatewayError = mode === "static" && !gatewayOk
    ? "Gateway harus format IPv4, contoh 192.168.1.1." : undefined;
  return (
    <ModalShell title="IP Manajemen" action="Simpan" {...c} dirty={dirty}
                disabled={!dirty || (mode !== "inactive" && !effectiveVlan)
                  || (mode === "static" && (!ipOk || !subnetOk || !gatewayOk))}
                disabledReason={mode !== "inactive" && !effectiveVlan
                  ? vlans.isPending ? "Memuat daftar VLAN…"
                    : vlans.isError ? "Daftar VLAN gagal dimuat."
                    : mgmtVlans.length === 0 ? "Belum ada VLAN bertipe management di OLT ini."
                    : "Pilih VLAN manajemen dulu."
                  : undefined}
                onSubmit={() => onSubmit(mode === "inactive"
                  ? { mode }
                  : {
                      mode, vlan_id: Number(effectiveVlan),
                      ip: mode === "static" ? ip.trim() : undefined,
                      netmask: mode === "static" ? subnet.trim() : undefined,
                      gateway: mode === "static" && gateway.trim() ? gateway.trim() : undefined,
                      wan_remote: wanRemote === "yes",
                    })}>
      <Row label="Mode">
        <Select value={mode} onChange={(v) => setMode(v as typeof mode)} label="Mode" autoFocus>
          <option value="inactive">Nonaktif</option>
          <option value="dhcp">DHCP</option>
          <option value="static">Static</option>
        </Select>
      </Row>
      {mode !== "inactive" && (
        <>
          <Row label="VLAN">
            {vlans.isPending ? (
              <p className="text-sm text-muted" role="status">Memuat VLAN…</p>
            ) : vlans.isError ? (
              <span className="flex flex-wrap items-center gap-2 text-sm text-down" role="alert">
                VLAN gagal dimuat.
                <Button size="sm" variant="secondary" aria-label="Coba lagi memuat VLAN" onClick={() => vlans.refetch()} busy={vlans.isFetching}>Coba lagi</Button>
              </span>
            ) : mgmtVlans.length === 0 ? (
              <p className="text-sm text-muted">
                Belum ada VLAN bertipe management di OLT ini. Tandai dulu di halaman OLT VLAN.
              </p>
            ) : (
              <Select value={effectiveVlan} onChange={setVlanId} label="VLAN" placeholder="Pilih VLAN…" mono>
                {mgmtVlans.map((v) => (
                  <option key={v.id} value={v.id}>VLAN {v.vlan_id}{v.name ? ` · ${v.name}` : ""}</option>
                ))}
              </Select>
            )}
          </Row>
          {mode === "static" && (
            <>
              <Row label="Ambil dari pool manajemen" hint="Mengisi IP bebas berikutnya, subnet, dan gateway pool.">
                {pools.isPending ? (
                  <p className="text-sm text-muted" role="status">Memuat pool manajemen…</p>
                ) : pools.isError ? (
                  <span className="flex flex-wrap items-center gap-2 text-sm text-down" role="alert">
                    Pool manajemen gagal dimuat.
                    <Button size="sm" variant="secondary" aria-label="Coba lagi memuat pool manajemen" onClick={() => pools.refetch()} busy={pools.isFetching}>Coba lagi</Button>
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
              <Row label="IP Address" error={ipError} required>
                <input className={`${field} font-mono-num`} value={ip} autoComplete="off" aria-label="IP Address"
                       placeholder="192.168.1.100"
                       onChange={(e) => setIp(e.target.value.trim())} />
              </Row>
              <Row label="Subnet" hint="Netmask atau prefix, contoh 255.255.255.0 atau 24." error={subnetError} required>
                <input className={`${field} font-mono-num`} value={subnet} autoComplete="off" aria-label="Subnet"
                       onChange={(e) => setSubnet(e.target.value.trim())} />
              </Row>
              <Row label="Gateway" hint="Kosong berarti 0.0.0.0." error={gatewayError}>
                <input className={`${field} font-mono-num`} value={gateway} autoComplete="off" aria-label="Gateway"
                       placeholder="192.168.1.1"
                       onChange={(e) => setGateway(e.target.value.trim())} />
              </Row>
            </>
          )}
          <Row label="Akses Remote WAN">
            <Select value={wanRemote} onChange={setWanRemote} label="Akses Remote WAN">
              <option value="no">Nonaktif</option>
              <option value="yes">Aktif</option>
            </Select>
          </Row>
        </>
      )}
      <Help>
        IP Manajemen digunakan untuk remote akses ONU via web. VLAN harus
        ditandai sebagai management di halaman OLT VLAN. Akses Remote WAN
        membuka akses ONU dari internet luar.
      </Help>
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
