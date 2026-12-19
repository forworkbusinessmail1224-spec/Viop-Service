import hashlib
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Set

import requests
from bs4 import BeautifulSoup

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("orange_session_bot")

RUNNING = True


def _handle_stop(signum: int, _frame: Any) -> None:
    global RUNNING
    logger.info("Received signal %s, stopping...", signum)
    RUNNING = False


signal.signal(signal.SIGTERM, _handle_stop)
signal.signal(signal.SIGINT, _handle_stop)


def env(name: str, default: str = "", required: bool = False) -> str:
    val = os.environ.get(name, default).strip()
    if required and not val:
        raise RuntimeError(f"Missing required env var: {name}")
    return val


def load_seen(path: Path) -> Set[str]:
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(x) for x in data} if isinstance(data, list) else set()
    except Exception:
        return set()


def save_seen(path: Path, seen: Set[str], limit: int = 5000) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(list(seen)[-limit:]), encoding="utf-8")
    except Exception as exc:
        logger.warning("Failed to save state: %s", exc)


def login_panel(
    session: requests.Session,
    login_url: str,
    email: str,
    password: str,
    email_field: str,
    password_field: str,
    csrf_field: str,
    timeout: int,
) -> None:
    payload: Dict[str, str] = {
        email_field: email,
        password_field: password,
    }

    # লগইন পেজে hidden CSRF/token থাকলে তুলে নেওয়া
    get_resp = session.get(login_url, timeout=timeout)
    get_resp.raise_for_status()
    if csrf_field:
        soup = BeautifulSoup(get_resp.text, "html.parser")
        token_input = soup.find("input", {"name": csrf_field})
        if token_input and token_input.get("value"):
            payload[csrf_field] = str(token_input["value"])

    post_resp = session.post(login_url, data=payload, timeout=timeout, allow_redirects=True)
    post_resp.raise_for_status()


def fetch_cdr_rows(
    session: requests.Session,
    cdr_url: str,
    table_selector: str,
    timeout: int,
) -> List[List[str]]:
    resp = session.get(cdr_url, timeout=timeout)
    resp.raise_for_status()

    soup = BeautifulSoup(resp.text, "html.parser")
    table = soup.select_one(table_selector) if table_selector else soup.find("table")
    if not table:
        return []

    rows: List[List[str]] = []
    for tr in table.find_all("tr"):
        cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        if cells:
            rows.append(cells)
    return rows


def format_row(cells: List[str], account_label: str) -> str:
    # প্যানেলের কলাম অনুযায়ী ইনডেক্স বদলে নেবেন
    col_0 = cells[0] if len(cells) > 0 else "N/A"
    col_1 = cells[1] if len(cells) > 1 else "N/A"
    col_2 = cells[2] if len(cells) > 2 else "N/A"
    col_3 = cells[3] if len(cells) > 3 else "N/A"
    col_4 = cells[4] if len(cells) > 4 else "N/A"

    return (
        "📞 <b>CDR Update</b>\n"
        f"• <b>Account:</b> {account_label}\n"
        f"• <b>Col 1:</b> <code>{col_0}</code>\n"
        f"• <b>Col 2:</b> <code>{col_1}</code>\n"
        f"• <b>Col 3:</b> <code>{col_2}</code>\n"
        f"• <b>Col 4:</b> <code>{col_3}</code>\n"
        f"• <b>Col 5:</b> <code>{col_4}</code>"
    )


def send_telegram(session: requests.Session, token: str, chat_id: str, text: str, timeout: int) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = session.post(
        url,
        json={
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=timeout,
    )
    if resp.status_code == 429:
        retry_after = int(resp.json().get("parameters", {}).get("retry_after", 5))
        time.sleep(retry_after)
        resp = session.post(
            url,
            json={
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=timeout,
        )
    resp.raise_for_status()


def main() -> None:
    token = env("TELEGRAM_BOT_TOKEN", required=True)
    chat_id = env("TELEGRAM_CHAT_ID", required=True)
    login_url = env("PANEL_LOGIN_URL", required=True)
    cdr_url = env("PANEL_CDR_URL", required=True)
    email = env("PANEL_EMAIL", required=True)
    password = env("PANEL_PASSWORD", required=True)

    email_field = env("LOGIN_EMAIL_FIELD", "email")
    password_field = env("LOGIN_PASSWORD_FIELD", "password")
    csrf_field = env("LOGIN_CSRF_FIELD", "_token")
    table_selector = env("CDR_TABLE_SELECTOR", "table")
    account_label = env("ACCOUNT_LABEL", email)
    interval = max(10, int(env("POLL_INTERVAL_SECONDS", "20")))
    timeout = max(5, int(env("REQUEST_TIMEOUT_SECONDS", "20")))
    state_path = Path(env("STATE_FILE_PATH", "/tmp/seen_cdr.json"))

    seen = load_seen(state_path)
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
        }
    )

    logged_in = False
    logger.info("Starting session CDR bot for %s", account_label)

    while RUNNING:
        try:
            if not logged_in:
                login_panel(
                    session,
                    login_url,
                    email,
                    password,
                    email_field,
                    password_field,
                    csrf_field,
                    timeout,
                )
                logged_in = True

            rows = fetch_cdr_rows(session, cdr_url, table_selector, timeout)
            # সেশন এক্সপায়ার হয়ে লগইন পেজ ফিরে এলে পরের চক্রে আবার লগইন চেষ্টা
            if not rows:
                logged_in = False

            sent = False
            for cells in rows:
                row_hash = hashlib.sha256("|".join(cells).encode("utf-8")).hexdigest()[:16]
                if row_hash in seen:
                    continue
                send_telegram(session, token, chat_id, format_row(cells, account_label), timeout)
                seen.add(row_hash)
                sent = True
                time.sleep(0.3)

            if sent:
                save_seen(state_path, seen)

        except Exception as exc:
            logger.error("Cycle error: %s", exc)
            logged_in = False

        slept = 0.0
        while RUNNING and slept < interval:
            step = min(1.0, interval - slept)
            time.sleep(step)
            slept += step

    session.close()


if __name__ == "__main__":
    main()
