# Agent Sandbox

Один контейнер с [Oh My Pi](https://github.com/can1357/oh-my-pi) (`omp`),
[Google Antigravity CLI](https://antigravity.google/docs/cli/tutorial) (`agy`)
и [Codex](https://github.com/openai/codex) (`codex`). Выбираешь CLI, а не роль.
Доступ к папкам и сети задаёт один TOML-конфиг на все три инструмента.

## Linux / WSL 2

Нужны Docker Engine **28+** с Compose v2 и доступом из терминала без
`sudo`, а также Python 3.11+.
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
network = "vpn"
vless_file = "~/.config/agent-sandbox/vless.url"
web = "restricted"
allow_domains = ["github.com", "registry.npmjs.org"]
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
- `network = "vpn"` даёт доступ только через отдельный шлюз VLESS. В режиме
  `off` внешней сети нет и облачные модели не работают. Прямого режима нет.
- `web = "restricted"` (по умолчанию) разрешает TCP 80/443 к хостам Codex,
  Antigravity и OpenRouter плюс `allow_domains`. Указывай точные имена или
  `"*.example.com"` для поддоменов (включая вложенные, но не сам
  `example.com`). Без схемы и порта.
- `web = "all"` или `allow_domains = ["*"]` снимает ограничения хостов и
  портов для TCP **через VPN**. Это не прямой выход и не прозрачный UDP-туннель:
  программы должны пользоваться HTTP/SOCKS5-прокси. После изменений повтори
  `bin/agentbox vpn up` и перезапусти уже открытые сессии.
  Фильтр хостов не мешает отправить данные уже разрешённому провайдеру.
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

### Wildcard для папок Linux и Windows

Вместо одной папки можно дать шаблон `*`, `?` или `[a-z]`. Реальные папки
появятся в контейнере с относительными именами, например
`/workspace/linux/Projects` и `/workspace/windows/d/Projects`. Подпапки
смонтированной папки доступны без отдельного шаблона. Для `rw` агент может
изменить или удалить файлы: начни с `ro`, если нужна только видимость.

```toml
[[mounts]]
name = "linux"
path = "~/*"
mode = "ro"

# Только в WSL 2: каталоги данных на смонтированных Windows-дисках.
# Если нужны только файлы на D:, используй /mnt/d/*.
[[mounts]]
name = "windows"
path = "/mnt/[a-z]/*"
mode = "ro"

# Личные файлы Windows: укажи своё имя пользователя вместо YourName.
[[mounts]]
name = "win-home"
path = "/mnt/c/Users/YourName/*"
mode = "ro"
```

Отдельные тома Linux указывай явно, например `/media/me/Data/*`.
Wildcard пропускает скрытые записи, ссылки, системные папки и каталог,
содержащий выбранный VLESS-файл. Корни `/` и дисков Windows целиком не
монтируются. Это не обещание, что вложенные файлы безопасны: не предоставляй
каталог, если под ним есть ключи, сокеты, чужие данные или настройки хоста.
Вложенные точки монтирования не передаются. `**` не поддерживается.

## VPN

1. Создай закрытый файл и открой его редактором. Вставь действующую строку
   `vless://…` первой непустой строкой и сохрани. Ключ не вставляй в TOML,
   историю команд или Git. Можно использовать существующий `secrets/vless.url`
   при условии, что папка с этим файлом не монтируется в агента.

   ```sh
   install -d -m 700 ~/.config/agent-sandbox
   (umask 077; touch ~/.config/agent-sandbox/vless.url)
   chmod 600 ~/.config/agent-sandbox/vless.url
   ```

2. Сохрани пример TOML выше в `~/.config/agent-sandbox/agentbox.toml`, подставь
   свои папки и запусти шлюз из каталога репозитория:

   ```sh
   bin/agentbox vpn up
   bin/agentbox vpn status
   ```

   `up` ждёт, пока firewall загружен и прокси слушает. Этот статус не
   гарантирует, что удалённый VPN-сервер отвечает. Если используешь другой
   конфиг, указание `--config путь` нужно и для `vpn up`, и для `run`.

3. Запусти нужный CLI из того же Linux или WSL-дистрибутива:

   ```sh
   bin/agentbox run codex
   bin/agentbox run agy
   bin/agentbox run omp
   ```

4. Первый вход выполняй внутри CLI с `network = "vpn"` и
   `persist_home = true`. Для Codex без браузера:
   `bin/agentbox run codex login --device-auth`.
   Для OMP с OpenRouter: `bin/agentbox run omp login openrouter`, затем
   `bin/agentbox run omp` и выбери модель OpenRouter через `/model`. Вводи ключ
   только в приглашении OMP; не добавляй его в TOML, репозиторий или команду.
   Для Antigravity см.
   [вход с удалённого терминала](https://antigravity.google/docs/cli/install/).
   Если нужен ещё один домен входа или API, добавь точное имя в `allow_domains`
   и снова выполни `vpn up`.

### Журнал подключений

```sh
bin/agentbox vpn logs
```

Команда показывает последние 100 строк журнала sing-box: адрес назначения,
порт и ошибки соединения. Шлюз не расшифровывает HTTPS и не записывает
тела запросов. Docker ротирует журнал (до трёх файлов по 10 МБ на контейнер);
история не переносится при пересоздании контейнера. Это общий журнал
шлюза, не разбивка по CLI. Почта, Calendar и Drive для этого не нужны.

### Как проверить kill switch

На работающем VPN сделай обычный запрос к модели из агента. Во втором
терминале выполни `bin/agentbox vpn stop`. Повтори запрос в уже открытой
сессии: он должен завершиться ошибкой сети, а запуск новой сессии будет
отклонён. `bin/agentbox vpn up` поднимет шлюз снова. Когда все сессии
закрыты, `bin/agentbox vpn down` остановит сервис и удалит его сети.

У агента только изолированная сеть Docker без маршрута на хост или наружу,
прокси передаётся по фиксированному IP. У шлюза nftables разрешает
исходящий трафик только к IP и TCP-порту VLESS-сервера; перенаправление пакетов
запрещено. Если nftables не загрузится, прокси не стартует. Имя самого
VLESS-сервера может резолвиться при запуске шлюза до включения firewall;
пользовательский трафик в этот момент ещё не принимается.

Один шлюз и одна политика доменов на локальный Docker. Одновременные
сессии делят изолированную сеть. Не запускай в ней разные уровни доверия.
Доступ к Docker на хосте сам по себе даёт возможность менять контейнеры
и сети, поэтому Docker socket агенту не передаётся.

## Herdr

Запусти Herdr на Linux-хосте или **в том же WSL 2-дистрибутиве**, где доступен
Docker. В каждой панели запускай нужный CLI той же командой:

```sh
cd ~/agent-sandbox
bin/agentbox run codex
# В других панелях:
bin/agentbox run agy
bin/agentbox run omp
```

Herdr остаётся снаружи контейнера. В интерактивной панели лаунчер сам
ставит подсказку `HERDR_AGENT` на хостовый процесс Docker. Это помогает
[экранному распознаванию](https://herdr.dev/tui/docs/agents/#vms-and-sandbox-wrappers),
но не включает отдельные хуки статуса OMP или встроенное восстановление
сессий. Сокет Herdr не монтируется, сеть и папки ограничивает тот же TOML.

## Остальные документы

- [Запуск и настройка](USAGE.md): короткий порядок запуска.
- [Windows / WSL 2](WINDOWS.md): какой Docker нужен и где держать проект.
- [Архитектура](ARCHITECTURE.md) и [ограничения](LIMITATIONS.md): что именно изолировано.

## Прежняя схема

Ролевой Compose, VPN, брокер и шлюзы оставлены как отдельный старый стек:
[USAGE.md](USAGE.md), [WINDOWS.md](WINDOWS.md). `bin/agentbox` их не запускает
и не читает их секреты. В новом запуске ролей нет.
