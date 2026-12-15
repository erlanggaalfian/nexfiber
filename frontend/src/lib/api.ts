const TOKEN_KEY = "token";

export const getToken = () => localStorage.getItem(TOKEN_KEY);
export const setToken = (t: string | null) =>
  t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY);

export class ApiError extends Error {
  status: number;
  /** Id job aktif dari respons 409 konflik job: pemanggil bisa menonton
   *  job itu alih-alih menampilkan galat mentah ke pengguna. */
  activeJobId?: number;
  constructor(status: number, message: string, activeJobId?: number) {
    super(message);
    this.status = status;
    this.activeJobId = activeJobId;
  }
}

/** Teks galat tampil dari nilai error apa pun: pesan Error apa adanya,
 *  cadangan jujur bila bukan Error. Satu sumber untuk tab Detail OLT
 *  (sebelumnya dua salinan lokal dengan cadangan berbeda). */
export const errText = (e: unknown, fallback = "Failed") =>
  e instanceof Error ? e.message : fallback;

/** Label Indonesia untuk nama field yang muncul di galat validasi 422.
 *  Field yang tidak dikenal ditampilkan apa adanya (lebih jujur daripada
 *  ditebak), pesan backend sendiri sudah berbahasa Indonesia. */
const FIELD_LABEL: Record<string, string> = {
  name: "Name", full_name: "Name", customer_name: "Customer Name",
  username: "Username", cli_username: "Username CLI",
  model: "Model", host: "Host", gateway: "Gateway", cidr: "CIDR",
  code: "Code", external_id: "External ID", sip_server: "SIP Server",
  sip_port: "SIP Port", codecs: "Codec", ntp_servers: "NTP Servers",
  vlan_id: "VLAN", speed_kbps: "Speed", vendor: "Vendor",
  latitude: "Latitude", longitude: "Longitude", zone_id: "Zone",
  splitter_id: "Splitter", onu_type_id: "ONU Type", olt_id: "OLT",
  download_profile: "Download Profile", upload_profile: "Upload Profile",
  snmp_community: "SNMP Community", snmp_version: "SNMP Version",
  cli_port: "CLI Port", snmp_port: "SNMP Port", password: "Password",
  current_password: "Current Password", new_password: "New Password",
};

/** Pesan bawaan Pydantic yang berbahasa Inggris diterjemahkan seperlunya;
 *  pesan validator backend (sudah Indonesia) dibiarkan apa adanya. */
function validationMsg(msg: string): string {
  const clean = msg.replace(/^Value error,\s*/, "");
  const atLeast = clean.match(/^String should have at least (\d+) characters?$/);
  if (atLeast) return Number(atLeast[1]) <= 1 ? "Required" : `Minimum ${atLeast[1]} characters`;
  const atMost = clean.match(/^String should have at most (\d+) characters?$/);
  if (atMost) return `Maximum ${atMost[1]} characters`;
  if (/^String should match pattern/.test(clean)) return "Invalid format";
  if (/^Input should be a valid integer/.test(clean)) return "Must be a whole number";
  if (/^Input should be a valid number/.test(clean)) return "Must be a number";
  if (/^Field required$/.test(clean)) return "Required";
  /* Surogat tunggal hasil tempel ditolak Pydantic sebagai
     string_unicode (backend 288): nyatakan sebagai karakter
     tidak sah, bukan jargon parser (putaran 289). */
  if (/unable to parse raw data as a unicode string/.test(clean)) return "Must not contain invalid characters";
  return clean;
}

function detailText(detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((d) => {
      // loc bisa berakhir dengan indeks angka (field daftar): ambil segmen
      // string terakhir supaya labelnya tetap nama field, bukan "0".
      const field = [...(d.loc ?? [])].reverse().find((x) => typeof x === "string" && x !== "body");
      const msg = validationMsg(String(d.msg ?? ""));
      return field ? `${FIELD_LABEL[field] ?? field}: ${msg}` : msg;
    }).join("; ");
  }
  return "";
}

/** Arahkan ke login. Sesudah masuk pengguna selalu mendarat di Dashboard
 *  (keputusan pemilik 2026-12-03), jadi halaman asal tidak dibawa. */
function redirectToLogin() {
  setToken(null);
  if (location.pathname !== "/login") location.assign("/login");
}

/** Baca body error sekali: JSON bila bisa diparse, sonst teks terpotong 200 karakter.
 *  Sebelumnya body non-JSON dibuang dan hanya tersisa "HTTP <status> dari API". */
async function errorInfo(res: Response): Promise<{ message: string; activeJobId?: number }> {
  const text = await res.text().catch(() => "");
  try {
    const body = JSON.parse(text) as { detail?: unknown; active_job_id?: unknown };
    return {
      message: detailText(body.detail) || `HTTP ${res.status} from the API`,
      activeJobId: typeof body.active_job_id === "number" ? body.active_job_id : undefined,
    };
  } catch {
    return { message: text.trim().slice(0, 200) || `HTTP ${res.status} from the API` };
  }
}

