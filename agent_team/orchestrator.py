"""Sequential multi-agent orchestration with a transparent run trace."""

from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

from .agents import default_agents


def run_task(task: str, demo: bool = False, options: dict | None = None, attachments: list[dict] | None = None) -> dict:
    options = options or {}
    language = str(options.get("language", "English"))[:40]
    detail = str(options.get("detail", "Balanced"))[:40]
    output_format = str(options.get("format", "Structured notes"))[:40]
    focus = str(options.get("focus", ""))[:300]
    requested_speed = str(options.get("speed", "Quick"))
    speed = requested_speed if requested_speed in ("Fast answer", "Quick", "Full team") else "Quick"
    agents = default_agents()
    marker = "[DEMO]\n" if demo else ""
    contributions: list[dict] = []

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
        return marker + f"Task:\n{task}\n\nYour assignment: {instruction}\n\nPrevious team contributions:\n{context}{extra}"

    def run_agent(agent, prior: list[dict]) -> dict:
        # The researcher reads attachments once; later agents use its findings.
        role_files = attachments if agent.name == "Researcher" or (speed == "Fast answer" and agent.name == "Editor") else None
        return {"agent": agent.name, "role": agent.role,
                "output": agent.run(prompt_for(agent, prior), role_files, detail)}

    if speed == "Fast answer":
        # One model call for users who prefer a quick direct answer.
        contributions.append(run_agent(agents[3], []))
    else:
        # Plan and research at the same time, reducing one full network round trip.
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = list(pool.map(lambda agent: run_agent(agent, []), agents[:2]))
        contributions.extend(first)
        if speed == "Full team":
            contributions.append(run_agent(agents[2], contributions.copy()))
        contributions.append(run_agent(agents[3], contributions.copy()))
    return {
        "task": task,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "mode": "demo" if demo else "model",
        "options": {"language": language, "detail": detail, "format": output_format, "focus": focus, "speed": speed},
        "attachments": [item.get("name", "attachment") for item in (attachments or [])],
        "agents": contributions,
        "answer": contributions[-1]["output"],
    }
