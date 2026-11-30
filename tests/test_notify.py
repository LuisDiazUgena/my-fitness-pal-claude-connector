import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import notify  # noqa: E402


class ExpiryNotifierTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.marker = Path(self.tmp.name) / ".expiry-notified"
        self.sent = []

    def tearDown(self):
        self.tmp.cleanup()

    def notifier(self, cookie="first", works=True):
        def send(subject, body):
            self.sent.append(subject)
            return works
        return notify.ExpiryNotifier(self.marker, cookie, send=send)

    def test_one_email_per_expiry(self):
        n = self.notifier()
        n.session_expired("not logged in")
        n.session_expired("not logged in")
        self.assertEqual(len(self.sent), 1)

    def test_again_after_the_session_worked(self):
        n = self.notifier()
        n.session_expired("not logged in")
        n.session_ok()
        n.session_expired("not logged in")
        self.assertEqual(len(self.sent), 2)

    def test_again_with_a_new_cookie(self):
        self.notifier("first").session_expired("not logged in")
        self.notifier("second").session_expired("not logged in")
        self.assertEqual(len(self.sent), 2)

    def test_retries_when_the_email_could_not_be_sent(self):
        n = self.notifier(works=False)
        n.session_expired("not logged in")
        n.session_expired("not logged in")
        self.assertEqual(len(self.sent), 2)
        self.assertFalse(self.marker.exists())

    def test_without_smtp_settings_nothing_is_sent(self):
        for key in ("SMTP_USER", "SMTP_PASSWORD", "NOTIFY_TO"):
            self.addCleanup(lambda k=key, v=notify.os.environ.pop(key, None): v is not None and notify.os.environ.update({k: v}))
        self.assertFalse(notify.send_email("subject", "body"))


if __name__ == "__main__":
    unittest.main()
