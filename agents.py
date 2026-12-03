
import os
from typing import TypedDict

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from langchain_tavily import TavilySearch
from langgraph.graph import StateGraph, START, END

load_dotenv()

llm = ChatOpenAI(
    model=os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
    temperature=0.2
)

search_tool = TavilySearch(max_results=5)


class WorkflowState(TypedDict):
    task: str
    plan: str
    research: str
    execution: str
    verification: str
    final_result: str
    status: str


# AGENT 1: PLANNER
def planner_agent(state: WorkflowState):
    prompt = f"""
    You are a professional project planner.

    Break this task into clear, logical steps.
    Identify dependencies and expected outcomes.

    Task: {state['task']}
    """

    response = llm.invoke(prompt)

    return {
        "plan": response.content,
        "status": "Planning completed"
    }


# AGENT 2: RESEARCHER
def researcher_agent(state: WorkflowState):
    results = search_tool.invoke({
        "query": state["task"]
    })

    prompt = f"""
    You are a research specialist.

    Analyze these search results.
    Extract relevant facts and source URLs.
    Do not invent information.

    Task: {state['task']}

    Search Results:
    {results}
    """

    response = llm.invoke(prompt)

    return {
        "research": response.content,
        "status": "Research completed"
    }


# AGENT 3: EXECUTOR
def executor_agent(state: WorkflowState):
    prompt = f"""
    You are an execution specialist.

    Complete the user's task using the plan
    and research provided.

    Task:
    {state['task']}

    Plan:
    {state['plan']}

    Research:
    {state['research']}

    Produce a structured, useful result.
    """

    response = llm.invoke(prompt)

    return {
        "execution": response.content,
        "status": "Execution completed"
    }


# AGENT 4: VERIFIER
def verifier_agent(state: WorkflowState):
    prompt = f"""
    You are an independent quality reviewer.

    Check the result for:
    1. Factual consistency
    2. Missing information
    3. Unsupported claims
    4. Relevance to the original task

    Task:
    {state['task']}

    Research:
    {state['research']}

    Execution:
    {state['execution']}

    Return the corrected final result.
    Clearly mention any unresolved limitations.
    """

    response = llm.invoke(prompt)

    return {
        "verification": "Quality review completed",
        "final_result": response.content,
        "status": "Completed"
    }


# BUILD MULTI-AGENT GRAPH
workflow = StateGraph(WorkflowState)

workflow.add_node("planner", planner_agent)
workflow.add_node("researcher", researcher_agent)
workflow.add_node("executor", executor_agent)
workflow.add_node("verifier", verifier_agent)

workflow.add_edge(START, "planner")
workflow.add_edge("planner", "researcher")
workflow.add_edge("researcher", "executor")
workflow.add_edge("executor", "verifier")
workflow.add_edge("verifier", END)

agent_system = workflow.compile()


def run_task(task: str):
    initial_state = {
        "task": task,
        "plan": "",
        "research": "",
        "execution": "",
        "verification": "",
        "final_result": "",
        "status": "Started"
    }

    return agent_system.invoke(initial_state)
