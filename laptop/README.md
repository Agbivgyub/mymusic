# MyMusic для ноутбука (arch-hp / lan-hp, Arch Linux, Tailscale)

Вариант проекта под ноутбук. Сценарий: **сервер MyMusic работает на компьютере
с фонотекой, ноут — десктоп-клиент** (окно GTK + WebKitGTK, без `numpy` и
`ffmpeg`, офлайн-режим со скачанными треками).

Здесь на сервере уже всё запущено:

```text
сервер:   http://100.117.233.120:8765      (Tailscale-машина cachyos-x8664, MYMUSIC_HOST=0.0.0.0)
фонотека: ~/Music
ноут:     arch-hp (100.67.240.63), Arch Linux
```

В разговоре и скриптах имя ноута взаимозаменяемо: `arch-hp` или `lan-hp`
(как называется узел в вашей Tailscale-сети). Сейчас в сети активен `arch-hp`.

## Быстрый путь (с этого компьютера по Tailscale-SSH)

```bash
# 1. ключ для SSH на ноут (один раз)
[ -f ~/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N '' -f ~/.ssh/id_ed25519
ssh-copy-id arch-hp                 # спросит пароль ноута один раз

# 2. проверка
tailscale ping -c 1 arch-hp

# 3. раскатать проект и установить клиент на ноуте
./laptop/deploy-to-arch-hp.sh arch-hp http://100.117.233.120:8765
```

Скрипт копирует проект на ноут (`~/MyMusic`, без `data/`, `android/`,
`gesture/`), ставит пакеты `webkit2gtk-4.1 python-gobject` через `pacman`,
создаёт ярлык `~/.local/bin/mymusic-desktop`, меню и иконку и сохраняет адрес
сервера в `~/.config/mymusic/desktop.json`.

Для другого имени ноута:

```bash
./laptop/deploy-to-arch-hp.sh lan-hp http://100.117.233.120:8765
```

## Ручная установка (запуск на самом ноуте)

```bash
# скопировать проект на ноут любым способом, затем на ноуте:
sudo pacman -S --needed webkit2gtk-4.1 python-gobject python tailscale
sudo systemctl enable --now tailscaled
sudo tailscale up

cd ~/MyMusic
./laptop/install-arch-hp.sh http://100.117.233.120:8765
```

## Требования на сервере

Сервер на компьютере с фонотекой должен слушать не только `127.0.0.1`:

```bash
MYMUSIC_HOST=0.0.0.0 ./run.sh
# или привязка только к Tailscale-адресу:
MYMUSIC_HOST=$(tailscale ip -4) ./run.sh
```

HTTP-трафик не шифруется; внутри Tailscale этого достаточно, в обычную сеть
порт 8765 выставлять без HTTPS-прокси не стоит. Пароль на сервере всё равно
нужен — ноут подключается с обычным входом в аккаунт.

## Что получается на ноуте

- окно MyMusic (GTK + WebKitGTK 4.1 или 6.0; если пакетов нет — откроется в
  браузере на локальном `http://127.0.0.1:8766`);
- ярлык в меню приложений, команда `~/.local/bin/mymusic-desktop`;
- адрес сервера в `~/.config/mymusic/desktop.json`; переопределяется
  `--server http://...`;
- скачанные треки в `~/.local/share/mymusic` (офлайн-режим без сервера);
- при потере сервера клиент сам переключается на скачанное, кнопка
  **«Слушать скачанное»** / `--offline`.

Подробности десктоп-клиента — в основном `README.md`, раздел
**«Клиент для компьютера (Arch Linux)»**.

## Откат

```bash
./desktop/install.sh --uninstall        # на ноуте: убрать ярлык и команду
# скачанное (~/.local/share/mymusic) и настройки (~/.config/mymusic) не трогает
```
