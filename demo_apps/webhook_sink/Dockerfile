FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir fastapi>=0.115.0 uvicorn>=0.30.0
COPY app.py .

EXPOSE 9000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "9000"]
