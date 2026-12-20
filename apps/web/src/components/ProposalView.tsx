import { useEffect, useState } from 'react';
import 'katex/dist/katex.min.css';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import { motion } from 'framer-motion';

export function ProposalView({ onClose }: { onClose: () => void }) {
  const [content, setContent] = useState<string>('Loading Proposal...');

  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    let mounted = true;
    const close = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', close);
    fetch('/AVIS_Research_Paper.md', { signal: controller.signal })
      .then(res => {
        if (!res.ok || res.headers.get('content-type')?.includes('text/html')) {
          throw new Error('Paper unavailable');
        }
        return res.text();
      })
      .then(text => { if (mounted) setContent(text); })
      .catch(err => { if (mounted) setContent('Failed to load proposal: ' + err.message); })
      .finally(() => clearTimeout(timer));
    return () => {
      mounted = false;
      clearTimeout(timer);
      controller.abort();
      document.removeEventListener('keydown', close);
    };
  }, [onClose]);

  return (
    <motion.div 
      initial={{ opacity: 0, scale: 0.98 }}
      animate={{ opacity: 1, scale: 1 }}
      transition={{ duration: 0.4 }}
      className="fixed inset-0 z-50 overflow-y-auto"
      style={{ backgroundColor: '#323639' }} // Standard PDF viewer background
    >
      {/* Top Bar simulating PDF viewer header */}
      <div className="sticky top-0 z-10 w-full bg-[#323639] border-b border-[#202224] p-3 flex justify-between items-center shadow-md">
        <div className="flex items-center">
          <button aria-label="Close paper" onClick={onClose} className="mr-4 text-gray-400 hover:text-white transition">
            <svg className="w-5 h-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 19l-7-7 7-7" />
            </svg>
          </button>
          <div className="text-gray-300 font-mono text-sm">AVIS research paper</div>
        </div>
        <div>
          <button 
            onClick={() => window.print()}
            className="mr-4 px-4 py-1.5 bg-blue-500 hover:bg-blue-600 text-white text-sm font-semibold rounded shadow transition"
          >
            Print / Save
          </button>
        </div>
      </div>

      <div 
        className="max-w-[850px] mx-auto bg-white text-black px-5 sm:px-16 py-10 sm:py-20 mt-8 mb-24 shadow-[0_5px_40px_rgba(0,0,0,0.5)]"
        style={{ fontFamily: "'Computer Modern Serif', 'Times New Roman', serif", lineHeight: 1.6 }}
      >
      <article className="paper-render max-w-none">
        <ReactMarkdown 
          remarkPlugins={[remarkGfm, remarkMath]} 
          rehypePlugins={[rehypeKatex]}
        >
          {content}
        </ReactMarkdown>
      </article>
      <style>{`
        /* Academic Paper Core */
        .paper-render {
          overflow-wrap: anywhere;
          font-size: 16px;
          line-height: 1.7;
          color: #000;
        }

        .paper-render pre, .paper-render table { display: block; overflow-x: auto; max-width: 100%; }
        .katex { font-size: 1.05em; font-family: "Computer Modern Serif", serif; }

        .paper-render h1 {
          column-span: all;
          text-align: center;
          font-size: 26px;
          font-weight: bold;
          margin-bottom: 20px;
          line-height: 1.25;
        }

        /* The Author block */
        .paper-render > p:nth-of-type(1) {
          text-align: center;
          font-size: 17px;
          margin-bottom: 30px;
        }

        /* Abstract */
        .paper-render blockquote {
          margin: 0 auto 40px auto;
          width: 90%;
          text-align: justify;
          font-style: normal;
          padding: 0;
          border: none;
          font-size: 14.5px;
          background: transparent;
        }

        .paper-render blockquote strong {
          display: block;
          text-align: center;
          margin-bottom: 12px;
          font-size: 15px;
          font-weight: bold;
        }

        .paper-render h2 {
          font-size: 16px;
          font-weight: bold;
          text-transform: uppercase;
          margin-top: 24px;
          margin-bottom: 12px;
          text-align: center;
          break-after: avoid;
        }

        .paper-render h3 {
          font-size: 14px;
          font-weight: bold;
          margin-top: 16px;
          margin-bottom: 8px;
          break-after: avoid;
        }

        .paper-render p {
          margin-bottom: 14px;
          text-indent: 20px;
          break-inside: auto;
        }
        
        .paper-render blockquote p {
           text-indent: 0;
        }

        .paper-render p:first-of-type {
          text-indent: 0;
        }

        .paper-render ul, .paper-render ol {
          margin-bottom: 14px;
          padding-left: 24px;
          break-inside: auto;
        }

        .paper-render li {
          margin-bottom: 4px;
        }

        .math-display {
          overflow-x: auto;
          overflow-y: hidden;
          padding: 12px 0;
          text-align: center;
          break-inside: avoid;
        }
        
        .paper-render table {
          width: 100%;
          border-collapse: collapse;
          margin: 16px 0;
          font-size: 13.5px;
          break-inside: avoid;
        }
        
        .paper-render th, .paper-render td {
          border-top: 1px solid #000;
          border-bottom: 1px solid #000;
          padding: 8px 6px;
          text-align: left;
        }
        
        .paper-render th {
          border-top: 2px solid #000;
        }
        
        .paper-render hr {
          border: 0;
          border-top: 1px solid #000;
          margin: 24px 0;
        }
        
        /* Emulate page print constraints */
        @media print {
          @page { size: portrait; margin: 1in; }
          body { background: white; }
          .fixed { position: static; }
          .sticky { display: none; }
          .shadow-[0_5px_40px_rgba(0,0,0,0.5)] { box-shadow: none; }
        }
      `}</style>
    </div>
    </motion.div>
  );
}
