# Затея в Codex Cloud

Для окружения `zateya` выберите `pastukhov/zateya`, базовую ветку `main`
и Linux x86_64 с Bash, curl, unzip, Git и Python 3 с pip или uv.
Рабочие секреты, доступ к Docker и sudo для этих проверок не нужны.

В поле «Скрипт установки» укажите команды из корня репозитория.

```bash
export ZATEYA_VENV="$PWD/.venv"
bash deploy/cloud/setup.sh
.venv/bin/python -m pip check
```

Этап подготовки требует сети для загрузки зависимостей. Скрипт использует
uv для Python 3.12 и виртуального окружения, проверяет наличие ffmpeg
и libopus, подбирает JDK 17 и Android SDK 35 с Build Tools 35.0.0.
Если JDK 17 отсутствует, setup скачивает Temurin 17.0.21.1+2 из GitHub
Releases и проверяет SHA-256 перед распаковкой. В `/workspace/zateya`,
когда разрешается имя `proxy`, setup задаёт для Java HTTP- и HTTPS-прокси
`proxy:8080` и системное хранилище сертификатов `/etc/ssl/certs/java/cacerts`
при его наличии. Явные параметры Java имеют приоритет. Эти настройки
действуют только при подготовке среды.
Если нет uv, понадобится pip. Для загрузки недостающей libopus нужны
пакетные индексы Debian или Ubuntu и команды apt-get и dpkg-deb.
При установке SDK скрипт автоматически принимает лицензии через
`sdkmanager --licenses`. Gradle Wrapper из репозитория загружает Gradle
и зависимости, затем повторяет тесты и сборку debug APK с `--offline`.

Скрипт сохраняет настройки в `${XDG_CACHE_HOME:-$HOME/.cache}/zateya/env`.
Для готовой среды до запуска setup можно задать `ZATEYA_VENV` (путь к
выделенному venv Python 3.12), `JAVA_HOME` и `ANDROID_HOME`.

В задаче после подготовки запустите проверку из корня репозитория.

```bash
bash deploy/cloud/smoke.sh
```

Она загружает настройки, запускает pytest для `backend` и `deploy/github` без требующего Docker `test_deploy.py::test_release`,
затем `testDebugUnitTest` и `assembleDebug` в режиме Gradle `--offline`.
Для отдельного теста в новом Bash-сеансе загрузите настройки вручную.

```bash
source "${XDG_CACHE_HOME:-$HOME/.cache}/zateya/env"
python -m pytest -q deploy/github/test_android_build.py
(cd android && ./gradlew --no-daemon --offline testDebugUnitTest)
```

После изменения зависимостей повторите setup с доступом к сети.
Полный набор проверок, включая Docker Compose, lint и сборку release,
выполняет GitHub Actions. Подпись и выпуск APK запускаются при обновлении
`main`. Проверку на устройстве проводят отдельно.

Setup также загружает [Superpowers](https://github.com/obra/superpowers)
с закреплённой ревизией и проверкой SHA-256 в deploy/cloud/superpowers.sh.
Ссылки в ~/.agents/skills сохраняются между запусками. Существующие
одноимённые навыки имеют приоритет.

Для работы с телефона откройте [Codex](https://chatgpt.com/codex/cloud),
выберите место выполнения zateya и поставьте задачу с критерием проверки.
Проверьте изменения и создайте PR в main через Create PR, если его ещё нет.
Включите автоматическое слияние squash в GitHub, если оно ещё не включено.
Проверьте Gateway tests и Codex review для последнего коммита.
После слияния изменений приложения откройте [релизы](https://github.com/pastukhov/zateya/releases)
и сопоставьте revision.txt с коммитом main. Сверьте SHA256SUMS и установите
APK поверх предыдущего релиза. Не перезапускайте поставку вручную.
