"""티니핑 시즌1 캐릭터 이미지 수집 스크립트"""
import os
import hashlib
from pathlib import Path
from icrawler.builtin import GoogleImageCrawler, BingImageCrawler

BASE_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"

CHARACTERS = {
    "하츄핑": [
        "하츄핑 캐릭터",
        "하츄핑 티니핑",
        "하츄핑 얼굴",
        "하츄핑 전신",
        "하츄핑 변신",
        "catchtiney hatchiping",
    ],
    "바로핑": [
        "바로핑 캐릭터",
        "바로핑 티니핑",
        "바로핑 얼굴",
        "바로핑 전신",
        "catchtiney baroping",
    ],
    "해핑": [
        "해핑 캐릭터",
        "해핑 티니핑",
        "해핑 얼굴",
        "해핑 전신",
        "catchtiney haeping",
    ],
    "아자핑": [
        "아자핑 캐릭터",
        "아자핑 티니핑",
        "아자핑 얼굴",
        "아자핑 전신",
        "catchtiney ajaping",
    ],
    "차차핑": [
        "차차핑 캐릭터",
        "차차핑 티니핑",
        "차차핑 얼굴",
        "차차핑 전신",
        "catchtiney chachaping",
    ],
    "무럭핑": [
        "무럭핑 캐릭터",
        "무럭핑 티니핑",
        "무럭무럭핑",
        "무럭핑 전신",
        "catchtiney murukping",
    ],
    "방글핑": [
        "방글핑 캐릭터",
        "방글핑 티니핑",
        "방글방글핑",
        "방글핑 전신",
        "catchtiney bangleping",
    ],
    "키키핑": [
        "키키핑 캐릭터",
        "키키핑 티니핑",
        "키키핑 얼굴",
        "키키핑 전신",
        "catchtiney kikiping",
    ],
}

TARGET_PER_CHAR = 120  # 중복 제거 후 100장 확보 위해 여유분


def get_file_hash(filepath):
    """파일 해시로 중복 검사"""
    h = hashlib.md5()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def remove_duplicates(folder):
    """해시 기반 중복 이미지 제거"""
    seen = set()
    removed = 0
    for f in sorted(Path(folder).glob("*")):
        if not f.is_file():
            continue
        h = get_file_hash(f)
        if h in seen:
            f.unlink()
            removed += 1
        else:
            seen.add(h)
    return removed


def collect_for_character(name, queries):
    save_dir = BASE_DIR / name
    save_dir.mkdir(parents=True, exist_ok=True)

    existing = len(list(save_dir.glob("*")))
    if existing >= 100:
        print(f"  [{name}] 이미 {existing}장 있음, 건너뜀")
        return

    per_query = max(TARGET_PER_CHAR // len(queries), 10)
    print(f"  [{name}] 쿼리 {len(queries)}개, 각 {per_query}장 수집 시작")

    for query in queries:
        try:
            crawler = BingImageCrawler(
                storage={"root_dir": str(save_dir)},
                log_level=40,  # ERROR only
            )
            crawler.crawl(
                keyword=query,
                max_num=per_query,
                min_size=(100, 100),
            )
        except Exception as e:
            print(f"    쿼리 '{query}' 실패: {e}")

    dup = remove_duplicates(save_dir)
    total = len(list(save_dir.glob("*")))
    print(f"  [{name}] 완료: {total}장 (중복 {dup}개 제거)")


def main():
    print("=" * 50)
    print("티니핑 시즌1 캐릭터 이미지 수집")
    print(f"저장 경로: {BASE_DIR}")
    print("=" * 50)

    for name, queries in CHARACTERS.items():
        print(f"\n▶ {name}")
        collect_for_character(name, queries)

    print("\n" + "=" * 50)
    print("수집 완료! 캐릭터별 현황:")
    for name in CHARACTERS:
        d = BASE_DIR / name
        count = len(list(d.glob("*"))) if d.exists() else 0
        status = "✓" if count >= 100 else "△"
        print(f"  {status} {name}: {count}장")
    print("=" * 50)
    print("\n※ 수집 후 반드시 수동으로 확인하세요:")
    print("  - 해당 캐릭터가 맞는지")
    print("  - 너무 작거나 흐린 이미지 제거")
    print("  - 텍스트/로고만 있는 이미지 제거")


if __name__ == "__main__":
    main()
