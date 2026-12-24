# CLAUDE.md - Technical Notes for LLM Council

This file contains technical details, architectural decisions, and implementation notes for future development sessions.

## Project Overview

LLM Council is a 3-stage deliberation system where multiple LLMs collaboratively answer user questions. In Stage 2 the models review each other's answers without seeing who wrote them, so they can't play favorites.

There are two councils, and they share the idea but no code:

| | Web app | CLI council |
|---|---|---|
| Entry point | `backend/main.py` and `frontend/` | `backend/cli.py` |
| Models run through | Netlify AI Gateway | The `claude`, `codex` and `agy` CLIs on this machine, each with its own sign-in |
| Answers questions about | Anything in the prompt | A git repository that each member reads |
| Rankings | Parsed from free text | JSON-schema output |

### This is a fork

- `origin` is `zmingxie/llm-council`, the repo to work in. `upstream` is `karpathy/llm-council`, which has neither the CLI council nor the gateway.
- The default branch is `master`.
- `gh` can pick `upstream` as the base of a pull request, so pass `--repo zmingxie/llm-council`.
- The `/council` skill in the owner's dotfiles repo runs `backend/cli.py` from the main checkout, `~/dev/llm-council`. A change to the CLI's flags or defaults reaches the skill when that checkout is pulled.

## Commands

```bash
mise trust && mise install                        # Node.js and pnpm
uv sync && (cd frontend && pnpm install)          # dependencies
netlify link --name mxie-llm-council              # once per checkout or worktree
netlify dev:exec ./start.sh                       # web app: backend and frontend
netlify dev:exec -- uv run python -m backend.main # backend only
uv run python -m backend.cli "Question?" --repo ~/dev/myproject
uv run pytest                                     # makes no model calls
(cd frontend && pnpm run lint)
(cd frontend && pnpm run build)
```

`netlify dev:exec` needs the `--` when the wrapped command has flags of its own. Without it, the Netlify CLI tries to parse them.

`pnpm run lint` reports 4 errors in `App.jsx` and `Sidebar.jsx` that come from upstream.

The frontend uses pnpm, where upstream uses npm. `mise.toml` and `packageManager` in `frontend/package.json` pin the same pnpm version, so change both together. If a merge from upstream brings back `package-lock.json`, delete it and run `pnpm install`.

## Netlify AI Gateway

- `netlify dev:exec` sets `OPENAI_API_KEY` and `OPENAI_BASE_URL` for the linked project. They replace an `OPENAI_API_KEY` that your shell already has. No `.env` file is needed.
- The gateway needs a credit-based plan and a project with a production deploy. The deploy of `mxie-llm-council` is only a placeholder page. The app runs locally and is not deployed.
- The key expires after two hours, and the gateway then answers 401. Restart the app to get a new key.
- `gateway.py` sends every model to `{OPENAI_BASE_URL}/v1/chat/completions`. The gateway routes by model name, so this endpoint also serves Claude, Gemini and Grok.
- Use the gateway's own model names, such as `claude-opus-5-6`. The OpenRouter form of GPT, Claude and Gemini names, such as `anthropic/claude-opus-5.6`, returns 404.
- `https://api.netlify.com/api/v1/ai-gateway/providers` lists the models that the gateway serves.

## Architecture

### Web app backend (`backend/`)

**`config.py`**
- `COUNCIL_MODELS` and `CHAIRMAN_MODEL`, as gateway model names
- `GATEWAY_API_KEY` and `GATEWAY_BASE_URL`, read from the two variables above

**`gateway.py`**
- `query_model()`: one async model query. Returns a dict with `content` and `reasoning_details`, or `None` on failure
- `query_models_parallel()`: parallel queries with `asyncio.gather()`
- A 401 raises `GatewayAuthError` from `query_model()`. `query_models_parallel()` raises it only when every model gets a 401, because one 401 can be a provider problem

**`council.py`** - The core logic
- `stage1_collect_responses()`: parallel queries to all council models
- `stage2_collect_rankings()`: labels the answers "Response A", "Response B" and so on, asks every model to rank them, and returns `(rankings, label_to_model)`. Each ranking has the raw text and a `parsed_ranking` list
- `stage3_synthesize_final()`: the chairman writes the final answer from all answers and rankings. This prompt names the models. Only Stage 2 is anonymous
- `parse_ranking_from_text()`: extracts the "FINAL RANKING:" section
- `calculate_aggregate_rankings()`: average position of each model across all rankings
- `generate_conversation_title()`: its model, Claude Haiku 5.5, is hardcoded here and not in `config.py`
- `run_full_council()`: runs all three stages for the non-streaming endpoint

