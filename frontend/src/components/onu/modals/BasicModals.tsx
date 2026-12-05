/** Modal satu/dua field: Change ONU type, Update ONU external ID, Configure speed profiles,
 *  Replace ONU by SN. Semuanya memakai `ModalShell` yang sama. */
import { useState } from "react";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import type { OnuConfigOptions } from "../../../lib/onuActions";
import { profileLabel } from "../../data";
import { ModalShell, Row, Select, field } from "./ModalShell";

type Common = {
  supported: boolean | null;
  note?: string | null;
  busy?: boolean;
  error?: string | null;
  onClose: () => void;
};

export function OnuTypeModal(
  { options, current, onSubmit, ...c }:
  Common & {
    options: OnuConfigOptions | undefined;
    current: number | null;
    onSubmit: (body: { onu_type_id: number }) => void;
  },
) {
  const [id, setId] = useState(current === null ? "" : String(current));
  // Tipe nonaktif tidak ada di opsi (backend memfilter is_active): nilai awal seperti
  // itu tidak boleh bisa dikirim ulang — Save mati sampai tipe aktif dipilih.
  const idInList = (options?.onu_types ?? []).some((t) => String(t.id) === id);
  const unchanged = id === (current === null ? "" : String(current));
  return (
    <ModalShell title="Ubah tipe ONU" action="Ubah" {...c} dirty={!unchanged} disabled={unchanged || id === "" || !idInList}
                disabledReason={id === "" ? "Pilih tipe ONU dulu." : undefined}
                onSubmit={() => id !== "" && idInList && onSubmit({ onu_type_id: Number(id) })}>
      <Row label="Tipe ONU" error={
        id !== "" && !idInList ? "Tipe tersimpan tidak aktif lagi. Pilih tipe aktif."
        : id === "" && current !== null ? "Pilih tipe ONU." : undefined
      }>
        <Select value={id} onChange={setId} placeholder="Pilih tipe…" label="Tipe ONU" autoFocus>
          {(options?.onu_types ?? []).map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
        </Select>
      </Row>
    </ModalShell>
  );
}

export function ExternalIdModal(
  { current, onSubmit, ...c }:
  Common & { current: string | null; onSubmit: (body: { external_id: string | null }) => void },
) {
  const [v, setV] = useState(current ?? "");
  // Backend max_length 50: batasi di input supaya kesalahan tertangkap sebelum submit.
  // Bandingkan sesudah trim: spasi saja bukan perubahan (nilai efektifnya null),
  // jadi Simpan tidak aktif untuk penghapusan yang sebenarnya tidak mengubah apa pun.
  const effective = v.trim() === "" ? null : v.trim();
  const unchanged = effective === current;
  return (
    <ModalShell title="Perbarui ID eksternal ONU" action="Simpan" {...c} dirty={!unchanged}
                disabled={unchanged || v.trim().length > 50}
                onSubmit={() => onSubmit({ external_id: effective })}>
      <Row label="ID eksternal ONU" hint={current ? "Maksimal 50 karakter. Kosongkan untuk menghapus." : "Maksimal 50 karakter."}>
        <input className={`${field} font-mono-num`} value={v} autoComplete="off" aria-label="ID eksternal ONU" autoFocus={shouldAutoFocus()}
               maxLength={50} onChange={(e) => setV(e.target.value)} />
      </Row>
    </ModalShell>
  );
}

export function SpeedProfileModal(
  { options, current, currentName, onSubmit, ...c }:
  Common & {
    options: OnuConfigOptions | undefined;
    current: { download: number | null; upload: number | null };
    /** Nama profil saat ini, hanya untuk menampilkan nilai lama yang tidak ada di daftar aktif. */
    currentName?: { download: string | null; upload: string | null };
    onSubmit: (body: { upload_profile: number | null; download_profile: number | null }) => void;
  },
) {
  const [dn, setDn] = useState(current.download === null ? "" : String(current.download));
  const [up, setUp] = useState(current.upload === null ? "" : String(current.upload));
  const list = options?.speed_profiles ?? [];
  const byDir = (dir: string) =>
    list.filter((p) => !p.direction || p.direction === dir);
  // Nilai lama yang tidak ada di daftar (mis. profil nonaktif) tetap ditampilkan
  // sebagai info, supaya select tidak kosong padahal state masih menyimpan nilai itu
  // — tetapi TIDAK boleh dikirim ulang: Save mati selama arah yang terpilih adalah
  // nilai fallback di luar daftar aktif.
  const fallback = (value: string, name: string | null | undefined) =>
    value !== "" && !list.some((p) => String(p.id) === value) && name
      ? <option key={value} value={value}>{name}</option>
      : null;
  const dnStale = dn !== "" && !list.some((p) => String(p.id) === dn);
  const upStale = up !== "" && !list.some((p) => String(p.id) === up);
  // Placeholder kosong = lewati arah itu (backend hanya mengubah arah yang terisi),
  // jadi labelnya mengikuti ada tidaknya nilai awal: "Jangan ubah" bila sudah ada,
  // "Pilih profil…" bila memang masih kosong. Save mati bila kedua arah kosong,
  // sama seperti validasi backend "Pilih minimal satu profile".
  const unchanged = dn === (current.download === null ? "" : String(current.download))
    && up === (current.upload === null ? "" : String(current.upload));
  return (
    <ModalShell title="Konfigurasi profil kecepatan" action="Simpan" {...c} dirty={!unchanged}
                disabled={unchanged || (dn === "" && up === "") || dnStale || upStale}
                disabledReason={dn === "" && up === "" ? "Pilih minimal satu profil dulu." : undefined}
                onSubmit={() => onSubmit({
                  download_profile: dn === "" ? null : Number(dn),
                  upload_profile: up === "" ? null : Number(up),
                })}>
      <Row label="Profil unduh" error={dnStale ? "Profil tersimpan tidak aktif lagi. Pilih profil aktif." : undefined}>
        <Select value={dn} onChange={setDn} autoFocus
                placeholder={current.download === null ? "Pilih profil…" : "Jangan ubah"}
                label="Profil unduh">
          {fallback(dn, currentName?.download)}
          {byDir("download").map((p) => <option key={p.id} value={p.id}>{profileLabel(p.name, p.speed_kbps)}</option>)}
        </Select>
      </Row>
      <Row label="Profil unggah" error={
        upStale ? "Profil tersimpan tidak aktif lagi. Pilih profil aktif."
        : dn === "" && up === "" && !unchanged ? "Pilih minimal satu profil untuk diubah." : undefined
      }>
        <Select value={up} onChange={setUp}
                placeholder={current.upload === null ? "Pilih profil…" : "Jangan ubah"}
                label="Profil unggah">
          {fallback(up, currentName?.upload)}
          {byDir("upload").map((p) => <option key={p.id} value={p.id}>{profileLabel(p.name, p.speed_kbps)}</option>)}
        </Select>
      </Row>
    </ModalShell>
  );
}

export function ReplaceSnModal(
  { currentSn, onSubmit, ...c }:
  Common & { currentSn: string; onSubmit: (body: { new_sn: string }) => void },
) {
  const [sn, setSn] = useState("");
  // Samakan dengan backend: ^[A-Z0-9]{8,20}$ setelah upper (bukan sekadar >= 4).
  const ok = /^[A-Z0-9]{8,20}$/.test(sn) && sn !== currentSn.toUpperCase();
  return (
    <ModalShell title="Ganti ONU berdasarkan nomor seri" action="Ganti" {...c} dirty={sn !== ""} disabled={!ok}
                disabledReason={sn === "" ? "Isi nomor seri baru dulu." : undefined}
                onSubmit={() => ok && onSubmit({ new_sn: sn })}>
      <Row label="Nomor seri saat ini">
        <span className="font-mono-num text-sm text-muted">{currentSn}</span>
      </Row>
      {/* Galat lewat prop error Row: Row memasang aria-invalid dan
          aria-describedby ke input; span kustom lama memutus hubungan
          itu karena anak Row bukan lagi satu kontrol. */}
      <Row label="Nomor seri baru" error={sn !== "" && !ok
        ? sn === currentSn.toUpperCase()
          ? "Nomor seri baru sama dengan nomor seri saat ini."
          : "Nomor seri harus 8 sampai 20 huruf kapital atau angka."
        : undefined}>
        <input className={`${field} font-mono-num`} value={sn} autoComplete="off" spellCheck={false} aria-label="Nomor seri baru" autoFocus={shouldAutoFocus()}
               placeholder="Nomor seri ONU pengganti"
               onChange={(e) => setSn(e.target.value.trim().toUpperCase())} />
      </Row>
    </ModalShell>
  );
}
