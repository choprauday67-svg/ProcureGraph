# ProcureGraph

**Autonomous B2B Sourcing & Quote Orchestration.**

ProcureGraph turns a plain-English bulk purchase request into a full RFQ cycle:

1. **Parse** the request into a validated `RFQSpec` (Gemini structured output).
2. **Discover** real B2B vendors with live Tavily web search. No seeded vendor data.
3. **Pause for you** (Checkpoint 1) to approve vendors and edit contact emails.
4. **Send** tailored RFQ emails through *your* Gmail account, tagged `[PG-XXXX]`, idempotent per vendor.
5. **Listen** to Gmail for replies, download bodies and attachments, and raise live alerts.
6. **Parse** any reply format (prose, HTML/Markdown tables, JSON, CSV, PDF, XLSX) into one `NormalizedQuote` schema.
7. **Evaluate** quotes against budget, deadline and required fields. Exceptions pause for you (Checkpoint 2) with a drafted follow-up.

The workflow is a LangGraph `StateGraph` checkpointed in PostgreSQL (`AsyncPostgresSaver`), so an RFQ can wait days for vendor replies and survive restarts.

It is multi-user: each person signs in with their own Google account, sends from their own Gmail, and sees
only their own requests, quotes and alerts (see [Accounts and data isolation](#accounts-and-data-isolation)).

**Want to look around first?** Click **Try Live Demo (No Sign-In)** on the landing page. It needs no Google account and
no API keys (see [Guest demo](#guest-demo)).

### What a user sees

| Page | Purpose |
|---|---|
| `/` | Landing page: how it works, features, pricing, FAQ |
| `/start` | Onboarding: try the demo, or **Continue with Google** (sign-in + Gmail access), then the first requirement |
| `/app` | Workspace: requests, vendor approval, quote comparison, exceptions, live alerts. Requires sign-in or the demo |

---

## Stack

| Layer | Tech |
|---|---|
| API | FastAPI, Pydantic v2, SQLAlchemy 2 (async) + asyncpg, Alembic |
| Agent | LangGraph + `langgraph-checkpoint-postgres` |
| LLM | Google Gemini (`langchain-google-genai`) |
| Search | Tavily |
| Email | Gmail API (OAuth 2.0: `gmail.send`, `gmail.readonly`, `gmail.modify`) |
| Parsing | pdfplumber, pypdf, openpyxl, pandas, BeautifulSoup |
| DB | PostgreSQL (Neon) |
| UI | React 18 + Vite + TypeScript + Tailwind v4, `motion`, lucide-react |
| Deploy | One Docker image (API serves the built frontend), Render blueprint |

### Project layout

```
backend/
  app/agent/        LangGraph graph, state, runner; nodes/ = intake, discovery, outreach, parser, evaluator
  app/api/          FastAPI routes: auth (sign-in/session), rfqs, alerts; deps.py = current user + ownership
  app/demo/         guest demo: sample data, recorded replies, workspace create/reset/cleanup
  app/services/     gmail_service, gmail_listener, search_service, alert_service
  app/db/           SQLAlchemy models and session; alembic/ = migrations
  tests/            pytest suite
frontend/src/
  pages/            Landing, Onboarding, Dashboard
  components/       workspace panels; components/ui = design primitives and the landing hero
  config/pricing.ts plans shown on the landing page
Dockerfile, render.yaml   production image and Render blueprint
```

---

## 1. Google Cloud Console: Gmail OAuth 2.0 setup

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
   - Authorized redirect URI: `http://localhost:8000/api/auth/gmail/callback` (add the production one when you deploy, see §5)
   - Copy the **Client ID** and **Client secret** into `backend/.env` (`GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`).

## 2. Other keys

- **Gemini**: <https://aistudio.google.com/apikey> → `GEMINI_API_KEY`.
- **Tavily**: <https://app.tavily.com/> → `TAVILY_API_KEY`.
- **Database**: a Neon project (or any Postgres 14+) → `DATABASE_URL` with `sslmode=require`.
- **Encryption**:
  ```powershell
  backend\.venv\Scripts\python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
  ```
  → `ENCRYPTION_KEY`. Also set `SESSION_SECRET` to any long random string.

## 3. Run locally

Requires Python 3.11 and Node 22+.

```powershell
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy ..\.env.example .env   # then fill it in
.venv\Scripts\alembic upgrade head
.venv\Scripts\python run.py
```

```powershell
cd frontend
npm install
npm run dev
```

Open <http://localhost:5173>, click **Start free**, then **Continue with Google**, and describe your first purchase.
Use `localhost`, not `127.0.0.1`: the sign-in cookie is set for `localhost`.

> **Sandbox mode** (on by default): every RFQ is delivered to your own inbox instead of the real vendor, with
> the intended recipient noted in the body. Reply to those emails yourself, with tables, CSVs or PDFs attached,
> to exercise the full send → receive → parse pipeline without contacting real companies.
>
> `SANDBOX_ONLY=true` (the default in `.env.example` and `render.yaml`) locks sandbox mode on for every user:
> the server refuses live sending and only lets each user send to their own Gmail address. Set it to `false`
> only when you deliberately want to email real vendors.

### Configuration

All settings live in `backend/.env` (template: `.env.example`).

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

### Guest demo

`POST /api/auth/demo` signs a visitor in to their own sample workspace: 500 laptops for Bengaluru, five fictional
vendors, and quotes that arrived as a PDF (revised once), an Excel sheet and a plain email that is late and over budget.
**Simulate Vendor Reply** plays the next of five sample replies; **Reset demo** starts over.

- **Real**: reply matching, PDF/Excel/table reading, landed cost, flags, versions, ranking, the approval steps and the audit trail.
- **Pre-recorded**: the vendor emails and what Gemini would extract from them. RFQs and follow-ups are recorded as sent, but no email leaves the app.
- **No outside calls**: the Gmail, Gemini and Tavily wrappers refuse demo users, so the demo can't send mail or spend credits.
- **Private**: each visitor gets a separate hidden user (shown as `demo@procuregraph.local`), so visitors never see each
  other's data or a real user's. Workspaces are deleted after 24 hours without a visit, when the next demo starts. Starts are rate limited.

## 4. Tests

```powershell
cd backend
.venv\Scripts\python -m pytest -q
```

```powershell
cd frontend
npx tsc -b
npm run build
```

The database tests (locks, quote versions, duplicate messages, the real graph) are skipped unless they get a
throwaway local Postgres. They empty its tables, so they refuse any host but localhost:

```powershell
docker run -d --name pg-test -e POSTGRES_PASSWORD=test -e POSTGRES_DB=procuregraph_test -p 127.0.0.1:55432:5432 postgres:17
```

```powershell
$env:TEST_DATABASE_URL = "postgresql://postgres:test@127.0.0.1:55432/procuregraph_test"; .venv\Scripts\python -m pytest -q
```

The backend suite covers parsing (every format), sanitizing, landed-cost maths, evaluator rules, idempotent
sending, the guest demo (isolation, no outside calls, every simulated reply) and the send lock, including that one
user's run can never email another user's inbox.

## 5. Deploy (one service on Render)

The API serves the built frontend from the same origin, so the whole app is one Docker service
(`Dockerfile`). The blueprint uses Render's free plan, which sleeps after about
15 minutes without visitors: the next visit takes a minute or so to load, and Gmail replies wait until then (they are
picked up on waking, not lost). For live RFQs that wait days for replies, set `plan: starter` to keep it running. Serverless platforms such as Vercel don't fit the API.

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
   - Set `FRONTEND_URL` to the service URL, e.g. `https://procuregraph.onrender.com`.
   - Set `GOOGLE_REDIRECT_URI` to that URL plus `/api/auth/gmail/callback`.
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

## Accounts and data isolation

- Everyone signs in with their own Google account. That one consent both identifies them and connects *their* Gmail.
- RFQs go out from the signed-in person's own mailbox, and the listener only matches replies in that mailbox
  to that person's requests.
- Every RFQ route checks ownership. Someone else's request answers 404, exactly like one that doesn't exist.
  Alerts and the live alert stream are filtered per user.
- The session is a signed, HttpOnly, SameSite=Lax cookie (Secure over HTTPS) that holds only the email.
  **Sign out** ends the session. **Disconnect Gmail** also revokes Google access; the requests are kept.
- With `SANDBOX_ONLY=true`, each user can only send to their own inbox. Leave `SANDBOX_ALLOWED_RECIPIENTS`
  empty on a shared server: any address listed there is open to every user.

## Security notes

- Vendor emails and attachments are untrusted. They are sanitized, wrapped in `<untrusted_vendor_content>` tags, sent to an LLM with no tools bound, and graph routing is decided by code over typed fields only.
- The LLM only copies facts out of a reply. Totals, currency conversion, budget and date checks, and ranking are plain Python in `app/services/costing.py`. Extracted numbers that don't appear in the reply, and text aimed at an AI system, send the quote to human review.
- Your target budget is never sent to vendors: it is left out of RFQ emails, follow-ups and the prompts that draft them, and is used only inside the app to flag over-budget quotes.
- Gmail access/refresh tokens are Fernet-encrypted at rest.
- `UNIQUE(rfq_id, vendor_id)` on `sent_threads` is claimed *before* `messages.send`, so retries never double-send.
- Every inbound message, detected format, extracted quote JSON and human approval is written to the audit tables.

## How replies become quotes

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
