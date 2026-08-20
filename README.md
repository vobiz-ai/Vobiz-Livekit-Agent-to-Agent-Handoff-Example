# Vobiz + LiveKit — Agent-to-Agent Handoff

A Python sample that runs a multi-agent voice assistant over a real phone call: [Vobiz](https://vobiz.ai) SIP trunking carries the call, and LiveKit's **native tool-handoff pattern** lets the LLM pass control to a specialist sub-agent by returning an `Agent` instance from a `@function_tool`.

---

## What It Does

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

---

## Agent Hierarchy

```
TriageAgent  (entry point)
├── SalesAgent       → new accounts, pricing, demos
├── BillingAgent     → invoices, payments, refunds
└── SupportAgent     → technical issues, configuration
```

Each specialist can hand back to `TriageAgent` for re-routing.

---

## Key Concepts

| Concept | How |
|---------|-----|
| Handoff trigger | Return `Agent` instance from `@function_tool` |
| Conversation history preserved | `chat_ctx.copy(exclude_instructions=True)` |
| Shared state across agents | `session.userdata` (typed `CallerInfo` dataclass) |
| Specialist instructions | Each agent has its own system prompt |

---

## Environment Variables

```bash
# LiveKit Cloud
LIVEKIT_URL=wss://your-project.livekit.cloud
LIVEKIT_API_KEY=APIxxxxxxxxxx
LIVEKIT_API_SECRET=xxxxxxxxxxxxxxxxxxxxxxxxxx

# OpenAI
OPENAI_API_KEY=sk-xxxx

# Deepgram
DEEPGRAM_API_KEY=xxxx

# Vobiz SIP
VOBIZ_SIP_DOMAIN=xxxx.sip.vobiz.ai
OUTBOUND_TRUNK_ID=ST_xxxxxxxxxxxx
```

---

## Setup

```bash
source ".venv/bin/activate"
cd 03-agent-to-agent-handoff
```

---

## Running

### Step 1 — Start the agent worker

```bash
python agent.py start
```

```
INFO  registered worker  agent_name=agent-handoff
```

### Step 2 — Place a call

```bash
python ../make_call.py --to +91XXXXXXXXXX --agent agent-handoff
```

### Step 3 — Test the handoffs

| Say this | What happens |
|----------|-------------|
| "I want to know about pricing" | TriageAgent → SalesAgent |
| "I have a billing question" | TriageAgent → BillingAgent |
| "My integration isn't working" | TriageAgent → SupportAgent |
| "Actually, I need billing" (while in Support) | SupportAgent → TriageAgent → BillingAgent |

---

## How the Handoff Works

```python
# In TriageAgent — transfers to billing
@llm.function_tool(description="Transfer caller to the Billing team.")
async def transfer_to_billing(self, context: RunContext[CallerInfo]) -> tuple:
    context.userdata.intent = "billing"
    context.userdata.handoff_count += 1

    # Return the new agent + optional spoken transition message
    return (
        BillingAgent(
            chat_ctx=self.chat_ctx.copy(exclude_instructions=True)
            #          ↑ passes conversation history, strips triage system prompt
        ),
        "Transferring to Billing"
    )
```

The key is `chat_ctx.copy(exclude_instructions=True)` — the `BillingAgent` receives the full conversation so it knows the caller's name, what they said, and the context — but not the `TriageAgent`'s system prompt.

---

## Shared Session State

```python
@dataclass
class CallerInfo:
    name: Optional[str] = None
    intent: Optional[str] = None
    account_id: Optional[str] = None
    handoff_count: int = 0
    notes: list[str] = field(default_factory=list)

# Passed at session creation
session = AgentSession[CallerInfo](
    ...
    userdata=CallerInfo(),
)

# Accessed in any agent or tool via RunContext
async def transfer_to_sales(self, context: RunContext[CallerInfo]) -> tuple:
    context.userdata.intent = "sales"   # ← readable in SalesAgent too
```

---

## Adding a New Specialist

1. Create the agent class:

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

2. Add a tool to `TriageAgent`:

```python
@llm.function_tool(description="Transfer caller to HR.")
async def transfer_to_hr(self, context: RunContext[CallerInfo]) -> tuple:
    context.userdata.intent = "hr"
    context.userdata.handoff_count += 1
    return HRAgent(chat_ctx=self.chat_ctx.copy(exclude_instructions=True)), "Transferring to HR"
```

---

## Expected Logs

```
INFO  Dialing +91XXXXXXXXXX…
INFO  Call answered — TriageAgent on_enter() will fire.
# After caller asks about billing:
INFO  Handoff: TriageAgent → BillingAgent  (handoff_count=1)
INFO  Caller name: Rahul
INFO  Account ID recorded: ACC-12345
```

---

## Docs

- [Agent Handoffs](https://docs.livekit.io/agents/logic/agents-handoffs/#tool-handoff)
- [RunContext](https://docs.livekit.io/reference/python/livekit/agents/)
- [ChatContext.copy](https://docs.livekit.io/reference/python/livekit/agents/llm/)

---

## Built by Team Vobiz

[Vobiz](https://vobiz.ai) is a programmable voice & SIP-trunking platform for
voice APIs, SIP trunking, and AI voice agents. This repository is built and
maintained by the Vobiz team.

**Maintainer:** Piyush Sahoo — [piyush@vobiz.ai](mailto:piyush@vobiz.ai) · [LinkedIn](https://www.linkedin.com/in/piyush-s713/)

Questions, or want to talk through an integration? Open an issue on this repo,
or reach out directly at [piyush@vobiz.ai](mailto:piyush@vobiz.ai).

**Useful links:** [Docs](https://docs.vobiz.ai) · [API reference](https://docs.vobiz.ai/api-reference) · [Sign up](https://vobiz.ai)

## License

[MIT](./LICENSE) © Vobiz
