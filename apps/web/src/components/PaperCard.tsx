import type { AGIPaper } from '../lib/data';
import { LogicChecklist } from './LogicChecklist';
import { motion } from 'framer-motion';
import { Sparkles, BrainCircuit } from 'lucide-react';

export function PaperCard({ paper, index, onViewSynthesis }: { paper: AGIPaper; index: number; onViewSynthesis?: () => void }) {
  const handleClick = () => {
    if (onViewSynthesis) {
      onViewSynthesis();
    }
  };

  return (
    <motion.div
      initial={{ opacity: 0, y: 30 }}
      whileInView={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.6, delay: (index % 4) * 0.035 }}
      viewport={{ once: true }}
      whileHover={{ y: -5, scale: 1.01 }}
      className="glass-panel p-8 relative overflow-hidden group cursor-pointer"
      onClick={handleClick}
      role="button"
      aria-label={`Open record ${paper.id}`}
      tabIndex={0}
      onKeyDown={event => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          handleClick();
        }
      }}
    >
      <div className="absolute top-0 right-0 p-8 opacity-10 group-hover:opacity-30 transition-opacity">
        <BrainCircuit className="w-32 h-32 text-primary" />
      </div>
      
      <div className="relative z-10 flex flex-col h-full">
        <div className="flex flex-wrap gap-3 justify-between items-start mb-6">
          <span className="text-secondary font-mono tracking-widest text-xs border border-secondary/30 px-3 py-1 rounded-full">
            {paper.id} // {paper.year}
          </span>
          <div className="flex space-x-4 text-sm text-gray-400 font-mono">
            <span>Listed citations <span className="text-foreground">{paper.metrics.citations}</span></span>
            <span>Depth: <span className="text-foreground">{paper.metrics.deliberationDepth}L</span></span>
          </div>
        </div>
        
        <h3 className="text-2xl lg:text-3xl font-bold mb-4 bg-clip-text text-transparent bg-gradient-to-r from-white to-gray-400 leading-tight">
          {paper.title}
        </h3>
        
        <p className="text-primary/80 font-mono text-sm mb-4">
          By {paper.authors.join(', ')}
        </p>
        
        <p className="text-gray-300 leading-relaxed max-w-2xl">
          {paper.abstract}
        </p>

        <div className="flex-grow" />
        
        <LogicChecklist logic={paper.logicChecklist} />
        
        <div className="mt-8 pt-6 border-t border-glass-border flex justify-between items-center group-hover:border-primary/30 transition-colors">
          <span className="text-sm text-gray-400 flex items-center group-hover:text-primary transition-colors">
            <Sparkles className="w-4 h-4 mr-2" />
            View catalog record
          </span>
        </div>
      </div>
    </motion.div>
  );
}
