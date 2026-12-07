import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { VitePWA } from "vite-plugin-pwa";
import { resolve } from "path";
import {
  PWA_NAVIGATION_DENYLIST,
  PWA_PRECACHE_GLOBS,
  shouldKeepPrecacheEntry,
} from "./src/config/pwa-config";

/**
 * #2144: dependencies that Vite discovers late because they are behind
 * `React.lazy`/dynamic imports (Mermaid, fabric, CodeMirror, the graph
 * renderer). Discovering one mid-run triggers a "new dependencies optimized"
 * re-bundle, which reloads the page and drops the in-memory session/CSRF state
 * — that reload is the mechanism behind a wave of E2E login timeouts and 401
 * cascades. Listing them here pre-bundles everything at server start instead.
 */
const PREBUNDLED_HEAVY_DEPS = [
  "mermaid",
  "fabric",
  "@codemirror/commands",
  "@codemirror/state",
  "@codemirror/view",
  "@xyflow/react",
  "@dagrejs/dagre",
  "react-markdown",
  "remark-gfm",
  "@tanstack/react-virtual",
];

/**
 * #2144: the route modules NavigationShell loads with `React.lazy`. Warming
 * them makes Vite transform the whole route graph (and their static imports)
 * during startup rather than on the first navigation of each E2E spec.
 */
const WARMUP_CLIENT_FILES = [
  "./src/index.tsx",
  "./src/App.tsx",
  "./src/components/NavigationShell/NavigationShell.tsx",
  "./src/components/DashboardViews/DashboardViews.tsx",
  "./src/components/RequirementEditors/RequirementEditors.tsx",
  "./src/components/NeedsEditors/NeedsEditors.tsx",
  "./src/components/ArchitectureEditors/ArchitectureEditors.tsx",
  "./src/components/TraceabilityView/TraceabilityView.tsx",
  "./src/components/ConnectionView/ConnectionView.tsx",
  "./src/components/ImpactView/ImpactView.tsx",
  "./src/components/WorkspaceSettings/WorkspaceSettings.tsx",
  "./src/components/SystemSettings/SystemSettings.tsx",
];

