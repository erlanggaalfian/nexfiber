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
  "onu.action.attached-vlans": "Perbarui VLAN terpasang",
  "onu.action.eth-port": "Konfigurasi port Ethernet",
  "onu.action.wifi-port": "Konfigurasi port WiFi",
  "onu.action.wifi-clear": "Hapus setelan WiFi",
  "onu.action.external-id": "Perbarui ID eksternal ONU",
  "onu.action.onu-type": "Ubah tipe ONU",
  "onu.action.speed-profile": "Konfigurasi speed profile",
  "onu.action.mgmt-ip": "Perbarui IP Management dan VoIP",
  "onu.action.voip-enable": "Aktifkan VoIP",
  "onu.action.voip-disable": "Nonaktifkan VoIP",
  "onu.action.reboot": "Restart ONU",
  "onu.action.disable": "Nonaktifkan ONU",
  "onu.action.enable": "Aktifkan ONU",
  "onu.action.restore-factory": "Kembalikan ke setelan pabrik",
  "onu.action.resync-config": "Sinkron ulang konfigurasi",
  "onu.action.delete": "Hapus ONU",
  "onu.action.replace-sn": "Ganti ONU berdasarkan nomor seri",
  "onu.action.move": "Pindah PON",
  "onu.action.onu-mode": "Perbarui mode ONU",
  "onu.action.iptv": "Perbarui IPTV",
  "onu.authorize": "Otorisasi ONU",
  "onu.update_info": "Perbarui detail lokasi",
  "onu.delete": "Hapus ONU",
  "onu.refresh_detail": "Muat ulang detail ONU",
  "onu.read_ip_host": "Baca IP host ONU",
  "onu.read_status": "Baca status ONU",
  "onu.read_running": "Baca running-config ONU",
  "onu.read_software": "Baca info perangkat lunak ONU",
  "onu.reboot": "Restart ONU",
  "onu.restore_factory": "Kembalikan ke setelan pabrik",
  "onu.set_state": "Ubah status ONU",
  "onu.set_vlan": "Ubah VLAN ONU",
  "onu.apply_speed_profile": "Terapkan profil kecepatan",
  "onu.replace.delete": "Hapus ONU lama saat ganti nomor seri",
  "onu.delete_reason": "Catat alasan hapus ONU",
  "onu.move.delete": "Hapus ONU lama saat pindah PON",
  "onu.move.config_cleared": "Bersihkan konfigurasi lama sesudah pindah PON",
  "onu.replace.config_cleared": "Bersihkan konfigurasi lama sesudah ganti nomor seri",
  "onu.replace.conflict": "Bentrok saat ganti nomor seri",
  "onu.signal_below_reject_threshold": "Sinyal di bawah ambang penolakan",
  "onu.write.worker_died": "Job tulis terhenti, worker mati",
  "onu.tr069_push": "Dorong profil TR-069 ke ONU",
  "onu.tr069_remove": "Cabut TR-069 dari ONU",
  "onu.tr069_reboot": "Restart ONU via TR-069",
  "onu.tr069_factory_reset": "Reset pabrik ONU via TR-069",
  "onu.tr069_refresh": "Segarkan data TR-069 ONU",
  "onu.tr069_delete_device": "Hapus device TR-069 ONU",
  "onu.tr069_set_params": "Ubah parameter TR-069 ONU",
  "tr069.profile_create": "Tambah profil TR-069",
  "tr069.profile_update": "Perbarui profil TR-069",
  "tr069.profile_delete": "Hapus profil TR-069",
  "vpn.tunnel_create": "Tambah tunnel VPN",
  "vpn.tunnel_update": "Perbarui tunnel VPN",
  "vpn.tunnel_delete": "Hapus tunnel VPN",
  "olt.create": "Tambah OLT",
  "olt.update": "Perbarui OLT",
  "olt.delete": "Hapus OLT",
  "olt.sync_all": "Sinkronkan OLT",
  "olt.save_config": "Simpan konfigurasi OLT",
  "olt.test_connection": "Cek koneksi OLT",
  "olt.probe_snmp_community": "Deteksi community SNMP OLT",
  "olt.settings_update": "Perbarui pengaturan OLT",
  "olt.set_user_access": "Atur akses OLT pengguna",
  "olt.pon_max_onus": "Atur maks ONU port PON",
  "olt.pon_change_zone": "Ubah zona port PON",
  "olt.pon_reboot_onus": "Restart ONU satu port PON",
  "olt.set_port_config": "Atur port OLT",
  "olt.push_port_config": "Dorong konfigurasi port ke OLT",
  "user.login": "Login pengguna",
  "user.create": "Tambah pengguna",
  "user.update": "Perbarui pengguna",
  "user.delete": "Hapus pengguna",
  "user.change_password": "Ubah kata sandi",
  "user.reset_password": "Atur ulang kata sandi pengguna",
  "user.setup": "Buat pengguna pertama",
  "settings.advanced_update": "Perbarui pengaturan lanjutan",
  "splitter.create": "Tambah splitter",
  "splitter.update": "Perbarui splitter",
  "splitter.delete": "Hapus splitter",
  "zone.create": "Tambah zona",
  "zone.update": "Perbarui zona",
  "zone.delete": "Hapus zona",
  "vlan.create": "Tambah VLAN",
  "vlan.update": "Perbarui VLAN",
  "vlan.delete": "Hapus VLAN",
  "vlan.delete_requested": "Minta hapus VLAN",
  "vlan.push_requested": "Minta dorong VLAN ke OLT",
  "vlan.push_create": "Dorong VLAN baru ke OLT",
  "vlan.push_delete": "Hapus VLAN di OLT",
  "vlan.set_ports": "Atur port VLAN",
  "vlan.push_ports": "Dorong port VLAN ke OLT",
  "housekeeping.purge": "Bersihkan data lama",
  "housekeeping.purge_graph": "Bersihkan data grafik lama",
  "onu_type.create": "Tambah tipe ONU",
  "onu_type.update": "Perbarui tipe ONU",
  "onu_type.delete": "Hapus tipe ONU",
  "onu_preset.create": "Tambah preset ONU",
  "onu_preset.update": "Perbarui preset ONU",
  "onu_preset.delete": "Hapus preset ONU",
  "speed_profile.create": "Tambah profil kecepatan",
  "speed_profile.update": "Perbarui profil kecepatan",
  "speed_profile.delete": "Hapus profil kecepatan",
  "speed_profile.push": "Dorong profil kecepatan ke OLT",
  "speed_profile.push_requested": "Minta dorong profil kecepatan",
  "speed_profile.sync": "Sinkronkan profil kecepatan",
  "speed_profile.sync_requested": "Minta sinkron profil kecepatan",
  "ip_pool.create": "Tambah pool IP",
  "ip_pool.update": "Perbarui pool IP",
  "ip_pool.delete": "Hapus pool IP",
  "remote_acl.create": "Tambah ACL remote",
  "remote_acl.update": "Perbarui ACL remote",
  "remote_acl.delete": "Hapus ACL remote",
  "voip_profile.create": "Tambah profil VoIP",
  "voip_profile.update": "Perbarui profil VoIP",
  "voip_profile.delete": "Hapus profil VoIP",
  "graph_data.set_retention": "Atur retensi data grafik",
  "graph_data.delete": "Hapus data grafik",
};

