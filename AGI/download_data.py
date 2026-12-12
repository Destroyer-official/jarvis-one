#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════════════════╗
║                    JARVIS — ULTIMATE TRAINING SCRIPT                        ║
║                                                                              ║
║  Model   : google/gemma-4-E4B-it  (4.5B effective / 8B total params)        ║
║  Data    : JMLR 2023–2026 full corpus  (~555k records, ~162M tokens)         ║
║  Hardware: AMD Instinct MI300X  (192–205 GB HBM3, ROCm 6.x)                 ║
║                                                                              ║
║  Key techniques                                                              ║
║  ─────────────                                                               ║
║  • NEFTune  — embedding noise regularisation  (neftune_noise_alpha=5)        ║
║  • sdpa / flash-attn-rocm attention  (auto-detected)                         ║
║  • torch.compile  (inductor backend, ROCm-aware)                             ║
║  • Unsloth FastLanguageModel  (if installed — fastest ROCm path)             ║
║  • Full bf16, fused AdamW, gradient checkpointing                            ║
║  • group_by_length  — minimises padding waste                                ║
║  • Automatic resume from latest checkpoint                                   ║
║  • Cosine LR + warmup  (proven SFT schedule)                                 ║
║  • Detailed per-step telemetry: loss, LR, tok/s, ETA, GPU memory            ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""

# ══════════════════════════════════════════════════════════════════════════════
# 0.  ENVIRONMENT  ── must be set before any torch / ROCm import
# ══════════════════════════════════════════════════════════════════════════════
import os, sys

# ROCm allocator: avoid fragmentation on long training runs
os.environ["PYTORCH_HIP_ALLOC_CONF"]       = "max_split_size_mb:512,garbage_collection_threshold:0.9"
# Force AMD device-optimised kernels (CDNA3 architecture)
os.environ["HIP_FORCE_DEV_KERNELS"]         = "1"
os.environ["HIP_VISIBLE_DEVICES"]           = "0"
os.environ["OMP_NUM_THREADS"]               = "20"
os.environ["TOKENIZERS_PARALLELISM"]        = "false"
os.environ["TRANSFORMERS_NO_ADVISORY_WARNINGS"] = "1"
# Reduce NCCL verbosity (single-GPU, but keeps logs clean)
os.environ["NCCL_DEBUG"]                    = "WARN"

# ── ROCm torchvision operator registration ────────────────────────────────────
try:
    import torch, torchvision
    _ = torchvision.ops.nms
except Exception as _e:
    print(f"[WARN] torchvision op registration: {_e}", file=sys.stderr)

# ══════════════════════════════════════════════════════════════════════════════
# 1.  STANDARD IMPORTS
# ══════════════════════════════════════════════════════════════════════════════
import gc, json, logging, math, random, time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
from datasets import load_from_disk, DatasetDict

from transformers import (
    AutoModelForCausalLM,
    AutoProcessor,
    DataCollatorForLanguageModeling,
    Trainer,
    TrainerCallback,
    TrainerControl,
    TrainerState,
    TrainingArguments,
    set_seed,
)
from transformers.trainer_utils import get_last_checkpoint

# ══════════════════════════════════════════════════════════════════════════════
# 2.  OPTIONAL ACCELERATORS
# ══════════════════════════════════════════════════════════════════════════════

# ── Unsloth (fastest ROCm path if installed) ──────────────────────────────────
try:
    from unsloth import FastLanguageModel
    HAS_UNSLOTH = True
    print("[INFO] Unsloth detected — will use FastLanguageModel path")
except ImportError:
    HAS_UNSLOTH = False
    print("[INFO] Unsloth not found — using standard HuggingFace path")

# ── Flash-Attention 2 for ROCm ────────────────────────────────────────────────
try:
    import flash_attn  # noqa: F401
    HAS_FLASH_ATTN = True
    ATTN_IMPL = "flash_attention_2"
    print("[INFO] flash-attn detected — using FlashAttention-2")
except ImportError:
    HAS_FLASH_ATTN = False
    ATTN_IMPL = "sdpa"
    print("[INFO] flash-attn not found — using SDPA (nearly identical throughput on MI300X)")

