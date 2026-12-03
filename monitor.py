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
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from email.errors import HeaderParseError
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from html import escape
from pathlib import Path
from string import Template


API_HOST = "api.cloudvps.reg.ru"
CLOUD_URL = "https://cloud.reg.ru/"
TIMEOUT = 15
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


def rubles(value):
    return f"{value:.2f}".replace(".", ",") + " ₽"


def render_email(*, title, description, label, value, note, action):
    template = Template(Path(__file__).with_name("balance_email.html").read_text(encoding="utf-8"))
    fields = {
        "title": title,
        "description": description,
        "label": label,
        "value": value,
        "note": note,
        "action": action,
        "url": CLOUD_URL,
    }
    return template.substitute({name: escape(text) for name, text in fields.items()})


def check_and_alert(token, mail, threshold, reminder_seconds, state_file):
    balance = fetch_balance(token)
    amount = rubles(balance)
    logging.info("Баланс Рег.облако — %s.", amount)
    if balance >= threshold:
        state_file.unlink(missing_ok=True)
        return

    try:
        last_sent = int(state_file.read_text())
    except FileNotFoundError:
        last_sent = None
    except ValueError:
        logging.warning("Не удалось прочитать время последней отправки.")
        last_sent = None
    if last_sent is not None and 0 <= time.time() - last_sent < reminder_seconds:
        return

    limit = rubles(threshold)
    mail.send(
        f"Рег.облако — на балансе {amount}",
        f"Денежный остаток в Рег.облако: {amount}.\n"
        f"Порог уведомления: {limit}.\n\n"
        f"Пополнить баланс можно в личном кабинете {CLOUD_URL}\n",
        html_body=render_email(
            title="Баланс ниже порога",
            description="Пополните счёт, чтобы на нём хватало средств для работы сервисов.",
            label="Денежный остаток",
            value=amount,
            note=f"Порог уведомления — {limit}",
            action="Пополнить баланс",
        ),
    )
    pending = state_file.with_suffix(".tmp")
    pending.write_text(str(int(time.time())))
    pending.replace(state_file)
    logging.info("Письмо о низком балансе принято SMTP-сервером.")


def monitor(token, mail):
    threshold = positive_setting("BALANCE_THRESHOLD", 1000, Decimal)
    interval = positive_setting("CHECK_INTERVAL_MINUTES", 1440, int) * 60
    reminder = positive_setting("REMINDER_INTERVAL_HOURS", 24, int) * 3600
    with STATE_FILE.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise MonitorError("С этим томом уже работает другой экземпляр сервиса.") from None
        while True:
            delay = interval
            try:
                check_and_alert(token, mail, threshold, reminder, STATE_FILE)
            except MonitorError as error:
                logging.warning("%s", error)
                delay = min(interval, 300)
            time.sleep(delay)


def main():
    parser = argparse.ArgumentParser(description="Уведомления о балансе Рег.облако.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="просто вывести баланс")
    modes.add_argument("--test-email", action="store_true", help="отправить пробное письмо")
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
        else:
            monitor(required("REGCLOUD_TOKEN"), MailSettings.from_env())
    except MonitorError as error:
        logging.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
