/** Judul Indonesia untuk aksi ONU, satu sumber (DRY, Tahap 6).
 *  Dipakai Logs.tsx (judul dialog detail log; kunci = `action` mentah backend)
 *  dan OnuActionModals.tsx (judul dialog status job; kunci = `kind` pendek).
 *  Labelnya sama dengan judul modal asalnya. Aksi tanpa modal asal memakai
 *  string mentahnya apa adanya, supaya tidak ada informasi yang hilang
 *  atau dikarang. */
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
  "onu.action.replace-sn": "Ganti ONU berdasarkan SN",
  "onu.action.move": "Pindah PON",
  "onu.action.onu-mode": "Perbarui mode ONU",
  "onu.action.iptv": "Perbarui IPTV",
  "onu.authorize": "Otorisasi ONU",
  "onu.update_info": "Perbarui detail lokasi",
  "onu.delete": "Hapus ONU",
  "onu.refresh_detail": "Muat ulang detail ONU",
};

/** Petakan `action` backend atau `kind` pendek ke label Indonesia.
 *  `kind` pendek ("reboot") dicoba sebagai "onu.action.reboot".
 *  Kind tak dikenal dikembalikan mentah (fallback), bukan dikarang. */
export function actionTitle(action: string): string {
  return ACTION_TITLES[action] ?? ACTION_TITLES[`onu.action.${action}`] ?? action;
}
