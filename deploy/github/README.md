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
На подготовку обоих образов отведено 14 минут с начала обработки пакета.
Одна попытка загрузки длится до 11 минут. При ошибке docker pull юнит
повторяет загрузку один раз через 5 секунд в пределах общего срока.
При ошибке проверки подписи загрузка этого образа не начинается.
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

Единственный юнит раннера — zateya-runner.service. Главный процесс
runner-watchdog.py от пользователя zateya-runner запускает штатный runsvc.sh
и возвращает его код выхода. Только главный процесс может отправить
[WATCHDOG=trigger](https://man7.org/linux/man-pages/man3/sd_notify.3.html).
Он удаляет NOTIFY_SOCKET из окружения потомков. При срабатывании systemd
завершает группу через SIGTERM и запускает юнит заново через 10 секунд.
Периодического WatchdogSec нет. Если зависнет сам наблюдатель, по отсутствию
сигналов systemd его не перезапустит. Нужны Linux с cgroup v2 и Python 3.11+.

Проверка ищет четыре пары таймаутов GitHubActionsService и BrokerServer
в последнем Runner_*.log с интервалами 100–120 секунд. Последняя пара
должна быть не старше восьми секунд. Слушателю должно быть хотя бы 370 секунд.
При наличии Runner.Worker, сетевого сокета слушателя, неизвестного процесса
или ошибки чтения проверка пропускает перезапуск. Непосредственно перед
уведомлением она проверяет условия повторно. Атомарной блокировки выдачи
задания нет. Пауза между попытками составляет 30 минут.

После автоматической поставки и завершения заданий GitHub Actions
администратор один раз обновляет файлы на сервере. Сохраните старый
юнит для отката. На этом сервере отдельную службу восстановления
не устанавливали.

```bash
cd /opt/zateya/deploy/github &&
sudo systemd-analyze verify ./zateya-runner.service &&
sudo cp -n /etc/systemd/system/zateya-runner.service /etc/systemd/system/zateya-runner.service.before-watchdog &&
sudo install -D -o root -g root -m 0644 runner-watchdog.py /usr/local/libexec/zateya-runner-watchdog.py &&
sudo install -o root -g root -m 0644 zateya-runner.service /etc/systemd/system/ &&
sudo systemctl daemon-reload &&
sudo systemctl restart zateya-runner.service
```

Диагностика без отправки сигнала и просмотр событий:

```bash
sudo -u zateya-runner python3 -I /usr/local/libexec/zateya-runner-watchdog.py --check
journalctl -u zateya-runner.service -n 30
```

При открытом соединении отсутствие свободного слушателя в выводе нормально.
Для отката восстановите файл из копии .before-watchdog, выполните
`sudo systemctl daemon-reload` и перезапустите zateya-runner.service.
Поставка контейнеров и права sudo остаются прежними.
