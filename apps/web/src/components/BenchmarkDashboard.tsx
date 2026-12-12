import { useState } from 'react';
import { motion } from 'framer-motion';
import { CAUSAL_BENCHMARKS, IMPACT_METRICS } from '../lib/causal-data';

export function BenchmarkDashboard() {
  const [activeCategory, setActiveCategory] = useState<'synthetic' | 'realWorld'>('realWorld');

  const benchmarks = activeCategory === 'synthetic' ? CAUSAL_BENCHMARKS.synthetic : CAUSAL_BENCHMARKS.realWorld;

  // Compute vs Accuracy scatter plot
  const scatterPoints = CAUSAL_BENCHMARKS.realWorld.map((bench, idx) => ({
    x: bench.computeSavings * 100,
    y: bench.accuracy * 100,
    name: bench.name,
    id: idx
  }));

  return (
    <div className="space-y-8">
      {/* Header */}
      <div>
        <h3 className="text-2xl font-bold text-transparent bg-clip-text bg-gradient-to-r from-blue-300 to-purple-300">
          Experimental Validation Results
        </h3>
        <p className="text-gray-400 mt-2">Comprehensive benchmark suite across synthetic and real-world reasoning tasks</p>
      </div>

      {/* Category Toggle */}
      <div className="flex gap-3">
        {(['synthetic', 'realWorld'] as const).map(cat => (
          <button
            key={cat}
            onClick={() => setActiveCategory(cat)}
            className={`px-6 py-3 rounded-lg font-semibold transition-all ${
              activeCategory === cat
                ? 'bg-blue-600/30 text-blue-200 border border-blue-500/50'
                : 'bg-gray-900/30 text-gray-400 border border-gray-700/30 hover:text-gray-300'
            }`}
          >
            {cat === 'synthetic' ? 'Synthetic Experiments' : 'Real-World Benchmarks'}
          </button>
        ))}
      </div>

      {/* Benchmark Cards */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {benchmarks.map((bench, idx) => (
          <motion.div
            key={bench.name}
            initial={{ opacity: 0, y: 20 }}
            whileInView={{ opacity: 1, y: 0 }}
            transition={{ delay: idx * 0.1 }}
            className="group relative rounded-lg border border-blue-500/20 bg-gradient-to-br from-blue-950/20 to-purple-950/20 p-6 hover:border-blue-500/40 transition-all"
          >
            <div className="absolute inset-0 bg-gradient-to-br from-blue-600/5 to-purple-600/5 rounded-lg opacity-0 group-hover:opacity-100 transition-opacity" />
            
            <div className="relative z-10">
              <h4 className="text-lg font-bold text-blue-200 mb-2">{bench.name}</h4>
              <p className="text-xs text-gray-400 mb-4">{bench.description}</p>

              {/* Metrics Grid */}
              <div className="grid grid-cols-2 gap-3">
                {activeCategory === 'synthetic' && 'f1Score' in bench ? (
                  <>
                    <div className="p-3 bg-gray-900/50 rounded border border-gray-700/50">
                      <p className="text-xs text-gray-400">F1 Score</p>
                      <p className="text-lg font-bold text-emerald-300">{(bench.f1Score * 100).toFixed(0)}%</p>
                    </div>
                    <div className="p-3 bg-gray-900/50 rounded border border-gray-700/50">
                      <p className="text-xs text-gray-400">Compute Saved</p>
                      <p className="text-lg font-bold text-blue-300">{(bench.computeSavings * 100).toFixed(0)}%</p>
                    </div>
                    <div className="p-3 bg-gray-900/50 rounded border border-gray-700/50">
                      <p className="text-xs text-gray-400">Accuracy</p>
                      <p className="text-lg font-bold text-purple-300">{(bench.accuracy * 100).toFixed(1)}%</p>
                    </div>
                  </>
                ) : activeCategory === 'realWorld' && 'baseline' in bench ? (
                  <>
                    <div className="p-3 bg-gray-900/50 rounded border border-gray-700/50">
                      <p className="text-xs text-gray-400">CAUSAL Acc</p>
                      <p className="text-lg font-bold text-emerald-300">{(bench.accuracy * 100).toFixed(0)}%</p>
                    </div>
                    <div className="p-3 bg-gray-900/50 rounded border border-gray-700/50">
                      <p className="text-xs text-gray-400">Baseline</p>
                      <p className="text-lg font-bold text-gray-400">{(bench.baseline * 100).toFixed(0)}%</p>
                    </div>
                    <div className="p-3 bg-gray-900/50 rounded border border-gray-700/50">
                      <p className="text-xs text-gray-400">Compute Saved</p>
                      <p className="text-lg font-bold text-blue-300">{(bench.computeSavings * 100).toFixed(0)}%</p>
                    </div>
                    <div className="p-3 bg-gray-900/50 rounded border border-gray-700/50">
                      <p className="text-xs text-gray-400">Alignment Tax</p>
                      <p className="text-lg font-bold text-purple-300">{'alignmentTax' in bench ? (bench.alignmentTax * 100).toFixed(2) : 'N/A'}%</p>
                    </div>
                  </>
                ) : null}
              </div>

              {/* Progress bars for real-world */}
              {activeCategory === 'realWorld' && 'baseline' in bench && (
                <div className="mt-4 space-y-2">
                  <div className="flex items-center justify-between text-xs">
                    <span className="text-gray-400">Improvement</span>
                    <span className="text-emerald-300 font-bold">
                      +{((bench.accuracy - bench.baseline) * 100).toFixed(1)}%
                    </span>
                  </div>
                  <div className="h-2 bg-gray-800 rounded-full overflow-hidden">
                    <motion.div
                      initial={{ width: 0 }}
                      whileInView={{ width: `${bench.accuracy * 100}%` }}
                      transition={{ duration: 1, delay: idx * 0.1 }}
                      className="h-full bg-gradient-to-r from-emerald-500 to-blue-500"
                    />
                  </div>
                </div>
              )}
            </div>
          </motion.div>
        ))}
      </div>

      {/* Compute vs Accuracy Scatter Plot */}
      <motion.div
        initial={{ opacity: 0, y: 20 }}
        whileInView={{ opacity: 1, y: 0 }}
        className="rounded-lg border border-purple-500/20 bg-gradient-to-br from-purple-950/20 to-blue-950/20 p-8"
      >
        <h4 className="text-lg font-bold text-purple-200 mb-6">Compute Efficiency vs Accuracy Trade-off</h4>

        <div className="relative h-80 bg-gray-950/30 rounded-lg border border-gray-700/50 p-6">
          {/* Axes */}
          <div className="absolute left-12 top-0 bottom-6 w-0.5 bg-gray-700/50" />
          <div className="absolute left-12 bottom-6 right-0 h-0.5 bg-gray-700/50" />

          {/* Grid lines */}
          {[20, 40, 60, 80].map(val => (
            <div key={`x-${val}`} className="absolute bottom-7 left-12 right-0 w-0.5 h-px bg-gray-800/30" style={{
              left: `${12 + (val / 100) * 80}%`
            }} />
          ))}

          {/* Scatter points */}
          {scatterPoints.map((point, idx) => (
            <motion.g key={point.id}>
              <motion.circle
                cx={`${12 + (point.x / 100) * 80}%`}
                cy={`${100 - 6 - (point.y / 100) * 80}%`}
                r="8"
                className="relative"
                initial={{ scale: 0, opacity: 0 }}
                whileInView={{ scale: 1, opacity: 0.8 }}
                whileHover={{ scale: 1.3, opacity: 1 }}
                transition={{ delay: idx * 0.05 }}
              >
                <circle
                  r="8"
                  fill="#3B82F6"
                  opacity="0.6"
                  className="cursor-pointer"
                />
              </motion.circle>

              {/* Tooltip */}
              <motion.div
                className="absolute text-xs bg-gray-900 border border-gray-700 rounded px-2 py-1 pointer-events-none whitespace-nowrap"
                style={{
                  left: `calc(${12 + (point.x / 100) * 80}% + 12px)`,
                  top: `calc(${100 - 6 - (point.y / 100) * 80}% - 20px)`
                }}
                initial={{ opacity: 0 }}
                whileHover={{ opacity: 1 }}
              >
                <p className="text-gray-300 font-semibold">{point.name}</p>
                <p className="text-blue-300">{point.x.toFixed(0)}% compute savings</p>
                <p className="text-emerald-300">{point.y.toFixed(1)}% accuracy</p>
              </motion.div>
            </motion.g>
          ))}

          {/* Labels */}
          <div className="absolute left-0 bottom-0 text-xs text-gray-500 font-mono" style={{ left: '-30px', bottom: '10px' }}>
            0%
          </div>
          <div className="absolute left-1/2 -bottom-6 text-xs text-gray-500 font-mono transform -translate-x-1/2">
            100%
          </div>
          <div className="absolute left-1 top-1/2 text-xs text-gray-500 font-mono transform -translate-y-1/2 -rotate-90 origin-center">
            Accuracy
          </div>
          <div className="absolute bottom-1 left-1/2 text-xs text-gray-500 font-mono transform -translate-x-1/2">
            Compute Savings
          </div>
        </div>
      </motion.div>

      {/* Impact Summary */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
        <motion.div
          initial={{ opacity: 0, y: 20 }}
          whileInView={{ opacity: 1, y: 0 }}
          className="rounded-lg border border-blue-500/30 bg-blue-950/20 p-6 text-center"
        >
          <p className="text-sm text-gray-400 mb-2">Compute Reduction</p>
          <p className="text-3xl font-bold text-blue-300">{IMPACT_METRICS.computeReduction.improvement}</p>
          <p className="text-xs text-gray-500 mt-2">{IMPACT_METRICS.computeReduction.causal}% vs baseline 100%</p>
        </motion.div>

        <motion.div
          initial={{ opacity: 0, y: 20 }}
          whileInView={{ opacity: 1, y: 0 }}
          transition={{ delay: 0.1 }}
          className="rounded-lg border border-purple-500/30 bg-purple-950/20 p-6 text-center"
        >
          <p className="text-sm text-gray-400 mb-2">Alignment Tax Reduction</p>
          <p className="text-3xl font-bold text-purple-300">{IMPACT_METRICS.alignmentTax.improvement}</p>
          <p className="text-xs text-gray-500 mt-2">{IMPACT_METRICS.alignmentTax.causal.toFixed(1)}% vs {IMPACT_METRICS.alignmentTax.standard}%</p>
        </motion.div>

        <motion.div
          initial={{ opacity: 0, y: 20 }}
          whileInView={{ opacity: 1, y: 0 }}
          transition={{ delay: 0.2 }}
          className="rounded-lg border border-emerald-500/30 bg-emerald-950/20 p-6 text-center"
        >
          <p className="text-sm text-gray-400 mb-2">Adversarial Robustness</p>
          <p className="text-3xl font-bold text-emerald-300">{IMPACT_METRICS.adversarialRobustness.improvement}%</p>
          <p className="text-xs text-gray-500 mt-2">0.30 → 0.92 under GCG attack</p>
        </motion.div>

        <motion.div
          initial={{ opacity: 0, y: 20 }}
          whileInView={{ opacity: 1, y: 0 }}
          transition={{ delay: 0.3 }}
          className="rounded-lg border border-orange-500/30 bg-orange-950/20 p-6 text-center"
        >
          <p className="text-sm text-gray-400 mb-2">Sample Complexity</p>
          <p className="text-2xl font-bold text-orange-300">Exponential</p>
          <p className="text-xs text-gray-500 mt-2">O(k log k) vs O(2^d) reduction</p>
        </motion.div>
      </div>
    </div>
  );
}
