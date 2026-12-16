# Как запускать агентов

## Agentbox: повседневный запуск

Настрой [Docker для Linux / WSL 2 и TOML](README.md). Ролей нет; контейнер выбирается не по профилю, а по CLI.

```sh
bin/agentbox build
bin/agentbox vpn up     # только если network = "vpn"
bin/agentbox run codex  # или: agy, omp
```

Для OMP с OpenRouter: `bin/agentbox run omp login openrouter`, затем
выбери его модель через `/model`. `bin/agentbox vpn status` показывает
состояние шлюза; `vpn stop` отключает агентам интернет, не трогая систему.
Команды можно запускать из [обычного терминала Orca](README.md#orca); не используй встроенный запуск агента. Запасной вариант: [Herdr](README.md#herdr-как-запасной-вариант).

Для переключения доступа используй [готовые профили](README.md#готовые-профили).

Ход задачи можно смотреть в [журнале задач](README.md#журнал-задач); это не журнал трафика.

CLI обновляются через `bin/agentbox-update`; для Orca и пересборки VPN см. [обновление](README.md#обновление).
