# Motor de pesquisa e engenharia de datasets multimodais

Três estágios desacoplados; o Manifesto Parquet é a única interface entre eles.

## Estrutura

```
src/motor_dataset/
  models.py            Candidate e modalidades
  manifest.py          contrato Parquet, validação, leitura e escrita
  cli.py               calc | budget | research | inspect
  calculator/
    expression.py      expressões com unidades (tool-use)
    budget.py          requisições, banda, tempo, custo, eficiência, aprovação
  research/            Estágio 1
    sources.py         SearXNG e índice JSONL
    robots.py          RFC 9309
    compliance.py      robots.txt e reserva de TDM
    http.py            cliente sem redirecionamento automático, guarda SSRF
    scoring.py         pontuação preliminar
    orchestrator.py    fluxo completo
  state.py             estado retomável por run_id (SQLite)
  task.py              perfil declarativo de tarefa
tests/
```

Também em `research/`: `video.py` (metadados de vídeo via yt-dlp, extra `video`).

Planejado, ainda não criado: `download/` (Estágio 2) e `compile/` (Estágio 3),
com dependências pesadas em extras opcionais.

## Uso

```bash
uv venv && uv pip install -e '.[dev]'
.venv/bin/python -m pytest

.venv/bin/motor-dataset calc "500 * GB / (100 * Mbps)" --to h
.venv/bin/motor-dataset budget --target-useful-items 1000 --sample-bytes 180000 220000 205000
.venv/bin/motor-dataset research --query "gato" --modality image \
    --searxng http://localhost:8080 --target-useful-items 100 \
    --max-transfer-gb 2 --out output/manifesto.parquet
.venv/bin/motor-dataset inspect output/manifesto.parquet
```

O índice JSONL (`--candidates`) aceita um objeto por linha com os campos de
`Candidate`; `url` e `modality` são obrigatórios.

Para um agente com LLM, `calculator.expression` expõe `TOOL_SPEC` (esquema JSON
da ferramenta) e `run_tool(argumentos)`.

## Perfil de tarefa e retomada

```bash
uv pip install -e '.[task]'    # só para YAML; JSON funciona sem extras
motor-dataset research --task config/task.example.yaml --candidates indice.jsonl --out output/m.parquet
motor-dataset research --task config/task.example.yaml --candidates indice.jsonl --out output/m.parquet \
    --resume <run-id>
```

Opções da linha de comando prevalecem sobre o perfil. O `run_id` é impresso no
início. Cada verificação é gravada em `.motor-estado.sqlite` (`--state-db`) assim
que termina, e vale por 24 h. Falhas transitórias não são gravadas. A retomada é
recusada se mudarem o perfil, os agentes de TDM ou o acesso à rede privada.
Opções passadas só na CLI não entram nessa impressão digital: repita-as.
A descoberta é refeita, e `robots.txt` e `tdmrep.json` são relidos para URLs
ainda não verificadas.

## Diversidade e auditoria

- `--max-per-domain`: teto de aprovados por host da URL final; subdomínios contam
  separadamente (`limite_por_dominio`).
- `--random-audit-fraction` com `--audit-seed`: parte das aprovações vem de fora
  do topo (abaixo do último aprovado só por ordem), em ordem SHA-256 estável (`selection_stratum = audit`). Tetos, domínio
  e meta continuam valendo, então a meta pode deixar de ser atingida.
- `--confusing-case`: termo parecido que não serve; cada ocorrência desconta 0,25
  do score e é registrada em `confusing_matches`.
- Antes do `HEAD`, as verificações se alternam entre hosts.

## Vídeo por metadados

```bash
uv pip install -e '.[video]'
motor-dataset research --query "faixa de pedestre" --modality video \
    --video-url https://exemplo.org/pagina-do-video --video-kbps 2500 --out output/v.parquet
```

Usa o yt-dlp sem baixar vídeo. Propõe intervalos pelas legendas VTT que casam
com a consulta, ou janelas espaçadas. **As requisições internas do yt-dlp não
passam pela guarda SSRF, por robots/TDM nem pelo controle de ritmo**; só a URL
da página é verificada antes. Em ambiente hostil, use um proxy de saída.
`--video-search` exige `--allow-unchecked-video-search`, registrado no manifesto
como `unchecked_video_search`.

## Fluxo do Estágio 1

