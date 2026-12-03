import { defineConfig, devices } from '@playwright/test'

const baseURL = process.env.A_SYSTEM_DEPLOYED_BASE_URL
const executablePath = process.env.A_SYSTEM_PLAYWRIGHT_EXECUTABLE_PATH
if (!baseURL) throw new Error('A_SYSTEM_DEPLOYED_BASE_URL is required')

export default defineConfig({
  testDir: './tests',
  testMatch: 'graph-visualization.spec.ts',
  timeout: 30_000,
  fullyParallel: false,
  forbidOnly: true,
  retries: 0,
  workers: 1,
  outputDir: 'test-results/deployed/artifacts',
  reporter: [
    ['line'],
    ['html', { outputFolder: 'test-results/deployed/report', open: 'never' }],
    ['json', { outputFile: 'test-results/G02/deployed-graph-results.json' }],
  ],
  use: {
    baseURL,
    launchOptions: executablePath ? { executablePath } : undefined,
    screenshot: 'on',
    trace: 'retain-on-failure',
  },
  projects: [
    {
      name: 'desktop',
      use: {
        ...devices['Desktop Chrome'],
        browserName: 'chromium',
        viewport: { width: 1280, height: 800 },
      },
    },
    {
      name: 'mobile',
      use: {
        ...devices['iPhone 13'],
        browserName: 'chromium',
        viewport: { width: 390, height: 844 },
      },
    },
  ],
})
