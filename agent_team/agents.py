"""Specialist roles used by the coordinator."""

from dataclasses import dataclass
from typing import Callable

from .llm import complete


@dataclass
class Agent:
    name: str
    role: str
    instruction: str
    run: Callable[[str, list[dict] | None, str], str]


def make_agent(name: str, role: str, instruction: str, demo_text: str) -> Agent:
    def run(prompt: str, attachments: list[dict] | None = None, detail: str = "Balanced") -> str:
        if prompt.startswith("[DEMO]"):
            return demo_text
        return complete(f"You are the {role}. Follow the task carefully. Be clear, concrete, and honest about uncertainty.", prompt, attachments, detail)
    return Agent(name, role, instruction, run)


def default_agents() -> list[Agent]:
    return [
        make_agent("Planner", "planning specialist", "Break the task into useful steps and criteria.",
                   "1. Clarify the goal and audience.\n2. Identify constraints and success criteria.\n3. Compare viable approaches.\n4. Recommend a practical next step."),
        make_agent("Researcher", "research analyst", "Develop evidence-aware analysis; flag assumptions and unknowns.",
                   "Key considerations: define the current baseline, estimate costs and benefits, and account for implementation effort. Verify any current or numerical claims before acting."),
        make_agent("Reviewer", "critical reviewer", "Review earlier work for gaps, risks, and unsupported claims.",
                   "Review: quantify assumptions where possible, check for hidden migration and maintenance costs, and state what evidence would change the recommendation."),
        make_agent("Editor", "synthesis writer", "Synthesize the task and team contributions into a useful final answer.",
                   "A practical recommendation should compare options against the stated criteria, explain trade-offs, and end with a concrete first step. This demo is illustrative; configure a model for task-specific analysis."),
    ]
