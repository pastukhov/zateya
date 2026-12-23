# Виртуальный диктофон Затеи

Запуск из корня репозитория на Linux с Python 3.12, uv, ffmpeg, curl и unzip.
Для первой установки загрузите открытые модели [Vosk](https://alphacephei.com/vosk/models)
и [Piper Irina](https://huggingface.co/rhasspy/piper-voices/tree/main/ru/ru_RU/irina/medium).
Модели хранятся вне Git. Учитывайте лицензии исходных моделей при распространении.

```bash
set -e
D="$HOME/.cache/zateya-voice-lab"
mkdir -p "$D"
uv venv --python 3.12 "$D/env"
uv pip install --python "$D/env/bin/python" -r backend/voice_lab/requirements.txt pytest
curl -fLsS https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip -o "$D/ru.zip"
for f in ru_RU-irina-medium.onnx ru_RU-irina-medium.onnx.json; do
  curl -fLsS "https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/irina/medium/$f" -o "$D/$f"
done
(cd "$D" && sha256sum -c - && unzip -qo ru.zip) <backend/voice_lab/models.sha256
```

## Повторный запуск

```bash
D="$HOME/.cache/zateya-voice-lab"
VOICE_LAB_MODELS="$D" "$D/env/bin/python" -m pytest -q backend/voice_lab
"$D/env/bin/python" -m backend.voice_lab.run --models "$D" > "$D/report.json"
```

Команда работает без API-ключа, аудиоустройств и подключения к рабочему серверу.
Ненулевой код выхода и failed_stages показывают сбой этапа. Качество поиска
и пропуски в аудите оцениваются отдельно. Каталоги с тестовыми записями,
Markdown и базой заданий автоматически удаляются по завершении.

- Piper создаёт русскую речь. HTTPX передаёт PCM16 mono 16 кГц через ASGI
  в обработчики Voice Gateway. Работают авторизация, очередь SQLite, Vosk,
  текстовый конвейер и KnowledgeStore. Повторный запрос использует тот же UUID.
- Детерминированный агент обрабатывает две фразы о встрече. Ответ строится из
  найденной цитаты. Проверяются исходный Markdown, отсутствие изменений при
  вопросе и непустой WAV 24 кГц. Это измерение транспорта и поиска.
  Качество произвольных ответов модели и акустика платы требуют отдельных проверок.
- Вторая временная папка содержит 46 связанных заметок. Сравниваются подбор
  кандидатов worker и полный перебор пар фрагментов на пяти известных конфликтах.
  Результат подбора требует проверки человеком или моделью. Полный перебор
  квадратичный и применяется только на маленьком корпусе.
- Время total_ms включает загрузку, ожидание готовности и скачивание звука.
  Синтез входа измерен отдельно. STT и TTS входят в ожидание. Общее время
  включает загрузку моделей. В журнал не выводятся ключи и тела исключений.
- WebSocket слушает случайный порт 127.0.0.1 на время двух реплик.
  По умолчанию эмулятор возвращает звук. Клиент начинает вторую передачу
  до окончания первой, отменяет генерацию и обрезает непрослушанную часть.
  При второй реплике `run_realtime(pcm, retrieval=True)` выполняет локальный
  VaultRetrieval по фиксированному вопросу о встрече в отдельном временном
  синтетическом vault. В отчёте retrieval содержится проверенная цитата
  решения, включая ссылочный идентификатор. Эмулятор по-прежнему возвращает
  исходные аудиобайты и не распознаёт речь. Платный режим не принимает
  параметр retrieval=True.

## Платный эксперимент

Только для изолированного процесса с доступом к ключу OpenAI. Не копируйте ключ на плату.
Для синтетической фразы передайте байты PCM16 mono 24 кГц в Python API.

```python
from backend.voice_lab.realtime import run_realtime
result = await run_realtime(pcm, live=True, synthetic_pcm=True,
                            api_key=key)
```

Используется [GPT-Realtime-2.1](https://developers.openai.com/api/docs/models/gpt-realtime-2.1)
с явной границей реплики. Сессия ограничена двумя ответами. В отчёт входят
числа входных и выходных токенов и количество ответов без достоверной
статистики. Лимит расходов устанавливается в OpenAI.
Стенд не включает Realtime в прошивке и не открывает сетевой порт для плат.
