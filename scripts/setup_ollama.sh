#!/usr/bin/env bash
set -e
ollama pull qwen2.5:3b-instruct
ollama pull qwen2.5:7b-instruct
ollama list
