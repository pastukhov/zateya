# Развёртывание gateway из GitHub Actions

Pull request в `main` запускает **Gateway tests** на GitHub-hosted runner. Эту проверку требует отдельное правило для `main` без исключения для владельца. Владелец включает GitHub auto-merge с методом squash на готовом PR. Когда обязательная проверка проходит, GitHub выполняет merge и запускает **Deploy gateway** по push в `main`.

При push в `main` **Deploy gateway** сначала выполняет тот же набор проверок на точном SHA запуска. Шифрование настроек в окружении `zateya-production` и передача на self-hosted runner начинаются только после успешного CI. Ошибка, отмена или пропуск CI блокируют развёртывание.

Self-hosted runner передаёт защищённый заголовок и архив образа на stdin локальной команды `sudo -n /usr/local/libexec/zateya-apply`. Helper от имени root загружает `refs/heads/main` из `https://github.com/pastukhov/zateya.git`, сверяет SHA, обновляет checkout, загружает проверенный образ backend и перезапускает `zateya.service`. Успешное завершение шага подтверждает готовность backend и включённого Alice proxy.

В `/opt/zateya` нужен чистый checkout на локальной ветке `main`, которую можно обновлять fast-forward до GitHub `main`. Если история текущей серверной ветки разошлась с GitHub, сохраните её под отдельным именем, затем переключитесь на ветку от GitHub `main`. Compose использует существующие проект `zateya`, `.env` и каталог `data/`. Профиль `alice` включается через `COMPOSE_PROFILES=alice` в серверном `.env`. Файл `/opt/zateya/.env` должен принадлежать root, иметь режим `0600` и быть обычным файлом.

## Секреты и ротация

В Settings → Environments создайте `zateya-production`. В разделе **Deployment branches and tags** разрешите только ветку `main`. Сохраните действующие значения контейнера backend в отдельных secrets этого окружения: `LLM_API_KEY`, `VOICE_DEVICE_TOKENS`, `VOICE_API_KEY`, `ALICE_SKILL_ID` и `ALICE_ALLOWED_YANDEX_ID`. Пустой и отсутствующий secret `VOICE_API_KEY` дают пустое значение в контейнере.

В защищённой административной сессии сгенерируйте 32 случайных байта, закодированных стандартным Base64. Сохраните ключ в `/etc/zateya-delivery.key` с владельцем root и режимом `0600` и передайте его через stdin в secret `ZATEYA_DELIVERY_KEY` этого же окружения. Например, при начальной настройке из root-сессии с аутентифицированным `gh`:

```sh
umask 077
openssl rand -base64 32 > /etc/zateya-delivery.key
gh secret set ZATEYA_DELIVERY_KEY --repo pastukhov/zateya --env zateya-production < /etc/zateya-delivery.key
```

GitHub-hosted job шифрует настройки AES-256-GCM с привязкой к SHA, номеру workflow и попытке запуска. Self-hosted runner получает шифротекст, идентификаторы и архив образа. Root helper проверяет подлинность запроса и порядок запусков, затем сверяет итоговую конфигурацию Compose перед атомарной заменой `.env`. Файл `/var/lib/zateya-delivery/accepted` хранит номер последней принятой попытки и защищает от повторного применения старой конфигурации, в том числе на том же SHA. Причина отклонения запроса отображается в журнале шага workflow.

Для ротации обновите secrets окружения. Новые значения применятся при следующем push в `main`. При замене ключа доставки дождитесь завершения активной поставки и обновите ключ на сервере и в GitHub.

## Готовый образ и откат

CI упаковывает проверенный `zateya-voice-gateway:latest` через docker save
и gzip. Только push в main публикует архив в Actions на один день.
Артефакт публичного репозитория может быть скачан читателями. Контекст сборки
ограничен файлами backend и .dockerignore из Git. Серверные данные и настройки
в архив не входят. Для передачи достаточно штатного доступа Actions.

