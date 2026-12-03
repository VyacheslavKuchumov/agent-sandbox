# Agent Sandbox

Один контейнер с [Oh My Pi](https://github.com/can1357/oh-my-pi) (`omp`),
[Google Antigravity CLI](https://antigravity.google/docs/cli/tutorial) (`agy`)
и [Codex](https://github.com/openai/codex) (`codex`). Выбираешь CLI, а не роль.
Доступ к папкам и сети задаёт один TOML-конфиг на все три инструмента.

## Linux / WSL 2

Нужны Docker с доступом из терминала без `sudo` и Python 3.11+.
В WSL 2 используй Linux-терминал. Подойдёт Docker Desktop с включённой
[интеграцией WSL](https://docs.docker.com/desktop/features/wsl/) или
локальный Docker Engine внутри дистрибутива. Репозиторий и рабочие
папки лучше хранить в Linux-файловой системе (`~/Projects`, а не `/mnt/c`).
Для записи в проект используется UID/GID текущего пользователя;
конфигурации Docker с переназначением UID (например, rootless) здесь не проверены.

```sh
git clone https://github.com/VyacheslavKuchumov/agent-sandbox.git
cd agent-sandbox
install -d -m 700 ~/.config/agent-sandbox
cp -n agentbox.example.toml ~/.config/agent-sandbox/agentbox.toml
bin/agentbox build
bin/agentbox run omp --version
bin/agentbox run antigravity --version
bin/agentbox run codex --version
```

Сборка скачивает CLI с сайтов поставщиков. Ограничения сети ниже
действуют на **запуск**, а не на сборку. Codex зафиксирован в Dockerfile;
версию можно сменить через `build --codex-version VERSION`. OMP берётся
из последнего релиза, если не указан `build --omp-ref vVERSION`.
Antigravity устанавливается официальным Linux-инсталлятором (последний релиз).

## Папки и сеть

Пример `~/.config/agent-sandbox/agentbox.toml`:

```toml
network = "online"
persist_home = true
workdir = "project"

[[mounts]]
name = "project"
path = "~/Projects/myapp"
mode = "rw"

[[mounts]]
name = "reference"
path = "~/Documents/project-reference"
mode = "ro"
```

- Без конфига или с настройками из шаблона хостовые папки не монтируются,
  сеть отключена (`network = "off"`), домашняя папка CLI удаляется после выхода.
- Режимы папок: `ro` только чтение, `rw` чтение и запись. В контейнере
  они видны как `/workspace/<name>`. Относительные пути считаются от каталога
  конфига. `workdir` выбирает стартовую папку по имени монтирования.
- `network = "online"` разрешает обычную исходящую сеть через bridge Docker.
  Она нужна облачным моделям и входу в аккаунт. **Это не VPN и не список
  разрешённых доменов**: будущий процесс сможет обращаться и к доступным
  локальным адресам. В режиме `off` внешней сети нет и облачные модели не работают.
- Не монтируй папки с секретами, сокетами и чужими данными, даже в режиме `ro`.
  Держи конфиг вне папок, доступных агенту на запись. Не подключай Docker socket,
  домашнюю папку хоста или его системный D-Bus.
- `persist_home = true` сохраняет настройки и логин в закрытой директории
  `${XDG_STATE_HOME:-~/.local/state}/agent-sandbox` отдельно для каждого CLI
  и пути конфига. Это **не прежний брокер секретов**. Сами CLI видят свои токены;
  Antigravity использует отдельный контейнерный keyring без пароля, не полагайся
  на него для шифрования токенов на диске. Для разовых сессий оставь `false`.
- У Codex ограничения папок и сети задаёт внешний контейнер Docker, а не
  его вложенный sandbox. Штатные запросы Codex на подтверждение не отключаются.
- Системные файлы контейнера доступны только на чтение. Writable остаются
  `/tmp`, HOME CLI и папки, выбранные как `rw`. Docker снижает риск случайного
  доступа, но не заменяет отдельную VM для заведомо враждебного кода.

```sh
bin/agentbox run omp
bin/agentbox run agy
bin/agentbox run codex
bin/agentbox --config ~/.config/agent-sandbox/offline.toml run omp --help
```

Первый вход выполняй внутри выбранного CLI с включённой сетью и
`persist_home = true`, если хочешь сохранить сессию. Для Codex без браузера
в контейнере можно использовать `bin/agentbox run codex login --device-auth`.
Для OMP следуй подсказкам CLI. Для Antigravity используй
[инструкцию Google для входа из удалённого терминала](https://antigravity.google/docs/cli/install/),
если браузера в контейнере нет. Вход не проверен с реальным аккаунтом.

## Прежняя схема

Ролевой Compose, VPN, брокер и шлюзы оставлены как отдельный старый стек:
[USAGE.md](USAGE.md), [WINDOWS.md](WINDOWS.md). `bin/agentbox` их не запускает
и не читает их секреты. В новом запуске ролей нет.
