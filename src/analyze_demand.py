"""티니핑 이름/종류 질문 수요 근거자료 생성.

- 질문글 2개 CSV를 링크 기준 중복 제거
- IP별 질문 밀도 비교 + 비율검정(z)
- 표(CSV) 2개, 그래프(PNG) 2개를 results/demand/ 에 저장
"""
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "data" / "수집 데이터"
OUT = ROOT / "results" / "demand"
OUT.mkdir(parents=True, exist_ok=True)

plt.rcParams["font.family"] = "Malgun Gothic"
plt.rcParams["axes.unicode_minus"] = False


def load_posts():
    """질문글 2개 파일을 합쳐 링크 기준 중복 제거."""
    frames = []
    for name in ["티니핑_이름종류질문.csv", "티니핑_질문글_질문만.csv"]:
        df = pd.read_csv(SRC_DIR / name, encoding="utf-8-sig", dtype=str)
        df["파일"] = name
        frames.append(df)
    raw = pd.concat(frames, ignore_index=True)
    uniq = raw.drop_duplicates(subset="링크", keep="first").copy()
    # '이름, 종류' 처럼 복합 유형은 별도 라벨로 묶어 표기
    uniq["유형그룹"] = uniq["질문유형"].apply(
        lambda v: "복합" if "," in str(v) else str(v)
    )
    return raw, uniq


def two_prop_z(k1, n1, k2, n2):
    p = (k1 + k2) / (n1 + n2)
    se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2))
    return (k1 / n1 - k2 / n2) / se


def p_value(z):
    """양측 p-value (정규근사)."""
    return 2 * (1 - 0.5 * (1 + math.erf(abs(z) / math.sqrt(2))))


def build_density():
    df = pd.read_csv(SRC_DIR / "티니핑_IP비교_질문밀도.csv", encoding="utf-8-sig")
    agg = df.groupby("IP").agg(
        질문글수=("지식iN 글수", "sum"),
        브랜드전체=("브랜드 전체", "first"),
    )
    agg["질문밀도(%)"] = (agg["질문글수"] / agg["브랜드전체"] * 100).round(2)

    base = agg.loc["티니핑"]
    rows = []
    for ip in agg.index:
        o = agg.loc[ip]
        if ip == "티니핑":
            z = p = ratio = float("nan")
        else:
            z = two_prop_z(base.질문글수, base.브랜드전체, o.질문글수, o.브랜드전체)
            p = p_value(z)
            ratio = (base.질문글수 / base.브랜드전체) / (o.질문글수 / o.브랜드전체)
        rows.append({"IP": ip, "z(티니핑 대비)": round(z, 2),
                     "p": f"{p:.1e}" if p == p else "-",
                     "티니핑 배수": round(ratio, 2)})
    return agg.reset_index(), pd.DataFrame(rows), df


def chart_density(agg):
    fig, ax = plt.subplots(figsize=(6, 4))
    colors = ["#E4572E" if ip == "티니핑" else "#B8B8B8" for ip in agg["IP"]]
    ax.bar(agg["IP"], agg["질문밀도(%)"], color=colors)
    for x, y in zip(agg["IP"], agg["질문밀도(%)"]):
        ax.text(x, y + 0.2, f"{y}%", ha="center", fontsize=11)
    ax.set_ylabel("질문 밀도 (%)")
    ax.set_title("브랜드 전체 글 대비 '이름·종류' 질문 비중")
    ax.set_ylim(0, agg["질문밀도(%)"].max() * 1.25)
    fig.tight_layout()
    fig.savefig(OUT / "01_질문밀도_IP비교.png", dpi=150)
    plt.close(fig)


def chart_posts(uniq):
    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    for ax, col, title in [
        (axes[0], "유형그룹", "질문 유형 분포"),
        (axes[1], "출처", "수집 출처 분포"),
    ]:
        vc = uniq[col].value_counts()
        ax.bar(vc.index, vc.values, color="#4C6EF5")
        for x, y in zip(vc.index, vc.values):
            ax.text(x, y + max(vc.values) * 0.02, str(y), ha="center", fontsize=10)
        ax.set_title(f"{title} (n={len(uniq)})")
        ax.set_ylim(0, max(vc.values) * 1.15)
    fig.tight_layout()
    fig.savefig(OUT / "02_질문글_분포.png", dpi=150)
    plt.close(fig)


def main():
    raw, uniq = load_posts()
    agg, test, detail = build_density()

    uniq.to_csv(OUT / "질문글_중복제거.csv", index=False, encoding="utf-8-sig")
    agg.to_csv(OUT / "표1_IP별_질문밀도.csv", index=False, encoding="utf-8-sig")
    test.to_csv(OUT / "표2_비율검정.csv", index=False, encoding="utf-8-sig")
    uniq["유형그룹"].value_counts().rename_axis("질문유형").reset_index(
        name="건수"
    ).to_csv(OUT / "표3_질문유형_분포.csv", index=False, encoding="utf-8-sig")

    chart_density(agg)
    chart_posts(uniq)

    print(f"원본 합계 {len(raw)}행 → 중복 제거 후 {len(uniq)}건")
    print(uniq["유형그룹"].value_counts().to_string())
    print(uniq["출처"].value_counts().to_string())
    print()
    print(agg.to_string(index=False))
    print(test.to_string(index=False))
    print(f"\n저장 위치: {OUT}")


if __name__ == "__main__":
    main()
