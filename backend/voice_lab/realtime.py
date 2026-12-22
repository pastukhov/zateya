"""Loopback, push-to-talk PCM24k WebSocket laboratory (no production imports at startup)."""

import asyncio
import base64
from contextlib import asynccontextmanager, closing, nullcontext
import json
from pathlib import Path
import secrets
import sqlite3
import time
import tempfile
from types import SimpleNamespace

MODEL = 'gpt-realtime-2.1'
RATE = 24000
MAX_INPUT = RATE * 2 * 60
CHUNK = 1920
# Two responses, using the model's entire context/output limits at audio rates.
RESERVATION = 2 * (128000 * 32 + 32000 * 64)


def _pcm(data):
    if not isinstance(data, bytes) or len(data) % 2 or not 4800 <= len(data) <= MAX_INPUT:
        raise ValueError('Expected PCM16 mono 24 kHz, between 100 ms and 60 seconds')


def _shared_budget(path):
    if path is None:
        raise ValueError('Existing shared budget required')
    path = Path(path).absolute()
    if path.name != 'semantic.sqlite' or not path.is_file() or path.resolve() != path:
        raise ValueError('Existing shared budget required')
    from backend.src.voice_gateway.knowledge.audit_budget import Budget, _APPLICATION_ID
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
            if db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID:
                raise ValueError
            # A freshly initialized audit ledger cannot stand in for shared accounting.
            imports = {row[0] for row in db.execute('SELECT source FROM audit_imports')}
            if not {'17419889297', '17420819763'} <= imports:
                raise ValueError
    except (sqlite3.Error, ValueError):
        raise ValueError('Existing shared budget required') from None
    return Budget(path.parent / 'unused-vault', path, 100_000_000, None)


def _synthetic_retrieval(question):
    """Retrieve cited evidence from a temporary, exclusively synthetic corpus."""
    from backend.src.voice_gateway.answers import resolve_citation
    from backend.src.voice_gateway.knowledge.retrieval import VaultRetrieval

    with tempfile.TemporaryDirectory(prefix="realtime-fixture-") as directory:
        vault = Path(directory)
        (vault / "Встреча.md").write_text(
            "# Встреча\n\nРешили провести встречу в пятницу.\n", encoding="utf-8")
        (vault / "Черновик.md").write_text(
            "# Черновик\n\nПредлагали встречу в четверг.\n", encoding="utf-8")
        context = VaultRetrieval(vault).search(question)
        citations = []
        for page in context["retrieved_pages"]:
            for citation in page["quotes"]:
                resolved = resolve_citation(SimpleNamespace(ref=citation["id"]), context)
                if resolved is None or resolved[1] not in (vault / resolved[0]["path"]).read_text(encoding="utf-8"):
                    raise RuntimeError("Invalid synthetic citation")
                citations.append({"path": page["path"], "ref": citation["id"], "quote": resolved[1]})
        return {"question": question, "citations": citations, "citation_verified": bool(citations)}


class Emulator:
    """Provider-shaped event stream. Echoes fixture bytes, never performs speech inference."""
    def __init__(self, retrieval=False):
        self.retrieval = retrieval
        self.tool_output = None
        self.pending_pcm = None
        self.events = asyncio.Queue()
        self.buffer = bytearray()
        self.producer = None
        self.turn = 0

    async def send(self, message):
        event = json.loads(message)
        kind = event['type']
        if kind == 'input_audio_buffer.append':
            self.buffer.extend(base64.b64decode(event['audio']))
        elif kind == 'conversation.item.create':
            item = event["item"]
            if item["type"] != "function_call_output" or item["call_id"] != "fixture-search":
                raise ValueError("Unexpected tool output")
            self.tool_output = json.loads(item["output"])
        elif kind == 'response.create':
            if self.pending_pcm is not None:
                if not self.tool_output or not self.tool_output["citation_verified"]:
                    raise RuntimeError("Missing validated tool output")
                self.producer = asyncio.create_task(self._respond(self.pending_pcm))
                self.pending_pcm = None
                return
            self.turn += 1
            pcm = bytes(self.buffer)
            self.buffer.clear()
            if self.retrieval and self.turn == 2:
                self.pending_pcm = pcm
                await self.events.put({
                    "type": "response.function_call_arguments.done",
                    "name": "search_vault",
                    "call_id": "fixture-search",
                    "arguments": json.dumps({"question": "Когда встреча?"}),
                })
                return
            self.producer = asyncio.create_task(self._respond(pcm))
        elif kind == 'response.cancel':
            self.producer.cancel()
            await asyncio.gather(self.producer, return_exceptions=True)
            await self.events.put({'type': 'response.done', 'response': {'status': 'cancelled'}})
        elif kind in ('input_audio_buffer.commit', 'conversation.item.truncate'):
            pass

    async def _respond(self, pcm):
        for offset in range(0, len(pcm), CHUNK):
            await self.events.put({
                'type': 'response.output_audio.delta',
                'item_id': f'item-{self.turn}', 'content_index': 0,
                'delta': base64.b64encode(pcm[offset:offset + CHUNK]).decode(),
            })
            await asyncio.sleep(.025)
        await self.events.put({'type': 'response.done', 'response': {'status': 'completed'}})

    async def recv(self):
        return json.dumps(await self.events.get())

    async def close(self):
        if self.producer:
            self.producer.cancel()
            await asyncio.gather(self.producer, return_exceptions=True)


