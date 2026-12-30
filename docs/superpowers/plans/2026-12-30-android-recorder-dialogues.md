# Затея Android — диктофон и связанные диалоги · Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Надиктовать мысль без сети, получить результат один раз и продолжить именно эту тему голосом или текстом.

**Architecture:** Телефон сохраняет оригиналы и историю локально. Каждая диктовка начинает собственный разговор, который можно открыть из карточки без нового сетевого запроса. Gateway ведёт очередь, историю модели и уточнения по отдельному ключу разговора при общей базе знаний.

**Tech Stack:** Kotlin, Compose Material 3, Room, WorkManager, OkHttp, Android Keystore, FastAPI, SQLite, PostgreSQL, nginx.

**Spec:** [Утверждённая спецификация](../specs/2026-12-30-android-recorder-dialogues-design.md)

## Global Constraints

- Исполнение по AGENTS.md делегируется Sol. Основной агент независимо проверяет изменения, тесты, сборку и выпуск.
- Один профиль на пару HTTPS origin и X-Device-Id. Отдельный Bearer телефона. Без редиректов, логирования содержимого и резервных копий клиента.
- PCM16 LE, моно 16 кГц, максимум 19 200 000 байт (600 с), предупреждение на 570 с. Текст до 4000 символов.
- Один request_id на попытки одного хода. Одна очередь на разговор. Общие знания, раздельные истории и вопросы.
- Сохранить прошивки, Алису и Live. Непрерывный Live на телефоне, виджеты, обмен между телефонами и экраны знаний отложены.

## Review Focus

- Ответ 202 потерялся после приёма. После перезапуска появится ровно один результат.
- Заранее набранное «да» не должно подтвердить возникший позже вопрос.
- Смена сервера во время повторной отправки не раскроет токен и запись.
- Завершение процесса при записи оставит воспроизводимую часть только черновиком.
- Деталь в конце длинной записи доступна при обсуждении даже после вытеснения из истории.

---

## 1. Долговечная очередь Gateway

Пути сервера ниже относительно backend/src/voice_gateway/. Создать mobile/store.py,
mobile/test_store.py, postgres/test_mobile.py. Изменить postgres/schema.sql и postgres/server.py.

- [ ] Написать тесты на повтор, гонку двух одинаковых POST, несовпадение
  входа, разные устройства, восстановление незавершённых заданий и обновление схемы.
  `assert first.turn_id == duplicate.turn_id`, `assert len(store.pending()) == 1`.
- [ ] Запустить `pytest -q backend/src/voice_gateway/{mobile,postgres/test_mobile.py}`,
  убедиться, что нет MobileStore.
- [ ] Реализовать MobileStore.accept(owner, turn, payload) -> Job,
  get(owner, request_id) -> Job | None и pending() -> list[Job].
  Выделить queue.mobile_turns в существующей БД очереди. Уникальность по
  (owner, request_id), сверять conversation_id, kind, answer_to и хеш входа.
  Файл фиксировать до публикации задания. Контекст выводить из владельца и
  UUID разговора в отдельном пространстве имён. ID архива генерирует сервер.
- [ ] Добавить PostgreSQL v3 → v4, сохранить цепочку v1 → v2 → v3,
  выдать backend права на новую таблицу. Проверить чистую установку,
  повторный запуск и обновление из v3 с сохранённой voice_jobs на временном
  PostgreSQL. Не включать новую таблицу в импорт старых SQLite-архивов.
- [ ] Повторить тесты до PASS. Проверить дифф для коммита `gateway: persist mobile turns`.

## 2. Обработка и контекст

Создать mobile/worker.py, mobile/test_worker.py. Дополнить text_turns.py,
dialogue.py и при необходимости pipeline.py, сохраняя прежние значения по умолчанию.

- [ ] В тестах с подставными провайдерами проверить `assert stt.calls == 1`
  после восстановления обработанной диктовки и `assert result.reply == "Готово"`
  при сбое TTS. Добавить независимые A/B, повторное открытие, вопрос,
  просрочку, длинный исходник с искомым словом в конце.
- [ ] `pytest -q backend/src/voice_gateway/mobile/test_worker.py` должен выявить отсутствие обработчика.
- [ ] Реализовать MobileWorker.start(), close(), async process(job).
  Сериализовать ходы разговора, повторно проверять вопрос перед обработкой.
  PCM передать в существующий STT, текст сразу в TextTurnProcessor.
  Передавать единый context_id для истории, источников, вопроса и результата.
  Для выпавшего исходника включить начало и релевантные отрывки с пометкой
  о неполноте в пределах бюджета. Не дублировать исходник в истории.
