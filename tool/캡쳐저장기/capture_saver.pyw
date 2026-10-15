"""캡쳐 저장기: Win+Shift+S로 캡쳐 → 폴더 선택 → '폴더명_001.png'로 자동 저장"""
import ctypes
import ctypes.wintypes
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from tkinter import filedialog, messagebox

import numpy as np

import customtkinter as ctk

# 모니터마다 배율이 달라도 제목표시줄(최소화/닫기 버튼) 크기가 맞게 조정되도록 설정
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # Per-Monitor V2
except (AttributeError, OSError):
    pass
from PIL import Image, ImageGrab

# 영상 추출 기준값 묶음: (비슷함, 캐릭터 확률, 간격, 점수 차이, 최소 픽셀)
VIDEO_PRESETS = {"많이 수집": (0.80, 0.75, 0.5, 0.003, 96),
                 "보통": (0.88, 0.85, 1.0, 0.01, 128),
                 "엄격": (0.92, 0.90, 1.0, 0.02, 160)}
NAVER_KEY_DAYS = 90  # 네이버 API 키를 다시 묻지 않는 기간 (로그인처럼 유지)
REF_SCREEN_HEIGHT = 1200  # 배율 = 모니터 높이 / 1200 → 모든 모니터에서 화면 대비 같은 비율 (메인 1800px 화면 = 1.5배 기준)


class _MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", ctypes.wintypes.RECT),
                ("rcWork", ctypes.wintypes.RECT), ("dwFlags", ctypes.c_ulong)]


def monitor_info(hwnd=None, point=None):
    """창(또는 좌표)이 있는 모니터의 (전체 영역, 작업 영역) 사각형. 없으면 None"""
    user32 = ctypes.windll.user32
    if point is not None:
        mon = user32.MonitorFromPoint(ctypes.wintypes.POINT(*point), 0)  # 0 = 모니터 밖이면 NULL
    else:
        mon = user32.MonitorFromWindow(ctypes.wintypes.HWND(hwnd), 2)  # 2 = 가장 가까운 모니터
    if not mon:
        return None
    mi = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
    user32.GetMonitorInfoW(ctypes.c_void_p(mon), ctypes.byref(mi))
    return mi.rcMonitor, mi.rcWork


MONITOR_ZOOM = {}  # {모니터 키: 사용자가 Ctrl+휠 등으로 조절한 크기 배수} (config.json 에 저장)


def monitor_key_and_base(window):
    """(모니터 키, 기본 배율)
    기본 배율 = 모니터 높이 / 1200 (모든 모니터 같은 규칙 → 화면 높이 대비 크기가 같음)"""
    user32, shcore = ctypes.windll.user32, ctypes.windll.shcore
    hwnd = ctypes.wintypes.HWND(window.winfo_id())
    mon = user32.MonitorFromWindow(hwnd, 2)
    mi = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
    user32.GetMonitorInfoW(ctypes.c_void_p(mon), ctypes.byref(mi))
    dpi_x, dpi_y = ctypes.wintypes.UINT(), ctypes.wintypes.UINT()
    shcore.GetDpiForMonitor(ctypes.c_void_p(mon), 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
    w, h = mi.rcMonitor.right - mi.rcMonitor.left, mi.rcMonitor.bottom - mi.rcMonitor.top
    base = h / REF_SCREEN_HEIGHT
    return f"{w}x{h}@{dpi_x.value}", base


def _screen_ratio_scaling(cls, window):
    """CustomTkinter 배율 = 모니터별 기본 배율 × 사용자 조절값"""
    try:
        key, base = monitor_key_and_base(window)
        return max(0.6, min(3.5, base * MONITOR_ZOOM.get(key, 1.0)))
    except Exception:
        return 1.0


from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker  # noqa: E402

ScalingTracker.get_window_dpi_scaling = classmethod(_screen_ratio_scaling)

if getattr(sys, "frozen", False):  # exe로 실행: 사용자별 설정 폴더(%APPDATA%\캡쳐저장기) 사용
    HERE = os.path.join(os.environ["APPDATA"], "캡쳐저장기")
    os.makedirs(HERE, exist_ok=True)
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "config.json")
HASHES = os.path.join(HERE, "hashes.json")  # 내 폴더 이미지 지문 캐시
DRIVE_HASHES = os.path.join(HERE, "drive_hashes.json")  # 드라이브 폴더 이미지 지문 캐시
PUSHED = os.path.join(HERE, "pushed.json")  # 이미 푸시한 파일 기록 (파일 내용 기준)
IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")
DUP = "_중복"  # 비슷한 이미지가 모이는 폴더
# 비슷한 사진 기준: 12x12 흑백 축소 이미지의 상관계수로 비교 (1 - 상관계수 가 값 이하면 중복)
# 실제 영상 추출 사진으로 측정: 중복 사진 대부분 0.13 이하 / 다른 사진은 0.42 이상
DUP_LEVELS = {"엄격": 0.15, "보통": 0.30, "느슨": 0.40}
DUP_THR = [DUP_LEVELS["보통"]]  # 현재 기준 (설정에서 바꿈)
SIG_SIZE = 12

PINK = "#FF5FA2"
PINK_HOVER = "#E94A8E"
CARD = ("#FFFFFF", "#23232B")
BG = ("#F4F4F7", "#17171C")
SUB = ("#8A8A99", "#8A8A99")
CHIP = ("#ECECF1", "#2E2E38")
CHIP_HOVER = ("#DCDCE4", "#3A3A46")
FONT = "맑은 고딕"


def load_config():
    try:
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    return {"root": "", "recent": [], "theme": "dark", "topmost": True, "drive_root": "", "video_dir": "", "ref_dir": "", "review_dir": "",
            "similarity": 0.88, "creature_min": 0.85, "interval": 1.0, "use_char_folders": True, "refs": [],
            "naver_id": "", "naver_secret": "", "naver_saved_at": 0, "search_queries": [], "search_count": 100,
            "search_filter": True, "video_preset": "보통", "margin": 0.01, "min_size": 128, "confidence": 0.25, **cfg}


def naver_check(cid, secret):
    """네이버 검색 API 키가 맞는지 한 번 검색해 확인 -> (정상 여부, 안내 문구)
    새 방식(NAVER API HUB)과 예전 방식(developers.naver.com) 둘 다 시도"""
    import urllib.error
    import urllib.request

    apis = (("NAVER API HUB", "https://naverapihub.apigw.ntruss.com/search/v1/image",
             {"X-NCP-APIGW-API-KEY-ID": cid, "X-NCP-APIGW-API-KEY": secret}),
            ("developers.naver.com", "https://openapi.naver.com/v1/search/image",
             {"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": secret}))
    fails = []
    for name, base, headers in apis:
        try:
            req = urllib.request.Request(base + "?query=%ED%8B%B0%EB%8B%88%ED%95%91&display=1", headers=headers)
            with urllib.request.urlopen(req, timeout=10) as res:
                n = json.load(res).get("total", 0)
            return True, f"키가 정상이에요. ({name} 방식 · 검색 결과 {n:,}건 확인)"
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                body = json.loads(e.read().decode("utf-8", "replace"))
                detail = f" ({body.get('errorCode', '')}{body.get('error', {}).get('errorCode', '') if isinstance(body.get('error'), dict) else ''} "\
                         f"{body.get('errorMessage', '') or (body.get('error', {}).get('message', '') if isinstance(body.get('error'), dict) else '')})"
            except (ValueError, OSError):
                pass
            fails.append(f"· {name}: HTTP {e.code}{detail.rstrip()}")
            if e.code == 429:
                return False, "오늘 사용량을 다 썼어요. 내일 다시 시도하세요."
        except Exception as e:  # noqa: BLE001
            return False, f"네이버에 연결하지 못했어요: {e}"
    return False, ("키로 검색이 되지 않았어요.\n\n" + "\n".join(fails) +
                   "\n\n확인할 것\n"
                   "· 콘솔 > NAVER API HUB > Application > 인증 정보의\n"
                   "  Client ID / Client Secret 인지 확인하세요.\n"
                   "· 그 Application에 '검색 > 이미지' API가 들어 있어야 해요.\n"
                   "· ID와 Secret이 서로 바뀌지 않았는지, 앞뒤 공백이 없는지 확인하세요.")


def save_config(cfg):
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def numbered(folder):
    """폴더 안 '캐릭터_숫자.확장자' 파일 -> {파일명: 번호} (폴더 이름 앞의 번호는 빼고 비교)"""
    name = strip_prefix(os.path.basename(folder))
    pattern = re.compile(rf"^{re.escape(name)}_(\d+)\.\w+$", re.IGNORECASE)
    return {f: int(m.group(1)) for f in os.listdir(folder) if (m := pattern.match(f))}


def next_filename(folder):
    name = strip_prefix(os.path.basename(folder))
    return os.path.join(folder, f"{name}_{max(numbered(folder).values(), default=0) + 1:03d}.png")


def rename_folder(folder):
    """이미지 파일을 '캐릭터_001' 순서로 정리. 기존 번호 파일 먼저, 나머지는 만든 시간 순."""
    name = strip_prefix(os.path.basename(folder))
    nums = numbered(folder)
    files = [f for f in os.listdir(folder) if f.lower().endswith(IMG_EXT)]
    files.sort(key=lambda f: (f not in nums, nums.get(f, 0), os.path.getmtime(os.path.join(folder, f))))
    # 1단계: 임시 이름으로 (이름 충돌 방지)
    temps = []
    for i, f in enumerate(files):
        tmp = f"__tmp_rename_{i}__{os.path.splitext(f)[1].lower()}"
        os.rename(os.path.join(folder, f), os.path.join(folder, tmp))
        temps.append(tmp)
    # 2단계: 최종 이름으로
    for i, tmp in enumerate(temps, 1):
        os.rename(os.path.join(folder, tmp), os.path.join(folder, f"{name}_{i:03d}{os.path.splitext(tmp)[1]}"))
    return len(files)


# ---------- 비슷한 이미지 찾기 ----------
def image_sig(img):
    """사진 지문: 12x12 흑백으로 줄인 뒤 밝기 패턴만 남김 (크기·밝기 차이에 강함)"""
    a = np.asarray(img.convert("L").resize((SIG_SIZE, SIG_SIZE), Image.LANCZOS), dtype=np.float32).flatten()
    a -= a.mean()
    a /= float(np.linalg.norm(a)) + 1e-6
    return [round(float(x), 4) for x in a]


class SigIndex:
    """지문 모음. find() 로 같은 캐릭터 폴더 안에서 기준 이내의 가장 비슷한 사진 경로를 찾음"""

    def __init__(self):
        self.rows, self.paths, self.groups, self._mat = [], [], [], None

    def add(self, sig, path="", group=None):
        self.rows.append(sig)
        self.paths.append(path)
        self.groups.append(group if group is not None else group_of(path))
        self._mat = None

    def find(self, sig, group=None):
        """group(캐릭터 이름)이 있으면 그 캐릭터 폴더 사진끼리만 비교"""
        if not self.rows:
            return None
        if self._mat is None:
            self._mat = np.asarray(self.rows, dtype=np.float32)
        sims = self._mat @ np.asarray(sig, dtype=np.float32)
        if group is not None:
            sims = np.where(np.asarray(self.groups) == group, sims, -2.0)
        i = int(sims.argmax())
        return self.paths[i] or "?" if 1 - float(sims[i]) <= DUP_THR[0] else None


def group_of(path):
    """사진이 속한 캐릭터: 폴더 이름에서 앞 숫자 제거 ('0.1하츄핑/하츄핑_001.png' -> '하츄핑')"""
    return strip_prefix(os.path.basename(os.path.dirname(path))) if path else ""


def valid_sig(sig):
    return isinstance(sig, list) and len(sig) == SIG_SIZE * SIG_SIZE


def list_images(root):
    """기준 폴더 안 캐릭터 폴더들의 이미지 경로 ('_'로 시작하는 폴더 제외)"""
    out = []
    for d in os.listdir(root):
        p = os.path.join(root, d)
        if os.path.isdir(p) and not d.startswith(("_", ".")):
            out += [os.path.join(p, f) for f in os.listdir(p) if f.lower().endswith(IMG_EXT)]
    return out


WORKERS = 8  # 동시에 처리할 파일 수 (드라이브 읽기·복사는 대기 시간이 길어서 동시에 할수록 빠름)


def no_progress(text, done=None, total=None):
    pass


def parallel_map(fn, items, progress=no_progress, label=""):
    """items 를 여러 개 동시에 처리. 결과는 입력 순서대로. 진행률을 progress 로 알림"""
    items = list(items)
    results = [None] * len(items)
    if not items:
        return results
    done, last = 0, 0.0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futures = {ex.submit(fn, it): i for i, it in enumerate(items)}
        for fut in as_completed(futures):
            try:
                results[futures[fut]] = fut.result()
            except OSError:
                results[futures[fut]] = None
            done += 1
            if time.time() - last > 0.1 or done == len(items):
                last = time.time()
                progress(label, done, len(items))
    return results


def cached_sigs(paths, cache_file, progress=no_progress, label="🔎 이미지 확인 중"):
    """사진들의 지문 (바뀐 파일만 새로 계산, 동시 처리, 캐시에 저장) -> {경로: [수정시간, 지문]}"""
    try:
        with open(cache_file, encoding="utf-8") as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    result, todo = {}, []
    for p in paths:
        try:
            mt = os.path.getmtime(p)
        except OSError:
            continue
        if p in cache and cache[p][0] == mt and valid_sig(cache[p][1]):
            result[p] = cache[p]
        else:
            todo.append((p, mt))
    for (p, mt), h in zip(todo, parallel_map(lambda x: image_hash(x[0]), todo, progress, label)):
        if h is not None:
            result[p] = cache[p] = [mt, h]
    if todo:
        with open(cache_file + ".tmp", "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False)
        os.replace(cache_file + ".tmp", cache_file)
    return result


def scan_hashes(root, cache_file=HASHES, progress=no_progress, label="🔎 이미지 확인 중"):
    """캐릭터 폴더(하위 폴더 제외) 모든 사진의 지문"""
    return cached_sigs(list_images(root), cache_file, progress, label)


def index_of(sigs):
    """{경로: [수정시간, 지문]} -> 먼저 저장된 순서의 SigIndex"""
    idx = SigIndex()
    for p, (mt, h) in sorted(sigs.items(), key=lambda x: x[1][0]):
        idx.add(h, p)
    return idx


def unique_path(path):
    base, ext = os.path.splitext(path)
    i = 1
    while os.path.exists(path):
        path = f"{base}({i}){ext}"
        i += 1
    return path


def dedupe_folders(root, folders, include_sub, progress):
    """선택한 캐릭터 폴더(+하위 폴더)에서 먼저 저장된 사진은 남기고, 비슷한 사진을 _중복/폴더/ 로 이동
    같은 캐릭터 폴더 안의 사진끼리만 비교 -> [(옮겨진 경로, 남긴 비슷한 사진 경로)]"""
    paths, char_of = [], {}
    for d in folders:
        top = os.path.join(root, d)
        for dp, dns, fs in os.walk(top):
            dns[:] = [x for x in dns if include_sub and not x.startswith(("_", "."))]
            for f in fs:
                if f.lower().endswith(IMG_EXT):
                    paths.append(os.path.join(dp, f))
                    char_of[paths[-1]] = d
    sigs = cached_sigs(paths, HASHES, progress, "🔎 사진 분석 중")
    kept, records = SigIndex(), []
    ordered = sorted(sigs.items(), key=lambda x: x[1][0])
    for i, (p, (mt, h)) in enumerate(ordered, 1):
        similar = kept.find(h, char_of[p])
        if similar:
            rel = os.path.relpath(os.path.dirname(p), root)
            dest_dir = os.path.join(root, DUP, rel)
            os.makedirs(dest_dir, exist_ok=True)
            dest = unique_path(os.path.join(dest_dir, os.path.basename(p)))
            os.rename(p, dest)
            records.append((dest, similar))
        else:
            kept.add(h, p, char_of[p])
        if i % 50 == 0 or i == len(ordered):
            progress("🧹 중복 비교 중", i, len(ordered))
    return records


def make_thumb(path, size=72):
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((size, size))
            return im
    except OSError:
        return None


# ---------- 드라이브 푸시 ----------
def strip_prefix(name):
    """'0.1하츄핑' -> '하츄핑' (앞쪽 숫자·점·공백 제거)"""
    return re.sub(r"^[\d.\s_\-]+", "", name) or name


def file_md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_pushed():
    try:
        with open(PUSHED, encoding="utf-8") as f:
            return set(json.load(f))
    except (OSError, ValueError):
        return set()


def images_by_time(folder):
    return sorted((os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(IMG_EXT)),
                  key=os.path.getmtime)


def image_hash(path):
    try:
        with Image.open(path) as img:
            return image_sig(img)
    except OSError:
        return None


def drive_dirs(drive_root):
    """{'하츄핑': '0.1하츄핑'} 형태로 드라이브 캐릭터 폴더 짝 목록"""
    return {strip_prefix(d): d for d in os.listdir(drive_root)
            if os.path.isdir(os.path.join(drive_root, d)) and not d.startswith(("_", "."))}


def drive_known(drive_root, progress):
    progress("☁️ 드라이브 이미지 확인 중... (처음엔 오래 걸려요)")
    return index_of(scan_hashes(drive_root, DRIVE_HASHES, progress, "☁️ [1/2] 드라이브 이미지 확인 중"))


def plan_files(files, known, pushed, progress):
    """files=[(경로, base, target)] -> 계획 목록. 파일 읽기는 동시에, 중복 판단은 저장 순서대로"""
    def analyze(item):
        return file_md5(item[0]), image_hash(item[0])

    plan = []
    for (src, base, target), res in zip(files, parallel_map(analyze, files, progress, "🔎 [2/2] 내 이미지 비교 중")):
        if not res or res[1] is None:
            continue
        md5, h = res
        if md5 in pushed:  # 예전에 이미 올린 파일
            continue
        similar = known.find(h, base)  # 같은 캐릭터의 드라이브 폴더와만 비교
        if similar is None:
            known.add(h, src, base)
        pushed.add(md5)  # 같은 내용 파일이 두 번 계획되지 않도록
        plan.append((src, base, target, similar is not None, md5, similar))
    return plan


def plan_push(local_root, drive_root, progress, only=None):
    """캐릭터 폴더(only 가 있으면 그 폴더들만) -> (계획 목록, 드라이브에 짝이 없는 내 폴더)"""
    dirs = drive_dirs(drive_root)
    known, pushed = drive_known(drive_root, progress), load_pushed()
    files, missing = [], []
    for d in sorted(os.listdir(local_root)):
        src_dir = os.path.join(local_root, d)
        if not os.path.isdir(src_dir) or d.startswith(("_", ".")) or (only is not None and d not in only):
            continue
        target = dirs.get(strip_prefix(d))
        if not target:
            if images_by_time(src_dir):
                missing.append(d)
            continue
        files += [(src, strip_prefix(d), target) for src in images_by_time(src_dir)]
    return plan_files(files, known, pushed, progress), missing


class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("wFunc", ctypes.c_uint), ("pFrom", ctypes.c_wchar_p),
                ("pTo", ctypes.c_wchar_p), ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", ctypes.c_int),
                ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", ctypes.c_wchar_p)]


def to_trash(paths):
    """윈도우 휴지통으로 보내기 (여러 개 한 번에, 휴지통에서 복원 가능)"""
    paths = [paths] if isinstance(paths, str) else list(paths)
    if not paths:
        return
    FO_DELETE, FOF_SILENT, FOF_NOCONFIRMATION, FOF_ALLOWUNDO, FOF_NOERRORUI = 3, 0x4, 0x10, 0x40, 0x400
    op = _SHFILEOPSTRUCTW(wFunc=FO_DELETE, pFrom="\0".join(os.path.abspath(x) for x in paths) + "\0\0",
                          fFlags=FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI)
    if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) != 0 or op.fAnyOperationsAborted:
        raise OSError(f"휴지통으로 보내지 못했어요 ({len(paths)}개)")


