import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Dev only: the API runs on 127.0.0.1:8000. In production Caddy serves the
// built files and proxies /api to the backend container.
export default defineConfig({
  plugins: [react()],
  server: { port: 5173, strictPort: true, proxy: { '/api': 'http://127.0.0.1:8000' } },
  build: { sourcemap: false },
})
