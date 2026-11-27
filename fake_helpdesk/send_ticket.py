"""Plays the part of a help desk: POSTs a sample ticket to your agent's webhook.

  python fake_helpdesk/send_ticket.py <webhook-url> samples/refund.json

Set SHARED_SECRET in your environment to send it as X-Shared-Secret.
"""

import os
import sys
import urllib.request

url, path = sys.argv[1], sys.argv[2]
headers = {"Content-Type": "application/json"}
if os.environ.get("SHARED_SECRET"):
    headers["X-Shared-Secret"] = os.environ["SHARED_SECRET"]
with urllib.request.urlopen(urllib.request.Request(url, data=open(path, "rb").read(), headers=headers, method="POST"), timeout=30) as res:
    print(res.status, res.read().decode()[:500])
