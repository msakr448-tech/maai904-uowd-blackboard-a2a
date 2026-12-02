# Install Ollama for Windows first: https://ollama.com/download
$ErrorActionPreference = "Stop"
ollama pull qwen2.5:3b-instruct
if ($LASTEXITCODE -ne 0) { throw "Model download failed" }
ollama pull qwen2.5:7b-instruct
if ($LASTEXITCODE -ne 0) { throw "Model download failed" }
ollama list
Write-Host "Models available. Set LLM_ENABLED=true before starting SmartAssist."
