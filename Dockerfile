# Single-service production image: Next.js frontend + FastAPI backend in one container.
# Next.js serves public traffic on $PORT and proxies /api/* to FastAPI on 127.0.0.1:8000.

FROM node:22-slim AS frontend-builder
WORKDIR /src/frontend
ENV NEXT_TELEMETRY_DISABLED=1
ENV BACKEND_URL=http://127.0.0.1:8000

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ENV=production \
    TASKS_EAGER=true \
    BACKEND_URL=http://127.0.0.1:8000 \
    PORT=10000 \
    HOSTNAME=0.0.0.0 \
    NODE_OPTIONS="--max-old-space-size=192" \
    NEXT_TELEMETRY_DISABLED=1

# Copy the Node 22 binary (Next.js standalone server needs only `node`).
COPY --from=frontend-builder /usr/local/bin/node /usr/local/bin/node

WORKDIR /app

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend /app/backend
COPY --from=frontend-builder /src/frontend/.next/standalone /app/frontend
COPY --from=frontend-builder /src/frontend/.next/static /app/frontend/.next/static
COPY --from=frontend-builder /src/frontend/public /app/frontend/public
COPY start.sh /app/start.sh

RUN chmod +x /app/start.sh \
    && useradd --create-home appuser \
    && chown -R appuser:appuser /app

USER appuser
EXPOSE 10000
CMD ["/app/start.sh"]
