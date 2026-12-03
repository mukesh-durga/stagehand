import path from "node:path";

import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv, type Plugin } from "vite";

import { buildCsp, securityHeaders } from "./csp.mjs";

/** Inject the Content-Security-Policy <meta> tag into the production build. */
type Bases = { apiBaseUrl?: string; wsBaseUrl?: string; uploadBaseUrl?: string };

function cspMeta(bases: Bases): Plugin {
  return {
    name: "stagehand-csp-meta",
    apply: "build",
    transformIndexHtml() {
      return [{
        tag: "meta",
        attrs: { "http-equiv": "Content-Security-Policy", content: buildCsp({ ...bases, forMeta: true }) },
        injectTo: "head-prepend",
      }];
    },
  };
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "VITE_");
  const pick = (k: string) => process.env[k] ?? env[k] ?? undefined;
  const bases: Bases = {
    apiBaseUrl: pick("VITE_API_BASE_URL"),
    wsBaseUrl: pick("VITE_WS_BASE_URL"),
    uploadBaseUrl: pick("VITE_UPLOAD_BASE_URL"),
  };
  return {
    plugins: [react(), cspMeta(bases)],
    resolve: {
      alias: {
        "@": path.resolve(__dirname, "./src"),
      },
    },
    server: {
      port: 5173,
    },
    // The dev server needs inline scripts for hot reload, so the policy is
    // enforced on the production build (preview and deployment) only.
    preview: {
      headers: securityHeaders(bases),
    },
  };
});