/** Satu jalur fetch terautentikasi untuk api(), apiList(), dan
 *  download(): token, 401 ke login, dan bentuk galat yang sama
 *  tidak ditulis ulang per pemanggil. Mengembalikan Response
 *  mentah supaya pemanggil yang butuh header (X-Total-Count,
 *  Content-Disposition) membacanya dari sumber yang sama. */
async function request(path: string, init: RequestInit & { json?: unknown } = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = getToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  if (init.json !== undefined) headers.set("Content-Type", "application/json");
  let res: Response;
  try {
    res = await fetch(path, {
      ...init,
      headers,
      body: init.json !== undefined ? JSON.stringify(init.json) : init.body,
    });
  } catch {
    throw new ApiError(0, "The API could not be reached");
  }
  // 401 dari change-password berarti password lama salah, bukan sesi
  // berakhir: token masih sah, jadi jangan tendang ke login —
  // formulir menampilkan pesan galatnya di tempat (putaran 247).
  if (res.status === 401 && token && path !== "/api/auth/change-password") redirectToLogin();
  if (!res.ok) {
    const info = await errorInfo(res);
    throw new ApiError(res.status, info.message, info.activeJobId);
  }
  return res;
}

export async function api<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const res = await request(path, init);
  return res.status === 204 ? (undefined as T) : res.json();
}

/** Teks dari endpoint terautentikasi lewat jalur request
 *  bersama (putaran 287): fetch mentah lama melewati
 *  penanganan 401 ke login dan bentuk galat bersama. */
export async function apiText(path: string, init: RequestInit & { json?: unknown } = {}): Promise<string> {
  const res = await request(path, init);
  return res.status === 204 ? "" : res.text();
}

/** Total ter-scope dari header X-Total-Count; null bila header
 *  tidak ada atau tidak terbaca sebagai angka. Satu pembaca
 *  untuk daftar master (apiList) dan ekspor (download) supaya
 *  aturan sahnya tidak menyimpang antar pemanggil. */
export function totalCountFrom(headers: Headers): number | null {
  const raw = headers.get("X-Total-Count");
  if (raw === null) return null;
  const total = Number(raw);
  return Number.isFinite(total) ? total : null;
}

/** Daftar master backend (putaran 286): badan tetap daftar
 *  polos, tetapi respons terplafon 5.000 baris dan header
 *  X-Total-Count menyatakan total ter-scope sebenarnya.
 *  `truncated` benar bila total melebihi baris yang diterima:
 *  daftar yang tampil tidak utuh dan permukaan yang
 *  menampilkannya wajib menandainya, bukan mengaku lengkap. */
export type MasterList<T> = { items: T[]; total: number | null; truncated: boolean };

export async function apiList<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<MasterList<T>> {
  const res = await request(path, init);
  const items = (res.status === 204 ? [] : await res.json()) as T[];
  const total = totalCountFrom(res.headers);
  return { items, total, truncated: total !== null && total > items.length };
}

/** Pasangan angka terpotong untuk nota pilihan (FilterStateNote,
 *  MultiFilter): null berarti daftar utuh atau total tidak
 *  diketahui, jadi tidak ada nota. Satu penurun supaya tiap
 *  pemanggil tidak menulis ulang syarat total > baris. */
export const listTruncation = <T,>(list: MasterList<T> | undefined): { shown: number; total: number } | null =>
  list?.truncated && list.total !== null ? { shown: list.items.length, total: list.total } : null;

/** Respons objek yang membawa header X-Total-Count di samping
 *  badannya (daftar tunnel VPN putaran 288: badannya objek
 *  VpnList, bukan daftar polos, jadi apiList tidak cocok).
 *  Header dibaca lewat totalCountFrom yang sama supaya aturan
 *  sahnya tidak menyimpang dari daftar master. */
export async function apiWithTotal<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<{ data: T; total: number | null }> {
  const res = await request(path, init);
  const data = (res.status === 204 ? undefined : await res.json()) as T;
  return { data, total: totalCountFrom(res.headers) };
}

/** Cap pindai sukses agregat dari header X-Last-Scan-At (putaran
 *  296): cap per baris last_scan_at tidak terbawa saat antrean
 *  pending kosong, jadi label Last scan membaca header ini
 *  sebagai cadangan. Null bila header absen atau tidak terbaca
 *  sebagai tanggal. */
export function lastScanAtFrom(headers: Headers): string | null {
  const raw = headers.get("X-Last-Scan-At");
  if (raw === null || raw === "") return null;
  return Number.isFinite(Date.parse(raw)) ? raw : null;
}

export async function apiWithLastScan<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<{ data: T; lastScanAt: string | null }> {
  const res = await request(path, init);
  const data = (res.status === 204 ? undefined : await res.json()) as T;
  return { data, lastScanAt: lastScanAtFrom(res.headers) };
}