// https://vitejs.dev/config/
export default defineConfig({
  // See PREBUNDLED_HEAVY_DEPS / WARMUP_CLIENT_FILES above (#2144).
  optimizeDeps: {
    include: PREBUNDLED_HEAVY_DEPS,
    // Without this Vite can hold the first page load until the crawl finishes
    // and then re-optimize anyway; resolving discoverable deps eagerly keeps
    // the bundle stable for the lifetime of the dev server.
    holdUntilCrawlEnd: false,
  },
  plugins: [
    react(),
    // Plan M2: generate a Workbox service worker for the app shell only.
    // The manifest itself is static in public/ (E5), so `manifest: false`.
    VitePWA({
      strategies: "generateSW",
      registerType: "prompt",
      injectRegister: null,
      manifest: false,
      workbox: {
        globPatterns: [...PWA_PRECACHE_GLOBS],
        // The glob widens to every assets/*.js so the initial modulepreload
        // chunks exist in the manifest; this build-time transform then drops
        // the heavy lazy chunks by size (see shouldKeepPrecacheEntry). The
        // entry bundle and all small chunks survive, so the first offline
        // reload can boot the entire initial ESM graph.
        manifestTransforms: [
          (entries) => ({
            manifest: entries.filter((entry) => shouldKeepPrecacheEntry(entry)),
          }),
        ],
        navigateFallback: "/index.html",
        navigateFallbackDenylist: PWA_NAVIGATION_DENYLIST,
        cleanupOutdatedCaches: true,
        runtimeCaching: [
          // Explicit network-only rule for authenticated surfaces. The
          // denylist above is the second line of defence for navigations.
          {
            // Inlined on purpose: Workbox serialises this predicate into
            // the generated worker, where imported names do not exist.
            urlPattern: ({ url }: { url: URL }) =>
              url.pathname.startsWith("/api/") || url.pathname.startsWith("/mcp/"),
            handler: "NetworkOnly",
          },
          {
            // PERF-007: heavy lazy chunks (Mermaid/fabric/elk/CodeMirror, ...)
            // are filtered out of the install-time precache by the size
            // transform above; they enter ``reqlo-assets`` on their first real
            // use and are then served from cache offline. Code splitting stays
            // effective while the initial modulepreload graph is precached.
            urlPattern: ({ url }: { url: URL }) => url.pathname.startsWith("/assets/"),
            handler: "CacheFirst",
            options: {
              cacheName: "reqlo-assets",
              expiration: { maxEntries: 100, maxAgeSeconds: 60 * 60 * 24 * 365 },
            },
          },
          {
            urlPattern: ({ url }: { url: URL }) =>
              url.pathname.startsWith("/icons/") || url.pathname === "/manifest.webmanifest",
            handler: "StaleWhileRevalidate",
            options: { cacheName: "reqlo-static", expiration: { maxEntries: 20 } },
          },
        ],
      },
    }),
  ],
  resolve: {
    alias: {
      "@": resolve(__dirname, "./src"),
    },
  },
  server: {
    port: 5173,
    // #2144: transform the route graph before the first E2E request instead of
    // on the spec that happens to open it first.
    warmup: { clientFiles: WARMUP_CLIENT_FILES },
    allowedHosts:
      process.env.VITE_ALLOWED_HOSTS === "true"
        ? true
        : process.env.VITE_ALLOWED_HOSTS
          ? process.env.VITE_ALLOWED_HOSTS.split(",")
          : true,
    proxy: {
      // Proxy API requests to Django backend during development.
      // Defaults to the Docker Compose service hostname; override via
      // VITE_API_BASE_URL when "backend" isn't resolvable (e.g. bare-process
      // CI runners where Django listens on localhost).
      "/api": {
        target: process.env.VITE_API_BASE_URL || "http://backend:8000",
        changeOrigin: true,
      },
      "/mcp": {
        target: process.env.VITE_API_BASE_URL || "http://backend:8000",
        changeOrigin: true,
      },
    },
  },
  test: {
    globals: true,
    environment: "jsdom",
    // CI E2/E3: the frontend-test container runs 432 jsdom test files under a
    // constrained CPU quota. Vitest's default forks pool sizes workers from all
    // visible CPUs, which produced forks-worker startup timeouts (E2) and
    // CPU-contention flakes whose failing set varied across runs (E3). Cap the
    // pool at 2 workers for deterministic, low-contention scheduling. This is
    // a concurrency limit only — no timeout, assertion or test is changed.
    maxWorkers: 2,
    setupFiles: ["./src/test/setup.ts"],
    // Include test files (see TESTING_CONVENTIONS.md for layout rules).
    // `scripts/**/*.test.mjs` covers the Node-side analysis scripts that live
    // outside the `src` program (e.g. component-hotspot analysis, #598 S2).
    include: ["src/**/*.{test,spec}.{ts,tsx}", "scripts/**/*.test.mjs"],
    // #1117: writes a per-failure JSON artifact so a flaky failure can be named
    // and compared next run instead of just counted. Passed as a string path on
    // purpose: a TypeScript import here would pull this node-only module into
    // the browser build program, which has no node types, and it is excluded
    // from the build by tsconfig.build.json. Vitest resolves a string reporter
    // spec against the project root, which is stable for local and container
    // runs alike. The default reporter stays; this only adds a parallel sink.
    reporters: ["default", "./src/test/flaky-artifact-reporter.ts"],
    // Resolve stubs for packages that are installed in Docker but not locally
    alias: {
      // fabric@6 is installed via Docker/npm install — stub it for local unit tests
      fabric: resolve(__dirname, "./src/__mocks__/fabric.ts"),
      // M2: the PWA virtual module exists only in the Vite build; Vitest
      // gets a deterministic stub so components can be unit-tested.
      "virtual:pwa-register": resolve(__dirname, "./src/test/mocks/pwa-register.ts"),
    },
  },
});
