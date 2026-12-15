import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Dev: the backend runs on :8080 and the browser talks to Vite only (same origin, so cookies work).
  server: { proxy: { '/api': 'http://127.0.0.1:8080', '/auth': 'http://127.0.0.1:8080', '/health': 'http://127.0.0.1:8080' } },
  build: { sourcemap: false },
});
