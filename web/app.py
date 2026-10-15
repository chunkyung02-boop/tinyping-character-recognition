"""티니핑고 웹 서버

실행: python web/app.py
→ 브라우저가 자동으로 http://localhost:8765 를 엽니다.
"""
import io
import json
import re
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import torch
from PIL import Image
from torchvision import transforms
from transformers import AutoImageProcessor, AutoModelForImageClassification
from transformers.utils import logging as hf_logging

hf_logging.set_verbosity_error()

ROOT      = Path(__file__).resolve().parent
MODEL_DIR = ROOT.parent / "models" / "teeniping_siglip2"
DATA_DIR  = ROOT.parent / "data" / "raw" / "merged"
PORT      = 8765
THRESHOLD = 0.7
TOP_K     = 10
MAX_BYTES = 15 * 1024 * 1024
IMG_EXTS  = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


def strip_no(name):
    return re.sub(r"^\d+[\._]\s*", "", name)


def build_season_map():
    raw = ROOT.parent / "data" / "raw"
    smap = {}
    for sname in ["3기", "4기", "5기"]:
        sdir = raw / sname
        if not sdir.exists():
            continue
        snum = int(sname[0])
        for d in sdir.iterdir():
            if d.is_dir() and not d.name.startswith("_"):
                name = strip_no(d.name)
                if name not in smap:
                    smap[name] = snum
    return smap


SEASON_RAW = build_season_map()


def get_season(label):
    m = re.search(r"\((\d)기\)$", label)
    if m:
        return int(m.group(1))
    return SEASON_RAW.get(label, 0)


print(f"모델 불러오는 중... ({MODEL_DIR})")
device  = torch.device("cuda" if torch.cuda.is_available() else "cpu")
use_amp = device.type == "cuda"
model   = AutoModelForImageClassification.from_pretrained(MODEL_DIR).to(device).eval()
processor = AutoImageProcessor.from_pretrained(MODEL_DIR)
IMG_SIZE  = processor.size["height"]
labels    = [model.config.id2label[i] for i in range(model.config.num_labels)]

eval_tf = transforms.Compose([
    transforms.Resize((IMG_SIZE, IMG_SIZE)),
    transforms.ToTensor(),
    transforms.Normalize(processor.image_mean, processor.image_std),
])
gpu_lock = threading.Lock()

CHAR_FOLDERS = {}
if DATA_DIR.exists():
    for d in sorted(DATA_DIR.iterdir()):
        if d.is_dir() and not d.name.startswith("_"):
            CHAR_FOLDERS[strip_no(d.name)] = d

CHARACTERS = []
for i, name in enumerate(labels):
    folder = CHAR_FOLDERS.get(name)
    count = 0
    if folder:
        try:
            count = sum(1 for f in folder.iterdir() if f.suffix.lower() in IMG_EXTS)
        except OSError:
            pass
    CHARACTERS.append({"id": i, "name": name, "season": get_season(name), "imageCount": count})

_thumbs = {}


def get_thumb(name, size=256):
    if name in _thumbs:
        return _thumbs[name]
    folder = CHAR_FOLDERS.get(name)
    if not folder:
        return None
    try:
        imgs = sorted(f for f in folder.iterdir() if f.suffix.lower() in IMG_EXTS)
    except OSError:
        return None
    if not imgs:
        return None
    try:
        img = Image.open(imgs[len(imgs) // 2]).convert("RGB")
        img.thumbnail((size, size), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=80)
        _thumbs[name] = buf.getvalue()
        return _thumbs[name]
    except Exception:
        return None


def load_rgb(data):
    img = Image.open(io.BytesIO(data))
    if img.mode in ("P", "LA", "RGBA"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


def do_predict(data):
    x = eval_tf(load_rgb(data)).unsqueeze(0).to(device)
    with gpu_lock, torch.no_grad(), torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=use_amp):
        probs = model(pixel_values=x).logits.float().softmax(-1)[0].cpu()
    top = probs.topk(min(TOP_K, len(labels)))
    ranked = [{"name": labels[i], "prob": round(p, 4)} for p, i in zip(top.values.tolist(), top.indices.tolist())]
    return {"top": ranked, "known": ranked[0]["prob"] >= THRESHOLD, "threshold": THRESHOLD}


class Handler(BaseHTTPRequestHandler):
    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _bytes(self, data, ct, cache=3600):
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Content-Length", str(len(data)))
        if cache:
            self.send_header("Cache-Control", f"max-age={cache}")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = unquote(self.path.split("?")[0])
        if p in ("/", "/index.html"):
            self._bytes((ROOT / "index.html").read_bytes(), "text/html; charset=utf-8", 0)
        elif p == "/api/labels":
            self._json({"labels": labels, "threshold": THRESHOLD, "device": str(device), "count": len(labels)})
        elif p == "/api/characters":
            self._json(CHARACTERS)
        elif p.startswith("/api/thumb/"):
            name = p[len("/api/thumb/"):]
            data = get_thumb(name)
            if data:
                self._bytes(data, "image/jpeg")
            else:
                self.send_response(404)
                self.end_headers()
        else:
            static = ROOT / p.lstrip("/")
            if static.is_file() and static.resolve().is_relative_to(ROOT.resolve()):
                ct_map = {".webp": "image/webp", ".png": "image/png", ".jpg": "image/jpeg",
                          ".jpeg": "image/jpeg", ".svg": "image/svg+xml", ".css": "text/css",
                          ".js": "application/javascript", ".json": "application/json"}
                ct = ct_map.get(static.suffix.lower(), "application/octet-stream")
                self._bytes(static.read_bytes(), ct)
            else:
                self._json({"error": "not found"}, 404)

    def do_POST(self):
        if self.path != "/predict":
            return self._json({"error": "not found"}, 404)
        size = int(self.headers.get("Content-Length", 0))
        if not 0 < size <= MAX_BYTES:
            return self._json({"error": "이미지가 없거나 너무 큽니다 (최대 15MB)"}, 400)
        try:
            self._json(do_predict(self.rfile.read(size)))
        except Exception as e:
            self._json({"error": f"이미지를 읽을 수 없습니다: {e}"}, 400)

    def log_message(self, *_):
        pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = False


def open_server():
    for port in range(PORT, PORT + 20):
        try:
            return Server(("127.0.0.1", port), Handler)
        except OSError:
            print(f"   포트 {port} 사용 중 → 다음 시도")
    raise SystemExit(f"❌ {PORT}~{PORT + 19} 모두 사용 중")


if __name__ == "__main__":
    do_predict(Image.new("RGB", (IMG_SIZE, IMG_SIZE), "white")._repr_png_())
    srv = open_server()
    url = f"http://localhost:{srv.server_address[1]}"
    print(f"✅ 준비 완료 ({device}) — {len(labels)}종")
    print(f"👉 {url}")
    webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
