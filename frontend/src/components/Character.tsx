// .glb 캐릭터.
// - 뼈대+애니메이션이 있으면: Run(제자리, 배경이 흘러감) → Pose(있으면) → Idle(동작 또는 기본 자세+코드) + 두리번·숨쉬기
// - 뼈대가 없는 조각상 모델이면: 몸 전체를 코드로 움직임 (깡총 뛰기, 점프 회전, 두리번, 숨쉬기)
// 확인용 주소: ?freeze=Running@0.3  → 해당 동작의 0.3초 장면에서 멈춤
import { useEffect, useMemo, useRef } from 'react'
import { useFrame } from '@react-three/fiber'
import { useGLTF } from '@react-three/drei'
import * as THREE from 'three'
import { characterConfig as cfg } from '../characterConfig'
import { runState } from '../runState'

if (cfg.modelPath) useGLTF.preload(cfg.modelPath)

type Phase = 'wait' | 'run' | 'pose' | 'idle'
const { damp, clamp } = THREE.MathUtils
const freeze = new URLSearchParams(location.search).get('freeze')

// 동작 앞뒤의 빈 구간을 잘라냄 → 반복할 때 멈칫하는 끊김 제거
// (Meshy 동작은 0초가 아니라 0.04~0.07초부터 시작해서, 반복마다 그만큼 자세가 멈췄음)
function trimLoop(clip: THREE.AnimationClip, fps = 30) {
  const start = Math.max(...clip.tracks.map((t) => t.times[0]))
  const end = Math.min(...clip.tracks.map((t) => t.times[t.times.length - 1]))
  if (end - start < 0.1) return
  const n = Math.max(2, Math.round((end - start) * fps))
  clip.tracks = clip.tracks.map((track) => {
    const interp = (track as unknown as { createInterpolant: () => THREE.Interpolant }).createInterpolant()
    const size = track.getValueSize()
    const times = new Float32Array(n + 1)
    const values = new Float32Array((n + 1) * size)
    for (let i = 0; i <= n; i++) {
      times[i] = ((end - start) * i) / n
      values.set(interp.evaluate(start + times[i]), i * size)
    }
    const Track = track.constructor as new (name: string, times: Float32Array, values: Float32Array) => THREE.KeyframeTrack
    return new Track(track.name, times, values)
  })
  clip.resetDuration()
}

// 절뚝거림 보정: 동작 중 왼발·오른발의 가장 낮은 높이가 다르면(모델 기본 자세가 한쪽 발을 든 경우),
// 더 깊이 내려가는 다리의 시작점(허벅지 뼈)을 그 차이만큼 올려 양발 높이를 맞춤. 기본 자세는 그대로.
function balanceLegs(scene: THREE.Object3D, clip: THREE.AnimationClip) {
  if (clip.userData.balanced) return
  clip.userData.balanced = true
  const [upL, upR, footL, footR] = [cfg.legs.upL, cfg.legs.upR, cfg.legs.footL, cfg.legs.footR].map((n) => scene.getObjectByName(n))
  if (!upL || !upR || !footL || !footR) return
  const v = new THREE.Vector3()
  const tmp = new THREE.AnimationMixer(scene)
  const a = tmp.clipAction(clip).play()
  let minL = Infinity, minR = Infinity
  for (let i = 0; i <= 24; i++) {
    tmp.setTime((clip.duration * i) / 24)
    scene.updateMatrixWorld(true)
    minL = Math.min(minL, scene.worldToLocal(footL.getWorldPosition(v)).y)
    minR = Math.min(minR, scene.worldToLocal(footR.getWorldPosition(v)).y)
  }
  a.stop()
  tmp.uncacheRoot(scene)
  scene.updateMatrixWorld(true)
  const diff = minR - minL // 양수면 왼발이 더 깊이 내려감
  if (Math.abs(diff) < 1e-4) return
  const leg = diff > 0 ? upL : upR
  const track = clip.tracks.find((t) => t.name === `${leg.name}.position`)
  if (!track || !leg.parent) return
  // "위로 diff 만큼"을 허벅지 뼈의 부모(엉덩이) 기준 좌표로 변환
  const p0 = leg.getWorldPosition(new THREE.Vector3())
  const p1 = scene.localToWorld(scene.worldToLocal(p0.clone()).add(new THREE.Vector3(0, Math.abs(diff), 0)))
  const d = leg.parent.worldToLocal(p1).sub(leg.parent.worldToLocal(p0))
  const vals = track.values
  for (let i = 0; i < vals.length; i += 3) { vals[i] += d.x; vals[i + 1] += d.y; vals[i + 2] += d.z }
}