@asynccontextmanager
async def _provider(live, api_key, connect, retrieval=False):
    if not live:
        emulator = Emulator(retrieval)
        try:
            yield emulator
        finally:
            await emulator.close()
        return
    async with connect(
        f'wss://api.openai.com/v1/realtime?model={MODEL}',
        additional_headers={'Authorization': f'Bearer {api_key}'},
        proxy=None, open_timeout=10,
    ) as ws:
        async def wait_for(kind):
            while True:
                event = json.loads(await ws.recv())
                if event['type'] == 'error':
                    raise RuntimeError('Realtime provider error')
                if event['type'] == kind:
                    return
        await wait_for('session.created')
        await ws.send(json.dumps({
            'type': 'session.update',
            'session': {
                'type': 'realtime', 'model': MODEL, 'output_modalities': ['audio'],
                'instructions': 'This is an isolated synthetic audio test. Reply briefly in audio.',
                'max_output_tokens': 1024,
                'audio': {
                    'input': {'format': {'type': 'audio/pcm', 'rate': RATE}, 'turn_detection': None},
                    'output': {'format': {'type': 'audio/pcm', 'rate': RATE}, 'voice': 'marin'},
                },
            },
        }))
        await wait_for('session.updated')
        yield ws


async def _bridge(ws, provider, fixture, report):
    async def send(kind, **fields):
        await provider.send(json.dumps({'type': kind, **fields}))

    buffer = bytearray()
    turns = 0
    active = False
    cancelled = False
    current_item = None
    content_index = 0
    sent_bytes = 0
    async def incoming():
        nonlocal turns, active, cancelled, sent_bytes, current_item, content_index
        async for message in ws:
            if isinstance(message, bytes):
                if len(message) % 2 or len(buffer) + len(message) > len(fixture):
                    raise ValueError('Invalid PCM chunk')
                # Even with a local client, forward only the supplied synthetic fixture.
                if fixture[len(buffer):len(buffer) + len(message)] != message:
                    raise ValueError('Unexpected fixture bytes')
                buffer.extend(message)
                report['input_bytes'] += len(message)
                if active and sent_bytes:
                    report['duplex'] = True
                await send('input_audio_buffer.append', audio=base64.b64encode(message).decode())
            elif message == 'commit':
                if buffer != fixture or active or turns >= 2:
                    raise ValueError('Invalid commit')
                buffer.clear()
                turns += 1
                active, cancelled, sent_bytes, current_item = True, False, 0, None
                await send('input_audio_buffer.commit')
                await send('response.create', response={'output_modalities': ['audio']})
            elif message.startswith('interrupt:'):
                played = int(message.removeprefix('interrupt:'))
                if not 0 <= played <= sent_bytes or played % 2:
                    raise ValueError('Invalid playback offset')
                if not active or not current_item or cancelled or turns != 1:
                    raise ValueError('Invalid interrupt')
                cancelled = True
                await send('response.cancel')
                # The virtual client consumes its first chunk immediately and discards queued audio.
                await send('conversation.item.truncate', item_id=current_item,
                           content_index=content_index, audio_end_ms=played * 1000 // (RATE * 2))
            else:
                raise ValueError('Unsupported lab event')

    async def outgoing():
        nonlocal active, sent_bytes, current_item, content_index
        while True:
            event = json.loads(await provider.recv())
            kind = event['type']
            if kind == 'error':
                raise RuntimeError('Realtime provider error')
            if kind == 'response.function_call_arguments.done' and isinstance(provider, Emulator) and provider.retrieval:
                if event["name"] != "search_vault" or turns != 2 or "retrieval" in report:
                    raise RuntimeError("Unexpected synthetic function call")
                arguments = json.loads(event["arguments"])
                evidence = await asyncio.to_thread(_synthetic_retrieval, arguments["question"])
                report["retrieval"] = evidence
                await send("conversation.item.create", item={
                    "type": "function_call_output", "call_id": event["call_id"],
                    "output": json.dumps(evidence, ensure_ascii=False),
                })
                await send("response.create", response={"output_modalities": ["audio"]})
            if kind == 'response.output_audio.delta':
                if cancelled:
                    continue
                audio = base64.b64decode(event['delta'], validate=True)
                if not audio or len(audio) % 2:
                    raise ValueError('Invalid output PCM')
                current_item, content_index = event['item_id'], event['content_index']
                sent_bytes += len(audio)
                report['output_bytes'] += len(audio)
                await ws.send(audio)
            if kind == 'response.done':
                active = False
                response = event['response']
                status = response['status']
                report['_usage'].append(response.get('usage'))
                if status == 'cancelled' and cancelled:
                    report['interrupted'] = True
                    await ws.send('interrupted')
                elif status == 'completed' and not cancelled and sent_bytes > 0:
                    report['completed_responses'] += 1
                    report['resumed_audio_bytes'] = sent_bytes
                    await ws.send('completed')
                    if turns == 2:
                        return
                else:
                    raise RuntimeError('Unexpected response status')

    tasks = [asyncio.create_task(incoming()), asyncio.create_task(outgoing())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def _virtual_client(ws, pcm):
    async def push(data):
        for offset in range(0, len(data), CHUNK):
            await ws.send(data[offset:offset + CHUNK])
    await push(pcm)
    await ws.send('commit')
    first = await ws.recv()
    if not isinstance(first, bytes):
        raise RuntimeError('Expected audio')
    # Capture starts while a response is still in flight, then interrupt generation.
    await ws.send(pcm[:CHUNK])
    await ws.send(f'interrupt:{len(first)}')
    while await ws.recv() != 'interrupted':
        pass
    await push(pcm[CHUNK:])
    await ws.send('commit')
    while await ws.recv() != 'completed':
        pass


async def run_realtime(pcm: bytes, *, live=False, api_key=None, ledger_path=None,
                       synthetic_pcm=False, retrieval=False):
    """Run isolated loopback duplex test; live requires approved synthetic fixtures and ledger."""
    _pcm(pcm)
    if live and retrieval:
        raise ValueError("Synthetic retrieval is available only in the emulator")
    if live and (not api_key or not synthetic_pcm):
        raise ValueError('Live requires an explicit key and synthetic PCM confirmation')
    budget_context = _shared_budget(ledger_path) if live else nullcontext()
    with budget_context as budget:
        report = dict(mode='live' if live else 'emulator', input_bytes=0, output_bytes=0,
                      interrupted=False, duplex=False, completed_responses=0,
                      spent_micro_usd=0, _usage=[])
        reservation = None
        if budget and budget.snapshot()['remaining_micro_usd'] < RESERVATION:
            raise ValueError('budget_exhausted')
        from websockets.asyncio.server import serve
        from websockets.asyncio.client import connect

        claimed = False

        token = secrets.token_urlsafe(24)
        outcome = asyncio.get_running_loop().create_future()

        async def handler(ws):
            nonlocal claimed, reservation
            if ws.request.path != '/' + token or claimed:
                await ws.close(code=1008)
                return
            claimed = True
            try:
                async with _provider(live, api_key, connect, retrieval) as provider:
                    # Reserve once, after handshake but before the first billable audio.
                    if budget:
                        reservation, stop = budget.reserve(RESERVATION)
                        if stop:
                            raise ValueError(stop)
                    await _bridge(ws, provider, pcm, report)
                outcome.set_result(None)
            except Exception:
                outcome.set_result('Realtime session failed')
                await ws.close(code=1011)

        started = time.monotonic()
        async with asyncio.timeout(90):
            async with serve(handler, '127.0.0.1', 0, max_size=MAX_INPUT) as server:
                port = server.sockets[0].getsockname()[1]
                async with connect(f'ws://127.0.0.1:{port}/{token}', proxy=None) as ws:
                    await _virtual_client(ws, pcm)
                if await outcome:
                    raise RuntimeError('Realtime session failed')
        if retrieval and not report.get('retrieval', {}).get('citation_verified'):
            raise RuntimeError("Synthetic retrieval did not complete")
        report['elapsed_ms'] = round((time.monotonic() - started) * 1000)
        usage = report.pop('_usage')
        if budget:
            actual = _upper_cost(usage)
            report['input_tokens'] = sum(item['input_tokens'] for item in usage)
            report['output_tokens'] = sum(item['output_tokens'] for item in usage)
            budget.settle(reservation, actual)
            report['spent_micro_usd'] = actual
        return report


def _upper_cost(usage):
    if len(usage) != 2 or any(
        not isinstance(item, dict) or any(
            type(item.get(key)) is not int or item[key] <= 0
            for key in ('input_tokens', 'output_tokens', 'total_tokens'))
        or item['input_tokens'] + item['output_tokens'] != item['total_tokens']
        for item in usage
    ):
        raise ValueError('Usage uncertain; reservation retained')
    # Charge all tokens at the upper audio rates, including cached and text tokens.
    actual = sum(item['input_tokens'] * 32 + item['output_tokens'] * 64 for item in usage)
    if actual > RESERVATION:
        raise ValueError('Usage exceeds reservation')
    return actual
