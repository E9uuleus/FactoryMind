import { defineConfig } from '@playwright/test'

const remote = process.env.FM_PAGES_URL
const port = Number(process.env.FM_PAGES_PORT ?? 18762)
const baseURL = remote ?? 'http://127.0.0.1:' + port + '/FactoryMind/'
export default defineConfig({
  testDir: './tests/pages',
  workers: 1,
  timeout: 60_000,
  expect: { timeout: 15_000 },
  reporter: 'list',
  use: { baseURL, browserName: 'chromium', viewport: { width: 1440, height: 960 }, locale: 'zh-CN' },
  webServer: remote ? undefined : {
    command: 'npm run preview -- --outDir pages --base /FactoryMind/ --host 127.0.0.1 --strictPort --port ' + port,
    url: baseURL, reuseExistingServer: false,
  },
})
