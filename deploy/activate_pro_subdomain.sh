#!/bin/bash
# activate_pro_subdomain.sh — pro.plutustoys.com.ua: СТАТИЧНА сторінка-пропозиція (Apache vhost + Let's Encrypt webroot). 29.11.2026, запит Продажника, слово власника «піддомен».
# ЗАПУСКАЄ ВЛАСНИК НА VPS (root), ПІСЛЯ: (1) в Cloudflare створено A-запис pro → 45.94.157.4 (DNS only, «сіра хмара»); (2) власник затвердив ціни й текст сторінки.
# Нічого, крім нового vhost-файлу z-pro-plutustoys.conf, новий docroot і новий сертифікат, не чіпає: основний сайт plutustoys.com.ua, shopify.*, vartov.app — без змін.
# ІДЕМПОТЕНТНИЙ. ВІДКАТ: кожна зміна Apache → configtest → graceful → перевірка, що ВСІ vhost'и (ім'я+файл) ДО лишились ПІСЛЯ і що plutustoys.com.ua відповідає; інакше конфіг
# повертається з бекапу, graceful, вихід ≠ 0.
# Використання (на VPS):  bash activate_pro_subdomain.sh /tmp/pro_index.html
set -u
HOST="pro.plutustoys.com.ua"
IP="45.94.157.4"
SRC="${1:-/tmp/pro_index.html}"
DOCROOT="/var/www/pro.plutustoys.com.ua"
CONF="/usr/local/apps/apache2/etc/conf.d/z-pro-plutustoys.conf"
APACHECTL="/usr/local/apps/apache2/bin/apachectl"
WEBROOT="/var/webuzo-data/www"
CERT="/etc/letsencrypt/live/$HOST/fullchain.pem"
KEY="/etc/letsencrypt/live/$HOST/privkey.pem"
TS="$(date +%s)"
TMPD="$(mktemp -d)"
trap 'rm -rf "$TMPD"' EXIT

die() { echo "[pro-subdomain] ❌ $*" >&2; exit 1; }
ok()  { echo "[pro-subdomain] ✅ $*"; }

[ "$(id -u)" = "0" ] || die "потрібен root"
for c in curl certbot getent awk sort comm; do command -v "$c" >/dev/null 2>&1 || die "нема команди '$c'"; done
[ -s "$SRC" ] || die "нема файлу сторінки $SRC (скопіюйте pro_index.html на VPS)"
grep -q "ЧЕРНЕТКА" "$SRC" && die "у сторінці лишився коментар «ЧЕРНЕТКА» — публікація зупинена"
grep -q "<html" "$SRC" || die "$SRC не схожий на HTML"

# 0. DNS: піддомен мусить уже вказувати на цей сервер (інакше Let's Encrypt не видасть сертифікат)
RES="$(getent hosts "$HOST" | awk '{print $1}' | head -1)"
[ "$RES" = "$IP" ] || die "DNS: $HOST → '${RES:-нема запису}', очікується $IP. Створіть A-запис pro → $IP у Cloudflare (DNS only) і запустіть ще раз через 1–5 хв"

"$APACHECTL" -S >/dev/null 2>&1 || die "apachectl -S не працює ДО змін — Apache уже нездоровий, зупиняюсь"
"$APACHECTL" -S 2>&1 | awk '/namevhost/ {p=$5; sub(/:[0-9]+\)$/, ")", p); print $4" "p}' | sort -u > "$TMPD/before.pairs"
[ -s "$TMPD/before.pairs" ] || die "apachectl -S не дав жодної пари «ім'я файл» — формат несподіваний"
BEFORE_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 https://plutustoys.com.ua/ || true)"

# 1. docroot + сторінка
mkdir -p "$DOCROOT" || die "не створити $DOCROOT"
install -m 644 "$SRC" "$DOCROOT/index.html" || die "не скопіювати сторінку"
chmod 755 "$DOCROOT"
ok "сторінка встановлена: $DOCROOT/index.html ($(wc -c < "$DOCROOT/index.html") байт)"

backup_conf() { [ -f "$CONF" ] && cp -p "$CONF" "$CONF.bak.$TS"; }
restore_conf() {
  if [ -f "$CONF.bak.$TS" ]; then cp -p "$CONF.bak.$TS" "$CONF"; else rm -f "$CONF"; fi
  "$APACHECTL" configtest >/dev/null 2>&1 && "$APACHECTL" graceful >/dev/null 2>&1
}
apply_conf() {   # $1 = файл з новим конфігом
  backup_conf
  cp "$1" "$CONF"
  if ! "$APACHECTL" configtest >"$TMPD/ct.out" 2>&1; then
    cat "$TMPD/ct.out" >&2; restore_conf; die "configtest не пройшов — відкат"
  fi
  "$APACHECTL" graceful >/dev/null 2>&1 || { restore_conf; die "graceful не вдався — відкат"; }
  sleep 3
  "$APACHECTL" -S 2>&1 | awk '/namevhost/ {p=$5; sub(/:[0-9]+\)$/, ")", p); print $4" "p}' | sort -u > "$TMPD/after.pairs"
  MISSING="$(comm -23 "$TMPD/before.pairs" "$TMPD/after.pairs" | head -3)"
  [ -z "$MISSING" ] || { restore_conf; die "зникли vhost'и (${MISSING//$'\n'/; }) — відкат"; }
  AFTER_CODE="$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 https://plutustoys.com.ua/ || true)"
  [ "$AFTER_CODE" = "$BEFORE_CODE" ] || { restore_conf; die "основний сайт відповідає $AFTER_CODE (було $BEFORE_CODE) — відкат"; }
}

