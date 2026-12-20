import { motion } from 'framer-motion';
import { ChevronDown, ArrowRight } from 'lucide-react';
import { CausalGraphVisualizer } from './CausalGraphVisualizer';
import { BenchmarkDashboard } from './BenchmarkDashboard';
import { InnovationExplainer } from './InnovationExplainer';
import { CAUSAL_THEOREMS, CAUSAL_ALGORITHMS } from '../lib/causal-data';

export function CAUSALPage({ onClose, onRead }: { onClose: () => void; onRead: () => void }) {
  const scrollToSection = (id: string) => {
    const element = document.getElementById(id);
    element?.scrollIntoView({ behavior: 'smooth' });
  };

  return (
    <div className="relative min-h-screen">
      {/* Hero Section */}
      <section className="relative min-h-screen flex flex-col items-center justify-center px-6 py-24">
        <div className="absolute inset-0 bg-gradient-to-b from-blue-950/20 via-transparent to-transparent pointer-events-none" />

        <motion.div
          initial={{ opacity: 0, y: 20 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.8 }}
          className="relative z-10 max-w-4xl text-center space-y-6 mb-12"
        >
          <div className="inline-block">
            <motion.div
              initial={{ opacity: 0, scale: 0.9 }}
              animate={{ opacity: 1, scale: 1 }}
              transition={{ delay: 0.2 }}
              className="px-6 py-2 rounded-full bg-blue-600/20 border border-blue-500/50 backdrop-blur-sm"
            >
              <p className="text-sm font-mono text-blue-300 tracking-widest">PRINCIPAL INVESTIGATOR: DESTROYER</p>
            </motion.div>
          </div>

          <motion.h1
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: 0.3 }}
            className="text-6xl md:text-7xl font-black tracking-tighter text-transparent bg-clip-text bg-gradient-to-b from-white via-blue-100 to-blue-600"
          >
            CAUSAL
          </motion.h1>

          <motion.p
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: 0.4 }}
            className="text-xl text-gray-300 max-w-2xl mx-auto leading-relaxed"
          >
            <span className="text-transparent bg-clip-text bg-gradient-to-r from-blue-300 to-purple-300 font-bold">
              Control via Adaptive caUsal Learning of Reasoning Manifolds
            </span>
            <br />
            <span className="text-gray-400">
              Formal resolution of AGI reasoning manifolds via causal inference, meta-learning, and topological geometry.
            </span>
          </motion.p>

          <motion.div
            initial={{ opacity: 0, y: 20 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: 0.5 }}
            className="flex flex-col sm:flex-row gap-4 justify-center pt-8"
          >
            <button
              onClick={() => scrollToSection('framework')}
              className="group px-8 py-4 bg-blue-600/20 hover:bg-blue-600/30 text-blue-200 font-bold rounded-lg border border-blue-500/50 hover:border-blue-400 transition-all hover:shadow-[0_0_30px_rgba(59,130,246,0.4)]"
            >
              <span className="flex items-center gap-2">
                Initialize Analysis
                <ArrowRight className="w-4 h-4 group-hover:translate-x-1 transition-transform" />
              </span>
            </button>
            <button onClick={onClose} className="rounded-lg border border-blue-400/40 px-6 py-3 text-blue-100 hover:bg-blue-900/40">Back to research library</button>
          </motion.div>

          {/* Scroll indicator */}
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1, y: [0, 10, 0] }}
            transition={{ delay: 1, duration: 2, repeat: Infinity }}
            className="absolute bottom-8 left-1/2 transform -translate-x-1/2"
            onClick={() => scrollToSection('innovations')}
          >
            <ChevronDown className="w-6 h-6 text-gray-600 cursor-pointer" />
          </motion.div>
        </motion.div>

        {/* Hero Stats */}
        <motion.div
          initial={{ opacity: 0, y: 40 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ delay: 0.6 }}
          className="relative z-10 grid grid-cols-2 md:grid-cols-4 gap-6 mt-24 w-full max-w-4xl"
        >
          {[
            { label: "Compute Savings", value: "60%", color: "from-blue-600 to-blue-500" },
            { label: "Alignment Tax", value: "<1%", color: "from-purple-600 to-purple-500" },
            { label: "Adversarial Robustness", value: "+207%", color: "from-emerald-600 to-emerald-500" },
            { label: "Theorems", value: "3", color: "from-amber-600 to-amber-500" }
          ].map((stat, idx) => (
            <motion.div
              key={idx}
              initial={{ opacity: 0, y: 20 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ delay: 0.7 + idx * 0.1 }}
              className="p-4 rounded-lg border border-gray-700/50 backdrop-blur-sm"
            >
              <p className="text-2xl md:text-3xl font-black bg-clip-text text-transparent bg-gradient-to-r" style={{
                backgroundImage: `linear-gradient(to right, var(--tw-gradient-stops))`
              }}>
                {stat.value}
              </p>
              <p className="text-xs text-gray-400 mt-2">{stat.label}</p>
            </motion.div>
          ))}
        </motion.div>
      </section>

      {/* Framework Section */}
      <section id="framework" className="py-24 px-6 bg-gradient-to-b from-transparent via-blue-950/5 to-transparent">
        <div className="max-w-6xl mx-auto">
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            whileInView={{ opacity: 1, y: 0 }}
            className="mb-16"
          >
            <h2 className="text-4xl font-bold text-transparent bg-clip-text bg-gradient-to-r from-blue-300 to-purple-300 mb-4">
              Structural Taxonomy
            </h2>
            <p className="text-gray-400 max-w-2xl">
              CAUSAL unifies three complementary research areas (AVIS, GEOMETRIX, TFA) under a principled meta-level control strategy grounded in causal inference.
            </p>
          </motion.div>

          <CausalGraphVisualizer />
        </div>
      </section>

      {/* Innovations Section */}
      <section id="innovations" className="py-24 px-6 bg-gradient-to-b from-transparent via-purple-950/5 to-transparent">
        <div className="max-w-6xl mx-auto">
          <InnovationExplainer />
        </div>
      </section>

      {/* Theorems Section */}
      <section className="py-24 px-6 bg-gradient-to-b from-transparent via-emerald-950/5 to-transparent">
        <div className="max-w-6xl mx-auto">
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            whileInView={{ opacity: 1, y: 0 }}
            className="mb-16"
          >
            <h2 className="text-4xl font-bold text-transparent bg-clip-text bg-gradient-to-r from-emerald-300 to-blue-300 mb-4">
              Theoretical Foundations
            </h2>
            <p className="text-gray-400 max-w-2xl">
              Three rigorously proven theorems providing formal guarantees on convergence, compositionality, and sample complexity.
            </p>
          </motion.div>

          <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
            {CAUSAL_THEOREMS.map((theorem, idx) => (
              <motion.div
                key={theorem.id}
                initial={{ opacity: 0, y: 20 }}
                whileInView={{ opacity: 1, y: 0 }}
                transition={{ delay: idx * 0.1 }}
                className="group rounded-lg border border-emerald-500/20 bg-gradient-to-br from-emerald-950/20 to-blue-950/20 p-6 hover:border-emerald-500/40 transition-all"
              >
                <div className="absolute inset-0 bg-gradient-to-br from-emerald-600/5 to-blue-600/5 rounded-lg opacity-0 group-hover:opacity-100 transition-opacity" />

                <div className="relative z-10">
                  <div className="flex items-start justify-between mb-4">
                    <h3 className="text-lg font-bold text-emerald-300">{theorem.title}</h3>
                    <span className="text-xs font-mono bg-emerald-600/20 text-emerald-300 px-3 py-1 rounded-full">
                      {theorem.complexity}
                    </span>
                  </div>

                  <p className="text-sm text-gray-300 mb-4 leading-relaxed">
                    {theorem.statement}
                  </p>

                  <div className="pt-4 border-t border-emerald-500/20">
                    <p className="text-xs text-emerald-400 font-semibold">Key Insight</p>
                    <p className="text-xs text-gray-400 mt-2">{theorem.keyInsight}</p>
                  </div>
                </div>
              </motion.div>
            ))}
          </div>
        </div>
      </section>

      {/* Benchmarks Section */}
      <section className="py-24 px-6 bg-gradient-to-b from-transparent via-blue-950/5 to-transparent">
        <div className="max-w-6xl mx-auto">
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            whileInView={{ opacity: 1, y: 0 }}
            className="mb-16"
          >
            <h2 className="text-4xl font-bold text-transparent bg-clip-text bg-gradient-to-r from-blue-300 to-cyan-300 mb-4">
              Empirical Validation
            </h2>
            <p className="text-gray-400 max-w-2xl">
              Comprehensive validation across 7 benchmarks (3 synthetic, 4 real-world) demonstrating 40-60% compute efficiency gains without capability loss.
            </p>
          </motion.div>

          <BenchmarkDashboard />
        </div>
      </section>

      {/* Algorithms Section */}
      <section className="py-24 px-6 bg-gradient-to-b from-transparent via-purple-950/5 to-transparent">
        <div className="max-w-6xl mx-auto">
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            whileInView={{ opacity: 1, y: 0 }}
            className="mb-16"
          >
            <h2 className="text-4xl font-bold text-transparent bg-clip-text bg-gradient-to-r from-purple-300 to-pink-300 mb-4">
              Core Algorithmic Framework
            </h2>
            <p className="text-gray-400 max-w-2xl">
              Complete algorithms for causal discovery, meta-learning, verification, alignment, and adaptive halting.
            </p>
          </motion.div>

          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-1 gap-6">
            {CAUSAL_ALGORITHMS.map((algo, idx) => (
              <motion.div
                key={algo.id}
                initial={{ opacity: 0, x: -20 }}
                whileInView={{ opacity: 1, x: 0 }}
                transition={{ delay: idx * 0.1 }}
                className="group rounded-lg border border-purple-500/20 bg-gradient-to-br from-purple-950/20 to-pink-950/20 p-6 hover:border-purple-500/40 transition-all"
              >
                <div className="flex items-start justify-between mb-4">
                  <div>
                    <h3 className="text-lg font-bold text-purple-300">{algo.name}</h3>
                    <p className="text-xs text-gray-400 mt-1 font-mono">{algo.complexity}</p>
                  </div>
                  <span className="text-2xl font-bold text-purple-500/30">({idx + 1})</span>
                </div>

                <p className="text-sm text-gray-400 mb-4">{algo.description}</p>

                <div className="grid grid-cols-2 gap-4 text-xs">
                  <div>
                    <p className="text-gray-500 font-semibold mb-2">Inputs</p>
                    {algo.inputs.map((input, i) => (
                      <p key={i} className="text-gray-400 mb-1">• {input}</p>
                    ))}
                  </div>
                  <div>
                    <p className="text-gray-500 font-semibold mb-2">Outputs</p>
                    {algo.outputs.map((output, i) => (
                      <p key={i} className="text-gray-400 mb-1">• {output}</p>
                    ))}
                  </div>
                </div>
              </motion.div>
            ))}
          </div>
        </div>
      </section>

      {/* CTA Section */}
      <section className="py-24 px-6 bg-gradient-to-b from-transparent to-blue-950/20">
        <div className="max-w-4xl mx-auto text-center">
          <motion.div
            initial={{ opacity: 0, y: 20 }}
            whileInView={{ opacity: 1, y: 0 }}
            className="space-y-6"
          >
            <h2 className="text-4xl font-bold text-transparent bg-clip-text bg-gradient-to-r from-blue-300 to-purple-300">
              Technical Inquiry
            </h2>
            <p className="text-gray-400 text-lg">
              Access comprehensive technical documentation including formal proofs and empirical methodology.
            </p>

            <div className="flex flex-col sm:flex-row gap-4 justify-center pt-6">
              <button onClick={onRead} className="px-8 py-4 bg-gradient-to-r from-blue-600 to-purple-600 hover:from-blue-500 hover:to-purple-500 text-white font-bold rounded-lg transition-all shadow-lg hover:shadow-[0_0_40px_rgba(88,28,135,0.4)]">
                Read the AVIS paper
              </button>
              <button onClick={onClose} className="rounded-lg border border-blue-400/40 px-6 py-3 text-blue-100 hover:bg-blue-900/40">Back to research library</button>
            </div>
          </motion.div>
        </div>
      </section>
    </div>
  );
}
