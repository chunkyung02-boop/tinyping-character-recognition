"""6차 수집 도구 — 유튜브 영상에서 DL 모델로 티니핑을 찾아 폴더마다 100장 채우기

흐름: 티니핑TV 공식 영상 → 1초마다 캡처 → 화면을 여러 크기 네모로 잘라 DL 모델이 판별
      → 기존 사진과 비교해 '다른' 사진만 → 폴더마다 모자란 장수만큼 골라 저장

단계 (순서대로)
  python src/youtube_fill100.py scan      드라이브 3·4·5기 폴더 장수 세기 + 기존 사진 특징 계산(비교용) + 중복 검사
  python src/youtube_fill100.py videos    채널 영상 목록에서 3·4·5기 소개 영상·본편 고르기 → videos.csv
  python src/youtube_fill100.py mine      영상 받기 → 캡처 → 판별 → 후보 저장 (이미 한 영상은 건너뜀)
  python src/youtube_fill100.py audit     기존 사진을 학습 코드와 같은 규칙(16x16 지문 차이 ≤5)으로 중복 검사 → 폴더별 실제 장수
  python src/youtube_fill100.py select    폴더별로 기존 사진과 다른 것만 골라 staging/ 에 저장 + 확인용 모아보기
  python src/youtube_fill100.py toys      그래도 모자란 폴더: 네이버 이미지 검색(블로그·카페·중고)에서 장난감 사진 → select 다시
  python src/youtube_fill100.py drop 3기/05_행운핑:3,17   검수에서 뺄 사진(모아보기 번호) → select 다시
  python src/youtube_fill100.py commit    완전중복 → 드라이브 _중복보관/ 이동 + staging/ → 드라이브 복사 (기록: manifest.csv)
  python src/youtube_fill100.py verify    드라이브를 학습 규칙으로 다시 검사 (폴더별 ≥100장, 중복·폴더간 충돌 0)

판별 규칙 (두 가지가 같은 답일 때만 후보)
  1) DL 분류기(SigLIP2 67종) 1등 확률 ≥ 0.9, 그 영상 시즌의 캐릭터일 것
  2) 기존 폴더 사진 중 가장 닮은 7장 중 5장 이상이 같은 캐릭터 (kNN)
  모델에 없는 캐릭터(훌라핑·딱풀핑·아자핑)는 2)만 더 엄격하게 적용
'다른 사진' 기준: 학습 코드와 같은 16x16 지문이 기존(모든 폴더)·새 사진과 8 넘게 달라야 함 + 특징 유사도 < 0.975
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
DRIVE = Path(r"G:\.shortcut-targets-by-id\1YQkzPKFQ4T_C2eRiVsxxXOsq0JYBIqzE\티니핑")
WORK = ROOT / "data" / "yt_fill"
MODEL_DIR = ROOT / "models" / "teeniping_siglip2"
SEASONS = ["3기", "4기", "5기"]
TARGET = 100
IMG_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
CHANNEL = "https://www.youtube.com/channel/UCtm_ppWxsfRzxaYXMA2bqMw/videos"
SEASON_KEYS = {"3기": ["알쏭달쏭", "Mystery"], "4기": ["새콤달콤", "Sweet"], "5기": ["슈팅스타", "Shooting Star"]}

# 판별 기준 (행운핑 소개 영상으로 확인: 진짜 캐릭터 0.58~0.85, 상자·배경·사람 ≤0.3)
DL_MIN, KNN_K, KNN_MIN = 0.50, 7, 5
EXTRA_KNN_MIN, EXTRA_SIM_MIN, EXTRA_DL_MAX = 6, 0.87, 0.30   # 모델에 없는 캐릭터: 훌라핑 후보로 확인한 값
HACHU = {"플로라 하츄핑", "하츄핑(4기)", "하츄핑(5기)"}          # 시즌별 하츄핑은 모델이 헷갈림 → 영상 시즌으로 구분
SAME_OLD, SAME_NEW = 0.975, 0.97   # 특징 유사도가 이 이상이면 '같은 사진' (0.91~0.96 은 눈으로 봐도 다른 사진이었음)
DHASH_SAME = 6                      # 픽셀 지문 차이가 이 이하면 '같은 사진'
MIN_SIDE = 200           # 너무 작은 캡처 제외(px)
# 왕자핑: 모델이 사람 '왕자'도 왕자핑으로 90%+ 확신함 → 기존 사진과 닮음(유사도)으로 한 번 더 거름 (사람 ≤0.81, 캐릭터 중앙값 0.91)
FOLDER_MIN_SIM = {("5기", "05.왕자핑"): 0.85}


# ───────────────────────── 공통 ─────────────────────────
def folders():
    """[(시즌, 폴더경로, 캐릭터이름, 모델라벨 or None)]"""
    labels = set(json.loads((MODEL_DIR / "config.json").read_text(encoding="utf-8"))["id2label"].values())
    out = []
    for s in SEASONS:
        for d in sorted((DRIVE / s).iterdir()):
            if not d.is_dir():
                continue
            name = re.sub(r"^\d+[._]\s*", "", d.name)
            lab = f"하츄핑({s})" if name == "하츄핑" else name
            out.append((s, d, name, lab if lab in labels else None))
    return out


def images_in(d: Path):
    return sorted(p for p in d.iterdir() if p.is_file() and p.suffix.lower() in IMG_EXTS)


def md5(p: Path) -> str:
    return hashlib.md5(p.read_bytes()).hexdigest()


class DL:
    """파인튜닝 SigLIP2: 확률 + 특징(패치 평균, 분류기가 보는 값)"""

    def __init__(self):
        import torch
        from transformers import AutoModelForImageClassification
        from transformers.utils import logging as hf_logging
        hf_logging.set_verbosity_error()
        self.torch = torch
        self.dev = "cuda" if torch.cuda.is_available() else "cpu"
        self.m = AutoModelForImageClassification.from_pretrained(MODEL_DIR).to(self.dev).eval()
        if self.dev == "cuda":
            self.m.half()                                   # 절반 정밀도: 노트북 GPU에서 약 1.3배 빠름
        self.id2label = {int(k): v for k, v in self.m.config.id2label.items()}

    def run(self, x):
        """x: (N,3,224,224) float 0~1 → (probs N×67, feat N×768 L2)"""
        t = self.torch
        with t.no_grad():
            x = ((x - 0.5) / 0.5).to(self.m.dtype)
            f = self.m.vision_model(pixel_values=x).last_hidden_state.mean(1)
            p = self.m.classifier(f).float().softmax(-1)
        f = t.nn.functional.normalize(f.float(), dim=-1)
        return p, f

    def from_pil(self, ims):
        import torchvision.transforms.functional as TF
        x = self.torch.stack([TF.to_tensor(im.convert("RGB").resize((224, 224), 3)) for im in ims]).to(self.dev)
        return self.run(x)


# ───────────────────────── 1. scan ─────────────────────────
def cmd_scan(_):
    from PIL import Image
    dl = DL()
    rows, embs = [], []
    t0 = time.time()
    for s, d, name, lab in folders():
        ims = images_in(d)
        batch, meta = [], []
        for p in ims:
            try:
                im = Image.open(p)
                im.seek(0)
                batch.append(im.convert("RGB"))
                meta.append(p)
            except Exception as e:
                print(f"  ⚠️ 못 읽음: {p.name} ({e})")
        for i in range(0, len(batch), 64):
            _, f = dl.from_pil(batch[i:i + 64])
            embs.append(f.cpu().numpy().astype(np.float16))
        for p in meta:
            rows.append({"season": s, "folder": d.name, "name": name, "label": lab or "", "path": str(p), "md5": md5(p)})
        print(f"{s}/{d.name}: {len(ims)}장 ({time.time() - t0:.0f}s)")
    WORK.mkdir(parents=True, exist_ok=True)
    np.save(WORK / "ref_emb.npy", np.concatenate(embs))
    with open(WORK / "ref.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    # 기존 중복(완전히 같은 파일) 보고
    by = {}
    for r in rows:
        by.setdefault(r["md5"], []).append(r)
    dups = [g for g in by.values() if len(g) > 1]
    with open(WORK / "기존_완전중복.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["그룹", "시즌", "폴더", "파일"])
        for i, g in enumerate(dups, 1):
            for r in g:
                w.writerow([i, r["season"], r["folder"], Path(r["path"]).name])
    print(f"완료: 기존 {len(rows)}장, 완전 중복 {len(dups)}묶음 → {WORK}")


def dhash(p: Path) -> int:
    """픽셀 지문(64비트): 크기·화질이 달라도 같은 사진이면 거의 같은 값"""
    from PIL import Image
    im = Image.open(p)
    im.seek(0)
    a = np.asarray(im.convert("L").resize((9, 8), Image.LANCZOS), dtype=np.int16)
    return int("".join("1" if b else "0" for b in (a[:, 1:] > a[:, :-1]).flatten()), 2)


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


TRAIN_DEDUP = 5      # DL 학습 코드(ml/extract_embeddings.py)의 DEDUP_DIST
SAFE_DEDUP = 8       # 새 사진은 여유를 두고 이 이하면 '같은 사진'으로 봄


def img_hash(p: Path, n: int = 16) -> int:
    """학습 코드와 똑같은 16x16 흑백 지문 (256비트)"""
    from PIL import Image
    px = Image.open(p).convert("L").resize((n + 1, n)).tobytes()
    return sum(1 << (r * n + c) for r in range(n) for c in range(n) if px[r * (n + 1) + c] > px[r * (n + 1) + c + 1])


def cmd_audit(_):
    """기존 사진을 학습 코드와 같은 규칙으로 중복 검사 → 폴더별 '실제로 학습에 쓰이는 장수'"""
    import pandas as pd
    ref, _e = load_refs()
    ref["hash"] = [img_hash(Path(p)) for p in ref["path"]]
    ref["exact_dup"] = ref.duplicated(["season", "folder", "md5"], keep="first")
    ref["near_dup"] = False
    for (s, f), g in ref.groupby(["season", "folder"], sort=False):
        kept = []
        for i, h in zip(g.index, g["hash"]):
            if any(hamming(h, k) <= TRAIN_DEDUP for k in kept):
                ref.loc[i, "near_dup"] = not ref.loc[i, "exact_dup"]
            else:
                kept.append(h)
    # 다른 캐릭터 폴더에 같은 사진 (학습에서 양쪽 다 빠짐)
    keep = ref[~ref.exact_dup & ~ref.near_dup]
    H = list(zip(keep.index, keep["folder"] + keep["season"], keep["hash"]))
    conflict = set()
    for a_i in range(len(H)):
        for b_i in range(a_i + 1, len(H)):
            if H[a_i][1] != H[b_i][1] and hamming(H[a_i][2], H[b_i][2]) <= TRAIN_DEDUP:
                conflict |= {H[a_i][0], H[b_i][0]}
    ref["conflict"] = ref.index.isin(conflict)
    ref["hash"] = ref["hash"].map(lambda h: format(h, "064x"))
    ref.to_csv(WORK / "ref_audit.csv", index=False, encoding="utf-8-sig")
    g = ref.groupby(["season", "folder"], sort=False).agg(
        files=("path", "size"), exact_dup=("exact_dup", "sum"), near_dup=("near_dup", "sum"), conflict=("conflict", "sum"))
    g["unique"] = g.files - g.exact_dup - g.near_dup - g.conflict
    g.to_csv(WORK / "audit.csv", encoding="utf-8-sig")
    print(g[g.unique < TARGET].to_string())
    print(f"완전중복 {int(g.exact_dup.sum())} · 비슷중복 {int(g.near_dup.sum())} · 폴더간충돌 {int(g.conflict.sum())} · 100장 미만 {int((g.unique < TARGET).sum())}개 폴더")


def unique_counts() -> dict:
    """폴더별 학습에 실제 쓰이는 장수 (audit 결과, 없으면 파일 수)"""
    import pandas as pd
    if (WORK / "audit.csv").exists():
        g = pd.read_csv(WORK / "audit.csv", encoding="utf-8-sig")
        return {(r.season, r.folder): int(r.unique) for r in g.itertuples()}
    ref, _e = load_refs()
    return ref.groupby(["season", "folder"]).size().to_dict()


def load_refs():
    import pandas as pd
    ref = pd.read_csv(WORK / "ref.csv", encoding="utf-8-sig", keep_default_na=False)
    emb = np.load(WORK / "ref_emb.npy").astype(np.float32)
    return ref, emb


# ───────────────────────── 2. videos ─────────────────────────
def cmd_videos(_):
    tsv = WORK / "videos_all.tsv"
    if not tsv.exists():
        with open(tsv, "w", encoding="utf-8") as f:
            subprocess.run(["yt-dlp", "--js-runtimes", "node", "--flat-playlist", "--encoding", "utf-8",
                            "--print", "%(id)s\t%(duration)s\t%(title)s", CHANNEL], stdout=f, check=True,
                           env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    names = {}
    for s, d, name, lab in folders():
        names.setdefault(s, []).append(name)
    out, seen = [], set()
    for line in tsv.read_text(encoding="utf-8").splitlines():
        vid, dur, title = (line.split("\t") + ["", ""])[:3]
        if vid in seen or not dur.isdigit():
            continue
        dur = int(dur)
        season = next((s for s, ks in SEASON_KEYS.items() if any(k.lower() in title.lower() for k in ks)), None)
        intro = "소개할게" in title
        episode = (("본편" in title and re.search(r"\d+\s*화", title)) or re.search(r"Episode \d+", title)) and 600 <= dur <= 800
        if season and intro:
            kind, allowed = "소개", "season"
        elif season and episode and "Commentary" not in title and "코멘터리" not in title:
            kind, allowed = "본편", "season"
        elif "캐치티니핑" in title and intro and any(n in title for n in ("딱풀핑", "아자핑")):
            season, kind, allowed = "4기", "소개(1기)", "extra"     # 4기 폴더에 있는 1기 캐릭터
        else:
            continue
        seen.add(vid)
        out.append({"id": vid, "season": season, "kind": kind, "allowed": allowed, "duration": dur, "title": title})
    # 소개 영상 먼저 (한 캐릭터가 오래 나와 효율 좋음)
    out.sort(key=lambda r: (not r["kind"].startswith("소개"), r["season"], r["title"]))
    with open(WORK / "videos.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)
    from collections import Counter
    print(Counter((r["season"], r["kind"]) for r in out))
    print(f"→ {WORK / 'videos.csv'} ({len(out)}개, {sum(r['duration'] for r in out) / 3600:.1f}시간)")


# ───────────────────────── 3. mine ─────────────────────────
def crop_boxes(W, H):
    """화면을 3가지 크기 정사각형으로 반씩 겹치게 자름 (1280×720 기준 29개)
    너무 작은 네모는 모자·머리카락만 잡히는 경우가 많아 뺌"""
    out = []
    for side in (H, int(H * .78), int(H * .58)):
        step = side // 2
        xs = list(range(0, W - side + 1, step))
        ys = list(range(0, H - side + 1, step))
        if xs[-1] != W - side:
            xs.append(W - side)
        if ys[-1] != H - side:
            ys.append(H - side)
        out += [(x, y, side) for x in xs for y in ys]
    return out


def download(vid: str) -> Path | None:
    vdir = WORK / "videos"
    vdir.mkdir(parents=True, exist_ok=True)
    have = list(vdir.glob(f"{vid}.*"))
    if have and have[0].suffix == ".mp4":
        return have[0]
    r = subprocess.run(["yt-dlp", "--js-runtimes", "node", "-q", "--no-warnings", "-f", "136/135/18",
                        "-o", str(vdir / "%(id)s.%(ext)s"), f"https://www.youtube.com/watch?v={vid}"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    have = list(vdir.glob(f"{vid}.mp4"))
    if not have:
        print(f"  ⚠️ 다운로드 실패 {vid}: {r.stderr.strip()[-200:]}")
        return None
    return have[0]


def cmd_mine(a):
    import cv2
    import pandas as pd
    from torchvision.ops import roi_align

    dl = DL()
    torch = dl.torch
    ref, emb = load_refs()
    vids = pd.read_csv(WORK / "videos.csv", encoding="utf-8-sig", keep_default_na=False)
    label2id = {v: k for k, v in dl.id2label.items()}
    cdir = WORK / "cand"
    cdir.mkdir(parents=True, exist_ok=True)
    lap = torch.tensor([[0, 1, 0], [1, -4, 1], [0, 1, 0]], dtype=torch.float32, device=dl.dev).view(1, 1, 3, 3)

    # 100장 미만 폴더만 채움 (100장 이상은 그대로 둠)
    needy = {k for k, n in unique_counts().items() if n < TARGET}
    names = {(s, d.name): name for s, d, name, _ in folders()}
    print("채울 폴더:", len(needy), "개")

    def wanted(v):
        if a.only and v["season"] not in a.only:
            return False
        if (cdir / f"{v['id']}.npz").exists():
            return False
        need_here = [f for (s, f) in needy if s == v["season"]]
        if not need_here:
            return False
        if v["season"] == "4기" and not a.with4ep:       # 4기는 부족한 캐릭터 소개 영상만
            return v["kind"].startswith("소개") and any(
                names[("4기", f)].replace("하츄핑", "하츄") in v["title"] for f in need_here)
        return True

    todo = [v for _, v in vids.iterrows() if wanted(v)]
    if a.limit:
        todo = todo[:a.limit]
    print("처리할 영상:", len(todo), "개")
    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=2)
    futs = {v["id"]: pool.submit(download, v["id"]) for v in todo[:3]}   # 다음 영상 미리 받기

    done = 0
    for i, v in enumerate(todo):
        out_npz = cdir / f"{v['id']}.npz"
        for nv in todo[i + 1:i + 4]:
            if nv["id"] not in futs:
                futs[nv["id"]] = pool.submit(download, nv["id"])
        path = futs.pop(v["id"]).result()
        if path is None:
            continue
        # 이 영상에서 허용할 폴더 (같은 시즌만 / 1기 소개 영상은 딱풀핑·아자핑만)
        m = ref["season"] == v["season"]
        if v["allowed"] == "extra":
            m &= ref["label"] == ""
        r_emb = torch.tensor(emb[m.values], device=dl.dev)
        r_name = ref.loc[m, "folder"].to_numpy()
        folder_label = dict(zip(ref.loc[m, "folder"], ref.loc[m, "label"]))
        ok_ids = torch.tensor([label2id[l] for l in set(folder_label.values()) if l], device=dl.dev, dtype=torch.long)
        hachu_ids = torch.tensor([label2id[l] for l in HACHU], device=dl.dev, dtype=torch.long)

        cap = cv2.VideoCapture(str(path))
        fps = cap.get(cv2.CAP_PROP_FPS) or 24
        step = max(1, round(fps * (0.5 if v["kind"].startswith("소개") else 1.0)))
        W, H = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        boxes = crop_boxes(W, H)
        bt = torch.tensor([[0, x, y, x + s, y + s] for x, y, s in boxes], dtype=torch.float32, device=dl.dev)
        sides = torch.tensor([s for _, _, s in boxes], dtype=torch.float32, device=dl.dev)

        rec = {k: [] for k in ("t", "folder", "box", "prob", "votes", "sim", "sharp", "feat")}
        last_small, last_feat, fi, t0 = None, {}, -1, time.time()
        sdir = cdir / v["id"]
        sdir.mkdir(exist_ok=True)
        while True:
            fi += 1
            if fi % step:
                if not cap.grab():
                    break
                continue
            ok, frame = cap.read()
            if not ok:
                break
            small = cv2.resize(frame, (64, 36))
            if last_small is not None and np.abs(small.astype(int) - last_small).mean() < 3:
                continue                                    # 멈춘 화면
            last_small = small.astype(int)
            rgb = torch.from_numpy(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)).to(dl.dev).permute(2, 0, 1)[None].float() / 255
            x = roi_align(rgb, bt, output_size=224, spatial_scale=1.0, sampling_ratio=2, aligned=True)
            p, f = dl.run(x)
            top_p, top_i = p.max(1)
            sims = f @ r_emb.T                              # 기존 사진과 닮은 정도
            k_sim, k_idx = sims.topk(min(KNN_K, sims.shape[1]), dim=1)
            k_names = r_name[k_idx.cpu().numpy()]
            gray = x.mean(1, keepdim=True)
            sharp = torch.nn.functional.conv2d(gray, lap).flatten(1).var(1) * 1e4
            in_season = torch.isin(top_i, ok_ids)
            hachu_p = p[:, hachu_ids].sum(1)                # 하츄핑 3종 확률 합
            is_hachu = torch.isin(top_i, hachu_ids)
            best = {}
            for j in range(len(boxes)):
                names, cnt = np.unique(k_names[j], return_counts=True)
                fol = names[cnt.argmax()]
                votes = int(cnt.max())
                lab = folder_label[fol]
                if lab in HACHU:                            # 하츄핑: 3종 중 하나 + 이 시즌 폴더 사진과 닮음
                    conf = float(hachu_p[j])
                    if not (is_hachu[j] and conf >= DL_MIN and votes >= KNN_MIN):
                        continue
                elif lab:                                   # 모델이 아는 캐릭터: DL + kNN 일치
                    conf = float(top_p[j])
                    if not (in_season[j] and dl.id2label[int(top_i[j])] == lab and conf >= DL_MIN and votes >= KNN_MIN):
                        continue
                else:                                       # 모델에 없는 캐릭터: kNN 만, 더 엄격 + DL이 다른 캐릭터라고 확신하면 제외
                    conf = float(k_sim[j, 0])
                    if not (votes >= EXTRA_KNN_MIN and conf >= EXTRA_SIM_MIN and float(top_p[j]) < EXTRA_DL_MAX):
                        continue
                score = 0.1 * conf
                score += float(sides[j]) / H                # 조건을 통과한 것 중 가장 크게 잡힌 네모 (얼굴·몸 전체)
                if fol not in best or score > best[fol][0]:
                    best[fol] = (score, j, votes, conf)
            for fol, (score, j, votes, conf) in best.items():
                if (v["season"], fol) not in needy:
                    continue
                fj = f[j]
                if fol in last_feat and float(fj @ last_feat[fol]) > 0.97:
                    continue                                # 바로 앞 후보와 거의 같은 장면
                last_feat[fol] = fj
                xx, yy, ss = boxes[j]
                if ss < MIN_SIDE:
                    continue
                t = fi / fps
                crop = frame[yy:yy + ss, xx:xx + ss]
                cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tofile(str(sdir / f"{fol}_{t:07.1f}.jpg"))
                rec["t"].append(t)
                rec["folder"].append(fol)
                rec["box"].append((xx, yy, ss))
                rec["prob"].append(conf if folder_label[fol] else float(top_p[j]))
                rec["votes"].append(votes)
                rec["sim"].append(float(k_sim[j, 0]))
                rec["sharp"].append(float(sharp[j]))
                rec["feat"].append(fj.cpu().numpy().astype(np.float16))
        cap.release()
        np.savez(out_npz, t=np.array(rec["t"]), folder=np.array(rec["folder"], dtype=object),
                 box=np.array(rec["box"]).reshape(-1, 3), prob=np.array(rec["prob"]), votes=np.array(rec["votes"]),
                 sim=np.array(rec["sim"]), sharp=np.array(rec["sharp"]),
                 feat=np.array(rec["feat"]).reshape(-1, 768), allow_pickle=True)
        from collections import Counter
        top = Counter(rec["folder"]).most_common(4)
        print(f"({i + 1}/{len(todo)}) [{v['season']} {v['kind']}] {v['title'][:40]} → 후보 {len(rec['t'])}장 {top} ({time.time() - t0:.0f}s)", flush=True)
        done += 1
        if not a.keep_video:
            path.unlink(missing_ok=True)


# ───────────────────────── 3-2. toys (장난감·중고 사진) ─────────────────────────
TOY_QUERY = {("4기", "하츄핑"): ["베리하츄핑", "새콤달콤 하츄핑"], ("5기", "하츄핑"): ["스타하츄핑", "슈팅스타 하츄핑"],
             ("3기", "플로라 하츄핑"): ["플로라 하츄핑", "알쏭달쏭 하츄핑"]}
TOY_WORDS = ["장난감", "인형", "피규어", "중고", "캐치티니핑"]


def naver_keys():
    src = (ROOT / "src" / "naver_image_collect.py").read_text(encoding="utf-8")
    get = lambda k: re.search(rf'^{k}\s*=\s*"([^"]+)"', src, re.M).group(1)
    return get("NAVER_CLIENT_ID"), get("NAVER_CLIENT_SECRET")


def cmd_toys(a):
    """유튜브로 모자란 폴더만: 네이버 이미지 검색(블로그·카페·중고 글)에서 장난감 사진 → DL 확인 → 후보"""
    import io
    import pandas as pd
    import requests
    from PIL import Image

    rep = pd.read_csv(WORK / "select_report.csv", encoding="utf-8-sig", keep_default_na=False)
    short = {(r["시즌"], r["폴더"]): int(r["부족"]) for _, r in rep.iterrows() if int(r["부족"]) > 0}
    print("장난감 사진이 필요한 폴더:", len(short))
    kid, ksec = naver_keys()
    dl = DL()
    torch = dl.torch
    ref, emb = load_refs()
    label2id = {v: k for k, v in dl.id2label.items()}
    hachu_ids = [label2id[l] for l in HACHU]
    tdir = WORK / "cand_toy"
    for (s, fol), lack in short.items():
        out_npz = tdir / s / f"{fol}.npz"
        if out_npz.exists():
            continue
        (tdir / s / fol).mkdir(parents=True, exist_ok=True)
        name = re.sub(r"^\d+[._]\s*", "", fol)
        lab = next((l for ss, d, n, l in folders() if ss == s and d.name == fol), None)
        m = (ref["season"] == s).values
        r_emb = torch.tensor(emb[m], device=dl.dev)
        r_name = ref.loc[m, "folder"].to_numpy()
        queries = [f"{q} {w}" for q in TOY_QUERY.get((s, name), [name]) for w in TOY_WORDS]
        seen, t0 = set(), time.time()
        rec = {k: [] for k in ("file", "url", "prob", "votes", "sim", "sharp", "feat")}
        for q in queries:
            if len(rec["file"]) >= lack * 4:
                break
            for start in (1, 101):
                try:
                    r = requests.get("https://naverapihub.apigw.ntruss.com/search/v1/image",
                                     headers={"X-NCP-APIGW-API-KEY-ID": kid, "X-NCP-APIGW-API-KEY": ksec},
                                     params={"query": q, "display": 100, "start": start, "sort": "sim", "filter": "large"},
                                     timeout=10)
                    items = r.json().get("items", []) if r.status_code == 200 else []
                    if r.status_code != 200:
                        print(f"  검색 오류 {r.status_code}: {q}")
                except Exception as e:
                    print(f"  검색 실패 {q}: {e}")
                    items = []
                ims, urls = [], []
                for it in items:
                    u = it.get("link", "")
                    if not u or u in seen:
                        continue
                    seen.add(u)
                    try:
                        b = requests.get(u, headers={"User-Agent": "Mozilla/5.0"}, timeout=8).content
                        im = Image.open(io.BytesIO(b))
                        im.seek(0)
                        im = im.convert("RGB")
                    except Exception:
                        continue
                    if min(im.size) < 200:
                        continue
                    ims.append(im)
                    urls.append(u)
                if not ims:
                    continue
                # 사진 전체(정사각형으로 채움) + 가운데 정사각형 두 가지로 보고 더 확실한 쪽
                views = []
                for im in ims:
                    w_, h_ = im.size
                    S = max(w_, h_)
                    pad = Image.new("RGB", (S, S), (255, 255, 255))
                    pad.paste(im, ((S - w_) // 2, (S - h_) // 2))
                    c = min(w_, h_)
                    views += [pad, im.crop(((w_ - c) // 2, (h_ - c) // 2, (w_ + c) // 2, (h_ + c) // 2))]
                p, f = dl.from_pil(views)
                k_sim, k_idx = (f @ r_emb.T).topk(KNN_K, dim=1)
                k_names = r_name[k_idx.cpu().numpy()]
                top_p, top_i = p.max(1)
                for j in range(len(ims)):
                    best = None
                    for v in (2 * j, 2 * j + 1):
                        votes = int((k_names[v] == fol).sum())
                        if lab in HACHU:
                            conf = float(p[v, hachu_ids].sum())
                            ok = int(top_i[v]) in hachu_ids and conf >= 0.6 and votes >= KNN_MIN
                        elif lab:
                            conf = float(top_p[v])
                            ok = dl.id2label[int(top_i[v])] == lab and conf >= 0.6 and votes >= KNN_MIN
                        else:
                            conf = float(k_sim[v, 0])
                            ok = votes >= EXTRA_KNN_MIN and conf >= EXTRA_SIM_MIN and float(top_p[v]) < EXTRA_DL_MAX
                        if ok and (best is None or conf > best[0]):
                            best = (conf, v, votes)
                    if best is None:
                        continue
                    conf, v, votes = best
                    im = ims[j]
                    im.thumbnail((1280, 1280))
                    fn = tdir / s / fol / f"{hashlib.md5(urls[j].encode()).hexdigest()[:12]}.jpg"
                    im.save(fn, quality=93)
                    rec["file"].append(str(fn))
                    rec["url"].append(urls[j])
                    rec["prob"].append(conf if lab else float(top_p[v]))
                    rec["votes"].append(votes)
                    rec["sim"].append(float(k_sim[v, 0]))
                    rec["sharp"].append(1e9)
                    rec["feat"].append(f[v].cpu().numpy().astype(np.float16))
        np.savez(out_npz, fname=np.array(rec["file"], dtype=object), url=np.array(rec["url"], dtype=object),
                 prob=np.array(rec["prob"]), votes=np.array(rec["votes"]), sim=np.array(rec["sim"]),
                 sharp=np.array(rec["sharp"]), feat=np.array(rec["feat"]).reshape(-1, 768), allow_pickle=True)
        print(f"{s}/{fol}: 부족 {lack} → 장난감 후보 {len(rec['file'])}장 (검색 {len(seen)}장, {time.time() - t0:.0f}s)", flush=True)


# ───────────────────────── 4. select ─────────────────────────
def hash_bytes(h: int) -> np.ndarray:
    return np.frombuffer(h.to_bytes(32, "big"), dtype=np.uint8)


def cmd_select(a):
    import pandas as pd
    from PIL import Image, ImageDraw

    ref, emb = load_refs()
    aud = pd.read_csv(WORK / "ref_audit.csv", encoding="utf-8-sig", keep_default_na=False)
    uniq = unique_counts()
    vids = pd.read_csv(WORK / "videos.csv", encoding="utf-8-sig", keep_default_na=False).set_index("id")
    cands = []
    for z in sorted((WORK / "cand").glob("*.npz")):
        d = np.load(z, allow_pickle=True)
        season, title = vids.loc[z.stem, "season"], vids.loc[z.stem, "title"]
        for i in range(len(d["t"])):
            t = float(d["t"][i])
            cands.append({"season": season, "folder": d["folder"][i], "prob": float(d["prob"][i]), "votes": int(d["votes"][i]),
                          "sim": float(d["sim"][i]), "sharp": float(d["sharp"][i]), "feat": d["feat"][i].astype(np.float32),
                          "src": WORK / "cand" / z.stem / f"{d['folder'][i]}_{t:07.1f}.jpg", "kind": "유튜브",
                          "from": f"{title} | https://youtu.be/{z.stem}?t={int(t)}"})
    for z in sorted((WORK / "cand_toy").glob("*/*.npz")):
        d = np.load(z, allow_pickle=True)
        for i in range(len(d["fname"])):
            cands.append({"season": z.parent.name, "folder": z.stem, "prob": float(d["prob"][i]), "votes": int(d["votes"][i]),
                          "sim": float(d["sim"][i]), "sharp": float(d["sharp"][i]), "feat": d["feat"][i].astype(np.float32),
                          "src": Path(d["fname"][i]), "kind": "장난감", "from": d["url"][i]})
    dropped = {p.name.split("__")[0] for p in (WORK / "dropped").glob("*.jpg")} if (WORK / "dropped").exists() else set()
    print(f"후보: 유튜브 {sum(c['kind'] == '유튜브' for c in cands)}장 · 장난감 {sum(c['kind'] == '장난감' for c in cands)}장")
    # 전체 지문 목록 (기존 모든 폴더 + 새로 고른 사진) — 같은 폴더면 중복, 다른 폴더면 학습에서 라벨 충돌
    HB = np.stack([hash_bytes(int(h, 16)) for h in aud["hash"]])
    bad_src = set()
    if (WORK / "drop_src.txt").exists():
        bad_src = set((WORK / "drop_src.txt").read_text(encoding="utf-8").split("\n"))
    stage = WORK / "staging"
    if stage.exists():
        shutil.rmtree(stage)
    report = []
    for s, d, name, lab in folders():
        cur = uniq.get((s, d.name), 0)
        need = TARGET - cur
        if need <= 0:
            continue
        m = ((ref["season"] == s) & (ref["folder"] == d.name)).values
        have = emb[m]
        have_md5 = set(ref.loc[m, "md5"])
        pool = [c for c in cands if c["folder"] == d.name and c["season"] == s and str(c["src"]) not in bad_src]
        if not lab:                                         # 모델에 없는 캐릭터: 엄격 기준 (예전 후보도 다시 거름)
            pool = [c for c in pool if c["sim"] >= EXTRA_SIM_MIN and c["prob"] < EXTRA_DL_MAX]
        if (s, d.name) in FOLDER_MIN_SIM:                   # 검수에서 문제가 보인 폴더만 추가 기준
            pool = [c for c in pool if c["sim"] >= FOLDER_MIN_SIM[(s, d.name)]]
        yt = [c for c in pool if c["kind"] == "유튜브"]
        if yt:                                              # 흐린 캡처 제외 (하위 15%)
            cut = np.percentile([c["sharp"] for c in yt], 15)
            pool = [c for c in pool if c["kind"] != "유튜브" or c["sharp"] >= cut]
        chosen = []
        if pool:
            F = np.stack([c["feat"] for c in pool])
            near_old = (F @ have.T).max(1) if len(have) else np.zeros(len(pool))
            near_new = np.zeros(len(pool))
            conf = np.array([c["prob"] if lab else c["sim"] for c in pool])
            conf += np.array([0.2 if c["kind"] == "유튜브" else 0.0 for c in pool])     # 유튜브 우선, 모자라면 장난감
            alive = near_old < SAME_OLD
            while len(chosen) < need and alive.any():
                score = np.where(alive, conf + 0.3 * (1 - np.maximum(near_old, near_new)), -9)
                k = int(score.argmax())
                alive[k] = False
                c = pool[k]
                hb = hash_bytes(img_hash(c["src"]))
                if np.unpackbits(HB ^ hb, axis=1).sum(1).min() <= SAFE_DEDUP or md5(c["src"]) in have_md5:
                    continue                                # 이미 있는 사진(어느 폴더든)과 지문이 같음
                chosen.append(c)
                HB = np.vstack([HB, hb])
                near_new = np.maximum(near_new, F @ F[k])
                alive &= near_new < SAME_NEW
        out = stage / s / d.name
        out.mkdir(parents=True, exist_ok=True)
        nums = [int(x.group(1)) for p in images_in(d) if (x := re.search(r"_(\d+)$", p.stem))]
        n0 = max([x for x in nums if x < 1000] or [0])
        existing_names = {p.name for p in d.iterdir()}
        rows = []
        for c in chosen:
            n0 += 1
            while f"{name}_{n0:03d}.jpg" in existing_names:
                n0 += 1
            dst = out / f"{name}_{n0:03d}.jpg"
            shutil.copy2(c["src"], dst)
            rows.append([dst.name, c["kind"], round(c["prob"], 3), c["votes"], round(c["sim"], 3), c["from"], str(c["src"])])
        with open(out / "_출처.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(["파일", "종류", "확신도", "kNN표", "유사도", "출처", "후보파일"])
            w.writerows(rows)
        # 확인용 모아보기 (빨간 테두리 = 기존 사진 3장, 번호 = 새 사진 순서)
        th, cols = 110, 12
        items = [(Image.open(p), True) for p in images_in(d)[:3]] + [(Image.open(out / r[0]), False) for r in rows]
        sheet = Image.new("RGB", (cols * th, max(1, (len(items) + cols - 1) // cols) * th + 30), "white")
        ImageDraw.Draw(sheet).text((6, 8), f"{s} {d.name}: 기존 {cur} + 새 {len(rows)} = {cur + len(rows)}", fill="black")
        for i, (im, old) in enumerate(items):
            im.seek(0)
            im = im.convert("RGB")
            im.thumbnail((th - 4, th - 4))
            x, y = (i % cols) * th, (i // cols) * th + 30
            sheet.paste(im, (x + 2, y + 2))
            if old:
                ImageDraw.Draw(sheet).rectangle([x, y, x + th - 1, y + th - 1], outline="red", width=3)
            else:
                ImageDraw.Draw(sheet).text((x + 4, y + 3), str(i - 2), fill="yellow", stroke_width=2, stroke_fill="black")
        (WORK / "sheets").mkdir(exist_ok=True)
        sheet.save(WORK / "sheets" / f"{s}_{d.name}.jpg", quality=85)
        yt_n = sum(r[1] == "유튜브" for r in rows)
        report.append((s, d.name, cur, need, len(rows), yt_n, len(rows) - yt_n, max(0, need - len(rows))))
    with open(WORK / "select_report.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["시즌", "폴더", "현재", "필요", "선택", "유튜브", "장난감", "부족"])
        w.writerows(report)
    short = [r for r in report if r[-1] > 0]
    print(f"{len(report)}개 폴더에 {sum(r[4] for r in report)}장 선택 (유튜브 {sum(r[5] for r in report)} · 장난감 {sum(r[6] for r in report)})")
    for r in short:
        print(f"  부족 {r[0]}/{r[1]}: 필요 {r[3]} 선택 {r[4]}")


def cmd_drop(a):
    """검수에서 뺄 사진 (모아보기 번호): python src/youtube_fill100.py drop 3기/05_행운핑:3,17,22 ...
    뺀 사진은 후보에서도 영구 제외(drop_src.txt) → select 다시 하면 다른 사진으로 채움"""
    import pandas as pd
    lines = []
    for x in a.files:
        key, nums = x.split(":")
        s, fol = key.split("/")
        src = pd.read_csv(WORK / "staging" / s / fol / "_출처.csv", encoding="utf-8-sig", keep_default_na=False)
        for n in nums.split(","):
            lines.append(src.iloc[int(n) - 1]["후보파일"])
    with open(WORK / "drop_src.txt", "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"{len(lines)}장 제외 등록 → select 를 다시 실행하세요")


# ───────────────────────── 5. commit ─────────────────────────
def cmd_commit(_):
    """① 완전히 똑같은 기존 파일 → 드라이브 _중복보관/ 로 이동 ② staging 새 사진 → 드라이브 폴더 복사. 전부 manifest.csv 에 기록"""
    import pandas as pd
    aud = pd.read_csv(WORK / "ref_audit.csv", encoding="utf-8-sig", keep_default_na=False)
    log = WORK / "manifest.csv"
    new = not log.exists()
    moved = added = 0
    with open(log, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["시각", "작업", "원래위치", "새위치", "출처"])
        for r in aud[aud["exact_dup"].astype(str) == "True"].itertuples():
            src = Path(r.path)
            if not src.exists():
                continue
            dst = DRIVE / "_중복보관" / r.season / r.folder / src.name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            w.writerow([time.strftime("%Y-%m-%d %H:%M"), "중복이동", str(src), str(dst), ""])
            moved += 1
        stage = WORK / "staging"
        for s in SEASONS:
            for d in sorted((stage / s).glob("*")) if (stage / s).exists() else []:
                src_csv = {r[0]: r for r in csv.reader(open(d / "_출처.csv", encoding="utf-8-sig"))}
                for p in sorted(d.glob("*.jpg")):
                    dst = DRIVE / s / d.name / p.name
                    if dst.exists():
                        print(f"  ⚠️ 이미 있음, 건너뜀: {dst}")
                        continue
                    shutil.copy2(p, dst)
                    r = src_csv.get(p.name, [""] * 7)
                    w.writerow([time.strftime("%Y-%m-%d %H:%M"), "추가(" + r[1] + ")", "", str(dst), r[5]])
                    added += 1
    print(f"중복 {moved}장 → _중복보관 이동, 새 사진 {added}장 추가 (기록: {log})")


def cmd_verify(_):
    """드라이브 폴더를 학습 코드와 같은 규칙으로 다시 검사: 폴더별 학습에 쓰이는 장수 ≥ 100, 중복·충돌 0"""
    rows, allh = [], []
    for s, d, name, lab in folders():
        fs = images_in(d)
        md5s, kept = set(), []
        exact = near = 0
        for p in fs:
            h5 = md5(p)
            if h5 in md5s:
                exact += 1
                continue
            md5s.add(h5)
            h = img_hash(p)
            if any(hamming(h, k) <= TRAIN_DEDUP for k in kept):
                near += 1
                continue
            kept.append(h)
            allh.append((s + d.name, h))
        rows.append([s, d.name, len(fs), exact, near, len(kept)])
    HB = np.stack([hash_bytes(h) for _, h in allh])
    owner = np.array([o for o, _ in allh])
    conflict = {}
    for i in range(len(allh)):
        dist = np.unpackbits(HB[i + 1:] ^ HB[i], axis=1).sum(1)
        for j in np.nonzero(dist <= TRAIN_DEDUP)[0] + i + 1:
            if owner[j] != owner[i]:
                conflict[owner[i]] = conflict.get(owner[i], 0) + 1
                conflict[owner[j]] = conflict.get(owner[j], 0) + 1
    with open(WORK / "verify.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["시즌", "폴더", "파일수", "완전중복", "비슷중복", "학습사용", "폴더간충돌", "100장이상"])
        for r in rows:
            c = conflict.get(r[0] + r[1], 0)
            w.writerow(r + [c, "O" if r[5] - c >= TARGET else "X"])
    bad = [r for r in rows if r[5] - conflict.get(r[0] + r[1], 0) < TARGET]
    print(f"폴더 {len(rows)}개 · 파일 {sum(r[2] for r in rows)}장 · 완전중복 {sum(r[3] for r in rows)} · 비슷중복 {sum(r[4] for r in rows)} "
          f"· 폴더간충돌 {sum(conflict.values())} · 100장 미만 {len(bad)}개")
    for r in bad:
        print("  100장 미만:", r)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=["scan", "audit", "videos", "mine", "toys", "select", "drop", "commit", "verify"])
    ap.add_argument("files", nargs="*", help="drop: 뺄 사진 (시즌/폴더:번호,번호)")
    ap.add_argument("--limit", type=int, default=0, help="mine: 이번에 처리할 영상 수")
    ap.add_argument("--only", nargs="*", default=[], help="mine: 특정 시즌만 (예: 3기 5기)")
    ap.add_argument("--keep-video", action="store_true", help="mine: 처리한 영상 파일 남기기")
    ap.add_argument("--with4ep", action="store_true", help="mine: 4기 본편도 처리 (소개 영상으로 부족할 때)")
    a = ap.parse_args()
    {"scan": cmd_scan, "audit": cmd_audit, "videos": cmd_videos, "mine": cmd_mine, "toys": cmd_toys, "select": cmd_select,
     "drop": cmd_drop, "commit": cmd_commit, "verify": cmd_verify}[a.step](a)
