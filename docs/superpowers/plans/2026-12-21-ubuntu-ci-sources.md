# Зависимости Gateway CI

При выпуске 50791619752 сторонний источник Microsoft ответил HTTP 403.
На временных GitHub runners Ubuntu 24.04 ограничить apt-get update и install
официальными источниками Ubuntu при установке ffmpeg, libopus0 и
python3-cryptography. Учесть резервную установку в seal. Проверку подписей
сохранить. Не менять домашний сервер, условия CI или выдачу секретов.
Проверить синтаксис Bash и actionlint. Выпустить через PR с полным CI,
после поставки проверить ревизию, готовность и shortlist --counts-only.
