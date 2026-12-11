"""Exercise recipient and send-once invariants on isolated browser pages."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from playwright.sync_api import Locator as BrowserLocator  # noqa: E402
from playwright.sync_api import TimeoutError as BrowserTimeoutError  # noqa: E402

import connect_heuristics  # noqa: E402
from exceptions import TaskSkippedException  # noqa: E402
from human_actions import HumanActions  # noqa: E402
from invite_modal import find_invite_dialog  # noqa: E402
from invite_state import InviteStateStore  # noqa: E402
from linkedin_profile import wait_for_profile  # noqa: E402
from tasks import invite  # noqa: E402
from tests.browser_case import OfflineBrowserTestCase  # noqa: E402

TARGET = "https://www.linkedin.com/in/jane-prospect/"
NOTE = "Jane, your work on event-driven inventory systems caught my attention."
ABOUT = (
    "I build event-driven inventory systems and resilient streaming data platforms. "
    "My experience includes database operations, schema evolution, observability, "
    "and helping retail teams reconcile inventory changes reliably across regions."
)
PROFILE = f"""
<main><section class="pv-top-card">
  <h1><a href="/in/jane-prospect/">Jane Prospect</a></h1>
  <div class="text-body-medium break-words">Data engineer at Orchard Analytics</div>
  <div>5,000 followers<br>500+ connections</div>
  <button id="connect" aria-label="Invite Jane Prospect to connect"
          onclick="openInvite()">Connect</button>
</section><section><h2>About</h2><div>{ABOUT}</div></section>
<div><div role="heading">More profiles for you</div>
<a href="/in/stranger/">Alex Stranger</a><p>Satellite propulsion at Moonshot Labs</p></div>
</main>
"""
# What the profile-parse LLM returns for PROFILE: verbatim owner fields only.
PARSED = {
    "headline": "Data engineer at Orchard Analytics",
    "about": ABOUT,
    "experience": "",
    "followers_text": "5,000 followers",
    "connections_text": "500+ connections",
}
DIALOG = """
<div role="dialog" id="invite-dialog">
  <h2>Invite Jane Prospect to connect</h2>
  <textarea id="custom-message"></textarea>
  <button id="send" onclick="sendInvite()">Send</button>
</div>
"""

NOTE_EDITOR = """
<h2>Add a note to your invitation</h2>
<p>LinkedIn members are more likely to accept invitations that include a personal note.</p>
<textarea id="custom-message"></textarea>
<button onclick="sendInvite()">Send</button>
"""

NOTE_PROMPT = """
<div role="dialog" id="invite-dialog">
  <h2>Add a note to your invitation?</h2>
  <p>Personalize your invitation to Jane Prospect by adding a note.</p>
  <button onclick="addNote()">Add a note</button>
  <button onclick="sendInvite()">Send without a note</button>
</div>
"""
# LinkedIn, December 2026: a native <dialog>, Add a note as a profile link and a
# rich-text editor whose Send stays disabled until it holds text.
DIALOG_2026_12 = """
<dialog open id="invite-dialog" aria-labelledby="dialog-header">
  <button aria-label="Dismiss"></button>
  <h2 id="dialog-header">Add a note to your invitation?</h2>
  <p>Personalize your invitation to Jane Prospect by adding a note.</p>
  <a aria-disabled="false" href="https://www.linkedin.com/in/jane-prospect/"
     onclick="addNote(); return false"><span><span>Add a note</span></span></a>
  <button onclick="sendInvite()">Send without a note</button>
</dialog>
"""
NOTE_EDITOR_2026_12 = """
<button aria-label="Dismiss"></button>
<h2 id="dialog-header">Add a note to your invitation</h2>
<p>LinkedIn members are more likely to accept invitations that include a personal note.</p>
<div contenteditable="true" role="textbox" class="tiptap ProseMirror"
     oninput="document.querySelector('#send').disabled = !this.textContent.trim()"></div>
<button>Cancel</button>
<button id="send" disabled onclick="sendInvite()">Send</button>
"""


def fixture(dialog=DIALOG, *, already_open=True, confirm=True):
    return (
        PROFILE
        + (dialog if already_open else "")
        + """
<script>
document.body.dataset.sent = '[]';
document.body.dataset.chatSent = '0';
window.openInvite = () => document.body.insertAdjacentHTML('beforeend', DIALOG_HTML);
window.sendInvite = () => {
  const dialog = document.querySelector('#invite-dialog');
  const sent = JSON.parse(document.body.dataset.sent);
  sent.push({name: dialog.querySelector('h2').textContent,
             note: dialog.querySelector('textarea')?.value ||
                   dialog.querySelector('[contenteditable="true"]')?.textContent || ''});
  document.body.dataset.sent = JSON.stringify(sent);
  if (CONFIRM_SEND) {
    dialog.remove();
    const button = document.querySelector('#connect');
    button.textContent = 'Pending';
    button.setAttribute('aria-label', 'Pending');
  }
};
</script>
""".replace("DIALOG_HTML", json.dumps(dialog)).replace(
            "CONFIRM_SEND", "true" if confirm else "false"
        )
    )


def note_transition_fixture(
    editor=NOTE_EDITOR, *, prompt=NOTE_PROMPT, replace_dialog=False, already_open=True, delay_ms=0,
    hide_during_transition=True
):
    return fixture(prompt, already_open=already_open) + """
