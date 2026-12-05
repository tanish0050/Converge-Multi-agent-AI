# Converge

### A multi-agent AI workspace for clearer answers

Converge is a web app and orchestration layer that turns a question, decision, or document into a structured response. It coordinates specialist roles—**Planner, Researcher, Reviewer, and Editor**—using a model provider configured by the project owner.

> **Converge is not a newly trained foundation model.** It is an application that orchestrates calls to external models such as Gemini, OpenAI-compatible providers, or OpenRouter. Visitors use the site without supplying their own model API key; the owner configures the provider key and is responsible for usage and billing.

## What it does

- **Three workflows:** Fast answer uses one Editor call; Quick runs the selected Planner/Researcher roles together and then the Editor; Full team can add the Reviewer before the Editor synthesizes the final response.
- **Configurable team:** Choose which specialists participate. The Editor remains enabled so every run has a final answer.
- **Follow-up conversations:** Continue a task with recent conversation context so follow-up questions can refer to earlier turns.
- **PDF and image input:** Add up to three photos and one PDF. Photos are resized in the browser. PDFs are extracted page by page, labeled with page numbers, and analyzed with instructions to explain each page in clear bullet points.
- **PDF-aware fallback:** If a PDF page has no selectable text, or extracted text must be shortened, the original document is also sent to a compatible provider that can inspect it or perform OCR. PDF responses are asked to include a summary and three document-grounded follow-up questions.
- **Google Drive import:** Google users can select a PDF in Google Picker; Drive access is limited to files the user chooses.
- **Useful response controls:** Choose language, detail level, output format, and optional focus instructions.
- **Prompt library:** Browse and search starter prompts for planning, decisions, learning, reviews, and more.
- **Answer workspace:** Switch between the final answer and team notes, copy the answer, export Markdown notes, or download a formatted PDF.
- **Recent activity:** The latest six runs are saved in the current browser, separately for each signed-in email address. Users can revisit them or clear them.
- **Personalized interface:** Paper is the default theme; Midnight is also available. Theme and team preferences are saved in the browser.
- **Sign-in options:** Google OAuth or email one-time codes delivered through the Brevo HTTPS API. First-time accounts receive one branded welcome email when email delivery is configured.
- **Sample mode:** Preview the workflow without a model API call; it is illustrative and does not provide task-specific model analysis.
- **CLI:** Run tasks from a terminal and optionally print the complete orchestration trace as JSON.

## How a run works

```mermaid
flowchart LR
    U[Question, preferences, files] --> O[Converge orchestrator]
    O --> P[Planner]
    O --> R[Researcher]
    P --> E[Editor]
    R --> E
    E --> A[Final answer]
    R -. Full team only .-> V[Reviewer]
    V --> E
```

In Quick and Full team workflows, Planner and Researcher can run concurrently. The Reviewer, when selected for Full team, receives earlier contributions. The Editor then receives the accumulated context and produces the final response. Fast answer skips the multi-role handoffs and makes one model call through the Editor.

The workflow is sequential/concurrent **prompt orchestration**, not a set of independently trained models. Agents do not execute shell commands or modify project files.

## Technology

| Area | Implementation |
|---|---|
| Server | Python 3.10+ and the Python standard library, including `http.server.ThreadingHTTPServer`, `urllib`, and `sqlite3` |
| Web UI | Server-served HTML, CSS, and vanilla JavaScript; no frontend framework or JavaScript build step |
| Agent workflow | Python role definitions, a coordinator, and `ThreadPoolExecutor` for parallel Planner/Researcher calls |
| Model access | A small OpenAI-compatible HTTP client built with `urllib`; native Gemini API handling is used for Gemini PDF/image input |
| Model providers | Gemini by default; configurable OpenAI-compatible endpoints and OpenRouter are also supported |
| Authentication | Google OAuth with `google-auth`; email OTP and welcome messages through Brevo's HTTPS API |
| Persistence | SQLite for account and first-seen/welcome-email tracking; browser `localStorage` for recent runs, theme, and team preferences |
| Documents | PyMuPDF for PDF extraction/export, with `pypdf` as a text-extraction fallback |
| Hosting | Render web service configured by `render.yaml` |
| Tests | Python `unittest` for orchestration, provider requests, auth flows, email integration, PDF export, and web routes |

