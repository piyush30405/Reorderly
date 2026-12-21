# syntax=docker/dockerfile:1
# Reorderly frontend development image (Vite dev server).
# A production build/serve stage is added in Phase 9 (deployment).

FROM node:22-alpine AS dev
WORKDIR /app

COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci

COPY . .

EXPOSE 5173
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0"]
