"""Supabase 조회 담당

- .env 의 SUPABASE_URL / SUPABASE_KEY 로 연결 (Supabase 는 외부 DB, 서버를 따로 만들지 않음)
- Tiniping 테이블 155행을 서버 시작 때 1번 읽어 메모리에 보관 → 요청마다 DB 왕복 X
- 파일 이름이 supabase.py 가 아닌 이유: 같은 이름이면 진짜 supabase 라이브러리 대신 이 파일을 불러와 오류가 납니다.
- 읽을 때 글자 칸을 정제: 위키 흔적(파일:…png, [2] 각주) 제거 · '없음' 같은 빈 값과 null 칸은 빼고 보냄
  · description 은 수집 때 중간에서 잘린 행이 많아(68종 중 65) 마지막 완성 문장까지만, 완성 문장이 없으면 뺌
"""
import os
import re

from supabase import create_client

from character_map import LABEL_TO_DB

TABLE = "Tiniping"
EMPTY = {"", "없음", "없다", "-", "?", "불명", "미상", "알 수 없음", "null", "none"}
KEEP_AS_IS = {"id", "season", "image_url", "character_name"}


def clean_text(v: str) -> str | None:
    v = re.sub(r"파일:\S+?\.(?:png|jpe?g|gif|webp)", " ", v, flags=re.I)   # 위키 그림 파일 이름
    v = re.sub(r"\[\d+\]", "", v)                                          # 각주 번호 [2]
    v = re.sub(r"\s+", " ", v).replace(" ,", ",").strip(" ,")
    return None if v.lower() in EMPTY else v


NOTE_WORDS = ("참고로", "대사다", "대사 및", "영상", "발음", "자막", "해석될", "한 말", "사실상")   # 위키 해설 문장 표시


def whole_sentences(v: str) -> str | None:
    """설명 칸 정리: 잘린 끝부분 · 위키 해설 문장 · 대사 인용(따옴표로 시작)은 버리고 설명 문장만 (없거나 너무 짧으면 None)"""
    if v.lstrip()[:1] in "“\"'‘":                                         # 대사 인용으로 시작 = 설명이 아님
        return None
    keep = []
    for m in re.finditer(r"[^.!?~♥︎]+[.!?~♥︎]+[\"”'’)]?(?=\s|$)", v):
        s = m.group().strip()
        if s[:1] in "“\"'‘(-" or s.startswith("의 ") or any(w in s for w in NOTE_WORDS):
            continue
        keep.append(s)
    v = " ".join(keep)
    return v if len(v) >= 10 else None


def clean_row(r: dict) -> dict:
    out = {}
    for k, v in r.items():
        if v is None:
            continue
        if k not in KEEP_AS_IS and isinstance(v, str):
            v = clean_text(v)
            if v and k == "description":
                v = whole_sentences(v)
            if v and k == "category":                                      # '큐브 티니핑 로열 티니핑' → '큐브 티니핑 · 로열 티니핑'
                v = re.sub(r"(티니핑)\s+(?=\S)", r"\1 · ", v)
        if v is not None:
            out[k] = v
    return out


class TinipingDB:
    def __init__(self):
        self.rows: dict[int, dict] = {}   # DB id → 정제된 행 (null·빈 값 칸은 없음)
        self.error: str | None = None

    def load(self):
        url, key = os.getenv("SUPABASE_URL"), os.getenv("SUPABASE_KEY")
        if not url or not key:
            self.error = ".env 에 SUPABASE_URL / SUPABASE_KEY 가 비어 있어요"
            print(f"[db] {self.error}")
            return
        try:
            data = create_client(url, key).table(TABLE).select("*").execute().data
        except Exception as e:  # 네트워크·키 오류여도 서버는 켜지게
            self.error = f"Supabase 연결 실패: {e}"
            print(f"[db] {self.error}")
            return
        self.rows = {int(r["id"]): clean_row(r) for r in data}
        if not self.rows:
            self.error = "행이 0개예요 (RLS 읽기 정책이 없으면 0개로 보입니다)"
        print(f"[db] Tiniping {len(self.rows)}행 로딩")

    def get(self, db_id: int) -> dict | None:
        return self.rows.get(db_id)

    def by_label(self, label: str) -> dict | None:
        """모델이 고른 캐릭터 이름 → DB 행 (character_map.py 의 짝 기준)"""
        return self.rows.get(LABEL_TO_DB.get(label, -1))

    def info(self) -> dict:
        mapped = sum(1 for i in LABEL_TO_DB.values() if i in self.rows)
        return {"rows": len(self.rows), "mapped": f"{mapped}/{len(LABEL_TO_DB)}", "error": self.error}


db = TinipingDB()
