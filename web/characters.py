"""캐릭터 정보 — Supabase public.Tiniping(DB 원본)을 WAS가 읽어 정제하고 모델 이름과 짝지음

- 추론 서버는 판별만 하고, 캐릭터 정보는 WAS가 붙임 (서버마다 맡은 일만)
- 10분마다 새로 읽음 → DB 표를 고치면 서버를 다시 켜지 않아도 10분 안에 반영
- 정제: 위키 흔적(파일:…png, [2] 각주) 제거 · '없음' 같은 빈 값과 null 칸은 빼고 보냄
  · description 은 수집 때 중간에서 잘린 행이 많아(68종 중 65) 설명다운 완성 문장만, 없으면 뺌
"""
import re
import time

import requests

import supa
from character_map import LABEL_TO_DB

EMPTY = {"", "없음", "없다", "-", "?", "불명", "미상", "알 수 없음", "null", "none"}
KEEP_AS_IS = {"id", "season", "image_url", "character_name"}
NOTE_WORDS = ("참고로", "대사다", "대사 및", "영상", "발음", "자막", "해석될", "한 말", "사실상")   # 위키 해설 문장 표시


def clean_text(v: str) -> str | None:
    v = re.sub(r"파일:\S+?\.(?:png|jpe?g|gif|webp)", " ", v, flags=re.I)   # 위키 그림 파일 이름
    v = re.sub(r"\[\d+\]", "", v)                                          # 각주 번호 [2]
    v = re.sub(r"\s+", " ", v).replace(" ,", ",").strip(" ,")
    return None if v.lower() in EMPTY else v


def whole_sentences(v: str) -> str | None:
    """설명 칸: 잘린 끝부분 · 위키 해설 문장 · 대사 인용(따옴표로 시작)은 버리고 설명 문장만"""
    if v.lstrip()[:1] in "“\"'‘":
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


class Characters:
    def __init__(self, infer_url: str):
        self.infer = infer_url
        self.labels: dict[int, str] = {}   # 모델 번호 → 이름 (추론 서버 /classes)
        self.rows: dict[int, dict] = {}    # DB id → 정제된 행
        self.at = 0.0
        self.error: str | None = None

    def refresh(self) -> None:
        if self.labels and time.time() - self.at < 600:
            return
        try:
            self.labels = {int(k): v for k, v in requests.get(f"{self.infer}/classes", timeout=5).json().items()}
        except requests.RequestException:
            pass                                                            # 추론 서버가 꺼져 있으면 예전 목록 유지
        if supa.enabled:
            try:
                self.rows = {int(r["id"]): clean_row(r) for r in supa.select("public", "Tiniping", {"select": "*"})}
                self.error = None if self.rows else "Tiniping 표가 비어 있어요"
            except requests.RequestException as e:
                self.error = f"DB 읽기 실패: {str(e)[:120]}"
        else:
            self.error = "Supabase 키 없음 — 캐릭터 이름만"
        self.at = time.time()

    def by_label(self, name: str) -> dict | None:
        self.refresh()
        return self.rows.get(LABEL_TO_DB.get(name, -1))

    def all(self) -> list[dict]:
        """모델이 아는 캐릭터 전체 + DB 정보 (id = 모델 번호, db_id = DB 번호)"""
        self.refresh()
        out = []
        for i, name in sorted(self.labels.items()):
            row = dict(self.rows.get(LABEL_TO_DB.get(name, -1)) or {})
            db_id = row.pop("id", None)
            row.pop("character_name", None)
            out.append({"id": i, "name": name, "db_id": db_id, **row})
        return out

    def dex(self) -> list[dict]:
        """도감 = DB 전체 캐릭터 (시즌 1~6) · label = 모델이 아는 이름(스캔 가능한 68종만, 나머지 None)"""
        self.refresh()
        label_of = {i: name for name, i in LABEL_TO_DB.items()}
        out = []
        for i, r in sorted(self.rows.items(), key=lambda kv: (kv[1].get("season") or 99, kv[0])):
            row = dict(r)
            row.pop("id", None)
            name = row.pop("character_name", None)
            if name:
                out.append({"db_id": i, "name": name, "label": label_of.get(i), **row})
        return out

    def dex_names(self) -> list[str]:
        """상품 태그에 쓰는 이름 (DB 캐릭터 이름, 겹치는 이름은 하나로)"""
        return sorted({d["name"] for d in self.dex()})

    def others(self) -> list[str]:
        """DB 에는 있지만 모델이 학습하지 않은 캐릭터 이름 (관리자 검토 '학습 안 한 티니핑' 이름 고르기용)"""
        self.refresh()
        known = set(LABEL_TO_DB.values())
        return sorted({r.get("character_name") for i, r in self.rows.items() if i not in known and r.get("character_name")})

    def info(self) -> dict:
        mapped = sum(1 for i in LABEL_TO_DB.values() if i in self.rows)
        return {"rows": len(self.rows), "mapped": f"{mapped}/{len(LABEL_TO_DB)}", "labels": len(self.labels), "error": self.error}
