import {
  Broadcast, ChartLine, ClockCounterClockwise, Cpu, Gauge, GearSix, HardDrives, House,
  ListBullets, PlusCircle, ShieldCheck, TreeStructure, Users, type Icon,
} from "@phosphor-icons/react";
import type { Role } from "./api";
import { roleIs } from "../components/data";

export type NavItem = { label: string; to: string; icon: Icon };
export type SettingsItem = NavItem & { roles: Role[]; soon?: boolean };

const ALL: Role[] = ["superadmin", "admin", "user"];
const MANAGERS: Role[] = ["superadmin", "admin"];

/** DESIGN 11: fixed order, hidden per role (PRD 3.7). VPN Tunnels dan TR-069
 *  sudah halaman nyata sejak 2026-12-04 (sebelumnya item Phase 2 nonaktif). */
export const SETTINGS: SettingsItem[] = [
  { label: "OLT Management", to: "/settings/olts", icon: HardDrives, roles: MANAGERS },
  { label: "User Management", to: "/settings/users", icon: Users, roles: MANAGERS },
  { label: "ONU Types", to: "/settings/onu-types", icon: Cpu, roles: MANAGERS },
  { label: "Splitters & Zone", to: "/settings/splitters", icon: TreeStructure, roles: ALL },
  { label: "Speed Profile", to: "/settings/speed-profiles", icon: Gauge, roles: ALL },
  { label: "Graph Data", to: "/settings/graph-data", icon: ChartLine, roles: MANAGERS },
  { label: "VPN Tunnels", to: "/settings/vpn", icon: ShieldCheck, roles: MANAGERS },
  { label: "TR-069", to: "/settings/tr069", icon: Broadcast, roles: MANAGERS },
];

export const settingsFor = (role: Role) => SETTINGS.filter((s) => s.roles.some((r) => roleIs(role, r)));

export const HEADER: NavItem[] = [
  { label: "Dashboard", to: "/", icon: House },
  { label: "Unconfigured", to: "/unconfigured", icon: PlusCircle },
  { label: "Configured", to: "/configured", icon: ListBullets },
  { label: "Logs", to: "/logs", icon: ClockCounterClockwise },
];

/** Navigasi bawah mobile 4 tab (prototipe 2026-12-02, menggantikan 5 tab
 *  DESIGN 11.1): Dashboard, Unconfigured, Configured, Pengaturan. Tab
 *  Pengaturan membuka sheet berisi menu pengaturan, Logs, dan Ubah Password;
 *  rutenya tetap /lainnya sebagai halaman cadangan. */
export const TABS: NavItem[] = [
  HEADER[0],
  HEADER[1],
  HEADER[2],
  { label: "Settings", to: "/lainnya", icon: GearSix },
];

export function pageTitle(path: string) {
  const tab = TABS.find((t) => t.to === path);
  if (tab) return tab.label;
  const s = SETTINGS.find((i) => path.startsWith(i.to));
  if (s) return s.label;
  if (path.startsWith("/unconfigured/authorize")) return "Authorize ONU";
  if (path.startsWith("/onu/")) return "ONU Detail";
  if (path.startsWith("/olt/")) return "OLT Detail";
  if (path === "/akun/password") return "Change Password";
  // Log dibuka dari sheet Pengaturan, bukan tab bawah, jadi tidak ada di
  // TABS/SETTINGS: tanpa baris ini judul top bar mobile jatuh ke "Nexfiber"
  // padahal judul halamannya "Log".
  if (path === "/logs") return "Logs";
  // Rute tak dikenal jatuh ke NotFoundPage yang judulnya "Halaman
  // tidak ditemukan" (sr-only di mobile): top bar mobile harus
  // menyebut judul yang sama, bukan nama aplikasi generik.
  return "Page not found";
}
