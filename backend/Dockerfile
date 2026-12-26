FROM python:3.11-slim

WORKDIR /app

# Install poppler-utils as a reliable PDF fallback alongside PyMuPDF
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt

COPY backend/ ./backend/
COPY frontend/ ./frontend/

# Never bake local dev DB or .env into the container image
RUN rm -f backend/.env backend/actionlens.db backend/actionlens.db.bak* && rm -rf backend/uploads/*

WORKDIR /app/backend
ENV PORT=8000
EXPOSE 8000

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
