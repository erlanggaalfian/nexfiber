import { ArrowClockwise } from "@phosphor-icons/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { Drawer, Field, JobTrace, input, mutedTextXs } from "../crud";
import { NoticeBanner, fmtTimeDay, mbpsParts } from "../data";
import { Button } from "../ui/button";
import { api, ApiError, type OltInterface, type OltInterfacesResponse } from "../../lib/api";
import { isJobActive, useJob, jobIsDone, jobStatusIs } from "../../lib/jobs";
import { snapshotConflict } from "../../lib/formSchemas";
import { TabHead } from "./TabHead";
import { OltUplinkTable } from "./OltUplinkTable";

// 10G hanya ada di port xge; port gei ditolak device kalau dipaksa 10000.
const PORT_SPEEDS = ["10", "100", "1000", "10000"] as const;
const DUPLEXES = ["full", "half"] as const;
const isTenGig = (port: string) => port.toLowerCase().startsWith("xgei");

/** Edit auto-nego/speed/duplex satu port uplink. Simpan = job push, jejak CLI-nya
 *  ditampilkan di tempat (JobTrace) supaya tidak perlu buka Logs untuk lihat perintahnya. */
function PortConfigDrawer({ oltId, port, livePort, onClose, onJobDone }: {
  oltId: number; port: OltInterface; livePort?: OltInterface | null; onClose: () => void;
  /** Job tulis selesai: induk membaca ulang dengan force supaya
      cache stanza backend dilewati. */
  onJobDone: () => void;
}) {
  // Nilai live null/tidak dikenal TIDAK dipaksa jadi disable/1000/full: itu akan
  // mengirim perubahan yang tidak pernah dipilih operator saat Simpan ditekan.
  // "unknown" memblokir Simpan sampai operator memilih nilai yang sebenarnya.
  const valuesOf = (p: OltInterface) => ({
    autoNego: p.auto_nego === "enable" ? "enable" : p.auto_nego === "disable" ? "disable" : "unknown",
    speed: PORT_SPEEDS.includes(p.speed as (typeof PORT_SPEEDS)[number]) ? p.speed! : "",
    duplex: p.duplex === "half" ? "half" : p.duplex === "full" ? "full" : "",
  });
  const [autoNego, setAutoNego] = useState(valuesOf(port).autoNego);
  const [speed, setSpeed] = useState(valuesOf(port).speed);
  const [duplex, setDuplex] = useState(valuesOf(port).duplex);
  const [jobId, setJobId] = useState<number | null>(null);
  const [initial, setInitial] = useState({ autoNego, speed, duplex });
  /* Dirty dari payload efektif (putaran 285): mode enable
     hanya mengirim auto_nego, jadi beralih ke disable,
     mengubah speed, lalu kembali ke enable lama mengaktifkan
     Save untuk job push no-op ke port produksi. Satu
     pembangun payload untuk dirty dan kirim. */
  const payloadOf = (v: { autoNego: string; speed: string; duplex: string }) =>
    v.autoNego === "enable" ? { auto_nego: "enable" }
      : v.autoNego === "disable" ? { auto_nego: "disable", speed: v.speed, duplex: v.duplex }
        : null;
  const payload = payloadOf({ autoNego, speed, duplex });
  const dirty = JSON.stringify(payload) !== JSON.stringify(payloadOf(initial));
  const speeds = PORT_SPEEDS.filter((s) => s !== "10000" || isTenGig(port.name));
  /* Speed terbaca device di luar daftar yang bisa dipilih
     (mis. "auto" atau Mbps lain apa adanya dari parser) tidak
     boleh tampil "Unknown" seolah device tidak melaporkan
     apa pun, dan speed terpilih yang tidak ada di opsi port
     ini (10000 di port gei) tidak boleh ikut terkirim: opsi
     cadangan menampilkannya sebagai nilai device dan Save
     menuntut speed dari daftar (kelas cacat opsi cadangan
     putaran 259). */
  const speedLabel = (s: string) => {
    const n = Number(s);
    return Number.isFinite(n) ? `${mbpsParts(n).label} ${mbpsParts(n).unit}` : s;
  };
  const speedFallback = speed !== "" && !(speeds as readonly string[]).includes(speed)
    ? { value: speed, label: `${speedLabel(speed)} (device)` }
    : speed === "" && port.speed
      ? { value: "", label: `${port.speed === "auto" ? "Auto" : speedLabel(port.speed)} (device)` }
      : null;
  const canSave = autoNego !== "unknown"
    && (autoNego === "enable" || ((speeds as readonly string[]).includes(speed) && duplex !== ""));
  /* Konflik snapshot melawan baris hidup (putaran 287):
     drawer lama hanya memegang objek saat klik, jadi
     perubahan port yang sama dari tab/pengelola lain
     tertimpa diam-diam. Field speed/duplex ikut dinilai
     saat beralih ke disable karena payload mengirimnya. */
  const formValues = { autoNego, speed, duplex };
  const liveValues = valuesOf(livePort ?? port);
  /* Port hilang dari bacaan hidup selagi drawer terbuka
     (putaran 297): induk mengirim livePort null hanya
     bila bacaan terbaru tidak lagi memuat port ini, dan
     job konfigurasi ke port yang sudah tidak terbaca
     tidak boleh terkirim dari snapshot klik. */
  const portGone = livePort === null;
  const fieldChanged = (k: keyof typeof formValues) =>
    k === "autoNego" ? formValues.autoNego !== initial.autoNego
      : formValues.autoNego === "disable" && (initial.autoNego !== "disable" || formValues[k] !== initial[k]);
  const conflict = snapshotConflict(initial, formValues, liveValues, fieldChanged);
  const [adoptedJob, setAdoptedJob] = useState(false);

  const save = useMutation({
    mutationFn: () =>
      api<{ job_id: number }>(
        `/api/olts/${oltId}/interfaces/${encodeURIComponent(port.name)}/config`,
        { method: "POST", json: payload },
      ),
    // Drawer tetap terbuka: jejak CLI job baru berguna setelah job jalan.
    // Interfaces baru di-refresh saat job SELESAI, bukan saat queue dibuat.
    onSuccess: (r) => setJobId(r.job_id),
    /* 409 ber-active_job_id: tonton job konfigurasi port
       yang berjalan (putaran 287). Job adopsi bisa membawa
       payload lain, jadi suksesnya tidak langsung mengaku
       payload drawer ini yang diterapkan. */
    onError: (e) => {
      if (e instanceof ApiError && e.activeJobId !== undefined) {
        setAdoptedJob(true);
        setJobId(e.activeJobId);
        save.reset();
      }
    },
  });
  const job = useJob(jobId);
  useEffect(() => {
    if (jobId !== null && job.data && jobIsDone(job.data.status)) {
      onJobDone();
      if (jobStatusIs(job.data.status, "success") && !adoptedJob) setInitial({ autoNego, speed, duplex });
    }
  }, [job.data?.status]); // eslint-disable-line react-hooks/exhaustive-deps
  /* Job adopsi yang hasilnya persis payload drawer ini
     membasiskan ulang dirty sesudah bacaan hidup tiba;
     hasil berbeda tetap kotor untuk ditinjau operator. */
  const livePayloadKey = JSON.stringify(payloadOf(liveValues));
  const formPayloadKey = JSON.stringify(payload);
  useEffect(() => {
    if (adoptedJob && jobStatusIs(job.data?.status, "success") && livePayloadKey === formPayloadKey) {
      setInitial(liveValues);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [adoptedJob, job.data?.status, livePayloadKey, formPayloadKey]);
  // Pola VlanDrawer: mutasi selesai begitu job_id diterima, jadi busy
  // harus mengikuti job-nya, bukan mutasinya. Selagi job berjalan drawer
  // tidak bisa ditutup dan Simpan tidak bisa mengirim job kedua; sesudah
  // job gagal busy lepas dan Simpan hidup lagi untuk coba ulang.
  // Status job gagal dibaca (useJob berhenti polling saat galat)
  // tidak boleh mengunci drawer sibuk selamanya: JobTrace
  // menampilkan galatnya dan busy lepas supaya drawer bisa ditutup
  // atau Simpan dicoba lagi (pola diagRunning Detail ONU).
  const jobRunning = isJobActive(jobId, job);

  return (
    <Drawer
      title={`Configure ${port.name}`}
      onClose={onClose}
      onSubmit={() => { if (canSave && dirty && !jobRunning && !portGone) save.mutate(); }}
      busy={save.isPending || jobRunning}
      dirty={dirty && !jobRunning}
      disabled={portGone || !canSave || !dirty || jobRunning}
      disabledReason={!canSave ? "The live status of this port is unknown; select the actual auto-negotiation, speed, and duplex values before saving." : undefined}
      submitDescribedBy={autoNego !== "enable" ? "iface-save-consequence" : undefined}
      error={save.error?.message}
    >
      {portGone && <NoticeBanner tone="warn" role="status" className="mb-4">This port no longer appears in the latest device reading, so its settings cannot be saved from here. Close this drawer and read the ports again.</NoticeBanner>}
      {conflict && <NoticeBanner tone="warn" role="status" className="mb-4">This port changed on the server while you were editing. Saving overwrites the same settings with your values; review before saving.</NoticeBanner>}
      {/* Penjelasan negosiasi aktif lewat prop hint Field yang
          terhubung aria-describedby (putaran 201): paragraf lepas
          lama tidak terbaca saat select difokuskan, padahal ia
          menjelaskan mengapa isian speed dan dupleks tidak
          tampil. Posisinya sama karena isian itu memang tersembunyi
          pada keadaan ini. */}
      <Field label="Auto-negotiation"
             hint={autoNego === "enable" ? "Speed and duplex are determined by the device while auto-negotiation is on." : undefined}>
        <select className={input} value={autoNego} disabled={save.isPending || jobRunning} onChange={(e) => { if (save.isError) save.reset(); setAutoNego(e.target.value); }}>
          <option value="unknown" disabled>Unknown</option>
          <option value="enable">Enabled</option>
          <option value="disable">Disabled</option>
        </select>
      </Field>
      {autoNego === "disable" && (
        <>
          <Field label="Speed">
            <select className={input} value={speed} disabled={save.isPending || jobRunning} onChange={(e) => { if (save.isError) save.reset(); setSpeed(e.target.value); }}>
              {speedFallback
                ? <option value={speedFallback.value} disabled>{speedFallback.label}</option>
                : <option value="" disabled>Unknown</option>}
              {/* Opsi berlabel satuan seperti tabelnya
                  (putaran 253): angka mentah 10000 melawan
                  "10 Gbps" di kolom Speed. */}
              {speeds.map((s) => <option key={s} value={s}>{speedLabel(s)}</option>)}
            </select>
          </Field>
          <Field label="Duplex">
            <select className={input} value={duplex} disabled={save.isPending || jobRunning} onChange={(e) => { if (save.isError) save.reset(); setDuplex(e.target.value); }}>
              <option value="" disabled>Unknown</option>
              {DUPLEXES.map((dx) => <option key={dx} value={dx}>{dx === "full" ? "Full" : "Half"}</option>)}
            </select>
          </Field>
        </>
      )}
      {autoNego !== "enable" && (
        <p id="iface-save-consequence" className={mutedTextXs}>Saving queues a push job to the OLT; the port will briefly drop while it changes.</p>
      )}
      <JobTrace jobId={jobId} />
    </Drawer>
  );
}

/** Tab Interfaces Detail OLT: tabel port uplink dibaca live dari OLT. */
export function OltInterfacesTab({ oltId, inactive = false }: { oltId: number; inactive?: boolean }) {
  const qc = useQueryClient();
  const [edit, setEdit] = useState<OltInterface | null>(null);
  // Baca ulang eksplisit mengirim force=true supaya backend membaca
  // device sungguhan saat itu juga; buka tab biasa menerima
  // potret bacaan terakhir seketika dan backend menyegarkannya
  // di latar belakang (bacaan CLI penuh 7-60 detik).
  const forceRef = useRef(false);
  // 409 berarti device menolak sesi baca baru karena sesi lain
  // sedang aktif: coba lagi beberapa kali dengan jeda supaya tab
  // tidak berhenti di keadaan galat untuk kesibukan sesaat.
  const q = useQuery({
    /* Baca live menyentuh perangkat dan backend menolak OLT
       nonaktif 409: query tidak dijalankan, keadaan nonaktif
       dinyatakan di bawah (putaran 273). */
    enabled: !inactive,
    queryKey: ["olts", oltId, "interfaces"],
    queryFn: () => {
      const force = forceRef.current;
      forceRef.current = false;
      return api<OltInterfacesResponse>(`/api/olts/${oltId}/interfaces${force ? "?force=true" : ""}`);
    },
    staleTime: 30_000,
    // Selama penyegaran latar belakang berjalan, ambil ulang
    // berkala sampai potret berganti; sesudahnya berhenti.
    /* Drawer konfigurasi terbuka: potret cache backend dibaca
       ulang berkala tanpa force supaya konflik suntingan
       bersamaan terdeteksi; sesi CLI hanya dari Baca ulang
       eksplisit (putaran 289). */
    refetchInterval: (query) => query.state.data?.refreshing ? 4_000 : edit ? 15_000 : false,
    // Tabel tidak kosong selama Baca ulang berjalan: data lama
    // tetap tampil sampai bacaan baru tiba. Hanya dari OLT
    // yang sama: potret port OLT sebelumnya tidak tampil di
    // tab OLT baru (putaran 285).
    placeholderData: (prev, prevQuery) => (prevQuery?.queryKey[1] === oltId ? prev : undefined),
    // Baca live memakai sesi CLI: refocus jendela tidak boleh memicu
    // baca ulang sendiri (global true di main.tsx). Tombol Baca ulang
    // tetap bekerja lewat q.refetch() eksplisit.
    refetchOnWindowFocus: false,
    retry: (count, err) =>
      err instanceof ApiError && err.status === 409 ? count < 6 : count < 2,
    retryDelay: (_count, err) =>
      err instanceof ApiError && err.status === 409 ? 3_000 : 1_000,
  });
  const items = q.data?.items;
  const refreshing = q.data?.refreshing ?? false;
  /* Sibuk tombol hanya untuk baca ulang manual operator
     (putaran 253): polling latar 4 detik selama refreshing
     membuat tombol berkedip sibuk tanpa operator menekan. */
  const [manualRead, setManualRead] = useState(false);
  useEffect(() => { if (!q.isFetching) setManualRead(false); }, [q.isFetching]);

  if (inactive) {
    return (
      <>
        <TabHead title="Uplink" description="Read directly from the OLT when the tab opens." />
        <NoticeBanner tone="neutral" role="status">
          This OLT is inactive, so uplink ports cannot be read from the device. Enable it in OLT Management first.
        </NoticeBanner>
      </>
    );
  }

  return (
    <>
      {/* Kepala menyembunyikan Baca ulangnya saat kosong atau
          galat tanpa data: keadaan itu membawa aksi Baca ulang
          atau Coba lagi sendiri, dua tombol seaksi tidak tampil
          bersamaan (putaran 163). Keterangan menyebut cap waktu
          potret yang sedang tampil supaya umur data jujur. */}
      <TabHead title="Uplink" description={q.data?.fetched_at ? (
        <>Device data at {fmtTimeDay(q.data.fetched_at)}{refreshing ? " · refreshing from the OLT…" : ""}</>
      ) : "Read directly from the OLT when the tab opens."} action={items?.length === 0 || (q.isError && !q.data) ? undefined : (
        <Button className="shrink-0" onClick={() => { forceRef.current = true; setManualRead(true); q.refetch(); }} disabled={q.isFetching} busy={manualRead && q.isFetching}>
          <ArrowClockwise size={14} aria-hidden /> Read again
        </Button>
      )} />
      {/* Coba lagi keadaan galat TableCard ikut membaca
          device sungguhan lewat force, sama semantiknya
          dengan Baca ulang kepala (putaran 163). */}
      <OltUplinkTable query={{ ...q, data: items, refetch: () => { forceRef.current = true; q.refetch(); } }} onEdit={setEdit} editingName={edit?.name ?? null} rereading={q.isFetching}
                      onReread={() => { forceRef.current = true; q.refetch(); }} />
      {edit && <PortConfigDrawer oltId={oltId} port={edit} livePort={items ? (items.find((p) => p.name === edit.name) ?? null) : edit} onClose={() => setEdit(null)}
        onJobDone={() => { forceRef.current = true; qc.invalidateQueries({ queryKey: ["olts", oltId, "interfaces"] }); }} />}
    </>
  );
}
