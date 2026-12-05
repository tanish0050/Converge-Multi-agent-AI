# Converge — Multi-Agent AI Workspace

**Converge is the application and multi-agent workflow—not a foundation model.** It coordinates a Planner, Researcher, Reviewer, and Editor around a configured model provider (Gemini by default). Visitors can continue with Google or verify their email with a one-time code. The responsive chat workspace offers quick or full-team runs, PDF/image analysis, selected Google Drive PDF import for Google users, page-aware PDF explanations with suggested follow-up questions, language/detail/format controls, Markdown and branded PDF answer exports, and local recent chats. Sign-in, Drive, and Gemini are separate services with separate setup requirements.

Converge is an independent project and is not affiliated with OpenAI or ChatGPT. It does not use a ChatGPT subscription; model requests go to the API configured by the owner.

Team selections are stored in the visitor's browser. Fast answer uses only the Editor, Quick runs selected Planner/Researcher roles, and Full team adds the selected Reviewer.

## Quick start

Requires Python 3.10+.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
Copy-Item .env.example .env
```

Set `GEMINI_API_KEY`, the Google OAuth settings, and SMTP settings in `.env` for Google and email-code sign-in. Add the Picker settings if Drive PDF import is enabled. Then:

```powershell
agent-team "Compare three approaches to reducing cloud costs and recommend one"
agent-team --demo
```

Run the web app with `agent-team-web` and open `http://localhost:8000` (do not open `agent_team/index.html` directly). Google sign-in needs an OAuth client configured for `http://localhost:8000` and the callback `http://localhost:8000/auth/google/callback`. Email-code sign-in needs the SMTP settings described below. The command-line agent can use the OpenAI-compatible configuration in `.env.openai.example`.

## How it works

The coordinator creates a run record, asks each specialist to contribute, and passes prior outputs into the next role. The Reviewer identifies gaps and the Editor produces the final response. `--json` emits the complete run record. Provider calls use an OpenAI-compatible API. Keep API keys private; `.env` is git-ignored.

This is a sequential agent workflow: agents generate and review text but do not execute shell commands or modify files.

## Publish a live link from GitHub

GitHub stores the source code; a web host runs the Python server. The included `render.yaml` configures a public Render web service and a health check. Render can connect to a GitHub repository and deploy the Blueprint; later pushes can trigger new deploys.

1. Create a GitHub repository, then from this project folder run:

   ```powershell
   git init
   git add .
   git commit -m "Build Converge multi-agent app"
   git branch -M main
   git remote add origin https://github.com/YOUR-NAME/YOUR-REPO.git
   git push -u origin main
   ```

2. In Render, create a **Blueprint** and connect that GitHub repository. Render reads `render.yaml` and deploys the service.
3. Configure the Google Cloud OAuth client and Picker API (see below). In the Render service environment, fill the `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`, `GOOGLE_PICKER_API_KEY`, `GOOGLE_PICKER_APP_ID`, and `GEMINI_API_KEY` values requested by the Blueprint. Set `GOOGLE_REDIRECT_URI` to `https://YOUR-SERVICE.onrender.com/auth/google/callback`. Never commit credentials to GitHub.
4. Copy the service URL ending in `onrender.com` and share it with users. They sign in with Google or use email-code sign-in; the first request can take about a minute if Render's free service has spun down.

The Render service is the live link; GitHub Pages alone cannot run this Python API. Free Render services sleep after 15 minutes without traffic; this app keeps sessions in memory, so a restart or spin-down requires users to sign in again. Email OTPs expire after 10 minutes and are also held only in memory. Free-instance local files are ephemeral: to prevent welcome emails repeating after a restart, point `CONVERGE_DB_PATH` at persistent storage or use a managed database before public launch. Configure and verify SMTP before enabling email-code sign-in; without SMTP, Google sign-in can still work. Google OAuth in Testing mode only allows listed test users; to let arbitrary Google accounts in, publish the OAuth app and complete any Google verification steps required for its scopes. Google sign-in and Drive API usage are subject to Google's terms and quotas. Gemini API requests use the owner's key and may incur costs; the app limits runs to 8 per account and IP per minute, but that is not a spending cap. Set provider budget/usage alerts and monitor billing before sharing widely.

