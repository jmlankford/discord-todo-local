# Build context is the REPO ROOT (see .github workflow) so we can package the
# shared modules from ./server. One source of truth, no fork.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

# Deps first (layer cache)
COPY web/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Shared config (owners, API url/key) and date helpers, copied verbatim from ./server.
COPY server/config.py server/dates.py ./

# Web-specific code
COPY web/app.py web/auth.py web/api_client.py ./
COPY web/templates ./templates
COPY web/static ./static

EXPOSE 8080

CMD ["python", "app.py"]
