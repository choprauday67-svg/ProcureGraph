import { useMemo, useRef } from "react";
import { Canvas, useFrame, useThree } from "@react-three/fiber";
import { Float, Line } from "@react-three/drei";
import * as THREE from "three";

/**
 * The ProcureGraph mark as a slow-turning 3D graph: buyer -> agent hub -> many vendors -> one best quote.
 * Packets travel along the edges to show RFQs going out and quotes coming back.
 */
const HUB = new THREE.Vector3(0, 0, 0);
const BEST = new THREE.Vector3(2.6, 0, 0);
const BUYERS = [new THREE.Vector3(-2.4, 1.5, 0.2), new THREE.Vector3(-2.4, -1.5, -0.2)];

function vendorRing(n: number) {
  const pts: THREE.Vector3[] = [];
  for (let i = 0; i < n; i++) {
    const a = (i / n) * Math.PI * 2;
    pts.push(new THREE.Vector3(0.9 + Math.cos(a) * 0.35, Math.sin(a) * 2.1, Math.cos(a + 1.3) * 1.6));
  }
  return pts;
}

function Packet({ from, to, color, speed, offset }: { from: THREE.Vector3; to: THREE.Vector3; color: string; speed: number; offset: number }) {
  const ref = useRef<THREE.Mesh>(null);
  useFrame(({ clock }) => {
    const t = (clock.elapsedTime * speed + offset) % 1;
    ref.current?.position.lerpVectors(from, to, t);
    if (ref.current) (ref.current.material as THREE.MeshBasicMaterial).opacity = Math.sin(t * Math.PI);
  });
  return (
    <mesh ref={ref}>
      <sphereGeometry args={[0.05, 12, 12]} />
      <meshBasicMaterial color={color} transparent />
    </mesh>
  );
}

function Node({ pos, color, r = 0.16, glow = false }: { pos: THREE.Vector3; color: string; r?: number; glow?: boolean }) {
  return (
    <group position={pos}>
      <mesh>
        <sphereGeometry args={[r, 32, 32]} />
        <meshStandardMaterial color={color} emissive={color} emissiveIntensity={glow ? 1.2 : 0.45} roughness={0.3} metalness={0.2} />
      </mesh>
      {glow && (
        <mesh>
          <sphereGeometry args={[r * 2.2, 24, 24]} />
          <meshBasicMaterial color={color} transparent opacity={0.08} />
        </mesh>
      )}
    </group>
  );
}

function Scene({ animate }: { animate: boolean }) {
  const group = useRef<THREE.Group>(null);
  const viewport = useThree((st) => st.viewport);
  // fit the ~6 unit wide graph into whatever box we were given
  const scale = Math.min(1, viewport.width / 6.6, viewport.height / 5.2);
  const vendors = useMemo(() => vendorRing(9), []);
  const vendorShifted = useMemo(() => vendors.map((v) => v.clone().add(new THREE.Vector3(0.6, 0, 0))), [vendors]);

  useFrame(({ clock, pointer }) => {
    if (!group.current || !animate) return;
    const t = clock.elapsedTime;
    group.current.rotation.y = Math.sin(t * 0.18) * 0.55 + pointer.x * 0.25;
    group.current.rotation.x = Math.sin(t * 0.12) * 0.12 - pointer.y * 0.15;
  });

  return (
    <group ref={group} scale={scale} position={[viewport.width * 0.1, 0, 0]}>
      {BUYERS.map((b, i) => (
        <group key={i}>
          <Line points={[b, HUB]} color="#6366f1" lineWidth={2.2} transparent opacity={0.85} />
          <Node pos={b} color="#818cf8" />
        </group>
      ))}
      {vendorShifted.map((v, i) => (
        <group key={i}>
          <Line points={[HUB, v]} color="#6366f1" lineWidth={1} transparent opacity={0.3} />
          <Line points={[v, BEST]} color="#10b981" lineWidth={1} transparent opacity={0.22} />
          <Node pos={v} color={i % 4 === 1 ? "#f59e0b" : "#a5b4fc"} r={0.085} />
          {animate && <Packet from={HUB} to={v} color="#a5b4fc" speed={0.32} offset={i / 9} />}
          {animate && <Packet from={v} to={BEST} color="#34d399" speed={0.26} offset={(i * 0.37) % 1} />}
        </group>
      ))}
      <Line points={[HUB, BEST]} color="#10b981" lineWidth={2.6} />
      <Node pos={HUB} color="#ffffff" r={0.2} glow />
      <Node pos={BEST} color="#10b981" r={0.2} glow />
    </group>
  );
}

export default function GraphHero3D({ animate = true }: { animate?: boolean }) {
  return (
    <Canvas
      camera={{ position: [0, 0, 7.2], fov: 42 }}
      dpr={[1, 1.75]}
      gl={{ antialias: true, alpha: true, powerPreference: "low-power" }}
      frameloop={animate ? "always" : "demand"}
      aria-hidden
    >
      <ambientLight intensity={0.5} />
      <pointLight position={[4, 4, 6]} intensity={40} color="#c7d2fe" />
      <pointLight position={[-5, -3, 2]} intensity={15} color="#6366f1" />
      <Float enabled={animate} speed={1.2} rotationIntensity={0.15} floatIntensity={0.35}>
        <Scene animate={animate} />
      </Float>
    </Canvas>
  );
}
