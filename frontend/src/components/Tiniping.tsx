// 3D 모델이 준비되기 전까지 쓰는 "코드로 만든" 핑크 캐릭터.
// 도형(공·캡슐·도넛)을 조립하고, 관절을 코드로 움직여 뛰기 → 손 흔들기 → 대기를 연출합니다.
import { useEffect, useMemo, useRef } from 'react'
import { useFrame } from '@react-three/fiber'
import * as THREE from 'three'
import { characterConfig as cfg } from '../characterConfig'
import { runState } from '../runState'

type Phase = 'wait' | 'run' | 'pose' | 'idle'
const { damp, clamp } = THREE.MathUtils

const mat = (color: string, extra: THREE.MeshPhysicalMaterialParameters = {}) =>
  new THREE.MeshPhysicalMaterial({ color, roughness: 0.55, sheen: 0.8, sheenColor: '#ffffff', sheenRoughness: 0.5, clearcoat: 0.2, ...extra })

const M = {
  skin: mat('#fcd9e7'),
  ear: mat('#f9c3da'),
  pink: mat('#f7629f', { clearcoat: 0.5, roughness: 0.4 }),
  hair: mat('#f56aa8'),
  belly: mat('#fff7fb'),
  gold: new THREE.MeshStandardMaterial({ color: '#f5c14f', metalness: 0.7, roughness: 0.3 }),
  eye: new THREE.MeshStandardMaterial({ color: '#3a0a24', roughness: 0.2 }),
  iris: new THREE.MeshStandardMaterial({ color: '#c42a6e', roughness: 0.2 }),
  white: new THREE.MeshBasicMaterial({ color: '#ffffff' }),
  mouth: new THREE.MeshStandardMaterial({ color: '#9c1f45', roughness: 0.5 }),
  tongue: new THREE.MeshStandardMaterial({ color: '#ff8fb1', roughness: 0.5 }),
  blush: new THREE.MeshBasicMaterial({ color: '#ff8fbd', transparent: true, opacity: 0.45, depthWrite: false }),
}

const sphere = new THREE.SphereGeometry(1, 32, 24)

export function heartGeometry() {
  const s = new THREE.Shape()
  s.moveTo(5, 5)
  s.bezierCurveTo(5, 5, 4, 0, 0, 0)
  s.bezierCurveTo(-6, 0, -6, 7, -6, 7)
  s.bezierCurveTo(-6, 11, -3, 15.4, 5, 19)
  s.bezierCurveTo(12, 15.4, 16, 11, 16, 7)
  s.bezierCurveTo(16, 7, 16, 0, 10, 0)
  s.bezierCurveTo(7, 0, 5, 5, 5, 5)
  const g = new THREE.ExtrudeGeometry(s, { depth: 3, bevelEnabled: true, bevelSize: 2, bevelThickness: 2, bevelSegments: 6, curveSegments: 24 })
  g.center()
  g.rotateZ(Math.PI)
  return g
}

// 머리 표면 위 한 점에 붙이는 부품 (normal 방향을 바라봄)
function OnHead({ dir, r = 0.93, children }: { dir: [number, number, number]; r?: number; children: React.ReactNode }) {
  const n = new THREE.Vector3(...dir).normalize()
  const q = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 0, 1), n)
  return <group position={n.clone().multiplyScalar(r).toArray()} quaternion={q}>{children}</group>
}

function Eye({ side }: { side: 1 | -1 }) {
  return (
    <group>
      <mesh geometry={sphere} material={M.eye} scale={[0.24, 0.3, 0.08]} />
      <mesh geometry={sphere} material={M.iris} scale={[0.19, 0.23, 0.06]} position={[0, -0.05, 0.03]} />
      <mesh geometry={sphere} material={M.eye} scale={[0.1, 0.12, 0.05]} position={[0, -0.05, 0.06]} />
      <mesh geometry={sphere} material={M.white} scale={0.08} position={[-0.07 * side, 0.1, 0.09]} />
      <mesh geometry={sphere} material={M.white} scale={0.035} position={[0.08 * side, -0.12, 0.08]} />
      {/* 속눈썹 */}
      <mesh material={M.eye} position={[0.14 * side, 0.24, 0.02]} rotation={[0, 0, side * -0.6]}>
        <capsuleGeometry args={[0.018, 0.1, 4, 8]} />
      </mesh>
    </group>
  )
}

