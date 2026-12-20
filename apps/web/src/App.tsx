import { lazy, Suspense, useState } from 'react';
import { PaperCard } from './components/PaperCard';
import { SynthesisViewer } from './components/SynthesisViewer';
import { CATALOG, type AGIPaper } from './lib/data';
import { motion, AnimatePresence } from 'framer-motion';

const CAUSALPage = lazy(() => import('./components/CAUSALPage').then(m => ({ default: m.CAUSALPage })));
const ProposalView = lazy(() => import('./components/ProposalView').then(m => ({ default: m.ProposalView })));
const ThreeCanvas = lazy(() => import('./components/ThreeCanvas').then(m => ({ default: m.ThreeCanvas })));

type AppView = 'grid' | 'proposal' | 'causal';

function App() {
  const [showBackground] = useState(() => !window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  const [view, setView] = useState<AppView>('grid');
  const [search, setSearch] = useState('');
  const [limit, setLimit] = useState(12);
  const query = search.trim().toLowerCase();
  const matches = CATALOG.filter(paper =>
    !query || [paper.id, paper.title, paper.abstract, paper.year, ...paper.authors]
      .join(' ').toLowerCase().includes(query)
  );
  const [selectedPaper, setSelectedPaper] = useState<AGIPaper | null>(null);
  return (
    <div className="relative min-h-screen">
      {showBackground && view !== 'causal' && (
        <Suspense fallback={null}><ThreeCanvas /></Suspense>
      )}

      {view === 'causal' ? (
        <Suspense fallback={<p role="status">Loading architecture...</p>}>
          <CAUSALPage onClose={() => setView('grid')} onRead={() => setView('proposal')} />
        </Suspense>
      ) : (
        <main className="relative z-20 container mx-auto px-6 py-24">
          <motion.header 
            initial={{ opacity: 0, y: -50 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.8, ease: "easeOut" }}
            className="mb-10 flex flex-col items-center text-center"
          >
            <div className="inline-block glass-panel px-6 py-2 text-primary font-mono text-sm tracking-[0.2em] mb-8">
              JARVIS ONE / LOCAL LIBRARY
            </div>
            <h1 className="text-5xl md:text-7xl font-black mb-6 tracking-tighter text-glow bg-clip-text text-transparent bg-gradient-to-br from-white via-blue-100 to-blue-900">
              Research library
            </h1>
            <p className="max-w-2xl text-lg text-gray-400 font-mono mb-8">
              Browse the local research catalog and read the bundled papers. Catalog metrics are unverified.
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

          {view === 'grid' && (
            <div className="mb-8 flex flex-wrap items-center gap-4">
              <input
                aria-label="Search catalog"
                type="search"
                placeholder="Search titles, authors, years or IDs"
                className="min-w-0 grow rounded-xl border border-white/20 bg-slate-950/70 px-5 py-4 text-white focus:border-blue-400"
                value={search}
                onChange={event => { setSearch(event.target.value); setLimit(12); }}
              />
              <span role="status" className="text-sm text-blue-200">{matches.length} records</span>
              {query && <button onClick={() => setSearch('')} className="p-3 text-blue-200">Clear</button>}
            </div>
          )}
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
                {matches.slice(0, limit).map((paper, index) => (
                   <PaperCard 
                     key={paper.id} 
                     paper={paper} 
                     index={index}
                     onViewSynthesis={() => setSelectedPaper(paper)}
                   />
                ))}
              </motion.div>
            ) : (
               <Suspense key="proposal" fallback={<p role="status">Loading research paper...</p>}>
                 <ProposalView onClose={() => setView('grid')} />
               </Suspense>
            )}
          </AnimatePresence>
          {view === 'grid' && matches.length > limit && (
            <button className="mx-auto mt-10 block rounded-full border border-blue-300/40 px-8 py-3 hover:bg-blue-800/30" onClick={() => setLimit(limit + 12)}>
              Show more records
            </button>
          )}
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
