# Поставка Затеи

После push в main GitHub Actions проверяет тот же коммит, собирает и тестирует
образы backend и alice-proxy, публикует их в GHCR и проверяет подписи Cosign
для workflow, SHA и digest. GHCR допускает анонимное чтение этих образов.
Повторный запуск workflow не выпускает версию.

Выделенный раннер получает секреты из zateya-production и два digest.
Он сохраняет локальные настройки, обновляет параметры в закрытом .env
и вызывает только sudo -n /usr/bin/systemctl restart zateya.service.
Не назначайте этому раннеру задания PR. Он имеет доступ к рабочим секретам
и выбирает версию кода из заданных репозиториев. Проверка подписи выполняется
в Actions и не защищает от подмены параметров на самом раннере.

## Установка

Администратор устанавливает deploy/compose.production.yml как
/opt/zateya/production/compose.yml и deploy/zateya.service в /etc/systemd/system.
Каталог и оба файла принадлежат root. Только /opt/zateya/production/.env
принадлежит zateya-runner с правами 0600. При переходе сохраните прежний
юнит и старый .env для отката. Перенесите настройки провайдеров и Алисы.
Для начальной конфигурации используйте два digest без префикса sha256:
и полный пароль worker. Выполните daemon-reload. Изменения статических
файлов устанавливаются до слияния PR. Секреты и версии меняются через Actions.

Проект Compose сохраняет имя zateya, тома PostgreSQL и /opt/zateya/data.
Проверяйте systemctl status zateya и docker compose -p zateya ps.
При ошибке pull прежние контейнеры продолжают работу. При ошибке up возможна
частичная замена. Для возврата версии используйте revert через проверенный PR.
Для отката самой миграции восстановите сохранённый юнит и выполните daemon-reload.
Не удаляйте тома. Старый .env и ключ доставки не удаляются автоматически.

## Восстановление связи с GitHub Actions

Единственный юнит раннера — zateya-runner.service. Главный процесс
runner-watchdog.py от пользователя zateya-runner запускает штатный runsvc.sh
и возвращает его код выхода. Только главный процесс может отправить
[WATCHDOG=trigger](https://man7.org/linux/man-pages/man3/sd_notify.3.html).
Он удаляет NOTIFY_SOCKET из окружения потомков. При срабатывании systemd
завершает группу через SIGTERM и запускает юнит заново через 10 секунд.
Периодического WatchdogSec нет. Если зависнет сам наблюдатель, по отсутствию
сигналов systemd его не перезапустит. Нужны Linux с cgroup v2 и Python 3.11+.

Локальная проверка ищет четыре пары таймаутов GitHubActionsService и BrokerServer
в последнем Runner_*.log с интервалами 100–120 секунд. Последняя пара
должна быть не старше восьми секунд. Слушателю должно быть хотя бы 370 секунд.
При наличии Runner.Worker, сетевого сокета слушателя, неизвестного процесса
или ошибки чтения проверка пропускает перезапуск. Непосредственно перед
уведомлением она проверяет условия повторно. Атомарной блокировки выдачи
задания нет. Пауза между попытками составляет 30 минут.

В том же процессе отдельный поток раз в 180 секунд запрашивает публичный
API GitHub без ключа. Из последних 20 запусков deploy.yml на push в main
рассматривается только один однозначно активный запуск первой попытки.
Нужны два последовательных наблюдения одного свободного задания restart
с метками self-hosted, linux, zateya-deploy и возраст от 300 секунд.
Обычная задержка обнаружения от 5 до 8 минут. В этой ветке открытый
сокет Listener допустим. Перед сигналом наблюдатель повторно читает конкретное
задание, проверяет отсутствие назначения и повторно проверяет тот же PID,
возраст и состав группы. При ошибке API серия сбрасывается. Локальная
проверка продолжает работать. Для обеих веток действует общая пауза 30 минут.
В журнал идут ID и возраст задания, причина пропуска или восстановления.
Наблюдатель не создаёт и не повторяет запуски Actions.

Если текущий юнит уже запускает этот наблюдатель, обновляется только
/usr/local/libexec/zateya-runner-watchdog.py из проверенного коммита.
Сохраните прежнюю копию файла для отката и перезапускайте свободный
раннер только после завершения выпуска. Перечитывать юнит не требуется.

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
sudo -u zateya-runner python3 -I /usr/local/libexec/zateya-runner-watchdog.py --check-queue
journalctl -u zateya-runner.service -n 30
```

При открытом соединении отсутствие свободного слушателя в выводе нормально.
Для отката восстановите файл из копии .before-watchdog, выполните
`sudo systemctl daemon-reload` и перезапустите zateya-runner.service.
Поставка контейнеров и права sudo остаются прежними.

## Проверка разделения Live и фонового анализа

После автоматического выпуска проверьте на сервере оба контейнера из учётной
записи администратора с доступом к Docker. Раннеру такой доступ не нужен.

```bash
for service in knowledge-semantic knowledge-review; do
  container="zateya-${service}-1"
  docker inspect --format '{{.Name}} {{.State.Health.Status}} {{.Config.Cmd}}' "$container"
  docker exec "$container" cat /sys/fs/cgroup/cpu.max
done
```

В обоих случаях ожидается `healthy`. На сервере с cgroup v2 у
`knowledge-semantic` в команде есть `--voice-only`, а первое поле
`cpu.max` равно `max`. У `knowledge-review` в команде есть `--background`,
и первое поле равно половине второго. Контейнеры используют одно сетевое
пространство для выхода через macvlan.

Если остался только совмещённый процесс, сравните SHA-256
`/opt/zateya/production/compose.yml` с `deploy/compose.production.yml`
из выпущенного коммита. Замена статического файла вступает в силу при
следующей автоматической поставке.
