import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { CheckCircle, Info, Warning, X } from "@phosphor-icons/react";
import { describeJobError, formatJobError } from "../../lib/jobError";

/* Sistem toast (DESIGN §13): hanya untuk hasil job yang selesai saat user sudah
   pindah halaman. Maksimal 3 toast tampil; sukses/info hilang sendiri 5 detik,
   error menetap sampai ditutup tombol ×.
   Posisi: fixed kanan bawah di desktop; di <768px di ATAS bottom nav
   (64px + safe-area + 12px) supaya tidak tertutup navigasi bawah.
   Animasi masuk memakai keyframe `fade-in` yang sudah ada di styles/index.css
   (fade + geser 4px, 200ms = motion-fade), animasi keluar memakai keyframe
   `dialog-fade-out` di file yang sama (fade 200ms ease-in = motion-fade
   keluar) + tunda-unmount 200ms di ToastCard; keduanya mati saat
   prefers-reduced-motion. Timer auto-dismiss dijeda saat pointer/fokus masuk
   ke kartu toast, dilanjutkan saat keluar. Pesan error dipetakan ke ringkasan
   yang bisa ditindaklanjuti lewat `lib/jobError.ts` (dipakai bersama
   OltSyncProgress); pesan mentah backend tetap tersedia lewat atribut `title`.
   Shell toast (rounded-xl, aksen kiri, ikon, tombol tutup) tidak berubah. */

export type ToastKind = "success" | "error" | "info";

type ToastItem = { id: number; kind: ToastKind; message: string; detail?: string | null };

export type ToastApi = {
  success: (message: string) => number;
  /** Tanpa `detail`, pesan error mentah dipetakan lewat jobError seperti
   *  semula. Dengan `detail` (termasuk null), `message` dianggap sudah
   *  siap tampil (mis. label job + ringkasan) dan `detail` menjadi
   *  tooltip pesan mentahnya. */
  error: (message: string, detail?: string | null) => number;
  info: (message: string) => number;
  dismiss: (id: number) => void;
};

const ToastContext = createContext<ToastApi | null>(null);

const MAX_TOASTS = 3;
const AUTO_DISMISS_MS = 5000;
const EXIT_MS = 200;

const KIND_META: Record<ToastKind, { icon: typeof Info; iconClass: string; accentClass: string; role: "status" | "alert" }> = {
  success: { icon: CheckCircle, iconClass: "text-up", accentClass: "bg-up", role: "status" },
  error: { icon: Warning, iconClass: "text-down", accentClass: "bg-down", role: "alert" },
  info: { icon: Info, iconClass: "text-brand", accentClass: "bg-brand", role: "status" },
};

