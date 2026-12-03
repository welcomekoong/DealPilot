from __future__ import annotations

import argparse
import getpass

from sqlmodel import Session

from app.db import get_engine
from app.services.auth import create_admin_user
from app.services.seed import ensure_default_data


def main() -> None:
    parser = argparse.ArgumentParser(description="Bootstrap DealPilot 1-person admin account.")
    parser.add_argument("--login", required=True, help="Admin login ID")
    parser.add_argument(
        "--password",
        default=None,
        help="Admin password (min 8 chars). If omitted, prompts securely.",
    )
    args = parser.parse_args()
    password = args.password or getpass.getpass("Admin password (min 8 chars): ")

    with Session(get_engine()) as session:
        ensure_default_data(session)
        user = create_admin_user(session, login=args.login, password=password)
        print(f"Admin account ready: {user.login} (id={user.id})")


if __name__ == "__main__":
    main()
