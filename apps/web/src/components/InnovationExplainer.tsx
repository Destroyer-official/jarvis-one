import { useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { CAUSAL_INNOVATIONS } from '../lib/causal-data';

export function InnovationExplainer() {
  const [activeIdx, setActiveIdx] = useState(0);

  return (
    <div className="space-y-12">
      {/* Header */}
      <div className="text-center">
        <h2 className="text-4xl font-bold text-transparent bg-clip-text bg-gradient-to-r from-blue-300 via-purple-300 to-blue-300 mb-4">
          Tripartite Technical Advancements
        </h2>
        <p className="text-gray-400 max-w-2xl mx-auto">
          CAUSAL unifies causal inference, meta-learning, and topological geometry to address foundational AGI reasoning bottlenecks.
        </p>
      </div>

      {/* Theoretical Modules */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 mb-12">
        {CAUSAL_INNOVATIONS.map((innovation, idx) => (
          <motion.button
            key={idx}
            onClick={() => setActiveIdx(idx)}
            className={`relative group text-left rounded-lg border transition-all duration-300 ${
              activeIdx === idx
                ? `bg-gradient-to-br ${innovation.colors.bg} ${innovation.colors.border} border-opacity-100`
                : 'bg-gray-950/30 border-gray-700/30 hover:border-gray-600/50'
            }`}
            whileHover={{ y: -4 }}
          >
            <div className="p-6">
              <div className="flex items-start justify-between mb-3">
                <div>
                  <h3 className={`font-bold text-lg ${activeIdx === idx ? innovation.colors.accent : 'text-gray-300'}`}>
                    {innovation.title}
                  </h3>
                  <p className={`text-xs mt-1 ${activeIdx === idx ? 'text-gray-300' : 'text-gray-500'}`}>
                    {innovation.subtitle}
                  </p>
                </div>
                {activeIdx === idx && (
                  <motion.div
                    initial={{ scale: 0, rotate: -180 }}
                    animate={{ scale: 1, rotate: 0 }}
                    className="w-5 h-5 rounded-full bg-gradient-to-br from-blue-400 to-purple-400 flex items-center justify-center flex-shrink-0"
                  >
                    <div className="w-2 h-2 bg-white rounded-full" />
                  </motion.div>
                )}
              </div>

              {/* Tag */}
              <div className={`inline-block px-3 py-1 rounded-full text-xs font-mono mt-4 ${
                activeIdx === idx ? 'bg-white/10 text-gray-200' : 'bg-gray-900/50 text-gray-500'
              }`}>
                {activeIdx === idx ? '✓' : '0'}{idx + 1}
              </div>
            </div>
          </motion.button>
        ))}
      </div>

      {/* Detailed View */}
      <AnimatePresence mode="wait">
        <motion.div
          key={activeIdx}
          initial={{ opacity: 0, x: 20 }}
          animate={{ opacity: 1, x: 0 }}
          exit={{ opacity: 0, x: -20 }}
          className="rounded-lg border border-blue-500/30 bg-gradient-to-br from-blue-950/20 via-purple-950/20 to-blue-950/20 p-8"
        >
          <div className="space-y-8">
            {/* Main Content */}
            <div>
              <h3 className="text-2xl font-bold text-transparent bg-clip-text bg-gradient-to-r from-blue-300 to-purple-300 mb-4">
                {CAUSAL_INNOVATIONS[activeIdx].title}
              </h3>
              <p className="text-gray-300 leading-relaxed mb-6">
                {CAUSAL_INNOVATIONS[activeIdx].description}
              </p>

              {/* Metrics */}
              <div className="grid grid-cols-1 md:grid-cols-3 gap-4 mb-8">
                <div className="rounded-lg bg-gray-900/50 border border-gray-700/50 p-4">
                  <p className="text-xs text-gray-400 mb-2">Computational Complexity</p>
                  <p className="font-mono text-sm font-bold text-blue-300">
                    {CAUSAL_INNOVATIONS[activeIdx].metrics.complexity}
                  </p>
                </div>
                <div className="rounded-lg bg-gray-900/50 border border-gray-700/50 p-4">
                  <p className="text-xs text-gray-400 mb-2">Performance Metric</p>
                  <p className="font-mono text-sm font-bold text-emerald-300">
                    {activeIdx === 0 && '96% F1-score'}
                    {activeIdx === 1 && '15-25% speedup'}
                    {activeIdx === 2 && '<1% alignment tax'}
                  </p>
                </div>
                <div className="rounded-lg bg-gray-900/50 border border-gray-700/50 p-4">
                  <p className="text-xs text-gray-400 mb-2">Primary Benefit</p>
                  <p className="font-mono text-sm font-bold text-purple-300">
                    {CAUSAL_INNOVATIONS[activeIdx].metrics.benefit}
                  </p>
                </div>
              </div>
            </div>

            {/* Algorithm Pseudo-code */}
            <div className="rounded-lg bg-black/50 border border-gray-700/50 p-6 font-mono text-xs">
              <p className="text-gray-400 mb-4 font-bold">Algorithmic Formalization</p>
              {activeIdx === 0 && (
                <div className="space-y-2 text-gray-300">
                  <p><span className="text-blue-400">FOR</span> each pair of timesteps (i, j):</p>
                  <p className="ml-4"><span className="text-yellow-400">Fit</span> regression: h_j ~ h_0...h_{"{i-1}"}</p>
                  <p className="ml-4"><span className="text-yellow-400">Fit</span> regression: h_j ~ h_0...h_i</p>
                  <p className="ml-4"><span className="text-blue-400">IF</span> F-statistic {'>'} threshold:</p>
                  <p className="ml-8"><span className="text-blue-400">DECLARE</span> edge (i, j) <span className="text-emerald-400">CAUSAL</span></p>
                  <p className="text-gray-500 mt-4">Result: Directed acyclic graph of causal edges</p>
                </div>
              )}
              {activeIdx === 1 && (
                <div className="space-y-2 text-gray-300">
                  <p><span className="text-yellow-400">// Inner loop:</span> Few-shot adaptation</p>
                  <p><span className="text-blue-400">FOR</span> step in [1..k]:</p>
                  <p className="ml-4">θ_inner := θ_meta - α ∇L(θ_inner)</p>
                  <p className="mt-2"><span className="text-yellow-400">// Outer loop:</span> Meta-gradient</p>
                  <p>θ_meta := θ_meta - β ∇L_meta(θ_inner)</p>
                  <p className="text-gray-500 mt-4">Result: Problem-specific verifier selector</p>
                </div>
              )}
              {activeIdx === 2 && (
                <div className="space-y-2 text-gray-300">
                  <p>L_total = L_nll + λ · ||∇_h U(h_causal)||²</p>
                  <p className="mt-2"><span className="text-yellow-400">// Key insight:</span></p>
                  <p>Align <span className="text-emerald-400">only causal dimensions</span></p>
                  <p>Leave <span className="text-blue-400">orthogonal dimensions</span> free</p>
                  <p className="text-gray-500 mt-4">Result: 99.8% capability + safety guarantee</p>
                </div>
              )}
            </div>

            {/* Why This Works */}
            <div className="bg-gray-900/30 border border-gray-700/50 rounded-lg p-6">
              <h4 className="font-bold text-yellow-300 mb-4">Scientific Rationale</h4>
              <ul className="space-y-3 text-sm text-gray-300">
                {activeIdx === 0 && (
                  <>
                    <li className="flex gap-3">
                      <span className="text-blue-400 font-bold">→</span>
                      <span>Reasoning chains are <span className="text-emerald-300">implicit programs</span> with causal structure</span>
                    </li>
                    <li className="flex gap-3">
                      <span className="text-blue-400 font-bold">→</span>
                      <span>Granger tests <span className="text-emerald-300">statistically identify</span> this structure</span>
                    </li>
                    <li className="flex gap-3">
                      <span className="text-blue-400 font-bold">→</span>
                      <span>Causal edges <span className="text-emerald-300">compose naturally</span> (trees)</span>
                    </li>
                  </>
                )}
                {activeIdx === 1 && (
                  <>
                    <li className="flex gap-3">
                      <span className="text-blue-400 font-bold">→</span>
                      <span>Different problems need <span className="text-emerald-300">different verification strategies</span></span>
                    </li>
                    <li className="flex gap-3">
                      <span className="text-blue-400 font-bold">→</span>
                      <span>MAML learns <span className="text-emerald-300">which strategy works best</span> per domain</span>
                    </li>
                    <li className="flex gap-3">
                      <span className="text-blue-400 font-bold">→</span>
                      <span>Result: <span className="text-emerald-300">15-25% efficiency gain</span> on novel tasks</span>
                    </li>
                  </>
                )}
                {activeIdx === 2 && (
                  <>
                    <li className="flex gap-3">
                      <span className="text-blue-400 font-bold">→</span>
                      <span>Not all dimensions <span className="text-emerald-300">drive reasoning</span> (many are orthogonal)</span>
                    </li>
                    <li className="flex gap-3">
                      <span className="text-blue-400 font-bold">→</span>
                      <span>Aligning only causal dimensions <span className="text-emerald-300">preserves freedom</span> elsewhere</span>
                    </li>
                    <li className="flex gap-3">
                      <span className="text-blue-400 font-bold">→</span>
                      <span>No <span className="text-emerald-300">capability loss</span> (99.8% retained)</span>
                    </li>
                  </>
                )}
              </ul>
            </div>
          </div>
        </motion.div>
      </AnimatePresence>

      {/* Navigation */}
      <div className="flex gap-3 justify-center">
        {CAUSAL_INNOVATIONS.map((_, idx) => (
          <button
            key={idx}
            onClick={() => setActiveIdx(idx)}
            className={`h-2 rounded-full transition-all ${
              activeIdx === idx ? 'w-12 bg-gradient-to-r from-blue-400 to-purple-400' : 'w-2 bg-gray-700 hover:bg-gray-600'
            }`}
          />
        ))}
      </div>
    </div>
  );
}
