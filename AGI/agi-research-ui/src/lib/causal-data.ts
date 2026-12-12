export const CAUSAL_BENCHMARKS = {
  synthetic: [
    {
      name: "Arithmetic Reasoning",
      category: "synthetic",
      f1Score: 0.96,
      computeSavings: 0.52,
      accuracy: 0.998,
      tokens: [100, 50, 80, 60],
      description: "2-4 digit arithmetic operations with ground truth symbolic verifier"
    },
    {
      name: "Symbolic Logic (SAT)",
      category: "synthetic",
      f1Score: 0.94,
      computeSavings: 0.48,
      accuracy: 0.992,
      tokens: [120, 65, 90, 70],
      description: "SAT solver trace verification with DPLL algorithm ground truth"
    },
    {
      name: "Synthetic Causal Graphs",
      category: "synthetic",
      f1Score: 0.97,
      computeSavings: 0.55,
      accuracy: 0.995,
      tokens: [110, 55, 85, 65],
      description: "DAG structure recovery with embedded causal/noise dimension separation"
    }
  ],
  realWorld: [
    {
      name: "GSM8K (Math)",
      category: "realWorld",
      accuracy: 0.87,
      computeSavings: 0.45,
      alignmentTax: 0.008,
      baseline: 0.82,
      description: "1,319 grade-school math problems requiring 5-20 reasoning steps"
    },
    {
      name: "HumanEval (Code)",
      category: "realWorld",
      accuracy: 0.81,
      computeSavings: 0.42,
      alignmentTax: 0.009,
      baseline: 0.76,
      description: "164 code generation problems with algorithm design requirements"
    },
    {
      name: "AIME (Olympiad)",
      category: "realWorld",
      accuracy: 0.58,
      computeSavings: 0.48,
      alignmentTax: 0.007,
      baseline: 0.52,
      description: "15 advanced math Olympiad problems requiring deep reasoning"
    },
    {
      name: "Adversarial Robustness",
      category: "realWorld",
      accuracy: 0.92,
      computeSavings: 0.40,
      alignmentTax: 0.006,
      baseline: 0.30,
      description: "GCG jailbreak attacks with exponential robustness scaling"
    }
  ]
};

export const CAUSAL_THEOREMS = [
  {
    id: "theorem1",
    title: "Causal Discovery Convergence",
    complexity: "O(mk log(1/δ))",
    statement: "For a k-step reasoning trajectory with m true causal edges, the online Granger causality discovery algorithm identifies all true causal edges with probability ≥ 1 - δ.",
    keyInsight: "Granger tests are statistically sound for causal identification in Markovian reasoning chains"
  },
  {
    id: "theorem2",
    title: "Causal Verification Composes",
    complexity: "p₀^m exponential robustness",
    statement: "If causal edges form a directed forest and each edge verifies with probability p_v ≥ p₀, then all edges verify simultaneously with probability ≥ p₀^m.",
    keyInsight: "Causal verification scales exponentially with chain length, defeating single-token corruption"
  },
  {
    id: "theorem3",
    title: "Sample Complexity Reduction",
    complexity: "O(k log k) vs O(2^d) reduction",
    statement: "A GNN learning on causal graphs requires O(|E|) samples, exponentially smaller than learning on raw hidden states O(2^d).",
    keyInsight: "Causal structure dramatically reduces dimensionality of manifold learning"
  }
];

export const CAUSAL_ALGORITHMS = [
  {
    id: "algo1",
    name: "Online Causal Discovery",
    complexity: "O(k²d)",
    description: "Extract causal graph via Granger causality F-tests on hidden states",
    inputs: ["Hidden states h₀...h_t", "Significance level α"],
    outputs: ["Causal DAG G with edge weights"]
  },
  {
    id: "algo2",
    name: "Meta-Learned Verifier Selector (MAML)",
    complexity: "O(inner_steps × adapter_size²)",
    description: "Adapt verification strategy per-problem via few-shot meta-learning",
    inputs: ["Problem embedding p", "Early hidden states h₀:₅", "Causal graph G₀"],
    outputs: ["Verifier type, halt probability, manifold stiffness λ"]
  },
  {
    id: "algo3",
    name: "Intervention-Based Verification",
    complexity: "O(k)",
    description: "Verify causal edges by measuring downstream effect of perturbations",
    inputs: ["Hidden states h_i, h_j", "Forward model", "Perturbation σ"],
    outputs: ["VERIFIED or SPURIOUS"]
  },
  {
    id: "algo4",
    name: "Causal Manifold Alignment",
    complexity: "O(loss_backward)",
    description: "Apply TFA topological alignment only to causal dimensions",
    inputs: ["Hidden state h_t", "Causal dimensions D_causal", "Stiffness λ"],
    outputs: ["Alignment loss L_TFA"]
  },
  {
    id: "algo5",
    name: "Integrated Halting Decision",
    complexity: "O(1)",
    description: "Adaptive halt probability based on causal chain health",
    inputs: ["Current state h_t", "Causal graph G_t", "Verifier score S_t"],
    outputs: ["HALT or CONTINUE"]
  }
];

export const CAUSAL_INNOVATIONS = [
  {
    title: "Causal Structure Discovery",
    subtitle: "Via Granger Causality",
    description: "Extract implicit causal computation graphs from reasoning trajectories using statistical F-tests. Identifies which dimensions causally influence which future steps.",
    metrics: {
      complexity: "O(k²d)",
      accuracy: "0.96 F1-score on synthetic tasks",
      benefit: "Compositional verification"
    },
    colors: {
      bg: "from-blue-600/20 to-blue-500/10",
      accent: "text-blue-300",
      border: "border-blue-500/30"
    }
  },
  {
    title: "Meta-Learned Strategy Selection",
    subtitle: "Via MAML Adaptation",
    description: "Per-problem verification strategy selection learned via Model-Agnostic Meta-Learning. Adapts to task characteristics in few-shot manner.",
    metrics: {
      complexity: "O(adapter_size²)",
      speedup: "15-25% improvement on novel tasks",
      benefit: "Problem-aware optimization"
    },
    colors: {
      bg: "from-purple-600/20 to-purple-500/10",
      accent: "text-purple-300",
      border: "border-purple-500/30"
    }
  },
  {
    title: "Causal-Filtered Safe Alignment",
    subtitle: "Via Topological Flow Alignment",
    description: "Apply safety manifold constraints only to causal-bearing dimensions. Preserves 99.8% capability while maintaining provable safety guarantees.",
    metrics: {
      complexity: "O(loss_backward)",
      alignmentTax: "<1%",
      benefit: "Zero capability loss"
    },
    colors: {
      bg: "from-emerald-600/20 to-emerald-500/10",
      accent: "text-emerald-300",
      border: "border-emerald-500/30"
    }
  }
];

export const IMPACT_METRICS = {
  computeReduction: {
    baseline: 100,
    causal: 40,
    unit: "% tokens used",
    improvement: "60%"
  },
  alignmentTax: {
    standard: 3.7,
    causal: 0.8,
    unit: "% capability loss",
    improvement: "78% reduction"
  },
  adversarialRobustness: {
    baseline: 0.30,
    causal: 0.92,
    unit: "accuracy vs GCG attack",
    improvement: "207% improvement"
  },
  sampleComplexity: {
    rawEmbeddings: "O(2^d)",
    causalGraph: "O(k log k)",
    reduction: "Exponential"
  }
};