# ══════════════════════════════════════════════════════════════════════════════
# 3.  CONFIGURATION  ── single source of truth, fully documented
# ══════════════════════════════════════════════════════════════════════════════
@dataclass
class Config:
    # ── Identity ─────────────────────────────────────────────────────────────
    run_name:   str  = f"jarvis_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"

    # ── Paths ─────────────────────────────────────────────────────────────────
    data_root:  Path = Path("/mnt/JMLR_ULTIMATE_DATA")
    tok_cache:  Path = field(init=False)   # pre-tokenised HF datasets
    output_dir: Path = field(init=False)   # checkpoint dir
    final_dir:  Path = field(init=False)   # saved model dir
    log_dir:    Path = field(init=False)

    # ── Model ─────────────────────────────────────────────────────────────────
    base_model: str  = "google/gemma-4-E4B-it"
    hf_token:   str  = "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"
    max_seq_len: int = 4096          # 4096 → large effective batch at 192 GB
                                     # raise to 8192 if you want richer context

    # ── Regularisation ────────────────────────────────────────────────────────
    # NEFTune: adds uniform noise U(-α/√L, α/√L) to token embeddings.
    # α=5 is the sweet spot from the paper (NEFTune, Jain et al. 2023):
    # improves Alpaca instruction-following by ~10 % with zero cost at inference.
    neftune_noise_alpha: float = 5.0

    # ── Optimisation ─────────────────────────────────────────────────────────
    # MI300X has 192 GB HBM3 → we can push batch high.
    # per_device=16, accum=2 → effective global batch = 32.
    # Increase per_device to 32 if VRAM headroom permits.
    per_device_train_batch: int   = 16
    per_device_eval_batch:  int   = 16
    grad_accum_steps:       int   = 2       # global batch = 32
    num_epochs:             int   = 1       # 1 epoch ≈ 162M tokens
    learning_rate:          float = 1e-5    # conservative; bump to 2e-5 for epoch 2
    weight_decay:           float = 0.01
    warmup_ratio:           float = 0.10    # 10 % warmup — generous for stability
    max_grad_norm:          float = 1.0
    lr_scheduler:           str   = "cosine"

    # ── Hardware ──────────────────────────────────────────────────────────────
    bf16:                   bool = True
    gradient_checkpointing: bool = True
    # torch.compile with inductor gives 10–25% speedup on ROCm 6.x+
    # set False if you hit a dynamo graph-break error
    torch_compile:          bool = True
    compile_backend:        str  = "inductor"   # or "aot_eager" if inductor crashes
    optim:                  str  = "adamw_torch_fused"
    dataloader_workers:     int  = 16           # matches your 20 vCPU count
    dataloader_pin_memory:  bool = True

    # ── Eval / Save ───────────────────────────────────────────────────────────
    eval_steps:       int = 100
    save_steps:       int = 100
    save_total_limit: int = 3
    logging_steps:    int = 1

    # ── Misc ──────────────────────────────────────────────────────────────────
    seed: int = 42

    def __post_init__(self):
        self.tok_cache  = self.data_root / "_training" / "tok_cache"
        self.output_dir = self.data_root / "_jarvis_checkpoints"
        self.final_dir  = self.data_root / "_jarvis_final"
        self.log_dir    = self.data_root / "_index" / "training_logs"


CFG = Config()

