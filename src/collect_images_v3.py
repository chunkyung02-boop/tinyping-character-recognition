"""
티니핑 시즌1 이미지 수집 v3
- 캐릭터별 독립 수집 (한 캐릭터 끝나면 다음)
- 폴더 간 중복 완전 제거 (같은 이미지가 2개 폴더에 못 들어감)
- 상품/완구 이미지 위주 (정확한 캐릭터 라벨링)
- 수집 후 간편 검수용 HTML 리포트 생성
"""
import hashlib
import time
import shutil
from pathlib import Path
from PIL import Image
from icrawler.builtin import BingImageCrawler

BASE_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"
TEMP_DIR = Path(__file__).resolve().parent.parent / "data" / "_temp"
REPORT_PATH = Path(__file__).resolve().parent.parent / "data" / "review.html"

# 글로벌 해시 셋: 모든 캐릭터 폴더를 통틀어 중복 방지
GLOBAL_HASHES = set()

# 캐릭터별 고유한 키워드로 검색 (캐릭터명 단독 사용 금지)
CHARACTERS = {
    "하츄핑": {
        "color": "#E84B8A",
        "features": "분홍색, 하트 머리장식, 메인 캐릭터",
        "queries": [
            "하츄핑 인형 장난감",
            "하츄핑 피규어 단독",
            "하츄핑만 나온 사진",
            "하츄핑 캐릭터 단독 공식",
            "hatchiping tiniping toy",
            "하츄핑 봉제인형",
            "하츄핑 변신 로열",
            "하츄핑 얼굴 클로즈업",
        ],
    },
    "아자핑": {
        "color": "#F5D442",
        "features": "노란색, 별 모양 장식, 힘을 북돋는 캐릭터",
        "queries": [
            "아자핑 인형 장난감",
            "아자핑 피규어 단독",
            "아자핑만 나온 사진",
            "아자핑 캐릭터 단독 공식",
            "ajaping tiniping toy",
            "아자핑 봉제인형",
            "아자핑 변신",
            "아자핑 얼굴 클로즈업",
        ],
    },
    "차차핑": {
        "color": "#6BC44F",
        "features": "초록색, 나뭇잎 머리장식, 장난꾸러기",
        "queries": [
            "차차핑 인형 장난감",
            "차차핑 피규어 단독",
            "차차핑만 나온 사진",
            "차차핑 캐릭터 단독 공식",
            "chachaping tiniping toy",
            "차차핑 봉제인형",
            "차차핑 변신",
            "차차핑 얼굴 클로즈업",
        ],
    },
    "바로핑": {
        "color": "#5B8FD4",
        "features": "파란색, 리본 장식, 올바른 캐릭터",
        "queries": [
            "바로핑 인형 장난감",
            "바로핑 피규어 단독",
            "바로핑만 나온 사진",
            "바로핑 캐릭터 단독 공식",
            "baroping tiniping toy",
            "바로핑 봉제인형",
            "바로핑 변신",
            "바로핑 얼굴 클로즈업",
        ],
    },
    "라라핑": {
        "color": "#D98CE0",
        "features": "보라/연보라색, 음악 관련 장식",
        "queries": [
            "라라핑 인형 장난감",
            "라라핑 피규어 단독",
            "라라핑만 나온 사진",
            "라라핑 캐릭터 단독 공식",
            "raraping tiniping toy",
            "라라핑 봉제인형",
            "라라핑 변신",
        ],
    },
    "해피핑": {
        "color": "#7ECCE5",
        "features": "하늘색/민트색, 밝은 성격",
        "queries": [
            "해피핑 인형 장난감",
            "해피핑 피규어 단독",
            "해피핑만 나온 사진",
            "해피핑 캐릭터 단독 공식",
            "happyping tiniping toy",
            "해피핑 봉제인형",
            "해피핑 변신",
        ],
    },
    "키키핑": {
        "color": "#F08080",
        "features": "빨간색/코랄, 활발한 캐릭터",
        "queries": [
            "키키핑 인형 장난감",
            "키키핑 피규어 단독",
            "키키핑만 나온 사진",
            "키키핑 캐릭터 단독 공식",
            "kikiping tiniping toy",
            "키키핑 봉제인형",
        ],
    },
    "아잉핑": {
        "color": "#FFB6C1",
        "features": "연분홍, 귀여운 아기 느낌",
        "queries": [
            "아잉핑 인형 장난감",
            "아잉핑 피규어 단독",
            "아잉핑만 나온 사진",
            "아잉핑 캐릭터 단독 공식",
            "ahingping tiniping toy",
            "아잉핑 봉제인형",
        ],
    },
    "부끄핑": {
        "color": "#FFD700",
        "features": "노란/금색, 수줍은 성격",
        "queries": [
            "부끄핑 인형 장난감",
            "부끄핑 피규어 단독",
            "부끄핑만 나온 사진",
            "부끄핑 캐릭터 단독 공식",
            "bukeuping tiniping toy",
            "부끄핑 봉제인형",
        ],
    },
}


