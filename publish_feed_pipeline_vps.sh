#!/bin/bash
# publish_feed_pipeline_vps.sh — публікує згенеровані фіди + стан-файли
# (VPS, feed-pipeline.timer, після run_feed_pipeline_vps.sh) у гілку
# feed-data на GitHub — той самий orphan+force-push патерн, що вже є в
# publish_scan_state.sh/publish_catalog_sync_delisted.sh, і той самий
# набір файлів/умовних додавань, що раніше публікував крок "Publish
# feeds to feed-data" в .github/workflows/update-feeds.yml.
#
# Ключ vps-feed-publish (write, ЛИШЕ на цей репозиторій) — гілка
# ЖОРСТКО закодована як feed-data нижче, без жодного параметра: навіть
# якби сам ключ технічно міг писати куди завгодно (GitHub deploy-ключі
# не обмежуються гілкою), цей скрипт структурно не вміє торкнутись
# нічого іншого. Master додатково захищений branch protection
# (require PR review) як другий рубіж.
#
# prom_competitor_price_state.json публікується сюди й далі — не лише
# для Prom-імпорту (він її не читає напряму), а тому що
# apply_live_dumping_fix.py (ручний, разовий контролер) досі фетчить
# цей файл з feed-data як джерело правди (_fetch_fresh_price_state()).
#
# ВИПРАВЛЕНО (2026-07-28, пряме рішення власниці): Rozetka повністю
# прибрана з цього скрипта — ані feeds/rozetka_feed.xml, ані
# rozetka_static_selection.json. VPS більше НЕ викликає
# generate_rozetka_feed.py (run_feed_pipeline_vps.sh), тож локальної
# копії цих файлів на диску VPS взагалі не існує — публікація
# лишається виключно на GH Actions (update-feeds.yml), щоб дві сторони
# ніколи не писали в ту саму частину feed-data.
#
# КРИТИЧНО ВИПРАВЛЕНО (2026-07-28, знайдено ДО живого прогону): просте
# розділення "хто які файли додає" НЕ РЯТУЄ від взаємного затирання,
# поки обидва боки роблять orphan-коміт — кожен такий коміт БУДУЄ
# ПОРОЖНЄ дерево з нуля, тож хто б не запушив ПІЗНІШЕ, повністю стирає
# ВСЕ, чого немає в його власному коміті (включно з файлами Rozetka від
# GH Actions). Тому: перед стейджингом власних файлів ПІДТЯГУЄМО ПОВНЕ
# поточне дерево feed-data (git checkout origin/feed-data -- .) —
# комміт лишається "плоским" (без росту історії, той самий принцип, що
# й раніше), але тепер містить УСІ файли: свої (щойно перезаписані) і
# чужі (Rozetka від GH Actions — незмінні, збережені як є).
set -e
cd /opt/plutustoys

# Спільний lock публікацій у feed-data (ДОДАНО 2026-07-31 разом із погодинним
# eva-feed.timer): feed-pipeline (6 год) і eva-feed (1 год) обидва роблять
# orphan-force-push у feed-data. Без спільного локу пізніший force-push із коміту,
# що імпортував СТАРІШЕ дерево, відкинув би фіди іншого боку (напр. eva_feed.xml від
# погодинного циклу) до наступного прогону. Лок гарантує, що імпорт дерева
# (git checkout origin/feed-data -- .) завжди бачить останній push. Той самий lock —
# у publish_eva_feed_vps.sh. Чекаємо до 300с, інакше пропускаємо публікацію (наступний
# feed-pipeline за 6 год; краще пропустити, ніж зробити гонку).
exec 9>/opt/plutustoys/.feeddata_publish.lock
flock -w 300 9 || { echo "[PublishFeedPipeline] feed-data lock не взято за 300с — публікацію пропущено цього прогону."; exit 0; }

export GIT_SSH_COMMAND="ssh -i /opt/plutustoys/.ssh_feed_publish/deploy_key -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/opt/plutustoys/.ssh_feed_publish/known_hosts"

