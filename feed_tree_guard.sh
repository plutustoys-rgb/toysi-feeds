#!/bin/bash
# feed_tree_guard.sh — захист публікацій у feed-data від втрати файлів (source-ується з publish_*_vps.sh ПІСЛЯ restore).
#
# НАВІЩО (26.12.2026): 20:25 публікація локального ланцюжка Rozetka залишила в feed-data 2 файли замість 37 (restore мовчки
# не вдався, force-push затер усе; Google/Meta/EVA/Epicentr/media дали 404). Скрипти publish_feed_pipeline/eva/sync мали той самий патерн
# (`fetch ... || true`, `checkout origin/feed-data -- . || true`).
#
# ПРАВИЛО БЕЗ ВИГАДАНИХ ПОРОГІВ (рішення власника 13.10.2026): дерево після restore має ДОРІВНЮВАТИ дереву origin/feed-data
# (кількість файлів). Не вдався fetch (origin/feed-data немає) або restore неповний → return 1, публікація скасовується.
# Свідоме одноразове обходження: FEED_TREE_GUARD_SKIP=1 (напр. перший запуск, коли гілки ще не існує).
feed_tree_guard() {
    if [ "${FEED_TREE_GUARD_SKIP:-0}" = "1" ]; then
        echo "[guard] FEED_TREE_GUARD_SKIP=1: перевірку restore пропущено свідомо" >&2
        return 0
    fi
    if ! git rev-parse -q --verify refs/remotes/origin/feed-data >/dev/null 2>&1; then
        echo "[guard] origin/feed-data не отримано (fetch не вдався) — публікацію скасовано, feed-data НЕ чіпаємо (якщо гілки ще не існує: свідомо FEED_TREE_GUARD_SKIP=1)" >&2
        return 1
    fi
    local want have
    want=$(git ls-tree -r --name-only refs/remotes/origin/feed-data | wc -l | tr -d ' ')
    have=$(git ls-files | wc -l | tr -d ' ')
    if [ "$want" -lt 1 ] || [ "$have" -lt "$want" ]; then
        echo "[guard] restore неповний або origin/feed-data порожній: у дереві $have файлів, в origin/feed-data $want — публікацію скасовано (свідомий обхід: FEED_TREE_GUARD_SKIP=1)" >&2
        return 1
    fi
    return 0
}
