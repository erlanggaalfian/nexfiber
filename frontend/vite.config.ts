import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: { "/api": process.env.NEXFIBER_API ?? "http://127.0.0.1:8000" },
  },
  build: {
    rollupOptions: {
      output: {
        /* Pecah vendor dari chunk utama (putaran 302): index
           lama 962 kB memuat React dan semua pustaka bersama
           kode aplikasi, jadi tiap deploy membatalkan cache
           pustaka yang tidak berubah. React dan kawan
           intinya satu chunk, sisa node_modules satu chunk
           lain; sisa pustaka hanya bergantung pada React,
           tidak sebaliknya, jadi tidak ada siklus antar
           chunk vendor. Chunk rute lazy tidak berubah. */
        manualChunks(id) {
          if (!id.includes("node_modules")) return undefined;
          if (/node_modules\/(react|react-dom|scheduler)\//.test(id)) return "vendor-react";
          /* Keluarga pustaka yang hanya bergantung pada React
             dipisah supaya tidak ada chunk di atas 500 kB
             (putaran 302): radix, TanStack, dan router tidak
             saling mengimpor, jadi pemisahannya tidak
             membuat siklus antar chunk. */
          if (id.includes("node_modules/radix-ui/") || id.includes("node_modules/@radix-ui/")) return "vendor-radix";
          if (id.includes("node_modules/@tanstack/")) return "vendor-query";
          if (/node_modules\/react-router/.test(id)) return "vendor-router";
          return "vendor";
        },
      },
    },
  },
});
