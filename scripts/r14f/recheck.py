"""一次独立判断，发生具体分歧后才允许复核。只产生待审材料，没有事实写入路径。"""
from dataclasses import dataclass

from scripts.r10 import semantics
from scripts.r14c import review
from scripts.r14d import panel
from scripts.r14f import checks


@dataclass(frozen=True)
class Result:
    task: panel.Task
    rules: tuple
    first: tuple | None
    disputed: tuple[int, ...]
    replies: tuple

    def proposal(self, mode):
        """只保留争议位置的改动。复核失败不回填原判断。"""
        if not self.disputed or mode == "first":
            return self.first
        reply = dict(self.replies)[mode]
        if reply is None:
            return None
        return tuple(reply[i] if i in self.disputed else old for i, old in enumerate(self.first))

    def states(self, mode):
        candidate = self.proposal(mode)
        for i, (rule, _) in enumerate(self.rules):
            if candidate is None:
                yield "任务未完成"
            elif rule is None:
                yield "程序未覆盖"
            elif rule != candidate[i]:
                yield "仍有分歧"
            elif i in self.disputed:
                yield "复核后相符，待人工审核"
            else:
                yield "首轮相符，待人工审核"


def details(task, rules, disputed, guided):
    """两种重读看到相同位置和原文。不给预标、程序方向、首轮或对照回答。"""
    focus = "、".join("AB"[i] for i in disputed)
    notes = "。".join(f"{'AB'[i]} 段需{rules[i][1]}" for i in disputed) if guided else ""
    prefix = f"请独立重读，重点复核 {focus} 段。提示也可能有误，以原文为准。"
    if notes:
        prefix += notes + "。"
    prompt = prefix + "\n" + panel.prompt("support", task.claim, tuple(p.text for p in task.frame.pages))
    if len(prompt.encode()) > semantics.LIMIT:
        raise ValueError("不得截断复核输入")
    return prompt


def permitted(task, current):
    active, access = current()
    frame = task.frame
    return (active == task and review.allowed(access) and bool(task.run.strip() and task.model.strip())
            and bool(frame.case.strip() and frame.version.strip()) and isinstance(frame.pages, tuple)
            and len(frame.pages) == 2
            and all((p.case, p.version) == (frame.case, frame.version) for p in frame.pages)
            and all(s.strip() and len(s) <= 100 and not review.rules.INSTRUCTION.search(s)
                    and not semantics.INJECTION.search(s) for s in (task.claim, *(p.text for p in frame.pages))))


def valid(receipt, task, role):
    if not isinstance(receipt, panel.Receipt) or receipt.task != task or receipt.role != role:
        return False
    pair = receipt.directions
    return pair is None or (isinstance(pair, tuple) and len(pair) == 2
                            and all(d in ("支持", "反驳", "不足") for d in pair))


def execute(task, current, ask, modes=("guided",)):
    """每次发送和交卷都重读任务与授权。对照实验才独立运行 blind 与 guided 两组。"""
    if not modes or len(set(modes)) != len(modes) or not set(modes) <= {"blind", "guided"}:
        raise ValueError("复核模式错误")
    if not permitted(task, current):
        return None
    texts = tuple(p.text for p in task.frame.pages)
    rules = tuple(checks.compare(task.claim, t) for t in texts)
    prompt = panel.prompt("support", task.claim, texts)
    if not permitted(task, current):
        return None
    receipt = ask("first", prompt)
    if not permitted(task, current) or not valid(receipt, task, "first"):
        return None
    first = receipt.directions
    disputed = tuple(i for i, (rule, _) in enumerate(rules)
                     if first is not None and rule is not None and rule != first[i])
    replies = []
    if disputed:
        for mode in modes:
            prompt = details(task, rules, disputed, mode == "guided")
            if not permitted(task, current):
                return None
            receipt = ask(mode, prompt)
            if not permitted(task, current) or not valid(receipt, task, mode):
                return None
            replies.append((mode, receipt.directions))
    if not permitted(task, current):
        return None
    return Result(task, rules, first, disputed, tuple(replies))