// 귀 끝 돌돌 말린 부분: 크기가 줄어드는 공을 나선으로 배치
function Curl({ side, material = M.pink }: { side: 1 | -1; material?: THREE.Material }) {
  const balls = useMemo(() => Array.from({ length: 22 }, (_, i) => {
    const u = i / 21
    const a = Math.PI + u * 2.1 * Math.PI
    const r = 0.34 * (1 - 0.72 * u)
    return { pos: [side * (0.34 + r * Math.cos(a)), r * Math.sin(a), 0] as [number, number, number], s: 0.23 * (1 - 0.55 * u) }
  }), [side])
  return <>{balls.map((b, i) => <mesh key={i} geometry={sphere} material={material} position={b.pos} scale={b.s} castShadow />)}</>
}

export default function Tiniping({ started, reducedMotion, onArrive }: { started: boolean; reducedMotion: boolean; onArrive: () => void }) {
  const arrive = useRef(onArrive)
  arrive.current = onArrive
  const heart = useMemo(heartGeometry, [])
  const r = {
    root: useRef<THREE.Group>(null!), body: useRef<THREE.Group>(null!), head: useRef<THREE.Group>(null!),
    earL: useRef<THREE.Group>(null!), earR: useRef<THREE.Group>(null!),
    armL: useRef<THREE.Group>(null!), armR: useRef<THREE.Group>(null!),
    legL: useRef<THREE.Group>(null!), legR: useRef<THREE.Group>(null!),
    eyes: useRef<THREE.Group>(null!),
  }
  const phase = useRef<Phase>('wait')
  const pt = useRef(0) // 현재 단계 경과 시간
  const J = useRef<Record<string, number>>({}) // 관절 현재값 (부드럽게 따라감)
  const look = useRef({ yaw: 0, pitch: 0, next: 2.5 })
  const blink = useRef({ next: 2, t: -1 })
  const tilt = useRef({ x: 0, y: 0 })

  useEffect(() => {
    if (!started || phase.current !== 'wait') return
    phase.current = reducedMotion ? 'idle' : 'run'
    pt.current = 0
    if (reducedMotion) arrive.current()
  }, [started, reducedMotion])

  useEffect(() => {
    if (reducedMotion) return
    const onTilt = (e: DeviceOrientationEvent) => {
      tilt.current.x = clamp((e.gamma ?? 0) / 45, -1, 1)
      tilt.current.y = clamp(((e.beta ?? 45) - 45) / 45, -1, 1)
    }
    window.addEventListener('deviceorientation', onTilt)
    return () => window.removeEventListener('deviceorientation', onTilt)
  }, [reducedMotion])

  useFrame((state, rawDt) => {
    const dt = Math.min(rawDt, 0.1)
    const t = state.clock.elapsedTime
    pt.current += dt
    const p = phase.current
    const T: Record<string, number> = {
      y: 0, lean: 0, squash: 1, yaw: 0, pitch: 0, roll: 0,
      armLx: 0, armLz: -0.55, armRx: 0, armRz: 0.55, legLx: 0, legRx: 0,
      earLx: 0.12, earLz: -0.38, earRx: 0.12, earRz: 0.38,
    }
    let speed = 7 // 관절이 목표를 따라가는 빠르기 (작을수록 느긋 = 자연스러운 전환)

    if (p === 'run') {
      const k = Math.min(pt.current / cfg.runDuration, 1)
      runState.maxSpeed = (2 * Math.abs(cfg.startZ)) / cfg.runDuration
      runState.speed = runState.maxSpeed * (1 - k)
      const c = t * 12
      T.y = Math.abs(Math.sin(c)) * 0.25
      T.lean = 0.2
      T.legLx = Math.sin(c) * 0.9; T.legRx = -Math.sin(c) * 0.9
      T.armLx = -Math.sin(c) * 0.9; T.armRx = Math.sin(c) * 0.9
      T.earLx = -0.6 + Math.sin(c * 2) * 0.15; T.earRx = -0.6 + Math.cos(c * 2) * 0.15
      T.earLz = -0.5; T.earRz = 0.5
      speed = 18
      if (k >= 1) { phase.current = 'idle'; pt.current = 0; runState.speed = 0; arrive.current() }
    } else if (p === 'pose') {
      const s = pt.current
      T.y = s < 0.5 ? Math.sin((s / 0.5) * Math.PI) * 0.4 : 0 // 깡총
      T.squash = s > 0.45 && s < 0.7 ? 0.9 : 1 // 착지 찌그러짐
      T.armRz = 2.6 + Math.sin(s * 14) * 0.35 // 손 흔들기
      T.armLz = -0.9
      T.legLx = 0.8 // 한 발 들기
      T.roll = -0.15; T.yaw = 0.15
      T.earLz = -0.4; T.earRz = 0.45
      if (s > 2.4) { phase.current = 'idle'; pt.current = 0 }
    } else if (p === 'idle') {
      if (!reducedMotion) {
        const L = look.current
        L.next -= dt
        if (L.next <= 0) {
          L.next = 3 + Math.random() * 3
          const center = Math.random() < 0.35
          L.yaw = center ? 0 : (Math.random() < 0.5 ? -1 : 1) * (0.25 + Math.random() * 0.3)
          L.pitch = center ? 0 : (Math.random() - 0.5) * 0.25
        }
        const breathe = Math.sin(t * 2)
        T.squash = 1 + breathe * 0.02
        T.yaw = L.yaw + tilt.current.x * 0.4
        T.pitch = L.pitch + tilt.current.y * 0.25
        T.roll = L.yaw * -0.25
        T.armLz = -0.55 - Math.sin(t * 1.3) * 0.1
        T.armRz = 0.55 + Math.sin(t * 1.3 + 0.8) * 0.1
        T.legLx = Math.sin(t * 0.7) * 0.05; T.legRx = -Math.sin(t * 0.7) * 0.05
        T.earLz = -0.38 + Math.sin(t * 1.6) * 0.06; T.earRz = 0.38 - Math.sin(t * 1.6 + 0.6) * 0.06
        T.earLx = 0.12 + Math.sin(t * 1.1) * 0.05; T.earRx = 0.12 + Math.sin(t * 1.1 + 1) * 0.05
      }
      speed = 5
    }

    // 목표값으로 부드럽게 이동 (귀는 한 박자 늦게 → 출렁이는 느낌)
    const cur = J.current
    for (const key in T) {
      if (cur[key] === undefined) { cur[key] = T[key]; continue }
      cur[key] = damp(cur[key], T[key], key.startsWith('ear') ? speed * 0.55 : speed, dt)
    }

    r.root.current.position.set(0, cur.y, 0)
    r.body.current.rotation.x = cur.lean
    r.body.current.scale.set(2 - cur.squash, cur.squash, 2 - cur.squash)
    r.head.current.rotation.set(cur.pitch, cur.yaw, cur.roll)
    r.armL.current.rotation.set(cur.armLx, 0, cur.armLz)
    r.armR.current.rotation.set(cur.armRx, 0, cur.armRz)
    r.legL.current.rotation.x = cur.legLx
    r.legR.current.rotation.x = cur.legRx
    r.earL.current.rotation.set(cur.earLx, 0, cur.earLz)
    r.earR.current.rotation.set(cur.earRx, 0, cur.earRz)

    // 눈 깜빡임
    const B = blink.current
    B.next -= dt
    if (B.next <= 0 && B.t < 0 && !reducedMotion) { B.t = 0; B.next = 2 + Math.random() * 3 }
    let eyeY = 1
    if (B.t >= 0) { B.t += dt; eyeY = 1 - Math.sin(Math.min(B.t / 0.16, 1) * Math.PI) * 0.9; if (B.t > 0.16) B.t = -1 }
    r.eyes.current.scale.y = eyeY
  })

  return (
    <group ref={r.root} visible={started} scale={cfg.scale}>
      <group ref={r.body}>
        {/* 다리 */}
        {([-1, 1] as const).map((s) => (
          <group key={s} ref={s < 0 ? r.legL : r.legR} position={[s * 0.24, 0.6, 0]}>
            <mesh material={M.skin} position={[0, -0.25, 0]} castShadow><capsuleGeometry args={[0.17, 0.2, 8, 16]} /></mesh>
            <mesh geometry={sphere} material={M.skin} position={[0, -0.5, 0.06]} scale={[0.2, 0.14, 0.26]} castShadow />
          </group>
        ))}
        {/* 몸통 + 배 무늬 + 목걸이 */}
        <mesh geometry={sphere} material={M.skin} position={[0, 0.98, 0]} scale={[0.58, 0.64, 0.5]} castShadow />
        <mesh geometry={sphere} material={M.belly} position={[0, 0.9, 0.36]} scale={[0.36, 0.42, 0.16]} />
        <mesh material={M.gold} position={[0, 0.9, 0.52]}><torusGeometry args={[0.13, 0.025, 12, 32, Math.PI * 1.4]} /></mesh>
        <mesh material={M.gold} position={[0, 0.92, 0.52]}><coneGeometry args={[0.06, 0.18, 16]} /></mesh>
        <mesh material={M.pink} position={[0, 1.5, 0]} rotation={[Math.PI / 2, 0, 0]}><torusGeometry args={[0.3, 0.06, 12, 40]} /></mesh>
        <mesh geometry={heart} material={M.gold} position={[0, 1.4, 0.34]} scale={0.009} />
        {/* 팔 */}
        {([-1, 1] as const).map((s) => (
          <group key={s} ref={s < 0 ? r.armL : r.armR} position={[s * 0.46, 1.32, 0.05]}>
            <mesh material={M.skin} position={[0, -0.25, 0]} castShadow><capsuleGeometry args={[0.12, 0.28, 8, 16]} /></mesh>
            <mesh geometry={sphere} material={M.skin} position={[0, -0.48, 0]} scale={0.15} castShadow />
          </group>
        ))}

        {/* 머리 */}
        <group ref={r.head} position={[0, 1.5, 0]}>
          <group position={[0, 0.88, 0]}>
            <mesh geometry={sphere} material={M.skin} scale={[1.02, 0.92, 0.92]} castShadow />
            <group ref={r.eyes}>
              <OnHead dir={[-0.34, -0.14, 0.93]} r={0.87}><Eye side={-1} /></OnHead>
              <OnHead dir={[0.34, -0.14, 0.93]} r={0.87}><Eye side={1} /></OnHead>
            </group>
            <OnHead dir={[0, -0.3, 1]} r={0.93}><mesh geometry={sphere} material={M.pink} scale={[0.035, 0.03, 0.03]} /></OnHead>
            <OnHead dir={[0, -0.5, 0.87]} r={0.9}>
              <mesh geometry={sphere} material={M.mouth} scale={[0.13, 0.11, 0.05]} />
              <mesh geometry={sphere} material={M.tongue} position={[0, -0.05, 0.03]} scale={[0.08, 0.045, 0.03]} />
            </OnHead>
            {([-1, 1] as const).map((s) => (
              <OnHead key={s} dir={[s * 0.6, -0.35, 0.72]} r={0.97}>
                <mesh material={M.blush}><circleGeometry args={[0.13, 24]} /></mesh>
              </OnHead>
            ))}
            {/* 앞머리 + 정수리 컬 */}
            <mesh geometry={sphere} material={M.hair} position={[0, 0.6, 0.1]} scale={[0.72, 0.4, 0.66]} castShadow />
            <mesh material={M.hair} position={[0.22, 0.36, 0.8]} rotation={[0.2, 0.2, 0]} castShadow><torusGeometry args={[0.17, 0.11, 16, 32]} /></mesh>
            <group position={[-0.2, 0.92, 0.25]} rotation={[-0.5, 0, 0.2]} scale={0.8}><Curl side={1} material={M.hair} /></group>

            {/* 귀 (코드로 흔들림) */}
            {([-1, 1] as const).map((s) => (
              <group key={s} ref={s < 0 ? r.earL : r.earR} position={[s * 0.7, 0.42, 0.05]}>
                <mesh material={M.ear} position={[0, -1.15, 0]} scale={[1.25, 1, 0.55]} castShadow>
                  <capsuleGeometry args={[0.3, 1.9, 8, 24]} />
                </mesh>
                <group position={[0, -2.25, 0.05]}><Curl side={s} /></group>
                <mesh geometry={heart} material={M.pink} position={[s * -0.12, 0.22, 0.62]} rotation={[0.2, 0, s * -0.35]} scale={0.026} castShadow />
              </group>
            ))}
          </group>
        </group>
      </group>
    </group>
  )
}
