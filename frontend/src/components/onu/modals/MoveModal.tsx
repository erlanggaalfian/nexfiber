/** Pindah ONU ke PON lain (kind `move`, sudah didukung backend: pre-check PON tujuan
 *  ada di DB OLT ini dan bentrok onu_index di PON tujuan ditolak sebelum perintah).
 *  Daftar PON diambil dari endpoint pon-ports OLT; PON asal tidak ditawarkan. */
import { useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api, type PonPort } from "../../../lib/api";
import { Button } from "../../ui/button";
import { ponLabel } from "../../data";
import { ModalShell, Row, Select } from "./ModalShell";

export function MoveModal(
  { oltId, currentSlot, currentPort, supported, note, busy, error, onClose, onSubmit, icon, subtitle }:
  {
    oltId: number;
    currentSlot: number;
    currentPort: number;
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
  return (
    <ModalShell title="Pindah PON" icon={icon} subtitle={subtitle} action="Pindah" warn dirty={target !== ""} {...{ supported, note, busy, error, onClose }}
                disabled={picked === undefined}
                disabledReason={picked === undefined
                  ? ponPorts.isPending ? "Memuat daftar PON…"
                    : ponPorts.isError ? "Daftar PON gagal dimuat."
                    : ports.length === 0 ? "Tidak ada PON lain di OLT ini."
                    : ports.every((p) => p.onu_count >= p.capacity || p.oper_state === "down")
                      ? "Semua PON lain penuh atau tidak aktif."
                      : "Pilih PON tujuan dulu."
                  : undefined}
                onSubmit={() => picked && onSubmit({ board: picked.slot, port: picked.port })}>
      <Row label="PON saat ini">
        <span className="font-mono-num text-sm text-muted">{ponLabel(currentSlot, currentPort)}</span>
      </Row>
      {/* Select hanya tampil sesudah daftar PON tiba (pola MgmtIpModal):
          select kosong yang aktif saat memuat/gagal terbaca seperti
          OLT tanpa PON lain. */}
      <Row label="PON tujuan">
        {ponPorts.isPending ? (
          <p className="text-sm text-muted" role="status">Memuat daftar PON…</p>
        ) : ponPorts.isError ? (
          <span className="flex flex-wrap items-center gap-2">
            <span className="text-sm text-down">Daftar PON gagal dimuat.</span>
            <Button size="sm" variant="secondary" aria-label="Coba lagi memuat daftar PON" onClick={() => ponPorts.refetch()} busy={ponPorts.isFetching}>Coba lagi</Button>
          </span>
        ) : (
          <Select value={target} onChange={setTarget} placeholder="Pilih PON…" label="PON tujuan" autoFocus mono>
            {ports.map((p) => {
              // PON penuh atau tidak aktif tidak bisa menerima ONU
              // pindahan: matikan pilihannya di sini, bukan gagal di
              // perangkat sesudah job berjalan. Backend menolak keduanya
              // juga sebelum perintah dikirim.
              const full = p.onu_count >= p.capacity;
              const down = p.oper_state === "down";
              return (
                <option key={p.id} value={`${p.slot}/${p.port}`} disabled={full || down}>
                  {ponLabel(p.slot, p.port)} ({p.onu_count}/{p.capacity} ONU){full ? " · penuh" : down ? " · tidak aktif" : ""}
                </option>
              );
            })}
          </Select>
        )}
      </Row>
      {ponPorts.isSuccess && ports.length === 0 && (
        <p className="text-sm text-muted">Tidak ada PON lain di OLT ini, ONU ini belum bisa dipindah.</p>
      )}
      {ports.length > 0 && ports.every((p) => p.onu_count >= p.capacity || p.oper_state === "down") && (
        <p className="text-sm text-muted">Semua PON lain penuh atau tidak aktif, ONU ini belum bisa dipindah.</p>
      )}
    </ModalShell>
  );
}
