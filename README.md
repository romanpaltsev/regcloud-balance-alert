# Уведомления о балансе Рег.облако

Контейнер проверяет денежный остаток сразу после запуска, затем каждые 24 часа. При балансе ниже 1000 ₽ сервис отправляет письмо на `MAIL_TO`. Если подключён Telegram, он также отправляет сообщение в указанный чат. Напоминания повторяются раз в сутки, пока остаток ниже порога. При пополнении до 1000 ₽ или выше цикл уведомлений сбрасывается. Docker volume сохраняет время последней отправки отдельно для каждого канала.

Денежный остаток берётся из `balance_data.balance`. [Документация API баланса](https://developers.cloudvps.reg.ru/billing/balance.html)

## Настройка

На хосте с Docker Compose создайте закрытый файл настроек.

```bash
install -m 600 .env.example .env
```

Внесите в `.env` следующие данные.

- `REGCLOUD_TOKEN` — API-токен из настроек панели Рег.облако. Храните его на хосте, где будет работать контейнер. [Документация по токену](https://developers.cloudvps.reg.ru/getting-started/authentication.html)
- `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD` — SMTP-сервер, логин и пароль отправителя. Если ваш провайдер использует пароль приложения для SMTP, укажите его. Значение со спецсимволами можно заключить в одинарные кавычки.
- `MAIL_FROM` — адрес, с которого SMTP-провайдер разрешает отправлять письма.
- `MAIL_TO` — ваш адрес для уведомлений. Он задаётся независимо от почты в Рег.облако.
- Для SMTP с TLS с момента подключения оставьте `SMTP_TLS=ssl` и порт сервера, обычно `465`. Для STARTTLS задайте `SMTP_TLS=starttls` и порт сервера, обычно `587`.

Порог задаётся в рублях через `BALANCE_THRESHOLD`. Интервал проверок в минутах и паузу между напоминаниями в часах задайте целыми числами через `CHECK_INTERVAL_MINUTES` и `REMINDER_INTERVAL_HOURS`.

### Уведомления в Telegram

Создайте бота через [@BotFather](https://t.me/BotFather) и запишите его токен в `TELEGRAM_BOT_TOKEN`. Откройте личный чат с ботом и отправьте `/start`. В `TELEGRAM_CHAT_ID` укажите числовой `message.chat.id` из ответа метода [getUpdates](https://core.telegram.org/bots/api#getupdates). Для активного канала нужны обе переменные.

Проверить отправку без обращения к API баланса можно командой `docker compose run --rm balance-alert --test-telegram`.

## Проверка и запуск

```bash
docker compose build
docker compose run --rm balance-alert --check
docker compose run --rm balance-alert --test-email
docker compose up -d
docker compose logs -f balance-alert
```

`--check` выводит текущий остаток и завершает работу. `--test-email` отправляет пробное письмо независимо от баланса. При временной ошибке API, SMTP или Telegram сервис повторяет попытку через пять минут или раньше, если настроен меньший интервал проверок. Каждый канал сохраняет свой срок следующего напоминания после успешной отправки.

Чтобы сервис оставался доступным и при остановке ресурсов этого аккаунта, разместите его на независимом постоянно работающем хосте.

## Развёртывание через GitHub Actions

Workflow «Развёртывание» запускается при push в `main` и вручную через **Actions → Развёртывание → Run workflow**. На `95.163.236.245` он вызывает ограниченную SSH-команду, которая получает текущий `main`, собирает образ и проверяет настройки контейнера. Скрипт этой команды установлен из `deploy/deploy.sh` в `/usr/local/sbin/deploy-regcloud-balance-alert`.

Рабочий файл `/srv/regcloud-balance-alert/.env` хранится на сервере. Для Яндекс Почты задайте `SMTP_HOST=smtp.yandex.ru`, `SMTP_PORT=465` и `SMTP_TLS=ssl`. В `SMTP_USER` укажите полный адрес ящика, в `SMTP_PASSWORD` — пароль приложения для Почты, в `MAIL_FROM` — адрес отправителя, в `MAIL_TO` — получателя. [Настройка Яндекс Почты](https://www.yandex.ru/support/yandex-360/customers/mail/ru/mail-clients/others)

На `95.163.236.245` задан `COMPOSE_FILE=compose.yaml:compose.host.yaml`, чтобы контейнер использовал IPv6 хоста для доступа к Telegram. Для остальных установок `compose.yaml` использует обычную сеть проекта. [Сетевой режим host в Docker](https://docs.docker.com/engine/network/drivers/host/)

Если обязательные поля пока пусты, workflow собирает образ и выводит список этих полей. После заполнения серверного `.env` повторите запуск workflow, чтобы активировать сервис.
