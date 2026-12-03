import sys
import tempfile
import unittest
from decimal import Decimal
from email import policy
from email.headerregistry import Address
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch

import monitor


class MailTests(unittest.TestCase):
    def setUp(self):
        self.settings = monitor.MailSettings(
            "smtp.example.com", 465, "ssl", "alerts@example.com", "test",
            Address(addr_spec="alerts@example.com"),
            Address(addr_spec="recipient@example.com"),
        )
        smtp = self.enterContext(patch.object(monitor.smtplib, "SMTP_SSL"))
        self.server = smtp.return_value

    def sent_message(self):
        self.server.send_message.assert_called_once()
        message = self.server.send_message.call_args.args[0]
        return BytesParser(policy=policy.default).parsebytes(message.as_bytes())

    def test_low_balance_email_includes_balance_threshold_and_link_in_both_parts(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "last-alert"
            with patch.object(monitor, "fetch_balance", return_value=Decimal("324.80")):
                monitor.check_and_alert("token", self.settings, Decimal("500"), 86400, state)
            self.assertTrue(state.is_file())

        message = self.sent_message()
        self.assertEqual(message.get_content_type(), "multipart/alternative")
        for preference in ("plain", "html"):
            with self.subTest(preference=preference):
                body = message.get_body((preference,)).get_content().replace("\xa0", " ")
                self.assertIn("324,80 ₽", body)
                self.assertIn("500,00 ₽", body)
                self.assertIn("https://cloud.reg.ru/", body)

    def test_test_email_includes_html_with_an_explicit_test_heading(self):
        with patch.object(sys, "argv", ["monitor.py", "--test-email"]):
            with patch.object(monitor.MailSettings, "from_env", return_value=self.settings):
                self.assertEqual(monitor.main(), 0)

        message = self.sent_message()
        self.assertEqual(message.get_content_type(), "multipart/alternative")
        self.assertIn("Проверка уведомлений", message.get_body(("html",)).get_content())
        self.assertIn("подключился к SMTP", message.get_body(("plain",)).get_content())

    def test_send_still_accepts_plain_text_email(self):
        self.settings.send("Текущий баланс", "Денежный остаток — 700 ₽.")

        message = self.sent_message()
        self.assertEqual(message.get_content_type(), "text/plain")
        self.assertIn("700 ₽", message.get_content())
