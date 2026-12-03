import io
import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

import monitor


class TelegramTests(unittest.TestCase):
    def test_styled_message_uses_html_and_green_cabinet_button(self):
        settings = monitor.TelegramSettings("123456:example-token", 123456789)
        text = "<b>Рег.облако</b>"

        with patch.object(monitor, "telegram_request") as request:
            settings.send(text, button_text="Открыть личный кабинет")

        request.assert_called_once()
        token, method, payload = request.call_args.args
        self.assertEqual((token, method), ("123456:example-token", "sendMessage"))
        self.assertEqual(payload["chat_id"], 123456789)
        self.assertEqual(payload["text"], text)
        self.assertEqual(payload["parse_mode"], "HTML")
        self.assertEqual(payload["reply_markup"], {"inline_keyboard": [[{
            "text": "Открыть личный кабинет",
            "url": "https://cloud.reg.ru/",
            "style": "success",
        }]]})

    def test_low_balance_telegram_alert_highlights_amount_and_threshold(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "last-alert"
            telegram = monitor.TelegramSettings("123456:example-token", 123456789)
            with patch.object(monitor, "fetch_balance", return_value=Decimal("750")):
                with patch.object(monitor, "telegram_request") as request:
                    monitor.check_and_alert("token", Mock(), Decimal("900"), 86400, state, telegram=telegram)

        request.assert_called_once()
        payload = request.call_args.args[2]
        self.assertIn("<blockquote><b>750,00 ₽</b>", payload["text"])
        self.assertIn("900,00 ₽", payload["text"])
        self.assertEqual(payload["reply_markup"]["inline_keyboard"][0][0], {
            "text": "Пополнить баланс",
            "url": "https://cloud.reg.ru/panel/finance/refill-balance",
            "style": "success",
        })

    def test_only_the_failed_channel_sends_again_on_retry(self):
        for failed_channel in ("email", "telegram"):
            with self.subTest(failed_channel=failed_channel), tempfile.TemporaryDirectory() as directory:
                state = Path(directory) / "last-alert"
                mail = Mock()
                telegram = Mock()
                failed, successful = (mail, telegram) if failed_channel == "email" else (telegram, mail)
                failed.send.side_effect = [monitor.MonitorError("Delivery failed"), None]
                with patch.object(monitor, "fetch_balance", return_value=Decimal("750")):
                    with self.assertRaises(monitor.MonitorError):
                        monitor.check_and_alert("token", mail, Decimal("1000"), 86400, state, telegram=telegram)
                    failed.send.assert_called_once()
                    successful.send.assert_called_once()

                    monitor.check_and_alert("token", mail, Decimal("1000"), 86400, state, telegram=telegram)

                self.assertEqual(failed.send.call_count, 2)
                successful.send.assert_called_once()

    def test_reaching_the_threshold_clears_cooldowns_without_sending(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "last-alert"
            telegram_state = state.with_name("last-alert-telegram")
            state.write_text("1")
            telegram_state.write_text("1")
            mail = Mock()
            telegram = Mock()

            with patch.object(monitor, "fetch_balance", return_value=Decimal("1000")):
                monitor.check_and_alert("token", mail, Decimal("1000"), 86400, state, telegram=telegram)

            mail.send.assert_not_called()
            telegram.send.assert_not_called()
            self.assertFalse(state.exists())
            self.assertFalse(telegram_state.exists())

    def test_api_rejection_is_a_delivery_failure(self):
        settings = monitor.TelegramSettings("123456:example-token", 123456789)
        response = io.BytesIO(b'{"ok":false,"error_code":403,"description":"Forbidden"}')
        response.status = 200
        with patch.object(monitor.http.client, "HTTPSConnection") as connect:
            api = connect.return_value
            api.getresponse.return_value = response
            with self.assertRaises(monitor.MonitorError):
                settings.send("Баланс — 750 ₽")

        request = api.request.call_args
        self.assertEqual(request.args[:2], ("POST", "/bot123456:example-token/sendMessage"))
        body = request.kwargs.get("body") if len(request.args) < 3 else request.args[2]
        payload = json.loads(body)
        self.assertEqual(payload["chat_id"], 123456789)
        self.assertEqual(payload["text"], "Баланс — 750 ₽")
        self.assertNotIn("parse_mode", payload)
        self.assertNotIn("reply_markup", payload)
