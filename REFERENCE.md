# Reference: LiveKit agent-to-agent handoff on a live call

The details behind this example. To set it up and run it, start with the [README](./README.md).

## How it works

```
Caller picks up
      ↓
TriageAgent: "Hi! What can I help you with?"
Caller: "I have a question about my invoice"
      ↓
TriageAgent calls transfer_to_billing()
  → returns BillingAgent(chat_ctx=...)
      ↓
BillingAgent takes over seamlessly
BillingAgent: "Hi, I'm the billing specialist. Can I get your account ID?"
      ↓
Caller: "Actually I have a technical issue too"
      ↓
BillingAgent calls handoff_to_triage()
  → returns TriageAgent(...)
      ↓
TriageAgent re-routes to SupportAgent
```

The agent hierarchy is a star, not a chain — every specialist returns to triage
rather than transferring sideways:

```
TriageAgent  (entry point)
├── SalesAgent       → new accounts, pricing, demos
├── BillingAgent     → invoices, payments, refunds
└── SupportAgent     → technical issues, configuration
```

Three things happen in sequence when you run the sample. The worker registers
with LiveKit under the name `agent-handoff` and waits. `make_call.py` creates an
agent dispatch for a room, passing the destination number as job metadata. The
worker's `entrypoint` starts an `AgentSession` with `TriageAgent` as the first
agent, then calls `create_sip_participant` with `wait_until_answered=True`, so
the Vobiz trunk dials out and the coroutine only returns once the callee has
picked up. From that moment the session is live and `TriageAgent.on_enter()`
speaks the greeting.

### The handoff mechanism

This is the whole point of the sample. A tool that returns an `Agent` is a
handoff; a tool that returns a string is an ordinary tool call. From
`agent.py`:

```python
@llm.function_tool(description="Transfer caller to the Billing team.")
async def transfer_to_billing(self, context: RunContext[CallerInfo]) -> tuple:
    context.userdata.intent = "billing"
    context.userdata.handoff_count += 1
    return BillingAgent(chat_ctx=self.chat_ctx.copy(exclude_instructions=True)), "Transferring to Billing"
```

Read that return value carefully, because both halves matter:

- **The `Agent` instance** is the handoff. LiveKit sees an `Agent` come back
  from a tool and makes it the session's active agent. There is no
  `session.switch_to()` call anywhere in this repo — returning the object *is*
  the API.
- **The trailing string** is the transition utterance. Returning a
  `(Agent, str)` tuple lets the outgoing agent say one last line before the
  incoming agent's `on_enter()` fires, which is what stops the transfer sounding
  like a dropped call. A tool may also return the `Agent` alone, as
  `handoff_to_triage` does:

```python
@llm.function_tool(description="Return caller to triage for sales or technical issues.")
async def handoff_to_triage(self, context: RunContext[CallerInfo]) -> Agent:
    context.userdata.handoff_count += 1
    context.userdata.notes.append("Returned from Billing to Triage")
    return TriageAgent(chat_ctx=self.chat_ctx.copy(exclude_instructions=True))
```

- **`chat_ctx.copy(exclude_instructions=True)`** is what the new agent starts
  with. It carries the conversation transcript forward and strips the outgoing
  agent's system prompt, so `BillingAgent` knows the caller's name and what they
  just asked, but is not simultaneously being told it is a receptionist.

Because the LLM chooses whether to call `transfer_to_billing`, routing is a
prompt-level decision. `TriageAgent`'s instructions list which team owns which
kind of question, and the tool descriptions carry the rest of the signal.

### What survives a handoff, and what does not

| Carries across | Mechanism | Notes |
|---|---|---|
| Conversation transcript | `chat_ctx.copy(exclude_instructions=True)` passed to the new agent's constructor | Explicit — an agent constructed without `chat_ctx` starts blank |
| Caller name, intent, account ID, handoff count, notes | `session.userdata`, a `CallerInfo` dataclass typed onto `AgentSession[CallerInfo]` | Lives on the session, so it is shared by every agent automatically |
| The audio session and the SIP leg | `AgentSession` and the SIP participant are per-room, not per-agent | The call is never re-dialled; the caller hears no interruption |
| STT, LLM, TTS and VAD | Configured once on `AgentSession` in `entrypoint` | All four agents share one voice and one model |

| Does not carry across | Why |
|---|---|
| The outgoing agent's system prompt | `exclude_instructions=True` strips it; the incoming agent's own `instructions` replace it |
| The outgoing agent's tools | Tools are declared per `Agent` subclass, so `collect_account_id` only exists while `BillingAgent` is active |
| Any per-agent Python attributes | Each handoff constructs a new instance; nothing but `chat_ctx` is passed in |

