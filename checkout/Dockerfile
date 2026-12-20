FROM python:3.14-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server.py traffic.py ./

USER 10001

CMD ["python", "-u", "server.py"]
