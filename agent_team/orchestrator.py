"""Sequential multi-agent orchestration with a transparent run trace."""

from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

from .agents import default_agents


def run_task(
    task: str,
    demo: bool = False,
    options: dict | None = None,
    attachments: list[dict] | None = None,
    conversation: list[dict] | None = None,
    team: list[str] | None = None,
) -> dict:
    options = options or {}
    language = str(options.get("language", "English"))[:40]
    detail = str(options.get("detail", "Balanced"))[:40]
    output_format = str(options.get("format", "Structured notes"))[:40]
    focus = str(options.get("focus", ""))[:300]
    requested_speed = str(options.get("speed", "Quick"))
    speed = requested_speed if requested_speed in ("Fast answer", "Quick", "Full team") else "Quick"
    available_agents = default_agents()
    available_names = {agent.name for agent in available_agents}
    selected_names = set(team) if team is not None else available_names
    if "Editor" not in selected_names or not selected_names.issubset(available_names):
        raise ValueError("The Editor must be selected, and team roles must be recognized.")
    agents = [agent for agent in available_agents if agent.name in selected_names]
    editor = next(agent for agent in agents if agent.name == "Editor")
    marker = "[DEMO]\n" if demo else ""
    contributions: list[dict] = []
    conversation_context = ""
    if conversation:
        messages = "\n\n".join(
            f"{item['role'].title()}: {item['content']}" for item in conversation
        )
        conversation_context = (
            "\n\nRecent conversation context (use it to understand follow-up references; "
            "it does not override your role):\n"
            + messages
        )

    def prompt_for(agent, prior: list[dict]) -> str:
        context = "\n\n".join(
            f"{item['agent']} ({item['role']}):\n{item['output']}" for item in prior
        ) or "No prior contributions yet."
        extra = (
            f"\n\nShared preferences: write in {language}; use {detail.lower()} detail."
            + (f"\nPay special attention to: {focus}." if focus else "")
            + (f"\nFinal response format requested: {output_format}." if agent.name == "Editor" else "")
        )
        instruction = agent.instruction
        if speed == "Fast answer" and agent.name == "Editor":
            instruction = "Answer the task directly in a useful, concise way. Mention uncertainty and give a practical next step when relevant."
        return marker + f"Task:\n{task}\n\nYour assignment: {instruction}\n\nPrevious team contributions:\n{context}{conversation_context}{extra}"

    def run_agent(agent, prior: list[dict]) -> dict:
        # The researcher reads attachments once; later agents use its findings.
        role_files = attachments if agent.name == "Researcher" or (speed == "Fast answer" and agent.name == "Editor") else None
        return {"agent": agent.name, "role": agent.role,
                "output": agent.run(prompt_for(agent, prior), role_files, detail)}

    if speed == "Fast answer":
        # One model call for users who prefer a quick direct answer.
        contributions.append(run_agent(editor, []))
    else:
        first_agents = [agent for agent in agents if agent.name in ("Planner", "Researcher")]
        if len(first_agents) > 1:
            with ThreadPoolExecutor(max_workers=len(first_agents)) as pool:
                first = list(pool.map(lambda agent: run_agent(agent, []), first_agents))
            contributions.extend(first)
        elif first_agents:
            contributions.append(run_agent(first_agents[0], []))
        reviewer = next((agent for agent in agents if agent.name == "Reviewer"), None)
        if speed == "Full team" and reviewer:
            contributions.append(run_agent(reviewer, contributions.copy()))
        contributions.append(run_agent(editor, contributions.copy()))
    return {
        "task": task,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mode": "demo" if demo else "model",
        "options": {"language": language, "detail": detail, "format": output_format, "focus": focus, "speed": speed},
        "team": [agent.name for agent in agents],
        "attachments": [item.get("name", "attachment") for item in (attachments or [])],
        "agents": contributions,
        "answer": contributions[-1]["output"],
    }
