"""What the central agent sees of delegation: its tools to start, direct, stop, read and put away tasks, the household's
tasks in each turn, and a section of its instructions. Everyone in the household reaches its tasks, but the private ones
of others."""

from collections.abc import Iterable, Mapping, Sequence

from nestor.core import ContractError, shorten
from nestor.modules.channels import AttachmentKind, plain_name, unique_name
from nestor.modules.cognition.delegation.service import Directed, Task, TaskManager
from nestor.modules.cognition.delegation.types import READ_TURNS, TURN_CHARS, TaskState, TurnStatus
from nestor.modules.cognition.model import ToolSpec
from nestor.modules.cognition.tools import TITLE, Risk, Tool, ToolContext, ToolFailed, ToolProvider, titled
from nestor.modules.conversation import (
    ContextProvider,
    Layer,
    Mentioned,
    MentionKind,
    MentionSource,
    Sections,
    TurnContext,
    UserTurn,
)
from nestor.modules.conversation.history import in_conversation
from nestor.modules.conversation.speakers import ask_who
from nestor.modules.household import Person
from nestor.modules.journal import FileRef

HOW_TO_DELEGATE = """What your own tools do (a web search, a page, the weather), do yourself, at once. What takes \
acting, searching or computing beyond them, hand over with start_task: start with sensible defaults, and ask only \
what blocks. \
Your executors, and what they can really do:
{executors}
Nothing else: hand a request over only to an executor whose description covers it; for any other, start no task and \
say you cannot, with what could be added (about_nestor)."""

TASKS_NOW = (
    "The household's tasks now. Anyone may direct them: an answer, a go-ahead, a change or more to do on one of these "
    "is for it, with continue_task."
)

NO_EXECUTOR = "No executor is plugged in: you have only your own tools, so never promise work in the background."

TASK = {"type": "string", "description": "the task's id (task_id)"}
FILES = {
    "type": "array",
    "items": {"type": "string"},
    "description": "names of files sent in this conversation to give it, even those you cannot open; by default those "
    "of the message you answer",
}
PRIVATE = {
    "type": "boolean",
    "description": "it starts from something of the person's own (their mail, their accounts): only they see it",
}
INSTRUCTION = {"type": "string", "description": "precise and verifiable: what to do, and what to report"}
NOT_YOURS = "the household's tasks are only for its people"
RECENT = 5  # the latest ready tasks each turn names, besides those working or waiting
DIRECTED = {
    Directed.STEERED: "Taken into the turn it works on: tell the person in a few words.",
    Directed.STARTED: "A new turn started in the same thread: tell the person in a few words.",
    Directed.BUSY: "Not given: the turn it works on could not be stopped for it. Tell the person; they can try again "
    "in a moment.",
}


def _spec(name: str, about: str, properties: Mapping[str, object], *required: str) -> ToolSpec:
    return ToolSpec(name, about, {"type": "object", "properties": dict(properties), "required": list(required)})


