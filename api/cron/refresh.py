import base64
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from html import unescape
from http.server import BaseHTTPRequestHandler
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import alpaca_options_report as report_module
from alpaca_options_report import OPTIONS_REPORT_STOCKS, build_report
from report_checkpoints import private_blob_checkpoints


GITHUB_API_BASE = "https://api.github.com"
DEFAULT_REPOSITORY = "streamboxestv/options-report"
DEFAULT_BRANCH = "main"
LATEST_REPORT_PATH = "latest_report.json"
REPORT_HISTORY_PATH = "report_history.json"
REPORT_HISTORY_BACKUP_PATH = "report_history_backup.json"
MARKDOWN_REPORT_PATH = "options_report.md"
CHICAGO_TZ = ZoneInfo("America/Chicago")
SCAN_BUDGET_SECONDS = 210
PUBLISH_START_LIMIT_SECONDS = 245


class RefreshDeferred(Exception):
    pass


def require_refresh_time(deadline, checkpoints):
    if checkpoints is not None and checkpoints.enabled and time.monotonic() >= deadline:
        raise RefreshDeferred()


def json_response(request: BaseHTTPRequestHandler, status: int, payload: dict) -> None:
    request.send_response(status)
    request.send_header("Content-Type", "application/json; charset=utf-8")
    request.send_header("Cache-Control", "no-store")
    request.end_headers()
    request.wfile.write(json.dumps(payload).encode("utf-8"))


def unauthorized(request: BaseHTTPRequestHandler) -> None:
    json_response(request, 401, {"error": "Unauthorized"})


def github_request(path: str, token: str, method: str = "GET", payload: Optional[dict] = None) -> dict:
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        GITHUB_API_BASE + path,
        method=method,
        data=body,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "options-report-vercel-cron",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        payload_text = response.read().decode("utf-8")
        return json.loads(payload_text) if payload_text else {}


def fetch_repo_file(repository: str, path: str, branch: str, token: str) -> Tuple[Optional[str], Optional[str]]:
    try:
        payload = github_request(f"/repos/{repository}/contents/{path}?ref={branch}", token)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None, None
        raise
    content = payload.get("content")
    encoding = payload.get("encoding")
    if content and encoding == "base64":
        decoded = base64.b64decode(content).decode("utf-8")
    elif payload.get("download_url"):
        request = urllib.request.Request(
            payload["download_url"],
            headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": "options-report-vercel-cron",
            },
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            decoded = response.read().decode("utf-8")
    else:
        decoded = None
    return payload.get("sha"), decoded


def github_publish_base(repository: str, branch: str, token: str) -> Tuple[str, str]:
    git_path = f"/repos/{repository}/git"
    head = github_request(f"{git_path}/ref/heads/{branch}", token)["object"]["sha"]
    tree = github_request(f"{git_path}/commits/{head}", token)["tree"]["sha"]
    return head, tree


def publish_report(repository, branch, token, head, tree, files, message, before_publish):
    git_path = f"/repos/{repository}/git"
    updated_tree = github_request(f"{git_path}/trees", token, method="POST", payload={
        "base_tree": tree,
        "tree": [
            {"path": path, "mode": "100644", "type": "blob", "content": content}
            for path, content in files.items()
        ],
    })
    commit = github_request(f"{git_path}/commits", token, method="POST", payload={
        "message": message,
        "tree": updated_tree["sha"],
        "parents": [head],
    })
    before_publish()
    github_request(f"{git_path}/refs/heads/{branch}", token, method="PATCH", payload={
        "sha": commit["sha"],
        "force": False,
    })


def merge_history(existing_history: List[Dict[str, object]], snapshot: Dict[str, object]) -> List[Dict[str, object]]:
    report_date_iso = str(snapshot.get("reportDateIso") or "")
    expiration = str(snapshot.get("expiration") or "")
    filtered = [
        item for item in existing_history
        if not (
            str(item.get("reportDateIso") or "") == report_date_iso
            and str(item.get("expiration") or "") == expiration
        )
    ]
    filtered.insert(0, snapshot)
    filtered.sort(
        key=lambda item: (
            str(item.get("reportDateIso") or ""),
            str(item.get("generatedAt") or ""),
            str(item.get("expiration") or ""),
        ),
        reverse=True,
    )
    return filtered