- [ ] Сохранять транскрипт, затем результат и связи вопроса до TTS.
  Восстанавливать работу с последнего устойчивого этапа. Отдельно хранить
  processed и note_saved по квитанции. Не засчитывать уточнение за публикацию.
- [ ] Повторить тесты и `pytest -q backend/src/voice_gateway/{test_text_turns,test_pipeline,test_dialogue_pipeline}.py`.
  После PASS проверить изменения для `gateway: process independent mobile conversations`.

## 3. Контракт телефона и прокси

Создать mobile/api.py, mobile/test_api.py. Подключить в app.py.
Изменить deploy/alice.nginx.conf.template и deploy/test_alice_proxy.py.

- [ ] Проверить маршруты через TestClient и nginx. Ожидания для чужого
  результата и аудио — 404, плохого токена — 401, лишнего байта — 413,
  конфликта — 409, совпадающего повтора — 202. Прочие пути закрыты.
- [ ] `pytest -q backend/src/voice_gateway/mobile/test_api.py deploy/test_alice_proxy.py`
  должен выявить отсутствие маршрутов.
- [ ] Реализовать install_mobile_routes(app, store, worker, device_tokens).
  Префикс /api/voice/mobile. GET profile возвращает device_id, api_version=1,
  max_audio_bytes, max_text_chars. POST turns получает X-Request-Id,
  X-Conversation-Id, X-Kind (recording, voice, text), опциональный X-Answer-To,
  application/octet-stream или application/json с полем text. Идентификаторы UUID.
- [ ] GET requests/{request_id} возвращает request_id, conversation_id, turn_id,
  status (queued, processing, ready, failed), transcript, reply, processed,
  note_saved, audio_ready, error, question и resolution. Вопрос содержит
  id, text, expires_at (UTC Unix seconds), итог содержит question_id,
  source_request_id и note_saved. GET requests/{request_id}/audio выдаёт WAV.
  Ошибки содержат detail.error, для 409 различать idempotency_conflict,
  question_pending с вопросом и question_expired. Проверять владельца
  до чтения тела и в обработчике. Зарегистрировать запуск и остановку воркера.
- [ ] Повторить тесты до PASS с реальным прокси. Проверить изменения для
  `gateway: expose authenticated mobile endpoints`.

## 4. Профиль, история и доставка Android

Создать android/ с Gradle wrapper, модулем app, namespace org.zateya.mobile.
Пути Kotlin ниже относительно android/app/src/main/java/org/zateya/mobile/.
Создать Store.kt, Profile.kt, Gateway.kt, DeliveryWorker.kt и тесты
в android/app/src/test/java/org/zateya/mobile/DeliveryTest.kt.

- [ ] Подготовить сборку JDK 17, minSdk 26, compileSdk и targetSdk 35.
  Написать тесты транспорта и переходов состояния. После потери 202 ожидать
  `assertEquals(listOf("POST", "GET"), methods)`. Проверить 401,
  смену профиля в процессе, отсутствие редиректов, 409, временный сбой,
  вопрос перед очередным «да» и processed=true при note_saved=false.
- [ ] Из android/ запустить `./gradlew testDebugUnitTest` и проверить причину падения.
- [ ] Сохранить профили, разговоры и реплики в Room, оригиналы в приватных
  файлах, токен под ключом Keystore. Отключить backup. Проверять GET profile
  до привязки, назначать неподключённые записи только с подтверждением.
- [ ] Реализовать Gateway.send(turn), lookup(requestId), audio(requestId)
  по контракту шага 3. DeliveryWorker.doWork() с ограничением сети и backoff.
  Зафиксировать UUID и состояние до отправки, при неопределённости сначала GET.
  Повторить POST только после подтверждённого отсутствия. Исключить смену
  профиля у задания, при 401 приостановить профиль. В одной транзакции обновлять
  реплики и карточку источника. При вопросе превратить хвост очереди в черновики.
- [ ] Повторить тесты до PASS и проверить изменения для `android: persist and deliver conversations`.

## 5. Запись и воспроизведение

Создать RecorderService.kt, Pcm.kt, Playback.kt, AndroidManifest.xml,
тест PcmTest.kt в том же тестовом пакете и androidTest с проверкой восстановления.

- [ ] Проверить `assertEquals(19_200_000, limitBytes)`, границу 570 с,
  пустой и нечётный файл, аварийное завершение, ошибку записи и отказ в микрофоне.
