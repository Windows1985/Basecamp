import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Flask serves the built files at /dashboard/. In development everything outside
// that path goes to Flask, so the log form and the API work the same way.
export default defineConfig({
  base: "/dashboard/",
  plugins: [react()],
  server: {
    proxy: { "^/(?!dashboard)": process.env.BASECAMP_API || "http://localhost:5000" },
  },
  build: {
    chunkSizeWarningLimit: 700,
  },
});