def parse_history_payload(history_text: Optional[str]) -> List[Dict[str, object]]:
    if not history_text:
        return []
    try:
        payload = json.loads(history_text)
    except json.JSONDecodeError:
        return []
    if not isinstance(payload, list):
        return []
    return [item for item in payload if isinstance(item, dict)]


def choose_history_base(
    history: List[Dict[str, object]],
    backup_history: List[Dict[str, object]],
) -> List[Dict[str, object]]:
    return backup_history if len(backup_history) > len(history) else history


def skipped_tickers_from_html(html_report: str) -> List[Dict[str, str]]:
    rows: List[Dict[str, str]] = []
    for raw_item in re.findall(r"<li[^>]*>(.*?)</li>", html_report, flags=re.IGNORECASE | re.DOTALL):
        reason = unescape(re.sub(r"<[^>]+>", "", raw_item)).strip()
        if not reason:
            continue
        ticker = reason.split(":", 1)[0].strip()
        if ticker:
            rows.append({"ticker": ticker, "reason": reason})
    return rows


def earnings_date_text(earnings_iso: str) -> str:
    try:
        earnings_date = date.fromisoformat(earnings_iso)
    except ValueError:
        return "N/A"
    return f"{earnings_date.month}/{earnings_date.day}"


def snapshot_report_window(snapshot: Dict[str, object]) -> Tuple[Optional[date], Optional[date]]:
    report_date_iso = str(snapshot.get("reportDateIso") or "")
    try:
        report_start = date.fromisoformat(report_date_iso)
    except ValueError:
        return None, None

    expiration_text = str(snapshot.get("expiration") or "")
    match = re.match(r"^(\d{1,2})/(\d{1,2})(?:/(\d{4}))?$", expiration_text)
    if not match:
        return report_start, None

    month = int(match.group(1))
    day = int(match.group(2))
    year = int(match.group(3)) if match.group(3) else report_start.year
    expiration = date(year, month, day)
    if expiration < report_start:
        expiration = date(year + 1, month, day)
    return report_start, expiration


def earnings_row_in_report_week(row: Dict[str, object], report_start: Optional[date], expiration: Optional[date]) -> bool:
    if report_start is None or expiration is None:
        return True
    earnings_iso = str(row.get("earningsDate") or "")
    try:
        earnings_date = date.fromisoformat(earnings_iso)
    except ValueError:
        return False
    return report_start <= earnings_date <= expiration


def include_all_earnings_skips(snapshot: Dict[str, object]) -> None:
    earnings = snapshot.get("earningsThisWeek") if isinstance(snapshot.get("earningsThisWeek"), dict) else {}
    existing_rows = earnings.get("rows") if isinstance(earnings.get("rows"), list) else []
    report_start, report_expiration = snapshot_report_window(snapshot)
    rows_by_ticker = {
        str(row.get("ticker")): row
        for row in existing_rows
        if isinstance(row, dict) and row.get("ticker") and earnings_row_in_report_week(row, report_start, report_expiration)
    }

    skipped = snapshot.get("skippedTickers") if isinstance(snapshot.get("skippedTickers"), list) else []
    for item in skipped:
        if not isinstance(item, dict):
            continue
        ticker = str(item.get("ticker") or "").strip()
        reason = str(item.get("reason") or "")
        match = re.search(r"earnings during report week \((\d{4}-\d{2}-\d{2})\)", reason)
        if not ticker or not match or ticker in rows_by_ticker:
            continue
        earnings_iso = match.group(1)
        if not earnings_row_in_report_week({"earningsDate": earnings_iso}, report_start, report_expiration):
            continue
        rows_by_ticker[ticker] = {
            "ticker": ticker,
            "price": None,
            "priceText": "N/A",
            "earningsDate": earnings_iso,
            "earningsDateText": earnings_date_text(earnings_iso),
            "expectedMovePct": None,
            "expectedMovePctText": "N/A",
            "action": "Earnings this week",
            "premium": None,
            "premiumText": "N/A",
            "roiPct": None,
            "roiPctText": "N/A",
        }

    earnings["title"] = str(earnings.get("title") or "Earnings this Week")
    earnings["rows"] = sorted(
        rows_by_ticker.values(),
        key=lambda row: (
            str(row.get("earningsDate") or "9999-12-31"),
            str(row.get("ticker") or ""),
        ),
    )
    snapshot["earningsThisWeek"] = earnings


