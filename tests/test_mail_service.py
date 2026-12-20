"""mail_service SMTP 設定選擇測試。"""

import unittest
from email.header import decode_header, make_header
from unittest.mock import patch

from app.config import settings
from app.services import mail_service


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout=None):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.login_args = None
        self.message = None
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        self.login_args = (user, password)

    def send_message(self, message):
        self.message = message


class MailServiceConfigTest(unittest.TestCase):
    def test_brevo_preferred_over_legacy_smtp(self):
        FakeSMTP.instances.clear()
        with (
            patch.object(settings, "SMTP_HOST", "smtp.gmail.com"),
            patch.object(settings, "SMTP_USER", "legacy@gmail.com"),
            patch.object(settings, "SMTP_PASSWORD", "legacy-pass"),
            patch.object(settings, "SMTP_FROM", "legacy@gmail.com"),
            patch.object(settings, "BREVO_SMTP_HOST", "smtp-relay.brevo.com"),
            patch.object(settings, "BREVO_SMTP_PORT", 587),
            patch.object(settings, "BREVO_SMTP_USER", "brevo-user@smtp-brevo.com"),
            patch.object(settings, "BREVO_SMTP_PASSWORD", "brevo-pass"),
            patch.object(settings, "BREVO_SMTP_FROM_NAME", "禾笙文理補習班"),
            patch.object(settings, "BREVO_SMTP_FROM_EMAIL", "service@hsedu.com.tw"),
            patch.object(mail_service.smtplib, "SMTP", FakeSMTP),
        ):
            sent = mail_service.send_email("mickeywu520@gmail.com", "主旨", "<p>內容</p>")

        self.assertTrue(sent)
        server = FakeSMTP.instances[0]
        self.assertEqual(server.host, "smtp-relay.brevo.com")
        self.assertEqual(server.port, 587)
        self.assertEqual(server.login_args, ("brevo-user@smtp-brevo.com", "brevo-pass"))
        self.assertEqual(server.message["To"], "mickeywu520@gmail.com")
        from_header = str(make_header(decode_header(server.message["From"])))
        self.assertEqual(from_header, "禾笙文理補習班 <service@hsedu.com.tw>")


if __name__ == "__main__":
    unittest.main()
