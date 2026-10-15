// 달리는 동안 흘러가는 배경: 바닥 무늬, 스쳐 지나가는 하트, 속도선, 카메라 흔들림
// 도착하면 바닥은 사라지고 받침대가 솟아오름
import { useMemo, useRef } from 'react'
import { useFrame, useThree } from '@react-three/fiber'
import * as THREE from 'three'
import { runState } from '../runState'
import { heartGeometry } from './Tiniping'
import { characterConfig as cfg } from '../characterConfig'

const { damp } = THREE.MathUtils
const TILE = 5 // 바닥 무늬 한 칸 길이
const NEAR = 8, FAR = -70 // 물체가 흘러가는 구간

function roadTexture() {
  const c = document.createElement('canvas')
  c.width = c.height = 256
  const g = c.getContext('2d')!
  g.fillStyle = '#ffb3d2'
  g.fillRect(0, 0, 256, 256)
  g.fillStyle = '#ffc9df'
  g.fillRect(0, 0, 256, 128) // 줄무늬 → 흘러가는 게 잘 보임
  g.fillStyle = '#ffffff'
  g.globalAlpha = 0.8
  g.font = '72px sans-serif'
  g.textAlign = 'center'
  g.textBaseline = 'middle'
  g.fillText('♥', 128, 192)
  const t = new THREE.CanvasTexture(c)
  t.wrapS = t.wrapT = THREE.RepeatWrapping
  t.repeat.set(1, 78 / TILE)
  t.colorSpace = THREE.SRGBColorSpace
  t.anisotropy = 4
  return t
}

// 길 양옆이 부드럽게 사라지게 하는 투명도 그라데이션
function edgeFade() {
  const c = document.createElement('canvas')
  c.width = 128; c.height = 4
  const g = c.getContext('2d')!
  const grad = g.createLinearGradient(0, 0, 128, 0)
  grad.addColorStop(0, '#000'); grad.addColorStop(0.3, '#fff'); grad.addColorStop(0.7, '#fff'); grad.addColorStop(1, '#000')
  g.fillStyle = grad
  g.fillRect(0, 0, 128, 4)
  return new THREE.CanvasTexture(c)
}

const rand = (a: number, b: number) => a + Math.random() * (b - a)

