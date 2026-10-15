"""Step 1 — 특징 벡터(임베딩) 추출 + 애니/실사 자동 구분

실행:  python ml/extract_embeddings.py

하는 일
 1) DL 학습과 똑같은 규칙으로 이미지 목록과 train/val/test 분할을 재현 (SEED 42)
 2) 파인튜닝된 SigLIP2에서 이미지 임베딩 768차원 추출 → L2 정규화
 3) 원본 SigLIP2(글+그림 둘 다 아는 모델)로 애니/실사 자동 구분
 4) ml/data/ 에 embeddings.npy · labels.npy · meta.csv 저장

DL 코드와 모델 파일은 건드리지 않습니다 (읽기만 함).
"""
from __future__ import annotations

import random
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from PIL import Image
from torch.utils.data import DataLoader, Dataset
from transformers import AutoImageProcessor, AutoModel, AutoModelForImageClassification, AutoProcessor

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data" / "raw" / "merged"
RAW_DIR = ROOT / "data" / "raw"
MODEL_DIR = ROOT / "models" / "teeniping_siglip2"
OUT_DIR = ROOT / "ml" / "data"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# ── DL 학습 노트북과 동일한 값 (분할 재현용) ──
BASE_MODEL = "google/siglip2-base-patch16-224"
IMG_SIZE, SEED = 224, 42
TRAIN_PER_CLASS, VAL_RATIO, MIN_TEST, MIN_IMAGES, DEDUP_DIST = 35, 0.1, 0.2, 50, 5
IMG_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp")
BATCH_SIZE = 32

device = torch.device("cuda" if torch.cuda.is_available() else "cpu")


# ─────────────────────────── 공통 도구 ───────────────────────────
def strip_no(name: str) -> str:
    """'23.하츄핑(4기)' -> '하츄핑(4기)'"""
    head, _, tail = name.partition(".")
    return tail if head.isdigit() and tail else name


