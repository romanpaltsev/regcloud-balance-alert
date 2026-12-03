import os
import tempfile
import time
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

import monitor


def telegram_update(update_id, chat_id=123, chat_type="private", text="/balance"):
    return {
        "update_id": update_id,
        "message": {"chat": {"id": chat_id, "type": chat_type}, "text": text},
    }


class BalanceCommandTests(unittest.TestCase):
    def setUp(self):
        self.telegram = Mock(bot_token="telegram-token", chat_id=123)

    def test_only_exact_command_in_configured_private_chat_fetches_balance(self):
        ignored_updates = (
            telegram_update(1, chat_id=124),
            telegram_update(2, chat_type="group"),
            telegram_update(3, text="/balance_extra"),
            telegram_update(4, text=None),
            {"update_id": 5, "edited_message": telegram_update(5)["message"]},
        )

        with patch.object(monitor, "fetch_balance") as fetch:
            for update in ignored_updates:
                monitor.handle_telegram_update("regcloud-token", self.telegram, update)

        fetch.assert_not_called()
        self.telegram.send.assert_not_called()

    def test_replies_with_fresh_formatted_balance(self):
        with patch.object(monitor, "fetch_balance", return_value=Decimal("750.25")) as fetch:
            monitor.handle_telegram_update("regcloud-token", self.telegram, telegram_update(10))

        fetch.assert_called_once_with("regcloud-token")
        self.telegram.send.assert_called_once_with(
            "<b>Рег.облако</b>\n\n<blockquote><b>750,25 ₽</b>\nТекущий денежный остаток</blockquote>",
            button_text="Открыть личный кабинет",
        )

    def test_balance_error_sends_retry_message_without_exception_details(self):
        with patch.object(monitor, "fetch_balance", side_effect=monitor.MonitorError("sensitive-detail")):
            monitor.handle_telegram_update("regcloud-token", self.telegram, telegram_update(10))

        self.telegram.send.assert_called_once()
        reply = self.telegram.send.call_args.args[0]
        self.assertIn("Попробуйте ещё раз", reply)
        self.assertNotIn("sensitive-detail", reply)

    def test_failed_delivery_does_not_acknowledge_failed_command(self):
        updates = [telegram_update(70), telegram_update(71)]
        self.telegram.send.side_effect = [None, monitor.MonitorError("Delivery failed"), None]
        with tempfile.TemporaryDirectory() as directory:
            offset_file = Path(directory) / "telegram-offset"
            offset_file.write_text("70")
            with patch.object(monitor, "fetch_balance", return_value=Decimal("750")):
                with patch.object(monitor, "telegram_request", side_effect=[updates, updates[1:]]) as request:
                    with self.assertRaises(monitor.MonitorError):
                        monitor.poll_telegram_updates("regcloud-token", self.telegram, offset_file)
                    self.assertEqual(int(offset_file.read_text()), 71)

                    monitor.poll_telegram_updates("regcloud-token", self.telegram, offset_file)
                    self.assertEqual(int(offset_file.read_text()), 72)

        first_request, retry_request = request.call_args_list
        self.assertEqual(first_request.args[:2], ("telegram-token", "getUpdates"))
        self.assertEqual(first_request.args[2]["timeout"], 10)
        self.assertEqual(first_request.args[2]["offset"], 70)
        self.assertEqual(retry_request.args[2]["offset"], 71)
        self.assertEqual(self.telegram.send.call_count, 3)

    def test_expired_offset_does_not_discard_new_commands(self):
        with tempfile.TemporaryDirectory() as directory:
            offset_file = Path(directory) / "telegram-offset"
            offset_file.write_text("900")
            expired = time.time() - 86401
            os.utime(offset_file, (expired, expired))

            with patch.object(monitor, "telegram_request", return_value=[telegram_update(70)]) as request:
                with patch.object(monitor, "fetch_balance", return_value=Decimal("750")):
                    monitor.poll_telegram_updates("regcloud-token", self.telegram, offset_file)

            self.assertEqual(request.call_args.args[2]["offset"], 0)
            self.telegram.send.assert_called_once()
            self.assertEqual(offset_file.read_text(), "71")