def should_run_refresh(now_utc: datetime) -> bool:
    chicago_now = now_utc.astimezone(CHICAGO_TZ)
    return chicago_now.weekday() < 5 and 9 <= chicago_now.hour <= 12


def latest_report_is_current(report_text: Optional[str], report_date: date) -> bool:
    if not report_text:
        return False
    try:
        snapshot = json.loads(report_text)
    except (TypeError, json.JSONDecodeError):
        return False
    if not isinstance(snapshot, dict):
        return False
    return (
        str(snapshot.get("reportDateIso") or "") == report_date.isoformat()
        and int(snapshot.get("includedCount") or 0) > 0
    )


def scheduled_refresh_phase(report_text: Optional[str], report_date: date, chicago_hour: int) -> Optional[str]:
    if not latest_report_is_current(report_text, report_date):
        return "core"
    if chicago_hour >= 10 and not json.loads(report_text).get("cashPutPricingRefreshedAt"):
        return "cash_put_supplement"
    return None


def merge_cash_put_supplement(
    base_snapshot: Dict[str, object],
    supplemental_snapshot: Dict[str, object],
) -> Dict[str, object]:
    base_section = base_snapshot.get("cashSecuredPuts")
    if not isinstance(base_section, dict):
        base_section = {"title": "Cash Secured Puts", "rows": []}
        base_snapshot["cashSecuredPuts"] = base_section

    base_rows = base_section.get("rows") if isinstance(base_section.get("rows"), list) else []
    extra_section = supplemental_snapshot.get("cashSecuredPuts")
    extra_rows = extra_section.get("rows") if isinstance(extra_section, dict) and isinstance(extra_section.get("rows"), list) else []
    rows_by_ticker = {
        str(row.get("ticker")): row
        for row in base_rows + extra_rows
        if isinstance(row, dict) and row.get("ticker")
    }
    base_section["rows"] = sorted(
        rows_by_ticker.values(),
        key=lambda row: (
            float(row.get("roiPct") or -1.0),
            float(row.get("premium") or -1.0),
            str(row.get("ticker") or ""),
        ),
        reverse=True,
    )

    warnings = base_snapshot.get("warnings") if isinstance(base_snapshot.get("warnings"), list) else []
    extra_warnings = supplemental_snapshot.get("warnings") if isinstance(supplemental_snapshot.get("warnings"), list) else []
    base_snapshot["warnings"] = list(dict.fromkeys(str(item) for item in warnings + extra_warnings))
    if supplemental_snapshot.get("pricingRefreshedAt"):
        base_snapshot["cashPutPricingRefreshedAt"] = supplemental_snapshot["pricingRefreshedAt"]
    return base_snapshot


def options_report_stocks() -> List[str]:
    replacements = {
        "AA": "PURR",
        "ALB": "ALAB",
        "BABA": "RBRK",
        "CCJ": "AVAV",
        "CCL": "MDB",
        "CELH": "KLAC",
        "CPNG": "COHR",
        "EL": "AMBA",
        "EOSE": "TXN",
        "LUV": "CRDO",
        "LYFT": "LITE",
        "NU": "ADBE",
        "PINS": "GNRC",
        "QBTS": "AXON",
        "QS": "OUST",
        "QUBT": "QBTS",
        "RCL": "UUUU",
        "SATS": "ECHO",
        "SMR": "SMTC",
        "UUUU": "SKHY",
    }
    return [replacements.get(symbol, symbol) for symbol in OPTIONS_REPORT_STOCKS]


def nth_weekday(year: int, month: int, weekday: int, occurrence: int) -> date:
    current = date(year, month, 1)
    current += timedelta(days=(weekday - current.weekday()) % 7)
    return current + timedelta(days=7 * (occurrence - 1))


def last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        current = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        current = date(year, month + 1, 1) - timedelta(days=1)
    return current - timedelta(days=(current.weekday() - weekday) % 7)


def observed_fixed_holiday(year: int, month: int, day: int) -> date:
    holiday = date(year, month, day)
    if holiday.weekday() == 5:
        return holiday - timedelta(days=1)
    if holiday.weekday() == 6:
        return holiday + timedelta(days=1)
    return holiday