WORKDIR=/opt/plutustoys/.feed_pipeline_git
rm -rf "$WORKDIR"
mkdir -p "$WORKDIR"
cd "$WORKDIR"
git init -q
git remote add origin git@github.com:plutustoys-rgb/toysi-feeds.git
git config user.name "feed-pipeline-bot"
git config user.email "feed-pipeline-bot@users.noreply.github.com"

# Підтягуємо ПОВНЕ поточне дерево feed-data (включно з файлами Rozetka,
# за які відповідає GH Actions) — || true на випадок геть першого разу,
# коли гілка feed-data ще не існує.
git fetch --depth 1 origin feed-data 2>/dev/null || true
git checkout --orphan feed-data -q
git checkout origin/feed-data -- . 2>/dev/null || true
. /opt/plutustoys/feed_tree_guard.sh
feed_tree_guard || exit 1   # restore має дорівнювати origin/feed-data, інакше force-push затре чужі файли (інцидент 26.12.2026)

# >>> ALLO-RETIRE (02.11.2026, рішення власника: фід ALLO прибрати). Restore вище підтягує ВЕСЬ попередній вміст feed-data, тож без явного видалення
# старий allo_feed.xml (зі застарілими цінами/залишками) висів би публічно вічно. Ідемпотентно: файла нема → нічого не робить.
git rm -q -f --ignore-unmatch feeds/allo_feed.xml 2>/dev/null || true
rm -f feeds/allo_feed.xml
# <<< ALLO-RETIRE

mkdir -p feeds
# ГЕЙТ РОЗМІРУ (feed_publish_gate.sh): порожній/обрізаний фід не перезаписує робочий. Заблокований → лишається попередня опублікована версія (з `git checkout origin/feed-data` вище).
# Причини блокувань пишемо в BLOCKED_FILE — run_feed_pipeline_vps.sh бачить його й позначає прогін degraded (watchdog повідомить).
. /opt/plutustoys/feed_publish_gate.sh
BLOCKED_FILE=/opt/plutustoys/.feed_gate_blocked
: > "$BLOCKED_FILE"
PUBLISHED_FEEDS=""
if gate_msg=$(feed_gate_ok /opt/plutustoys/feeds/prom_feed_top.xml); then
    cp /opt/plutustoys/feeds/prom_feed_top.xml feeds/
    grep -qx "prom_feed_top.xml" /opt/plutustoys/.feed_restored 2>/dev/null || PUBLISHED_FEEDS="prom_feed_top.xml"
    echo "[PublishFeedPipeline] prom_feed_top.xml: $gate_msg"
else
    echo "[PublishFeedPipeline] 🔴 prom_feed_top.xml НЕ опубліковано (гейт розміру): $gate_msg — лишається попередня версія." >&2
    echo "prom_feed_top.xml: $gate_msg" >> "$BLOCKED_FILE"
fi
# prom_competitor_price_state.json — публікуємо РЕДАГОВАНУ копію (без cost/margin_pct/_meta.
# last_avg_margin_pct): feed-data публічна, а ці поля — фінансова таємниця (витік 2026-08-10,
# price_state_redact.py). Локальний файл лишається повним. Restore-фолбек: якщо редактор упав/
# дав порожнє — НЕ перезаписуємо (лишається версія, відновлена `git checkout origin/feed-data`
# вище), щоб збій редактора ніколи не стер опублікований стан у orphan-force-push.
if /opt/plutustoys/venv/bin/python3 /opt/plutustoys/price_state_redact.py \
        /opt/plutustoys/prom_competitor_price_state.json > prom_competitor_price_state.json.tmp \
        && [ -s prom_competitor_price_state.json.tmp ]; then
    mv prom_competitor_price_state.json.tmp prom_competitor_price_state.json