**`storage.py`**
- One JSON file per conversation in `data/conversations/`: `{id, created_at, title, messages[]}`
- Assistant messages contain `{role, stage1, stage2, stage3}`

**`main.py`**
- FastAPI app on port 8001. It exits at startup if `OPENAI_BASE_URL` is not set
- POST `/api/conversations/{id}/message/stream` is the endpoint the UI uses. It sends a server-sent event as each stage starts and completes, and an `error` event if the run fails
- POST `/api/conversations/{id}/message` returns all stages and the metadata in one response

### CLI council (`backend/`)

**`cli.py`**
- `DEFAULT_MEMBERS` and `DEFAULT_CHAIRMAN` pin a model for each CLI as `kind:model`. `--members` replaces the whole list
- Runs the three stages and writes a Markdown transcript to stdout or `--out`. Exits 1 when there is no final answer

**`agents.py`**
- `build_command()` builds each CLI's read-only command line, `run_agent()` runs it, and `parse_output()` reads the result
- The read-only flags are a security boundary. The README section "What members can see and change" explains them. Keep that section and `tests/test_agents.py` in step with any change

**`snapshot.py`**
- Copies the tracked files of a commit into a temporary directory. Every agent call gets its own copy

### Frontend (`frontend/src/`)

- `api.js`: backend calls and the event-stream reader. `API_BASE` holds the backend URL
- `App.jsx`: conversation list, current conversation, and updates from stream events
- `components/ChatInterface.jsx`: messages, loading states and the error box. Enter sends, Shift+Enter adds a line. The input form shows only while a conversation is empty, so each conversation holds one question
- `components/Stage1.jsx`: a tab for each model's answer
- `components/Stage2.jsx`: a tab for each model's raw evaluation, the ranking extracted from it, and the aggregate rankings. It replaces "Response X" with model names for display only
- `components/Stage3.jsx`: the chairman's answer on a green-tinted background (`#f0fff0`)
- Styling: light theme, primary color `#4a90e2`, shared Markdown styles in `index.css`

## Key Design Decisions

### Stage 2 prompt format
The web app's Stage 2 prompt asks for an evaluation of each response, then a "FINAL RANKING:" header, then a numbered list such as "1. Response C" with nothing after it. If a model doesn't follow the format, a fallback regex takes any "Response X" in order.

### Error handling
- One failed model never fails the request. The council continues with the answers it has, and the backend prints the error.
- If the gateway rejects the key in Stage 1, the run stops and the UI shows the message. The non-streaming endpoint returns 502. If the key expires later in a run, the message takes the place of the final answer. In both cases the message and the finished stages are saved.
- The CLI council lists failed members in the transcript.

### Transparency
Users can read every raw output in the tabs and compare it with the extracted ranking.

## Implementation Details

- **Imports**: backend modules use relative imports, so run them from the project root with `python -m backend.main`, not from inside `backend/`.
- **Ports**: the backend uses 8001 because the owner had another app on 8000. The frontend uses 5173, the Vite default. To change the backend port, edit `backend/main.py`, `frontend/src/api.js` and the messages in `start.sh`. To change the frontend port, also edit the CORS origins in `main.py`.
- **Markdown**: wrap every `ReactMarkdown` in an element with the `markdown-content` class from `index.css`, or the spacing breaks.
- **Models**: when you change models, update `backend/config.py`, the defaults in `backend/cli.py`, the README's Default models table and `tests/test_cli.py` together. The names can differ between the two, because `agy` names include the effort (`gemini-4-neon-high`). Claude Opus is the chairman of both councils by the owner's preference.
- **Metadata**: `label_to_model` and `aggregate_rankings` are not stored. After a reload, Stage 2 shows "Response X" labels and no aggregate rankings.

## Testing

`uv run pytest` covers the gateway client and the CLI council with fake responses and fake CLIs. The web app's stages and the frontend have no tests.

Before you add a model to the web app, send it one real prompt:

```bash
netlify dev:exec -- uv run python -c "import asyncio; from backend.gateway import query_model; print(asyncio.run(query_model('claude-opus-5-6', [{'role': 'user', 'content': 'Reply with OK.'}])))"
```

To check a CLI model, run the CLI council on a small question.

## Future Enhancement Ideas

- Choose the council and the chairman in the UI instead of a config file
- Follow-up questions in the same conversation
- Export web app conversations to Markdown or PDF
- Model performance analytics over time
- Custom ranking criteria
