/** Update ONU mode — acuan `updateMode`.
 *
 *  Field kondisional sama seperti acuan:
 *  - `Bridging` tidak punya WAN mode/IP/PPPoE (seluruh blok routing disembunyikan);
 *  - `Melalui halaman web ONU` tidak punya sumber IP maupun PPPoE;
 *  - `IP statis` memunculkan sumber IP (pool/manual) + alamat IP;
 *  - `PPPoE` memunculkan username + password (tombol mata) saja.
 *  Username/password PPPoE terisi dari data ONU hasil sinkron running-config (password
 *  plaintext hanya dikirim backend ke role manager); keduanya tetap hanya di state lokal
 *  modal ini dan hilang saat modal ditutup.
 */
import { Warning } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { api, type IpPool } from "../../../lib/api";
import { type OnuConfigOptions } from "../../../lib/onuActions";
import { wanVlanChoices } from "../../../lib/wanVlan";
import { Button } from "../../ui/button";
import { Help, ModalShell, PasswordInput, Radios, Row, Select, field } from "./ModalShell";

export type OnuModeBody = {
  wan_vlan: number | null;
  onu_mode: "routing" | "bridging";
  wan_mode: "webpage" | "dhcp" | "static" | "pppoe";
  config_method: "omci" | "tr069";
  wan_ip_source: "pool" | "manual" | null;
  wan_ip: string | null;
  subnet_mask: string | null;
  gateway: string | null;
  dns: string | null;
  pppoe_username: string | null;
  pppoe_password: string | null;
  wan_remote_access: string;
};

const WAN_MODES = [
  { value: "webpage", label: "Melalui halaman web ONU" },
  { value: "dhcp", label: "DHCP" },
  { value: "static", label: "IP statis" },
  { value: "pppoe", label: "PPPoE" },
] as const;

const REMOTE = [
  { value: "disabled", label: "Mati / tidak diatur" },
  { value: "acl", label: "Hanya dari IP di Remote ACL" },
  { value: "any", label: "Dari mana saja di internet" },
];

const cidrMask = (cidr?: string | null): string | null => {
  const prefix = Number((cidr ?? "").split("/")[1]);
  if (!Number.isInteger(prefix) || prefix < 0 || prefix > 32) return null;
  const mask = prefix === 0 ? 0 : (0xffffffff << (32 - prefix)) >>> 0;
  return [24, 16, 8, 0].map((s) => (mask >>> s) & 255).join(".");
};

