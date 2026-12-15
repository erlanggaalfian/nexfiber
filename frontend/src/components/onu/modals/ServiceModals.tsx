/** Update Management and VoIP IP, Enable/Disable VoIP, Update IPTV.
 *
 *  Body `mgmt-ip` {mode: inactive|dhcp|static, vlan_id, ip, netmask,
 *  gateway, wan_remote} persis kontrak backend (`build_mgmt_ip_host`:
 *  infrastruktur ip-host 2 di VLAN management) dan `iptv` {enabled}.
 *  Body `voip-enable` HANYA {port}: backend hanya mengirim `voip protocol sip`
 *  (satu-satunya sintaks VoIP yang terbukti di device) dan MENOLAK eksplisit
 *  bila dikirimi nomor/sandi SIP — akun SIP tidak diprovisi lewat CLI OLT karena
 *  tidak ada sintaksnya yang terbukti, jadi modal ini tidak lagi menampilkan
 *  field nomor/sandi yang dulu dikirim lalu dibuang diam-diam.
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { apiList, listTruncation, type IpPool, type Vlan } from "../../../lib/api";
import { FilterStateNote } from "../../crud";
import { NoticeBanner, cidrNetmask, staticTrioErrors, vlanOptionLabel, kindIs } from "../../data";
import { ModalShell, Help, Radios, Row, Select, monoField, type SupportErrProps } from "./ModalShell";
/** Netmask dari panjang prefix CIDR pool memakai helper
 *  bersama (putaran 287): prefix tidak sah jatuh ke /24
 *  hanya untuk tampilan awal pool lama; nilai sah dari
 *  backend selalu terkonversi persis. */
const netmaskOf = (cidr: string): string => cidrNetmask(cidr) ?? "255.255.255.0";