# ══════════════════════════════════════════════════════════════════════════════
# 4.  LOGGING
# ══════════════════════════════════════════════════════════════════════════════
CFG.log_dir.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)8s] %(name)s — %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.FileHandler(CFG.log_dir / f"{CFG.run_name}.log"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("JARVIS")
logging.getLogger("transformers").setLevel(logging.WARNING)
logging.getLogger("datasets").setLevel(logging.WARNING)
logging.getLogger("unsloth").setLevel(logging.INFO)

# ══════════════════════════════════════════════════════════════════════════════
# 5.  GPU UTILITIES
# ══════════════════════════════════════════════════════════════════════════════
def gpu_stats() -> str:
    if not torch.cuda.is_available():
        return "no GPU"
    alloc  = torch.cuda.memory_allocated(0)  / 1e9
    reserv = torch.cuda.memory_reserved(0)   / 1e9
    total  = torch.cuda.get_device_properties(0).total_memory / 1e9
    return f"{alloc:.1f}/{reserv:.1f}/{total:.1f} GB  alloc/reserved/total"

def free_memory():
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        torch.cuda.synchronize()

def verify_gpu():
    if not torch.cuda.is_available():
        log.error("No CUDA/ROCm GPU detected — aborting.")
        sys.exit(1)
    p = torch.cuda.get_device_properties(0)
    log.info(f"  GPU      : {p.name}")
    log.info(f"  VRAM     : {p.total_memory / 1e9:.1f} GB")
    log.info(f"  ROCm     : {getattr(torch.version, 'hip', 'N/A')}")
    log.info(f"  PyTorch  : {torch.__version__}")
    log.info(f"  Attn     : {ATTN_IMPL}")
    log.info(f"  Unsloth  : {HAS_UNSLOTH}")
    log.info(f"  Compile  : {CFG.torch_compile} ({CFG.compile_backend})")

# ══════════════════════════════════════════════════════════════════════════════
# 6.  DATA LOADING  (pre-tokenised HF datasets from tok_cache)
# ══════════════════════════════════════════════════════════════════════════════
def load_datasets() -> tuple:
    """
    Load pre-tokenised train/val splits produced by 04_build_dataset.py.
    Expected structure:
        tok_cache/
            train/   (HuggingFace Dataset with input_ids, attention_mask)
            val/     (HuggingFace Dataset with input_ids, attention_mask)
    """
    log.info(f"Loading pre-tokenised datasets from {CFG.tok_cache} …")

    if not CFG.tok_cache.exists():
        log.error(
            f"tok_cache not found at {CFG.tok_cache}\n"
            "Run 04_build_dataset.py with tokenisation first, or update DATA_PATH."
        )
        sys.exit(1)

    train_path = CFG.tok_cache / "train"
    val_path   = CFG.tok_cache / "val"

    if not train_path.exists() or not val_path.exists():
        log.error(
            "Expected tok_cache/train and tok_cache/val sub-directories. "
            "Found: " + str(list(CFG.tok_cache.iterdir()))
        )
        sys.exit(1)

    train_ds = load_from_disk(str(train_path))
    val_ds   = load_from_disk(str(val_path))

    # Validate that the expected columns are present
    required = {"input_ids", "attention_mask"}
    for name, ds in [("train", train_ds), ("val", val_ds)]:
        missing = required - set(ds.column_names)
        if missing:
            log.error(f"{name} dataset missing columns: {missing}. Got: {ds.column_names}")
            sys.exit(1)

    # Add labels column if missing (Trainer needs it for loss; collator also sets it)
    # DataCollatorForLanguageModeling handles label shifting automatically.

    train_ds.set_format("torch")
    val_ds.set_format("torch")

    log.info(f"  Train : {len(train_ds):,} sequences")
    log.info(f"  Val   : {len(val_ds):,} sequences")
    log.info(f"  Cols  : {train_ds.column_names}")

    return train_ds, val_ds

# ══════════════════════════════════════════════════════════════════════════════
# 7.  MODEL LOADING  (Unsloth → standard, with compile)
# ══════════════════════════════════════════════════════════════════════════════
def load_model_and_tokenizer():
    """
    Priority:
      1. Unsloth FastLanguageModel  (fastest, if installed)
      2. Standard HuggingFace + torch.compile
    """
    if HAS_UNSLOTH:
        log.info("Loading via Unsloth FastLanguageModel …")
        model, tokenizer = FastLanguageModel.from_pretrained(
            model_name     = CFG.base_model,
            token          = CFG.hf_token,
            max_seq_length = CFG.max_seq_len,
            load_in_4bit   = False,    # full bf16 — we have 192 GB
            dtype          = torch.bfloat16,
            device_map     = "cuda",
        )
        # Unsloth's PEFT wrapper for SFT (enables gradient checkpointing internally)
        model = FastLanguageModel.get_peft_model(
            model,
            r                 = 0,      # r=0 → full fine-tune, no LoRA adapters
            target_modules    = [],
            use_gradient_checkpointing = "unsloth",
        )
        return model, tokenizer

    # ── Standard path ────────────────────────────────────────────────────────
    log.info(f"Loading processor from {CFG.base_model} …")
    processor = AutoProcessor.from_pretrained(
        CFG.base_model,
        token=CFG.hf_token,
    )
    if processor.tokenizer.pad_token is None:
        processor.tokenizer.pad_token = processor.tokenizer.eos_token

    log.info(f"Loading model ({ATTN_IMPL}) …")
    log.info(f"  GPU before load : {gpu_stats()}")

    model = AutoModelForCausalLM.from_pretrained(
        CFG.base_model,
        token              = CFG.hf_token,
        dtype              = torch.bfloat16,
        device_map         = "cuda:0",
        attn_implementation= ATTN_IMPL,
    )
    model.config.use_cache = False  # required with gradient checkpointing

    if CFG.gradient_checkpointing:
        model.gradient_checkpointing_enable(
            gradient_checkpointing_kwargs={"use_reentrant": False}
        )

    # torch.compile — gives 10–25 % throughput gain on ROCm 6.x
    if CFG.torch_compile:
        log.info(f"  Compiling model with backend='{CFG.compile_backend}' …")
        try:
            model = torch.compile(model, backend=CFG.compile_backend)
            log.info("  torch.compile : SUCCESS")
        except Exception as ce:
            log.warning(f"  torch.compile failed ({ce}) — continuing without compile")

    log.info(f"  GPU after load  : {gpu_stats()}")

    total_p     = sum(p.numel() for p in model.parameters())
    trainable_p = sum(p.numel() for p in model.parameters() if p.requires_grad)
    log.info(f"  Params total    : {total_p / 1e9:.2f}B")
    log.info(f"  Params trainable: {trainable_p / 1e9:.2f}B")

    return model, processor.tokenizer

# ══════════════════════════════════════════════════════════════════════════════
# 8.  CALLBACKS
# ══════════════════════════════════════════════════════════════════════════════
class TelemetryCallback(TrainerCallback):
    """
    Rich per-step telemetry:
      loss | perplexity | LR | tokens/sec | ETA | GPU memory
    """
    def __init__(self):
        self._t0    = time.time()
        self._step0 = 0

    def on_log(self, args, state, control, logs=None, **kw):
        if not logs:
            return
        step    = state.global_step
        elapsed = time.time() - self._t0

        # Tokens per second
        if elapsed > 0 and step > self._step0:
            steps   = step - self._step0
            tps     = (
                steps
                * args.per_device_train_batch_size
                * args.gradient_accumulation_steps
                * CFG.max_seq_len
            ) / elapsed
        else:
            tps = 0.0

        # ETA
        if state.max_steps > 0 and step > 0:
            secs_left = (elapsed / step) * (state.max_steps - step)
            h, rem    = divmod(int(secs_left), 3600)
            m, s      = divmod(rem, 60)
            eta       = f"{h:02d}h{m:02d}m{s:02d}s"
        else:
            eta = "?"

        loss = logs.get("loss", logs.get("train_loss", "?"))
        ppl  = math.exp(float(loss)) if isinstance(loss, (int, float)) else "?"
        lr   = logs.get("learning_rate", "?")

        log.info(
            f"step={step:>6} | loss={loss:<8} | ppl={ppl:<8.2f} | "
            f"lr={lr:.2e} | tok/s={tps:>8,.0f} | ETA={eta} | mem={gpu_stats()}"
        )

    def on_evaluate(self, args, state, control, metrics=None, **kw):
        if metrics:
            val_loss = metrics.get("eval_loss", "?")
            val_ppl  = math.exp(float(val_loss)) if isinstance(val_loss, (int,float)) else "?"
            log.info(
                f"  ── EVAL  step={state.global_step} | "
                f"eval_loss={val_loss:.4f} | eval_ppl={val_ppl:.2f}"
            )

    def on_save(self, args, state, control, **kw):
        log.info(f"  ── SAVE  checkpoint at step {state.global_step} → {args.output_dir}")


# ══════════════════════════════════════════════════════════════════════════════
# 9.  TRAINING PLAN SUMMARY
# ══════════════════════════════════════════════════════════════════════════════
def print_plan(train_ds, val_ds, training_args):
    eff_batch   = (
        CFG.per_device_train_batch
        * CFG.grad_accum_steps
        * max(1, torch.cuda.device_count())
    )
    steps_ep    = math.ceil(len(train_ds) / eff_batch)
    total_steps = steps_ep * CFG.num_epochs
    warmup_st   = math.ceil(total_steps * CFG.warmup_ratio)
    est_tokens  = len(train_ds) * CFG.max_seq_len   # upper bound

    log.info("")
    log.info("╔══════════════════════════════════════════════════════╗")
    log.info("║              JARVIS TRAINING PLAN                   ║")
    log.info("╠══════════════════════════════════════════════════════╣")
    log.info(f"║  Model          : {CFG.base_model:<34}║")
    log.info(f"║  Train samples  : {len(train_ds):>10,}                       ║")
    log.info(f"║  Val samples    : {len(val_ds):>10,}                       ║")
    log.info(f"║  Max seq len    : {CFG.max_seq_len:>10,} tokens                 ║")
    log.info(f"║  Est. tokens    : {est_tokens:>10,}                       ║")
    log.info(f"║  Eff. batch     : {eff_batch:>10,}                       ║")
    log.info(f"║  Steps/epoch    : {steps_ep:>10,}                       ║")
    log.info(f"║  Total steps    : {total_steps:>10,}                       ║")
    log.info(f"║  Warmup steps   : {warmup_st:>10,}                       ║")
    log.info(f"║  Peak LR        : {CFG.learning_rate:.2e}                       ║")
    log.info(f"║  NEFTune α      : {CFG.neftune_noise_alpha:<34}║")
    log.info(f"║  Attention      : {ATTN_IMPL:<34}║")
    log.info(f"║  Compile        : {str(CFG.torch_compile) + ' (' + CFG.compile_backend + ')':<34}║")
    log.info(f"║  Unsloth        : {str(HAS_UNSLOTH):<34}║")
    log.info("╚══════════════════════════════════════════════════════╝")
    log.info("")

# ══════════════════════════════════════════════════════════════════════════════
# 10.  MAIN
# ══════════════════════════════════════════════════════════════════════════════
def main():
    set_seed(CFG.seed)
    random.seed(CFG.seed)
    np.random.seed(CFG.seed)

    log.info("=" * 72)
    log.info("  JARVIS ULTIMATE — JMLR 2023–2026 FULL CORPUS TRAINING")
    log.info(f"  Run ID  : {CFG.run_name}")
    log.info(f"  Started : {datetime.now(timezone.utc).isoformat()}")
    log.info("=" * 72)

    verify_gpu()

    # ── 10.1  Data ───────────────────────────────────────────────────────────
    train_ds, val_ds = load_datasets()

    # ── 10.2  Model + tokenizer ──────────────────────────────────────────────
    model, tokenizer = load_model_and_tokenizer()

    # ── 10.3  Data collator ──────────────────────────────────────────────────
    # mlm=False → causal LM, auto-shifts labels left by 1 position.
    # pad_to_multiple_of=64 → aligns to MI300X HBM3 cache-line width.
    collator = DataCollatorForLanguageModeling(
        tokenizer         = tokenizer,
        mlm               = False,
        pad_to_multiple_of= 64,
    )

    # ── 10.4  TrainingArguments ───────────────────────────────────────────────
    CFG.output_dir.mkdir(parents=True, exist_ok=True)

    training_args = TrainingArguments(
        run_name             = CFG.run_name,
        output_dir           = str(CFG.output_dir),
#         overwrite_output_dir = False,               # respects resume

        # ── Schedule ────────────────────────────────────────────────────────
        num_train_epochs            = CFG.num_epochs,
        per_device_train_batch_size = CFG.per_device_train_batch,
        per_device_eval_batch_size  = CFG.per_device_eval_batch,
        gradient_accumulation_steps = CFG.grad_accum_steps,
        learning_rate               = CFG.learning_rate,
        weight_decay                = CFG.weight_decay,
        warmup_ratio                = CFG.warmup_ratio,
        lr_scheduler_type           = CFG.lr_scheduler,
        max_grad_norm               = CFG.max_grad_norm,

        # ── NEFTune ─────────────────────────────────────────────────────────
        # Adds uniform noise to embeddings during training.
        # Proven to improve generalisation (Jain et al. 2023, arXiv:2310.05914).
        neftune_noise_alpha         = CFG.neftune_noise_alpha,

        # ── Precision / Memory ──────────────────────────────────────────────
        bf16                        = CFG.bf16,
        gradient_checkpointing      = CFG.gradient_checkpointing,
        gradient_checkpointing_kwargs = {"use_reentrant": False},
        optim                       = CFG.optim,
        torch_compile               = False,         # compile applied manually above
        dataloader_num_workers      = CFG.dataloader_workers,
        dataloader_pin_memory       = CFG.dataloader_pin_memory,

        # ── Batching efficiency ──────────────────────────────────────────────
        # Batches samples of similar length → less padding → more real tokens/step
        group_by_length             = True,
        length_column_name          = "input_ids",

        # ── Eval / Save ──────────────────────────────────────────────────────
        eval_strategy               = "steps",
        eval_steps                  = CFG.eval_steps,
        save_strategy               = "steps",
        save_steps                  = CFG.save_steps,
        save_total_limit            = CFG.save_total_limit,
        load_best_model_at_end      = True,
        metric_for_best_model       = "eval_loss",
        greater_is_better           = False,

        # ── Logging ──────────────────────────────────────────────────────────
        logging_dir                 = str(CFG.log_dir / "tensorboard" / CFG.run_name),
        logging_steps               = CFG.logging_steps,
        report_to                   = ["tensorboard"],

        # ── Reproducibility ───────────────────────────────────────────────────
        seed                        = CFG.seed,
        data_seed                   = CFG.seed,
        remove_unused_columns       = False,
    )

    # ── 10.5  Resume ─────────────────────────────────────────────────────────
    last_ckpt = get_last_checkpoint(str(CFG.output_dir))
    if last_ckpt:
        log.info(f"Resuming from checkpoint: {last_ckpt}")
    else:
        log.info("No prior checkpoint found — starting fresh.")

    # ── 10.6  Print plan ─────────────────────────────────────────────────────
    print_plan(train_ds, val_ds, training_args)

    # ── 10.7  Trainer ────────────────────────────────────────────────────────
    trainer = Trainer(
        model            = model,
        args             = training_args,
        train_dataset    = train_ds,
        eval_dataset     = val_ds,
        data_collator    = collator,
        processing_class = tokenizer,
        callbacks        = [TelemetryCallback()],
    )

    # ── 10.8  Train ──────────────────────────────────────────────────────────
    free_memory()
    t0 = time.time()
    log.info("Training starts NOW …")

    train_result = trainer.train(resume_from_checkpoint=last_ckpt)

    elapsed_h = (time.time() - t0) / 3600
    log.info(f"Training finished in {elapsed_h:.2f} h")
    log.info(f"Final train loss : {train_result.training_loss:.4f}")
    log.info(f"Final perplexity : {math.exp(train_result.training_loss):.2f}")

    # ── 10.9  Save ───────────────────────────────────────────────────────────
    CFG.final_dir.mkdir(parents=True, exist_ok=True)
    log.info(f"Saving final model → {CFG.final_dir}")
    trainer.save_model(str(CFG.final_dir))
    tokenizer.save_pretrained(str(CFG.final_dir))

    # ── 10.10  Persist metrics ───────────────────────────────────────────────
    metrics = {
        **train_result.metrics,
        "run_name":           CFG.run_name,
        "base_model":         CFG.base_model,
        "train_samples":      len(train_ds),
        "val_samples":        len(val_ds),
        "max_seq_len":        CFG.max_seq_len,
        "neftune_alpha":      CFG.neftune_noise_alpha,
        "attn_impl":          ATTN_IMPL,
        "unsloth":            HAS_UNSLOTH,
        "torch_compile":      CFG.torch_compile,
        "train_loss":         round(train_result.training_loss, 6),
        "train_perplexity":   round(math.exp(train_result.training_loss), 4),
        "wall_clock_hours":   round(elapsed_h, 3),
        "completed_utc":      datetime.now(timezone.utc).isoformat(),
    }
    trainer.log_metrics("train", metrics)
    trainer.save_metrics("train", metrics)

    summary_path = CFG.final_dir / "training_summary.json"
    with open(summary_path, "w") as fh:
        json.dump(metrics, fh, indent=2, default=str)
    log.info(f"Training summary → {summary_path}")

    log.info("")
    log.info("╔══════════════════════════════════════════════════════╗")
    log.info("║                 JARVIS IS ONLINE                    ║")
    log.info(f"║  Loss      : {train_result.training_loss:<40.4f}║")
    log.info(f"║  PPL       : {math.exp(train_result.training_loss):<40.2f}║")
    log.info(f"║  Time      : {elapsed_h:<39.2f}h║")
    log.info(f"║  Model     : {str(CFG.final_dir):<40}║")
    log.info("╚══════════════════════════════════════════════════════╝")


# ══════════════════════════════════════════════════════════════════════════════
# 11.  ENTRY POINT
# ══════════════════════════════════════════════════════════════════════════════
if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.info("Interrupted by user — exiting cleanly.")
        free_memory()
        sys.exit(0)
    except Exception as exc:
        log.exception(f"Fatal error: {exc}")
        free_memory()
        sys.exit(1)