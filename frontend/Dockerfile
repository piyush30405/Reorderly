# syntax=docker/dockerfile:1
# Reorderly frontend development image (Vite dev server).
# A production build/serve stage is added in Phase 9 (deployment).

FROM node:22-alpine AS dev
WORKDIR /app

COPY package.json package-lock.json ./
# Install, then stamp node_modules with the lockfile hash. A new named volume is seeded
# from this directory, so the first container start can skip reinstalling.
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund \
    && sha256sum package-lock.json > node_modules/.package-lock.sha256

COPY . .

EXPOSE 5173
# Reinstalls into the node_modules volume only when package-lock.json changed.
ENTRYPOINT ["sh", "/app/scripts/dev-entrypoint.sh"]
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]
