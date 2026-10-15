# %% [markdown]
# # 🏆 티니핑 판별기 — 자동 재학습 (캐글)
#
# 재학습 서버(trainer)가 이 노트북을 만들어 올리고 실행합니다. 사람이 누를 필요 없음.
#
# ```
# 1. 이번 회차 값 (trainer 가 맨 위 셀에 넣음: 사용자 사진 임시 링크 · 캐릭터 목록 · 설정)
# 2. 사용자 사진 받기 (Supabase 임시 링크 · 10% 넘게 실패하면 중단)
# 3. 재료 합치기: 원본 나누기 그대로(캐릭터당 35장) + 사용자 학습 사진(캐릭터당 최대 35장)
# 4. 학습 — notebooks/siglip2_train.ipynb 와 같은 코드 · 같은 하이퍼파라미터 (Early Stopping)
# 5. 비슷한 핑 파일(lda64) 만들기 — ml/retrain_eval.py 와 같은 방식
# 6. 같은 시험지로 [지금 모델] vs [새 모델] 채점 → result.json (교체 결정은 trainer 가 함)
# ```
# 출력(/kaggle/working): `model/` · `lda64.joblib` · `smoke/` · `result.json` — 사용자 사진은 출력에 남기지 않음

# %%
import copy
import csv
import json
import os
import random
import shutil
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import joblib
import numpy as np
import requests
import torch
import torch.nn as nn
from PIL import Image
from sklearn.discriminant_analysis import LinearDiscriminantAnalysis
from sklearn.metrics import f1_score
from sklearn.neighbors import KNeighborsClassifier
from torch.utils.data import DataLoader, Dataset
from torchvision import transforms
from transformers import AutoImageProcessor, AutoModelForImageClassification, get_cosine_schedule_with_warmup
from transformers.utils import logging as hf_logging

hf_logging.set_verbosity_error()

if "PARAMS" not in globals():                    # 노트북 밖(내 PC 시험)에서는 파일로 받음
    PARAMS = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))

CFG = {                                          # notebooks/siglip2_train.ipynb 1단계와 같은 값
    "MODEL_NAME": "google/siglip2-base-patch16-224", "IMG_SIZE": 224, "BATCH_SIZE": 16, "EPOCHS": 30,
    "LR_HEAD": 1e-3, "LR_BACKBONE": 1e-5, "WEIGHT_DECAY": 0.05, "UNFREEZE_LAST_N": 2, "LABEL_SMOOTHING": 0.1,
    "WARMUP_RATIO": 0.1, "PATIENCE": 5, "SEED": 42,
    "USER_PER_CLASS": 35, "MAX_FAIL": 0.1, "CONF": 0.6, "K": 5, "MAX_ORIG_TEST_PER_CLASS": None,
    **PARAMS.get("cfg", {}),
}
RUN_ID = PARAMS["run_id"]
CLASSES = PARAMS["classes"]                      # 지금 서비스 모델의 캐릭터 순서 그대로
OUT = Path(PARAMS.get("paths", {}).get("out", "/kaggle/working"))
TMP = Path(PARAMS.get("paths", {}).get("tmp", "/tmp/retrain"))       # 출력(/kaggle/working)에 안 남는 곳
OUT.mkdir(parents=True, exist_ok=True)
TMP.mkdir(parents=True, exist_ok=True)
NUM_WORKERS = 0 if os.name == "nt" else 2


def seed_everything(seed):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    torch.cuda.manual_seed_all(seed)


seed_everything(CFG["SEED"])
device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
use_amp = device.type == "cuda"
# bf16 은 Ampere(연산 능력 8) 이상만 → T4 같은 GPU 는 fp16 + GradScaler (기존 코드에서 바뀐 곳)
AMP_DTYPE = torch.bfloat16 if use_amp and torch.cuda.get_device_capability()[0] >= 8 else torch.float16
GPU = torch.cuda.get_device_name(0) if use_amp else "cpu"
print(f"회차 {RUN_ID} · {GPU} · {AMP_DTYPE} · 캐릭터 {len(CLASSES)}종 · 사용자 사진 {len(PARAMS['items'])}장")

# %% [markdown]
# ## 입력 찾기 — 원본 사진 데이터셋 · 지금 모델 데이터셋

