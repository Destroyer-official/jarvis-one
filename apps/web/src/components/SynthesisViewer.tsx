import { useEffect, useRef } from 'react';
import { X } from 'lucide-react';
import type { AGIPaper } from '../lib/data';
import { LogicChecklist } from './LogicChecklist';

export function SynthesisViewer({ paper, onClose }: { paper: AGIPaper; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    const priorOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    element?.showModal();
    return () => {
      element?.close();
      document.body.style.overflow = priorOverflow;
    };
  }, []);

  return (
    <dialog
      ref={dialog}
      aria-labelledby="record-title"
      onCancel={onClose}
      onClick={event => { if (event.target === event.currentTarget) onClose(); }}
      className="m-auto w-[min(44rem,94vw)] max-h-[90dvh] overflow-y-auto rounded-2xl border border-blue-300/25 bg-[#0b1224] text-white shadow-2xl backdrop:bg-black/75"
    >
      <article className="p-5 sm:p-9">
        <div className="flex items-center justify-between gap-3">
          <span className="text-xs uppercase tracking-widest text-blue-300">{paper.id} / {paper.year}</span>
          <button aria-label="Close record" onClick={onClose} className="rounded-full p-3 hover:bg-white/10"><X /></button>
        </div>
        <h2 id="record-title" className="mt-3 text-2xl leading-tight sm:text-3xl">{paper.title}</h2>
        <p className="mt-3 text-blue-200">{paper.authors.join(', ')}</p>
        <p className="mt-6 whitespace-pre-wrap leading-relaxed text-slate-200">{paper.abstract}</p>
        <LogicChecklist logic={paper.logicChecklist} />
        <p className="mt-6 border-t border-white/15 pt-4 text-sm text-slate-400">
          This entry contains catalog metadata. A full paper is unavailable for this record.
        </p>
      </article>
    </dialog>
  );
}
