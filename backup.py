import os
import re
import time
import logging
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
import schedule

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("backup.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
]

TOKEN_FILE = "token.json"
CREDENTIALS_FILE = os.getenv("CREDENTIALS_FILE", "credentials.json")


def get_services():
    creds = None

    if Path(TOKEN_FILE).exists():
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as f:
            f.write(creds.to_json())

    drive = build("drive", "v3", credentials=creds)
    sheets = build("sheets", "v4", credentials=creds)
    return drive, sheets


def extract_id(url: str) -> str | None:
    """Extract file or folder ID from any Google Drive/Sheets URL."""
    for pattern in [
        r"/spreadsheets/d/([a-zA-Z0-9-_]+)",
        r"/drive(?:/u/\d+)?/folders/([a-zA-Z0-9-_]+)",
        r"/file/d/([a-zA-Z0-9-_]+)",
        r"[?&]id=([a-zA-Z0-9-_]+)",
    ]:
        m = re.search(pattern, url)
        if m:
            return m.group(1)
    return None


def get_file_name(drive, file_id: str) -> str:
    return drive.files().get(fileId=file_id, fields="name").execute()["name"]


def read_master_sheet(sheets, spreadsheet_id: str) -> list[tuple[str, str]]:
    """Return list of (folder_url, sheet_url) from master sheet (skips header)."""
    result = (
        sheets.spreadsheets()
        .values()
        .get(spreadsheetId=spreadsheet_id, range="A2:B10000")
        .execute()
    )
    rows = result.get("values", [])
    entries = []
    for row in rows:
        if len(row) >= 2 and row[0].strip() and row[1].strip():
            entries.append((row[0].strip(), row[1].strip()))
    return entries


def run_backup():
    logger.info("=== Backup run started ===")

    master_sheet_id = os.getenv("MASTER_SHEET_ID")
    if not master_sheet_id:
        logger.error("MASTER_SHEET_ID not set in .env")
        return

    try:
        drive, sheets = get_services()
    except Exception as exc:
        logger.error("Failed to authenticate: %s", exc)
        return

    try:
        entries = read_master_sheet(sheets, master_sheet_id)
    except Exception as exc:
        logger.error("Failed to read master sheet: %s", exc)
        return

    if not entries:
        logger.warning("Master sheet is empty — nothing to back up")
        return

    logger.info("Found %d sheet(s) to back up", len(entries))
    today = datetime.now().strftime("%d.%m.%Y")
    success = 0

    for folder_url, sheet_url in entries:
        try:
            folder_id = extract_id(folder_url)
            if not folder_id:
                logger.warning("Cannot extract folder ID from: %s", folder_url)
                continue

            file_id = extract_id(sheet_url)
            if not file_id:
                logger.warning("Cannot extract file ID from: %s", sheet_url)
                continue

            original_name = get_file_name(drive, file_id)
            backup_name = f"{today} - {original_name}"

            copied = drive.files().copy(
                fileId=file_id,
                body={"name": backup_name, "parents": [folder_id]},
            ).execute()

            logger.info(
                "OK  '%s' → '%s' (id: %s)",
                original_name,
                backup_name,
                copied["id"],
            )
            success += 1

        except Exception as exc:
            logger.error("FAIL  %s — %s", sheet_url, exc)

    logger.info("=== Done: %d/%d succeeded ===", success, len(entries))


if __name__ == "__main__":
    run_backup()

    # ── Schedule ─────────────────────────────────────────────
    # Every Friday at 21:00 Kyiv time (UTC+3 / UTC+2 DST)
    schedule.every().friday.at("21:00").do(run_backup)
    # ─────────────────────────────────────────────────────────

    logger.info("Scheduler running. Press Ctrl+C to stop.")
    while True:
        schedule.run_pending()
        time.sleep(1)
