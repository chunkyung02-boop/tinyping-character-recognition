"""영상 → 캐릭터 사진 추출 작업기 (캡쳐 저장기에서 실행)

1) 유튜브 링크면 mp4로 내려받기
2) YOLO로 영상 속 객체를 찾아 잘라내기 → 검사 폴더에 저장
3) 기준 사진(캐릭터별)과 비교해 통과하면 → 내폴더/캐릭터/영상이름/ (정제전 폴더)로 이동
   통과 못 한 사진은 검사 폴더에 남음

진행 상황은 한 줄에 하나씩 JSON으로 출력 (캡쳐 저장기가 읽음)
"""
import csv
import json
import math
import os
import re
import sys
from pathlib import Path

IMG_EXT = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
HERE = Path(__file__).resolve().parent


def emit(kind, **data):
    print(json.dumps({"type": kind, **data}, ensure_ascii=False), flush=True)


def log(msg):
    emit("log", msg=msg)


def safe_name(value, limit=60):
    name = re.sub(r"[^\w.\-]+", "_", value).strip("._ ")
    return (name[:limit].rstrip("._ ") or "video")


def char_name(stem):
    """'하츄핑_02', '하츄핑 (3)', '하츄핑2' -> '하츄핑'"""
    return re.sub(r"[\s_\-()\d]+$", "", stem) or stem


# ---------- 1. 유튜브 다운로드 ----------
def js_runtimes():
    """유튜브 영상 주소 해독에 필요한 자바스크립트 실행기 (deno / node / bun 중 설치된 것)"""
    import shutil

    return {name: {} for name in ("deno", "node", "bun") if shutil.which(name)}