/** Seluruh antrean pending satu cakupan OLT (putaran 298):
 *  endpoint berpaginasi limit 1000, halaman berikutnya diambil
 *  ber-offset sampai halaman pendek tiba, supaya antrean di
 *  atas 1000 baris tidak terpotong diam-diam. Satu sumber
 *  untuk daftar Unconfigured dan formulir Authorize: bentuk
 *  lama Authorize membaca satu halaman bawaan saja, jadi ONU
 *  sasaran di luar 1000 baris pertama terbaca hilang dan
 *  kirimannya terhalang vonis palsu. Baris yang bergeser
 *  antar halaman didupe per OLT+serial; cap pindai agregat
 *  adalah yang terbaru dari semua halaman. */
export async function fetchAllPending(oltId: string): Promise<{ rows: PendingOnu[]; lastScanAt: string | null }> {
  const all: PendingOnu[] = [];
  const seen = new Set<string>();
  let lastScanAt: string | null = null;
  for (let offset = 0; ; offset += 1000) {
    const page = await apiWithLastScan<PendingOnu[]>(`/api/onus/pending${qs({ olt_id: oltId, limit: 1000, offset })}`);
    if (page.lastScanAt !== null && (lastScanAt === null || page.lastScanAt > lastScanAt)) lastScanAt = page.lastScanAt;
    for (const r of page.data) {
      const key = `${r.olt_id}:${r.serial_number}`;
      if (!seen.has(key)) { seen.add(key); all.push(r); }
    }
    if (page.data.length < 1000) return { rows: all, lastScanAt };
  }
}

export const qs = (params: Record<string, string | number | undefined | null>) => {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  const s = p.toString();
  return s ? `?${s}` : "";
};

/** Query string yang mengulang kunci untuk nilai banyak (`?signal=weak&signal=los`),
 *  bentuk yang dipahami FastAPI untuk parameter list. */
export const qsMulti = (params: Record<string, string | number | string[] | undefined | null>) => {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (Array.isArray(v)) v.forEach((item) => item !== "" && p.append(k, String(item)));
    else if (v !== undefined && v !== null && v !== "") p.set(k, String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : "";
};

/** Download file dari endpoint yang butuh Authorization — <a href> biasa tidak mengirim token.
 *  Menangani 401 sama seperti api(): token dibersihkan dan pengguna diarahkan ke login,
 *  bukan dibiarkan dengan token basi dan pesan error generik. */
export type DownloadResult = { name: string; truncated: boolean; total: number | null };

export async function download(path: string, fallbackName: string): Promise<DownloadResult> {
  const res = await request(path);
  const name = /filename="([^"]+)"/.exec(res.headers.get("Content-Disposition") ?? "")?.[1];
  const url = URL.createObjectURL(await res.blob());
  const a = document.createElement("a");
  a.href = url;
  a.download = name ?? fallbackName;
  document.body.append(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  /* Nama aktual dikembalikan supaya nota pemanggil menyebut
     berkas yang benar-benar terunduh, bukan nama fallback
     (putaran 272). Header pemotongan ekspor backend ikut
     dikembalikan: berkas terpotong lama dinotakan selesai
     tuntas (putaran 282). */
  return {
    name: name ?? fallbackName,
    truncated: res.headers.get("X-Truncated") === "true",
    total: totalCountFrom(res.headers),
  };
}

export type Role = "superadmin" | "admin" | "user";
export type Me = {
  id: number; username: string; full_name: string; role: Role; admin_id: number | null; must_change_password: boolean;
};

export type Olt = {
  id: number; name: string; host: string; vendor: string; model: string;
  firmware_version: string | null; cli_protocol: string; cli_port: number;
  /** Username CLI dari daftar dan detail kini termasker backend.
   *  Jangan jadikan nilai ini isian awal form edit. */
  cli_username: string;
  snmp_port: number; snmp_version: string; pon_port_count: number; max_onu_per_port: number; location: string | null;
  status: string; last_sync_at: string | null; health_cli_at?: string | null;
  health_snmp_at?: string | null; last_error: string | null; is_active: boolean;
  owner_id: number;
};

export type PonPort = {
  id: number; slot: number; port: number; ifindex: number | null; oper_state: string | null;
  onu_count: number; capacity: number;
  /** Indeks ONU terpakai 1..capacity (definisi gerbang penuh
   *  backend `_pon_index_full`, putaran 280): gerbang Move memakai
   *  field ini, bukan `onu_count` mentah. */
  used_index_count: number; last_sync_at: string | null;
  description: string | null; admin_state: string | null; tx_power_dbm: number | null;
  temperature_c: number | null; online_count: number; avg_rx_dbm: number | null;
  max_onus: number | null;
};

export type IpPool = {
  id: number; name: string; cidr: string; kind: "wan" | "management"; olt_id: number | null;
  gateway: string | null; note: string | null; total_addresses: number;
  used_addresses: number; free_addresses: number; next_free_ip: string | null;
};

export type RemoteAcl = {
  id: number; name: string; cidr: string; purpose: "wan" | "management";
  olt_id: number | null; note: string | null;
};

export type VoipProfile = {
  id: number; name: string; sip_server: string; sip_port: number; codecs: string[];
  olt_id: number | null; is_default: boolean; note: string | null;
};

