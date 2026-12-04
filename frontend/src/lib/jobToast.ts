import type { Job } from "./api";

/** Toast hasil job (DESIGN §13): toast hanya untuk job yang selesai saat
 *  pengguna sudah pindah dari tempat job itu ditonton. Pelacakan asal job
 *  tinggal di sini (murni, tanpa React, supaya bisa diuji node langsung):
 *  `useJob` mendaftarkan penonton saat komponen yang menampilkan status
 *  job terpasang (modal JobTrace, panel diagnostik, halaman Authorize,
 *  tab yang menunggu job-nya). Saat stream SSE melaporkan job selesai:
 *  - masih ada penonton -> hasil tampil di tempatnya, tanpa toast;
 *  - penonton sudah pergi -> satu toast (sukses hilang sendiri, gagal
 *    menetap sampai ditutup, sesuai Toast.tsx);
 *  - job tidak pernah ditonton (job terjadwal: sinkron berkala, simpan
 *    konfigurasi per jam) -> tidak pernah jadi toast, supaya tidak
 *    membanjiri pengguna dengan pemberitahuan latar.
 *  Job yang selesai selagi stream putus tidak di-toast sesudahnya:
 *  penemuan lewat polling hanya terjadi selagi penonton masih terpasang,
 *  dan di situlah hasil inline-nya tampil. */

export type JobToastDecision = {
  kind: "success" | "error" | "info";
  message: string;
  detail: string | null;
};

/** Label Indonesia per job_type (kunci = handler worker backend).
 *  set_state dibedakan dari payload.enabled supaya toast menyebut aksi
 *  yang benar-benar diminta pengguna. */
const JOB_TYPE_LABEL: Record<string, string> = {
  authorize_onu: "Otorisasi ONU",
  delete_onu: "Hapus ONU",
  reboot_onu: "Restart ONU",
  apply_speed_profile: "Terapkan profil kecepatan",
  refresh_onu_detail: "Muat ulang detail ONU",
  resync_onu: "Sinkron ulang konfigurasi",
  set_onu_vlan: "Ubah VLAN ONU",
  replace_onu: "Ganti ONU berdasarkan nomor seri",
  restore_factory: "Kembalikan ke setelan pabrik",
  read_onu_status: "Baca status ONU",
  read_onu_running_config: "Baca running-config ONU",
  read_onu_software: "Baca info perangkat lunak ONU",
  create_vlan: "Tambah VLAN",
  delete_vlan: "Hapus VLAN",
  push_speed_profile: "Dorong profil kecepatan ke OLT",
  sync_speed_profiles: "Sinkronkan profil kecepatan",
  sync_onu_status: "Sinkronkan status ONU",
  sync_onu_metadata: "Sinkronkan metadata ONU",
  sync_onu_optical: "Sinkronkan sinyal optik ONU",
  sync_olt_metrics: "Perbarui metrik OLT",
  sync_unconfigured: "Pindai ONU belum terdaftar",
  sample_onu_traffic: "Ambil sampel trafik ONU",
  backup_olt_config: "Cadangkan konfigurasi OLT",
  save_olt_config: "Simpan konfigurasi OLT",
  test_connection: "Cek koneksi OLT",
  set_vlan_ports: "Atur port VLAN",
  set_port_config: "Atur port OLT",
  tr069_push: "Pasang profil TR-069",
  tr069_reboot: "Restart ONU via TR-069",
  tr069_factory_reset: "Reset pabrik via TR-069",
  tr069_refresh: "Refresh interfaces TR-069",
  tr069_set_params: "Ubah parameter TR-069",
  tr069_delete_device: "Hapus device dari ACS",
  onu_mgmt_ip: "Perbarui IP Manajemen",
  onu_mode: "Perbarui mode ONU",
};

export function jobTypeLabel(job: Pick<Job, "job_type" | "payload">): string {
  if (job.job_type === "set_state") {
    return job.payload?.enabled === true ? "Aktifkan ONU" : "Nonaktifkan ONU";
  }
  return JOB_TYPE_LABEL[job.job_type] ?? "Job";
}

const DONE = new Set(["success", "failed", "cancelled"]);

type Entry = { watchers: number; done: boolean };

export function createJobToastTracker() {
  const entries = new Map<number, Entry>();
  const entryFor = (id: number): Entry => {
    let e = entries.get(id);
    if (!e) {
      e = { watchers: 0, done: false };
      entries.set(id, e);
    }
    return e;
  };
  return {
    watch(id: number) {
      entryFor(id).watchers += 1;
    },
    unwatch(id: number) {
      const e = entries.get(id);
      if (e && e.watchers > 0) e.watchers -= 1;
    },
    /** Putuskan toast untuk satu laporan status job. Mengembalikan null
     *  bila tidak ada toast (belum selesai, tidak ditonton, masih
     *  ditonton, atau sudah diputuskan). Keputusan dibuat sekali:
     *  laporan selesai berikutnya untuk job yang sama tidak mengulang. */
    onJob(job: Job): JobToastDecision | null {
      if (!DONE.has(job.status)) return null;
      const e = entries.get(job.id);
      if (!e || e.done) return null;
      e.done = true;
      entries.delete(job.id);
      if (e.watchers > 0) return null;
      const label = jobTypeLabel(job);
      if (job.status === "success") {
        return { kind: "success", message: `${label} selesai`, detail: null };
      }
      if (job.status === "cancelled") {
        return { kind: "info", message: `${label} dibatalkan`, detail: job.error_message };
      }
      // Pesan tampil error disusun pemanggil (jembatan Layout) dari
      // label ini + ringkasan jobError, supaya modul ini tetap murni
      // tanpa impor runtime dan bisa diuji node langsung.
      return {
        kind: "error",
        message: `${label} gagal`,
        detail: job.error_message,
      };
    },
  };
}

/** Pelacak tunggal sesi aplikasi: dipakai useJob (mendaftar penonton)
 *  dan jembatan stream di Layout (memutuskan toast). */
export const jobToastTracker = createJobToastTracker();