function ToastCard({ item, duration, onClose }: { item: ToastItem; duration: number | null; onClose: () => void }) {
  const meta = KIND_META[item.kind];
  const Icon = meta.icon;
  const [leaving, setLeaving] = useState(false);
  /* Timer tinggal di kartu (bukan provider) supaya jeda/lanjut saat hover/fokus
     tidak butuh plumbing bolak-balik: sisa waktu disimpan di ref, timer
     dihidupkan ulang dengan sisa itu saat pointer/fokus keluar. */
  const remainingRef = useRef(duration);
  const startedRef = useRef(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const exitTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const finish = useCallback(() => {
    if (leaving) return;
    setLeaving(true);
    exitTimerRef.current = setTimeout(onClose, EXIT_MS);
  }, [leaving, onClose]);

  const startTimer = useCallback(() => {
    if (remainingRef.current === null || remainingRef.current <= 0) return;
    startedRef.current = Date.now();
    timerRef.current = setTimeout(finish, remainingRef.current);
  }, [finish]);

  const pause = useCallback(() => {
    if (timerRef.current === null) return;
    clearTimeout(timerRef.current);
    timerRef.current = null;
    if (remainingRef.current !== null) {
      remainingRef.current = Math.max(remainingRef.current - (Date.now() - startedRef.current), 0);
    }
  }, []);

  const resume = useCallback(() => {
    if (leaving || timerRef.current !== null) return;
    startTimer();
  }, [leaving, startTimer]);

  useEffect(() => {
    startTimer();
    return () => {
      if (timerRef.current !== null) clearTimeout(timerRef.current);
      if (exitTimerRef.current !== null) clearTimeout(exitTimerRef.current);
    };
    // Sekali saat mount: durasi toast tidak berubah selama tampil.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <div
      role={meta.role}
      onPointerEnter={pause}
      onPointerLeave={resume}
      onFocus={pause}
      onBlur={resume}
      className={`pointer-events-auto relative flex items-center gap-2.5 overflow-hidden rounded-xl border border-strong bg-surface py-3 pr-3 pl-4 text-sm text-ink shadow-none motion-reduce:animate-none ${
        leaving ? "animate-[dialog-fade-out_var(--motion-fade)_ease-in]" : "animate-[fade-in_var(--motion-fade)_ease-out]"
      }`}
    >
      {/* py-3 dan gap-2.5: bantalan vertikal setoken banner
          (px-4 py-3) dan jarak ikon-teks setoken tile-judul;
          py-2.5/gap-2 lama membuat toast berdetail banyak baris
          (sebab galat menetap) terasa sempit di antara ikon dan
          tombol tutupnya (putaran 220). */}
      {/* Audit §4.4: indikator aksen status di sisi kiri (strip warna sesuai
          status toast), di samping ikon status yang sudah ada. */}
      <span aria-hidden className={`absolute inset-y-0 left-0 w-1 ${meta.accentClass}`} />
      <Icon size={16} className={`shrink-0 ${meta.iconClass}`} aria-hidden />
      <div className="min-w-0 flex-1">
        <p className="break-words">{item.message}</p>
        {/* Detail mentah tampil sebagai baris kedua, bukan hanya tooltip:
            di layar sentuh tooltip tidak terjangkau, padahal toast error
            menetap justru supaya operator bisa membaca sebabnya. Teks
            penuh membungkus utuh (putaran 214): clamp tiga baris + title
            lama menyembunyikan ekor sebab galat dari sentuh/keyboard. */}
        {item.detail && (
          <p className="mt-0.5 break-words text-xs text-secondary">
            {item.detail}
          </p>
        )}
      </div>
      <button
        type="button"
        onClick={finish}
        aria-label="Close notification"
        className="flex size-11 shrink-0 items-center justify-center rounded-md text-muted transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none hover:bg-sunken hover:text-ink active:scale-[0.98]"
      >
        <X size={14} aria-hidden />
      </button>
    </div>
  );
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([]);
  const nextId = useRef(1);

  /* Timer auto-dismiss tinggal di ToastCard (jeda/lanjut hover/fokus + animasi
     keluar), jadi provider hanya menyimpan daftar dan menghapus item. */
  const dismiss = useCallback((id: number) => {
    setItems((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const push = useCallback(
    (kind: ToastKind, message: string, rawDetail?: string | null) => {
      const id = nextId.current++;
      /* Error job dipetakan ke ringkasan actionable (validasi / timeout /
         sintaks device); pesan yang tak terpetakan tampil apa adanya.
         Pesan mentah disimpan di `detail` untuk tooltip. Pemanggil yang
         sudah menyusun pesan tampilnya sendiri (toast hasil job:
         label aksi + ringkasan) mengisi `rawDetail` supaya pemetaan
         tidak menimpa labelnya. */
      const summary = kind === "error" && rawDetail === undefined ? describeJobError(message) : null;
      const display = summary ? formatJobError(message) : message;
      const detail = kind === "error"
        ? (rawDetail === undefined ? (summary?.action ? summary.raw : null) : rawDetail)
        : null;
      // FIFO: toast ke-4 menggeser yang paling lama, total tidak pernah > 3.
      // Yang tergeser hilang langsung tanpa animasi keluar (bukan penutupan).
      setItems((prev) => [...prev.slice(-(MAX_TOASTS - 1)), { id, kind, message: display, detail }]);
      return id;
    },
    [],
  );

  const api: ToastApi = {
    success: (message) => push("success", message),
    error: (message, detail) => push("error", message, detail),
    info: (message) => push("info", message),
    dismiss,
  };

  return (
    <ToastContext.Provider value={api}>
      {children}
      {/* z-50: di atas overlay modal (z-40) dan bottom nav (z-40) agar notifikasi
          hasil job tetap terlihat walau dialog sedang terbuka. */}
      <div className="pointer-events-none fixed right-6 bottom-6 z-50 flex w-80 max-w-[calc(100vw-3rem)] flex-col gap-2 max-md:right-4 max-md:bottom-[calc(64px+env(safe-area-inset-bottom)+12px)] max-md:left-4 max-md:w-auto">
        {items.map((item) => (
          <ToastCard
            key={item.id}
            item={item}
            duration={item.kind === "error" ? null : AUTO_DISMISS_MS}
            onClose={() => dismiss(item.id)}
          />
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast must be used within <ToastProvider>");
  return ctx;
}
