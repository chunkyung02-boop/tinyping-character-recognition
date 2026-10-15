"""
네이버 이미지 검색 API + CLIP 유사도 필터링 이미지 수집기

흐름:
  네이버 검색 -> 이미지 다운로드 -> CLIP으로 참조 이미지와 비교 -> 유사한 것만 저장

사전 준비:
  1. https://developers.naver.com 접속
  2. 애플리케이션 등록 (검색 API 선택)
  3. Client ID, Client Secret 발급
  4. 아래 NAVER_CLIENT_ID, NAVER_CLIENT_SECRET에 입력
  5. data/raw/캐릭터명/ 폴더에 참조 이미지 3장 이상 넣기

사용법:
  python src/naver_image_collect.py
"""
import hashlib
import time
from io import BytesIO
from pathlib import Path

import requests
import torch
from PIL import Image
from transformers import CLIPModel, CLIPProcessor

# ============================================================
# 네이버 API 키 설정 (발급받은 값으로 교체)
# ============================================================
NAVER_CLIENT_ID = "0hgyrlvai1"
NAVER_CLIENT_SECRET = "5fif1zYXUuGSRkkhhx9dmzpypnKGq519CU9qNu26"

BASE_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"
TARGET_COUNT = 50

# ============================================================
# 정확도 설정
# ============================================================
SIMILARITY_THRESHOLD = 0.80  # CLIP 유사도 기준 (0.7~0.85 권장, 높을수록 엄격)
FILTER = "large"             # 이미지 크기: small / medium / large
SORT = "sim"                 # 정렬: sim(정확도순) / date(날짜순)

# 캐릭터별 검색 쿼리
CHARACTERS = {
    
    "아자핑": ["아자핑", "로얄 아자핑", "시즌 4 아자핑", "아자핑 사진", "아자핑 배경화면", "아자핑 짤"]
    
}


