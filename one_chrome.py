"""Only one Chrome at a time, with lighter settings on the server, to save memory."""
import os
import threading

from selenium import webdriver

if not getattr(webdriver, "_one_chrome", False):
    _lock = threading.Semaphore(1)
    _Chrome = webdriver.Chrome

    class OneChrome(_Chrome):
        def __init__(self, options=None, service=None, keep_alive=True):
            self._held = False
            if os.getenv("NO_BROWSER"):
                raise RuntimeError("Chrome is off on this server")
            if not _lock.acquire(timeout=180):
                raise RuntimeError("another Chrome fetch is still running, try again shortly")
            self._held = True
            try:
                options = options or webdriver.ChromeOptions()
                if os.getenv("CHROME_BIN"):
                    for arg in ("--headless=new", "--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu",
                                "--disable-extensions", "--blink-settings=imagesEnabled=false",
                                "--renderer-process-limit=1",
                                "--disable-features=IsolateOrigins,site-per-process"):
                        options.add_argument(arg)
                super().__init__(options=options, service=service, keep_alive=keep_alive)
            except BaseException:
                self._release()
                raise

        def _release(self):
            if self._held:
                self._held = False
                _lock.release()

        def quit(self):
            try:
                super().quit()
            finally:
                self._release()

    webdriver.Chrome = OneChrome
    webdriver._one_chrome = True