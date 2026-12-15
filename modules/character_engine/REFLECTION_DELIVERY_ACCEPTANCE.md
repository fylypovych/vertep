# #539 offline reflection and Telegram delivery acceptance

Use synthetic private-chat updates, a disposable PostgreSQL schema, a fixed
UTC clock, and a fake private Text gateway/Telegram transport. Do not configure
a service bot, make a Telegram network call, or use real chat history. Run this
against the exact candidate SHA after applying its module migrations. Record
SHA, migration range, test commands, pass/skip counts, and any untested rows.
A local result does not qualify signed deployment or live bot delivery.

## Manual reflection

| Case | Expected observation |
| --- | --- |
| Authorized private chat, selected character, advanced mode, exact `/reflect` | Read the authorized trailing seven days of this dialogue from Characters #506 and dispatch one scoped private Text task. Return a committed response to the same sender and original message. |
| Default or explicit simple mode, ordinary conversation, or a command with an argument | No reflection task, evidence read, or consolidation. Normal dialogue is not a reflection trigger. |
| Group, edit, bot-originated or spoofed sender/chat, or no current character grant | No reflection task or evidence disclosure. A character selection or grant supplied in the update is not trusted. |
| Same-day rows from another peer, character, brand, or context; same-scope rows older than seven days or after the cutoff | None of these rows are supplied to the model. Include in-range evidence with a distinct marker to prove the fixture is not passing solely because it returns nothing. |
| Revoked/wrong-scope #506 grant before reading evidence; scope/mode changes while the worker is in flight | Fail closed. Re-read applicable authorization after generation, suppress output on stale authorization or mode epoch, and never write model output to canon. |
| Same Telegram message replayed after restart, or concurrent duplicate | No second reflection dispatch or private reply. The deduplication key is scoped, so a different private conversation cannot consume the same operation. |

The #506 memory service remains the source of truth. Canon and acquired
memory retain independent provenance; neither gets silently overwritten by
reflection. Assertions should distinguish private Text payloads from durable
CORE job metadata and diagnostics.

## Durable Telegram delivery

| Failure boundary | Expected observation after restart/replay |
| --- | --- |
| Pending durable output, before the first send is claimed | During the current authorized turn, use the encrypted staged reply and its original binding. If the process restarts, keep the metadata as uncertain and do not send a stale private reply without new authorization. |
| Send claimed, process stops before transport result is known | Leave the outcome uncertain; do not make a second send automatically. This may lose a reply that never reached Telegram, but avoids duplicating one that did. |
| Telegram transport consumed the send but the reply timed out, or the successful response could not be durably acknowledged | Treat as uncertain, not as success or as safely retryable. Only one transport invocation is permitted across replays/restarts. |
| Success durably recorded; update delivered again, including after process restart | No new send. The acknowledged outcome survives restart. |
| Two pollers race on the same queued reply | At most one may dispatch it; neither may reinterpret an unfinished claim as a confirmed failure. |
| Wrong bot namespace or wrong original chat/message id | No delivery to the unrelated route; synthetic test records the actual target of every transport invocation. |

Use failure injection at the transport/result and persistence boundaries, not
just duplicate inputs to the in-memory bot. Compare the durable status, poll
cursor, and transport call count on both sides of each restart. A definitely
not-sent error is distinct from an ambiguous one; do not infer certainty from
an HTTP timeout or from lack of an acknowledgment.

Before model processing, the deployed poller records an offset-only
processing marker. A crash before staging leaves an interrupted marker
for reconciliation and does not acknowledge the update on restart. A
redelivery remains subject to the Engine's durable no-replay reservation.
Once a reply is staged its payload is encrypted at rest; the network
boundary still cannot guarantee exactly-once Telegram delivery.
