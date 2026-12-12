# Configuration Guide - Autonomous Orchestration Brain

This guide explains all configuration options for the Autonomous Orchestration Brain.

## Configuration Files

The system uses YAML configuration files:

- **`system_config.yaml`** - Main system configuration (auto-generated)
- **`low_end_device.yaml`** - Optimized for 2GB VRAM, 14GB RAM
- **`high_end_device.yaml`** - Optimized for 6GB+ VRAM, 32GB+ RAM

## Selecting a Configuration Profile

### Low-End Device Profile

**Recommended for:**
- Budget GPUs (GTX 1650, RTX 3050, etc.)
- Integrated graphics (Intel Iris Xe, AMD Radeon Vega)
- Systems with 2-4GB VRAM and 14-16GB RAM
- Laptops and budget desktops

**Characteristics:**
- Uses 3B and smaller models
- Aggressive memory management
- Single model in VRAM at a time
- Minimal parallel execution
- Optional features disabled

### High-End Device Profile

**Recommended for:**
- High-end GPUs (RTX 3080+, RTX 4070+, etc.)
- Workstation GPUs (RTX A4000+, etc.)
- Systems with 6GB+ VRAM and 32GB+ RAM
- Desktop workstations and servers

**Characteristics:**
- Uses 7B models for better quality
- Can load multiple models simultaneously
- Parallel execution enabled
- All features enabled
- Better performance and quality

## Configuration Sections

### 1. System Configuration

```yaml
system:
  name: "Autonomous Orchestration Brain"
  version: "1.0.0"
  device_profile: "low_end"  # or "high_end"
  description: "System description"
```

**Options:**
- `device_profile`: `low_end` or `high_end`

### 2. Hardware Constraints

```yaml
hardware:
  vram_limit_mb: 2000  # Maximum VRAM usage
  ram_limit_mb: 14000  # Total system RAM
  reserved_ram_mb: 2000  # RAM reserved for OS
  usable_ram_mb: 12000  # RAM available for brain
```

**Guidelines:**
- Set `vram_limit_mb` to 90-95% of your GPU's VRAM
- Set `ram_limit_mb` to your total system RAM
- Reserve 2-4GB for OS in `reserved_ram_mb`

### 3. Model Configuration

```yaml
models:
  storage_path: "my_jarvis_models"  # Where models are stored
  
  ramdisk:
    enabled: false  # Enable after setting up ramdisk
    path: "R:\\models"  # Ramdisk mount point
    size_mb: 4096  # Ramdisk size
    preload_models: true  # Copy models at startup
```

**Model Selection:**

Low-end models (2GB VRAM):
- Kernel: `qwen2.5:3b-instruct-q4_K_M`
- Coder: `qwen2.5-coder:3b-instruct-q4_K_M`
- Vision: `qwen2-vl:2b-instruct-q4_K_M`
- Thinker: `deepseek-r1:1.5b-qwen-distill-q4_K_M`
- Research: `qwen2.5:1.5b-instruct-q4_K_M`

High-end models (6GB+ VRAM):
- Kernel: `qwen2.5:7b-instruct-q4_K_M`
- Coder: `qwen2.5-coder:7b-instruct-q4_K_M`
- Vision: `qwen2-vl:7b-instruct-q4_K_M`
- Thinker: `deepseek-r1:7b-qwen-distill-q4_K_M`
- Research: `qwen2.5:3b-instruct-q4_K_M`

**Ramdisk Setup:**

Windows:
```powershell
powershell -ExecutionPolicy Bypass -File deployment/setup_ramdisk_windows.ps1
```

Linux:
```bash
sudo bash deployment/setup_ramdisk_linux.sh
```

After setup, update config:
```yaml
ramdisk:
  enabled: true
  path: "R:\\models"  # Windows
  # OR
  path: "/mnt/ramdisk/models"  # Linux
```

### 4. Memory Configuration

```yaml
memory:
  redis:
    enabled: false  # Optional for low-end
    url: "redis://localhost:6379"
  
  chromadb:
    enabled: true  # Required
    path: "data/chroma_db"
  
  sqlite:
    enabled: true  # Required
    path: "data/state/workflow_state.db"
  
  neo4j:
    enabled: false  # Optional, disable for low-end
```

**Memory Systems:**

1. **Redis** (Optional)
   - Short-term memory cache
   - Disable on low-end devices to save RAM
   - System will use SQLite instead

2. **ChromaDB** (Required)
   - Vector database for semantic search
   - Stores skill embeddings and workflow history
   - Lightweight, CPU-only

