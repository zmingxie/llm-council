# LLM Council

![llmcouncil](header.jpg)

LLM Council puts one question to several LLMs, has them review and rank each other's answers, and gives you a single final answer. This is a fork of [karpathy/llm-council](https://github.com/karpathy/llm-council). It adds a command-line council of coding agents, and it calls the web app's models through Netlify AI Gateway instead of OpenRouter.

You can run the council in two ways:

- The **web app** is a local, ChatGPT-style page for general questions. It uses models from Netlify AI Gateway.
- The **CLI council** answers questions about a git repository. It uses the Claude Code, Codex and Antigravity CLIs on your machine.

## How it works

1. **First opinions.** Every model answers the question on its own.
2. **Review.** Every model reviews and ranks all the answers. The answers are labeled "Response A", "Response B" and so on, so a model can't tell who wrote them.
3. **Final answer.** The chairman reads the answers and the reviews, and writes one answer.

You can read every answer and every review, not only the final answer.

## Default models

| Member | Web app | CLI council |
|---|---|---|
| Claude (chairman) | `claude-opus-5-6` | `claude:claude-opus-5-6` |
| GPT | `gpt-6.3-astra` | `codex:gpt-6.3-astra` |
| Gemini | `gemini-4-neon` | `agy:gemini-4-neon-high` |
| Grok | `grok-4.7` | none |

To change the web app's models, edit `COUNCIL_MODELS` and `CHAIRMAN_MODEL` in `backend/config.py`. Use the names from the [gateway's model list](https://api.netlify.com/api/v1/ai-gateway/providers). For the CLI council, pass `--members` and `--chairman`, or edit the defaults in `backend/cli.py`.

## Web app

### Set up

You need [uv](https://docs.astral.sh/uv/), [mise](https://mise.jdx.dev/), the [Netlify CLI](https://docs.netlify.com/api-and-cli-guides/cli-guides/get-started-with-cli/) and a Netlify team on a credit-based plan. You don't need any provider API keys, because Netlify bills the usage to your team's credits.

1. Install Node.js and pnpm at the versions in `mise.toml`, then the dependencies:

   ```bash
   mise trust && mise install
   uv sync
   (cd frontend && pnpm install)
   ```

2. Create a Netlify project and give it one production deploy. The [AI Gateway](https://docs.netlify.com/build/ai-gateway/overview/) is off until then. A placeholder page is enough, because the app itself runs only on your machine.

3. Link this checkout to the project:

   ```bash
   netlify login
   netlify link --id <project-id>
   ```

### Run

```bash
netlify dev:exec ./start.sh
```

Then open http://localhost:5173. Each conversation holds one question. Conversations are stored as JSON files in `data/conversations/`.

`netlify dev:exec` gives the backend a temporary gateway key, which expires after two hours. When the app reports a rejected key, restart it.

To run the two servers in separate terminals, start the backend with `netlify dev:exec -- uv run python -m backend.main`, and the frontend with `pnpm run dev` in `frontend/`.

## CLI council

The CLI council needs `uv` and the CLI of each member: `claude`, `codex` and `agy`. Each one uses its own sign-in, so you need no API key and no Netlify project.

```bash
uv run python -m backend.cli "Should the import step validate totals before or after dedup?" --repo ~/dev/myproject
uv run python -m backend.cli "Review this branch for correctness bugs." --repo ~/dev/myproject --diff-base main --out review.md
```

| Option | Default | Meaning |
|---|---|---|
| `--repo` | current directory | The git repository that members read |
| `--ref` | `HEAD` | The commit that members read |
| `--diff-base` | none | Also gives members the diff from this branch to `--ref` |
| `--members` | see [Default models](#default-models) | A comma-separated `kind[:model]` list that replaces the whole default list |
| `--chairman` | `claude:claude-opus-5-6` | One `kind[:model]` |
| `--timeout` | `900` | Seconds for each agent call |
| `--out` | stdout | The file for the Markdown transcript |

The kinds are `claude`, `codex` and `agy`. Without `:model`, a member uses its CLI's own default model.

The transcript holds the final answer, the aggregate ranking, every answer and every review. If a member fails or times out, the transcript says so and the council continues without it.

### What members can see and change

Each agent call runs in its own temporary copy of the repository, which is deleted afterwards. The copy is made with `git archive`, so it holds tracked files only. `.env`, ignored data and uncommitted edits never reach a model, and the copy has no `.git`. A timeout or Ctrl-C stops each agent together with its child processes.

**Everything in the copy, and the diff given with `--diff-base`, goes to each member's provider.**

Each CLI is limited in its own way:

- **Claude Code** gets only the `Read`, `Grep` and `Glob` tools and no MCP servers. It loads neither your settings nor the repository's, so hooks and helper commands from `.claude/settings.json` do not run. It has no allow rules, so in `dontAsk` mode it refuses reads outside the copy, and a deny rule covers your home directory.
- **Codex** runs under a permission profile that can read only the copy, the system paths its tools need and its own install directory. The profile denies the temp directories and turns off network access and web search.
- **Antigravity** gets session-only `--settings`. They select the default mode in place of `auto`, and deny file writes, reads under your home directory, shell commands, MCP tools and web page fetches. In headless mode it then refuses every read outside the copy too. Its copy leaves out `.agents`, `_agents`, `.agent` and `_agent`, because hooks and MCP servers defined there would run outside these rules.

Antigravity also has these known limits:

- No setting turns off its web search, so a search query can still carry repository text to Google Search.
- It can't see rules or skills that the repository keeps in the folders left out of its copy.
- A refused tool call ends its turn early, so the council counts that member as failed.
- It has no search tool without a shell, so it reads whole files, which is slower on large repositories.

## Development

```bash
uv run pytest
(cd frontend && pnpm run build)
```

The backend is FastAPI with httpx, and the frontend is React with Vite. `CLAUDE.md` has the technical notes.

## Credits

Andrej Karpathy wrote the original [llm-council](https://github.com/karpathy/llm-council) as a Saturday hack for [reading books together with LLMs](https://x.com/karpathy/status/1990577951671509438), and provides it as is, without support.
