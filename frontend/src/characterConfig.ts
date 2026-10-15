// ★ 캐릭터 교체는 이 파일만 고치면 됩니다 ★
// modelPath 가 null 이면 → 코드로 만든 임시 핑크 캐릭터(components/Tiniping.tsx)
// .glb 를 쓰면 → public/models/ 에 넣고 modelPath 에 경로, 아래 애니메이션·뼈 이름을 맞추세요.
// (뼈 이름의 점(.)·콜론(:)은 three.js가 자동으로 지우므로 "mixamorig:Head" → "mixamorigHead" 처럼 적습니다)

type Vec3 = [number, number, number]

export const characterConfig = {
  // 주소 끝 ?model=/models/파일.glb 로 다른 모델 미리보기 가능
  modelPath: (new URLSearchParams(location.search).get('model') ?? '/models/hachuping.glb') as string | null, // null 이면 코드로 만든 임시 캐릭터

  // .glb 안의 애니메이션 이름 (없으면 null)
  animations: {
    run: 'Running' as string | null,
    pose: null as string | null, // 도착 후 1회 동작 (예: 'You_Groove'), 없으면 바로 대기
    idle: null as string | null, // 대기 동작이 없으면 기본 자세 + idlePose 로 코드가 만듦
  },
  runTimeScale: 1, // 달리기 동작 속도
  poseDuration: 4.5, // 도착 후 동작을 몇 초만 보여줄지 (긴 댄스는 잘라서)

  // 코드로 움직일 뼈 이름 (없으면 null → 그 움직임은 건너뜀)
  bones: {
    head: 'mixamorigHead',
    spine: 'mixamorigSpine1',
    armL: 'mixamorigLeftArm',
    armR: 'mixamorigRightArm',
    foreArmL: 'mixamorigLeftForeArm',
    foreArmR: 'mixamorigRightForeArm',
  } as Record<string, string | null>,

  // 다리 뼈 이름 (절뚝거림 보정에 사용, 없으면 보정 안 함)
  legs: { upL: 'mixamorigLeftUpLeg', upR: 'mixamorigRightUpLeg', footL: 'mixamorigLeftFoot', footR: 'mixamorigRightFoot' },

  // 대기 자세: 기본 자세에서 각 뼈를 얼마나 돌릴지 (라디안, [x, y, z])
  idlePose: {
    armL: [0, 0, 0],
    armR: [0, 0, 0],
    foreArmL: [0, 0, 0],
    foreArmR: [0, 0, 0],
  } as Record<string, Vec3>,

  height: 3.4, // 화면 속 캐릭터 키 (모델 크기와 상관없이 이 높이로 맞춤)
  scale: 1,
  rotationY: 0, // 캐릭터가 카메라 반대를 보면 Math.PI 로
  startZ: -24, // 달려올 거리 (배경이 이만큼 흘러감)
  runDuration: 3.2, // 도착까지 걸리는 시간(초)
  crossFade: 0.4, // 동작 전환 부드러움(초)

  // 주소 끝 ?zoom=3 으로 확대해서 보기 (확인용)
  camera: { position: (location.search.includes('side') ? [8, 0.25, 0.01] : [0, 1.9, 10.5]) as Vec3, lookAt: (location.search.includes('side') ? [0, 0.9, 0] : [0, 1.6, 0]) as Vec3, fov: 34 / Number(new URLSearchParams(location.search).get('zoom') ?? 1) },
}