HTTP_BLOCK="<VirtualHost $IP:80>
    ServerName $HOST
    Alias /.well-known/acme-challenge/ $WEBROOT/.well-known/acme-challenge/
    <Directory \"$WEBROOT/.well-known/acme-challenge/\">
        Require all granted
    </Directory>
    DocumentRoot $DOCROOT
    <Directory \"$DOCROOT\">
        Options -Indexes
        AllowOverride None
        Require all granted
    </Directory>
</VirtualHost>"

# 2. HTTP-only vhost (для видачі сертифіката), якщо сертифіката ще нема
if [ ! -s "$CERT" ]; then
  printf '%s\n' "# z-pro-plutustoys.conf (29.11.2026) — тимчасово лише HTTP для Let's Encrypt; HTTPS додається нижче після видачі сертифіката" "$HTTP_BLOCK" > "$TMPD/http.conf"
  apply_conf "$TMPD/http.conf"
  ok "HTTP-vhost активний"
  mkdir -p "$WEBROOT/.well-known/acme-challenge"
  certbot certonly --webroot -w "$WEBROOT" -d "$HOST" --non-interactive --agree-tos -m plutustoys@gmail.com >"$TMPD/certbot.out" 2>&1 \
    || { tail -8 "$TMPD/certbot.out" >&2; restore_conf; die "certbot не видав сертифікат (DNS/порт 80?) — vhost повернено"; }
  [ -s "$CERT" ] && [ -s "$KEY" ] || { restore_conf; die "сертифікат не з'явився — відкат"; }
  ok "сертифікат Let's Encrypt отримано"
fi

# 3. повний конфіг: HTTPS-vhost зі статичним docroot + редірект 80→443
cat > "$TMPD/full.conf" <<EOF
# z-pro-plutustoys.conf (29.11.2026, Код, запит Продажника) — статична сторінка-пропозиція. НЕ дефолт: явний ServerName обмежує vhost лише запитами $HOST,
# усе інше падає у дефолтний Webuzo-vhost (жодних змін для основного сайту). acme-challenge лишається доступним для продовження сертифіката (authenticator = webroot).
<VirtualHost $IP:443>
    ServerName $HOST
    Alias /.well-known/acme-challenge/ $WEBROOT/.well-known/acme-challenge/
    <Directory "$WEBROOT/.well-known/acme-challenge/">
        Require all granted
    </Directory>
    DocumentRoot $DOCROOT
    SSLEngine on
    SSLCertificateFile $CERT
    SSLCertificateKeyFile $KEY
    <Directory "$DOCROOT">
        Options -Indexes
        AllowOverride None
        Require all granted
    </Directory>
    <IfModule mod_headers.c>
        Header always set X-Content-Type-Options "nosniff"
        Header always set Referrer-Policy "strict-origin-when-cross-origin"
    </IfModule>
</VirtualHost>

<VirtualHost $IP:80>
    ServerName $HOST
    Alias /.well-known/acme-challenge/ $WEBROOT/.well-known/acme-challenge/
    <Directory "$WEBROOT/.well-known/acme-challenge/">
        Require all granted
    </Directory>
    RewriteEngine On
    RewriteCond %{REQUEST_URI} !^/\.well-known/acme-challenge/
    RewriteRule ^(.*)\$ https://$HOST%{REQUEST_URI} [R=301,L]
</VirtualHost>
EOF
apply_conf "$TMPD/full.conf"
ok "HTTPS-vhost активний"

# 4. перевірка ззовні
sleep 2
CODE="$(curl -s -o "$TMPD/page.html" -w '%{http_code}' --max-time 20 "https://$HOST/" || true)"
[ "$CODE" = "200" ] || { echo "[pro-subdomain] ⚠️ https://$HOST/ → $CODE (очікувалось 200); vhost залишено, перевірте вручну" >&2; exit 2; }
grep -q "PlutusToys" "$TMPD/page.html" || { echo "[pro-subdomain] ⚠️ сторінка відповіла 200, але без слова PlutusToys — перевірте" >&2; exit 2; }
ok "https://$HOST/ → 200, основний сайт: $BEFORE_CODE → $(curl -s -o /dev/null -w '%{http_code}' --max-time 15 https://plutustoys.com.ua/ || true)"
echo "[pro-subdomain] ГОТОВО: https://$HOST/"
