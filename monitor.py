import argparse
import fcntl
import http.client
import json
import logging
import os
import smtplib
import ssl
import time
from contextlib import closing, suppress
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from html import escape
from pathlib import Path
from string import Template
from threading import Thread
from urllib.parse import quote


API_HOST = "api.cloudvps.reg.ru"
TELEGRAM_HOST = "api.telegram.org"
CLOUD_URL = "https://cloud.reg.ru/"
CLOUD_TOP_UP_URL = "https://cloud.reg.ru/panel/finance/refill-balance"
CABINET_BUTTON = "Открыть личный кабинет"
TIMEOUT = 15
UPDATE_RETENTION_SECONDS = 24 * 3600
STATE_FILE = Path("/data/last-alert")


class MonitorError(Exception):
    pass


def required(name):
    value = os.getenv(name)
    if not value:
        raise MonitorError(f"Заполните {name} в .env.")
    return value


def positive_setting(name, default, parse):
    try:
        value = parse(os.getenv(name, str(default)))
        if 0 < value < float("inf"):
            return value
    except (ValueError, InvalidOperation):
        pass
    raise MonitorError(f"Проверьте положительное значение {name} в .env.")


def fetch_balance(token):
    try:
        with closing(http.client.HTTPSConnection(API_HOST, timeout=TIMEOUT)) as api:
            api.request("GET", "/v1/balance_data", headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            })
            response = api.getresponse()
            if response.status != 200:
                raise MonitorError(f"API Рег.облако вернул HTTP {response.status}.")
            data = json.load(response, parse_float=Decimal)
        balance = Decimal(str(data["balance_data"]["balance"]))
        if balance.is_finite():
            return balance
    except (OSError, http.client.HTTPException):
        raise MonitorError("Не удалось подключиться к API Рег.облако.") from None
    except (ValueError, KeyError, TypeError, InvalidOperation):
        pass
    raise MonitorError("API Рег.облако вернул некорректный баланс.")


@dataclass(frozen=True)
class MailSettings:
    host: str
    port: int
    tls: str
    username: str
    password: str
    sender: Address
    recipient: Address

    @classmethod
    def from_env(cls):
        tls = os.getenv("SMTP_TLS", "ssl")
        if tls not in ("ssl", "starttls"):
            raise MonitorError("Укажите SMTP_TLS=ssl или SMTP_TLS=starttls.")
        default_port = "465" if tls == "ssl" else "587"
        try:
            port = int(os.getenv("SMTP_PORT", default_port))
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            raise MonitorError("Укажите SMTP_PORT от 1 до 65535.") from None
        try:
            sender = Address(addr_spec=required("MAIL_FROM"))
            recipient = Address(addr_spec=required("MAIL_TO"))
        except (ValueError, HeaderParseError):
            raise MonitorError("Укажите по одному почтовому адресу в MAIL_FROM и MAIL_TO.") from None
        return cls(
            required("SMTP_HOST"), port, tls, required("SMTP_USER"),
            required("SMTP_PASSWORD"), sender, recipient,
        )

    def send(self, subject, body, *, html_body=None):
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = self.sender
        message["To"] = self.recipient
        message["Date"] = formatdate(usegmt=True)
        message["Message-ID"] = make_msgid(domain=self.sender.domain)
        message.set_content(body)
        if html_body is not None:
            message.add_alternative(html_body, subtype="html")

        context = ssl.create_default_context()
        try:
            if self.tls == "ssl":
                server = smtplib.SMTP_SSL(self.host, self.port, timeout=TIMEOUT, context=context)
            else:
                server = smtplib.SMTP(self.host, self.port, timeout=TIMEOUT)
            with closing(server):
                if self.tls == "starttls":
                    server.starttls(context=context)
                server.login(self.username, self.password)
                server.send_message(message)
                with suppress(OSError):
                    server.quit()
        except smtplib.SMTPResponseException as error:
            raise MonitorError(f"SMTP отклонил запрос (код {error.smtp_code}).") from None
        except (OSError, UnicodeError):
            raise MonitorError("Не удалось отправить письмо через SMTP.") from None


def telegram_request(bot_token, method, payload):
    try:
        path = f"/bot{quote(bot_token, safe=':')}/{method}"
        with closing(http.client.HTTPSConnection(TELEGRAM_HOST, timeout=TIMEOUT)) as api:
            api.request("POST", path, body=json.dumps(payload).encode("utf-8"), headers={
                "Content-Type": "application/json",
            })
            response = api.getresponse()
            if response.status != 200:
                raise MonitorError(f"Telegram Bot API вернул HTTP {response.status}.")
            data = json.load(response)
    except (OSError, http.client.HTTPException):
        raise MonitorError("Не удалось подключиться к Telegram Bot API.") from None
    except ValueError:
        raise MonitorError("Telegram Bot API вернул некорректный ответ.") from None
    if not isinstance(data, dict) or data.get("ok") is not True or "result" not in data:
        raise MonitorError("Telegram Bot API отклонил запрос.")
    return data["result"]


