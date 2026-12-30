"""Small, device-authenticated command set for Live. No model-generated actions."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import time
import uuid

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from .jobs.auth import owns_device
from .knowledge import voice_ratings
from .knowledge.review_voice import parse_command
from .knowledge.store import metadata, title_filename
from .models.hermes_response import HermesNote
from .text_turns import TextTurnRequest


class Utterance(BaseModel):
    session: str = Field(pattern=r"^[a-f0-9]{32}$")
    sequence: int = Field(ge=0, strict=True)
    idea: str = Field(default="", max_length=400)
    text: str = Field(min_length=1, max_length=4000)


@dataclass
class Conversation:
    sequence: int = -1
    text: str = ""
    reply: str = ""
    pending: tuple | None = None
    previous: str | None = None


def execute(processor, root, device, session, state, text, parsed, idea=""):
    kind, body = parsed
    pending, state.pending = state.pending, None
    key = ("live", session, device)
    if kind in ("topic", "hypothesis", "rate", "vote", "cancel_vote"):
        return processor.voice_ratings.handle(processor.knowledge, key, parsed, idea)
    processor.voice_ratings.sessions.pop(key, None)
    if kind == "cancel":
        return "Отменено."
    if kind == "confirm":
        if not pending or time.monotonic() >= pending[0]:
            return "Нет записи для подтверждения."
        _, text, (kind, body) = pending
    elif kind != "query":
        if not body.strip(" .!?"):
            return "Уточни, что записать."
        if kind == "append" and not state.previous:
            return "В этом разговоре пока нет записанной мысли."
        state.pending = (time.monotonic() + 60, text, parsed)
        return f'«{text}». Скажи «Подтверждаю запись» или «Отмена».'

    turn = str(uuid.uuid4())
    created = datetime.now(timezone.utc).isoformat()
    if kind in ("query", "resolve"):
        request = TextTurnRequest(turn, turn, device, session, "live", text, created, root / "live" / turn)
        result = processor._review_command(request)
        return result.reply if result else "Обзор противоречий сейчас недоступен."

    store = processor.knowledge
    job = dict(device_id=device, request_id=turn, turn_id=turn, created_at=created,
               channel="live", client_id=session)
    source = store.capture(job, text, defer=True)
    context = store.context(device, source, text)
    title = title_filename(body)[:80]
    if kind == "append":
        paths = [p["path"] for p in context["pages"] if p["path"].startswith("ideas/")
                 and state.previous in p["content"]
                 and metadata(p["content"].encode()).get("idea_id") == state.previous]
        if len(paths) != 1:
            return "Не удалось однозначно определить предыдущую мысль."
        body += f"\n\nДополнение к [[Затея/{paths[0][:-3]}]]"
        title = "Дополнение — " + title
    note = HermesNote(create=True, title=title, content=body, knowledge={"operation": "capture"})
    receipt = store.publish(source, device, note, context, "")
    state.previous = receipt["idea_id"]
    return receipt["reply"]


def install_commands(app, processor, tokens, root):
    conversations = {}

    @app.post("/api/voice/live/command", include_in_schema=False)
    async def handle(request: Request, item: Utterance):
        device = request.headers.get("X-Device-Id", "")
        if not device or not owns_device(device, request.headers.get("Authorization"), tokens):
            raise HTTPException(401)
        parsed = voice_ratings.dialog(item.text) or parse_command(item.text)
        if not parsed:
            raise HTTPException(400)
        if processor.knowledge is None:
            raise HTTPException(503)
        async with processor._lock_for(device):
            previous = conversations.get(device)
            if previous is None or previous[0] != item.session:
                if previous:
                    processor.voice_ratings.sessions.pop(("live", previous[0], device), None)
                    processor.review_voice.prompts.pop(("live", previous[0], device), None)
                conversations[device] = (item.session, Conversation())
            state = conversations[device][1]
            if item.sequence <= state.sequence:
                if item.sequence == state.sequence and item.text == state.text:
                    return {"reply": state.reply}
                raise HTTPException(409)
            state.sequence, state.text = item.sequence, item.text
            state.reply = "Не удалось подтвердить результат записи."
            state.reply = await asyncio.to_thread(execute, processor, root, device, item.session,
                                                  state, item.text, parsed, item.idea)
            return {"reply": state.reply}
