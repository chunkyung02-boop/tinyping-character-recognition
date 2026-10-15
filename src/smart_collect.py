"""
티니핑 스마트 이미지 수집기
- 참조 이미지(3~5장)를 기준으로 CLIP 유사도 비교
- 유사도 높은 이미지만 자동 수집
- 캐릭터당 100장 목표

사용법:
  1. data/raw/캐릭터명/ 폴더에 참조 이미지 3~5장 넣기
  2. python src/smart_collect.py 실행
  3. 자동으로 유사한 이미지만 골라서 100장까지 채움
"""
import hashlib
import time
import shutil
from pathlib import Path

import torch
from PIL import Image
from transformers import CLIPModel, CLIPProcessor
from icrawler.builtin import BingImageCrawler

BASE_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"
TEMP_DIR = Path(__file__).resolve().parent.parent / "data" / "_temp_smart"
TARGET_COUNT = 100
SIMILARITY_THRESHOLD = 0.75  # 이 값 이상이면 같은 캐릭터로 판단
BATCH_PER_QUERY = 60

# 캐릭터별 검색 쿼리
SEARCH_QUERIES = {
    "하츄핑": ["하츄핑", "하츄핑 캐릭터", "하츄핑 티니핑"],
    "아자핑": ["아자핑", "아자핑 캐릭터", "아자핑 티니핑"],
    "차차핑": ["차차핑", "차차핑 캐릭터", "차차핑 티니핑"],
    "바로핑": ["바로핑", "바로핑 캐릭터", "바로핑 티니핑"],
    "라라핑": ["라라핑", "라라핑 캐릭터", "라라핑 티니핑"],
    "해핑": ["해핑", "해핑 캐릭터", "해핑 티니핑"],
    "키키핑": ["키키핑", "키키핑 캐릭터", "키키핑 티니핑"],
    "아잉핑": ["아잉핑", "아잉핑 캐릭터", "아잉핑 티니핑"],
    "부끄핑": ["부끄핑", "부끄핑 캐릭터", "부끄핑 티니핑"],
}


class SmartCollector:
    def __init__(self):
        print("CLIP 모델 로딩 중...")
        self.model = CLIPModel.from_pretrained("openai/clip-vit-base-patch32")
        self.processor = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32")
        self.model.eval()
        self.global_hashes = set()
        print("CLIP 모델 준비 완료\n")

    def get_image_embedding(self, image_path):
        """이미지의 CLIP 임베딩(특징 벡터) 추출"""
        try:
            img = Image.open(image_path).convert("RGB")
            inputs = self.processor(images=img, return_tensors="pt")
            with torch.no_grad():
                embedding = self.model.get_image_features(**inputs)
            embedding = embedding / embedding.norm(dim=-1, keepdim=True)
            return embedding
        except Exception:
            return None

    def compute_similarity(self, emb1, emb2):
        """두 임베딩 간 코사인 유사도 (0~1)"""
        return (emb1 @ emb2.T).item()

    def get_reference_embeddings(self, folder):
        """폴더 내 참조 이미지들의 임베딩을 추출"""
        embeddings = []
        ref_files = [
            f for f in Path(folder).glob("*")
            if f.is_file() and f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
        ]

        for f in ref_files:
            emb = self.get_image_embedding(f)
            if emb is not None:
                embeddings.append(emb)

        return embeddings, len(ref_files)

    def is_similar_to_refs(self, image_path, ref_embeddings):
        """참조 이미지들과 비교해서 유사한지 판단"""
        if not ref_embeddings:
            return False, 0.0

        candidate_emb = self.get_image_embedding(image_path)
        if candidate_emb is None:
            return False, 0.0

        # 모든 참조 이미지와의 유사도 중 최대값 사용
        max_sim = max(
            self.compute_similarity(candidate_emb, ref_emb)
            for ref_emb in ref_embeddings
        )
        return max_sim >= SIMILARITY_THRESHOLD, max_sim

    def file_hash(self, path):
        h = hashlib.md5()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
        return h.hexdigest()

    def is_valid_image(self, path, min_px=150):
        try:
            with Image.open(path) as img:
                w, h = img.size
                return w >= min_px and h >= min_px
        except Exception:
            return False

    def collect_character(self, name, queries):
        """한 캐릭터의 이미지를 스마트 수집"""
        save_dir = BASE_DIR / name
        save_dir.mkdir(parents=True, exist_ok=True)

        # 1) 참조 이미지 임베딩 로드
        ref_embeddings, ref_count = self.get_reference_embeddings(save_dir)
        if ref_count == 0:
            print(f"  ⚠ 참조 이미지가 없습니다!")
            print(f"    → data/raw/{name}/ 폴더에 이미지 3~5장을 넣어주세요")
            return 0

        print(f"  참조 이미지 {ref_count}장 로드 (임베딩 {len(ref_embeddings)}개)")

        # 기존 이미지 해시 등록
        existing_files = [f for f in save_dir.glob("*") if f.is_file()]
        for f in existing_files:
            self.global_hashes.add(self.file_hash(f))
        current_count = len(existing_files)

        if current_count >= TARGET_COUNT:
            print(f"  이미 {current_count}장 확보, 건너뜀")
            return current_count

        # 2) 검색 & 필터링
        temp = TEMP_DIR / name
        accepted = 0
        rejected = 0

        for qi, query in enumerate(queries):
            if current_count + accepted >= TARGET_COUNT:
                break

            # 임시 폴더 초기화
            if temp.exists():
                shutil.rmtree(temp)
            temp.mkdir(parents=True, exist_ok=True)

            print(f"  [{qi+1}/{len(queries)}] '{query}' 검색 중...")

            try:
                crawler = BingImageCrawler(
                    storage={"root_dir": str(temp)},
                    log_level=40,
                )
                crawler.crawl(keyword=query, max_num=BATCH_PER_QUERY, min_size=(150, 150))
            except Exception as e:
                print(f"    크롤링 실패: {e}")
                continue

            # 다운받은 이미지 하나씩 CLIP 유사도 검사
            for f in sorted(temp.glob("*")):
                if current_count + accepted >= TARGET_COUNT:
                    break
                if not f.is_file():
                    continue
                if not self.is_valid_image(f):
                    f.unlink()
                    continue

                fh = self.file_hash(f)
                if fh in self.global_hashes:
                    f.unlink()
                    continue

                similar, score = self.is_similar_to_refs(f, ref_embeddings)
                if similar:
                    self.global_hashes.add(fh)
                    dest = save_dir / f"{name}_{current_count + accepted:04d}{f.suffix}"
                    shutil.move(str(f), str(dest))
                    accepted += 1
                    print(f"    ✓ 유사도 {score:.2f} → 저장 ({current_count + accepted}/{TARGET_COUNT})")
                else:
                    rejected += 1
                    f.unlink()

            time.sleep(1)

        # 임시 폴더 정리
        if temp.exists():
            shutil.rmtree(temp, ignore_errors=True)

        total = current_count + accepted
        print(f"  결과: +{accepted}장 수집, {rejected}장 거부 (총 {total}/{TARGET_COUNT}장)")
        return total


