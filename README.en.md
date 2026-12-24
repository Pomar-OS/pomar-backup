[🇧🇷 Português](README.md) · 🇺🇸 English

# Pomar Hourglass

Automatic backups of your home folder to an external disk, with hourly, daily and weekly history.

Part of **[Pomar OS](https://github.com/Pomar-OS/pomar-os)**, which brings the Mac way of working to any computer running Ubuntu 24.04, especially old Macs. Development happens in `pomar-os`; this repository is a copy synced on every release, for anyone who wants to study or reuse just this program. The interface is in Brazilian Portuguese (in Pomar OS this app is called **Ampulheta**).

![Hourglass](https://raw.githubusercontent.com/Pomar-OS/pomar-os/main/docs/imagens/ampulheta.webp)

## What it does

- Backups with rsync and hard links: every backup looks complete but only takes up what changed
- Mac-style retention: hourly for the last 24 hours, daily for the last month, weekly after that
- When the disk is full, the oldest backup is deleted; a backup only counts once it has finished
- Restore with a timeline; nothing runs until you choose a disk
- Never lists the system partitions or the macOS one

## Use

The easiest way is to install the whole of Pomar OS: see the [install guide](https://github.com/Pomar-OS/pomar-os/blob/main/docs/INSTALL.en.md).

To study or run just this program on Ubuntu 24.04 with KDE Plasma 5, the code is in `src/` (with `src/comum/`, the library shared by the apps). Dependencies for each app are listed in step `75-macos.sh` of pomar-os.

The names shown on screen come from the brand package (`src/comum/marca.py`).

## Tests

The `teste_*.py` files run headless (`QT_QPA_PLATFORM=offscreen`) with fake data and services.

## License and authors

GPL-3.0. Created by **Alan Grossi** and **Claude** (Anthropic), 2026.