export type OltSettings = {
  id: number; name: string; host: string; model: string; cli_port: number; snmp_port: number;
  /** Username CLI termasker dari endpoint settings. Nilai mentah
   *  tidak pernah dikirim ke frontend. */
  cli_username_masked?: string; has_cli_password: boolean; has_cli_enable_password: boolean; has_snmp_community: boolean;
  has_snmp_community_rw: boolean; max_onu_per_port: number; signal_warn_dbm: number;
  signal_critical_dbm: number; reject_below_dbm: number | null; ntp_servers: string[];
  iptv_enabled: boolean; max_igmp_channels: number | null; snmp_traps_enabled: boolean;
  connection_note: string | null;
};

export type AdvancedSettings = {
  polling_status_seconds: number; polling_metadata_seconds: number; polling_optical_seconds: number;
  polling_unconfigured_seconds: number; traffic_sample_minutes: number;
  auto_save_config_enabled: boolean; auto_save_config_minutes: number;
  auto_delete_missing_enabled: boolean; requires_worker_restart: boolean;
};

/** Satu kartu/board OLT (olts.cards JSONB), tab Konfigurasi Detail OLT. */
export type OltCard = {
  slot: number; cfg_type: string | null; real_type: string | null; port_count: number | null;
  hardware_version: string | null; software_version: string | null; status: string | null;
  cpu_pct: number | null; ram_pct: number | null;
};

/** GET /api/olts/{id}/detail — seluruh halaman Detail OLT dalam satu panggilan (PRD 3.4.7). */
export type OltDetail = Olt & {
  owner_id: number; owner_name: string; access_user_ids: number[]; onu_count: number;
  onu_by_status: Record<string, number>;
  cpu_pct: number | null; ram_pct: number | null; temperature_c: number | null;
  uptime_seconds: number | null; software_version: string | null;
  sys_name: string | null; sys_location: string | null;
  cards: OltCard[]; pon_ports: PonPort[]; uplink_ports: string[];
  /* Kartu JSONB tidak valid yang dilewati backend (putaran 322):
     daftar cards kosong/parsial bisa berarti kartu terbaca
     tetapi rusak, bukan belum terbaca. */
  cards_invalid_count?: number;
};

/** Satu port uplink dibaca live dari OLT (tab Interfaces, PRD 3.4.7). */
export type OltInterface = {
  name: string; media: string | null; pvid: number | null; auto_nego: string | null;
  speed: string | null; duplex: string | null; flow_ctrl: string | null;
  admin_status: string | null; link: string | null;
  description: string | null; mtu: number | null; mode: string | null;
  tagged_vlans: string | null; untagged_vlans: string | null;
  /** Speed terukur saat tautan up (Mbps); smartgroup = gabungan anggota aktif. */
  actual_speed_mbps: number | null;
  kind: "physical" | "smartgroup";
  lacp_group: number | null; lacp_mode: string | null;
  members: string[] | null;
};

/** Amplop tab Uplink: potret bacaan terakhir tampil seketika,
 *  `refreshing` berarti bacaan live latar belakang berjalan. */
export type OltInterfacesResponse = {
  items: OltInterface[];
  fetched_at: string | null;
  refreshing: boolean;
};

export type RxBucketFilter = "good" | "fair" | "weak" | "critical" | "los";

export type OnuRow = {
  id: number; serial_number: string; name: string | null; customer_name: string | null;
  customer_id: string | null; olt_id: number; olt_name: string; slot: number; port: number;
  onu_index: number | null; onu_type: string | null; status: string; config_state: string;
  admin_state: string | null; rx_power_dbm: number | null; olt_rx_power_dbm: number | null;
  download_profile_name: string | null; upload_profile_name: string | null;
  download_profile_kbps: number | null; upload_profile_kbps: number | null;
  vlan_number: number | null; zone_name: string | null;
  splitter_name: string | null; last_seen_at: string | null; last_down_at: string | null;
  last_down_reason: string | null;
};

