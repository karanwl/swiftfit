import type { NextConfig } from "next";

/* ONE PROCESS, NO NODE AT RUNTIME.

   The UI is a static export (`out/`) that the Python backend serves from the
   same origin as `/api`, so a desktop install ships one program and no proxy.
   That is also why there is no `headers()` or `redirects()` here: a static
   export cannot carry them. The backend sets the security headers instead
   (`backend/app/core/static_ui.py`).

   During development `next dev` runs on :3000 beside the API on :8000, and the
   rewrite below forwards API traffic so the browser still sees one origin. */

const API_ORIGIN = process.env.SWIFTFIT_API_ORIGIN || "http://127.0.0.1:8000";
const dev = process.env.NODE_ENV === "development";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  typedRoutes: true,
  output: dev ? undefined : "export",
  // `/settings/` → `out/settings/index.html`, which a plain static file
  // server finds without any rewrite table.
  trailingSlash: true,
  images: { unoptimized: true },
  ...(dev
    ? {
        async rewrites() {
          return ["/api/:path*", "/mcp", "/mcp/:path*", "/.well-known/:path*", "/authorize", "/token", "/register", "/_health"].map(
            (source) => ({ source, destination: `${API_ORIGIN}${source}` }),
          );
        },
      }
    : {}),
};

export default nextConfig;