class NaverCLIPCollector:
    def __init__(self):
        print("CLIP 모델 로딩 중...")
        self.model = CLIPModel.from_pretrained("openai/clip-vit-base-patch32")
        self.processor = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32")
        self.model.eval()
        self.global_hashes = set()
        self.ref_embeddings = {}  # {캐릭터명: [embedding, ...]}
        print("CLIP 준비 완료\n")

    def get_embedding(self, pil_image: Image.Image):
        """PIL Image -> CLIP 임베딩 벡터"""
        try:
            if pil_image.mode != "RGB":
                pil_image = pil_image.convert("RGB")
            inputs = self.processor(images=pil_image, return_tensors="pt")
            with torch.no_grad():
                out = self.model.get_image_features(pixel_values=inputs["pixel_values"])
            if hasattr(out, "pooler_output"):
                emb = out.pooler_output
            elif hasattr(out, "shape"):
                emb = out
            else:
                emb = out.pooler_output
            return emb / emb.norm(dim=-1, keepdim=True)
        except Exception:
            return None

    def load_references(self):
        """각 캐릭터 폴더의 참조 이미지 임베딩 로드"""
        print("참조 이미지 로딩 중...")
        for name in CHARACTERS:
            char_dir = BASE_DIR / name
            if not char_dir.exists():
                char_dir.mkdir(parents=True, exist_ok=True)
                continue

            files = [
                f for f in char_dir.glob("*")
                if f.is_file() and f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
            ]
            if not files:
                print(f"  {name}: 참조 이미지 없음 (건너뜀)")
                continue

            embeddings = []
            for f in files:
                img = Image.open(f).convert("RGB")
                emb = self.get_embedding(img)
                if emb is not None:
                    embeddings.append(emb)
                self.global_hashes.add(self._hash_file(f))

            if embeddings:
                self.ref_embeddings[name] = embeddings
                print(f"  {name}: 참조 {len(files)}장, 임베딩 {len(embeddings)}개")

        ready = len(self.ref_embeddings)
        print(f"\n{ready}개 캐릭터 준비 완료\n")
        return ready > 0

    def check_similarity(self, pil_image: Image.Image, char_name: str) -> float:
        """이미지가 해당 캐릭터 참조와 얼마나 유사한지 (최대 유사도 반환)"""
        refs = self.ref_embeddings.get(char_name, [])
        if not refs:
            return 0.0

        emb = self.get_embedding(pil_image)
        if emb is None:
            return 0.0

        max_sim = max((emb @ ref.T).item() for ref in refs)
        return max_sim

    def check_not_other_character(self, pil_image: Image.Image, target_name: str) -> bool:
        """다른 캐릭터와 더 유사하면 False (오분류 방지)"""
        emb = self.get_embedding(pil_image)
        if emb is None:
            return False

        target_score = 0.0
        best_other_score = 0.0

        for name, refs in self.ref_embeddings.items():
            max_sim = max((emb @ ref.T).item() for ref in refs)
            if name == target_name:
                target_score = max_sim
            elif max_sim > best_other_score:
                best_other_score = max_sim

        return target_score >= best_other_score

    def _hash_bytes(self, data: bytes) -> str:
        return hashlib.md5(data).hexdigest()

    def _hash_file(self, path: Path) -> str:
        return hashlib.md5(path.read_bytes()).hexdigest()

    def collect_character(self, name: str, queries: list):
        """한 캐릭터 이미지 수집 (네이버 검색 + CLIP 필터링)"""
        save_dir = BASE_DIR / name
        save_dir.mkdir(parents=True, exist_ok=True)

        existing = [f for f in save_dir.glob("*") if f.is_file()]
        current = len(existing)

        if current >= TARGET_COUNT:
            print(f"  이미 {current}장 있음, 건너뜀")
            return current

        if name not in self.ref_embeddings:
            print(f"  참조 이미지 없음, 건너뜀")
            return current

        need = TARGET_COUNT - current
        saved = 0
        rejected = 0

        for qi, query in enumerate(queries):
            if saved >= need:
                break

            print(f"  [{qi+1}/{len(queries)}] '{query}' 검색...")

            for start in range(1, 1000, 100):
                if saved >= need:
                    break

                items = self._search_api(query, start=start)
                if not items:
                    break

                for item in items:
                    if saved >= need:
                        break

                    img_url = item.get("link", "")
                    data = self._download(img_url)
                    if data is None:
                        continue

                    h = self._hash_bytes(data)
                    if h in self.global_hashes:
                        continue

                    pil_img = self._bytes_to_pil(data)
                    if pil_img is None:
                        continue

                    w, h_px = pil_img.size
                    if w < 150 or h_px < 150:
                        continue

                    # CLIP 유사도 검사
                    sim = self.check_similarity(pil_img, name)
                    if sim < SIMILARITY_THRESHOLD:
                        rejected += 1
                        continue

                    # 다른 캐릭터보다 이 캐릭터에 더 유사한지 확인
                    if not self.check_not_other_character(pil_img, name):
                        rejected += 1
                        continue

                    # 저장
                    self.global_hashes.add(self._hash_bytes(data))
                    ext = ".jpg"
                    for e in (".png", ".webp"):
                        if img_url.lower().endswith(e):
                            ext = e
                    save_path = save_dir / f"{name}_naver_{current + saved:04d}{ext}"
                    save_path.write_bytes(data)
                    saved += 1
                    print(f"    + 유사도 {sim:.2f} -> 저장 ({current + saved}/{TARGET_COUNT})")

                time.sleep(0.1)
            time.sleep(0.5)

        total = current + saved
        print(f"  결과: +{saved}장 저장, {rejected}장 거부 (총 {total}/{TARGET_COUNT})")
        return total

    def _search_api(self, query: str, start: int = 1) -> list:
        """네이버 클라우드 플랫폼 이미지 검색 API 호출"""
        url = "https://naverapihub.apigw.ntruss.com/search/v1/image"
        headers = {
            "X-NCP-APIGW-API-KEY-ID": NAVER_CLIENT_ID,
            "X-NCP-APIGW-API-KEY": NAVER_CLIENT_SECRET,
        }
        params = {
            "query": query,
            "display": 100,
            "start": start,
            "sort": SORT,
            "filter": FILTER,
        }
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=10)
            if resp.status_code != 200:
                print(f"    API 오류: {resp.status_code}")
                return []
            return resp.json().get("items", [])
        except Exception as e:
            print(f"    API 요청 실패: {e}")
            return []

    def _download(self, url: str) -> bytes | None:
        try:
            resp = requests.get(
                url,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=10,
            )
            if resp.status_code == 200 and len(resp.content) > 1000:
                return resp.content
        except Exception:
            pass
        return None

    def _bytes_to_pil(self, data: bytes) -> Image.Image | None:
        try:
            return Image.open(BytesIO(data)).convert("RGB")
        except Exception:
            return None

    def print_status(self):
        print(f"\n{'=' * 55}")
        print("  수집 현황")
        print("=" * 55)
        total = 0
        for name in CHARACTERS:
            d = BASE_DIR / name
            count = len([f for f in d.glob("*") if f.is_file()]) if d.exists() else 0
            total += count
            bar = "#" * (min(count, TARGET_COUNT) // 5) + "." * max(0, 20 - min(count, TARGET_COUNT) // 5)
            status = "O" if count >= TARGET_COUNT else "-"
            print(f"  {status} {name} {bar} {count}/{TARGET_COUNT}")
        print(f"\n  총 {total}장")


def main():
    if NAVER_CLIENT_ID == "여기에_Client_ID_입력":
        print("=" * 55)
        print("  네이버 API 키 설정이 필요합니다!")
        print("=" * 55)
        print()
        print("1. https://developers.naver.com 접속")
        print("2. 로그인 -> Application -> 애플리케이션 등록")
        print("3. 사용 API: '검색' 선택")
        print("4. 환경: 'WEB 설정' -> URL에 http://localhost 입력")
        print("5. 등록 후 Client ID, Client Secret 복사")
        print("6. 이 파일의 NAVER_CLIENT_ID, NAVER_CLIENT_SECRET에 붙여넣기")
        return

    print("=" * 55)
    print("  네이버 이미지 검색 + CLIP 필터링 수집기")
    print("=" * 55)
    print(f"  정렬: {'정확도순' if SORT == 'sim' else '날짜순'}")
    print(f"  CLIP 유사도 기준: {SIMILARITY_THRESHOLD}")
    print(f"  크기 필터: {FILTER}")
    print(f"  목표: 캐릭터당 {TARGET_COUNT}장")
    print()

    collector = NaverCLIPCollector()
    if not collector.load_references():
        print("참조 이미지가 있는 캐릭터가 없습니다.")
        print(f"data/raw/캐릭터명/ 폴더에 참조 이미지 3장 이상 넣어주세요.")
        return

    collector.print_status()

    for name, queries in CHARACTERS.items():
        print(f"\n--- {name} ---")
        collector.collect_character(name, queries)

    collector.print_status()
    print("\n완료!")


if __name__ == "__main__":
    main()
