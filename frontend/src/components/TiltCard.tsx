import { motion, useMotionValue, useSpring, useTransform } from "framer-motion";
import type { ReactNode } from "react";
import { usePrefersReducedMotion } from "../hooks/useLive";
import { cx } from "../lib/format";

/** Mouse-tracked 3D tilt with a soft light sheen. Disabled for reduced motion and touch. */
export function TiltCard({ children, className, max = 6 }: { children: ReactNode; className?: string; max?: number }) {
  const reduced = usePrefersReducedMotion();
  const x = useMotionValue(0.5);
  const y = useMotionValue(0.5);
  const rx = useSpring(useTransform(y, [0, 1], [max, -max]), { stiffness: 150, damping: 18 });
  const ry = useSpring(useTransform(x, [0, 1], [-max, max]), { stiffness: 150, damping: 18 });
  const sheen = useTransform([x, y] as never, ([a, b]: number[]) =>
    `radial-gradient(600px circle at ${a * 100}% ${b * 100}%, rgb(129 140 248 / 0.10), transparent 45%)`,
  );

  if (reduced) return <div className={className}>{children}</div>;

  return (
    <div style={{ perspective: 1400 }} className={className}>
      <motion.div
        onPointerMove={(e) => {
          if (e.pointerType !== "mouse") return;
          const r = e.currentTarget.getBoundingClientRect();
          x.set((e.clientX - r.left) / r.width);
          y.set((e.clientY - r.top) / r.height);
        }}
        onPointerLeave={() => {
          x.set(0.5);
          y.set(0.5);
        }}
        style={{ rotateX: rx, rotateY: ry, transformStyle: "preserve-3d" }}
        className={cx("relative h-full")}
      >
        {children}
        <motion.div aria-hidden className="pointer-events-none absolute inset-0 rounded-[inherit]" style={{ background: sheen }} />
      </motion.div>
    </div>
  );
}
