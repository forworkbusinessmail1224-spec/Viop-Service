import json
import logging
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Set

import requests

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("cdr_monitor")

RUNNING = True


def _handle_stop(signum: int, _frame: Any) -> None:
    global RUNNING
    logger.info("Received signal %s, shutting down gracefully...", signum)
    RUNNING = False


signal.signal(signal.SIGTERM, _handle_stop)
signal.signal(signal.SIGINT, _handle_stop)


def get_env(name: str, default: str | None = None, required: bool = False) -> str:
    value = os.environ.get(name, default)
    if required and (value is None or not value.strip()):
        raise RuntimeError(f"Missing required environment variable: {name}")
    return (value or "").strip()


def load_seen_ids(state_path: Path) -> Set[str]:
    if not state_path.exists():
        return set()
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {str(x) for x in data}
    except Exception as exc:
        logger.warning("Could not read state file %s: %s", state_path, exc)
    return set()


def save_seen_ids(state_path: Path, seen_ids: Set[str], max_items: int = 5000) -> None:
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        trimmed = list(seen_ids)[-max_items:]
        state_path.write_text(json.dumps(trimmed), encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not write state file %s: %s", state_path, exc)


def fetch_records(session: requests.Session, url: str, api_key: str, timeout: int) -> List[Dict[str, Any]]:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    resp = session.get(url, headers=headers, timeout=timeout)
    resp.raise_for_status()
    payload = resp.json()

    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        for key in ("data", "records", "cdr", "results"):
            if isinstance(payload.get(key), list):
                return [r for r in payload[key] if isinstance(r, dict)]
    return []


def format_message(record: Dict[str, Any], account_label: str) -> str:
    cdr_id = record.get("id") or record.get("uuid") or "N/A"
    cli = record.get("cli") or record.get("from") or record.get("caller") or "N/A"
    dest = record.get("to") or record.get("destination") or record.get("callee") or "N/A"
    duration = record.get("duration", "0s")
    call_type = record.get("type") or record.get("status") or "Voice"
    timestamp = record.get("time") or record.get("timestamp") or record.get("start_time") or "N/A"

    lines = [
        "📞 <b>New CDR Alert</b>",
        f"• <b>Account:</b> {account_label}",
        f"• <b>ID:</b> <code>{cdr_id}</code>",
        f"• <b>CLI:</b> <code>{cli}</code>",
        f"• <b>To:</b> <code>{dest}</code>",
        f"• <b>Type:</b> {call_type}",
        f"• <b>Duration:</b> {duration}",
        f"• <b>Time:</b> <code>{timestamp}</code>",
    ]
    return "\n".join(lines)


def send_telegram(session: requests.Session, token: str, chat_id: str, text: str, timeout: int) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    resp = session.post(url, json=payload, timeout=timeout)
    if resp.status_code == 429:
        retry_after = 5
        try:
            retry_after = int(resp.json().get("parameters", {}).get("retry_after", 5))
        except Exception:
            pass
        logger.warning("Telegram rate limit hit; sleeping %ss", retry_after)
        time.sleep(retry_after)
        resp = session.post(url, json=payload, timeout=timeout)
    resp.raise_for_status()


def main() -> None:
    token = get_env("TELEGRAM_BOT_TOKEN", required=True)
    chat_id = get_env("TELEGRAM_CHAT_ID", required=True)
    cdr_url = get_env("PANEL_CDR_URL", required=True)
    api_key = get_env("PANEL_API_KEY", default="")
    account_label = get_env("ACCOUNT_LABEL", default="Orange-Panel")
    poll_interval = max(5, int(get_env("POLL_INTERVAL_SECONDS", default="15")))
    timeout = max(5, int(get_env("REQUEST_TIMEOUT_SECONDS", default="15")))
    state_path = Path(get_env("STATE_FILE_PATH", default="/tmp/seen_cdr_ids.json"))

    seen_ids = load_seen_ids(state_path)
    session = requests.Session()

    logger.info("CDR monitor started (account=%s, interval=%ss, state=%s)", account_label, poll_interval, state_path)

    while RUNNING:
        try:
            records = fetch_records(session, cdr_url, api_key, timeout)
            sent_any = False

            for rec in records:
                rec_id = str(
                    rec.get("id")
                    or rec.get("uuid")
                    or f"{rec.get('cli','')}_{rec.get('to','')}_{rec.get('time','')}"
                )
                if not rec_id or rec_id in seen_ids:
                    continue

                send_telegram(session, token, chat_id, format_message(rec, account_label), timeout)
                seen_ids.add(rec_id)
                sent_any = True
                time.sleep(0.25)

            if sent_any:
                save_seen_ids(state_path, seen_ids)

        except Exception as exc:
            logger.error("Poll cycle failed: %s", exc)

        # Graceful sleep
        slept = 0.0
        while RUNNING and slept < poll_interval:
            step = min(1.0, poll_interval - slept)
            time.sleep(step)
            slept += step

    session.close()
    logger.info("CDR monitor stopped.")


if __name__ == "__main__":
    main()