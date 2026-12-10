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
  authorize_onu: "Authorize ONU",
  delete_onu: "Delete ONU",
  reboot_onu: "Restart ONU",
  apply_speed_profile: "Apply speed profile",
  refresh_onu_detail: "Refresh ONU details",
  resync_onu: "Resync configuration",
  set_onu_vlan: "Edit ONU VLAN",
  replace_onu: "Replace ONU by Serial Number",
  restore_factory: "Restore factory settings",
  read_onu_status: "Read ONU status",
  read_onu_running_config: "Read ONU running-config",
  read_onu_software: "Read ONU software info",
  create_vlan: "Add VLAN",
  delete_vlan: "Delete VLAN",
  push_speed_profile: "Push speed profile to OLT",
  sync_speed_profiles: "Sync speed profiles",
  sync_onu_status: "Sync ONU status",
  sync_onu_metadata: "Sync ONU metadata",
  sync_onu_optical: "Sync ONU optical Signal",
  sync_olt_metrics: "Update OLT metrics",
  sync_unconfigured: "Scan for Unregistered ONUs",
  sample_onu_traffic: "Sample ONU Traffic",
  backup_olt_config: "Back up OLT configuration",
  save_olt_config: "Save OLT configuration",
  test_connection: "Check OLT connection",
  set_vlan_ports: "Configure VLAN ports",
  set_port_config: "Configure OLT port",
  tr069_push: "Install TR-069 profile",
  tr069_reboot: "Restart ONU via TR-069",
  tr069_factory_reset: "Factory reset via TR-069",
  tr069_refresh: "Refresh TR-069 interfaces",
  tr069_set_params: "Edit TR-069 parameters",
  tr069_delete_device: "Delete device from ACS",
  onu_mgmt_ip: "Update Management IP",
  onu_mode: "Update ONU mode",
};

export function jobTypeLabel(job: Pick<Job, "job_type" | "payload">): string {
  if (job.job_type === "set_state") {
    return job.payload?.enabled === true ? "Enable ONU" : "Disable ONU";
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
        return { kind: "success", message: `${label} completed`, detail: null };
      }
      if (job.status === "cancelled") {
        return { kind: "info", message: `${label} cancelled`, detail: job.error_message };
      }
      // Pesan tampil error disusun pemanggil (jembatan Layout) dari
      // label ini + ringkasan jobError, supaya modul ini tetap murni
      // tanpa impor runtime dan bisa diuji node langsung.
      return {
        kind: "error",
        message: `${label} failed`,
        detail: job.error_message,
      };
    },
  };
}

/** Pelacak tunggal sesi aplikasi: dipakai useJob (mendaftar penonton)
 *  dan jembatan stream di Layout (memutuskan toast). */
export const jobToastTracker = createJobToastTracker();
