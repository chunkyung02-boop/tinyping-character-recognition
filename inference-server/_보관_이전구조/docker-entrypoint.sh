#!/bin/sh
# 처음 켤 때만: 사용 기록 파일이 없으면 지금까지의 테스트 기록(601건)으로 시작
mkdir -p /app/inference-server/data
if [ ! -f /app/inference-server/data/usage.db ]; then
    cp /app/seed/usage_seed.db /app/inference-server/data/usage.db
    echo "[entrypoint] 사용 기록 파일 새로 만듦 (테스트 기록 포함)"
fi
exec "$@"
