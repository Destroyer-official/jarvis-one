# Deterministic AGI Research Initiative

Welcome to the **Deterministic AGI Research Repository**. This workspace contains the entire lifecycle of our frontier Artificial General Intelligence (AGI) investigations spanning 2024–2026.

This repository operates simultaneously as an automated scientific synthesis lab, a Python-based experimental framework, and a high-fidelity frontend rendering system for navigating publication-grade research outputs.

---

## 🗺️ Project Architecture tree

Below is the macroscopic tree map and folder-by-folder explanation of the repository:

```text
C:\Users\shant\OneDrive\Desktop\AGI\
│
├── AVIS/                             # 🧠 The Python Backend Engine
│   ├── core/                         # Core algorithmic logic matrices
│   │   ├── audit.py                  # Policy hooks for Escalation/Handoff states
│   │   ├── e_process.py              # Martingale mathematics & early-stopping logic
│   │   ├── adaptive_cp.py            # Dynamic nonconformity quantile recalibration
│   │   └── mmd_detector.py           # Kernel-RKHS distribution drift detectors
│   ├── experiments/                  # Executable validation pipelines
│   │   └── self_contained_test.py    # Simulates test-time compute & halting logic bounds
│   ├── evaluation/                   # Evaluation harnesses
│   │   └── metrics.py                # Tracks compute savings & mathematical accuracy bounds
│   └── integration/                  # Links core Python modules to external LLM APIs
│
├── agi-research-ui/                  # 🖥️ The Analytical Terminal Frontend (React/Vite)
│   ├── src/                          # TypeScript source logic
│   │   ├── App.tsx                   # Main React entry point & routing states
│   │   ├── components/               
│   │   │   └── ProposalView.tsx      # The Academic 2-Column PDF Pre-print Renderer
│   │   ├── lib/
│   │   │   └── data.ts               # Local dataset mappings into the UI framework
│   │   └── styles/                   # Global Tailwind and custom CSS parameters
│   ├── public/                       # 📄 The Processed Mathematical Publications
│   │   ├── KCB_Halt_Research_Paper.md# Thesis 1: Information-Theoretic Context Halting
│   │   ├── TFA_Research_Paper.md     # Thesis 2: Topological Flow Alignment
│   │   └── HIA_Research_Paper.md     # Thesis 3: Holographic Interference Attention
│   ├── index.html                    # Root HTML document and KaTeX CSS injection
│   └── package.json                  # Node.js dependencies
│   
├── Research_Papers/                  # 📚 The Massive Raw Dataset Vault
│   ├── v25/                          # 421+ subdirectories containing 2025 AI logic papers
│   ├── v26/                          # 2026 bleeding-edge mechanism papers
│   └── ...                           # Thousands of native PDFs feeding the synthesis engine
│
└── GEOMETRIX_Research_Paper.md       # Root-level legacy research markdown
```

---

## 🛠️ Detailed Component Breakdown

### 1. The Core Experimental Engine (`/AVIS`)

This is the math and algorithmic proving ground. It implements Test-Time Compute tracking and Continuous State Verifiers in Python. It heavily utilizes `numpy` and `scipy` for deep statistical testing.

* **Purpose:** Prove theoretical bounds of generated algorithms before scaling them into Massive LLMs. The `experiments/self_contained_test.py` validates OOD (Out-of-Distribution) tracking inside synthetic transformers.

### 2. The Analytical Terminal Frontend (`/agi-research-ui`)

A beautifully optimized, dark-mode 3D React application engineered to view our outputs.

* **The Renderer:** `ProposalView.tsx` is an ultra-specialized component. It utilizes `react-markdown`, `remark-math`, and `rehype-katex` to dynamically pull markdown files into a mathematically accurate, two-column PDF format injected natively with the *Computer Modern* academic font.
* **Tech Stack:** React 18, Vite, Framer Motion (for animations), TailwindCSS.

### 3. The Research Databank (`/Research_Papers`)

A deep structural vault containing thousands of extracted papers defining the current AGI landscape. These folders hold the structural context required for our AI agents to perform *Adversarial Generation* loops.

### 4. The Formal Publications (Inside the UI's `public/` folder)

The culmination of our research loops. These are fully 17-section structured, mathematically intense publishable frameworks:

* **KCB-Halt:** Discovers logic to stop infinite hallucination loops in advanced search models.
* **TFA Alignment:** Eradicates RLHF and replaces it with topological fluid dynamics based on geometry.
* **HIA Attention:** Proposes eliminating the attention window completely via complex-valued Vector Symbolic Architectures for O(1) infinite memory.

---

## 🚀 Running the Project

To load the sophisticated Web Interface and view the generated publications:

```bash
cd agi-research-ui
npm install
npm run dev
```

*(Navigate to `localhost:5173` to browse the interactive portal).*

To execute the Python Mathematical validation engine:

```bash
cd AVIS
python -m experiments.self_contained_test
```
