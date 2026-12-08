# Развёртывание gateway из GitHub Actions

Push в `main` и ручной запуск workflow **Deploy gateway** из `main` передают на сервер SHA и зашифрованные настройки. Успешный receipt означает, что сервер сверил SHA с GitHub, обновил checkout, применил настройки и проверил готовность backend и включённого Alice proxy.

В `/opt/zateya` нужен чистый checkout на локальной ветке `main`, которую можно обновлять fast-forward до GitHub `main`. Если история текущей серверной ветки разошлась с GitHub, сохраните её под отдельным именем, затем переключитесь на ветку от GitHub `main`. Compose использует существующие проект `zateya`, `.env` и каталог `data/`. Профиль `alice` включается через `COMPOSE_PROFILES=alice` в серверном `.env`. Файл `/opt/zateya/.env` должен принадлежать root, иметь режим `0600` и быть обычным файлом.

## Секреты и ротация

В Settings → Environments создайте `zateya-production`. В разделе **Deployment branches and tags** разрешите только ветку `main`. Сохраните действующие значения контейнера backend в отдельных secrets этого окружения: `LLM_API_KEY`, `VOICE_DEVICE_TOKENS`, `VOICE_API_KEY`, `ALICE_SKILL_ID` и `ALICE_ALLOWED_YANDEX_ID`. Пустой и отсутствующий secret `VOICE_API_KEY` дают пустое значение в контейнере.

В защищённой административной сессии сгенерируйте 32 случайных байта, закодированных стандартным Base64. Сохраните ключ в `/etc/zateya-delivery.key` с владельцем root и режимом `0600` и передайте его через stdin в secret `ZATEYA_DELIVERY_KEY` этого же окружения. Например, при начальной настройке из root-сессии с аутентифицированным `gh`:

```sh
umask 077
openssl rand -base64 32 > /etc/zateya-delivery.key
gh secret set ZATEYA_DELIVERY_KEY --repo pastukhov/zateya --env zateya-production < /etc/zateya-delivery.key
```

GitHub-hosted job шифрует настройки AES-256-GCM с привязкой к SHA, номеру workflow и попытке запуска. Self-hosted runner получает только шифротекст и идентификаторы. Root helper проверяет подлинность запроса и порядок запусков, затем сверяет итоговую конфигурацию Compose перед атомарной заменой `.env`. Файл `/var/lib/zateya-delivery/accepted` хранит номер последней принятой попытки и защищает от повторного применения старой конфигурации, в том числе на том же SHA. При ошибке аутентификации запроса причину можно найти в журнале `zateya-deploy.service`.

Для ротации обновите нужные secrets окружения и запустите **Deploy gateway** на актуальной `main`. При замене ключа доставки дождитесь завершения активного запуска, обновите ключ на сервере и в GitHub, затем запустите workflow. При повторе текущего запуска выбирайте **Re-run all jobs**, чтобы шифрование использовало номер новой попытки.

Compose применяет изменённое окружение при пересоздании backend. Обычный `docker compose restart` сохраняет окружение существующего контейнера. Если сборка или проверка готовности завершается ошибкой после замены файла, helper атомарно восстанавливает прежний `.env` и снова запускает Compose с прежними настройками, используя имеющиеся образы. Checkout остаётся на запрошенном SHA. Журнал сообщает об ошибке восстановления Compose отдельно.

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
sudo apt-get install python3-cryptography
sudo install -d -o root -g root -m 0755 /usr/local/libexec /var/lib/zateya-delivery
sudo install -o root -g zateya-runner -m 0660 /dev/null /var/lib/zateya-delivery/request
sudo install -o root -g root -m 0644 /dev/null /var/lib/zateya-delivery/receipt
sudo install -o root -g root -m 0755 deploy/github/zateya-deploy /usr/local/libexec/
sudo install -o root -g root -m 0644 deploy/github/zateya-deploy.{path,service} /etc/systemd/system/
sudo install -o root -g root -m 0644 deploy/github/zateya-runner.service /etc/systemd/system/
sudo systemd-analyze verify /etc/systemd/system/zateya-deploy.{path,service} /etc/systemd/system/zateya-runner.service
sudo systemctl daemon-reload
sudo systemctl enable --now zateya-deploy.path zateya-runner.service
```

При обновлении helper или unit-файлов повторите команды их установки, `daemon-reload` и `systemctl restart zateya-deploy.path`. Для диагностики используйте `sudo journalctl -u zateya-deploy.service -n 100`. Если проверка готовности завершилась ошибкой после обновления checkout, ручной запуск workflow на том же актуальном SHA повторит сборку и проверку.
