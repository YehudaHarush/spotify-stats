FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
# Ready-made bytecode shortens the start after a quiet hour.
RUN python -m compileall -q app
RUN useradd --no-create-home runner
USER runner
# One worker is enough for one person. The access log stays off because the login callback
# carries a one-time code in its URL.
CMD ["sh", "-c", "exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8080} --no-access-log --proxy-headers --forwarded-allow-ips='*'"]
