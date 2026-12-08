# Развёртывание gateway из GitHub Actions

Push в `main` и ручной запуск workflow **Deploy gateway** из `main` передают SHA на сервер. Успешный receipt означает, что сервер сверил SHA с GitHub, обновил checkout и проверил готовность backend и включённого Alice proxy.

В `/opt/zateya` нужен чистый checkout на локальной ветке `main`, которую можно обновлять fast-forward до GitHub `main`. Если история текущей серверной ветки разошлась с GitHub, сохраните её под отдельным именем, затем переключитесь на ветку от GitHub `main`. Compose использует существующие проект `zateya`, `.env` и каталог `data/`. Профиль `alice` включается через `COMPOSE_PROFILES=alice` в серверном `.env`.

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
