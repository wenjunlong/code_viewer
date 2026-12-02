import { defineConfig, devices } from '@playwright/test'

const baseURL = process.env.A_SYSTEM_REAL_API_BASE_URL
const executablePath = process.env.A_SYSTEM_PLAYWRIGHT_EXECUTABLE_PATH
if (!baseURL) throw new Error('A_SYSTEM_REAL_API_BASE_URL is required')

export default defineConfig({
  testDir: './tests',
  testMatch: 'real-api-smoke.spec.ts',
  timeout: 30_000,
  forbidOnly: true,
  retries: 0,
  workers: 1,
  outputDir: 'test-results/real-api/artifacts',
  reporter: [
    ['line'],
    ['html', { outputFolder: 'test-results/real-api/report', open: 'never' }],
    ['json', { outputFile: 'test-results/G02/real-api-results.json' }],
  ],
  use: {
    ...devices['Desktop Chrome'],
    browserName: 'chromium',
    launchOptions: executablePath ? { executablePath } : undefined,
    baseURL,
    screenshot: process.env.CI ? 'on' : 'only-on-failure',
    trace: process.env.CI ? 'on' : 'retain-on-failure',
  },
})

