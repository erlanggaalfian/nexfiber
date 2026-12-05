import { ArrowClockwise } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Drawer, Field, JobTrace, input } from "../crud";
import { Button } from "../ui/button";
import { api, ApiError, type OltInterface } from "../../lib/api";
import { DONE, useJob } from "../../lib/jobs";
import { TabHead } from "./TabHead";
import { OltUplinkTable } from "./OltUplinkTable";

// 10G hanya ada di port xge; port gei ditolak perangkat kalau dipaksa 10000.
const PORT_SPEEDS = ["10", "100", "1000", "10000"] as const;
const DUPLEXES = ["full", "half"] as const;
const isTenGig = (port: string) => port.toLowerCase().startsWith("xgei");

/** Edit auto-nego/speed/duplex satu port uplink. Simpan = job push, jejak CLI-nya
 *  ditampilkan di tempat (JobTrace) supaya tidak perlu buka Logs untuk lihat perintahnya. */
function PortConfigDrawer({ oltId, port, onClose }: {
  oltId: number; port: OltInterface; onClose: () => void;
}) {
  const qc = useQueryClient();
  // Nilai live null/tidak dikenal TIDAK dipaksa jadi disable/1000/full: itu akan
  // mengirim perubahan yang tidak pernah dipilih operator saat Simpan ditekan.
  // "unknown" memblokir Simpan sampai operator memilih nilai yang sebenarnya.
  const [autoNego, setAutoNego] = useState(
    port.auto_nego === "enable" ? "enable" : port.auto_nego === "disable" ? "disable" : "unknown",
  );
  const [speed, setSpeed] = useState(
    PORT_SPEEDS.includes(port.speed as (typeof PORT_SPEEDS)[number]) ? port.speed! : "",
  );
  const [duplex, setDuplex] = useState(
    port.duplex === "half" ? "half" : port.duplex === "full" ? "full" : "",
  );
  const [jobId, setJobId] = useState<number | null>(null);
  const [initial, setInitial] = useState({ autoNego, speed, duplex });
  const dirty = autoNego !== initial.autoNego || speed !== initial.speed || duplex !== initial.duplex;
  const canSave = autoNego !== "unknown"
    && (autoNego === "enable" || (speed !== "" && duplex !== ""));

  const save = useMutation({
    mutationFn: () =>
      api<{ job_id: number }>(
        `/api/olts/${oltId}/interfaces/${encodeURIComponent(port.name)}/config`,
        { method: "POST", json: autoNego === "enable"
            ? { auto_nego: "enable" }
            : { auto_nego: "disable", speed, duplex } },
      ),
    // Drawer tetap terbuka: jejak CLI job baru berguna setelah job jalan.
    // Interfaces baru di-refresh saat job SELESAI, bukan saat antrean dibuat.
    onSuccess: (r) => setJobId(r.job_id),
  });
  const job = useJob(jobId);
  useEffect(() => {
    if (jobId !== null && job.data && DONE.has(job.data.status)) {
      qc.invalidateQueries({ queryKey: ["olts", oltId, "interfaces"] });
      if (job.data.status === "success") setInitial({ autoNego, speed, duplex });
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  // Pola VlanDrawer: mutasi selesai begitu job_id diterima, jadi busy
  // harus mengikuti job-nya, bukan mutasinya. Selagi job berjalan drawer
  // tidak bisa ditutup dan Simpan tidak bisa mengirim job kedua; sesudah
  // job gagal busy lepas dan Simpan hidup lagi untuk coba ulang.
  // Status job gagal dibaca (useJob berhenti polling saat galat)
  // tidak boleh mengunci drawer sibuk selamanya: JobTrace
  // menampilkan galatnya dan busy lepas supaya drawer bisa ditutup
  // atau Simpan dicoba lagi (pola diagRunning Detail ONU).
  const jobRunning = jobId !== null && !job.isError && !(job.data && DONE.has(job.data.status));

  const speeds = PORT_SPEEDS.filter((s) => s !== "10000" || isTenGig(port.name));
  return (
    <Drawer
      title={`Konfigurasi ${port.name}`}
      onClose={onClose}
      onSubmit={() => { if (canSave && dirty && !jobRunning) save.mutate(); }}
      busy={save.isPending || jobRunning}
      dirty={dirty && !jobRunning}
      disabled={!canSave || !dirty || jobRunning}
      disabledReason={!canSave ? "Status live port ini tidak diketahui; pilih nilai negosiasi otomatis, kecepatan, dan dupleks yang sebenarnya sebelum menyimpan." : undefined}
      error={save.error?.message}
    >
      <Field label="Negosiasi otomatis">
        <select className={input} value={autoNego} onChange={(e) => setAutoNego(e.target.value)}>
          <option value="unknown" disabled>Tidak diketahui</option>
          <option value="enable">Aktif</option>
          <option value="disable">Nonaktif</option>
        </select>
      </Field>
      {autoNego === "disable" && (
        <>
          <Field label="Kecepatan (Mbps)">
            <select className={input} value={speed} onChange={(e) => setSpeed(e.target.value)}>
              <option value="" disabled>Tidak diketahui</option>
              {speeds.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
          </Field>
          <Field label="Dupleks">
            <select className={input} value={duplex} onChange={(e) => setDuplex(e.target.value)}>
              <option value="" disabled>Tidak diketahui</option>
              {DUPLEXES.map((dx) => <option key={dx} value={dx}>{dx === "full" ? "Penuh" : "Setengah"}</option>)}
            </select>
          </Field>
        </>
      )}
      <p className="text-xs text-muted">
        {autoNego === "enable"
          ? "Kecepatan dan dupleks ditentukan perangkat saat negosiasi otomatis aktif."
          : "Menyimpan mengantre job push ke OLT; port akan putus sesaat saat berubah."}
      </p>
      <JobTrace jobId={jobId} />
    </Drawer>
  );
}

/** Tab Interfaces Detail OLT: tabel port uplink dibaca live dari OLT. */
export function OltInterfacesTab({ oltId }: { oltId: number }) {
  const [edit, setEdit] = useState<OltInterface | null>(null);
  // Backend mengoalesensi baca interfaces per OLT (cache 12 detik): Baca ulang
  // eksplisit mengirim force=1 supaya selalu membaca perangkat sungguhan.
  const forceRef = useRef(false);
  // Dibaca live tiap tab dibuka (bukan dari DB): butuh satu sesi CLI ke OLT, jadi
  // sengaja tidak auto-refetch. 409 berarti perangkat menolak sesi baca baru
  // karena sesi lain sedang aktif: coba lagi beberapa kali dengan jeda
  // supaya tab tidak berhenti di keadaan galat untuk kesibukan sesaat.
  const q = useQuery({
    queryKey: ["olts", oltId, "interfaces"],
    queryFn: () => {
      const force = forceRef.current;
      forceRef.current = false;
      return api<OltInterface[]>(`/api/olts/${oltId}/interfaces${force ? "?force=1" : ""}`);
    },
    staleTime: 30_000,
    // Baca live memakai sesi CLI: refocus jendela tidak boleh memicu
    // baca ulang sendiri (global true di main.tsx). Tombol Baca ulang
    // tetap bekerja lewat q.refetch() eksplisit.
    refetchOnWindowFocus: false,
    retry: (count, err) =>
      err instanceof ApiError && err.status === 409 ? count < 6 : count < 2,
    retryDelay: (_count, err) =>
      err instanceof ApiError && err.status === 409 ? 3_000 : 1_000,
  });

  return (
    <>
      <TabHead title="Uplink" action={
        <Button className="shrink-0" onClick={() => { forceRef.current = true; q.refetch(); }} disabled={q.isFetching} busy={q.isFetching}>
          <ArrowClockwise size={14} aria-hidden /> Baca ulang
        </Button>
      } />
      <p className="mb-3 text-xs text-muted">
        Dibaca langsung dari OLT saat tab dibuka, bukan dari database.
      </p>
      <OltUplinkTable query={q} onEdit={setEdit} />
      {edit && <PortConfigDrawer oltId={oltId} port={edit} onClose={() => setEdit(null)} />}
    </>
  );
}
