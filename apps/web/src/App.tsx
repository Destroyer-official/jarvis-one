import { useState } from 'react';
import { ThreeCanvas } from './components/ThreeCanvas';
import { PaperCard } from './components/PaperCard';
import { ProposalView } from './components/ProposalView';
import { CAUSALPage } from './components/CAUSALPage';
import { SynthesisViewer } from './components/SynthesisViewer';
import { MOCK_PAPERS, type AGIPaper } from './lib/data';
import { motion, AnimatePresence } from 'framer-motion';

type AppView = 'grid' | 'proposal' | 'causal';

function App() {
  const [view, setView] = useState<AppView>('grid');
  const [selectedPaper, setSelectedPaper] = useState<AGIPaper | null>(null);
  return (
    <div className="relative min-h-screen">
      {view !== 'causal' && <ThreeCanvas />}

      {view === 'causal' ? (
        <CAUSALPage />
      ) : (
        <main className="relative z-20 container mx-auto px-6 py-24">
          <motion.header 
            initial={{ opacity: 0, y: -50 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.8, ease: "easeOut" }}
            className="mb-24 flex flex-col items-center text-center"
          >
            <div className="inline-block glass-panel px-6 py-2 text-primary font-mono text-sm tracking-[0.2em] mb-8">
              AUTHORITATIVE ANALYTICAL FRAMEWORK
            </div>
            <h1 className="text-6xl md:text-8xl font-black mb-6 tracking-tighter text-glow bg-clip-text text-transparent bg-gradient-to-br from-white via-blue-100 to-blue-900">
              DETERMINISTIC AGI<br/>INFERENCE TERMINAL
            </h1>
            <p className="max-w-2xl text-lg text-gray-400 font-mono mb-8">
              Systematic survey of 2024-2026 Test-Time Scaling & Mathematical Proof Generation Architectures.
            </p>

            <div className="flex flex-col sm:flex-row gap-4 justify-center">
              <button 
                onClick={() => setView(view === 'grid' ? 'proposal' : 'grid')}
                className="group relative px-8 py-4 bg-blue-600/20 hover:bg-blue-500/30 text-blue-100 font-bold tracking-widest text-sm transition-all duration-300 rounded-full border border-blue-500/50 hover:border-blue-400 hover:shadow-[0_0_30px_rgba(59,130,246,0.6)] overflow-hidden"
              >
                <div className="absolute inset-0 bg-gradient-to-r from-blue-600/0 via-blue-400/20 to-blue-600/0 opacity-0 group-hover:opacity-100 translate-x-[-100%] group-hover:animate-[shimmer_2s_infinite]" />
                <span className="relative flex items-center space-x-2">
                  <span>{view === 'grid' ? "ACCESS PRINCIPAL INVESTIGATION: AVIS" : "RETURN TO CENTRAL REPOSITORY"}</span>
                  <svg className="w-4 h-4 ml-2 group-hover:translate-x-1 transition-transform" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M14 5l7 7m0 0l-7 7m7-7H3" />
                  </svg>
                </span>
              </button>
              
              <button 
                onClick={() => setView('causal')}
                className="group relative px-8 py-4 bg-purple-600/20 hover:bg-purple-500/30 text-purple-100 font-bold tracking-widest text-sm transition-all duration-300 rounded-full border border-purple-500/50 hover:border-purple-400 hover:shadow-[0_0_30px_rgba(147,51,234,0.6)] overflow-hidden"
              >
                <div className="absolute inset-0 bg-gradient-to-r from-purple-600/0 via-purple-400/20 to-purple-600/0 opacity-0 group-hover:opacity-100 translate-x-[-100%] group-hover:animate-[shimmer_2s_infinite]" />
                <span className="relative flex items-center space-x-2">
                  <span>ANALYZE CAUSAL ARCHITECTURE</span>
                  <svg className="w-4 h-4 ml-2 group-hover:translate-x-1 transition-transform" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M13 7l5 5m0 0l-5 5m5-5H6" />
                  </svg>
                </span>
              </button>
            </div>
          </motion.header>

          <AnimatePresence mode="wait">
            {view === 'grid' ? (
              <motion.div 
                key="grid"
                initial={{ opacity: 0, scale: 0.95 }}
                animate={{ opacity: 1, scale: 1 }}
                exit={{ opacity: 0, scale: 0.95 }}
                transition={{ duration: 0.4 }}
                className="grid grid-cols-1 xl:grid-cols-2 gap-12"
              >
                {MOCK_PAPERS.map((paper, index) => (
                   <PaperCard 
                     key={paper.id} 
                     paper={paper} 
                     index={index}
                     onViewSynthesis={() => setSelectedPaper(paper)}
                   />
                ))}
              </motion.div>
            ) : (
               <ProposalView key="proposal" onClose={() => setView('grid')} />
            )}
          </AnimatePresence>
        </main>
      )}

      <AnimatePresence>
        {selectedPaper && (
          <SynthesisViewer 
            paper={selectedPaper} 
            onClose={() => setSelectedPaper(null)}
          />
        )}
      </AnimatePresence>
    </div>
  );
}

export default App;
