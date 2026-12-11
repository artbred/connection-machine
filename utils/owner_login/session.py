"""Owner sign-in and passwordless check for the worker's WebKit profile.

Runs inside a one-off container started by utils/owner_login/connection-machine-login.
`login` opens a headed browser on a private VNC display; `verify` reopens the profile
headless through the worker's own authentication check and never submits a password.
"""

import logging
import sys
import time
from contextlib import closing
from urllib.parse import urlsplit

PROFILE = "/app/data/connection-machine-webkit"
FEED = "https://www.linkedin.com/feed/"
logging.disable(logging.CRITICAL)  # Do not log redirects or member data.


def on_member_feed(context):
    # Calling the browser first also delivers pending navigations: the sync client
    # updates tab URLs only while a Playwright call is in flight, never during time.sleep.
    signed_in = any(
        cookie["name"] == "li_at" and cookie["domain"].endswith("linkedin.com")
        for cookie in context.cookies()
    )
    # The /feed URL alone can host a security check; li_at is the member session cookie.
    return signed_in and any(
        (urlsplit(tab.url).netloc, urlsplit(tab.url).path.rstrip("/")) == ("www.linkedin.com", "/feed")
        for tab in context.pages
    )


def sign_in():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw, pw.webkit.launch_persistent_context(
        PROFILE, headless=False, viewport={"width": 1160, "height": 780}, timeout=30000,
    ) as context:
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(FEED, wait_until="domcontentloaded", timeout=60000)
        print(
            "Ready. On your Mac run: open vnc://127.0.0.1:15909 . Sign in to LinkedIn in that window, "
            "finish any security check and stay on the Home feed. 15 minutes.",
            flush=True,
        )
        end = time.monotonic() + 15 * 60
        while time.monotonic() < end:
            if not context.pages:
                raise RuntimeError("Browser closed before sign-in")
            if on_member_feed(context):
                print("Signed-in feed observed. Saving the profile.", flush=True)
                time.sleep(3)
                return
            time.sleep(1)
        raise RuntimeError("Sign-in timed out")


def verify():
    import main

    with closing(main.BrowserSession(PROFILE)) as session:
        session.acquire_page(existing_session_only=True)
    print("PASS: the worker's headless browser is signed in without a password.", flush=True)


try:
    sign_in() if sys.argv[1] == "login" else verify()
except Exception as error:
    print(f"FAIL ({type(error).__name__}): {error}", file=sys.stderr)
    sys.exit(1)