`session.userdata` is the escape hatch for anything that must outlive the
transfer:

```python
@dataclass
class CallerInfo:
    name: Optional[str] = None
    intent: Optional[str] = None
    account_id: Optional[str] = None
    handoff_count: int = 0
    notes: list[str] = field(default_factory=list)
```

It is reachable from any tool through `context.userdata` and from any agent
through `self.session.userdata` — which is how every specialist's `on_enter()`
can greet the caller by the name triage collected.

## Architecture

| File | Responsibility |
|---|---|
| `agent.py` | The whole agent application: the `CallerInfo` state dataclass, the four `Agent` subclasses and their tools, and the `entrypoint` that builds the `AgentSession` and places the SIP call. Run as `python agent.py start`. |
| `make_call.py` | Standalone dispatcher. Creates a LiveKit agent dispatch for a freshly named room with the destination number in the job metadata, which is what triggers the outbound leg. |
| `.env.example` | Template for the seven environment variables the sample reads. Copy to `.env`. |
| `requirements.txt` | Pinned floor versions for `livekit-agents`, `livekit-api`, and the OpenAI, Deepgram, Silero and noise-cancellation plugins. |
| `.gitignore` | Excludes `.env`, virtualenvs, and caches. |
| `LICENSE` | MIT. |

### The agents

| Agent | Role | Entered when | Tools it owns |
|---|---|---|---|
| `TriageAgent` | Front door. Greets, records the caller's first name, works out the intent, and routes. Also the return point from every specialist. | Session start, and again on any `handoff_to_triage()` | `record_name`, `transfer_to_sales`, `transfer_to_billing`, `transfer_to_support` |
| `SalesAgent` | New accounts, pricing plans, package comparisons, demo scheduling, feature questions. Asks qualifying questions. | Triage calls `transfer_to_sales()` — new accounts, pricing, demos | `handoff_to_triage` |
| `BillingAgent` | Invoice questions and discrepancies, payment methods, refunds (its prompt states a 30-day window), subscription upgrades and downgrades. Verifies the account ID first. | Triage calls `transfer_to_billing()` — invoices, payments, refunds | `collect_account_id`, `handoff_to_triage` |
| `SupportAgent` | Configuration and setup, connectivity and call-quality problems, SIP/API/SDK integration questions, bug reports and escalations. Troubleshoots methodically. | Triage calls `transfer_to_support()` — technical issues, configuration | `handoff_to_triage` |

Specialists do not transfer to each other. To get from support to billing the
caller goes back through triage, which re-routes — and because `handoff_count`
is greater than zero on the way back, `TriageAgent.on_enter()` welcomes the
caller back instead of asking for their name again.

### The media pipeline

Configured once in `entrypoint` and shared by all four agents:

| Stage | Component |
|---|---|
| Speech to text | Deepgram `nova-3`, `language="multi"` |
| Language model | OpenAI `gpt-4o-mini` |
| Text to speech | OpenAI `tts-1`, voice `alloy` |
| Voice activity detection | Silero VAD |
| Noise cancellation | `noise_cancellation.BVCTelephony()` — the telephony-tuned profile, appropriate for 8 kHz PSTN audio |

## Running it

### Step 1 — Start the agent worker

```bash
python agent.py start
```

You should see the worker register:

```
INFO  registered worker  agent_name=agent-handoff
```

Leave this terminal running; it is where every log line from the call appears.

### Step 2 — Place a call

In a second terminal, with the same virtual environment active:

```bash
python make_call.py --to +15550003333
```

`make_call.py` prints the agent name, the destination, and the generated room
name before dispatching:

```
Agent  : agent-handoff
Calling: +15550003333
Room   : agent-handoff-15550003333-4821
--------------------------------------------------
Dispatched — ID: AD_xxxxxxxxxxxx
Agent is dialing. Watch the agent terminal for logs.
```

The number must be E.164 and must start with `+`; the script rejects anything
else before it contacts LiveKit. The agent name is fixed to `agent-handoff` in
the script and must match the `agent_name` in `WorkerOptions`.

### Step 3 — Watch the worker terminal

```
INFO  Room: agent-handoff-15550003333-4821
INFO  Dialing +15550003333 …
INFO  Call answered — TriageAgent on_enter() will fire.
INFO  Caller name: Rahul
INFO  Account ID recorded: ACC-12345
```

