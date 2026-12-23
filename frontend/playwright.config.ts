import { defineConfig } from '@playwright/test'

const port = Number(process.env.FM_TEST_PORT || 18760)
const baseURL = 'http://127.0.0.1:' + port
export default defineConfig({
  testDir: './tests/e2e',
  workers: 1,
  timeout: 45_000,
  expect: { timeout: 15_000 },
  reporter: 'list',
  use: { baseURL, browserName: 'chromium', viewport: { width: 1440, height: 900 }, locale: 'zh-CN' },
  webServer: {
    cwd: '..',
    command: 'python -B -X utf8 -m contracts.s6.serve --port ' + port,
    url: baseURL + '/readyz',
    reuseExistingServer: false,
    timeout: 60_000,
  },
})