export type OnuDetail = OnuRow & {
  pon_port_id: number; description: string | null; address: string | null; phone: string | null;
  contact: string | null; external_id: string | null;
  auth_type: string; loid: string | null; match_state: string | null;
  bias_current_ma: number | null; last_sync_at: string | null;
  /** Keadaan OLT pemilik ONU (online/offline/unreachable) + sinkron
   *  terakhirnya: banner dan penonaktifan aksi device di Detail ONU. */
  olt_status?: string; olt_last_sync_at?: string | null;
  /** OLT diaktifkan operator (putaran 282): false berarti aksi
   *  perangkat ditolak backend 409, jadi Detail ONU menggerbangi
   *  aksi tulis di muka. olt_status membeku saat OLT
   *  dinonaktifkan sehingga tidak bisa menggantikan penanda ini. */
  olt_is_active?: boolean;
  /** Host OLT pemilik (backend putaran 321): label OLT Detail ONU
   *  tampil berhost supaya OLT senama antar-tenant terbedakan
   *  tanpa memuat daftar OLT di halaman detail. */
  olt_host?: string | null;
  /** Trio statis terakhir terbukti (putaran 282) untuk prefill
   *  modal Mode ONU (wan_*) dan Mgmt IP (mgmt_*). Null = belum
   *  pernah terbukti; mode bukan static mengosongkannya. */
  wan_subnet_mask?: string | null; wan_gateway?: string | null; wan_dns?: string | null;
  /** Sisa daftar DNSServers terbukti perangkat sesudah primer
   *  (putaran 284); null = tidak ada sekunder terbukti. */
  wan_dns_secondary?: string | null;
  mgmt_subnet_mask?: string | null; mgmt_gateway?: string | null;
  preset_id: number | null; preset_name: string | null; onu_type_id: number | null;
  registered_by_name: string | null;
  tx_power_dbm: number | null; temperature_c: number | null; voltage_v: number | null;
  distance_m: number | null; mac_address: string | null; ip_address: string | null;
  /** IP dari host laporan ip-host di VLAN NON-management (chip "Setup WAN");
   *  null = belum terbaca / tidak ada host non-management yang bisa dipasangkan. */
  wan_ip_address?: string | null;
  /* IP terakhir diketahui dari CLI atau ACS; true berarti
     sumber terakhir menyatakan basi/nonaktif, chip tetap
     tampil sebagai last known. */
  ip_address_stale?: boolean; wan_ip_address_stale?: boolean;
  vlan_id: number | null; zone_id: number | null; splitter_id: number | null;
  splitter_port: number | null;
  download_speed_profile_id: number | null; upload_speed_profile_id: number | null;
  line_profile_id: string | null; srv_profile_id: string | null;
  /** Metode konfigurasi WAN: omci (CLI) atau tr069 (GenieACS). */
  config_method?: string; tr069_profile_id?: number | null; tr069_profile_name?: string | null; wan_remote_access?: boolean;
  /** Derive WAN dari ACS masih berjalan di latar belakang; ambil ulang detail. */
  wan_derive_pending?: boolean;
  software_version: string | null; hardware_version: string | null;
  onu_mode: string | null; wan_mode: string | null; mgmt_ip_mode: string | null;
  mgmt_vlan?: number | null;
  /** Asal nilai mode di atas: `cli` = terbaca running-config, `default` = tidak ada di
   *  CLI sehingga backend memakai default (`routing` / `webpage`). */
  onu_mode_source?: "cli" | "default" | "tr069"; wan_mode_source?: "cli" | "default" | "tr069";
  pppoe_username: string | null; pppoe_password?: string | null; latitude: number | null; longitude: number | null;
  /** VLAN WAN nyata device (`flow 1 ... vlan N`); null/undefined = tidak dilaporkan OLT. */
  wan_vlan?: number | null;
  registered_at: string | null;
  /** Konfigurasi port terakhir ditulis Nexfiber (bukan hasil baca device).
   *  null/undefined = belum pernah ditulis Nexfiber. */
  port_configs?: {
    eth?: Record<string, { enabled: boolean; mode: string | null; vlan_id: number | null; allowed_vlans: number[]; dhcp: string }>;
    wifi?: Record<string, { enabled: boolean; mode: string | null; vlan_id: number | null; allowed_vlans: number[]; ssid: string | null; auth_mode: string }>;
  } | null;
};

/** Hasil POST /api/onus/bulk — satu job per ONU, jadi hasilnya per serial. */
export type BulkActionResult = {
  items: { serial_number: string; job_id: number | null; error: string | null }[];
  queued: number;
  failed: number;
};

export type Page<T> = { items: T[]; total: number; page: number; size: number };

export type PendingOnu = {
  id: number; olt_id: number; olt_name: string; pon_port_id: number; slot: number; port: number;
  serial_number: string; onu_type: string | null; first_seen_at: string; last_seen_at: string;
  /** Cap pindai unconfigured sukses terakhir untuk OLT baris ini
   * (putaran 294); null = belum ada pindai sukses tercatat. */
  last_scan_at: string | null;
};

export type SignalPoint = {
  sampled_at: string; rx_power_dbm: number | null; tx_power_dbm: number | null;
  olt_rx_power_dbm: number | null; status: string;
};

/** GET /api/onus/{serial}/traffic/history — sampel tersimpan (±5 menit sekali).
 *  bps sudah dihitung backend dari dua sampel berurutan; `null` = laju tidak diketahui
 *  (sampel pertama / counter wrap / sampler sempat berhenti), JANGAN digambar sebagai 0. */
export type TrafficHistoryPoint = {
  sampled_at: string; in_bps: number | null; out_bps: number | null;
};

export type OnuLog = {
  id: number; created_at: string; username: string | null; action: string; success: boolean;
  job_id: number | null;
  /* Daftar log per ONU ramping sejak putaran 39: raw_* selalu null,
     has_raw menandai ada transkrip (teks utuh di GET /api/logs/{id}). */
  raw_command: string | null; raw_output: string | null;
  has_raw: boolean; raw_truncated: boolean;
};

