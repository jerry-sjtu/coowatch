FROM node:24-bookworm-slim AS client
WORKDIR /build
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
COPY backend/apps/studio/*.json /backend/apps/studio/
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app/backend
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --create-home studio
COPY --from=client /build/dist /app/frontend/dist
COPY backend/ ./
RUN DEBUG=1 DB_ENGINE=sqlite python manage.py collectstatic --noinput && mkdir -p private && chown studio private
USER studio
EXPOSE 8000
CMD ["sh","-c","exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers ${WEB_CONCURRENCY:-2} --timeout 75"]
