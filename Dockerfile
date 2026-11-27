FROM python:3.14-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UTILITIES_CONTAINER=1
WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
COPY app app
COPY config config
COPY pipelines pipelines
COPY utils utils
CMD ["python", "-m", "app.dashboard"]
