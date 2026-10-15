# 예전 구조(추론 서버가 기록·사용자 데이터·캐릭터 DB까지 맡던 때)의 파일 보관

2026-09-28 역할 분리: 추론 서버는 판별만, 기록·사용자 데이터·캐릭터 정보는 WAS(web/)로 이동.
- usage_log.py, user_data.py → WAS가 Supabase logs/users 폴더에 기록 (web/supa.py, web/logs.py, web/userstore.py)
- supabase_client.py, character_map.py → web/characters.py, web/character_map.py
- docker-entrypoint.sh (예전 기록 씨앗 복사) → 더 이상 필요 없음
- test_traffic.py, real_test.py → 예전 /feedback·기록 방식 기준 테스트 (발표 수치는 이걸로 측정함)
