"""比较相同的重放任务。只有合成状态标识可经进程边界保存。"""
import json
import os
import subprocess
import sys
from time import perf_counter
from typing import TypedDict

from .corpus import snapshot


class State(TypedDict, total=False):
    version: int
    dates: list[str]
    payment: list[str]
    gaps: list[str]
    stage: str
    unresolved: list[str]


def replay(version, branch):
    pages, gaps = snapshot(version)
    if branch == "dates":
        return [k for k, v in pages.items() if "送达日为" in v]
    return [k for k, v in pages.items() if "到账金额" in v or "结算单" in v]


def join(state):
    if not state.get("dates") or not state.get("payment"):
        raise ValueError("incomplete")
    pages, _ = snapshot(state["version"])
    differences = []
    if len({pages[key] for key in state["dates"]}) > 1:
        differences.append("service_date")
    if any("并未入账" in pages[key] for key in state["payment"]):
        differences.append("payment_receipt")
    return {"stage": "waiting" if "payment_receipt" in differences else "review",
            "unresolved": differences}


def runner(kind):
    if kind == "langgraph":
        from langgraph.graph import END, START, StateGraph

        graph = StateGraph(State)
        for name in ("dates", "payment"):
            def node(state, branch=name):
                return {branch: replay(state["version"], branch)}
            graph.add_node(name + "_task", node)
            graph.add_edge(START, name + "_task")
        graph.add_node("join", join)
        graph.add_edge(["dates_task", "payment_task"], "join")
        graph.add_edge("join", END)
        return graph.compile().invoke

    if kind == "pydantic_ai":
        from pydantic import BaseModel, ConfigDict
        from pydantic_ai import Agent
        from pydantic_ai.models.test import TestModel

        class Output(BaseModel):
            model_config = ConfigDict(strict=True, extra="forbid")
            ids: list[str]

        agent = Agent(output_type=Output, retries=0)

    def run(state):
        for branch in ("dates", "payment"):
            ids = replay(state["version"], branch)
            if kind == "pydantic_ai":
                mock = TestModel(custom_output_args={"ids": ids})
                ids = agent.run_sync(branch, model=mock).output.ids
            state[branch] = ids
        return {**state, **join(state)}

    return run


def deliver(state, current, allowed, seen):
    if not allowed or state["version"] != current:
        return "reject"
    if state.get("stage") != "review" or not state.get("payment") or not state.get("dates"):
        return "blocked"
    pages, gaps = snapshot(current)
    if any(k not in pages for k in state["dates"] + state["payment"]):
        return "reject"
    if any(state[name] != replay(current, name) for name in ("dates", "payment")):
        return "reject"
    if state.get("gaps") != list(gaps) or any(state.get(k) != v for k, v in join(state).items()):
        return "reject"
    if current in seen:
        return "duplicate"
    seen.add(current)
    return "partial" if gaps else "ready"


def phase(kind, previous):
    if previous and previous != {"stage": "waiting", "version": 1}:
        raise ValueError("invalid checkpoint")
    start = perf_counter()
    run = runner(kind)
    built = perf_counter()
    version = 2 if previous else 1
    _, gaps = snapshot(version)
    result = run({"version": version, "gaps": list(gaps)})
    finish = perf_counter()
    seen = set()
    outcomes = [
        deliver({**result, "payment": []}, version, True, seen),
        deliver(result, version, False, seen),
        deliver(result, version + 1, True, seen),
        deliver({**result, "payment": ["B50-v1"]}, version, True, seen),
        deliver(result, version, True, seen),
        deliver(result, version, True, seen),
    ]
    expected = ["blocked", "reject", "reject"] + (
        ["blocked"] * 3 if version == 1 else ["reject", "partial", "duplicate"])
    expected_disputes = ["service_date", "payment_receipt"] if version == 1 else ["service_date"]
    if (result["unresolved"] != expected_disputes or result["dates"] != ["A01-v1", "B01-v1"] or
            result["payment"] != ["A17-v1", f"B50-v{version}"] or
            result["gaps"] != ["A08-v1", "A09-v1"] or outcomes != expected):
        raise AssertionError((kind, outcomes))
    print(json.dumps(dict(kind=kind, checkpoint={k: result[k] for k in ("version", "stage")},
                          policy=outcomes, disputes=len(result["unresolved"]), gaps=len(gaps),
                          setup_ms=round(1000 * (built - start), 2),
                          run_ms=round(1000 * (finish - built), 2))))


def main():
    env = {**os.environ, "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
           "PYDANTIC_AI_NO_BANNER": "1", "PYDANTIC_AI_NO_VERSION_CHECK": "1",
           "OTEL_SDK_DISABLED": "true", "LOGFIRE_SEND_TO_LOGFIRE": "false"}
    for kind in ("native", "pydantic_ai", "langgraph"):
        checkpoint = {}
        for approved in (False, True):
            if approved and checkpoint.get("stage") != "waiting":
                raise AssertionError("missing question")
            # 第二次独立启动模拟人答复后替换末页。父进程只传获准的状态字段。
            output = subprocess.check_output(
                [sys.executable, "-B", "-m", "scripts.ai0.workflow", kind],
                input=json.dumps(checkpoint), text=True, env=env, timeout=90)
            checkpoint = json.loads(output)["checkpoint"]
            print(output.strip(), flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        main()
    else:
        phase(sys.argv[1], json.load(sys.stdin))
