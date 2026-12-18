#!/bin/sh
# Локальный репозиторий .deb, без подключения сетевых источников APT.
set -eu
cd "$(dirname "$0")/.."
python3 scripts/verify_astra_packages.py
if [ ! -f offline/debs/Packages.gz ] || [ ! -f offline/debs/SHA256SUMS ]; then
  echo 'Локальный репозиторий Astra неполон; пакеты не установлены.' >&2
  exit 1
fi
(cd offline/debs && sha256sum -c SHA256SUMS)
if [ "$(uname -m)" != x86_64 ]; then
  echo 'Комплект рассчитан на Astra Linux SE 1.8 x86-64.' >&2
  exit 1
fi
if [ "$(id -u)" -eq 0 ]; then runner=''; elif command -v sudo >/dev/null 2>&1; then runner='sudo'; else
  echo 'Для установки пакетов нужны права администратора.' >&2; exit 1
fi
# Короткий путь без пробелов для APT; источники и списки изолированы от системы.
tmp=$(mktemp -d /tmp/stend-repo-XXXXXX)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
ln -s "$(pwd)/offline/debs" "$tmp/repo"
mkdir -p "$tmp/lists/partial" "$tmp/archives/partial"
# Изолированный локальный file-репозиторий не имеет подписи Release; целостность
# каждого .deb уже сверена по SHA256SUMS выше. Поэтому опция trusted=yes ограничена
# только этим временным каталогом и не применяется к сетевым источникам APT.
printf 'deb [trusted=yes] file:%s/repo ./\n' "$tmp" > "$tmp/sources.list"
echo 'Установка PostgreSQL 15 и необходимых пакетов из архива; сеть не используется.'
echo 'Сначала будет выполнено моделирование APT; проверьте предлагаемые изменения.'
$runner apt-get -o APT::Sandbox::User=root -o Dir::Etc::sourcelist="$tmp/sources.list" -o Dir::Etc::sourceparts=- -o Dir::State::lists="$tmp/lists" -o Dir::Cache::archives="$tmp/archives" -o APT::Get::List-Cleanup=0 update
$runner apt-get --simulate -o APT::Sandbox::User=root -o Dir::Etc::sourcelist="$tmp/sources.list" -o Dir::Etc::sourceparts=- -o Dir::State::lists="$tmp/lists" -o Dir::Cache::archives="$tmp/archives" -o APT::Install-Recommends=false --no-remove install postgresql-15
$runner apt-get -o APT::Sandbox::User=root -o Dir::Etc::sourcelist="$tmp/sources.list" -o Dir::Etc::sourceparts=- -o Dir::State::lists="$tmp/lists" -o Dir::Cache::archives="$tmp/archives" -o APT::Install-Recommends=false --no-remove install postgresql-15
