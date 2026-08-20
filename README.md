# Vobiz + LiveKit — Agent-to-Agent Handoff

A Python sample that runs a multi-agent voice assistant over a real phone call: [Vobiz](https://vobiz.ai) SIP trunking carries the call, and LiveKit's native tool-handoff pattern lets the LLM pass control to a specialist sub-agent by returning an `Agent` instance from a `@function_tool`.

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/downloads/)
[![Docs](https://img.shields.io/badge/Docs-docs.vobiz.ai-0A7CFF.svg)](https://docs.vobiz.ai)

---

## Overview

Most voice-agent samples give you one agent with one system prompt. That works
until the prompt has to cover sales pitches, refund policy, and SIP
troubleshooting at the same time — at which point the model starts blending
personas, forgetting policy, and answering billing questions with marketing copy.

This repository takes the other approach: several small agents, each with a
narrow system prompt and its own tools, and a router that decides which one
should be holding the conversation. The switch happens mid-call, on a live
phone line, without dropping the audio session or losing what the caller has
already said. A `TriageAgent` answers, collects a name and an intent, and then
hands the caller to `SalesAgent`, `BillingAgent`, or `SupportAgent`. Each
specialist can hand back for re-routing.

The handoff itself is LiveKit's native mechanism, not something this sample
invents: an agent's `@function_tool` returns an `Agent` instance, and the
framework swaps the active agent for the returned one. The LLM decides when
that happens by choosing to call the tool, so routing is driven by what the
caller actually says rather than by DTMF menus or keyword matching.

Vobiz supplies the telephony. An outbound SIP trunk places the call to a real
number and bridges the PSTN leg into the LiveKit room, so everything you hear
is what a customer would hear. By the end you have a worker you can dial into,
four agents you can trigger by voice, and a shared state object that survives
every transfer.

## What you can build with it

- **A voice front door for a support organisation** — one number that answers,
  identifies why the caller is ringing, and routes to the team that owns the
  question, without an "press 1 for sales" menu.
- **Tiered qualification for outbound sales** — dial a lead list, let the triage
  agent qualify, and hand warm prospects to a sales-specific prompt with its own
  tone and its own tools.
- **A billing line with verification built in** — the billing specialist asks for
  an account ID and records it through a tool before it will discuss anything,
  which keeps the verification step out of the prompt's good intentions and into
  code.
- **Escalation paths for a technical helpdesk** — a support persona that
  troubleshoots methodically and returns the caller to triage the moment the
  question turns out to be commercial.
- **A template for domain specialists in any vertical** — clinics routing to
  scheduling, pharmacy, and records; logistics routing to tracking, claims, and
  bookings. The pattern is the same; only the agent classes change.
- **An experiment bed for prompt scoping** — because each persona is a separate
  class, you can change one specialist's instructions and measure the effect
  without touching the rest of the call flow.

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

## Prerequisites

- **Python 3.10 or newer.** `livekit-agents` 1.5 requires it.
- **A LiveKit Cloud project** (or a self-hosted LiveKit server) with an API key
  and secret. You will need the `wss://` project URL.
- **A Vobiz account with an outbound SIP trunk.** You need the trunk's SIP
  domain and the LiveKit outbound trunk ID (`ST_…`) created against it. See the
  [Vobiz SIP trunking docs](https://docs.vobiz.ai).
- **An OpenAI API key** — used for both the LLM and TTS in this sample.
- **A Deepgram API key** — used for STT.
- **A destination phone number in E.164 format** that you are entitled to call.

No public tunnel is required: the worker connects outbound to LiveKit and the
media path runs through LiveKit and the Vobiz trunk, so nothing needs to be
reachable from the internet.

## Setup

1. **Clone the repository and enter it.**

   ```bash
   git clone https://github.com/vobiz-ai/Vobiz-Livekit-Agent-to-Agent-Handoff-Example.git
   cd Vobiz-Livekit-Agent-to-Agent-Handoff-Example
   ```

2. **Create and activate a virtual environment.**

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\activate
   ```

3. **Install the dependencies.**

   ```bash
   pip install -r requirements.txt
   ```

4. **Create your `.env` from the template.**

   ```bash
   cp .env.example .env
   ```

5. **Fill in `.env`** with your LiveKit, OpenAI, Deepgram and Vobiz values. See
   [Configuration](#configuration) for what each one does.

6. **Download the Silero VAD model weights** so the first call does not stall
   while they fetch.

   ```bash
   python -m livekit.agents download-files
   ```

## Configuration

Every variable below is read from `.env`, which `agent.py` and `make_call.py`
both load with `load_dotenv(".env")`. Keep `.env` out of version control — it is
already in `.gitignore`.

| Variable | Required | Default | Description |
|---|---|---|---|
| `LIVEKIT_URL` | Yes | — | Your LiveKit project's WebSocket URL, e.g. `wss://your-project.livekit.cloud`. Read by the agents CLI and explicitly by `make_call.py`. |
| `LIVEKIT_API_KEY` | Yes | — | LiveKit API key. Authenticates both the worker registration and the dispatch call. |
| `LIVEKIT_API_SECRET` | Yes | — | LiveKit API secret, paired with the key above. |
| `OPENAI_API_KEY` | Yes | — | Used by `openai.LLM(model="gpt-4o-mini")` and `openai.TTS(model="tts-1", voice="alloy")`. Read by the plugin from the environment. |
| `DEEPGRAM_API_KEY` | Yes | — | Used by `deepgram.STT(model="nova-3", language="multi")`. Read by the plugin from the environment. |
| `OUTBOUND_TRUNK_ID` | Yes for outbound calls | — | The LiveKit outbound SIP trunk ID (`ST_…`) backed by your Vobiz trunk. Passed as `sip_trunk_id` to `create_sip_participant`. Without it the worker still starts and can serve inbound calls, but dialling out fails. |
| `VOBIZ_SIP_DOMAIN` | No | `""` | Your Vobiz SIP domain, e.g. `your-account.sip.vobiz.ai`. Loaded into the module-level `SIP_DOMAIN` constant for reference; the outbound path in this sample addresses the trunk by ID, so the domain is informational here. |

`make_call.py` fails fast and prints a clear error if `LIVEKIT_URL`,
`LIVEKIT_API_KEY` or `LIVEKIT_API_SECRET` is missing.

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

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `make_call.py` prints `ERROR: Phone number must start with + (E.164 format)` | The `--to` value is missing the country prefix | Pass a full E.164 number, e.g. `--to +15550003333` |
| `make_call.py` prints `ERROR: Missing LIVEKIT_URL / LIVEKIT_API_KEY / LIVEKIT_API_SECRET in .env` | No `.env`, or it is not in the directory you ran the command from | `cp .env.example .env`, fill it in, and run the script from the repository root — `load_dotenv(".env")` resolves relative to the working directory |
| Dispatch succeeds but nothing happens and the worker terminal stays silent | No worker is registered under `agent-handoff`, or it registered against a different LiveKit project | Confirm `python agent.py start` is running and that both terminals share the same `LIVEKIT_URL`, key and secret. `AGENT_NAME` in `make_call.py` must match `agent_name` in `WorkerOptions` |
| Worker logs `Dialing …` then raises from `create_sip_participant` | `OUTBOUND_TRUNK_ID` is empty, wrong, or the trunk cannot route the destination | Check the `ST_…` ID against your LiveKit SIP configuration and confirm the Vobiz trunk is authorised for that destination |
| The call connects but the agent never speaks | the greeting from `on_enter()` is blocked on VAD or model start-up | Confirm you ran `python -m livekit.agents download-files` so the Silero weights are cached locally, and check `OPENAI_API_KEY` is set — TTS failures surface in the worker log |
| The caller is transcribed but the agent answers nothing sensible | `DEEPGRAM_API_KEY` missing or the STT stream is erroring | Look for Deepgram errors in the worker log; the `nova-3` multi-language model needs a key with access to it |
| The specialist greets the caller as "there" instead of by name | `record_name` was never called, so `userdata.name` is still `None` | Give a name when triage asks; the `on_enter()` greeting falls back to `"there"` by design |
| Handoff happens but the specialist re-asks something already answered | The transfer tool was called without `chat_ctx` | Every handoff must pass `chat_ctx=self.chat_ctx.copy(exclude_instructions=True)`; an agent constructed with no `chat_ctx` starts with an empty transcript |
| The LLM keeps answering billing questions itself instead of transferring | The tool description or the routing list in `TriageAgent`'s instructions is too vague | Sharpen the `description=` on the transfer tool and name the team explicitly in the instructions |
| Choppy or echoing audio on the PSTN leg | Wrong noise-cancellation profile for telephony | Keep `noise_cancellation.BVCTelephony()` in `RoomInputOptions` — it is the profile tuned for narrowband call audio |

## Security notes

- **`.env` holds five secrets** — the LiveKit API secret, the OpenAI key, the
  Deepgram key, and the trunk identifiers. It is git-ignored; keep it that way,
  and use your platform's secret manager rather than a file when you deploy.
- **Transcripts leave your process.** Caller audio goes to Deepgram and the
  transcript goes to OpenAI. Whatever the caller says on this line is subject to
  those providers' data-handling terms.
- **`session.userdata` is call-scoped and in memory.** Names and account IDs
  live only for the duration of the call and are not written anywhere, which is
  a sensible default — if you add persistence, treat those fields as personal
  data.
- **The logs print caller data.** `record_name` and `collect_account_id` both
  log their argument at INFO level. Redact or lower the level before you ship
  anything to a shared log sink.
- **`collect_account_id` records, it does not verify.** The billing prompt asks
  for an account ID before discussing details; a prompt is not an authorisation
  check. Add a real lookup against your own system before exposing account data.
- **Outbound calling is regulated.** Consent, calling hours, disclosure that the
  caller is speaking to an automated system, and recording notices are all your
  responsibility in the destinations you dial.

## Roadmap

> Planned improvements to this example. Ideas and pull requests are welcome —
> open an issue to discuss anything here.

- [ ] Recover gracefully when a handoff fails — a specialist that raises during
      construction currently leaves the caller with whichever agent was
      speaking; a fallback back to triage with an apology would be kinder.
- [ ] Drive the agent roster from a registry rather than hardcoding four classes
      and three transfer tools, so adding a team is one entry instead of two
      edits in two places.
- [ ] Allow direct specialist-to-specialist transfer for the common pairs, so a
      support-to-billing move does not need a triage round-trip.
- [ ] Emit per-agent metrics — time spent with each specialist, handoff latency,
      transfers per call — alongside the existing `handoff_count`.
- [ ] Persist `CallerInfo` at the end of the call and surface `notes` as a
      post-call summary; today both are discarded when the session ends.
- [ ] Add tests: unit tests for the tool return contracts and a scripted
      conversation harness that asserts the expected routing.
- [ ] Package a container image and a worker deployment recipe so the sample can
      run somewhere other than a laptop terminal.

## Contributing

Issues and pull requests are welcome. Before opening a PR:

```bash
python -m compileall agent.py make_call.py     # syntax check
python agent.py start                          # worker registers cleanly
python make_call.py --to +15550003333          # end-to-end call
```

Keep changes grounded in what the code actually does, do not commit a `.env`,
and use placeholder numbers such as `+15550003333` in anything you add.

## License

Released under the [MIT License](./LICENSE) © Vobiz.

MIT is permissive: you may use, modify, and redistribute this code, including in
closed-source commercial products, provided the copyright notice and licence text
are retained. There is no warranty. If your organisation needs a different
licensing arrangement, contact [piyush@vobiz.ai](mailto:piyush@vobiz.ai).

## Built by Team Vobiz

[Vobiz](https://vobiz.ai) is a programmable voice and SIP-trunking platform for
voice APIs, SIP trunking, and AI voice agents. This repository is built and
maintained by the Vobiz team.

**Maintainer:** Piyush Sahoo — [piyush@vobiz.ai](mailto:piyush@vobiz.ai) · [LinkedIn](https://www.linkedin.com/in/piyush-s713/)

Questions, or want to talk through an integration? Open an issue on this repo,
or reach out directly at [piyush@vobiz.ai](mailto:piyush@vobiz.ai).

**Useful links:** [Docs](https://docs.vobiz.ai) · [API reference](https://docs.vobiz.ai/api-reference) · [Sign up](https://vobiz.ai)
