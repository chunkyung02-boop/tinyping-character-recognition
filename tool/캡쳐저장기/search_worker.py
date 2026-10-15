"""검색어로 이미지 모으기 (네이버 검색 API)

1) 검색어로 이미지 주소 받기 (네이버 검색 API, 무료)
2) 사진 내려받기 → 너무 작은 사진·못 여는 파일 제외
3) (선택) 기준 사진과 비교해서 그 캐릭터가 맞는 것만 남기기
4) 통과: 내폴더/캐릭터/검색_검색어/   통과 못 함: 검사폴더/검색_검색어/
"""
import hashlib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
# 네이버 검색 API는 두 가지 방식이 있어요 (키 종류에 따라 자동으로 맞는 쪽을 씁니다)
#  hub  : NAVER API HUB (네이버 클라우드 플랫폼 콘솔에서 발급, 현재 방식)
#  open : developers.naver.com 오픈 API (예전 방식)
NAVER_APIS = [
    ("hub", "https://naverapihub.apigw.ntruss.com/search/v1/image",
     lambda cid, sec: {"X-NCP-APIGW-API-KEY-ID": cid, "X-NCP-APIGW-API-KEY": sec}),
    ("open", "https://openapi.naver.com/v1/search/image",
     lambda cid, sec: {"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": sec}),
]
PER_PAGE = 100  # 네이버 API 한 번에 최대 100건
MAX_START = 1000  # 네이버 API는 1000번째 결과까지만 제공
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"


def emit(kind, **kw):
    print(json.dumps({"type": kind, **kw}, ensure_ascii=False), flush=True)


def log(msg):
    emit("log", msg=msg)


def safe_name(text):
    out = "".join("_" if c in '\\/:*?"<>|' else c for c in text).strip()
    return (out or "검색")[:40]


def naver_error(e):
    """네이버 API 오류를 쉬운 말로"""
    try:
        detail = json.loads(e.read().decode("utf-8", "replace"))
        detail = f"{detail.get('errorCode', '')} {detail.get('errorMessage', '')}".strip()
    except Exception:  # noqa: BLE001
        detail = ""
    guide = {401: "키가 맞지 않아요. 콘솔(NAVER API HUB) 또는 developers.naver.com 에서 발급한 "
                  "Client ID / Client Secret 인지, ID와 Secret이 바뀌지 않았는지 확인하세요.",
             403: "이 애플리케이션에 '검색(이미지)' API가 등록되어 있지 않아요. "
                  "콘솔의 Application 관리에서 검색 > 이미지를 추가하세요.",
             429: "오늘 사용량을 다 썼어요. 내일 다시 시도하세요."}.get(e.code, "")
    return f"HTTP {e.code} {detail} {guide}".strip()


SOURCES = {"image": ("이미지", "검색"), "blog": ("블로그", "블로그"), "cafearticle": ("카페", "카페")}  # 종류: (이름, 폴더 앞말)
POST_IMG_RE = re.compile(r'https?://(?:postfiles|blogfiles|mblogthumb-phinf|cafeptthumb-phinf|cafefiles)'
                         r'\.pstatic\.net/[^\s"\'<>\\]+', re.IGNORECASE)  # 주소 끝(따옴표 전)까지
MAX_PER_POST = 10  # 글 하나에서 받을 최대 사진 수


def naver_page(query, start, cid, secret, sort="sim", mode=None, kind="image"):
    """검색 결과 한 쪽 -> (items, 사용한 방식). 키 종류에 맞는 주소를 자동으로 찾음"""
    apis = [a for a in NAVER_APIS if mode is None or a[0] == mode] or NAVER_APIS
    last = None
    for name, base, headers in apis:
        base = base.replace("/image", f"/{kind}")
        url = f"{base}?{urllib.parse.urlencode({'query': query, 'display': PER_PAGE, 'start': start, 'sort': sort})}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers(cid, secret)), timeout=20) as res:
                return json.load(res).get("items", []), name
        except urllib.error.HTTPError as e:
            last = RuntimeError(naver_error(e))
            if e.code not in (401, 403, 404):  # 키가 안 맞는 경우만 다른 방식으로 재시도
                raise last from None
    raise last


def search_links(query, count, cid, secret, sort="sim"):
    """검색어로 이미지 주소 목록 받기"""
    links, start, mode = [], 1, None
    while len(links) < count and start <= MAX_START:
        items, mode = naver_page(query, start, cid, secret, sort, mode)
        if not items:
            break
        links += [it["link"] for it in items]
        start += PER_PAGE
    return links[:count]


def post_images(link):
    """블로그·카페 글 주소 -> 본문 사진 주소들 (블로그는 모바일 주소로 읽음, 로그인 필요한 카페 글은 빈 목록)"""
    m = re.match(r"https?://blog\.naver\.com/([^/?]+)/(\d+)", link)
    if m:
        link = f"https://m.blog.naver.com/{m.group(1)}/{m.group(2)}"
    req = urllib.request.Request(link, headers={"User-Agent": UA, "Referer": "https://search.naver.com/"})
    with urllib.request.urlopen(req, timeout=20) as res:
        html = res.read(5 << 20).decode("utf-8", "replace")
    urls = []
    for u in POST_IMG_RE.findall(html):
        u = u.replace("&amp;", "&").split("?")[0]
        if not re.search(r"\.(jpe?g|png|gif|webp)$", u, re.IGNORECASE):
            continue
        u += "?type=w966"  # 썸네일 대신 큰 사진
        if u not in urls and "profile" not in u.lower():
            urls.append(u)
    return urls[:MAX_PER_POST]