def download(url, video_dir, tag=""):
    import yt_dlp

    os.makedirs(video_dir, exist_ok=True)
    state = {"last": -10}

    def hook(d):
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        if d["status"] == "downloading" and total:
            pct = int(d.get("downloaded_bytes", 0) * 100 / total)
            if pct >= state["last"] + 10:
                state["last"] = pct
                log(f"⬇️ {tag}다운로드 {pct}%")

    opts = {
        # ffmpeg 없이 합치기가 필요 없는 단일 mp4 (영상만, 최대 1080p)
        # H.264(avc1) 우선: 분석 프로그램(OpenCV)이 확실히 읽을 수 있는 형식 → 없으면 다른 mp4
        "format": "bv*[ext=mp4][vcodec^=avc1][height<=1080]/bv*[ext=mp4][height<=1080]/b[ext=mp4]",
        "outtmpl": os.path.join(video_dir, "%(title)s.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [hook],
    }
    runtimes = js_runtimes()
    if runtimes:
        opts["js_runtimes"] = runtimes
    else:
        log("⚠️ 자바스크립트 실행기(Node.js)가 없어 유튜브 다운로드가 실패할 수 있어요. nodejs.org에서 LTS 설치를 추천해요.")
    log(f"⬇️ {tag}영상 정보 확인 중: {url}")
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        path = info["requested_downloads"][0]["filepath"]
    log(f"✅ {tag}저장: {Path(path).name}")
    return path


# ---------- 2. 기준 사진 ----------
def open_rgb(path):
    """투명 PNG는 흰 배경에 합쳐서 RGB로"""
    from PIL import Image, ImageOps

    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode in ("P", "LA", "RGBA"):
            im = im.convert("RGBA")
            bg = Image.new("RGB", im.size, "white")
            bg.paste(im, mask=im.split()[3])
            return bg
        return im.convert("RGB")


class Matcher:
    """CLIP(openai/clip-vit-base-patch32)으로 사진 특징을 뽑아 기준 사진과 비교"""
    MODEL = "openai/clip-vit-base-patch32"
    TOP_K = 3
    CREATURE = ["a cute small cartoon fairy creature with big eyes", "a cute round mascot animal character",
                "a small plush toy character"]
    OTHER = ["a cartoon human girl", "a cartoon human boy", "a person", "a woman", "a child's face", "a cake",
             "a book", "a chair", "a classroom", "furniture", "a hand", "hair"]

    def __init__(self, ref_dir, device, char_root="", per_char=30, ref_files=()):
        import random

        import torch
        from transformers import CLIPModel, CLIPProcessor

        self.torch, self.device = torch, device
        try:  # 이미 받아둔 모델이 있으면 인터넷 없이 사용
            self.model = CLIPModel.from_pretrained(self.MODEL, local_files_only=True)
            self.proc = CLIPProcessor.from_pretrained(self.MODEL, local_files_only=True)
        except OSError:
            log("⬇️ 사진 비교 모델 첫 다운로드 중 (약 600MB, 한 번만)...")
            self.model = CLIPModel.from_pretrained(self.MODEL)
            self.proc = CLIPProcessor.from_pretrained(self.MODEL)
        self.model.to(device).eval()

        refs = {}  # 캐릭터 -> [경로]
        for path, char in ref_files:  # 창에서 직접 고른 기준 사진 [(경로, 캐릭터)]
            if Path(path).is_file() and char:
                refs.setdefault(char, []).append(Path(path))
        if ref_dir:
            for p in sorted(Path(ref_dir).iterdir()):
                if p.is_dir():  # 기준사진/하츄핑/*.png
                    refs.setdefault(p.name, []).extend(x for x in p.iterdir() if x.suffix.lower() in IMG_EXT)
                elif p.suffix.lower() in IMG_EXT:  # 기준사진/하츄핑_1.png
                    refs.setdefault(char_name(p.stem), []).append(p)
        if char_root:  # 이미 정리된 캐릭터 폴더 사진도 기준으로 (캐릭터당 최대 per_char장)
            rnd = random.Random(0)
            for d in sorted(Path(char_root).iterdir()):
                if d.is_dir() and not d.name.startswith(("_", ".")):
                    imgs = [x for x in d.iterdir() if x.suffix.lower() in IMG_EXT]
                    rnd.shuffle(imgs)
                    refs.setdefault(d.name, []).extend(imgs[:per_char])
        refs = {k: v for k, v in refs.items() if v}
        # 직접 고른 기준 사진이 있으면 그 캐릭터만 저장 대상, 나머지 캐릭터는 헷갈림 방지용 비교 대상
        self.targets = {c for p, c in ref_files if c and c in refs} or set(refs)
        if len(refs) < 1:
            raise ValueError("기준 사진이 없어요. 기준 사진을 넣거나 캐릭터 폴더 사용을 켜 주세요.")
        self.names, vectors = [], []
        for name, paths in refs.items():
            for i in range(0, len(paths), 32):
                vectors.append(self.embed([open_rgb(p) for p in paths[i:i + 32]]))
                self.names += [name] * len(paths[i:i + 32])
        self.refs = torch.cat(vectors)
        # 사람·물건 걸러내기용 문장 (앞 CREATURE개가 '티니핑 같은 캐릭터')
        texts = self.CREATURE + self.OTHER
        with torch.inference_mode():
            t = self.proc(text=texts, return_tensors="pt", padding=True).to(device)
            tf = self.model.get_text_features(**t)
            tf = tf if torch.is_tensor(tf) else tf.pooler_output
            self.text = torch.nn.functional.normalize(tf.float(), dim=1)
        chars = sorted(set(self.names))
        log(f"🖼️ 기준 사진 {len(self.names)}장 · 캐릭터 {len(chars)}명")
        others = [c for c in chars if c not in self.targets]
        log(f"🎯 저장 대상: {', '.join(sorted(self.targets))}"
            + (f" · 비교만 (저장 안 함): {len(others)}명" if others else ""))

    def embed(self, images):
        with self.torch.inference_mode():
            x = self.proc(images=images, return_tensors="pt").to(self.device)
            v = self.model.get_image_features(**x)
            if not self.torch.is_tensor(v):
                v = v.pooler_output
            return self.torch.nn.functional.normalize(v.float(), dim=1)

    def rank(self, bgr_crop):
        """([(캐릭터, 점수)] 높은 순, 캐릭터일 확률)
        캐릭터 점수 = 그 캐릭터 기준 사진 중 가장 비슷한 점수 / 캐릭터일 확률 = 사람·물건이 아닐 확률"""
        from PIL import Image

        vec = self.embed([Image.fromarray(bgr_crop[:, :, ::-1].copy())])
        sims = (self.refs @ vec.T).squeeze(1).tolist()
        per = {}
        for name, s in zip(self.names, sims):
            per.setdefault(name, []).append(s)
        # 캐릭터 점수 = 가장 비슷한 기준 사진 3장의 평균 (우연히 1장만 닮은 잡동사니가 통과하지 않게)
        best = {name: sum(v) / len(v) for name, v in ((n, sorted(s, reverse=True)[:self.TOP_K]) for n, s in per.items())}
        creature = float((100 * vec @ self.text.T).softmax(1)[0, :len(self.CREATURE)].sum())
        return sorted(best.items(), key=lambda x: -x[1]), creature


# ---------- 3. 영상 처리 ----------
def process(video, matcher, model, device, cfg):
    import cv2

    video = Path(video)
    stem = safe_name(video.stem)
    review_dir = Path(cfg["review_dir"]) / stem
    review_dir.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise ValueError(f"영상을 열 수 없어요: {video}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    step = max(1, math.ceil(cfg["interval"] * fps))
    last, frame_no, passed, review, other = {}, 0, 0, 0, 0
    counts = {}
    log(f"🎬 분석 시작: {video.name} ({total}프레임, {fps:.0f}fps)")
    csv_path = review_dir / "results.csv"
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["file", "frame", "time_sec", "yolo_class", "track_id", "confidence",
                    "character_prob", "best_char", "best_score", "second_char", "second_score", "result"])
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            cur = frame_no
            frame_no += 1
            result = model.track(frame, persist=True, tracker="bytetrack.yaml", conf=cfg["confidence"],
                                 device=device, verbose=False)[0]
            boxes = result.boxes
            if boxes is not None and boxes.id is not None:
                h, wdt = frame.shape[:2]
                for i, (xyxy, cls, conf, tid) in enumerate(zip(boxes.xyxy.tolist(), boxes.cls.int().tolist(),
                                                               boxes.conf.tolist(), boxes.id.int().tolist())):
                    if cur - last.get(tid, -step) < step:  # 같은 객체는 저장 간격마다 한 번
                        continue
                    x1, y1 = max(0, int(xyxy[0])), max(0, int(xyxy[1]))
                    x2, y2 = min(wdt, math.ceil(xyxy[2])), min(h, math.ceil(xyxy[3]))
                    if x2 - x1 < cfg["min_size"] or y2 - y1 < cfg["min_size"]:
                        continue
                    last[tid] = cur
                    crop = frame[y1:y2, x1:x2]
                    ranked, creature = matcher.rank(crop)
                    (c1, s1), (c2, s2) = ranked[0], (ranked[1] if len(ranked) > 1 else ("", -1.0))
                    ok_pass = (creature >= cfg["creature_min"] and s1 >= cfg["similarity"]
                               and s1 - s2 >= cfg["margin"])
                    name = f"{stem}_f{cur:07d}_id{tid:05d}_{i:02d}.jpg"
                    if c1 not in matcher.targets:  # 저장 대상이 아닌 캐릭터와 가장 닮음 → 저장 안 함
                        other += 1
                        w.writerow(["", cur, f"{cur / fps:.2f}", model.names[cls], tid, f"{conf:.3f}", f"{creature:.3f}",
                                    c1, f"{s1:.4f}", c2, f"{s2:.4f}", "other_char"])
                        continue
                    if ok_pass:
                        dest = Path(cfg["root"]) / c1 / stem / name
                        passed += 1
                        counts[c1] = counts.get(c1, 0) + 1
                    else:
                        dest = review_dir / name
                        review += 1
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    ok_enc, buf = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 95])
                    if ok_enc:
                        dest.write_bytes(buf.tobytes())  # 한글 경로 지원
                    w.writerow([str(dest), cur, f"{cur / fps:.2f}", model.names[cls], tid, f"{conf:.3f}", f"{creature:.3f}",
                                c1, f"{s1:.4f}", c2, f"{s2:.4f}", "pass" if ok_pass else "review"])
            if cur % max(step, int(fps)) == 0:
                f.flush()
                emit("progress", video=video.name, frame=frame_no, total=total, passed=passed, review=review,
                     review_folder=str(review_dir))
    cap.release()
    for c, v in counts.items():  # 결과가 저장된 폴더 알리기
        emit("result", label=f"🎬 {c} · {stem[:18]}", folder=str(Path(cfg["root"]) / c / stem), count=v)
    if review:
        emit("result", label=f"🎬 검사 · {stem[:18]}", folder=str(review_dir), count=review)
    summary = ", ".join(f"{k} {v}장" for k, v in sorted(counts.items(), key=lambda x: -x[1])) or "없음"
    log(f"✅ 완료: {video.name} · 통과 {passed}장 ({summary}) · 검사 폴더 {review}장"
        + (f" · 다른 캐릭터라 건너뜀 {other}장" if other else ""))
    return passed, review


