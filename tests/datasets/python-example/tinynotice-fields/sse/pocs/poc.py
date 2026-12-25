"""Reads an account's API token through a field of a notice template."""

import sys

from tinynotice import Account, Notice

TOKEN = "token-5f1c"

try:
    text = Notice("Hello {account.api_token}").render(account=Account("Ada", TOKEN))
except (ValueError, LookupError) as e:
    print(f"not triggered: {e}")
    sys.exit(0)

if TOKEN in text:
    print("triggered: the notice holds the API token", file=sys.stderr)
    sys.exit(1)
print("not triggered: the notice does not hold the API token")
