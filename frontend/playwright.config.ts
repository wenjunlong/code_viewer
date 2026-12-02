import { defineConfig, devices } from '@playwright/test'

const executablePath = process.env.A_SYSTEM_PLAYWRIGHT_EXECUTABLE_PATH

export default defineConfig({
  testDir: './tests',
  testIgnore: 'real-api-smoke.spec.ts',
  timeout: 30_000,
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  workers: process.env.CI ? 1 : undefined,
  outputDir: 'test-results/artifacts',
  reporter: process.env.CI ? [
    ['line'],
    ['html', { outputFolder: 'test-results/report', open: 'never' }],
    ['json', { outputFile: 'test-results/G02/mock-results.json' }],
  ] : 'list',
  use: {
    baseURL: 'http://127.0.0.1:5173',
    launchOptions: executablePath ? { executablePath } : undefined,
    screenshot: process.env.CI ? 'on' : 'only-on-failure',
    trace: process.env.CI ? 'on' : 'retain-on-failure',
  },
  webServer: {
    command: 'npm run dev -- --strictPort',
    url: 'http://127.0.0.1:5173',
    reuseExistingServer: !process.env.CI,
    timeout: 60_000,
  },
  projects: [
    { name: 'desktop', use: { ...devices['Desktop Chrome'], browserName: 'chromium', viewport: { width: 1280, height: 800 } } },
    { name: 'mobile', use: { ...devices['iPhone 13'], browserName: 'chromium', viewport: { width: 390, height: 844 } } },
  ],
})