3. **SQLite** (Required)
   - Workflow state persistence
   - Checkpoint storage
   - Always enabled

4. **Neo4j** (Optional)
   - Knowledge graph for complex relationships
   - Disable on low-end devices
   - Can use Redis/SQLite instead

### 5. Hierarchical Task Network (HTN)

```yaml
htn:
  max_epochs: 5  # Maximum number of epochs
  steps_per_epoch: 40  # Steps per epoch
  enable_dynamic_epochs: true  # Create more if needed
```

**Guidelines:**
- Low-end: 5 epochs max (200 steps)
- High-end: 10 epochs max (400 steps)
- Each epoch handled by a Manager Agent

### 6. Agent Factory

```yaml
agents:
  enable_jit_instantiation: true  # Just-in-time agent creation
  max_active_agents: 3  # Maximum concurrent agents
  agent_timeout_seconds: 600  # Agent timeout
  auto_destroy_after_completion: true  # Cleanup agents
```

**Guidelines:**
- Low-end: 3 max active agents
- High-end: 10 max active agents
- Always enable JIT instantiation
- Always enable auto-destroy

### 7. Execution Configuration

```yaml
execution:
  max_parallel_agents: 1  # Concurrent model loading
  max_parallel_tasks: 1  # Concurrent task execution
  command_timeout_seconds: 300  # Command timeout
```

**Parallelization:**
- Low-end: 1 parallel agent (only 1 model in VRAM)
- High-end: 2-4 parallel agents (multiple models)

### 8. Docker Sandbox

```yaml
sandbox:
  enabled: true  # Always enable for safety
  base_image: "python:3.11-slim"
  timeout_seconds: 300
  max_memory_mb: 512  # Sandbox memory limit
  max_concurrent_containers: 2
```

**Safety:**
- Always keep `enabled: true`
- Never execute unverified code on host
- Adjust memory limits based on available RAM

### 9. Verification and QA

```yaml
verification:
  enable_step_verification: true  # Always verify steps
  enable_qa_swarm: false  # Disable on low-end
  enable_devils_advocate: false  # Disable on low-end
  max_verification_attempts: 3
```

**Quality vs Performance:**
- Low-end: Basic verification only
- High-end: Full QA swarm with adversarial testing

### 10. Error Recovery

```yaml
error_recovery:
  enable_auto_recovery: true  # Always enable
  max_fix_attempts: 10  # Maximum fix attempts
  enable_execution_traceback_loop: true
  enable_state_rollback: true
  enable_timeline_branching: false  # Disable on low-end
```

**Timeline Branching:**
- Explores multiple fix strategies in parallel
- Disable on low-end to save memory
- Enable on high-end for faster recovery

### 11. Performance Optimization

```yaml
performance:
  enable_aggressive_gc: true  # Aggressive garbage collection
  gc_interval_seconds: 60  # GC frequency
  enable_memory_monitoring: true
  memory_warning_threshold_mb: 10000
  memory_critical_threshold_mb: 11000
```

**Memory Thresholds:**
- Warning: 80-85% of usable RAM
- Critical: 90-95% of usable RAM
- System will take action at critical threshold

### 12. Logging

```yaml
logging:
  level: "INFO"  # DEBUG, INFO, WARNING, ERROR, CRITICAL
  path: "logs"
  max_file_size_mb: 50
  backup_count: 3
```

**Log Levels:**
- `DEBUG`: Verbose, for development
- `INFO`: Normal operation (recommended)
- `WARNING`: Only warnings and errors
- `ERROR`: Only errors
- `CRITICAL`: Only critical errors

### 13. Agentic Tools (883+ Skills)

```yaml
agentic_tools:
  enabled: true
  skills_path: "data/skills"
  enable_skill_discovery: true
  enable_skill_caching: true
  max_cached_skills: 50  # Cache size
```

**Skill System:**
- 883+ battle-tested skills across 8 categories
- Semantic search for skill discovery
- Caching for performance
- Adjust cache size based on available RAM

## Environment Variables

You can override config values with environment variables:

```bash
# Override device profile
export BRAIN_DEVICE_PROFILE=high_end

# Override VRAM limit
export BRAIN_VRAM_LIMIT_MB=4000

# Override ramdisk path
export BRAIN_RAMDISK_PATH=/mnt/ramdisk/models

# Override log level
export BRAIN_LOG_LEVEL=DEBUG
```

## Configuration Validation