export type Vlan = {
  id: number; olt_id: number | null; vlan_id: number; name: string; type: string;
  description: string | null; gemport: number | null; tag_action: string;
  user_vlan: number | null; uplink_ports: Record<string, string>;
  is_active: boolean;
  /** Keadaan push VLAN OLT dari backend: active, pending, atau failed.
   *  Opsional supaya respons server lama tetap terbaca. */
  push_state?: "active" | "pending" | "failed" | string;
  /** Jalan keluar uplink terbukti untuk OLT tujuan daftar
   *  (putusan require_vlan_egress backend, putaran 283).
   *  Opsional supaya respons server lama tetap terbaca;
   *  hanya false eksplisit yang menggerbangi pilihan. */
  has_egress?: boolean;
  last_push_error?: string | null;
};

export type SpeedProfile = {
  id: number; name: string; direction: "download" | "upload"; speed_kbps: number;
  olt_id: number | null; device_profile_id: string | null;
};

/** Baris tabel Settings -> Speed Profile (GET /api/speed-profiles, Fase B4). */
export type SpeedProfileRow = SpeedProfile & {
  olt_name: string | null; vlan_db_id: number | null; vlan_id: number | null;
  vlan_name: string | null; description: string | null; is_active: boolean; onu_count: number;
};

export type Job = {
  id: number; job_type: string; status: string; priority: number;
  payload: Record<string, unknown>; olt_id: number | null; onu_id: number | null;
  created_by: number | null; attempts: number; max_attempts: number;
  created_at: string; started_at: string | null; finished_at: string | null;
  duration_ms: number | null;
  error_message: string | null; error_code: string | null; result: Record<string, unknown> | null;
};

/** GET /api/users — sama dengan UserOut backend (tidak pernah memuat password_hash). */
export type User = {
  id: number; username: string; full_name: string; role: Role; admin_id: number | null;
  admin_username: string | null; olt_count: number; is_active: boolean;
  must_change_password: boolean; last_login_at: string | null; created_at: string;
};

/** PRD 3.4.15 /logs. */
export type LogCategory = "authorize" | "reboot" | "service" | "delete" | "olt" | "user" | "login";
export type LogRow = {
  id: number; created_at: string; username: string | null; action: string; category: LogCategory;
  olt_id: number | null; olt_name: string | null; onu_id: number | null; onu_serial: string | null;
  entity_type: string; entity_id: string | null; success: boolean;
  /* Daftar Logs membawa raw sebatas 4.000 karakter per field
     (raw_truncated bila dipotong; teks utuh sebatasi 100.000 karakter
     di GET /api/logs/{id}). Aktivitas Dashboard tidak membawa raw
     (raw_* null) tetapi has_raw tetap menandai ada transkripnya. */
  raw_command: string | null; raw_output: string | null;
  has_raw: boolean; raw_truncated: boolean;
};
export type LogPage = { items: LogRow[]; total: number; page: number; size: number };

export type OltRow = Olt & {
  owner_id: number; owner_name: string; access_user_ids: number[];
  onu_count: number; onu_online: number; onu_los: number;
  cpu_pct: number | null; ram_pct: number | null; temperature_c: number | null;
};

export type AttentionOnu = {
  onu_id: number; serial_number: string; customer_name: string | null;
  status: string; admin_state?: string | null;
  kind: "los" | "critical" | "weak" | "powerdown" | "down";
  rx_power_dbm: number | null; last_down_reason: string | null;
  last_down_at?: string | null;
  olt_id: number; olt_name: string; slot: number; port: number;
};

export type Dashboard = {
  olt_by_status: Record<string, number>;
  onu_by_status: Record<string, number>;
  onu_by_signal: Record<string, number>;
  unconfigured: number;
  last_poll_at: string | null;
  olts: OltRow[];
  recent_activity: LogRow[];
  /** Jendela aktivitas terbaru terpotong: kelompok terakhir bisa berlanjut
   *  di luar jendela, jadi hitungan ×N-nya batas bawah (putaran 323). */
  recent_activity_truncated?: boolean;
  attention: AttentionOnu[];
  attention_total?: number;
  /** Hitungan ONU perlu perhatian per jenis (los/down/powerdown/weak/critical). */
  attention_by_kind?: Record<string, number>;
};

export type SystemStatus = {
  worker_alive: boolean;
  worker_heartbeat_at: string | null;
  jobs_pending: number;
  /** Job pending yang menunggu lebih dari 2 menit (macet sungguhan). */
  jobs_stalled?: number;
  last_poll_at: string | null;
};

export type Zone = {
  id: number; owner_id: number; name: string; external_id: string | null;
  latitude: number | null; longitude: number | null; splitter_count: number; onu_count: number;
};

export type OnuType = {
  id: number; pon_type: string; name: string; eth_ports: number; wifi_ssids: number;
  voip_ports: number; catv: boolean; capability: string; allow_custom_profiles: boolean;
  is_active: boolean; onu_count: number; preset_count: number;
};