type Props = { started: boolean; reducedMotion: boolean; onArrive: () => void }

export default function Character({ started, reducedMotion, onArrive }: Props) {
  const { scene, animations } = useGLTF(cfg.modelPath!)
  const root = useRef<THREE.Group>(null!) // 위치 이동
  const body = useRef<THREE.Group>(null!) // 회전·찌그러짐
  const phase = useRef<Phase>('wait')
  const pt = useRef(0)
  const arrive = useRef(onArrive)
  arrive.current = onArrive

  // 모델 크기를 cfg.height 로 맞추고, 발을 바닥(y=0)·가운데에 둠
  const fit = useMemo(() => {
    scene.traverse((o) => { if ((o as THREE.Mesh).isMesh) { o.castShadow = true; o.frustumCulled = false } })
    const box = new THREE.Box3().setFromObject(scene)
    const size = box.getSize(new THREE.Vector3())
    const center = box.getCenter(new THREE.Vector3())
    const s = cfg.height / size.y
    return { scale: s, offset: [-center.x, -box.min.y, -center.z] as Vec3 }
  }, [scene])

  const mixer = useMemo(() => new THREE.AnimationMixer(scene), [scene])
  const actions = useMemo(() => {
    const get = (name: string | null) => {
      const clip = name ? THREE.AnimationClip.findByName(animations, name) : null
      if (name && !clip) console.warn(`애니메이션 "${name}" 없음 → characterConfig.ts 확인`)
      if (!clip) return null
      if (!clip.userData.fixed) {
        clip.userData.fixed = true
        // 동작 중 캐릭터가 옆·앞뒤로 밀려나지 않게 엉덩이 뼈 좌우(x)·앞뒤(z) 이동을 첫 장면 값으로 고정
        for (const track of clip.tracks) {
          if (!track.name.endsWith('Hips.position')) continue
          const v = track.values
          for (let i = 0; i < v.length; i += 3) { v[i] = v[0]; v[i + 2] = v[2] }
        }
        trimLoop(clip)
      }
      return mixer.clipAction(clip)
    }
    const run = get(cfg.animations.run)
    run?.setEffectiveTimeScale(cfg.runTimeScale)
    return { run, pose: get(cfg.animations.pose), idle: get(cfg.animations.idle) }
  }, [animations, mixer])

  // 발 박힘 방지: 동작 중 발 뼈가 가장 낮게 내려가는 높이를 기본 자세와 비교해, 차이만큼 몸을 "고정값"으로 올림
  // (순간마다 맞추면 몸이 툭툭 튀어서, 동작 원래의 들썩임은 그대로 두고 높이만 한 번 보정)
  const lift = useMemo(() => {
    const result = new Map<THREE.AnimationAction, number>()
    for (const action of Object.values(actions)) if (action) balanceLegs(scene, action.getClip())
    const feet = [cfg.legs.footL, cfg.legs.footR].map((n) => scene.getObjectByName(n)).filter(Boolean) as THREE.Object3D[]
    if (!feet.length) return result
    const v = new THREE.Vector3()
    const lowest = () => {
      scene.updateMatrixWorld(true)
      return Math.min(...feet.map((f) => scene.worldToLocal(f.getWorldPosition(v)).y))
    }
    const rest = lowest()
    const tmp = new THREE.AnimationMixer(scene)
    for (const action of Object.values(actions)) {
      if (!action) continue
      const clip = action.getClip()
      const a = tmp.clipAction(clip).play()
      let min = Infinity
      for (let i = 0; i <= 24; i++) { tmp.setTime((clip.duration * i) / 24); min = Math.min(min, lowest()) }
      a.stop()
      result.set(action, Math.max(0, rest - min))
    }
    tmp.uncacheRoot(scene)
    lowest()
    return result
  }, [scene, actions])
  const rigged = animations.length > 0

  const bones = useMemo(() => {
    const found: Record<string, { bone: THREE.Object3D; rest: THREE.Quaternion }> = {}
    for (const [key, name] of Object.entries(cfg.bones)) {
      if (!name) continue
      const bone = scene.getObjectByName(name)
      if (bone) found[key] = { bone, rest: bone.quaternion.clone() }
      else console.warn(`뼈 "${name}" 없음 → characterConfig.ts 확인`)
    }
    return found
  }, [scene])

  const J = useRef<Record<string, number>>({})
  const look = useRef({ yaw: 0, pitch: 0, next: 2.5 })
  const tilt = useRef({ x: 0, y: 0 })

  const play = (next: THREE.AnimationAction | null, from: THREE.AnimationAction | null) => {
    if (next) {
      next.reset().play()
      if (from && from !== next) from.crossFadeTo(next, cfg.crossFade, false)
    } else from?.fadeOut(cfg.crossFade * 1.5) // 다음 동작이 없으면 기본 자세로 스르르
  }

  useEffect(() => {
    if (!started || phase.current !== 'wait') return
    pt.current = 0
    if (freeze) {
      const [name, time] = freeze.split('@')
      const clip = THREE.AnimationClip.findByName(animations, name)
      if (clip) { const a = mixer.clipAction(clip); a.play(); a.paused = true; a.time = Number(time) || 0 }
      phase.current = 'idle'
      return
    }
    if (reducedMotion) { phase.current = 'idle'; actions.idle?.play(); arrive.current() }
    else { phase.current = 'run'; actions.run?.play() }
  }, [started, reducedMotion, actions, animations, mixer])

  useEffect(() => () => { mixer.stopAllAction() }, [mixer])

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
    const dt = Math.min(rawDt, 0.1) // 탭 복귀 시 순간이동 방지
    const t = state.clock.elapsedTime
    pt.current += dt
    const p = phase.current

    // 코드로 만질 뼈를 기본 자세로 되돌린 뒤 애니메이션 적용
    for (const b of Object.values(bones)) b.bone.quaternion.copy(b.rest)
    mixer.update(dt)

    const T: Record<string, number> = { y: 0, lean: 0, squash: 1, yaw: 0, pitch: 0, roll: 0, spin: 0, idleW: 0 }
    let speed = 7

    if (p === 'run') {
      // 캐릭터는 제자리, 속도만 배경에 전달 (점점 느려지며 도착)
      const k = Math.min(pt.current / cfg.runDuration, 1)
      runState.maxSpeed = (2 * Math.abs(cfg.startZ)) / cfg.runDuration
      runState.speed = runState.maxSpeed * (1 - k)
      actions.run?.setEffectiveTimeScale(cfg.runTimeScale * (0.55 + 0.45 * (1 - k)))
      if (!rigged) {
        const c = t * 11
        const hop = Math.abs(Math.sin(c))
        T.y = hop * 0.35
        T.squash = 0.9 + hop * 0.15
        T.lean = 0.15
        T.roll = Math.sin(c) * 0.12
      }
      speed = 20
      if (k >= 1) {
        phase.current = 'pose'; pt.current = 0
        runState.speed = 0
        arrive.current()
        if (rigged) {
          if (actions.pose) play(actions.pose, actions.run)
          else { phase.current = 'idle'; play(actions.idle, actions.run) }
        }
      }
    } else if (p === 'pose') {
      const s = pt.current
      if (rigged) {
        if (s > cfg.poseDuration) { phase.current = 'idle'; pt.current = 0; play(actions.idle, actions.pose) }
      } else {
        const j = clamp(s / 0.8, 0, 1)
        T.y = Math.sin(j * Math.PI) * 0.9
        T.spin = j * Math.PI * 2
        T.squash = s > 0.75 && s < 0.95 ? 0.85 : 1
        if (s > 1) T.roll = Math.sin((s - 1) * 10) * 0.12 * Math.max(0, 1 - (s - 1) / 1.2)
        speed = 25
        if (s > 2.4) { phase.current = 'idle'; pt.current = 0 }
      }
    } else {
      T.idleW = 1
      if (!reducedMotion && !freeze) {
        const L = look.current
        L.next -= dt
        if (L.next <= 0) {
          L.next = 3 + Math.random() * 3 // 3~6초마다 두리번
          const center = Math.random() < 0.35
          L.yaw = center ? 0 : (Math.random() < 0.5 ? -1 : 1) * (0.3 + Math.random() * 0.3)
          L.pitch = center ? 0 : (Math.random() - 0.5) * 0.15
        }
        T.yaw = L.yaw + tilt.current.x * 0.4
        T.pitch = L.pitch + tilt.current.y * 0.15
        if (!rigged) {
          T.squash = 1 + Math.sin(t * 2) * 0.025
          T.roll = Math.sin(t * 0.9) * 0.05 - L.yaw * 0.1
          T.y = Math.max(0, Math.sin(t * 0.9)) * 0.04
        }
      }
      speed = 4
    }

    const cur = J.current
    for (const key in T) {
      if (cur[key] === undefined || key === 'spin') { cur[key] = T[key]; continue }
      cur[key] = damp(cur[key], T[key], key === 'idleW' ? 2.5 : speed, dt)
    }
    let up = 0
    for (const [action, h] of lift) if (action.isRunning() || action.paused) up += h * action.getEffectiveWeight()
    root.current.position.set(0, cur.y + up * fit.scale * cfg.scale, 0)

    if (rigged) {
      body.current.rotation.set(0, 0, 0)
      const w = freeze ? 0 : cur.idleW
      if (w < 0.001 || actions.idle && w < 0.001) return
      const q = new THREE.Quaternion()
      const e = new THREE.Euler()
      const addRot = (key: string, x: number, y: number, z: number) => {
        const b = bones[key]
        if (b) b.bone.quaternion.multiply(q.setFromEuler(e.set(x * w, y * w, z * w)))
      }
      // 대기 동작이 없으면: 기본 자세 → idlePose (팔 내리기 등)
      if (!actions.idle) for (const [key, r] of Object.entries(cfg.idlePose)) addRot(key, r[0], r[1], r[2])
      if (reducedMotion) return
      const breathe = Math.sin(t * 2)
      addRot('spine', breathe * 0.03, 0, Math.sin(t * 0.9) * 0.03)
      addRot('armL', 0, 0, Math.sin(t * 1.3) * 0.06)
      addRot('armR', 0, 0, -Math.sin(t * 1.3 + 0.8) * 0.06)
      addRot('head', cur.pitch, cur.yaw, cur.yaw * -0.15)
    } else {
      body.current.rotation.set(cur.lean + cur.pitch, cur.yaw + cur.spin, cur.roll)
      body.current.scale.set(1 / Math.sqrt(cur.squash), cur.squash, 1 / Math.sqrt(cur.squash))
    }
  })

  return (
    <group ref={root} visible={started}>
      <group ref={body}>
        <group rotation={[0, cfg.rotationY, 0]} scale={fit.scale * cfg.scale}>
          <primitive object={scene} position={fit.offset} />
        </group>
      </group>
    </group>
  )
}

type Vec3 = [number, number, number]
