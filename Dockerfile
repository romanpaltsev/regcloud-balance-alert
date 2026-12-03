FROM python:3.14-slim

WORKDIR /app
COPY monitor.py balance_email.html .
RUN mkdir -p /data && chown 10001:10001 /data
USER 10001:10001

ENTRYPOINT ["python", "-u", "/app/monitor.py"]
