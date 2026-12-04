/** Salin teks ke clipboard dengan cadangan untuk konteks tidak aman.
 *
 * Nexfiber dilayani lewat HTTP di LAN, bukan secure context, sehingga
 * Clipboard API (`navigator.clipboard`) tidak tersedia dan salin gagal
 * diam-diam. Helper ini mencoba Clipboard API dulu, lalu jatuh ke
 * seleksi textarea sementara + `execCommand("copy")` yang bekerja di
 * HTTP. Mengembalikan true hanya bila salah satu jalur benar-benar
 * menyalin, supaya pemanggil bisa menampilkan petunjuk salin manual
 * bila keduanya gagal. */
export async function copyText(text: string): Promise<boolean> {
  if (!text) return false;
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Lanjut ke cadangan di bawah.
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, text.length);
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}
