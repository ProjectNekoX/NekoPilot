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
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          if (id.includes('lucide-react')) return 'vendor-icons'
          if (id.includes('react-dom') || id.includes('react') || id.includes('scheduler')) {
            return 'vendor-react'
          }
          return 'vendor-misc'
        },
      },
    },
  },
})