type Common = SupportErrProps & {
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
    current: { mode: string | null; ip: string | null; subnet?: string | null; gateway?: string | null; mgmtVlan: number | null; wanRemote: boolean };
    onSubmit: (body: {
      mode: string; vlan_id?: number; ip?: string; netmask?: string;
      gateway?: string; wan_remote?: boolean;
    }) => void;
  },
) {
  // Bentuk popup SmartOLT: Mode Nonaktif/DHCP/Static, VLAN manajemen,
  // Static mengisi IP + subnet + gateway, Akses Remote WAN.
  /* mgmt_ip_mode null berarti stanza ip-host belum terbaca atau
     bentuknya ambigu (backend menjawab None, bukan inactive):
     bentuk lama melipatnya jadi "inactive" sehingga modal
     mengaku IP manajemen mati dan Save sesudah perubahan lain
     bisa menulis inactive ke device yang belum pernah terbaca
     (kelas cacat boolean null putaran 259). Mode belum terbaca
     tampil "Not read yet" dan Save menuntut pilihan eksplisit. */
  /* Baseline dibekukan saat modal dibuka (putaran 283). */
  const [base] = useState(() => current);
  const initMode = ((): "inactive" | "dhcp" | "static" | "unknown" => {
    const v = (base.mode ?? "").toLowerCase();
    return v === "static" ? "static" : v === "dhcp" ? "dhcp" : v === "inactive" ? "inactive" : "unknown";
  })();
  const [mode, setMode] = useState<"inactive" | "dhcp" | "static" | "unknown">(initMode);
  const [vlanId, setVlanId] = useState<string>("");
  const [ip, setIp] = useState(base.ip ?? "");
  /* Subnet/gateway tersimpan backend (putaran 282) mengisi
     isian; kosong berarti belum pernah terbukti, bukan
     tebakan /24 yang membuat dirty mengaku berubah
     (putaran 273). */
  const initSubnet = base.subnet ?? "";
  const initGateway = base.gateway ?? "";
  const [subnet, setSubnet] = useState(initSubnet);
  const [gateway, setGateway] = useState(initGateway);
  const [wanRemote, setWanRemote] = useState(base.wanRemote ? "yes" : "no");
  /* Trio statis dinilai sebagai kesatuan cerminan
     normalize_static_ipv4 backend (putaran 267): cek
     per-field lama meloloskan mask tidak kontigu, prefix
     /0, nol di depan, gateway di luar subnet, dan IP
     jaringan/broadcast menjadi galat umum sesudah kirim.
     Prefix digit diterima karena backend mengubahnya ke
     bentuk titik sebelum menilai. Gateway wajib pada mode
     static (putaran 179). */
  const trio = mode === "static"
    ? staticTrioErrors(ip, subnet, gateway, { ipLabel: "management IP", gatewayRequired: true, allowPrefixDigits: true })
    : {};
  const subnetOk = !trio.subnet;
  const ipOk = !trio.ip;
  const gatewayOk = !trio.gateway;
  const vlans = useQuery({
    queryKey: ["vlans", oltId],
    queryFn: () => apiList<Vlan>(`/api/vlans?olt_id=${oltId}`),
    /* Penilaian VLAN basi di bawah hanya hidup bila daftarnya
       menyegar selagi modal terbuka (putaran 297, pola modal
       VLAN primer dan Move PON): tanpa ini VLAN yang
       dinonaktifkan operator lain tetap terkirim menjadi
       galat umum sesudah Simpan. */
    refetchInterval: 15_000,
  });
  /* Baris efektif per nomor seperti effective_vlan_by_number
     backend: baris OLT menang atas baris global bernomor
     sama. Tanpa ini nomor yang baris OLT-nya layanan tetap
     ditawarkan sebagai management dari baris globalnya, dan
     dua baris bernomor sama tampil sebagai pilihan ganda
     yang tidak terbedakan (putaran 271). */
  const effectiveVlans = [...(vlans.data?.items ?? [])
    .filter((v) => v.olt_id === oltId || v.olt_id == null)
    .reduce((m, v) => {
      const cur = m.get(v.vlan_id);
      if (!cur || (v.olt_id !== null && cur.olt_id == null)) m.set(v.vlan_id, v);
      return m;
    }, new Map<number, Vlan>()).values()];
  const mgmtVlans = effectiveVlans.filter((v) => v.is_active && kindIs(v.type, "management"));
  /* VLAN management tersimpan yang baris efektifnya kini
     nonaktif, bukan management, atau terhapus: select
     mengaku kosong tanpa sebab. Sebut nomornya di isian
     (putaran 271). */
  /* Daftar VLAN terpotong: VLAN tersimpan di luar baris
     termuat belum tentu basi (putaran 286). */
  const savedVlanStale = base.mgmtVlan != null && !vlans.isPending && !vlans.isError && !vlans.data?.truncated
    && !mgmtVlans.some((v) => v.vlan_id === base.mgmtVlan);
  const effectiveVlan = vlanId
    || String(mgmtVlans.find((v) => v.vlan_id === base.mgmtVlan)?.id ?? "");
  /* VLAN yang dipilih operator bisa dinonaktifkan atau
     berubah tipe sesudah refetch selagi modal terbuka:
     state lama tetap mengirim id matinya menjadi 422
     umum. Nilai terpilih dinilai ulang per render
     (putaran 281). */
  const chosenVlanStale = vlanId !== "" && !vlans.isPending && !vlans.isError && !vlans.data?.truncated
    && !mgmtVlans.some((v) => String(v.id) === vlanId);
  const pools = useQuery({
    queryKey: ["ip-pools", oltId],
    queryFn: () => apiList<IpPool>(`/api/ip-pools?olt_id=${oltId}`),
    /* next_free_ip pool berubah saat operator lain mengambil
       alamat dari pool yang sama: daftar menyegar selagi
       modal terbuka supaya pilihan pool dan alamat bebasnya
       menilai keadaan hidup (putaran 297). */
    refetchInterval: 15_000,
  });
  const mgmtPools = (pools.data?.items ?? []).filter((p) => kindIs(p.kind, "management"));
  // Pool terpilih terkendali seperti pilihan lain: select tak
  // terkendali lama kehilangan nilai tampilannya saat opsi
  // diganti dan tidak ikut dirty (putaran 125).
  const [poolId, setPoolId] = useState("");
  /* IP yang diisi pilihan pool dicatat: alamat bebas itu
     bisa diambil ONU lain selagi modal terbuka, dan isian
     IP yang masih sama persis dengan isian pool lama tidak
     boleh terkirim seolah masih bebas (putaran 297).
     Ketikan manual yang berbeda dari isian pool tidak
     ikut tertahan. */
  const [poolIp, setPoolIp] = useState("");
  const pickedPool = mgmtPools.find((p) => String(p.id) === poolId);
  const poolGone = poolId !== "" && !pools.isPending && !pools.isError && !pools.data?.truncated
    && pickedPool === undefined;
  const poolIpTaken = pickedPool !== undefined && poolIp !== "" && ip.trim() === poolIp
    && pickedPool.next_free_ip !== poolIp;
  // Galat isian tampil sesudah isian disentuh (blur) atau sesudah
  // pool dipilih: modal yang dibuka pada mode static lama langsung
  // menuduh IP/gateway kosong sebelum operator mengetik apa pun
  // (putaran 253). Alasan Simpan mati tetap disebut lewat
  // disabledReason supaya keadaan tidak terbaca diam.
  const [touched, setTouched] = useState<Record<string, boolean>>({});
  const touch = (k: string) => setTouched((p) => (p[k] ? p : { ...p, [k]: true }));
  const pickPool = (id: string) => {
    setPoolId(id);
    const pool = mgmtPools.find((p) => String(p.id) === id);
    if (!pool) return;
    setPoolIp(pool.next_free_ip ?? "");
    if (pool.next_free_ip) setIp(pool.next_free_ip);
    setSubnet(netmaskOf(pool.cidr));
    /* Pool tanpa gateway tidak boleh mewarisi gateway pool
       sebelumnya: gateway lama itu bukan milik pool ini dan
       trio statis bisa lolos dengan gateway asing
       (putaran 271). */
    setGateway(pool.gateway ?? "");
  };
  /* Dirty dari trio efektif ternormalisasi (putaran 283):
     subnet prefix digit 24 sama dengan tersimpan
     255.255.255.0, dan memilih pool yang mengisi trio
     sama persis bukan perubahan; poolId saja bukan
     perubahan. */
  const normSubnet = (v: string) => {
    const t = v.trim();
    return /^\d+$/.test(t) && Number(t) <= 32 ? netmaskOf(`0.0.0.0/${t}`) : t;
  };
  /* Konflik suntingan bersamaan (putaran 289): nilai hidup
     berubah sejak modal dibuka pada field yang operator ubah. */
  const liveMode = ((): "inactive" | "dhcp" | "static" | "unknown" => {
    const v = (current.mode ?? "").toLowerCase();
    return v === "static" ? "static" : v === "dhcp" ? "dhcp" : v === "inactive" ? "inactive" : "unknown";
  })();
  const conflict = (mode !== initMode && liveMode !== initMode && liveMode !== mode)
    || (mode === "static" && ip.trim() !== (base.ip ?? "").trim() && (current.ip ?? "").trim() !== (base.ip ?? "").trim() && (current.ip ?? "").trim() !== ip.trim())
    || (mode === "static" && gateway.trim() !== initGateway.trim() && (current.gateway ?? "").trim() !== initGateway.trim() && (current.gateway ?? "").trim() !== gateway.trim())
    || (mode !== "inactive" && wanRemote !== (base.wanRemote ? "yes" : "no") && current.wanRemote !== base.wanRemote && (current.wanRemote ? "yes" : "no") !== wanRemote);
  const dirty = mode !== initMode
    || (mode !== "inactive" && effectiveVlan !== String(mgmtVlans.find((v) => v.vlan_id === base.mgmtVlan)?.id ?? ""))
    || (mode === "static" && (ip.trim() !== (base.ip ?? "").trim()
      || normSubnet(subnet) !== normSubnet(initSubnet)
      || gateway.trim() !== initGateway.trim()))
    || (mode !== "inactive" && wanRemote !== (base.wanRemote ? "yes" : "no"));
  /* IP kosong pada mode static disebut wajib, bukan hanya format
     salah: sebelumnya Simpan mati tanpa galat apa pun di isian IP
     (putaran 71). */
  const ipError = mode === "static"
    ? ip.trim() === "" ? "IP address is required." : trio.ip
    : undefined;
  const subnetError = mode === "static"
    ? subnet.trim() === "" ? "Subnet is required." : trio.subnet
    : undefined;
  const gatewayError = mode === "static"
    ? gateway.trim() === "" ? "Gateway is required for Static mode." : trio.gateway
    : undefined;
  return (
    <ModalShell title="Management IP" action="Save" {...c} dirty={dirty}
                disabled={!dirty || mode === "unknown" || (mode !== "inactive" && (!effectiveVlan || chosenVlanStale))
                  || (mode === "static" && (!ipOk || !subnetOk || !gatewayOk || poolIpTaken))}
                /* Sebab kaki hanya yang belum tampil (putaran 591,
                   pola drawer putaran 590): mode belum terbaca,
                   VLAN terpilih basi, dan VLAN tersimpan basi
                   tampil sebagai galat isian, IP pool yang diambil
                   sebagai banner, memuat, gagal, dan daftar VLAN
                   terpotong sebagai nota isian, dan tidak ada VLAN
                   management sebagai teks badan. Yang tinggal di
                   kaki belum memilih VLAN management dan trio
                   statis yang galat isiannya belum tampil karena
                   belum disentuh. Penahan Save tetap rantai
                   penuh. */
                disabledReason={mode !== "inactive" && !effectiveVlan && !vlans.isPending && !vlans.isError
                    && mgmtVlans.length > 0 && !(savedVlanStale && vlanId === "")
                  ? "Select a management VLAN first."
                  : mode === "static" && ((!ipOk && !touched.ip) || (!subnetOk && !touched.subnet) || (!gatewayOk && !touched.gateway))
                    ? "Complete the static IP fields first."
                    : undefined}
                onSubmit={() => onSubmit(mode === "inactive"
                  ? { mode }
                  : {
                      mode, vlan_id: Number(effectiveVlan),
                      ip: mode === "static" ? ip.trim() : undefined,
                      netmask: mode === "static" ? subnet.trim() : undefined,
                      gateway: mode === "static" ? gateway.trim() : undefined,
                      wan_remote: wanRemote === "yes",
                    })}>
      {conflict && (
        <NoticeBanner tone="warn" role="status" className="mb-4">
          This ONU changed on the server while you were editing. Saving will overwrite that change with the values below.
        </NoticeBanner>
      )}
      <Row label="Mode" error={mode === "unknown" ? "The current management mode has not been read from the device yet. Select a mode to write." : undefined}>
        <Select value={mode} onChange={(v) => setMode(v as typeof mode)} label="Mode" autoFocus>
          {mode === "unknown" && <option value="unknown" disabled>Not read yet</option>}
          <option value="inactive">Inactive</option>
          <option value="dhcp">DHCP</option>
          <option value="static">Static</option>
        </Select>
      </Row>
      {(mode === "dhcp" || mode === "static") && (
        <>
          <Row label="VLAN" error={chosenVlanStale
            ? "The selected VLAN is no longer an active management VLAN. Select another VLAN."
            : savedVlanStale && vlanId === ""
              ? `Saved management VLAN ${base.mgmtVlan} is no longer an active management VLAN on this OLT. Select another VLAN.` : undefined}>
            {/* Select tetap setinggi field selama VLAN dimuat
                atau gagal (putaran 125). */}
            <Select value={effectiveVlan} onChange={setVlanId} label="VLAN" placeholder="Select VLAN…" mono disabled={vlans.isPending || vlans.isError}
                    ariaDescribedBy={vlans.isPending || vlans.isError || vlans.data?.truncated ? "onu-mgmt-vlan-note" : undefined}>
              {mgmtVlans.map((v) => (
                <option key={v.id} value={v.id}>VLAN {vlanOptionLabel(v.vlan_id, v.name)}</option>
              ))}
            </Select>
            <FilterStateNote id="onu-mgmt-vlan-note" loading={vlans.isPending} error={vlans.isError ? "Failed to load VLANs." : null} onRetry={() => vlans.refetch()} retryBusy={vlans.isFetching} label="VLAN" truncated={listTruncation(vlans.data)} />
            {!vlans.isPending && !vlans.isError && mgmtVlans.length === 0 && !vlans.data?.truncated && (
              <p className="mt-1.5 text-sm text-muted">
                There is no management-type VLAN on this OLT yet. Mark one first on the OLT VLAN page.
              </p>
            )}
          </Row>
          {mode === "static" && (
            <>
              <Row label="Take from management pool" hint="Fills in the next free IP, subnet, and pool gateway.">
                <Select value={poolId} onChange={pickPool} label="Management pool" placeholder="Select pool…" disabled={pools.isPending || pools.isError}
                        ariaDescribedBy={pools.isPending || pools.isError || pools.data?.truncated ? "onu-mgmt-pool-note" : undefined}>
                  {mgmtPools.map((p) => (
                    /* Pool tanpa alamat bebas berikutnya
                       (next_free_ip kosong, termasuk saat
                       free_addresses masih > 0 karena alamat
                       jaringan/broadcast tercatat) tidak bisa
                       mengisi IP: mati berlabel, bukan pilihan
                       yang diam-diam hanya mengisi subnet
                       (putaran 271). */
                    <option key={p.id} value={p.id} disabled={!p.next_free_ip}>
                      {p.name} · {p.cidr} · free {p.free_addresses}{p.next_free_ip ? "" : " (no free address)"}
                    </option>
                  ))}
                </Select>
                <FilterStateNote id="onu-mgmt-pool-note" loading={pools.isPending} error={pools.isError ? "Failed to load management pool." : null} onRetry={() => pools.refetch()} retryBusy={pools.isFetching} label="Management pool" truncated={listTruncation(pools.data)} />
                {poolGone && (
                  <NoticeBanner tone="warn" role="status" className="mt-2">
                    The selected pool no longer appears in the list. The IP, subnet, and gateway below stay as manual values; review them before saving.
                  </NoticeBanner>
                )}
                {poolIpTaken && (
                  <NoticeBanner tone="warn" role="status" className="mt-2">
                    The free IP this pool filled in was taken by another ONU. Select the pool again to fill the next free IP, or enter an IP manually.
                  </NoticeBanner>
                )}
                {/* Pool management di luar baris termuat belum
                    tentu tidak ada saat daftar terpotong:
                    catatan daftar tak lengkap di atasnya yang
                    berbicara, bukan vonis kosong ini
                    (putaran 311). */}
                {!pools.isPending && !pools.isError && mgmtPools.length === 0 && !pools.data?.truncated && (
                  <p className="mt-1.5 text-sm text-muted">There is no management pool for this OLT yet. Enter the IP address manually below.</p>
                )}
              </Row>
              <Row label="IP Address" error={touched.ip ? ipError : undefined} required>
                <input className={monoField} value={ip} autoComplete="off" aria-label="IP Address" inputMode="decimal" spellCheck={false}
                       placeholder="Example: 192.168.1.100" onBlur={() => touch("ip")}
                       onChange={(e) => setIp(e.target.value.trim())} />
              </Row>
              <Row label="Subnet" hint={initSubnet === "" ? "No saved subnet has been read from the device yet. Enter it explicitly, as a netmask or prefix, e.g. 255.255.255.0 or 24." : "Enter as a netmask or prefix, e.g. 255.255.255.0 or 24."} error={touched.subnet ? subnetError : undefined} required>
                <input className={monoField} value={subnet} autoComplete="off" aria-label="Subnet" inputMode="decimal" spellCheck={false} onBlur={() => touch("subnet")}
                       onChange={(e) => setSubnet(e.target.value.trim())} />
              </Row>
              <Row label="Gateway" hint="Required for Static mode." error={touched.gateway ? gatewayError : undefined} required>
                <input className={monoField} value={gateway} autoComplete="off" aria-label="Gateway" inputMode="decimal" spellCheck={false}
                       placeholder="Example: 192.168.1.1" onBlur={() => touch("gateway")}
                       onChange={(e) => setGateway(e.target.value.trim())} />
              </Row>
            </>
          )}
          <Row label="WAN Remote Access">
            <Select value={wanRemote} onChange={setWanRemote} label="WAN Remote Access">
              <option value="no">Inactive</option>
              <option value="yes">Active</option>
            </Select>
          </Row>
        </>
      )}
      <Help>
        Management IP is used for remote ONU access via the web. The VLAN must
        be marked as management on the OLT VLAN page. WAN Remote Access
        opens ONU access from the outside internet.
      </Help>
    </ModalShell>
  );
}

