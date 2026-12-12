import { useState } from 'react';
import { motion } from 'framer-motion';
import { X, FileText, Users, BookOpen, CheckCircle2 } from 'lucide-react';
import type { AGIPaper } from '../lib/data';

export function SynthesisViewer({ paper, onClose }: { paper: AGIPaper; onClose: () => void }) {
  const [showFullPaper, setShowFullPaper] = useState(false);

  return showFullPaper ? (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4"
      onClick={() => setShowFullPaper(false)}
    >
      <motion.div
        initial={{ scale: 0.95, opacity: 0 }}
        animate={{ scale: 1, opacity: 1 }}
        exit={{ scale: 0.95, opacity: 0 }}
        transition={{ duration: 0.3 }}
        className="bg-gradient-to-br from-slate-900 via-slate-800 to-slate-900 rounded-xl border border-blue-500/30 max-w-4xl w-full max-h-[90vh] overflow-y-auto shadow-2xl"
        onClick={e => e.stopPropagation()}
      >
        {/* Full Paper Header */}
        <div className="sticky top-0 backdrop-blur-xl bg-slate-900/80 border-b border-blue-500/20 p-6 flex justify-between items-start">
          <div className="flex-1">
            <h1 className="text-3xl font-bold text-white mb-2">TECHNICAL SPECIFICATION: {paper.title}</h1>
            <p className="text-sm text-gray-400">ID: {paper.id} • Year: {paper.year} • Citations: {paper.metrics.citations}</p>
          </div>
          <button
            onClick={() => setShowFullPaper(false)}
            className="flex-shrink-0 p-2 hover:bg-red-500/20 text-red-400 hover:text-red-300 rounded-lg transition-all"
          >
            <X className="w-6 h-6" />
          </button>
        </div>

        {/* Full Paper Content */}
        <div className="p-8 space-y-8 text-gray-300">
          <div className="prose prose-invert prose-sm max-w-none">
            <div className="bg-blue-500/10 rounded-lg p-6 border border-blue-500/20 mb-6">
              <h2 className="text-xl font-bold text-blue-300 mb-4">Paper Overview</h2>
              <dl className="grid grid-cols-2 gap-4">
                <div>
                  <dt className="text-xs text-blue-400 font-mono mb-1">DOCUMENT ID</dt>
                  <dd className="font-bold text-white">{paper.id}</dd>
                </div>
                <div>
                  <dt className="text-xs text-blue-400 font-mono mb-1">YEAR</dt>
                  <dd className="font-bold text-white">{paper.year}</dd>
                </div>
                <div>
                  <dt className="text-xs text-blue-400 font-mono mb-1">CITATIONS</dt>
                  <dd className="font-bold text-white">{paper.metrics.citations}</dd>
                </div>
                <div>
                  <dt className="text-xs text-blue-400 font-mono mb-1">DELIBERATION DEPTH</dt>
                  <dd className="font-bold text-white">{paper.metrics.deliberationDepth}L</dd>
                </div>
              </dl>
            </div>

            <section className="space-y-3">
              <h2 className="text-2xl font-bold text-blue-300">Abstract</h2>
              <p className="text-gray-300 leading-relaxed whitespace-pre-wrap">{paper.abstract}</p>
            </section>

            <section className="space-y-4">
              <h2 className="text-2xl font-bold text-blue-300">Authors</h2>
              <ul className="list-disc list-inside space-y-2">
                {paper.authors.map(author => (
                  <li key={author} className="text-gray-300">{author}</li>
                ))}
              </ul>
            </section>

            <section className="space-y-4">
              <h2 className="text-2xl font-bold text-blue-300">Structural Soundness Validation</h2>
              <div className="grid gap-3">
                {[
                  { key: 'testTimeDeliberation', label: 'Test-Time Deliberation', desc: 'Validates capability for reasoning during inference time' },
                  { key: 'mathProofGeneration', label: 'Math Proof Generation', desc: 'Verifies mathematical theorem proving abilities' },
                  { key: 'algorithmicStability', label: 'Algorithmic Stability (mHC)', desc: 'Tests modified Hopfield computation stability' },
                  { key: 'multiAgentCoordination', label: 'Multi-Agent Coordination', desc: 'Confirms multi-agent communication protocols' },
                  { key: 'formalVerification', label: 'Formal Logic Verified', desc: 'Confirms formal logic compliance' },
                ].map(({ key, label, desc }) => (
                  <div key={key} className="bg-emerald-500/10 rounded-lg p-4 border border-emerald-500/20">
                    <div className="flex items-center gap-2 mb-2">
                      {paper.logicChecklist[key as keyof typeof paper.logicChecklist] ? (
                        <>
                          <span className="text-green-400 font-bold">✓ VERIFIED</span>
                          <span className="text-emerald-300 font-semibold">{label}</span>
                        </>
                      ) : (
                        <>
                          <span className="text-gray-500 font-bold">○ PENDING</span>
                          <span className="text-gray-400">{label}</span>
                        </>
                      )}
                    </div>
                    <p className="text-sm text-gray-400">{desc}</p>
                  </div>
                ))}
              </div>
            </section>

            <section className="space-y-4">
              <h2 className="text-2xl font-bold text-blue-300">Architectural Impact Vectors</h2>
              <ul className="space-y-3">
                <li className="flex gap-3">
                  <span className="text-blue-400 flex-shrink-0 font-bold">→</span>
                  <span>Contributes to the unified framework of AGI reasoning verification and alignment</span>
                </li>
                <li className="flex gap-3">
                  <span className="text-blue-400 flex-shrink-0 font-bold">→</span>
                  <span>Addresses core safety and scalability challenges in test-time deliberation</span>
                </li>
                <li className="flex gap-3">
                  <span className="text-blue-400 flex-shrink-0 font-bold">→</span>
                  <span>Integrated into authoritative analytical framework for empirical advancement.</span>
                </li>
              </ul>
            </section>

            <div className="border-t border-gray-700/50 pt-8 mt-8 text-xs text-gray-500">
              <p>Full academic paper available in Research_Papers/v{paper.year % 100} vault.</p>
              <p>Document generated on {new Date().toLocaleDateString()} | Classification: Research Archive</p>
            </div>
          </div>
        </div>

        {/* Full Paper Footer */}
        <div className="sticky bottom-0 backdrop-blur-xl bg-slate-900/80 border-t border-blue-500/20 p-6 flex justify-end gap-3">
          <button
            onClick={() => setShowFullPaper(false)}
            className="px-6 py-2 bg-gray-700 hover:bg-gray-600 text-gray-200 rounded-lg font-semibold transition-colors"
          >
            Return to Analytical Interface
          </button>
        </div>
      </motion.div>
    </motion.div>
  ) : (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      className="fixed inset-0 z-50 bg-black/75 backdrop-blur-sm flex items-center justify-center p-4"
      onClick={onClose}
    >
      <motion.div
        initial={{ scale: 0.95, opacity: 0 }}
        animate={{ scale: 1, opacity: 1 }}
        exit={{ scale: 0.95, opacity: 0 }}
        transition={{ duration: 0.3 }}
        className="bg-gradient-to-br from-slate-900 via-slate-800 to-slate-900 rounded-xl border border-blue-500/30 max-w-3xl w-full max-h-[90vh] overflow-y-auto shadow-2xl"
        onClick={e => e.stopPropagation()}
      >
        {/* Header */}
        <div className="sticky top-0 backdrop-blur-xl bg-slate-900/80 border-b border-blue-500/20 p-6 flex justify-between items-start">
          <div className="flex-1">
            <div className="flex items-center gap-3 mb-3">
              <FileText className="w-5 h-5 text-blue-400" />
              <span className="text-xs font-mono text-blue-400 tracking-widest">ANALYTIC INTERFACE // {paper.id}</span>
            </div>
            <h1 className="text-3xl font-bold text-white mb-2">{paper.title}</h1>
            <div className="flex items-center gap-2 text-sm text-gray-400 font-mono">
              <Users className="w-4 h-4" />
              <span>{paper.authors.join(', ')}</span>
            </div>
          </div>
          
          <button
            onClick={onClose}
            className="flex-shrink-0 p-2 hover:bg-red-500/20 text-red-400 hover:text-red-300 rounded-lg transition-all"
          >
            <X className="w-6 h-6" />
          </button>
        </div>

        {/* Content */}
        <div className="p-8 space-y-8">
          {/* Meta Information */}
          <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
            <div className="bg-blue-500/10 rounded-lg p-4 border border-blue-500/20">
              <div className="text-xs text-blue-400 font-mono mb-1">Year</div>
              <div className="text-2xl font-bold text-blue-200">{paper.year}</div>
            </div>
            <div className="bg-purple-500/10 rounded-lg p-4 border border-purple-500/20">
              <div className="text-xs text-purple-400 font-mono mb-1">Citations</div>
              <div className="text-2xl font-bold text-purple-200">{paper.metrics.citations}</div>
            </div>
            <div className="bg-emerald-500/10 rounded-lg p-4 border border-emerald-500/20">
              <div className="text-xs text-emerald-400 font-mono mb-1">Deliberation Depth</div>
              <div className="text-2xl font-bold text-emerald-200">{paper.metrics.deliberationDepth}L</div>
            </div>
            <div className="bg-orange-500/10 rounded-lg p-4 border border-orange-500/20">
              <div className="text-xs text-orange-400 font-mono mb-1">Status</div>
              <div className="text-lg font-bold text-orange-200">Active</div>
            </div>
          </div>

          {/* Abstract */}
          <div className="space-y-3">
            <div className="flex items-center gap-2">
              <BookOpen className="w-5 h-5 text-blue-400" />
              <h2 className="text-lg font-bold text-white">Abstract</h2>
            </div>
            <p className="text-gray-300 leading-relaxed text-justify">
              {paper.abstract}
            </p>
          </div>

          {/* Logic Checklist */}
          <div className="space-y-3">
            <div className="flex items-center gap-2 mb-4">
              <CheckCircle2 className="w-5 h-5 text-emerald-400" />
              <h2 className="text-lg font-bold text-white">Component Validation</h2>
            </div>
            <div className="grid gap-3">
              {[
                { key: 'testTimeDeliberation', label: 'Test-Time Deliberation', color: 'blue' },
                { key: 'mathProofGeneration', label: 'Math Proof Generation', color: 'purple' },
                { key: 'algorithmicStability', label: 'Algorithmic Stability (mHC)', color: 'emerald' },
                { key: 'multiAgentCoordination', label: 'Multi-Agent Coordination', color: 'amber' },
                { key: 'formalVerification', label: 'Formal Logic Verified', color: 'rose' },
              ].map(({ key, label, color }) => {
                const verified = paper.logicChecklist[key as keyof typeof paper.logicChecklist];
                const colorMap = {
                  blue: 'border-blue-500/30 bg-blue-500/5',
                  purple: 'border-purple-500/30 bg-purple-500/5',
                  emerald: 'border-emerald-500/30 bg-emerald-500/5',
                  amber: 'border-amber-500/30 bg-amber-500/5',
                  rose: 'border-rose-500/30 bg-rose-500/5',
                };
                return (
                  <div key={key} className={`flex items-center gap-3 px-4 py-3 rounded-lg border ${colorMap[color as keyof typeof colorMap]}`}>
                    <div className={`w-5 h-5 rounded-full flex items-center justify-center ${verified ? 'bg-green-500' : 'bg-gray-600'}`}>
                      {verified && <CheckCircle2 className="w-4 h-4 text-white" />}
                    </div>
                    <span className="text-sm font-medium text-gray-300">{label}</span>
                  </div>
                );
              })}
            </div>
          </div>

          {/* Research Highlights */}
          <div className="bg-gradient-to-r from-blue-500/10 to-purple-500/10 rounded-lg border border-blue-500/20 p-6">
            <h3 className="text-sm font-mono text-blue-400 tracking-widest mb-4">EMPIRICAL FINDINGS</h3>
            <ul className="space-y-2 text-sm text-gray-300">
              <li className="flex items-start gap-3">
                <span className="text-blue-400 font-bold mt-1">→</span>
                <span>Contributes to the unified framework of AGI reasoning verification and alignment</span>
              </li>
              <li className="flex items-start gap-3">
                <span className="text-blue-400 font-bold mt-1">→</span>
                <span>Addresses core safety and scalability challenges in test-time deliberation</span>
              </li>
              <li className="flex items-start gap-3">
                <span className="text-blue-400 font-bold mt-1">→</span>
                <span>Integrated into authoritative analytical framework for empirical advancement.</span>
              </li>
            </ul>
          </div>

          {/* Footer */}
          <div className="pt-6 border-t border-gray-700/50 flex justify-end gap-3">
            <button
              onClick={onClose}
              className="px-6 py-2 bg-gray-700 hover:bg-gray-600 text-gray-200 rounded-lg font-semibold transition-colors"
            >
              Close Viewer
            </button>
            <button 
              onClick={() => setShowFullPaper(true)}
              className="px-6 py-2 bg-blue-600 hover:bg-blue-500 text-white rounded-lg font-semibold transition-colors cursor-pointer"
            >
              View Full Paper
            </button>
          </div>
        </div>
      </motion.div>
    </motion.div>
  );
}
