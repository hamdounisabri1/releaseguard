import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // Self-contained server.js plus only the traced dependencies, for the production image
  // (frontend/Dockerfile). `next dev` and `next start` are unaffected.
  output: "standalone",
  cacheComponents: true,
  partialPrefetching: true,
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  async redirects() {
    return [{ source: "/", destination: "/dashboard", permanent: false }];
  },
};

export default nextConfig;
