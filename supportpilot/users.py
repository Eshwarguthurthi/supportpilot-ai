"""Create accounts:  python -m supportpilot.users --email a@b.com --name "Priya" --role staff"""

import argparse
import getpass
import sqlite3
import sys

from .auth import ROLES, add_user
from .config import Settings
from .store import Store


def main() -> None:
    p = argparse.ArgumentParser(description="Create a SupportPilot account. Asks for the password.")
    p.add_argument("--email", required=True)
    p.add_argument("--name", required=True)
    p.add_argument("--role", required=True, choices=ROLES)
    p.add_argument("--customer-id", help="Required for the customer role")
    args = p.parse_args()
    settings = Settings()
    store = Store(settings.db_path)
    store.init(demo_data=settings.demo_data)
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Repeat password: "):
        sys.exit("The passwords do not match.")
    try:
        with store.write() as conn:
            uid = add_user(conn, args.email, args.name, args.role, password, args.customer_id)
    except ValueError as e:
        sys.exit(str(e))
    except sqlite3.IntegrityError:
        sys.exit("That email is already in use, or the customer ID does not exist.")
    print(f"Created user {uid}.")


if __name__ == "__main__":
    main()
