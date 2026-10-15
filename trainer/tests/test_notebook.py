"""노트북 만들기 — 셀 구분 · PARAMS 셀 · 캐글 설정"""
import json

from notebook import build_notebook, kernel_metadata, write_kernel_dir

TEMPLATE_TEXT = "# %% [markdown]\n# # 제목\n# 설명\n\n# %%\nx = 1\n\n# %%\nprint(PARAMS['run_id'])\n"


def test_cells_split_and_params_first_code_cell(tmp_path):
    t = tmp_path / "t.py"
    t.write_text(TEMPLATE_TEXT, encoding="utf-8")
    nb = build_notebook({"run_id": "r1", "items": [{"label": "뽀송핑", "url": "https://x/y?token='\"'"}]}, t)
    kinds = [c["cell_type"] for c in nb["cells"]]
    assert kinds == ["markdown", "code", "code", "code"]
    assert "".join(nb["cells"][0]["source"]) == "# 제목\n설명"
    ns = {}
    exec("".join(nb["cells"][1]["source"]), ns)          # PARAMS 셀이 그대로 실행되는지 (따옴표 섞여도)
    assert ns["PARAMS"]["items"][0]["url"].endswith("'\"'") and ns["PARAMS"]["run_id"] == "r1"
    assert "".join(nb["cells"][2]["source"]) == "x = 1"


def test_real_template_compiles_after_build():
    nb = build_notebook({"run_id": "r", "items": [], "classes": []})
    code = "\n".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")
    compile(code, "retrain.ipynb", "exec")


def test_kernel_metadata_private_gpu_internet(tmp_path):
    m = kernel_metadata("me")
    assert m["id"] == "me/tiniping-retrain" and m["is_private"] is True
    assert m["enable_gpu"] and m["enable_internet"]
    assert m["dataset_sources"] == ["me/tiniping-originals", "me/tiniping-current-model"]
    d = write_kernel_dir(tmp_path / "k", {"run_id": "r", "items": []}, "me")
    assert json.loads((d / "kernel-metadata.json").read_text())["code_file"] == "retrain.ipynb"
    assert (d / "retrain.ipynb").exists()
