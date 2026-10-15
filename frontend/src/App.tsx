import { Suspense, useCallback, useEffect, useState } from 'react'
import { Canvas } from '@react-three/fiber'
import { ContactShadows, Environment, Lightformer, Sparkles, useProgress } from '@react-three/drei'
import Character from './components/Character'
import Tiniping from './components/Tiniping'
import RunWorld from './components/RunWorld'
import { characterConfig as cfg } from './characterConfig'

// 주소 끝에 ?still 을 붙이면 움직임 최소화 모드로 확인 가능
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches || location.search.includes('still')

function useTabVisible() {
  const [visible, setVisible] = useState(!document.hidden)
  useEffect(() => {
    const on = () => setVisible(!document.hidden)
    document.addEventListener('visibilitychange', on)
    return () => document.removeEventListener('visibilitychange', on)
  }, [])
  return visible
}

function Loading({ onDone }: { onDone: () => void }) {
  const real = useProgress()
  const [fake, setFake] = useState(0) // .glb가 없을 땐 짧게 채워지는 연출용 진행률
  useEffect(() => {
    if (cfg.modelPath) return
    const id = setInterval(() => setFake((v) => Math.min(v + 8, 100)), 60)
    return () => clearInterval(id)
  }, [])
  const progress = cfg.modelPath ? real.progress : fake
  const done = progress >= 100 && !real.active
  const [hide, setHide] = useState(false)
  useEffect(() => {
    if (!done) return
    const t1 = setTimeout(() => setHide(true), 400)
    const t2 = setTimeout(onDone, 800)
    return () => { clearTimeout(t1); clearTimeout(t2) }
  }, [done, onDone])

  return (
    <div className={`loading ${hide ? 'fade' : ''}`}>
      <div className="loading-heart">♥</div>
      <div className="heart-bar">
        {Array.from({ length: 10 }, (_, i) => (
          <span key={i} className={progress >= (i + 1) * 10 ? 'on' : ''}>♥</span>
        ))}
      </div>
      <p>티니핑을 부르는 중... {Math.round(progress)}%</p>
    </div>
  )
}

function Stage3D({ started, arrived, onArrive }: { started: boolean; arrived: boolean; onArrive: () => void }) {
  const tabVisible = useTabVisible()
  return (
    <Canvas
      shadows
      dpr={[1, 2]}
      frameloop={tabVisible ? 'always' : 'never'}
      camera={{ position: cfg.camera.position, fov: cfg.camera.fov }}
      onCreated={({ camera }) => camera.lookAt(...cfg.camera.lookAt)}
      gl={{ alpha: true, antialias: true }}
    >
      <hemisphereLight args={['#ffffff', '#ff9cc8', 0.8]} />
      <directionalLight position={[3, 7, 6]} intensity={1.8} castShadow shadow-mapSize={[1024, 1024]} />
      {/* 외부 파일 없이 만든 부드러운 반사광 */}
      <Environment resolution={128}>
        <Lightformer intensity={2} position={[0, 5, 5]} scale={[10, 5, 1]} color="#ffffff" />
        <Lightformer intensity={1.5} position={[-5, 1, 2]} scale={[5, 5, 1]} color="#ffd1e6" />
        <Lightformer intensity={1} position={[5, 1, -2]} scale={[5, 5, 1]} color="#ffe6f2" />
      </Environment>

      <Suspense fallback={null}>
        {cfg.modelPath
          ? <Character started={started} reducedMotion={reducedMotion} onArrive={onArrive} />
          : <Tiniping started={started} reducedMotion={reducedMotion} onArrive={onArrive} />}
      </Suspense>

      <RunWorld arrived={arrived} reducedMotion={reducedMotion} />
      <ContactShadows position={[0, 0.01, 0]} opacity={0.4} scale={5} blur={2.4} far={3} color="#d9558f" />
      <Sparkles count={28} scale={[6, 4, 3]} position={[0, 2, 0]} size={4} speed={reducedMotion ? 0 : 0.3} color="#ffffff" />
    </Canvas>
  )
}