def easter_date(year: int) -> date:
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def market_holidays(year: int) -> set[date]:
    return {
        observed_fixed_holiday(year, 1, 1),
        nth_weekday(year, 1, 0, 3),
        nth_weekday(year, 2, 0, 3),
        easter_date(year) - timedelta(days=2),
        last_weekday(year, 5, 0),
        observed_fixed_holiday(year, 6, 19),
        observed_fixed_holiday(year, 7, 4),
        nth_weekday(year, 9, 0, 1),
        nth_weekday(year, 11, 3, 4),
        observed_fixed_holiday(year, 12, 25),
    }


def expiration_override_for_today(today: date) -> Optional[date]:
    tomorrow = today + timedelta(days=1)
    if today.weekday() == 3 and tomorrow.weekday() == 4 and tomorrow in market_holidays(tomorrow.year):
        return today
    return None


def snapshot_option_price(snapshot: Dict) -> Optional[float]:
    trade = snapshot.get("latestTrade") or {}
    last = trade.get("p")
    if last is not None:
        return float(last)

    quote = snapshot.get("latestQuote") or {}
    bid = quote.get("bp")
    ask = quote.get("ap")
    if bid is not None and ask is not None and float(bid) > 0 and float(ask) > 0:
        return (float(bid) + float(ask)) / 2.0
    if bid is not None and float(bid) > 0:
        return float(bid)
    if ask is not None and float(ask) > 0:
        return float(ask)
    return None


_base_choose_option_contract = report_module.choose_option_contract


def choose_priced_option_contract(
    contracts,
    price: float,
    target_strike: float,
    option_type: str,
    minimum_position_value: Optional[float] = None,
) -> Tuple[float, Optional[float]]:
    if minimum_position_value is not None:
        return _base_choose_option_contract(
            contracts,
            price,
            target_strike,
            option_type,
            minimum_position_value=minimum_position_value,
        )

    parsed = []
    for snapshot in contracts:
        greeks = snapshot.get("greeks") or {}
        contract = snapshot.get("option_contract") or snapshot.get("contract") or {}
        strike_value = contract.get("strike_price")
        strike = float(strike_value) if strike_value is not None else report_module.strike_from_contract_symbol(snapshot.get("contract_symbol", ""))
        if strike is None:
            continue
        if option_type == "call" and strike < price:
            continue
        if option_type == "put" and strike > price:
            continue
        option_price = snapshot_option_price(snapshot)
        parsed.append(
            {
                "strike": strike,
                "last": option_price,
                "has_price": option_price is not None,
                "delta_target_distance": abs(strike - target_strike),
                "open_interest": float(contract.get("open_interest") or 0),
                "delta": abs(float(greeks.get("delta"))) if greeks.get("delta") is not None else float("inf"),
            }
        )

    if not parsed:
        raise RuntimeError(f"No OTM {option_type} contracts available")

    parsed.sort(
        key=lambda item: (
            0 if item["has_price"] else 1,
            item["delta_target_distance"],
            -item["open_interest"],
            item["delta"],
        )
    )
    best = parsed[0]
    return best["strike"], best["last"]


report_module.choose_option_contract = choose_priced_option_contract


def portfolio_position_value(rows: List[Dict[str, object]]) -> float:
    return sum(float(row.get("price") or 0.0) * 100.0 for row in rows)