Validate your configuration:

```bash
python deployment/verify_installation.py
```

This will check:
- Hardware compatibility
- Model availability
- Database connectivity
- Configuration correctness

## Performance Tuning

### For Maximum Speed (Low-End)

```yaml
# Disable optional features
verification:
  enable_qa_swarm: false
  enable_devils_advocate: false

error_recovery:
  enable_timeline_branching: false

memory:
  redis:
    enabled: false
  neo4j:
    enabled: false

# Enable aggressive optimization
performance:
  enable_aggressive_gc: true
  gc_interval_seconds: 30

models:
  ramdisk:
    enabled: true  # CRITICAL for speed
```

### For Maximum Quality (High-End)

```yaml
# Enable all features
verification:
  enable_qa_swarm: true
  enable_devils_advocate: true

error_recovery:
  enable_timeline_branching: true
  max_fix_attempts: 20

memory:
  redis:
    enabled: true
  neo4j:
    enabled: true

# Use larger models
models:
  kernel:
    name: "qwen2.5:7b-instruct-q4_K_M"
  coder:
    name: "qwen2.5-coder:7b-instruct-q4_K_M"
```

## Troubleshooting

### Out of Memory Errors

1. Reduce `vram_limit_mb` and `usable_ram_mb`
2. Enable aggressive GC: `enable_aggressive_gc: true`
3. Reduce `max_active_agents`
4. Disable optional features (QA swarm, Neo4j, Redis)

### Slow Model Swapping

1. Setup ramdisk: `deployment/setup_ramdisk_*.ps1/sh`
2. Enable ramdisk in config
3. Reduce model sizes (use 3B instead of 7B)

### Sandbox Failures

1. Check Docker is running: `docker ps`
2. Increase sandbox timeout: `timeout_seconds: 600`
3. Increase sandbox memory: `max_memory_mb: 1024`

### Database Connection Errors

1. Check Redis: `redis-cli ping`
2. Check Neo4j: `neo4j status`
3. Disable optional databases if not needed

## Best Practices

1. **Start with recommended profile** for your hardware
2. **Enable ramdisk** for optimal performance
3. **Monitor resource usage** during first runs
4. **Adjust thresholds** based on actual usage
5. **Keep logs** for troubleshooting
6. **Backup configuration** before major changes
7. **Test changes** with simple workflows first

## Configuration Templates

### Minimal (Absolute Minimum Hardware)

For 1GB VRAM, 8GB RAM systems:

```yaml
hardware:
  vram_limit_mb: 1000
  usable_ram_mb: 6000

models:
  kernel:
    name: "qwen2.5:1.5b-instruct-q4_K_M"
  coder:
    name: "qwen2.5:1.5b-instruct-q4_K_M"

execution:
  max_parallel_agents: 1
  max_parallel_tasks: 1

verification:
  enable_qa_swarm: false

memory:
  redis:
    enabled: false
  neo4j:
    enabled: false
```

### Balanced (Recommended Starting Point)

For 4GB VRAM, 16GB RAM systems:

```yaml
hardware:
  vram_limit_mb: 3500
  usable_ram_mb: 14000

models:
  kernel:
    name: "qwen2.5:3b-instruct-q4_K_M"
  coder:
    name: "qwen2.5-coder:3b-instruct-q4_K_M"

execution:
  max_parallel_agents: 1
  max_parallel_tasks: 2

verification:
  enable_qa_swarm: false

memory:
  redis:
    enabled: true
  neo4j:
    enabled: false
```

### Maximum (Best Quality and Performance)

For 12GB+ VRAM, 64GB+ RAM systems:

```yaml
hardware:
  vram_limit_mb: 10000
  usable_ram_mb: 56000

models:
  kernel:
    name: "qwen2.5:14b-instruct-q4_K_M"
  coder:
    name: "qwen2.5-coder:14b-instruct-q4_K_M"

execution:
  max_parallel_agents: 4
  max_parallel_tasks: 8

verification:
  enable_qa_swarm: true
  enable_devils_advocate: true

memory:
  redis:
    enabled: true
  neo4j:
    enabled: true

error_recovery:
  enable_timeline_branching: true
  max_fix_attempts: 30
```

## Support

For configuration help:
- Check logs: `logs/brain.log`
- Run diagnostics: `python deployment/verify_installation.py`
- Review documentation: `docs/deployment/DEPLOYMENT_GUIDE.md`
- Check troubleshooting: `docs/deployment/TROUBLESHOOTING.md`
