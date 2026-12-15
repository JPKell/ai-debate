# Contracts: ai-debate

## Objects owned and read

Debates, messages, compactions, custom prompts and preferences are private to ai-debate.
No shared object schema or cross-app consumer is added by this migration. Owner access is
always checked before returning a snapshot, SSE stream or export. Identifiers are UUIDv7;
legacy IDs map to them in the private migration report.

## Events sent

| NATS subject | Trigger | Data |
|---|---|---|
| `suite.ai-debate.debate.created` | Create or fork a debate | Empty |
| `suite.ai-debate.debate.updated` | Update settings, runtime, transcript or compaction | Empty |
| `suite.ai-debate.debate.deleted` | Delete a debate | Empty |

Envelopes follow `suite.event/1`: source `ai-debate`, sensitivity `s2`, actor's issuer sub,
subject type `debate`, UUIDv7 id and monotonically increasing version. They contain no title,
scene, transcript, thinking, summary or credentials. Domain rows and outbox entries commit
in the same transaction; the shared relay handles at-least-once delivery. Consumers must
not assume private `debate` is a registered shared object. A future shared schema requires
an upstream standards decision first.

Events read: none. Durable consumers: none. Readiness checks outbox age when NATS is enabled.

## HTTP and streaming

[OpenAPI](api/openapi.json) defines `/api/v1` routes. Authentication, CSRF and error envelopes
come from the installed suite packages. Lists expose opaque cursors; history sorts by last
update, then identity. Export offers Markdown/JSON, thinking and statistic toggles.

SSE events preserve the previous app's contract: `snapshot`, `status`, `turn_start`,
`thinking_delta`, `content_delta`, `turn_meta`, `turn_complete`, `message`, `compaction`,
`error` and `ping`. Reconnect replaces the active buffer and reloads durable messages;
message IDs prevent duplicates. Private thinking is available only to the owner and never
enters another model's conversation history. Moderator/narrator turns do not consume the
A/B turn limit. The server enforces one active debate globally in its single worker.
