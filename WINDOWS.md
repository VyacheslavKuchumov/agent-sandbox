# Windows: запуск через WSL 2

## Agentbox

1. Установи [WSL 2](https://learn.microsoft.com/windows/wsl/install) и Linux-дистрибутив.
2. Внутри WSL нужны Python 3.11+, Docker Engine 28+ и Compose v2.
   Можно использовать Docker Desktop с
   [интеграцией WSL](https://docs.docker.com/desktop/features/wsl/) или
   локальный Docker Engine внутри дистрибутива.
3. Репозиторий, проекты и приватный VLESS-файл держи в Linux-файловой
   системе, не под `/mnt/c`. Из терминала WSL проверь `docker info`,
   затем следуй [README](README.md).
4. Открой Orca на Windows, а в **Settings → Terminal → Default shell**
   выбери WSL. В обычном терминале нужного дистрибутива выполняй
   `bin/agentbox run codex`, `bin/agentbox run agy` или `bin/agentbox run omp`.
   [Инструкции для Quick Commands](README.md#orca).
   Запасной вариант: [Herdr внутри WSL](README.md#herdr-как-запасной-вариант).

VPN доступен только контейнерам агентов. Для этого не надо менять
системный VPN, прокси Windows, браузер или маршруты WSL.
