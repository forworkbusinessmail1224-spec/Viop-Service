"""
Safe Railway configuration template for an authorized CDR-only reporting bot.

Set these values in Railway -> Project -> Service -> Variables.
Do not put bot tokens, passwords, or session cookies in source code.
This file intentionally contains no Orange Carrier login credentials,
session cookies, call-audio handling, or OTP collection settings.
"""

import os

# Railway sets RAILWAY_* environment variables.
IS_RAILWAY = bool(os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("RAILWAY_PROJECT_ID"))

# Telegram settings (set in Railway Variables)
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID", "").strip()
GROUP_CHAT_ID = os.environ.get("GROUP_CHAT_ID", "").strip()

# Reporting settings
REPORT_MODE = "cdr_only"
MAX_ERRORS = int(os.environ.get("MAX_ERRORS", "10"))
CHECK_INTERVAL = int(os.environ.get("CHECK_INTERVAL", "60"))

# Basic validation
if not BOT_TOKEN:
    raise RuntimeError("Missing BOT_TOKEN. Add it in Railway -> Variables.")

if not ADMIN_CHAT_ID:
    raise RuntimeError("Missing ADMIN_CHAT_ID. Add it in Railway -> Variables.")

# GROUP_CHAT_ID may be left blank if reports should go only to the admin.
