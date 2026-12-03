import unittest
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import monitor


class NotificationFailureTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.mail_state = self.directory / "last-alert"
        self.telegram_state = self.directory / "last-alert-telegram"
        self.mail = Mock()
        self.telegram = Mock()
        self.balance = self.enterContext(
            patch.object(monitor, "fetch_balance", return_value=Decimal("750"))
        )

    def check_balance(self):
        monitor.check_and_alert(
            "token", self.mail, Decimal("1000"), 86400, self.mail_state, telegram=self.telegram
        )

    def test_unreadable_email_state_does_not_block_telegram(self):
        self.mail_state.mkdir()

        with self.assertRaisesRegex(monitor.MonitorError, "Почта"):
            self.check_balance()

        self.mail.send.assert_not_called()
        self.telegram.send.assert_called_once()
        self.assertTrue(self.telegram_state.is_file())

    def test_failed_email_state_write_does_not_block_telegram_or_repeat_it_on_retry(self):
        blocked_write = self.directory / "last-alert.tmp"
        blocked_write.mkdir()

        with self.assertRaisesRegex(monitor.MonitorError, "Почта"):
            self.check_balance()

        self.mail.send.assert_called_once()
        self.telegram.send.assert_called_once()
        self.assertTrue(self.telegram_state.is_file())

        blocked_write.rmdir()
        self.check_balance()

        self.assertTrue(self.mail_state.is_file())
        self.telegram.send.assert_called_once()

    def test_invalid_email_template_does_not_block_telegram(self):
        (self.directory / "balance_email.html").write_text("$unknown", encoding="utf-8")

        with (
            patch.object(monitor, "__file__", str(self.directory / "monitor.py")),
            self.assertRaisesRegex(monitor.MonitorError, "Почта"),
        ):
            self.check_balance()

        self.mail.send.assert_not_called()
        self.telegram.send.assert_called_once()
        self.assertTrue(self.telegram_state.is_file())

    def test_failed_email_state_reset_does_not_block_telegram_state_reset(self):
        self.balance.return_value = Decimal("1000")
        self.mail_state.mkdir()
        self.telegram_state.write_text("1")

        with self.assertRaisesRegex(monitor.MonitorError, "Почта"):
            self.check_balance()

        self.mail.send.assert_not_called()
        self.telegram.send.assert_not_called()
        self.assertFalse(self.telegram_state.exists())
