# Design and architecture

**The problem:** answer questions about a set of images, videos and audio files, and let a
person check every answer against the exact picture or moment it came from.

**The stance:** the model proposes, code decides. Models describe, transcribe, plan and
write. Deterministic code controls what they can see, what they may cite, and what may
change.

## System

```mermaid
flowchart LR
  B[Next.js app] -->|same-origin| P[Proxy<br/>holds API key]
  P --> A[FastAPI]
  C[External MCP client] --> S[MCP server]
  A --> V[Service layer]
  S --> V
  A -->|staged file| T[(tmpfs)]
  A -->|job| R[(Redis)]
  R --> W[Worker: ffmpeg + extraction]
  T --> W
  V --> G[LangGraph agent]
  G --> DB[(MongoDB)]
  W --> DB
  G --> M[Gemini]
  W --> M
```

The web API and the MCP server call one service layer, so behaviour cannot drift between
them. Ingestion runs in a separate worker so slow media never blocks a request.

## Ingestion: spend model calls only where they add information

| Input | Pipeline |
|---|---|
| Image | Decode and strip metadata, one vision call returning structured fields, embed |
| Video | One ffmpeg pass (interval + scene changes), drop frames where too few pixels changed, describe the rest six per call; transcribe the audio track in parallel |
| Audio | Skip if silent, transcribe with word timestamps, group into chunks of at most 15 s |

- **Frames are filtered by changed-pixel fraction**, not a whole-image hash, because a
  person walking through a doorway changes only a small region.
- A frame's time range lasts until the next distinct frame, so "when" questions get a span.
- **Same bytes, same pipeline, no model calls:** results are reused by content hash.
- Originals live in a memory-backed volume only until processed. What remains is text,
  embeddings and small previews.
- Jobs use Redis Streams. A running job is kept alive by its worker; an abandoned one is
  taken over by another; a timed-out one is marked failed.

## The agent

```mermaid
flowchart TD
  L[load context] --> U[understand]
  U -->|ambiguous| Q([ask])
  U -->|delete / export| I[pause for approval] --> E[execute or cancel]
  U --> K{cached?}
  K -->|no| R[retrieve] --> W[write claims] --> C{citations hold?}
  R -->|nothing| X([abstain])
  C -->|no: retry once| W
  C -->|insufficient: widen once| R
  C -->|yes| D([answer])
  K -->|yes| D
```

- **One planning call, not an open tool loop.** It resolves references, chooses up to four
  typed tools and decides whether to ask. A question normally costs two model calls and one
  embedding, and latency is predictable.
- **Invariants are enforced after the model.** Unknown file aliases are dropped, a user's
  file selection cannot be escaped, and "that video" with several candidates and no history
  is always asked about, even if the model guessed.
- **Approval is a real pause.** `interrupt()` with a MongoDB checkpointer, so a pending
  request survives a restart. A decision is claimed atomically. MCP exposes no approve tool.

## Retrieval and grounding

Cosine similarity and MongoDB's text index are fused by reciprocal rank, filtered by a
relative relevance floor, de-duplicated, and capped per file. Summaries and comparisons
instead sample every file evenly, so one long file cannot crowd out the others. Vectors are
ranked in application memory behind a `RetrievalIndex` interface.

The model returns claims with evidence ids. A claim is dropped if it cites something that
was not retrieved, quotes words that are not there, or states a time outside its evidence.
Internal aliases are replaced with file names.

This proves a citation is **real and consistent**, not that it **entails** the claim. That
is why every citation opens the source.

## Data

| Store | Holds |
|---|---|
| MongoDB | Conversations, messages with structured citations, media, segments with embeddings and time ranges, previews, approvals, paused agent state |
| Redis | Job queue, query-embedding and answer caches, request de-duplication, per-conversation lock, rate limits, worker heartbeat |

## Decisions and their costs

| Decision | Why | Cost |
|---|---|---|
| Sample and describe frames rather than send whole video to a model | Cheap, timestamped, re-usable evidence | Very short, low-change events can be missed |
| Text descriptions as the searchable form | One index for all media types; readable evidence | Detail not described cannot be found |
| In-memory vector ranking | Local MongoDB has no vector search | Suits thousands of segments, not millions |
| Whole answer after verification, progress streamed | Never show an unverified claim | No token streaming |
| Gemini only | One key covers vision, speech and embeddings, with a free tier | A second vendor needs three small classes |

## Security and failure handling

Only listed host names are served (blocks DNS rebinding); the proxy rejects cross-site
writes; the API key is checked before an upload body is read; ffmpeg may read only local
files; file content is treated as data and cannot trigger actions; logs carry ids and
timings, never content. A wrong key is reported at start-up, rate limits are waited out
with the reason shown, and a used-up daily quota is named as such.

## Measured

Gemini `3.5-flash-lite` (free tier), Apple M4, the six files in `sample_data/`.

- **Known-answer evaluation, 13 cases:** first run 11/13. One miss was a guessed "that
  video" (fixed in code); the other was an unclear drawing in the sample data (redrawn).
  Second run 13/13.
- **Question latency:** median about 2 s. Free-tier rate limits caused occasional waits of
  40 to 50 s.
- **Timestamps:** for the speech and room-entry questions, cited start times were within
  0.1 s of the truth and speech end times within 1 s.
- **Processing:** images 1.5 to 3.3 s; a 30 s video about 14 s and a 36 s recording about
  11 s, mostly transcription.

The set is small and synthetic (drawn pictures, synthesised voices). It shows the pipeline
works end to end; it is **not** an accuracy figure for real footage.

## Limits and next steps

No sound-event or emotion recognition; speakers are labelled only as the transcriber
returns them and are not matched to faces; no identity tracking across files; no user
accounts; no bounding boxes. Next: an evaluation set from real footage, an entailment check,
a vector database, object-storage direct upload for large files, and accounts.
