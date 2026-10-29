#!/bin/bash
# Run as root on the mail server with an absolute, staged dist directory.
set -euo pipefail
candidate=${1:?Pass the staged dist directory}
public=/home/sergadmin/web/tgbot.batldc.ru/public_html
test -f "$candidate/index.html"
test -d "$candidate/assets"
test -d "$public"
install -d -o sergadmin -g www-data -m 755 "$public/assets"
cp -a "$candidate/assets/." "$public/assets/"
# SCP/Windows staging modes must never become Nginx serving permissions.
chown -R sergadmin:www-data "$public/assets"
find "$public/assets" -type d -exec chmod 755 {} +
find "$public/assets" -type f -exec chmod 644 {} +
if test -f "$candidate/third-party-licenses.txt"; then
    install -o sergadmin -g www-data -m 644 "$candidate/third-party-licenses.txt" "$public/third-party-licenses.txt"
fi
install -o sergadmin -g www-data -m 644 "$candidate/index.html" "$public/index.html.new"
mv -f "$public/index.html.new" "$public/index.html"
