# Support agent with human approval

A [Codiedev](https://codiedev.com) agent that drafts a reply to every new support
ticket and waits for a person to approve it. Nothing reaches the customer until
someone clicks Send.

For each ticket it:

1. reads the ticket, the customer's past tickets, and the matching pages in `docs/`
2. masks card and phone numbers before anything reaches a model
3. labels the ticket (priority, category, tags) right away; these are internal only
4. asks a person in Codiedev: the draft is in an editable box, so they can fix it and Send, or Reject
5. posts the approved reply to the help desk and leaves an internal note saying who approved it

A run costs about $0.0002 in model calls on the default model.

Walkthrough: https://codiedev.com/templates/support-agent

## Try it in five minutes

It ships with a fake help desk, so you need nothing but a Codiedev account.

```bash
npm i -g codiedev@latest
git clone https://github.com/Signal-and-Code/support-agent-template my-support-agent
cd my-support-agent
cp .env.example .env
codiedev agents run --local --input-file samples/refund.json   # on your machine
codiedev agents deploy                                          # to the cloud
codiedev agents run support-agent --input-file samples/refund.json
codiedev agents approvals                                       # the draft waiting for you
```

## Make it yours

| Change | Where |
|---|---|
| Your product name and sign-off | `PRODUCT_NAME`, `SIGNATURE` secrets |
| Your help center | Replace `docs/` with your articles, one Markdown file each |
| Your help desk | `HELPDESK=zendesk` or `intercom` (see below), or copy a class in `helpdesk.py` |
| Let easy tickets go out on their own | `AUTO_SEND_CATEGORIES=how-to` (only when the model is highly confident) |
| Tell the team in Slack | `SLACK_WEBHOOK_URL` (an incoming webhook) posts each approval link |
| Who can approve | `approvers=[...]` or `teams=[...]` in the `request_approval` call |
| The model | `MODEL` secret; `codiedev agents models` lists what your company allows |

Set secrets with `codiedev agents secrets support-agent set KEY=value`. Never put
them in code.

### Zendesk

1. `codiedev agents secrets support-agent set HELPDESK=zendesk ZENDESK_SUBDOMAIN=… ZENDESK_EMAIL=… ZENDESK_API_TOKEN=…`
2. `codiedev agents secrets support-agent set SHARED_SECRET=$(openssl rand -hex 16)`
3. `codiedev agents webhook support-agent` prints the URL. In Zendesk, add a webhook
   with that URL (POST, JSON) and a header `X-Shared-Secret` with the same value,
   then a trigger on "Ticket is Created" that notifies it with this body:

```json
{"ticket": {"id": "{{ticket.id}}", "subject": "{{ticket.title}}", "body": "{{ticket.description}}", "customer": "{{ticket.requester.email}}"}}
```

### Intercom

1. `codiedev agents secrets support-agent set HELPDESK=intercom INTERCOM_TOKEN=… INTERCOM_ADMIN_ID=…`
2. `codiedev agents webhook support-agent` prints the URL. In your Intercom app's
   webhooks, subscribe it to `conversation.user.created`.

Intercom signs webhooks with your app's client secret (`X-Hub-Signature`) rather
than a shared header. Check it with `agents.request()` in `check_sender()` before
going live.

The Zendesk and Intercom adapters follow those products' public APIs. We tested
the agent end to end on the fake help desk, so try a test ticket before you point
real traffic at it.

## Files

| File | What it does |
|---|---|
| `agent.py` | The flow: triage, draft, ask, then post what the person chose |
| `helpdesk.py` | Fake, Zendesk and Intercom adapters behind one interface |
| `knowledge.py` | Finds the matching sections of `docs/` (keyword search, no vector database) |
| `docs/` | Sample help center for a made-up product, Northwind Invoicing |
| `fake_helpdesk/` | Sample customers with past tickets, and a script that sends a ticket to your webhook |
| `samples/` | Test tickets: a refund, a how-to, and one the docs can't answer |
| `AGENTS.md` | The Codiedev agent reference, for your coding agent |

## A note on customer data

Ticket text is sent to a model, so it shows up in the agent's traces in Codiedev.
`redact()` in `agent.py` masks card and phone numbers first. Add anything else
your customers send that shouldn't be stored (account numbers, addresses).
