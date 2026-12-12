import type { AGIPaper } from '../lib/data';
import { CheckCircle2, XCircle } from 'lucide-react';
import { motion } from 'framer-motion';

export function LogicChecklist({ logic }: { logic: AGIPaper['logicChecklist'] }) {
  const items = [
    { key: 'testTimeDeliberation', label: 'Test-Time Deliberation' },
    { key: 'mathProofGeneration', label: 'Math Proof Generation' },
    { key: 'algorithmicStability', label: 'Algorithmic Stability (mHC)' },
    { key: 'multiAgentCoordination', label: 'Multi-Agent Swarm' },
    { key: 'formalVerification', label: 'Formal Logic Verified' },
  ];

  return (
    <div className="mt-6 space-y-3">
      <h4 className="text-sm font-mono text-primary uppercase tracking-widest mb-4">Paradigm Verification</h4>
      {items.map((item, idx) => {
        const passed = logic[item.key as keyof typeof logic];
        return (
          <motion.div 
            initial={{ opacity: 0, x: -10 }}
            animate={{ opacity: 1, x: 0 }}
            transition={{ delay: 0.5 + idx * 0.1 }}
            key={item.key} 
            className={`flex items-center space-x-3 p-2 rounded-lg transition-colors ${passed ? 'bg-primary/10 border border-primary/20' : 'opacity-40'}`}
          >
            {passed ? <CheckCircle2 className="w-5 h-5 text-primary" /> : <XCircle className="w-5 h-5 text-gray-500" />}
            <span className={`text-sm ${passed ? 'text-foreground' : 'text-gray-400'}`}>{item.label}</span>
          </motion.div>
        )
      })}
    </div>
  );
}
