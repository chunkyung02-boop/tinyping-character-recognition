"""
유튜브 영상 프레임 추출 + CLIP 자동 분류
- 유튜브 영상 다운로드 -> 프레임 추출 -> 참조 이미지와 CLIP 유사도 비교 -> 자동 분류
- 캐릭터당 100장 목표

사용법:
  1. data/raw/캐릭터명/ 폴더에 참조 이미지 3~5장 넣기 (완료됨)
  2. 아래 VIDEO_URLS에 티니핑 유튜브 URL 추가
  3. python src/youtube_smart_collect.py 실행
"""
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image
from transformers import CLIPModel, CLIPProcessor

BASE_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"
TEMP_DIR = Path(__file__).resolve().parent.parent / "data" / "_tmp_video"
TARGET_COUNT = 100
SIMILARITY_THRESHOLD = 0.70
FRAME_INTERVAL = 15  # 15프레임마다 1장 (약 0.5초 간격, 더 촘촘하게)

# ============================================================
# 여기에 티니핑 유튜브 영상 URL 추가
# 추천: 캐릭터별 모음, 에피소드, 하이라이트
# ============================================================
VIDEO_URLS = [
    "https://youtu.be/Nxgwtwa6X_8",  # 시즌1 1화~5화
    "https://youtu.be/KMbAO24M7L8",  # 시즌1 6화~10화
]


