# Serving conversational agents to many users

A session manager for a web or worker backend. It keeps one Agent per conversation, persists every session, puts one lock per session around messages and approval answers, ties each answer to the call the user saw, and raises typed errors.

Tested on crewai 1.15.51 with the stub LLM. The test covered approve, double approve, a message during an answer, a stale approval, a restart with a call waiting, and answering with nothing waiting. The same design runs the IT helpdesk example in this skill's build log. Each guard is there because the bug it prevents was reproduced (see SKILL.md section 6, "Serving approvals").

---

## 1. The manager

```python
import contextvars
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

from crewai import Agent
from crewai.flow import HumanFeedbackPending
from crewai.flow.persistence import FlowPersistence
from crewai_core.printer import set_suppress_console_output


class SessionBusy(Exception):
    """A message or an answer is already running for this session (return 409)."""


class ApprovalPending(Exception):
    """A tool call waits for an answer; `.call` is the call to show again."""

    def __init__(self, call: dict[str, Any]) -> None:
        super().__init__(f"Waiting for approval of {call['tool']}")
        self.call = call


class NothingPending(Exception):
    """An answer arrived but no tool call is waiting."""


class StaleApproval(Exception):
    """The answer was for another call than the one waiting now (`.call`); nothing ran."""

    def __init__(self, call: dict[str, Any]) -> None:
        super().__init__(f"The waiting call is now {call}")
        self.call = call


@dataclass
class Turn:
    reply: str | None = None
    pending_call: dict[str, Any] | None = None  # {"tool": ..., "arguments": {...}}
    state: dict[str, Any] = field(default_factory=dict)


def _quietly(fn: Callable[..., Any], *args: Any) -> Any:
    # handle_turn() hides crewai's console panels; resume() does not.
    context = contextvars.copy_context()
    context.run(set_suppress_console_output, True)
    return context.run(fn, *args)


class ChatSessions:
    """One process's conversations. The locks are per process: with several
    workers, route each session to one worker or use a shared lock."""

    def __init__(
        self,
        store: FlowPersistence,
        agent_factory: Callable[[], Agent],      # a new Agent with state= (persistence needs it)
        server_state: Callable[[str], dict[str, Any]] = lambda user_id: {},
        client_fields: set[str] = frozenset(),   # state fields a client may see
    ) -> None:
        self._store = store
        self._factory = agent_factory
        self._server_state = server_state
        self._client_fields = set(client_fields)
        self._agents: dict[str, Agent] = {}
        self._locks: dict[str, Lock] = {}
        self._lock = Lock()

    @staticmethod
    def session_id(user_id: str, conversation_id: str) -> str:
        # Built from the authenticated user, never taken from the client as is.
        return f"{user_id}:{conversation_id}"

    def _session(self, session_id: str) -> tuple[Agent, Lock]:
        with self._lock:
            agent = self._agents.get(session_id)
            if agent is None:
                agent = self._factory()
                agent.as_flow().install_persistence(self._store)
                self._agents[session_id] = agent
            return agent, self._locks.setdefault(session_id, Lock())

    def pending(self, user_id: str, conversation_id: str) -> dict[str, Any] | None:
        loaded = self._store.load_pending_feedback(self.session_id(user_id, conversation_id))
        return loaded[1].method_output if loaded else None

    def state(self, user_id: str, conversation_id: str) -> dict[str, Any]:
        saved = self._store.load_state(self.session_id(user_id, conversation_id)) or {}
        return {k: v for k, v in saved.items() if k in self._client_fields}

    def _turn(self, user_id: str, conversation_id: str, result: Any) -> Turn:
        state = self.state(user_id, conversation_id)
        if isinstance(result, HumanFeedbackPending):
            return Turn(pending_call=result.context.method_output, state=state)
        return Turn(reply=result.raw, state=state)

    def send(self, user_id: str, conversation_id: str, message: str) -> Turn:
        sid = self.session_id(user_id, conversation_id)
        agent, lock = self._session(sid)
        if not lock.acquire(blocking=False):
            raise SessionBusy(sid)
        try:
            if (call := self.pending(user_id, conversation_id)) is not None:
                raise ApprovalPending(call)
            result = agent.handle_turn(
                message, session_id=sid, state=self._server_state(user_id)
            )
            return self._turn(user_id, conversation_id, result)
        finally:
            lock.release()

    def answer(
        self, user_id: str, conversation_id: str, answer: str, call: dict[str, Any] | None
    ) -> Turn:
        """answer: exactly "approve", "reject", or the user's own words (declines)."""
        sid = self.session_id(user_id, conversation_id)
        agent, lock = self._session(sid)
        if not lock.acquire(blocking=False):
            raise SessionBusy(sid)
        try:
            waiting = self.pending(user_id, conversation_id)
            if waiting is None:
                raise NothingPending(sid)
            if call != waiting:
                raise StaleApproval(waiting)
            resumed = type(agent.as_flow()).from_pending(sid, self._store)
            return self._turn(user_id, conversation_id, _quietly(resumed.resume, answer))
        finally:
            lock.release()

    def forget(self, user_id: str, conversation_id: str) -> None:
        """Drop the in-memory Agent; the next message restores the session from the store."""
        with self._lock:
            self._agents.pop(self.session_id(user_id, conversation_id), None)
```

---

## 2. Using it

```python
from crewai.flow.persistence import SQLiteFlowPersistence

sessions = ChatSessions(
    SQLiteFlowPersistence("/var/lib/myapp/chat.db"),
    agent_factory=build_agent,                                  # Agent(conversational=True, state=..., ...)
    server_state=lambda user_id: {"user_id": user_id, "plan_tier": lookup_tier(user_id)},
    client_fields={"todos", "plan_tier"},
)

# POST /conversations/{cid}/messages   (user_id from the session cookie or token)
try:
    turn = sessions.send(user_id, cid, body["text"])
except ApprovalPending as waiting:
    turn = Turn(pending_call=waiting.call)        # 409 with the call, so the UI shows it again
except SessionBusy:
    ...                                           # 409, retry later

# POST /conversations/{cid}/approval   body: {"answer": "approve", "call": <the pending_call shown>}
turn = sessions.answer(user_id, cid, normalize(body["answer"]), call=body["call"])
```

- `server_state` must return only fields listed in the Agent's `external_editable_state`. Others are ignored without an error. Set identity there on every turn, from your auth, never from the request body.
- `normalize()` is yours: map buttons and words such as "yes" to `"approve"` and "no" to `"reject"`. Pass any other text through as the user's words.
- `answer()` requires `call`. A client that cannot send back the call it showed should fetch `pending()` and show it again. Approving without a call means approving whatever is waiting now.
- Use `forget()` to evict idle Agents. Their sessions come back from the store on the next message.
- An Agent without `state=` saves nothing, so it cannot come back after `forget()` or a restart (SKILL.md section 5.1). Give it at least an empty state model.
