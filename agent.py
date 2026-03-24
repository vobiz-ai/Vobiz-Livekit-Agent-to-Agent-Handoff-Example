"""
03 - Agent-to-Agent Handoff
============================
Demonstrates LiveKit's native agent handoff mechanism where the LLM itself
decides to transfer control to a specialized sub-agent by returning it from
a tool function.

Pattern used:  Tool Handoff  (return Agent instance from @function_tool)
Docs:          https://docs.livekit.io/agents/logic/agents-handoffs/#tool-handoff

Agent hierarchy:
  TriageAgent  (entry point)
  ├── SalesAgent       — new accounts, pricing, demos
  ├── BillingAgent     — invoices, payments, refunds
  └── SupportAgent     — technical issues, troubleshooting

Context preservation:
  Each handoff passes chat_ctx.copy(exclude_instructions=True) so the
  specialist sees the conversation history without the triage system prompt.

State management:
  session.userdata (CallerInfo dataclass) carries caller name and intent
  across agent boundaries.
"""

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Optional

from dotenv import load_dotenv
from livekit import agents, api
from livekit.agents import Agent, AgentSession, RoomInputOptions, RunContext, llm
from livekit.plugins import deepgram, noise_cancellation, openai, silero

load_dotenv(".env")

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("agent-handoff")

OUTBOUND_TRUNK_ID = os.getenv("OUTBOUND_TRUNK_ID")
SIP_DOMAIN = os.getenv("VOBIZ_SIP_DOMAIN", "")


# ---------------------------------------------------------------------------
# Shared session state
# ---------------------------------------------------------------------------

@dataclass
class CallerInfo:
    name: Optional[str] = None
    intent: Optional[str] = None
    account_id: Optional[str] = None
    handoff_count: int = 0
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Specialist agents
# ---------------------------------------------------------------------------

class SalesAgent(Agent):
    """Handles new account inquiries, pricing questions, and demo requests."""

    def __init__(self, chat_ctx: Optional[llm.ChatContext] = None) -> None:
        kwargs = {}
        if chat_ctx is not None:
            kwargs["chat_ctx"] = chat_ctx
        super().__init__(
            instructions="""
            You are a Vobiz Sales specialist. You help prospective customers with:
            - New account setup and onboarding
            - Pricing plans and package comparisons
            - Scheduling product demos
            - Answering feature questions

            Be enthusiastic but concise. Ask qualifying questions to understand
            the prospect's needs. Offer to schedule a demo or send pricing info.

            If the caller has a billing or technical issue, transfer them back
            by calling handoff_to_triage().
            """,
            **kwargs,
        )

    async def on_enter(self) -> None:
        name = self.session.userdata.name or "there"
        await self.session.generate_reply(
            instructions=f"Greet {name} as the sales team and ask about their interest in Vobiz."
        )

    @llm.function_tool(description="Return caller to triage for billing or support issues.")
    async def handoff_to_triage(self, context: RunContext[CallerInfo]) -> Agent:
        context.userdata.handoff_count += 1
        context.userdata.notes.append("Returned from Sales to Triage")
        return TriageAgent(chat_ctx=self.chat_ctx.copy(exclude_instructions=True))


class BillingAgent(Agent):
    """Handles invoices, payments, refunds, and subscription changes."""

    def __init__(self, chat_ctx: Optional[llm.ChatContext] = None) -> None:
        kwargs = {}
        if chat_ctx is not None:
            kwargs["chat_ctx"] = chat_ctx
        super().__init__(
            instructions="""
            You are a Vobiz Billing specialist. You handle:
            - Invoice questions and discrepancies
            - Payment processing and methods
            - Refund requests (must be within 30 days)
            - Subscription upgrades and downgrades

            Be empathetic and thorough. Verify the caller's account ID
            before discussing billing details. Use the collect_account_id tool
            to record it.

            If the caller has a sales or technical question, use handoff_to_triage().
            """,
            **kwargs,
        )

    async def on_enter(self) -> None:
        name = self.session.userdata.name or "there"
        await self.session.generate_reply(
            instructions=f"Introduce yourself to {name} as the billing team. Ask for their account ID to pull up their record."
        )

    @llm.function_tool(description="Record the caller's account ID.")
    async def collect_account_id(self, context: RunContext[CallerInfo], account_id: str) -> str:
        context.userdata.account_id = account_id
        logger.info("Account ID recorded: %s", account_id)
        return f"Account {account_id} noted. How can I help with your billing question?"

    @llm.function_tool(description="Return caller to triage for sales or technical issues.")
    async def handoff_to_triage(self, context: RunContext[CallerInfo]) -> Agent:
        context.userdata.handoff_count += 1
        context.userdata.notes.append("Returned from Billing to Triage")
        return TriageAgent(chat_ctx=self.chat_ctx.copy(exclude_instructions=True))


