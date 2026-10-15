"""
네이버 이미지 + 블로그 + 카페 검색 -> 게시글 속 이미지 수집 + CLIP 유사도 필터링

흐름:
  1) 이미지 검색 API  -> 이미지 링크 바로 사용
  2) 블로그 검색 API  -> 글 주소 -> 글 페이지에서 이미지 주소 추출 (네이버 블로그, 티스토리)
  3) 카페 검색 API    -> 글 주소 -> 카페 글 API에서 이미지 주소 추출 (전체공개 글만, 회원전용 글은 건너뜀)
  -> 다운로드 -> CLIP으로 참조 이미지와 비교 -> 유사한 것만 저장

사전 준비:
  - naver_image_collect.py 의 API 키 / CHARACTERS 설정을 그대로 사용
  - data/raw/캐릭터명/ 폴더에 참조 이미지 3장 이상

사용법:
  python src/naver_blog_cafe_collect.py
"""
import re
import time

import requests

from naver_image_collect import (
    BASE_DIR,
    CHARACTERS,
    NAVER_CLIENT_ID,
    NAVER_CLIENT_SECRET,
    SIMILARITY_THRESHOLD,
    TARGET_COUNT,
    NaverCLIPCollector,
)

# ============================================================
# 수집 설정
# ============================================================
SOURCES = ["image", "blog", "cafe"]  # 사용할 출처 (순서대로 수집)
MAX_POSTS_PER_QUERY = 100            # 블로그/카페: 검색어당 확인할 글 수 (최대 1000)
MAX_IMAGES_PER_POST = 20             # 글 하나에서 가져올 최대 이미지 수
MIN_SIZE = 150                       # 이 픽셀보다 작은 이미지는 버림

API_BASE = "https://naverapihub.apigw.ntruss.com/search/v1"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120 Safari/537.36"


