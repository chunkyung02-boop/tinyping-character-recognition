"""캐글에 올릴 노트북 만들기 — kaggle/retrain.py(학습 코드, '# %%' 로 셀 구분) + 이번 회차 값(PARAMS)

맨 위 셀에 PARAMS(사용자 사진 임시 링크 · 캐릭터 목록 · 설정)를 넣어서 노트북 하나로 만듦
→ 캐글 화면에서도 셀별 실행 결과를 볼 수 있음
"""
import json
from pathlib import Path

TEMPLATE = Path(__file__).resolve().parent / "kaggle" / "retrain.py"
SLUG = "tiniping-retrain"
DATASETS = ("tiniping-originals", "tiniping-current-model")


def _cell(kind: str, lines: list[str]) -> dict:
    while lines and not lines[-1].strip():
        lines.pop()
    src = [ln + "\n" for ln in lines]
    if src:
        src[-1] = src[-1].rstrip("\n")
    cell = {"cell_type": kind, "metadata": {}, "source": src}
    if kind == "code":
        cell.update(execution_count=None, outputs=[])
    return cell


def build_notebook(params: dict, template: Path = TEMPLATE) -> dict:
    cells, kind, buf = [], None, []
    for line in template.read_text(encoding="utf-8").splitlines():
        if line.startswith("# %%"):
            if kind:
                cells.append(_cell(kind, buf))
            kind, buf = ("markdown" if "[markdown]" in line else "code"), []
            continue
        if kind == "markdown":
            line = line[2:] if line.startswith("# ") else line.lstrip("#")
        buf.append(line)
    if kind:
        cells.append(_cell(kind, buf))
    first = _cell("code", ["# 이번 회차 값 — 재학습 서버(trainer)가 자동으로 넣음", "import json",
                           "PARAMS = json.loads(" + repr(json.dumps(params, ensure_ascii=False)) + ")"])
    at = 1 if cells and cells[0]["cell_type"] == "markdown" else 0
    cells.insert(at, first)
    return {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                                         "language_info": {"name": "python"}},
            "nbformat": 4, "nbformat_minor": 5}


def kernel_metadata(username: str, machine_shape: str = "NvidiaTeslaT4") -> dict:
    return {
        "id": f"{username}/{SLUG}", "title": SLUG, "code_file": "retrain.ipynb",
        "language": "python", "kernel_type": "notebook", "is_private": True,
        "enable_gpu": True, "enable_internet": True, "machine_shape": machine_shape,
        "dataset_sources": [f"{username}/{d}" for d in DATASETS],
        "competition_sources": [], "kernel_sources": [], "model_sources": [],
    }


def write_kernel_dir(folder: Path, params: dict, username: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "retrain.ipynb").write_text(json.dumps(build_notebook(params), ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / "kernel-metadata.json").write_text(json.dumps(kernel_metadata(username), indent=2), encoding="utf-8")
    return folder
