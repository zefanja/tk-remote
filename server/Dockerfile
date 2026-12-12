FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY static ./static
ENV DB_PATH=/data/tk-remote.db
# Reverse Proxy davor: X-Forwarded-Proto vertrauen (für Secure-Cookie)
ENV FORWARDED_ALLOW_IPS="*"
VOLUME /data
EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
