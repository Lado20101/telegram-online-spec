from __future__ import annotations

import threading
import time
import webbrowser

import uvicorn

from app.config import DEFAULT_HOST, DEFAULT_PORT


def _open_browser_later(url: str) -> None:
    time.sleep(1.2)
    webbrowser.open(url)


if __name__ == "__main__":
    url = f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"
    threading.Thread(target=_open_browser_later, args=(url,), daemon=True).start()
    uvicorn.run("app.main:app", host=DEFAULT_HOST, port=DEFAULT_PORT, reload=False)
