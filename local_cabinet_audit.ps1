# local_cabinet_audit.ps1 - LOCAL daily catalog/cabinet audit writing reports
# straight into the shared Cowork folder, WITHOUT Telegram and WITHOUT the VPS.
# Runs via Windows Task Scheduler (replaces the broken cabinet_audit_daily.ps1
# that used `claude --print`).
#
# Owner decision 2026-08-04: auditors run locally (no VPS->Cowork-folder sync
# exists), write to the folder via AUDIT_REPORT_DIR, no Telegram via
# AUDIT_NO_TELEGRAM. Catalog auditors removed from the VPS pipeline (#216 reverted)
# so they do not run twice.
#
# NOTE: ASCII-only on purpose. Windows PowerShell 5.1 reads .ps1 as the system ANSI
# codepage unless there is a UTF-8 BOM, which mangles Cyrillic and breaks parsing.
# Report CONTENT stays Ukrainian (produced by the Python scripts) - only this
# launcher's own text is English to stay encoding-safe.

$ErrorActionPreference = "Continue"
$repo = "C:\Users\smach\rozetka_agent"
$py = "C:\Users\smach\AppData\Local\Python\pythoncore-3.14-64\python.exe"
$reportDir = "C:\Users\smach\Claude\Projects\PlutusToys_avtonomiya\reports"
$failedSteps = @()   # steps whose exit code must reach Task Scheduler (silent-zeros guard, KODV accountant 2026-10-27)

Set-Location $repo
# Pull merged+audited master into this working copy first (no-op if branch/tree is not clean) - desktop_code_sync.py, 2026-10-06
& "C:\Users\smach\AppData\Local\Python\pythoncore-3.14-64\python.exe" desktop_code_sync.py
$env:AUDIT_REPORT_DIR = $reportDir      # reports + balance_history -> shared folder
$env:AUDIT_NO_TELEGRAM = "1"            # no Telegram - deliver to folder instead

if (-not (Test-Path $reportDir)) { New-Item -ItemType Directory -Force -Path $reportDir | Out-Null }

# 1. Fresh eva_feed.xml - the EVA catalog auditor reads the local file; pull the
#    latest published one (feed-data). If it fails, the auditor uses whatever exists.
$evaFeedUrl = "https://raw.githubusercontent.com/plutustoys-rgb/toysi-feeds/feed-data/feeds/eva_feed.xml"
try {
    Invoke-WebRequest -Uri $evaFeedUrl -OutFile "$repo\feeds\eva_feed.xml" -UseBasicParsing -TimeoutSec 120
} catch {
    Write-Output "[local-audit] eva_feed.xml download failed (auditor uses existing): $_"
}

# 2. Catalog auditors (feed/API-derivable: eva reads feed+Toysi; prom - Toysi+Prom API).
& $py eva_catalog_auditor.py
& $py prom_catalog_auditor.py

# 3. EVA balance (Playwright + storageState). If the session is missing the script
#    prints that you must run `python eva_cabinet_scraper.py --login` once.
& $py eva_cabinet_scraper.py

# 3a-2. EVA unbooked-orders candidates for KODV (owner request 2026-08-29, same automation as
#       rozetka_commission_ledger.py above). Reuses eva_cabinet_scraper.py's session - no
#       separate login. Writes candidates into документи_КОДВ, never into the book itself.
& $py eva_orders_ledger.py

# 3a-3. EVA actual per-order commission for KODV graph 9 (bookkeeper gap 2026-08-29). Reads the
#       «Сума комісії» block on each seller.eva.ua/merchant/orders/{id} card (fact, not the 15%
#       estimate; §довідника, verified live). Reuses eva session - no separate login. Candidates
#       into документи_КОДВ/EVA, never the book.
& $py eva_commission_ledger.py

# 3b. Toysi deposit (same pattern). One-time: `python toysi_cabinet_scraper.py --login`.
& $py toysi_cabinet_scraper.py

# 3b-2. Toysi product-return candidates for KODV (independent audit 2026-09-18, Priority #3:
#       returns were the ONLY candidate class at 0/7 accuracy - nobody read the "settlements"
#       ledger, one return sat unknown to the book for 20 days). Reuses the same Toysi session
#       as toysi_cabinet_scraper.py above - no separate login. Writes candidates into
#       документи_КОДВ/Toysi, never the book itself.
& $py toysi_returns_kandydaty.py

# 3c. Rozetka catalog health (counts + block reasons). One-time: `--login`.
& $py rozetka_cabinet_scraper.py

# 3c-2. Rozetka royalty+logistics commission ledger for KODV graph 9 (owner request 2026-08-29:
#       accountant was manually re-checking every order's commission). Reuses the same session
#       as rozetka_cabinet_scraper.py above - no separate login. Writes candidates straight into
#       the shared документи_КОДВ folder, never into the book itself.
& $py rozetka_commission_ledger.py

