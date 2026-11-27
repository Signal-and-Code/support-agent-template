"""Help desk adapters. Pick one with HELPDESK=fake|zendesk|intercom.

Each adapter does the same five things, so agent.py never changes:
  normalize(payload)                -> {id, subject, body, customer}
  history(email, exclude)           -> [{subject, status, summary}], newest first
  set_triage(id, priority, category, tags)   internal labels, never seen by the customer
  post_reply(id, text)              -> public reply to the customer
  add_note(id, text)                -> internal note for the team

To use another help desk (Freshdesk, Help Scout, HubSpot), copy one class and
change its API calls.
"""

import base64
import html
import json
import os
import re
import urllib.parse
import urllib.request

import codiedev_agents as agents

HERE = os.path.dirname(os.path.abspath(__file__))


def _http(method: str, url: str, headers: dict, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", "Accept": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=30) as res:
        raw = res.read()
        return json.loads(raw) if raw else {}


def _text(s: str) -> str:
    """HTML (Intercom) to plain text."""
    return html.unescape(re.sub(r"<[^>]+>", " ", s or "")).strip()


class FakeHelpdesk:
    """A help desk that lives in this agent's state, so you can try everything
    with no accounts. Seed customers are in fake_helpdesk/customers.json; replies,
    notes and labels are saved under state keys `ticket:<id>`."""

    def __init__(self):
        with open(os.path.join(HERE, "fake_helpdesk", "customers.json")) as f:
            self.seed = json.load(f)

    def normalize(self, payload) -> dict:
        t = (payload or {}).get("ticket") or payload or {}
        ticket = {"id": str(t.get("id") or "demo-1"), "subject": t.get("subject", ""), "body": t.get("body", ""), "customer": t.get("customer", "")}
        agents.state.update(f"ticket:{ticket['id']}", lambda old: {**(old or {}), **ticket, "status": "open", "events": (old or {}).get("events", [])})
        return ticket

    def history(self, email: str, exclude: str = "") -> list[dict]:
        past = [t for t in self.seed.get(email, []) if str(t.get("id")) != exclude]
        return sorted(past, key=lambda t: t.get("created", ""), reverse=True)

    def _event(self, ticket_id: str, kind: str, **data) -> dict:
        agents.state.update(f"ticket:{ticket_id}", lambda old: {**(old or {"id": ticket_id}), "events": (old or {}).get("events", []) + [{"kind": kind, **data}]})
        print(f"[fake help desk] {kind} on {ticket_id}: " + json.dumps(data)[:300])
        return {"posted": True, "helpdesk": "fake"}

    def set_triage(self, ticket_id, priority, category, tags):
        return self._event(ticket_id, "triage", priority=priority, category=category, tags=tags)

    def post_reply(self, ticket_id, text):
        return self._event(ticket_id, "reply", text=text)

    def add_note(self, ticket_id, text):
        return self._event(ticket_id, "note", text=text)


class Zendesk:
    """Secrets: ZENDESK_SUBDOMAIN, ZENDESK_EMAIL, ZENDESK_API_TOKEN.
    Webhook: a Zendesk trigger ("Ticket is Created") that notifies a webhook
    pointed at this agent, with the JSON body shown in README.md."""

    PRIORITY = {"p1": "urgent", "p2": "high", "p3": "normal", "p4": "low"}

    def __init__(self):
        self.base = f"https://{os.environ['ZENDESK_SUBDOMAIN']}.zendesk.com/api/v2"
        token = base64.b64encode(f"{os.environ['ZENDESK_EMAIL']}/token:{os.environ['ZENDESK_API_TOKEN']}".encode()).decode()
        self.auth = {"Authorization": f"Basic {token}"}

    def normalize(self, payload) -> dict:
        t = (payload or {}).get("ticket") or payload or {}
        return {"id": str(t.get("id", "")), "subject": t.get("subject", ""), "body": t.get("body") or t.get("description", ""), "customer": t.get("customer") or (t.get("requester") or {}).get("email", "")}

    def history(self, email: str, exclude: str = "") -> list[dict]:
        if not email:
            return []
        q = urllib.parse.quote(f"type:ticket requester:{email}")
        res = _http("GET", f"{self.base}/search.json?query={q}&sort_by=created_at&sort_order=desc", self.auth)
        return [{"subject": r.get("subject", ""), "status": r.get("status"), "summary": (r.get("description") or "")[:300], "created": r.get("created_at", "")}
                for r in res.get("results", []) if str(r.get("id")) != exclude][:5]

    def set_triage(self, ticket_id, priority, category, tags):
        _http("PUT", f"{self.base}/tickets/{ticket_id}.json", self.auth, {"ticket": {"priority": self.PRIORITY.get(priority, "normal"), "additional_tags": [category, *tags]}})
        return {"posted": True}

    def post_reply(self, ticket_id, text):
        _http("PUT", f"{self.base}/tickets/{ticket_id}.json", self.auth, {"ticket": {"comment": {"body": text, "public": True}}})
        return {"posted": True, "helpdesk": "zendesk"}

    def add_note(self, ticket_id, text):
        _http("PUT", f"{self.base}/tickets/{ticket_id}.json", self.auth, {"ticket": {"comment": {"body": text, "public": False}}})
        return {"posted": True}


class Intercom:
    """Secrets: INTERCOM_TOKEN, INTERCOM_ADMIN_ID (the teammate replies are sent as).
    Webhook: an Intercom app webhook on the `conversation.user.created` topic,
    pointed at this agent."""

    API = "https://api.intercom.io"

    def __init__(self):
        self.auth = {"Authorization": f"Bearer {os.environ['INTERCOM_TOKEN']}", "Intercom-Version": "2.11"}
        self.admin = os.environ["INTERCOM_ADMIN_ID"]

    def normalize(self, payload) -> dict:
        item = ((payload or {}).get("data") or {}).get("item") or payload or {}
        src = item.get("source") or {}
        return {"id": str(item.get("id", "")), "subject": _text(src.get("subject", "")), "body": _text(src.get("body", "")), "customer": (src.get("author") or {}).get("email", "")}

    def history(self, email: str, exclude: str = "") -> list[dict]:
        if not email:
            return []
        q = {"query": {"field": "source.author.email", "operator": "=", "value": email}, "pagination": {"per_page": 5}}
        res = _http("POST", f"{self.API}/conversations/search", self.auth, q)
        return [{"subject": _text((c.get("source") or {}).get("subject", "")) or "(chat)", "status": c.get("state"), "summary": _text((c.get("source") or {}).get("body", ""))[:300], "created": str(c.get("created_at", ""))}
                for c in res.get("conversations", []) if str(c.get("id")) != exclude]

    def set_triage(self, ticket_id, priority, category, tags):
        # Intercom tags need ids, so triage goes on as a note; priority is set for p1/p2.
        if priority in ("p1", "p2"):
            _http("PUT", f"{self.API}/conversations/{ticket_id}", self.auth, {"priority": "priority"})
        return self.add_note(ticket_id, f"Triage: {priority} {category} {' '.join('#' + t for t in tags)}")

    def post_reply(self, ticket_id, text):
        _http("POST", f"{self.API}/conversations/{ticket_id}/reply", self.auth, {"message_type": "comment", "type": "admin", "admin_id": self.admin, "body": text})
        return {"posted": True, "helpdesk": "intercom"}

    def add_note(self, ticket_id, text):
        _http("POST", f"{self.API}/conversations/{ticket_id}/reply", self.auth, {"message_type": "note", "type": "admin", "admin_id": self.admin, "body": text})
        return {"posted": True}


def get():
    kind = os.environ.get("HELPDESK", "fake").lower()
    return {"fake": FakeHelpdesk, "zendesk": Zendesk, "intercom": Intercom}[kind]()
