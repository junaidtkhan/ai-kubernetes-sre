"""Send a steady stream of checkout requests, so there are metrics to inspect."""

import os
import signal
import sys
import time
import urllib.error
import urllib.request


URL = os.environ["CHECKOUT_URL"]


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    while True:
        try:
            urllib.request.urlopen(
                urllib.request.Request(URL, method="POST"), timeout=10
            ).close()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            print(f"Checkout request failed: {exc}")

        time.sleep(0.5)
