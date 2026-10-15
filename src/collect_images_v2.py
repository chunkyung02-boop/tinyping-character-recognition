"""
티니핑 시즌1 캐릭터 이미지 수집 v2
- 캐릭터별 맞춤 검색어 (한글+영문 조합)
- Google + Bing 이중 크롤링
- 해시 기반 중복 제거
- 최소 크기 필터링
"""
import os
import hashlib
import time
from pathlib import Path
from PIL import Image
from icrawler.builtin import GoogleImageCrawler, BingImageCrawler

BASE_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"
TARGET = 120  # 중복 제거 후 100장 확보 위한 여유

# 시즌1 메인 캐릭터 + 검색 정확도 높은 서브 캐릭터
CHARACTERS = {
    "하츄핑": [
        "캐치티니핑 하츄핑",
        "하츄핑 캐릭터 이미지",
        "하츄핑 얼굴 정면",
        "하츄핑 전신 공식",
        "하츄핑 변신 로열패셔니스타",
        "catch tiniping hatchiping character",
        "하츄핑 피규어",
        "하츄핑 인형",
    ],
    "아자핑": [
        "캐치티니핑 아자핑",
        "아자핑 캐릭터 이미지",
        "아자핑 얼굴",
        "아자핑 전신 공식",
        "아자핑 변신",
        "catch tiniping ajaping",
        "아자핑 피규어",
        "아자핑 인형",
    ],
    "차차핑": [
        "캐치티니핑 차차핑",
        "차차핑 캐릭터 이미지",
        "차차핑 얼굴",
        "차차핑 전신 공식",
        "차차핑 변신",
        "catch tiniping chachaping",
        "차차핑 피규어",
        "차차핑 완구",
    ],
    "바로핑": [
        "캐치티니핑 바로핑",
        "바로핑 캐릭터 이미지",
        "바로핑 얼굴",
        "바로핑 전신 공식",
        "바로핑 변신",
        "catch tiniping baroping",
        "바로핑 피규어",
        "바로핑 인형",
    ],
    "라라핑": [
        "캐치티니핑 라라핑",
        "라라핑 캐릭터 이미지",
        "라라핑 얼굴",
        "라라핑 전신 공식",
        "라라핑 변신",
        "catch tiniping raraping",
        "라라핑 피규어",
    ],
    "해피핑": [
        "캐치티니핑 해피핑",
        "해피핑 캐릭터 이미지",
        "해피핑 얼굴",
        "해피핑 전신 공식",
        "해피핑 변신",
        "catch tiniping happyping",
        "해피핑 피규어",
    ],
    "키키핑": [
        "캐치티니핑 키키핑",
        "키키핑 캐릭터 이미지",
        "키키핑 얼굴",
        "키키핑 전신",
        "catch tiniping kikiping",
        "키키핑 피규어",
    ],
    "아잉핑": [
        "캐치티니핑 아잉핑",
        "아잉핑 캐릭터 이미지",
        "아잉핑 얼굴",
        "아잉핑 전신",
        "catch tiniping ahingping",
        "아잉핑 피규어",
    ],
    "부끄핑": [
        "캐치티니핑 부끄핑",
        "부끄핑 캐릭터 이미지",
        "부끄핑 얼굴",
        "부끄핑 전신",
        "catch tiniping bukeuping",
        "부끄핑 피규어",
    ],
}


def file_hash(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def is_valid_image(path, min_size=150):
    """최소 크기 + 정상 이미지 확인"""
    try:
        with Image.open(path) as img:
            w, h = img.size
            return w >= min_size and h >= min_size
    except Exception:
        return False


def remove_duplicates_and_invalid(folder):
    """중복 + 너무 작은 이미지 제거"""
    seen = set()
    removed = 0
    for f in sorted(Path(folder).glob("*")):
        if not f.is_file():
            continue
        if not is_valid_image(f):
            f.unlink()
            removed += 1
            continue
        h = file_hash(f)
        if h in seen:
            f.unlink()
            removed += 1
        else:
            seen.add(h)
    return removed


def crawl_images(name, queries):
    save_dir = BASE_DIR / name
    save_dir.mkdir(parents=True, exist_ok=True)

    existing = len([f for f in save_dir.glob("*") if f.is_file()])
    if existing >= 100:
        print(f"  [{name}] 이미 {existing}장 있음, 건너뜀")
        return

    per_query = max(TARGET // len(queries), 8)
    print(f"  [{name}] 쿼리 {len(queries)}개 × {per_query}장")

    for query in queries:
        # Bing 크롤링
        try:
            crawler = BingImageCrawler(
                storage={"root_dir": str(save_dir)},
                log_level=40,
            )
            crawler.crawl(keyword=query, max_num=per_query, min_size=(150, 150))
        except Exception as e:
            print(f"    Bing '{query}' 실패: {e}")

        time.sleep(1)

        # Google 크롤링
        try:
            crawler = GoogleImageCrawler(
                storage={"root_dir": str(save_dir)},
                log_level=40,
            )
            crawler.crawl(keyword=query, max_num=per_query // 2, min_size=(150, 150))
        except Exception as e:
            print(f"    Google '{query}' 실패: {e}")

        time.sleep(1)

    dup = remove_duplicates_and_invalid(save_dir)
    total = len([f for f in save_dir.glob("*") if f.is_file()])
    print(f"  [{name}] 완료: {total}장 (불량/중복 {dup}개 제거)")


def main():
    print("=" * 55)
    print("  티니핑 시즌1 이미지 수집 v2 (Google + Bing)")
    print("=" * 55)

    for name, queries in CHARACTERS.items():
        print(f"\n▶ {name}")
        crawl_images(name, queries)

    print(f"\n{'=' * 55}")
    print("  수집 결과")
    print("=" * 55)
    total_all = 0
    for name in CHARACTERS:
        d = BASE_DIR / name
        count = len([f for f in d.glob("*") if f.is_file()]) if d.exists() else 0
        total_all += count
        bar = "█" * (count // 5) + "░" * max(0, 20 - count // 5)
        print(f"  {name:6s} {bar} {count:3d}장")
    print(f"\n  총 {total_all}장")
    print(f"\n⚠ 반드시 수동 검수 필요:")
    print(f"  - 해당 캐릭터가 맞는지 확인")
    print(f"  - 로고/텍스트만 있는 이미지 삭제")
    print(f"  - 너무 작거나 흐린 이미지 삭제")


if __name__ == "__main__":
    main()
