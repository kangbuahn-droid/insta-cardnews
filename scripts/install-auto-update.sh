#!/usr/bin/env bash
# 한 번만 실행: 자동 업데이트(5분마다 GitHub 확인)를 켠다.
set -eu
cd "$(dirname "$0")/.."
DIR=$(pwd)
chmod +x scripts/auto-update.sh

# 카드에 찍히는 인스타 아이디는 .env 의 CARD_HANDLE 로 정한다(yaml 을 직접 고치면 업데이트와 충돌하므로).
if ! grep -qE '^CARD_HANDLE=.+' .env 2>/dev/null; then
  echo "Card handle is not set. Add a line like  CARD_HANDLE=@baby_ssul  to .env"
fi

# cron 등록(중복 방지)
# 기록은 홈 폴더에 남긴다(data/ 는 도커가 관리자 권한으로 만들어 쓰기가 막힐 수 있고, 그러면 cron 이 아예 실행되지 않는다)
LOG="$HOME/insta-auto-update.log"
line="*/5 * * * * /bin/bash $DIR/scripts/auto-update.sh >> $LOG 2>&1"
mkdir -p data 2>/dev/null || sudo mkdir -p data
sudo chown -R "$(id -u):$(id -g)" data 2>/dev/null || true
sudo systemctl enable --now cron >/dev/null 2>&1 || true
( crontab -l 2>/dev/null | grep -v 'scripts/auto-update.sh' ; echo "$line" ) | crontab -
echo "Auto update is ON (checks GitHub every 5 minutes)."

# 지금 바로 한 번 적용
git stash push -q -m "before auto-update setup" 2>/dev/null || true
git pull -q --ff-only || true
git log -1 --format='%cd %s' --date=format:'%m/%d %H:%M' > data/version.txt 2>/dev/null || true
if docker info >/dev/null 2>&1; then docker compose up -d --build --force-recreate; else sudo docker compose up -d --build --force-recreate; fi
echo "Cron check:"; crontab -l | grep auto-update.sh
echo "DONE. From now on, code updates are applied automatically. Log: $LOG"