# %%
def find_file(name: str, roots=("/kaggle/input",)) -> Path:
    for root in roots:
        for p in sorted(Path(root).rglob(name)) if Path(root).exists() else []:
            return p
    raise FileNotFoundError(f"{name} 을 찾을 수 없어요 ({roots})")


def image_root(meta_dir: Path) -> Path:
    """meta.csv 의 경로(merged/…)가 풀리는 폴더. 압축 파일이면 풀어서 씀"""
    for cand in (meta_dir, meta_dir / "images"):
        if (cand / "merged").is_dir():
            return cand
    for z in sorted(meta_dir.rglob("*.zip")):
        dest = TMP / "orig"
        if not (dest / "merged").is_dir():
            with zipfile.ZipFile(z) as f:
                f.extractall(dest)
        if (dest / "merged").is_dir():
            return dest
    raise FileNotFoundError("원본 사진 폴더(merged)를 찾을 수 없어요")


paths = PARAMS.get("paths", {})
META_CSV = Path(paths["meta_csv"]) if paths.get("meta_csv") else find_file("meta.csv")
IMG_ROOT = Path(paths["image_root"]) if paths.get("image_root") else image_root(META_CSV.parent)
CUR_DIR = Path(paths["current_model"]) if paths.get("current_model") else find_file("version.json").parent
GRADED_AGAINST = json.loads((CUR_DIR / "version.json").read_text(encoding="utf-8"))["version"]
print("원본:", META_CSV, "| 사진:", IMG_ROOT, "| 지금 모델:", CUR_DIR, GRADED_AGAINST)

# %% [markdown]
# ## 사용자 사진 받기 (임시 링크 — 몇 시간 뒤 사라짐)

# %%
USER_DIR = TMP / "user"
USER_DIR.mkdir(parents=True, exist_ok=True)


def fetch(item):
    dest = USER_DIR / f"{item['req_id']}.jpg"
    for _ in range(3):
        try:
            r = requests.get(item["url"], timeout=30)
            if r.status_code == 200 and r.content:
                dest.write_bytes(r.content)
                Image.open(dest).verify()
                return item, dest
        except Exception:
            time.sleep(1)
    return item, None


with ThreadPoolExecutor(16) as pool:
    fetched = list(pool.map(fetch, PARAMS["items"]))
user_ok = [(it, p) for it, p in fetched if p is not None]
user_failed = len(fetched) - len(user_ok)
print(f"사용자 사진 {len(user_ok)}/{len(fetched)}장 받음 · 실패 {user_failed}")
if fetched and user_failed / len(fetched) > CFG["MAX_FAIL"]:
    raise RuntimeError(f"사용자 사진을 {user_failed}/{len(fetched)}장 못 받았어요 (10% 초과 → 중단)")

# %% [markdown]
# ## 재료 합치기
# | 구분 | 원본 | 사용자 |
# |---|---|---|
# | train | 지금 모델 회차 나누기 그대로 (캐릭터당 31장) | 캐릭터당 최대 35장 (최신 순) |
# | val | 지금 모델 회차 나누기 그대로 (4장) | 안 씀 → Early Stopping 기준이 매번 같음 |
# | test | 4,682장 고정 | 영구 시험용 (사진 지문으로 20%) |

# %%
label_of = {n: i for i, n in enumerate(CLASSES)}
orig = {"train": [], "val": [], "test": []}
with META_CSV.open(encoding="utf-8-sig") as f:
    for r in csv.DictReader(f):
        if CLASSES[int(r["label"])] != r["char"]:
            raise ValueError(f"원본 정답 번호와 캐릭터 순서가 달라요: {r['char']}")
        orig[r["split"]].append((IMG_ROOT / r["rel"], int(r["label"]), r.get("domain") or ""))

if CFG["MAX_ORIG_TEST_PER_CLASS"]:              # 리허설용: 시험 사진 줄이기
    seen = {}
    keep = []
    for p, y, d in orig["test"]:
        seen[y] = seen.get(y, 0) + 1
        if seen[y] <= CFG["MAX_ORIG_TEST_PER_CLASS"]:
            keep.append((p, y, d))
    orig["test"] = keep

user_train, user_test, per_class = [], [], {}
for it, p in sorted(user_ok, key=lambda x: x[0]["created_at"], reverse=True):   # 최신 순
    y = label_of.get(it["label"])
    if y is None:
        continue
    if it["split"] == "test":
        user_test.append((p, y, "사용자"))
    elif per_class.get(y, 0) < CFG["USER_PER_CLASS"]:
        per_class[y] = per_class.get(y, 0) + 1
        user_train.append((p, y, "사용자"))