Photos are resized in the browser before upload. The researcher sends them to the configured vision-capable model. PDFs are extracted locally page by page and sent with page labels and instructions for clear bullet-point explanations. If a page has no selectable text, or extracted text is shortened to fit context limits, the original PDF is also sent so the configured provider can inspect it or perform OCR. Uploaded files are not saved by this app, but their contents are sent to the configured AI provider for processing. OpenRouter PDF parsing/OCR may have per-page charges when the original file is sent; review its current documentation before sending large or sensitive documents.

## Configuration

The web app uses `GEMINI_API_KEY`, `OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/`, and `OPENAI_MODEL=gemini-2.5-flash` by default. `.env.example` shows local Gemini, OAuth, Picker, and optional SMTP settings; `.env.openai.example` shows an OpenAI-compatible model configuration for the CLI. PDFs are extracted page by page and the configured provider reads the original when OCR is needed. `AGENT_TEAM_HOST` and `PORT` are read at startup; Render supplies the public port. `/health` returns a lightweight health check response.

### Welcome email

Google sign-in and email-code sign-in share the same verified-email account record. The first successful sign-in for an email address triggers one "Welcome to Converge" email; later sign-ins, even using the other method, do not send another. Email-code sign-in is enabled only when `WELCOME_EMAIL_SMTP_HOST`, `WELCOME_EMAIL_SMTP_PORT`, `WELCOME_EMAIL_SMTP_USER`, `WELCOME_EMAIL_SMTP_PASSWORD`, and `WELCOME_EMAIL_FROM` are configured. Codes expire in 10 minutes and are rate-limited. `CONVERGE_PUBLIC_URL` controls the welcome email workspace link. For Gmail SMTP, use an app password, not your Google account password. A failed welcome email does not block sign-in. Verified email addresses, display names, and first-seen timestamps are kept in the SQLite database configured by `CONVERGE_DB_PATH` (default: `data/converge.sqlite3`).

### Google setup

1. In Google Cloud, enable the Google Drive API and Google Picker API. Create a Web application OAuth client and configure the authorized JavaScript origin (`http://localhost:8000` locally and your HTTPS Render domain in production) plus the exact redirect URI ending in `/auth/google/callback`.
2. Configure the OAuth consent screen with the public home URL (`https://YOUR-SERVICE.onrender.com/`) and privacy URL (`https://YOUR-SERVICE.onrender.com/privacy`). While the OAuth app is in Testing, only accounts added as test users can sign in. Public access requires publishing the app and completing any Google verification/branding steps shown in Cloud Console. Google may require a domain you own; if the shared `onrender.com` hostname is not accepted, connect a custom domain. The app requests `openid`, `email`, `profile`, and `drive.file`; the Drive scope is limited to files the user explicitly selects in the Picker.
3. Create a Google API key restricted to the Google Picker API and your website origins. `GOOGLE_PICKER_APP_ID` is the Google Cloud project number. Keep `GOOGLE_CLIENT_SECRET` and `GEMINI_API_KEY` only in the server environment; the API key used by the Picker is intentionally sent to the browser and must be origin-restricted.
4. Create a Gemini API key in [Google AI Studio](https://aistudio.google.com/apikey). The key belongs to the site owner, so visitors do not need to provide one. Model usage can be billed to the owner; review [Gemini API pricing](https://ai.google.dev/gemini-api/docs/pricing) and set usage limits before public launch.

Locally, copy `.env.example` to `.env`, fill in those values, and restart the web server. For an OpenAI-compatible model, set `OPENAI_BASE_URL` and `OPENAI_MODEL` to the matching endpoint/model and add `OPENAI_API_KEY`; users can still sign in with Google or email OTP. Never paste a server secret into the browser or commit it to GitHub.
