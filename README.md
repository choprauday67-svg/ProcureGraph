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
| UI | React + Vite + TypeScript + Tailwind, framer-motion, react-three-fiber |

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
   - **Audience → Test users**: add the Gmail address you will connect. While the app is in *Testing*, only test users can authorize. Refresh tokens for apps in Testing expire after 7 days, so reconnect weekly or publish the app.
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

## 3. Run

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

Open <http://localhost:5173>, click **Connect Gmail**, and create your first RFQ.

> **Sandbox Safe Mode** (on by default): every RFQ is delivered to the redirect address you enter instead of the real vendor, with the intended recipient noted in the body. Reply to those emails yourself, with tables, CSVs or PDFs attached, to exercise the full send → receive → parse pipeline without contacting real companies. Turn it off only when you're ready to email live vendors.

## 4. Tests

```powershell
cd backend
.venv\Scripts\python -m pytest -q
```

## 5. Deploy (one service on Render)

The API serves the built frontend from the same origin, so the whole app is one Docker service
(`Dockerfile`). It needs an always-on instance, because the Gmail listener polls in the background and
an RFQ can wait days for replies. Serverless platforms such as Vercel don't fit the API.

1. On <https://render.com>: **New → Blueprint**, pick this repository. `render.yaml` defines the service.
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

- Vendor emails and attachments are untrusted. They are sanitized, wrapped in `<untrusted_vendor_payload>` tags, sent to an LLM with no tools bound, and graph routing is decided by code over typed fields only.
- Gmail access/refresh tokens are Fernet-encrypted at rest.
- `UNIQUE(rfq_id, vendor_id)` on `sent_threads` is claimed *before* `messages.send`, so retries never double-send.
- Every inbound message, detected format, extracted quote JSON and human approval is written to the audit tables.