def main():
    print("=" * 60)
    print("  티니핑 스마트 이미지 수집기 (CLIP 유사도 기반)")
    print("=" * 60)
    print(f"  목표: 캐릭터당 {TARGET_COUNT}장")
    print(f"  유사도 기준: {SIMILARITY_THRESHOLD}")
    print()

    # 참조 이미지 확인
    ready = []
    not_ready = []
    for name in SEARCH_QUERIES:
        d = BASE_DIR / name
        count = len([
            f for f in d.glob("*") if f.is_file()
            and f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
        ]) if d.exists() else 0
        if count >= 3:
            ready.append((name, count))
        else:
            not_ready.append((name, count))

    if not_ready:
        print("⚠ 참조 이미지가 부족한 캐릭터:")
        for name, count in not_ready:
            print(f"  {name}: {count}장 (최소 3장 필요)")
            print(f"    → data/raw/{name}/ 폴더에 이미지를 넣어주세요")
        print()

    if not ready:
        print("참조 이미지가 있는 캐릭터가 없습니다.")
        print("먼저 각 캐릭터 폴더에 참조 이미지 3~5장을 넣어주세요.")
        print(f"\n폴더 위치: {BASE_DIR}")
        return

    print(f"수집 가능: {', '.join(n for n, _ in ready)}")
    print(f"준비 안됨: {', '.join(n for n, _ in not_ready) if not_ready else '없음'}")
    print()

    collector = SmartCollector()

    for name, ref_count in ready:
        print(f"\n{'─' * 50}")
        print(f"▶ {name} (참조 {ref_count}장)")
        print(f"{'─' * 50}")
        queries = SEARCH_QUERIES.get(name, [])
        if queries:
            collector.collect_character(name, queries)

    # 최종 결과
    print(f"\n{'=' * 60}")
    print("  최종 수집 결과")
    print("=" * 60)
    total_all = 0
    for name in SEARCH_QUERIES:
        d = BASE_DIR / name
        count = len([f for f in d.glob("*") if f.is_file()]) if d.exists() else 0
        total_all += count
        filled = min(count, TARGET_COUNT)
        bar = "█" * (filled // 5) + "░" * max(0, 20 - filled // 5)
        status = "✓" if count >= TARGET_COUNT else "△"
        print(f"  {status} {name:5s} {bar} {count:3d}/{TARGET_COUNT}장")
    print(f"\n  총 {total_all}장")

    if TEMP_DIR.exists():
        shutil.rmtree(TEMP_DIR, ignore_errors=True)

    print(f"\n부족한 캐릭터는 참조 이미지를 더 추가하고 다시 실행하세요.")


if __name__ == "__main__":
    main()