export type Splitter = {
  id: number; name: string; code: string | null; type: string; ratio: string | null;
  capacity: number | null; zone_id: number | null; zone_name: string | null;
  parent_id: number | null; parent_name: string | null; olt_id: number | null;
  pon_port_id: number | null; location: string | null; latitude: number | null;
  longitude: number | null; insertion_loss_db: number | null; notes: string | null;
  onu_count: number;
};

export type SplitterDetail = Splitter & {
  onus: { id: number; serial_number: string; name: string | null; customer_name: string | null; splitter_port: number | null }[];
};

/** Preset Form Otorisasi (PRD 3.4.4 "Gunakan preset"). */
export type OnuPreset = {
  id: number; owner_id: number; name: string; onu_type_id: number; vlan: number | null;
  onu_count: number;
  download_profile: string | null; upload_profile: string | null;
  onu_mode: "routing" | "bridging"; wan_mode: "webpage" | "dhcp" | "static" | "pppoe";
  zone_id: number | null; splitter_id: number | null;
};
/** TR-069 (GenieACS) — Settings + panel Detail ONU. */
export type Tr069Profile = {
  id: number; name: string; acs_url: string; username: string | null;
  has_password: boolean; periodic_inform_interval: number;
  mgmt_vlan: number | null; mgmt_priority: number;
  vlan_mode: "management" | "internet"; is_default: boolean;
  is_active: boolean; description: string | null;
  created_at: string; updated_at: string;
};

export type Tr069Status = {
  enabled: boolean; cwmp_url: string; nbi_url: string;
  services: Record<string, { name: string; port: number; status: string; http_code: number }>;
  nbi_ok: boolean; device_count: number; online_24h: number;
  faults_count: number; tr069_onu_count: number;
};

export type Tr069DeviceRow = {
  device_id: string; serial_number: string | null; manufacturer: string | null;
  model: string | null; software_version: string | null;
  last_inform: string | null; optical_power: number | null;
  onu_id: number | null; onu_name: string | null; config_method: string | null;
};

export type Tr069Fault = {
  id: string | null; device_id: string | null; code: string | null;
  message: string | null; detail: unknown; timestamp: string | null;
  retries: number | null;
};

export type Tr069DeviceSummary = {
  device_id: string; manufacturer: string | null; model: string | null;
  product_class: string | null; serial_number: string | null;
  software_version: string | null; hardware_version: string | null;
  last_inform: string | null; registered: string | null;
  connection_request_url: string | null;
  periodic_inform_interval: number | null; optical_power: number | null;
  ppp: { index: number; path: string; name: string | null; username: string | null;
         enable?: boolean | null; service_list?: string | null;
         classification?: "internet" | "non_internet" | "unknown";
         connection_status: string | null; external_ip: string | null;
         vlan: unknown; nat: boolean | null;
         connection_type?: string | null; mac?: string | null;
         uptime?: unknown; service_name?: string | null; password?: string | null;
         trigger?: string | null; mru?: unknown; max_mru?: unknown;
         port_mappings?: Tr069PortMapping[] }[];
  ip: { index: number; path: string; name: string | null; connection_type: string | null;
        enable?: boolean | null; service_list?: string | null;
        classification?: "internet" | "non_internet" | "unknown";
        addressing_type: string | null; external_ip: string | null;
        connection_status: string | null; vlan: unknown;
        subnet_mask?: string | null; gateway?: string | null;
        dns?: string | null; mac?: string | null; nat?: boolean | null;
        /* Penanda terbukti kosong dari perangkat (backend
           285): beda dari belum terbaca; backend derive
           mengosongkan simpanan basi berdasar penanda ini. */
        mask_absent?: boolean; gateway_absent?: boolean; dns_absent?: boolean;
        /* Kelengkapan daftar DNS backend 287: false berarti
           daftar tampil hasil saringan token sah saja, dan
           dns_first_valid false berarti primer perangkat
           belum terbukti. */
        dns_complete?: boolean; dns_first_valid?: boolean;
        port_mappings?: Tr069PortMapping[] }[];
  wlan: { index: number; ssid: string | null; enable: boolean | null;
          channel: unknown; auto_channel: boolean | null;
          standard: string | null; ssid_broadcast: boolean | null;
          tx_power: unknown; max_devices: unknown; wmm: boolean | null;
          bssid?: string | null; status?: string | null;
          radio_enabled?: boolean | null; rf_band?: string | null;
          channel_width?: string | null; beacon_type?: string | null;
          wpa_encryption?: string | null; regulatory_domain?: string | null;
          tx_power_supported?: string | null;
          password?: string | null; mac_filter?: boolean | null;
          total_associations?: unknown;
          associated?: { mac: string | null; ip: string | null;
                         signal: unknown; authenticated: unknown }[];
          counters?: Record<string, unknown> }[];
  lan: { ip: string | null; subnet: string | null; dhcp_enable: boolean | null;
         dhcp_start: string | null; dhcp_end: string | null;
         lease_time?: unknown; dns_servers?: string | null;
         ip_routers?: string | null; domain_name?: string | null;
         dhcp_relay?: boolean | null };
  general?: {
    manufacturer: string | null; manufacturer_oui: string | null;
    model: string | null; software_version: string | null;
    hardware_version: string | null; provisioning_code: string | null;
    serial_number: string | null; gpon_serial: string | null;
    cpu_usage: unknown; ram_total_kb: unknown; ram_free_kb: unknown;
    uptime: unknown; data_model: string | null;
    device_type: string | null; access_type: string | null;
    led_switch: boolean | null; device_log: string | null;
  };
  lan_ports?: { index: number; name: string | null; enable: boolean | null;
    status: string | null; mac: string | null; speed: unknown;
    max_bit_rate: unknown; duplex: unknown; duplex_mode: unknown;
    l3_enable: boolean | null; flow_control: boolean | null;
    counters: Record<string, unknown> }[];
  hosts?: { mac: string | null; ip: string | null; hostname: string | null;
    interface_type: string | null; active: unknown;
    address_source: string | null }[];
  security?: {
    ftp_wan?: boolean | null; ftp_lan?: boolean | null;
    http_wan?: boolean | null; http_lan?: boolean | null;
    ssh_wan?: boolean | null; ssh_lan?: boolean | null;
    samba_wan?: boolean | null; samba_lan?: boolean | null;
    telnet_wan?: boolean | null; telnet_lan?: boolean | null;
    icmp_echo?: boolean | null; firewall_level?: string | null;
    ssh_enable: boolean | null; telnet_access: boolean | null;
    telnet_port: unknown; telnet_wan_security: boolean | null;
    cli_username: string | null; mac_filter: boolean | null;
    web_users: { index: number; enable: boolean | null; username: string | null }[];
  };
  fh_acl?: {
    enable: boolean | null; mode: string | null;
    remote_access: boolean | null;
    rules: { index: number; enable: boolean | null;
      start_ip: string | null; end_ip: string | null;
      protocol: string | null; interface: string | null;
      direction: unknown; wan_port: unknown }[];
  } | null;
  voice?: { profile_index: number; line_index: number; path: string;
    status: string | null; enable: boolean | null;
    directory_number: string | null; sip_username: string | null;
    sip_server: string | null; sip_port: unknown; registrar: string | null }[];
  site_survey?: { ssid: string | null; bssid: string | null;
    channel: unknown; signal: unknown; security: string | null;
    standard: string | null }[];
};

