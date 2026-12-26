# LiveKit agent-to-agent handoff on a live call

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Vobiz docs](https://img.shields.io/badge/Vobiz-docs-E83C00.svg)](https://www.vobiz.ai/docs/examples/vobiz-livekit-agent-to-agent-handoff-example)

Pass a live call between small, focused LiveKit AI agents: a triage agent routes the caller to sales, billing or support, with the conversation and caller details carried across.

**Built with:** Python, LiveKit Agents, a Vobiz SIP trunk, OpenAI `gpt-4o-mini` and `tts-1`, Deepgram `nova-3`

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="./assets/how-it-works-dark.svg">
  <img src="./assets/how-it-works-light.svg" alt="A triage agent answers the call and hands it to a sales, billing or support agent in the same LiveKit room; the phone call itself never changes.">
</picture>

1. The call connects, and `TriageAgent` greets the caller, takes their name and works out what they want.
2. The phone network carries the caller's voice to Vobiz.
3. A tool such as `transfer_to_billing` returns the next agent with a copy of the conversation, and the shared `CallerInfo` state carries over. Nothing changes on the Vobiz call.
4. The specialist answers. To change topic, it hands back to triage with `handoff_to_triage`, which routes the caller again.

The agents form a star: specialists never hand off to each other, only back to triage. Each handoff passes `chat_ctx=self.chat_ctx.copy(exclude_instructions=True)`, so the new agent knows what was said but keeps its own instructions.

## Before you start

- Python 3.10 or newer.
- A [LiveKit Cloud](https://cloud.livekit.io) project, or a self-hosted LiveKit server.
- A Vobiz outbound SIP trunk, and a LiveKit outbound trunk (`ST_…`) that points at it. See [LiveKit and Vobiz: real-time AI calls on SIP](https://www.vobiz.ai/docs/integrations/livekit).
- An OpenAI API key and a Deepgram API key.

No tunnel or public URL is needed: the worker connects out to LiveKit.

## Run it

### 1. Clone the repo

```bash
git clone https://github.com/vobiz-ai/Vobiz-Livekit-Agent-to-Agent-Handoff-Example.git
cd Vobiz-Livekit-Agent-to-Agent-Handoff-Example
```

### 2. Install the dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python agent.py download-files
```

The last command downloads the Silero VAD model, so the first call isn't delayed.

### 3. Configure

```bash
cp .env.example .env
```

Fill in `.env` with the variables under [Configuration](#configuration). Run every command from the repo folder: the scripts load `.env` from the current directory.

### 4. Start the agent worker

```bash
python agent.py start
```

The worker registers with LiveKit as `agent-handoff`. Leave it running.

### 5. Place a call

In a second terminal, in the same folder:

```bash
python make_call.py --to +91XXXXXXXXXX
```

The number must be in E.164 format, starting with `+`. For inbound calls, route a Vobiz number to a LiveKit inbound trunk with a dispatch rule for `agent-handoff` instead.

### 6. Test it

Answer the call, give your name, then try these:

| Say this | What happens |
|---|---|
| "I want to know about pricing" | Triage hands you to the sales agent |
| "I have a billing question" | Triage hands you to the billing agent, which asks for your account ID |
| "My integration isn't working" | Triage hands you to the support agent |
| "Actually, I need billing" (in support) | Support hands you back to triage, which hands you to billing |

The specialist greets you by the name you gave triage.

## Configuration

| Variable | Required | Default | Description |
|---|---|---|---|
| `LIVEKIT_URL` | Yes | None | LiveKit project URL, such as `wss://your-project.livekit.cloud`. |
| `LIVEKIT_API_KEY` | Yes | None | LiveKit API key. |
| `LIVEKIT_API_SECRET` | Yes | None | LiveKit API secret. |
| `OPENAI_API_KEY` | Yes | None | Used for the LLM (`gpt-4o-mini`) and speech (`tts-1`). |
| `DEEPGRAM_API_KEY` | Yes | None | Used for speech-to-text (`nova-3`). |
| `OUTBOUND_TRUNK_ID` | For outbound calls | None | The LiveKit outbound trunk ID (`ST_…`) that points at your Vobiz trunk. |
| `VOBIZ_SIP_DOMAIN` | No | Empty | Your Vobiz SIP domain. Kept for reference: the call goes out through the trunk in `OUTBOUND_TRUNK_ID`. |

## Troubleshooting

| Problem | Likely cause | Fix |
|---|---|---|
| `make_call.py` prints `ERROR: Phone number must start with + (E.164 format)` | The `--to` value is missing the country prefix | Pass a full E.164 number, e.g. `--to +15550003333` |
| `make_call.py` prints `ERROR: Missing LIVEKIT_URL / LIVEKIT_API_KEY / LIVEKIT_API_SECRET in .env` | No `.env`, or it is not in the directory you ran the command from | `cp .env.example .env`, fill it in, and run the script from the repository root — `load_dotenv(".env")` resolves relative to the working directory |
| Dispatch succeeds but nothing happens and the worker terminal stays silent | No worker is registered under `agent-handoff`, or it registered against a different LiveKit project | Confirm `python agent.py start` is running and that both terminals share the same `LIVEKIT_URL`, key and secret. `AGENT_NAME` in `make_call.py` must match `agent_name` in `WorkerOptions` |
| Worker logs `Dialing …` then raises from `create_sip_participant` | `OUTBOUND_TRUNK_ID` is empty, wrong, or the trunk cannot route the destination | Check the `ST_…` ID against your LiveKit SIP configuration and confirm the Vobiz trunk is authorized for that destination |
| The call connects but the agent never speaks | the greeting from `on_enter()` is blocked on VAD or model start-up | Confirm you ran `python -m livekit.agents download-files` so the Silero weights are cached locally, and check `OPENAI_API_KEY` is set — TTS failures surface in the worker log |
| The caller is transcribed but the agent answers nothing sensible | `DEEPGRAM_API_KEY` missing or the STT stream is erroring | Look for Deepgram errors in the worker log; the `nova-3` multi-language model needs a key with access to it |
| The specialist greets the caller as "there" instead of by name | `record_name` was never called, so `userdata.name` is still `None` | Give a name when triage asks; the `on_enter()` greeting falls back to `"there"` by design |
| Handoff happens but the specialist re-asks something already answered | The transfer tool was called without `chat_ctx` | Every handoff must pass `chat_ctx=self.chat_ctx.copy(exclude_instructions=True)`; an agent constructed with no `chat_ctx` starts with an empty transcript |
| The LLM keeps answering billing questions itself instead of transferring | The tool description or the routing list in `TriageAgent`'s instructions is too vague | Sharpen the `description=` on the transfer tool and name the team explicitly in the instructions |
| Choppy or echoing audio on the PSTN leg | Wrong noise-cancellation profile for telephony | Keep `noise_cancellation.BVCTelephony()` in `RoomInputOptions` — it is the profile tuned for narrowband call audio |

## Before you go to production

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
  for an account ID before discussing details; a prompt is not an authorization
  check. Add a real lookup against your own system before exposing account data.
- **Outbound calling is regulated.** Consent, calling hours, disclosure that the
  caller is speaking to an automated system, and recording notices are all your
  responsibility in the destinations you dial.

## Learn more

- [Docs page for this example](https://www.vobiz.ai/docs/examples/vobiz-livekit-agent-to-agent-handoff-example)
- [Reference](./REFERENCE.md): the full call flow, file layout, endpoints and customization notes
- [LiveKit call transfer: send callers to staff](https://github.com/vobiz-ai/Vobiz-Livekit-Call-Transfer-Example): hand the call to a person instead, with SIP REFER.
- [LiveKit all-in-one voice agent for Vobiz](https://github.com/vobiz-ai/Livekit-Vobiz-All-feature-Example): handoffs plus transfers, DTMF and AMD in one agent.
- [LiveKit agent with CRM lookups and webhooks](https://github.com/vobiz-ai/Livekit-Vobiz-Webhook-Integration-Example): read and write your CRM during the call.
- [LiveKit and Vobiz: real-time AI calls on SIP](https://www.vobiz.ai/docs/integrations/livekit): set up the Vobiz and LiveKit trunks.

## Support

- **A problem with this example:** [open an issue](https://github.com/vobiz-ai/Vobiz-Livekit-Agent-to-Agent-Handoff-Example/issues).
- **Your account, your numbers or a live call:** in the [Vobiz Console](https://console.vobiz.ai), click **Support** > **Submit a Ticket**. Include the call UUID and the time of the call. Never share your Auth Token.
- **Platform status:** [status.vobiz.ai](https://status.vobiz.ai)

## License

[MIT](./LICENSE) © Vobiz

**Maintainer:** Piyush Sahoo · [LinkedIn](https://www.linkedin.com/in/piyush-s713/)
