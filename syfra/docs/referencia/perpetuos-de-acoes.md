# Perpétuos de ações e TradFi no Syfra

[Documentação](../README.md#referência) · Referência

[Campanha mista](#cripto-e-ações-na-mesma-carteira-paper-bybit) · [Rotas](#rotas-e-limites) · [Exemplos](#ativação-e-exemplos) · [Cobertura](#cobertura-e-resultado-exploratório) · [Validação](#validação-e-reversão)

No `/pesquisa`, escolha **Todos os perpétuos TradFi**, **BingX USDT-M**, **Todos os elegíveis da fonte** e **Paper BingX**. Para limitar a pesquisa, selecione ações individuais, ETFs, commodities, índices ou câmbio. A escolha de uma carteira Paper continua independente da origem do sinal.

A seleção fica em `stockUniverse`. Os valores de `symbolUniverse` são `stock_perpetuals` para ações individuais e `tradfi_perpetuals` para o conjunto ou as demais categorias. A fonte determina `venue`, por exemplo `bingx_linear`. A classe, os símbolos resolvidos, a carteira, o destino e as revisões entram no recibo. Perfis antigos mantêm seu universo. Os [recibos sanitizados](../validacao/evidencias/alg-stock-perpetuals.json) incluem o recorte `bingxTradfi`. A validação é offline e não autoriza ordens.

## Cripto e ações na mesma carteira Paper Bybit

1. No `/pesquisa`, selecione Paper e a carteira com capital inicial de 2.000 USDT. Confira também o saldo disponível e as reservas. A prévia não cria nem reinicializa a carteira.
2. Em **Exemplo de pesquisa**, escolha **Sweep V6-A · Cripto + ações · Paper Bybit · 2.000 USDT** e clique em **Usar exemplo**. O [texto completo](../exemplos/paper-bybit-v6a-cripto-acoes-2000-usdt.txt) também pode ser colado diretamente. Para personalizar, escolha **Cripto + ações individuais** e **Todos os elegíveis da fonte** ou uma lista como `BTCUSDT, NVDAUSDT`. A lista precisa conter pelo menos um elegível de cada classe.
3. Confira na prévia os totais por classe, os motivos de exclusão, o histórico regular e o destino. A confirmação do operador é necessária para iniciar. Um worker sem a capacidade `stockUniverse.sources.bybit.mixedPaper` exige a versão atualizada e uma nova prévia.

Cada backtest parte de 2.000 USDT, reinveste o patrimônio disponível a 1× e testa T8 e T16 em LAST de 15 minutos. O exemplo pede dois núcleos, 180 dias fora da amostra, PF líquido > 1,20, drawdown < 10% e pelo menos 20 operações fechadas. A remoção do melhor trade exige PF > 1,10. As remoções dos dois e três melhores são informativas e partem do mesmo livro original.

O Monitor compartilha um ranking, uma carteira Paper a 10× e dez vagas entre as classes. A parcela inicial de 200 USDT varia com o patrimônio, as reservas, as taxas e o arredondamento do lote. O exemplo usa entrada e saída a mercado, spread máximo de 15 bps e entrada válida por 120 segundos. A combinação está disponível para Bybit → Paper Bybit. O Paper nativo da BingX continua a 1×.

O perfil usa `symbolUniverse=crypto_and_stock_perpetuals` e `stockUniverse.marketClass=mixed`. A QuantInsight Lite classifica cripto e ações separadamente sobre as mesmas páginas V5. O Factory fixa as duas revisões em uma campanha. Os livros de dados e os relógios de negociação permanecem separados. A renovação automática conserva a primeira observação regular da mesma listagem, sem presumir continuidade desde o lançamento. Uma mudança de identidade exige nova validação. Para um cadastro manual anterior sem páginas V5, renove a captura com as mesmas evidências revisadas conforme **Ativação e exemplos**.

### Evidência e reprodução da campanha conjunta

A referência `b93bfb69cccec77efdfd5c004081b26639d8e3f4` selecionava só ações em “Cripto + perpétuos de ações” e pedia esclarecimento na ordem inversa. A correção exige intenção conjunta. O recorte Bybit de 18/12/2026 da Lite, `tests/fixtures/structure_flow/bybit_linear_20261218.json.gz` (SHA-256 `cd13e6d46c9b24ee0163a10bc01736544d4411481ae6115f63ccbe23200a0d61`), trouxe 950 listagens. O Factory compilou 508 cripto e 254 ações individuais. As 254 carecem de evidência de negociação regular para a janela inteira de 180 dias nessa captura. A prévia avisa e o Factory registra cobertura insuficiente por contrato, mantendo os demais no estudo. A seleção não mede aprovação, desempenho ou liquidez.

Com o ambiente da próxima seção, reproduza os testes locais. O interpretador é simulado. O controlador, o compilador, o Factory e o Monitor usam estado temporário. O texto do exemplo tem SHA-256 `74a515b8e585903853661fea4bc0ee1cd0eb6a6d12045331bfb0dac8f012ae0e`.

```bash
"$motor" -B -m unittest -v research.tests.test_stock_mixed.Mixed
python3 -B -m unittest -v research.tests.test_stock_worker
npm run validate -- plan --base HEAD
npm run validate -- run --base b93bfb69cccec77efdfd5c004081b26639d8e3f4
npm run validate:matrix -- --exclude distribution
```

Em séries sintéticas de 180 dias para XRPUSDT e NVDAUSDT, cada variante fechou 60 operações e executou as três provas WhatIf. No ensaio curto, as margens simuladas foram 196,460698 e 197,8653 USDT, respectivamente. T8 e T16 compartilharam o recibo de entrada por símbolo. A reabertura do diário preservou os preenchimentos e o teste de lotação recusou a 11ª vaga em ambas as classes. Esses testes verificam o método. A avaliação econômica depende de dados reais suficientes.

Após a integração, acompanhe a revisão e a idade do catálogo, a cobertura por contrato, as vagas reservadas e possíveis repetições de recibos na retomada. Para voltar à seleção anterior, mantenha a gestão e a versão compatível com os lotes abertos, reconcilie as pendências e use um perfil de classe única em uma nova prévia. Preserve os diários, as revisões e as proteções.

## Rotas e limites

| Sinal → preços de execução | Dados | Backtest na origem | Paper | Live simulado | Homologação operacional |
|---|---|---|---|---|---|
| Bybit → Bybit | LAST, MARK e funding nativos, contrato unitário, 15 min | Factory, Sweep V6-A e composição EMA + RSI exercitados | Monitor, carteira e preenchimentos simulados | IOC, parcial e reconciliação local | Pendente por conta e proteção |
| Bybit → BingX | Fonte Bybit preservada mesmo sem destino. Amostra BingX curta | Mesma mineração Bybit, sem usar resultado Bybit como resultado BingX | Recibo do Monitor → replay separado com livro BingX sintético | IOC, expiração, reduções, funding e retomada simulados | Faltam equivalência comprovada, histórico de profundidade e habilitação por conta |
| BingX → BingX | Contratos USDT-M, agenda, LAST, MARK, funding e livro nativos | Factory com Sweep V6-A, composição EMA + RSI e OCC EMA em 15 minutos | Monitor e carteira temporária, 1× e teto de spread explícito | IOC com níveis gravados para AMD, ouro e WTI, relógio e conta simulados | Pendente por conta, liquidez, calendário histórico e proteção |
| BingX → Bybit | Mineração BingX independente do destino | Mesmo estudo da origem | Requer correspondência bilateral e replay separado | Sem aceite integrado dessa direção | Pendente |
| Bybit e BingX | Uma revisão e um livro por origem | Dois estudos independentes via plano arquivado | Reserva por conta e subjacente no mesmo diário de simulação | Sem campanha dupla Live | Sem homologação. Não há compensação automática entre carteiras |

A confirmação de uma campanha Bybit com destino BingX mantém o estudo da fonte. O Monitor não preenche essa entrada pelo livro Bybit. O replay de destino usa `execution.stock_replay.Replay` em `stock-replay/paper` ou `stock-replay/live_simulated`, fora do diário operacional. Não existe envio Live de ações nesta revisão. A referência de alavancagem por contrato e lado continua obrigatória para o ROI quando a modalidade a exige. Capturas de alavancagem cripto não comprovam equivalência de ações.

## Ativação e exemplos

Na raiz do Syfra, com o motor instalado, prepare o ambiente para as verificações.

```bash
export QUANTINSIGHT_ROOT="$(realpath ../quantinsight-lite)"
export SYFRA_STRATEGY_RUNTIME_DIR="$(realpath ../zustmme)"
export QI_EXTRA_PACKAGES="${QI_EXTRA_PACKAGES:-$HOME/Projects/OMEX/omex-terminal-backend/.venv/lib/python3.11/site-packages}"
export PYTHONPATH="$QUANTINSIGHT_ROOT/src:$SYFRA_STRATEGY_RUNTIME_DIR/factory:$SYFRA_STRATEGY_RUNTIME_DIR:$PWD:$QI_EXTRA_PACKAGES"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
motor="$(python3 -B -c 'from research.databank import motor_python; print(motor_python())')"
"$motor" -B -c 'import quantinsight; print(quantinsight.__file__)'
```

Uma prévia Paper de ações ou TradFi cria o catálogo público da fonte Bybit ou BingX se ele ainda não existir. A prévia e o Monitor Paper tentam renovar catálogos automáticos após 105 minutos. O cache vence em duas horas. As consultas usam apenas dados públicos. Falhas conservam a última observação e ficam sujeitas ao limite de validade. Nenhum serviço adicional é necessário.

Para administrar o cadastro manualmente, use `STATE`, a raiz de dados da instância do Syfra. Os comandos abaixo fazem GET público e gravam revisões locais. O operador pode incluir `--evidence` com um JSON revisado. Nunca use as equivalências simuladas dos testes em operação.

```bash
python3 -B -m research.stock_catalog --state-dir "$STATE" --venue bybit --evidence "$REVISAO_BYBIT"
python3 -B -m research.stock_catalog --state-dir "$STATE" --venue bingx --asset-class tradfi_perpetuals
```

Cada arquivo aceita `reviews` e `events`. O formato está no `STOCK_PERPETUALS.md` de cada edição e em `tests/fixtures/stock_perpetuals.json` da Lite. Vincule ambiente, ID, símbolo, vigência, emissor, classe, mercado, unidade, fator, fonte, relógio da revisão e janelas publicadas. A BingX exige também tamanho nativo e revisão da ação individual. Por padrão a Bybit sem revisão não prova continuidade regular anterior à observação. Sem revisão ou calendário suficientes, o cadastro pode ter candidatos sem amostra histórica utilizável.

O fluxo automático preserva os catálogos manuais. Renove os manuais antes de duas horas e após mudanças da listagem. Verifique o relógio e a revisão ao reconectar. Um cadastro vencido impede validar novas entradas e pode deixar a gestão simulada aguardando confirmação da identidade e da sessão. Preserve o diário, as ordens e os lotes até reconciliar. Não republique arquivos antigos com data nova.

Exemplos de prévia em uma carteira Paper selecionada no console

- `/pesquisa Perpétuos TradFi. Fonte BingX. Todos os elegíveis da fonte. Sweep V6-A em LAST 15m. T8 e T16 temporais. Destino Paper BingX. Entrada e saída a mercado, alavancagem simulada de 1× e spread máximo de 15 bps.`
- `/pesquisa Perpétuos TradFi. Fonte BingX. Símbolos AMDUSDT, XAUUSDT, CLUSDT. Sweep V6-A em LAST 15m. T8 e T16. Destino Paper BingX. Simule a 1× com spread máximo de 15 bps.`
- `/pesquisa Perpétuos de commodities. Fonte BingX. Todos os elegíveis da fonte. Sweep V6-A em LAST 15m. Destino Paper BingX.`

- `/pesquisa Perpétuos de ações individuais. Fonte Bybit. Todos os elegíveis da fonte. Sweep V6-A em LAST 15m. T8 com TP de 15% de ROI bruto pelo LAST e T16 temporal. Capital de 200 USDT por backtest independente, reinvestimento a 1×. Destino Paper Bybit.`
- `/pesquisa Perpétuos de ações. Fonte Bybit. Símbolos ANTUSDT, NVDAUSDT. Destino Paper BingX. Liquidity Sweep V6-A em LAST 15m. T8 com TP de 15% de ROI bruto pelo LAST e T16 temporal. Capital de 200 USDT por backtest independente, reinvestimento a 1×. Não envie ordens reais.`
- `/pesquisa Perpétuos de ações. Fonte BingX. Símbolos NCSKNVDA2USD-USDT, NCSKAAPL2USD-USDT. Paper BingX.`
- `/pesquisa Perpétuos de ações. Fontes Bybit e BingX. Somente a interseção verificada com o destino. Destino Paper BingX.`

Uma prévia identifica a seleção e as pendências. Confira política de Paper, tamanho, relógio, alavancagem, custos e destino antes de qualquer confirmação. Apenas a confirmação deliberada do operador pode iniciar uma pesquisa pelo controlador. Uma campanha usa uma fonte. Para duas fontes, a prévia mostra as seleções separadas e o estudo offline abaixo executa os dois livros. O manifesto publica em `stockUniverse.sources.bingx.strategies` os produtores compatíveis. A composição nativa e OCC exigem histórico contínuo nessa versão. O Sweep usa candles fechados da origem e reinicia os pivôs nas pausas. Os relógios T8 e T16 contam barras negociáveis.

### Recorte nativo da BingX

Às 03h24min54s UTC de 18/12/2026, a [Open API da BingX](https://bingx-api.github.io/docs/) retornou 1.365 contratos em `/openApi/swap/v2/quote/contracts`. A junção com `/openApi/swap/v1/quote/tradingSchedule` identificou 767 perpétuos TradFi. Havia 378 sessões abertas e 389 fechadas. Em 321 contratos as duas permissões públicas estavam disponíveis no corte. Esses números não medem elegibilidade da conta nem aprovação de estratégia.

| Categoria para pesquisa | Contratos |
|---|---:|
| Ações individuais | 465 |
| ETFs | 163 |
| Categoria de ações com tipo pendente | 58 |
| Commodities | 27 |
| Câmbio | 44 |
| Índices | 10 |

As revisões datadas em `research/stock_reference.json` cruzam a identificação da BingX com [os diretórios de ativos da Nasdaq](https://www.nasdaqtrader.com/trader.aspx?id=symboldirdefs). O arquivo registra fonte, hash, horário, mercado, ticker e nome. A seleção individual exige evidência positiva da ação. O conjunto amplo mantém os contratos nativos da categoria ainda sem confirmação individual, incluindo recibos depositários, nomes ambíguos e outros produtos. Nenhum deles entra pelo filtro exclusivo de ações. Para novas listagens ou alterações, revise o nome, a classe e a vigência e publique evidência nova. Uma revisão personalizada por símbolo prevalece sobre o cadastro incluído.

| Atalho solicitado | Nome na BingX | Símbolo nativo observado | ID no corte |
|---|---|---|---|
| AMDUSDT | AMDUS-USDT | NCSKAMD2USD-USDT | 102497 |
| XAUUSDT | GOLD(XAU)-USDT | NCCOGOLD2USD-USDT | 101773 |
| CLUSDT | Oil WTI-USDT | NCCO1OILWTI2USD-USDT | 102399 |

O atalho CL identifica o petróleo WTI neste catálogo. Brent e o token XAUT permanecem distintos. Os atalhos dependem dos instrumentos retornados e uma correspondência ambígua gera exclusão. Cada revisão é vinculada por hash a ID, símbolo, exibição, lançamento e tamanho nativo. O prefixo `native:` limita a identidade ao próprio mercado. Os fatores unitários preservam a cotação e a quantidade da API. Uma conversão para ações ou para outra corretora exige evidência adicional.

Uma renovação guarda somente janelas já publicadas da mesma listagem que ficaram fora do intervalo novo. Não se estende um pregão a datas desconhecidas. A revisão congelada identifica o livro do sinal. Quando muda apenas a quantidade mínima da BingX, a admissão da carteira verifica o maior mínimo entre o atual e o do perfil, com a quantidade efetiva após taxas, reservas, alocação e arredondamento. Tick, escala ou identidade divergentes impedem novas entradas. Reduções preservam o vínculo da posição.

O teste integral compilou os 767 instrumentos. Para AMD, ouro e WTI, a amostra da Lite contém 499 candles fechados LAST e MARK de 15 minutos por série. A agenda confirma 45 em cada uma, com outras 454 barras sem sessão comprovada. No corte diário UTC do Factory há 32 barras válidas por símbolo. O teste público de dois dias não aprovou nenhum desses três contratos por falta de cobertura. Uma janela de 180 dias continua sem evidência suficiente.

O estudo independente de EMA(5) e RSI(7) em 32 barras usou 16 para aquecimento, capital de 200 USDT, taxa de 5 bps e slippage de 2 bps. Houve um sinal para AMD, um para ouro e nenhum para WTI, sem operações encerradas. A simulação de Sweep usa os custos do protocolo instalado, 5,5 bps e 2 bps de slippage. Os testes do Monitor exercitam sinais e preenchimentos com séries sintéticas. Os livros públicos gravados comprovam a leitura de níveis pontuais. Toda a execução é simulada e não demonstra vantagem econômica.

### Reproduzir duas fontes sem campanha

No ambiente acima, use uma pasta temporária. O exemplo usa 32 barras comuns e dados conciliados. Os horários de seleção e o catálogo estão congelados. A amostra inclui correspondências simuladas. O registro por SHA-256 guarda somente os insumos no estado indicado.

```bash
STATE="$(mktemp -d)"
export STATE
"$motor" -B - <<'PY'
import os
from pathlib import Path
from research.stock_catalog import import_sample
from research.tests.test_stock_universe import sample
import_sample(Path(os.environ["STATE"]), sample())
PY
"$motor" -B -m research.stock_native --state-dir "$STATE" \
  --selection 'Perpétuos de ações. Fontes Bybit e BingX. Paper BingX.' \
  --archive research/tests/fixtures/stock_history.json.gz \
  --plan research/tests/fixtures/stock_native_plan.json --as-of-ms 1797561000000 --register
```

Use o comando retornado, `/pesquisa Perpétuos de ações. Estudo nativo offline <sha256>`, no console que usa o mesmo estado em Paper. Para execução direta e offline, substitua o comando do console por `"$motor" -B -m research.stock_native --state-dir "$STATE" --as-of-ms 1797561000000 --run-input "$SHA256"`. Sem `--register`, o primeiro comando de estudo já devolve os dois livros completos. Para apenas BingX, troque a seleção por `Perpétuos de ações. Fonte BingX. Paper BingX.`. A resposta tem estado `studied`, sem admissão de campanha. Cada resultado completo fica em `catalogs/stock_perpetuals/v1/native_results/<sha256>.json` no modo registrado.

Arquive as séries separadas por origem e símbolo conforme `stock_history.json.gz`. O plano JSON fixa a expressão declarativa, saídas, janela, capital, custos por fonte e critérios. O adaptador nativo valida a composição no AlgoMaker e executa o livro de reversão ou saída por sinal. Ele exige segmento contínuo e contratos unitários. Históricos ausentes ou com lacunas são identificados por membro. As contas do terminal e seus saldos não participam desse estudo.

## Cadastro e eventos observados

A captura de 18/12/2026 às 02h16 UTC teve corte de catálogo às 02h17. A referência informada de 17/12 às 16h11 UTC, `b20a80817a254572`, não foi usada como se fosse uma cópia dos dados brutos. A nova travessia do [V5 Linear](https://bybit-exchange.github.io/docs/v5/market/instrument) retornou 950 registros em uma página com cursor final vazio. Havia 257 com [tipo](https://bybit-exchange.github.io/docs/v5/enum) de ação. Restaram 254 candidatos antes da qualidade histórica. AMZU e YINN descrevem ETFs. O nome de AVGO menciona derivativos e exige revisão.

Na captura anterior, a [Open API da BingX](https://bingx-api.github.io/docs/) retornou 1.365 contratos. O cruzamento de `/openApi/swap/v2/quote/contracts` e `/openApi/swap/v1/quote/tradingSchedule` identificou 686 registros de categoria `nonCryptoStock`, incluindo 380 fechados. A categoria inclui produtos com risco de confusão com ETFs. Três revisões positivas simuladas cobrem ANT, NVDA e AAPL. Essa quantidade não estima o universo elegível da BingX.

| Bybit | BingX API | Identificação no recorte |
|---|---|---|
| ANTUSDT 2755 | NCSKANTHROPIC2USD-USDT 102766 | Anthropic, exibição ANTUS(ANTHROPIC)-USDT, tamanho nativo 0,000001 |
| NVDAUSDT 2626 | NCSKNVDA2USD-USDT 101963 | NVIDIA, exibição NVDA-USDT, tamanho nativo 0,001 |
| ANTAUSDT 3005 | Sem revisão correspondente na amostra | Antalpha, emissor distinto de Anthropic |
| SPYUSDT 2651, XAUUSDT 2589, BTCUSDT 5 | Fora da seleção | ETF, commodity e cripto, respectivamente |

Os IDs e os tamanhos vêm dos cadastros. Tamanho nativo e ticker não comprovam a mesma classe da ação, o multiplicador e o fator de cotação. A equivalência por unidade entre corretoras e a continuidade dos calendários históricos são premissas simuladas no teste. AAPL só aparece na parte BingX do recorte reduzido. Não inferimos exclusividade de mercado a partir desse recorte.

A Bybit [anunciou a alteração de ANTHROPICUSDT para ANTUSDT](https://announcements.bybit.com/en/article/important-anthropicusdt-split-and-rename-nov-16--artfe526916e960/) com interrupção em 16/11 às 06h UTC. O fator 13,116 era indicativo. O recorte começa na [transição regular de 19/11 às 17h30 UTC](https://announcements.bybit.com/en/article/bybit-to-convert-antusdt-pre-market-perpetual-contract-to-standard-perpetual-contract--art2b5b655d2b6d/). A [mudança da BingX](https://bingx.com/en/support/articles/18397397995791) tem registro separado, com pausa em 17/11 das 08h30 às 11h10 UTC. Respeitamos o [tratamento por corretora](https://www.bybit.com/en/help-center/article/Stock-Splits-and-Reverse-Stock-Splits-for-TradFi-Perpetual-Contracts). O replay não multiplica novamente preços já ajustados. Sem continuidade confirmada, a fronteira reinicia o aquecimento ou exige nova janela. Eventos publicados apenas por dia têm precisão limitada na amostra.

## Cobertura e resultado exploratório

Janela de 21/06/2026 a 18/12/2026, 00h UTC, fim exclusivo. Cada variante recebeu 200 USDT, reinvestimento a 1×, custo de 5,5 bps e slippage de 2 bps por perna, precisão do contrato e funding realizado. A avaliação V6-A usa LAST fechado e o próximo preço do livro modelado na origem. O arquivo não contém resolução de um minuto. O replay nativo usou a alternativa declarada de 15 minutos e MARK para marcação. Nenhum preço de profundidade histórica foi inferido. A disponibilidade no fechamento é simulada com séries reconciliadas posteriormente.

| Contrato | Dias pedidos | Sessões contínuas assumidas | Barras regulares esperadas e válidas | Aquecimento | Lacunas no recorte | Resultado |
|---|---:|---:|---:|---:|---:|---|
| ANTUSDT | 180 | 1 | 2.714 | 0 de 384 | 0 | Amostra insuficiente, sem resultado |
| NVDAUSDT | 180 | 1 | 17.280 | 384 de 384 | 0 | 25 sinais compartilhados |

| NVDA | Operações encerradas | Patrimônio final em USDT | PF | Drawdown máximo | Veredito |
|---|---:|---:|---:|---:|---|
| T8 + TP de 15% ROI bruto pelo LAST | 24 | 185,1883 | 0,4046 | 9,16% | Reprovada |
| T16 temporal | 23 | 195,5948 | 0,7698 | 7,32% | Reprovada |

O comparador do perfil exigia PF acima de 1,2 e drawdown de até 20%. Nenhum alvo de T8 foi tocado. Não houve busca por parâmetros alternativos. O recorte comum de EMA(5) + RSI(7), 17/12 das 16h às 24h UTC, usou 16 barras para aquecimento e 16 para decisão. Houve três eventos e uma operação de NVDA por fonte, com 196,6284 USDT na Bybit e 196,7612 na BingX. O custo da BingX nesse plano foi 5 bps e o slippage 2 bps. Os dados BingX incluem 41 barras fechadas ao todo. A cobertura não permite extrapolar para 180 dias, estabelecer diferença econômica entre corretoras ou homologar a execução.

## Validação e reversão

O Syfra carrega a Lite por `$QUANTINSIGHT_ROOT/src/quantinsight/__init__.py`. No ambiente exercitado o caminho foi `../quantinsight-lite/src/quantinsight/__init__.py`. Usamos Python 3.14.4 no host, Python 3.11.18 no AlgoMaker 0.0.219, Node 22.22.1 e TypeScript 5.9.3. A instalação publicada permitiu mineração e backtest. Não alteramos permissões MCP. O worker compartilhado permanece em `4f0e63a7` e recebe os adaptadores por `research/scoped_control.py` e `research/worker.py`.

```bash
"$motor" -B -m unittest research.tests.test_stock_universe research.tests.test_bingx_tradfi research.tests.test_stock_history execution.tests.test_stock_orders
python3 -B -m unittest research.tests.test_stock_worker research.tests.test_sweep_v6_pipeline
"$motor" -B -m unittest discover -s "$QUANTINSIGHT_ROOT/tests"
npm run typecheck
node_modules/.bin/vitest run --pool=threads --dir src
npm run test:validation
npm run validate -- plan --base HEAD
npm run validate:matrix -- --exclude distribution
npm run validate -- run --base e15fc59991e75cf40dec8d4d4c99dc1816d2f44e
```

As referências anteriores à entrega são Syfra `e15fc599`, Lite `8495c31d` e QuantInsight `083e3fc1`. Para os testes das duas edições consulte também `TRADFI_PERPETUALS.md` em cada árvore.

O teste integrado usa relógios fixos, carteira e SQLite temporários, intérprete simulado e o compilador efetivo. O transporte simulado confirmou o mesmo recibo nas duas variantes, IOC de NVDAUSDT 0,07 na Bybit e NCSKNVDA2USD-USDT 0,071 na BingX em simulações distintas, sem eventos na fila Live. O teste de perfil integral incluiu janelas sintéticas para medir o limite do comando. O documento de 1.126.335 bytes foi reduzido a uma referência de 939 bytes no envio.

A comparação cripto usou a mesma captura sintética de XRPUSDT, primeiro com Syfra `e15fc599` e Lite `8495c31d` extraídos do Git e depois com os candidatos. Não houve primeira divergência em catálogo, perfil, modelo, sinais, aprovação, tamanho, ledger, Monitor ou preenchimentos. O teste de paridade no repositório compara os adaptadores desativados e ativados com o mesmo arquivo. O hash integral do Factory pode mudar entre execuções pelo cabeçalho gzip da captura. Compare sempre o mesmo arquivo dentro do par. Os resultados não substituem observações operacionais nem todos os pares quantitativos solicitados pelo planejador.

Depois da integração confira, a cada captura, diferenças de IDs, datas, escala, calendário, permissões e cobertura. A cada decisão verifique duplicatas por conta e subjacente, pendências, razão da recusa, vínculo do recibo, custo e reconciliação. Em caso de divergência, retenha apenas a nova entrada afetada e mantenha os mecanismos de proteção e redução dos lotes existentes. Para reverter, retire a seleção nova, preserve catálogos, revisões, bancos, relatórios e ordens e mantenha o adaptador compatível até reconciliar todos os lotes afetados. Só depois retorne as três árvores às versões de referência com as alterações locais preservadas. Não migre IDs nem reaproveite autorização.