N = {"orig_train": len(orig["train"]), "orig_val": len(orig["val"]), "orig_test": len(orig["test"]),
     "user_train": len(user_train), "user_test": len(user_test), "user_failed": user_failed}
print(json.dumps(N, ensure_ascii=False))

# %% [markdown]
# ## 전처리 · 데이터 증강 (기존 3단계와 같음)

# %%
def load_rgb(path):
    """투명 배경 PNG도 흰 배경으로 합쳐서 RGB로 변환"""
    img = Image.open(path)
    if img.mode in ("P", "LA", "RGBA"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


class Letterbox:
    """비율을 유지하면서 정사각형으로 맞춤 — 남는 부분은 흰 여백"""

    def __init__(self, size, fill=(255, 255, 255)):
        self.size, self.fill = size, fill

    def __call__(self, img):
        w, h = img.size
        s = self.size / max(w, h)
        img = img.resize((max(1, round(w * s)), max(1, round(h * s))), Image.BICUBIC)
        canvas = Image.new("RGB", (self.size, self.size), self.fill)
        canvas.paste(img, ((self.size - img.width) // 2, (self.size - img.height) // 2))
        return canvas


IMG_SIZE = CFG["IMG_SIZE"]
processor = AutoImageProcessor.from_pretrained(CFG["MODEL_NAME"])
MEAN, STD = processor.image_mean, processor.image_std
train_tf = transforms.Compose([
    Letterbox(IMG_SIZE),
    transforms.RandomResizedCrop(IMG_SIZE, scale=(0.6, 1.0), ratio=(0.9, 1.1)),
    transforms.RandomHorizontalFlip(p=0.5),
    transforms.RandomRotation(10, fill=255),
    transforms.ColorJitter(brightness=0.2, contrast=0.2, saturation=0.2),
    transforms.ToTensor(),
    transforms.Normalize(MEAN, STD),
])
eval_tf = transforms.Compose([Letterbox(IMG_SIZE), transforms.ToTensor(), transforms.Normalize(MEAN, STD)])


class CharDataset(Dataset):
    def __init__(self, rows, transform, preload=True):
        self.paths = [p for p, _, _ in rows]
        self.labels = [y for _, y, _ in rows]
        self.images = [load_rgb(p) for p in self.paths] if preload else None   # 학습용은 미리 메모리에 → 빠름
        self.transform = transform

    def __len__(self):
        return len(self.labels)

    def __getitem__(self, i):
        img = self.images[i] if self.images is not None else load_rgb(self.paths[i])
        return self.transform(img), self.labels[i]


train_rows = orig["train"] + user_train
train_loader = DataLoader(CharDataset(train_rows, train_tf), batch_size=CFG["BATCH_SIZE"], shuffle=True)
val_loader = DataLoader(CharDataset(orig["val"], eval_tf), batch_size=CFG["BATCH_SIZE"], shuffle=False)
print(f"학습 {len(train_rows)}장 (원본 {N['orig_train']} + 사용자 {N['user_train']}) · 검증 {N['orig_val']}장")

# %% [markdown]
# ## 모델 불러오기 + 동결/해제 (기존 4단계와 같음)

# %%
model = AutoModelForImageClassification.from_pretrained(
    CFG["MODEL_NAME"], num_labels=len(CLASSES), id2label=dict(enumerate(CLASSES)), label2id=label_of,
    ignore_mismatched_sizes=True,
)
for n, p in model.named_parameters():
    p.requires_grad = n.startswith("classifier")
blocks = model.vision_model.encoder.layers
if CFG["UNFREEZE_LAST_N"] > 0:
    for block in blocks[-CFG["UNFREEZE_LAST_N"]:]:
        for p in block.parameters():
            p.requires_grad = True
model.to(device)

# %% [markdown]
# ## 학습 (기존 5단계와 같음 — 차등 학습률 · Cosine · Label Smoothing · Early Stopping)

# %%
head_params = [p for n, p in model.named_parameters() if p.requires_grad and n.startswith("classifier")]
body_params = [p for n, p in model.named_parameters() if p.requires_grad and not n.startswith("classifier")]
optimizer = torch.optim.AdamW(
    [{"params": head_params, "lr": CFG["LR_HEAD"]}, {"params": body_params, "lr": CFG["LR_BACKBONE"]}],
    weight_decay=CFG["WEIGHT_DECAY"])
total_steps = CFG["EPOCHS"] * len(train_loader)
scheduler = get_cosine_schedule_with_warmup(optimizer, int(total_steps * CFG["WARMUP_RATIO"]), total_steps)
criterion = nn.CrossEntropyLoss(label_smoothing=CFG["LABEL_SMOOTHING"])
scaler = torch.amp.GradScaler("cuda", enabled=use_amp and AMP_DTYPE == torch.float16)


def run_epoch(loader, train):
    """1 epoch 학습 또는 검증 → (평균 loss, 정확도)"""
    model.train(train)
    total_loss, correct, n = 0.0, 0, 0
    with torch.set_grad_enabled(train):
        for x, y in loader:
            x, y = x.to(device), y.to(device)
            with torch.autocast(device_type=device.type, dtype=AMP_DTYPE, enabled=use_amp):
                logits = model(pixel_values=x).logits
                loss = criterion(logits.float(), y)
            if train:
                optimizer.zero_grad()
                scaler.scale(loss).backward()
                scaler.step(optimizer)
                scaler.update()
                scheduler.step()
            total_loss += loss.item() * y.size(0)
            correct += (logits.argmax(1) == y).sum().item()
            n += y.size(0)
    return total_loss / n, correct / n


history = {"train_loss": [], "val_loss": [], "train_acc": [], "val_acc": []}
best_val_loss, best_epoch, best_state, counter = float("inf"), 0, None, 0
start = time.time()
for epoch in range(1, CFG["EPOCHS"] + 1):
    tr_loss, tr_acc = run_epoch(train_loader, train=True)
    va_loss, va_acc = run_epoch(val_loader, train=False)
    for k, v in zip(history, (tr_loss, va_loss, tr_acc, va_acc)):
        history[k].append(v)
    mark = ""
    if va_loss < best_val_loss:
        best_val_loss, best_epoch, counter = va_loss, epoch, 0
        best_state = copy.deepcopy(model.state_dict())
        mark = "  ★ best"
    else:
        counter += 1
    print(f"[{epoch:02d}] train loss {tr_loss:.4f} acc {tr_acc:.3f} | val loss {va_loss:.4f} acc {va_acc:.3f}{mark}")
    if counter >= CFG["PATIENCE"]:
        print(f"Early Stop! (epoch {epoch})")
        break
train_seconds = round(time.time() - start)
model.load_state_dict(best_state)
model.save_pretrained(OUT / "model")
processor.save_pretrained(OUT / "model")
print(f"학습 {train_seconds}초 · best epoch {best_epoch} → {OUT / 'model'}")

# %% [markdown]
# ## 채점 준비 — 특징(768) · 확률 계산 (서버 inference.py 와 같은 계산)

# %%
def l2(x):
    return x / (np.linalg.norm(x, axis=1, keepdims=True) + 1e-12)


@torch.no_grad()
def forward(m, rows):
    """특징(패치 평균 768, L2) + 확률"""
    m.eval()
    loader = DataLoader(CharDataset(rows, eval_tf, preload=False), batch_size=32, num_workers=NUM_WORKERS)
    feats, probs = [], []
    for x, _ in loader:
        with torch.autocast(device_type=device.type, dtype=AMP_DTYPE, enabled=use_amp):
            f = m.vision_model(pixel_values=x.to(device)).last_hidden_state.mean(1)
            p = m.classifier(f).float().softmax(-1)
        feats.append(f.float().cpu().numpy())
        probs.append(p.cpu().numpy())
    return l2(np.concatenate(feats)), np.concatenate(probs)


def build_ml(X_fit, y_fit):
    """비슷한 핑 파일 — ml/retrain_eval.py 와 같은 방식 (LDA 64 → L2, kNN 갤러리)"""
    lda = LinearDiscriminantAnalysis(n_components=min(64, len(CLASSES) - 1)).fit(X_fit, y_fit)
    Z = l2(lda.transform(X_fit))
    cent = l2(np.stack([Z[y_fit == c].mean(0) for c in range(len(CLASSES))]))
    return {"nca": lda, "centroids": cent, "class_names": list(CLASSES), "gallery_z": Z.astype(np.float32),
            "gallery_y": y_fit, "feature": "재학습 SigLIP2 패치 평균 768 → LDA 64 → L2",
            "fit_split": "train+val+user_train", "run": RUN_ID}


test_rows = orig["test"] + user_test
y_test = np.array([y for _, y, _ in test_rows])
dom = np.array([d for _, _, d in test_rows])
is_orig = np.arange(len(test_rows)) < len(orig["test"])


def pct(mask_ok):
    return round(float(np.mean(mask_ok)) * 100, 2) if len(mask_ok) else None


def score(X, P, art):
    """같은 시험지 점수 — 교체 기준에 쓰는 숫자"""
    pred, conf = P.argmax(1), P.max(1)
    knn = KNeighborsClassifier(CFG["K"], metric="cosine").fit(art["gallery_z"], art["gallery_y"])
    second = knn.predict(l2(art["nca"].transform(X)))
    direct = (conf >= CFG["CONF"]) & (second == pred)
    ok = pred == y_test
    o = is_orig
    return {
        "orig_acc": pct(ok[o]),
        "orig_macro_f1": round(f1_score(y_test[o], pred[o], average="macro") * 100, 2),
        "orig_real_acc": pct(ok[o & (dom == "실사")]),
        "orig_anime_acc": pct(ok[o & (dom == "애니")]),
        "user_acc": pct(ok[~o]),
        "direct_precision": pct(ok[direct]),
        "direct_rate": pct(direct),
        "wrong": int((~ok).sum()),
    }, pred, conf

# %% [markdown]
# ## 새 모델: 비슷한 핑 파일 + 채점

# %%
fit_rows = orig["train"] + orig["val"] + user_train
X_fit, _ = forward(model, fit_rows)
y_fit = np.array([y for _, y, _ in fit_rows])
cand_ml = build_ml(X_fit, y_fit)
joblib.dump(cand_ml, OUT / "lda64.joblib")
X_new, P_new = forward(model, test_rows)
cand, pred_new, conf_new = score(X_new, P_new, cand_ml)
print("새 모델:", json.dumps(cand, ensure_ascii=False))

# %% [markdown]
# ## 지금 모델: 같은 시험지로 채점

# %%
del model
torch.cuda.empty_cache()
cur_model = AutoModelForImageClassification.from_pretrained(CUR_DIR).to(device)
if [cur_model.config.id2label[i] for i in range(len(CLASSES))] != list(CLASSES):
    raise ValueError("지금 모델의 캐릭터 순서가 이번 회차 목록과 달라요")
cur_ml = joblib.load(CUR_DIR / "lda64.joblib")
X_cur, P_cur = forward(cur_model, test_rows)
current, _, _ = score(X_cur, P_cur, cur_ml)
print("지금 모델:", json.dumps(current, ensure_ascii=False))

# %% [markdown]
# ## 시험 판별용 사진(smoke) + result.json
# 판별 서버가 교체 전에 이 사진들로 새 모델을 시험 → 예상 답과 같아야 교체 (파일 깨짐 · 전처리 차이 확인)

# %%
smoke = OUT / "smoke"
smoke.mkdir(exist_ok=True)
expected = {}
for i in np.argsort(-conf_new):
    if len(expected) >= 5:
        break
    p = test_rows[i][0]
    if is_orig[i] and pred_new[i] == y_test[i] and CLASSES[pred_new[i]] not in expected.values():
        name = f"s{len(expected) + 1}{Path(p).suffix.lower()}"
        shutil.copy(p, smoke / name)
        expected[name] = CLASSES[int(pred_new[i])]
(smoke / "expected.json").write_text(json.dumps(expected, ensure_ascii=False, indent=2), encoding="utf-8")

result = {
    "run_id": RUN_ID, "status": "ok", "graded_against": GRADED_AGAINST, "classes": list(CLASSES), "n": N,
    "gpu": GPU, "dtype": str(AMP_DTYPE).replace("torch.", ""), "train_seconds": train_seconds,
    "best_epoch": best_epoch, "epochs_run": len(history["val_loss"]), "best_val_loss": round(best_val_loss, 4),
    "best_val_acc": round(history["val_acc"][best_epoch - 1], 4), "history": history,
    "current": current, "candidate": cand,
}
(OUT / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
shutil.rmtree(USER_DIR, ignore_errors=True)     # 사용자 사진은 남기지 않음
print("완료 →", OUT / "result.json")
