# Workroom — Autonomous Multi-Agent

A small Python multi-agent workroom. Choose a one-call fast answer, a quick team pass, or the full planner/researcher/reviewer/editor flow. The web interface offers prompt starters, language and detail controls, photo and PDF attachments, output formats, notes export, and a sample mode. Agents use an OpenAI-compatible chat API when configured; sample mode runs without an API key.

## Quick start

Requires Python 3.10+.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
Copy-Item .env.example .env
```

Set `OPENAI_API_KEY` and optionally `OPENAI_BASE_URL` / `OPENAI_MODEL` in `.env`, then:

```powershell
agent-team "Compare three approaches to reducing cloud costs and recommend one"
agent-team --demo
```

Alternatively set environment variables in your terminal and run `python -m agent_team "your task"`.

## How it works

The coordinator creates a run record, asks each specialist to contribute, and passes prior outputs into the next role. The critic identifies gaps and the writer produces the final response. `--json` emits the complete run record. Provider calls use Python's standard library and OpenAI-compatible `/chat/completions` endpoint. Keep API keys private; `.env` is git-ignored.

This is a sequential agent workflow: agents generate and review text but do not execute shell commands or modify files.

## Publish a live link from GitHub

GitHub stores the source code; a web host runs the Python server. The included `render.yaml` configures a Render web service, a health check, and a generated workspace passphrase. Render can connect to a GitHub repository and deploy the Blueprint; later pushes can trigger new deploys.

1. Create a GitHub repository, then from this project folder run:

   ```powershell
   git init
   git add .
   git commit -m "Build Workroom multi-agent app"
   git branch -M main
   git remote add origin https://github.com/YOUR-NAME/YOUR-REPO.git
   git push -u origin main
   ```

2. In Render, create a **Blueprint** and connect that GitHub repository. Render reads `render.yaml` and deploys the service.
3. In the Render service environment, add `OPENAI_API_KEY` to enable model runs. Also set `OPENAI_BASE_URL` and `OPENAI_MODEL` to a matching provider/model pair. For the OpenAI key page, use `https://api.openai.com/v1` and `gpt-4o-mini`; for OpenRouter, use `https://openrouter.ai/api/v1` and a model slug from its catalog. Leave the key unset to offer sample mode only. Never commit API keys to GitHub.
4. Copy the service URL ending in `onrender.com` and the generated `AGENT_TEAM_ACCESS_KEY` from the Render environment. Share the URL and passphrase with people you trust; they enter the passphrase under **Shape the response**.

The Render service is the live link; GitHub Pages alone cannot run this Python API. The model provider may charge for real runs. The server applies a small per-IP request limit and the optional generated access passphrase protects the public endpoint.

Photos are resized in the browser before upload. The researcher sends them to the configured vision-capable model. PDFs are processed with OpenRouter's file parser, OpenAI's Responses API, or Gemini's native document input when using a Google Gemini endpoint. Uploaded files are not saved by this app, but are sent to the configured AI provider for processing. OpenRouter PDF OCR may have per-page charges depending on the selected parser; review its current documentation before sending large or sensitive documents.

## Configuration

Set `OPENAI_API_KEY`, `OPENAI_BASE_URL`, and `OPENAI_MODEL` in a local `.env` file or in the host's environment settings. `.env.example` is configured for OpenRouter; `.env.openai.example` shows the OpenAI endpoint and a vision-capable model configuration. For Gemini, set the base URL to `https://generativelanguage.googleapis.com/v1beta/openai/` and choose a Gemini model; PDF attachments are sent through Gemini's native document endpoint. The app uses OpenAI's Responses API for image/PDF attachments when `OPENAI_BASE_URL` is `https://api.openai.com/v1`. `AGENT_TEAM_HOST` and `PORT` are read at startup; Render supplies the public port. `/health` returns a lightweight health check response.

For local real-model runs, copy `.env.example` to `.env`, add your OpenAI API key to `OPENAI_API_KEY`, and restart the web server. Create a key in the [OpenAI API key settings](https://platform.openai.com/api-keys). ChatGPT subscriptions and API usage are separate. Never paste a secret key into the browser or commit it to GitHub.