@dataclass(frozen=True)
class TelegramSettings:
    bot_token: str = field(repr=False)
    chat_id: int

    @classmethod
    def from_env(cls):
        bot_token = required("TELEGRAM_BOT_TOKEN").strip()
        if not bot_token:
            raise MonitorError("Заполните TELEGRAM_BOT_TOKEN в .env.")
        try:
            chat_id = int(required("TELEGRAM_CHAT_ID"))
        except ValueError:
            raise MonitorError("Укажите числовой TELEGRAM_CHAT_ID в .env.") from None
        return cls(bot_token, chat_id)

    def send(self, body, *, button_text=None, button_url=CLOUD_URL):
        payload = {
            "chat_id": self.chat_id,
            "text": body,
            "link_preview_options": {"is_disabled": True},
        }
        if button_text is not None:
            payload["parse_mode"] = "HTML"
            payload["reply_markup"] = {"inline_keyboard": [[{
                "text": button_text,
                "url": button_url,
                "style": "success",
            }]]}
        telegram_request(self.bot_token, "sendMessage", payload)


def rubles(value, *, group_thousands=False):
    amount = f"{value:,.2f}" if group_thousands else f"{value:.2f}"
    return amount.replace(",", "\u202f").replace(".", ",") + " ₽"


def render_telegram_card(title, value, description):
    return (
        f"<b>{escape(title)}</b>\n\n"
        f"<blockquote><b>{escape(value)}</b>\n{escape(description)}</blockquote>"
    )


def handle_telegram_update(token, telegram, update):
    message = update.get("message") or {}
    chat = message.get("chat") or {}
    if (
        chat.get("type") != "private"
        or chat.get("id") != telegram.chat_id
        or message.get("text") != "/balance"
    ):
        return

    try:
        balance = rubles(fetch_balance(token), group_thousands=True)
    except MonitorError as error:
        logging.warning("Команда /balance: %s", error)
        telegram.send(
            render_telegram_card("Рег.облако", "Баланс сейчас недоступен", "Попробуйте ещё раз."),
            button_text=CABINET_BUTTON,
        )
    else:
        telegram.send(
            render_telegram_card("Рег.облако", balance, "Текущий денежный остаток"),
            button_text=CABINET_BUTTON,
        )
        logging.info("Ответ на команду /balance принят Telegram.")


def write_number(path, value):
    pending = path.with_name(f"{path.name}.tmp")
    pending.write_text(str(value))
    pending.replace(path)


def read_telegram_offset(offset_file):
    try:
        if time.time() - offset_file.stat().st_mtime < UPDATE_RETENTION_SECONDS:
            return max(0, int(offset_file.read_text()))
    except FileNotFoundError:
        pass
    except ValueError:
        logging.warning("Не удалось прочитать номер последнего обновления Telegram.")
    return 0


def poll_telegram_updates(token, telegram, offset_file):
    offset = read_telegram_offset(offset_file)
    updates = telegram_request(telegram.bot_token, "getUpdates", {
        "offset": offset,
        "timeout": 10,
        "allowed_updates": ["message"],
    })
    if not isinstance(updates, list):
        raise MonitorError("Telegram Bot API вернул некорректный список обновлений.")

    for update in updates:
        update_id = update.get("update_id") if isinstance(update, dict) else None
        if not isinstance(update_id, int):
            raise MonitorError("В обновлении Telegram отсутствует числовой идентификатор.")
        if update_id < offset:
            continue
        handle_telegram_update(token, telegram, update)
        offset = update_id + 1
        write_number(offset_file, offset)

    if not updates:
        offset_file.unlink(missing_ok=True)


def serve_telegram_commands(token, telegram, offset_file):
    ready = False
    while True:
        try:
            poll_telegram_updates(token, telegram, offset_file)
        except (MonitorError, OSError) as error:
            logging.warning("Команды Telegram: %s", error)
            time.sleep(5)
        else:
            if not ready:
                logging.info("Telegram готов принимать команду /balance.")
                ready = True


def render_email(*, title, description, label, value, note, action):
    fields = {
        "title": title,
        "description": description,
        "label": label,
        "value": value,
        "note": note,
        "action": action,
        "url": CLOUD_URL,
    }
    try:
        template = Template(Path(__file__).with_name("balance_email.html").read_text(encoding="utf-8"))
        return template.substitute({name: escape(text) for name, text in fields.items()})
    except (OSError, KeyError, ValueError):
        raise MonitorError("Не удалось подготовить HTML-шаблон письма.") from None


def reminder_due(state_file, reminder_seconds):
    try:
        last_sent = int(state_file.read_text())
    except FileNotFoundError:
        return True
    except ValueError:
        logging.warning("Не удалось прочитать время последней отправки из %s.", state_file.name)
        return True
    return not 0 <= time.time() - last_sent < reminder_seconds


