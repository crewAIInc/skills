# Driving a deployed conversational flow from your own backend

Your UI keeps speaking AG-UI to your backend. Your backend switches between running the flow in-process (`agui_bridge.stream_conversational_turn`) and calling the deployment's chat API. The browser never talks to AMP directly and never sees the deployment token.

> **Status of this page.** The endpoint list matches the AMP docs and the `crewai create agent` reference in the **deploy-to-amp** skill. The frame names, streaming behaviour, pause handling and quirks were **observed on a live AMP deployment running crewai 1.15.50 (December 2026)**. They are not in the open-source package and they can change. Before you rely on any row, check it with one real turn on your own deployment.

---

## 1. Endpoints

Base URL and bearer token come from the deployment's Status tab (see the **call-deployed-crew** skill). Keep both in your backend's environment.

| Call | Body | Returns |
|---|---|---|
| `GET /inspect` | - | The flow's definition. Use it as a readiness check |
| `POST /chat/start` | `{}` | `{"session_id": "..."}` |
| `POST /chat/{session_id}/message` | `{"message": "...", "stream": true}` | `{"kickoff_id": "..."}` |
| `GET /chat/{session_id}/stream/events?events=*&last_event_id=0-0` | - | SSE, one JSON frame per `data:` line |
| `GET /chat/{session_id}/history` | - | `{"messages": [{"role", "content"}, ...]}` |
| `GET /status/{kickoff_id}` | - | Same shape as a crew kickoff (`state`, `result`, `usage_metrics`) |

Only **one turn per session** can run at a time. Queue or refuse a second message (HTTP 409 from your own backend) until the stream reports a terminal frame.

---

## 2. Frames

Frames have the same fields as crewai's local `StreamFrame` (`type`, `data`, `timestamp`), so `AguiTranslator.frame()` handles them unchanged. Seen on AMP:

| `type` | Meaning | Local equivalent |
|---|---|---|
| `turn_started` | Turn accepted | `conversation_turn_started` |
| `token` | Answer text; text in `data.content` | `llm_stream_chunk` (`data.chunk`) |
| `llm_call_started` / `llm_call_completed` | Model call; usage in `data.usage` | same |
| `tool_usage_started` / `tool_usage_finished` | Tool call; `data.tool_name`, `data.tool_args`, `data.output` | same |
| `lite_agent_execution_started` / `_completed` | An agent inside a flow method | same |
| `human_feedback_requested` | A `@human_feedback` method is waiting; `data.output`, `data.message` | same event name |
| `turn_completed` / `turn_failed` / `turn_paused` | Terminal for this turn: stop reading | `conversation_turn_completed` / `_failed` |

Pass anything else through as an AG-UI `CUSTOM` event while you develop, so nothing disappears without you noticing. Drop it once you know you don't need it.

---

## 3. Quirks observed, and the gateway rule for each

| Observed | Rule |
|---|---|
| Streamed `token` frames sometimes all arrived at the end, or not at all | If nothing streamed by the terminal frame, read `/chat/{id}/history` and send the assistant messages after the last user message as one message (`AguiTranslator.finish(reply)` does this) |
| `/history` lagged the final frame | Poll `/status/{kickoff_id}` until it is terminal before reading history |
| History repeated text you already streamed (a staged answer followed by the approved result) | Strip the prefix you already sent; send only the new tail |
| Timestamps had no zone | They are UTC. Use `parse_utc()`, or tool spans show up hours off |
| Nested values in `human_feedback_requested.data.output` sometimes arrived as their string form | Parse with `json.loads`, falling back to `ast.literal_eval`, before you render the approval card |
| A session started before a redeploy answered 404/410/422 | Start a new session and resend once. Tell the user the conversation context restarted |
| A turn left waiting on a person stayed `PAUSED` indefinitely | Expire it: reject after a timeout (300 s is a sensible default) and when the user sends a new question |

---

## 4. A paused turn becomes an AG-UI interrupt