# 3c-3. FC/RozetkaPay registry STORNO detector for KODV (accountant request 2026-08-31: a bank
#       storno sat unnoticed in the book for 17 days). Reads the archived RozetkaPay registry
#       (kodv_mail_archiver routes it to документи_КОДВ/*/RozetkaPay/), flags storno + acquiring
#       graph-9 candidates cross-referenced with the book (READ-ONLY). Candidates only, never the book.
& $py rozetkapay_registry_kandydaty.py

# 3c-4. NovaPay COD registry -> KODV book candidates (accountant request 2026-09-12: EVA order
#       8-080364562 sat unnoticed in the archive for days). novapay_statement.py already reconciles
#       vs orders_db on VPS, but the bookkeeper needs a candidate file checked vs the BOOK (local),
#       which VPS can't reach. Reuses novapay_statement.parse_registry_xlsx; reads archived
#       документи_КОДВ/*/NovaPay/*.XLSX, flags payments NOT in the book (READ-ONLY). Candidates only.
& $py novapay_registry_kandydaty.py

# 3c-4b. Vchasno.EDO new documents -> документи_КОДВ (owner 2026-09-19, direct rejection of
#        "I'll check live when I'm in a session" as non-automation: "автоматизуй процес").
#        CORRECTED live 2026-09-19: edo.vchasno.ua login is Google OAuth, NOT KEP-gated - the
#        earlier "not scriptable" note (below) was WRONG, disproven by a live check. Playwright
#        + storageState (same --login-once pattern as eva/prom/rozetka_price_monitor). Reads
#        the external-documents list, downloads any not yet in документи_КОДВ by doc number,
#        routes by counterparty EDRPOU into the right subfolder. Needs one-time
#        `python vchasno_cabinet_scraper.py --login` (Google account) before this runs headless.
# 04.12.2026: ВИМКНЕНО. Власник 07.11: автоматизації Вчасно немає (акти перевіряє Код сама в Chrome власника); щоденний headless-вхід давав листи «вхід з нетипової локації».
# & $py vchasno_cabinet_scraper.py

# 3c-5. Vchasno.EDO act numbers -> KODV book candidates (independent bookkeeping audit
#       2026-09-17/18: two real gaps - double-counted Prom act, missing 178.97 royalty act -
#       sat unnoticed a month because act-number-vs-book matching was manual only). Reads
#       already-downloaded act files under документи_КОДВ/*/*/*_akt_*, extracts the doc
#       number from the FILENAME (stable, no PDF parsing), cross-checks against the book
#       (READ-ONLY). Candidates only, never the book. vchasno_cabinet_scraper.py above (once
#       logged in) keeps this folder populated automatically - no more manual downloads.
# 3c-5b. Run the mail archiver HERE too, before the PrivatBank parser (КОДВ-audit finding (2),
#        2026-09-22): the standalone PlutusToys-NovaPayRegistryArchiver task fires at 08:35,
#        35 minutes AFTER this script's own 08:00 trigger - so privat_statement_kandydaty.py
#        below was parsing YESTERDAY's PDF every single day (live mtime proof, 21.09: PDF saved
#        08:37, candidates report generated 08:04 - archiver hadn't run yet). Calling it here
#        guarantees same-run ordering for the money-critical PrivatBank path specifically,
#        without touching the standalone task's own schedule (still handles NovaPay/RozetkaPay/
#        НоваПошта on its own cycle - idempotent cursor-based, a second run here is harmless,
#        not a duplicate side effect - see kodv_mail_archiver.py's own cursor logic).
& $py kodv_mail_archiver.py
if ($LASTEXITCODE -ne 0) { $failedSteps += "kodv_mail_archiver.py" }

# 3c-6. PrivatBank daily statement -> KODV book candidates (owner 2026-09-19: PDF statements
#       started arriving daily; the notification email itself has no MIME attachment, just a
#       signed direct-download link, no Приват24 login needed - kodv_mail_archiver.py extracts
#       the link and saves the PDF; this script parses it (extract_tables, not extract_text -
#       column order breaks on wide wrapped tables) and cross-checks EVERY money column of the
#       book (bank statement covers income/commissions/other write-offs at once, not one
#       specific graph like Checkbox). READ-ONLY, no login/scraping needed.
& $py privat_statement_kandydaty.py
if ($LASTEXITCODE -ne 0) { $failedSteps += "privat_statement_kandydaty.py" }

# 3c-6b. EVA prepaid cancelled with no money received -> RETURN receipt (chief accountant 01.01.2027).
#        Runs AFTER the statement archiver/parser above. Issues receipts only with EVA_REFUND_AUTO=1
#        in .env (enabled on the owner's word 01.01.2027); otherwise dry-run.
& $py eva_refund_receipts.py
if ($LASTEXITCODE -ne 0) { $failedSteps += "eva_refund_receipts.py" }

