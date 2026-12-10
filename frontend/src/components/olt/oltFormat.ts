/** Format angka metrik OLT: definisinya kini satu sumber di
 *  components/data (fmtUptime, fmtPct) supaya tab OLT, Dashboard,
 *  dan panel TR-069 tidak menampilkan angka yang sama berbeda.
 *  Berkas ini hanya meneruskan nama lama untuk pemanggil tab OLT. */
export { fmtPct as pct, fmtUptime } from "../data";
