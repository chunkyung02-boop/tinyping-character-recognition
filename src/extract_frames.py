"""
유튜브 티니핑 영상에서 프레임 추출 스크립트

사용법:
  1. 아래 VIDEO_URLS에 티니핑 유튜브 영상 URL 추가
  2. python src/extract_frames.py 실행
  3. data/frames/ 폴더에 프레임 저장됨
  4. 프레임을 보면서 캐릭터별로 data/raw/캐릭터명/ 폴더에 수동 분류

※ 프레임 추출 후 수동 분류가 필요하지만,
   크롤링보다 훨씬 정확하고 다양한 각도의 이미지를 확보할 수 있음
"""
import os
import subprocess
import sys
from pathlib import Path

try:
    import cv2
except ImportError:
    print("opencv 설치 중...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "opencv-python", "-q"])
    import cv2

BASE_DIR = Path(__file__).resolve().parent.parent
FRAMES_DIR = BASE_DIR / "data" / "frames"

# ============================================================
# 여기에 티니핑 유튜브 영상 URL을 추가하세요
# 공식 채널: https://www.youtube.com/@CatchTiniping
# 추천: 캐릭터 소개 영상, 에피소드 하이라이트, 뮤직비디오
# ============================================================
VIDEO_URLS = [
    # 예시 (실제 URL로 교체 필요):
    # "https://www.youtube.com/watch?v=XXXXXXXXX",
]

FRAME_INTERVAL = 30  # 30프레임마다 1장 캡처 (약 1초 간격)
MIN_SIZE = 200       # 최소 가로/세로 픽셀


def download_video(url, output_dir):
    """yt-dlp로 영상 다운로드"""
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / "%(title)s.%(ext)s"
    cmd = [
        "yt-dlp",
        "-f", "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720]",
        "--merge-output-format", "mp4",
        "-o", str(output_path),
        "--no-playlist",
        url,
    ]
    print(f"  다운로드 중: {url}")
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  다운로드 실패: {result.stderr[:200]}")
        return None

    for f in output_dir.glob("*.mp4"):
        return f
    return None


def extract_frames(video_path, output_dir, interval=FRAME_INTERVAL):
    """영상에서 일정 간격으로 프레임 추출"""
    output_dir.mkdir(parents=True, exist_ok=True)
    cap = cv2.VideoCapture(str(video_path))

    if not cap.isOpened():
        print(f"  영상 열기 실패: {video_path}")
        return 0

    fps = cap.get(cv2.CAP_PROP_FPS)
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    video_name = video_path.stem[:30]
    count = 0
    saved = 0

    print(f"  총 {total_frames}프레임, {interval}프레임 간격으로 추출")

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        if count % interval == 0:
            h, w = frame.shape[:2]
            if w >= MIN_SIZE and h >= MIN_SIZE:
                filename = f"{video_name}_f{count:06d}.jpg"
                filepath = output_dir / filename
                cv2.imwrite(str(filepath), frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
                saved += 1

        count += 1

    cap.release()
    print(f"  {saved}장 추출 완료")
    return saved


def main():
    print("=" * 50)
    print("티니핑 유튜브 영상 프레임 추출")
    print("=" * 50)

    if not VIDEO_URLS:
        print("\n⚠ VIDEO_URLS가 비어있습니다!")
        print("\n이 스크립트를 사용하려면:")
        print("1. src/extract_frames.py 파일을 열어서")
        print("2. VIDEO_URLS 리스트에 유튜브 URL을 추가하세요")
        print("\n추천 검색어:")
        print('  - "캐치 티니핑 시즌1 하이라이트"')
        print('  - "하츄핑 모음"')
        print('  - "티니핑 캐릭터 소개"')
        print('  - "캐치 티니핑 뮤직비디오"')
        print(f"\n공식 채널: https://www.youtube.com/@CatchTiniping")

        print("\n" + "=" * 50)
        print("또는 수동 수집 가이드:")
        print("=" * 50)
        print("""
방법 1) 유튜브에서 직접 캡처
  - 티니핑 영상 재생 → 캐릭터 나올 때 일시정지 → 캡처(Win+Shift+S)
  - data/raw/캐릭터명/ 폴더에 저장

방법 2) 네이버/구글 이미지 검색
  - "하츄핑 캐릭터 PNG" 등으로 검색
  - 캐릭터가 잘 보이는 이미지만 선별 저장

방법 3) 공식 앱/사이트
  - 캐치티니핑 공식 사이트 캐릭터 소개 페이지
  - 티니핑 관련 쇼핑몰 상품 이미지

※ 캐릭터당 100장 목표, 다양한 각도/배경 확보
※ 최소 224x224 픽셀 이상
        """)
        return

    tmp_dir = BASE_DIR / "data" / "_tmp_videos"
    total_saved = 0

    for i, url in enumerate(VIDEO_URLS, 1):
        print(f"\n[{i}/{len(VIDEO_URLS)}]")
        video_path = download_video(url, tmp_dir)
        if video_path:
            saved = extract_frames(video_path, FRAMES_DIR, FRAME_INTERVAL)
            total_saved += saved
            video_path.unlink()

    if tmp_dir.exists():
        try:
            tmp_dir.rmdir()
        except OSError:
            pass

    print(f"\n{'=' * 50}")
    print(f"총 {total_saved}장 프레임 추출 완료")
    print(f"저장 위치: {FRAMES_DIR}")
    print(f"\n다음 단계:")
    print(f"  1. {FRAMES_DIR} 폴더의 이미지를 확인")
    print(f"  2. 캐릭터별로 data/raw/캐릭터명/ 폴더에 분류")
    print(f"  3. 캐릭터당 100장 이상 확보 목표")


if __name__ == "__main__":
    main()