& $py vchasno_akty_kandydaty.py

# 3d. Prom notifications (top of /cms/notifications, money signals). One-time: `--login`.
& $py prom_notifications_scraper.py

# 3d-1. ProSale tier guard (30.10.2026): live mode of the Prom campaign vs competitor_pricing.PROSALE_TIER; mismatch -> [Avtomat -> Kod] record in EXECUTOR_CHANNEL.md + failed step.
& $py prom_prosale_tier_check.py
if ($LASTEXITCODE -ne 0) { $failedSteps += "prom_prosale_tier_check.py" }

# 3d-2. Prom per-order commission for KODV graph 9 (owner request 2026-08-29). Reads actual
#       cpa_commission via Prom Orders API (methodology КОДВ_норми_довідник §3, verified 12/12),
#       writes candidates into документи_КОДВ/Prom - never the book. Needs an order-scope
#       PROM_API_KEY in .env; with a products-only token it soft-exits (no spam).
& $py prom_commission_ledger.py

# 3d-3. Monthly-act reconciliation report (KODV chief accountant 2026-10-06, 'one rule' sec.3): per counterparty and
#       month: act sum (from the Vchasno PDF) vs the sum of candidate commissions, + 'act already in book at row N'.
#       READ-ONLY for the book/registries; writes документи_КОДВ/_zvirka_aktiv.md/.json, _zvirka_ochikuvannya.json and the single
#       field закрито_актом in _ochikuvani_v_aktakh.json (accountant expectations check, 2026-10-08). Runs AFTER all candidate
#       producers above so it sees today's registries.
& $py akty_zvirka.py
if ($LASTEXITCODE -ne 0) { $failedSteps += "akty_zvirka.py" }

# 3d-4. Cancellation AFTER a fiscal SELL receipt (KODV accountant 2026-12-19): VPS daily_report writes kodv_cancel_events.jsonl -> private ledger repo;
#       this step appends new events to КОДВ_CHANNEL.md (newest-on-top, idempotent by marker). READ-ONLY for the book; never issues a receipt.
& $py kodv_cancel_events_to_channel.py
if ($LASTEXITCODE -ne 0) { $failedSteps += "kodv_cancel_events_to_channel.py" }

# 3d-5. Returned parcel ARRIVED (owner 2026-12-24): VPS daily_report writes np_return_events.jsonl -> private ledger repo; this step appends
#       `[Автомат → Аудитор]` to EXECUTOR_CHANNEL.md so the cabinet Auditor refunds the buyer. READ-ONLY: refunds nothing itself.
& $py np_return_events_to_channel.py
if ($LASTEXITCODE -ne 0) { $failedSteps += "np_return_events_to_channel.py" }

# 3e. ALLO cabinet: REMOVED 2026-11-02 (owner decision; ALLO abandoned since 12.10, session dead, step only produced alerts).

# 4. Weekly balance trend digest (rewrites today's - cheap to run daily).
& $py weekly_balance_digest.py

# 4b. NovaPay IMAP heartbeat (login-only, no orders.db) - lets critical_watch show the
#     reconciliation tile self-healing locally. Reconciliation itself runs on VPS; this is
#     just an auth-liveness check catching the AUTHENTICATIONFAILED class (app-password revoked).
& $py novapay_imap_heartbeat.py

# 5. Marketplace requirements GATE - structural enforcement (owner 2026-09-01): every feed that
#    needs an authoritative marketplace reference (category tree/attributes) must keep it SAVED in
#    the repo + a passing auto-verify. Runs WITH Telegram ON (unset AUDIT_NO_TELEGRAM only for this
#    step) so a real violation actually reaches the owner - discipline that does not depend on any
#    session remembering. Restores the silent flag right after.
$env:AUDIT_NO_TELEGRAM = ""
& $py marketplace_requirements_gate.py
$env:AUDIT_NO_TELEGRAM = "1"

# 6. Channel auto-archiver (owner 2026-09-01: the archiving discipline had slipped - archive/ dirs
#    empty while SEO_CHANNEL grew to 6446 lines). Moves OLD channel entries (beyond the last ~40 or
#    older than 30d) into archive/<role>/ so hot files stay lean. Mechanical enforcement, not memory.
#    Data-safe: appends to archive BEFORE rewriting the hot file (move, never delete).
& $py archive_channels.py --apply

Write-Output "[local-audit] Done. Reports in $reportDir"
if ($failedSteps.Count -gt 0) {
    Write-Output ("[local-audit] FAILED steps (exit code != 0): " + ($failedSteps -join ", "))
    exit 1
}