def file_hash(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def is_valid(path, min_px=150):
    try:
        with Image.open(path) as img:
            w, h = img.size
            return w >= min_px and h >= min_px
    except Exception:
        return False


def collect_one(name, info):
    """한 캐릭터의 이미지를 수집 (글로벌 중복 체크 포함)"""
    save_dir = BASE_DIR / name
    save_dir.mkdir(parents=True, exist_ok=True)

    existing = len([f for f in save_dir.glob("*") if f.is_file()])
    if existing >= 100:
        print(f"  이미 {existing}장 있음, 건너뜀")
        return existing

    # 임시 폴더에 다운로드 후 필터링해서 옮기기
    temp = TEMP_DIR / name
    if temp.exists():
        shutil.rmtree(temp)
    temp.mkdir(parents=True, exist_ok=True)

    queries = info["queries"]
    per_q = max(20, 120 // len(queries))

    for q in queries:
        try:
            crawler = BingImageCrawler(
                storage={"root_dir": str(temp)},
                log_level=40,
            )
            crawler.crawl(keyword=q, max_num=per_q, min_size=(150, 150))
        except Exception as e:
            print(f"    '{q}' 실패: {e}")
        time.sleep(0.5)

    # 필터링: 유효성 + 글로벌 중복 체크 후 실제 폴더로 이동
    moved = 0
    for f in sorted(temp.glob("*")):
        if not f.is_file():
            continue
        if not is_valid(f):
            f.unlink()
            continue
        h = file_hash(f)
        if h in GLOBAL_HASHES:
            f.unlink()  # 다른 캐릭터 폴더에 이미 있는 이미지
            continue
        GLOBAL_HASHES.add(h)
        dest = save_dir / f"{'_'.join(name.split())}_{moved:04d}{f.suffix}"
        shutil.move(str(f), str(dest))
        moved += 1

    shutil.rmtree(temp, ignore_errors=True)
    total = len([f for f in save_dir.glob("*") if f.is_file()])
    print(f"  수집: {moved}장 (총 {total}장)")
    return total


def generate_review_html():
    """검수용 HTML 리포트 생성 — 각 폴더의 이미지를 한눈에 확인"""
    html = ["""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>티니핑 이미지 검수</title>
<style>
body{font-family:sans-serif;background:#1a1a1a;color:#eee;padding:20px}
h1{text-align:center;color:#E84B8A}
h2{color:#fff;border-bottom:2px solid #333;padding:10px 0;margin-top:40px}
.grid{display:flex;flex-wrap:wrap;gap:8px}
.grid img{width:120px;height:120px;object-fit:cover;border-radius:6px;
  border:2px solid #333;cursor:pointer}
.grid img:hover{border-color:#E84B8A;transform:scale(1.05)}
.count{color:#888;font-size:14px;margin-left:10px}
.tip{background:#2a2a2a;padding:15px;border-radius:8px;margin:20px 0;
  font-size:14px;color:#aaa;line-height:1.6}
</style></head><body>
<h1>티니핑 시즌1 이미지 검수</h1>
<div class="tip">
<strong>검수 방법:</strong> 각 캐릭터 섹션에서 해당 캐릭터가 아닌 이미지를 찾아
파일 탐색기에서 직접 삭제하세요. 이미지를 클릭하면 원본 크기로 볼 수 있습니다.
</div>"""]

    for name, info in CHARACTERS.items():
        folder = BASE_DIR / name
        files = sorted(folder.glob("*")) if folder.exists() else []
        files = [f for f in files if f.is_file()]
        html.append(f'<h2>{name} <span class="count">{len(files)}장 | {info["features"]}</span></h2>')
        html.append('<div class="grid">')
        for f in files:
            rel = f.relative_to(Path(__file__).resolve().parent.parent)
            html.append(f'<img src="../{rel}" onclick="window.open(this.src)" title="{f.name}">')
        if not files:
            html.append('<p style="color:#666">이미지 없음</p>')
        html.append('</div>')

    html.append("</body></html>")
    REPORT_PATH.write_text("\n".join(html), encoding="utf-8")
    print(f"\n검수 페이지 생성: {REPORT_PATH}")


def main():
    global GLOBAL_HASHES

    print("=" * 55)
    print("  티니핑 시즌1 이미지 수집 v3")
    print("  (폴더간 중복 완전 제거 + 상품 이미지 중심)")
    print("=" * 55)

    # 기존 이미지 해시 등록 (이미 있는 이미지와 중복 방지)
    for name in CHARACTERS:
        d = BASE_DIR / name
        if d.exists():
            for f in d.glob("*"):
                if f.is_file():
                    GLOBAL_HASHES.add(file_hash(f))
    print(f"  기존 이미지 해시 {len(GLOBAL_HASHES)}개 등록")

    for name, info in CHARACTERS.items():
        print(f"\n▶ {name} ({info['features']})")
        collect_one(name, info)

    # 결과 출력
    print(f"\n{'=' * 55}")
    print("  수집 결과")
    print("=" * 55)
    total_all = 0
    for name in CHARACTERS:
        d = BASE_DIR / name
        count = len([f for f in d.glob("*") if f.is_file()]) if d.exists() else 0
        total_all += count
        bar = "█" * min(count // 5, 20) + "░" * max(0, 20 - count // 5)
        print(f"  {name:5s} {bar} {count:3d}장")
    print(f"\n  총 {total_all}장")

    # 검수용 HTML 생성
    generate_review_html()

    print(f"\n다음 단계:")
    print(f"  1. data/review.html 열어서 각 폴더 이미지 확인")
    print(f"  2. 해당 캐릭터가 아닌 이미지 삭제")
    print(f"  3. 부족하면 수동으로 추가 수집")

    # 임시 폴더 정리
    if TEMP_DIR.exists():
        shutil.rmtree(TEMP_DIR, ignore_errors=True)


if __name__ == "__main__":
    main()