const Crown = () => (
  <svg className="crown" viewBox="0 0 64 44" aria-hidden>
    <path d="M6 38 L2 12 L18 24 L32 4 L46 24 L62 12 L58 38 Z" fill="#fff" stroke="#ff6fae" strokeWidth="4" strokeLinejoin="round" />
    <circle cx="32" cy="4" r="4" fill="#ff6fae" />
    <circle cx="2" cy="12" r="3.5" fill="#ff6fae" />
    <circle cx="62" cy="12" r="3.5" fill="#ff6fae" />
    <path d="M26 30 q6 -8 12 0 q-6 8 -12 0z" fill="#ff8fc0" />
  </svg>
)

export default function App() {
  const [loaded, setLoaded] = useState(false)
  const [arrived, setArrived] = useState(false) // 캐릭터 도착 → 버튼 등장
  const onArrive = useCallback(() => setArrived(true), [])
  const [toast, setToast] = useState('')

  const soon = (name: string) => {
    setToast(`${name} 기능은 준비 중이에요!`)
    setTimeout(() => setToast(''), 1800)
  }

  // iOS는 기울기 센서 사용에 허락이 필요 → 첫 터치 때 요청
  const askTilt = () => {
    const D = DeviceOrientationEvent as unknown as { requestPermission?: () => Promise<string> }
    D.requestPermission?.().catch(() => {})
  }

  return (
    <div className={`app ${arrived ? 'arrived' : ''}`} onPointerDown={askTilt}>
      <div className="clouds" aria-hidden><i /><i /><i /><i /><i /></div>
      <div className="hearts" aria-hidden>
        {Array.from({ length: 10 }, (_, i) => <span key={i}>♥</span>)}
      </div>

      <section className="stage">
        <div className="arch" aria-hidden />
        <span className="spark s1">✦</span><span className="spark s2">✦</span><span className="spark s3">✦</span>
        <Stage3D started={loaded} arrived={arrived} onArrive={onArrive} />
      </section>

      <section className="panel">
        <div className="logo">
          <Crown />
          <div className="logo-main">
            {'TinyPing'.split('').map((c, i) => <span key={i} style={{ '--i': i } as React.CSSProperties}>{c}</span>)}
          </div>
          <div className="logo-sub">Classifier</div>
        </div>
        <p className="desc">
          사진 속 티니핑을 찾아보세요!<br />
          AI가 이미지를 분석해 어떤 티니핑인지 분류해드려요.
        </p>
        <button className="btn-main reveal" style={{ '--d': '0s' } as React.CSSProperties} onClick={() => soon('분류')} tabIndex={arrived ? 0 : -1}>
          <svg viewBox="0 0 24 24" className="ico-play" aria-hidden><path d="M7 4.5v15a1 1 0 0 0 1.5.86l12.5-7.5a1 1 0 0 0 0-1.72L8.5 3.64A1 1 0 0 0 7 4.5z" /></svg>
          <span>시작하기</span>
          <svg viewBox="0 0 24 24" className="ico-arrow" aria-hidden><path d="M4 12h15M13 6l6 6-6 6" /></svg>
        </button>
        <div className="divider reveal" style={{ '--d': '.12s' } as React.CSSProperties} aria-hidden><i />♥<i /></div>
        <div className="btn-row reveal" style={{ '--d': '.22s' } as React.CSSProperties}>
          <button onClick={() => soon('사용법')}>사용법</button>
          <button onClick={() => soon('기록')}>기록</button>
          <button onClick={() => soon('설정')}>설정</button>
        </div>
        <small className="credit reveal" style={{ '--d': '.32s' } as React.CSSProperties}>비상업 포트폴리오 · 캐릭터 저작권 SAMG엔터테인먼트</small>
      </section>

      {!loaded && <Loading onDone={() => setLoaded(true)} />}
      {toast && <div className="toast">{toast}</div>}
    </div>
  )
}