class YouTubeSmartCollector:
    def __init__(self):
        print("CLIP 모델 로딩 중...")
        self.model = CLIPModel.from_pretrained("openai/clip-vit-base-patch32")
        self.processor = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32")
        self.model.eval()
        self.global_hashes = set()
        self.char_embeddings = {}
        self.char_counts = {}
        print("CLIP 준비 완료\n")

    def get_image_embedding(self, image):
        """PIL Image의 CLIP 임베딩 추출"""
        try:
            if not isinstance(image, Image.Image):
                image = Image.open(image).convert("RGB")
            inputs = self.processor(images=image, return_tensors="pt")
            with torch.no_grad():
                out = self.model.get_image_features(pixel_values=inputs["pixel_values"])
            if hasattr(out, "pooler_output"):
                emb = out.pooler_output
            elif hasattr(out, "shape"):
                emb = out
            else:
                emb = out.pooler_output
            return emb / emb.norm(dim=-1, keepdim=True)
        except Exception as e:
            return None

    def load_references(self):
        """모든 캐릭터의 참조 이미지 임베딩 로드"""
        print("참조 이미지 로딩 중...")
        for char_dir in sorted(BASE_DIR.iterdir()):
            if not char_dir.is_dir():
                continue
            name = char_dir.name
            files = [
                f for f in char_dir.glob("*")
                if f.is_file() and f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp")
            ]
            if not files:
                print(f"  {name}: 참조 이미지 없음 (건너뜀)")
                continue

            embeddings = []
            for f in files:
                emb = self.get_image_embedding(f)
                if emb is not None:
                    embeddings.append(emb)
                self.global_hashes.add(self._file_hash(f))

            if embeddings:
                self.char_embeddings[name] = embeddings
                self.char_counts[name] = len(files)
                print(f"  {name}: 참조 {len(files)}장, 임베딩 {len(embeddings)}개")

        print(f"\n총 {len(self.char_embeddings)}개 캐릭터 준비 완료\n")

    def classify_frame(self, frame_image):
        """프레임을 가장 유사한 캐릭터로 분류"""
        frame_emb = self.get_image_embedding(frame_image)
        if frame_emb is None:
            return None, 0.0

        best_char = None
        best_score = 0.0

        for name, ref_embs in self.char_embeddings.items():
            if self.char_counts.get(name, 0) >= TARGET_COUNT:
                continue
            for ref_emb in ref_embs:
                score = (frame_emb @ ref_emb.T).item()
                if score > best_score:
                    best_score = score
                    best_char = name

        if best_score >= SIMILARITY_THRESHOLD:
            return best_char, best_score
        return None, best_score

    def _file_hash(self, path):
        h = hashlib.md5()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
        return h.hexdigest()

    def _frame_hash(self, frame):
        return hashlib.md5(frame.tobytes()[:4096]).hexdigest()

    def download_video(self, url):
        """yt-dlp로 영상 다운로드"""
        TEMP_DIR.mkdir(parents=True, exist_ok=True)
        output = TEMP_DIR / "%(title).30s.%(ext)s"
        cmd = [
            "yt-dlp",
            "--js-runtimes", "node",
            "--remote-components", "ejs:github",
            "-f", "best[height<=480][ext=mp4]/best[height<=480]",
            "-o", str(output),
            "--no-playlist",
            url,
        ]
        print(f"  다운로드 중: {url}")
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            print(f"  다운로드 실패: {result.stderr[:200]}")
            return None

        for f in TEMP_DIR.glob("*.mp4"):
            return f
        return None

    def process_video(self, video_path):
        """영상에서 프레임 추출 -> CLIP 분류 -> 자동 저장"""
        cap = cv2.VideoCapture(str(video_path))
        if not cap.isOpened():
            print(f"  영상 열기 실패")
            return

        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS)
        duration = total_frames / fps if fps > 0 else 0
        print(f"  총 {total_frames}프레임 ({duration:.0f}초), {FRAME_INTERVAL}프레임 간격으로 분석")

        frame_idx = 0
        saved_total = 0
        checked = 0

        while True:
            ret, frame = cap.read()
            if not ret:
                break

            if frame_idx % FRAME_INTERVAL == 0:
                h, w = frame.shape[:2]
                if w >= 200 and h >= 200:
                    fh = self._frame_hash(frame)
                    if fh not in self.global_hashes:
                        self.global_hashes.add(fh)
                        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                        pil_img = Image.fromarray(rgb)

                        char_name, score = self.classify_frame(pil_img)
                        checked += 1

                        if char_name:
                            save_dir = BASE_DIR / char_name
                            count = self.char_counts.get(char_name, 0)
                            save_path = save_dir / f"{char_name}_yt_{count:04d}.jpg"
                            _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
                            save_path.write_bytes(buf.tobytes())
                            self.char_counts[char_name] = count + 1
                            saved_total += 1

                            if checked % 10 == 0 or True:
                                print(f"    + f{frame_idx:06d} -> {char_name} ({score:.2f}) [{self.char_counts[char_name]}/{TARGET_COUNT}]")

            frame_idx += 1

            # 모든 캐릭터가 100장 채우면 조기 종료
            if self.char_embeddings and all(self.char_counts.get(n, 0) >= TARGET_COUNT for n in self.char_embeddings):
                print("  모든 캐릭터 100장 달성! 조기 종료")
                break

        cap.release()
        print(f"  영상 처리 완료: {checked}프레임 분석, {saved_total}장 저장")

    def print_status(self):
        print(f"\n{'=' * 55}")
        print("  current status")
        print("=" * 55)
        total = 0
        for name in sorted(self.char_embeddings.keys()):
            count = self.char_counts.get(name, 0)
            total += count
            filled = min(count, TARGET_COUNT)
            bar = "#" * (filled // 5) + "." * max(0, 20 - filled // 5)
            status = "O" if count >= TARGET_COUNT else "-"
            print(f"  {status} {name} {bar} {count}/{TARGET_COUNT}")
        print(f"\n  total {total}")


def main():
    print("=" * 55)
    print("  유튜브 프레임 + CLIP 자동 분류 수집기")
    print("=" * 55)

    if not VIDEO_URLS:
        print("\n[!] VIDEO_URLS가 비어있습니다!")
        print("\n이 스크립트를 사용하려면:")
        print("  1. src/youtube_smart_collect.py 파일 열기")
        print("  2. VIDEO_URLS 리스트에 유튜브 URL 추가")
        print("\n추천 검색어:")
        print('  - "캐치티니핑 시즌1 1화"')
        print('  - "캐치티니핑 하이라이트"')
        print('  - "캐치티니핑 모음"')
        print(f"\n공식 채널: https://www.youtube.com/@CatchTiniping")
        return

    collector = YouTubeSmartCollector()
    collector.load_references()
    collector.print_status()

    for i, url in enumerate(VIDEO_URLS, 1):
        print(f"\n{'-' * 55}")
        print(f"[{i}/{len(VIDEO_URLS)}] 영상 처리")
        print(f"{'-' * 55}")

        video_path = collector.download_video(url)
        if video_path:
            collector.process_video(video_path)
            video_path.unlink()  # 영상 삭제
            collector.print_status()

    # 임시 폴더 정리
    if TEMP_DIR.exists():
        shutil.rmtree(TEMP_DIR, ignore_errors=True)

    collector.print_status()
    print("\n완료! 부족한 캐릭터는 영상 URL을 더 추가하고 다시 실행하세요.")


if __name__ == "__main__":
    main()
