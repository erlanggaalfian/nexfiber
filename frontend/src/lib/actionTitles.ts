/** Judul Indonesia untuk aksi ONU, satu sumber (DRY, Tahap 6).
 *  Dipakai Logs.tsx (judul dialog detail log; kunci = `action` mentah backend)
 *  dan OnuActionModals.tsx (judul dialog status job; kunci = `kind` pendek).
 *  Labelnya sama dengan judul modal asalnya. Setiap aksi yang dicatat
 *  backend wajib punya judul di peta ini: tests/action-titles.check.mjs
 *  memindai backend/app dan menggagalkan check bila ada aksi baru yang
 *  belum terpetakan, supaya kode mentah tidak lagi tampil diam-diam di
 *  Log dan aktivitas Dashboard. Aksi tak dikenal tetap memakai string
 *  mentahnya apa adanya, supaya tidak ada informasi yang hilang atau
 *  dikarang. */
export const ACTION_TITLES: Record<string, string> = {
  "onu.action.attached-vlans": "Update attached VLANs",
  "onu.action.eth-port": "Configure Ethernet port",
  "onu.action.wifi-port": "Configure WiFi port",
  "onu.action.wifi-clear": "Delete WiFi settings",
  "onu.action.external-id": "Update ONU external ID",
  "onu.action.onu-type": "Edit ONU type",
  "onu.action.speed-profile": "Configure speed profile",
  "onu.action.mgmt-ip": "Update Management and VoIP IP",
  "onu.action.voip-enable": "Enable VoIP",
  "onu.action.voip-disable": "Disable VoIP",
  "onu.action.reboot": "Restart ONU",
  "onu.action.disable": "Disable ONU",
  "onu.action.enable": "Enable ONU",
  "onu.action.restore-factory": "Restore factory settings",
  "onu.action.resync-config": "Resync configuration",
  "onu.action.delete": "Delete ONU",
  "onu.action.replace-sn": "Replace ONU by Serial Number",
  "onu.action.move": "Move PON",
  "onu.action.onu-mode": "Update ONU mode",
  "onu.action.iptv": "Update IPTV",
  "onu.authorize": "Authorize ONU",
  "onu.update_info": "Update location details",
  "onu.delete": "Delete ONU",
  "onu.refresh_detail": "Refresh ONU details",
  "onu.read_ip_host": "Read ONU IP host",
  "onu.read_status": "Read ONU status",
  "onu.read_running": "Read ONU running-config",
  "onu.read_software": "Read ONU software info",
  "onu.reboot": "Restart ONU",
  "onu.restore_factory": "Restore factory settings",
  "onu.set_state": "Edit ONU status",
  "onu.set_vlan": "Edit ONU VLAN",
  "onu.apply_speed_profile": "Apply speed profile",
  "onu.replace.delete": "Delete old ONU when replacing Serial Number",
  "onu.delete_reason": "Record ONU deletion reason",
  "onu.move.delete": "Delete old ONU when moving PON",
  "onu.move.config_cleared": "Clear old configuration after moving PON",
  "onu.replace.config_cleared": "Clear old configuration after replacing Serial Number",
  "onu.replace.conflict": "Conflict when replacing Serial Number",
  "onu.signal_below_reject_threshold": "Signal below rejection threshold",
  "onu.write.worker_died": "Write job stopped, worker died",
  "onu.write.failed_terminal": "Write job failed, ONU state may not match",
  "onu.write.cancelled_after_attempt": "Write job cancelled after an attempt, ONU state may not match",
  "onu.write.lock_lost_after_success": "Write job lock lost after success, ONU state may not match",
  "onu.tr069_push": "Push TR-069 profile to ONU",
  "onu.tr069_remove": "Remove TR-069 from ONU",
  "onu.tr069_reboot": "Restart ONU via TR-069",
  "onu.tr069_factory_reset": "Factory reset ONU via TR-069",
  "onu.tr069_refresh": "Refresh ONU TR-069 data",
  "onu.tr069_delete_device": "Delete ONU TR-069 device",
  "onu.tr069_set_params": "Edit ONU TR-069 parameters",
  "tr069.profile_create": "Add TR-069 profile",
  "tr069.profile_update": "Update TR-069 profile",
  "tr069.profile_delete": "Delete TR-069 profile",
  "vpn.tunnel_create": "Add VPN tunnel",
  "vpn.tunnel_update": "Update VPN tunnel",
  "vpn.tunnel_delete": "Delete VPN tunnel",
  "olt.create": "Add OLT",
  "olt.update": "Update OLT",
  "olt.delete": "Delete OLT",
  "olt.sync_all": "Sync OLT",
  "olt.save_config": "Save OLT configuration",
  "olt.test_connection": "Check OLT connection",
  "olt.probe_snmp_community": "Detect OLT SNMP community",
  "olt.settings_update": "Update OLT settings",
  "olt.set_user_access": "Set user OLT access",
  "olt.pon_max_onus": "Set max ONUs per PON port",
  "olt.pon_change_zone": "Edit PON port Zone",
  "olt.pon_reboot_onus": "Restart ONUs on one PON port",
  "olt.set_port_config": "Configure OLT port",
  "olt.push_port_config": "Push port configuration to OLT",
  "olt.pon_admin": "Edit PON port admin status",
  "olt.push_pon_admin": "Push PON port admin status to OLT",
  "user.login": "User login",
  "user.create": "Add user",
  "user.update": "Update user",
  "user.delete": "Delete user",
  "user.change_password": "Change Password",
  "user.reset_password": "Reset user Password",
  "user.setup": "Create first user",
  "settings.advanced_update": "Update advanced settings",
  "splitter.create": "Add splitter",
  "splitter.update": "Update splitter",
  "splitter.delete": "Delete splitter",
  "zone.create": "Add Zone",
  "zone.update": "Update Zone",
  "zone.delete": "Delete Zone",
  "vlan.create": "Add VLAN",
  "vlan.update": "Update VLAN",
  "vlan.delete": "Delete VLAN",
  "vlan.delete_requested": "Request VLAN deletion",
  "vlan.push_requested": "Request pushing VLAN to OLT",
  "vlan.push_create": "Push new VLAN to OLT",
  "vlan.push_delete": "Delete VLAN on OLT",
  "vlan.set_ports": "Configure VLAN ports",
  "vlan.push_ports": "Push VLAN ports to OLT",
  "housekeeping.purge": "Clean up old data",
  "housekeeping.purge_graph": "Clean up old graph data",
  "onu_type.create": "Add ONU type",
  "onu_type.update": "Update ONU type",
  "onu_type.delete": "Delete ONU type",
  "onu_preset.create": "Add ONU preset",
  "onu_preset.update": "Update ONU preset",
  "onu_preset.delete": "Delete ONU preset",
  "speed_profile.create": "Add speed profile",
  "speed_profile.update": "Update speed profile",
  "speed_profile.delete": "Delete speed profile",
  "speed_profile.push": "Push speed profile to OLT",
  "speed_profile.push_requested": "Request pushing speed profile",
  "speed_profile.sync": "Sync speed profiles",
  "speed_profile.sync_requested": "Request speed profile sync",
  "ip_pool.create": "Add IP pool",
  "ip_pool.update": "Update IP pool",
  "ip_pool.delete": "Delete IP pool",
  "remote_acl.create": "Add remote ACL",
  "remote_acl.update": "Update remote ACL",
  "remote_acl.delete": "Delete remote ACL",
  "voip_profile.create": "Add VoIP profile",
  "voip_profile.update": "Update VoIP profile",
  "voip_profile.delete": "Delete VoIP profile",
  "graph_data.set_retention": "Set graph data retention",
  "graph_data.delete": "Delete graph data",
};

