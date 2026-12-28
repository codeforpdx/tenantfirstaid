ARG PORT=5173

# -----------------------------------------------
# base: install deps and copy source
# -----------------------------------------------
FROM node:24-bookworm-slim@sha256:03eae3ef7e88a9de535496fb488d67e02b9d96a063a8967bae657744ecd513f2 AS base

WORKDIR /workspace/frontend

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /usr/local/bin/uv

COPY frontend/package*.json ./
RUN npm ci

# Put the image's own binaries on PATH (mirroring the backend image's /app/.venv/bin), so
# mise tasks that bind-mount the host tree over the workdir can invoke `eslint`, `tsc`,
# `prettier`, `json2ts` by name instead of hardcoding this WORKDIR in every --cmd. Bare
# `npm run` is NOT a substitute in those lanes: it resolves ./node_modules from the cwd,
# which the mount has replaced with the host tree (wrong-platform native binaries).
ENV PATH=/workspace/frontend/node_modules/.bin:$PATH

COPY frontend/ ./
COPY backend/ ../backend/

# -----------------------------------------------
# local: dev server for local development
# -----------------------------------------------
FROM base AS local

ARG PORT
ENV PORT=${PORT}

EXPOSE ${PORT}

CMD ["sh", "-c", "npm run generate-frontend-assets && npm run dev -- --host 0.0.0.0 --port ${PORT}"]

# -----------------------------------------------
# ci: run all checks and build
# -----------------------------------------------
FROM base AS ci

# `build:only`, not `build`: the chain already regenerated the assets above, and `build`
# would run that whole pipeline (uv sync, Pydantic introspection, json2ts) a second time.
CMD ["sh", "-c", "npm run format:check && npm run generate-frontend-assets && npm run typecheck && npm run lint && npm run test -- --run && npm run build:only"]

# -----------------------------------------------
# production-build: compile static assets
# -----------------------------------------------
FROM base AS production-build

RUN npm run build

# -----------------------------------------------
# production: minimal image to serve static files
# -----------------------------------------------
FROM node:24-bookworm-slim@sha256:03eae3ef7e88a9de535496fb488d67e02b9d96a063a8967bae657744ecd513f2 AS production

ARG PORT
ENV PORT=${PORT}

WORKDIR /app

COPY --from=production-build /workspace/frontend/dist ./dist

RUN npm install -g --ignore-scripts serve@14 \
    && useradd --system --no-create-home appuser \
    && chown -R appuser /app
USER appuser

EXPOSE ${PORT}

CMD ["sh", "-c", "serve -s dist -l ${PORT}"]
