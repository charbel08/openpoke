"""Interaction agent helpers for prompt construction."""

from html import escape
from pathlib import Path
from typing import Dict, List

from ...config import get_settings
from ...services.execution import AgentCard, get_agent_roster, shortlist_agents

_prompt_path = Path(__file__).parent / "system_prompt.md"
SYSTEM_PROMPT = _prompt_path.read_text(encoding="utf-8").strip()


# Load and return the pre-defined system prompt from markdown file
def build_system_prompt() -> str:
    """Return the static system prompt for the interaction agent."""
    return SYSTEM_PROMPT


# Build structured message with conversation history, active agents, and current turn
def prepare_message_with_history(
    latest_text: str,
    transcript: str,
    message_type: str = "user",
) -> List[Dict[str, str]]:
    """Compose a message that bundles history, roster, and the latest turn."""
    sections: List[str] = []

    sections.append(_render_conversation_history(transcript))
    sections.append(f"<active_agents>\n{_render_active_agents(latest_text)}\n</active_agents>")
    sections.append(_render_current_turn(latest_text, message_type))

    content = "\n\n".join(sections)
    return [{"role": "user", "content": content}]


# Format conversation transcript into XML tags for LLM context
def _render_conversation_history(transcript: str) -> str:
    history = transcript.strip()
    if not history:
        history = "None"
    return f"<conversation_history>\n{history}\n</conversation_history>"


# Format currently active execution agents into XML tags for LLM awareness
def _render_active_agents(message: str) -> str:
    roster = get_agent_roster()
    roster.load()
    agents = roster.get_agents()

    if not agents:
        return "None"

    settings = get_settings()
    recent, matching = settings.recent_agents_limit, settings.matching_agents_limit
    if recent > 0 or matching > 0:
        return _render_agent_cards(shortlist_agents(agents, message, recent, matching), total=len(agents))

    rendered: List[str] = []
    for agent_name in agents:
        name = escape(agent_name or "agent", quote=True)
        rendered.append(f'<agent name="{name}" />')

    return "\n".join(rendered)


# Format a short list of agents with what each one did, and say how many are left out
def _render_agent_cards(cards: List[AgentCard], total: int) -> str:
    rendered: List[str] = []
    for card in cards:
        name = escape(card.name or "agent", quote=True)
        rendered.append(f'<agent name="{name}" last_used="{card.last_used or "never"}">')
        if card.matter:
            rendered.append(escape(card.matter, quote=False))
        if card.first_request:
            rendered.append(f"First request: {escape(card.first_request, quote=False)}")
        if card.latest_result:
            rendered.append(f"Latest result: {escape(card.latest_result, quote=False)}")
        rendered.append("</agent>")

    hidden = total - len(cards)
    if hidden:
        rendered.append(
            f"Other agents, not shown here: {hidden}. They still exist and can be reached by their exact name."
        )
    return "\n".join(rendered)


# Wrap the current message in appropriate XML tags based on sender type
def _render_current_turn(latest_text: str, message_type: str) -> str:
    tag = "new_agent_message" if message_type == "agent" else "new_user_message"
    body = latest_text.strip()
    return f"<{tag}>\n{body}\n</{tag}>"
