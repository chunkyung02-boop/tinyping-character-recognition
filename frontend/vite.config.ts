import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import { VitePWA } from 'vite-plugin-pwa'

export default defineConfig({
  server: { host: true, port: 5180, strictPort: true, watch: { ignored: ['**/reference/**'] } }, // 같은 와이파이의 휴대폰에서 접속 가능 (5173·8000은 다른 프로젝트 사용 중)
  preview: { host: true, port: 5181, strictPort: true },
  plugins: [
    react(),
    VitePWA({
      registerType: 'autoUpdate',
      includeAssets: ['apple-touch-icon.png', 'models/*.glb'],
      manifest: {
        name: '티니핑 찾기',
        short_name: '티니핑찾기',
        description: 'AI가 사진 속 티니핑을 분류해드려요',
        lang: 'ko',
        theme_color: '#ff9cc2',
        background_color: '#ffe3ef',
        display: 'standalone',
        orientation: 'any',
        icons: [
          { src: 'icon-192.png', sizes: '192x192', type: 'image/png' },
          { src: 'icon-512.png', sizes: '512x512', type: 'image/png', purpose: 'any maskable' },
        ],
      },
      workbox: {
        globPatterns: ['**/*.{js,css,html,png,svg,glb}'],
        maximumFileSizeToCacheInBytes: 6 * 1024 * 1024,
      },
    }),
  ],
})
