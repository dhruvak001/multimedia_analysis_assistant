# Multimedia Analysis Assistant

Ask questions about your images, videos and audio, and check every answer against the
exact picture, frame or timestamp it came from.

## Run it

Needs Docker and a free [Gemini API key](https://aistudio.google.com/apikey). Use your own
key; none is included.

```bash
git clone https://github.com/dhruvak001/multimedia_analysis_assistant.git && cd multimedia_analysis_assistant
```

```bash
GEMINI_API_KEY=your-key docker compose up --build
```

Then open http://localhost:3000. To avoid typing the key each time, copy `.env.example` to
`.env`, put the key there, and run `docker compose up --build`. The first build takes a few
minutes.

A missing or rejected key is reported on screen before you upload anything. To look around
without a key, set `LLM_PROVIDER=mock`: the app runs, but nothing is really analysed and
the screen says so.

## Features

- Upload many files at once; they process in the background with per-file progress.
- Ask about one file, a selection, or everything, across media types.
- Each claim links to evidence: open the image, or play the video or audio from that moment.
- Follow-ups work; ambiguous questions get a clarifying question; unsupported ones get
  "I couldn't determine that".
- History survives restarts. Deleting and exporting wait for your approval.
- The same capabilities are exposed to external tools over MCP.

Supported: JPEG, PNG, WEBP; MP4, MOV, WEBM, MKV; MP3, WAV, M4A, AAC, OGG, FLAC.

## Architecture

```mermaid
flowchart LR
  B[Next.js app] -->|same-origin| P[Proxy] --> A[FastAPI]
  C[MCP client] --> S[MCP server]
  A --> V[Service layer]
  S --> V
  A -->|job| R[(Redis)] --> W[Worker: FFmpeg + extraction]
  V --> G[LangGraph agent] --> DB[(MongoDB)]
  W --> DB
  G --> M[Gemini]
  W --> M
```

[Design and architecture](docs/DESIGN.md) covers the media-processing workflow, the agent
graph, retrieval, citation checks, what MongoDB and Redis hold, the trade-offs, latency
controls and measured results.

| Path | Responsibility |
|---|---|
| `backend/app/api` | HTTP routes, limits, error format |
| `backend/app/services` | Ingestion, media pipelines, retrieval, questions, approvals, queue |
| `backend/app/services/llm` | Model interfaces, the Gemini adapter and the no-key stand-in |
| `backend/app/agent` | LangGraph graph, tools, citation checks |
| `backend/app/mcp` | MCP server over the same services |
| `backend/app/workers` | Background ingestion |
| `backend/app/db` | All MongoDB access |
| `frontend` | Web app and server-side API proxy |

## Try it

Add the files in `sample_data/` (their true contents and times are in `ground_truth.json`),
then:

1. "What is the budget according to the recording and the whiteboard? Do they match?"
2. Click a source to play it from the cited moment.
3. "In which video does someone in a blue shirt come in, and when?"
4. "What do they do after that?"
5. "What colour is the helicopter?" (it should decline)
6. In a new conversation with the two videos: "What is happening in that video?" (it should
   ask which one)
7. "Delete this conversation" (it should wait for approval)
8. Reload, open a source and choose **Select original files**.

## Your media and your key

- Original files are **never written to a database or object store**. They sit in a
  memory-backed volume until processed.
- Images, sampled video frames and audio **are sent to Google Gemini**. On the free tier
  Google may use that content and people may review it; do not upload private material.
- Kept: descriptions, transcripts, embeddings, questions, answers and 512 px previews
  (disable previews with `STORE_THUMBNAILS=false`).
- The key stays on the server. The browser never receives it.

## MCP

Streamable HTTP at `http://localhost:8001/mcp`. For a client that launches a process, run
`python -m app.mcp.server --stdio` from `backend/`.

```json
{ "mcpServers": { "multimedia-assistant": {
    "type": "http", "url": "http://localhost:8001/mcp",
    "headers": { "Authorization": "Bearer <MCP_API_KEY>" } } } }
```

| Tool | Arguments |
|---|---|
| `list_conversations` | |
| `create_conversation` | `title` |
| `list_media` | `conversation_id` |
| `search_media`, `search_video_frames` | `conversation_id`, `query`, `media_ids?`, `limit?` |
| `get_transcript` | `media_id`, `start_seconds?`, `end_seconds?` |
| `ask_question` | `conversation_id`, `question`, `media_ids?` |
| `get_evidence` | `evidence_id` |
| `delete_conversation`, `delete_media` | returns `approval_required` |
| `get_approval_status` | `approval_id` |

Full schemas are published through `tools/list`. There is deliberately no tool to approve.
The `Authorization` header is needed only if you set `MCP_API_KEY`.

A working external client is [`scripts/mcp_client_example.py`](scripts/mcp_client_example.py).
With files already added:

```bash
docker compose exec -e MCP_URL=http://mcp:8001/mcp api python /srv/examples/mcp_client_example.py "Who owns the testing plan?"
```

## Configuration

Everything is an environment variable with a safe default; see
[`.env.example`](.env.example). Only `GEMINI_API_KEY` is required. Common ones:
`API_KEY` and `MCP_API_KEY` (protect the API and MCP), `WEB_PORT`, `ALLOWED_HOSTS`,
`MAX_UPLOAD_MB`, `VIDEO_FRAME_INTERVAL_SECONDS`, `VIDEO_MAX_FRAMES`.

## Tests and evaluation

Backend tests run against real MongoDB, Redis and FFmpeg with scripted models, so they need
no key or quota:

```bash
docker compose --profile test run --rm --build tests
```

Frontend tests and type check:

```bash
cd frontend && npm ci && npm run typecheck && npm test
```

The evaluation asks known-answer questions about `sample_data/` through the running app on
your key, and reports each case: behaviour, expected words, cited files, timestamps,
whether citations resolve, and latency. It uses roughly 30 to 40 free-tier requests.

```bash
cd backend && pip install -r requirements-dev.txt && python -m evaluations.run_eval
```

## Known limitations and next steps

- Speech only: no environmental sounds or emotion. Speakers are not matched to faces.
- Very short events with little visual change can be missed.
- A verified citation is real and consistent, not proof that it supports the claim.
- Vector search is in memory and suits thousands of segments.
- No user accounts: anyone who can reach the app sees every conversation and can approve.
  Ports bind to `127.0.0.1`.
- Free-tier rate limits can pause processing for up to a minute at a time.

Next: an evaluation set from real footage, an entailment check, a vector database,
object-storage upload for large files, and user accounts.