1. Descoberta nos provedores e deduplicação por URL canônica.
2. Filtros de metadados (licença, score, resolução, duração), sem rede.
3. Conformidade por URL, a cada salto de redirecionamento; apenas `HEAD` no candidato.
   O intervalo por host é o maior entre `--min-delay-s` e o `Crawl-delay`;
   `--max-requests-per-s` limita a taxa somada de todos os hosts. Em `429` (ou `503` com
   `Retry-After`), espera de até 30 s e uma nova tentativa; senão o host não é
   mais requisitado e seus candidatos são recusados como `host_limitado`.
4. Tamanho: `Content-Length`, valor declarado, bitrate suposto (vídeo) ou
   imputação pela amostra da modalidade. Sem base, o candidato é recusado.
5. Ordenação por score e depois menor tamanho; aprovação gulosa até a meta de
   itens úteis, respeitando os tetos.

## Contrato do Manifesto (schema 1.1)

Uma linha por candidato avaliado. O Estágio 2 consome só `status = approved`
(`manifest.approved_rows`).

| Coluna | Tipo | Observação |
|---|---|---|
| `record_id` | string, obrigatório | SHA-256 de modalidade e URL canônica |
| `url`, `final_url` | string | `final_url` é o destino verificado |
| `modality` | string, obrigatório | `text`, `image`, `video` |
| `status` | string, obrigatório | `approved`, `rejected` |
| `rejection_reasons` | list&lt;string&gt;, obrigatório | vazio se aprovado |
| `title`, `source_provider`, `query`, `mime_type` | string | `source_provider` obrigatório |
| `size_bytes` | int64 | |
| `size_source` | string, obrigatório | `head`, `declared`, `bitrate`, `imputed`, `unknown` |
| `width`, `height` | int64 | |
| `duration_s` | float64 | |
| `license` | string | normalizada; declarada pela fonte, não verificada |
| `robots_allowed`, `tdm_reserved` | bool | nulo = não verificado |
| `compliance_checked_at` | timestamp UTC | |
| `score_relevance`, `score_license`, `score_metadata`, `score_preliminary` | float64, obrigatório | 0 a 1 |
| `expected_requests`, `expected_transfer_bytes`, `expected_storage_bytes` | float64 | preenchidos nos aprovados |
| `discovered_at` | timestamp UTC, obrigatório | |
| `segments` | list&lt;struct start_s, end_s, source&gt; | intervalos propostos (1.1) |
| `caption_languages` | list&lt;string&gt; | (1.1) |
| `confusing_matches` | list&lt;string&gt; | (1.1) |
| `selection_stratum` | string | `top` ou `audit` nos aprovados (1.1) |

Metadados do arquivo (chave `motor_dataset`, JSON): `schema_version`, `run_id`,
`created_at`, consultas, premissas, tetos, amostras de tamanho, orçamento
agregado, meta e contagens. Mudança incompatível incrementa a versão principal.

Uma linha aprovada exige `robots_allowed = true`, `tdm_reserved = false`,
`final_url` e custos esperados; a escrita falha caso contrário.

## Modelo de orçamento

Com taxa de falha `p` e `r` novas tentativas:

- tentativas esperadas: `1 + p + ... + p^r`; sucesso: `1 - p^(r+1)`;
- transferência: `tamanho × (sucesso + (tentativas − sucesso) × fração perdida)`;
- itens úteis: `sucesso × (1 − taxa de duplicatas) × taxa de aceitação`;
- tempo: o maior entre (banda + latência ÷ concorrência) e o limite de requisições por segundo;
- limite superior: média amostral + 1,96 erros padrão nos tamanhos imputados.
  Os tetos são comparados com ele.

## Limites conhecidos

- A descoberta é determinística: não há laço com LLM nem expansão de consultas.
- Taxas de falha, duplicatas e aceitação, banda e preços são premissas do
  usuário. A banda não é medida; a latência vem da mediana dos `HEAD`.
- "Eficiência" é rendimento esperado de itens por recurso, não ganho de modelo.
- As requisições do próprio Estágio 1 não entram no orçamento de download.
- Termos de uso e metatags TDM em HTML não são verificados no Estágio 1.
- A guarda SSRF não protege contra DNS rebinding.
- Alguns sites aplicam desafio anti-bot ao `HEAD`; o candidato é recusado como
  `desafio_anti_bot`, sem tentativa de contorno.
- A aprovação gulosa não é um ótimo global.
- Vídeos descobertos via SearXNG costumam não ter tamanho: use `--video-kbps`.