def load_rgb(path: Path) -> Image.Image:
    img = Image.open(path)
    if img.mode in ("P", "LA", "RGBA"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


class Letterbox:
    """비율 유지 + 흰 여백으로 정사각형 (DL 학습과 동일한 전처리)"""

    def __init__(self, size: int, fill=(255, 255, 255)):
        self.size, self.fill = size, fill

    def __call__(self, img: Image.Image) -> Image.Image:
        w, h = img.size
        s = self.size / max(w, h)
        img = img.resize((max(1, round(w * s)), max(1, round(h * s))), Image.BICUBIC)
        canvas = Image.new("RGB", (self.size, self.size), self.fill)
        canvas.paste(img, ((self.size - img.width) // 2, (self.size - img.height) // 2))
        return canvas


def img_hash(path: Path, n: int = 16) -> int:
    """16x16 흑백 지문 (DL 학습의 중복 제거와 같은 방식)"""
    px = Image.open(path).convert("L").resize((n + 1, n)).tobytes()
    return sum(1 << (r * n + c) for r in range(n) for c in range(n)
               if px[r * (n + 1) + c] > px[r * (n + 1) + c + 1])


# ────────────────── 1) 이미지 목록 + 분할 재현 ──────────────────
def build_meta() -> pd.DataFrame:
    folders = sorted(d for d in DATA_DIR.iterdir() if d.is_dir() and not d.name.startswith("_"))
    found = {d: sorted(f for f in d.iterdir() if f.is_file() and f.suffix.lower() in IMG_EXTS) for d in folders}

    # 중복 제거 (학습과 동일)
    if DEDUP_DIST > 0:
        print("중복 사진 검사 중... (1~2분)", flush=True)
        for d, fs in found.items():
            kept: list[tuple[Path, int]] = []
            for f in fs:
                h = img_hash(f)
                if not any(bin(h ^ kh).count("1") <= DEDUP_DIST for _, kh in kept):
                    kept.append((f, h))
            found[d] = [f for f, _ in kept]
        # 다른 캐릭터 폴더에 같은 사진 → 양쪽 제외
        owner: dict[Path, tuple[Path, int]] = {}
        conflicts = []
        for d, fs in found.items():
            for f in fs:
                h = img_hash(f)
                hit = next((o for o, (od, oh) in owner.items()
                            if od != d and bin(h ^ oh).count("1") <= DEDUP_DIST), None)
                if hit:
                    conflicts.append((hit, f))
                owner[f] = (d, h)
        bad = {p for pair in conflicts for p in pair}
        found = {d: [f for f in fs if f not in bad] for d, fs in found.items()}
        print(f"  중복/라벨충돌 제외 후 남은 장수: {sum(len(v) for v in found.values()):,}")

    used = {d: fs for d, fs in found.items() if len(fs) >= MIN_IMAGES}
    names = [strip_no(d.name) for d in used]
    class_names = [n if names.count(n) == 1 else d.name for n, d in zip(names, used)]
    assert len(set(class_names)) == len(class_names), "캐릭터 이름 중복"

    # 시즌 정보 (data/raw/N기 폴더 구조에서)
    season_of = {}
    for s in range(1, 6):
        d = RAW_DIR / f"{s}기"
        if d.is_dir():
            for sub in d.iterdir():
                if sub.is_dir():
                    season_of[strip_no(sub.name)] = f"{s}기"

    def season(name: str) -> str:
        if name.endswith("기)") and "(" in name:
            return name[name.index("(") + 1:-1]
        return season_of.get(name) or season_of.get(name.split("(")[0]) or "미상"

    rng = random.Random(SEED)
    rows = []
    for i, fs in enumerate(used.values()):
        fs = fs[:]
        rng.shuffle(fs)
        keep = int(len(fs) * (1 - MIN_TEST)) if MIN_TEST < 1 else len(fs) - int(MIN_TEST)
        k = min(TRAIN_PER_CLASS, keep)
        n_val = max(1, round(k * VAL_RATIO))
        for j, f in enumerate(fs):
            split = "val" if j < n_val else "train" if j < k else "test"
            rows.append({"path": str(f), "label": i, "char": class_names[i],
                         "season": season(class_names[i]), "split": split})
    return pd.DataFrame(rows), class_names


# ────────────────── 2) 임베딩 추출 (파인튜닝 모델) ──────────────────
class ImageSet(Dataset):
    def __init__(self, paths, processor):
        self.paths = list(paths)
        self.tf = Letterbox(IMG_SIZE)
        self.mean = torch.tensor(processor.image_mean).view(3, 1, 1)
        self.std = torch.tensor(processor.image_std).view(3, 1, 1)

    def __len__(self):
        return len(self.paths)

    def __getitem__(self, i):
        img = self.tf(load_rgb(Path(self.paths[i])))
        x = torch.from_numpy(np.asarray(img, dtype=np.float32) / 255).permute(2, 0, 1)
        return (x - self.mean) / self.std


def extract(model, loader, forward, dim: int, tag: str) -> np.ndarray:
    out = np.zeros((len(loader.dataset), dim), dtype=np.float32)
    at, t0 = 0, time.time()
    with torch.no_grad():
        for bi, x in enumerate(loader):
            x = x.to(device)
            with torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=device.type == "cuda"):
                feat = forward(model, x)
            feat = feat.float().cpu().numpy()
            out[at:at + len(feat)] = feat
            at += len(feat)
            if bi % 20 == 0 or at == len(out):
                print(f"\r  {tag} {at:,}/{len(out):,}장 ({time.time() - t0:.0f}초)", end="", flush=True)
    print()
    return out


def main():
    print(f"장치: {device}")
    meta, class_names = build_meta()
    print(f"캐릭터 {len(class_names)}종 / 이미지 {len(meta):,}장")
    print(meta["split"].value_counts().to_dict())

    processor = AutoImageProcessor.from_pretrained(MODEL_DIR)
    loader = DataLoader(ImageSet(meta["path"], processor), batch_size=BATCH_SIZE, num_workers=0)

    # (A) 파인튜닝 모델의 이미지 임베딩 768차원
    model = AutoModelForImageClassification.from_pretrained(MODEL_DIR).to(device).eval()
    emb = extract(model, loader,
                  lambda m, x: (lambda v: getattr(v, "pooler_output", None) if getattr(v, "pooler_output", None) is not None
                                else v.last_hidden_state.mean(1))(m.vision_model(pixel_values=x)),
                  model.config.vision_config.hidden_size, "임베딩 추출")
    emb /= np.linalg.norm(emb, axis=1, keepdims=True) + 1e-12      # L2 정규화
    del model
    torch.cuda.empty_cache()

    # (B) 원본 SigLIP2(글·그림 둘 다 아는 모델)로 애니/실사 자동 구분
    print("애니/실사 자동 구분 중 (원본 SigLIP2 제로샷)")
    base = AutoModel.from_pretrained(BASE_MODEL).to(device).eval()
    base_proc = AutoProcessor.from_pretrained(BASE_MODEL)
    prompts = {
        "애니": ["a cartoon screenshot", "an animation still frame", "a 2d anime character illustration"],
        "실사": ["a photo of a plastic toy", "a photograph of a plush doll", "a real photo of merchandise on a table"],
    }
    texts = [t for v in prompts.values() for t in v]
    def as_tensor(out):
        """transformers 버전에 따라 텐서 대신 객체가 나오는 경우 처리"""
        return out if torch.is_tensor(out) else out.pooler_output

    with torch.no_grad():
        tok = base_proc(text=texts, padding="max_length", return_tensors="pt").to(device)
        temb = as_tensor(base.get_text_features(**tok))
        temb = temb / temb.norm(dim=-1, keepdim=True)
    img_emb = extract(base, loader, lambda m, x: as_tensor(m.get_image_features(pixel_values=x)),
                      temb.shape[1], "도메인 판정")
    img_emb /= np.linalg.norm(img_emb, axis=1, keepdims=True) + 1e-12
    sims = img_emb @ temb.float().cpu().numpy().T
    n_anime = len(prompts["애니"])
    anime_score = sims[:, :n_anime].max(1)
    real_score = sims[:, n_anime:].max(1)
    meta["domain"] = np.where(anime_score >= real_score, "애니", "실사")
    meta["domain_margin"] = (anime_score - real_score).round(4)    # 0에 가까우면 애매한 사진

    np.save(OUT_DIR / "embeddings.npy", emb)
    np.save(OUT_DIR / "labels.npy", meta["label"].to_numpy())
    meta.to_csv(OUT_DIR / "meta.csv", index=False, encoding="utf-8-sig")
    pd.Series(class_names).to_csv(OUT_DIR / "class_names.csv", index=False, header=["char"], encoding="utf-8-sig")

    print(f"\n저장 완료 → {OUT_DIR}")
    print(f"  embeddings.npy {emb.shape}  labels.npy {meta['label'].nunique()}종  meta.csv {len(meta):,}행")
    print("\n도메인 자동 구분 결과")
    print(meta["domain"].value_counts().to_frame("장수").assign(
        비율=lambda d: (d["장수"] / len(meta) * 100).round(1).astype(str) + "%"))
    print("\n시즌별")
    print(pd.crosstab(meta["season"], meta["domain"]))


if __name__ == "__main__":
    main()
