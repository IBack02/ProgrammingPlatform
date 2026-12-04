/// <reference types="vitest/config" />
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Data files from ../data (verified catalog, synthetic fixtures) are imported directly
// as JSON so there is one source of truth; GLB assets are served from public/models.
export default defineConfig(({ mode }) => {
  if (mode === 'dbug') {
    // dbug.ink bundle is committed to a PUBLIC repo; Django passes the key at runtime.
    // Variables already in process.env win over .env.local, so blank the key before Vite loads env files.
    const env = (globalThis as unknown as { process: { env: Record<string, string | undefined> } }).process.env;
    env.VITE_GOOGLE_MAPS_API_KEY = '';
  }
  return {
    plugins: [react()],
    server: { port: 5173, strictPort: false },
    preview: { port: 4173 },
    build: { chunkSizeWarningLimit: 1500 },
    test: { environment: 'node', include: ['src/**/*.test.ts'] },
  };
});
