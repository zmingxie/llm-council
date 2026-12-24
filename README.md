# LLM Council

![llmcouncil](header.jpg)

The idea of this repo is that instead of asking a question to your favorite LLM provider (e.g. OpenAI GPT 5.1, Google Gemini 3.0 Pro, Anthropic Claude Sonnet 4.5, xAI Grok 4, eg.c), you can group them into your "LLM Council". This repo is a simple, local web app that essentially looks like ChatGPT except it uses Netlify AI Gateway to send your query to multiple LLMs, it then asks them to review and rank each other's work, and finally a Chairman LLM produces the final response.

In a bit more detail, here is what happens when you submit a query:

1. **Stage 1: First opinions**. The user query is given to all LLMs individually, and the responses are collected. The individual responses are shown in a "tab view", so that the user can inspect them all one by one.
2. **Stage 2: Review**. Each individual LLM is given the responses of the other LLMs. Under the hood, the LLM identities are anonymized so that the LLM can't play favorites when judging their outputs. The LLM is asked to rank them in accuracy and insight.
3. **Stage 3: Final response**. The designated Chairman of the LLM Council takes all of the model's responses and compiles them into a single final answer that is presented to the user.

## Vibe Code Alert

This project was 99% vibe coded as a fun Saturday hack because I wanted to explore and evaluate a number of LLMs side by side in the process of [reading books together with LLMs](https://x.com/karpathy/status/1990577951671509438). It's nice and useful to see multiple responses side by side, and also the cross-opinions of all LLMs on each other's outputs. I'm not going to support it in any way, it's provided here as is for other people's inspiration and I don't intend to improve it. Code is ephemeral now and libraries are over, ask your LLM to change it in whatever way you like.

## Setup

### 1. Install Dependencies

The project uses [uv](https://docs.astral.sh/uv/) for project management.

**Backend:**
```bash
uv sync
```

**Frontend:**
```bash
cd frontend
npm install
cd ..
```

### 2. Connect Netlify AI Gateway

The web app calls every model through [Netlify AI Gateway](https://docs.netlify.com/build/ai-gateway/overview/), so you need no provider API keys. Usage is billed to your Netlify team's credits, and the team must be on a credit-based plan.

You need the [Netlify CLI](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/) and a Netlify project with at least one production deploy, because the gateway is off until then. A placeholder page is enough. The app itself runs only on your machine. Link this checkout to that project once:

```bash
netlify login
netlify link --id <project-id>
```

### 3. Configure Models (Optional)

Edit `backend/config.py` to customize the council:

```python
COUNCIL_MODELS = [
    "gpt-6.3-astra",
    "gemini-4-neon",
    "claude-opus-5-6",
    "grok-4.7",
]

CHAIRMAN_MODEL = "claude-opus-5-6"
```

## Running the Application

`netlify dev:exec` gives the backend the gateway's URL and a temporary key. The key expires after two hours. When model calls start to fail after that, restart the app.

**Option 1: Use the start script**
```bash
netlify dev:exec ./start.sh
```

**Option 2: Run manually**

Terminal 1 (Backend):
```bash
netlify dev:exec uv run python -m backend.main
```

Terminal 2 (Frontend):
```bash
cd frontend
npm run dev
```

Then open http://localhost:5173 in your browser.

## Council of local coding agents (CLI)

`backend/cli.py` runs the same three stages with the coding-agent CLIs on this machine instead of Netlify AI Gateway: Claude Code (`claude`), Codex (`codex`) and Antigravity (`agy`). Each member reads the repository it is asked about, so the council can answer questions about real code. It uses each CLI's own sign-in, so no API key is needed.

```bash
uv run python -m backend.cli "Should the import step validate totals before or after dedup?" --repo ~/dev/myproject
uv run python -m backend.cli "Review this branch for correctness bugs." --repo ~/dev/myproject --diff-base main --out review.md
```

- `--members` takes a comma-separated `kind[:model]` list (default `claude:claude-opus-5-6,codex:gpt-6.3-astra,agy:gemini-4-neon-high`), and `--chairman` takes one (default `claude:claude-opus-5-6`). Without `:model`, a member uses its CLI's own default model.
- Stage 2 uses each CLI's JSON-schema output, so rankings are not parsed from free text.
- A member that fails or times out (`--timeout`, default 900 s) is reported in the transcript, and the council carries on without it.
- The transcript is Markdown: the final answer, the aggregate ranking, every answer and every review.

**What members can see and change.** Each agent call runs in its own temporary copy, made with `git archive` from `--ref` (default `HEAD`) and deleted afterwards. The copy holds tracked files only, so `.env`, ignored data and uncommitted edits never reach a model, and it has no `.git`. Claude Code gets only the `Read`, `Grep` and `Glob` tools, no MCP servers, and only the project's own settings, so your user settings, plugins and hooks do not load. It has no allow rules, so in `dontAsk` mode it refuses reads outside the copy, and a deny rule for your home directory overrides any allow rule in the repository's own settings. Codex runs under a permission profile that can read only the copy, the system paths its tools need and its own install directory. The profile denies the temp directories and turns off network access and web search. Antigravity gets session-only `--settings`: the default mode in place of `auto`, plus deny rules for file writes, reads under your home directory, shell commands, MCP tools and web page fetches. In headless mode it then refuses every read outside the copy too. A refused tool call ends Antigravity's turn early, so the council counts that member as failed. Antigravity has no search tool without a shell, so it reads whole files, which is slower on large repositories. No setting turns off its web search, so a search query can still carry repository text to Google Search. Hooks that the repository commits in `.agents/hooks.json` still run, outside these rules. Everything in the copy, and the diff given with `--diff-base`, goes to each member's provider. A timeout or Ctrl-C stops each agent together with its child processes.

Run the tests with `uv run pytest`.

## Tech Stack

- **Backend:** FastAPI (Python 3.10+), async httpx, Netlify AI Gateway
- **Frontend:** React + Vite, react-markdown for rendering
- **Storage:** JSON files in `data/conversations/`
- **Package Management:** uv for Python, npm for JavaScript