- [ ] Запустить `./gradlew testDebugUnitTest --tests '*PcmTest'`, увидеть падение.
- [ ] Реализовать foreground service типа microphone, запущенный видимым
  приложением. AudioRecord пишет с ограничением размера. Остановка из
  уведомления и UI идемпотентна. При восстановлении обрезать неполный сэмпл,
  оставить пригодный файл черновиком. Голос чата требует предпрослушивания
  с выбором отправки или отмены, диктовка ставится в очередь сразу.
- [ ] Добавить воспроизведение PCM и WAV, освобождение ресурсов и подтверждение
  удаления локального оригинала с остановкой ещё не начатой отправки.
- [ ] Повторить тесты до PASS. Проверить изменения для `android: record offline and recover drafts`.

## 6. Интерфейс, сборка и выпуск

Создать MainActivity.kt, RecorderScreen.kt, ChatsScreen.kt, SettingsScreen.kt,
android/app/src/androidTest/java/org/zateya/mobile/FlowTest.kt и android/README.md.
Дополнить .github/workflows/ci.yml, сохранив обязательность Gateway tests.

- [ ] Написать сценарий Compose с тестовыми данными. Дважды открыть «Обсудить»
  и проверить `assertEquals(1, conversations.size)`, отсутствие нового POST,
  отдельный «＋», возврат к записи, отказ в микрофоне и отправку текста.
- [ ] Запустить `./gradlew connectedDebugAndroidTest` на эмуляторе и проверить падение.
- [ ] Реализовать экраны по спецификации. Показывать время, состояние доставки,
  черновики, расшифровку, озвучку, явное действие «Ответить на вопрос»,
  истечение и отдельные статусы «В заметках» и «Обработано».
- [ ] Добавить CI на GitHub-hosted для unit-тестов, lint, сборки и артефакта
  debug APK без секретов. Указать в README настройку отдельного устройства,
  права, ограничения и сценарии приёмки.
- [ ] Независимо выполнить `./gradlew testDebugUnitTest lintDebug assembleDebug connectedDebugAndroidTest`,
  `python -m pytest -q backend deploy/github deploy/test_*.py` и `git diff --check`.
  Проверить подпись APK. На доступном телефоне проверить сценарии A/B,
  блокировку экрана, уведомление, офлайн и восстановление связи. Отсутствие
  физической проверки отметить отдельно.
- [ ] Основной агент проверяет дифф и коммитит только файлы задачи, пушит ветку,
  открывает PR в main с описанием, снимками, проверками и рисками. Включает
  `gh pr merge --auto --squash`, сверяет Gateway tests и Codex review с HEAD,
  разбирает замечания и проверяет автоматическую поставку по push в main.
  Не запускать поставку вручную или повторно.

## 7. Поправка пользователя — непрерывный Live в диалоге

Этот пункт заменяет голосовые сообщения чата в шагах 3–6. Текст и диктофон сохраняются.

- [ ] В mobile/store.py, mobile/api.py и realtime_service.py проверить тестами
  разделение A/B одного телефона и двух владельцев. При X-Conversation-Id брать
  историю готовых ходов владельца по внутреннему API и отдельную память Live
  этого чата. Сохранить поведение прошивки без заголовка.
- [ ] В LiveSession.kt реализовать WSS /api/voice/realtime с ID устройства,
  Bearer и X-Conversation-Id. Одно подключение на сеанс. PCM16 24 кГц,
  960 байт за 20 мс в обе стороны. Проверить ready, speaking, listening,
  clear, played, done, прерывание и ошибки. Освобождать микрофон при выходе.
- [ ] В ChatsScreen.kt, MainActivity.kt и Store.kt оставить набор текста
  и явный запуск Live, убрать аудиочерновики чата. Проверить отказ в доступе,
  отсутствие сети, завершение и повторный вход. Диктофон остаётся автономным.
- [ ] Повторить все проверки, заменить снимки и описание в PR, сверить ревью
  с новым SHA и вернуть squash auto-merge только после проверки.

## 8. Замечания ревью PR 134

- [ ] Сохранить привязку к исходной записи при повторном уточнении и обновлять
  её карточку по подтверждённой публикации даже после закрытия первого вопроса.
  Проверить цепочку из двух вопросов и публикацию без исходного свидетельства.
- [ ] Завершать учёт mobile при окончательном отказе или таймауте. Проверить
  повторные попытки, окончательный отказ и повторное чтение результата.
- [ ] Повторить проверки из шагов 6–7, передать исправления в тот же PR.
- [ ] Разделить доступ к Live для телефона и платы. Проверить подключение
  телефона, пока плата ждёт ключевое слово, и сохранение ограничения одного
  сеанса прошивки и одного мобильного сеанса одновременно.
