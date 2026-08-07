#!/usr/bin/env bash
# KWin-правило: окно браузера автопилота запоминает, куда его поставили.
#
# Под Wayland Chromium игнорирует --window-position, окно размещает KWin —
# каждый раз по центру. Правило с режимом «Запомнить» (4) сохраняет позицию
# и размер при закрытии окна и восстанавливает при следующем запуске.
# Матчится по классу autopilot-browser (флаг --class в browser.py), поэтому
# обычный Chrome пользователя не задет.
#
# Идемпотентно — можно запускать повторно.
set -euo pipefail

RULE="autopilot-browser-position"
FILE="kwinrulesrc"

if [ "${XDG_CURRENT_DESKTOP:-}" != "KDE" ]; then
  echo "⚠️  XDG_CURRENT_DESKTOP=${XDG_CURRENT_DESKTOP:-<пусто>} — это не KDE, правило работать не будет."
fi

existing=$(kreadconfig6 --file "$FILE" --group General --key rules 2>/dev/null || true)
case ",$existing," in
  *",$RULE,"*) rules="$existing" ;;
  *) rules="${existing:+$existing,}$RULE" ;;
esac
count=$(awk -F, '{print NF}' <<<"$rules")

kwriteconfig6 --file "$FILE" --group General --key rules "$rules"
kwriteconfig6 --file "$FILE" --group General --key count "$count"

kwriteconfig6 --file "$FILE" --group "$RULE" --key Description "Автопилот: помнить позицию окна браузера"
kwriteconfig6 --file "$FILE" --group "$RULE" --key wmclass "autopilot-browser"
kwriteconfig6 --file "$FILE" --group "$RULE" --key wmclasscomplete false
kwriteconfig6 --file "$FILE" --group "$RULE" --key wmclassmatch 1
kwriteconfig6 --file "$FILE" --group "$RULE" --key position "0,0"
kwriteconfig6 --file "$FILE" --group "$RULE" --key positionrule 4
kwriteconfig6 --file "$FILE" --group "$RULE" --key size "1280,980"
kwriteconfig6 --file "$FILE" --group "$RULE" --key sizerule 4

qdbus6 org.kde.KWin /KWin org.kde.KWin.reconfigure

echo "✅ Правило $RULE установлено. Подвинь окно браузера один раз — дальше оно будет открываться там же."