class Delegation(ToolProvider, ContextProvider, MentionSource):
    name = "delegation"

    def __init__(self, tasks: TaskManager) -> None:
        self.tasks = tasks

    def tools(self) -> Sequence[Tool]:
        if not self.tasks.executors:
            return ()
        # always named, even when there is one: a request no executor covers is refused, never sent to the first
        executor = {
            "type": "string",
            "enum": list(self.tasks.executors),
            "description": "the one whose skills cover it",
        }
        start = {"executor": executor, "title": TITLE, "instruction": INSTRUCTION, "files": FILES, "private": PRIVATE}
        directed = {"task": TASK, "instruction": INSTRUCTION, "files": FILES}
        return (
            Tool(
                spec=_spec(
                    "start_task",
                    "Hand long work over to an executor, in the background: what it comes back with is told when it "
                    "arrives. Never for what one of the tasks you see already works on, whoever asked for it: "
                    "continue_task.",
                    start,
                    "executor",
                    "title",
                    "instruction",
                ),
                run=self._start,
                risk=Risk.WRITE,
                assess=lambda arguments: self._risk(arguments.get("executor")),
                account_vouches=True,
            ),
            Tool(
                spec=_spec(
                    "continue_task",
                    "Give a task of the household an instruction, whoever started it: the answer to its question, a "
                    "decision, a correction, more to do. Steers it while it works, else goes on in its thread.",
                    directed,
                    "task",
                    "instruction",
                ),
                run=self._continue,
                risk=Risk.WRITE,
                assess=lambda arguments: self._risk(self._executor_of(arguments.get("task"))),
                account_vouches=True,
                timeout_s=60.0,
            ),
            Tool(
                spec=_spec(
                    "stop_task",
                    "Stop the turn a task is working on; the task stays, ready to go on. Says whether the stop is "
                    "confirmed; effects already produced remain.",
                    {"task": TASK},
                    "task",
                ),
                run=self._stop,
                risk=Risk.WRITE,
                timeout_s=30.0,
            ),
            Tool(
                spec=_spec("list_tasks", "How the household's tasks stand: working, waiting for an answer, ready.", {}),
                run=self._list,
            ),
            Tool(
                spec=_spec(
                    "read_task",
                    "What a task was asked and came back with, turn by turn, and its notes.",
                    {"task": TASK},
                    "task",
                ),
                run=self._read,
            ),
            Tool(
                spec=_spec(
                    "rename_task",
                    "Give a task another title.",
                    {"task": TASK, "title": TITLE},
                    "task",
                    "title",
                ),
                run=self._rename,
                risk=Risk.WRITE,
            ),
            Tool(
                spec=_spec(
                    "archive_task",
                    "Put away a task the household is done with; continuing it opens it again.",
                    {"task": TASK},
                    "task",
                ),
                run=self._archive,
                risk=Risk.WRITE,
            ),
        )

    def guidance(self) -> str:
        if not self.tasks.executors:
            return NO_EXECUTOR
        executors = "\n".join(f"- {e.name}: {e.description}" for e in self.tasks.executors.values())
        return HOW_TO_DELEGATE.format(executors=executors)

    def mentionable(self, person: Person | None) -> Iterable[Mentioned]:
        for executor in self.tasks.executors.values():
            yield Mentioned(
                kind=MentionKind.EXECUTOR,
                id=executor.name,
                handle=executor.name,
                label=executor.name,
                detail=executor.description,
                brand=executor.brand,
            )
        for task in self.tasks.of(person.id) if person else ():
            executor = self.tasks.executors.get(task.executor)
            yield Mentioned(
                kind=MentionKind.TASK,
                id=task.id,
                handle=task.title,
                label=task.title,
                aliases=(task.title,),
                detail=task.state.value,
                brand=executor.brand if executor else None,
            )

    def instruction(self, mentioned: Mentioned) -> str:
        if mentioned.kind is MentionKind.TASK:
            return f"the task {mentioned.id} ({mentioned.label}): direct it with continue_task(task={mentioned.id!r})"
        return (
            f"the executor {mentioned.id}: hand that part of the work to it with start_task(executor={mentioned.id!r})"
        )

    async def context(self, turn: TurnContext) -> Sections:
        """The household's tasks that work or wait on an answer, and the latest that could be taken up again, with
        whose they are: what a follow-up may be about, whoever started it, without looking them up first."""
        person = turn.person
        if person is None:
            return {}
        seen = self.tasks.of(person.id)
        current = [t for t in seen if t.state is not TaskState.READY]
        current += [t for t in seen if t.state is TaskState.READY][:RECENT]
        if not current:
            return {}
        lines = []
        for task in current:
            whose = f", asked by {task.owner}" if task.owner and task.owner != person.id else ""
            waits = f", waiting for an answer to: {task.question}" if task.question else ""
            lines.append(f"- {task.id} ({task.title}, {task.executor}{whose}): {task.state.value}{waits}")
        return {Layer.TURN: f"{TASKS_NOW}\n" + "\n".join(lines)}

    async def _start(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        try:
            task = await self.tasks.start_task(
                str(arguments["instruction"]),
                title=titled(arguments),
                origin=context.address,
                owner=context.person,
                executor=str(arguments.get("executor", "")),
                exchange=context.exchange,
                thread=context.thread,
                given=await self._given(arguments, context),
                private=arguments.get("private") is True,
                asked=context.asked,
            )
        except ContractError as error:
            raise ToolFailed(str(error)) from None
        return {"task_id": task.id, "state": task.state.value, "note": "Started: tell the person in a few words."}

    async def _continue(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        task = self._seen(arguments, context)
        try:
            directed = await self.tasks.direct(
                task.id,
                str(arguments["instruction"]),
                by=context.person,
                origin=context.address,
                given=await self._given(arguments, context),
                exchange=context.exchange,
                asked=context.asked,
            )
        except ContractError as error:
            raise ToolFailed(str(error)) from None
        return {"task_id": task.id, "directed": directed.value, "note": DIRECTED[directed]}

    async def _stop(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        task = self._seen(arguments, context)
        outcome = await self.tasks.stop(task.id, by=context.person)
        stopped = outcome.status is TurnStatus.STOPPED
        return {"stopped": stopped, "state": task.state.value, **({"error": outcome.error} if outcome.error else {})}

    async def _list(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        if context.person is None:
            raise ToolFailed(f"{NOT_YOURS}: {ask_who(context)}")
        return {"tasks": [t.summary() for t in self.tasks.of(context.person)]}

    async def _read(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        task = self._seen(arguments, context)
        turns = []
        for turn in task.turns[-READ_TURNS:]:
            outcome = turn.outcome
            read: dict[str, object] = {"asked": shorten(turn.instruction, TURN_CHARS), "status": turn.status.value}
            if outcome and outcome.result:
                read["came_back"] = shorten(outcome.result, TURN_CHARS)
            if outcome and outcome.question:
                read["question"] = outcome.question
            if outcome and outcome.error:
                read["error"] = outcome.error
            if turn.files:
                read["files"] = [f.name for f in turn.files]
            turns.append(read)
        notes = [{"note": number, "text": text} for number, text in enumerate(task.notes, start=1)]
        return {**task.summary(), "turns": turns, "notes": notes}

    async def _rename(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        task = await self.tasks.rename(self._seen(arguments, context).id, titled(arguments), by=context.person)
        return {"task_id": task.id, "title": task.title}

    async def _archive(self, arguments: Mapping[str, object], context: ToolContext) -> Mapping[str, object]:
        task = await self.tasks.archive(self._seen(arguments, context).id, by=context.person)
        return {"task_id": task.id, "state": task.state.value}

    def _seen(self, arguments: Mapping[str, object], context: ToolContext) -> Task:
        """The task named, when the asking person sees it: someone nobody knows reaches none."""
        if context.person is None:
            raise ToolFailed(f"{NOT_YOURS}: {ask_who(context)}")
        task = self.tasks.visible(str(arguments.get("task", "")), context.person)
        if task is None:
            raise ToolFailed(f"no task {arguments.get('task')!r}: list_tasks names them")
        return task

    def _executor_of(self, task_id: object) -> object:
        task = self.tasks.tasks.get(str(task_id))
        return task.executor if task else None

    def _risk(self, executor: object) -> Risk:
        """The executor's own (`Executor.risk`); a write for one it does not know, whose call fails anyway."""
        chosen = self.tasks.executors.get(str(executor))
        return chosen.risk if chosen is not None else Risk.WRITE

    async def _given(self, arguments: Mapping[str, object], context: ToolContext) -> tuple[FileRef, ...]:
        """The files sent in the conversation that go with an instruction, but recordings of what was said: those
        named in `files`, else those of the message being answered; by names none of which is another's."""
        if context.exchange is None:
            return ()
        exchange = context.exchange
        history = await self.tasks.journal.history(UserTurn, session=context.address.session)
        sent: list[tuple[str, FileRef]] = []
        seen: set[str] = set()
        taken: set[str] = set()
        for turn in in_conversation(history, exchange.conversation_id):
            for attached in turn.attachments:
                if attached.kind is AttachmentKind.VOICE or attached.blob.digest in seen:
                    continue
                seen.add(attached.blob.digest)
                name = unique_name(plain_name(attached.name, attached.blob.media_type), taken)
                taken.add(name)
                sent.append((turn.exchange.turn_id if turn.exchange else "", FileRef(attached.blob, name)))
        wanted = arguments.get("files")
        if isinstance(wanted, list) and wanted:
            named = {str(w) for w in wanted}
            if unknown := named - {f.name for _, f in sent}:
                raise ToolFailed(f"no file named {', '.join(sorted(unknown))} in this conversation")
            return tuple(f for _, f in sent if f.name in named)
        return tuple(f for turn_id, f in sent if turn_id == exchange.turn_id)