/** Petakan `action` backend atau `kind` pendek ke label Indonesia.
 *  `kind` pendek ("reboot") dicoba sebagai "onu.action.reboot".
 *  Kind tak dikenal dikembalikan mentah (fallback), bukan dikarang.
 *  Login yang gagal berjudul "Login gagal": judul yang sama persis
 *  dengan login sukses membuat baris gagal hanya terbaca dari titik
 *  atau pill kecil di sampingnya. */
export function actionTitle(action: string, success?: boolean): string {
  /* Kode aksi kosong atau spasi-saja bukan judul: tombol judul
     Logs dan dialog job lama tampil kosong polos. Dinilai hasil
     trim seperti nilai kosong lain, dan kode bertepi spasi
     tetap terpetakan ke judulnya (putaran 628). */
  action = action.trim();
  if (!action) return "Unknown action";
  /* Kunci peta dinilai tanpa peka huruf (putaran 663): kode aksi
     warisan berhuruf besar lama tampil mentah melewati judulnya,
     dan USER.LOGIN yang gagal tidak berjudul Login failed.
     Kode tak dikenal tetap tampil apa adanya hasil trim. */
  const key = action.toLowerCase();
  if (key === "user.login" && success === false) return "Login failed";
  const exact = ACTION_TITLES[key] ?? ACTION_TITLES[`onu.action.${key}`];
  if (exact) return exact;
  /* Baris niat (`.intent`) dicatat sebelum CLI jalan: judulnya bentuk
     permintaan dari aksi dasarnya, mengikuti pola label `*_requested`
     ("Minta dorong speed profile"), supaya tidak tampil mentah dan
     tidak sama persis dengan baris penyelesaiannya. Aksi dasar tak
     dikenal tetap mentah, bukan dikarang. */
  if (key.endsWith(".intent")) {
    const base = ACTION_TITLES[key.slice(0, -".intent".length)];
    if (base) return `Request ${base.charAt(0).toLowerCase()}${base.slice(1)}`;
  }
  return action;
}
