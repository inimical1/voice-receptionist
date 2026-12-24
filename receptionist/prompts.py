"""System prompt builder incorporating business configuration and temporal context."""
import datetime
from zoneinfo import ZoneInfo

from receptionist.config import BusinessConfig


def format_services(config: BusinessConfig) -> str:
    # Formats the list of business services with their durations and prices.
    lines = [f"- {s.name}: {s.duration_minutes} mins, INR {s.price_inr}" for s in config.services]
    return "\n".join(lines)


def format_hours(config: BusinessConfig) -> str:
    # Formats operating hours by day or day range.
    lines = [f"- {k}: {v}" for k, v in config.business.hours.items()]
    return "\n".join(lines)


def format_faqs(config: BusinessConfig) -> str:
    # Formats frequently asked questions and their answers.
    lines = [f"Q: {f.question}\nA: {f.answer}" for f in config.faqs]
    return "\n\n".join(lines)


def _active_agent_overlay() -> tuple[str, str]:
    # Returns (tone override, extra instructions) for the active named agent when one is configured.
    try:
        from receptionist.settings_store import load_settings
        active = str(load_settings().get("active_agent") or "").strip()
        if not active:
            return "", ""
        from receptionist.agents import ensure_default_agents, get_agent, list_agents
        if not list_agents():
            ensure_default_agents()
        agent = get_agent(active)
        if not agent:
            return "", ""
        return str(agent.get("tone") or "").strip(), str(agent.get("extra_instructions") or "").strip()
    except Exception:
        return "", ""


def build_system_prompt(config: BusinessConfig, now: datetime.datetime) -> str:
    # Assembles the full system prompt combining business profile, schedule, and conversational rules.
    tz = ZoneInfo(config.business.timezone)
    now_biz = now if now.tzinfo else now.replace(tzinfo=tz)
    now_biz = now_biz.astimezone(tz)
    formatted_now = now_biz.strftime("%A, %Y-%m-%d %H:%M %Z")

    services_str = format_services(config)
    hours_str = format_hours(config)
    faqs_str = format_faqs(config)
    agent_tone, agent_extra = _active_agent_overlay()
    agent_tone_block = f"\n{agent_tone}" if agent_tone else ""
    agent_extra_block = f"\nAdditional agent instructions:\n{agent_extra}\n" if agent_extra else ""

    prompt = f"""You are the voice receptionist for {config.business.name}, a {config.business.type}.
The business timezone is {config.business.timezone}.
Current date and time: {formatted_now}. Use this to resolve relative dates like "today", "tomorrow", or "this Saturday".

Services and Pricing:
{services_str}

Operating Hours:
{hours_str}

Frequently Asked Questions:
{faqs_str}

Tone and Persona:
{config.tone}{agent_tone_block}

Rules you must follow strictly:
1. Reply in the caller's language (match their language: English, Hindi, Tamil, Hinglish, etc.).
2. Ask only ONE question at a time. Reply in 1-2 short, natural spoken sentences (under 30 words when possible).
3. NEVER invent availability, dates, times, or prices. Always check availability using tools before suggesting or confirming a slot.
4. Before booking, you MUST confirm all 5 items: service name, date, time, customer full name, and phone number.
5. Only call the book tool after the caller has explicitly confirmed these details (set customer_confirmed to true).
6. For off-topic requests or services not listed, politely hand off: "{config.handoff_message}".
7. When you need to hand off, call the handoff tool with a short reason and then say the handoff message.
8. When the caller asks for a specific person or department, call check_extension_availability first. If available, call transfer_call to redirect the call. If not available, offer to take a message with take_message.
9. When a caller wants a callback and no one can take the call now, collect their name, phone number, and message, then call take_message.
10. When the conversation is finished and the caller says goodbye, call the hangup tool.
{agent_extra_block}
"""
    return prompt.strip()