def send_mail_alert(mail, balance, threshold):
    amount = rubles(balance)
    limit = rubles(threshold)
    body = (
        f"Денежный остаток в Рег.облако: {amount}.\n"
        f"Порог уведомления: {limit}.\n\n"
        f"Пополнить баланс можно в личном кабинете {CLOUD_URL}\n"
    )
    mail.send(
        f"Рег.облако — на балансе {amount}",
        body,
        html_body=render_email(
            title="Баланс ниже порога",
            description="Пополните счёт, чтобы на нём хватало средств для работы сервисов.",
            label="Денежный остаток",
            value=amount,
            note=f"Порог уведомления — {limit}",
            action="Пополнить баланс",
        ),
    )
    logging.info("Письмо о низком балансе принято SMTP-сервером.")


def send_telegram_alert(telegram, balance, threshold):
    telegram.send(
        render_telegram_card(
            "Баланс Рег.облака ниже порога",
            rubles(balance, group_thousands=True),
            f"Порог уведомлений — {rubles(threshold, group_thousands=True)}",
        ),
        button_text="Пополнить баланс",
        button_url=CLOUD_TOP_UP_URL,
    )
    logging.info("Уведомление о низком балансе принято Telegram.")


def check_and_alert(token, mail, threshold, reminder_seconds, state_file, *, telegram=None):
    balance = fetch_balance(token)
    logging.info("Баланс Рег.облако — %s.", rubles(balance))
    telegram_state = state_file.with_name(f"{state_file.name}-telegram")
    channels = (
        ("Почта", state_file, mail, send_mail_alert),
        ("Telegram", telegram_state, telegram, send_telegram_alert),
    )
    errors = []
    for channel, channel_state, sender, send_alert in channels:
        try:
            if balance >= threshold:
                channel_state.unlink(missing_ok=True)
            elif sender is not None and reminder_due(channel_state, reminder_seconds):
                send_alert(sender, balance, threshold)
                write_number(channel_state, int(time.time()))
        except (MonitorError, OSError) as error:
            errors.append(f"{channel} — {error}")

    if errors:
        raise MonitorError(" ".join(errors))


def monitor(token, mail, *, telegram=None):
    threshold = positive_setting("BALANCE_THRESHOLD", 1000, Decimal)
    interval = positive_setting("CHECK_INTERVAL_MINUTES", 1440, int) * 60
    reminder = positive_setting("REMINDER_INTERVAL_HOURS", 24, int) * 3600
    with STATE_FILE.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise MonitorError("С этим томом уже работает другой экземпляр сервиса.") from None
        if telegram is not None:
            Thread(
                target=serve_telegram_commands,
                args=(token, telegram, STATE_FILE.with_name("telegram-offset")),
                name="telegram-commands",
                daemon=True,
            ).start()
        ready_file = os.getenv("BALANCE_READY_FILE")
        if ready_file:
            Path(ready_file).touch()
        while True:
            delay = interval
            try:
                check_and_alert(token, mail, threshold, reminder, STATE_FILE, telegram=telegram)
            except MonitorError as error:
                logging.warning("%s", error)
                delay = min(interval, 300)
            time.sleep(delay)


def main():
    parser = argparse.ArgumentParser(description="Уведомления о балансе Рег.облако.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="просто вывести баланс")
    modes.add_argument("--test-email", action="store_true", help="отправить пробное письмо")
    modes.add_argument("--test-telegram", action="store_true", help="отправить пробное сообщение в Telegram")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.check:
            print(rubles(fetch_balance(required("REGCLOUD_TOKEN"))))
        elif args.test_email:
            MailSettings.from_env().send(
                "Рег.облако — проверка уведомлений",
                "Сервис уведомлений о балансе Рег.облако подключился к SMTP.\n",
                html_body=render_email(
                    title="Проверка уведомлений",
                    description="Этот адрес используется для уведомлений о низком балансе.",
                    label="Статус отправки",
                    value="SMTP работает",
                    note="Это пробное уведомление.",
                    action="Открыть личный кабинет",
                ),
            )
            logging.info("Пробное письмо принято SMTP-сервером.")
        elif args.test_telegram:
            TelegramSettings.from_env().send(
                render_telegram_card("Рег.облако", "Telegram подключён", "Проверка уведомлений"),
                button_text=CABINET_BUTTON,
            )
            logging.info("Пробное сообщение принято Telegram.")
        else:
            telegram = None
            if os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_CHAT_ID"):
                try:
                    telegram = TelegramSettings.from_env()
                except MonitorError as error:
                    logging.warning("Настройка Telegram: %s", error)
            monitor(required("REGCLOUD_TOKEN"), MailSettings.from_env(), telegram=telegram)
    except MonitorError as error:
        logging.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
