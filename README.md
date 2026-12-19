# PDD Deal Hunter

Мониторинг скидок и купонов прямо в Android-приложении Pinduoduo. Работает целиком на телефоне:
Termux + Shizuku (`rish`, shell uid=2000). Внешних Python-библиотек не нужно.

**Бот ничего не покупает и не оплачивает**: кнопки покупки/оплаты/настроек аккаунта заблокированы,
с экранов оформления/оплаты он сразу уходит назад. При капче, логине или проверке безопасности — пауза и уведомление.

## Установка (Termux)
```
pkg install -y git python && git clone https://github.com/BakaHentai1/pdd-deal-hunter ~/pdd-deal-hunter && cd ~/pdd-deal-hunter && python main.py probe
```
Нужны: файлы `~/rish` и `~/rish_shizuku.dex`, запущенный Shizuku, доступ Termux к памяти (`termux-setup-storage`).

## Команды
| Команда | Что делает |
|---|---|
| `python main.py probe` | открыть Pinduoduo, прочитать экран, показать товары и цены |
| `python main.py explore` | все кнопки текущего экрана с координатами |
| `python main.py tap 限时秒杀` | нажать кнопку по тексту |
| `python main.py back` / `scroll` | назад / прокрутка |
| `python main.py health` | батарея, экран, блокировка |
| `python main.py scan [раздел]` | один обход с сохранением в базу |
| `python main.py run` | мониторинг по расписанию + Telegram-панель |
| `python main.py stop` | остановить |

## Telegram
Создай бота у @BotFather, затем в `config.json`:
```json
{"tg_token": "123:ABC"}
```
Запусти `python main.py run` и напиши боту `/start` — он запомнит тебя как владельца.
Команды: `/status /scan /deals /coupons /watch слово [цена] /unwatch /history /interval N /pause /resume /stop`.

## Настройки
Все параметры — в `pdd/config.py` (`DEFAULTS`), переопределяются в `config.json`:
частота (`interval_minutes`), тихие часы, пороги скидок, список разделов (`sections`: путь из текстов кнопок).

## Данные
`data/pdd.sqlite` — товары, история цен, купоны, список наблюдения, журнал прогонов. `data/pdd.log` — лог.
