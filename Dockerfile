FROM node:24-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
RUN npm run build

FROM python:3.14-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ADMISSION_DATA_DIR=/var/lib/admission

WORKDIR /app
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && mkdir -p "$ADMISSION_DATA_DIR" \
    && chown 10001:10001 "$ADMISSION_DATA_DIR"

COPY backend ./backend
COPY data/small ./data/small
COPY --from=frontend /build/dist ./frontend/dist

USER 10001:10001
EXPOSE 8000
CMD ["sh", "-ec", "python -m backend.import_snapshot data/small && exec python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000"]