else
    echo "[PublishFeedPipeline] УВАГА: redact price_state впав — публікую попередню опубліковану версію (fallback), фінполя не витікають." >&2
    rm -f prom_competitor_price_state.json.tmp
fi
cp /opt/plutustoys/own_product_links_cache.json .

git add -f feeds/prom_feed_top.xml \
    prom_competitor_price_state.json own_product_links_cache.json

# РОЗМОРОЖЕНО 2026-07-30 — eva_static_selection.json більше НЕ публікується (EVA
# ведеться живим фідом, знімок заморозки не використовується). eva_feed.xml і далі
# публікується в циклі нижче; при порожньому прогоні попередня версія зберігається
# автоматично через `git checkout origin/feed-data -- .` вище (рядок ~57).
for f in google_merchant_feed.xml google_merchant_feed_ru.xml meta_feed.xml bing_feed.xml pinterest_feed.xml eva_feed.xml hotline_feed.xml price_ua_feed.xml epicentr_feed.xml epicentr_feed_update.xml; do
    if [ -s "/opt/plutustoys/feeds/$f" ]; then
        if gate_msg=$(feed_gate_ok "/opt/plutustoys/feeds/$f"); then
            cp "/opt/plutustoys/feeds/$f" "feeds/$f"
            git add -f "feeds/$f"
            grep -qx "$f" /opt/plutustoys/.feed_restored 2>/dev/null || PUBLISHED_FEEDS="$PUBLISHED_FEEDS $f"
            echo "[PublishFeedPipeline] $f: $gate_msg"
        else
            echo "[PublishFeedPipeline] 🔴 $f НЕ опубліковано (гейт розміру): $gate_msg — лишається попередня версія." >&2
            echo "$f: $gate_msg" >> "$BLOCKED_FILE"
        fi
    else
        echo "[PublishFeedPipeline] feeds/$f відсутній/порожній цього прогону — НЕ опубліковано (решта фідів публікуються як завжди)."
    fi
done

# ВИРІВНЮВАННЯ З САЙТОМ (24.12.2026, завдання власника «фіди FB/IG/Pinterest/Google = сайту»): прогін триває ~3 год, сайт
# перебудовується щодві години — ціна у щойно згенерованому фіді вже відстає. Перед комітом переписуємо ціну/наявність
# у КОПІЯХ у WORKDIR (локальні feeds/ не чіпаємо) за поточним site/index.json. Best-effort: збій не блокує публікацію.
/opt/plutustoys/venv/bin/python3 /opt/plutustoys/feed_price_sync.py --feeds-dir "$WORKDIR/feeds" --index /opt/plutustoys/site/index.json --log /opt/plutustoys/feed_price_sync_log.jsonl || echo "[PublishFeedPipeline] feed_price_sync.py: запобіжник/збій (best-effort) — публікую фіди як згенеровано." >&2

# Мітка ГЕНЕРАЦІЇ кожного фіду (feeds/feed_meta.json): час коміту гілки брехливий (eva-feed.timer комітить щогодини); тут — час вихідного файлу й кількість позицій.
/opt/plutustoys/venv/bin/python3 /opt/plutustoys/feed_meta.py "$WORKDIR" /opt/plutustoys/feeds $PUBLISHED_FEEDS || echo "[PublishFeedPipeline] feed_meta.py впав (best-effort, попередній feed_meta.json лишається)" >&2
# патч змінив файли ПІСЛЯ `git add` вище — без повторного add коміт узяв би старий проіндексований вміст (знахідка аудиту #2975)
for f in google_merchant_feed.xml google_merchant_feed_ru.xml meta_feed.xml pinterest_feed.xml; do [ -f "feeds/$f" ] && git add -f "feeds/$f"; done
[ -f feeds/feed_meta.json ] && git add -f feeds/feed_meta.json

git commit -q -m "Feed pipeline update (VPS) $(date -u +'%Y-%m-%d %H:%M UTC')"
git push --force git@github.com:plutustoys-rgb/toysi-feeds.git feed-data:feed-data
