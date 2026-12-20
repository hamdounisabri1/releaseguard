# ReleaseGuard frontend image (Next.js standalone output), SCRUM-93. Build context is frontend/:
#   docker build -t releaseguard-frontend frontend
# No secrets and no build args. NEXT_PUBLIC_API_BASE_URL is baked into the browser bundle at
# build time and is left unset on purpose, so the app calls /api/v1 on its own origin (Caddy
# routes /api to the backend, ADR-0007); .dockerignore keeps every .env file out of the context.

# --- builder ---------------------------------------------------------------------------------
FROM node:22.24.0-bookworm-slim AS builder
ENV NEXT_TELEMETRY_DISABLED=1 \
    COREPACK_ENABLE_DOWNLOAD_PROMPT=0
WORKDIR /app
# pnpm 10.34.9 is pinned by "packageManager" in package.json; corepack fetches that version.
RUN corepack enable
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
COPY . .
RUN pnpm build

# --- runtime ---------------------------------------------------------------------------------
FROM node:22.24.0-bookworm-slim AS runtime
# Debian security updates; then drop npm, npx, corepack and yarn: the server needs only `node`,
# and their bundled packages are scanner findings that can never be exercised here.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && rm -rf /usr/local/lib/node_modules /usr/local/bin/npm /usr/local/bin/npx \
        /usr/local/bin/corepack /opt/yarn-* /usr/local/bin/yarn /usr/local/bin/yarnpkg
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    HOSTNAME=0.0.0.0 \
    PORT=3000
WORKDIR /app
# There is no public/ folder in this app. The standalone output holds server.js and the traced
# node_modules; the static assets are copied beside it.
COPY --from=builder --chown=root:root /app/.next/standalone ./
COPY --from=builder --chown=root:root /app/.next/static ./.next/static
USER node
EXPOSE 3000
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD ["node", "-e", "fetch('http://127.0.0.1:3000/login').then(r=>process.exit(r.status<500?0:1)).catch(()=>process.exit(1))"]
CMD ["node", "server.js"]
