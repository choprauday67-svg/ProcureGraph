# ProcureGraph

**Autonomous B2B Sourcing & Quote Orchestration.** Describe a bulk purchase in plain English. An AI agent finds real
vendors, emails RFQs from your Gmail, reads the quotes that come back in any format, and ranks them by true landed
cost. You approve every step that matters.

[![Live demo](https://img.shields.io/badge/Live_demo-procuregraph.onrender.com-FF7A2F?style=for-the-badge)](https://procuregraph.onrender.com)

![Tests](https://img.shields.io/badge/backend_tests-144_passing-2ea44f)
![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-Postgres_checkpoints-1C3C3C)
![React](https://img.shields.io/badge/React_18-TypeScript-3178C6?logo=react&logoColor=white)

## Try Live Demo — No Sign-In Required

**[Open procuregraph.onrender.com](https://procuregraph.onrender.com)** and click **Try Live Demo (No Sign-In)**.
You don't need a Google account, Gmail permissions or API keys.

You land in your own private workspace, with an RFQ for 500 laptops already waiting for your review:

1. **Compare the quotes** that arrived as a PDF, an Excel sheet and a plain email, ranked by landed cost.
2. **Click Simulate Vendor Reply** to receive up to five more replies, including revised prices and one from an
   unknown sender. Watch each one get matched, parsed, checked and re-ranked.
3. **Review the exceptions**: approve, edit or skip the drafted follow-ups for late or over-budget quotes.
4. **Click Reset demo** to start over.

The parsing, cost maths, checks and approvals are the real production code. Only the vendor emails and AI extractions
are pre-recorded, so the demo never sends mail or spends API credits ([details](#guest-demo-internals)).

> The demo runs on a free server that sleeps when idle. If nobody has visited for a while, the first page can take
> about a minute to load.

## How it works

1. **Parse** the request into a validated `RFQSpec` (Gemini structured output).
2. **Discover** real B2B vendors with live Tavily web search. There is no seeded vendor data.
3. **Pause for you** (checkpoint 1) to approve vendors and edit contact emails.
4. **Send** tailored RFQs through *your* Gmail account, tagged `[PG-XXXX]`, once per vendor.
5. **Listen** to Gmail for replies, download bodies and attachments, and raise live alerts.
6. **Read** any reply format into one `NormalizedQuote` schema.
7. **Evaluate** against budget, deadline and required fields. Exceptions pause for you (checkpoint 2) with a drafted follow-up.

## Architecture

```mermaid
flowchart TB
    buyer(["Buyer"]) <--> ui["React 18 + TypeScript UI"]
    ui <-->|"REST + live alerts (SSE)"| api["FastAPI backend"]
    api <-->|"AsyncPostgresSaver checkpoints,<br/>quotes, audit trail"| db[("Neon PostgreSQL")]
    api -->|"start / resume / retry"| intake

    subgraph graph1["LangGraph workflow: one durable thread per RFQ"]
        intake["Parse request"] --> discover["Discover and rank vendors"]
        discover --> gate1(["PAUSE: buyer approves vendors"])
        gate1 --> send["Draft and send RFQs"]
        send --> wait(["PAUSE: wait days for replies"])
        wait --> parse["Parse quotes"]
        parse --> evaluate["Evaluate and rank in Python"]
        evaluate -->|"replies outstanding"| wait
        evaluate -->|"exceptions"| gate2(["PAUSE: buyer reviews exceptions"])
        gate2 --> followup["Send approved follow-ups"]
        followup --> wait
        evaluate -->|"all quotes in"| done["Final comparison"]
    end

    discover <-->|"live web search"| tavily["Tavily"]
    intake & discover & send & parse <--> gemini["Google Gemini<br/>retries, then falls back to<br/>gemini-3.1-flash-lite"]
    send & followup -->|"approved emails"| gmail["Gmail API"]
    gmail -->|"new replies"| listener["Gmail polling listener<br/>every 30 s"]
    listener -->|"wakes the paused run"| wait

    classDef pause fill:#FFE8D6,stroke:#FF7A2F,color:#1a1a1a
    classDef external fill:#E8F0FE,stroke:#4A76C9,color:#1a1a1a
    class gate1,wait,gate2 pause
    class tavily,gemini,gmail,db external
```

Orange steps are durable pauses. The state lives in Postgres, so a run can wait days for an approval or a vendor reply
and continue from the same point after a restart. (The diagram leaves out a few early exits, such as a request that
needs clarification.)

## Key engineering highlights

### Stateful human-in-the-loop workflow and recovery

- **Survives restarts.** Every step is checkpointed with LangGraph's `AsyncPostgresSaver`. Runs cut off by a restart or
  deploy continue at startup, and a Postgres lease stops two processes from running the same request.
- **Two approval gates.** No RFQ or follow-up is sent until the buyer approves it, and approvals are written to an audit trail.
- **Retry that resumes.** AI steps try a main and a fallback model with growing waits. If an outage outlasts that, the
  request stops with a readable message, and **Retry** continues from the failed step, not from the beginning.
- **No duplicate emails.** A database constraint, `UNIQUE(rfq_id, vendor_id)`, is claimed *before* Gmail is called, so
  retries and restarts can't send the same RFQ twice.

### Multi-format quote ingestion and versioning

- **Reads what vendors actually send.** PDF (`pdfplumber`, with `pypdf` as backup), Excel (`openpyxl`), CSV (`pandas`),
  HTML tables (`BeautifulSoup`), Markdown tables, JSON and plain email text.
- **The AI reads; Python calculates.** Gemini only copies facts out of a reply. Tax/GST, freight, currency conversion,
  totals and ranking are deterministic `Decimal` maths. A cost the vendor didn't state is flagged, never guessed.
- **Clean revisions, even after closing.** A revised price becomes v2 of that vendor's quote, not a second row, and
  keeps any terms the vendor didn't change. This also works after the request has been closed.

### Security and guardrails

- **Budget privacy in three layers.** Intake keeps the target budget in one private field. The requirement text used for
  vendor ranking, RFQs and follow-ups leaves it out. AI-written RFQ intros are scanned and replaced with a template if they
  hint at a price limit. The budget is used only inside the app, to flag over-budget quotes.
- **Prompt-injection defence.** Vendor content is sanitized, fenced as untrusted data and read by a model with no tools.
  Code, not the model, decides what happens next. Numbers that don't appear in the reply, and text aimed at an AI, go to human review.
- **Tenant isolation.** Every request, quote and alert belongs to one user, and ownership is checked on each request
  route. Someone else's RFQ returns 404, as if it didn't exist. Gmail tokens are encrypted at rest.
- **Locked Sandbox Mode.** With `SANDBOX_ONLY=true` (the default, and on in the live deployment), every RFQ is routed to
  the signed-in user's own inbox. No real vendor can be emailed.

### Testing

**144 backend tests** cover every quote format, landed-cost maths, injection and budget-leak attempts, tenant isolation,
AI outages, crash recovery and duplicate sends. The database tests run the real graph against real Postgres.
See [Tests](#tests).

## Stack

| Layer | Tech |
|---|---|
| API | FastAPI, Pydantic v2, SQLAlchemy 2 (async) + asyncpg, Alembic |
| Agent | LangGraph + `langgraph-checkpoint-postgres` |
| LLM | Google Gemini (`langchain-google-genai`), with a fallback model |
| Search | Tavily |
| Email | Gmail API (OAuth 2.0: `gmail.send`, `gmail.readonly`, `gmail.modify`) |
| Parsing | pdfplumber, pypdf, openpyxl, pandas, BeautifulSoup |
| DB | PostgreSQL (Neon) |
| UI | React 18 + Vite + TypeScript + Tailwind v4, `motion`, lucide-react |
| Deploy | One Docker image (API serves the built frontend), Render blueprint, Singapore region |

### Project layout

```
backend/
  app/agent/        LangGraph graph, state, runner; nodes/ = intake, discovery, outreach, parser, evaluator
  app/api/          FastAPI routes: auth (sign-in/session), rfqs, alerts, demo; deps.py = current user + ownership
  app/demo/         guest demo: sample data, recorded replies, workspace create/reset/cleanup
  app/services/     Gmail, reply listener, vendor search, landed-cost maths, alerts
  app/db/           SQLAlchemy models and session
  alembic/          database migrations
  tests/            pytest suite
frontend/src/
  pages/            Landing (/), Onboarding (/start), Dashboard (/app)
  components/       workspace panels; components/ui = design primitives and the landing hero
  config/pricing.ts plans shown on the landing page
Dockerfile, render.yaml   production image and Render blueprint
```

---

## Local setup

You need Python 3.11, Node 22+ and a Postgres database (a free [Neon](https://neon.tech) project works).
The guest demo needs only `DATABASE_URL`, `ENCRYPTION_KEY` and `SESSION_SECRET`. Add the Gemini, Tavily and Google keys to run live RFQs.

**1. Backend** (Windows PowerShell)

```powershell
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy ..\.env.example .env   # then fill it in, see below
.venv\Scripts\alembic upgrade head
.venv\Scripts\python run.py
```

On macOS or Linux, use `.venv/bin/` instead of `.venv\Scripts\`, and `cp ../.env.example .env`.

**2. Frontend** (second terminal)

```powershell
cd frontend
npm install
npm run dev
```

**3. Open <http://localhost:5173>.** Try the demo, or click **Start free**, then **Continue with Google**, and describe
your first purchase. Use `localhost`, not `127.0.0.1`: the sign-in cookie is set for `localhost`.

> **Sandbox mode** (on by default): every RFQ is delivered to your own inbox instead of the real vendor, with
> the intended recipient noted in the body. Reply to those emails yourself, with tables, CSVs or PDFs attached,
> to exercise the full send → receive → parse pipeline without contacting real companies.
>
> `SANDBOX_ONLY=true` (the default in `.env.example` and `render.yaml`) locks sandbox mode on for every user:
> the server refuses live sending and only lets each user send to their own Gmail address. Set it to `false`
> only when you deliberately want to email real vendors.

### Environment variables

All settings live in `backend/.env` (template: [`.env.example`](.env.example)), which is never committed.

| Variable | What it does |
|---|---|
| `DATABASE_URL` | Postgres connection string (`sslmode=require` for Neon) |
| `ENCRYPTION_KEY` | Fernet key that encrypts Gmail tokens at rest. Changing it invalidates stored tokens |
| `SESSION_SECRET` | Signs the sign-in cookie. Required (long, random) when served over HTTPS |
| `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_FALLBACK_MODEL` | LLM access and model choice. The fallback is used when the main model is overloaded; choose a fast one |
| `TAVILY_API_KEY`, `MAX_VENDORS` | Vendor search and how many vendors to shortlist |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` | Google sign-in / Gmail OAuth client |
| `FRONTEND_URL` | Where users open the app; an `https://` value makes the cookie Secure |
| `FRONTEND_DIST` | Production only: built frontend folder served by the API (set by the Dockerfile) |
| `SANDBOX_ONLY`, `SANDBOX_ALLOWED_RECIPIENTS` | Live-send lock and extra test inboxes (keep the list empty on a shared server) |
| `FX_REFERENCE_CURRENCY`, `FX_RATES` | Rates for comparing currencies, e.g. `USD=83.2,EUR=90.5`. Empty: foreign-currency quotes are flagged and not ranked |
| `DEMO_ENABLED` | Guest demo on or off (default `true`) |
| `GMAIL_POLL_SECONDS` | How often each connected mailbox is checked for replies |

### Getting the keys

- **Gemini**: <https://aistudio.google.com/apikey> → `GEMINI_API_KEY`.
- **Tavily**: <https://app.tavily.com/> → `TAVILY_API_KEY`.
- **Database**: a Neon project (or any Postgres 14+) → `DATABASE_URL` with `sslmode=require`.
- **Encryption**:
  ```powershell
  backend\.venv\Scripts\python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```
  → `ENCRYPTION_KEY`. Also set `SESSION_SECRET` to any long random string.

### Google sign-in and Gmail setup

1. Go to <https://console.cloud.google.com/> and create (or select) a project, e.g. `procuregraph`.
2. **APIs & Services → Library** → search **Gmail API** → **Enable**.
3. **APIs & Services → OAuth consent screen** (Google Auth Platform → Branding / Audience / Data access):
   - User type: **External** (or Internal if you're on Google Workspace).
   - App name `ProcureGraph`, your support email, developer contact email.
   - **Data access → Add scopes**:
     - `https://www.googleapis.com/auth/gmail.send`
     - `https://www.googleapis.com/auth/gmail.readonly`
     - `https://www.googleapis.com/auth/gmail.modify`
   - **Audience → Test users**: add the Gmail address of every person who will sign in (up to 100). While the app is in *Testing*, only test users can authorize, and their Google access expires after 7 days, so they sign in again weekly. See [Known limitations](#known-limitations).
4. **APIs & Services → Credentials → Create credentials → OAuth client ID**:
   - Application type: **Web application**.
   - Authorized redirect URI: `http://localhost:8000/api/auth/gmail/callback` (add the production one when you [deploy](#deployment))
   - Copy the **Client ID** and **Client secret** into `backend/.env` (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`).

## Tests

```powershell
cd backend
.venv\Scripts\python -m pytest -q
```

Without a database this runs 110 tests and skips 34. To run all 144, give it a throwaway local Postgres. Those tests empty
its tables, so they refuse any host but localhost:

```powershell
docker run -d --name pg-test -e POSTGRES_PASSWORD=test -e POSTGRES_DB=procuregraph_test -p 127.0.0.1:55432:5432 postgres:17
```

```powershell
$env:TEST_DATABASE_URL = "postgresql://postgres:test@127.0.0.1:55432/procuregraph_test"; .venv\Scripts\python -m pytest -q
```

Type-check and build the frontend:

```powershell
cd frontend
npm run build
```

## Deployment

The API serves the built frontend from the same origin, so the whole app is one Docker service
(`Dockerfile`). The blueprint uses Render's free plan, which sleeps after about 15 minutes without visitors: the next
visit takes a minute or so to load, and Gmail replies wait until then (they are picked up on waking, not lost). For live
RFQs that wait days for replies, set `plan: starter` to keep it running. Serverless platforms such as Vercel don't fit
the API.

To try the production image locally first:

```powershell
docker build -t procuregraph .
```

```powershell
docker run --rm -p 8010:8000 --env-file backend/.env -e FRONTEND_URL=http://localhost:8010 procuregraph
```

Then open <http://localhost:8010/api/health>. Sign-in won't complete there unless that callback URL is also
registered in Google, but everything else can be checked.

1. On <https://render.com>: **New → Blueprint**, pick this repository. `render.yaml` defines the service
   (free plan, one instance).
2. Render asks for the secret values. Paste them from your `backend/.env`:
   - Reuse the same `ENCRYPTION_KEY` if you point at the same Neon database, so stored Gmail tokens still decrypt.
   - **Don't copy the localhost values for these two:** set `FRONTEND_URL` to the service URL, e.g.
     `https://procuregraph.onrender.com`, and `GOOGLE_REDIRECT_URI` to that URL plus `/api/auth/gmail/callback`.
     Otherwise Google sign-in returns people to localhost.
   - `SESSION_SECRET` is generated for you.
3. In Google Cloud Console → **Credentials → your OAuth client**:
   - Add the production redirect URI next to the localhost one.
   - Add `FRONTEND_URL` under **Authorized JavaScript origins**.
4. In **Audience → Test users**, add each person who should be able to sign in (up to 100 while in Testing).

The container runs `alembic upgrade head` on every start, so schema changes apply on deploy.
Check <https://your-service/api/health> afterwards: `status` should be `ok` and every `config` flag `true`.

Run **one instance only** (the blueprint does). Sign-in state and the live alert fan-out are kept in process memory; see [Known limitations](#known-limitations).

**Opening it to anyone with a Google account.** `gmail.readonly` and `gmail.modify` are *restricted* scopes.
Before strangers can sign in without being listed as test users, Google must verify the app. That
includes a third-party security assessment (CASA). Until then the app works for listed test users only.

## Design details

### Guest demo internals

`POST /api/auth/demo` signs a visitor in to their own sample workspace: 500 laptops for Bengaluru, five fictional
vendors, and quotes that arrived as a PDF (revised once), an Excel sheet and a plain email that is late and over budget.
**Simulate Vendor Reply** plays the next of five sample replies; **Reset demo** starts over.

- **Real**: reply matching, PDF/Excel/table reading, landed cost, flags, versions, ranking, the approval steps and the audit trail.
- **Pre-recorded**: the vendor emails and what Gemini would extract from them. RFQs and follow-ups are recorded as sent, but no email leaves the app.
- **No outside calls**: the Gmail, Gemini and Tavily wrappers refuse demo users, so the demo can't send mail or spend credits.
- **Private**: each visitor gets a separate hidden user (shown as `demo@procuregraph.local`), so visitors never see each
  other's data or a real user's. Workspaces are deleted after 24 hours without a visit, when the next demo starts. Starts are rate limited.

### Accounts and data isolation

- Everyone signs in with their own Google account. That one consent both identifies them and connects *their* Gmail.
- RFQs go out from the signed-in person's own mailbox, and the listener only matches replies in that mailbox
  to that person's requests.
- Every RFQ route checks ownership. Someone else's request answers 404, exactly like one that doesn't exist.
  Alerts and the live alert stream are filtered per user.
- The session is a signed, HttpOnly, SameSite=Lax cookie (Secure over HTTPS) that holds only the email.
  **Sign out** ends the session. **Disconnect Gmail** also revokes Google access; the requests are kept.
- With `SANDBOX_ONLY=true`, each user can only send to their own inbox. Leave `SANDBOX_ALLOWED_RECIPIENTS`
  empty on a shared server: any address listed there is open to every user.

### Security notes

- Vendor emails and attachments are untrusted. They are sanitized, wrapped in `<untrusted_vendor_content>` tags, sent to an LLM with no tools bound, and graph routing is decided by code over typed fields only.
- The LLM only copies facts out of a reply. Totals, currency conversion, budget and date checks, and ranking are plain Python in `app/services/costing.py`. Extracted numbers that don't appear in the reply, and text aimed at an AI system, send the quote to human review.
- Your target budget is never sent to vendors: it is left out of RFQ emails, follow-ups and the prompts that draft them, and is used only inside the app to flag over-budget quotes.
- Gmail access/refresh tokens are Fernet-encrypted at rest.
- `UNIQUE(rfq_id, vendor_id)` on `sent_threads` is claimed *before* `messages.send`, so retries never double-send.
- Every inbound message, detected format, extracted quote JSON and human approval is written to the audit tables.

### How replies become quotes

- **Matching**: Gmail thread, then `In-Reply-To`/`References`, then the RFQ tag plus the sender's address or company
  domain. An unknown sender who quotes the tag in the subject is shown but never ranked. Bounces and
  out-of-office replies raise an alert and are not treated as quotes.
- **Once only**: a Gmail message is stored once per mailbox (unique constraint). A message that can't be fetched is
  retried for about 5 hours, then raises an alert.
- **Versions**: a revised quote is stored as the next version and becomes the only `is_latest` one, including after the
  request is closed. Older, unreadable or empty replies never replace a good quote.
- **Landed cost**: goods + tax + shipping, only when each was stated. "Included" and "exempt" count as zero; silence
  doesn't, and such quotes are flagged and left out of the ranking.
- **When Gemini is overloaded**: each AI step tries the main and the fallback model, up to four times with growing waits. If
  it still fails the request stops, and **Retry** continues from that step.
- **One run at a time**: a lease in Postgres stops two processes running the same request, and runs interrupted by a
  restart continue at startup.

## Known limitations

- **Google verification.** Restricted Gmail scopes mean only listed test users (max 100) can sign in until
  Google verifies the app, and test users' access expires after 7 days.
- **Database distance.** Each step makes many small queries, so host the app in the same region as Postgres
  (`region` in `render.yaml`; it can't be changed after the service is created).
- **Single instance.** OAuth sign-in state, SSE alert fan-out and the demo rate limits live in memory. Scaling to
  several instances would need them moved to Postgres or Redis.
- **Plans are display only.** The Free and Pro plans on the landing page (`frontend/src/config/pricing.ts`)
  aren't enforced and there is no billing yet.
- **Gmail only.** Sign-in and sending use Google accounts; Outlook/Microsoft 365 isn't supported.