class MultiSourceCollector(NaverCLIPCollector):
    def __init__(self):
        super().__init__()
        self.session = requests.Session()
        self.session.headers["User-Agent"] = UA
        self.seen_urls = set()   # 이미 확인한 이미지 주소
        self.seen_posts = set()  # 이미 확인한 글 주소
        self.cafe_ids = {}       # 카페 주소 -> 카페 번호 캐시

    # ---------------- 검색 API ----------------
    def search(self, kind: str, query: str, start: int, display: int = 100) -> list:
        """kind: image / blog / cafearticle"""
        headers = {
            "X-NCP-APIGW-API-KEY-ID": NAVER_CLIENT_ID,
            "X-NCP-APIGW-API-KEY": NAVER_CLIENT_SECRET,
        }
        params = {"query": query, "display": display, "start": start, "sort": "sim"}
        if kind == "image":
            params["filter"] = "large"
        try:
            resp = requests.get(f"{API_BASE}/{kind}", headers=headers, params=params, timeout=10)
            if resp.status_code != 200:
                print(f"    API 오류({kind}): {resp.status_code}")
                return []
            return resp.json().get("items", [])
        except Exception as e:
            print(f"    API 요청 실패({kind}): {e}")
            return []

    # ---------------- 글 -> 이미지 주소 추출 ----------------
    def blog_images(self, link: str) -> list:
        """네이버 블로그 / 티스토리 글에서 이미지 주소 추출"""
        try:
            m = re.search(r"blog\.naver\.com/([^/?#]+)/(\d+)", link)
            if m:
                html = self.session.get(f"https://m.blog.naver.com/{m[1]}/{m[2]}", timeout=10).text
                urls = re.findall(
                    r'(?:data-lazy-src|src)="(https://(?:postfiles|blogfiles|mblogthumb-phinf)\.pstatic\.net/[^"]+)"',
                    html,
                )
                # 흐린 썸네일(?type=w80_blur 등) -> 큰 원본 크기로 변경
                return [re.sub(r"\?type=\w+", "", u) + "?type=w966" for u in urls]

            if "tistory.com" in link:
                html = self.session.get(link, timeout=10).text
                urls = re.findall(r'<img[^>]+src="(https://blog\.kakaocdn\.net/dn[^"]+)"', html)
                return [u.replace("&amp;", "&") for u in urls]
        except Exception:
            pass
        return []

    def cafe_images(self, link: str) -> list:
        """네이버 카페 전체공개 글에서 이미지 주소 추출"""
        m = re.search(r"cafe\.naver\.com/([^/?#]+)/(\d+)", link)
        if not m:
            return []
        cafe_url, article_id = m[1], m[2]
        try:
            if cafe_url not in self.cafe_ids:
                html = self.session.get(f"https://cafe.naver.com/{cafe_url}", timeout=10).text
                cid = re.search(r'clubid["\'=:\s]+(\d+)', html, re.I)
                self.cafe_ids[cafe_url] = cid[1] if cid else None
            cafe_id = self.cafe_ids[cafe_url]
            if not cafe_id:
                return []

            resp = self.session.get(
                f"https://apis.naver.com/cafe-web/cafe-articleapi/v2.1/cafes/{cafe_id}/articles/{article_id}",
                headers={"Referer": "https://cafe.naver.com/"},
                timeout=10,
            )
            if resp.status_code != 200:  # 401 = 회원전용 글
                return []
            html = resp.json().get("result", {}).get("article", {}).get("contentHtml", "")
            urls = re.findall(r'https://(?:cafeptthumb-phinf|cafefiles)\.pstatic\.net/[^"\'\\\s]+', html)
            return [re.sub(r"\?type=\w+", "", u) + "?type=w1600" for u in urls]
        except Exception:
            return []

    # ---------------- 다운로드 + 필터 + 저장 ----------------
    def _download(self, url: str) -> bytes | None:
        headers = {}
        if "pstatic.net" in url:  # 네이버 이미지 서버는 Referer 필요
            headers["Referer"] = "https://cafe.naver.com/" if "cafe" in url else "https://m.blog.naver.com/"
        try:
            resp = self.session.get(url, headers=headers, timeout=10)
            if resp.status_code == 200 and len(resp.content) > 1000:
                return resp.content
        except Exception:
            pass
        return None

    def try_save(self, url: str, name: str, source: str) -> bool:
        """이미지 하나 검사 후 조건 통과 시 저장. 저장했으면 True"""
        if not url or url in self.seen_urls:
            return False
        self.seen_urls.add(url)

        data = self._download(url)
        if data is None:
            return False
        h = self._hash_bytes(data)
        if h in self.global_hashes:
            return False

        img = self._bytes_to_pil(data)
        if img is None or min(img.size) < MIN_SIZE:
            return False

        sim = self.check_similarity(img, name)
        if sim < SIMILARITY_THRESHOLD or not self.check_not_other_character(img, name):
            self.rejected += 1
            return False

        self.global_hashes.add(h)
        ext = ".png" if data[:4] == b"\x89PNG" else ".webp" if data[8:12] == b"WEBP" else ".jpg"
        save_path = BASE_DIR / name / f"{name}_{source}_{h[:10]}{ext}"
        save_path.write_bytes(data)
        print(f"    + [{source}] 유사도 {sim:.2f} -> 저장")
        return True

    def count(self, name: str) -> int:
        d = BASE_DIR / name
        return len([f for f in d.glob("*") if f.is_file()]) if d.exists() else 0

    def collect_character(self, name: str, queries: list):
        (BASE_DIR / name).mkdir(parents=True, exist_ok=True)
        if name not in self.ref_embeddings:
            print("  참조 이미지 없음, 건너뜀")
            return
        self.rejected = 0

        for source in SOURCES:
            for query in queries:
                if self.count(name) >= TARGET_COUNT:
                    print(f"  목표 {TARGET_COUNT}장 달성")
                    return
                print(f"  [{source}] '{query}' 검색...")

                if source == "image":
                    for start in range(1, 1000, 100):
                        items = self.search("image", query, start)
                        if not items:
                            break
                        for item in items:
                            if self.count(name) >= TARGET_COUNT:
                                break
                            self.try_save(item.get("link", ""), name, "naver")
                        time.sleep(0.1)
                    continue

                kind = "blog" if source == "blog" else "cafearticle"
                extractor = self.blog_images if source == "blog" else self.cafe_images
                for start in range(1, min(MAX_POSTS_PER_QUERY, 1000) + 1, 100):
                    display = min(100, MAX_POSTS_PER_QUERY - start + 1)
                    items = self.search(kind, query, start, display)
                    if not items:
                        break
                    for item in items:
                        link = item.get("link", "")
                        if link in self.seen_posts:
                            continue
                        self.seen_posts.add(link)
                        for url in extractor(link)[:MAX_IMAGES_PER_POST]:
                            if self.count(name) >= TARGET_COUNT:
                                break
                            self.try_save(url, name, source)
                        time.sleep(0.3)  # 서버 부담 줄이기
                time.sleep(0.5)

        print(f"  결과: 총 {self.count(name)}/{TARGET_COUNT}장, 거부 {self.rejected}장")


def main():
    print("=" * 55)
    print("  네이버 이미지 + 블로그 + 카페 수집기 (CLIP 필터)")
    print("=" * 55)
    print(f"  출처: {', '.join(SOURCES)}")
    print(f"  CLIP 유사도 기준: {SIMILARITY_THRESHOLD}")
    print(f"  목표: 캐릭터당 {TARGET_COUNT}장\n")

    collector = MultiSourceCollector()
    if not collector.load_references():
        print("data/raw/캐릭터명/ 폴더에 참조 이미지 3장 이상 넣어주세요.")
        return

    collector.print_status()
    for name, queries in CHARACTERS.items():
        print(f"\n--- {name} ---")
        collector.collect_character(name, queries)
    collector.print_status()
    print("\n완료!")


if __name__ == "__main__":
    main()