export function OnuModeModal(
  { options, current, oltId, supported, note, busy, error, onClose, onSubmit, icon, subtitle }:
  {
    options: OnuConfigOptions | undefined;
    oltId: number;
    current: {
      /** VLAN WAN nyata perangkat (`onus.wan_vlan`). */
      wan_vlan: number | null;
      /** VLAN yang DICENTANG di "Update attached VLANs" = satu-satunya pilihan WAN VLAN. */
      attached_vlans: number[];
      onu_mode: string | null;
      wan_mode: string | null;
      /** `default` = nilai bawaan backend, belum terbaca CLI: ringkasan menandainya. */
      onu_mode_source?: "cli" | "default";
      wan_mode_source?: "cli" | "default";
      pppoe_username?: string | null;
      /** Plaintext dari backend (manager saja); diisi ke field supaya bisa dilihat/diubah. */
      pppoe_password?: string | null;
      /** Field ini saat ini TIDAK dikirim backend — bila suatu saat dikirim,
       *  nilai awalnya dipakai, bukan di-reset ke default di bawah. */
      config_method?: string | null;
      wan_ip_source?: string | null;
      wan_ip?: string | null;
      wan_remote_access?: string | null;
    };
    supported: boolean | null;
    note?: string | null;
    busy?: boolean;
    error?: string | null;
    icon?: ReactNode;
    subtitle?: ReactNode;
    onClose: () => void;
    onSubmit: (body: OnuModeBody) => void;
  },
) {
  const init = {
    wanVlan: current.wan_vlan === null ? "" : String(current.wan_vlan),
    mode: (current.onu_mode ?? "").toLowerCase() === "bridging" ? "bridging" : "routing",
    wanMode: (() => {
      const v = (current.wan_mode ?? "").toLowerCase();
      return WAN_MODES.some((m) => m.value === v) ? (v as OnuModeBody["wan_mode"]) : "webpage";
    })(),
    // Jangan reset ke default bila nilai awal sudah ada di state/prop.
    cfg: (current.config_method ?? "").toLowerCase() === "tr069" ? "tr069" : "omci",
    ipSource: (current.wan_ip_source ?? "").toLowerCase() === "manual" ? "manual" : "pool",
    ip: current.wan_ip ?? "",
    user: current.pppoe_username ?? "",
    pass: current.pppoe_password ?? "",
    remote: (() => {
      const v = (current.wan_remote_access ?? "").toLowerCase();
      return REMOTE.some((r) => r.value === v) ? v : "disabled";
    })(),
  } as const;
  const [wanVlan, setWanVlan] = useState(init.wanVlan);
  const [mode, setMode] = useState<"routing" | "bridging">(init.mode);
  const [wanMode, setWanMode] = useState<OnuModeBody["wan_mode"]>(init.wanMode);
  const [cfg, setCfg] = useState<"omci" | "tr069">(init.cfg);
  const [ipSource, setIpSource] = useState<"pool" | "manual">(init.ipSource);
  const [ip, setIp] = useState(init.ip);
  const [subnet, setSubnet] = useState("");
  const [gateway, setGateway] = useState("");
  const [dns, setDns] = useState("");
  const [user, setUser] = useState(init.user);
  const [pass, setPass] = useState(init.pass);
  const [remote, setRemote] = useState(init.remote);
  const unread = current.config_method == null && current.wan_ip_source == null
    && current.wan_ip == null && current.wan_remote_access == null;

  const routing = mode === "routing";
  const isStatic = routing && wanMode === "static";
  const isPppoe = routing && wanMode === "pppoe";
  /** `wan_modes` dari backend = mode yang didukung perangkat; kosong = semua ditawarkan. */
  const allowed = options?.wan_modes ?? [];
  const text = (v: string) => (v.trim() === "" ? null : v.trim());
  /** Pilihan WAN VLAN = HANYA VLAN terpasang ONU + VLAN WAN yang sedang berlaku
   *  (lihat `wanVlanChoices`; diuji di `frontend/tests/onu-mode.check.mjs`). */
  const vlanChoices = wanVlanChoices(options?.vlans, current.attached_vlans, current.wan_vlan);
  const pools = useQuery({
    queryKey: ["ip-pools", oltId],
    queryFn: () => api<IpPool[]>(`/api/ip-pools?olt_id=${oltId}`),
  });
  const wanPools = (pools.data ?? []).filter((p) => p.kind === "wan");
  const [poolId, setPoolId] = useState("");
  const pickedPool = wanPools.find((p) => String(p.id) === poolId);
  // Memilih pool saja sudah perubahan (IP WAN berasal dari pool itu), jadi
  // poolId ikut dihitung: tanpa ini Simpan tetap mati sesudah pool dipilih.
  const dirty = wanVlan !== init.wanVlan || mode !== init.mode || wanMode !== init.wanMode
    || cfg !== init.cfg || ipSource !== init.ipSource || ip !== init.ip || user !== init.user
    || pass !== init.pass || remote !== init.remote || poolId !== ""
    || subnet !== "" || gateway !== "" || dns !== "";
  // Isian wajib per mode divalidasi di klien: tanpa ini PPPoE kosong atau IP
  // statis tanpa alamat tetap bisa disimpan dan terkirim sebagai null.
  const ipv4Ok = (v: string) => {
    const parts = v.trim().split(".");
    return parts.length === 4 && parts.every((p) => /^\d{1,3}$/.test(p) && Number(p) <= 255);
  };
  // Tiga keadaan pool dibedakan: memuat dan gagal tidak boleh terbaca
  // sebagai belum ada pool. Memuat menahan Simpan lewat poolLoading,
  // gagal dan kosong sungguhan lewat poolError.
  const poolLoading = isStatic && ipSource === "pool" && pools.isPending;
  const poolError = !isStatic || ipSource !== "pool" || pools.isPending ? undefined
    : pools.isError
      ? "Pool IP WAN gagal dimuat."
      : wanPools.length === 0
        ? "Belum ada pool IP WAN untuk OLT ini. Buat pool di Detail OLT tab Pool IP, atau pilih IP manual."
        : poolId === "" ? "Pilih pool IP WAN."
          : pickedPool && !pickedPool.next_free_ip ? "Pool ini tidak punya IP bebas."
            : undefined;
  const ipError = !isStatic || ipSource !== "manual" ? undefined
    : ip.trim() === "" ? "Alamat IP WAN wajib diisi."
      : !ipv4Ok(ip) ? "Format alamat IP tidak sah, contoh 10.0.0.2."
        : undefined;
  const subnetError = !isStatic ? undefined
    : ipSource === "pool" ? undefined
      : subnet.trim() === "" ? "Subnet mask wajib diisi."
        : !ipv4Ok(subnet) ? "Format subnet mask tidak sah, contoh 255.255.255.0."
          : undefined;
  const gatewayError = !isStatic ? undefined
    : ipSource === "pool" ? (pickedPool && !pickedPool.gateway ? "Pool ini tidak punya gateway." : undefined)
      : gateway.trim() === "" ? "Gateway wajib diisi."
        : !ipv4Ok(gateway) ? "Format gateway tidak sah, contoh 10.0.0.1."
          : undefined;
  const dnsError = isStatic && dns.trim() !== "" && !ipv4Ok(dns)
    ? "Format DNS tidak sah, contoh 8.8.8.8." : undefined;
  const userError = isPppoe && user.trim() === "" ? "Nama pengguna PPPoE wajib diisi." : undefined;
  const passError = isPppoe && pass === "" ? "Kata sandi PPPoE wajib diisi." : undefined;
  const valid = !poolError && !poolLoading && !ipError && !subnetError
    && !gatewayError && !dnsError && !userError && !passError;

  return (
    <ModalShell title="Perbarui mode ONU" icon={icon} subtitle={subtitle} action="Simpan" supported={supported} note={note}
                busy={busy} error={error} onClose={onClose} dirty={dirty}
                disabled={!dirty || !valid || (cfg === "omci" && current.config_method === "tr069")}
                onSubmit={() => onSubmit({
                  wan_vlan: wanVlan === "" ? null : Number(wanVlan),
                  onu_mode: mode,
                  wan_mode: routing ? wanMode : "webpage",
                  config_method: cfg,
                  wan_ip_source: isStatic ? ipSource : null,
                  wan_ip: isStatic
                    ? (ipSource === "manual" ? text(ip) : pickedPool?.next_free_ip ?? null)
                    : null,
                  subnet_mask: isStatic
                    ? (ipSource === "manual" ? text(subnet) : cidrMask(pickedPool?.cidr))
                    : null,
                  gateway: isStatic
                    ? (ipSource === "manual" ? text(gateway) : pickedPool?.gateway ?? null)
                    : null,
                  dns: isStatic ? text(dns) : null,
                  pppoe_username: isPppoe ? text(user) : null,
                  pppoe_password: isPppoe ? text(pass) : null,
                  wan_remote_access: remote,
                })}>
      {/* Ringkasan nilai saat ini adalah data, bukan hint: 13px text-ink
          dengan nilai mono, seperti ringkasan Eth/WiFi. */}
      <p className="mb-3.5 text-sm text-ink">Konfigurasi saat ini: <span className="font-mono-num">{init.mode === "bridging" ? "Bridging" : "Routing"}{current.onu_mode_source === "default" && " (bawaan)"} · {WAN_MODES.find((m) => m.value === init.wanMode)?.label ?? init.wanMode}{current.wan_mode_source === "default" && " (bawaan)"} · WAN VLAN {init.wanVlan === "" ? "—" : init.wanVlan}</span>{(current.onu_mode_source === "default" || current.wan_mode_source === "default") && ". Nilai bertanda bawaan belum terbaca dari perangkat."}{unread && ". Metode konfigurasi, sumber IP, dan akses jarak jauh belum dibaca dari perangkat, diisi nilai baru."}</p>
      <Row label="WAN VLAN-ID"
           hint={<Help warn>
             Setelah WAN VLAN-ID diubah, periksa setelan port Ethernet dan perbarui VLAN sesuai kebutuhan.
           </Help>}>
        <Select value={wanVlan} onChange={setWanVlan} placeholder="Tanpa VLAN" label="WAN VLAN-ID" autoFocus mono>
          {vlanChoices.map((v) => (
            <option key={v.number} value={v.number}>
              {v.name === null ? v.number : `${v.number} - ${v.name}`}
            </option>
          ))}
        </Select>
      </Row>
      <Row label="Mode ONU">
        <Radios name="onu-mode" value={mode} onChange={setMode}
                options={[{ value: "routing", label: "Routing" }, { value: "bridging", label: "Bridging" }]} />
      </Row>
      {routing && (
        <>
          <Row label="Mode WAN">
            <Radios name="wan-mode" value={wanMode} onChange={setWanMode}
                    options={WAN_MODES.map((m) => ({
                      value: m.value,
                      label: m.label,
                      disabled: allowed.length > 0 && !allowed.includes(m.value),
                    }))} />
          </Row>
          <Row label="Metode konfigurasi" hint={current.config_method === "tr069"
            ? "Profil TR-069 aktif dari aplikasi, jadi perubahan WAN dikirim lewat TR-069. OMCI untuk WAN belum terbukti di perangkat uji."
            : "Pasang profil TR-069 dari aplikasi supaya metode TR-069 bisa dipilih."}>
            <Radios name="config-method" value={cfg} onChange={setCfg}
                    options={[
                      { value: "omci", label: "OMCI" },
                      { value: "tr069", label: "TR-069", disabled: current.config_method !== "tr069" },
                    ]} />
            {cfg === "omci" && current.config_method === "tr069" && (
              <p className="mt-1.5 flex items-start gap-1.5 text-xs text-warn" role="alert">
                <Warning size={14} className="mt-0.5 shrink-0" aria-hidden />
                Metode OMCI belum terbukti di perangkat uji, jadi perubahan tidak bisa
                dikirim lewat OMCI. Pilih TR-069 supaya perubahan dikirim lewat ACS.
              </p>
            )}
          </Row>
          {isStatic && (
            <>
              <Row label="Sumber IP WAN">
                <Radios name="wan-ip-source" value={ipSource} onChange={setIpSource}
                        options={[{ value: "pool", label: "Dari pool IP" }, { value: "manual", label: "IP manual" }]} />
              </Row>
              {ipSource === "pool" && (
                <Row label="Pool IP WAN" error={poolError}
                     hint={pickedPool
                       ? `IP bebas berikutnya ${pickedPool.next_free_ip ?? "tidak ada"} dari ${pickedPool.cidr}.`
                       : "Pool dikelola di Detail OLT tab Pool IP."}>
                  {pools.isPending ? (
                    <p className="text-sm text-muted" role="status">Memuat pool IP WAN…</p>
                  ) : pools.isError ? (
                    <span className="flex flex-wrap items-center gap-2">
                      <Button size="sm" variant="secondary" onClick={() => pools.refetch()}>Coba lagi</Button>
                    </span>
                  ) : (
                    <Select value={poolId} onChange={setPoolId} label="Pool IP WAN" placeholder="Pilih pool…">
                      {wanPools.map((p) => (
                        <option key={p.id} value={p.id}>
                          {p.name} · {p.cidr} · bebas {p.free_addresses}
                        </option>
                      ))}
                    </Select>
                  )}
                </Row>
              )}
              {ipSource === "manual" && (
                <>
                <Row label="Alamat IP WAN" error={ipError}>
                  <input className={`${field} font-mono-num`} value={ip} inputMode="numeric" autoComplete="off"
                         aria-label="Alamat IP WAN" placeholder="10.0.0.2"
                         onChange={(e) => setIp(e.target.value.trim())} />
                </Row>
                <Row label="Subnet mask" error={subnetError}>
                  <input className={`${field} font-mono-num`} value={subnet} inputMode="numeric" autoComplete="off"
                         aria-label="Subnet mask" placeholder="255.255.255.0"
                         onChange={(e) => setSubnet(e.target.value.trim())} />
                </Row>
                <Row label="Gateway" error={gatewayError}>
                  <input className={`${field} font-mono-num`} value={gateway} inputMode="numeric" autoComplete="off"
                         aria-label="Gateway" placeholder="10.0.0.1"
                         onChange={(e) => setGateway(e.target.value.trim())} />
                </Row>
                </>
              )}
              <Row label="DNS (opsional)" error={dnsError}>
                <input className={`${field} font-mono-num`} value={dns} inputMode="numeric" autoComplete="off"
                       aria-label="DNS" placeholder="8.8.8.8"
                       onChange={(e) => setDns(e.target.value.trim())} />
              </Row>
            </>
          )}
          {isPppoe && (
            <>
              <Row label="Nama pengguna PPPoE" error={userError}>
                <input className={field} value={user} autoComplete="off" aria-label="Nama pengguna PPPoE"
                       onChange={(e) => setUser(e.target.value.trim())} />
              </Row>
              <Row label="Kata sandi PPPoE" error={passError}>
                <PasswordInput label="Kata sandi PPPoE" value={pass} onChange={setPass} />
              </Row>
            </>
          )}
          {cfg !== "tr069" && (
          <Row label="Akses jarak jauh WAN">
            <Select value={remote} onChange={setRemote} label="Akses jarak jauh WAN">
              {REMOTE.map((r) => <option key={r.value} value={r.value}>{r.label}</option>)}
            </Select>
          </Row>
          )}
        </>
      )}
    </ModalShell>
  );
}