def add_my_portfolio_puts(
    snapshot: Dict[str, object],
    api_key: str,
    api_secret: str,
    expiration_override: Optional[date],
    checkpoints=None,
) -> None:
    portfolio = snapshot.get("myPortfolio") if isinstance(snapshot.get("myPortfolio"), dict) else {}
    source_rows = portfolio.get("rows") if isinstance(portfolio.get("rows"), list) else []
    put_rows: List[Dict[str, object]] = []
    expirations: List[date] = []

    def build_put(row):
        try:
            symbol = str(row.get("ticker") or "")
            price = float(row.get("price") or 0.0)
            pct_otm = float(row.get("avgWeeklyMovePct") or 0.0) / 100.0
            trend = str(row.get("trend") or "N/A")
            if not symbol or price <= 0:
                return None
            put_row, put_expiration = report_module.build_row(
                symbol,
                price,
                trend,
                pct_otm,
                "put",
                api_key,
                api_secret,
                expiration_override,
            )
            return report_module.option_row_to_dict(put_row), put_expiration
        except Exception:
            return None

    for index, row in enumerate(source_rows):
        if checkpoints:
            [result] = checkpoints.run(
                "portfolio_puts", index, [str(row.get("ticker") or "")],
                lambda: [build_put(row)],
            )
        else:
            result = build_put(row)
        if result is not None:
            put_row, expiration = result
            put_rows.append(put_row)
            expirations.append(expiration)

    position_value = portfolio_position_value(source_rows)
    total_premium = sum(float(row.get("premium") or 0.0) for row in put_rows)
    expiration_label = report_module.display_expiration(expiration_override or min(expirations)) if expirations else str(portfolio.get("expiration") or "N/A")

    portfolio["totalPositionValue"] = position_value
    portfolio["totalPositionValueText"] = report_module.format_money(position_value)
    snapshot["myPortfolio"] = portfolio
    snapshot["myPortfolioPuts"] = {
        "title": "My Portfolio Cash Secured Puts",
        "expiration": expiration_label,
        "rows": put_rows,
        "totalPositionValue": position_value,
        "totalPositionValueText": report_module.format_money(position_value),
        "totalPremium": total_premium,
        "totalPremiumText": report_module.format_money(total_premium),
    }


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        started = time.monotonic()
        cron_secret = os.environ.get("CRON_SECRET")
        auth_header = self.headers.get("authorization")
        if cron_secret and auth_header != f"Bearer {cron_secret}":
            unauthorized(self)
            return

        now_utc = datetime.now(tz=ZoneInfo("UTC"))
        force_refresh = "force=1" in (self.path or "")
        if not force_refresh and not should_run_refresh(now_utc):
            chicago_now = now_utc.astimezone(CHICAGO_TZ)
            json_response(
                self,
                200,
                {
                    "ok": True,
                    "skipped": True,
                    "reason": "Outside the 9 AM–12 PM America/Chicago scheduled refresh hours.",
                    "currentChicagoTime": chicago_now.isoformat(),
                },
            )
            return

        api_key = os.environ.get("APCA_API_KEY_ID")
        api_secret = os.environ.get("APCA_API_SECRET_KEY")
        github_token = os.environ.get("GITHUB_TOKEN")
        repository = os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPOSITORY)
        branch = os.environ.get("GITHUB_BRANCH", DEFAULT_BRANCH)

        missing = [
            name
            for name, value in (
                ("APCA_API_KEY_ID", api_key),
                ("APCA_API_SECRET_KEY", api_secret),
                ("GITHUB_TOKEN", github_token),
            )
            if not value
        ]
        if missing:
            json_response(self, 500, {"error": f"Missing environment variables: {', '.join(missing)}"})
            return

        chicago_now = now_utc.astimezone(CHICAGO_TZ)
        today = chicago_now.date()
        phase = "core"
        current_snapshot: Optional[Dict[str, object]] = None
        if not force_refresh:
            try:
                _, latest_text = fetch_repo_file(repository, LATEST_REPORT_PATH, branch, github_token)
                phase = scheduled_refresh_phase(latest_text, today, chicago_now.hour)
                if phase is None:
                    json_response(self, 200, {
                        "ok": True, "skipped": True,
                        "reason": "Today's scheduled report work is complete.",
                        "reportDateIso": today.isoformat(),
                    })
                    return
                if phase == "cash_put_supplement":
                    current_snapshot = json.loads(latest_text)
            except Exception:
                # A failed freshness check must not block the scheduled retry.
                phase = "core"

        supplemental_cash_puts = phase == "cash_put_supplement"
        last_stage_started = time.monotonic()
        stage = "setup"

        def log_progress(next_stage: str) -> None:
            nonlocal last_stage_started, stage
            now = time.monotonic()
            print(json.dumps({
                "event": "options_report_progress",
                "date": today.isoformat(),
                "phase": phase,
                "previous_stage": stage,
                "previous_stage_seconds": round(now - last_stage_started, 2),
                "stage": next_stage,
                "elapsed_seconds": round(now - started, 2),
            }), flush=True)
            stage, last_stage_started = next_stage, now

        try:
            log_progress("select_expiration")
            expiration_override = expiration_override_for_today(today)
            checkpoints = None if force_refresh else private_blob_checkpoints(
                today, phase, expiration_override or report_module.fridays_from(today, 1)[0],
                (report_module.ExcludedTickerRow, report_module.OptionRow,
                 report_module.PmccRow, report_module.CreditSpreadRow),
            )
            symbols = [] if supplemental_cash_puts else options_report_stocks()
            if checkpoints:
                checkpoints.before_compute = lambda: require_refresh_time(started + SCAN_BUDGET_SECONDS, checkpoints)

            def prepare_snapshot():
                markdown, html, candidate = build_report(
                    api_key=api_key, api_secret=api_secret, symbols=symbols,
                    report_title="Options Report", expiration_override=expiration_override,
                    batch_size=10, batch_pause_seconds=0.5, enforce_min_price_filter=True,
                    include_cash_secured_put_extras=supplemental_cash_puts,
                    supplemental_cash_puts_only=supplemental_cash_puts,
                    progress=log_progress, checkpoints=checkpoints,
                )
                log_progress("finalize_snapshot")
                if supplemental_cash_puts:
                    if current_snapshot is None:
                        raise RuntimeError("Cannot merge cash-put supplement without today's core report.")
                    candidate = merge_cash_put_supplement(current_snapshot, candidate)
                else:
                    if int(candidate.get("includedCount") or 0) == 0:
                        raise RuntimeError("Refusing to publish an empty report.")
                    candidate["skippedTickers"] = skipped_tickers_from_html(html)
                    include_all_earnings_skips(candidate)
                    add_my_portfolio_puts(candidate, api_key, api_secret, expiration_override, checkpoints)
                return [(markdown, candidate)]

            prepared = checkpoints.run(
                "prepared_report", 0, ["snapshot"], prepare_snapshot,
                context=[symbols, current_snapshot.get("generatedAt") if current_snapshot else None],
            ) if checkpoints else prepare_snapshot()
            [(markdown_report, snapshot)] = prepared

            require_refresh_time(started + PUBLISH_START_LIMIT_SECONDS, checkpoints)
            log_progress("read_report_history")
            head, tree = github_publish_base(repository, branch, github_token)
            if not force_refresh:
                _, latest_text = fetch_repo_file(repository, LATEST_REPORT_PATH, head, github_token)
                if scheduled_refresh_phase(latest_text, today, chicago_now.hour) != phase:
                    json_response(self, 200, {
                        "ok": True, "skipped": True,
                        "reason": "Another invocation finished this phase.",
                        "reportDateIso": today.isoformat(),
                    })
                    return
            _, history_text = fetch_repo_file(repository, REPORT_HISTORY_PATH, head, github_token)
            _, history_backup_text = fetch_repo_file(repository, REPORT_HISTORY_BACKUP_PATH, head, github_token)
            history = choose_history_base(
                parse_history_payload(history_text),
                parse_history_payload(history_backup_text),
            )
            history_json = json.dumps(merge_history(history, snapshot), indent=2) + "\n"
            files = {
                LATEST_REPORT_PATH: json.dumps(snapshot, indent=2) + "\n",
                REPORT_HISTORY_PATH: history_json,
                REPORT_HISTORY_BACKUP_PATH: history_json,
            }
            if not supplemental_cash_puts:
                files[MARKDOWN_REPORT_PATH] = markdown_report

            report_date = str(snapshot.get("reportDate") or "")
            expiration = str(snapshot.get("expiration") or "")
            require_refresh_time(started + PUBLISH_START_LIMIT_SECONDS, checkpoints)
            log_progress("publish")
            publish_report(
                repository, branch, github_token, head, tree, files,
                f"Publish options report for {report_date}",
                lambda: require_refresh_time(started + PUBLISH_START_LIMIT_SECONDS, checkpoints),
            )
            log_progress("complete")
        except RefreshDeferred:
            log_progress("deferred")
            json_response(self, 202, {
                "ok": True, "deferred": True, "phase": phase, "reportDateIso": today.isoformat(),
                "reason": "Time budget reached. The next scheduled invocation can resume saved work.",
            })
            return
        except Exception as exc:
            log_progress("failed")
            json_response(self, 500, {"error": str(exc)})
            return

        json_response(
            self,
            200,
            {
                "ok": True,
                "forced": force_refresh,
                "phase": "cash-put-supplement" if supplemental_cash_puts else "core",
                "reportDate": snapshot.get("reportDate"),
                "reportDateIso": snapshot.get("reportDateIso"),
                "pricingRefreshedAt": snapshot.get("pricingRefreshedAt"),
                "expiration": expiration,
                "repository": repository,
                "branch": branch,
            },
        )
