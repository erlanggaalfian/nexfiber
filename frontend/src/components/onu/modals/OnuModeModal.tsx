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
import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { apiList, listTruncation, type IpPool } from "../../../lib/api";
import { type OnuConfigOptions } from "../../../lib/onuActions";
import { wanVlanChoices, wanVlanIsManagement } from "../../../lib/wanVlan";
import { FilterStateNote } from "../../crud";
import { NoticeBanner, cidrNetmask, ipv4HostValid, staticTrioErrors, vlanOptionLabel, kindIs } from "../../data";
import { Help, ModalShell, PasswordInput, Radios, Row, Select, monoField, type OptionsState, type SupportErrProps } from "./ModalShell";
import { DASH } from "../detail/shared";

export type OnuModeBody = {
  wan_vlan: number | null;
  onu_mode: "routing" | "bridging";
  wan_mode: "webpage" | "dhcp" | "static" | "pppoe";
  config_method: "omci" | "tr069";
  wan_ip: string | null;
  subnet_mask: string | null;
  gateway: string | null;
  dns: string | null;
  pppoe_username: string | null;
  pppoe_password: string | null;
  wan_remote_access: string;
};

const WAN_MODES = [
  { value: "webpage", label: "Via ONU web page" },
  { value: "dhcp", label: "DHCP" },
  { value: "static", label: "Static IP" },
  { value: "pppoe", label: "PPPoE" },
] as const;

const REMOTE: { value: string; label: string; disabled?: boolean }[] = [
  { value: "disabled", label: "Off / not set" },
  /* Backend menolak acl ("not supported yet"): pilihan yang
     pasti ditolak tidak ditawarkan sebagai pilihan sah
     (putaran 273). */
  { value: "acl", label: "Only from IPs in Remote ACL (not supported yet)", disabled: true },
  { value: "any", label: "From anywhere on the internet" },
];

/* Konversi CIDR ke netmask memakai cidrNetmask bersama
   (putaran 287); radio Mode ONU tidak diubah. */