/** Petakan `action` backend atau `kind` pendek ke label Indonesia.
 *  `kind` pendek ("reboot") dicoba sebagai "onu.action.reboot".
 *  Kind tak dikenal dikembalikan mentah (fallback), bukan dikarang.
 *  Login yang gagal berjudul "Login gagal": judul yang sama persis
 *  dengan login sukses membuat baris gagal hanya terbaca dari titik
 *  atau pill kecil di sampingnya. */
export function actionTitle(action: string, success?: boolean): string {
  if (action === "user.login" && success === false) return "Login gagal";
  const exact = ACTION_TITLES[action] ?? ACTION_TITLES[`onu.action.${action}`];
  if (exact) return exact;
  /* Baris niat (`.intent`) dicatat sebelum CLI jalan: judulnya bentuk
     permintaan dari aksi dasarnya, mengikuti pola label `*_requested`
     ("Minta dorong profil kecepatan"), supaya tidak tampil mentah dan
     tidak sama persis dengan baris penyelesaiannya. Aksi dasar tak
     dikenal tetap mentah, bukan dikarang. */
  if (action.endsWith(".intent")) {
    const base = ACTION_TITLES[action.slice(0, -".intent".length)];
    if (base) return `Minta ${base.charAt(0).toLowerCase()}${base.slice(1)}`;
  }
  return action;
}