DOWNLOAD_WORKERS = 3  # 유튜브 링크 동시 다운로드 개수


def main():
    import queue
    import threading
    from concurrent.futures import ThreadPoolExecutor

    cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    urls = cfg.get("urls", [])
    ready = queue.Queue()  # 분석할 영상 경로 (내 PC 영상 + 다운로드 끝난 영상), None = 끝
    for v in cfg.get("videos", []):
        ready.put(v)
    state = {"done": 0, "ok": 0}
    lock = threading.Lock()

    def fetch(item):
        n, url = item
        try:
            path = download(url, cfg["video_dir"], tag=f"[링크{n}] ")
            ready.put(path)
            ok = 1
        except Exception as e:  # 한 링크가 실패해도 나머지는 계속
            log(f"⚠️ [링크{n}] 다운로드 실패: {url} · {e}")
            ok = 0
        with lock:
            state["done"] += 1
            state["ok"] += ok
            if cfg.get("download_only"):
                emit("progress", video="download", frame=state["done"], total=len(urls), passed=0, review=0)

    # 유튜브 링크는 여러 개를 동시에 받고, 받는 동안 분석 준비·분석을 함께 진행
    pool = ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS)
    futures = [pool.submit(fetch, item) for item in enumerate(urls, 1)]
    if urls:
        log(f"⬇️ 유튜브 링크 {len(urls)}개 동시 다운로드 시작 (최대 {DOWNLOAD_WORKERS}개씩)")
    threading.Thread(target=lambda: ([f.result() for f in futures], pool.shutdown(), ready.put(None)),
                     daemon=True).start()

    if cfg.get("download_only"):
        while ready.get() is not None:
            pass
        emit("done", ok=state["ok"] > 0, msg=f"mp4 받기 완료 · {state['ok']}/{len(urls)}개 · {cfg['video_dir']}")
        return

    import torch
    from ultralytics import YOLO

    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    log(f"⚙️ 장치: {'그래픽카드 ' + torch.cuda.get_device_name(0) if device != 'cpu' else 'CPU (느릴 수 있어요)'}")
    log("⚙️ 사진 비교 모델 준비 중...")
    matcher = Matcher(cfg.get("ref_dir", ""), device, cfg["root"] if cfg.get("use_char_folders") else "",
                      ref_files=cfg.get("refs", []))
    # 큰 모델(yolo11s)이 있으면 그걸 사용 → 작거나 가려진 캐릭터를 더 잘 찾음
    local_model = next((HERE / n for n in ("yolo11s.pt", "yolo11n.pt") if (HERE / n).exists()), HERE / "yolo11n.pt")
    log(f"⚙️ 검출 모델: {local_model.name}")
    total_pass = total_review = count = 0
    while True:
        v = ready.get()
        if v is None:
            break
        count += 1
        model = YOLO(str(local_model))  # 영상마다 추적 ID 초기화
        try:
            p, r = process(v, matcher, model, device, cfg)
            total_pass += p
            total_review += r
        except Exception as e:
            log(f"⚠️ 처리 실패: {v} · {e}")
    if count == 0:
        emit("done", ok=False, msg="처리할 영상이 없어요. (다운로드 실패 기록을 확인하세요)")
        return
    emit("done", ok=True, msg=f"전체 완료 · 영상 {count}개 · 통과 {total_pass}장 · 검사 폴더 {total_review}장")


if __name__ == "__main__":
    main()
