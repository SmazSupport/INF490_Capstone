FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ src/
COPY dashboard/ dashboard/
COPY main.py docker-entrypoint.sh ./

VOLUME /app/data
EXPOSE 5000

ENTRYPOINT ["bash", "/app/docker-entrypoint.sh"]