1. While reading frames, remember the `human_feedback_requested` payload.
2. On the terminal frame, call `GET /status/{kickoff_id}`. If `state` is `PAUSED` (or you saw the request), close any open text message. Store `{session_id, kickoff_id, flow_id}` under a new interrupt id, then end the AG-UI run with `AguiTranslator.interrupt(...)`.
3. When the client's resume run arrives, deliver the decision to the platform. The deployment used here accepted `POST /resume_feedback` with `{"flow_id": "<flow_id or session_id>", "feedback": "approved"}`. **This endpoint is not on the public API reference.** Check it against your deployment and the [HITL guide](https://docs-platform.crewai.com/platform/en/guides/human-in-the-loop) before you build on it.
4. Poll `/status` on the returned `kickoff_id` until it is no longer `PAUSED`/`RUNNING`, then finish the AG-UI run with the tail from history.
5. Send the exact `emit` label (`approved`, `rejected`) as feedback, never free text. Exact labels are matched without an LLM. Free text goes to the decorator's `llm` (verified locally, see `source-receipts.md`).

---

## 5. Ending sessions

An open session keeps its execution `Running` in AMP. End it when the user leaves (use `navigator.sendBeacon` on page hide), on idle (for example 30 minutes), and on server shutdown:

- Answer (reject) any pending approval first. Never end a session that has a turn paused.
- Send an end message that your `route_turn` sends to the built-in `end` route, for example `if text.strip() == "/end": return "end"`. Then poll its `kickoff_id` until terminal. The public docs list no session-delete endpoint, and `exit_commands` only applies to the terminal `chat()`.

---

## 6. Gateway skeleton

```python
import json
import os

import httpx

TERMINAL = {"turn_completed", "turn_failed", "turn_paused"}


class AmpChat:
    def __init__(self) -> None:
        self.http = httpx.AsyncClient(
            base_url=os.environ["CREWAI_DEPLOYMENT_URL"].rstrip("/"),
            headers={"Authorization": f"Bearer {os.environ['CREWAI_DEPLOYMENT_TOKEN']}"},
            timeout=httpx.Timeout(300, connect=15),  # first turns can be slow
        )

    async def start(self) -> str:
        return (await self.http.post("/chat/start", json={})).raise_for_status().json()["session_id"]

    async def send(self, sid: str, text: str) -> str:
        r = await self.http.post(f"/chat/{sid}/message", json={"message": text, "stream": True})
        return r.raise_for_status().json()["kickoff_id"]

    async def frames(self, sid: str):
        params = {"events": "*", "last_event_id": "0-0"}
        async with self.http.stream("GET", f"/chat/{sid}/stream/events", params=params) as r:
            r.raise_for_status()
            async for line in r.aiter_lines():
                if line.startswith("data:"):
                    try:
                        frame = json.loads(line[5:].strip())
                    except json.JSONDecodeError:
                        continue
                    yield frame
                    if frame.get("type") in TERMINAL:
                        return

    async def status(self, kickoff_id: str) -> dict:
        return (await self.http.get(f"/status/{kickoff_id}")).raise_for_status().json()

    async def history(self, sid: str) -> list[dict]:
        return (await self.http.get(f"/chat/{sid}/history")).raise_for_status().json().get("messages", [])


def reply_since_last_user(messages: list[dict]) -> str:
    last_user = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=-1)
    return "\n\n".join(m["content"] for m in messages[last_user + 1 :] if m.get("role") == "assistant" and m.get("content"))
```

Per turn: `tr = AguiTranslator(...)`, yield `tr.start()`, then `tr.frame(f)` for each frame. On the terminal frame, check `status()` (section 4). Then yield `tr.finish(reply_since_last_user(await history(sid)))`. `finish` sends the history text only when no tokens streamed.

---

## 7. Identity

If the deployed flow needs to know who is asking, sign a short claim in your backend (HMAC with a secret both sides hold, user id and role, an expiry) and send it with the turn, in state or appended to the message. The flow verifies it and treats a missing, bad or expired claim as the least-privileged role. Redact the claim from anything you log or trace. Never accept a role the browser sends unsigned.
