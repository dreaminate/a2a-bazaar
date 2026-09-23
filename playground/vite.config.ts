import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// `/api/*` is proxied to the market service so the playground works in dev
// without CORS gymnastics and in docker via nginx with the same path shape.
// Override the market origin with MARKET_URL (e.g. when :8000 is taken).
const marketUrl = process.env.MARKET_URL ?? "http://127.0.0.1:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: marketUrl,
        changeOrigin: true,
        rewrite: (path) => path.replace(/^\/api/, ""),
      },
    },
  },
});