<script>
window.addNote = () => {
  const dialog = document.querySelector('#invite-dialog');
  const transition = () => {
    if (REPLACE_DIALOG) {
      dialog.outerHTML = '<div role="dialog" id="invite-dialog">' + EDITOR_HTML + '</div>';
    } else {
      dialog.innerHTML = EDITOR_HTML;
      dialog.style.display = '';
    }
  };
  if (DELAY_MS) {
    if (HIDE_TRANSITION) dialog.style.display = 'none';
    setTimeout(transition, DELAY_MS);
  } else {
    transition();
  }
};
</script>
""".replace("REPLACE_DIALOG", "true" if replace_dialog else "false").replace(
        "EDITOR_HTML", json.dumps(editor)
    ).replace("DELAY_MS", str(delay_ms)).replace(
        "HIDE_TRANSITION", "true" if hide_during_transition else "false"
    )


class BrowserActions(HumanActions):
    """Real DOM interactions without production typing cadence in fixtures."""

    def __init__(self, page):
        self.page = page

    def random_sleep(self, *_):
        self.page.wait_for_timeout(1)

    def type(self, editor, text):
        editor.fill(text)

    def click(self, locator):
        locator.click()


class InviteDeliveryTest(OfflineBrowserTestCase):
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.history_path = Path(directory.name) / "history.json"
        self.state_path = Path(directory.name) / "state.json"
        history_patch = patch.object(invite, "INVITE_HISTORY_PATH", self.history_path)
        history_patch.start()
        self.addCleanup(history_patch.stop)
        environment_patch = patch.dict(
            os.environ,
            {
                "OPENROUTER_API_KEY": "",
                "TELEGRAM_NOTIFICATIONS_URL": "",
                "TELEGRAM_CHAT_ID": "",
                "TELEGRAM_API_KEY": "",
                "INVITE_MIN_FOLLOWERS": "3000",
                "INVITE_REQUIRE_500_CONNECTIONS": "true",
            },
        )
        environment_patch.start()
        self.addCleanup(environment_patch.stop)
        parse_patch = patch.object(invite, "parse_profile", return_value=dict(PARSED))
        self.parse_profile = parse_patch.start()
        self.addCleanup(parse_patch.stop)

    def make_task(self, html):
        self.load_html(html, TARGET)
        task = invite.InviteTask(self.page)
        task.human = BrowserActions(self.page)
        task.invite_state = InviteStateStore(self.state_path)
        task._target_identity = wait_for_profile(self.page, TARGET).identity
        return task

    def sent_records(self):
        return json.loads(self.page.locator("body").get_attribute("data-sent"))

    def assert_nothing_sent(self):
        self.assertEqual(self.sent_records(), [])
        self.assertFalse(self.history_path.exists())

    def covered_connect_fixture(self):
        # Both controls are visible, exact-target actions. Only the main one
        # receives pointer events; the sticky duplicate is behind the navbar.
        return fixture(already_open=False).replace(
            '<main><section class="pv-top-card">',
            '''<style>main {padding-top:120px} #sticky {position:fixed;top:10px;left:10px}
            #navbar {position:fixed;top:0;left:0;width:100%;height:80px;z-index:10}</style>
            <button id="navbar">For Business</button>
            <main><section class="pv-top-card">''',
        ).replace(
            '<button id="connect"',
            '''<a id="sticky" class="connect-choice"
               href="/preload/custom-invite/?vanityName=jane-prospect"
               aria-label="Invite Jane Prospect to connect"
               onclick="document.body.dataset.stickyClicks='1';return false">Connect</a>
            <button id="connect" class="connect-choice"''',
        )

    def test_preview_reports_only_the_trialled_control_without_dispatch_or_writes(self):
        html = fixture(already_open=False) + """
        <script>
          for (const event of ['pointerdown', 'click', 'input'])
            document.addEventListener(event, () => document.body.dataset.dispatched = event, true);
        </script>
        """
        more_html = html.replace("</button>", "</button><button>More</button>", 1)
        more_html += "<style>#connect {pointer-events:none}</style>"
        # A normal state load would prune this expired cooldown.
        expired = '{"cooldown":{"active_until":"2000-01-01T00:00:00"},"events":[]}'
        self.state_path.write_text(expired)
        for kind, page_html in (("connect", html), ("more", more_html)):
            with self.subTest(kind=kind):
                task = self.make_task(page_html)
                with patch.object(invite, "generate_connection_message", return_value=NOTE):
                    evidence = task.preview_connection_request(TARGET + "?trk=preview")
                self.assertEqual(self.page.url, TARGET)
                self.assertEqual(evidence, {
                    "control_kind": kind, "connection_state": "connectable", "note_length": len(NOTE),
                })
                self.assertIsNone(self.page.locator("body").get_attribute("data-dispatched"))
                self.assertEqual(self.page.locator("#invite-dialog").count(), 0)
                self.assertEqual(self.state_path.read_text(), expired)
                self.assert_nothing_sent()

    def test_preview_rejects_blocked_unknown_and_stale_dialog(self):
        html = fixture(already_open=False)
        for label, reason in (("Pending", "already_pending"), ("More", "connect_unavailable"),
                              ("Connect", "modal_recipient_mismatch")):
            with self.subTest(label=label):
                page_html = html.replace("Invite Jane Prospect to connect", label).replace(
                    ">Connect</button>", f">{label}</button>"
                ) if label != "Connect" else fixture()
                task = self.make_task(page_html)
                with self.assertRaises(TaskSkippedException) as caught:
                    task.preview_connection_request(TARGET, try_personal_message=False)
                self.assertEqual(caught.exception.reason, reason)
                self.assertEqual(self.page.locator("#invite-dialog").count(), int(label == "Connect"))
                self.assertFalse(self.state_path.exists())
                self.assert_nothing_sent()

    def test_preview_rejects_foreign_url_and_active_cooldown_before_navigation(self):
        task = self.make_task(fixture(already_open=False))
        with patch.object(self.page, "goto") as navigate:
            with self.assertRaises(ValueError):
                task.preview_connection_request("https://linkedin.com.example/in/jane-prospect/")
            active = '{"cooldown":{"reason":"weekly_limit_reached","active_until":"2999-01-01T00:00:00"},"events":[]}'
            self.state_path.write_text(active)
            with self.assertRaises(TaskSkippedException) as caught:
                task.preview_connection_request(TARGET)
            self.assertEqual(caught.exception.reason, "weekly_limit_reached")
            self.assertEqual(self.state_path.read_text(), active)
            navigate.assert_not_called()
        self.assert_nothing_sent()

    def test_covered_sticky_connect_is_skipped_without_dispatch(self):
        task = self.make_task(self.covered_connect_fixture())
        self.assertTrue(self.page.locator('#sticky').is_visible())
        action = connect_heuristics._find_action(self.page, task._target_identity)
        self.assertIsNotNone(action)
        self.assertEqual(action.get_attribute('id'), 'connect')
        self.assertIsNone(self.page.locator('body').get_attribute('data-sticky-clicks'))
        self.assertEqual(self.page.locator('#invite-dialog').count(), 0)
        self.assert_nothing_sent()

    def test_cached_covered_sticky_connect_is_skipped_without_dispatch(self):
        task = self.make_task(self.covered_connect_fixture())
        with patch.dict(connect_heuristics.selector_cache, {'connect': '.connect-choice'}, clear=True):
            action = connect_heuristics.get_cached_connect_button(self.page, task._target_identity)
        self.assertIsNotNone(action)
        self.assertEqual(action.get_attribute('id'), 'connect')
        self.assertEqual(self.page.locator('#invite-dialog').count(), 0)
        self.assert_nothing_sent()

    def test_covered_sticky_connect_full_flow_all_discovery_paths(self):
        for discovery in ('heuristic', 'cached', 'llm'):
            with self.subTest(discovery=discovery):
                task = self.make_task(self.covered_connect_fixture())
                with (
                    patch.dict(connect_heuristics.selector_cache,
                               {'connect': '.connect-choice'} if discovery == 'cached' else {}, clear=True),
                    patch.object(invite, 'generate_connection_message', return_value=NOTE) as generator,
                    patch.object(invite, 'get_next_connect_action', return_value={
                        'selector': '.connect-choice', 'expected_text': 'Connect',
                    }) as llm,
                ):
                    if discovery == 'heuristic':
                        result = task.send_connection_request(TARGET)
                    else:
                        with patch.object(connect_heuristics, 'try_heuristic_connect', return_value=False):
                            result = task.send_connection_request(TARGET)
                generator.assert_called_once()
                self.assertEqual(llm.call_count, 1 if discovery == 'llm' else 0)
                self.assertEqual(result, {'status': 'pending', 'message': NOTE})
                self.assertEqual([record['note'] for record in self.sent_records()], [NOTE])
                self.assertIsNone(self.page.locator('body').get_attribute('data-sticky-clicks'))

    def test_personalized_invite_waits_for_hidden_same_note_dialog(self):
        task = self.make_task(note_transition_fixture(already_open=False, delay_ms=600))
        with patch.object(invite, 'generate_connection_message', return_value=NOTE) as generator:
            result = task.send_connection_request(TARGET)
        generator.assert_called_once()
        self.assertEqual(result, {'status': 'pending', 'message': NOTE})
        self.assertEqual([record['note'] for record in self.sent_records()], [NOTE])
        self.assertIsNone(task._verified_note_dialog)

    def test_personalized_invite_waits_for_editor_inside_visible_dialog(self):
        task = self.make_task(note_transition_fixture(delay_ms=600, hide_during_transition=False))
        result = task._complete_connection(TARGET, NOTE)
        self.assertEqual(result, {'status': 'pending', 'message': NOTE})
        self.assertEqual([record['note'] for record in self.sent_records()], [NOTE])

    def test_name_free_supported_editor_forms_keep_same_dialog_binding(self):
        for editor in ('<textarea name="message"></textarea>',
                       '<div contenteditable="true" role="textbox"></div>'):
            with self.subTest(editor=editor):
                # No invitation wording: editor evidence must match the same
                # forms the scoped note selector already supports.
                task = self.make_task(note_transition_fixture(
                    '<h2>Message</h2>' + editor + '<button onclick="sendInvite()">Send</button>',
                    delay_ms=600,
                ))
                result = task._complete_connection(TARGET, NOTE)
                self.assertEqual(result, {'status': 'pending', 'message': NOTE})
                self.assertEqual([record['note'] for record in self.sent_records()], [NOTE])

    def test_delayed_replaced_note_dialog_cannot_inherit_recipient(self):
        task = self.make_task(note_transition_fixture(replace_dialog=True, delay_ms=600))
        with self.assertRaises(TaskSkippedException) as caught:
            task._complete_connection(TARGET, NOTE)
        self.assertEqual(caught.exception.reason, 'modal_recipient_mismatch')
        self.assertEqual(self.page.locator('textarea').input_value(), '')
        self.assertIsNone(task._verified_note_dialog)
        self.assertFalse(task._send_attempted)
        self.assert_nothing_sent()

    def test_delayed_foreign_note_dialog_is_not_retried(self):
        for editor in (
            NOTE_EDITOR.replace('Add a note to your invitation', 'Invite Alex Stranger to connect'),
            NOTE_EDITOR + '<a href="/in/stranger/">Jane Prospect</a>',
        ):
            with self.subTest(editor=editor):
                task = self.make_task(note_transition_fixture(editor, delay_ms=600))
                with self.assertRaises(TaskSkippedException) as caught:
                    task._complete_connection(TARGET, NOTE)
                self.assertEqual(caught.exception.reason, 'modal_recipient_mismatch')
                self.assertEqual(self.page.locator('textarea').input_value(), '')
                self.assertFalse(task._send_attempted)
                self.assertIsNone(task._verified_note_dialog)
                self.assert_nothing_sent()

    def test_note_transition_timeout_fails_closed_and_clears_binding(self):
        task = self.make_task(note_transition_fixture(delay_ms=10000))
        original_wait = task._wait_for_invite_note_editor
        with (
            patch.object(task, '_wait_for_invite_note_editor',
                         side_effect=lambda: original_wait(timeout=200)),
            self.assertRaises(TaskSkippedException) as caught,
        ):
            task._complete_connection(TARGET, NOTE)
        self.assertEqual(caught.exception.reason, 'invite_not_confirmed')
        self.assertFalse(caught.exception.retryable_preflight)
        self.assertFalse(task._send_attempted)
        self.assertIsNone(task._verified_note_dialog)
        self.assert_nothing_sent()

    def test_note_transition_mismatch_is_not_polled_again(self):
        task = self.make_task(note_transition_fixture())
        with (
            patch.object(invite, 'find_invite_dialog', side_effect=TaskSkippedException(
                'modal_recipient_mismatch', cooldown_eligible=False)) as verifier,
            patch.object(self.page, 'wait_for_timeout') as sleep,
            self.assertRaises(TaskSkippedException) as caught,
        ):
            task._wait_for_invite_note_editor()
        self.assertEqual(caught.exception.reason, 'modal_recipient_mismatch')
        verifier.assert_called_once()
        sleep.assert_not_called()
        self.assert_nothing_sent()

    def test_chat_is_ignored_during_hidden_note_transition(self):
        chat = '''<div role="dialog"><h2>Messaging</h2>
          <textarea id="chat" name="message">Draft</textarea>
          <div id="chat-editable" contenteditable="true" role="textbox">Draft editor</div>
          <button onclick="document.body.dataset.chatSent='1'">Send</button></div>'''
        task = self.make_task(note_transition_fixture(delay_ms=600) + chat)
        result = task._complete_connection(TARGET, NOTE)
        self.assertEqual(result['status'], 'pending')
        self.assertEqual(self.page.locator('#chat').input_value(), 'Draft')
        self.assertEqual(self.page.locator('#chat-editable').inner_text(), 'Draft editor')
        self.assertEqual(self.page.locator('body').get_attribute('data-chat-sent'), '0')
        self.assertEqual([record['note'] for record in self.sent_records()], [NOTE])

    def test_personalized_invite_survives_recipientless_note_transition(self):
        task = self.make_task(note_transition_fixture(already_open=False))
        with patch.object(invite, "generate_connection_message", return_value=NOTE):
            result = task.send_connection_request(TARGET)
        self.assertEqual(result, {"status": "pending", "message": NOTE})
        self.assertEqual([record["note"] for record in self.sent_records()], [NOTE])

    def test_link_styled_add_note_in_native_dialog(self):
        task = self.make_task(note_transition_fixture(
            NOTE_EDITOR_2026_12, prompt=DIALOG_2026_12, already_open=False
        ))
        with patch.object(invite, "generate_connection_message", return_value=NOTE):
            result = task.send_connection_request(TARGET)
        self.assertEqual(result, {"status": "pending", "message": NOTE})
        self.assertEqual([record["note"] for record in self.sent_records()], [NOTE])

    def test_unverified_recipientless_editor_is_rejected(self):
        dialog = '<div role="dialog" id="invite-dialog">' + NOTE_EDITOR + "</div>"
        task = self.make_task(fixture(dialog))
        with self.assertRaises(TaskSkippedException) as caught:
            task._complete_connection(TARGET, NOTE)
        self.assertEqual(caught.exception.reason, "modal_recipient_mismatch")
        self.assertEqual(self.page.locator("textarea").input_value(), "")
        self.assert_nothing_sent()

    def test_replaced_note_dialog_cannot_inherit_recipient(self):
        task = self.make_task(note_transition_fixture(replace_dialog=True))
        with self.assertRaises(TaskSkippedException) as caught:
            task._complete_connection(TARGET, NOTE)
        self.assertEqual(caught.exception.reason, "modal_recipient_mismatch")
        self.assertEqual(self.page.locator("textarea").input_value(), "")
        self.assert_nothing_sent()

    def test_verified_transition_cannot_override_foreign_recipient(self):
        editors = (
            NOTE_EDITOR.replace(
                "Add a note to your invitation", "Invite Alex Stranger to connect"
            ),
            NOTE_EDITOR + '<a href="/in/stranger/">Jane Prospect</a>',
        )
        for editor in editors:
            with self.subTest(editor=editor):
                task = self.make_task(note_transition_fixture(editor))
                with self.assertRaises(TaskSkippedException) as caught:
                    task._complete_connection(TARGET, NOTE)
                self.assertEqual(caught.exception.reason, "modal_recipient_mismatch")
                self.assertEqual(self.page.locator("textarea").input_value(), "")
                self.assert_nothing_sent()

    def test_complete_flow_personalizes_only_verified_owner_fields(self):
        task = self.make_task(fixture(already_open=False))
        # An invented line is not on the page, so its whole field is dropped.
        self.parse_profile.return_value = dict(PARSED, experience="Former astronaut at NASA")

        def generate(content, name):
            self.assertEqual(name, "Jane Prospect")
            self.assertEqual(self.page.locator("#invite-dialog").count(), 0)
            self.assertEqual(self.page.locator("#connect").inner_text(), "Connect")
            self.assertIn("inventory systems", content)
            self.assertNotIn("NASA", content)
            return NOTE

        with patch.object(
            invite, "generate_connection_message", side_effect=generate
        ) as generator:
            result = task.send_connection_request(TARGET)
        self.assertEqual(result, {"status": "pending", "message": NOTE})
        generator.assert_called_once()
        page_text, name, url = self.parse_profile.call_args.args
        self.assertIn(ABOUT, page_text)
        self.assertEqual((name, url), ("Jane Prospect", TARGET))
        self.assertEqual(
            self.sent_records(),
            [{"name": "Invite Jane Prospect to connect", "note": NOTE}],
        )
        history = list(json.loads(self.history_path.read_text()).values())
        self.assertEqual(
            [(e["url"], e["status"], e["message"]) for e in history],
            [(TARGET, "pending", NOTE)],
        )

    def test_missing_owned_content_stops_before_connect(self):
        task = self.make_task(fixture(already_open=False))
        self.parse_profile.return_value = dict(PARSED, headline="", about="")
        with (
            patch.object(invite, "generate_connection_message") as generator,
            patch.object(connect_heuristics, "try_heuristic_connect") as connect,
            patch.object(connect_heuristics, "get_cached_connect_button") as cached,
            patch.object(invite, "get_next_connect_action") as selector,
            self.assertRaises(TaskSkippedException) as caught,
        ):
            task.run({"url": TARGET})
        self.assertEqual(caught.exception.reason, "profile_not_ready")
        self.assertTrue(caught.exception.retryable_preflight)
        generator.assert_not_called()
        connect.assert_not_called()
        cached.assert_not_called()
        selector.assert_not_called()
        self.assertEqual(self.page.locator("#invite-dialog").count(), 0)
        self.assert_nothing_sent()

    def test_unusable_generated_note_stops_before_connect(self):
        for note in (None, "", " \n\t", "x" * 201, {"message": NOTE}):
            with self.subTest(note=note):
                task = self.make_task(fixture(already_open=False))
                with (
                    patch.object(
                        invite, "generate_connection_message", return_value=note
                    ) as generator,
                    patch.object(connect_heuristics, "try_heuristic_connect") as connect,
                    patch.object(connect_heuristics, "get_cached_connect_button") as cached,
                    patch.object(invite, "get_next_connect_action") as selector,
                    self.assertRaises(TaskSkippedException) as caught,
                ):
                    task.run({"url": TARGET})
                self.assertEqual(caught.exception.reason, "llm_invalid_response")
                self.assertFalse(caught.exception.retryable_preflight)
                generator.assert_called_once()
                connect.assert_not_called()
                cached.assert_not_called()
                selector.assert_not_called()
                self.assertEqual(self.page.locator("#invite-dialog").count(), 0)
                self.assert_nothing_sent()

    def test_direct_connect_submission_is_not_personalized_success(self):
        html = fixture(already_open=False).replace(
            'onclick="openInvite()"',
            'onclick="document.body.dataset.sent = JSON.stringify([{name: '
            "'Invite Jane Prospect to connect', note: ''}]); "
            "this.textContent = 'Pending'; this.setAttribute('aria-label', 'Pending')\"",
        )
        task = self.make_task(html)
        with (
            patch.object(
                invite, "generate_connection_message", return_value=NOTE
            ) as generator,
            patch.object(task, "_wait_for_invite_modal", return_value=False),
            patch.object(invite, "send_notification") as notification,
            self.assertRaises(TaskSkippedException) as caught,
        ):
            task.run({"url": TARGET})
        self.assertEqual(caught.exception.reason, "invite_not_confirmed")
        self.assertFalse(caught.exception.retryable_preflight)
        generator.assert_called_once()
        notification.assert_not_called()
        self.assertEqual(
            self.sent_records(),
            [{"name": "Invite Jane Prospect to connect", "note": ""}],
        )
        self.assertFalse(self.history_path.exists())
        self.assertFalse(task._send_attempted)
        self.assertEqual(
            task.invite_state.get_recent_events()[0]["reason"], "invite_not_confirmed"
        )

    def test_explicit_no_note_allows_direct_connect_submission(self):
        html = fixture(already_open=False).replace(
            'onclick="openInvite()"',
            'onclick="document.body.dataset.sent = JSON.stringify([{name: '
            "'Invite Jane Prospect to connect', note: ''}]); "
            "this.textContent = 'Pending'; this.setAttribute('aria-label', 'Pending')\"",
        )
        task = self.make_task(html)
        with (
            patch.object(invite, "generate_connection_message") as generator,
            patch.object(task, "_wait_for_invite_modal", return_value=False),
        ):
            result = task.send_connection_request(TARGET, try_personal_message=False)
        generator.assert_not_called()
        self.assertEqual(result, {"status": "pending", "message": None})
        self.assertEqual(
            self.sent_records(),
            [{"name": "Invite Jane Prospect to connect", "note": ""}],
        )

    def test_video_error_dialog_does_not_block_a_verified_invitation(self):
        video_error = """
