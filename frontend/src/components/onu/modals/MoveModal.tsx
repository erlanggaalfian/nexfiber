/** Pindah ONU ke PON lain (kind `move`, sudah didukung backend: pre-check PON tujuan
 *  ada di DB OLT ini dan bentrok onu_index di PON tujuan ditolak sebelum perintah).
 *  Daftar PON diambil dari endpoint pon-ports OLT; PON asal tidak ditawarkan. */
import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, type PonPort, type Splitter } from "../../../lib/api";
import { FilterStateNote, monoMutedText, mutedText } from "../../crud";
import { pluralUnit, ponLabel } from "../../data";
import { ModalShell, Row, Select, type SupportErrProps } from "./ModalShell";

export function MoveModal(
  { oltId, currentSlot, currentPort, splitterId, supported, note, busy, error, onClose, onSubmit, icon, subtitle, supportError, onRetrySupport, supportRetryBusy }:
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
  const ponPorts = useQuery({
    queryKey: ["pon-ports", oltId],
    queryFn: () => api<PonPort[]>(`/api/olts/${oltId}/pon-ports`),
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
    queryFn: () => api<Splitter[]>("/api/splitters"),
    enabled: splitterId != null,
  });
  const splitter = splitterId != null ? splitters.data?.find((s) => s.id === splitterId) : undefined;
  const splitterUnknown = splitterId != null && (splitters.isPending || splitters.isError || (splitters.isSuccess && !splitter));
  const boundPonId = splitter?.pon_port_id ?? null;
  const splitterBlock = (p: (typeof ports)[number]) => boundPonId != null && p.id !== boundPonId;
  /* PON tujuan tidak bisa menerima ONU ini bila penuh,
     tidak aktif, atau terhalang ikatan splitter: ketiganya
     ditolak backend sebelum perintah dikirim. Kapasitas di
     bawah ONU ID lama TIDAK lagi menahan: worker move
     memilih indeks bebas baru di PON tujuan, gerbang penuh
     backend menghitung indeks terpakai 1..kapasitas
     (putaran 273). */
  const unavailable = (p: (typeof ports)[number]) =>
    p.onu_count >= p.capacity || p.oper_state === "down" || splitterBlock(p);
  return (
    <ModalShell title="Move PON" icon={icon} subtitle={subtitle} action="Move" warn dirty={target !== ""} {...{ supported, note, busy, error, onClose, supportError, onRetrySupport, supportRetryBusy }}
                disabled={picked === undefined || splitterUnknown}
                disabledReason={splitterUnknown
                  ? splitters.isPending ? "Loading the splitter binding…"
                    : "Failed to load the splitter binding."
                  : picked === undefined
                  ? ponPorts.isPending ? "Loading PON list…"
                    : ponPorts.isError ? "Failed to load the PON list."
                    : ports.length === 0 ? "No other PONs detected on this OLT yet."
                    : ports.every(unavailable)
                      ? "All other PONs are full, inactive, or blocked by the splitter binding."
                      : "Select a destination PON first."
                  : undefined}
                onSubmit={() => picked && onSubmit({ board: picked.slot, port: picked.port })}>
      <Row label="Current PON">
        <span className={monoMutedText}>{ponLabel(currentSlot, currentPort)}</span>
      </Row>
      {/* Select tetap setinggi field selama daftar PON dimuat
          atau gagal, dalam keadaan nonaktif: teks pendek lama
          menyusutkan modal lalu melompat saat pilihan tiba
          (putaran 125). */}
      <Row label="Destination PON">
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
              const full = p.onu_count >= p.capacity;
              const down = p.oper_state === "down";
              const blocked = splitterBlock(p);
              return (
                <option key={p.id} value={`${p.slot}/${p.port}`} disabled={full || down || blocked}>
                  {ponLabel(p.slot, p.port)} ({p.onu_count} of {p.capacity} {pluralUnit("ONU", p.capacity)}){full ? " · full" : down ? " · inactive" : blocked ? " · splitter bound to another PON" : ""}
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
