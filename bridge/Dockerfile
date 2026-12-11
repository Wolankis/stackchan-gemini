FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src

COPY pyproject.toml requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src
COPY static ./static
COPY config ./config

EXPOSE 8765

CMD ["uvicorn", "stackchan_bridge.server:app", "--host", "0.0.0.0", "--port", "8765"]
