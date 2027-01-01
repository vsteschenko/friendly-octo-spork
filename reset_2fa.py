"""For someone who lost both the phone and the recovery codes. Runs on the server, in the app's container.

    python reset_2fa.py

Make sure first that you are really talking to the owner of the account: after this the password alone is enough
to connect a new phone. Entries and the password stay. The owner gets an email.
"""
import sys

from app import app
from emails import send_two_factor_reset_email
from store import two_factor, users


def main():
    email = input("Email of the account: ").strip().lower()
    user = users.by_email(email)
    if not user or not two_factor.is_on(user["id"]):
        print("There is no such account, or it has no authenticator app. Nothing changed.")
        return 1
    print("This removes the authenticator app, the recovery codes and all known devices, and signs the person out everywhere.")
    print("Entries and the password stay. The person gets an email and connects a phone at the next login.")
    if input("Are you sure it is really the owner who is asking? Type yes: ").strip() != "yes":
        print("Nothing changed.")
        return 1
    two_factor.turn_off(user["id"])
    with app.app_context():
        send_two_factor_reset_email(email)
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