def image_urls(kind, query, count, cid, secret):
    """사진 주소를 count 개까지 차례로 내보냄. image=이미지 검색 / blog·cafearticle=글 본문 사진"""
    if kind == "image":
        yield from search_links(query, count, cid, secret)
        return
    n, start, mode = 0, 1, None
    while n < count and start <= MAX_START:
        items, mode = naver_page(query, start, cid, secret, mode=mode, kind=kind)
        if not items:
            return
        for it in items:
            try:
                for u in post_images(it["link"]):
                    yield u
                    n += 1
                    if n >= count:
                        return
            except Exception:  # noqa: BLE001  삭제·비공개·로그인 필요한 글
                continue
        start += PER_PAGE


def download(url, dest_dir, name, min_size, seen):
    """사진 내려받기 -> 저장 경로 (건너뛰면 None)"""
    from PIL import Image

    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://search.naver.com/"})
    with urllib.request.urlopen(req, timeout=20) as res:
        data = res.read(20 << 20)
    md5 = hashlib.md5(data).hexdigest()
    if md5 in seen:  # 같은 파일 두 번 받지 않기
        return None
    seen.add(md5)
    ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
    ext = ext if ext in IMG_EXT else ".jpg"
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / f"{name}{ext}"
    path.write_bytes(data)
    try:
        with Image.open(path) as im:
            im.load()
            small = min(im.size) < min_size
    except Exception:
        path.unlink(missing_ok=True)
        return None
    if small:  # 학습용으로 쓰기엔 너무 작은 사진
        path.unlink(missing_ok=True)
        return None
    return path


def main():
    cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    root, review = Path(cfg["root"]), Path(cfg["review_dir"])
    matcher = None
    if cfg.get("use_clip"):
        import video_worker

        log("⚙️ 사진 비교 모델 준비 중...")
        import torch

        device = "cuda:0" if torch.cuda.is_available() else "cpu"
        matcher = video_worker.Matcher(cfg.get("ref_dir", ""), device,
                                       cfg["root"] if cfg.get("use_char_folders") else "",
                                       ref_files=cfg.get("refs", []))
    total_kept = total_review = 0
    tasks = [(job, kind) for job in cfg["jobs"] for kind in cfg.get("sources") or ["image"]]
    for t_i, (job, kind) in enumerate(tasks, 1):
        query, char = job["query"], job["char"]
        src_name, prefix = SOURCES[kind]
        folder = f"{prefix}_{safe_name(query)}"
        log(f"🔍 [{t_i}/{len(tasks)}] {src_name}: {query} → {char}/{folder}")
        seen, kept, skipped, other = set(), 0, 0, 0
        count = cfg["count"]
        try:
            urls = image_urls(kind, query, count, cfg["client_id"], cfg["secret"])
            first = next(urls, None)
        except Exception as e:  # noqa: BLE001
            log(f"⚠️ {src_name} 검색 실패: {e}")
            continue
        if first is None:
            log(f"· {src_name}에서 사진을 못 찾았어요")
            continue
        import itertools

        links = itertools.chain([first], urls)
        i = 0
        for i, url in enumerate(links, 1):
            name = f"{prefix}_{safe_name(query)}_{i:04d}"
            try:
                path = download(url, root / char / folder, name, cfg["min_size"], seen)
            except Exception:
                path = None
            if path is None:
                skipped += 1
            elif matcher is not None:
                import cv2
                import numpy as np

                img = cv2.imdecode(np.fromfile(str(path), np.uint8), cv2.IMREAD_COLOR)
                ranked, creature = matcher.rank(img) if img is not None else ([("", -1)], 0)
                (c1, s1), (c2, s2) = ranked[0], (ranked[1] if len(ranked) > 1 else ("", -1.0))
                ok = (c1 == char and creature >= cfg["creature_min"] and s1 >= cfg["similarity"]
                      and s1 - s2 >= cfg["margin"])
                if ok:
                    kept += 1
                else:  # 다른 캐릭터·사람·물건 -> 검사 폴더로
                    dest = review / folder
                    dest.mkdir(parents=True, exist_ok=True)
                    target = dest / path.name
                    target.write_bytes(path.read_bytes())
                    path.unlink(missing_ok=True)
                    other += 1
            else:
                kept += 1
            if i % 5 == 0:
                emit("progress", query=f"{src_name} {query}", frame=i, total=count, passed=kept, review=other,
                     review_folder=str(review / folder))
        emit("progress", query=f"{src_name} {query}", frame=count, total=count, passed=kept, review=other,
             review_folder=str(review / folder))
        if kept:
            emit("result", label=f"🔍 {char} · {src_name} {query[:16]}", folder=str(root / char / folder), count=kept)
        if other:
            emit("result", label=f"🔍 검사 · {src_name} {query[:16]}", folder=str(review / folder), count=other)
        total_kept += kept
        total_review += other
        log(f"✅ {src_name} {query}: 사진 {i}장 확인 · 저장 {kept}장 · 검사 폴더 {other}장 · 건너뜀 {skipped}장")
    emit("done", ok=True, msg=f"검색 수집 완료 · 저장 {total_kept}장 · 검사 폴더 {total_review}장")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        emit("done", ok=False, msg=f"오류: {e}")