Converge intentionally has no Flask, FastAPI, React, or other application framework dependency. Keeping the server and provider client small makes the control flow and integrations easy to inspect, while tests cover their main behavior.

## Quick start

### Requirements

- Python 3.10 or later
- A model API key for real model runs (Gemini is the default)
- For web sign-in, configure at least one sign-in option: Google OAuth or Brevo email OTP

### Install and run the web app

From the project directory in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
Copy-Item .env.example .env
```

Set `GEMINI_API_KEY` in `.env` to enable model responses. Configure Google and/or Brevo settings below if you want to use those sign-in methods. Start the server:

```powershell
agent-team-web
```

Open **http://localhost:8000** in a browser. Do not open `agent_team/index.html` directly: sign-in and model requests require the Python web server.

### Try the CLI

```powershell
agent-team --demo "Recommend a sensible first step for reducing cloud spending"
```

For a real model run, set the provider environment variables in the terminal before running the CLI. For example, in PowerShell:

```powershell
$env:GEMINI_API_KEY = "your-key"
agent-team "Compare three approaches to reducing cloud costs"
agent-team --json "Compare three approaches to reducing cloud costs"
```

The CLI prints each role's response; `--json` prints the full run record. Do not put real API keys in commands that will be saved in shell history or shared.

### Run tests

```powershell
python -m unittest discover -s tests
```

## Model configuration

The default web model configuration is:

```dotenv
GEMINI_API_KEY=
OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
OPENAI_MODEL=gemini-2.5-flash
```

The model key belongs to the site owner and stays on the server. Visitors do not enter it. The API provider receives prompts and any attached document/image content needed to answer the request; provider usage may incur charges.

To use another compatible provider, configure its base URL, model, and API key. The project also includes `.env.openai.example` as an OpenAI configuration example. `OPENROUTER_BASE_URL`, `OPENROUTER_MODEL`, and `OPENROUTER_API_KEY` are supported as alternatives; provider and model support for images/PDFs varies.

## Sign-in and email setup

Google sign-in and email-code sign-in share an account record keyed by verified email. Email OTPs expire after 10 minutes, are rate-limited, and allow a limited number of verification attempts. OTP state and web sessions are held in memory; a server restart clears them. The first successful account registration can trigger one welcome email. A welcome-email delivery failure does not block access.

### Brevo email OTP

1. Create a Brevo account, verify the sender address you will use, and generate a Brevo API key.
2. Set these server environment variables:

   ```dotenv
   BREVO_API_KEY=your-brevo-api-key
   WELCOME_EMAIL_FROM=verified-sender@example.com
   ```

3. Optionally set `CONVERGE_PUBLIC_URL` to the public site URL for the welcome-email link.

The app sends email through Brevo's HTTPS API; Gmail SMTP settings are not used. Do not commit the API key or paste it into the browser.

### Google OAuth

1. In Google Cloud, create a Web application OAuth client and configure the authorized JavaScript origin (`http://localhost:8000` locally and your HTTPS site in production).
2. Set the exact redirect URI to `http://localhost:8000/auth/google/callback` locally, or `https://YOUR-SERVICE.onrender.com/auth/google/callback` in production.
3. Configure the OAuth consent screen and set:

   ```dotenv
   GOOGLE_CLIENT_ID=
   GOOGLE_CLIENT_SECRET=
   GOOGLE_REDIRECT_URI=http://localhost:8000/auth/google/callback
   ```

4. To enable Google Drive PDF selection, enable Google Drive API and Google Picker API, then set:

   ```dotenv
   GOOGLE_PICKER_API_KEY=
   GOOGLE_PICKER_APP_ID=your-google-cloud-project-number
   ```

   Restrict the Picker API key to the Picker API and your website origins. The Picker key is exposed to the browser and must be origin-restricted. The OAuth client secret remains server-side.