def copy_index(idx):
    new = SigIndex()
    new.rows, new.paths, new.groups = list(idx.rows), list(idx.paths), list(idx.groups)
    return new


def clean_subs(local_root, pairs, drive_root, progress):
    """정제전 폴더 여러 개를 차례로 정리 (드라이브 확인은 한 번만) -> (옮긴 수, 휴지통 수, 기록, 정리한 폴더 수)"""
    drive_index = drive_known(drive_root, progress) if drive_root and os.path.isdir(drive_root) else SigIndex()
    added = trashed = 0
    records = []
    for i, (char, sub) in enumerate(pairs, 1):
        progress(f"🗂️ [{i}/{len(pairs)}] {char}/{sub[:20]} 정리 시작")
        a, t, r = clean_sub(local_root, char, sub, drive_root, progress, drive_index)
        added, trashed = added + a, trashed + t
        records += r
    return added, trashed, records, len(pairs)


def auto_pipeline(local_root, chars, steps, drive_root, progress):
    """선택한 캐릭터를 한 번에 처리: 정제전 정리 → 중복정리 → 드라이브 푸시
    -> (요약 문구들, 내역 항목들)"""
    lines, items, results = [], [], []
    if "sub" in steps:
        pairs = []
        for char in chars:
            cdir = os.path.join(local_root, char)
            pairs += [(char, s) for s in sorted(os.listdir(cdir))
                      if os.path.isdir(os.path.join(cdir, s)) and not s.startswith(("_", "."))
                      and any(f.lower().endswith(IMG_EXT) for f in os.listdir(os.path.join(cdir, s)))]
        if pairs:
            progress(f"🗂️ [1/3] 정제전 폴더 {len(pairs)}개 정리 중")
            added, trashed, recs, _ = clean_subs(local_root, pairs, drive_root, progress)
            lines.append(f"정제전 {len(pairs)}개 → 캐릭터 폴더 {added}장 · 휴지통 {trashed}장")
            items += [(t, f"🗑️ {n} (휴지통)\n≈ {k}", k) for t, n, k in recs]
            results += [(f"🗂️ {c}", os.path.join(local_root, c), None) for c in dict.fromkeys(c for c, _ in pairs)]
        else:
            lines.append("정제전 폴더 없음")
    if "dup" in steps:
        progress("🧹 [2/3] 중복정리 중")
        recs = dedupe_folders(local_root, chars, False, progress)
        lines.append(f"중복정리 → {len(recs)}장 '{DUP}' 폴더로")
        items += [(d, f"{os.path.basename(d)}\n← 비슷한 원본: {os.path.basename(k)}", k) for d, k in recs]
    if "push" in steps and drive_root:
        progress("☁️ [3/3] 드라이브 푸시 준비 중")
        plan, missing = plan_push(local_root, drive_root, progress, set(chars))
        new, dup, per_folder = run_push(plan, drive_root, progress)
        lines.append(f"푸시 → 새 이미지 {new}장 · 중복 {dup}장 건너뜀"
                     + (f" · 드라이브에 폴더 없음: {', '.join(missing[:5])}" if missing else ""))
        items += [(None, f"{k}: {len(v)}장\n" + ", ".join(v[:20]), None) for k, v in sorted(per_folder.items())]
        results += [(f"☁️ {k}", os.path.join(drive_root, k), len(v)) for k, v in per_folder.items()]
    return lines, items, results


def move_subs(local_root, pairs, progress):
    """중복 검사 없이 정제전 폴더 사진을 캐릭터 폴더로 그대로 이동
    -> (옮긴 수, 0, 기록, 폴더 수)"""
    moved, records = 0, []
    for i, (char, sub) in enumerate(pairs, 1):
        char_dir = os.path.join(local_root, char)
        sub_dir = os.path.join(char_dir, sub)
        files = images_by_time(sub_dir)
        n = max(numbered(char_dir).values(), default=0)
        for j, src in enumerate(files, 1):
            n += 1
            dest = unique_path(os.path.join(char_dir, f"{strip_prefix(char)}_{n:03d}{os.path.splitext(src)[1].lower()}"))
            os.rename(src, dest)
            records.append((dest, f"{os.path.basename(src)} → {os.path.basename(dest)}", None))
            moved += 1
            if j % 20 == 0 or j == len(files):
                progress(f"📦 [{i}/{len(pairs)}] {char} 이동 중", j, len(files))
        try:  # 비었으면 폴더 정리
            os.rmdir(sub_dir)
        except OSError:
            pass
    return moved, 0, records, len(pairs)


def clean_sub(local_root, char, sub, drive_root, progress, drive_index=None):
    """정제전 하위 폴더 정리.
    드라이브·캐릭터 폴더·폴더 안에서 비슷한 사진 -> 휴지통
    나머지 -> 캐릭터 폴더로 이동 ('캐릭터_번호' 이름)"""
    if drive_index is not None:
        known = copy_index(drive_index)
    else:
        known = drive_known(drive_root, progress) if drive_root and os.path.isdir(drive_root) else SigIndex()
    char_dir = os.path.join(local_root, char)
    for p, (mt, h) in sorted(cached_sigs(images_by_time(char_dir), HASHES, progress, "🔎 캐릭터 폴더 확인 중").items(),
                             key=lambda x: x[1][0]):
        known.add(h, p, strip_prefix(char))
    sub_dir = os.path.join(local_root, char, sub)
    files = images_by_time(sub_dir)
    hashes = parallel_map(image_hash, files, progress, "🔎 정제전 사진 분석 중")
    trash, records, n = [], [], max(numbered(char_dir).values(), default=0)
    added = 0
    for i, (src, h) in enumerate(zip(files, hashes), 1):
        if h is None:
            continue
        similar = known.find(h, strip_prefix(char))  # 같은 캐릭터 폴더(내 PC·드라이브)와만 비교
        if similar:
            trash.append(src)
            records.append((make_thumb(src), os.path.basename(src), similar))  # 휴지통 가기 전에 미리보기 저장
        else:
            n += 1
            ext = os.path.splitext(src)[1].lower()
            dest = unique_path(os.path.join(char_dir, f"{strip_prefix(char)}_{n:03d}{ext}"))
            os.rename(src, dest)
            known.add(h, dest, strip_prefix(char))
            added += 1
        if i % 20 == 0 or i == len(files):
            progress("🧹 정리 중", i, len(files))
    progress("🗑️ 중복 사진 휴지통으로 보내는 중")
    to_trash(trash)
    return added, len(trash), records


