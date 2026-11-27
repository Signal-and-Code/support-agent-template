"""support-agent: drafts a reply to every new support ticket and waits for a
person to approve it before anything reaches the customer.

Started by your help desk's webhook (or `codiedev agents run support-agent --input-file samples/refund.json`):
  1. read the ticket, the customer's past tickets, and the matching docs in docs/
  2. mask card and phone numbers, then have a model triage it and draft a reply
  3. label the ticket right away (internal only), then ask a person to send
     the draft (edited in place if they like) or reject it
  4. the person's decision starts a new run that posts the reply

Swap the help desk with HELPDESK=fake|zendesk|intercom (see helpdesk.py).
"""

import hmac
import json
import os
import re
import urllib.request
from datetime import date

import codiedev_agents as agents

import helpdesk
import knowledge

MODEL = os.environ.get("MODEL") or os.environ.get("CODIEDEV_MODEL") or "z-ai/glm-5.3-flash"
# Categories the agent may answer without a person, e.g. "how-to". Empty = a person approves every reply.
AUTO_SEND = {c.strip() for c in os.environ.get("AUTO_SEND_CATEGORIES", "").split(",") if c.strip()}

TRIAGE_PROMPT = """You are a support agent for {product}. Triage the ticket and draft a reply.

Use only the docs and the customer's history below. If the docs don't answer the
question, say a teammate will follow up; never invent policies, prices, or dates.
Sign off as "{signature}".

Reply with JSON only:
{{
  "priority": "p1" | "p2" | "p3" | "p4",   // p1 = outage or data loss, p4 = question
  "category": "billing" | "bug" | "how-to" | "account" | "other",
  "tags": ["<short-tag>", ...],            // up to 3, lowercase-with-dashes
  "summary": "<one sentence for the team>",
  "reply": "<the reply to the customer, plain text>",
  "cited_docs": ["<doc title you relied on>", ...],
  "confidence": "high" | "medium" | "low",
  "watch_out": "<anything the approver should double-check, or empty>"
}}"""

CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
PHONE = re.compile(r"(?<!\w)\+?\(?\d[\d ().-]{8,}\d(?!\w)")


def redact(text: str) -> str:
    """Masks card and phone numbers before the text reaches a model (and its trace)."""
    text = CARD.sub(lambda m: "[card ending " + re.sub(r"\D", "", m.group())[-4:] + "]", text)
    return PHONE.sub("[phone]", text)


def ask_json(system: str, user: str) -> dict:
    res = agents.openai().chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        response_format={"type": "json_object"},
    )
    text = res.choices[0].message.content or "{}"
    return json.loads(text[text.find("{") : text.rfind("}") + 1])


def check_sender() -> None:
    """Webhook runs: when SHARED_SECRET is set, the sender must send it as X-Shared-Secret."""
    req, secret = agents.request(), os.environ.get("SHARED_SECRET")
    if req and secret:
        sent = {k.lower(): v for k, v in req["headers"].items()}.get("x-shared-secret", "")
        if not hmac.compare_digest(sent, secret):
            # Answer 401 and end the run as done, so a stranger's request isn't retried.
            print("Rejected: missing or wrong X-Shared-Secret header")
            agents.respond({"error": "unauthorized"}, status=401)
            agents.output({"rejected": "bad shared secret"})
            raise SystemExit(0)


def tell_slack(text: str) -> None:
    """Optional: posts the approval link to a Slack channel (an incoming webhook URL)."""
    url = os.environ.get("SLACK_WEBHOOK_URL")
    if not url:
        return
    body = json.dumps({"text": text}).encode()
    urllib.request.urlopen(urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}), timeout=15)


def approval_details(ticket: dict, triage: dict, docs: list[dict], history: list[dict]) -> str:
    """What the approver sees, in the shape Codiedev's Approvals tab renders as a card."""
    quote = ticket["body"] if len(ticket["body"]) < 600 else ticket["body"][:600] + "…"
    summary = f"{ticket['customer'] or 'A customer'} wrote: “{quote}”"
    if triage.get("watch_out"):
        summary += f"\n\nCheck before sending: {triage['watch_out']}"
    changes = [
        {"label": "Priority", "to": triage.get("priority", "p3"), "kind": "label"},
        {"label": "Category", "to": triage.get("category", "other"), "kind": "label", "why": triage.get("summary", "")},
        {"label": "Confidence", "to": triage.get("confidence", "?"), "kind": "label"},
    ]
    if docs:
        changes.append({"label": "Docs used", "to": ", ".join(d["title"] for d in docs), "kind": "context"})
    if history:
        changes.append({"label": "Past tickets", "to": f"{len(history)}, latest: {history[0]['subject']}", "kind": "context"})
    return json.dumps({
        "summary": summary,
        "changes": changes,
        "ifApproved": "Posts the reply in the box below to the customer (edit it first if you like) and leaves an internal note saying who approved it.",
        "ifDenied": "Sends nothing. Leaves an internal note so a teammate replies instead.",
    })


