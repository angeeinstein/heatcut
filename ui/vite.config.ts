import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// During development, `npm run dev` passes API calls on to a running HeatCut.
const backend = process.env.HEATCUT_BACKEND ?? 'http://localhost:8000';

export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': { target: backend, ws: true } } },
  build: { target: 'es2022', chunkSizeWarningLimit: 1200 },
});