def run_push(plan, drive_root, progress):
    """계획대로 복사. 새 이미지만 드라이브 폴더로 올리고, 중복은 올리지 않고 건너뜀"""
    pushed = load_pushed()
    dup = 0
    counters, jobs = {}, []  # 폴더별 다음 번호 (폴더 목록은 한 번만 읽음)
    for src, base, target, is_dup, md5, *_ in plan:
        if is_dup:  # 중복은 올리지 않고 '확인 완료'로만 기록 → 다음 푸시 때 다시 묻지 않음
            pushed.add(md5)
            dup += 1
            continue
        dest_dir = os.path.join(drive_root, target)
        key = (dest_dir, base)
        if key not in counters:
            os.makedirs(dest_dir, exist_ok=True)
            pattern = re.compile(rf"^{re.escape(base)}_(\d+)\.\w+$", re.IGNORECASE)
            counters[key] = max((int(m.group(1)) for f in os.listdir(dest_dir) if (m := pattern.match(f))),
                                default=0)
        counters[key] += 1
        ext = os.path.splitext(src)[1].lower()
        dest = unique_path(os.path.join(dest_dir, f"{base}_{counters[key]:03d}{ext}"))
        jobs.append((src, dest, is_dup, md5))

    lock = threading.Lock()

    def save_pushed():
        with open(PUSHED + ".tmp", "w", encoding="utf-8") as f:
            json.dump(sorted(pushed), f)
        os.replace(PUSHED + ".tmp", PUSHED)  # 저장 도중 꺼져도 기록 파일이 깨지지 않게

    def copy(job):
        shutil.copyfile(job[0], job[1])  # 수정 날짜 = 푸시한 시각 (드라이브에서 새 파일로 보이게)
        with lock:  # 복사 끝난 파일은 바로 기록 → 중간에 창을 닫아도 다음에 다시 올리지 않음
            pushed.add(job[3])
            if len(pushed) % 10 == 0:
                save_pushed()
        return job

    new, per_folder = 0, {}
    try:
        for job in parallel_map(copy, jobs, progress, "☁️ 푸시 중"):
            if job:
                new += 1
                folder = os.path.basename(os.path.dirname(job[1]))
                per_folder.setdefault(folder, []).append(os.path.basename(job[1]))
    finally:
        with lock:
            save_pushed()
    if per_folder:  # 무엇을 올렸는지 기록 파일로 남김
        log_dir = os.path.join(HERE, "push_logs")
        os.makedirs(log_dir, exist_ok=True)
        with open(os.path.join(log_dir, f"푸시기록_{time.strftime('%Y%m%d_%H%M%S')}.txt"), "w", encoding="utf-8") as f:
            f.write(f"드라이브: {drive_root}\n새 이미지 {new}장 · 중복 {dup}장 건너뜀\n\n")
            for folder, names in sorted(per_folder.items()):
                f.write(f"[{folder}] {len(names)}장\n  " + "\n  ".join(sorted(names)) + "\n")
    return new, dup, per_folder


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.image = None
        self.pinned = None  # 자동 저장 폴더
        self.selected = None
        self.last_hash = None
        self.folder_btns = {}
        self.folder_rows = {}
        self.hashes = None  # 백그라운드에서 계산된 지문
        self.sig_index = SigIndex()  # 캡쳐 저장 시 중복 확인용
        self.history = []  # 작업 내역 (상태 줄 클릭 시 표시)
        DUP_THR[0] = DUP_LEVELS.get(self.cfg.get("dup_level", "보통"), DUP_LEVELS["보통"])
        self.bg_results = queue.Queue()  # 백그라운드 작업 결과 (poll 루프에서 확인)
        self.progress = None  # 백그라운드 진행 상황 문구
        self.busy = False  # 푸시/중복정리 진행 중
        self.clip_seq = ctypes.windll.user32.GetClipboardSequenceNumber()
        if self.cfg.get("scale_version", 1) < 2:  # 크기 규칙 변경 → 모니터별 조절값·창 크기 기본값으로
            for key in ("zoom", "main_geom", "video_geom"):
                self.cfg.pop(key, None)
            self.cfg["scale_version"] = 2
            save_config(self.cfg)
        MONITOR_ZOOM.update(self.cfg.get("zoom", {}))
        self.drive_counts = {}  # {'하츄핑': 182} 드라이브 캐릭터 폴더 사진 수
        self.drive_total = None

        ctk.set_appearance_mode(self.cfg["theme"])
        root.title("캡쳐 저장기")
        icon = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.ico")
        if os.path.exists(icon):
            root.iconbitmap(icon)
        root.geometry(self.saved_geometry("main_geom", "330x620"))
        root.minsize(300, 360)
        root.configure(fg_color=BG)
        root.attributes("-topmost", self.cfg["topmost"])
        f = lambda size, w="normal": ctk.CTkFont(FONT, size, w)
        chip = dict(fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"))

        # 상태 표시줄은 항상 아래에 고정, 나머지는 전체가 한 번에 스크롤
        self.status = ctk.CTkLabel(root, text="클릭: 선택 · 더블클릭: 저장", anchor="w", font=f(11),
                                   text_color=SUB)
        self.status.pack(side="bottom", fill="x", padx=14, pady=(0, 6))
        self.status.configure(cursor="hand2")
        self.status_dir = None  # 값이 있으면 상태 줄 클릭 시 내역 대신 이 폴더를 엶
        self.status.bind("<Button-1>", lambda e: self.status_clicked())
        self.bar_row = ctk.CTkFrame(root, fg_color="transparent")
        self.bar = ctk.CTkProgressBar(self.bar_row, height=10, corner_radius=5, progress_color=PINK)
        self.bar.pack(side="left", fill="x", expand=True)
        self.bar_pct = ctk.CTkLabel(self.bar_row, text="", width=40, anchor="e", font=f(11, "bold"))
        self.bar_pct.pack(side="right", padx=(6, 0))
        page = ctk.CTkScrollableFrame(root, fg_color="transparent", corner_radius=0)
        page.pack(fill="both", expand=True, padx=(4, 0))

        # ---- 헤더 ----
        head = ctk.CTkFrame(page, fg_color="transparent")
        head.pack(fill="x", padx=8, pady=(8, 0))
        ctk.CTkLabel(head, text="캡쳐 저장기", font=f(17, "bold")).pack(side="left")
        self.theme_btn = ctk.CTkButton(head, width=30, height=26, corner_radius=13, command=self.toggle_theme,
                                       **chip)
        self.theme_btn.pack(side="right")
        self.update_theme_btn()
        self.top_btn = ctk.CTkButton(head, width=0, height=26, corner_radius=13, font=f(11),
                                     command=self.toggle_topmost, **chip)
        self.top_btn.pack(side="right", padx=(0, 5))
        ctk.CTkButton(head, text="↻", width=30, height=26, corner_radius=13, command=self.restart,
                      **chip).pack(side="right", padx=(0, 5))
        ctk.CTkButton(head, text="📂 결과", width=0, height=26, corner_radius=13, font=f(11),
                      command=self.open_results_window, **chip).pack(side="right", padx=(0, 5))
        self.update_top_btn()
        self.root_label = ctk.CTkLabel(page, anchor="w", font=f(10), text_color=SUB)
        self.root_label.pack(fill="x", padx=10)
        tools = ctk.CTkFrame(page, fg_color="transparent")
        tools.pack(fill="x", padx=8, pady=(2, 0))
        for i, (text, cmd) in enumerate((("✏️ 이름정리", self.rename_files), ("🧹 중복정리", self.clean_duplicates),
                                         ("내 폴더", self.choose_root))):
            tools.grid_columnconfigure(i, weight=1, uniform="t")
            ctk.CTkButton(tools, text=text, width=0, height=26, corner_radius=13, font=f(11), command=cmd,
                          **chip).grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 4, 0))
        ctk.CTkButton(tools, text="☁️ 푸시", width=0, height=26, corner_radius=13, font=f(11, "bold"),
                      fg_color=("#4C8DF6", "#3B6FD8"), hover_color=("#3B7AE0", "#2F5DBA"),
                      command=self.push_to_drive).grid(row=1, column=0, sticky="ew", pady=(4, 0))
        ctk.CTkButton(tools, text="🗂️ 정제전", width=0, height=26, corner_radius=13, font=f(11),
                      command=self.open_sub_window, **chip).grid(row=1, column=1, sticky="ew", padx=(4, 0),
                                                                 pady=(4, 0))
        ctk.CTkButton(tools, text="드라이브 폴더", width=0, height=26, corner_radius=13, font=f(11),
                      command=self.choose_drive_root, **chip).grid(row=1, column=2, sticky="ew", padx=(4, 0),
                                                                   pady=(4, 0))
        ctk.CTkButton(tools, text="🎬 영상에서 캐릭터 추출", width=0, height=28, corner_radius=14, font=f(11, "bold"),
                      fg_color=("#8B5CF6", "#7C3AED"), hover_color=("#7C4DE6", "#6D28D9"),
                      command=self.open_video_window).grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        ctk.CTkButton(tools, text="⚡ 한 번에 처리 (정제전 → 중복정리 → 푸시)", width=0, height=28, corner_radius=14,
                      font=f(11, "bold"), fg_color=("#F5A524", "#C9821A"), hover_color=("#E0951F", "#A96C12"),
                      command=self.open_auto_window).grid(row=4, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        ctk.CTkButton(tools, text="🔍 검색으로 사진 모으기", width=0, height=28, corner_radius=14, font=f(11, "bold"),
                      fg_color=("#2FBF71", "#249B5B"), hover_color=("#28A863", "#1E8049"),
                      command=self.open_search_window).grid(row=3, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        self.drive_label = ctk.CTkLabel(page, anchor="w", font=f(10), text_color=SUB)
        self.drive_label.pack(fill="x", padx=10)

        # ---- 미리보기 카드 ----
        card = ctk.CTkFrame(page, fg_color=CARD, corner_radius=14)
        card.pack(fill="x", padx=8, pady=(8, 0))
        self.preview = ctk.CTkLabel(card, text="🖼️ 캡쳐하면 미리보기가 떠요", height=110,
                                    font=f(11), text_color=SUB)
        self.preview.pack(fill="x", padx=8, pady=(8, 4))
        self.clear_btn = ctk.CTkButton(card, text="✕", width=26, height=26, corner_radius=13, font=f(12, "bold"),
                                       fg_color=CHIP, hover_color="#FF5C5C", text_color=("#333", "#EEE"),
                                       command=self.clear_image)

        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=(0, 8))
        self.pin_var = ctk.BooleanVar(value=False)
        self.pin_switch = ctk.CTkSwitch(row, text="자동 저장", variable=self.pin_var, font=f(12, "bold"),
                                        switch_width=34, switch_height=18, progress_color=PINK,
                                        command=self.toggle_pin)
        self.pin_switch.pack(side="left")
        ctk.CTkButton(row, text="📷 캡쳐", width=84, height=30, corner_radius=15, font=f(12, "bold"),
                      fg_color=PINK, hover_color=PINK_HOVER, command=self.start_capture).pack(side="right")

        # ---- 최근 폴더 ----
        ctk.CTkLabel(page, text="최근 폴더", anchor="w", font=f(11, "bold"), text_color=SUB).pack(
            fill="x", padx=10, pady=(8, 0))
        self.recent_frame = ctk.CTkFrame(page, fg_color="transparent")
        self.recent_frame.pack(fill="x", padx=8)

        # ---- 검색 ----
        search = ctk.CTkFrame(page, fg_color="transparent")
        search.pack(fill="x", padx=8, pady=(8, 4))
        self.entry = ctk.CTkEntry(search, placeholder_text="🔍 폴더 검색", height=30, corner_radius=15,
                                  border_width=0, fg_color=CARD, font=f(12))
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<KeyRelease>", lambda e: self.filter_list())
        self.entry.bind("<Return>", lambda e: self.save_selected())
        ctk.CTkButton(search, text="＋ 새 폴더", width=70, height=30, corner_radius=15, font=f(11, "bold"),
                      command=self.new_folder, **chip).pack(side="right", padx=(4, 0))

        # ---- 폴더 목록 (페이지와 함께 스크롤) ----
        self.list_frame = ctk.CTkFrame(page, fg_color=CARD, corner_radius=14)
        self.list_frame.pack(fill="x", padx=8, pady=(0, 8))

        self.font = f
        if not self.cfg["root"] or not os.path.isdir(self.cfg["root"]):
            root.after(300, self.choose_root)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.update_drive_label()
        self.refresh_all()
        self.start_scan()
        self.start_drive_counter()
        self.bind_zoom_keys()
        self.poll_clipboard()

    # ---------- 백그라운드 작업 (화면 멈춤 방지) ----------
    def run_bg(self, job):
        def worker():
            try:
                self.bg_results.put(job())
            except Exception as e:  # 어떤 오류든 화면에 알리고 '작업 중' 상태를 풀어줌
                self.bg_results.put(("error", f"{type(e).__name__}: {e}"))
        threading.Thread(target=worker, daemon=True).start()

    def start_scan(self):
        root = self.cfg["root"]
        if os.path.isdir(root):
            self.hashes = None
            self.run_bg(lambda: ("scan", scan_hashes(root)))

    def clean_duplicates(self):
        """중복정리 창: 폴더 선택 + 하위 폴더 포함 + 기준 선택"""
        root = self.cfg["root"]
        if not os.path.isdir(root) or self.busy:
            return
        if getattr(self, "dup_win", None) and self.dup_win.winfo_exists():
            self.dup_win.destroy()
        win = self.dup_win = ctk.CTkToplevel(self.root)
        win.title("중복 정리")
        win.geometry(self.fit_window(self.root, 380, 640) + f"+{self.root.winfo_x() + 40}+{self.root.winfo_y()}")
        win.configure(fg_color=BG)
        win.attributes("-topmost", True)
        f = self.font
        ctk.CTkLabel(win, text="중복 정리", font=f(15, "bold")).pack(anchor="w", padx=14, pady=(10, 0))
        ctk.CTkLabel(win, text=f"선택한 폴더에서 먼저 저장된 사진은 남기고, 비슷한 사진은 '{DUP}' 폴더로 옮겨요. (삭제 없음)",
                     font=f(10), text_color=SUB, wraplength=340, justify="left").pack(anchor="w", padx=14)

        lv = ctk.CTkFrame(win, fg_color="transparent")
        lv.pack(fill="x", padx=14, pady=(8, 0))
        ctk.CTkLabel(lv, text="기준", font=f(12, "bold")).pack(side="left", padx=(0, 8))
        level = ctk.CTkSegmentedButton(lv, values=list(DUP_LEVELS), font=f(11), selected_color=PINK,
                                       selected_hover_color=PINK_HOVER)
        level.set(self.cfg.get("dup_level", "보통"))
        level.pack(side="left")
        ctk.CTkLabel(win, text="엄격: 거의 똑같은 사진만 / 보통: 연속 장면·살짝 움직인 사진까지 / 느슨: 더 넓게",
                     font=f(10), text_color=SUB, wraplength=340, justify="left").pack(anchor="w", padx=14)
        sub_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(win, text="하위 폴더(정제전·영상 추출 사진)도 포함", variable=sub_var, font=f(11),
                        checkbox_width=18, checkbox_height=18, fg_color=PINK, hover_color=PINK_HOVER).pack(
            anchor="w", padx=14, pady=(8, 0))

        all_var = ctk.BooleanVar(value=False)
        vars_ = {}

        def toggle_all():
            for v in vars_.values():
                v.set(all_var.get())
            update()

        def update():
            n = sum(v.get() for v in vars_.values())
            go.configure(text=f"🧹 선택한 {n}개 폴더 중복 정리", state="normal" if n else "disabled")

        ctk.CTkCheckBox(win, text="전체 선택", variable=all_var, command=toggle_all, font=f(12, "bold"),
                        checkbox_width=18, checkbox_height=18, fg_color=PINK, hover_color=PINK_HOVER).pack(
            anchor="w", padx=14, pady=(8, 4))
        box = ctk.CTkScrollableFrame(win, fg_color=CARD, corner_radius=14)
        box.pack(fill="both", expand=True, padx=10)
        for d in self.folders():
            top = os.path.join(root, d)
            n = sum(x.lower().endswith(IMG_EXT) for x in os.listdir(top))
            subs = sum(1 for x in os.listdir(top) if os.path.isdir(os.path.join(top, x)) and not x.startswith(("_", ".")))
            v = vars_[d] = ctk.BooleanVar(value=d == self.selected)
            ctk.CTkCheckBox(box, text=f"{d}  ·  {n}장" + (f"  (하위 폴더 {subs}개)" if subs else ""), variable=v,
                            command=update, font=f(12), checkbox_width=18, checkbox_height=18, fg_color=PINK,
                            hover_color=PINK_HOVER).pack(anchor="w", padx=8, pady=4)

        def start():
            chosen = [d for d, v in vars_.items() if v.get()]
            self.cfg["dup_level"] = level.get()
            DUP_THR[0] = DUP_LEVELS[level.get()]
            save_config(self.cfg)
            include_sub = sub_var.get()
            win.destroy()
            self.busy = True
            self.set_status("🔎 비슷한 사진 찾는 중...", "#F5A524")
            self.run_bg(lambda: ("clean", dedupe_folders(root, chosen, include_sub, self.set_progress), chosen))

        go = ctk.CTkButton(win, height=36, corner_radius=18, font=f(13, "bold"), fg_color=PINK,
                           hover_color=PINK_HOVER, command=start)
        go.pack(fill="x", padx=12, pady=10)
        update()

    def check_bg(self):
        if self.progress:
            text, done, total = self.progress
            self.progress = None
            if total:
                self.set_status(f"{text}... {done}/{total}", "#F5A524")
                self.show_bar(done / total)
            else:
                self.set_status(text + ("" if text.endswith("...") else "..."), "#F5A524")
        if not self.busy and not self.video_running() and self.bar_row.winfo_ismapped():
            self.show_bar(None)
        while not self.bg_results.empty():
            res = self.bg_results.get()
            if res[0] == "error":
                self.busy = False
                self.set_status(f"⚠️ 오류: {res[1]}", "#FF5C5C")
            elif res[0] == "drive_counts":
                self.drive_counts = res[1]
                self.drive_total = sum(res[1].values())
                self.update_drive_label()
                for d, b in self.folder_btns.items():
                    b.configure(text=self.label(d))
            elif res[0] == "scan":
                self.hashes = res[1]
                self.sig_index = index_of(res[1])
            elif res[0] == "clean":
                self.busy = False
                records = res[1]
                self.add_history(f"🧹 중복정리 ({', '.join(res[2][:5])}{' 외' if len(res[2]) > 5 else ''}) · {len(records)}장 이동",
                                 [(dest, f"{self.rel(dest)}\n← 비슷한 원본: {self.rel(kept)}", kept)
                                  for dest, kept in records])
                self.refresh_all()
                self.start_scan()
                self.set_status(f"🧹 비슷한 사진 {len(records)}장을 '{DUP}' 폴더로 옮겼어요 · 클릭하면 내역", "#2FBF71")
            elif res[0] == "plan":
                self.confirm_push(res[1], res[2])
            elif res[0] == "subclean":
                self.busy = False
                self.add_history(f"🗂️ 정제전 정리 ({res[4]}개 폴더) · 캐릭터 폴더로 {res[1]}장 · 휴지통 {res[2]}장",
                                 [(thumb, f"🗑️ {name} (휴지통)\n≈ 비슷한 사진: {self.rel(kept)}", kept)
                                  for thumb, name, kept in res[3]])
                self.refresh_all()
                self.start_scan()
                self.set_status(f"🧹 정리 완료 · 캐릭터 폴더로 {res[1]}장 · 중복 {res[2]}장 휴지통 · 클릭하면 내역", "#2FBF71")
            elif res[0] == "video":
                self.handle_video_line(res[1])
            elif res[0] == "video_exit":
                self.video_finished(res[1])
            elif res[0] == "auto":
                self.busy = False
                self.count_now = True
                lines, items = res[1], res[2]
                for label, folder, n in res[3]:
                    self.add_result(label, folder, n)
                self.add_history("⚡ 한 번에 처리 · " + " / ".join(lines), items)
                self.refresh_all()
                self.start_scan()
                self.set_status("⚡ 완료 · " + " / ".join(lines) + " · 클릭하면 내역", "#2FBF71")
                messagebox.showinfo("한 번에 처리 완료", "\n".join("· " + x for x in lines))
            elif res[0] == "submove":
                self.busy = False
                self.add_history(f"📦 정제전 바로 이동 ({res[4]}개 폴더) · {res[1]}장",
                                 [(dest, desc, None) for dest, desc, _ in res[3]])
                self.refresh_all()
                self.start_scan()
                self.set_status(f"📦 캐릭터 폴더로 {res[1]}장 옮겼어요 · 클릭하면 내역", "#2FBF71")
            elif res[0] == "search":
                self.handle_search_line(res[1])
            elif res[0] == "search_exit":
                self.search_finished(res[1])
            elif res[0] == "pushed":
                self.busy = False
                self.count_now = True
                for k, v in res[3].items():
                    self.add_result(f"☁️ {k}", os.path.join(self.cfg["drive_root"], k), len(v))
                self.set_status(f"✅ 푸시 완료 · 새 이미지 {res[1]}장 올림 · 중복 {res[2]}장 건너뜀", "#2FBF71")
                detail = "\n".join(f"· {k}: {len(v)}장 ({v[0]} ~ {v[-1]})"
                                    for k, v in sorted(res[3].items(), key=lambda x: -len(x[1])))
                self.add_history(f"☁️ 푸시 · 새 이미지 {res[1]}장 · 중복 {res[2]}장 건너뜀",
                                 [(None, f"{k}: {len(v)}장\n" + ", ".join(v), None) for k, v in sorted(res[3].items())])
                messagebox.showinfo("푸시 완료",
                                    f"새 이미지 {res[1]}장을 올렸어요. (중복 {res[2]}장 건너뜀)\n\n"
                                    + (detail or "올린 파일 없음")
                                    + "\n\n※ 드라이브 웹에서는 폴더를 열고 '수정 날짜' 순으로 정렬하면 보여요."
                                    + "\n※ 전체 목록: 툴 폴더의 push_logs")

    # ---------- 드라이브 푸시 ----------
    def choose_drive_root(self):
        path = filedialog.askdirectory(title="드라이브 공용 폴더 선택 (예: G:/내 드라이브/공용폴더)")
        if path and os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(self.cfg["root"])):
            messagebox.showwarning("안내", "내 폴더와 같은 폴더예요. 드라이브 공용 폴더를 선택하세요.")
            return
        if path:
            self.cfg["drive_root"] = path
            save_config(self.cfg)
            self.drive_counts, self.drive_total = {}, None
            self.count_now = True
            self.update_drive_label()

    def update_drive_label(self):
        r = self.cfg["drive_root"].replace("\\", "/")
        short = "…/" + "/".join(r.split("/")[-2:]) if r.count("/") > 2 else r
        total = f" · 총 {self.drive_total:,}장" if self.drive_total is not None and short else ""
        self.drive_label.configure(text=f"☁️ 드라이브: {short or '미설정'}{total}")

    def set_progress(self, text, done=None, total=None):  # 백그라운드 스레드에서 호출
        self.progress = (text, done, total)

    def show_bar(self, ratio):
        """ratio=None 이면 게이지 숨김"""
        if ratio is None:
            self.bar_row.pack_forget()
            return
        if not self.bar_row.winfo_ismapped():
            self.bar_row.pack(side="bottom", fill="x", padx=14, pady=(2, 0), before=self.status)
        self.bar.set(max(0.0, min(1.0, ratio)))
        self.bar_pct.configure(text=f"{ratio:.0%}")

    def push_to_drive(self):
        """푸시할 캐릭터 폴더를 고르는 창"""
        if self.busy or not self.need_drive():
            return
        if getattr(self, "push_win", None) and self.push_win.winfo_exists():
            self.push_win.destroy()
        win = self.push_win = ctk.CTkToplevel(self.root)
        win.title("드라이브 푸시")
        win.geometry(f"340x480+{self.root.winfo_x() + 40}+{self.root.winfo_y() + 60}")
        win.configure(fg_color=BG)
        win.attributes("-topmost", True)
        f = self.font
        chip = dict(fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"))

        head = ctk.CTkFrame(win, fg_color="transparent")
        head.pack(fill="x", padx=12, pady=(10, 0))
        ctk.CTkLabel(head, text="드라이브 푸시", font=f(15, "bold")).pack(side="left")
        ctk.CTkButton(head, text="드라이브 폴더 변경", width=0, height=26, corner_radius=13, font=f(11),
                      command=lambda: (self.choose_drive_root(), self.push_to_drive()), **chip).pack(side="right")
        ctk.CTkButton(head, text="📁 폴더명 맞추기", width=0, height=26, corner_radius=13, font=f(11),
                      command=lambda: (self.match_drive_names(), self.push_to_drive()),
                      **chip).pack(side="right", padx=(0, 5))
        ctk.CTkLabel(win, text=f"☁️ {self.cfg['drive_root']}", anchor="w", font=f(10), text_color=SUB,
                     wraplength=310, justify="left").pack(fill="x", padx=14)

        dirs = drive_dirs(self.cfg["drive_root"])
        self.push_vars = {}
        all_var = ctk.BooleanVar(value=True)

        def toggle_all():
            for v in self.push_vars.values():
                v.set(all_var.get())
            update_count()

        def update_count():
            n = sum(v.get() for v in self.push_vars.values())
            go.configure(text=f"☁️ 선택한 {n}개 폴더 푸시", state="normal" if n else "disabled")

        ctk.CTkCheckBox(win, text="전체 선택", variable=all_var, command=toggle_all, font=f(12, "bold"),
                        checkbox_width=18, checkbox_height=18, fg_color=PINK, hover_color=PINK_HOVER).pack(
            anchor="w", padx=16, pady=(8, 4))
        box = ctk.CTkScrollableFrame(win, fg_color=CARD, corner_radius=14)
        box.pack(fill="both", expand=True, padx=10)
        missing = []
        for d in self.folders():
            target = dirs.get(strip_prefix(d))
            n = sum(x.lower().endswith(IMG_EXT) for x in os.listdir(os.path.join(self.cfg["root"], d)))
            if not target:
                missing.append(d)
                continue
            v = self.push_vars[d] = ctk.BooleanVar(value=True)
            ctk.CTkCheckBox(box, text=f"{d}  →  {target}  ·  {n}장", variable=v, command=update_count,
                            font=f(12), checkbox_width=18, checkbox_height=18, fg_color=PINK,
                            hover_color=PINK_HOVER).pack(anchor="w", padx=8, pady=4)
        if missing:
            ctk.CTkLabel(box, text="드라이브에 짝이 되는 폴더 없음 (푸시 불가)\n" + ", ".join(missing),
                         font=f(10), text_color="#F5A524", justify="left", wraplength=280).pack(
                anchor="w", padx=8, pady=(10, 4))
        if not self.push_vars:
            ctk.CTkLabel(box, text="푸시할 수 있는 폴더가 없어요.\n드라이브 폴더를 캐릭터 폴더들이 들어있는\n"
                                   "상위 폴더로 선택했는지 확인하세요.", font=f(11), text_color=SUB).pack(pady=20)
        go = ctk.CTkButton(win, height=36, corner_radius=18, font=f(13, "bold"), fg_color=("#4C8DF6", "#3B6FD8"),
                           hover_color=("#3B7AE0", "#2F5DBA"), command=self.start_push)
        go.pack(fill="x", padx=12, pady=10)
        update_count()

    def start_push(self):
        only = {d for d, v in self.push_vars.items() if v.get()}
        self.push_win.destroy()
        if not only or self.busy:
            return
        local, drive = self.cfg["root"], self.cfg["drive_root"]
        self.busy = True
        self.set_status("☁️ 푸시 준비 중...", "#F5A524")
        self.run_bg(lambda: ("plan", *plan_push(local, drive, self.set_progress, only)))

    def need_drive(self):
        if not os.path.isdir(self.cfg["drive_root"]):
            self.choose_drive_root()
        return os.path.isdir(self.cfg["drive_root"])

    def sub_folders(self):
        """[(캐릭터, 하위폴더, 이미지 수)]"""
        out = []
        for char in self.folders():
            cdir = os.path.join(self.cfg["root"], char)
            for sub in sorted(os.listdir(cdir)):
                sdir = os.path.join(cdir, sub)
                if os.path.isdir(sdir) and not sub.startswith(("_", ".")):
                    out.append((char, sub, sum(f.lower().endswith(IMG_EXT) for f in os.listdir(sdir))))
        return out

    def open_sub_window(self):
        if getattr(self, "sub_win", None) and self.sub_win.winfo_exists():
            self.sub_win.destroy()
        win = self.sub_win = ctk.CTkToplevel(self.root)
        win.title("정제전 폴더")
        win.geometry(self.fit_window(self.root, 400, 620) + f"+{self.root.winfo_x() + 40}+{self.root.winfo_y()}")
        win.configure(fg_color=BG)
        win.attributes("-topmost", True)
        f = self.font
        ctk.CTkLabel(win, text="정제전 폴더", font=f(15, "bold")).pack(anchor="w", padx=14, pady=(10, 0))
        ctk.CTkLabel(win, text="정리: 중복 사진은 휴지통으로, 나머지는 캐릭터 폴더로 이동\n"
                               "(비교 대상: 폴더 안 사진 + 캐릭터 폴더 + 드라이브)",
                     font=f(10), text_color=SUB, justify="left", wraplength=320).pack(anchor="w", padx=14)
        subs = self.sub_folders()
        all_var = ctk.BooleanVar(value=False)
        self.sub_vars = {}

        def toggle_all():
            for v in self.sub_vars.values():
                v.set(all_var.get())
            update_count()

        def update_count():
            chosen = [k for k, v in self.sub_vars.items() if v.get()]
            photos = sum(n for c, s_, n in subs if (c, s_) in chosen)
            batch_btn.configure(text=f"🧹 선택한 {len(chosen)}개 폴더 정리 ({photos}장)",
                                state="normal" if chosen else "disabled")
            move_btn.configure(state="normal" if chosen else "disabled")

        ctk.CTkCheckBox(win, text="전체 선택 (사진 있는 폴더)", variable=all_var, command=toggle_all,
                        font=f(12, "bold"), checkbox_width=18, checkbox_height=18, fg_color=PINK,
                        hover_color=PINK_HOVER).pack(anchor="w", padx=14, pady=(8, 0))
        box = ctk.CTkScrollableFrame(win, fg_color=CARD, corner_radius=14)
        box.pack(fill="both", expand=True, padx=10, pady=(6, 0))
        btn_row = ctk.CTkFrame(win, fg_color="transparent")
        btn_row.pack(fill="x", padx=12, pady=10)
        batch_btn = ctk.CTkButton(btn_row, height=36, corner_radius=18, font=f(13, "bold"), fg_color=PINK,
                                  hover_color=PINK_HOVER, command=lambda: self.clean_sub_batch(
                                      [k for k, v in self.sub_vars.items() if v.get()]))
        batch_btn.pack(fill="x", expand=True, side="left")
        move_btn = ctk.CTkButton(btn_row, text="📦 바로 이동", width=110, height=36, corner_radius=18, font=f(12),
                                 fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"),
                                 command=lambda: self.move_sub_batch(
                                     [k for k, v in self.sub_vars.items() if v.get()]))
        move_btn.pack(side="right", padx=(6, 0))
        if not subs:
            ctk.CTkLabel(box, text="캐릭터 폴더 안에 하위 폴더가 없어요", font=f(11), text_color=SUB).pack(pady=20)
        chip = dict(fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"))
        box.grid_columnconfigure(0, weight=1)
        for i, (char, sub, n) in enumerate(subs):
            name = sub if len(sub) <= 11 else sub[:10] + "…"
            if n:  # 사진이 있는 폴더만 선택 가능
                v = self.sub_vars[(char, sub)] = ctk.BooleanVar(value=False)
                ctk.CTkCheckBox(box, text=f"{char}\n{name} · {n}장", variable=v, command=update_count, font=f(11),
                                checkbox_width=18, checkbox_height=18, fg_color=PINK, hover_color=PINK_HOVER).grid(
                    row=i, column=0, sticky="w", padx=(6, 4), pady=3)
            else:
                ctk.CTkLabel(box, text=f"{char}\n{name} · 0장 (정리 끝)", anchor="w", justify="left", font=f(11),
                             text_color=SUB).grid(row=i, column=0, sticky="ew", padx=(30, 4), pady=3)
            for j, (text, cmd) in enumerate((
                    ("열기", lambda c=char, s=sub: os.startfile(os.path.join(self.cfg["root"], c, s))),
                    ("이동", lambda c=char, s=sub: self.move_sub_batch([(c, s)])),
                    ("정리", lambda c=char, s=sub: self.clean_sub(c, s)))):
                style = dict(fg_color=PINK, hover_color=PINK_HOVER, text_color="white") if text == "정리" else chip
                ctk.CTkButton(box, text=text, width=44, height=26, corner_radius=13, font=f(11), command=cmd,
                              **style).grid(row=i, column=j + 1, padx=(0, 4), pady=3)
        update_count()

    def clean_sub(self, char, sub):
        self.clean_sub_batch([(char, sub)])

    # ---------- 한 번에 처리 ----------
    def open_auto_window(self):
        """캐릭터를 골라 정제전 정리 → 중복정리 → 푸시를 한 번에"""
        if self.busy:
            return
        if getattr(self, "auto_win", None) and self.auto_win.winfo_exists():
            self.auto_win.destroy()
        win = self.auto_win = ctk.CTkToplevel(self.root)
        win.title("한 번에 처리")
        win.geometry(self.fit_window(self.root, 380, 620) + f"+{self.root.winfo_x() + 40}+{self.root.winfo_y()}")
        win.configure(fg_color=BG)
        win.attributes("-topmost", self.cfg["topmost"])
        f = self.font
        ctk.CTkLabel(win, text="한 번에 처리", font=f(15, "bold")).pack(anchor="w", padx=14, pady=(10, 0))
        ctk.CTkLabel(win, text="고른 캐릭터만 순서대로 처리해요.\n정제전 정리 → 중복정리 → 드라이브 푸시",
                     font=f(10), text_color=SUB, justify="left").pack(anchor="w", padx=14)
        steps = ctk.CTkFrame(win, fg_color=CARD, corner_radius=12)
        steps.pack(fill="x", padx=12, pady=(8, 0))
        self.auto_steps = {}
        for key, label in (("sub", "① 정제전 폴더 정리 (중복 휴지통 · 나머지 캐릭터 폴더로)"),
                           ("dup", "② 캐릭터 폴더 중복정리"),
                           ("push", "③ 드라이브 푸시 (중복은 자동으로 건너뜀)")):
            v = self.auto_steps[key] = ctk.BooleanVar(value=True)
            ctk.CTkCheckBox(steps, text=label, variable=v, font=f(11), checkbox_width=18, checkbox_height=18,
                            fg_color=PINK, hover_color=PINK_HOVER).pack(anchor="w", padx=10, pady=4)
        all_var = ctk.BooleanVar(value=True)
        self.auto_vars = {}

        def toggle_all():
            for v in self.auto_vars.values():
                v.set(all_var.get())
            update()

        def update():
            n = sum(v.get() for v in self.auto_vars.values())
            go.configure(text=f"⚡ 선택한 캐릭터 {n}개 처리", state="normal" if n else "disabled")

        ctk.CTkCheckBox(win, text="전체 캐릭터 선택", variable=all_var, command=toggle_all, font=f(12, "bold"),
                        checkbox_width=18, checkbox_height=18, fg_color=PINK, hover_color=PINK_HOVER).pack(
            anchor="w", padx=16, pady=(10, 4))
        box = ctk.CTkScrollableFrame(win, fg_color=CARD, corner_radius=14)
        box.pack(fill="both", expand=True, padx=10)
        for d in self.folders():
            v = self.auto_vars[d] = ctk.BooleanVar(value=True)
            ctk.CTkCheckBox(box, text=self.label(d), variable=v, command=update, font=f(11), checkbox_width=18,
                            checkbox_height=18, fg_color=PINK, hover_color=PINK_HOVER).pack(anchor="w", padx=8, pady=2)
        go = ctk.CTkButton(win, height=36, corner_radius=18, font=f(13, "bold"), fg_color=("#F5A524", "#C9821A"),
                           hover_color=("#E0951F", "#A96C12"), command=self.start_auto)
        go.pack(fill="x", padx=12, pady=10)
        update()

    def start_auto(self):
        chars = [d for d, v in self.auto_vars.items() if v.get()]
        steps = [k for k, v in self.auto_steps.items() if v.get()]
        if not chars or not steps or self.busy:
            return
        drive = self.cfg["drive_root"] if os.path.isdir(self.cfg["drive_root"]) else ""
        if "push" in steps and not drive:
            messagebox.showinfo("안내", "드라이브 폴더가 없어서 푸시는 건너뛰어요.", parent=self.auto_win)
        names = ", ".join(chars[:8]) + (f" 외 {len(chars) - 8}개" if len(chars) > 8 else "")
        order = {"sub": "정제전 정리", "dup": "중복정리", "push": "드라이브 푸시"}
        if not messagebox.askyesno("한 번에 처리",
                                   f"캐릭터 {len(chars)}개를 처리할까요?\n{names}\n\n"
                                   + " → ".join(order[s] for s in ("sub", "dup", "push") if s in steps)
                                   + "\n\n※ 중간에 묻지 않고 끝까지 진행해요.", parent=self.auto_win):
            return
        self.auto_win.destroy()
        self.busy = True
        root = self.cfg["root"]
        self.set_status("⚡ 한 번에 처리 시작...", "#F5A524")
        self.run_bg(lambda: ("auto", *auto_pipeline(root, chars, steps, drive, self.set_progress)))

    def move_sub_batch(self, pairs):
        """중복 검사 없이 캐릭터 폴더로 바로 이동 (이미 중복정리를 돌린 뒤 쓰면 편해요)"""
        if self.busy or not pairs:
            return
        names = "\n".join(f"· {c} / {s_[:28]}" for c, s_ in pairs[:8]) + (
            f"\n· … 외 {len(pairs) - 8}개" if len(pairs) > 8 else "")
        if not messagebox.askyesno("바로 이동",
                                   f"정제전 폴더 {len(pairs)}개의 사진을 캐릭터 폴더로 바로 옮길까요?\n{names}\n\n"
                                   "· 중복 검사 없이 전부 이동해요 (캐릭터_번호 이름)\n"
                                   "· 빈 폴더는 없어져요",
                                   parent=self.sub_win):
            return
        self.sub_win.destroy()
        self.busy = True
        root = self.cfg["root"]
        self.run_bg(lambda: ("submove", *move_subs(root, pairs, self.set_progress)))

    def clean_sub_batch(self, pairs):
        """정제전 폴더 하나 또는 여러 개 정리"""
        if self.busy or not pairs:
            return
        drive = self.cfg["drive_root"] if os.path.isdir(self.cfg["drive_root"]) else ""
        names = "\n".join(f"· {c} / {s_[:28]}" for c, s_ in pairs[:8]) + (f"\n· … 외 {len(pairs) - 8}개" if len(pairs) > 8 else "")
        if not messagebox.askyesno("정제전 정리",
                                   f"정제전 폴더 {len(pairs)}개를 정리할까요?\n{names}\n\n"
                                   f"· 중복 사진 → 휴지통 (휴지통에서 복원 가능)\n"
                                   f"· 나머지 → 각 캐릭터 폴더 (캐릭터_번호 이름)\n\n"
                                   f"비교 대상: 폴더 안 사진 + 캐릭터 폴더"
                                   + (" + 드라이브" if drive else " (드라이브 폴더 미설정)"),
                                   parent=self.sub_win):
            return
        self.sub_win.destroy()
        self.busy = True
        root = self.cfg["root"]
        self.run_bg(lambda: ("subclean", *clean_subs(root, pairs, drive, self.set_progress)))

    def confirm_push(self, plan, missing):
        """중복으로 판정된 이미지가 있으면 먼저 눈으로 확인하는 창을 띄움"""
        if any(p[3] for p in plan) and not getattr(self, "dups_reviewed", False):
            self.review_dups(plan, missing)
            return
        self.dups_reviewed = False
        new = sum(not p[3] for p in plan)
        dup = len(plan) - new
        skip = ""
        if missing:
            skip = "\n\n⚠️ 드라이브에 짝이 되는 폴더가 없어 건너뜀:\n" + ", ".join(missing[:10])
            skip += " 외" if len(missing) > 10 else ""
        if not plan:
            self.busy = False
            messagebox.showinfo("드라이브 푸시", "새로 올릴 이미지가 없어요." + skip)
            self.set_status("☁️ 새로 올릴 이미지가 없어요")
            return
        msg = f"새 이미지 {new}장 → 드라이브에 올림\n중복 이미지 {dup}장 → 올리지 않고 건너뜀" + skip
        if not messagebox.askyesno("드라이브 푸시", msg + "\n\n진행할까요?"):
            self.busy = False
            self.set_status("푸시를 취소했어요")
            return
        drive = self.cfg["drive_root"]
        self.run_bg(lambda: ("pushed", *run_push(plan, drive, self.set_progress)))

    def review_dups(self, plan, missing):
        """중복으로 판정된 이미지 확인 창.
        체크된 것만 중복으로 처리(올리지 않음), 체크를 풀면 새 이미지로 올림"""
        dups = [(i, p) for i, p in enumerate(plan) if p[3]]
        win = ctk.CTkToplevel(self.root)
        self.dup_win = win
        win.title("중복 확인")
        win.geometry(self.fit_window(self.root, 560, 820) + f"+{self.root.winfo_x() + 30}+{self.root.winfo_y()}")
        win.configure(fg_color=BG)
        win.attributes("-topmost", True)
        f = self.font
        chip = dict(fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"))
        ctk.CTkLabel(win, text=f"중복으로 판정된 {len(dups)}장", font=f(15, "bold")).pack(anchor="w", padx=14,
                                                                                  pady=(10, 0))
        ctk.CTkLabel(win, text="왼쪽: 내 사진 / 오른쪽: 드라이브에 있는 비슷한 사진\n"
                               "체크한 것만 올리지 않아요. 다른 사진이면 체크를 풀면 드라이브로 올라가요.",
                     font=f(10), text_color=SUB, justify="left", wraplength=460).pack(anchor="w", padx=14)
        all_var = ctk.BooleanVar(value=True)
        vars_ = {}

        def toggle_all():
            for v in vars_.values():
                v.set(all_var.get())
            update_btn()

        def update_btn():
            n = sum(v.get() for v in vars_.values())
            go.configure(text=f"중복 {n}장 빼고 {len(plan) - n}장 올리기")

        ctk.CTkCheckBox(win, text="전체 선택 (모두 중복으로 처리)", variable=all_var, command=toggle_all,
                        font=f(12, "bold"), checkbox_width=18, checkbox_height=18, fg_color=PINK,
                        hover_color=PINK_HOVER).pack(anchor="w", padx=16, pady=(8, 4))
        box = ctk.CTkScrollableFrame(win, fg_color=CARD, corner_radius=14)
        box.pack(fill="both", expand=True, padx=10)
        self.dup_images = []
        for i, p in dups[:300]:  # 너무 많으면 앞 300장만 (나머지는 중복 처리)
            src, similar = p[0], (p[5] if len(p) > 5 else None)
            row = ctk.CTkFrame(box, fg_color="transparent")
            row.pack(fill="x", pady=2)
            var = vars_[i] = ctk.BooleanVar(value=True)
            ctk.CTkCheckBox(row, text="", variable=var, command=update_btn, width=24, checkbox_width=18,
                            checkbox_height=18, fg_color=PINK, hover_color=PINK_HOVER).pack(side="left")
            for path in (src, similar):
                thumb = make_thumb(path, 84) if path and path != "?" else None
                if thumb is None:
                    ctk.CTkLabel(row, text="(없음)", width=88, font=f(10), text_color=SUB).pack(side="left", padx=2)
                    continue
                img = ctk.CTkImage(thumb, thumb, size=thumb.size)
                self.dup_images.append(img)
                ctk.CTkLabel(row, image=img, text="", width=88).pack(side="left", padx=2)
                if path is src:
                    ctk.CTkLabel(row, text="≈", font=f(16, "bold"), text_color=SUB).pack(side="left")
            ctk.CTkLabel(row, text=f"{self.rel(src)}\n↔ {os.path.basename(similar or '?')}", anchor="w",
                         justify="left", font=f(10), wraplength=200).pack(side="left", fill="x", expand=True, padx=6)
        if len(dups) > 300:
            ctk.CTkLabel(box, text=f"… 외 {len(dups) - 300}장은 그대로 중복 처리해요", font=f(10),
                         text_color=SUB).pack(pady=4)

        def proceed():
            keep = {i for i, v in vars_.items() if not v.get()}  # 체크 해제 = 중복 아님 → 올림
            new_plan = [(p[0], p[1], p[2], False if i in keep else p[3], p[4], *(p[5:])) for i, p in enumerate(plan)]
            win.destroy()
            self.dups_reviewed = True
            self.confirm_push(new_plan, missing)

        def cancel():
            win.destroy()
            self.busy = False
            self.set_status("푸시를 취소했어요")

        r = ctk.CTkFrame(win, fg_color="transparent")
        r.pack(fill="x", padx=10, pady=10)
        go = ctk.CTkButton(r, text="", height=34, corner_radius=17, font=f(12, "bold"), fg_color=PINK,
                           hover_color=PINK_HOVER, command=proceed)
        go.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(r, text="취소", width=70, height=34, corner_radius=17, font=f(12), command=cancel,
                      **chip).pack(side="right", padx=(6, 0))
        win.protocol("WM_DELETE_WINDOW", cancel)
        update_btn()

    # ---------- 공통 ----------
    def set_status(self, text, color=SUB, open_dir=None):
        self.status_dir = open_dir
        self.status.configure(text=text, text_color=color)

    def status_clicked(self):
        if self.status_dir:
            os.makedirs(self.status_dir, exist_ok=True)
            os.startfile(self.status_dir)
        else:
            self.open_history()

    # ---------- 결과 폴더 ----------
    def add_result(self, label, folder, count=None):
        """수집·추출 결과가 저장된 폴더 기억 (📂 결과 폴더 버튼에서 확인)"""
        res = [r for r in self.cfg.get("results", []) if r[2] != folder]
        res.insert(0, [time.strftime("%m-%d %H:%M"), label, folder, count])
        self.cfg["results"] = res[:30]
        save_config(self.cfg)

    def notify_done(self, title, text, ok=True):
        """작업 완료 알림: 소리 + 작업표시줄 깜빡임 + 화면 오른쪽 아래 알림창"""
        try:
            import winsound
            winsound.MessageBeep(winsound.MB_ICONASTERISK if ok else winsound.MB_ICONHAND)
        except Exception:  # noqa: BLE001
            pass
        try:
            class FLASHWINFO(ctypes.Structure):
                _fields_ = [("cbSize", ctypes.c_uint), ("hwnd", ctypes.wintypes.HWND), ("dwFlags", ctypes.c_uint),
                            ("uCount", ctypes.c_uint), ("dwTimeout", ctypes.c_uint)]
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd, 0x3 | 0xC, 0, 0)  # 창을 볼 때까지 깜빡임
            ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))
        except Exception:  # noqa: BLE001
            pass
        old = getattr(self, "toast_win", None)
        if old is not None and old.winfo_exists():
            old.destroy()
        win = self.toast_win = ctk.CTkToplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        box = ctk.CTkFrame(win, corner_radius=12, border_width=2, border_color="#2FBF71" if ok else "#E5484D")
        box.pack(fill="both", expand=True)
        ctk.CTkLabel(box, text=("🎉 " if ok else "⚠️ ") + title, font=ctk.CTkFont(size=16, weight="bold")).pack(
            anchor="w", padx=16, pady=(12, 2))
        ctk.CTkLabel(box, text=text, wraplength=320, justify="left").pack(anchor="w", padx=16)
        row = ctk.CTkFrame(box, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=12)
        ctk.CTkButton(row, text="📂 결과 보기", width=110,
                      command=lambda: (win.destroy(), self.open_results_window())).pack(side="left")
        ctk.CTkButton(row, text="닫기", width=70, fg_color="gray40", command=win.destroy).pack(side="right")
        win.update_idletasks()
        w, h = max(360, win.winfo_reqwidth()), win.winfo_reqheight()
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        win.geometry(f"{w}x{h}+{sw - w - 24}+{sh - h - 72}")
        win.after(20000, lambda: win.winfo_exists() and win.destroy())  # 20초 뒤 자동으로 닫힘

    def open_results_window(self):
        """📂 결과 폴더: 최근에 사진이 저장된 폴더 목록"""
        if getattr(self, "res_win", None) and self.res_win.winfo_exists():
            self.res_win.destroy()
        win = self.res_win = ctk.CTkToplevel(self.root)
        win.title("결과 폴더")
        win.geometry(self.fit_window(self.root, 460, 600) + f"+{self.root.winfo_x() + 40}+{self.root.winfo_y()}")
        win.configure(fg_color=BG)
        win.attributes("-topmost", self.cfg["topmost"])
        f = self.font
        chip = dict(fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"))
        ctk.CTkLabel(win, text="결과 폴더", font=f(15, "bold")).pack(anchor="w", padx=14, pady=(10, 0))
        ctk.CTkLabel(win, text="캡쳐·영상 추출·검색 수집으로 사진이 저장된 폴더예요. 최근 순서.",
                     font=f(10), text_color=SUB).pack(anchor="w", padx=14)
        box = ctk.CTkScrollableFrame(win, fg_color=CARD, corner_radius=14)
        box.pack(fill="both", expand=True, padx=10, pady=(6, 10))
        rows = self.cfg.get("results", [])
        if not rows:
            ctk.CTkLabel(box, text="아직 기록이 없어요.\n캡쳐·영상 추출·검색 수집을 하면 여기에 쌓여요.",
                         font=f(11), text_color=SUB, justify="left").pack(pady=24)
        for when, label, folder, count in rows:
            row = ctk.CTkFrame(box, fg_color="transparent")
            row.pack(fill="x", pady=2)
            now = len([x for x in os.listdir(folder) if x.lower().endswith(IMG_EXT)]) if os.path.isdir(folder) else None
            info = f"{label}\n{when} · " + (f"{count}장 추가" if count else "") + (
                f" · 지금 {now}장" if now is not None else " · 폴더 없음(옮겨졌어요)")
            ctk.CTkLabel(row, text=info, anchor="w", justify="left", font=f(11)).pack(side="left", fill="x",
                                                                                     expand=True, padx=8)
            ctk.CTkButton(row, text="열기", width=44, height=26, corner_radius=13, font=f(11),
                          state="normal" if os.path.isdir(folder) else "disabled",
                          command=lambda p=folder: os.startfile(p), **chip).pack(side="right", padx=6)
        ctk.CTkButton(win, text="기록 지우기", height=30, corner_radius=15, font=f(11),
                      command=lambda: (self.cfg.update(results=[]), save_config(self.cfg), win.destroy()),
                      **chip).pack(fill="x", padx=12, pady=(0, 10))

    def add_history(self, title, items):
        """items = [(미리보기 이미지 또는 경로, 설명, 비슷한 원본 경로 또는 None)]"""
        self.history.insert(0, {"title": title, "time": time.strftime("%H:%M:%S"), "items": items})
        del self.history[20:]

    def open_history(self):
        """상태 줄 클릭 → 최근 작업 내역 (어떤 사진이 어디서 어디로 갔는지)"""
        if getattr(self, "hist_win", None) and self.hist_win.winfo_exists():
            self.hist_win.destroy()
        win = self.hist_win = ctk.CTkToplevel(self.root)
        win.title("작업 내역")
        win.geometry(self.fit_window(self.root, 520, 760) + f"+{self.root.winfo_x() + 40}+{self.root.winfo_y()}")
        win.configure(fg_color=BG)
        win.attributes("-topmost", True)

        def close():  # 내역 창을 닫으면 본 내역은 지움
            self.history.clear()
            self.hist_images = []
            win.destroy()
        win.protocol("WM_DELETE_WINDOW", close)
        f = self.font
        box = ctk.CTkScrollableFrame(win, fg_color="transparent")
        box.pack(fill="both", expand=True, padx=6, pady=6)
        if not self.history:
            ctk.CTkLabel(box, text="아직 내역이 없어요.\n중복정리·정제전 정리·푸시를 하면 여기에 기록돼요.",
                         font=f(12), text_color=SUB).pack(pady=30)
            return
        self.hist_images = []  # 이미지가 사라지지 않게 보관
        for entry in self.history:
            ctk.CTkLabel(box, text=f"{entry['time']}  {entry['title']}", anchor="w", font=f(13, "bold")).pack(
                fill="x", padx=6, pady=(12, 2))
            if not entry["items"]:
                ctk.CTkLabel(box, text="해당 사진 없음", anchor="w", font=f(11), text_color=SUB).pack(fill="x", padx=10)
            for thumb, desc, similar in entry["items"][:300]:
                row = ctk.CTkFrame(box, fg_color=CARD, corner_radius=10)
                row.pack(fill="x", padx=6, pady=2)
                for img in (thumb, similar):
                    if img is None:
                        continue
                    pil = make_thumb(img) if isinstance(img, str) else img
                    if pil is None:
                        ctk.CTkLabel(row, text="(없음)", width=72, font=f(10), text_color=SUB).pack(side="left", padx=4)
                    else:
                        ci = ctk.CTkImage(pil, pil, size=pil.size)
                        self.hist_images.append(ci)
                        ctk.CTkLabel(row, image=ci, text="", width=76).pack(side="left", padx=4, pady=4)
                    if img is thumb and similar is not None:
                        ctk.CTkLabel(row, text="≈", font=f(16, "bold"), text_color=SUB).pack(side="left")
                ctk.CTkLabel(row, text=desc, anchor="w", justify="left", font=f(10), wraplength=240).pack(
                    side="left", fill="x", expand=True, padx=6)
            if len(entry["items"]) > 300:
                ctk.CTkLabel(box, text=f"… 외 {len(entry['items']) - 300}건", font=f(10), text_color=SUB).pack()

    def rel(self, path):
        try:
            return os.path.relpath(path, self.cfg["root"]).replace("\\", "/")
        except ValueError:
            return path

    def toggle_theme(self):
        self.cfg["theme"] = "light" if self.cfg["theme"] == "dark" else "dark"
        ctk.set_appearance_mode(self.cfg["theme"])
        save_config(self.cfg)
        self.update_theme_btn()

    SUB_WINDOWS = ("video_win", "search_win", "sub_win", "push_win", "hist_win", "dup_win")

    def toggle_topmost(self):
        self.cfg["topmost"] = not self.cfg["topmost"]
        self.apply_topmost()
        save_config(self.cfg)
        self.update_top_btn()

    def apply_topmost(self):
        """고정 상태를 메인 창과 열려 있는 모든 창(영상 추출·검색 등)에 함께 적용"""
        on = self.cfg["topmost"]
        for win in [self.root] + [getattr(self, k, None) for k in self.SUB_WINDOWS]:
            try:
                if win is not None and win.winfo_exists():
                    win.attributes("-topmost", on)
            except Exception:  # noqa: BLE001  이미 닫힌 창
                pass

    def change_zoom(self, event=None, step=0.0, reset=False):
        """지금 창이 있는 모니터에서의 크기 조절 (모니터마다 따로 기억)"""
        win = event.widget.winfo_toplevel() if event is not None else self.root
        key, _ = monitor_key_and_base(win)
        zoom = 1.0 if reset else round(max(0.5, min(2.0, MONITOR_ZOOM.get(key, 1.0) + step)), 2)
        MONITOR_ZOOM[key] = zoom
        self.cfg["zoom"] = dict(MONITOR_ZOOM)
        save_config(self.cfg)
        self.set_status(f"🔍 이 모니터 크기 {zoom:.0%}  (Ctrl+휠 / Ctrl+0 원래대로)", "#8B5CF6")

    def bind_zoom_keys(self):
        r = self.root
        r.bind_all("<Control-MouseWheel>", lambda e: self.change_zoom(e, 0.1 if e.delta > 0 else -0.1))
        r.bind_all("<Control-equal>", lambda e: self.change_zoom(e, 0.1))
        r.bind_all("<Control-plus>", lambda e: self.change_zoom(e, 0.1))
        r.bind_all("<Control-minus>", lambda e: self.change_zoom(e, -0.1))
        r.bind_all("<Control-0>", lambda e: self.change_zoom(e, reset=True))

    def saved_geometry(self, key, default):
        """저장해 둔 창 크기·위치. 그 위치에 모니터가 없으면(모니터 분리 등) 크기만 사용"""
        geom = self.cfg.get(key) or default
        m = re.match(r"^(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)$", geom)
        if m and monitor_info(point=(int(m.group(3)) + 50, int(m.group(4)) + 20)) is None:
            return f"{m.group(1)}x{m.group(2)}"
        return geom

    def fit_window(self, win, width, height):
        """모니터 작업 영역 안에 들어가는 크기로 (배율 반영)"""
        try:
            _, work = monitor_info(win.winfo_id())
            scale = _screen_ratio_scaling(None, win)
            max_h = int((work.bottom - work.top) / scale) - 40
            max_w = int((work.right - work.left) / scale) - 40
            return f"{min(width, max_w)}x{min(height, max_h)}"
        except Exception:
            return f"{width}x{height}"

    def update_top_btn(self):
        on = self.cfg["topmost"]
        self.top_btn.configure(text="📌 고정 ON" if on else "📌 고정 OFF",
                               fg_color=PINK if on else CHIP, text_color="white" if on else ("#333", "#EEE"))

    def update_theme_btn(self):
        self.theme_btn.configure(text="☀️" if self.cfg["theme"] == "dark" else "🌙")

    # ---------- 폴더 ----------
    def choose_root(self):
        path = filedialog.askdirectory(title="내 PC 폴더 선택 (캐릭터 폴더들이 들어있는 폴더)")
        if path:
            self.cfg["root"] = path
            save_config(self.cfg)
            self.refresh_all()
            self.start_scan()

    def folders(self):
        r = self.cfg["root"]
        if not os.path.isdir(r):
            return []
        return sorted(d for d in os.listdir(r) if os.path.isdir(os.path.join(r, d)) and not d.startswith(("_", ".")))

    def label(self, d):
        p = os.path.join(self.cfg["root"], d)
        n = sum(f.lower().endswith(IMG_EXT) for f in os.listdir(p)) if os.path.isdir(p) else 0
        cloud = self.drive_counts.get(strip_prefix(d))
        return f"📂  {d}   ·   {n}장" + (f"   ☁️ {cloud}장" if cloud is not None else "")

    def start_drive_counter(self):
        """드라이브 폴더 사진 수를 20초마다 다시 셈 (파일 목록만 읽어서 가벼움)"""
        def loop():
            while True:
                drive = self.cfg.get("drive_root", "")
                if os.path.isdir(drive):
                    counts = {}
                    try:
                        for e in os.scandir(drive):
                            if e.is_dir() and not e.name.startswith(("_", ".")):
                                counts[strip_prefix(e.name)] = sum(
                                    1 for x in os.scandir(e.path) if x.is_file() and x.name.lower().endswith(IMG_EXT))
                        self.bg_results.put(("drive_counts", counts))
                    except OSError:
                        pass
                for _ in range(20):
                    if getattr(self, "count_now", False):
                        break
                    time.sleep(1)
                self.count_now = False
        threading.Thread(target=loop, daemon=True).start()

    def refresh_all(self):
        r = self.cfg["root"].replace("\\", "/")
        short = "…/" + "/".join(r.split("/")[-2:]) if r.count("/") > 2 else r
        self.root_label.configure(text=f"📁 내 폴더: {short or '선택하세요'}")
        for row in self.folder_rows.values():
            row.destroy()
        self.folder_btns, self.folder_rows = {}, {}
        for d in self.folders():
            row = ctk.CTkFrame(self.list_frame, fg_color="transparent")
            b = ctk.CTkButton(row, text=self.label(d), anchor="w", height=30, corner_radius=9,
                              font=self.font(12), fg_color="transparent", hover_color=CHIP,
                              text_color=("#222", "#EEE"), command=lambda d=d: self.select(d))
            b.bind("<Double-Button-1>", lambda e, d=d: self.save_to(d))
            b.pack(side="left", fill="x", expand=True)
            ctk.CTkButton(row, text="↗", width=30, height=30, corner_radius=9, font=self.font(13, "bold"),
                          fg_color="transparent", hover_color=CHIP, text_color=SUB,
                          command=lambda d=d: self.open_folder(d)).pack(side="right", padx=(2, 0))
            self.folder_btns[d], self.folder_rows[d] = b, row
        self.filter_list()
        self.refresh_recent()

    def filter_list(self):
        q = self.entry.get().strip()
        visible = []
        for d, row in self.folder_rows.items():
            row.pack_forget()
            if q in d:
                row.pack(fill="x", padx=6, pady=1)
                visible.append(d)
        if visible and self.selected not in visible:
            self.select(visible[0])

    def open_folder(self, name):
        """폴더를 윈도우 탐색기로 열기"""
        os.startfile(os.path.join(self.cfg["root"], name))

    def select(self, name):
        if self.selected in self.folder_btns:
            self.folder_btns[self.selected].configure(fg_color="transparent", text_color=("#222", "#EEE"))
        self.selected = name
        if name in self.folder_btns:
            self.folder_btns[name].configure(fg_color=PINK, text_color="white")

    def refresh_recent(self):
        for w in self.recent_frame.winfo_children():
            w.destroy()
        valid = [d for d in self.cfg["recent"] if d in self.folder_btns][:5]
        if not valid:
            ctk.CTkLabel(self.recent_frame, text="아직 없어요", font=self.font(11), text_color=SUB).pack(side="left")
        for d in valid:
            ctk.CTkButton(self.recent_frame, text=d, width=0, height=24, corner_radius=12, font=self.font(11),
                          fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"),
                          command=lambda d=d: self.save_to(d)).pack(side="left", padx=(0, 5))

    def new_folder(self):
        name = self.entry.get().strip()
        if not name or not self.cfg["root"]:
            messagebox.showinfo("안내", "검색칸에 새 폴더 이름을 입력하세요.")
            return
        os.makedirs(os.path.join(self.cfg["root"], name), exist_ok=True)
        self.refresh_all()
        self.select(name)
        self.save_to(name)

    def ask_choice(self, title, message, choices):
        """버튼 이름을 직접 정하는 선택 창 -> 누른 버튼 글자 (닫으면 None)"""
        win = ctk.CTkToplevel(self.root)
        win.title(title)
        win.configure(fg_color=BG)
        win.attributes("-topmost", True)
        win.resizable(False, False)
        result = [None]
        ctk.CTkLabel(win, text=message, font=self.font(12), justify="left", wraplength=360).pack(padx=18, pady=(16, 10))
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(0, 14))
        for i, text in enumerate(choices):
            style = (dict(fg_color=PINK, hover_color=PINK_HOVER) if i == 0 else
                     dict(fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE")))
            ctk.CTkButton(row, text=text, height=34, corner_radius=17, font=self.font(12, "bold" if i == 0 else "normal"),
                          command=lambda t=text: (result.__setitem__(0, t), win.destroy()), **style).pack(
                side="left", expand=True, fill="x", padx=3)
        win.update_idletasks()
        win.geometry(f"+{self.root.winfo_x() + 30}+{self.root.winfo_y() + 120}")
        win.grab_set()
        win.wait_window()
        return result[0]

    def rename_files(self):
        target = self.selected
        only = f"선택 폴더만 ({target})" if target else None
        choices = ([only] if only else []) + ["전체 폴더", "취소"]
        ans = self.ask_choice("이름 정리", "이미지 파일 이름을 '폴더명_001' 순서로 바꿔요.\n되돌릴 수 없어요. 어디를 정리할까요?",
                              choices)
        if ans in (None, "취소"):
            return
        names = [target] if ans == only else self.folders()
        total = sum(rename_folder(os.path.join(self.cfg["root"], d)) for d in names)
        self.refresh_all()
        self.start_scan()
        self.set_status(f"✅ {len(names)}개 폴더, {total}개 파일 이름 정리 완료", "#2FBF71")

    # ---------- 자동 저장 ----------
    def toggle_pin(self):
        if self.pin_var.get():
            if not self.selected:
                self.pin_var.set(False)
                messagebox.showinfo("안내", "목록에서 자동 저장할 폴더를 먼저 클릭하세요.")
                return
            self.pinned = self.selected
            self.pin_switch.configure(text=f"자동 저장 · {self.pinned}")
            self.set_status(f"📌 캡쳐하면 '{self.pinned}'에 바로 저장돼요", PINK)
        else:
            self.pinned = None
            self.pin_switch.configure(text="자동 저장")
            self.set_status("클릭: 선택 · 더블클릭: 저장")

    # ---------- 캡쳐 ----------
    def start_capture(self):
        subprocess.Popen(["explorer", "ms-screenclip:"])

    # ---------- 영상에서 캐릭터 추출 ----------
    def video_defaults(self):
        root = self.cfg["root"]
        parent_mp4 = os.path.join(os.path.dirname(root), "mp4_source")
        return {
            "video_dir": parent_mp4 if os.path.isdir(parent_mp4) else os.path.join(root, "_영상"),
            "review_dir": os.path.join(root, "_검사"),
        }

    def open_video_window(self):
        if not os.path.isdir(self.cfg["root"]):
            messagebox.showinfo("안내", "먼저 [내 폴더]를 선택하세요.")
            return
        if getattr(self, "video_win", None) and self.video_win.winfo_exists():
            self.video_win.lift()
            return
        self.video_files = getattr(self, "video_files", [])
        self.video_log_lines = getattr(self, "video_log_lines", [])
        win = self.video_win = ctk.CTkToplevel(self.root)
        win.title("영상에서 캐릭터 추출")
        # 열 때마다 메인 창이 있는 모니터 높이에 꽉 차게 (너비는 전에 넓혀 둔 값 기억, 최소 500)
        m = re.match(r"^(\d+)x(\d+)", self.cfg.get("video_geom") or "")
        width = max(500, int(m.group(1)) if m else 0)
        size = self.fit_window(self.root, width, 2000)
        _, work = monitor_info(self.root.winfo_id())
        x = min(max(work.left, self.root.winfo_x() + 40), work.right - 200)
        geom = f"{size}+{x}+{work.top + 10}"
        win.geometry(geom)
        win.minsize(460, 520)  # 어떤 경우에도 작은 창으로 뜨지 않게

        def ensure_size():  # 창이 뜬 뒤 크기가 줄어 있으면 다시 맞춤
            if win.winfo_exists() and win.winfo_height() < int(size.split("x")[1]) * _screen_ratio_scaling(None, win) * 0.8:
                win.geometry(geom)
        self.video_ensure_size = ensure_size
        win.protocol("WM_DELETE_WINDOW", self.close_video_window)
        win.configure(fg_color=BG)
        win.attributes("-topmost", self.cfg["topmost"])
        win.after(150, lambda: (win.lift(), win.focus_force()))  # 메인 창 뒤에 숨지 않게
        f = self.font
        chip = dict(fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"))
        body = ctk.CTkScrollableFrame(win, fg_color="transparent")
        body.pack(fill="both", expand=True)

        def section(title, hint=""):
            ctk.CTkLabel(body, text=title, anchor="w", font=f(12, "bold")).pack(fill="x", padx=12, pady=(10, 0))
            if hint:
                ctk.CTkLabel(body, text=hint, anchor="w", justify="left", font=f(10), text_color=SUB,
                             wraplength=390).pack(fill="x", padx=12)

        # 1. 영상
        section("① 영상", "유튜브 링크(＋로 최대 3개, 동시에 받기) 또는 내 PC 영상을 추가하세요.")
        self.url_frame = ctk.CTkFrame(body, fg_color="transparent")
        self.url_frame.pack(fill="x", padx=12, pady=(4, 0))
        self.url_entries = []
        self.add_url_row()
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=(4, 0))
        self.video_files_label = ctk.CTkLabel(row, anchor="w", font=f(11), text_color=SUB)
        self.video_files_label.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(row, text="비우기", width=50, height=26, corner_radius=13, font=f(11),
                      command=lambda: (self.video_files.clear(), self.update_video_files()), **chip).pack(side="right")
        ctk.CTkButton(row, text="＋ 내 PC 영상", width=0, height=26, corner_radius=13, font=f(11),
                      command=self.add_video_files, **chip).pack(side="right", padx=(0, 4))
        self.update_video_files()

        # 2. 기준 사진 (파일 선택 + 캐릭터 지정)
        section("② 기준 사진", "캐릭터 사진을 고르고, 오른쪽에서 어떤 캐릭터인지 확인하세요. 여러 캐릭터를 함께 넣어도 돼요.")
        r = ctk.CTkFrame(body, fg_color="transparent")
        r.pack(fill="x", padx=12, pady=(4, 0))
        ctk.CTkButton(r, text="＋ 사진 선택", width=0, height=26, corner_radius=13, font=f(11),
                      command=self.add_ref_files, **chip).pack(side="left")
        ctk.CTkButton(r, text="＋ 폴더 통째로", width=0, height=26, corner_radius=13, font=f(11),
                      command=self.add_ref_folder, **chip).pack(side="left", padx=4)
        ctk.CTkButton(r, text="비우기", width=50, height=26, corner_radius=13, font=f(11),
                      command=lambda: (self.ref_items.clear(), self.render_refs()), **chip).pack(side="right")
        self.ref_box = ctk.CTkFrame(body, fg_color=CARD, corner_radius=10)  # 목록 길이만큼 늘어나고 창 전체가 스크롤
        self.ref_box.pack(fill="x", padx=12, pady=(4, 0))
        folders = self.folders()  # 내 폴더 안 사진인데 캐릭터 이름이 잘못 저장된 경우 바로잡기
        self.ref_items = [(p, self.guess_char(p) if c not in folders and self.guess_char(p) in folders else c)
                          for p, c in self.cfg["refs"] if os.path.isfile(p)]
        self.render_refs()
        self.use_char_var = ctk.BooleanVar(value=self.cfg["use_char_folders"])
        ctk.CTkCheckBox(body, text="내 캐릭터 폴더 사진도 기준으로 사용 (추천 · 정확도 ↑)", variable=self.use_char_var,
                        font=f(11), checkbox_width=18, checkbox_height=18, fg_color=PINK,
                        hover_color=PINK_HOVER).pack(anchor="w", padx=12, pady=(4, 0))
        self.target_label = ctk.CTkLabel(body, text="", anchor="w", justify="left", font=f(11, "bold"),
                                         text_color=("#7C3AED", "#A78BFA"), wraplength=420)
        self.target_label.pack(fill="x", padx=12, pady=(4, 0))
        self.update_targets()

        # 3. 폴더
        section("③ 폴더")
        d = {k: self.cfg.get(k) or v for k, v in self.video_defaults().items()}
        self.video_paths = {}
        for key, label in (("video_dir", "mp4 저장"), ("review_dir", "검사 폴더")):
            r = ctk.CTkFrame(body, fg_color="transparent")
            r.pack(fill="x", padx=12, pady=2)
            ctk.CTkLabel(r, text=label, width=64, anchor="w", font=f(11)).pack(side="left")
            var = self.video_paths[key] = ctk.StringVar(value=d[key])
            ctk.CTkEntry(r, textvariable=var, height=28, corner_radius=8, border_width=0, fg_color=CARD,
                         font=f(10)).pack(side="left", fill="x", expand=True, padx=4)
            ctk.CTkButton(r, text="변경", width=44, height=28, corner_radius=14, font=f(11),
                          command=lambda v=var: v.set(filedialog.askdirectory(parent=win) or v.get()),
                          **chip).pack(side="right")

        # 4. 기준값
        section("④ 기준값", "비슷함: 높이면 정확↑·통과↓ / 캐릭터 확률: 사람·물건 걸러내기 / 간격: 같은 객체 저장 간격(초)")
        r = ctk.CTkFrame(body, fg_color="transparent")
        r.pack(fill="x", padx=12, pady=(4, 0))
        self.video_nums = {}
        for key, label in (("similarity", "비슷함"), ("creature_min", "캐릭터 확률"), ("interval", "간격")):
            ctk.CTkLabel(r, text=label, font=f(11)).pack(side="left", padx=(0, 3))
            var = self.video_nums[key] = ctk.StringVar(value=str(self.cfg[key]))
            ctk.CTkEntry(r, textvariable=var, width=46, height=28, corner_radius=8, border_width=0, fg_color=CARD,
                         font=f(11)).pack(side="left", padx=(0, 10))
        r = ctk.CTkFrame(body, fg_color="transparent")
        r.pack(fill="x", padx=12, pady=(6, 0))
        ctk.CTkLabel(r, text="수집 성향", font=f(11)).pack(side="left", padx=(0, 6))
        self.preset_var = ctk.StringVar(value=self.cfg.get("video_preset", "보통"))
        ctk.CTkSegmentedButton(r, values=list(VIDEO_PRESETS), variable=self.preset_var, font=f(11),
                               command=self.apply_video_preset, selected_color=PINK,
                               selected_hover_color=PINK_HOVER).pack(side="left")
        ctk.CTkLabel(body, anchor="w", justify="left", font=f(10), text_color=SUB, wraplength=420,
                     text="· 많이 수집: 놓치는 사진이 줄지만 다른 캐릭터·물건도 섞여요 (검사 폴더에서 골라내기)\n"
                          "· 보통: 기본값\n"
                          "· 엄격: 확실한 사진만 (놓치는 사진이 많아져요)").pack(fill="x", padx=12)

        # 실행
        r = ctk.CTkFrame(win, fg_color="transparent")
        r.pack(fill="x", padx=12, pady=(6, 0))
        self.video_start_btn = ctk.CTkButton(r, text="▶ 추출 시작", height=34, corner_radius=17, font=f(13, "bold"),
                                             fg_color=("#8B5CF6", "#7C3AED"), hover_color=("#7C4DE6", "#6D28D9"),
                                             command=self.start_video)
        self.video_start_btn.pack(side="left", fill="x", expand=True)
        self.video_dl_btn = ctk.CTkButton(r, text="⬇️ mp4만 받기", width=0, height=34, corner_radius=17, font=f(12),
                                          command=lambda: self.start_video(download_only=True), **chip)
        self.video_dl_btn.pack(side="left", padx=(6, 0))
        self.video_stop_btn = ctk.CTkButton(r, text="■ 중지", width=70, height=34, corner_radius=17, font=f(12),
                                            command=self.stop_video, **chip)
        self.video_stop_btn.pack(side="right", padx=(6, 0))
        self.video_bar = ctk.CTkProgressBar(win, height=8, progress_color=("#8B5CF6", "#7C3AED"))
        self.video_bar.pack(fill="x", padx=12, pady=(8, 0))
        self.video_bar.set(0)
        self.video_log = ctk.CTkTextbox(win, height=110, corner_radius=10, fg_color=CARD, font=f(10))
        self.video_log.pack(fill="x", padx=12, pady=(6, 12))
        self.video_log.insert("end", "\n".join(self.video_log_lines[-200:]))
        self.video_log.see("end")
        self.update_video_buttons()
        for ms in (300, 1000):  # 내용을 다 그린 뒤에도 크기 확인
            win.after(ms, self.video_ensure_size)

    def guess_char(self, path):
        """사진이 어느 캐릭터인지 추측: 부모 폴더 이름 → 파일 이름 → 부모 폴더 이름 그대로"""
        folders = self.folders()
        try:  # 내 폴더 안의 사진이면 캐릭터 폴더 이름 (영상이름 하위 폴더 안에 있어도)
            top = os.path.relpath(path, self.cfg["root"]).split(os.sep)[0]
            if top in folders:
                return top
        except ValueError:
            pass
        parent = os.path.basename(os.path.dirname(path))
        stem = re.sub(r"[\s_\-()\d]+$", "", os.path.splitext(os.path.basename(path))[0])
        for cand in (parent, strip_prefix(parent), stem):
            if cand in folders:
                return cand
        return next((c for c in folders if c in os.path.basename(path)), strip_prefix(parent))

    def add_ref_files(self):
        paths = filedialog.askopenfilenames(parent=self.video_win, title="기준 사진 선택 (여러 장 가능)",
                                            filetypes=[("사진", "*.png *.jpg *.jpeg *.webp *.bmp")])
        have = {p for p, _ in self.ref_items}
        self.ref_items += [(p, self.guess_char(p)) for p in paths if p not in have]
        self.render_refs()

    def add_ref_folder(self):
        folder = filedialog.askdirectory(parent=self.video_win, title="기준 사진 폴더 선택")
        if not folder:
            return
        have = {p for p, _ in self.ref_items}
        for dp, _, fs in os.walk(folder):
            if os.path.basename(dp).startswith(("_", ".")):
                continue
            for fn in sorted(fs):
                p = os.path.join(dp, fn).replace("\\", "/")
                if fn.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")) and p not in have:
                    self.ref_items.append((p, self.guess_char(p)))
        self.render_refs()

    def render_refs(self):
        for w in self.ref_box.winfo_children():
            w.destroy()
        self.update_targets()
        f = self.font
        if not self.ref_items:
            ctk.CTkLabel(self.ref_box, text="기준 사진 없음 (아래 체크를 켜면 캐릭터 폴더 사진을 사용)",
                         font=f(10), text_color=SUB).pack(pady=8)
            return
        self.ref_vars = []
        values = self.folders()
        for i, (path, char) in enumerate(self.ref_items[:200]):  # 너무 많으면 앞 200장만 표시
            row = ctk.CTkFrame(self.ref_box, fg_color="transparent")
            row.pack(fill="x", pady=1)
            try:
                with Image.open(path) as im:
                    thumb = im.convert("RGB")
                    thumb.thumbnail((28, 28))
                img = ctk.CTkImage(thumb, thumb, size=thumb.size)
                ctk.CTkLabel(row, image=img, text="", width=30).pack(side="left")
            except OSError:
                ctk.CTkLabel(row, text="?", width=30).pack(side="left")
            name = os.path.basename(path)
            ctk.CTkLabel(row, text=name if len(name) <= 20 else name[:19] + "…", anchor="w", font=f(10)).pack(
                side="left", fill="x", expand=True, padx=4)
            ctk.CTkButton(row, text="✕", width=24, height=24, corner_radius=12, font=f(10), fg_color="transparent",
                          hover_color=CHIP_HOVER, text_color=SUB,
                          command=lambda i=i: (self.ref_items.pop(i), self.render_refs())).pack(side="right")
            var = ctk.StringVar(value=char)
            var.trace_add("write", lambda *_, i=i, v=var: self.set_ref_char(i, v.get()))
            ctk.CTkComboBox(row, values=values, variable=var, width=110, height=24, font=f(10),
                            dropdown_font=f(11)).pack(side="right", padx=2)
            self.ref_vars.append(var)
        if len(self.ref_items) > 200:
            ctk.CTkLabel(self.ref_box, text=f"… 외 {len(self.ref_items) - 200}장", font=f(10),
                         text_color=SUB).pack()

    def set_ref_char(self, i, char):
        if i < len(self.ref_items):
            self.ref_items[i] = (self.ref_items[i][0], char.strip())
        self.update_targets()

    def update_targets(self):
        """기준 사진 옆 캐릭터 이름 = 분류(저장) 대상 → 창에 표시"""
        if not getattr(self, "target_label", None) or not self.target_label.winfo_exists():
            return
        chars = sorted({c for _, c in self.ref_items if c})
        self.target_label.configure(
            text=f"🎯 분류 대상: {', '.join(chars)}  (이 캐릭터로만 저장, 다른 캐릭터는 저장 안 함)" if chars
            else "🎯 분류 대상: 캐릭터 폴더 전체 (기준 사진을 넣으면 그 캐릭터로만 저장)")

    MAX_URLS = 3

    def add_url_row(self, text=""):
        if len(self.url_entries) >= self.MAX_URLS:
            return
        row = ctk.CTkFrame(self.url_frame, fg_color="transparent")
        row.pack(fill="x", pady=2)
        entry = ctk.CTkEntry(row, height=30, corner_radius=15, border_width=0, fg_color=CARD, font=self.font(11),
                             placeholder_text=f"유튜브 링크 {len(self.url_entries) + 1}")
        entry.pack(side="left", fill="x", expand=True)
        if text:
            entry.insert(0, text)
        chip = dict(fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"))
        plus = ctk.CTkButton(row, text="＋", width=30, height=30, corner_radius=15, font=self.font(13, "bold"),
                             command=self.add_url_row, **chip)
        minus = ctk.CTkButton(row, text="✕", width=30, height=30, corner_radius=15, font=self.font(11),
                              command=lambda: self.remove_url_row(row), **chip)
        minus.pack(side="right", padx=(4, 0))
        plus.pack(side="right", padx=(4, 0))
        self.url_entries.append((row, entry, plus, minus))
        self.update_url_buttons()

    def remove_url_row(self, row):
        if len(self.url_entries) <= 1:
            self.url_entries[0][1].delete(0, "end")
            return
        self.url_entries = [x for x in self.url_entries if x[0] is not row]
        row.destroy()
        self.update_url_buttons()

    def update_url_buttons(self):
        """＋ 는 마지막 줄에만, 3줄이면 숨김 / ✕ 는 2줄 이상일 때만"""
        n = len(self.url_entries)
        for i, (row, entry, plus, minus) in enumerate(self.url_entries):
            entry.configure(placeholder_text=f"유튜브 링크 {i + 1}")
            plus.pack_forget()
            minus.pack_forget()
            if n > 1:
                minus.pack(side="right", padx=(4, 0))
            if i == n - 1 and n < self.MAX_URLS:
                plus.pack(side="right", padx=(4, 0))

    def close_video_window(self):
        self.cfg["video_geom"] = self.video_win.geometry()
        save_config(self.cfg)
        self.video_win.destroy()

    def update_video_files(self):
        n = len(self.video_files)
        self.video_files_label.configure(text=f"내 PC 영상 {n}개 선택됨" if n else "내 PC 영상 없음")

    def add_video_files(self):
        paths = filedialog.askopenfilenames(parent=self.video_win, title="영상 선택",
                                            filetypes=[("영상", "*.mp4 *.mkv *.webm *.mov *.avi *.m4v")])
        self.video_files += [p for p in paths if p not in self.video_files]
        self.update_video_files()

    def video_running(self):
        return getattr(self, "video_proc", None) is not None and self.video_proc.poll() is None

    def update_video_buttons(self):
        if getattr(self, "video_win", None) and self.video_win.winfo_exists():
            running = self.video_running()
            self.video_start_btn.configure(state="disabled" if running else "normal",
                                           text="⏳ 진행 중..." if running else "▶ 추출 시작")
            self.video_dl_btn.configure(state="disabled" if running else "normal")
            self.video_stop_btn.configure(state="normal" if running else "disabled")

    def add_video_log(self, text):
        self.video_log_lines.append(text)
        if getattr(self, "video_win", None) and self.video_win.winfo_exists():
            self.video_log.insert("end", ("\n" if self.video_log.get("1.0", "end").strip() else "") + text)
            self.video_log.see("end")

    def start_video(self, download_only=False):
        if self.video_running():
            return
        urls = [e.get().strip() for _, e, _, _ in self.url_entries if e.get().strip()]
        paths = {k: v.get().strip() for k, v in self.video_paths.items()}
        try:
            nums = {k: float(v.get()) for k, v in self.video_nums.items()}
        except ValueError:
            messagebox.showerror("입력 오류", "기준값은 숫자로 입력하세요.", parent=self.video_win)
            return
        defaults = self.video_defaults()
        paths = {k: v or defaults[k] for k, v in paths.items()}  # 빈칸이면 기본 폴더
        if download_only and not urls:
            messagebox.showinfo("안내", "받을 유튜브 링크를 넣어 주세요.", parent=self.video_win)
            return
        if not urls and not self.video_files:
            messagebox.showinfo("안내", "유튜브 링크나 내 PC 영상을 넣어 주세요.", parent=self.video_win)
            return
        refs = [(p, c) for p, c in self.ref_items if c]
        if not download_only:
            if not refs and not self.use_char_var.get():
                messagebox.showinfo("안내", "기준 사진을 넣거나 '내 캐릭터 폴더 사진도 기준으로 사용'을 켜 주세요.",
                                    parent=self.video_win)
                return
            root_n = os.path.normcase(os.path.abspath(self.cfg["root"]))
            review_n = os.path.normcase(os.path.abspath(paths["review_dir"]))
            if any(review_n == os.path.normcase(os.path.abspath(os.path.join(self.cfg["root"], c)))
                   or review_n.startswith(os.path.normcase(os.path.abspath(os.path.join(self.cfg["root"], c))) + os.sep)
                   for c in self.folders()) or review_n == root_n:
                messagebox.showwarning("안내", "검사 폴더가 캐릭터 폴더 안에 있어요.\n통과 못 한 사진이 섞이지 않게 "
                                             f"다른 폴더를 고르세요.\n(추천: {defaults['review_dir']})",
                                       parent=self.video_win)
                self.video_paths["review_dir"].set(defaults["review_dir"])
                return
        self.video_review_dir = paths["review_dir"]
        self.cfg.update(paths, **nums, use_char_folders=self.use_char_var.get(), refs=self.ref_items)
        save_config(self.cfg)
        job = {**paths, **nums, "urls": urls, "videos": [] if download_only else list(self.video_files),
               "root": self.cfg["root"], "refs": refs, "download_only": download_only,
               "use_char_folders": self.use_char_var.get(), "confidence": self.cfg.get("confidence", 0.25),
               "margin": self.cfg.get("margin", 0.01),
               "min_size": self.cfg.get("min_size", 128)}  # 작은 사진은 학습용으로 부족해 저장 안 함
        job_path = os.path.join(HERE, "video_job.json")
        with open(job_path, "w", encoding="utf-8") as fp:
            json.dump(job, fp, ensure_ascii=False)
        exe = os.path.join(os.path.dirname(sys.executable), "python.exe")
        exe = exe if os.path.exists(exe) else sys.executable
        worker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "video_worker.py")
        self.video_errors = []
        self.video_proc = subprocess.Popen(
            [exe, "-u", worker, job_path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        proc = self.video_proc

        def reader():
            for line in proc.stdout:
                self.bg_results.put(("video", line.rstrip("\n")))
            self.bg_results.put(("video_exit", proc.wait()))
        threading.Thread(target=reader, daemon=True).start()
        self.video_bar.set(0)
        self.add_video_log(f"— 시작: 링크 {len(urls)}개 · 내 PC 영상 {len(self.video_files)}개 —")
        self.set_status("🎬 영상 추출 중...", "#8B5CF6")
        self.update_video_buttons()

    def apply_video_preset(self, name):
        """수집 성향 버튼 → 기준값 채우기"""
        sim, creature, interval, margin, min_size = VIDEO_PRESETS[name]
        self.video_nums["similarity"].set(str(sim))
        self.video_nums["creature_min"].set(str(creature))
        self.video_nums["interval"].set(str(interval))
        self.cfg.update(video_preset=name, margin=margin, min_size=min_size)
        save_config(self.cfg)

    def handle_video_line(self, line):
        try:
            msg = json.loads(line)
        except ValueError:  # 모델 라이브러리의 일반 출력은 오류일 때만 보여줌
            self.video_errors = (getattr(self, "video_errors", []) + [line])[-15:]
            return
        if msg["type"] == "result":
            self.add_result(msg["label"], msg["folder"], msg.get("count"))
        elif msg["type"] == "log":
            self.add_video_log(msg["msg"])
        elif msg["type"] == "progress":
            ratio = msg["frame"] / msg["total"] if msg["total"] else 0
            if getattr(self, "video_win", None) and self.video_win.winfo_exists():
                self.video_bar.set(min(1, ratio))
            self.set_status(f"🎬 통과 {msg['passed']}장 · 검사 {msg['review']}장  (클릭: 검사 폴더 열기)", "#8B5CF6",
                            open_dir=msg.get("review_folder") or getattr(self, "video_review_dir", None))
            self.show_bar(ratio)
        elif msg["type"] == "done":
            self.add_video_log(("🎉 " if msg["ok"] else "⚠️ ") + msg["msg"])
            self.video_done_msg = msg["msg"]

    def video_finished(self, code):
        msg = getattr(self, "video_done_msg", None)
        self.video_done_msg = None
        if msg is None:
            if code not in (0, None) and getattr(self, "video_stopped", False):
                self.add_video_log("■ 중지했어요. 이미 저장된 사진은 그대로 있어요.")
                msg = "영상 추출 중지"
            else:
                self.add_video_log("⚠️ 오류로 멈췄어요:\n" + "\n".join(getattr(self, "video_errors", [])[-8:]))
                msg = "영상 추출 오류 (창의 기록 확인)"
        stopped = getattr(self, "video_stopped", False)
        self.video_stopped = False
        self.video_proc = None
        self.set_status(f"🎬 {msg}", "#2FBF71")
        if not stopped:
            self.notify_done("영상 추출 끝", msg, ok="오류" not in msg)
        self.refresh_all()
        self.update_video_buttons()
        if getattr(self, "video_win", None) and self.video_win.winfo_exists():
            self.video_bar.set(1)

    # ---------- 검색으로 사진 모으기 (네이버 검색 API) ----------
    def open_search_window(self):
        if not os.path.isdir(self.cfg["root"]):
            messagebox.showinfo("안내", "먼저 [내 폴더]를 선택하세요.")
            return
        if getattr(self, "search_win", None) and self.search_win.winfo_exists():
            self.search_win.lift()
            return
        win = self.search_win = ctk.CTkToplevel(self.root)
        win.title("검색으로 사진 모으기")
        geom = self.fit_window(self.root, 520, 900) + f"+{self.root.winfo_x() + 40}+{self.root.winfo_y()}"
        win.geometry(geom)
        win.minsize(460, 520)
        win.configure(fg_color=BG)
        win.attributes("-topmost", self.cfg["topmost"])
        win.protocol("WM_DELETE_WINDOW", self.close_search_window)
        win.after(150, lambda: (win.lift(), win.focus_force()))
        f = self.font
        chip = dict(fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"))
        body = ctk.CTkScrollableFrame(win, fg_color="transparent")
        body.pack(fill="both", expand=True)

        def section(title, hint=""):
            ctk.CTkLabel(body, text=title, anchor="w", font=f(12, "bold")).pack(fill="x", padx=12, pady=(10, 0))
            if hint:
                ctk.CTkLabel(body, text=hint, anchor="w", justify="left", font=f(10), text_color=SUB,
                             wraplength=390).pack(fill="x", padx=12)

        # 1. 네이버 API 키
        section("① 네이버 API 키", "developers.naver.com 에서 애플리케이션을 등록하면 받는 값이에요. "
                                f"한 번 저장하면 {NAVER_KEY_DAYS}일 동안 다시 넣지 않아도 돼요.")
        self.naver_box = ctk.CTkFrame(body, fg_color="transparent")
        self.naver_box.pack(fill="x", padx=0, pady=0)
        self.render_naver()

        # 2. 검색어
        section("② 검색어", "검색어마다 저장할 캐릭터 폴더를 고르세요. 여러 캐릭터는 아래 [캐릭터 여러 개로 채우기]로 한 번에.")
        # 한 번에 바꾸기 도구
        tool = ctk.CTkFrame(body, fg_color=CARD, corner_radius=12)
        tool.pack(fill="x", padx=12, pady=(4, 0))
        r = ctk.CTkFrame(tool, fg_color="transparent")
        r.pack(fill="x", padx=8, pady=(8, 2))
        ctk.CTkLabel(r, text="검색어 틀", width=64, anchor="w", font=f(11)).pack(side="left")
        self.template_var = ctk.StringVar(value=self.cfg.get("search_template", "{핑} 인형"))
        ctk.CTkEntry(r, textvariable=self.template_var, height=28, corner_radius=8, border_width=0,
                     fg_color=BG, font=f(11)).pack(side="left", fill="x", expand=True, padx=4)
        ctk.CTkButton(r, text="모든 줄에 적용", width=0, height=28, corner_radius=14, font=f(11),
                      command=self.apply_template_all, **chip).pack(side="right")
        ctk.CTkLabel(tool, text="{핑} 자리에 각 줄의 캐릭터 이름이 들어가요. 예: {핑} 인형 → 하츄핑 인형, 샤샤핑 인형",
                     anchor="w", font=f(10), text_color=SUB, wraplength=440, justify="left").pack(fill="x", padx=10)
        r = ctk.CTkFrame(tool, fg_color="transparent")
        r.pack(fill="x", padx=8, pady=(4, 2))
        ctk.CTkLabel(r, text="폴더 한 번에", width=64, anchor="w", font=f(11)).pack(side="left")
        self.bulk_folder_var = ctk.StringVar(value="")
        self.bulk_combo = ctk.CTkComboBox(r, values=self.folders(), variable=self.bulk_folder_var, height=28,
                                          font=f(10), dropdown_font=f(11))
        self.bulk_combo.pack(side="left", fill="x", expand=True, padx=4)
        ctk.CTkButton(r, text="모든 줄에 적용", width=0, height=28, corner_radius=14, font=f(11),
                      command=self.apply_folder_all, **chip).pack(side="right")
        r = ctk.CTkFrame(tool, fg_color="transparent")
        r.pack(fill="x", padx=8, pady=(4, 8))
        ctk.CTkButton(r, text="📋 캐릭터 여러 개로 채우기", width=0, height=28, corner_radius=14, font=f(11, "bold"),
                      fg_color=PINK, hover_color=PINK_HOVER, command=self.pick_chars_for_search).pack(side="left")
        ctk.CTkButton(r, text="모두 비우기", width=0, height=28, corner_radius=14, font=f(11),
                      command=self.clear_query_rows, **chip).pack(side="left", padx=4)
        ctk.CTkButton(r, text="📁 드라이브 폴더 만들기", width=0, height=28, corner_radius=14, font=f(11),
                      command=self.make_drive_folders, **chip).pack(side="right")
        self.query_count_label = ctk.CTkLabel(body, text="", anchor="w", font=f(10), text_color=SUB)
        self.query_count_label.pack(fill="x", padx=12, pady=(4, 0))
        self.query_frame = ctk.CTkFrame(body, fg_color="transparent")
        self.query_frame.pack(fill="x", padx=12, pady=(4, 0))
        self.query_rows, self.query_combos = [], []
        for q, c in (self.cfg["search_queries"] or [["", ""]])[:self.MAX_QUERIES]:
            self.add_query_row(q, c)

        # 3. 모을 장수 · 걸러내기
        section("③ 모으는 방법")
        r = ctk.CTkFrame(body, fg_color="transparent")
        r.pack(fill="x", padx=12, pady=(4, 0))
        ctk.CTkLabel(r, text="검색어당 장수", width=90, anchor="w", font=f(11)).pack(side="left")
        self.search_count_var = ctk.StringVar(value=str(self.cfg["search_count"]))
        ctk.CTkEntry(r, textvariable=self.search_count_var, width=70, height=28, corner_radius=8, border_width=0,
                     fg_color=CARD, font=f(11)).pack(side="left", padx=4)
        ctk.CTkLabel(r, text="(출처마다, 최대 1000장)", anchor="w", font=f(10),
                     text_color=SUB).pack(side="left")
        r = ctk.CTkFrame(body, fg_color="transparent")
        r.pack(fill="x", padx=12, pady=(6, 0))
        ctk.CTkLabel(r, text="어디서", width=90, anchor="w", font=f(11)).pack(side="left")
        saved = self.cfg.get("search_sources") or ["image"]
        self.source_vars = {}
        for key, label in (("image", "이미지 검색"), ("blog", "블로그 글 사진")):
            v = self.source_vars[key] = ctk.BooleanVar(value=key in saved)
            ctk.CTkCheckBox(r, text=label, variable=v, font=f(11), checkbox_width=18, checkbox_height=18,
                            fg_color=PINK, hover_color=PINK_HOVER).pack(side="left", padx=(4, 8))
        ctk.CTkLabel(body, text="· 블로그는 검색된 글 본문의 사진을 받아요 (글 하나당 최대 10장). "
                                "카페 글 사진은 로그인해야 보여서 지원하지 않아요.",
                     anchor="w", justify="left", font=f(10), text_color=SUB, wraplength=440).pack(fill="x", padx=12)
        self.search_filter_var = ctk.BooleanVar(value=self.cfg["search_filter"])
        ctk.CTkCheckBox(body, text="기준 사진으로 걸러내기 (영상 추출과 같은 방식 · 영상추출 설치 필요)",
                        variable=self.search_filter_var, font=f(11), checkbox_width=18, checkbox_height=18,
                        fg_color=PINK, hover_color=PINK_HOVER).pack(anchor="w", padx=12, pady=(6, 0))
        ctk.CTkLabel(body, anchor="w", justify="left", font=f(10), text_color=SUB, wraplength=420,
                     text=("· 켜면: 검색 결과 중 그 캐릭터가 맞는 사진만 캐릭터 폴더로, 나머지는 검사 폴더로\n"
                           "· 끄면: 받은 사진을 모두 캐릭터 폴더로 (직접 골라내야 해요)\n"
                           "· 기준 사진은 [🎬 영상에서 캐릭터 추출] 창에서 넣은 사진을 그대로 사용해요.\n"
                           "· 저작권이 있는 사진이 섞일 수 있어요. 팀 내부 학습용으로만 쓰세요.")).pack(fill="x", padx=12)

        # 4. 시작
        r = ctk.CTkFrame(body, fg_color="transparent")
        r.pack(fill="x", padx=12, pady=(10, 4))
        self.search_btn = ctk.CTkButton(r, text="🔍 모으기 시작", width=0, height=34, corner_radius=17,
                                        font=f(12, "bold"), fg_color=("#2FBF71", "#249B5B"),
                                        hover_color=("#28A863", "#1E8049"), command=self.start_search)
        self.search_btn.pack(side="left", fill="x", expand=True)
        self.search_stop_btn = ctk.CTkButton(r, text="■ 중지", width=70, height=34, corner_radius=17, font=f(12),
                                             command=self.stop_search, **chip)
        self.search_stop_btn.pack(side="right", padx=(6, 0))
        self.search_bar = ctk.CTkProgressBar(win, height=8, progress_color=("#2FBF71", "#249B5B"))
        self.search_bar.pack(fill="x", padx=12, pady=(8, 0))
        self.search_bar.set(0)
        self.search_log = ctk.CTkTextbox(win, height=110, corner_radius=10, fg_color=CARD, font=f(10))
        self.search_log.pack(fill="x", padx=12, pady=(6, 12))
        self.search_log_lines = getattr(self, "search_log_lines", [])
        self.search_log.insert("end", "\n".join(self.search_log_lines[-200:]))
        self.search_log.see("end")
        self.update_search_buttons()
        for ms in (300, 1000):
            win.after(ms, lambda: win.winfo_exists() and win.geometry(geom))

    # ---------- 네이버 API 키 (로그인처럼 저장) ----------
    def naver_days_left(self):
        """저장된 키의 남은 날짜 (없거나 만료면 0)"""
        if not (self.cfg["naver_id"] and self.cfg["naver_secret"]):
            return 0
        left = NAVER_KEY_DAYS - (time.time() - self.cfg.get("naver_saved_at", 0)) / 86400
        return max(0, int(left + 0.5))

    def render_naver(self, edit=False):
        """키가 저장돼 있으면 '저장됨' 표시, 없으면(또는 '키 바꾸기') 입력칸"""
        box = self.naver_box
        for w in box.winfo_children():
            w.destroy()
        f = self.font
        chip = dict(fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"))
        left = 0 if edit else self.naver_days_left()
        if left:
            r = ctk.CTkFrame(box, fg_color=CARD, corner_radius=10)
            r.pack(fill="x", padx=12, pady=4)
            cid = self.cfg["naver_id"]
            ctk.CTkLabel(r, text=f"🔑 저장됨 · ID {cid[:4]}{'•' * max(0, len(cid) - 4)} · {left}일 남음",
                         anchor="w", font=f(11)).pack(side="left", padx=10, pady=8)
            ctk.CTkButton(r, text="키 지우기", width=0, height=26, corner_radius=13, font=f(11),
                          command=self.clear_naver_key, **chip).pack(side="right", padx=6)
            ctk.CTkButton(r, text="키 검사", width=0, height=26, corner_radius=13, font=f(11),
                          command=self.test_naver_key, **chip).pack(side="right", padx=(0, 6))
            ctk.CTkButton(r, text="키 바꾸기", width=0, height=26, corner_radius=13, font=f(11),
                          command=lambda: self.render_naver(edit=True), **chip).pack(side="right")
            return
        self.naver_vars = {}
        for key, label in (("naver_id", "Client ID"), ("naver_secret", "Client Secret")):
            r = ctk.CTkFrame(box, fg_color="transparent")
            r.pack(fill="x", padx=12, pady=2)
            ctk.CTkLabel(r, text=label, width=90, anchor="w", font=f(11)).pack(side="left")
            var = self.naver_vars[key] = ctk.StringVar(value="")
            ctk.CTkEntry(r, textvariable=var, height=28, corner_radius=8, border_width=0, fg_color=CARD,
                         show="•" if key.endswith("secret") else "", font=f(10)).pack(side="left", fill="x",
                                                                                      expand=True, padx=4)
        r = ctk.CTkFrame(box, fg_color="transparent")
        r.pack(fill="x", padx=12, pady=(2, 0))
        ctk.CTkButton(r, text="🔑 키 저장", width=0, height=26, corner_radius=13, font=f(11, "bold"),
                      fg_color=PINK, hover_color=PINK_HOVER, command=self.save_naver_key).pack(side="right")

    def save_naver_key(self, check=True):
        cid = self.naver_vars["naver_id"].get().strip()
        secret = self.naver_vars["naver_secret"].get().strip()
        if not cid or not secret:
            messagebox.showinfo("안내", "Client ID와 Client Secret을 모두 넣어 주세요.", parent=self.search_win)
            return
        if check:  # 실제로 한 번 검색해 보고 키가 맞는지 확인
            self.set_status("🔑 네이버 키 확인 중...", "#F5A524")
            self.root.update_idletasks()
            ok, msg = naver_check(cid, secret)
            if not ok:
                self.set_status("🔑 네이버 키 확인 실패", "#FF5C5C")
                messagebox.showerror("키 오류", msg, parent=self.search_win)
                return
        self.cfg.update(naver_id=cid, naver_secret=secret, naver_saved_at=time.time())
        save_config(self.cfg)
        self.render_naver()
        self.set_status(f"🔑 네이버 API 키를 저장했어요 ({NAVER_KEY_DAYS}일간 유지)", "#2FBF71")

    def test_naver_key(self):
        self.set_status("🔑 네이버 키 확인 중...", "#F5A524")
        self.root.update_idletasks()
        ok, msg = naver_check(self.cfg["naver_id"], self.cfg["naver_secret"])
        parent = getattr(self, "search_win", None) or self.root
        (messagebox.showinfo if ok else messagebox.showerror)("키 검사", msg, parent=parent)
        self.set_status("🔑 네이버 키 정상" if ok else "🔑 네이버 키 오류", "#2FBF71" if ok else "#FF5C5C")

    def clear_naver_key(self):
        self.cfg.update(naver_id="", naver_secret="", naver_saved_at=0)
        save_config(self.cfg)
        self.render_naver()

    MAX_QUERIES = 100

    def pick_chars_for_search(self):
        """캐릭터 여러 개를 골라 '검색어 틀'로 검색어 줄을 한 번에 만들기"""
        win = ctk.CTkToplevel(self.search_win)
        win.title("캐릭터 고르기")
        win.geometry(self.fit_window(self.search_win, 320, 560) + f"+{self.search_win.winfo_x() + 60}+{self.search_win.winfo_y() + 60}")
        win.configure(fg_color=BG)
        win.attributes("-topmost", True)
        f = self.font
        ctk.CTkLabel(win, text=f"검색어 틀: {self.template_var.get()}", font=f(12, "bold")).pack(anchor="w", padx=12,
                                                                                            pady=(10, 0))
        all_var = ctk.BooleanVar(value=False)
        vars_ = {}
        ctk.CTkCheckBox(win, text="전체 선택", variable=all_var, font=f(12, "bold"), checkbox_width=18,
                        checkbox_height=18, fg_color=PINK, hover_color=PINK_HOVER,
                        command=lambda: [v.set(all_var.get()) for v in vars_.values()]).pack(anchor="w", padx=14, pady=6)
        box = ctk.CTkScrollableFrame(win, fg_color=CARD, corner_radius=12)
        box.pack(fill="both", expand=True, padx=10)
        for d in self.folders():
            v = vars_[d] = ctk.BooleanVar(value=False)
            ctk.CTkCheckBox(box, text=d, variable=v, font=f(11), checkbox_width=18, checkbox_height=18,
                            fg_color=PINK, hover_color=PINK_HOVER).pack(anchor="w", padx=8, pady=2)

        def add():
            chosen = [d for d, v in vars_.items() if v.get()]
            win.destroy()
            if not chosen:
                return
            if len(self.query_rows) == 1 and not self.query_rows[0][1].get().strip():
                self.clear_query_rows(keep_one=False)
            for d in chosen:
                self.add_query_row(self.fill_template(d), d)

        ctk.CTkButton(win, text="검색어 줄 만들기", height=34, corner_radius=17, font=f(12, "bold"), fg_color=PINK,
                      hover_color=PINK_HOVER, command=add).pack(fill="x", padx=12, pady=10)

    def fill_template(self, folder):
        tmpl = self.template_var.get().strip() or "{핑}"
        name = strip_prefix(folder)
        return tmpl.replace("{핑}", name) if "{핑}" in tmpl else f"{name} {tmpl}"

    def apply_template_all(self):
        """검색어 틀을 모든 줄에 적용 (각 줄의 캐릭터 이름으로)"""
        self.cfg["search_template"] = self.template_var.get().strip()
        save_config(self.cfg)
        for _, entry, var, _, _ in self.query_rows:
            if var.get().strip():
                entry.delete(0, "end")
                entry.insert(0, self.fill_template(var.get().strip()))

    def apply_folder_all(self):
        """모든 줄의 저장 폴더를 한 번에 바꾸기"""
        name = self.bulk_folder_var.get().strip()
        if name not in self.folders():
            messagebox.showinfo("안내", "목록에 있는 폴더를 고르세요.", parent=self.search_win)
            return
        for _, _, var, _, _ in self.query_rows:
            var.set(name)

    def clear_query_rows(self, keep_one=True):
        for row, *_ in list(self.query_rows):
            row.destroy()
        self.query_rows.clear()
        if keep_one:
            self.add_query_row()
        self.update_query_buttons()

    def add_query_row(self, query="", char=""):
        if len(self.query_rows) >= self.MAX_QUERIES:
            return
        f = self.font
        chip = dict(fg_color=CHIP, hover_color=CHIP_HOVER, text_color=("#333", "#EEE"))
        row = ctk.CTkFrame(self.query_frame, fg_color="transparent")
        row.pack(fill="x", pady=2)
        entry = ctk.CTkEntry(row, height=30, corner_radius=15, border_width=0, fg_color=CARD, font=f(11),
                             placeholder_text=f"검색어 {len(self.query_rows) + 1} (예: 하츄핑)")
        entry.pack(side="left", fill="x", expand=True)
        if query:
            entry.insert(0, query)
        folders = self.folders()
        var = ctk.StringVar(value=char if char in folders else (folders[0] if folders else ""))
        combo = ctk.CTkComboBox(row, values=folders, variable=var, width=110, height=30, font=f(10),
                                dropdown_font=f(11))
        combo.pack(side="left", padx=4)
        ctk.CTkButton(row, text="📁＋", width=38, height=30, corner_radius=15, font=f(11),
                      command=lambda e=entry, v=var: self.new_char_folder(v, e.get().strip()),
                      **chip).pack(side="left")
        self.query_combos = getattr(self, "query_combos", []) + [(combo, var)]
        plus = ctk.CTkButton(row, text="＋", width=30, height=30, corner_radius=15, font=f(13, "bold"),
                             command=lambda: self.add_query_row(), **chip)
        minus = ctk.CTkButton(row, text="✕", width=30, height=30, corner_radius=15, font=f(11),
                              command=lambda: self.remove_query_row(row), **chip)
        minus.pack(side="right", padx=(4, 0))
        plus.pack(side="right", padx=(4, 0))
        self.query_rows.append((row, entry, var, plus, minus))
        self.update_query_buttons()

    def new_char_folder(self, var=None, suggest=""):
        """검색어 줄의 📁＋ : 캐릭터 폴더를 새로 만들고 그 폴더를 고름"""
        dlg = ctk.CTkInputDialog(text="만들 캐릭터 폴더 이름", title="새 폴더")
        if suggest:  # 검색어를 기본값으로 넣어 줌
            dlg.after(120, lambda: [e.insert(0, suggest) for e in dlg.winfo_children()[0].winfo_children()
                                    if isinstance(e, ctk.CTkEntry)])
        name = (dlg.get_input() or "").strip()
        if not name:
            return
        if name.startswith(("_", ".")) or any(c in name for c in '\\/:*?"<>|'):
            messagebox.showwarning("안내", "폴더 이름에 \\ / : * ? \" < > | 를 쓸 수 없고,\n_ 나 . 으로 시작할 수 없어요.",
                                   parent=getattr(self, "search_win", None) or self.root)
            return
        os.makedirs(os.path.join(self.cfg["root"], name), exist_ok=True)
        self.refresh_all()
        self.refresh_query_folders()
        if var is not None:
            var.set(name)

    def refresh_query_folders(self):
        """검색어 줄의 캐릭터 목록 새로고침"""
        folders = self.folders()
        try:
            self.bulk_combo.configure(values=folders)
        except Exception:  # noqa: BLE001  검색 창이 닫힌 뒤
            pass
        for combo, var in getattr(self, "query_combos", []):
            try:
                combo.configure(values=folders)
            except Exception:  # noqa: BLE001  창이 닫힌 뒤
                pass

    def match_drive_names(self):
        """내 PC 캐릭터 폴더 이름을 드라이브와 똑같이 (예: 하츄핑 -> 0.1하츄핑)"""
        if not self.need_drive():
            return
        dirs = drive_dirs(self.cfg["drive_root"])  # {'하츄핑': '0.1하츄핑'}
        pairs = [(d, dirs[strip_prefix(d)]) for d in self.folders()
                 if strip_prefix(d) in dirs and d != dirs[strip_prefix(d)]]
        parent = getattr(self, "push_win", None) or self.root
        if not pairs:
            messagebox.showinfo("안내", "이미 드라이브와 폴더 이름이 같아요.", parent=parent)
            return
        preview = "\n".join(f"· {a} → {b}" for a, b in pairs[:15]) + ("\n…" if len(pairs) > 15 else "")
        if not messagebox.askyesno("폴더명 맞추기",
                                   f"내 PC 폴더 {len(pairs)}개의 이름을 드라이브와 똑같이 바꿀까요?\n\n{preview}\n\n"
                                   "※ 사진 파일 이름은 그대로 '캐릭터_001' 형식을 씁니다.", parent=parent):
            return
        done, fail = 0, []
        for old, new in pairs:
            try:
                os.rename(os.path.join(self.cfg["root"], old), os.path.join(self.cfg["root"], new))
                done += 1
                self.cfg["recent"] = [new if x == old else x for x in self.cfg["recent"]]
                if self.pinned == old:
                    self.pinned = new
            except OSError as e:
                fail.append(f"{old}: {e}")
        save_config(self.cfg)
        self.hashes = None  # 경로가 바뀌었으니 지문 다시 확인
        self.refresh_all()
        self.start_scan()
        self.set_status(f"📁 폴더 {done}개 이름을 드라이브와 맞췄어요", "#2FBF71")
        if fail:
            messagebox.showwarning("일부 실패", "다음 폴더는 바꾸지 못했어요 (탐색기에서 열려 있는지 확인):\n"
                                   + "\n".join(fail[:5]), parent=parent)

    def make_drive_folders(self):
        """드라이브에는 있고 내 PC에는 없는 캐릭터 폴더를 한 번에 만들기"""
        if not self.need_drive():
            return
        have = set(self.folders())
        missing = sorted(n for n in drive_dirs(self.cfg["drive_root"]) if n not in have)
        parent = getattr(self, "search_win", None) or self.root
        if not missing:
            messagebox.showinfo("안내", "드라이브에 있는 폴더는 내 PC에 모두 있어요.", parent=parent)
            return
        if not messagebox.askyesno("새 폴더", f"내 PC에 없는 폴더 {len(missing)}개를 만들까요?\n\n"
                                            + ", ".join(missing[:20]) + (" 외" if len(missing) > 20 else ""),
                                   parent=parent):
            return
        for n in missing:
            os.makedirs(os.path.join(self.cfg["root"], n), exist_ok=True)
        self.refresh_all()
        self.refresh_query_folders()
        self.set_status(f"📁 폴더 {len(missing)}개를 만들었어요", "#2FBF71")

    def remove_query_row(self, row):
        for i, item in enumerate(self.query_rows):
            if item[0] is row:
                item[0].destroy()
                self.query_rows.pop(i)
                break
        if not self.query_rows:
            self.add_query_row()
        self.update_query_buttons()

    def update_query_buttons(self):
        n = len(self.query_rows)
        for i, (row, entry, var, plus, minus) in enumerate(self.query_rows):
            plus.pack_forget()
            minus.pack_forget()
            if n > 1:
                minus.pack(side="right", padx=(4, 0))
            if i == n - 1 and n < self.MAX_QUERIES:
                plus.pack(side="right", padx=(4, 0))
        if getattr(self, "query_count_label", None) and self.query_count_label.winfo_exists():
            self.query_count_label.configure(text=f"검색어 {n}줄")

    def close_search_window(self):
        if self.search_running() and not messagebox.askyesno(
                "확인", "검색으로 사진을 모으는 중이에요. 창을 닫으면 중지돼요. 닫을까요?", parent=self.search_win):
            return
        self.stop_search()
        self.search_win.destroy()

    def search_running(self):
        return getattr(self, "search_proc", None) is not None and self.search_proc.poll() is None

    def update_search_buttons(self):
        if not (getattr(self, "search_win", None) and self.search_win.winfo_exists()):
            return
        running = self.search_running()
        self.search_btn.configure(state="disabled" if running else "normal",
                                  text="모으는 중..." if running else "🔍 모으기 시작")
        self.search_stop_btn.configure(state="normal" if running else "disabled")

    def add_search_log(self, text):
        self.search_log_lines = (getattr(self, "search_log_lines", []) + [text])[-400:]
        if getattr(self, "search_win", None) and self.search_win.winfo_exists():
            self.search_log.insert("end", text + "\n")
            self.search_log.see("end")

    def start_search(self):
        if not self.naver_days_left():  # 저장된 키가 없거나 기간이 지남 → 입력칸에 있는 값으로 저장
            if getattr(self, "naver_vars", None) and all(v.get().strip() for v in self.naver_vars.values()):
                self.save_naver_key()
            else:
                messagebox.showinfo("안내", "네이버 Client ID와 Client Secret을 넣고 [🔑 키 저장]을 눌러 주세요.",
                                    parent=self.search_win)
                return
        cid, secret = self.cfg["naver_id"], self.cfg["naver_secret"]
        jobs = [{"query": e.get().strip(), "char": v.get().strip()}
                for _, e, v, _, _ in self.query_rows if e.get().strip() and v.get().strip()]
        if not jobs:
            messagebox.showinfo("안내", "검색어와 저장할 캐릭터를 고르세요.", parent=self.search_win)
            return
        try:
            count = max(1, min(1000, int(float(self.search_count_var.get()))))
        except ValueError:
            messagebox.showerror("입력 오류", "장수는 숫자로 입력하세요.", parent=self.search_win)
            return
        sources = [k for k, v in self.source_vars.items() if v.get()]
        if not sources:
            messagebox.showinfo("안내", "어디서 모을지(이미지 검색·블로그) 하나 이상 고르세요.", parent=self.search_win)
            return
        use_clip = bool(self.search_filter_var.get())
        refs = [(p, c) for p, c in self.cfg["refs"] if c and os.path.isfile(p)]
        if use_clip and not refs and not self.cfg["use_char_folders"]:
            messagebox.showinfo("안내", "걸러내려면 기준 사진이 필요해요.\n"
                                        "[🎬 영상에서 캐릭터 추출] 창에서 기준 사진을 넣어 주세요.", parent=self.search_win)
            return
        review = self.cfg.get("review_dir") or self.video_defaults()["review_dir"]
        self.cfg.update(search_count=count, search_filter=use_clip, search_sources=sources,
                        search_template=self.template_var.get().strip(),
                        search_queries=[[j["query"], j["char"]] for j in jobs])
        save_config(self.cfg)
        job = {"client_id": cid, "secret": secret, "root": self.cfg["root"], "review_dir": review, "jobs": jobs,
               "sources": sources,
               "count": count, "use_clip": use_clip, "refs": refs, "use_char_folders": self.cfg["use_char_folders"],
               "similarity": self.cfg["similarity"], "creature_min": self.cfg["creature_min"], "margin": 0.01,
               "min_size": 128}
        job_path = os.path.join(HERE, "search_job.json")
        with open(job_path, "w", encoding="utf-8") as fp:
            json.dump(job, fp, ensure_ascii=False)
        exe = os.path.join(os.path.dirname(sys.executable), "python.exe")
        exe = exe if os.path.exists(exe) else sys.executable
        worker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "search_worker.py")
        self.search_errors = []
        self.search_proc = subprocess.Popen(
            [exe, "-u", worker, job_path], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        proc = self.search_proc

        def reader():
            for line in proc.stdout:
                self.bg_results.put(("search", line.rstrip("\n")))
            self.bg_results.put(("search_exit", proc.wait()))
        threading.Thread(target=reader, daemon=True).start()
        self.search_bar.set(0)
        self.add_search_log(f"— 시작: 검색어 {len(jobs)}개 · 검색어당 {count}장 —")
        self.set_status("🔍 검색으로 사진 모으는 중...", "#2FBF71")
        self.update_search_buttons()

    def handle_search_line(self, line):
        try:
            msg = json.loads(line)
        except ValueError:
            self.search_errors = (getattr(self, "search_errors", []) + [line])[-15:]
            return
        if msg["type"] == "result":
            self.add_result(msg["label"], msg["folder"], msg.get("count"))
        elif msg["type"] == "log":
            self.add_search_log(msg["msg"])
        elif msg["type"] == "progress":
            ratio = msg["frame"] / msg["total"] if msg["total"] else 0
            if getattr(self, "search_win", None) and self.search_win.winfo_exists():
                self.search_bar.set(min(1, ratio))
            self.set_status(f"🔍 {msg['query']} · 저장 {msg['passed']}장 · 검사 {msg['review']}장", "#2FBF71",
                            open_dir=msg.get("review_folder"))
            self.show_bar(ratio)
        elif msg["type"] == "done":
            self.add_search_log(("🎉 " if msg["ok"] else "⚠️ ") + msg["msg"])
            self.search_done_msg = msg["msg"]

    def search_finished(self, code):
        msg = getattr(self, "search_done_msg", None)
        self.search_done_msg = None
        if msg is None:
            if getattr(self, "search_stopped", False):
                self.add_search_log("■ 중지했어요. 이미 받은 사진은 그대로 있어요.")
                msg = "검색 수집 중지"
            else:
                self.add_search_log("⚠️ 오류로 멈췄어요:\n" + "\n".join(getattr(self, "search_errors", [])[-8:]))
                msg = "검색 수집 오류 (창의 기록 확인)"
        stopped = getattr(self, "search_stopped", False)
        self.search_stopped = False
        self.search_proc = None
        self.set_status(f"🔍 {msg}", "#2FBF71")
        if not stopped:
            self.notify_done("검색 수집 끝", msg, ok="오류" not in msg)
        self.refresh_all()
        self.update_search_buttons()
        if getattr(self, "search_win", None) and self.search_win.winfo_exists():
            self.search_bar.set(1)

    def stop_search(self):
        if self.search_running():
            self.search_stopped = True
            self.search_proc.terminate()

    def stop_video(self):
        if self.video_running():
            self.video_stopped = True
            self.video_proc.terminate()

    def save_window(self):
        self.cfg["main_geom"] = self.root.geometry()
        if getattr(self, "video_win", None) and self.video_win.winfo_exists():
            self.cfg["video_geom"] = self.video_win.geometry()
        save_config(self.cfg)

    def restart(self):
        """🔄 툴을 새로 시작 (코드 업데이트·폴더 변경 반영)"""
        if self.busy or self.video_running():
            messagebox.showinfo("새로고침", "푸시·정리·영상 추출이 끝난 뒤에 눌러 주세요.")
            return
        self.save_window()
        exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        subprocess.Popen([exe if os.path.exists(exe) else sys.executable, os.path.abspath(__file__)],
                         cwd=os.path.dirname(os.path.abspath(__file__)))
        self.root.destroy()

    def on_close(self):
        if self.busy and not messagebox.askyesno(
                "종료", "푸시·정리 작업이 진행 중이에요.\n지금 닫으면 작업이 중간에 멈춰요. 그래도 닫을까요?"):
            return
        if self.video_running():
            if not messagebox.askyesno("종료", "영상 추출이 진행 중이에요. 중지하고 닫을까요?"):
                return
            self.stop_video()
        if self.search_running():
            if not messagebox.askyesno("종료", "검색으로 사진을 모으는 중이에요. 중지하고 닫을까요?"):
                return
            self.stop_search()
        self.save_window()
        self.root.destroy()

    def poll_clipboard(self):
        seq = ctypes.windll.user32.GetClipboardSequenceNumber()
        if seq != self.clip_seq:
            self.clip_seq = seq
            try:
                img = ImageGrab.grabclipboard()
            except OSError:
                img = None
            if hasattr(img, "size"):
                self.set_image(img)
        self.check_bg()
        self.root.after(200, self.poll_clipboard)

    def set_image(self, img):
        h = hashlib.md5(img.tobytes()).hexdigest()
        if h == self.last_hash:  # 같은 이미지가 두 번 들어오는 경우 무시
            return
        self.last_hash = h
        self.image = img
        w, hgt = img.size
        scale = min(280 / w, 110 / hgt, 1)
        self.thumb = ctk.CTkImage(img, img, size=(max(1, int(w * scale)), max(1, int(hgt * scale))))
        self.preview.configure(image=self.thumb, text="")
        self.clear_btn.place(relx=1, x=-8, y=8, anchor="ne")
        if self.pinned and os.path.isdir(os.path.join(self.cfg["root"], self.pinned)):
            self.save_to(self.pinned)
            return
        self.set_status(f"새 캡쳐 {w}×{hgt} → 폴더를 더블클릭하세요", "#F5A524")
        self.root.deiconify()
        self.root.lift()

    def clear_image(self):
        """✕ 버튼: 저장하지 않고 미리보기 지우기 (일반 캡쳐로 쓸 때)"""
        self.image = None
        self.thumb = None
        self.preview.configure(image="", text="🖼️ 캡쳐하면 미리보기가 떠요")
        self.clear_btn.place_forget()
        self.set_status("미리보기를 지웠어요 (저장 안 함)")

    # ---------- 저장 ----------
    def save_selected(self):
        if self.selected:
            self.save_to(self.selected)

    def save_to(self, name):
        if self.image is None:
            self.set_status("먼저 캡쳐하세요 (Win+Shift+S)", "#FF5C5C")
            return
        h = image_sig(self.image)
        # 캡쳐는 내가 직접 고른 사진이라 항상 캐릭터 폴더에 저장 (비슷한 사진이 있으면 알려만 줌)
        similar = self.sig_index.find(h, name) if self.hashes is not None else None
        folder = os.path.join(self.cfg["root"], name)
        os.makedirs(folder, exist_ok=True)
        path = next_filename(folder)
        self.image.convert("RGB").save(path)
        self.image = None
        if self.hashes is not None:
            self.hashes[path] = [os.path.getmtime(path), h]
            self.sig_index.add(h, path, name)
        if name in self.folder_btns:
            self.folder_btns[name].configure(text=self.label(name))
        self.add_result(f"📷 캡쳐 · {name}", folder)
        if similar:
            self.add_history("📷 캡쳐 저장 (비슷한 사진 있음)",
                             [(path, f"{self.rel(path)}\n≈ 비슷한 사진: {self.rel(similar)}", similar)])
            self.set_status(f"✅ {name}/{os.path.basename(path)} · ⚠️ 비슷한 사진 있음 · 클릭하면 내역", "#F5A524")
        else:
            self.set_status(f"✅ 저장 완료 · {name}/{os.path.basename(path)}", "#2FBF71")
        self.cfg["recent"] = [name] + [d for d in self.cfg["recent"] if d != name][:9]
        save_config(self.cfg)
        self.refresh_recent()
        if self.entry.get():
            self.entry.delete(0, "end")
            self.filter_list()


if __name__ == "__main__":
    root = ctk.CTk()
    App(root)
    root.mainloop()
