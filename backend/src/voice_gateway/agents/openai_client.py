"""Bounded direct Chat Completions client for OpenAI-compatible providers."""

from __future__ import annotations

import asyncio
import json
import logging
import time

import httpx

from backend.src.voice_gateway.answers import answer_contract_issue
from backend.src.voice_gateway.models.hermes_response import HermesResponse
from backend.src.voice_gateway.hermes.validation import HermesValidationError, parse_hermes_response

from .base import AgentClientError, AgentReply, AgentRequest
from .config import LLMConfig
from .sessions import AgentSessionStore, IdempotencyConflict, input_digest
from backend.src.voice_gateway.usage.models import CallContext, Cost, UsageObservation
from backend.src.voice_gateway.usage.recorder import UsageRecorder

logger = logging.getLogger(__name__)


class OpenAICompatibleAgentClient:
    MAX_RESPONSE_BYTES = 1024 * 1024

    def __init__(
        self,
        config: LLMConfig,
        system_prompt: str,
        *,
        client: httpx.AsyncClient | None = None,
        sessions: AgentSessionStore | None = None,
        usage_recorder: UsageRecorder | None = None,
    ) -> None:
        self.config = config
        self.system_prompt = system_prompt
        self._client = client or httpx.AsyncClient()
        self._owns_client = client is None
        self._active: dict[str, asyncio.Task] = {}
        self.sessions = sessions
        self.usage_recorder = usage_recorder
        if sessions is not None:
            sessions.initialize()

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def cancel(self, request_id: str) -> None:
        task = self._active.get(request_id)
        if task and task is not asyncio.current_task():
            task.cancel()

    async def reset(self, device_id: str) -> None:
        if self.sessions is not None:
            self.sessions.reset(device_id)

    async def record_turn(self, device_id: str, request_id: str, transcript: str,
                          final_reply: str) -> bool:
        if self.sessions is None:
            return True
        return self.sessions.record_turn(device_id, request_id, transcript, final_reply)

    async def complete(self, request: AgentRequest) -> AgentReply:
        task = asyncio.current_task()
        started_at = time.monotonic()
        if task is not None:
            self._active[request.request_id] = task
        try:
            async with asyncio.timeout(self.config.timeout_seconds):
                session = None
                if self.sessions is not None:
                    try:
                        session = self.sessions.begin(
                            request.device_id, request.request_id,
                            input_digest(request.transcript, request.knowledge_context),
                        )
                    except IdempotencyConflict:
                        raise AgentClientError(
                            "idempotency_conflict", "Request ID was reused with different input"
                        ) from None
                    if session.cached is not None:
                        return AgentReply(**session.cached)
                messages = [
                    {"role": "system", "content": self.system_prompt},
                ]
                if self.sessions is not None:
                    messages.extend(self.sessions.history(request.device_id))
                messages.append({"role": "user", "content": self._user_message(request)})
                payload = await self._post(messages, request=request, phase="initial")
                content, model = self._extract_content(payload)
                parsed=None
                try:
                    parsed = parse_hermes_response(content)
                    issue=answer_contract_issue(parsed,request.knowledge_context)
                except HermesValidationError as exc:
                    logger.warning("LLM JSON/schema validation failed (request_id=%s, phase=initial, diagnostics=%s)",
                                   request.request_id, json.dumps(exc.safe_diagnostics, separators=(",", ":")))
                    issue="invalid_json_contract"
                if issue:
                    logger.warning("LLM response needs bounded repair (request_id=%s, reason=%s)",request.request_id,issue)
                    instruction=self._repair_instruction()
                    if issue!="invalid_json_contract":
                        instruction+=("\nAnswer validation: "+issue+". Return the complete JSON. "
                            "Preserve user intent: for a question set note.create=false, note.knowledge={operation:query,pages:[]}; "
                            "for dictation preserve its intended mutation and remove the inconsistent answer field. "
                            "Prefer citations:[{ref:ID}] using only exact candidate IDs from retrieved_pages[].quotes[].id. "
                            "Do not retype Cyrillic quotes when a supplied ref exists. Legacy path+quote must be exact. "
                            "Do not invent missing facts; use not_found if evidence is insufficient.")
                    repair_messages=[*messages,{"role":"assistant","content":content},
                                     {"role":"user","content":instruction}]
                    repaired_payload=await self._post(repair_messages,request=request,phase="repair")
                    content,repaired_model=self._extract_content(repaired_payload)
                    model=repaired_model or model
                    try:
                        parsed=parse_hermes_response(content)
                    except HermesValidationError as exc:
                        logger.warning("LLM JSON/schema validation failed (request_id=%s, phase=repair, diagnostics=%s)",
                                       request.request_id, json.dumps(exc.safe_diagnostics, separators=(",", ":")))
                        if issue=="invalid_json_contract":
                            raise AgentClientError("agent_invalid_response","LLM returned invalid JSON") from None
                        parsed=None
                    if parsed is None or answer_contract_issue(parsed,request.knowledge_context):
                        # One shared format/semantic repair budget. Never cache
                        # an invented answer or reinterpret its original intent.
                        parsed=HermesResponse.model_validate(dict(
                            reply="Не могу подтвердить ответ по найденным заметкам. Уточните вопрос или источник.",
                            note=dict(create=False,knowledge=dict(operation="query",pages=[]))))
                result = AgentReply(
                    reply=parsed.reply.strip(),
                    note=parsed.note.model_dump(mode="json", exclude_unset=True),
                    thread_id=f"device:{request.device_id}",
                    model=model or self.config.model,
                    provider="openai_compatible",
                    answer=parsed.answer.model_dump() if parsed.answer else None,
                    clarification=parsed.clarification.model_dump() if parsed.clarification else None,
                    dialogue_resolution=parsed.dialogue_resolution.model_dump() if parsed.dialogue_resolution else None,
                )
                if self.sessions is not None and session is not None:
                    self.sessions.save_result(
                        request.device_id, request.request_id, session.generation,
                        {"reply": result.reply, "note": result.note, "thread_id": result.thread_id,
                         "model": result.model, "provider": result.provider,
                         "clarification": result.clarification, "dialogue_resolution": result.dialogue_resolution,
                         "answer": result.answer},
                    )
                return result
        except TimeoutError:
            logger.warning(
                "LLM request timed out (request_id=%s, model=%s, elapsed_seconds=%.1f, configured_timeout_seconds=%.1f)",
                request.request_id,
                self.config.model,
                time.monotonic() - started_at,
                self.config.timeout_seconds,
            )
            raise AgentClientError("agent_timeout", "LLM request timed out", True) from None
        except httpx.TimeoutException:
            logger.warning(
                "LLM transport timed out (request_id=%s, model=%s, elapsed_seconds=%.1f)",
                request.request_id,
                self.config.model,
                time.monotonic() - started_at,
            )
            raise AgentClientError("agent_timeout", "LLM request timed out", True) from None
        except httpx.HTTPError:
            raise AgentClientError("agent_unavailable", "LLM endpoint is unavailable", True) from None
        finally:
            if self._active.get(request.request_id) is task:
                self._active.pop(request.request_id, None)

    @staticmethod
    def _user_message(request: AgentRequest) -> str:
        from .prompts import user_message

        return user_message(request.transcript, request.knowledge_context)

    @staticmethod
    def _repair_instruction() -> str:
        return "Исправь только формат и соответствие исходному JSON-контракту. Сохрани смысл и верни только корректный JSON без пояснений."

    async def _post(
        self, messages: list[dict[str, str]], *, request: AgentRequest, phase: str
    ) -> dict:
        request_id = request.request_id
        body: dict = {
            "model": self.config.model,
            "messages": messages,
            "max_tokens": self.config.max_tokens,
        }
        if self.config.response_format == "json_object":
            body["response_format"] = {"type": "json_object"}
        headers = {}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        url = f"{self.config.base_url}/chat/completions"
        started_at = time.monotonic()
        context = CallContext(
            request.turn_id or request.request_id, request.channel, "llm", self.config.model, phase
        )
        call_id = await self.usage_recorder.begin_call_async(context) if self.usage_recorder else None
        usage = UsageObservation()
        outcome = "error"
        logger.info("LLM request started (request_id=%s, phase=%s)", request_id, phase)
        try:
            async with self._client.stream(
                "POST", url, json=body, headers=headers, timeout=None
            ) as response:
                logger.info(
                    "LLM response headers received (request_id=%s, phase=%s, status=%s, elapsed_seconds=%.1f)",
                    request_id, phase, response.status_code, time.monotonic() - started_at,
                )
                if response.status_code != 200:
                    self._raise_status(response.status_code)
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > self.MAX_RESPONSE_BYTES:
                        raise AgentClientError("agent_invalid_response", "LLM response is too large")
                    data.extend(chunk)
            logger.info(
                "LLM response body received (request_id=%s, phase=%s, bytes=%s, elapsed_seconds=%.1f)",
                request_id, phase, len(data), time.monotonic() - started_at,
            )
            try:
                payload = json.loads(data)
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise AgentClientError("agent_invalid_response", "LLM returned invalid response JSON") from None
            if not isinstance(payload, dict):
                raise AgentClientError("agent_invalid_response", "LLM returned invalid response JSON")
            usage = self._usage(payload)
            if self.usage_recorder is not None:
                amount, currency = self.usage_recorder.reported_cost(context, payload)
                usage = UsageObservation(
                    input_tokens=usage.input_tokens,
                    output_tokens=usage.output_tokens,
                    reported_amount=amount,
                    reported_currency=currency,
                )
            outcome = "success"
            return payload
        except (TimeoutError, httpx.TimeoutException):
            outcome = "timeout"
            raise
        finally:
            if self.usage_recorder is not None:
                cost = (self.usage_recorder.price(context, usage) if outcome == "success"
                        else Cost(None, None, "unknown"))
                await self.usage_recorder.finish_call_async(
                    call_id, outcome=outcome, elapsed_seconds=time.monotonic() - started_at,
                    usage=usage, cost=cost,
                )

    @staticmethod
    def _usage(payload: dict) -> UsageObservation:
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            return UsageObservation()
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        return UsageObservation(
            input_tokens=prompt if isinstance(prompt, int) and not isinstance(prompt, bool) else None,
            output_tokens=completion if isinstance(completion, int) and not isinstance(completion, bool) else None,
        )

    @staticmethod
    def _raise_status(status: int) -> None:
        if status in (401, 403):
            raise AgentClientError("agent_auth_required", "LLM credentials were rejected")
        if status == 429:
            raise AgentClientError("agent_rate_limited", "LLM provider rate limit reached", True)
        if status >= 500:
            raise AgentClientError("agent_unavailable", "LLM provider is unavailable", True)
        raise AgentClientError("agent_config_error", "LLM provider rejected the request")

    @staticmethod
    def _extract_content(payload: dict) -> tuple[str, str | None]:
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise AgentClientError("agent_invalid_response", "LLM returned an invalid response")
        choice = choices[0]
        if choice.get("finish_reason") == "length":
            raise AgentClientError("agent_invalid_response", "LLM response was truncated")
        if choice.get("finish_reason") == "content_filter":
            raise AgentClientError("agent_invalid_response", "LLM response was refused")
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise AgentClientError("agent_invalid_response", "LLM returned an invalid response")
        content = message.get("content")
        if (message.get("tool_calls") or message.get("refusal")
                or not isinstance(content, str) or not content.strip()):
            raise AgentClientError("agent_invalid_response", "LLM returned an invalid response")
        model = payload.get("model")
        return content, model if isinstance(model, str) and model else None
