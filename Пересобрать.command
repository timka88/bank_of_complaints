#!/bin/bash
# Пересобирает «Банк жалоб.app» для Intel-маков (через Rosetta).
cd "$(dirname "$0")" || exit 1
set -e
echo "1/3 Ставлю библиотеки (pywebview, python-docx)…"
arch -x86_64 .venv-intel/bin/pip install --quiet pywebview python-docx
.venv/bin/pip install --quiet pywebview python-docx   # и в обычное окружение — для запуска без сборки
echo "2/3 Собираю приложение (пара минут)…"
SEED_ARG=()
if [ -f "complaints.db" ]; then
  SEED_ARG=(--add-data "complaints.db:seed")
fi
arch -x86_64 .venv-intel/bin/pyinstaller --windowed --noconfirm \
  --name "Банк жалоб" \
  --icon "icon.icns" \
  --add-data "static:static" \
  "${SEED_ARG[@]}" \
  --collect-data docx \
  main-mom.py
echo "3/3 Проверяю архитектуру:"
lipo -archs "dist/Банк жалоб.app/Contents/MacOS/Банк жалоб"
echo
echo "Готово: dist/Банк жалоб.app"
read -n 1 -s -r -p "Нажми любую клавишу, чтобы закрыть окно"