class SupportAgent(Agent):
    """Handles technical issues, troubleshooting, and product questions."""

    def __init__(self, chat_ctx: Optional[llm.ChatContext] = None) -> None:
        kwargs = {}
        if chat_ctx is not None:
            kwargs["chat_ctx"] = chat_ctx
        super().__init__(
            instructions="""
            You are a Vobiz Technical Support specialist. You help with:
            - Configuration and setup issues
            - Connectivity and call quality problems
            - Integration questions (SIP, APIs, SDKs)
            - Bug reports and escalations

            Ask clarifying questions to diagnose problems. Walk through
            troubleshooting steps methodically.

            If the caller has a sales or billing question, use handoff_to_triage().
            """,
            **kwargs,
        )

    async def on_enter(self) -> None:
        name = self.session.userdata.name or "there"
        await self.session.generate_reply(
            instructions=f"Introduce yourself to {name} as technical support and ask them to describe their issue."
        )

    @llm.function_tool(description="Return caller to triage for sales or billing issues.")
    async def handoff_to_triage(self, context: RunContext[CallerInfo]) -> Agent:
        context.userdata.handoff_count += 1
        context.userdata.notes.append("Returned from Support to Triage")
        return TriageAgent(chat_ctx=self.chat_ctx.copy(exclude_instructions=True))


# ---------------------------------------------------------------------------
# Triage / entry-point agent
# ---------------------------------------------------------------------------

class TriageAgent(Agent):
    """
    Front-door agent. Collects caller name and intent, then hands off
    to the appropriate specialist via tool return.
    """

    def __init__(self, chat_ctx: Optional[llm.ChatContext] = None) -> None:
        kwargs = {}
        if chat_ctx is not None:
            kwargs["chat_ctx"] = chat_ctx
        super().__init__(
            instructions="""
            You are a friendly Vobiz receptionist handling initial triage.

            Your job:
            1. Greet the caller and collect their first name (use record_name tool).
            2. Ask what they need help with today.
            3. Route them to the right team:
               - Sales     → new accounts, pricing, demos     → use transfer_to_sales()
               - Billing   → invoices, payments, refunds       → use transfer_to_billing()
               - Support   → technical issues, configuration   → use transfer_to_support()

            If the caller is returning from a specialist (handoff_count > 0),
            acknowledge that and ask if there's anything else you can help with.

            Keep responses short and professional.
            """
        )

    async def on_enter(self) -> None:
        userdata: CallerInfo = self.session.userdata
        if userdata.handoff_count == 0:
            await self.session.generate_reply(
                instructions="Welcome the caller to Vobiz and ask for their name."
            )
        else:
            await self.session.generate_reply(
                instructions="Welcome the caller back and ask if there's anything else you can help with."
            )

    # ------------------------------------------------------------------
    # Tools
    # ------------------------------------------------------------------

    @llm.function_tool(description="Record the caller's first name.")
    async def record_name(self, context: RunContext[CallerInfo], name: str) -> str:
        context.userdata.name = name
        logger.info("Caller name: %s", name)
        return f"Got it, {name}. How can I direct your call?"

    @llm.function_tool(description="Transfer caller to the Sales team.")
    async def transfer_to_sales(self, context: RunContext[CallerInfo]) -> tuple:
        context.userdata.intent = "sales"
        context.userdata.handoff_count += 1
        # Pass conversation history without our own triage instructions
        return SalesAgent(chat_ctx=self.chat_ctx.copy(exclude_instructions=True)), "Transferring to Sales"

    @llm.function_tool(description="Transfer caller to the Billing team.")
    async def transfer_to_billing(self, context: RunContext[CallerInfo]) -> tuple:
        context.userdata.intent = "billing"
        context.userdata.handoff_count += 1
        return BillingAgent(chat_ctx=self.chat_ctx.copy(exclude_instructions=True)), "Transferring to Billing"

    @llm.function_tool(description="Transfer caller to the Technical Support team.")
    async def transfer_to_support(self, context: RunContext[CallerInfo]) -> tuple:
        context.userdata.intent = "support"
        context.userdata.handoff_count += 1
        return SupportAgent(chat_ctx=self.chat_ctx.copy(exclude_instructions=True)), "Transferring to Support"


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

async def entrypoint(ctx: agents.JobContext):
    logger.info("Room: %s", ctx.room.name)

    phone_number: Optional[str] = None
    try:
        if ctx.job.metadata:
            phone_number = json.loads(ctx.job.metadata).get("phone_number")
    except Exception:
        pass

    session = AgentSession[CallerInfo](
        stt=deepgram.STT(model="nova-3", language="multi"),
        llm=openai.LLM(model="gpt-4o-mini"),
        tts=openai.TTS(model="tts-1", voice="alloy"),
        vad=silero.VAD.load(),
        userdata=CallerInfo(),
    )

    await session.start(
        room=ctx.room,
        agent=TriageAgent(),
        room_input_options=RoomInputOptions(
            noise_cancellation=noise_cancellation.BVCTelephony(),
        ),
    )

    if phone_number:
        logger.info("Dialing %s …", phone_number)
        await ctx.api.sip.create_sip_participant(
            api.CreateSIPParticipantRequest(
                room_name=ctx.room.name,
                sip_trunk_id=OUTBOUND_TRUNK_ID,
                sip_call_to=phone_number,
                participant_identity=f"sip_{phone_number}",
                wait_until_answered=True,
            )
        )
        logger.info("Call answered — TriageAgent on_enter() will fire.")
    else:
        logger.info("Inbound call — TriageAgent on_enter() will fire.")


if __name__ == "__main__":
    agents.cli.run_app(
        agents.WorkerOptions(
            entrypoint_fnc=entrypoint,
            agent_name="agent-handoff",
        )
    )
