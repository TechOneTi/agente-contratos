# Agente de Análise de Contratos

Aplicação local que carrega os contratos do Oracle Fusion (Enterprise Contracts), baixa os documentos, extrai o texto e
usa IA (Claude) para identificar índice de reajuste, confidencialidade, LGPD e fim de vigência.

- Leitura de PDF, imagem, e-mail, Office, texto e ZIP, com OCR local (Tesseract)
- Citação do documento e da página em cada resposta, conferida no texto original
- Dashboard, lista com filtros e exportação (CSV/Excel), detalhe do contrato e revisão humana
- Chat sobre um contrato ou sobre a carteira

## Tecnologias

- **Backend:** Python 3.11+, FastAPI, SQLAlchemy, SQLite, PyMuPDF
- **Frontend:** React 19, TypeScript, Vite, Tailwind CSS
- **IA:** Claude, pela API da Anthropic ou pelo Claude Code

## Estrutura

```
backend/app/          API, jobs, leitura de documentos e análise com IA
backend/mock_oracle/  Oracle simulado, com dados fictícios
backend/tests/        testes automatizados
frontend/src/         interface web
scripts/              instalação, execução e conferência do ambiente
```

## Instalação

Pré-requisitos: Python 3.11+, Node 20.19+ e Tesseract. O LibreOffice é opcional (formatos antigos do Office).

```bash
sudo apt install tesseract-ocr tesseract-ocr-por tesseract-ocr-eng tesseract-ocr-osd
npm run setup
bash scripts/verificar_ambiente.sh
```

O `npm run setup` cria o `.env` a partir do `.env.example`. Preencha `ORACLE_BASE_URL`, `ORACLE_USER` e
`ORACLE_PASSWORD`. O `.env` não é versionado.

## Execução

```bash
npm run dev        # usa o Oracle e a IA configurados no .env
npm run dev:mock   # Oracle e IA simulados, sem credenciais
```

Acesse http://localhost:5173.

## Configuração

Todas as opções estão descritas no `.env.example`. As principais:

| Variável | Descrição |
|---|---|
| `AI_MODE` | `api` (chave da Anthropic), `cli` (Claude Code, com login em Configurações) ou `mock` (simulada) |
| `ANTHROPIC_API_KEY` | chave usada no modo `api` |
| `ORACLE_MOCK` | `true` usa o Oracle simulado |
| `DATA_DIR` | pasta do banco e dos documentos baixados |
| `OCR_ATIVO` | liga ou desliga o OCR |
| `AUTO_CONFIRMAR_INDICE`, `AUTO_CONFIRMAR_CONFIDENCIALIDADE`, `AUTO_CONFIRMAR_LGPD`, `AUTO_CONFIRMAR_VIGENCIA` | dispensam a revisão humana do campo confirmado pela IA (padrão `false`) |

Nos modos `api` e `cli`, o texto dos contratos analisados é enviado à Anthropic. O OCR roda na própria máquina.

## Testes

```bash
npm test
npm run build
```

## Manutenção

Execute dentro de `backend/`, com a aplicação parada:

```bash
.venv/bin/python -m app.reextrair --db data/contratos.db --simular   # relê os documentos já baixados
.venv/bin/python -m app.apagar_dados --tudo                          # mostra o que seria apagado
```

`--simular` não grava nada; sem ele, a releitura faz backup do banco antes de gravar. `apagar_dados` só apaga com
`--confirmar`.
