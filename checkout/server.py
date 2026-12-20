"""Demo checkout service. It records an order in PostgreSQL for each request."""

import os
import signal
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Histogram,
    generate_latest,
)


PORT = 8080
MAX_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 0.5

DATABASE_URL = os.environ["DATABASE_URL"]
DATABASE_TIMEOUT_MS = int(os.getenv("DATABASE_TIMEOUT_MS", "1000"))

REQUESTS = Counter(
    "http_requests_total",
    "HTTP requests handled.",
    ["method", "path", "status"],
)
DURATION = Histogram(
    "http_request_duration_seconds",
    "Time taken to handle HTTP requests.",
    ["method", "path"],
)


def connect():
    return psycopg.connect(
        DATABASE_URL,
        connect_timeout=3,
        options=f"-c statement_timeout={DATABASE_TIMEOUT_MS}",
    )


def wait_for_database() -> None:
    for attempt in range(1, MAX_ATTEMPTS + 1):
        print("Connecting to database...")

        try:
            connect().close()
            print("Database connection successful")
            return
        except psycopg.OperationalError as exc:
            print(f"Database connection failed: {exc}")

        if attempt < MAX_ATTEMPTS:
            time.sleep(1)

    sys.exit(1)


def save_order() -> None:
    with connect() as connection:
        # pg_sleep stands in for the 50 ms that a real order query would take.
        connection.execute("SELECT pg_sleep(0.05)")


def save_order_with_retries() -> bool:
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            save_order()
            return True
        except psycopg.Error as exc:
            print(f"Order query failed (attempt {attempt}/{MAX_ATTEMPTS}): {exc}")

        if attempt < MAX_ATTEMPTS:
            time.sleep(RETRY_DELAY_SECONDS)

    return False


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/healthz":
            self.reply(200, b"ok\n")
        elif self.path == "/metrics":
            self.reply(200, generate_latest(), CONTENT_TYPE_LATEST)
        else:
            self.reply(404, b"not found\n")

    def do_POST(self):
        if self.path != "/checkout":
            self.reply(404, b"not found\n")
            return

        with DURATION.labels("POST", "/checkout").time():
            saved = save_order_with_retries()

        status = 200 if saved else 500
        REQUESTS.labels("POST", "/checkout", status).inc()
        self.reply(status, b"order saved\n" if saved else b"checkout failed\n")

    def reply(self, status, body, content_type="text/plain"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        """Keep probes and scrapes out of the logs."""


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    wait_for_database()
    print(f"Checkout service listening on port {PORT}")
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
