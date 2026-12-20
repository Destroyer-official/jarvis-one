import { useEffect, useRef } from 'react';

// Orthographic star field. Project the rotating sphere without a WebGL context.
export function ThreeCanvas() {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const surface = canvas.current;
    const ctx = surface?.getContext('2d');
    if (!surface || !ctx) return;
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
    const points = Array.from({ length: 900 }, (_, i) => {
      const azimuth = i * 2.39996323;
      const y = 1 - (i + 0.5) / 450;
      const radius = Math.sqrt(1 - y * y);
      return [radius * Math.cos(azimuth), y, radius * Math.sin(azimuth)];
    });
    let frame = 0;
    let last = -Infinity;
    const resize = () => {
      const ratio = Math.min(1.5, window.devicePixelRatio || 1);
      surface.width = Math.round(surface.clientWidth * ratio);
      surface.height = Math.round(surface.clientHeight * ratio);
    };
    const draw = (now: number) => {
      frame = requestAnimationFrame(draw);
      if (now - last < 40) return;
      last = now;
      const { width, height } = surface;
      const sin = Math.sin(now / 25000), cos = Math.cos(now / 25000);
      ctx.clearRect(0, 0, width, height);
      ctx.fillStyle = '#60a5fa';
      for (const [x, y, z] of points) {
        const depth = x * sin + z * cos;
        const scale = Math.max(width, height) * 0.58 / (1.3 - 0.4 * depth);
        ctx.globalAlpha = 0.22 + depth * 0.16;
        const size = 1.4 + depth * 0.7;
        ctx.fillRect(width / 2 + (x * cos - z * sin) * scale, height / 2 + y * scale, size, size);
      }
    };
    const update = () => {
      cancelAnimationFrame(frame);
      resize();
      if (!motion.matches && !document.hidden) frame = requestAnimationFrame(draw);
    };
    update();
    window.addEventListener('resize', resize);
    motion.addEventListener('change', update);
    document.addEventListener('visibilitychange', update);
    return () => {
      cancelAnimationFrame(frame);
      window.removeEventListener('resize', resize);
      motion.removeEventListener('change', update);
      document.removeEventListener('visibilitychange', update);
    };
  }, []);
  return <canvas aria-hidden="true" ref={canvas} className="pointer-events-none fixed inset-0 h-full w-full" />;
}
