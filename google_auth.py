"""Google OAuth for Gmail send (same setup as the Market Analysis project).

    .venv/bin/python google_auth.py     # re-authorize: opens a browser, writes token.json

Requires credentials.json (OAuth "Desktop app" client) next to this file.
The consent screen must be "In production": Testing-mode refresh tokens expire after 7 days.
"""
import logging
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/drive.file",
]
CREDS = ROOT / "credentials.json"
TOKEN = ROOT / "token.json"
L = logging.getLogger("google_auth")


def get_credentials(interactive=False):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = None
    if TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            TOKEN.write_text(creds.to_json())
            return creds
        except Exception as e:
            L.warning("token refresh failed (%s); re-auth needed", e)
    if not interactive:
        raise RuntimeError("No valid token.json. Run: .venv/bin/python google_auth.py")
    if not CREDS.exists():
        raise FileNotFoundError(f"Missing {CREDS}")
    from google_auth_oauthlib.flow import InstalledAppFlow
    flow = InstalledAppFlow.from_client_secrets_file(str(CREDS), SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    TOKEN.write_text(creds.to_json())
    return creds


def service(name, version):
    from googleapiclient.discovery import build
    return build(name, version, credentials=get_credentials(), cache_discovery=False)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    get_credentials(interactive=True)
    L.info("token.json written to %s", TOKEN)