desk = helpdesk.get()
task = agents.input() or {}

# --- A person decided: post what they chose. ---------------------------------
if "approval" in task:
    decision, ctx = task["approval"], task["context"]
    choice, ticket_id = decision["decision"], ctx["ticket"]["id"]
    who = decision.get("decidedBy") or "someone"
    # The approver can edit the draft in the "reply" box before sending.
    edited = ((decision.get("values") or {}).get("reply") or "").strip()
    reply = (edited or ctx["reply"]) if choice == "send" else None
    if reply:
        result = agents.step("post-reply", lambda: desk.post_reply(ticket_id, reply))
        changed = " with edits" if edited and edited != ctx["reply"].strip() else ""
        agents.step("note", lambda: desk.add_note(ticket_id, f"Reply approved by {who}{changed}."))
    else:
        result = {"posted": False}
        why = f": {decision['comment']}" if decision.get("comment") else ""
        verdict = {"reject": "rejected", "expired": "not reviewed in time"}.get(choice, choice)
        agents.step("note", lambda: desk.add_note(ticket_id, f"Draft {verdict} by {who}{why}. A teammate should reply."))
    print(f"{ticket_id}: {choice} by {who}")
    agents.output({"ticket": ticket_id, "decision": choice, **result})
    raise SystemExit(0)

# --- A new ticket: triage, draft, ask. ---------------------------------------
check_sender()
ticket = desk.normalize(task)
ticket["body"] = redact(ticket["body"])
ticket["subject"] = redact(ticket["subject"])

history = desk.history(ticket["customer"], exclude=ticket["id"])
docs = knowledge.search(f"{ticket['subject']}\n{ticket['body']}")
context = {
    "today": date.today().isoformat(),
    "ticket": ticket,
    "customer_history": [{"subject": h["subject"], "status": h.get("status"), "summary": redact(h.get("summary", ""))} for h in history[:5]],
    "docs": [{"title": d["title"], "text": d["text"]} for d in docs],
}
system = TRIAGE_PROMPT.format(
    product=os.environ.get("PRODUCT_NAME", "Northwind Invoicing"),
    signature=os.environ.get("SIGNATURE", "The Northwind support team"),
)
triage = ask_json(system, json.dumps(context))
print(f"{ticket['id']}: {triage.get('priority')} {triage.get('category')} · {triage.get('summary')}")

# Labels are internal, so they go on now; the customer sees nothing yet.
agents.step("triage", lambda: desk.set_triage(ticket["id"], triage.get("priority", "p3"), triage.get("category", "other"), triage.get("tags", [])))

if triage.get("category") in AUTO_SEND and triage.get("confidence") == "high":
    result = agents.step("post-reply", lambda: desk.post_reply(ticket["id"], triage["reply"]))
    agents.output({"ticket": ticket["id"], "triage": triage, "autoSent": True, **result})
    raise SystemExit(0)

approval = agents.step("ask", lambda: agents.request_approval(
    f"Send this reply to {ticket['customer'] or 'ticket ' + ticket['id']}? ({triage.get('priority')}, {triage.get('category')})",
    details=approval_details(ticket, triage, docs, history),
    options=["send", "reject"],
    fields=[{"name": "reply", "type": "textarea", "label": "Reply to the customer", "default": triage["reply"], "required": True}],
    context={"ticket": ticket, "reply": triage["reply"]},
))
print(f"Waiting for a person: {approval.get('url')}")
agents.step("slack", lambda: tell_slack(f"New {triage.get('priority')} {triage.get('category')} ticket: {triage.get('summary')}\nReview the draft: {approval.get('url')}") or True)
agents.output({"ticket": ticket["id"], "triage": triage, "waitingForApproval": approval.get("url")})