export type Tr069PortMapping = {
  index: number; path: string; enabled: boolean | null;
  description: string | null; external_port: unknown;
  external_port_end: unknown; internal_port: unknown;
  internal_client: string | null; protocol: string | null;
  remote_host: string | null; lease_duration: unknown;
};

export type OnuTr069 = {
  onu_id: number; serial_number: string; config_method: string;
  profile: Tr069Profile | null; device: Tr069DeviceSummary | null;
  acs_error: string | null;
  /** Cap waktu ACS (epoch ms) per path bagian panel untuk refresh
      cerdas; null berarti bagian itu belum pernah dimuat. */
  section_timestamps?: Record<string, number | null>;
};

/** VPN Tunnels (OpenVPN MikroTik). */
export type VpnTunnel = {
  id: number; username: string; routes: string[]; status: string;
  client_ip: string | null; tunnel_ip: string | null;
  last_seen_at: string | null; cert_issued_at: string | null;
  bytes_in: number | null; bytes_out: number | null;
  created_at: string; updated_at: string;
};

export type VpnList = {
  subnet: string; server_host: string; port: number; enabled: boolean;
  total: number; connected: number; disconnected: number;
  /** Tunnel berstatus di luar kosakata connected/disconnected
   *  (backend putaran 316): tidak lagi diklaim disconnected,
   *  selaras pill Unknown per tunnel (putaran 315). */
  unknown: number;
  /** Total dari header X-Total-Count GET daftar (putaran 288):
   *  halaman tunnels berplafon 5.000, sedangkan total,
   *  connected, dan disconnected tetap hitungan global.
   *  Undefined pada respons PUT settings yang tidak membawa
   *  header; kelengkapan dinilai dari total badan yang juga
   *  global. */
  header_total?: number | null;
  /** False = log status OpenVPN tidak terbaca siklus ini: status tunnel
   *  yang tampil adalah keadaan terakhir yang diketahui, bukan bacaan
   *  baru (backend mempertahankan keadaan dan tidak mencabut route). */
  status_log_readable: boolean;
  tunnels: VpnTunnel[];
};

/** Pasangan angka terpotong daftar tunnel VPN (putaran 288):
 *  null berarti daftar utuh. Total efektif adalah yang lebih
 *  besar antara total badan dan header X-Total-Count, jadi
 *  header yang menunjukkan lebih tidak pernah diabaikan. */
export const vpnListTruncation = (list: VpnList | undefined): { shown: number; total: number } | null => {
  if (!list) return null;
  const total = Math.max(list.total, list.header_total ?? 0);
  return total > list.tunnels.length ? { shown: list.tunnels.length, total } : null;
};
