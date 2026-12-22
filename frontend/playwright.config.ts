import { defineConfig, devices } from '@playwright/test'

const backendPython =
  process.platform === 'win32' ? '.venv\\Scripts\\python.exe' : '.venv/bin/python'

export default defineConfig({
  testDir: './e2e',
  timeout: 60_000,
  retries: 1,
  workers: 1, // 串行：Agent 请求耗时长，避免并发压垮
  reporter: 'list',
  use: {
    baseURL: 'http://127.0.0.1:5173',
    viewport: { width: 1440, height: 900 },
    trace: 'on-first-retry',
    locale: 'zh-CN',
  },
  projects: [
    {
      name: 'chromium',
      use: {
        ...devices['Desktop Chrome'],
        // 本机未安装 Playwright 自带 Chromium 时，可用 PLAYWRIGHT_CHANNEL=chrome 复用系统浏览器
        channel: process.env.PLAYWRIGHT_CHANNEL || undefined,
      },
    },
  ],
  webServer: [
    {
      command: `${backendPython} -X utf8 -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --log-level warning`,
      url: 'http://127.0.0.1:8000/health',
      reuseExistingServer: true,
      timeout: 30_000,
      cwd: '..',
      env: {
        AUTH_ENABLED: 'false',
        EMBEDDING_ENABLED: 'false',
        HF_HUB_OFFLINE: '1',
      },
    },
    {
      command: 'npm run dev',
      url: 'http://127.0.0.1:5173',
      reuseExistingServer: true,
      timeout: 30_000,
    },
  ],
})
