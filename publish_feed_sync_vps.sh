#!/bin/bash
# publish_feed_sync_vps.sh — вирівнює ціну/наявність у ВЖЕ ОПУБЛІКОВАНИХ фідах Google/Meta/Pinterest з
# site/index.json і публікує лише ті, що змінились (VPS, feed-price-sync.timer, щодві години :35 — після
# site-rebuild :20). Завдання власника 24.12.2026: фіди FB/IG/Pinterest/Google = сайту (див. feed_price_sync.py).
#
# Той самий orphan+force-push патерн і ТОЙ САМИЙ lock, що publish_eva_feed_vps.sh / publish_feed_pipeline_vps.sh:
# без спільного локу пізніший force-push зі старшого дерева відкотив би чужі фіди. Працює ЛИШЕ з копією
# feed-data (не з локальними feeds/ — їх у цей час може писати feed-pipeline): fetch → патч → push.
# Код виходу ≠ 0 при запобіжнику/збої публікації → юніт стає failed → health_check бачить (червоне).
set -e
cd /opt/plutustoys

exec 9>/opt/plutustoys/.feeddata_publish.lock
flock -w 300 9 || { echo "[PublishFeedSync] feed-data lock не взято за 300с — тик пропущено (наступний за 2 год)."; exit 0; }

export GIT_SSH_COMMAND="ssh -i /opt/plutustoys/.ssh_feed_publish/deploy_key -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/opt/plutustoys/.ssh_feed_publish/known_hosts"

WORKDIR=/opt/plutustoys/.feed_sync_git
rm -rf "$WORKDIR"
mkdir -p "$WORKDIR"
cd "$WORKDIR"
git init -q
git remote add origin git@github.com:plutustoys-rgb/toysi-feeds.git
git config user.name "feed-sync-bot"
git config user.email "feed-sync-bot@users.noreply.github.com"

git fetch --depth 1 origin feed-data
git checkout --orphan feed-data -q
git checkout origin/feed-data -- .
. /opt/plutustoys/feed_tree_guard.sh
feed_tree_guard || exit 1   # restore має дорівнювати origin/feed-data, інакше force-push затре чужі файли (інцидент 26.12.2026)
mkdir -p feeds

# Патч (best-effort на рівні файлу всередині скрипта; код 2 = запобіжник/нема індексу → не публікуємо нічого нового)
rc=0
/opt/plutustoys/venv/bin/python3 /opt/plutustoys/feed_price_sync.py --feeds-dir "$WORKDIR/feeds" \
    --index /opt/plutustoys/site/index.json --log /opt/plutustoys/feed_price_sync_log.jsonl || rc=$?

# Пушимо лише якщо щось реально змінилось проти опублікованого (інакше force-push щодві години без потреби).
if git diff --quiet origin/feed-data -- feeds/; then
    echo "[PublishFeedSync] фіди вже збігаються з сайтом — нічого пушити."
    exit $rc
fi
git add -f feeds/
git commit -q -m "Feed price/availability sync with site (VPS) $(date -u +'%Y-%m-%d %H:%M UTC')"
git push --force git@github.com:plutustoys-rgb/toysi-feeds.git feed-data:feed-data
echo "[PublishFeedSync] опубліковано: ціни/наявність вирівняно з site/index.json."
exit $rc
