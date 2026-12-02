# A System Frontend

Vue 3 + TypeScript + Vite frontend for the V1 API.

```bash
npm ci
npm run dev
```

The development server proxies `/api` and `/health` to `http://127.0.0.1:8000`.
Production builds use same-origin API requests and can be served by the backend or an existing reverse proxy.

Validation:

```bash
npm run typecheck
npm run build
npm run test:e2e
# build plus all browser scenarios
npm run verify
# production frontend, real FastAPI, OIDC session, and CSRF
../scripts/verify_frontend_real_api.sh
```

The Playwright suite covers the six V1 acceptance journeys in desktop (1280px)
and mobile (390px) projects. CI retains traces, screenshots, and the HTML report
under `test-results/` when a scenario fails.

Use Node 20.19.x and npm 10.8.2. After dependency metadata changes, regenerate
and commit the lock file from a networked environment:

```bash
npm install --package-lock-only
npm ci
npm run verify
```

CI, Docker builds, and verification scripts fail with a nonzero `not-run`
result when the committed lock file or required browser dependencies are absent.
