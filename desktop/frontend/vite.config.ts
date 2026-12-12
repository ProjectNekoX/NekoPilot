import path from 'node:path'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  cacheDir: path.resolve(__dirname, '../../.cache/vite'),
  server: {
    port: 34115,
    strictPort: true,
  },
})
