import { useState, useMemo, useEffect } from 'react';
import { motion } from 'framer-motion';

interface CausalNode {
  id: number;
  x: number;
  y: number;
  label: string;
  verified: boolean;
  isDiscovering: boolean;
}

interface CausalEdge {
  from: number;
  to: number;
  weight: number;
  verified: boolean;
  isDiscovering: boolean;
}

export function CausalGraphVisualizer() {
  const [step, setStep] = useState(0);
  const [isAnimating, setIsAnimating] = useState(true);
  const maxSteps = 12;

  // Generate synthetic reasoning trajectory (k=12 steps)
  const { nodes, edges } = useMemo(() => {
    const nodes: CausalNode[] = Array.from({ length: 12 }, (_, i) => ({
      id: i,
      x: 50 + (i % 4) * 200,
      y: 100 + Math.floor(i / 4) * 150,
      label: `h${i}`,
      verified: i <= step,
      isDiscovering: i === step
    }));

    // Create a plausible causal structure for reasoning chain
    const edges: CausalEdge[] = [
      { from: 0, to: 1, weight: 0.85, verified: false, isDiscovering: false },
      { from: 0, to: 2, weight: 0.45, verified: false, isDiscovering: false },
      { from: 1, to: 3, weight: 0.92, verified: false, isDiscovering: false },
      { from: 2, to: 3, weight: 0.38, verified: false, isDiscovering: false },
      { from: 1, to: 4, weight: 0.78, verified: false, isDiscovering: false },
      { from: 3, to: 5, weight: 0.88, verified: false, isDiscovering: false },
      { from: 4, to: 5, weight: 0.52, verified: false, isDiscovering: false },
      { from: 3, to: 6, weight: 0.65, verified: false, isDiscovering: false },
      { from: 5, to: 7, weight: 0.91, verified: false, isDiscovering: false },
      { from: 6, to: 7, weight: 0.42, verified: false, isDiscovering: false },
      { from: 4, to: 8, weight: 0.73, verified: false, isDiscovering: false },
      { from: 7, to: 9, weight: 0.89, verified: false, isDiscovering: false },
      { from: 8, to: 9, weight: 0.55, verified: false, isDiscovering: false },
      { from: 9, to: 10, weight: 0.84, verified: false, isDiscovering: false },
      { from: 10, to: 11, weight: 0.95, verified: false, isDiscovering: false }
    ];

    // Mark verified edges based on current step
    return {
      nodes,
      edges: edges.map(e => ({
        ...e,
        verified: e.from <= step && e.to <= step,
        isDiscovering: e.from === step || e.to === step
      }))
    };
  }, [step]);

  // Auto-increment step
  useEffect(() => {
    if (!isAnimating) return;
    const interval = setInterval(() => {
      setStep(prev => (prev + 1) % maxSteps);
    }, 800);
    return () => clearInterval(interval);
  }, [isAnimating]);

  const svgWidth = 900;
  const svgHeight = 500;

  const verifiedCount = edges.filter(e => e.verified).length;
  const totalEdges = edges.length;

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between mb-4">
        <div>
          <h3 className="text-xl font-bold text-blue-200">Online Causal Discovery</h3>
          <p className="text-sm text-gray-400 mt-1">Granger causality tests discovering causal edges at inference time</p>
        </div>
        <button
          onClick={() => setIsAnimating(!isAnimating)}
          className="px-4 py-2 bg-blue-600/20 hover:bg-blue-600/30 text-blue-300 rounded-lg border border-blue-500/30 transition-all text-sm"
        >
          {isAnimating ? "Pause" : "Play"}
        </button>
      </div>

      {/* SVG Canvas */}
      <div className="relative rounded-lg border border-blue-500/20 bg-blue-950/10 p-4 overflow-hidden">
        <svg width={svgWidth} height={svgHeight} className="w-full h-auto" viewBox={`0 0 ${svgWidth} ${svgHeight}`}>
          <defs>
            <linearGradient id="edgeGradient" x1="0%" y1="0%" x2="100%" y2="0%">
              <stop offset="0%" stopColor="#3B82F6" stopOpacity="0.3" />
              <stop offset="100%" stopColor="#8B5CF6" stopOpacity="0.3" />
            </linearGradient>
            <filter id="glow">
              <feGaussianBlur stdDeviation="2" result="coloredBlur" />
              <feMerge>
                <feMergeNode in="coloredBlur" />
                <feMergeNode in="SourceGraphic" />
              </feMerge>
            </filter>
          </defs>

          {/* Draw edges */}
          {edges.map((edge, idx) => {
            const fromNode = nodes[edge.from];
            const toNode = nodes[edge.to];
            const opacity = edge.verified ? 0.6 : edge.isDiscovering ? 0.4 : 0.1;
            const strokeColor = edge.verified
              ? "#10B981"
              : edge.isDiscovering
              ? "#F59E0B"
              : "#3B82F6";
            const strokeWidth = edge.verified ? 2.5 : edge.isDiscovering ? 2 : 1.5;

            return (
              <g key={`edge-${idx}`}>
                <line
                  x1={fromNode.x}
                  y1={fromNode.y}
                  x2={toNode.x}
                  y2={toNode.y}
                  stroke={strokeColor}
                  strokeWidth={strokeWidth}
                  opacity={opacity}
                  className="transition-all"
                />
                {edge.verified && (
                  <motion.circle
                    cx={fromNode.x}
                    cy={fromNode.y}
                    r="3"
                    fill="#10B981"
                    initial={{ cx: fromNode.x, cy: fromNode.y }}
                    animate={{
                      cx: toNode.x,
                      cy: toNode.y
                    }}
                    transition={{
                      duration: 0.6,
                      ease: "easeInOut",
                      repeat: Infinity,
                      repeatDelay: 0.3
                    }}
                  />
                )}
              </g>
            );
          })}

          {/* Draw nodes */}
          {nodes.map(node => (
            <g key={`node-${node.id}`}>
              <motion.circle
                cx={node.x}
                cy={node.y}
                r={node.verified ? 18 : node.isDiscovering ? 16 : 14}
                fill={node.verified ? "#10B981" : node.isDiscovering ? "#F59E0B" : "#3B82F6"}
                opacity={node.verified ? 0.9 : node.isDiscovering ? 0.8 : 0.5}
                animate={{
                  r: node.isDiscovering ? [14, 18, 14] : node.verified ? 18 : 14
                }}
                transition={{
                  duration: 1.5,
                  repeat: node.isDiscovering ? Infinity : 0
                }}
                filter="url(#glow)"
              />
              <text
                x={node.x}
                y={node.y}
                textAnchor="middle"
                dy="0.3em"
                className="text-xs font-bold fill-black"
                opacity="0.9"
              >
                {node.label}
              </text>
            </g>
          ))}
        </svg>
      </div>

      {/* Statistics */}
      <div className="grid grid-cols-3 gap-4">
        <div className="p-4 rounded-lg bg-blue-600/10 border border-blue-500/20">
          <div className="text-2xl font-bold text-blue-300">{step}/{maxSteps}</div>
          <p className="text-xs text-gray-400 mt-2">Reasoning Step</p>
        </div>
        <div className="p-4 rounded-lg bg-emerald-600/10 border border-emerald-500/20">
          <div className="text-2xl font-bold text-emerald-300">{verifiedCount}/{totalEdges}</div>
          <p className="text-xs text-gray-400 mt-2">Causal Edges Verified</p>
        </div>
        <div className="p-4 rounded-lg bg-purple-600/10 border border-purple-500/20">
          <div className="text-2xl font-bold text-purple-300">{((verifiedCount / totalEdges) * 100).toFixed(0)}%</div>
          <p className="text-xs text-gray-400 mt-2">Causal Coverage</p>
        </div>
      </div>

      {/* Algorithm Explanation */}
      <div className="bg-gray-900/30 border border-gray-700/50 rounded-lg p-4 space-y-3">
        <div className="flex items-start gap-3">
          <div className="w-6 h-6 rounded-full bg-blue-500/30 flex items-center justify-center flex-shrink-0 mt-0.5">
            <div className="w-3 h-3 rounded-full bg-blue-400" />
          </div>
          <div>
            <p className="text-sm font-mono text-gray-300">
              <span className="text-blue-400">Undiscovered:</span> Potential causal edges not yet tested
            </p>
          </div>
        </div>
        <div className="flex items-start gap-3">
          <div className="w-6 h-6 rounded-full bg-amber-500/30 flex items-center justify-center flex-shrink-0 mt-0.5">
            <div className="w-3 h-3 rounded-full bg-amber-400" />
          </div>
          <div>
            <p className="text-sm font-mono text-gray-300">
              <span className="text-amber-400">Discovering:</span> Granger F-test running at current step
            </p>
          </div>
        </div>
        <div className="flex items-start gap-3">
          <div className="w-6 h-6 rounded-full bg-emerald-500/30 flex items-center justify-center flex-shrink-0 mt-0.5">
            <div className="w-3 h-3 rounded-full bg-emerald-400" />
          </div>
          <div>
            <p className="text-sm font-mono text-gray-300">
              <span className="text-emerald-400">Verified:</span> Causal edge confirmed via F-statistic threshold
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}