`Dialing …` appears before the phone rings; `Call answered` only appears once
the callee picks up, because `wait_until_answered=True` blocks until then.

### Step 4 — Trigger the handoffs

Say these on the call and watch the personas change:

| Say this | What happens |
|---|---|
| "I want to know about pricing" | `TriageAgent` → `SalesAgent` |
| "I have a billing question" | `TriageAgent` → `BillingAgent` |
| "My integration isn't working" | `TriageAgent` → `SupportAgent` |
| "Actually, I need billing" (while in Support) | `SupportAgent` → `TriageAgent` → `BillingAgent` |

Give your name when triage asks for it, then check that the specialist greets
you by that name — that is `session.userdata` crossing the boundary. Ask the
billing agent something before giving an account ID and it should ask for one
first.

### Inbound calls

If the worker receives a job without `phone_number` in its metadata it logs
`Inbound call — TriageAgent on_enter() will fire.` and skips the dial step, so
the same code path serves a call arriving on a Vobiz number once you point an
inbound trunk and dispatch rule at this agent.

## Handoff reference

### Tool surface

| Agent | Tool | Return type | Effect |
|---|---|---|---|
| `TriageAgent` | `record_name(name)` | `str` | Sets `userdata.name`, logs it, returns an acknowledgement the LLM speaks. Not a handoff. |
| `TriageAgent` | `transfer_to_sales()` | `(Agent, str)` | Sets `intent="sales"`, increments `handoff_count`, hands to `SalesAgent` saying "Transferring to Sales". |
| `TriageAgent` | `transfer_to_billing()` | `(Agent, str)` | Sets `intent="billing"`, increments `handoff_count`, hands to `BillingAgent` saying "Transferring to Billing". |
| `TriageAgent` | `transfer_to_support()` | `(Agent, str)` | Sets `intent="support"`, increments `handoff_count`, hands to `SupportAgent` saying "Transferring to Support". |
| `BillingAgent` | `collect_account_id(account_id)` | `str` | Sets `userdata.account_id`, logs it, returns a confirmation. Not a handoff. |
| `SalesAgent` / `BillingAgent` / `SupportAgent` | `handoff_to_triage()` | `Agent` | Increments `handoff_count`, appends a note such as `"Returned from Billing to Triage"`, and returns a fresh `TriageAgent`. |

### Session state fields

| Field | Type | Written by |
|---|---|---|
| `name` | `Optional[str]` | `TriageAgent.record_name` |
| `intent` | `Optional[str]` | The three `transfer_to_*` tools |
| `account_id` | `Optional[str]` | `BillingAgent.collect_account_id` |
| `handoff_count` | `int` | Every transfer and every handback |
| `notes` | `list[str]` | Each `handoff_to_triage`, one line per return |

### Adding a specialist

1. Create the agent class — constructor, `on_enter()`, and a way back to triage:

```python
class HRAgent(Agent):
    def __init__(self, chat_ctx=None):
        kwargs = {"chat_ctx": chat_ctx} if chat_ctx else {}
        super().__init__(
            instructions="You handle HR queries — payroll, leaves, policies.",
            **kwargs,
        )

    async def on_enter(self):
        await self.session.generate_reply(
            instructions="Introduce yourself as HR and ask what they need."
        )

    @llm.function_tool(description="Return to triage.")
    async def handoff_to_triage(self, context: RunContext[CallerInfo]) -> Agent:
        context.userdata.handoff_count += 1
        return TriageAgent(chat_ctx=self.chat_ctx.copy(exclude_instructions=True))
```

2. Add the matching transfer tool to `TriageAgent`:

```python
@llm.function_tool(description="Transfer caller to HR.")
async def transfer_to_hr(self, context: RunContext[CallerInfo]) -> tuple:
    context.userdata.intent = "hr"
    context.userdata.handoff_count += 1
    return HRAgent(chat_ctx=self.chat_ctx.copy(exclude_instructions=True)), "Transferring to HR"
```

3. Mention the new team in `TriageAgent`'s instructions so the model knows the
   route exists. The tool description alone is often enough, but the routing
   list in the prompt is what makes it reliable.

### LiveKit references

- [Agent handoffs — tool handoff](https://docs.livekit.io/agents/logic/agents-handoffs/#tool-handoff)
- [`RunContext`](https://docs.livekit.io/reference/python/livekit/agents/)
- [`ChatContext.copy`](https://docs.livekit.io/reference/python/livekit/agents/llm/)