<div class="video-js">
  <div role="dialog" class="vjs-error-display vjs-modal-dialog"
       aria-label="Modal Window" aria-hidden="false">
    <p>This is a modal window.</p>
    <div>The media could not be loaded, either because the server or network
         failed or because the format is not supported.</div>
  </div>
</div>
"""
        task = self.make_task(fixture(already_open=False) + video_error)
        with patch.object(invite, "generate_connection_message", return_value=NOTE):
            result = task.send_connection_request(TARGET)
        self.assertEqual(result, {"status": "pending", "message": NOTE})
        self.assertEqual(
            self.sent_records(),
            [{"name": "Invite Jane Prospect to connect", "note": NOTE}],
        )
        self.assertTrue(self.page.locator(".vjs-error-display").is_visible())

    def test_preexisting_invitation_is_rejected_before_connect_even_for_same_target(self):
        for recipient in ("Jane Prospect", "Alex Stranger"):
            with self.subTest(recipient=recipient):
                html = fixture(DIALOG.replace("Jane Prospect", recipient)).replace(
                    'onclick="openInvite()"',
                    'onclick="document.body.dataset.connectClicked=1; openInvite()"',
                )
                task = self.make_task(html)
                with self.assertRaises(TaskSkippedException) as caught:
                    task.send_connection_request(TARGET, try_personal_message=False)
                self.assertEqual(caught.exception.reason, "modal_recipient_mismatch")
                self.assertIsNone(
                    self.page.locator("body").get_attribute("data-connect-clicked")
                )
                self.assert_nothing_sent()

    def test_no_note_path_removes_preexisting_editor_text(self):
        dialog = DIALOG.replace(
            '<textarea id="custom-message"></textarea>',
            '<textarea id="custom-message">Someone else’s stale note</textarea>',
        )
        task = self.make_task(fixture(dialog, already_open=False))
        with patch.object(
            invite,
            "generate_connection_message",
            side_effect=AssertionError(
                "No generation is permitted on the explicit no-note path"
            ),
        ):
            result = task.send_connection_request(TARGET, try_personal_message=False)
        self.assertEqual(result, {"status": "pending", "message": None})
        self.assertEqual(self.sent_records()[0]["note"], "")

    def test_wrong_recipient_stops_before_typing(self):
        task = self.make_task(fixture(DIALOG.replace("Jane Prospect", "Alex Stranger")))
        with (
            patch.object(
                invite,
                "generate_connection_message",
                side_effect=AssertionError(
                    "No generation is permitted after Connect"
                ),
            ),
            self.assertRaises(TaskSkippedException) as caught,
        ):
            task._complete_connection(TARGET, NOTE)
        self.assertEqual(caught.exception.reason, "modal_recipient_mismatch")
        self.assertEqual(self.page.locator("textarea").input_value(), "")
        self.assert_nothing_sent()

    def test_matching_name_cannot_override_wrong_modal_profile_link(self):
        dialog = DIALOG.replace("<h2>", '<a href="/in/stranger/">Jane Prospect</a><h2>')
        task = self.make_task(fixture(dialog))
        with self.assertRaises(TaskSkippedException) as caught:
            task._complete_connection(TARGET, None)
        self.assertEqual(caught.exception.reason, "modal_recipient_mismatch")
        self.assert_nothing_sent()

    def test_first_name_alone_does_not_identify_recipient(self):
        task = self.make_task(fixture(DIALOG.replace("Jane Prospect", "Jane")))
        with self.assertRaises(TaskSkippedException) as caught:
            task._complete_connection(TARGET, None)
        self.assertEqual(caught.exception.reason, "modal_recipient_mismatch")
        self.assert_nothing_sent()

    def test_exact_profile_link_binds_short_modal_name(self):
        dialog = DIALOG.replace("Jane Prospect", "Jane").replace(
            "<h2>", '<a href="/in/jane-prospect/?tracking=1">Jane</a><h2>'
        )
        task = self.make_task(fixture(dialog))
        result = task._complete_connection(TARGET, None)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(
            self.sent_records(), [{"name": "Invite Jane to connect", "note": ""}]
        )

    def test_chat_dialog_send_button_is_not_an_invitation(self):
        chat = '<div role="dialog"><h2>Message Jane Prospect</h2><textarea></textarea><button>Send</button></div>'
        task = self.make_task(fixture(chat))
        self.assertIsNone(find_invite_dialog(self.page, task._target_identity))
        with self.assertRaises(TaskSkippedException):
            task._get_send_invitation_button()
        self.assert_nothing_sent()

    def test_chat_before_invitation_does_not_steal_note_or_send(self):
        chat = '<div role="dialog"><h2>Messages</h2><textarea id="chat">Keep this draft</textarea><button onclick="document.body.dataset.chatSent = String(Number(document.body.dataset.chatSent) + 1)">Send</button></div>'
        task = self.make_task(fixture(chat + DIALOG))
        task._complete_connection(TARGET, NOTE)
        self.assertEqual(self.page.locator("#chat").input_value(), "Keep this draft")
        self.assertEqual(self.page.locator("body").get_attribute("data-chat-sent"), "0")
        self.assertEqual(self.sent_records()[0]["note"], NOTE)

    def test_two_invitation_dialogs_are_ambiguous(self):
        task = self.make_task(
            fixture(DIALOG + DIALOG.replace('id="invite-dialog"', 'id="other"'))
        )
        with self.assertRaises(TaskSkippedException) as caught:
            task._complete_connection(TARGET, None)
        self.assertEqual(caught.exception.reason, "modal_recipient_mismatch")
        self.assert_nothing_sent()

    def test_foreign_dialog_appearing_during_generation_aborts_before_connect(self):
        task = self.make_task(fixture(already_open=False))

        def change_recipient(*_):
            self.page.locator("body").evaluate(
                "(el, html) => el.insertAdjacentHTML('beforeend', html)",
                DIALOG.replace("Jane Prospect", "Alex Stranger"),
            )
            return NOTE

        with (
            patch.object(
                invite, "generate_connection_message", side_effect=change_recipient
            ),
            patch.object(connect_heuristics, "try_heuristic_connect") as connect,
            self.assertRaises(TaskSkippedException) as caught,
        ):
            task.send_connection_request(TARGET)
        connect.assert_not_called()
        self.assertEqual(caught.exception.reason, "modal_recipient_mismatch")
        self.assert_nothing_sent()

    def test_profile_change_during_generation_aborts(self):
        task = self.make_task(fixture(already_open=False))

        def change_profile(*_):
            self.page.locator("h1").evaluate(
                "el => el.innerHTML = '<a href=\"/in/stranger/\">Alex Stranger</a>'"
            )
            return NOTE

        with (
            patch.object(
                invite, "generate_connection_message", side_effect=change_profile
            ),
            patch.object(connect_heuristics, "try_heuristic_connect") as connect,
            self.assertRaises(TaskSkippedException) as caught,
        ):
            task.send_connection_request(TARGET)
        connect.assert_not_called()
        self.assertEqual(caught.exception.reason, "profile_identity_mismatch")
        self.assert_nothing_sent()

    def test_disabled_send_controls_fail_closed(self):
        for attribute in ("disabled", 'aria-disabled="true"', 'class="is-disabled"'):
            with self.subTest(attribute=attribute):
                task = self.make_task(
                    fixture(DIALOG.replace('id="send"', f'id="send" {attribute}'))
                )
                with self.assertRaises(TaskSkippedException) as caught:
                    task._complete_connection(TARGET, None)
                self.assertEqual(caught.exception.reason, "invite_not_confirmed")
                self.assert_nothing_sent()

    def test_note_disappearing_or_changing_before_send_fails_closed(self):
        for mutation in ("el => el.remove()", "el => el.value = 'Different note'"):
            with self.subTest(mutation=mutation):
                task = self.make_task(fixture())
                enter_note = task._enter_connection_message

                def mutate_note(note):
                    enter_note(note)
                    self.page.locator("#custom-message").evaluate(mutation)

                with (
                    patch.object(
                        task, "_enter_connection_message", side_effect=mutate_note
                    ),
                    self.assertRaises(TaskSkippedException) as caught,
                ):
                    task._complete_connection(TARGET, NOTE)
                self.assertEqual(caught.exception.reason, "invite_not_confirmed")
                self.assert_nothing_sent()

    def test_recipient_change_after_note_entry_stops_send(self):
        task = self.make_task(note_transition_fixture())
        enter_note = task._enter_connection_message

        def change_recipient(note):
            enter_note(note)
            self.page.locator("#invite-dialog h2").evaluate(
                "el => el.textContent = 'Invite Alex Stranger to connect'"
            )

        with (
            patch.object(
                task, "_enter_connection_message", side_effect=change_recipient
            ),
            self.assertRaises(TaskSkippedException) as caught,
        ):
            task._complete_connection(TARGET, NOTE)
        self.assertEqual(caught.exception.reason, "modal_recipient_mismatch")
        self.assert_nothing_sent()

    def test_note_readiness_rejects_extra_text(self):
        task = self.make_task(fixture())
        editor = self.page.locator("#custom-message")
        editor.fill("Stale prefix " + NOTE)
        self.assertFalse(task._invite_note_is_ready(editor, NOTE))
        editor.fill(NOTE)
        self.assertTrue(task._invite_note_is_ready(editor, NOTE))
        self.page.locator("#send").evaluate("el => el.remove()")
        with self.assertRaises(TaskSkippedException):
            task._invite_note_is_ready(editor, NOTE)

    def test_llm_more_flow_keeps_nested_menu_scope_bound(self):
        html = fixture(already_open=False)
        html = html.replace(
            '<button id="connect" aria-label="Invite Jane Prospect to connect"\n'
            '          onclick="openInvite()">Connect</button>',
            '<button id="more" onclick="document.querySelector(\'#menu-root\').hidden=false">'
            "More</button>",
        ).replace(
            "document.querySelector('#connect')", "document.querySelector('#more')"
        )
        html += """<div id="menu-root" class="artdeco-dropdown__content" hidden>
          <div role="menu"><button id="menu-connect"
            onclick="openInvite();document.querySelector('#menu-root').hidden=true">
            Connect</button></div></div>"""
        task = self.make_task(html)
        actions = [
            {"selector": "#more", "expected_text": "More"},
            {"selector": "#menu-connect", "expected_text": "Connect"},
        ]
        with (
            patch.object(connect_heuristics, "try_heuristic_connect", return_value=False),
            patch.object(invite, "get_next_connect_action", side_effect=actions),
        ):
            result = task.send_connection_request(TARGET, try_personal_message=False)
        self.assertEqual(result["status"], "pending")
        self.assertEqual(
            self.sent_records(),
            [{"name": "Invite Jane Prospect to connect", "note": ""}],
        )

    def test_vanished_menu_clears_its_action_authority(self):
        task = self.make_task(fixture(already_open=False))
        task._profile_menu_open = True
        task._get_action_container()
        self.assertFalse(task._profile_menu_open)
        self.page.locator("body").evaluate(
            "el => el.insertAdjacentHTML('beforeend', '<div role=\"menu\"><button id=\"foreign\">Connect</button></div>')"
        )
        scope, _ = task._get_action_container()
        self.assertEqual(scope.locator("#foreign").count(), 0)

    def test_send_timeout_after_dispatch_confirms_without_resending(self):
        task = self.make_task(fixture(already_open=False))
        original = BrowserLocator.click

        # Read the id before dispatch, because the real handler removes dialog.
        def uncertain_click(locator, *args, **kwargs):
            is_send = locator.get_attribute("id") == "send"
            original(locator, *args, **kwargs)
            if is_send:
                raise BrowserTimeoutError("Timeout after dispatch")

        with (
            patch.object(BrowserLocator, "click", uncertain_click),
            patch.object(invite, "generate_connection_message", return_value=NOTE) as generator,
        ):
            result = task.send_connection_request(TARGET)
        generator.assert_called_once()
        self.assertEqual(result["status"], "pending")
        self.assertEqual(
            self.sent_records(),
            [{"name": "Invite Jane Prospect to connect", "note": NOTE}],
        )

    def test_unconfirmed_send_is_not_retried_or_accepted_from_generic_toast(self):
        task = self.make_task(
            fixture(confirm=False)
            + '<div class="artdeco-toast-item">Invitation sent</div>'
        )
        with self.assertRaises(TaskSkippedException) as caught:
            task._complete_connection(TARGET, None)
        self.assertEqual(caught.exception.reason, "invite_not_confirmed")
        with self.assertRaises(TaskSkippedException):
            task._complete_connection(TARGET, None)
        self.assertEqual(
            self.sent_records(),
            [{"name": "Invite Jane Prospect to connect", "note": ""}],
        )
        self.assertFalse(self.history_path.exists())

    def test_preflight_audience_failure_retains_explicit_retry_permission(self):
        task = self.make_task(
            fixture(already_open=False).replace("5,000 followers<br>", "")
        )
        with self.assertRaises(TaskSkippedException) as caught:
            task.run({"url": TARGET})
        self.assertEqual(caught.exception.reason, "audience_unavailable")
        self.assertTrue(caught.exception.retryable_preflight)
        self.assert_nothing_sent()

    def test_readiness_error_after_send_never_becomes_a_preflight_retry(self):
        task = self.make_task(fixture(already_open=False))
        with (
            patch.object(
                task,
                "_confirm_invitation_sent",
                side_effect=TaskSkippedException(
                    "profile_not_ready", cooldown_eligible=False
                ),
            ),
            self.assertRaises(TaskSkippedException) as caught,
        ):
            task.run({"url": TARGET, "try_personal_message": False})
        self.assertEqual(caught.exception.reason, "invite_not_confirmed")
        self.assertFalse(caught.exception.retryable_preflight)
        self.assertEqual(
            self.sent_records(),
            [{"name": "Invite Jane Prospect to connect", "note": ""}],
        )
        self.assertFalse(self.history_path.exists())


if __name__ == "__main__":
    unittest.main()
