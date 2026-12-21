# Поставка Затеи

При push в main [GitHub Actions](../../.github/workflows/deploy.yml)
проверяет точный SHA, собирает и тестирует два образа linux/amd64, публикует
их в GHCR и подписывает через Cosign и GitHub OIDC. Только job публикации
получает packages:write и id-token:write. Подпись попадает в публичный
журнал прозрачности Sigstore.

| Образ | Потребители |
| --- | --- |
| ghcr.io/pastukhov/zateya/backend | backend, knowledge-worker, knowledge-semantic |
| ghcr.io/pastukhov/zateya/alice-proxy | alice-proxy |

## Права и данные

Ограничьте GitHub environment zateya-production веткой main. Храните там
LLM_API_KEY, VOICE_DEVICE_TOKENS, VOICE_API_KEY, ALICE_SKILL_ID,
ALICE_ALLOWED_YANDEX_ID, ZATEYA_AUDIT_OPENAI_KEY и ZATEYA_DELIVERY_KEY.
Пустым может быть VOICE_API_KEY. Последний ключ совпадает с существующим
/etc/zateya-delivery.key (32 байта в Base64, root, 0600).

GitHub-hosted job шифрует настройки, номер выпуска, SHA и digest через
AES-GCM. Self-hosted runner получает шифротекст и временный GITHUB_TOKEN
с packages:read. Он записывает запрос в заранее созданный файл inbox,
выполняет единственную разрешённую команду sudo и сверяет номер и SHA
в квитанции released. Раннер не входит в группы sudo и docker. Не используйте
его для PR и сторонних задач.

[Юнит](../zateya.service) содержит код поставки в StandardInputText.
Он очищает inbox после чтения, проверяет подлинность пакета и номер относительно
accepted, сверяет main, сертификат GitHub для deploy.yml и SHA. Загрузка
идёт по digest. Временная авторизация GHCR живёт в /run только при загрузке.
Compose получает ссылки на образы и настройки из /opt/zateya/.env (root, 0600).
Не публикуйте вывод compose config или docker inspect. Ключ OpenAI передаётся
только knowledge-semantic. Сервис работает постоянно и обрабатывает новые заметки.
Первый снимок и повторный запуск с тем же содержимым не вызывают OpenAI.

## Разовый переход на существующем сервере

Нужны чистая ветка main в /opt/zateya, существующие каталоги data и Obsidian,
.env, действующий счётчик /var/lib/zateya-delivery/accepted и настроенный runner
с меткой zateya-deploy. Каталог /var/lib/zateya-delivery принадлежит root,
запрещайте запись в него другим пользователям. На сервере используются
Docker Compose v2, Cosign 2.6.2, git, Python 3 с cryptography и systemd 259.
Для ранее установленного сервиса выполните из проверенной ревизии

```bash
sudo visudo -cf deploy/github/workflow.sudoers &&
sudo systemd-analyze verify deploy/zateya.service &&
sudo install -o zateya-runner -g zateya-runner -m 0600 /dev/null /var/lib/zateya-delivery/inbox &&
sudo install -o root -g root -m 0644 deploy/zateya.service /etc/systemd/system/zateya.service &&
sudo install -o root -g root -m 0440 deploy/github/workflow.sudoers /etc/sudoers.d/zateya-runner &&
sudo systemctl daemon-reload &&
sudo systemctl restart zateya-runner.service
```

Проверьте sudo -l -U zateya-runner. Допустима только команда
`/usr/bin/systemctl restart zateya.service`. Старый zateya-apply больше
не используется. Обновления юнита требуют установки администратором.

## Эксплуатация

Юнит oneshot с RemainAfterExit. Состояние active (exited) нормально.
Обычный старт без запроса использует локальные образы. При перезапуске
с запросом ExecStop оставляет текущий стек до проверки. При обычной остановке
Compose останавливает сервисы. После запуска проверяется готовность шлюза
и активного Alice proxy. При ошибке активации юнит возвращает старый .env
и запускает прежние образы, если они сохранены локально. Checkout не откатывается.
При неудачной поставке квитанция не обновляется, даже если восстановление
прошло успешно. Для диагностики используйте journalctl -u zateya.service.
Следующий выпуск проходит через PR и обязательный CI. Ручных поставок нет.

## Восстановление связи с GitHub Actions

При зависании канала получения заданий процесс может оставаться живым.
Для отдельной службы наблюдения нужны Linux с cgroup v2, Python 3.11+
и штатный layout runner в /var/lib/zateya-runner. Проверка выполняется
от zateya-runner без sudo, ключей, сетевых запросов и доступа к Docker.

Служба ищет в последнем Runner_*.log четыре пары сообщений о таймауте
GitHubActionsService и BrokerServer с интервалами 100–120 секунд.
Последняя пара должна быть не старше восьми секунд. Для нового слушателя действует пауза 370 секунд, чтобы исключить ошибки предыдущего процесса. При открытом сетевом
сокете слушателя, другом процессе в группе (включая Runner.Worker),
неизвестной структуре процессов или ошибке чтения восстановление пропускается.
Перед SIGINT проверка повторяется. Сигнал направляется только Runner.Listener
через pidfd. Перезапуск обеспечивает штатный runsvc или Restart=always.
Между попытками проходит минимум 30 минут. Проверки снижают риск гонки
при начале задания, но атомарной блокировки выдачи заданий у наблюдателя нет.

Установка администратором после штатной поставки из main на домашнем сервере:

```bash
cd /opt/zateya/deploy/github &&
sudo install -D -o root -g root -m 0644 runner-recovery.py /usr/local/libexec/zateya-runner-recovery.py &&
sudo install -o root -g root -m 0644 zateya-runner-recovery.service /etc/systemd/system/ &&
sudo systemctl daemon-reload &&
sudo -u zateya-runner /usr/bin/python3 -I /usr/local/libexec/zateya-runner-recovery.py --check &&
sudo systemctl enable --now zateya-runner-recovery.service
```

Проверка без отправки сигнала доступна через --check. После обновления
runner сверить формат журнала и пути процессов. Для просмотра событий
использовать `journalctl -u zateya-runner-recovery.service`.
Отключение через `sudo systemctl disable --now zateya-runner-recovery.service`
оставляет раннер и контейнеры Затеи запущенными.
