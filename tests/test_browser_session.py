"""Exercise real WebKit login and profile reuse without a network or account."""

import os
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
import main


class BrowserSessionTests(unittest.TestCase):
    def test_idle_close_and_restart_reuse_persistent_login(self):
        feed = "https://www.linkedin.com/feed/"
        login = "https://www.linkedin.com/login"
        login_visits = []

        def serve(route):
            if route.request.url == login:
                login_visits.append(login)
                html = """<div hidden><input autocomplete=username>
                    <input type=password autocomplete=current-password><button>Sign in</button></div>
                    <input type=email autocomplete=username>
                    <input type=password autocomplete=current-password>
                    <button type=button onclick="if (document.querySelector('input[type=email]').value==='fixture'
                      && document.querySelector('body > input[type=password]').value==='fixture') {
                        document.cookie='fixture_login=yes; Path=/; Max-Age=3600; Secure';
                        localStorage.setItem('owner','fixture'); location.href='/feed/'}">Sign in</button>"""
            elif route.request.url == feed:
                # Like LinkedIn's current feed: member navigation appears after DOMContentLoaded.
                html = """<body><script>if (document.cookie.includes('fixture_login=yes')
                    && localStorage.owner === 'fixture') setTimeout(() => document.body.innerHTML =
                    '<nav><a href="https://www.linkedin.com/mynetwork">My Network</a></nav>', 1000);
                    </script></body>"""
            else:
                route.abort()
                return
            route.fulfill(content_type="text/html", body=html)

        check = main.check_linkedin_auth

        def fixture_check(page):
            page.context.route("**/*", serve)
            return check(page)

        with (
            tempfile.TemporaryDirectory() as profile,
            patch.object(main, "check_ip"),
            patch.object(main, "check_linkedin_auth", fixture_check),
            patch.dict(os.environ, LINKEDIN_USERNAME="fixture", LINKEDIN_PASSWORD="fixture"),
        ):
            with closing(main.BrowserSession(profile)) as session:
                first = session.acquire_page()
                self.assertIs(session.acquire_page(), first)
                session.close()
                self.assertTrue(first.is_closed())
                reopened = session.acquire_page()
                self.assertTrue(reopened.locator("nav").is_visible())
            with closing(main.BrowserSession(profile)) as restarted:
                self.assertTrue(restarted.acquire_page().locator("nav").is_visible())
        self.assertEqual(login_visits, [login])
