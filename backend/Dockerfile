FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
RUN useradd -m app && mkdir -p /data/uploads && chown -R app /data /app
USER app
# One reverse proxy (Render, the web container's nginx, an AWS ALB) appends the client IP to X-Forwarded-For.
# Raise TRUSTED_PROXY_HOPS when more proxies chain in front (see docs/DEPLOY.md).
ENV UPLOAD_DIR=/data/uploads AUTO_MIGRATE=false ENVIRONMENT=production TRUSTED_PROXY_HOPS=1
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 2 --proxy-headers"]
