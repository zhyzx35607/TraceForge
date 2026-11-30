FROM node:22-alpine AS frontend
WORKDIR /build/web
COPY web/package*.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.12-slim AS wheel
WORKDIR /build
COPY . .
COPY --from=frontend /build/web/dist/ web/dist/
RUN python -m pip wheel --no-deps --wheel-dir /wheels .

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends nodejs golang-go cargo && rm -rf /var/lib/apt/lists/*
RUN groupadd -r traceforge && useradd -r -g traceforge traceforge
COPY --from=wheel /wheels/ /wheels/
RUN python -m pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels
USER traceforge
ENV TRACEFORGE_DEMO_ONLY=1 TRACEFORGE_DATA_DIR=/tmp/traceforge PYTHONDONTWRITEBYTECODE=1
EXPOSE 8710
ENTRYPOINT ["traceforge", "serve", "--host", "0.0.0.0"]
