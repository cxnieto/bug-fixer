#!/usr/bin/env bash
# Installs Ollama and leaves a model ready with room for 8,192 tokens.
set -euo pipefail
curl -fsSL https://ollama.com/install.sh | sh
ollama list > /dev/null 2>&1 || OLLAMA_CONTEXT_LENGTH=8192 nohup ollama serve > /dev/null 2>&1 &
timeout 60 sh -c "until ollama list 2> /dev/null; do sleep 1; done"
ollama pull "$1" 2> /dev/null
printf 'FROM %s\nPARAMETER num_ctx 8192\n' "$1" | ollama create "$1" -f /dev/stdin 2> /dev/null
