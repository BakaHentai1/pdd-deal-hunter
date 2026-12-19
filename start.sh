#!/data/data/com.termux/files/usr/bin/bash
# Запуск мониторинга в фоне (Termux не уснёт благодаря wake-lock)
cd "$(dirname "$0")"
command -v termux-wake-lock >/dev/null && termux-wake-lock
mkdir -p data
# гасим все прежние запуски, чтобы не было двух ботов одновременно
pkill -f "python main.py run" 2>/dev/null && sleep 1
rm -f data/run.pid
nohup python main.py run >> data/run.out 2>&1 &
echo "Мониторинг запущен в фоне (PID $!). Управление — в Telegram, остановка: /stop"
