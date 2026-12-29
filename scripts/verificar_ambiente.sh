#!/usr/bin/env bash

set -uo pipefail

RAIZ="$(cd "$(dirname "$0")/.." && pwd)"
VENV_PYTHON="${VENV_PYTHON:-$RAIZ/backend/.venv/bin/python}"
REQUIREMENTS_TXT="${REQUIREMENTS_TXT:-$RAIZ/backend/requirements.txt}"
TESSERACT_BIN="${TESSERACT_BIN:-tesseract}"
CLAUDE_BIN="${CLAUDE_BIN:-claude}"
SOFFICE_BIN="${SOFFICE_BIN:-soffice}"

FALTAS=0
AVISOS=0

ok() { printf '%-6s %s\n' OK "$1"; }
falta() { printf '%-6s %s\n' FALTA "$1"; FALTAS=$((FALTAS + 1)); }
aviso() { printf '%-6s %s\n' AVISO "$1"; AVISOS=$((AVISOS + 1)); }
instrucao() { printf '       → %s\n' "$1"; }

versao_py="$(timeout 15 "$VENV_PYTHON" -I -c 'import sys; print("%d.%d.%d" % sys.version_info[:3]); sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null)"
rc_py=$?
PY_OK=0
if [ "$rc_py" -eq 0 ]; then
  ok "Python do venv: $versao_py"
  PY_OK=1
elif [ "$rc_py" -eq 1 ] && [ -n "$versao_py" ]; then
  falta "Python do venv: $versao_py (precisa de 3.11 ou mais)"
  instrucao "crie o ambiente: npm run setup (veja o README)"
else
  falta "Python do venv: não encontrado ou não executa ($VENV_PYTHON)"
  instrucao "crie o ambiente: npm run setup (veja o README)"
fi

if [ "$PY_OK" -eq 1 ]; then
  saida_deps="$(timeout 15 "$VENV_PYTHON" -I "$RAIZ/scripts/conferir_dependencias.py" "$REQUIREMENTS_TXT" 2>&1)"
  rc_deps=$?
  if [ -n "$saida_deps" ]; then
    printf '%s\n' "$saida_deps"
  fi
  faltas_deps="$(printf '%s\n' "$saida_deps" | grep -c '^FALTA')"
  avisos_deps="$(printf '%s\n' "$saida_deps" | grep -c '^AVISO')"
  FALTAS=$((FALTAS + faltas_deps))
  AVISOS=$((AVISOS + avisos_deps))
  if [ "$rc_deps" -ne 0 ] && [ "$faltas_deps" -eq 0 ]; then
    falta "Dependências do backend: o conferidor falhou (código $rc_deps)"
    instrucao "rode: npm run setup"
  fi
else
  falta "Dependências do backend: não conferidas (sem o Python do venv)"
fi

TESS_OK=0
caminho_tess="$(command -v "$TESSERACT_BIN" 2>/dev/null)"
if [ -z "$caminho_tess" ]; then
  falta "Tesseract: não encontrado (TESSERACT_BIN=$TESSERACT_BIN)"
  instrucao "instale: sudo apt install tesseract-ocr tesseract-ocr-por"
else
  ver_saida="$(timeout 15 "$caminho_tess" --version 2>&1)"
  rc_ver=$?
  primeira="$(printf '%s\n' "$ver_saida" | head -n 1)"
  if [ "$rc_ver" -ne 0 ] || [ -z "$ver_saida" ]; then
    falta "Tesseract: não respondeu ao --version ($caminho_tess)"
    instrucao "instale: sudo apt install tesseract-ocr tesseract-ocr-por"
  else
    shopt -s nocasematch
    versao=""
    if [[ "$primeira" =~ tesseract[[:space:]]+v?([0-9][0-9.]*) ]]; then
      versao="${BASH_REMATCH[1]}"
    fi
    shopt -u nocasematch
    if [ -z "$versao" ]; then
      falta "Tesseract: versão não reconhecida ($caminho_tess)"
      instrucao "instale: sudo apt install tesseract-ocr tesseract-ocr-por"
    elif [ "${versao%%.*}" -lt 4 ]; then
      falta "Tesseract: versão $versao é antiga (precisa de 4 ou mais) ($caminho_tess)"
      instrucao "instale: sudo apt install tesseract-ocr tesseract-ocr-por"
    else
      ok "Tesseract: $versao ($caminho_tess)"
      TESS_OK=1
    fi
  fi
fi

if [ "$TESS_OK" -eq 1 ]; then
  idiomas="$(timeout 15 "$caminho_tess" --list-langs 2>&1)"
  rc_lang=$?
  if [ "$rc_lang" -ne 0 ]; then
    idiomas=""
  fi
  if printf '%s\n' "$idiomas" | grep -Fxq por; then
    ok "Idioma do OCR por: instalado"
  else
    falta "Idioma do OCR por: não instalado"
    instrucao "instale: sudo apt install tesseract-ocr tesseract-ocr-por"
  fi
  if printf '%s\n' "$idiomas" | grep -Fxq eng; then
    ok "Idioma do OCR eng: instalado"
  else
    falta "Idioma do OCR eng: não instalado"
    instrucao "instale: sudo apt install tesseract-ocr-eng"
  fi
  if printf '%s\n' "$idiomas" | grep -Fxq osd; then
    ok "Idioma do OCR osd: instalado"
  else
    aviso "Idioma do OCR osd: não instalado"
    instrucao "opcional (páginas giradas): sudo apt install tesseract-ocr-osd"
  fi
else
  falta "Idioma do OCR por: não conferido (sem o Tesseract)"
  falta "Idioma do OCR eng: não conferido (sem o Tesseract)"
fi

ver_claude="$(timeout 15 "$CLAUDE_BIN" --version 2>/dev/null)"
rc_claude=$?
if [ "$rc_claude" -eq 0 ]; then
  ok "Claude Code: $(printf '%s\n' "$ver_claude" | head -n 1)"
else
  aviso "Claude Code: não encontrado (CLAUDE_BIN=$CLAUDE_BIN)"
  instrucao "necessário só para AI_MODE=cli (veja o README)"
fi

caminho_so="$(command -v "$SOFFICE_BIN" 2>/dev/null)"
if [ -n "$caminho_so" ]; then
  ok "LibreOffice: $caminho_so"
else
  aviso "LibreOffice: soffice não encontrado (SOFFICE_BIN=$SOFFICE_BIN)"
  instrucao "opcional, para .doc/.xls/.ppt antigos: sudo apt install libreoffice"
fi

if [ "$FALTAS" -gt 0 ]; then
  echo "Resultado: $FALTAS item(ns) obrigatório(s) faltando. Instale o indicado acima e rode de novo."
  exit 1
fi
if [ "$AVISOS" -gt 0 ]; then
  echo "Resultado: ambiente pronto ($AVISOS aviso(s))."
else
  echo "Resultado: ambiente pronto."
fi
exit 0