Перед переходом установить новую версию обработчика до слияния workflow.
Старый и новый протоколы несовместимы. Не менять ключ доставки при обновлении.
Нужны существующий образ с тегом latest, чистый checkout, Linux amd64,
UID/GID 1000:1000 и классическое хранилище образов Docker с идентификатором
по SHA-256 конфигурации. При переходе на containerd проверить представление
идентификатора до обновления.

Обработчик сверяет SHA-256 архива (до 1 ГиБ) с защищённым пакетом до docker
load, проверяет тег, идентификатор и пользователя. При ошибке запуска он
возвращает Git через reset --keep, образ по прежнему ID и точный .env.
После восстановления проверяет готовность и запущенный ID. Поставка при этом
остаётся неуспешной. При ошибке отката проверить журнал, квитанцию, Git HEAD,
тег и состояние контейнеров. Не удалять старые образы во время поставки.
Откат не восстанавливает данные томов и не защищает от отключения питания.

## Установка runner

Создайте выделенную учётную запись и группу `zateya-runner`. Проверьте, что учётная запись не входит в группы `sudo` и `docker` и не имеет прав записи в checkout, системные unit-файлы и каталог доставки. Для публичного репозитория настройте требование одобрения workflow от всех внешних участников и ограничьте доступ к записи в `main`.

Создайте каталог runner и распакуйте в него официальный дистрибутив GitHub Actions runner от имени `zateya-runner`. Команды загрузки и токен регистрации доступны в Settings → Actions → Runners → New self-hosted runner. В командах ниже `RUNNER_REGISTRATION_TOKEN` обозначает токен регистрации, полученный в GitHub.

```sh
sudo install -d -o zateya-runner -g zateya-runner -m 0700 /var/lib/zateya-runner
# После распаковки официального архива
sudo -u zateya-runner -H bash -c 'cd /var/lib/zateya-runner && exec ./config.sh "$@"' bash \
  --unattended --url https://github.com/pastukhov/zateya --token "$RUNNER_REGISTRATION_TOKEN" \
  --name home-server-2-zateya --labels zateya-deploy
sudo install -o zateya-runner -g zateya-runner -m 0700 \
  /var/lib/zateya-runner/bin/runsvc.sh /var/lib/zateya-runner/runsvc.sh
```

Выполните начальную установку от администратора из проверенного checkout:

```sh
sudo apt-get install python3-cryptography sudo
sudo install -d -o root -g root -m 0755 /usr/local/libexec /var/lib/zateya-delivery
sudo install -o root -g root -m 0755 deploy/github/zateya-deploy /usr/local/libexec/zateya-apply
sudo visudo -cf deploy/github/zateya-apply.sudoers
sudo install -o root -g root -m 0440 deploy/github/zateya-apply.sudoers /etc/sudoers.d/zateya-apply
sudo visudo -c
sudo install -o root -g root -m 0644 deploy/github/zateya-runner.service /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/zateya-runner.service
```

Проверьте, что sudo разрешает runner только каноническую команду без аргументов. Первая строка должна показать разрешение, следующие две должны завершиться ошибкой.

```sh
sudo -u zateya-runner sudo -n -l /usr/local/libexec/zateya-apply
sudo -u zateya-runner sudo -n -l /usr/local/libexec/zateya-apply extra
sudo -u zateya-runner sudo -n -l /usr/bin/id
```

Запустите runner после установки helper и правила sudo.

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now zateya-runner.service
sudo systemctl restart zateya-runner.service
```

При обновлении установите новую версию helper по тому же пути. После изменения unit-файла выполните `daemon-reload` и перезапустите runner. Журнал шага workflow показывает результат локального вызова и проверки готовности. Следующий push в `main` запустит новую поставку после исправления ошибки.

При переходе со старого транспорта после первого успешного развёртывания через sudo удалите строку выделенного SSH-ключа из root `authorized_keys`, а также локальные файлы `deploy-ssh`, `deploy-ssh.pub` и `deploy-known-hosts` из каталога runner.