While the Google OAuth consent screen is in Testing, only configured test users can sign in. Public access may require publishing the app and completing Google verification steps for the requested scopes. Drive access is limited to files users explicitly select.

## Deploy on Render

The repository includes a Render Blueprint in `render.yaml`. Connect the GitHub repository to Render as a Blueprint and configure the requested secret environment values in the service dashboard:

- `GEMINI_API_KEY`
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and `GOOGLE_REDIRECT_URI` if using Google sign-in
- `GOOGLE_PICKER_API_KEY` and `GOOGLE_PICKER_APP_ID` if enabling Drive import
- `BREVO_API_KEY` and `WELCOME_EMAIL_FROM` if enabling email OTP
- Optionally `CONVERGE_PUBLIC_URL` and `CONVERGE_DB_PATH`

Render provides `PORT`; the service binds to `0.0.0.0` and uses `/health` as its health check. After changing code, push it to the connected GitHub branch and wait for the deployment to finish. Never commit `.env` or paste a secret into a public issue or chat.

**Persistence note:** the Blueprint currently selects Render's Free plan. Free web services can spin down and their local filesystem is ephemeral. In-memory sessions and pending OTPs are cleared on restart; browser history remains in each user's browser. SQLite account records can be lost when the service restarts unless `CONVERGE_DB_PATH` points to persistent storage. For durable account/welcome-email tracking, configure a persistent disk or managed database supported by your hosting plan.

## Privacy, limits, and operating costs

- Prompts and uploaded files are sent to the configured model provider for processing. Do not upload sensitive material unless you are comfortable with that provider's data practices.
- The app does not save uploaded files as a document library. The browser keeps only its limited recent-run history in `localStorage`; that history is not synchronized to another device.
- Email OTPs and web sessions are in-memory. Use persistent infrastructure and review production security requirements before relying on the app for long-lived accounts.
- PDF uploads are size-limited by the app. Image/PDF handling depends on the configured provider and model; provider-side PDF/OCR features may have separate charges.
- API requests use the owner's provider key and may be billable. Configure provider quotas/budgets and monitor usage; application rate limits are not a spending cap.
- Google OAuth, Google Drive/Picker, Brevo, Render, and model providers each have their own quotas, policies, and verification requirements.

## Project structure

```text
agent_team/
  agents.py          # Specialist role definitions
  orchestrator.py    # Workflow selection, role handoffs, and run trace
  llm.py             # Model provider requests and PDF/image preparation
  cli.py             # Command-line entry point
  webapp.py          # HTTP server, auth, APIs, email, Drive, and PDF export
  index.html         # Browser UI and client-side workspace behavior
tests/
  test_orchestrator.py
  test_llm.py
  test_webapp.py
render.yaml          # Render Blueprint
```

## Interview overview

**Short project pitch:**
“Converge is a Python-based multi-agent AI workspace. It coordinates role-specific Planner, Researcher, Reviewer, and Editor prompts, with configurable fast, quick, and full-team workflows. It supports OAuth/email sign-in, page-aware PDF analysis, selected Google Drive import, and exportable answers. The model is provided by an external API; Converge focuses on orchestration, context handoffs, document handling, and the user experience.”

**Engineering decisions worth discussing:**

- Separate orchestration (`orchestrator.py`) from provider calls (`llm.py`) and the web/API layer (`webapp.py`).
- Run independent planning and research work concurrently, then pass their outputs to later roles.
- Offer a one-call mode to trade some specialist review for lower latency and fewer model calls.
- Extract PDFs page by page and preserve page labels; retain the original when text is missing or shortened so capable providers can inspect it.
- Test workflow selection, provider payloads, sign-in behavior, email delivery requests, and PDF generation without making live external API calls.
- Be explicit about deployment trade-offs: ephemeral hosting affects server-side sessions and SQLite state, while browser history remains client-side.

## License and affiliation

No license file is currently included in this repository. Converge is an independent project and is not affiliated with OpenAI, Google, Brevo, or Render.
