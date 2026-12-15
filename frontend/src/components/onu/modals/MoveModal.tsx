/** Pindah ONU ke PON lain (kind `move`, sudah didukung backend: pre-check PON tujuan
 *  ada di DB OLT ini dan bentrok onu_index di PON tujuan ditolak sebelum perintah).
 *  Daftar PON diambil dari endpoint pon-ports OLT; PON asal tidak ditawarkan. */
import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, apiList, type PonPort, type Splitter } from "../../../lib/api";
import { FilterStateNote, monoMutedText, mutedText } from "../../crud";
import { NoticeBanner, pluralUnit, ponLabel, ponStateIs } from "../../data";
import { ModalShell, Row, Select, type SupportErrProps } from "./ModalShell";

export function MoveModal(
  { oltId, currentSlot, currentPort, splitterId, supported, note, busy, error, onClose, onSubmit, icon, subtitle, supportError, onRetrySupport, supportRetryBusy, blockedReason }:
  SupportErrProps & {
    oltId: number;
    currentSlot: number;
    currentPort: number;
    /** Splitter terpasang ONU ini: backend menolak move ke
        PON yang bukan PON ikatan splitter (splitter_pon_conflict
        di enqueue). null = tanpa splitter. */
    splitterId?: number | null;
    supported: boolean | null;
    note?: string | null;
    busy?: boolean;
    error?: string | null;
    icon?: ReactNode;
    subtitle?: ReactNode;
    onClose: () => void;
    onSubmit: (body: { board: number; port: number }) => void;
  },
) {
  const [target, setTarget] = useState("");
  /* PON asal saat modal dibuka dibekukan (putaran 291):
     baris "Current PON" mengikuti nilai hidup, jadi ONU
     yang dipindah operator lain selagi modal terbuka
     dinyatakan, bukan diam-diam memindah dari PON baru
     ke tujuan pilihan lama. */
  const [basePon] = useState(() => `${currentSlot}/${currentPort}`);
  const ponChanged = `${currentSlot}/${currentPort}` !== basePon;
  const ponPorts = useQuery({
    queryKey: ["pon-ports", oltId],
    queryFn: () => api<PonPort[]>(`/api/olts/${oltId}/pon-ports`),
    /* Penilaian ulang PON terpilih di bawah hanya hidup
       bila daftarnya menyegar selagi modal terbuka
       (putaran 291, pola banner konflik putaran 289). */
    refetchInterval: 15_000,
  });
  const ports = (ponPorts.data ?? [])
    .filter((p) => !(p.slot === currentSlot && p.port === currentPort))
    .sort((a, b) => a.slot - b.slot || a.port - b.port);
  const picked = ports.find((p) => `${p.slot}/${p.port}` === target);
  /* Ikatan splitter dibaca dari daftar splitter (membawa
     pon_port_id): move ke PON selain ikatan splitter ditolak
     backend di enqueue, jadi pilihan itu mati di sini.
     Selagi ikatan belum terbaca Move tertahan, bukan
     mengaku bebas (putaran 273). */
  const splitters = useQuery({
    queryKey: ["splitters", "all"],
    queryFn: () => apiList<Splitter>("/api/splitters"),
    enabled: splitterId != null,
    refetchInterval: 15_000,
  });
  const splitter = splitterId != null ? splitters.data?.items.find((s) => s.id === splitterId) : undefined;
  const splitterUnknown = splitterId != null && (splitters.isPending || splitters.isError || (splitters.isSuccess && !splitter));
  const boundPonId = splitter?.pon_port_id ?? null;
  const splitterBlock = (p: (typeof ports)[number]) => boundPonId != null && p.id !== boundPonId;
  /* PON tujuan tidak bisa menerima ONU ini bila penuh,
     tidak aktif, atau terhalang ikatan splitter: ketiganya
     ditolak backend sebelum perintah dikirim. Penuh dinilai
     dari `used_index_count` backend (indeks terpakai
     1..kapasitas, definisi gerbang `_pon_index_full` yang
     sama, putaran 280), bukan `onu_count` mentah: ONU
     berindeks di atas kapasitas atau tanpa indeks lama
     membuat frontend menolak Move yang backend terima.
     Kapasitas di bawah ONU ID lama TIDAK menahan: worker
     move memilih indeks bebas baru di PON tujuan. */
  const unavailable = (p: (typeof ports)[number]) =>
    p.used_index_count >= p.capacity || ponStateIs(p.oper_state, "down") || splitterBlock(p);
  /* PON terpilih dinilai ulang per render: daftar bisa
     berubah sesudah refetch selagi modal terbuka, dan PON
     yang menjadi penuh, tidak aktif, atau terhalang
     splitter lama tetap bisa dikirim menjadi penolakan
     umum sesudah klik (putaran 281). */
  const pickedUnavailable = picked !== undefined && unavailable(picked);
  const pickedGone = target !== "" && picked === undefined && ponPorts.isSuccess;
  return (
    <ModalShell title="Move PON" icon={icon} subtitle={subtitle} action="Move" warn dirty={target !== ""} {...{ supported, note, busy, error, onClose, supportError, onRetrySupport, supportRetryBusy, blockedReason }}
                disabled={picked === undefined || pickedUnavailable || splitterUnknown || ponChanged}
                /* Sebab kaki hanya yang belum tampil (putaran 591,
                   pola drawer putaran 590): PON berubah sudah
                   banner, PON terpilih tidak tersedia atau hilang
                   sudah galat isian, memuat dan gagal daftar PON
                   sudah nota isian, dan tidak ada PON tujuan atau
                   semuanya terhalang sudah teks badan. Yang
                   tinggal di kaki ikatan splitter yang belum
                   terbaca (tanpa tampilan badan) dan belum memilih
                   PON tujuan. Penahan Move tetap rantai penuh. */
                disabledReason={splitterUnknown
                  ? splitters.isPending ? "Loading the splitter binding…"
                    : splitters.data?.truncated ? "The splitter list is incomplete, so the splitter binding could not be verified."
                      : "Failed to load the splitter binding."
                  : picked === undefined && !ponPorts.isPending && !ponPorts.isError && !pickedGone
                    && ports.length > 0 && !ports.every(unavailable)
                    ? "Select a destination PON first."
                  : undefined}
                onSubmit={() => picked && !ponChanged && onSubmit({ board: picked.slot, port: picked.port })}>
      {ponChanged && (
        <NoticeBanner tone="warn" role="status" className="mb-4">
          This ONU moved to another PON on the server while this dialog was open. The current PON below is the latest one; close and reopen this dialog to review it before moving.
        </NoticeBanner>
      )}
      <Row label="Current PON">
        <span className={monoMutedText}>{ponLabel(currentSlot, currentPort)}</span>
      </Row>
      {/* Select tetap setinggi field selama daftar PON dimuat
          atau gagal, dalam keadaan nonaktif: teks pendek lama
          menyusutkan modal lalu melompat saat pilihan tiba
          (putaran 125). */}
      <Row label="Destination PON" error={pickedUnavailable || pickedGone ? "The selected PON is no longer available. Select another PON." : undefined}>
        <>
          {/* Nota keadaan daftar dan penjelasan tidak ada PON
              tujuan terhubung ke select-nya (putaran 205). */}
          <Select value={target} onChange={setTarget} placeholder="Select a PON…" label="Destination PON" autoFocus mono disabled={ponPorts.isPending || ponPorts.isError}
                  ariaDescribedBy={ponPorts.isPending || ponPorts.isError ? "onu-move-note" : (ports.length === 0 || ports.every(unavailable)) ? "onu-move-empty" : undefined}>
            {ports.map((p) => {
              // PON penuh, tidak aktif, atau terhalang ikatan
              // splitter tidak bisa menerima ONU pindahan:
              // matikan pilihannya di sini, bukan gagal di device
              // sesudah job berjalan. Backend menolak ketiganya
              // juga sebelum perintah dikirim.
              const full = p.used_index_count >= p.capacity;
              const down = ponStateIs(p.oper_state, "down");
              const blocked = splitterBlock(p);
              return (
                <option key={p.id} value={`${p.slot}/${p.port}`} disabled={full || down || blocked}>
                  {ponLabel(p.slot, p.port)} ({p.used_index_count} of {p.capacity} {pluralUnit("ONU", p.capacity)} indexes used){full ? " · full" : down ? " · inactive" : blocked ? " · splitter bound to another PON" : ""}
                </option>
              );
            })}
          </Select>
          <FilterStateNote id="onu-move-note" loading={ponPorts.isPending} error={ponPorts.isError ? "Failed to load the PON list." : null} onRetry={() => ponPorts.refetch()} retryBusy={ponPorts.isFetching} label="Destination PON" />
        </>
      </Row>
      {ponPorts.isSuccess && ports.length === 0 && (
        <p id="onu-move-empty" className={mutedText}>No other PONs detected on this OLT yet, so this ONU cannot be moved yet.</p>
      )}
      {ports.length > 0 && ports.every(unavailable) && (
        <p id="onu-move-empty" className={mutedText}>All other PONs are full, inactive, or blocked by the splitter binding, so this ONU cannot be moved yet.</p>
      )}
    </ModalShell>
  );
}