export function VoipEnableModal(
  { port, onSubmit, ...c }:
  Common & {
    port: number;
    onSubmit: (body: { port: number; mode: "enable" | "disable" }) => void;
  },
) {
  // Keadaan VoIP tidak terbaca dari OLT (tidak ada sumber bacanya),
  // jadi modal ini menjalankan aksi yang dipilih operator, bukan menebak
  // keadaan kini. Sebelumnya hanya Aktifkan yang terjangkau: sesudah VoIP
  // aktif tidak ada jalan mematikannya dari UI padahal backend mendukung
  // voip-disable.
  const [mode, setMode] = useState<"enable" | "disable">("enable");
  return (
    <ModalShell title="VoIP Service" action={mode === "enable" ? "Enable" : "Disable"}
                warn={mode === "disable"} {...c}
                onSubmit={() => onSubmit({ port, mode })}>
      <Row label="Action">
        <Radios name="voip-mode" value={mode} onChange={setMode} autoFocus
                options={[
                  { value: "enable", label: "Enable" },
                  { value: "disable", label: "Disable" },
                ]} />
      </Row>
      <Help>
        The VoIP state cannot be read from the OLT, so the option above
        runs the selected action. The OLT command sets the VoIP protocol
        for the ONU (voip protocol sip) and does not select a POTS port,
        so no port choice is offered. SIP accounts (number and password) are not provisioned
        via the OLT CLI because their syntax has not been proven, so those fields are intentionally
        not shown.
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
  // tidak dipakai: itu akan terbaca sebagai keadaan device.
  const [mode, setMode] = useState<"enable" | "disable">("enable");
  return (
    <ModalShell title="IPTV Service" action={mode === "enable" ? "Enable" : "Disable"}
                warn={mode === "disable"} {...c}
                onSubmit={() => onSubmit({ enabled: mode === "enable" })}>
      <Row label="Action">
        <Radios name="iptv-mode" value={mode} onChange={setMode} autoFocus
                options={[
                  { value: "enable", label: "Enable" },
                  { value: "disable", label: "Disable" },
                ]} />
      </Row>
      <Help>
        The IPTV state of this ONU cannot be read from the OLT, so the option above
        runs the selected action.
      </Help>
    </ModalShell>
  );
}