export function OnuModeModal(
  { options, optionsState, current, oltId, supported, note, busy, error, onClose, onSubmit, icon, subtitle, supportError, onRetrySupport, supportRetryBusy, blockedReason }:
  SupportErrProps & {
    options: OnuConfigOptions | undefined;
    optionsState?: OptionsState;
    oltId: number;
    current: {
      /** VLAN WAN nyata device (`onus.wan_vlan`). */
      wan_vlan: number | null;
      /** VLAN yang DICENTANG di "Update attached VLANs" = satu-satunya pilihan WAN VLAN. */
      attached_vlans: number[];
      onu_mode: string | null;
      wan_mode: string | null;
      /** `default` = nilai bawaan backend, belum terbaca CLI: ringkasan menandainya. */
      onu_mode_source?: "cli" | "default" | "tr069";
      wan_mode_source?: "cli" | "default" | "tr069";
      pppoe_username?: string | null;
      /** Plaintext dari backend (manager saja); diisi ke field supaya bisa dilihat/diubah. */
      pppoe_password?: string | null;
      /** Field ini saat ini TIDAK dikirim backend — bila suatu saat dikirim,
       *  nilai awalnya dipakai, bukan di-reset ke default di bawah. */
      config_method?: string | null;
      wan_ip_source?: string | null;
      wan_ip?: string | null;
      /** Trio statis tersimpan backend (putaran 282): prefill
       *  isian manual; null = belum pernah terbukti. */
      wan_subnet_mask?: string | null;
      wan_gateway?: string | null;
      wan_dns?: string | null;
      /** DNS sekunder terbukti perangkat (putaran 284): hanya
       *  keterangan; backend mempertahankannya selama primer
       *  tidak diganti. */
      wan_dns_secondary?: string | null;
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
  /* Baseline dibekukan saat modal dibuka (putaran 283):
     refetch latar (LIVE/derive WAN) tidak boleh menggeser
     dirty dan mengaktifkan Save dengan nilai basi. Daftar
     opsi tetap hidup dari options. */
  const [base] = useState(() => current);
  /* Turunan nilai awal satu fungsi (putaran 289): baseline beku
     dan nilai hidup untuk konflik suntingan bersamaan memakai
     turunan yang sama, bukan dua salinan. */
  const initOf = (src: typeof current) => ({
    wanVlan: src.wan_vlan === null ? "" : String(src.wan_vlan),
    mode: (kindIs(src.onu_mode, "bridging") ? "bridging" : "routing") as "routing" | "bridging",
    wanMode: (() => {
      const v = (src.wan_mode ?? "").trim().toLowerCase();
      return WAN_MODES.some((m) => m.value === v) ? (v as OnuModeBody["wan_mode"]) : "webpage";
    })(),
    // Jangan reset ke default bila nilai awal sudah ada di state/prop.
    cfg: (kindIs(src.config_method, "tr069") ? "tr069" : "omci") as "omci" | "tr069",
    /* Sumber IP tidak dikirim backend: ONU static ber-IP
       terbaca dibuka manual supaya IP-nya dipertahankan,
       bukan terjebak pool yang mengganti IP pelanggan ke
       alamat bebas pool (putaran 281). */
    ipSource: (kindIs(src.wan_ip_source, "manual")
      || (src.wan_ip_source == null && src.wan_ip) ? "manual" : "pool") as "pool" | "manual",
    ip: src.wan_ip ?? "",
    /* Trio tersimpan mengisi isian manual (putaran 282):
       bentuk lama mengosongkannya sehingga perubahan sekecil
       VLAN menuntut trio dikarang ulang dan DNS kosong
       menghapus DNS perangkat. */
    subnet: src.wan_subnet_mask ?? "",
    gateway: src.wan_gateway ?? "",
    dns: src.wan_dns ?? "",
    user: src.pppoe_username ?? "",
    pass: src.pppoe_password ?? "",
    remote: (() => {
      const v = (src.wan_remote_access ?? "").trim().toLowerCase();
      /* Hanya any/disabled yang diterima backend; nilai
         warisan lain (termasuk acl) jatuh ke disabled. */
      return v === "any" ? "any" : "disabled";
    })(),
  });
  const init = initOf(base);
  const [wanVlan, setWanVlan] = useState(init.wanVlan);
  const [mode, setMode] = useState<"routing" | "bridging">(init.mode);
  const [wanMode, setWanMode] = useState<OnuModeBody["wan_mode"]>(init.wanMode);
  const [cfg, setCfg] = useState<"omci" | "tr069">(init.cfg);
  const [ipSource, setIpSource] = useState<"pool" | "manual">(init.ipSource);
  const [ip, setIp] = useState(init.ip);
  const [subnet, setSubnet] = useState(init.subnet);
  const [gateway, setGateway] = useState(init.gateway);
  const [dns, setDns] = useState(init.dns);
  const [user, setUser] = useState(init.user);
  const [pass, setPass] = useState(init.pass);
  const [remote, setRemote] = useState<string>(init.remote);
  const unread = base.config_method == null && base.wan_ip_source == null
    && base.wan_ip == null && base.wan_remote_access == null;

  const routing = mode === "routing";
  const isStatic = routing && wanMode === "static";
  const isPppoe = routing && wanMode === "pppoe";
  /** `wan_modes` dari backend = mode yang didukung device; kosong = semua ditawarkan. */
  const allowed = options?.wan_modes ?? [];
  // Selama pilihan dimuat daftar mode kosong bukan berarti
  // semua mode didukung: radio mode WAN mati sampai data tiba
  // (putaran 125).
  const optionsPending = optionsState?.isPending ?? false;
  const text = (v: string) => (v.trim() === "" ? null : v.trim());
  /** Pilihan WAN VLAN = HANYA VLAN terpasang ONU + VLAN WAN yang sedang berlaku
   *  (lihat `wanVlanChoices`; diuji di `frontend/tests/onu-mode.check.mjs`). */
  const vlanChoices = wanVlanChoices(options?.vlans, base.attached_vlans, base.wan_vlan);
  /* Backend OMCI mewajibkan WAN VLAN 1-4094 (kosong jatuh ke
     wan_vlan tersimpan, null ditolak). WAN tersimpan yang
     ternyata VLAN management dibuang wanVlanChoices dari
     pilihan, tetapi state masih memegang nomornya: tampilkan
     sebagai opsi cadangan terhalang dan tahan Save sampai
     VLAN layanan dipilih (putaran 273). */
  const savedWanIsManagement = !optionsPending && wanVlanIsManagement(options?.vlans, base.wan_vlan);
  const wanVlanError = savedWanIsManagement && wanVlan === String(base.wan_vlan)
    ? "The saved WAN VLAN is a management VLAN. Select a service VLAN."
    : cfg === "omci" && wanVlan === ""
      ? "WAN VLAN is required for OMCI. Select a WAN VLAN."
      : undefined;
  const pools = useQuery({
    queryKey: ["ip-pools", oltId],
    queryFn: () => apiList<IpPool>(`/api/ip-pools?olt_id=${oltId}`),
    /* Penilaian pool hilang/kehabisan alamat dan petunjuk
       Next free IP di bawah hanya hidup bila daftarnya
       menyegar selagi modal terbuka (putaran 297): tanpa
       ini body mengirim next_free_ip basi yang mungkin
       sudah diambil ONU lain. */
    refetchInterval: 15_000,
  });
  const wanPools = (pools.data?.items ?? []).filter((p) => kindIs(p.kind, "wan"));
  const [poolId, setPoolId] = useState("");
  const pickedPool = wanPools.find((p) => String(p.id) === poolId);
  // Memilih pool saja sudah perubahan (IP WAN berasal dari pool itu), jadi
  // poolId ikut dihitung: tanpa ini Simpan tetap mati sesudah pool dipilih.
  // Akses jarak jauh WAN tidak diterapkan jalur TR-069 (backend
  // menolak 422 perubahan nilainya dan mengarahkan ke kartu
  // Security, putaran 103): barisnya disembunyikan pada cfg
  // tr069, dan nilai terkirim dipaku ke nilai saat ini supaya
  // perubahan yang sempat dipilih pada OMCI lalu beralih ke
  // TR-069 tidak ikut terkirim sebagai perubahan.
  const effectiveRemote = cfg === "tr069" ? init.remote : remote;
  /* Pertahankan-kredensial PPPoE (putaran 282): password
     kosong berarti password tersimpan dipertahankan (backend
     menerima null), bukan wajib ketik ulang. Simpanan ada
     bila username terbaca; plaintext-nya hanya tampil ke
     manager. Password efektif kosong+tersimpan dinilai sama
     dengan simpanan supaya mengosongkan isian manager tidak
     mengantre job no-op, dan body non-manager mengirim null
     pertahankan. */
  const hasStoredPass = init.user !== "";
  const passStoredHidden = hasStoredPass && base.pppoe_password == null;
  /* Password tak berubah dikirim null pertahankan
     (putaran 283): plaintext tersimpan eksplisit lama
     dinilai pola token CLI penuh backend sehingga password
     warisan TR-069 di luar pola mengunci perubahan VLAN
     saja, padahal jalur pertahankan menerimanya. */
  const passUnchanged = pass === init.pass || (pass === "" && hasStoredPass);
  const effectivePass: string | null = passUnchanged && hasStoredPass ? null : pass;
  /* Dirty dinilai dari body efektif yang benar-benar
     terkirim, bukan state mentah: DHCP → Static (ketik
     subnet) → kembali DHCP lama mengantre job tulis ulang
     no-op ke perangkat karena subnet tak kosong di state
     padahal body-nya identik (putaran 281). */
  const buildBody = (s: {
    wanVlan: string; mode: "routing" | "bridging"; wanMode: OnuModeBody["wan_mode"];
    cfg: "omci" | "tr069"; ipSource: "pool" | "manual"; ip: string; subnet: string;
    gateway: string; dns: string; user: string; pass: string | null; remote: string;
    pool: typeof pickedPool;
  }): OnuModeBody => {
    const sStatic = s.mode === "routing" && s.wanMode === "static";
    const sPppoe = s.mode === "routing" && s.wanMode === "pppoe";
    return {
      wan_vlan: s.wanVlan === "" ? null : Number(s.wanVlan),
      onu_mode: s.mode,
      wan_mode: s.mode === "routing" ? s.wanMode : "webpage",
      config_method: s.cfg,
      wan_ip: sStatic ? (s.ipSource === "manual" ? text(s.ip) : s.pool?.next_free_ip ?? null) : null,
      subnet_mask: sStatic ? (s.ipSource === "manual" ? text(s.subnet) : cidrNetmask(s.pool?.cidr)) : null,
      gateway: sStatic ? (s.ipSource === "manual" ? text(s.gateway) : s.pool?.gateway ?? null) : null,
      dns: sStatic ? text(s.dns) : null,
      pppoe_username: sPppoe ? text(s.user) : null,
      pppoe_password: sPppoe ? (s.pass === null ? null : text(s.pass)) : null,
      wan_remote_access: s.remote,
    };
  };
  const body = buildBody({
    wanVlan, mode, wanMode, cfg, ipSource, ip, subnet, gateway, dns, user, pass: effectivePass,
    remote: effectiveRemote, pool: pickedPool,
  });
  const initialBody = buildBody({
    wanVlan: init.wanVlan, mode: init.mode, wanMode: init.wanMode, cfg: init.cfg,
    ipSource: init.ipSource, ip: init.ip, subnet: init.subnet, gateway: init.gateway, dns: init.dns,
    user: init.user, pass: hasStoredPass ? null : init.pass, remote: init.remote, pool: undefined,
  });
  const dirty = JSON.stringify(body) !== JSON.stringify(initialBody);
  /* Konflik suntingan bersamaan (putaran 289): body hidup dari
     prop current berubah sejak modal dibuka dan berbeda dari
     body operator. */
  const liveInit = initOf(current);
  const liveBody = JSON.stringify(buildBody({
    wanVlan: liveInit.wanVlan, mode: liveInit.mode, wanMode: liveInit.wanMode, cfg: liveInit.cfg,
    ipSource: liveInit.ipSource, ip: liveInit.ip, subnet: liveInit.subnet, gateway: liveInit.gateway, dns: liveInit.dns,
    user: liveInit.user, pass: liveInit.user !== "" ? null : liveInit.pass, remote: liveInit.remote, pool: undefined,
  }));
  const conflict = dirty && liveBody !== JSON.stringify(initialBody) && liveBody !== JSON.stringify(body);
  // Isian wajib per mode divalidasi di klien: tanpa ini PPPoE kosong atau IP
  // statis tanpa alamat tetap bisa disimpan dan terkirim sebagai null.
  /* Trio statis manual dinilai sebagai kesatuan cerminan
     normalize_static_ipv4 backend kedua jalur (OMCI dan
     wan_mode TR-069): cek per-field lama meloloskan mask
     tidak kontigu, gateway di luar subnet, dan IP sama
     gateway menjadi galat umum sesudah kirim (putaran 267).
     Jalur pool tidak dinilai di sini: trio-nya berasal dari
     pool server yang sudah tervalidasi. */
  const trio = isStatic && ipSource === "manual"
    ? staticTrioErrors(ip, subnet, gateway, { ipLabel: "WAN IP Address", gatewayRequired: true })
    : {};
  // Tiga keadaan pool dibedakan: memuat dan gagal tidak boleh terbaca
  // sebagai belum ada pool. Memuat menahan Simpan lewat poolLoading,
  // gagal dan kosong sungguhan lewat poolError.
  const poolLoading = isStatic && ipSource === "pool" && pools.isPending;
  const poolError = !isStatic || ipSource !== "pool" || pools.isPending ? undefined
    : pools.isError
      ? "Failed to load WAN IP pool."
      : wanPools.length === 0
        ? pools.data?.truncated
          ? "The pool list is incomplete, so WAN pools beyond the loaded rows could not be checked yet. Select manual IP, or try again when the full list loads."
          : "There is no WAN IP pool for this OLT yet. Create a pool in OLT Details under the IP Pool tab, or select manual IP."
        : poolId === "" ? "Select a WAN IP pool."
          : !pickedPool ? pools.data?.truncated
            ? "The pool list is incomplete, so the selected pool could not be verified yet. Try again when the full list loads."
            : "The selected pool is no longer available. Select another pool."
            : !pickedPool.next_free_ip ? "This pool has no free IP."
              : undefined;
  const ipError = !isStatic || ipSource !== "manual" ? undefined
    : ip.trim() === "" ? "WAN IP address is required." : trio.ip;
  const subnetError = !isStatic ? undefined
    : ipSource === "pool" ? undefined
      : subnet.trim() === "" ? "Subnet mask is required." : trio.subnet;
  const gatewayError = !isStatic ? undefined
    : ipSource === "pool" ? (pickedPool && !pickedPool.gateway ? "This pool has no gateway." : undefined)
      : gateway.trim() === "" ? "Gateway is required." : trio.gateway;
  /* DNS dinilai normalize_ipv4 backend: unicast kanonis,
     loopback sah untuk resolver lokal. */
  const dnsError = isStatic && dns.trim() !== "" && !ipv4HostValid(dns)
    ? "DNS must be a valid unicast IPv4 address, e.g. 8.8.8.8." : undefined;
  /* Kredensial PPPoE satu definisi dengan backend
     core.pppoe (putaran 267): username 1-64
     [A-Za-z0-9@._-], password 1-64 tanpa spasi, ';', '?',
     atau kontrol. Non-kosong saja lama meloloskan
     kredensial yang pasti ditolak kedua jalur penerapan. */
  const userError = !isPppoe ? undefined
    : user.trim() === "" ? "PPPoE username is required."
      : !/^[A-Za-z0-9@._-]{1,64}$/.test(user.trim())
        ? "PPPoE username must be 1 to 64 characters: letters, numbers, @, dots, underscores, or hyphens." : undefined;
  /* Password kosong + simpanan ada = pertahankan simpanan
     (putaran 282), jadi hanya ketikan yang dinilai pola;
     tanpa simpanan password tetap wajib. Password warisan
     di luar pola token CLI tetap ditolak backend OMCI
     sebagai galat kirim yang jujur. */
  /* Batas 64 dihitung per code point seperti regex Python
     backend (putaran 283): {1,64} JS tanpa flag u
     menghitung pasangan surrogate dua unit. Password tak
     berubah pada TR-069 dinilai aturan pertahankan backend
     (tanpa kontrol, maks 1024); OMCI tetap pola penuh. */
  const passPatternBad = (v: string) => !/^[^\s;?\u0000-\u001f\u007f]+$/.test(v) || [...v].length > 64;
  const passKeptBad = passStoredHidden ? false
    : /[\u0000-\u001f\u007f]/.test(init.pass) || [...init.pass].length > 1024;
  const passError = !isPppoe ? undefined
    : pass === "" ? hasStoredPass
      ? undefined
      : "PPPoE password is required."
      : passUnchanged && cfg === "tr069"
        ? passKeptBad ? "The stored PPPoE password cannot be kept. Type a new password." : undefined
        : passPatternBad(pass)
          ? "PPPoE password must be 1 to 64 characters without spaces, semicolons, or question marks." : undefined;
  // Galat isian tampil sesudah isian disentuh (blur/ketik), bukan
  // sejak modal dibuka atau mode diganti: isian kosong yang belum
  // disentuh lama langsung bertanda galat (putaran 253). Validasi
  // Simpan tetap memakai galat mentah di atas.
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const touch = (k: string) => setTouched((p) => (p[k] ? p : { ...p, [k]: true }));
  const shownPoolError = poolError === "Select a WAN IP pool." && !touched.pool ? undefined : poolError;
  const valid = !optionsPending && !wanVlanError && !poolError && !poolLoading && !ipError && !subnetError
    && !gatewayError && !dnsError && !userError && !passError;
  /* Sebab kaki hanya yang belum tampil (putaran 591, pola
     drawer putaran 590): memuat pilihan dan pool tampil
     sebagai nota isian, galat WAN VLAN tampil sebagai galat
     isiannya selagi dirty, galat pool tampil sebagai galat
     isian WAN IP Pool kecuali perintah memilih pool yang
     belum disentuh, dan galat isian lain tampil sesudah
     isiannya disentuh. Yang tinggal di kaki penahan yang
     galat isiannya belum tampil itu, termasuk pool tanpa
     gateway yang tidak punya baris galat sendiri. Penahan
     Save tetap !dirty atau !valid penuh. */
  const footerBlock = dirty && !valid
    ? (poolError === "Select a WAN IP pool." && !touched.pool ? poolError : undefined)
      ?? (!touched.ip ? ipError : undefined)
      ?? (!touched.subnet ? subnetError : undefined)
      ?? (ipSource === "pool" || !touched.gateway ? gatewayError : undefined)
      ?? (!touched.dns ? dnsError : undefined)
      ?? (!touched.user ? userError : undefined)
      ?? (!touched.pass ? passError : undefined)
    : undefined;

  return (
    <ModalShell title="Update ONU Mode" icon={icon} subtitle={subtitle} action="Save" supported={supported} note={note}
                busy={busy} error={error} onClose={onClose} supportError={supportError} onRetrySupport={onRetrySupport} supportRetryBusy={supportRetryBusy} blockedReason={blockedReason} dirty={dirty} disabled={!dirty || !valid} disabledReason={footerBlock}
                onSubmit={() => onSubmit(body)}>
      {conflict && (
        <NoticeBanner tone="warn" role="status" className="mb-4">
          This ONU changed on the server while you were editing. Saving will overwrite that change with the values below.
        </NoticeBanner>
      )}
      {/* Ringkasan nilai saat ini adalah data, bukan hint: 13px text-ink
          dengan nilai mono, seperti ringkasan Eth/WiFi. */}
      <p className="mb-3.5 text-sm text-ink">Current configuration: {init.mode === "bridging" ? "Bridging" : "Routing"}{kindIs(base.onu_mode_source, "default") && " (default)"} · {WAN_MODES.find((m) => m.value === init.wanMode)?.label ?? init.wanMode}{kindIs(base.wan_mode_source, "default") && " (default)"} · WAN VLAN {init.wanVlan === "" ? DASH : <span className="font-mono-num">{init.wanVlan}</span>}{(kindIs(base.onu_mode_source, "default") || kindIs(base.wan_mode_source, "default")) && ". Values marked as default have not been read from the device yet."}{unread && ". Configuration method, IP source, and remote access have not been read from the device, so new values are filled in."}</p>
      <Row label="WAN VLAN-ID" error={wanVlanError && (dirty || touched.wanVlan) ? wanVlanError : undefined}
           hint={wanVlan !== init.wanVlan ? <Help warn>
             After changing the WAN VLAN-ID, check the Ethernet port settings and update the VLAN as needed.
           </Help> : undefined}>
        {/* Nota bersama WAN VLAN dan Mode WAN terhubung ke kedua
            kontrolnya (putaran 205). */}
        <Select value={wanVlan} onChange={(v) => { touch("wanVlan"); setWanVlan(v); }} placeholder="Select a WAN VLAN…" label="WAN VLAN-ID" autoFocus mono disabled={optionsPending}
                ariaDescribedBy={optionsPending || optionsState?.error ? "onu-mode-options-note" : undefined}>
          {savedWanIsManagement ? (
            <option value={String(base.wan_vlan)} disabled>
              {base.wan_vlan} - Management VLAN (saved, cannot be WAN)
            </option>
          ) : null}
          {vlanChoices.map((v) => (
            <option key={v.number} value={v.number}>
              {vlanOptionLabel(v.number, v.name)}
            </option>
          ))}
        </Select>
        <FilterStateNote id="onu-mode-options-note" loading={optionsPending} error={optionsState?.error} onRetry={optionsState?.onRetry} retryBusy={optionsState?.isFetching} label="WAN VLAN and WAN mode" />
      </Row>
      <Row label="ONU Mode">
        <Radios name="onu-mode" value={mode} onChange={setMode}
                options={[{ value: "routing", label: "Routing" }, { value: "bridging", label: "Bridging" }]} />
      </Row>
      {routing && (
        <>
          <Row label="WAN Mode">
            <Radios name="wan-mode" value={wanMode} onChange={setWanMode}
                    ariaDescribedBy={optionsPending || optionsState?.error ? "onu-mode-options-note" : undefined}
                    options={WAN_MODES.map((m) => ({
                      value: m.value,
                      label: m.label,
                      disabled: optionsPending || (allowed.length > 0 && !allowed.includes(m.value)),
                    }))} />
          </Row>
          <Row label="Configuration method" hint={kindIs(current.config_method, "tr069")
            ? `Only the way WAN configuration is sent: TR-069 via the ACS, OMCI via CLI commands to the OLT. The TR-069 profile stays installed and keeps working with either option.${cfg === "tr069" ? " WAN remote access is changed from the Security card in ONU Details, not from this form." : ""}`
            : "Only the way WAN configuration is sent: OMCI via CLI commands to the OLT. Install a TR-069 profile from the app so the TR-069 method can be selected."}>
            <Radios name="config-method" value={cfg} onChange={setCfg}
                    options={[
                      { value: "omci", label: "OMCI" },
                      { value: "tr069", label: "TR-069", disabled: !kindIs(current.config_method, "tr069") },
                    ]} />
          </Row>
          {isStatic && (
            <>
              <Row label="WAN IP Source">
                <Radios name="wan-ip-source" value={ipSource} onChange={(v) => { setIpSource(v); touch("pool"); }}
                        options={[{ value: "pool", label: "From IP pool" }, { value: "manual", label: "Manual IP" }]} />
              </Row>
              {ipSource === "pool" && (
                <Row label="WAN IP Pool" error={shownPoolError} required
                     hint={pickedPool
                       ? `Next free IP ${pickedPool.next_free_ip ?? "none"} from ${pickedPool.cidr}.`
                       : "Pools are managed in OLT Details under the IP Pool tab."}>
                  {/* Select tetap setinggi field selama pool
                      dimuat atau gagal: teks pendek lama membuat
                      tinggi modal melompat (putaran 125). */}
                  <Select value={poolId} onChange={setPoolId} label="WAN IP Pool" placeholder="Select pool…" disabled={pools.isPending || pools.isError}
                          ariaDescribedBy={pools.isPending || pools.isError || pools.data?.truncated ? "onu-mode-pool-note" : undefined}>
                    {wanPools.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name} · {p.cidr} · free {p.free_addresses}
                      </option>
                    ))}
                  </Select>
                  <FilterStateNote id="onu-mode-pool-note" loading={pools.isPending} error={pools.isError ? "Failed to load WAN IP pool." : null} onRetry={() => pools.refetch()} retryBusy={pools.isFetching} label="WAN IP Pool" truncated={listTruncation(pools.data)} />
                </Row>
              )}
              {ipSource === "manual" && (
                <>
                <Row label="WAN IP Address" error={touched.ip ? ipError : undefined} required>
                  <input className={monoField} value={ip} inputMode="decimal" spellCheck={false} autoComplete="off"
                         aria-label="WAN IP Address" placeholder="Example: 10.0.0.2" onBlur={() => touch("ip")}
                         onChange={(e) => setIp(e.target.value.trim())} />
                </Row>
                <Row label="Subnet mask" error={touched.subnet ? subnetError : undefined} required
                     hint={init.subnet === "" && init.gateway === "" ? "No saved subnet and gateway have been read from the device yet. Enter them to save static changes." : undefined}>
                  <input className={monoField} value={subnet} inputMode="decimal" spellCheck={false} autoComplete="off"
                         aria-label="Subnet mask" placeholder="Example: 255.255.255.0" onBlur={() => touch("subnet")}
                         onChange={(e) => setSubnet(e.target.value.trim())} />
                </Row>
                <Row label="Gateway" error={touched.gateway ? gatewayError : undefined} required>
                  <input className={monoField} value={gateway} inputMode="decimal" spellCheck={false} autoComplete="off"
                         aria-label="Gateway" placeholder="Example: 10.0.0.1" onBlur={() => touch("gateway")}
                         onChange={(e) => setGateway(e.target.value.trim())} />
                </Row>
                </>
              )}
              <Row label="DNS (optional)" error={touched.dns ? dnsError : undefined}
                   hint={dns.trim() === "" ? <Help warn>{init.dns !== "" ? "Clearing DNS removes the device DNS when saving via OMCI; via TR-069 the device DNS is kept." : "No DNS has been read from the device yet. Leaving this empty saves without DNS via OMCI; via TR-069 the device DNS is kept."}</Help>
                     : base.wan_dns_secondary ? <Help>{dns.trim() === init.dns ? `Secondary DNS on the device: ${base.wan_dns_secondary}. It stays while the primary DNS above is unchanged.` : `Secondary DNS on the device: ${base.wan_dns_secondary}. Changing the primary DNS replaces the whole DNS list.`}</Help> : undefined}>
                <input className={monoField} value={dns} inputMode="decimal" spellCheck={false} autoComplete="off"
                       aria-label="DNS" placeholder="Example: 8.8.8.8" onBlur={() => touch("dns")}
                       onChange={(e) => setDns(e.target.value.trim())} />
              </Row>
            </>
          )}
          {isPppoe && (
            <>
              <Row label="PPPoE username" error={touched.user ? userError : undefined} required>
                <input className={monoField} value={user} spellCheck={false} autoComplete="off" autoCapitalize="none" autoCorrect="off" aria-label="PPPoE username" onBlur={() => touch("user")}
                       onChange={(e) => setUser(e.target.value.trim())} />
              </Row>
              <Row label="PPPoE password" error={touched.pass ? passError : undefined} required={!hasStoredPass}
                   hint={hasStoredPass && pass === "" ? passStoredHidden
                     ? "The stored password is kept. It is not shown for your role; leave this empty to keep it, or type a new password to replace it."
                     : "The stored password is kept. Leave this empty to keep it, or type a new password to replace it."
                     : undefined}>
                <PasswordInput label="PPPoE password" value={pass} onChange={(v) => { setPass(v); touch("pass"); }} />
              </Row>
            </>
          )}
          {cfg !== "tr069" && (
          <Row label="WAN Remote Access">
            <Select value={remote} onChange={setRemote} label="WAN Remote Access">
              {REMOTE.map((r) => <option key={r.value} value={r.value} disabled={r.disabled}>{r.label}</option>)}
            </Select>
          </Row>
          )}
        </>
      )}
    </ModalShell>
  );
}
