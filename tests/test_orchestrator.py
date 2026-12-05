import unittest
from types import SimpleNamespace
from unittest.mock import patch

from agent_team.orchestrator import run_task


class ConversationContextTests(unittest.TestCase):
    def test_follow_up_prompt_includes_recent_conversation(self):
        prompts = []
        agents = [
            SimpleNamespace(
                name=name,
                role="test specialist",
                instruction="Answer the task.",
                run=lambda prompt, *_: prompts.append(prompt) or "Answer",
            )
            for name in ("Planner", "Researcher", "Reviewer", "Editor")
        ]
        conversation = [
            {"role": "user", "content": "Plan a study routine."},
            {"role": "assistant", "content": "Start with short sessions."},
        ]

        with patch("agent_team.orchestrator.default_agents", return_value=agents):
            run_task(
                "Make it work around school.",
                options={"speed": "Fast answer"},
                conversation=conversation,
            )

        self.assertEqual(len(prompts), 1)
        self.assertIn("Recent conversation context", prompts[0])
        self.assertIn("User: Plan a study routine.", prompts[0])
        self.assertIn("Assistant: Start with short sessions.", prompts[0])
        self.assertIn("Task:\nMake it work around school.", prompts[0])


class TeamSelectionTests(unittest.TestCase):
    def test_selected_team_roles_control_the_run(self):
        calls = []
        agents = [
            SimpleNamespace(
                name=name,
                role="test specialist",
                instruction="Answer the task.",
                run=lambda prompt, *_: calls.append(prompt) or "Answer",
            )
            for name in ("Planner", "Researcher", "Reviewer", "Editor")
        ]

        with patch("agent_team.orchestrator.default_agents", return_value=agents):
            result = run_task(
                "Make a plan.",
                options={"speed": "Full team"},
                team=["Researcher", "Reviewer", "Editor"],
            )

        self.assertEqual([agent["agent"] for agent in result["agents"]], ["Researcher", "Reviewer", "Editor"])
        self.assertEqual(result["team"], ["Researcher", "Reviewer", "Editor"])
        self.assertEqual(len(calls), 3)

    def test_fast_answer_only_runs_the_editor(self):
        calls = []
        agents = [
            SimpleNamespace(
                name=name,
                role="test specialist",
                instruction="Answer the task.",
                run=lambda prompt, *_: calls.append(prompt) or "Answer",
            )
            for name in ("Planner", "Researcher", "Reviewer", "Editor")
        ]

        with patch("agent_team.orchestrator.default_agents", return_value=agents):
            result = run_task("Answer quickly.", options={"speed": "Fast answer"})

        self.assertEqual([agent["agent"] for agent in result["agents"]], ["Editor"])

    def test_quick_workflow_does_not_run_the_reviewer(self):
        agents = [
            SimpleNamespace(
                name=name,
                role="test specialist",
                instruction="Answer the task.",
                run=lambda prompt, *_: "Answer",
            )
            for name in ("Planner", "Researcher", "Reviewer", "Editor")
        ]

        with patch("agent_team.orchestrator.default_agents", return_value=agents):
            result = run_task(
                "Make a plan.",
                options={"speed": "Quick"},
                team=["Reviewer", "Editor"],
            )

        self.assertEqual([agent["agent"] for agent in result["agents"]], ["Editor"])


if __name__ == "__main__":
    unittest.main()