export default function RunWorld({ arrived, reducedMotion }: { arrived: boolean; reducedMotion: boolean }) {
  const camera = useThree((s) => s.camera)
  const tex = useMemo(roadTexture, [])
  const fade = useMemo(edgeFade, [])
  const heart = useMemo(() => heartGeometry(), [])
  const road = useRef<THREE.Mesh>(null!)
  const roadMat = useRef<THREE.MeshBasicMaterial>(null!)
  const pedestal = useRef<THREE.Group>(null!)
  const hearts = useRef<THREE.Group>(null!)
  const lines = useRef<THREE.Group>(null!)
  const lineMat = useMemo(() => new THREE.MeshBasicMaterial({ color: '#ffffff', transparent: true, opacity: 0, depthWrite: false, fog: false, blending: THREE.AdditiveBlending }), [])
  const arrivedAt = useRef<number | null>(null)

  const heartData = useMemo(() => Array.from({ length: 18 }, () => ({
    x: (Math.random() < 0.5 ? -1 : 1) * rand(2.6, 6.5), y: rand(0.4, 4.8), z: rand(FAR, NEAR),
    s: rand(0.012, 0.03), spin: rand(0.5, 2), phase: rand(0, 6),
  })), [])
  const lineData = useMemo(() => Array.from({ length: 36 }, () => {
    const a = rand(0, Math.PI * 2), r = rand(2.2, 6)
    return { x: Math.cos(a) * r, y: 1.8 + Math.sin(a) * r * 0.7, z: rand(FAR * 0.5, NEAR) }
  }), [])

  useFrame((state, rawDt) => {
    const dt = Math.min(rawDt, 0.1)
    const t = state.clock.elapsedTime
    const speed = runState.speed
    const norm = Math.min(speed / runState.maxSpeed, 1)

    // 캐릭터가 카메라 쪽으로 달려옴 → 배경은 캐릭터 뒤쪽(멀리)으로 흘러감
    tex.offset.y -= (speed * dt) / TILE
    roadMat.current.opacity = reducedMotion ? (arrived ? 0 : 1) : damp(roadMat.current.opacity, arrived ? 0 : 1, 3, dt)
    road.current.visible = roadMat.current.opacity > 0.01

    // 하트: 뒤로 스쳐 지나감 (도착 후엔 제자리에서 둥실둥실)
    hearts.current.children.forEach((m, i) => {
      const d = heartData[i]
      d.z -= speed * dt
      if (d.z < FAR) d.z += NEAR - FAR
      m.position.set(d.x, d.y + Math.sin(t * 1.5 + d.phase) * 0.15, d.z)
      m.rotation.set(0, t * d.spin + d.phase, Math.sin(t + d.phase) * 0.3)
    })

    // 속도선: 빠를수록 길고 진하게
    lineMat.opacity = norm * 0.75
    lines.current.visible = norm > 0.02
    lines.current.children.forEach((m, i) => {
      const d = lineData[i]
      d.z -= speed * 2.5 * dt
      if (d.z < FAR * 0.5) d.z += NEAR - FAR * 0.5
      m.position.set(d.x, d.y, d.z)
      m.scale.z = 0.5 + norm * 5
    })

    // 달리는 동안 카메라가 살짝 들썩임
    camera.position.y = cfg.camera.position[1] + Math.sin(t * 9) ** 2 * 0.04 * norm

    // 도착하면 받침대가 통! 하고 솟아오름
    if (arrived && arrivedAt.current === null) arrivedAt.current = t
    const p = arrivedAt.current === null ? 0 : reducedMotion ? 1 : Math.min((t - arrivedAt.current) / 0.6, 1)
    const back = 1 + 2.2 * Math.pow(p - 1, 3) + 1.2 * Math.pow(p - 1, 2) // 살짝 튕기는 곡선
    pedestal.current.scale.setScalar(Math.max(p === 0 ? 0.0001 : back, 0.0001))
    pedestal.current.visible = p > 0
  })

  return (
    <>
      <fog attach="fog" args={['#ffd3e5', 14, 55]} />

      <mesh ref={road} rotation={[-Math.PI / 2, 0, 0]} position={[0, 0.002, (NEAR + FAR) / 2]} receiveShadow>
        <planeGeometry args={[5, NEAR - FAR]} />
        <meshBasicMaterial ref={roadMat} map={tex} alphaMap={fade} transparent depthWrite={false} toneMapped={false} />
      </mesh>

      <group ref={hearts}>
        {heartData.map((d, i) => (
          <mesh key={i} geometry={heart} scale={d.s}>
            <meshStandardMaterial color={i % 3 ? '#ff8fc0' : '#ffffff'} emissive={i % 3 ? '#ff6fae' : '#ffd6e8'} emissiveIntensity={0.45} roughness={0.4} />
          </mesh>
        ))}
      </group>

      <group ref={lines}>
        {lineData.map((_, i) => (
          <mesh key={i} material={lineMat}>
            <boxGeometry args={[0.025, 0.025, 1]} />
          </mesh>
        ))}
      </group>

      <group ref={pedestal} visible={false}>
        <mesh position={[0, -0.16, 0]} receiveShadow>
          <cylinderGeometry args={[1.75, 1.85, 0.32, 64]} />
          <meshPhysicalMaterial color="#ffb8d5" emissive="#ff7fb4" emissiveIntensity={0.35} roughness={0.35} clearcoat={0.6} />
        </mesh>
        <mesh position={[0, -0.48, 0]} receiveShadow>
          <cylinderGeometry args={[2.2, 2.3, 0.32, 64]} />
          <meshPhysicalMaterial color="#ffa6c9" emissive="#ff7fb4" emissiveIntensity={0.4} roughness={0.4} clearcoat={0.4} />
        </mesh>
      </group>
    </>
  )
}
